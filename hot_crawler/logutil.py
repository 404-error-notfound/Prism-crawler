"""日志初始化 — 调度进程（main.py）与爬虫子进程（scrapy crawl）共用。

子进程隔离调度后，爬虫日志不再经过 main.py，因此日志装配下沉到
hot_crawler.settings 导入时执行（scrapy crawl 与 main.py 都会加载 settings）。

- 文件日志：RotatingFileHandler 非多进程安全，按进程角色分文件——
  调度进程写 logs/crawler.log，爬虫子进程写 logs/crawler-<spider>.log
  （同一 spider 不会并发运行，安全）。
- ES 日志：_ESLogHandler（有界队列 + 后台线程）把 DEBUG+ 日志写入
  crawler_log 索引供 Kibana 查看，只挂 hot_crawler.* / __main__ / spider 名
  logger，Scrapy 框架日志不进 ES。
"""
from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import traceback
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

_internal_logger = logging.getLogger("hot_crawler.logutil")

# spider 名即其 logger 名（scrapy.Spider.logger = getLogger(self.name)），
# 挂到这些 logger 上 spider 日志才能进 ES；Scrapy 框架日志（scrapy/twisted/urllib3）不挂，不进 ES
_SPIDER_LOGGERS = (
    "news_rss", "baidu", "toutiao", "bilibili", "bilibili_hot",
    "eastmoney_flash", "ths_flash", "nfra", "cls_telegraph",
    "sina_flash", "wallstreetcn", "jinshi_flash", "stcn_flash",
    "fxbaogao", "hibor",
)


def _process_role() -> str:
    """爬虫子进程返回 spider 名，其他进程（调度器/shell/列表命令等）返回空串。"""
    argv = sys.argv
    if "crawl" in argv:
        idx = argv.index("crawl")
        if idx + 1 < len(argv) and not argv[idx + 1].startswith("-"):
            return argv[idx + 1]
    return ""


class _ESLogHandler(logging.Handler):
    """将 DEBUG 及以上日志异步写入 ES 日志索引（仅 hot_crawler.* / __main__ / spider 名），供 Kibana 查看。

    每条日志一个 JSON 文档，字段与 prism/proxy-hub 日志规范对齐：
      @timestamp(UTC ISO8601) / level / logger / service="crawler" / msg(纯消息，无内嵌时间戳)
      + record 上若存在的追踪键 run_id / spider / stage / duration_ms / in_count / out_count
      + 异常 exc（traceback 字符串）
    message/exception 为旧字段名，仅保留在 mapping 中兼容历史文档，新文档不再写入。
    """

    _MAX_QUEUE = 500
    # emit 时从 record 上透传的追踪字段（有才写）
    _EXTRA_FIELDS = ("run_id", "spider", "stage", "duration_ms", "in_count", "out_count")
    _LOG_INDEX_MAPPING = {
        "mappings": {
            "properties": {
                "@timestamp":  {"type": "date"},
                "level":       {"type": "keyword"},
                "logger":      {"type": "keyword"},
                "service":     {"type": "keyword"},
                "msg":         {"type": "text"},
                "message":     {"type": "text"},  # legacy：旧文档字段，保留不删
                "run_id":      {"type": "keyword"},
                "spider":      {"type": "keyword"},
                "stage":       {"type": "keyword"},
                "duration_ms": {"type": "integer"},
                "in_count":    {"type": "integer"},
                "out_count":   {"type": "integer"},
                "exc":         {"type": "text"},
                "exception":   {"type": "text"},  # legacy：旧文档字段，保留不删
            }
        }
    }

    def __init__(self, es_url: str, es_user: str, es_password: str, index_name: str):
        super().__init__(level=logging.DEBUG)
        from hot_crawler.pipelines import _make_es
        self._es = _make_es(es_url, es_user, es_password)
        self._index_name = index_name
        self._queue: queue.Queue = queue.Queue(maxsize=self._MAX_QUEUE)
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def _ensure_index(self):
        try:
            if not self._es.indices.exists(index=self._index_name):
                self._es.indices.create(index=self._index_name, body=self._LOG_INDEX_MAPPING)
        except Exception as e:
            _internal_logger.warning("index init failed: %s", e)

    def _run(self):
        self._ensure_index()
        while True:
            doc = self._queue.get()
            if doc is None:
                break
            try:
                self._es.index(index=self._index_name, document=doc)
            except Exception as exc:
                _internal_logger.warning("ES write failed: %s", exc)

    def emit(self, record: logging.LogRecord):
        try:
            doc = {
                "@timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                "level":      record.levelname,
                "logger":     record.name,
                "service":    "crawler",
                "msg":        record.getMessage(),
            }
            for key in self._EXTRA_FIELDS:
                val = getattr(record, key, None)
                if val is None:
                    continue
                if key == "spider" and not isinstance(val, str):
                    # Scrapy 的 SpiderLoggerAdapter 注入的是 Spider 实例，取名字
                    val = getattr(val, "name", None) or str(val)
                doc[key] = val
            if record.exc_info and record.exc_info[0]:
                doc["exc"] = "".join(traceback.format_exception(*record.exc_info))
            self._queue.put_nowait(doc)
        except queue.Full:
            _internal_logger.warning("queue full, log record dropped")
        except Exception:
            pass

    def close(self):
        self._queue.put(None)
        super().close()


def _attach_file_logger():
    """调度进程 → logs/crawler.log；爬虫子进程 → logs/crawler-<spider>.log。
    保留最近 10 个文件，每个 10MB。"""
    role = _process_role()
    filename = f"crawler-{role}.log" if role else "crawler.log"
    log_dir = Path(os.getenv("LOG_DIR", "logs"))
    log_dir.mkdir(exist_ok=True)
    handler = RotatingFileHandler(
        log_dir / filename,
        maxBytes=10 * 1024 * 1024,
        backupCount=10,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(handler)


def _attach_es_logger():
    url        = os.getenv("ES_URL",       "http://localhost:9200")
    user       = os.getenv("ES_USER",      "")
    pwd        = os.getenv("ES_PASSWORD",  "")
    index_name = os.getenv("ES_LOG_INDEX", "crawler_log")
    handler = _ESLogHandler(url, user, pwd, index_name)
    # 挂到自己的 logger，Scrapy 框架日志不会触达
    for name in ("hot_crawler", "__main__", *_SPIDER_LOGGERS):
        lg = logging.getLogger(name)
        lg.setLevel(logging.DEBUG)
        lg.addHandler(handler)
    logging.getLogger(__name__).info("ES log handler attached (index: %s, level: DEBUG+)", index_name)


def setup_logging():
    """幂等装配文件日志 + ES 日志。settings 导入时调用，每个进程只执行一次。"""
    root = logging.getLogger()
    if getattr(root, "_hot_crawler_logging_attached", False):
        return
    root._hot_crawler_logging_attached = True
    load_dotenv()
    _attach_file_logger()
    _attach_es_logger()
