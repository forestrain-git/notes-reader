# 讲稿整理阅读库

基于公开 YouTube 直播自动字幕整理稿的加密静态阅读站（GitHub Pages 发布 `/docs`）。

## 加密与数据格式

所有数据格式、PBKDF2 参数（210000 次 HMAC-SHA256）、gzip（`mtime=0`）+ AES-256-GCM（确定性 nonce）、目录/正文 JSON 字段、256 桶倒排索引切词与桶号计算，均严格遵循 `CONTRACT.md`。

- `docs/data/config.json`：公开明文（`salt_hex`、`iterations`、`site_title`），不含密码。
- `docs/data/catalog.bin`：加密总目录（按真实发布日期 `date` 倒序）。
- `docs/data/p/<vid>.bin`：单篇加密正文（段落合并 + 起始秒 `t` + 常见专名机器纠错 + OpenCC 全量繁转简，迭代至不动点）。
- 标题统一中文简体：英文长句标题由 `scripts/normalize_lang.py` 调用公开翻译接口翻成中文（强制源语言英文），缓存于 `scripts/title_zh_cache.json`（入 git），云端增量遇到新英文标题自动现场翻译并写回缓存；作者原写的中文标题段原样保留，仅转简体。
- `docs/data/idx/b000.bin` … `b255.bin`：全站搜索倒排索引 256 个分桶（空桶也输出 `{}`）。

## 密码配置

- 本地开发：在工程根目录创建 `.env.local`（已被 `.gitignore` 忽略），写入 `READER_PASSWORD=你的密码`。或设置同名环境变量（环境变量优先）。
- 云端 GitHub Actions：在仓库 Secrets 中配置 `READER_PASSWORD`（Settings → Secrets and variables → Actions）。构建所需的 `salt.hex` 是公开随机盐，已随仓库提交。

## 本地构建

```bash
pip install cryptography
python -X utf8 scripts/sync_and_build.py
```

参数：
- `--skip-fetch`：复用已拉取到 `upstream_cache/repo` 的上游数据直接重建（不重新下载）。
- `--local-only`：使用本地 12-15 快照目录测试（不联网拉上游）。
- `--force`：上游 commit 未变化时也强制重建。

脚本会先查询上游最新 commit SHA：若与 `upstream_state.json` 的 `upstream_commit` 相同、`builder_version` 未变且 `docs/data/catalog.bin` 存在，则打印「上游未更新，跳过构建」并以退出码 0 结束，不改动 `docs/`。

### 发布日期与标题补全
上游仓库把历史老片集中在同一批 git commit 里转写入库，因此 git 提交日期比真实播出日晚数天到数月。本站 `date` 采用视频在 YouTube 的真实发布日期：
- 静态缓存存于 `scripts/publish_dates.json`（入 git），由 `scripts/fetch_publish_dates.py` 只读 Innertube 元数据接口生成（不下载音视频、不做语音转文字）。
- 增量同步时发现缓存缺失的新视频会自动补查并写回该文件；个别查询失败时才回退 zip 日期或留空。
- 本次全量 955 篇中 934 篇为 YouTube 真实发布日期，其余 21 篇（视频已下架/转私密或无公开元数据）用上游首次入库日期兜底并写入缓存；19 篇无公开标题的标为「早期讲稿整理（视频号）」，不编造标题。
- `_manifest.json` 未收录篇目的真实标题/时长由 `scripts/title_overrides.json` 补齐。

### 改密码流程
1. 更新 GitHub Secrets 里的 `READER_PASSWORD`。
2. 在 Actions 手动重跑 `sync-upstream` 时加 `--force`（或将 `upstream_state.json` 的 `builder_version` 加 1 提交），使脚本用新密码重新加密全部 `.bin`；本地改密码同理：改 `.env.local` 后运行 `python -X utf8 scripts/sync_and_build.py --skip-fetch --force` 并推送 `docs/`。

## 自动同步

`.github/workflows/sync.yml` 每 3 天有效同步一次（工作流仍 `17 */6 * * *` 触发，脚本在非 `--force` 定时任务下每 3 天放行一次，北京时间约 02:17 档）及手动触发（`workflow_dispatch`）运行构建，并在有变更时自动提交推送 `docs/`、`upstream_state.json` 与 `scripts/`。

若需上传站点仓库，确认远端 `.gitignore` 包含 `.env.local` 与 `upstream_cache/`（本目录的 `.gitignore` 已包含）。
