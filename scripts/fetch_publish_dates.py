# -*- coding: utf-8 -*-
"""拉取 YouTube 视频的真实发布日期（publishDate），缓存到 scripts/publish_dates.json。

只读取公开元数据（Innertube player / next 接口的日期与标题字段），不下载音视频、不做语音转文字。
结果入 git 作为静态缓存：本机首次批量拉全量，云端 Actions 每次同步只增量补查新出现的 vid。

同时把 _manifest.json 未收录篇目的真实标题/时长写入 scripts/title_overrides.json（入 git）。

用法：
    python -X utf8 scripts/fetch_publish_dates.py                 # 补查所有缺失日期
    python -X utf8 scripts/fetch_publish_dates.py --vids a,b,c    # 只查指定 vid
"""
import argparse
import concurrent.futures
import datetime
import gzip
import json
import os
import pathlib
import re
import sys
import time
import urllib.request
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "scripts" / "publish_dates.json"
TITLE_OUT_PATH = ROOT / "scripts" / "title_overrides.json"
DEFAULT_PROXY = "http://127.0.0.1:4780" if sys.platform == "win32" else ""
PROXY = os.environ.get("PUBLISH_DATE_PROXY", DEFAULT_PROXY)

INNERTUBE_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
CLIENT_CTX = {
    "client": {
        "clientName": "WEB",
        "clientVersion": "2.20241201.00.00",
        "hl": "zh-CN",
        "gl": "US",
    }
}
CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
TITLE_RE = re.compile(r'"title"\s*:\s*\{\s*"runs"\s*:\s*\[\s*\{\s*"text"\s*:\s*"([^"]+)"')
PRIMARY_OBJ_RE = re.compile(r'"videoPrimaryInfoRenderer"\s*:\s*\{')
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _open_post(endpoint: str, vid: str, timeout: int = 12):
    body = json.dumps({"context": CLIENT_CTX, "videoId": vid}).encode("utf-8")
    proxy = PROXY.strip() if PROXY else ""
    openers = []
    if proxy:
        openers.append(urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        ))
    openers.append(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    last_err = None
    for op in openers:
        req = urllib.request.Request(
            f"https://www.youtube.com/youtubei/v1/{endpoint}?key={INNERTUBE_KEY}",
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"},
        )
        try:
            return op.open(req, timeout=timeout)
        except Exception as e:
            last_err = e
    raise last_err if last_err else RuntimeError("request failed")


def _fetch_player(vid: str) -> tuple[str, str, int]:
    """用轻量 player 接口取 ISO 日期、标题、时长（响应 gzip 后约 7KB）。"""
    with _open_post("player", vid, timeout=12) as r:
        raw = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip" or (raw[:2] == b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    d = json.loads(raw.decode("utf-8"))
    mf = (d.get("microformat") or {}).get("playerMicroformatRenderer") or {}
    iso = (mf.get("publishDate") or mf.get("uploadDate") or "")[:10]
    if iso and ISO_DATE_RE.match(iso):
        datetime.date.fromisoformat(iso)
    else:
        iso = ""
    vd = d.get("videoDetails") or {}
    title = str(vd.get("title") or "")
    try:
        dur = int(vd.get("lengthSeconds") or 0)
    except Exception:
        dur = 0
    return iso, title, dur


def _fetch_next_stream(vid: str) -> tuple[str, str]:
    """流式读取 next 响应开头片段，在 videoPrimaryInfoRenderer 后搜日期与标题，拿到即断开。"""
    with _open_post("next", vid, timeout=15) as r:
        enc = (r.headers.get("Content-Encoding") or "").lower()
        d = zlib.decompressobj(16 + zlib.MAX_WBITS) if enc == "gzip" else None
        txt_parts = []
        n_wire = 0
        s = ""
        while n_wire < 320000:
            b = r.read(32768)
            if not b:
                break
            n_wire += len(b)
            piece = d.decompress(b) if d is not None else b
            txt_parts.append(piece.decode("utf-8", errors="ignore"))
            s = "".join(txt_parts)
            pm = PRIMARY_OBJ_RE.search(s)
            if pm and CN_DATE_RE.search(s[pm.start():pm.start() + 60000]):
                break
    pm = PRIMARY_OBJ_RE.search(s)
    date_str = ""
    title = ""
    if pm:
        seg = s[pm.start():pm.start() + 60000]
        m = CN_DATE_RE.search(seg)
        if m:
            y, mo, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
            date_str = datetime.date(y, mo, day).isoformat()
        tm = TITLE_RE.search(seg[:15000])
        if tm:
            try:
                title = json.loads('"' + tm.group(1) + '"')
            except Exception:
                title = tm.group(1)
    return date_str, title


def fetch_one(vid: str, retries: int = 2) -> tuple[str, str, int]:
    """返回 (YYYY-MM-DD 或 '', 标题或 '', 时长秒)。"""
    for attempt in range(retries + 1):
        date_str, title, dur = "", "", 0
        try:
            date_str, title, dur = _fetch_player(vid)
            if date_str and title:
                return date_str, title, dur
        except Exception:
            pass
        try:
            d2, t2 = _fetch_next_stream(vid)
            if d2:
                date_str = d2
            if not title and t2:
                title = t2
            if date_str:
                return date_str, title, dur
        except Exception:
            pass
        time.sleep(0.5 * (attempt + 1))
    return date_str, title, dur


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vids", default="", help="逗号分隔 vid 列表，默认补查 plain/ 下全部缺失项")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    cache = {}
    if OUT_PATH.is_file():
        try:
            cache = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    titles = {}
    if TITLE_OUT_PATH.is_file():
        try:
            titles = json.loads(TITLE_OUT_PATH.read_text(encoding="utf-8"))
        except Exception:
            titles = {}

    manifest_map = {}
    mp = ROOT / "upstream_cache" / "repo" / "youtube_channels" / "老王来了" / "_manifest.json"
    if mp.is_file():
        try:
            mdata = json.loads(mp.read_text(encoding="utf-8"))
            for it in mdata.get("items", []) or []:
                if isinstance(it, dict) and it.get("id"):
                    manifest_map[it["id"]] = it
        except Exception:
            pass

    if args.vids.strip():
        targets = [v.strip() for v in args.vids.split(",") if v.strip()]
    else:
        plain_dir = ROOT / "upstream_cache" / "repo" / "youtube_channels" / "老王来了" / "plain"
        vids = [p.stem.split("_", 1)[-1] for p in sorted(plain_dir.glob("*.txt"))]
        targets = [v for v in vids if not cache.get(v)]

    print(f"待查询 {len(targets)} 个视频发布日期（已有缓存 {len(cache)} 条）...", flush=True)
    t0 = time.time()
    ok, fail = 0, []
    done_n = 0

    def persist():
        OUT_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        TITLE_OUT_PATH.write_text(json.dumps(titles, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, v): v for v in targets}
        for fut in concurrent.futures.as_completed(futs):
            v = futs[fut]
            try:
                val, title, dur = fut.result()
            except Exception:
                val, title, dur = "", "", 0
            if val:
                cache[v] = val
                ok += 1
            else:
                fail.append(v)
            if title and (v not in manifest_map or not manifest_map[v].get("title")):
                titles[v] = {"title": title, "duration": dur}
            done_n += 1
            if done_n % 50 == 0 or done_n == len(targets):
                print(f"  进度 {done_n}/{len(targets)}：成功 {ok}，失败 {len(fail)}，耗时 {time.time() - t0:.1f}s", flush=True)
                persist()

    persist()
    print(f"完成：本次成功 {ok}，失败 {len(fail)}，缓存总计 {len(cache)} 条，标题补充 {len(titles)} 条，总耗时 {time.time() - t0:.1f}s", flush=True)
    if fail:
        print("失败 vid 示例：", fail[:20], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
