# -*- coding: utf-8 -*-
"""本地预生成存量英文标题的中文译文缓存 scripts/title_zh_cache.json（入 git）。

云端 Actions 增量同步时也会自动翻译未命中缓存的新英文标题并写回同一缓存；
本脚本用于一次性把存量英文标题翻全、并借助 player 接口补全被 ... 截断的原标题。
"""
from __future__ import annotations

import concurrent.futures
import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_publish_dates as fpd
from normalize_lang import localize_title, seg_needs_translation, has_cjk, t2s

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "scripts" / "title_zh_cache.json"


def needs_work(title: str) -> bool:
    if not title:
        return True
    if not has_cjk(title):
        return True
    return any(seg_needs_translation(p.strip()) for p in title.replace("｜", "|").split("|") if p.strip())


def main():
    ch = ROOT / "upstream_cache" / "repo" / "youtube_channels" / "老王来了"
    man = json.loads((ch / "_manifest.json").read_text(encoding="utf-8"))["items"]
    meta = {it["id"]: dict(it) for it in man if isinstance(it, dict) and it.get("id")}
    tov_p = ROOT / "scripts" / "title_overrides.json"
    if tov_p.is_file() and tov_p.read_text(encoding="utf-8").strip():
        for vid, info in json.loads(tov_p.read_text(encoding="utf-8")).items():
            base = meta.get(vid, {"id": vid})
            base.update({k: v for k, v in info.items() if v})
            meta[vid] = base

    plain_dir = ch / "plain"
    vids = [p.stem.split("_", 1)[-1] for p in sorted(plain_dir.glob("*.txt"))]
    cache = json.loads(OUT.read_text(encoding="utf-8")) if OUT.is_file() and OUT.read_text(encoding="utf-8").strip() else {}

    todo = [v for v in vids if needs_work(str(meta.get(v, {}).get("title") or "")) and v not in cache]
    print(f"标题总数 {len(vids)}，需中文本地化的存量标题 {sum(1 for v in vids if needs_work(str(meta.get(v, {}).get('title') or '')))}，本次待翻 {len(todo)}", flush=True)
    t0 = time.time()

    def job(vid):
        raw = str(meta.get(vid, {}).get("title") or vid)
        full_title = ""
        # 纯英文或被截断的标题，尝试拿 YouTube 完整原标题
        if not has_cjk(raw) or raw.endswith("...") or raw.endswith("…"):
            try:
                _, t, _ = fpd._fetch_player(vid)
                if t:
                    full_title = t
            except Exception:
                pass
        src = full_title or raw
        final_title, translated = localize_title(src)
        if not has_cjk(final_title):
            final_title = t2s(raw)  # 极端兜底
        return vid, final_title, src, translated

    done = 0
    ok_zh = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(job, v): v for v in todo}
        for fut in concurrent.futures.as_completed(futs):
            v = futs[fut]
            try:
                vid, zh_title, src, translated = fut.result()
                cache[vid] = zh_title
                if has_cjk(zh_title):
                    ok_zh += 1
                if done < 12:
                    print(f"  [{vid}] {src[:70]} -> {zh_title[:80]}", flush=True)
            except Exception as e:
                print(f"  [ERR {v}] {e}", flush=True)
            done += 1
            if done % 20 == 0 or done == len(todo):
                OUT.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
                print(f"  进度 {done}/{len(todo)}，耗时 {time.time()-t0:.1f}s", flush=True)

    OUT.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    print(f"完成：缓存 {len(cache)} 条，本次中文标题成功 {ok_zh}/{done}，总耗时 {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
