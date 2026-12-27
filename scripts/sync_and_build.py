#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""加密阅读站：上游同步、清洗合并、AES-256-GCM 加密构建脚本。

严格按 CONTRACT.md 实现：
- PBKDF2-HMAC-SHA256 (210000 iterations, 32-byte key) + AES-256-GCM
- gzip.compress(raw, mtime=0) + 确定性 nonce（同内容密文完全一致）
- 搜索倒排索引 256 桶，桶号 = int(sha256(token).hexdigest()[6:8], 16)
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from normalize_lang import t2s, localize_title, has_cjk

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = Path(__file__).resolve().parents[1]
BUILDER_VERSION = 3
ITERATIONS = 210000
SITE_TITLE = "讲稿整理阅读库"

UPSTREAM_OWNER = "Business-Unit-for-Video"
UPSTREAM_REPO = "laowang-lai-le"
UPSTREAM_URL = f"https://github.com/{UPSTREAM_OWNER}/{UPSTREAM_REPO}"
UPSTREAM_BRANCH = "main"
CHANNEL_NAME = "老王来了"
CHANNEL_REL = f"youtube_channels/{CHANNEL_NAME}"

LOCAL_SNAPSHOT = Path(
    "D:/Projects/shiranui-research/sources/laowang/laowang-lai-le-main"
)
PROXY_URL = "http://127.0.0.1:4780"

TOKEN_SEG_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")
ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9]+$")
TS_PREFIX_RE = re.compile(r"^\[([0-9:.]+)\s*-->\s*[0-9:.]+\]\s*(.*)$")
COMMA_HANZI_RE = re.compile(r"(?<=[\u4e00-\u9fff]),(?=[\u4e00-\u9fff])")
SPACES_RE = re.compile(r"[ \t\u3000]+")
COMMIT_MSG_VID_RE = re.compile(r"youtube[:：]\s*\S+\s+([A-Za-z0-9_-]{11})\b")
SENT_END = set("。！？!?")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------------------
# 密码与加密
# ---------------------------------------------------------------------------
def read_password() -> str:
    pw = os.environ.get("READER_PASSWORD")
    if pw:
        return pw
    env_path = ROOT / ".env.local"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == "READER_PASSWORD":
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                    v = v[1:-1]
                if v:
                    return v
    raise SystemExit("错误：未找到 READER_PASSWORD（环境变量或 .env.local 均未设置）")


def derive_key(password: str, salt_hex: str) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(salt_hex),
        iterations=ITERATIONS,
    )
    return kdf.derive(password.encode("utf-8"))


def encrypt_obj(obj, salt_bytes: bytes, aesgcm: AESGCM) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz = gzip.compress(raw, mtime=0)
    nonce = hashlib.sha256(b"nonce:" + salt_bytes + gz).digest()[:12]
    ct = aesgcm.encrypt(nonce, gz, None)
    return nonce + ct


def bucket_id(token: str) -> int:
    return int(hashlib.sha256(token.encode("utf-8")).hexdigest()[6:8], 16)


def load_corrections():
    """返回 (global_list, by_vid_dict)。

    corrections.json 支持两种格式：
    - 旧扁平格式 {"错": "对", ...} → 全部视为全局
    - 新格式 {"_global": {...}, "_by_vid": {"vid": {"错": "对"}}} → 全局 + 按篇定向
    按篇定向用于短串（如「山英」），避免全局替换误伤其他篇目。
    """
    data = json.loads((ROOT / "scripts" / "corrections.json").read_text(encoding="utf-8"))
    if "_global" in data or "_by_vid" in data:
        g = data.get("_global", {}) or {}
        bv = data.get("_by_vid", {}) or {}
    else:
        g = data
        bv = {}
    global_list = sorted(g.items(), key=lambda kv: len(kv[0]), reverse=True)
    by_vid = {
        vid: sorted(m.items(), key=lambda kv: len(kv[0]), reverse=True)
        for vid, m in bv.items()
    }
    return global_list, by_vid


def corrections_hash() -> str:
    """纠错表内容哈希：纠错表一变，所有篇目都需重算（否则复用旧 .bin 会漏掉新规则）。"""
    raw = (ROOT / "scripts" / "corrections.json").read_bytes()
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# HTTP（直连优先、代理兜底、限流优雅降级）
# ---------------------------------------------------------------------------
def http_get_json(url: str, timeout: int = 25):
    """返回 (status_code, json_obj_or_None, headers_dict)。绝不抛异常。"""
    for proxy in (None, PROXY_URL):
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler(
                    {"http": proxy, "https": proxy} if proxy else {}
                )
            )
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "reader-site-sync", "Accept": "application/vnd.github+json"},
            )
            with opener.open(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
        except urllib.error.HTTPError as e:
            try:
                e.read()
            except Exception:
                pass
            if 400 <= e.code < 500:
                return e.code, None, dict(e.headers or {})
        except Exception:
            continue
    return -1, None, {}


def rate_remaining(headers: dict) -> int:
    for k, v in headers.items():
        if k.lower() == "x-ratelimit-remaining":
            try:
                return int(v)
            except Exception:
                pass
    return 999


# ---------------------------------------------------------------------------
# 上游拉取
# ---------------------------------------------------------------------------
def get_upstream_head_sha() -> str:
    url = f"https://api.github.com/repos/{UPSTREAM_OWNER}/{UPSTREAM_REPO}/commits/{UPSTREAM_BRANCH}"
    code, data, _ = http_get_json(url)
    if code == 200 and isinstance(data, dict) and data.get("sha"):
        return data["sha"]
    # 降级：git ls-remote（不占 API 配额）
    try:
        out = subprocess.run(
            ["git", "ls-remote", f"{UPSTREAM_URL}.git", f"refs/heads/{UPSTREAM_BRANCH}"],
            capture_output=True, text=True, timeout=40,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.split()[0].strip()
    except Exception:
        pass
    return ""


def download_zip_to(zip_path: Path) -> bool:
    url = f"https://codeload.github.com/{UPSTREAM_OWNER}/{UPSTREAM_REPO}/zip/refs/heads/{UPSTREAM_BRANCH}"
    for proxy in (None, PROXY_URL):
        t0 = time.time()
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {})
            )
            req = urllib.request.Request(url, headers={"User-Agent": "reader-site-sync"})
            with opener.open(req, timeout=60) as resp, open(zip_path, "wb") as f:
                total = 0
                next_report = 10 * 1024 * 1024
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    total += len(chunk)
                    if total >= next_report:
                        print(f"  已下载 {total / 1024 / 1024:.1f} MB ({time.time() - t0:.1f}s)", flush=True)
                        next_report += 10 * 1024 * 1024
            print(f"zip 下载完成：{total / 1024 / 1024:.1f} MB，耗时 {time.time() - t0:.1f}s（{'代理' if proxy else '直连'}）", flush=True)
            return True
        except Exception as e:
            print(f"zip 下载{'代理' if proxy else '直连'}失败：{type(e).__name__}: {str(e)[:120]}", flush=True)
    return False


def extract_zip_to_repo(zip_path: Path, repo_dir: Path) -> dict[str, str]:
    """解压 zip 到 upstream_cache/repo，返回 plain 文件 zip 内修改日期映射。"""
    cache_root = repo_dir.parent
    tmp_extract = cache_root / "_extract_tmp"
    if tmp_extract.exists():
        shutil.rmtree(tmp_extract)
    tmp_extract.mkdir(parents=True)
    zip_dates: dict[str, str] = {}
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            parts = info.filename.split("/")
            if len(parts) >= 5 and parts[1] == "youtube_channels" and parts[2] == CHANNEL_NAME and parts[3] == "plain" and info.filename.endswith(".txt"):
                stem = parts[-1][:-4]
                vid = stem.split("_", 1)[-1] if "_" in stem else stem
                dt = info.date_time
                if 2020 <= dt[0] <= 2100:
                    zip_dates[vid] = f"{dt[0]:04d}-{dt[1]:02d}-{dt[2]:02d}"
        zf.extractall(tmp_extract)

    inner = None
    for p in tmp_extract.iterdir():
        if p.is_dir() and (p / "youtube_channels").is_dir():
            inner = p
            break
    if inner is None:
        shutil.rmtree(tmp_extract, ignore_errors=True)
        raise RuntimeError("解压 zip 后未找到 youtube_channels 目录")

    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    shutil.move(str(inner), str(repo_dir))
    shutil.rmtree(tmp_extract, ignore_errors=True)
    return zip_dates


def fetch_upstream(repo_dir: Path) -> tuple[str, dict[str, str]]:
    """优先 git clone --depth 1，失败则 zip（直连→代理）。返回 (head_sha, zip_dates)。"""
    cache_root = repo_dir.parent
    cache_root.mkdir(parents=True, exist_ok=True)

    clone_dir = cache_root / "_git_clone_tmp"
    shutil.rmtree(clone_dir, ignore_errors=True)
    try:
        print("尝试 git clone --depth 1 ...", flush=True)
        t0 = time.time()
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", UPSTREAM_BRANCH, f"{UPSTREAM_URL}.git", str(clone_dir)],
            capture_output=True, text=True, timeout=300,
        )
        if proc.returncode == 0 and (clone_dir / "youtube_channels").is_dir():
            sha = ""
            try:
                r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(clone_dir), capture_output=True, text=True, timeout=15)
                sha = r.stdout.strip()
            except Exception:
                pass
            shutil.rmtree(repo_dir, ignore_errors=True)
            shutil.move(str(clone_dir), str(repo_dir))
            print(f"git clone 成功，HEAD={sha[:12]}，耗时 {time.time() - t0:.1f}s", flush=True)
            return sha, {}
        err = (proc.stderr or proc.stdout or "")[-300:]
        print(f"git clone 未成功（code={proc.returncode}）：{err.strip()[:200]}", flush=True)
    except Exception as e:
        print(f"git clone 异常：{type(e).__name__}: {str(e)[:120]}", flush=True)
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)

    zip_path = cache_root / "upstream.zip"
    if download_zip_to(zip_path):
        zip_dates = extract_zip_to_repo(zip_path, repo_dir)
        print("zip 解压完成。", flush=True)
        try:
            zip_path.unlink()
        except Exception:
            pass
        sha = get_upstream_head_sha()
        return sha, zip_dates
    raise RuntimeError("git clone 与 zip 下载均失败")


def find_corpus_dirs(repo_dir: Path) -> tuple[Path, Path, Path]:
    search_roots = [repo_dir]
    if repo_dir.exists():
        search_roots += [p for p in repo_dir.iterdir() if p.is_dir()]
    for base in search_roots:
        ch = base / "youtube_channels" / CHANNEL_NAME
        plain = ch / "plain"
        if plain.is_dir():
            return plain, ch / "with_timestamps", ch / "_manifest.json"
    raise SystemExit(f"错误：在 {repo_dir} 下未找到 {CHANNEL_REL}/plain 目录")


def extract_vid(p: Path) -> str:
    stem = p.stem
    return stem.split("_", 1)[1] if "_" in stem else stem


# ---------------------------------------------------------------------------
# 真实发布日期映射（scripts/publish_dates.json 静态缓存 + 增量查 YouTube 元数据）
# 说明：上游仓库集中灌入老片，git 入库日期比真实播出日晚几天到数月，不可用。
# publish_dates.json 存 {vid: "YYYY-MM-DD"}（入 git，公开元数据），云端每次只增量补查新 vid。
# ---------------------------------------------------------------------------
def build_date_map(vids: list[str], zip_dates: dict[str, str], use_api: bool = True) -> dict[str, str]:
    dates_path = ROOT / "scripts" / "publish_dates.json"
    dates: dict[str, str] = {}
    if dates_path.is_file():
        try:
            dates = json.loads(dates_path.read_text(encoding="utf-8"))
        except Exception:
            dates = {}

    missing = [v for v in vids if not dates.get(v)]
    if missing and use_api:
        try:
            import concurrent.futures
            from fetch_publish_dates import fetch_one

            print(f"日期缓存缺失 {len(missing)} 篇，增量查询 YouTube 发布日期...", flush=True)
            new_hits = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                futs = {ex.submit(fetch_one, v): v for v in missing}
                for fut in concurrent.futures.as_completed(futs):
                    v = futs[fut]
                    try:
                        val, title, dur = fut.result()
                    except Exception:
                        val, title, dur = "", "", 0
                    if val:
                        dates[v] = val
                        new_hits += 1
            dates_path.write_text(
                json.dumps(dates, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
            )
            print(f"增量补齐日期 {new_hits}/{len(missing)} 篇", flush=True)
        except Exception as e:
            print(f"增量查日期异常（忽略并用兜底日期）：{type(e).__name__}: {str(e)[:120]}", flush=True)

    out: dict[str, str] = {}
    for vid in vids:
        out[vid] = dates.get(vid) or zip_dates.get(vid) or ""
    return out


# ---------------------------------------------------------------------------
# 增量构建：只重算新增/内容变化的篇目，其余复用旧 .bin
# ---------------------------------------------------------------------------
def scan_plain_hashes(plain_dir: Path) -> dict[str, str]:
    """返回 {vid: sha256(正文内容)}，用于对比上游拉取前后哪些篇目变了。"""
    out: dict[str, str] = {}
    for p in plain_dir.glob("*.txt"):
        out[extract_vid(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def decrypt_bin(path: Path, aesgcm: AESGCM):
    """解密单个 .bin，返回 JSON 对象。"""
    b = path.read_bytes()
    nonce, ct = b[:12], b[12:]
    gz = aesgcm.decrypt(nonce, ct, None)
    return json.loads(gzip.decompress(gz))


# ---------------------------------------------------------------------------
# 清洗、专名纠错、合并段落
# ---------------------------------------------------------------------------
def parse_ts_seconds(line: str):
    m = TS_PREFIX_RE.match(line.strip())
    if not m:
        return None, line.strip()
    parts = m.group(1).split(":")
    try:
        if len(parts) == 2:
            sec = int(int(parts[0]) * 60 + float(parts[1]))
        elif len(parts) == 3:
            sec = int(int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]))
        else:
            return None, m.group(2).strip()
        return max(0, sec), m.group(2).strip()
    except Exception:
        return None, m.group(2).strip()


def clean_line(text: str, corrections: list[tuple[str, str]], counter: list[int], vid_corrections: list[tuple[str, str]] | None = None) -> str:
    text = text.strip()
    # 先繁转简，保证纠错表（简体）能匹配繁体原文（如「帳號」→「帐号」→「账号」）
    text = t2s(text)
    text = COMMA_HANZI_RE.sub("，", text)
    text = SPACES_RE.sub(" ", text).strip()
    for k, v in corrections:
        if k in text:
            n = text.count(k)
            if n:
                text = text.replace(k, v)
                counter[0] += n
    if vid_corrections:
        for k, v in vid_corrections:
            if k in text:
                n = text.count(k)
                if n:
                    text = text.replace(k, v)
                    counter[0] += n
    return text


def _simplify_paras(paras: list[dict], has_ts: bool):
    """所有正文段落统一繁体转简体（在专名纠错和分段之后执行，迭代至不动点）。"""
    for p in paras:
        txt = p["text"]
        conv = t2s(txt)
        tries = 0
        while conv != txt and tries < 4:
            txt = conv
            conv = t2s(txt)
            tries += 1
        p["text"] = txt
    return paras, has_ts, sum(len(p["text"]) for p in paras)


def process_article(plain_lines: list[str], ts_lines: list[str], corrections, counter: list[int], vid_corrections: list[tuple[str, str]] | None = None):
    """返回 (paragraphs, has_ts, chars)。"""
    ts_secs: list[int | None] = []
    parsed_ts_count = 0
    for ln in ts_lines:
        sec, _ = parse_ts_seconds(ln)
        ts_secs.append(sec)
        if sec is not None:
            parsed_ts_count += 1
    has_ts = parsed_ts_count > 0

    cleaned: list[tuple[str, int]] = []
    prev_text = None
    n_plain = len(plain_lines)
    n_ts = len(ts_lines)
    for i, raw in enumerate(plain_lines):
        raw_stripped = raw.strip()
        _, raw_txt = parse_ts_seconds(raw_stripped) if TS_PREFIX_RE.match(raw_stripped) else (None, raw_stripped)
        txt = clean_line(raw_txt, corrections, counter, vid_corrections)
        if not txt:
            continue
        if txt == prev_text and len(txt) <= 30:
            continue
        prev_text = txt

        t = 0
        if has_ts:
            if i < n_ts and ts_secs[i] is not None:
                t = ts_secs[i]
            elif n_plain > 0 and n_ts > 0:
                j = min(n_ts - 1, int(i * n_ts / n_plain))
                t = ts_secs[j] or 0
        cleaned.append((txt, int(t)))

    if not cleaned:
        return [], has_ts, 0

    # 原本就是长段落（一行 >200 字）保持原有分段
    if max(len(t) for t, _ in cleaned) > 200:
        paras = [{"t": t if has_ts else 0, "text": txt} for txt, t in cleaned]
        return _simplify_paras(paras, has_ts)

    paras: list[dict] = []
    buf = ""
    buf_t = 0
    for txt, t in cleaned:
        if not buf:
            buf = txt
            buf_t = t if has_ts else 0
        else:
            buf += txt
        if len(buf) >= 230 or (len(buf) >= 90 and buf[-1] in SENT_END):
            paras.append({"t": int(buf_t) if has_ts else 0, "text": buf})
            buf = ""

    if buf:
        if len(buf) < 40 and paras:
            paras[-1]["text"] += buf
        else:
            paras.append({"t": int(buf_t) if has_ts else 0, "text": buf})

    chars = sum(len(p["text"]) for p in paras)
    return _simplify_paras(paras, has_ts)


# ---------------------------------------------------------------------------
# 搜索索引切词
# ---------------------------------------------------------------------------
def tokens_for_text(text: str) -> set[str]:
    out: set[str] = set()
    for seg in TOKEN_SEG_RE.findall(text):
        if ASCII_TOKEN_RE.match(seg):
            if len(seg) >= 2:
                out.add(seg.lower())
        else:
            out.update(seg)
            for j in range(len(seg) - 1):
                out.add(seg[j:j + 2])
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="同步上游并构建加密阅读站数据")
    parser.add_argument("--skip-fetch", action="store_true", help="复用 upstream_cache，不重新下载上游")
    parser.add_argument("--local-only", action="store_true", help="直接用本地 12-15 快照目录测试")
    parser.add_argument("--force", action="store_true", help="即使上游 commit 未变化也强制重建")
    args = parser.parse_args()

    t_start = time.time()
    counter = [0]
    corrections, by_vid = load_corrections()

    password = read_password()
    salt_hex = (ROOT / "salt.hex").read_text(encoding="utf-8").strip()
    if len(salt_hex) != 32:
        raise SystemExit("错误：salt.hex 不是 32 位 hex 字符串")
    salt_bytes = bytes.fromhex(salt_hex)
    aesgcm = AESGCM(derive_key(password, salt_hex))

    data_dir = ROOT / "docs" / "data"
    p_dir = data_dir / "p"
    idx_dir = data_dir / "idx"
    state_path = ROOT / "upstream_state.json"
    state: dict = {}

    zip_dates: dict[str, str] = {}
    changed_vids = None  # None 表示全量重建
    if args.local_only:
        repo_dir = LOCAL_SNAPSHOT
        plain_dir, ts_dir, manifest_path = find_corpus_dirs(repo_dir)
        upstream_sha = "local-snapshot"
    else:
        repo_dir = ROOT / "upstream_cache" / "repo"
        state = {}
        if state_path.is_file():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except Exception:
                state = {}

        # 云端定时触发（schedule）每 3 天检查一次上游；手动触发、本地运行与 --force 不受限。
        if (
            os.environ.get("GITHUB_EVENT_NAME") == "schedule"
            and not args.force
            and not args.skip_fetch
        ):
            last_ts = int(state.get("last_checked_ts") or 0)
            now_ts = int(time.time())
            if now_ts - last_ts < 3 * 86400:
                print("距上次定时检查未满 3 天，跳过本次检查", flush=True)
                return 0
            state["last_checked_ts"] = now_ts
            state_path.write_text(
                json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

        head_sha = get_upstream_head_sha()
        if (
            not args.skip_fetch
            and not args.force
            and head_sha
            and state.get("upstream_commit") == head_sha
            and state.get("builder_version") == BUILDER_VERSION
            and state.get("corrections_hash") == corrections_hash()
            and (data_dir / "catalog.bin").is_file()
        ):
            print("上游未更新，跳过构建", flush=True)
            return 0

        # 增量：拉取前记录旧正文哈希，拉取后对比得出变化的篇目
        old_plain_hashes: dict[str, str] = {}
        if not args.force and (repo_dir / "youtube_channels" / CHANNEL_NAME / "plain").is_dir():
            old_plain_hashes = scan_plain_hashes(repo_dir / "youtube_channels" / CHANNEL_NAME / "plain")

        if not args.skip_fetch:
            fetched_sha, zip_dates = fetch_upstream(repo_dir)
            upstream_sha = fetched_sha or head_sha or ""
        else:
            upstream_sha = state.get("upstream_commit") or head_sha or "cached"

        plain_dir, ts_dir, manifest_path = find_corpus_dirs(repo_dir)

        # 变化篇目 = 新增 + 内容变化；--force 或首次构建时全部视为变化
        # 纠错表变化时也必须全量重算（复用旧 .bin 会漏掉新纠错规则）
        corr_changed = state.get("corrections_hash") != corrections_hash()
        if args.force or not old_plain_hashes or corr_changed:
            changed_vids = None  # None 表示全量
            if corr_changed and old_plain_hashes:
                print("增量：纠错表有变化，全量重算", flush=True)
        else:
            new_hashes = scan_plain_hashes(plain_dir)
            changed_vids = {v for v, h in new_hashes.items() if old_plain_hashes.get(v) != h}
            print(f"增量：上游变化 {len(changed_vids)} 篇（其余复用旧 .bin）", flush=True)

    # 读取 manifest 元信息（title / tab / duration / url）
    meta_map: dict[str, dict] = {}
    if manifest_path.is_file():
        try:
            mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
            for it in mdata.get("items", []) or []:
                if isinstance(it, dict) and it.get("id"):
                    meta_map[it["id"]] = it
        except Exception as e:
            print(f"读取 _manifest.json 异常（使用兜底元信息）：{e}", flush=True)

    # 补齐 manifest 未收录篇目的真实标题/时长（由 fetch_publish_dates.py 生成，入 git）
    tov_path = ROOT / "scripts" / "title_overrides.json"
    if tov_path.is_file():
        try:
            tov = json.loads(tov_path.read_text(encoding="utf-8"))
            for vid, info in tov.items():
                if not isinstance(info, dict) or not info.get("title"):
                    continue
                base = dict(meta_map.get(vid) or {})
                base.update({
                    "id": vid,
                    "title": info["title"],
                    "url": base.get("url") or f"https://www.youtube.com/watch?v={vid}",
                    "duration": info.get("duration") or base.get("duration") or 0,
                    "tab": base.get("tab") or "videos",
                })
                meta_map[vid] = base
        except Exception as e:
            print(f"读取 title_overrides.json 异常（忽略）：{e}", flush=True)

    plain_files = sorted(plain_dir.glob("*.txt"))
    vids = [extract_vid(p) for p in plain_files]
    print(f"发现语料文件 {len(plain_files)} 篇，开始读取与清洗...", flush=True)

    # 防护：上游异常（清空/迁移/拉取残缺）导致篇数骤降时中止，避免用空/残缺数据覆盖线上
    prev_count = int(state.get("corpus_file_count") or 0)
    if prev_count > 0 and len(plain_files) < prev_count // 2:
        raise SystemExit(
            f"错误：本次语料仅 {len(plain_files)} 篇，远少于上次的 {prev_count} 篇，"
            f"疑似上游异常，已中止构建以保护线上数据。"
        )

    date_map = build_date_map(vids, zip_dates, use_api=not args.local_only)

    # 中文标题缓存（scripts/title_zh_cache.json 入 git）；未命中的新标题现场翻英文段并写回缓存
    tz_path = ROOT / "scripts" / "title_zh_cache.json"
    title_zh_map: dict[str, str] = {}
    if tz_path.is_file() and tz_path.read_text(encoding="utf-8").strip():
        try:
            title_zh_map = json.loads(tz_path.read_text(encoding="utf-8"))
        except Exception:
            title_zh_map = {}
    title_zh_dirty = False
    title_cache_hits = 0
    title_new_trans = 0

    articles = []
    total_paras = 0
    total_chars = 0
    reused = 0
    for p, vid in zip(plain_files, vids):
        meta = meta_map.get(vid, {})
        raw_title = str(meta.get("title") or vid)
        if vid in title_zh_map:
            title = t2s(title_zh_map[vid])
            title_cache_hits += 1
        else:
            title, used_tr = localize_title(raw_title)
            if used_tr:
                title_zh_map[vid] = title
                title_zh_dirty = True
                title_new_trans += 1
        url = str(meta.get("url") or f"https://www.youtube.com/watch?v={vid}")
        try:
            duration = int(meta.get("duration") or 0)
        except Exception:
            duration = 0
        tab = str(meta.get("tab") or "videos")
        date = date_map.get(vid, "") or ""

        # 增量：未变化的篇目直接复用旧 .bin（解密拿段落算索引，不重新清洗/加密）
        old_bin = p_dir / f"{vid}.bin"
        if changed_vids is not None and vid not in changed_vids and old_bin.is_file():
            try:
                doc = decrypt_bin(old_bin, aesgcm)
                paras = doc.get("paragraphs", [])
                has_ts = bool(doc.get("has_ts"))
                chars = int(doc.get("chars") or sum(len(x.get("text", "")) for x in paras))
                reused += 1
            except Exception:
                # 旧 .bin 损坏则回退到正常处理
                plain_lines = p.read_text(encoding="utf-8").splitlines()
                ts_path = ts_dir / p.name
                ts_lines = ts_path.read_text(encoding="utf-8").splitlines() if ts_path.is_file() else []
                paras, has_ts, chars = process_article(plain_lines, ts_lines, corrections, counter, by_vid.get(vid))
                doc = None
        else:
            plain_lines = p.read_text(encoding="utf-8").splitlines()
            ts_path = ts_dir / p.name
            ts_lines = ts_path.read_text(encoding="utf-8").splitlines() if ts_path.is_file() else []
            paras, has_ts, chars = process_article(plain_lines, ts_lines, corrections, counter, by_vid.get(vid))
            doc = None

        if doc is None:
            doc = {
                "vid": vid,
                "title": title,
                "url": url,
                "date": date,
                "duration": duration,
                "chars": chars,
                "has_ts": has_ts,
                "paragraphs": paras,
            }
        articles.append({
            "vid": vid, "title": title, "url": url, "date": date,
            "duration": duration, "tab": tab, "chars": chars, "has_ts": has_ts,
            "doc": doc,
        })
        total_paras += len(paras)
        total_chars += chars

    if reused:
        print(f"增量：复用旧 .bin {reused} 篇，重算 {len(articles) - reused} 篇", flush=True)

    # 按 date 倒序（无日期排最后），同日期按 vid 排序保证确定性
    articles.sort(key=lambda a: (a["date"] or "", a["vid"]), reverse=True)

    data_dir.mkdir(parents=True, exist_ok=True)
    p_dir.mkdir(parents=True, exist_ok=True)
    idx_dir.mkdir(parents=True, exist_ok=True)

    config_obj = {"salt_hex": salt_hex, "iterations": ITERATIONS, "site_title": SITE_TITLE}
    (data_dir / "config.json").write_text(
        json.dumps(config_obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )

    buckets: list[dict[str, list[int]]] = [{} for _ in range(256)]
    bcache: dict[str, int] = {}
    items = []
    current_vids = set()
    t_enc0 = time.time()
    for idx, a in enumerate(articles):
        current_vids.add(a["vid"])
        items.append({
            "idx": idx,
            "vid": a["vid"],
            "title": a["title"],
            "date": a["date"],
            "tab": a["tab"],
            "duration": a["duration"],
            "chars": a["chars"],
            "url": a["url"],
            "has_ts": a["has_ts"],
        })
        # 增量：未变化篇目的 .bin 已存在且内容一致，跳过重写
        if changed_vids is None or a["vid"] in changed_vids:
            (p_dir / f"{a['vid']}.bin").write_bytes(encrypt_obj(a["doc"], salt_bytes, aesgcm))

        # 本篇 token 集合（篇内去重；按 idx 递增 append，倒排列表天然升序）
        atoks: set[str] = set()
        for para in a["doc"]["paragraphs"]:
            atoks.update(tokens_for_text(para["text"]))
        for tok in atoks:
            b = bcache.get(tok)
            if b is None:
                b = bucket_id(tok)
                bcache[tok] = b
            bd = buckets[b]
            lst = bd.get(tok)
            if lst is None:
                bd[tok] = [idx]
            else:
                lst.append(idx)
        if (idx + 1) % 200 == 0:
            print(f"  已加密 {idx + 1}/{len(articles)} 篇 ({time.time() - t_enc0:.1f}s)", flush=True)

    removed_stale = 0
    for old_bin in p_dir.glob("*.bin"):
        if old_bin.stem not in current_vids:
            old_bin.unlink()
            removed_stale += 1
    if removed_stale:
        print(f"清理过期单篇文件 {removed_stale} 个")

    short_sha = upstream_sha[:7] if upstream_sha and upstream_sha != "local-snapshot" else upstream_sha
    catalog = {
        "site_title": SITE_TITLE,
        "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source_commit": short_sha,
        "count": len(items),
        "items": items,
    }
    (data_dir / "catalog.bin").write_bytes(encrypt_obj(catalog, salt_bytes, aesgcm))

    # 256 个索引桶全部写出（含空桶 {}）
    for b in range(256):
        bucket_dict = {k: v for k, v in sorted(buckets[b].items())}
        (idx_dir / f"b{b:03d}.bin").write_bytes(encrypt_obj(bucket_dict, salt_bytes, aesgcm))

    # 复制模板（若存在）与 .nojekyll
    docs_root = ROOT / "docs"
    docs_root.mkdir(parents=True, exist_ok=True)
    for tpl in ("index.html", "read.html"):
        src = ROOT / "templates" / tpl
        if src.is_file():
            shutil.copyfile(src, docs_root / tpl)
    (docs_root / ".nojekyll").touch()

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 增量时复用的篇目不走纠错，counter 只反映本次重算篇目；累计值 = 上次累计 + 本次新增
    prev_corrections = 0
    if state_path.is_file():
        try:
            prev_corrections = int(json.loads(state_path.read_text(encoding="utf-8")).get("corrections_applied") or 0)
        except Exception:
            prev_corrections = 0
    state_obj = {
        "upstream_commit": upstream_sha,
        "corpus_file_count": len(articles),
        "corrections_applied": prev_corrections + counter[0],
        "corrections_hash": corrections_hash(),
        "built_at": now_str,
        "builder_version": BUILDER_VERSION,
    }
    if title_zh_dirty:
        tz_path.write_text(json.dumps(title_zh_map, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    print(f"标题处理：缓存命中 {title_cache_hits}，本次新翻英文标题 {title_new_trans}，已统一简体中文", flush=True)
    state_path.write_text(json.dumps(state_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    elapsed = time.time() - t_start
    dated_cnt = sum(1 for it in items if it["date"])
    idx_bytes = sum(f.stat().st_size for f in idx_dir.glob("b*.bin"))
    max_idx_kb = max((f.stat().st_size for f in idx_dir.glob("b*.bin")), default=0) / 1024
    cat_kb = (data_dir / "catalog.bin").stat().st_size / 1024
    print("=== 构建完成 ===", flush=True)
    print(f"upstream_commit: {upstream_sha}")
    print(f"篇数: {len(articles)}，段落总数: {total_paras}，平均段字数: {total_chars / max(1, total_paras):.1f}")
    print(f"专名纠错次数: {counter[0]}")
    print(f"索引桶总大小: {idx_bytes / 1024 / 1024:.2f} MB，最大桶: {max_idx_kb:.1f} KB")
    print(f"catalog.bin 大小: {cat_kb:.1f} KB")
    print(f"日期覆盖率: {dated_cnt}/{len(items)} ({dated_cnt * 100.0 / max(1, len(items)):.1f}%)")
    print(f"构建总耗时: {elapsed:.1f} 秒", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
