# -*- coding: utf-8 -*-
"""955 篇真实数据的全量联调与手机端验收（独立解密 ground truth + WebBridge 真浏览器）。

绝不打印或落盘密码明文；截图写入 upstream_cache/qc_shots/（已 gitignore）。
收尾必关临时 127.0.0.1 HTTP 服务并还原 CDP 设备/焦点模拟。
"""
import base64
import collections
import functools
import gzip
import hashlib
import http.server
import json
import pathlib
import re
import threading
import time
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SHOT_DIR = ROOT / "upstream_cache" / "qc_shots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

SESSION = "dlw-full-qc"
WB_URL = "http://127.0.0.1:10086/command"


def read_password() -> str:
    for line in (ROOT / ".env.local").read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line.startswith("READER_PASSWORD="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise SystemExit("未找到 .env.local 密码")


def decrypt_bin(path: pathlib.Path, key: bytes):
    b = path.read_bytes()
    gz = AESGCM(key).decrypt(b[:12], b[12:], None)
    return json.loads(gzip.decompress(gz).decode("utf-8"))


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        # 模拟 GitHub Pages 子路径 https://user.github.io/notes-reader/
        if path.startswith("/notes-reader/"):
            path = path[len("/notes-reader"):]
        elif path == "/notes-reader":
            path = "/"
        return super().translate_path(path)

    def log_message(self, *args):
        pass


class Browser:
    def __init__(self, base_url: str):
        self.base_url = base_url
        self.last_url = base_url + "/index.html"

    def call(self, action, args=None, retries=5):
        args = args or {}
        payload = json.dumps({"action": action, "args": args, "session": SESSION}).encode("utf-8")
        last_err = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(WB_URL, data=payload, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=45) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if data.get("ok"):
                    return data.get("data")
                last_err = RuntimeError(str(data.get("error", {}))[:200])
            except Exception as e:
                last_err = RuntimeError(f"{type(e).__name__} on {action}: {str(e)[:100]}")
            time.sleep(0.6 + attempt * 0.3)
        raise last_err

    def navigate(self, url, new_tab=False):
        self.last_url = url
        self.call("navigate", {
            "url": url, "newTab": new_tab,
            **({"group_title": "讲稿库全量验收"} if new_tab else {})
        })
        self.wait_js('document.readyState === "complete"', timeout=15)
        return True

    def js(self, expr):
        res = self.call("evaluate", {"code": "(async () => { return (" + expr + "); })()"})
        if isinstance(res, dict) and "value" in res:
            return res["value"]
        return res

    def js_block(self, body):
        res = self.call("evaluate", {"code": "(async () => { " + body + " })()"})
        if isinstance(res, dict) and "value" in res:
            return res["value"]
        return res

    def wait_js(self, cond_expr, timeout=20, interval=0.25):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                last = self.js(cond_expr)
                if last:
                    return last
            except Exception:
                pass
            time.sleep(interval)
        raise AssertionError(f"等待超时: {cond_expr} (last={last})")

    def cdp(self, method, params=None):
        return self.call("cdp", {"method": method, "params": params or {}})


def check(cond, msg):
    if not cond:
        raise AssertionError("FAIL: " + msg)
    print("PASS:", msg, flush=True)


def main():
    t0 = time.time()
    password = read_password()
    cfg = json.loads((DOCS / "data" / "config.json").read_text(encoding="utf-8"))
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(cfg["salt_hex"]), iterations=cfg["iterations"])
    key = kdf.derive(password.encode("utf-8"))

    cat = decrypt_bin(DOCS / "data" / "catalog.bin", key)
    count = cat["count"]
    items = cat["items"]
    check(count == len(items), f"目录解密成功共 {count} 篇")

    # Python 独立 ground truth：解开全部单篇，检查 date / title 完整性并统计子串包含集合
    t_dec = time.time()
    hl_idxs, hl_mh_idxs, ywd_idxs = set(), set(), set()
    dates = collections.Counter()
    vid_titles = {}
    target_vid = None
    target_hl_count = 0
    for it in items:
        doc = decrypt_bin(DOCS / "data" / "p" / f"{it['vid']}.bin", key)
        txt = "\n".join(p["text"] for p in doc["paragraphs"])
        dates[it["date"][:7] if it["date"] else ""] += 1
        vid_titles[it["vid"]] = it["title"]
        has_hl = "黄乐" in txt
        if has_hl:
            hl_idxs.add(it["idx"])
        if has_hl and "幕后" in txt:
            hl_mh_idxs.add(it["idx"])
        if "英伟达" in txt:
            ywd_idxs.add(it["idx"])
        if has_hl and it["has_ts"] and it["date"] and target_vid is None:
            # 选一个「黄乐」出现次数较多的当目标，保证高亮明显
            c = txt.count("黄乐")
            if c >= 3:
                target_vid = it["vid"]
                target_hl_count = c
    exp_hl = len(hl_idxs)
    exp_hl_mh = len(hl_mh_idxs)
    exp_ywd = len(ywd_idxs)
    months_nonempty = {k: v for k, v in dates.items() if k}
    sample_month = sorted(months_nonempty.items(), key=lambda kv: (-kv[1], kv[0]))[0]
    check(len([d for d in dates if d]) > 1 and "" not in dates, f"全部 {count} 篇均有日期，覆盖 {len(months_nonempty)} 个月份（样例月 {sample_month}）")
    title_vid_cnt = sum(1 for it in items if it["title"] == it["vid"] or not it["title"])
    check(title_vid_cnt <= 10, f"标题非 vid 占位（title==vid 的篇数 = {title_vid_cnt}）")
    print(f"Python ground truth：黄乐={exp_hl}，黄乐&幕后={exp_hl_mh}，英伟达={exp_ywd}，target={target_vid}（黄乐×{target_hl_count}），解密统计耗时 {time.time() - t_dec:.1f}s", flush=True)

    handler = functools.partial(QuietHandler, directory=str(DOCS))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}/notes-reader"
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    br = Browser(base)
    summary = {}
    try:
        br.navigate(base + "/index.html", new_tab=True)
        br.cdp("Page.addScriptToEvaluateOnNewDocument", {
            "source": 'window.__qcErrors = window.__qcErrors || [];'
                      'window.addEventListener("error", e => window.__qcErrors.push(String(e.message || e)));'
                      'window.addEventListener("unhandledrejection", e => window.__qcErrors.push("rej:" + String(e.reason)));'
        })
        br.js_block("localStorage.clear(); sessionStorage.clear(); return true;")
        br.navigate(base + "/index.html")
        br.wait_js('!document.getElementById("gateView").hidden')

        # 1. 密码页零泄露（连 catalog.bin 都不拉）
        leak = br.js_block(
            'const html = document.documentElement.innerHTML;'
            'const bad = ["黄仁勋", "黄乐", "老王", "川普"].filter(s => html.includes(s));'
            'const catFetched = performance.getEntriesByType("resource").some(e => e.name.includes("catalog.bin"));'
            'return {title: document.title, bad, catFetched, appHidden: document.getElementById("appView").hidden};'
        )
        check(leak["title"] == "讲稿整理阅读库" and not leak["bad"] and not leak["catFetched"] and leak["appHidden"],
              f"密码门零泄露（title={leak['title']}，泄露词={leak['bad']}，提前拉目录={leak['catFetched']}）")
        ext = br.js('performance.getEntriesByType("resource").map(e => e.name).filter(u => !u.startsWith(location.origin))')
        check(ext == [], f"密码页零外部资源请求（{ext}）")

        # 2. 错密码拦截
        br.js_block('document.getElementById("pwInput").value = ' + json.dumps(password + "WRONG") + '; document.getElementById("pwForm").requestSubmit(); return true;')
        br.wait_js('document.getElementById("gateMsg").textContent.includes("密码不正确")')
        check(br.js('document.getElementById("gateView").hidden') is False, "错密码被拦截并给出「密码不正确」提示")

        # 3. 正确密码解锁 + 首批 50 分页
        br.js_block(
            'document.getElementById("pwInput").value = ' + json.dumps(password) + ';'
            'document.getElementById("rememberChk").checked = true;'
            'document.getElementById("pwForm").requestSubmit(); return true;'
        )
        br.wait_js('!document.getElementById("appView").hidden', timeout=20)
        g0 = br.js_block(
            'return {cards: document.querySelectorAll("#catalogList .card").length,'
            'meta: document.getElementById("catalogMeta").textContent,'
            'info: document.getElementById("infoBar").textContent,'
            'moreHidden: document.getElementById("loadMoreBtn").hidden,'
            'months: Array.from(document.getElementById("monthFilter").options).map(o => o.value)};'
        )
        check(g0["cards"] == 50 and not g0["moreHidden"] and f"共 {count} 篇" in g0["meta"], f"解锁后首批分页 50 张卡、总数 {count} 正确（meta={g0['meta']}）")
        check(sample_month[0] in g0["months"], f"月份下拉含真实月份 {sample_month[0]}")

        br.js_block('document.getElementById("loadMoreBtn").click(); return true;')
        c2 = br.js('document.querySelectorAll("#catalogList .card").length')
        check(c2 == 100, f"点击「加载更多」后卡片数 50 → {c2}")

        # 4. 月份筛选 + 类型筛选
        br.js_block(
            'const m = document.getElementById("monthFilter"); m.value = ' + json.dumps(sample_month[0]) + '; m.dispatchEvent(new Event("change")); return true;'
        )
        m_meta = br.js('document.getElementById("catalogMeta").textContent')
        m_expect_cards = min(50, sample_month[1])
        m_cards = br.js('document.querySelectorAll("#catalogList .card").length')
        check(f"共 {sample_month[1]} 篇" in m_meta and m_cards == m_expect_cards,
              f"按月份 {sample_month[0]} 筛选出 {sample_month[1]} 篇（实际渲染 {m_cards} 张卡，文案「{m_meta}」）")
        # 恢复全部月份
        br.js_block('const m = document.getElementById("monthFilter"); m.value = "all"; m.dispatchEvent(new Event("change")); return true;')
        check(br.js('document.querySelectorAll("#catalogList .card").length') == 50, "恢复全部月份后回到首批 50 篇")

        # 5. 全站搜索：与 Python ground truth 精确比对
        def search_and_verify(q, exp):
            br.js_block('const i = document.getElementById("searchInput"); i.value = ' + json.dumps(q) + '; document.getElementById("searchBtn").click(); return true;')
            br.wait_js(
                'document.getElementById("searchResultCount").textContent.startsWith("共找到 ") || document.getElementById("searchResultCount").textContent === "检索失败"',
                timeout=30,
            )
            txt = br.js('document.getElementById("searchResultCount").textContent')
            m = re.search(r"共找到 (\d+) 篇", txt)
            got = int(m.group(1)) if m else -1
            check(got == exp, f"全站搜「{q}」前端命中 {got} == Python ground truth {exp}")
            cards_n = br.js('document.querySelectorAll("#searchList .card").length')
            check(cards_n == exp, f"结果卡片渲染 {cards_n} == {exp}")
            if exp > 0:
                want_snips = min(15, exp)
                br.wait_js(f'document.querySelectorAll("#searchList .snippet:not([hidden])").length === {want_snips}', timeout=25)
                marks = br.js('document.querySelectorAll("#searchList .snippet mark").length')
                check(marks > 0, f"前 {want_snips} 篇摘要全部加载完成且含高亮（mark 共 {marks} 处）")
            return got

        summary["search_hl"] = search_and_verify("黄乐", exp_hl)
        summary["search_hl_mh"] = search_and_verify("黄乐 幕后", exp_hl_mh)
        summary["search_ywd"] = search_and_verify("英伟达", exp_ywd)
        search_and_verify("火星人zzq", 0)

        # 6. 从「黄乐」搜索点第一篇免密进 read 并自动高亮
        search_and_verify("黄乐", exp_hl)
        first_vid = br.js('document.querySelector("#searchList .card").getAttribute("data-vid")')
        br.js_block('document.querySelector("#searchList .card").click(); return true;')
        br.wait_js('location.pathname.endsWith("/read.html") && !document.getElementById("articleView").hidden', timeout=25)
        r_info = br.js_block(
            'return {url: location.href, title: document.getElementById("artTitle").textContent,'
            'ps: document.querySelectorAll("#articleBody p").length,'
            'gateHidden: document.getElementById("gateView").hidden,'
            'marks: document.querySelectorAll("#articleBody mark.search-hit").length,'
            'metaText: document.body.innerText.slice(0, 800),'
            'ts0: getComputedStyle(document.querySelector(".ts-chip")).display};'
        )
        check(r_info["gateHidden"], "read.html 免密进入时密码门处于隐藏状态")
        check("q=" in r_info["url"] and r_info["ps"] > 0 and r_info["marks"] > 0 and r_info["title"] != first_vid,
              f"点搜索结果免密进 read 并自动高亮（vid={first_vid}，段落 {r_info['ps']}，高亮 {r_info['marks']} 处，标题「{r_info['title'][:20]}…」）")
        check("发布日期" in r_info["metaText"], "单篇页 meta 使用「发布日期」标签")

        # 时间点开关与原片 t= 跳转链接
        br.js_block('document.getElementById("toggleTs").click(); return true;')
        ts1 = br.js_block('const a = document.querySelector(".ts-chip"); return {disp: getComputedStyle(a).display, href: a.href};')
        check(ts1["disp"] != "none" and "youtube.com" in ts1["href"] and ("&t=" in ts1["href"] or "?t=" in ts1["href"]),
              f"时间点开启可见且指向原片对应秒数（{ts1['href'][:80]}…）")
        br.js_block('document.getElementById("toggleTs").click(); return true;')

        # 7. 退出清 storage → 回密码门 → 直接开 read.html 无 key 弹密码框
        br.js_block('document.getElementById("logoutBtn").click(); return true;')
        br.wait_js('location.pathname.endsWith("/index.html") || !document.getElementById("gateView").hidden', timeout=10)
        # 兼容 logout 留在当前页或跳 index 两种情况
        cur_is_read = br.js('location.pathname.endsWith("/read.html")')
        if cur_is_read:
            br.navigate(base + "/index.html")
        br.wait_js('!document.getElementById("gateView").hidden', timeout=10)
        cleared = br.js_block('return !localStorage.getItem("dlw_reader_key_jwk") && !sessionStorage.getItem("dlw_reader_key_jwk");')
        check(cleared, "退出后 localStorage / sessionStorage 密钥均已清除，回到密码门")

        # 8. 390px 手机模拟：目录、搜索结果、read 三视图无横向溢出 + 截图
        br.cdp("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
        time.sleep(0.5)
        # 目录截图前滚到顶部
        br.js_block("window.scrollTo(0,0); return true;")
        time.sleep(0.3)
        sw1 = br.js_block("return {sw: document.documentElement.scrollWidth, iw: window.innerWidth};")
        check(sw1["sw"] <= sw1["iw"], f"390px 密码门无横向溢出（{sw1}）")
        br.js_block(
            'document.getElementById("pwInput").value = ' + json.dumps(password) + ';'
            'document.getElementById("rememberChk").checked = true;'
            'document.getElementById("pwForm").requestSubmit(); return true;'
        )
        br.wait_js('!document.getElementById("appView").hidden', timeout=20)
        sw2 = br.js_block("return {sw: document.documentElement.scrollWidth, iw: window.innerWidth};")
        check(sw2["sw"] <= sw2["iw"], f"390px 目录页无横向溢出（{sw2}）")
        br.call("screenshot", {"format": "png", "path": str(SHOT_DIR / "full_qc_index_390.png")})

        br.js_block('const i = document.getElementById("searchInput"); i.value = "黄乐"; document.getElementById("searchBtn").click(); return true;')
        br.wait_js('document.getElementById("searchResultCount").textContent === "共找到 ' + str(exp_hl) + ' 篇相关讲稿"', timeout=30)
        br.wait_js('document.querySelectorAll("#searchList .snippet:not([hidden])").length > 0', timeout=25)
        sw3 = br.js_block("return {sw: document.documentElement.scrollWidth, iw: window.innerWidth};")
        check(sw3["sw"] <= sw3["iw"], f"390px 全站搜索结果页（{exp_hl} 条卡片）无横向溢出（{sw3}）")
        br.js_block("window.scrollTo(0,0); return true;")
        time.sleep(0.3)
        br.call("screenshot", {"format": "png", "path": str(SHOT_DIR / "full_qc_search_390.png")})

        # 点第一条进 read（390px 下带 q 高亮）
        br.js_block('document.querySelector("#searchList .card").click(); return true;')
        br.wait_js('location.pathname.endsWith("/read.html") && !document.getElementById("articleView").hidden', timeout=20)
        br.js_block('document.documentElement.style.scrollBehavior = "auto"; window.scrollTo(0, 0); return true;')
        time.sleep(0.5)
        sw4 = br.js_block("return {sw: document.documentElement.scrollWidth, iw: window.innerWidth, fs: getComputedStyle(document.documentElement).getPropertyValue('--font-size').trim(), marks: document.querySelectorAll('.search-hit').length};")
        check(sw4["sw"] <= sw4["iw"] and sw4["marks"] > 0, f"390px 阅读页带高亮无横向溢出（{sw4}）")
        br.call("screenshot", {"format": "png", "path": str(SHOT_DIR / "full_qc_read_390.png")})

        errs = br.js("window.__qcErrors || []")
        summary["runtime_errors"] = errs
        check(errs == [], f"全程 window error / unhandledrejection 为 0（实际 {len(errs)} 条：{errs[:3]}）")

        summary.update({"count": count, "exp_hl": exp_hl, "exp_hl_mh": exp_hl_mh, "exp_ywd": exp_ywd, "sample_month": sample_month})
        (ROOT / "upstream_cache" / "full_qc_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"ALL FULL QC PASSED in {time.time() - t0:.1f}s", flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    finally:
        try:
            br.cdp("Emulation.clearDeviceMetricsOverride")
        except Exception as e:
            print("clearDeviceMetricsOverride warn:", e)
        try:
            br.cdp("Emulation.setFocusEmulationEnabled", {"enabled": False})
        except Exception as e:
            print("setFocusEmulationEnabled warn:", e)
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        print("HTTP server closed, thread alive =", t.is_alive(), flush=True)


if __name__ == "__main__":
    main()
