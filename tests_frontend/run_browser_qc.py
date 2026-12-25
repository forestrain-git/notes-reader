# -*- coding: utf-8 -*-
"""用自造加密 fixture + Kimi WebBridge 在真实浏览器里实测 index.html / read.html。
绝不打印或落盘密码；收尾必关临时 HTTP 服务并还原 CDP 模拟。
"""
import functools
import http.server
import json
import pathlib
import threading
import time
import urllib.request
import urllib.error

from make_fixtures import ROOT, TESTS_DIR, SITE_DIR, read_password

SESSION = 'dlw-frontend-qc'
WB_URL = 'http://127.0.0.1:10086/command'
SHOT_INDEX = TESTS_DIR / 'mobile_index_390.png'
SHOT_READ = TESTS_DIR / 'mobile_read_390.png'


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class WBError(RuntimeError):
    pass


class Browser:
    def __init__(self, base_url):
        self.base_url = base_url
        self.last_url = base_url + '/index.html'

    def call(self, action, args=None, retries=6):
        args = args or {}
        payload = json.dumps({'action': action, 'args': args, 'session': SESSION}).encode('utf-8')
        last_err = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(
                    WB_URL, data=payload, headers={'Content-Type': 'application/json'}
                )
                with urllib.request.urlopen(req, timeout=40) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                if data.get('ok'):
                    return data.get('data')
                last_err = WBError(str(data.get('error', {}))[:200])
            except urllib.error.HTTPError as e:
                last_err = WBError(f'HTTP {e.code} on {action}')
            except Exception as e:
                last_err = WBError(f'{type(e).__name__} on {action}')
            time.sleep(0.8 + attempt * 0.3)
            # 502 等桥接失联场景：按指引先 navigate 再重试
            if action not in ('navigate',) and attempt in (1, 3):
                try:
                    self.call('navigate', {'url': self.last_url, 'newTab': False}, retries=1)
                except Exception:
                    pass
        raise last_err or WBError('unknown wb error')

    def navigate(self, url, new_tab=False):
        self.last_url = url
        res = self.call('navigate', {
            'url': url, 'newTab': new_tab,
            **({'group_title': '讲稿库前端质检'} if new_tab else {})
        })
        self.wait_js('document.readyState === "complete"', timeout=15)
        return res

    def js(self, expr, label=''):
        """在页面里执行表达式并返回 value（支持 Promise）。"""
        code = '(async () => { return (' + expr + '); })()'
        res = self.call('evaluate', {'code': code})
        if isinstance(res, dict) and 'value' in res:
            return res['value']
        return res

    def js_block(self, body, label=''):
        code = '(async () => { ' + body + ' })()'
        res = self.call('evaluate', {'code': code})
        if isinstance(res, dict) and 'value' in res:
            return res['value']
        return res

    def wait_js(self, cond_expr, timeout=15, interval=0.25):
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
        raise AssertionError(f'等待超时: {cond_expr} (last={last})')

    def cdp(self, method, params=None):
        return self.call('cdp', {'method': method, 'params': params or {}})


def check(cond, msg):
    if not cond:
        raise AssertionError('FAIL: ' + msg)
    print('PASS:', msg, flush=True)


def main():
    password = read_password()  # 只在内存里持有，绝不写入磁盘或日志
    expected = json.loads((TESTS_DIR / 'expected.json').read_text(encoding='utf-8'))
    handler = functools.partial(QuietHandler, directory=str(SITE_DIR))
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
    server.daemon_threads = True
    port = server.server_address[1]
    base = f'http://127.0.0.1:{port}'
    t = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.2}, daemon=True)
    t.start()
    print('HTTP server listening on', base, flush=True)

    br = Browser(base)
    summary = {}
    try:
        # 0. 打开首页并注入全程错误监听（含新文档注入以捕获加载期异常）
        br.navigate(base + '/index.html', new_tab=True)
        try:
            br.cdp('Page.addScriptToEvaluateOnNewDocument', {
                'source': (
                    'window.__qcErrors = window.__qcErrors || [];'
                    'window.addEventListener("error", e => window.__qcErrors.push(String(e.message || e)));'
                    'window.addEventListener("unhandledrejection", e => window.__qcErrors.push("rej:" + String(e.reason)));'
                )
            })
        except Exception as e:
            print('addScriptToEvaluateOnNewDocument not available, fallback runtime hook:', e)

        # 清空存储后重载，确保从干净密码门开始
        br.js_block('localStorage.clear(); sessionStorage.clear(); return true;')
        br.navigate(base + '/index.html')
        br.wait_js('!document.getElementById("gateView").hidden')

        # 1. 未解锁防泄露
        leak = br.js_block(
            'const html = document.documentElement.innerHTML;'
            'const bad = ' + json.dumps(expected['forbidden_before_unlock']) + '.filter(s => html.includes(s));'
            'return {title: document.title, bad, appHidden: document.getElementById("appView").hidden};'
        )
        check(leak['title'] == '讲稿整理阅读库', f'密码页 title 正确: {leak["title"]}')
        check(not leak['bad'] and leak['appHidden'], f'未解锁页面不含测试标题/关键词（泄露项={leak["bad"]}）')
        ext = br.js('performance.getEntriesByType("resource").map(e => e.name).filter(u => !u.startsWith(location.origin))')
        check(ext == [], f'零外部资源请求（外部资源={ext}）')

        # 2. 错密码提示
        br.js_block(
            'document.getElementById("pwInput").value = ' + json.dumps(password + 'WRONG_SUFFIX') + ';'
            'document.getElementById("pwForm").requestSubmit(); return true;'
        )
        br.wait_js('document.getElementById("gateMsg").textContent.includes("密码不正确")')
        err_txt = br.js('document.getElementById("gateMsg").textContent')
        check('密码不正确' in err_txt and br.js('!document.getElementById("gateView").hidden'),
              f'错误密码给出温和提示并保留输入框: {err_txt}')
        summary['wrong_pw_msg'] = err_txt

        # 3. 正确密码解锁 + 密钥存 storage
        br.js_block(
            'document.getElementById("pwInput").value = ' + json.dumps(password) + ';'
            'document.getElementById("rememberChk").checked = true;'
            'document.getElementById("pwForm").requestSubmit(); return true;'
        )
        br.wait_js('!document.getElementById("appView").hidden', timeout=20)
        gate_state = br.js_block(
            'return {cards: document.querySelectorAll("#catalogList .card").length,'
            'meta: document.getElementById("catalogMeta").textContent,'
            'info: document.getElementById("infoBar").textContent,'
            'sess: !!sessionStorage.getItem("dlw_reader_key_jwk"),'
            'loc: !!localStorage.getItem("dlw_reader_key_jwk"),'
            'months: document.getElementById("monthFilter").options.length};'
        )
        check(gate_state['sess'] and gate_state['loc'], 'JWK 同时写入 sessionStorage 与 localStorage')
        check(gate_state['cards'] == 30 and '共 30 篇' in gate_state['info'], f'目录显示 30 篇（实际渲染卡片 {gate_state["cards"]}，{gate_state["info"]}）')
        check(gate_state['months'] >= 3, f'月份下拉生成（含全部月份共 {gate_state["months"]} 项）')
        summary['catalog_cards'] = gate_state['cards']

        # 标题筛选（不拉 .bin）
        before_res = br.js('performance.getEntriesByType("resource").filter(e => e.name.includes("/data/p/") || e.name.includes("/data/idx/")).length')
        br.js_block(
            'const f = document.getElementById("titleFilter"); f.value = "烘焙笔记"; f.dispatchEvent(new Event("input")); return true;'
        )
        f_cards = br.js('document.querySelectorAll("#catalogList .card").length')
        br.js_block(
            'const f = document.getElementById("titleFilter"); f.value = ""; f.dispatchEvent(new Event("input"));'
            'const tf = document.getElementById("typeFilter"); tf.value = "streams"; tf.dispatchEvent(new Event("change")); return true;'
        )
        s_cards = br.js('document.querySelectorAll("#catalogList .card").length')
        br.js_block(
            'const tf = document.getElementById("typeFilter"); tf.value = "all"; tf.dispatchEvent(new Event("change")); return true;'
        )
        after_res = br.js('performance.getEntriesByType("resource").filter(e => e.name.includes("/data/p/") || e.name.includes("/data/idx/")).length')
        check(f_cards == 1 and s_cards == 15 and before_res == after_res,
              f'标题筛选({f_cards}篇)与类型筛选(直播 {s_cards}篇)即时生效且不拉正文/索引')

        # 4. 全站搜索
        def run_search(q, exp):
            br.js_block(
                'const i = document.getElementById("searchInput"); i.value = ' + json.dumps(q) + ';'
                'document.getElementById("searchBtn").click(); return true;'
            )
            br.wait_js(
                f'document.getElementById("searchResultCount").textContent === "共找到 {exp} 篇相关讲稿" || document.getElementById("searchResultCount").textContent === "检索失败"',
                timeout=20
            )
            cnt_txt = br.js('document.getElementById("searchResultCount").textContent')
            check(cnt_txt == f'共找到 {exp} 篇相关讲稿', f'全站搜「{q}」预期 {exp} 实测文本「{cnt_txt}」')
            summary[f'search_{q}'] = exp
            if exp == 0:
                empty_txt = br.js('document.getElementById("searchEmpty").textContent')
                check(br.js('!document.getElementById("searchEmpty").hidden') and len(empty_txt) > 5,
                      f'0 结果友好提示: {empty_txt}')
            else:
                n_cards = br.js('document.querySelectorAll("#searchList .card").length')
                check(n_cards == exp, f'搜索结果卡片数量 {n_cards} == {exp}')
                want_snips = min(15, exp)
                br.wait_js(
                    f'document.querySelectorAll("#searchList .snippet:not([hidden])").length === {want_snips}',
                    timeout=20
                )
                marks = br.js('document.querySelectorAll("#searchList .snippet mark").length')
                check(marks > 0, f'摘要异步补全 {want_snips}/{want_snips} 且含高亮 <mark>（共 {marks} 处）')

        run_search('黄乐', expected['search']['黄乐'])
        run_search('黄乐 幕后', expected['search']['黄乐 幕后'])
        run_search('火星人', expected['search']['火星人'])
        run_search('黄仁勋', expected['search']['黄仁勋'])
        run_search('nvidia', expected['search']['nvidia'])

        # 回到「黄乐 幕后」点进第一篇
        run_search('黄乐 幕后', expected['search']['黄乐 幕后'])
        t0 = expected['target_read']
        br.js_block('document.querySelector("#searchList .card").click(); return true;')
        br.wait_js('location.pathname.endsWith("/read.html") && !document.getElementById("articleView").hidden', timeout=20)
        r_info = br.js_block(
            'return {url: location.href, title: document.getElementById("artTitle").textContent,'
            'gateHidden: document.getElementById("gateView").hidden,'
            'ps: document.querySelectorAll("#articleBody p").length,'
            'marks: document.querySelectorAll("#articleBody mark.search-hit").length,'
            'cur: document.querySelectorAll("#articleBody mark.search-hit.current").length,'
            'inputVal: document.getElementById("searchInput").value,'
            'cnt: document.getElementById("searchCount").textContent};'
        )
        check(r_info['gateHidden'] and r_info['url'].startswith(base + '/read.html?id=') and 'q=' in r_info['url'],
              f'从搜索结果免密进入 read.html 且携带 q 参数（vid={t0["vid"]}）')
        check(r_info['title'] == t0['title'] and r_info['ps'] == t0['paragraph_count'],
              f'阅读器渲染标题与段落数正确（{r_info["ps"]} 段）')
        check(r_info['marks'] == t0['expected_marks'] and r_info['cur'] == 1 and r_info['inputVal'] == t0['q'],
              f'URL 带 q 自动填入并高亮（mark 预期 {t0["expected_marks"]} 实测 {r_info["marks"]}，当前 {r_info["cur"]}，计数 {r_info["cnt"]}）')
        summary['read_marks'] = r_info['marks']
        summary['read_target_url'] = f'{base}/read.html?id={t0["vid"]}&q=%E9%BB%84%E4%B9%90%20%E5%B9%95%E5%90%8E'

        # 5. 时间点、主题、字号、本页搜索交互
        ts0 = br.js_block('return {cls: document.body.classList.contains("show-ts"), disp: getComputedStyle(document.querySelector(".ts-chip")).display};')
        br.js_block('document.getElementById("toggleTs").click(); return true;')
        ts1 = br.js_block(
            'const a = document.querySelector(".ts-chip");'
            'return {cls: document.body.classList.contains("show-ts"), disp: getComputedStyle(a).display, href: a.href};'
        )
        check(not ts0['cls'] and ts0['disp'] == 'none', '时间点默认关闭且 .ts-chip 隐藏')
        check(ts1['cls'] and ts1['disp'] != 'none' and '&t=' in ts1['href'], f'时间点开启后可见且链接含 &t=：{ts1["href"]}')

        br.js_block('const s = document.getElementById("themeSelect"); s.value = "dark"; s.dispatchEvent(new Event("change")); return true;')
        dark_bg = br.js_block('const old = document.body.style.transition; document.body.style.transition = "none"; const bg = getComputedStyle(document.body).backgroundColor; document.body.style.transition = old; return bg;')
        theme_attr = br.js('document.documentElement.getAttribute("data-theme")')
        check(theme_attr == 'dark' and dark_bg == 'rgb(23, 25, 29)', f'深色主题切换正常（data-theme={theme_attr}, bg={dark_bg}）')
        br.js_block('const s = document.getElementById("themeSelect"); s.value = "paper"; s.dispatchEvent(new Event("change")); return true;')

        f0 = br.js('getComputedStyle(document.documentElement).getPropertyValue("--font-size").trim()')
        br.js_block('document.getElementById("fontPlus").click(); return true;')
        f1 = br.js('getComputedStyle(document.documentElement).getPropertyValue("--font-size").trim()')
        check(int(f1[:-2]) > int(f0[:-2]), f'字号 A+ 生效（{f0} → {f1}）')

        # 本页输入搜索「芯片」
        br.js_block('const i = document.getElementById("searchInput"); i.value = "芯片"; i.dispatchEvent(new Event("input")); return true;')
        br.wait_js('document.getElementById("searchCount").textContent.indexOf("/") !== -1', timeout=5)
        chip_cnt = br.js('document.getElementById("searchCount").textContent')
        check('/' in chip_cnt and not chip_cnt.startswith('0/'), f'本页手动搜索「芯片」计数正常: {chip_cnt}')
        # 还原带 q 的高亮状态供截图与后续测试
        br.js_block('const i = document.getElementById("searchInput"); i.value = ' + json.dumps(t0['q']) + '; i.dispatchEvent(new Event("input")); return true;')
        time.sleep(0.4)

        ext_read = br.js('performance.getEntriesByType("resource").map(e => e.name).filter(u => !u.startsWith(location.origin))')
        check(ext_read == [], f'read.html 零外部资源请求（{ext_read}）')

        # 6. 全新打开 index.html 免密 → 退出清除 → 回到密码框
        br.navigate(base + '/index.html')
        br.wait_js('!document.getElementById("appView").hidden', timeout=15)
        check(br.js('document.getElementById("gateView").hidden'), '刷新 index.html 后凭已存 JWK 免密直进目录')
        br.js_block('document.getElementById("logoutBtn").click(); return true;')
        br.wait_js('!document.getElementById("gateView").hidden', timeout=15)
        cleared = br.js_block('return {s: sessionStorage.getItem("dlw_reader_key_jwk"), l: localStorage.getItem("dlw_reader_key_jwk")};')
        check(cleared['s'] is None and cleared['l'] is None, '退出按钮清空两处 JWK 并回到密码框')

        # 7. 未解锁直接开 read.html 输密码 → 正文正常 + 返回总目录免密
        br.navigate(f'{base}/read.html?id={t0["vid"]}')
        br.wait_js('!document.getElementById("gateView").hidden', timeout=10)
        br.js_block(
            'document.getElementById("pwInput").value = ' + json.dumps(password) + ';'
            'document.getElementById("pwForm").requestSubmit(); return true;'
        )
        br.wait_js('!document.getElementById("articleView").hidden', timeout=15)
        check(br.js('document.querySelectorAll("#articleBody mark.search-hit").length') == 0, 'read.html 密码门直输密码解锁成功，仅带 id 不高亮')
        # 点「返回总目录」
        br.js_block('document.querySelector("#artActions a[href=\\"index.html\\"]").click(); return true;')
        br.wait_js('location.pathname.endsWith("/index.html") && !document.getElementById("appView").hidden', timeout=15)
        check(br.js('document.getElementById("gateView").hidden'), '从 read.html 返回总目录免密进入 index 目录')

        # 8. 390px 手机模拟检查与截图
        br.cdp('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 2, 'mobile': True})
        time.sleep(0.6)
        # 先在目录页（已解锁）检查
        idx_sw = br.js_block('return {sw: document.documentElement.scrollWidth, iw: window.innerWidth};')
        check(idx_sw['sw'] <= idx_sw['iw'], f'390px index.html 无横向溢出（scrollWidth={idx_sw["sw"]}, innerWidth={idx_sw["iw"]}）')
        summary['index_390'] = idx_sw
        shot1 = br.call('screenshot', {'format': 'png', 'path': str(SHOT_INDEX)})
        print('Screenshot 1:', shot1.get('path'), flush=True)

        # 再搜一次「黄乐」检查搜索结果视图也不溢出
        br.js_block('const i = document.getElementById("searchInput"); i.value = "黄乐"; document.getElementById("searchBtn").click(); return true;')
        br.wait_js('document.getElementById("searchResultCount").textContent === "共找到 7 篇相关讲稿"', timeout=15)
        s_sw = br.js_block('return {sw: document.documentElement.scrollWidth, iw: window.innerWidth};')
        check(s_sw['sw'] <= s_sw['iw'], f'390px 搜索结果页无横向溢出（scrollWidth={s_sw["sw"]}, innerWidth={s_sw["iw"]}）')

        # read.html 带时间点开启 + 高亮
        br.navigate(f'{base}/read.html?id={t0["vid"]}&q=%E9%BB%84%E4%B9%90%20%E5%B9%95%E5%90%8E')
        br.wait_js('!document.getElementById("articleView").hidden', timeout=15)
        br.js_block('document.getElementById("toggleTs").click(); return true;')
        time.sleep(0.4)
        r_sw = br.js_block('return {sw: document.documentElement.scrollWidth, iw: window.innerWidth, marks: document.querySelectorAll(".search-hit").length};')
        check(r_sw['sw'] <= r_sw['iw'] and r_sw['marks'] > 0,
              f'390px read.html 开时间点+高亮无横向溢出（scrollWidth={r_sw["sw"]}, innerWidth={r_sw["iw"]}）')
        summary['read_390'] = r_sw
        # 滚回顶部截图，便于同时检查手机端 h1 标题换行排版（带 q 自动跳转已由前面断言验证）
        br.js_block('document.documentElement.style.scrollBehavior = "auto"; window.scrollTo(0, 0); return true;')
        time.sleep(0.3)
        shot2 = br.call('screenshot', {'format': 'png', 'path': str(SHOT_READ)})
        print('Screenshot 2:', shot2.get('path'), flush=True)

        # 全程运行时错误收集
        errs = br.js('window.__qcErrors || []')
        summary['runtime_errors'] = errs
        check(errs == [], f'全程 window error / unhandledrejection 为零（实际 {len(errs)} 条）')

        (TESTS_DIR / 'qc_summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        print('ALL BROWSER QC PASSED', flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)

    finally:
        # 还原 CDP 设备模拟与焦点模拟
        try:
            br.cdp('Emulation.clearDeviceMetricsOverride')
        except Exception as e:
            print('clearDeviceMetricsOverride cleanup warn:', e)
        try:
            br.cdp('Emulation.setFocusEmulationEnabled', {'enabled': False})
        except Exception as e:
            print('setFocusEmulationEnabled cleanup warn:', e)
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        print('HTTP server shutdown complete, alive=', t.is_alive(), flush=True)


if __name__ == '__main__':
    main()
