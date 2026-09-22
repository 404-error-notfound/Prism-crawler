# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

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

## Project Structure

```
crawler/
├── main.py                   # Twisted reactor scheduler + _ESLogHandler
├── hot_crawler/
│   ├── settings.py           # Scrapy settings, env var loading
│   ├── items.py              # HotItem dataclass
│   ├── pipelines.py          # ContentFetch → Embed → Dedup → ES
│   ├── fingerprint.py        # 64-bit SimHash implementation
│   └── spiders/
│       ├── baidu.py          # HTML CSS selectors
│       ├── toutiao.py        # JSON API
│       ├── news_rss.py       # feedparser, 10 RSS feeds
│       ├── bilibili.py       # BilibiliSpider + BilibiliHotSpider
│       └── finance.py        # 东财/同花顺/财联社快讯 + 金监总局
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

- **`main.py`** — Twisted reactor scheduler; runs all nine spiders on staggered intervals (news_rss/nfra: 60min, baidu/toutiao/bilibili/bilibili_hot/eastmoney_flash/ths_flash/cls_telegraph: 30min), plus a cleanup job that deletes docs older than 400 days. Hosts `_ESLogHandler` (queue+worker-thread pattern) that ships DEBUG+ logs from `hot_crawler.*` / `__main__` / spider-named loggers to ES `crawler_log` index (configurable via `ES_LOG_INDEX`) for Kibana; each `_crawl` round gets a `run_id`.
- **`hot_crawler/items.py`** — Single `HotItem` dataclass; `content`, `vectors`, and `simhash` fields are filled by pipelines (not spiders).
- **`hot_crawler/pipelines.py`** — Four sequential pipelines (Scrapy 2.13+ API: no `spider` arg in hook methods):
  - `ContentFetchPipeline`: three-tier full-text extraction — trafilatura → readability-lxml → crawl4ai (Playwright). Skips `_SKIP_URL_PREFIXES` (Baidu search, Bilibili video/search). Detects garbage via `_JUNK_PHRASES`.
  - `EmbedPipeline`: generates sentence vectors using `BAAI/bge-small-zh-v1.5` (skipped if `EMBED_MODEL` is empty)
  - `DedupPipeline`: two-pass dedup — in-batch memory cache + ES kNN（有向量）or BM25（无向量）recall top-5 candidates + SimHash Hamming distance comparison
  - `ESPipeline`: batched writes (50 docs/flush); creates index with IK analyzer mapping on `open_spider`; `content` falls back to `snippet` when empty
- **`hot_crawler/fingerprint.py`** — Custom 64-bit SimHash: CJK character-level + ASCII word-level tokenization, deterministic MD5-based hashing (PYTHONHASHSEED-safe).
- **`hot_crawler/spiders/`** — Nine spiders:
  - `baidu.py`: HTML CSS selectors; search-page URLs pre-fill `content` from snippet
  - `toutiao.py`: JSON API; pre-fills `content` from abstract
  - `news_rss.py`: feedparser aggregating 10 RSS feeds (3 via self-hosted RSSHub + 7 official); strips HTML from summaries; module-level SSL bypass context for juejin.cn
  - `bilibili.py`: two classes — `BilibiliSpider` (ranking TOP30) and `BilibiliHotSpider` (hotword list); kept separate to avoid shared `_batch_seen` cross-dedup
  - `finance.py`: four classes — `EastmoneyFlashSpider`（东财 7×24 快讯）、`ThsFlashSpider`（同花顺快讯）、`ClsTelegraphSpider`（财联社电报，直连 api/cache 接口，sign=md5(sha1(query))；RSSHub cls 路由上游已失效故不走 RSSHub）、`NfraSpider`（金监总局新闻发布，itemId=925）；快讯类预填 `content`（摘要即全文），nfra 留空走正文抓取

### Scheduling Frequency

| Spider | Interval | Source |
|---|---|---|
| `news_rss` | 60 min | 10 RSS feeds (3 RSSHub + 7 official) |
| `baidu` | 30 min | 百度热搜 HTML |
| `toutiao` | 30 min | 头条热榜 JSON API |
| `bilibili` | 30 min | B站排行榜 TOP30 JSON API |
| `bilibili_hot` | 30 min | B站热搜词 TOP30 JSON API |
| `eastmoney_flash` | 30 min | 东方财富 7×24 快讯 JSON API |
| `ths_flash` | 30 min | 同花顺快讯 JSON API |
| `cls_telegraph` | 30 min | 财联社电报 JSON API（api/cache，带签名） |
| `nfra` | 60 min | 金监总局新闻发布 JSON API（itemId=925） |
| cleanup | 24 hr | Deletes docs older than 400 days |

Startup stagger: `callLater(0/2/4/6/8/10/12/14/16)` to avoid concurrent ES write conflicts on first run.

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
| `HF_HUB_OFFLINE` | `""` | compose 中固定为 `1`：模型已烘焙进镜像，离线加载，避免每次 crawl 卡在 HF Hub 超时重试 |
| `FETCH_CONTENT` | `true` | Disable to skip full-text fetching (~5x proxy cost) |
| `SIMHASH_THRESHOLD` | `3` | Hamming distance ≤ this = duplicate |
| `CONTENT_MAX_CHARS` | `2000` | Max characters kept from full-text extraction |
| `LOG_DIR` | `logs/` | File log output directory |
| `HTTP_PROXY` / `HTTPS_PROXY` | empty | Scrapy reads these directly |

## Key Design Decisions

- **Dedup strategy**: kNN cosine search (when vectors available) or BM25 `match` query recall top-5 candidates from Elasticsearch, then SimHash Hamming distance comparison. In-batch memory cache prevents same-round duplicates without network calls.
- **Vector embeddings are optional**: If `EMBED_MODEL` is empty, `EmbedPipeline` raises `NotConfigured` and is skipped; dedup falls back to BM25 title match.
- **IK 分词**: Index uses `ik_max_word` for indexing and `ik_smart` for search, enabling precise Chinese tokenization.
- **Spider startup stagger**: `main.py` uses `callLater(0/2/4/6/8/10/12/14/16)` to avoid concurrent ES write conflicts on first run.
- **Proxy**: `HTTP_PROXY` env var activates `HttpProxyMiddleware`; individual requests can override via `meta={"proxy": "..."}`.
- **Kibana log monitoring**: `_ESLogHandler` in `main.py` uses a bounded queue (500 entries) + single background worker thread to ship DEBUG+ logs to the `crawler_log` ES index (pre-created with explicit mapping). Each record becomes one JSON doc: `@timestamp`(UTC) / `level` / `logger` / `service="crawler"` / `msg`(plain message, no embedded timestamp) + trace keys `run_id` / `spider` / `stage` / `duration_ms` / `in_count` / `out_count` + `exc`. Legacy fields `message` / `exception` stay in the mapping for old docs but are no longer written. Captured loggers: `hot_crawler.*`, `__main__`, and the nine spider-named loggers — Scrapy framework logs are excluded by attaching the handler directly to those loggers rather than root. Stage events: `crawl.start` / `crawl.done` / `crawl.failed` (per `_crawl` round, with `run_id`), `crawl.parse_done` (spiders), `crawl.fetch_done` / `crawl.embed_done` / `crawl.dedup_done` / `crawl.es_write_done` (pipeline `close_spider`). ES write failures and queue overflow fall back to `_internal_logger` (root → file). Create a Kibana Data View with index pattern `crawler_log` and timestamp `@timestamp`.
- **Scrapy 2.13+ compatibility**: All pipeline hook methods (`open_spider`, `close_spider`, `process_item`) use the new signature without the `spider` argument — Scrapy 2.13+ detects this via `inspect` and skips passing it. Don't add `spider` back.
- **juejin.cn SSL**: Module-level `_NOVERIFY_CTX` / `_NOVERIFY_HOSTS` in `news_rss.py` bypass TLS verification for juejin.cn due to OpenSSL incompatibility inside the Docker container.

## Development

**Lint and format:**
```bash
ruff check .
ruff format .
```

**View file logs:**
```bash
tail -f logs/crawler.log
```

**Kibana log monitoring**: Create a Data View with index pattern `crawler_log`, timestamp `@timestamp`. Fields: `level`（keyword）、`logger`（keyword）、`service`（keyword，恒为 `crawler`）、`msg`（text）、`run_id`/`spider`/`stage`（keyword）、`duration_ms`/`in_count`/`out_count`（integer）、`exc`（text，有异常时才有）。旧文档另有 `message`/`exception` 字段（历史兼容）。

## Prism Integration

This crawler feeds the `hot_news` ES index consumed by [Prism](https://github.com/404-error-notfound/Prism). When Prism's orchestrator finds ≥ `hot_index_min_hits` (default 3) results in ES, it returns them directly (<10ms), skipping the SearXNG cold path. Set `HOT_INDEX_ENABLED=true` in Prism to activate.

## Agent skills

### Issue tracker

Issues live in GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-label vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout — one `CONTEXT.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## CLAUDE.md 维护

使用 `/enhance-claude-md` 命令可以分析和增强本文件：

- **分析现有文件**：计算质量评分（0-100），找出缺失章节并给出改进建议
- **增强内容**：自动补充项目结构图、环境变量、架构说明等缺失部分
- **模块化支持**：如项目结构复杂，可生成 `backend/CLAUDE.md`、`frontend/CLAUDE.md` 等子目录文件

每次完成重大功能迭代、重构或新增依赖后，建议重新运行 `/enhance-claude-md` 保持文档同步。
