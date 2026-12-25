# 加密阅读站 · 前后端契约（两端必须严格按此实现）

工程根目录：`D:/Projects/shiranui-research/reader-site/`
线上站点（目标）：GitHub `forestrain-git/notes-reader`，Pages 从 `main` 分支 `/docs` 目录发布，地址 `https://forestrain-git.github.io/notes-reader/`。
站点名：`讲稿整理阅读库`（密码页与浏览器 title 一律只叫这个名字，密码解锁前页面里绝不出现任何篇名、「老王」「黄仁勋」等字样）。

## 1. 密码与密钥派生（两端完全一致）
- 密码 UTF-8 字符串，存放在本地私密文件 `.env.local`（格式 `READER_PASSWORD=xxxx`），**严禁写入任何会被提交到 git 的文件**（`.gitignore` 已排除 `.env.local`）。云端通过环境变量 `READER_PASSWORD`（GitHub Secrets 注入）读取。
- 盐值：`salt.hex`（工程根目录，公开，16 字节 hex 字符串）。复制一份进 `docs/data/config.json`。
- `docs/data/config.json`（**公开明文小 JSON，不含任何敏感信息**）内容：
  `{"salt_hex": "<32 hex>", "iterations": 210000, "site_title": "讲稿整理阅读库"}`
- 密钥派生：`PBKDF2-HMAC-SHA256(password=utf8_bytes, salt=bytes.fromhex(salt_hex), iterations=210000)` → 32 字节 → AES-256-GCM。
  - 浏览器实现：
    `baseKey = await crypto.subtle.importKey('raw', new TextEncoder().encode(pw), 'PBKDF2', false, ['deriveKey'])`
    `key = await crypto.subtle.deriveKey({name:'PBKDF2', salt: saltBytes, iterations:210000, hash:'SHA-256'}, baseKey, {name:'AES-GCM', length:256}, true, ['decrypt'])`（派生时 `extractable=true` 以便导出 JWK 在页面间共享免密；从存储恢复 JWK 用 `importKey` 时严格传 `false`）

## 2. 二进制加密文件格式（所有 `.bin` 文件统一）
后端 Python 加密流程：
1. `raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')`
2. `gz = gzip.compress(raw, mtime=0)`（必须 `mtime=0` 保证输出确定性）
3. 确定性 nonce：`nonce = hashlib.sha256(b'nonce:' + salt_bytes + gz).digest()[:12]`（12 字节；这样同内容密文完全相同，git 不会每次全量膨胀）
4. `ct = AESGCM(key).encrypt(nonce, gz, None)`（cryptography 库输出末尾自带 16 字节 tag）
5. 文件字节 = `nonce + ct`，直接二进制写入 `.bin`（不是 base64，不是 JSON）。

浏览器解密流程：
1. `buf = new Uint8Array(await (await fetch(url)).arrayBuffer())`
2. `nonce = buf.slice(0, 12)`, `ct = buf.slice(12)`
3. `gzBuf = await crypto.subtle.decrypt({name:'AES-GCM', iv: nonce}, key, ct)` —— 密码错误时这里必抛异常（`OperationError`）。
4. gzip 解压：用浏览器原生 `DecompressionStream('gzip')`：
   `const stream = new Response(gzBuf).body.pipeThrough(new DecompressionStream('gzip'));`
   `const text = await new Response(stream).text();`
   `return JSON.parse(text);`
（要求：只用原生 API，不引任何 CDN/外部 JS 库。HTTPS 下 `crypto.subtle` 与 `DecompressionStream` 均原生支持；本地测试用 `http://127.0.0.1` 也支持。）

## 3. 数据文件与 JSON 结构（后端生成到 `docs/` 下）
1. `docs/data/config.json`：见第 1 节（公开明文）。
2. `docs/data/catalog.bin`：解锁目录，`JSON` 结构：
   ```json
   {
     "site_title": "讲稿整理阅读库",
     "synced_at": "2026-12-25 21:30",
     "source_commit": "<upstream short sha>",
     "count": 955,
     "items": [
       {"idx": 0, "vid": "ahFVzT00MUU", "title": "...", "date": "2026-12-10", "tab": "streams", "duration": 6540, "chars": 15234, "url": "https://www.youtube.com/watch?v=ahFVzT00MUU", "has_ts": true}
     ]
   }
   ```
   - `idx` 就是该篇在 `items` 数组里的下标（0 起整数，搜索索引倒排列表里存的就是这个 `idx`）。
   - `date` 为该篇真实发布日期（来自 YouTube `publishDate`/`dateText`，缓存于 `scripts/publish_dates.json`，格式 `YYYY-MM-DD`；实在取不到的极少数兜底或空串）。
   - 排序：`items` 按 `date`（真实发布日期）倒序排（新的在前，无日期的排最后）。
3. 单篇正文 `docs/data/p/<vid>.bin`（`<vid>` 为 YouTube 视频 ID 如 `ahFVzT00MUU`）：
   ```json
   {
     "vid": "ahFVzT00MUU", "title": "...", "url": "https://www.youtube.com/watch?v=...", "date": "2026-12-10",
     "duration": 6540, "chars": 15234, "has_ts": true,
     "paragraphs": [{"t": 760, "text": "第一段合并后的正文……"}, {"t": 812, "text": "第二段……"}]
   }
   ```
   - `t` 为该段第一句在原稿（`with_timestamps`）中的起始秒数（整数）；`has_ts=false` 时 `t` 为 0。
4. 全站搜索倒排索引分桶（加密）：`docs/data/idx/b000.bin` … `b255.bin`（固定 256 个桶，文件名 3 位补零）。
   - 每个桶解密解压后的 JSON 结构：`{"黄乐": [12, 45, 78], "英伟": [3, 12, ...], ...}`，value 是出现在本篇集合里的 `idx` 整数升序去重数组。
   - 桶号计算（两端严格统一用这一条，不许用别的公式）：`hex_digest = hashlib.sha256(token.encode('utf-8')).hexdigest()`，`bucket_id = int(hex_digest[6:8], 16)`（0–255）。JS 对应：`new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(token)))[3]`。
   - 索引 token 切分规则（后端建索引与前端查询必须用同一套切法）：
     - 先用正则 `re.findall(r'[A-Za-z0-9]+|[\u4e00-\u9fff]+', text)` 切成段（英文数字串段 或 连续汉字段）：
       - 英文数字段：长度 ≥2 则整个小写作为一个 token（长度 1 的忽略）。
       - 汉字段：对段内所有 **1-gram（单个汉字）** 收为 token；对相邻两字 **2-gram** 收为 token（例如汉字段「黄乐」→ tokens `{ '黄', '乐', '黄乐' }`）。
     - 搜索 `q` 时：用同样正则切段，对每个汉字段产出其 1-gram（仅当该段长度为 1 时用单字查询，长度 ≥2 时只用 2-gram 查询，避免单字列表过大拖慢交集）+ 2-gram 列表作为查询 token 列表（英文数字段产小写整 token）。
       - 例：`q="黄乐"` → tokens `['黄乐']`；`q="黄"` → tokens `['黄']`；`q="黄仁勋 英伟达"`（空格切分多词）→ 先把 `q` 按空白拆成多个词项，每个词项再按上述规则展开成 token 集合，最终用**所有查询 token 的倒排列表求交集**（若某查询 token 在任何桶里不存在则交集为空）。若用户输入带空格的多词且总交集为空，前端给出提示「未找到同时包含全部关键词的文章，可尝试减少关键词」。

## 4. 页面路由与文件归属（避免互相覆盖）
前端只有 2 个 HTML 模板，放在 `templates/`：
- `templates/index.html`：密码门 + 总目录首页 + 全站全文搜索（解锁后同页切换显示目录视图）。
- `templates/read.html`：单篇阅读器。URL 形如 `read.html?id=<vid>`，从 query 读 `id`，fetch `data/p/<vid>.bin` 解密渲染；未解锁（无密钥）时显示密码框，输入正确密码验证通过（能解开该篇数据即证明密码对）后渲染本篇。
- 后端构建脚本（`scripts/sync_and_build.py`）在生成 `docs/` 时，自动把 `templates/index.html` 和 `templates/read.html` 复制为 `docs/index.html` 和 `docs/read.html`，并生成 `docs/.nojekyll`（空文件，防止 GitHub Pages 忽略特殊目录）。
- 解锁密钥共享：用户在 `index.html` 输入密码验证成功后，浏览器把派生的 `CryptoKey` 导出为 JWK 存进 `sessionStorage`（键名 `dlw_reader_key_jwk`），**同时**把「记住本机」选项（默认勾选）存进 `localStorage` 同键名。`read.html` 打开时先尝试从 sessionStorage / localStorage 读取 JWK 导入 CryptoKey 直接免输密码解密；读不到再弹密码框。提供「退出 / 清除本机密码」按钮（清空 sessionStorage 和 localStorage 的该键并回到密码页）。

## 5. 单篇排版风格（read.html 必须与已验收的样张一致）
直接参考并复用 `D:/Projects/shiranui-research/sources/laowang/top1_chip/build_html.py` 里的 CSS 主题变量与交互风格：
- 主题：纸感米色 `paper`（默认）/ 纯白 `white` / 夜间深色 `dark`（`data-theme` 属性，CSS 变量配色完全照抄样张）。
- 字体：正文 `-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif`；标题宋体衬线（`"Songti SC","STSong","SimSun","Noto Serif CJK SC",serif`）。
- 顶部工具栏（sticky）：`A−` `A+` 调字号（15/16/17/18/20/22/24px，桌面默认 18、手机默认 17，存 localStorage）、主题下拉、`时间点` 开关（默认关，开启后每段末尾显示 `▶ mm:ss` 胶囊链接指向 `原视频url&t=<t>s`）、搜索框（本页内高亮 `<mark>`、显示 `1/N`、上下跳转 ↑↓）、以及「返回目录」按钮（链回 `index.html`）。
- 头部：标题 `<h1>`、meta 信息（入库日期、时长 mm:ss 或 hh:mm:ss、字数、约 N 分钟读完）、按钮「▶ 打开原视频」、`「返回总目录」`。
- 正文段落：`<p>` 1.15–1.25em 下间距、1.88 行高、桌面 justify / 手机 left；本页搜索时若 URL 带 `?id=xxx&q=关键词`，自动在搜索框填入关键词并执行高亮跳到第一个命中处。
- 手机端（≤640px）：容器左右 padding 18px、标题 24px、工具栏允许换行、按钮最小高度 34px、`document.documentElement.scrollWidth <= window.innerWidth`（绝不横向溢出）。
- 底部说明卡片：写明本篇来自公开 YouTube 直播自动字幕整理稿，已按规则合并段落并自动校正常见专名错字，文字中的个别识别错字与讲述者个人指控未经独立核实，仅为阅读排版整理，不代表整理方立场。给出原视频链接。
- 页脚：整理阅读库 · 单文件自包含、无外部依赖。
