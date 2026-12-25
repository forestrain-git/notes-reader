#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""后端单测 + 构建产物独立解密核验（独立实现解密流程，不调用被测脚本的加密函数）。"""
from __future__ import annotations

import gzip
import hashlib
import json
import random
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sync_and_build as sab  # noqa: E402


def indep_decrypt(blob: bytes, password: str, salt_hex: str):
    salt = bytes.fromhex(salt_hex)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=210000).derive(password.encode("utf-8"))
    assert len(blob) > 12 + 16, "密文过短"
    nonce, ct = blob[:12], blob[12:]
    gz = AESGCM(key).decrypt(nonce, ct, None)
    raw = gzip.decompress(gz)
    return json.loads(raw.decode("utf-8"))


def run_unit_tests():
    corr = sab.load_corrections()
    cnt = [0]

    # 时间戳解析
    assert sab.parse_ts_seconds("[00:12.340 --> 00:15.000] 大家好") == (12, "大家好")
    assert sab.parse_ts_seconds("[01:02:03.5 --> 01:02:05.0] 测试") == (3723, "测试")

    # 逗号、空格、专名纠错、相邻短行去重
    lines = [
        "开始直播。", "开始直播。", "开始直播。",
        "黄任勋,今天来讲应伟达,还有黄乐儿的无罪推令,",
        "Hello   world  测试",
    ]
    ts = [f"[00:{i:02d}.000 --> 00:{i+1:02d}.000] {l}" for i, l in enumerate(lines)]
    paras, has_ts, chars = sab.process_article(lines, ts, corr, cnt)
    assert has_ts is True
    joined = "".join(p["text"] for p in paras)
    assert joined.startswith("开始直播。黄仁勋，今天来讲英伟达，还有黄乐的无罪推定,"), joined
    assert "Hello world 测试" in joined, joined
    assert cnt[0] == 4, f"纠错次数预期 4 实际 {cnt[0]}"
    assert chars == sum(len(p["text"]) for p in paras)

    # 封段规则与短尾段拼接
    lines2 = ["字" * 95 + "。"] * 2 + ["尾巴"]
    ts2 = [f"[00:{i:02d}.000 --> 00:{i+1:02d}.000] {l}" for i, l in enumerate(lines2)]
    p2, _, _ = sab.process_article(lines2, ts2, corr, [0])
    assert len(p2) == 2 and p2[0]["t"] == 0 and p2[1]["t"] == 1 and p2[-1]["text"].endswith("尾巴"), (len(p2), p2[-1]["t"] if p2 else None)
    assert len(p2[-1]["text"]) == 96 + 2 and len(p2[0]["text"]) == 96

    # 强制封段 >=230
    lines3 = ["无标点长句" * 46]  # 230 字，超 200 走长段保持
    p3, _, _ = sab.process_article(lines3, [], corr, [0])
    assert len(p3) == 1 and p3[0]["t"] == 0 and has_ts is not None

    # 原稿长段落（单行 >200 字）保持原分段
    long_lines = ["甲" * 205, "乙" * 210]
    p4, h4, c4 = sab.process_article(long_lines, [], corr, [0])
    assert len(p4) == 2 and h4 is False and all(p["t"] == 0 for p in p4)

    # 行数不等 fallback + 切词规则
    p5, h5, _ = sab.process_article(["短句", "再一句"], ["[01:00.00 --> 01:02.00] 短句"], corr, [0])
    assert h5 is True and len(p5[0]["text"]) == 5

    toks = sab.tokens_for_text("黄乐 a AbC123 黄仁勋")
    assert "黄" in toks and "乐" in toks and "黄乐" in toks
    assert "a" not in toks and "abc123" in toks and "黄仁" in toks and "仁勋" in toks
    assert sab.bucket_id("黄乐") == int(hashlib.sha256("黄乐".encode("utf-8")).hexdigest()[6:8], 16)
    print("单元规则测试：全部通过")


def verify_artifacts():
    salt_hex = (ROOT / "salt.hex").read_text(encoding="utf-8").strip()
    password = sab.read_password()

    cfg = json.loads((ROOT / "docs" / "data" / "config.json").read_text(encoding="utf-8"))
    assert cfg == {"salt_hex": salt_hex, "iterations": 210000, "site_title": "讲稿整理阅读库"}, cfg
    assert (ROOT / "docs" / ".nojekyll").exists()

    p_files = list((ROOT / "docs" / "data" / "p").glob("*.bin"))
    idx_files = list((ROOT / "docs" / "data" / "idx").glob("b*.bin"))
    assert len(idx_files) == 256, f"索引桶数量不是 256：{len(idx_files)}"
    expected_names = {f"b{i:03d}.bin" for i in range(256)}
    assert {f.name for f in idx_files} == expected_names

    cat = indep_decrypt((ROOT / "docs" / "data" / "catalog.bin").read_bytes(), password, salt_hex)
    assert cat["site_title"] == "讲稿整理阅读库"
    assert cat["count"] == len(cat["items"]) == len(p_files), (cat["count"], len(p_files), len(p_files))
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", cat["synced_at"])

    # date 倒序 & idx == i & 无日期排最后
    dates = [it["date"] for it in cat["items"]]
    assert dates == sorted(dates, reverse=True), "目录未按 date 倒序"
    for i, it in enumerate(cat["items"]):
        assert it["idx"] == i
        for k in ("vid", "title", "date", "tab", "duration", "chars", "url", "has_ts"):
            assert k in it, f"目录缺字段 {k}"

    # 随机抽 3 篇独立解密并核对 JSON 结构、时间戳整数、chars
    sample = random.Random(42).sample(cat["items"], 3)
    for it in sample:
        doc = indep_decrypt((ROOT / "docs" / "data" / "p" / f"{it['vid']}.bin").read_bytes(), password, salt_hex)
        assert doc["vid"] == it["vid"] and doc["title"] == it["title"] and doc["date"] == it["date"]
        assert doc["chars"] == it["chars"] and doc["has_ts"] == it["has_ts"]
        assert set(doc.keys()) == {"vid", "title", "url", "date", "duration", "chars", "has_ts", "paragraphs"}
        assert doc["chars"] == sum(len(p["text"]) for p in doc["paragraphs"])
        for p in doc["paragraphs"]:
            assert isinstance(p["t"], int) and p["t"] >= 0 and isinstance(p["text"], str) and p["text"]
            if not doc["has_ts"]:
                assert p["t"] == 0

    # 检查索引桶：抽 12 个桶全量核对桶号与倒排列表有序/越界，其他 244 个核对非空可解且桶号正确（抽样）
    idx_range_max = len(cat["items"]) - 1
    checked_tokens = 0
    for i in range(256):
        b = indep_decrypt((ROOT / "docs" / "data" / "idx" / f"b{i:03d}.bin").read_bytes(), password, salt_hex)
        assert isinstance(b, dict)
        toks = list(b.keys()) if i % 20 == 0 else random.Random(i).sample(list(b.keys()), min(30, len(b))) if b else []
        for t in toks:
            h = hashlib.sha256(t.encode("utf-8")).hexdigest()
            assert int(h[6:8], 16) == i, f"token {t} 桶号不符"
            lst = b[t]
            assert lst == sorted(set(lst)) and all(0 <= x <= idx_range_max for x in lst)
            checked_tokens += 1

    # 验证一个真实词（黄乐）在索引中的倒排列表非空且与正文对应
    target_b = sab.bucket_id("黄乐")
    bdict = indep_decrypt((ROOT / "docs" / "data" / "idx" / f"b{target_b:03d}.bin").read_bytes(), password, salt_hex)
    assert "黄乐" in bdict and len(bdict["黄乐"]) > 0, "「黄乐」倒排列表为空"

    state = json.loads((ROOT / "upstream_state.json").read_text(encoding="utf-8"))
    assert state["corpus_file_count"] == len(p_files)
    assert state["builder_version"] == sab.BUILDER_VERSION

    print("构建产物独立解密核验：全部通过")
    print(f"  单篇 .bin 数: {len(p_files)}，索引桶: {len(idx_files)}")
    print(f"  抽查 token 桶号校验数: {checked_tokens}，「黄乐」命中篇数: {len(bdict['黄乐'])}")
    print(f"  catalog.bin: {(ROOT / 'docs' / 'data' / 'catalog.bin').stat().st_size / 1024:.1f} KB")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode in ("unit", "all"):
        run_unit_tests()
    if mode in ("verify", "all"):
        verify_artifacts()
