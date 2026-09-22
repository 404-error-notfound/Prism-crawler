from __future__ import annotations

import os
from dotenv import load_dotenv

load_dotenv()

BOT_NAME = "hot_crawler"
SPIDER_MODULES = ["hot_crawler.spiders"]
NEWSPIDER_MODULE = "hot_crawler.spiders"

# ── 基础行为 ──────────────────────────────────────────────────
ROBOTSTXT_OBEY = False
DOWNLOAD_DELAY = 0.3
RANDOMIZE_DOWNLOAD_DELAY = True
CONCURRENT_REQUESTS = 8
CONCURRENT_REQUESTS_PER_DOMAIN = 4
COOKIES_ENABLED = True
TELNETCONSOLE_ENABLED = False

# ── 请求头 ────────────────────────────────────────────────────
DEFAULT_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# ── 代理 ──────────────────────────────────────────────────────
_PROXY = os.getenv("HTTP_PROXY", "")
if _PROXY:
    DOWNLOADER_MIDDLEWARES = {
        "scrapy.downloadermiddlewares.httpproxy.HttpProxyMiddleware": 110,
    }
    # Scrapy 的 HttpProxyMiddleware 直接读取环境变量 http_proxy / https_proxy
    # 也可以在 spider 的 meta 里单独指定：meta={"proxy": "http://..."}

# ── 重试 ──────────────────────────────────────────────────────
RETRY_ENABLED = True
RETRY_TIMES = 2
RETRY_HTTP_CODES = [500, 502, 503, 504, 408, 429]

# ── 超时 ──────────────────────────────────────────────────────
DOWNLOAD_TIMEOUT = 15

# ── 响应体大小上限 ─────────────────────────────────────────────
# Scrapy 默认单响应体上限 1GB——上游返回畸形/超大响应时 8 个并发可瞬间撑爆
# 进程内存（compose mem_limit 3g 会直接 OOM 杀容器）。本站列表/JSON 都在 MB 级。
DOWNLOAD_MAXSIZE = 5 * 1024 * 1024
DOWNLOAD_WARNSIZE = 2 * 1024 * 1024

# ── Pipeline（顺序即执行顺序）────────────────────────────────
ITEM_PIPELINES = {
    "hot_crawler.pipelines.ContentFetchPipeline": 200,  # 正文抓取
    "hot_crawler.pipelines.EmbedPipeline":        300,  # 向量生成（dedup 需要用）
    "hot_crawler.pipelines.DedupPipeline":        400,  # 余弦+SimHash 去重
    "hot_crawler.pipelines.ESPipeline":           500,  # 写入 Elasticsearch
}

# ── SimHash 去重 ──────────────────────────────────────────────
# 海明距离阈值：≤3 视为重复（0=完全相同，3=高度相似）
SIMHASH_THRESHOLD = int(os.getenv("SIMHASH_THRESHOLD", "3"))

# ── Elasticsearch ─────────────────────────────────────────────
ES_URL      = os.getenv("ES_URL",      "http://localhost:9200")
ES_USER     = os.getenv("ES_USER",     "")
ES_PASSWORD = os.getenv("ES_PASSWORD", "")
ES_INDEX    = os.getenv("ES_INDEX",    "hot_news")

# ── 正文抓取 ──────────────────────────────────────────────────
FETCH_CONTENT         = os.getenv("FETCH_CONTENT", "true").lower() == "true"
CONTENT_MAX_CHARS     = int(os.getenv("CONTENT_MAX_CHARS", "2000"))

# ── 向量模型 ──────────────────────────────────────────────────
# 留空则跳过向量生成
EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")

# ── 日志 ──────────────────────────────────────────────────────
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
from hot_crawler import logutil  # noqa: E402
LOG_FORMAT = logutil.LOG_FORMAT

# settings 在调度进程（main.py）和爬虫子进程（scrapy crawl）中都会被 import，
# 在此处装配日志（幂等），保证两种进程的日志都进文件 + ES。
# 文件按进程角色分：调度进程 crawler.log，子进程 crawler-<spider>.log。
logutil.setup_logging()
