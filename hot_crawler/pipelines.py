"""
Pipeline 执行顺序：
  ContentFetchPipeline (200) → EmbedPipeline (300) → DedupPipeline (400) → ESPipeline (500)
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from datetime import datetime, timezone

from elasticsearch import Elasticsearch, helpers
from itemadapter import ItemAdapter
from scrapy.exceptions import DropItem, NotConfigured

logger = logging.getLogger(__name__)


def _spider_name(crawler) -> str:
    """Scrapy 2.13+ 的 pipeline 钩子不再传 spider，从 crawler.spider 取名（crawl 开始后才有）。"""
    spider = getattr(crawler, "spider", None)
    return getattr(spider, "name", "") or ""


def _stage_log(msg: str, crawler, stage: str, in_count: int, out_count: int, t0: float):
    """统一的阶段事件日志（crawl.<stage>_done），字段与 ES 日志规范对齐。"""
    logger.info(
        msg, in_count, out_count,
        extra={
            "stage": stage,
            "spider": _spider_name(crawler),
            "in_count": in_count,
            "out_count": out_count,
            "duration_ms": int((time.monotonic() - t0) * 1000) if t0 else 0,
        },
    )

# 跳过这些 URL — 搜索聚合页 / 视频页无法提取有效正文
_SKIP_URL_PREFIXES = (
    "https://www.baidu.com/s?",
    "https://baidu.com/s?",
    "https://www.bilibili.com/video/",
    "https://search.bilibili.com/",
)

# 正文质量阈值
_MIN_CONTENT_LEN = 100

_JUNK_PHRASES = frozenset([
    "网络不给力", "请稍后重试", "返回首页", "问题反馈",
    "页面不存在", "访问受限", "服务暂不可用",
    "需要允许", "启用javascript", "允许该网站执行",
    "enable javascript", "please enable javascript", "javascript is disabled",
    # 导航栏 / 菜单被误提取（gcores 等）
    "下载机核 app", "gpass会员", "播客 文章 视频",
])

_INDEX_MAPPING = {
    "settings": {
        "analysis": {
            "analyzer": {
                "ik_text": {"type": "custom", "tokenizer": "ik_max_word"}
            }
        }
    },
    "mappings": {
        "properties": {
            "id":              {"type": "keyword"},
            "title":           {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"},
            "snippet":         {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"},
            "content":         {"type": "text", "analyzer": "ik_max_word", "search_analyzer": "ik_smart"},
            "url":             {"type": "keyword"},
            "source":          {"type": "keyword"},
            "heat_score":      {"type": "integer"},
            "simhash":         {"type": "long"},
            "crawled_at":      {"type": "date"},
            "crawled_at_ts":   {"type": "long"},
            "published_at":    {"type": "date", "ignore_malformed": True},
            "published_at_ts": {"type": "long"},
            "vectors":         {"type": "dense_vector", "dims": 512, "index": True, "similarity": "cosine"},
        }
    },
}


def _make_es(url: str, user: str, password: str) -> Elasticsearch:
    kwargs: dict = {"hosts": [url]}
    if user and password:
        kwargs["basic_auth"] = (user, password)
    return Elasticsearch(**kwargs)



# ── 正文抓取 ─────────────────────────────────────────────────

class ContentFetchPipeline:
    """三级正文提取：trafilatura → readability-lxml → crawl4ai (Playwright)。"""

    def __init__(self, fetch_content: bool, max_chars: int):
        self.fetch_content = fetch_content
        self.max_chars = max_chars
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._crawler = None
        self._scrapy_crawler = None
        self._t0 = 0.0
        self._in_count = 0
        self._out_count = 0

    @classmethod
    def from_crawler(cls, crawler):
        pipe = cls(
            fetch_content=crawler.settings.getbool("FETCH_CONTENT", True),
            max_chars=crawler.settings.getint("CONTENT_MAX_CHARS", 2000),
        )
        pipe._scrapy_crawler = crawler
        return pipe

    def open_spider(self):
        self._t0 = time.monotonic()
        if not self.fetch_content:
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        future = asyncio.run_coroutine_threadsafe(self._start_crawler(), self._loop)
        try:
            future.result(timeout=60)
        except Exception as e:
            logger.warning("crawl4ai start failed: %s", e)

    def close_spider(self):
        if self._crawler and self._loop:
            future = asyncio.run_coroutine_threadsafe(self._stop_crawler(), self._loop)
            try:
                future.result(timeout=10)
            except Exception:
                pass
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)
        _stage_log("crawl.fetch_done: %d in / %d with content",
                   self._scrapy_crawler, "fetch", self._in_count, self._out_count, self._t0)

    async def _start_crawler(self):
        try:
            from crawl4ai import AsyncWebCrawler, BrowserConfig
            cfg = BrowserConfig(headless=True, verbose=False)
            self._crawler = AsyncWebCrawler(config=cfg)
            await self._crawler.start()
            logger.info("crawl4ai browser started")
        except Exception as e:
            logger.warning("crawl4ai unavailable: %s", e)
            self._crawler = None

    async def _stop_crawler(self):
        if self._crawler:
            try:
                await self._crawler.close()
            except Exception:
                pass

    # ── 内容质量 ──────────────────────────────────────────────

    def _is_garbage(self, text: str) -> bool:
        if not text or len(text) < _MIN_CONTENT_LEN:
            return True
        sample = text[:300].lower()
        return any(phrase in sample for phrase in _JUNK_PHRASES)

    # ── 三级提取 ──────────────────────────────────────────────

    def _fetch_tier1_2(self, url: str) -> tuple[str | None, str | None]:
        """Tier 1: trafilatura；失败则 Tier 2: readability-lxml（复用同一 HTML）。"""
        try:
            import trafilatura
            html = trafilatura.fetch_url(url)
            if not html:
                return None, None

            text = trafilatura.extract(html, include_comments=False, include_tables=False)
            if text and not self._is_garbage(text):
                return text[: self.max_chars], html

            try:
                from readability import Document
                import lxml.html as lh
                doc_text = lh.document_fromstring(Document(html).summary()).text_content()
                if doc_text and not self._is_garbage(doc_text):
                    paragraphs = [p.strip() for p in doc_text.split("\n") if p.strip()]
                    return "\n\n".join(paragraphs)[: self.max_chars], html
            except Exception as e:
                logger.info("readability failed: %s", e)

            return None, html
        except Exception as e:
            logger.info("trafilatura fetch failed %s: %s", url, e)
            return None, None

    def _fetch_tier3(self, url: str) -> str | None:
        """Tier 3: crawl4ai (Playwright) — 处理 JS 渲染 / 反爬页面。
        正文是硬需求，超时给足（60s），慢可以接受。"""
        if not self._crawler or not self._loop:
            return None
        future = asyncio.run_coroutine_threadsafe(self._run_crawl4ai(url), self._loop)
        try:
            return future.result(timeout=60)
        except Exception as e:
            logger.info("crawl4ai sync failed %s: %s", url, e)
            return None

    async def _run_crawl4ai(self, url: str) -> str | None:
        try:
            from crawl4ai import CrawlerRunConfig, CacheMode
            run_cfg = CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                word_count_threshold=10,
                remove_overlay_elements=True,
                excluded_tags=["nav", "footer", "header", "aside", "script", "style"],
            )
            result = await asyncio.wait_for(
                self._crawler.arun(url=url, config=run_cfg),
                timeout=45,
            )
            if result.success and result.markdown:
                md = result.markdown.fit_markdown
                if md and not self._is_garbage(md):
                    return md[: self.max_chars]
        except Exception as e:
            logger.info("crawl4ai failed %s: %s", url, e)
        return None

    # ── 主流程 ────────────────────────────────────────────────

    def process_item(self, item):
        self._in_count += 1
        result = self._process_item(item)
        if ItemAdapter(result).get("content"):
            self._out_count += 1
        return result

    def _process_item(self, item):
        adapter = ItemAdapter(item)
        if not self.fetch_content:
            adapter["content"] = adapter.get("content") or ""
            return item
        if adapter.get("content"):
            return item
        url = adapter.get("url", "")
        if not url or url.startswith(_SKIP_URL_PREFIXES):
            adapter["content"] = ""
            return item

        content, _ = self._fetch_tier1_2(url)
        if content:
            adapter["content"] = content
            return item

        content = self._fetch_tier3(url)
        adapter["content"] = content or ""
        return item


# ── 向量生成 ─────────────────────────────────────────────────

class EmbedPipeline:
    def __init__(self, model_name: str):
        self.model_name = model_name
        self._model = None
        self._scrapy_crawler = None
        self._t0 = 0.0
        self._in_count = 0
        self._out_count = 0

    @classmethod
    def from_crawler(cls, crawler):
        model = crawler.settings.get("EMBED_MODEL", "")
        if not model:
            raise NotConfigured("EMBED_MODEL not set, skipping EmbedPipeline")
        pipe = cls(model)
        pipe._scrapy_crawler = crawler
        return pipe

    def open_spider(self):
        self._t0 = time.monotonic()
        try:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.model_name)
            logger.info("embedder loaded: %s", self.model_name)
        except Exception as e:
            logger.warning("embedder load failed: %s", e)

    def close_spider(self):
        _stage_log("crawl.embed_done: %d in / %d embedded",
                   self._scrapy_crawler, "embed", self._in_count, self._out_count, self._t0)

    def process_item(self, item):
        self._in_count += 1
        if not self._model:
            return item
        adapter = ItemAdapter(item)
        text = " ".join(filter(None, [
            adapter.get("title", ""),
            adapter.get("snippet", ""),
            (adapter.get("content") or "")[:500],
        ]))
        try:
            vec = self._model.encode(text, normalize_embeddings=True)
            adapter["vectors"] = vec.tolist()
            self._out_count += 1
        except Exception as e:
            logger.debug("embed failed: %s", e)
        return item


# ── ES 去重 ──────────────────────────────────────────────────

class DedupPipeline:
    """
    两步去重：
      1. 同批次内存缓存（零网络开销）
      2. ES kNN（有向量）或 BM25（无向量）召回 5 条候选 → SimHash 海明距离比对
    """
    def __init__(self, es_url: str, es_user: str, es_password: str,
                 index_name: str, threshold: int):
        self.es_url = es_url
        self.es_user = es_user
        self.es_password = es_password
        self.index_name = index_name
        self.threshold = threshold
        self._batch_seen: list[int] = []
        self._scrapy_crawler = None
        self._t0 = 0.0
        self._in_count = 0
        self._out_count = 0

    @classmethod
    def from_crawler(cls, crawler):
        pipe = cls(
            es_url=crawler.settings.get("ES_URL", "http://localhost:9200"),
            es_user=crawler.settings.get("ES_USER", ""),
            es_password=crawler.settings.get("ES_PASSWORD", ""),
            index_name=crawler.settings.get("ES_INDEX", "hot_news"),
            threshold=crawler.settings.getint("SIMHASH_THRESHOLD", 3),
        )
        pipe._scrapy_crawler = crawler
        return pipe

    def open_spider(self):
        self._t0 = time.monotonic()
        self._es = _make_es(self.es_url, self.es_user, self.es_password)

    def close_spider(self):
        _stage_log("crawl.dedup_done: %d in / %d kept",
                   self._scrapy_crawler, "dedup", self._in_count, self._out_count, self._t0)
        self._es.close()

    def _fetch_candidate_fingerprints(self, title: str, vector: list[float] | None) -> list[int]:
        try:
            if vector:
                resp = self._es.search(index=self.index_name, body={
                    "knn": {
                        "field": "vectors",
                        "query_vector": vector,
                        "k": 5,
                        "num_candidates": 50,
                    },
                    "_source": ["simhash"],
                    "size": 5,
                })
            else:
                resp = self._es.search(index=self.index_name, body={
                    "query": {"match": {"title": {"query": title}}},
                    "_source": ["simhash"],
                    "size": 5,
                })
            return [
                h["_source"]["simhash"]
                for h in resp["hits"]["hits"]
                if isinstance(h["_source"].get("simhash"), int)
            ]
        except Exception as e:
            logger.debug("dedup candidate fetch failed: %s", e)
            return []

    def process_item(self, item):
        from hot_crawler.fingerprint import fingerprint_text, is_duplicate

        self._in_count += 1
        adapter = ItemAdapter(item)
        title  = adapter.get("title", "")
        content = adapter.get("content", "")
        vector  = adapter.get("vectors")

        fp = fingerprint_text(title, content)

        drop_extra = {"stage": "dedup", "spider": _spider_name(self._scrapy_crawler)}
        if is_duplicate(fp, self._batch_seen, self.threshold):
            logger.info("crawl.dedup_drop(batch): %s", title[:30], extra=drop_extra)
            raise DropItem(f"duplicate(batch): {title[:30]}")

        candidates = self._fetch_candidate_fingerprints(title, vector)
        if is_duplicate(fp, candidates, self.threshold):
            logger.info("crawl.dedup_drop(index): %s", title[:30], extra=drop_extra)
            raise DropItem(f"duplicate(index): {title[:30]}")

        adapter["simhash"] = fp
        self._batch_seen.append(fp)
        self._out_count += 1
        return item


# ── ES 写入 ──────────────────────────────────────────────────

class ESPipeline:
    def __init__(self, es_url: str, es_user: str, es_password: str, index_name: str):
        self.es_url = es_url
        self.es_user = es_user
        self.es_password = es_password
        self.index_name = index_name
        self._batch: list[dict] = []
        self._batch_size = 50
        self._scrapy_crawler = None
        self._t0 = 0.0
        self._in_count = 0
        self._out_count = 0

    @classmethod
    def from_crawler(cls, crawler):
        pipe = cls(
            es_url=crawler.settings.get("ES_URL", "http://localhost:9200"),
            es_user=crawler.settings.get("ES_USER", ""),
            es_password=crawler.settings.get("ES_PASSWORD", ""),
            index_name=crawler.settings.get("ES_INDEX", "hot_news"),
        )
        pipe._scrapy_crawler = crawler
        return pipe

    def open_spider(self):
        self._t0 = time.monotonic()
        self._es = _make_es(self.es_url, self.es_user, self.es_password)
        self._ensure_index()

    def _ensure_index(self):
        try:
            if not self._es.indices.exists(index=self.index_name):
                self._es.indices.create(index=self.index_name, body=_INDEX_MAPPING)
                logger.info("ES index created: %s", self.index_name)
        except Exception as e:
            logger.warning("ES index init failed: %s", e)

    def close_spider(self):
        if self._batch:
            self._flush()
        _stage_log("crawl.es_write_done: %d in / %d written",
                   self._scrapy_crawler, "es_write", self._in_count, self._out_count, self._t0)
        self._es.close()

    def process_item(self, item):
        self._in_count += 1
        adapter = ItemAdapter(item)
        url = adapter.get("url") or adapter.get("title", "")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        now_ts = int(now_dt.timestamp())
        pub_iso = adapter.get("published_at") or now
        try:
            pub_ts = int(datetime.fromisoformat(pub_iso.replace("Z", "+00:00")).timestamp())
        except Exception:
            pub_ts = now_ts

        doc_id = hashlib.sha1(url.encode()).hexdigest()[:16]
        doc: dict = {
            "id":              doc_id,
            "title":           adapter.get("title", ""),
            "snippet":         adapter.get("snippet", ""),
            "content":         adapter.get("content") or adapter.get("snippet", ""),
            "url":             adapter.get("url", ""),
            "source":          adapter.get("source", ""),
            "heat_score":      adapter.get("heat_score", 0),
            "simhash":         adapter.get("simhash", 0),
            "crawled_at":      now,
            "crawled_at_ts":   now_ts,
            "published_at":    pub_iso,
            "published_at_ts": pub_ts,
        }
        if adapter.get("vectors"):
            doc["vectors"] = adapter["vectors"]

        self._batch.append({"_index": self.index_name, "_id": doc_id, "_source": doc})
        if len(self._batch) >= self._batch_size:
            self._flush()
        return item

    def _flush(self):
        try:
            success, errors = helpers.bulk(self._es, self._batch, raise_on_error=False)
            if errors:
                logger.error("ES bulk errors: %s", errors[:3])
            self._out_count += success
            logger.info("ES: wrote %d docs", success)
        except Exception as e:
            logger.error("ES write failed: %s", e)
        finally:
            self._batch.clear()
