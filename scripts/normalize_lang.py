# -*- coding: utf-8 -*-
"""简体化与中文标题规范化工具（本地与 GitHub Actions 共用同一实现）。

- 正文与标题简体：opencc-python-reimplemented（纯 Python，云端 pip 可直接装同一版本）。
- 英文标题段翻译：Google 公开翻译接口 gtx（只翻译标题文字，不碰音视频），结果写入
  scripts/title_zh_cache.json 入 git 持久化；云端遇到新英文标题时现场翻译并写回该缓存。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

import opencc

_T2S = opencc.OpenCC("t2s")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'’\-]*")
SEG_SPLIT_RE = re.compile(r"[|｜]")

# 与 publish_dates 一致的代理约定：本机默认走 Clash，云端 Linux 默认直连
DEFAULT_PROXY = "http://127.0.0.1:4780" if sys.platform == "win32" else ""
PROXY = os.environ.get("PUBLISH_DATE_PROXY", DEFAULT_PROXY)


def t2s(text: str) -> str:
    """繁体转简体（幂等：对纯简体文本原样返回）。"""
    if not text:
        return text
    return _T2S.convert(text)


def en_word_count(seg: str) -> int:
    return len(WORD_RE.findall(seg))


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[一-鿿]", text))


def seg_needs_translation(seg: str) -> bool:
    """单段含 >=3 个英文单词视为英文句子片段（保留 H100、AI、CEO 及人名等缩写不翻）。"""
    return en_word_count(seg) >= 3


def translate_en_zh(text: str, retries: int = 3, timeout: int = 15) -> str:
    """把英文句子翻译成简体中文；失败抛异常由调用方兜底。"""
    q = urllib.parse.urlencode({
        "client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": text,
    })
    url = "https://translate.googleapis.com/translate_a/single?" + q
    proxy = PROXY.strip() if PROXY else ""
    openers = []
    if proxy:
        openers.append(urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        ))
    openers.append(urllib.request.build_opener(urllib.request.ProxyHandler({})))

    last_err = None
    for attempt in range(retries):
        for op in openers:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with op.open(req, timeout=timeout) as r:
                    data = json.loads(r.read().decode("utf-8"))
                parts = [seg[0] for seg in (data[0] or []) if seg and seg[0]]
                out = "".join(parts).strip()
                out = re.sub(r"\s*\n\s*", " ", out)
                if out:
                    return t2s(out)
            except Exception as e:
                last_err = e
        time.sleep(0.8 * (attempt + 1))
    raise last_err if last_err else RuntimeError("translate failed")


def localize_title(raw_title: str, translate_func=translate_en_zh) -> tuple[str, bool]:
    """把标题里的英文长句段翻成中文、整体转简体。

    返回 (最终标题, 是否调用了翻译)。作者原本写的中文段原样保留；若翻完后仍无任何汉字
    （如极短英文标题段），整句送翻一次确保标题一定是中文。
    """
    cleaned = re.sub(r"\s+", " ", (raw_title or "").strip())
    parts = [p.strip() for p in SEG_SPLIT_RE.split(cleaned) if p.strip()]
    if not parts:
        parts = [cleaned]

    used_translate = False
    out_parts = []
    for seg in parts:
        if seg_needs_translation(seg):
            # 去掉标题截断留下的尾部省略号再送翻，避免中文标题里残留半截英文省略号
            seg_clean = re.sub(r"(?:\.{2,}|…+)\s*$", "", seg).strip() or seg
            try:
                zh = translate_func(seg_clean)
                out_parts.append(zh if zh else seg_clean)
                used_translate = True
            except Exception:
                out_parts.append(seg_clean)
        else:
            out_parts.append(seg)

    joined = "｜".join(p for p in out_parts if p).strip()
    if not has_cjk(joined) and (cleaned or parts):
        try:
            zh = translate_func(cleaned)
            if zh and has_cjk(zh):
                joined = zh
                used_translate = True
        except Exception:
            pass
    return t2s(joined), used_translate
