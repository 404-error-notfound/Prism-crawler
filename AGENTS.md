# AGENTS.md

This file provides guidance to AI coding agents (Codex, Claude Code, etc.) when working with code in this repository. It is the single source of truth for architecture, commands and design decisions — `CLAUDE.md` points here. 面向使用者的功能/配置说明见 [README.md](README.md)，改动后需同步。

## Project Overview

A Scrapy-based hot-news crawler that periodically scrapes trending topics from Chinese platforms (Baidu, Toutiao, Bilibili, 36Kr, IT之家, 掘金, 少数派, etc.) and indexes them into Elasticsearch (IK 分词) with deduplication and optional vector embeddings.

## Commands

**Install dependencies:**
```bash
pip install -r requirements.txt
```

**Run the scheduler (all spiders):**
```bash
python main.py
```

**Run a single spider manually:**
```bash
scrapy crawl baidu
scrapy crawl toutiao
scrapy crawl news_rss
scrapy crawl bilibili
scrapy crawl bilibili_hot
```

**Docker (recommended for production):**
```bash
cp .env.example .env   # fill in values
docker compose up -d --build
```

> **生产 ES**：3 节点 VM 集群，IK 分词插件（`analysis-ik 9.3.3`）在每个节点提前安装后再启动 ES。爬虫容器和搜索服务均通过内网 IP 远程连接，`ES_URL` 指向集群任意节点即可（ES 客户端自动发现其他节点）。
> **本地开发 ES**：`C:\elasticsearch\elasticsearch-9.3.3\bin\elasticsearch.bat`（单节点，IK 已装）。
> **部署脚本**：统一入口 `deploy/deploy.sh <环境> [restart|stop|status]`（test → `.env.test`，prod → `.env.prod`），流程：同步 `.env` → 构建镜像 → 删除全部旧容器 → `up -d`（最多 5 轮重试）→ 状态检测（含崩溃重启识别）→ crawler 启动观察。`deploy/deploy-prod.sh` 为生产环境入口，仅转发到 `deploy.sh prod`；Jenkins 走 `deploy/jenkins.sh`（按分支选目标机后远程执行 `deploy.sh`）。
> **部署注意**：服务器请用 `docker compose` v2——compose v1（Python 版）在新版 Docker 上重建容器会报 `KeyError: 'ContainerConfig'`；`deploy.sh` 在 `up` 前会按 compose 服务标签删除全部旧容器（含 v1 改名残留的 `<id>_prism-crawler`），可规避此问题。Docker 的 veth/bridge 事件属 INFO 级内核日志，容器每次启动都会刷到 console，执行 `echo 'kernel.printk = 4 4 1 7' > /etc/sysctl.d/99-printk.conf && sysctl -p /etc/sysctl.d/99-printk.conf` 可静音。`deploy.sh` 另有宕机防护：flock 并发互斥锁、构建前磁盘水位检查（<5G 中止）、构建后 `docker image prune -f` + `docker builder prune -f` 清理悬空镜像和构建缓存（镜像数 GB 级，不清理磁盘必被塞满）。

## Project Structure

```
crawler/
├── main.py                   # Twisted 调度器：子进程隔离跑 spider（并发≤3，超时 30min 强杀）
├── hot_crawler/
│   ├── settings.py           # Scrapy settings, env var loading；导入时经 logutil.setup_logging() 装配日志
│   ├── logutil.py            # 日志装配：按进程角色分文件 + _ESLogHandler（Kibana）
│   ├── items.py              # HotItem dataclass
│   ├── pipelines.py          # ContentFetch → Embed → Dedup → ES
│   ├── fingerprint.py        # 64-bit SimHash implementation
│   └── spiders/
│       ├── baidu.py          # HTML CSS selectors
│       ├── toutiao.py        # JSON API
│       ├── news_rss.py       # feedparser, 11 RSS feeds
│       ├── bilibili.py       # BilibiliSpider + BilibiliHotSpider
│       ├── finance.py        # 东财/同花顺/财联社/新浪财经/华尔街见闻/金十/证券时报快讯 + 金监总局
│       └── research.py       # 发现报告/慧博投研 研报列表（HTML SSR）
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
└── .env.example
```

## Architecture

### Data Flow
```
Spider → HotItem → ContentFetchPipeline(200) → EmbedPipeline(300) → DedupPipeline(400) → ESPipeline(500)
```

- **`main.py`** — Twisted reactor scheduler; runs all fifteen spiders on staggered intervals (news_rss/nfra/fxbaogao/hibor: 60min, baidu/toutiao/bilibili/bilibili_hot/eastmoney_flash/ths_flash/cls_telegraph/sina_flash/wallstreetcn/jinshi_flash/stcn_flash: 30min), plus a cleanup job that deletes docs older than 400 days. **每轮爬取 fork 独立 `python -m scrapy crawl <name>` 子进程**（`deferToThread` + `subprocess.Popen`），子进程退出后 OS 回收全部句柄/内存/Chromium——旧架构同进程 `CrawlerRunner` 反复 crawl 会泄漏 Playwright 浏览器、event loop 和 torch 模型，长跑必耗尽句柄拖垮服务器。防护：`DeferredSemaphore(3)` 限并发（控制 torch+Chromium 内存峰值），单轮超时 30 分钟强杀整棵进程树（POSIX `killpg` / Windows `taskkill /T`）。
- **`hot_crawler/logutil.py`** — 日志装配，settings 导入时自动执行（`setup_logging()` 幂等），调度进程与爬虫子进程共用：文件日志按进程角色分文件（调度进程 `logs/crawler.log`，子进程 `logs/crawler-<spider>.log`，RotatingFileHandler 非多进程安全故按 spider 拆分）；`_ESLogHandler`（queue+worker-thread pattern）把 DEBUG+ 日志从 `hot_crawler.*` / `__main__` / spider 名 logger 写入 ES `crawler_log` 索引（`ES_LOG_INDEX` 可配）供 Kibana 查看。
- **`hot_crawler/items.py`** — Single `HotItem` dataclass; `content`, `vectors`, and `simhash` fields are filled by pipelines (not spiders).
- **`hot_crawler/pipelines.py`** — Four sequential pipelines (Scrapy 2.13+ API: no `spider` arg in hook methods):
  - `ContentFetchPipeline`: three-tier full-text extraction — trafilatura → readability-lxml → crawl4ai (Playwright). Skips `_SKIP_URL_PREFIXES` (Baidu search, Bilibili video/search). Detects garbage via `_JUNK_PHRASES`.
  - `EmbedPipeline`: generates sentence vectors using `BAAI/bge-small-zh-v1.5` (skipped if `EMBED_MODEL` is empty)
  - `DedupPipeline`: two-pass dedup — in-batch memory cache + ES kNN（有向量）or BM25（无向量）recall top-5 candidates + SimHash Hamming distance comparison
  - `ESPipeline`: batched writes (50 docs/flush); creates index with IK analyzer mapping on `open_spider`; `content` falls back to `snippet` when empty
- **`hot_crawler/fingerprint.py`** — Custom 64-bit SimHash: CJK character-level + ASCII word-level tokenization, deterministic MD5-based hashing (PYTHONHASHSEED-safe).
- **`hot_crawler/spiders/`** — Fifteen spiders:
  - `baidu.py`: HTML CSS selectors; search-page URLs pre-fill `content` from snippet
  - `toutiao.py`: JSON API; pre-fills `content` from abstract
  - `news_rss.py`: feedparser aggregating 11 RSS feeds (4 via self-hosted RSSHub + 7 official); strips HTML from summaries; feed 输入截断 5MB、summary 截断 10KB 防畸形上游。虎嗅有 WAF JS 挑战但 RSSHub 路由可穿透（本地容器实测正常）；财新 /caixin/latest 路由上游已失效（RSSHub 503），未接入
  - `bilibili.py`: two classes — `BilibiliSpider` (ranking TOP30) and `BilibiliHotSpider` (hotword list); kept separate to avoid shared `_batch_seen` cross-dedup
  - `finance.py`: eight classes — `EastmoneyFlashSpider`（东财 7×24 快讯）、`ThsFlashSpider`（同花顺快讯）、`ClsTelegraphSpider`（财联社电报，直连 api/cache 接口，sign=md5(sha1(query))；RSSHub cls 路由上游已失效故不走 RSSHub）、`NfraSpider`（金监总局新闻发布，itemId=925）、`SinaFlashSpider`（新浪财经 7×24，zhibo 接口）、`WallstreetcnSpider`（华尔街见闻全球宏观信息流，快讯+文章均预填 content 避免撞付费墙）、`JinshiFlashSpider`（金十快讯，flash-api 必须带 x-app-id/x-version/Origin 头否则 502；快讯无公开详情页，url 用首页 + #flash-{id} fragment 保证去重键唯一）、`StcnFlashSpider`（证券时报快讯，/article/list.html?type=kx，需 X-Requested-With 头）；快讯类预填 `content`（摘要即全文），nfra 留空走正文抓取
  - `research.py`: two classes — `FxbaogaoSpider`（发现报告首页最新研报 → 详情页 ld+json 提取摘要预填 content；ContentFetchPipeline 的 trafilatura 对该站误判编码产乱码，故不走正文管线）、`HiborSpider`（慧博宏观/行业栏目，详情页是登录墙，直接从列表页 `td.tab_tdcolor` 摘要行预填 content）；研报列表无结构化发布时间，`published_at` 留空以 `crawled_at` 为准

### Scheduling Frequency

| Spider | Interval | Source |
|---|---|---|
| `news_rss` | 60 min | 11 RSS feeds (4 RSSHub + 7 official) |
| `baidu` | 30 min | 百度热搜 HTML |
| `toutiao` | 30 min | 头条热榜 JSON API |
| `bilibili` | 30 min | B站排行榜 TOP30 JSON API |
| `bilibili_hot` | 30 min | B站热搜词 TOP30 JSON API |
| `eastmoney_flash` | 30 min | 东方财富 7×24 快讯 JSON API |
| `ths_flash` | 30 min | 同花顺快讯 JSON API |
| `cls_telegraph` | 30 min | 财联社电报 JSON API（api/cache，带签名） |
| `nfra` | 60 min | 金监总局新闻发布 JSON API（itemId=925） |
| `sina_flash` | 30 min | 新浪财经 7×24 快讯 JSON API（zhibo） |
| `wallstreetcn` | 30 min | 华尔街见闻全球宏观信息流 JSON API |
| `jinshi_flash` | 30 min | 金十数据快讯 JSON API（需 x-app-id 等头） |
| `stcn_flash` | 30 min | 证券时报快讯 JSON API |
| `fxbaogao` | 60 min | 发现报告最新研报 HTML 列表 |
| `hibor` | 60 min | 慧博投研宏观/行业研报 HTML 列表 |
| cleanup | 24 hr | Deletes docs older than 400 days |

Startup stagger: `callLater(0/2/4/.../28)` to avoid concurrent ES write conflicts on first run.

### Elasticsearch Document Schema
Index: `hot_news`（IK 分词器，`ik_max_word` 写入 / `ik_smart` 搜索）。Fields: `id` (sha1 of URL, 16 chars), `title`, `snippet`, `content`, `url`, `source`, `heat_score`, `simhash`, `crawled_at`, `crawled_at_ts`, `published_at`, `published_at_ts`, and optionally `vectors` (dense_vector, 512 dims, cosine similarity for kNN).

## Environment Variables

Copy `.env.example` to `.env`. Key variables:

| Variable | Default | Notes |
|---|---|---|
| `ES_URL` | `http://localhost:9200` | Elasticsearch instance |
| `ES_USER` | `""` | ES 认证用户名（可选）|
| `ES_PASSWORD` | `""` | ES 认证密码（可选）|
| `ES_INDEX` | `hot_news` | Index name |
| `ES_LOG_INDEX` | `crawler_log` | Kibana log index name（与 hot_news 隔离）|
| `RSSHUB_BASE` | `https://rsshub.app` | Self-host for better rate limits |
| `EMBED_MODEL` | `BAAI/bge-small-zh-v1.5` | Empty string disables vector generation |
| `HF_ENDPOINT` | `https://hf-mirror.com` | HuggingFace 镜像（海外可留空） |
| `HF_HUB_OFFLINE` | `""` | compose 中固定为 `1`：模型已烘焙进镜像，离线加载，避免每次 crawl 卡在 HF Hub 超时重试 |
| `FETCH_CONTENT` | `true` | Disable to skip full-text fetching (~5x proxy cost) |
| `SIMHASH_THRESHOLD` | `3` | Hamming distance ≤ this = duplicate |
| `CONTENT_MAX_CHARS` | `2000` | Max characters kept from full-text extraction |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `LOG_DIR` | `logs/` | File log output directory |
| `HTTP_PROXY` / `HTTPS_PROXY` | empty | Scrapy reads these directly |

## Key Design Decisions

- **Dedup strategy**: kNN cosine search (when vectors available) or BM25 `match` query recall top-5 candidates from Elasticsearch, then SimHash Hamming distance comparison. In-batch memory cache prevents same-round duplicates without network calls.
- **Vector embeddings are optional**: If `EMBED_MODEL` is empty, `EmbedPipeline` raises `NotConfigured` and is skipped; dedup falls back to BM25 title match.
- **IK 分词**: Index uses `ik_max_word` for indexing and `ik_smart` for search, enabling precise Chinese tokenization.
- **Spider startup stagger**: `main.py` uses `callLater(0/2/4/.../28)` to avoid concurrent ES write conflicts on first run.
- **子进程隔离**: 每轮 crawl 是独立子进程，爬虫内任何资源泄漏随进程退出被 OS 回收；`DeferredSemaphore(3)` 限并发，单轮 30 分钟超时强杀进程树（强杀后 `proc.wait()` 回收，防僵尸积累）。compose 侧兜底：`init: true`（tini 作 PID 1 回收 Chromium 孤儿僵尸）、`pids_limit: 4096`、`mem_limit: 3g`（rsshub 1g）、`cpus: 2.5`（rsshub 1.0）、`nofile: 65535`。Dockerfile 有 HEALTHCHECK（40 分钟内无 crawler*.log 更新即 unhealthy，仅标记不自动重启）。
- **响应体上限**: `DOWNLOAD_MAXSIZE=5MB` / `DOWNLOAD_WARNSIZE=2MB`——Scrapy 默认单响应体 1GB，畸形上游响应可在进程内 OOM。
- **Proxy**: `HTTP_PROXY` env var activates `HttpProxyMiddleware`; individual requests can override via `meta={"proxy": "..."}`.
- **Kibana log monitoring**: `_ESLogHandler`（现居 `hot_crawler/logutil.py`，settings 导入时自动装配）uses a bounded queue (500 entries) + single background worker thread to ship DEBUG+ logs to the `crawler_log` ES index (pre-created with explicit mapping). Only `hot_crawler.*` and `__main__` loggers are captured — Scrapy framework logs are excluded by attaching the handler directly to those loggers rather than root. ES write failures and queue overflow fall back to `_internal_logger` (root → file). Create a Kibana Data View with index pattern `crawler_log` and timestamp `@timestamp`.
- **Scrapy 2.13+ compatibility**: All pipeline hook methods (`open_spider`, `close_spider`, `process_item`) use the new signature without the `spider` argument — Scrapy 2.13+ detects this via `inspect` and skips passing it. Don't add `spider` back.
- **juejin.cn TLS**: 历史上 `news_rss.py` 用 `meta["ssl_context"]` 绕过——那是死代码（Scrapy 从不读这个 meta 键），已删除。Scrapy 默认不校验证书（`DOWNLOAD_VERIFY_CERTIFICATES=False`），juejin.cn 在现代 OpenSSL 下手握正常（实测解析 20 条）。若未来容器内再出现握手失败，用 `DOWNLOADER_CLIENT_TLS_CIPHERS = "DEFAULT:@SECLEVEL=1"` 降级安全级别，不要再加 meta hack。

## Development

**Lint and format:**
```bash
ruff check .
ruff format .
```

**View file logs:**
```bash
tail -f logs/crawler.log          # 调度进程
tail -f logs/crawler-baidu.log    # 单个 spider（子进程按 spider 分文件）
```

**Kibana log monitoring**: Create a Data View with index pattern `crawler_log`, timestamp `@timestamp`. 字段与 `run_id` 全阶段检索用法见 [README.md](README.md#kibana-日志)（现行字段 `msg`/`exc`，历史文档另有 `message`/`exception`）。

## Prism Integration

This crawler feeds the `hot_news` ES index consumed by [Prism](https://github.com/404-error-notfound/Prism). When Prism's orchestrator finds ≥ `hot_index_min_hits` (default 3) results in ES, it returns them directly (<10ms), skipping the SearXNG cold path. Set `HOT_INDEX_ENABLED=true` in Prism to activate.

## Agent skills

### Issue tracker

Issues live in a self-hosted GitLab instance, managed via the `glab` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-label vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout — one `CONTEXT.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## AGENTS.md 维护

使用 `/enhance-Codex-md` 命令可以分析和增强本文件：

- **分析现有文件**：计算质量评分（0-100），找出缺失章节并给出改进建议
- **增强内容**：自动补充项目结构图、环境变量、架构说明等缺失部分
- **模块化支持**：如项目结构复杂，可生成 `backend/AGENTS.md`、`frontend/AGENTS.md` 等子目录文件

每次完成重大功能迭代、重构或新增依赖后，建议重新运行 `/enhance-Codex-md` 保持文档同步。
