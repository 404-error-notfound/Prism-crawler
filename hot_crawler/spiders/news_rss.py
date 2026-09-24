"""
RSS 热榜聚合 Spider（每60分钟调度一次）

热榜类（via RSSHub）：知乎日报、36氪快讯、IT之家、虎嗅
  注：微博/知乎热榜需登录cookie；抽屉新热榜(chouti)上游已失效（RSSHub 路由 503），
      财联社电报已改直连（见 finance.py）；
      财新 /caixin/latest 路由上游已失效（RSSHub 503），故不加；
      虎嗅有阿里 WAF JS 挑战，但 RSSHub 路由可穿透（本地容器实测正常）
新闻/资讯（官方 RSS）：澎湃、网易、腾讯、少数派、爱范儿、机核、掘金

RSSHub 路由使用自建实例（RSSHUB_BASE），不依赖公共 rsshub.app。
"""
from __future__ import annotations

import os
import re
from datetime import timezone
from email.utils import parsedate_to_datetime

import feedparser
import scrapy

from hot_crawler.items import HotItem

_HTML_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")


def _strip_html(text: str) -> str:
    text = _HTML_TAG.sub(" ", text)
    return _WHITESPACE.sub(" ", text).strip()

_RSSHUB = os.getenv("RSSHUB_BASE", "https://rsshub.app")

# 注：juejin.cn 曾在旧容器内 TLS 握手失败，历史上用 meta["ssl_context"] 绕过——
# 但 Scrapy 从不读这个 meta 键（死代码，从未生效），且 Scrapy 默认就不校验证书。
# juejin.cn 现用现代 OpenSSL 握手正常（curl 验证 200），故移除该死代码。

# (source_name, url, ttl_minutes)
_FEEDS: list[tuple[str, str, int]] = [
    # ── 热榜（RSSHub 自建实例）───────────────────────────────
    ("zhihu_daily", f"{_RSSHUB}/zhihu/daily",             1440),
    ("36kr",        f"{_RSSHUB}/36kr/newsflashes",         120),
    ("ithome",      f"{_RSSHUB}/ithome/ranking/24h",       120),
    # 虎嗅有 WAF JS 挑战，但 RSSHub 路由可穿透（本地容器实测 20 条）。
    # 财新 /caixin/latest 路由上游已失效（RSSHub 返回 503），故不加。
    ("huxiu",       f"{_RSSHUB}/huxiu/article",            120),
    # ── 新闻/资讯（官方 RSS）─────────────────────────────────
    ("pengpai",  "https://www.thepaper.cn/rss_channel.jsp?cat_id=25462", 1440),
    ("netease",  "https://news.163.com/special/0001386F/rss_newstop.xml", 1440),
    ("tencent",  "https://news.qq.com/rss/index.xml",                     1440),
    ("sspai",    "https://sspai.com/feed",                                  120),
    ("ifanr",    "https://www.ifanr.com/feed",                              120),
    ("gcores",   "https://www.gcores.com/rss",                             1440),
    ("juejin",   "https://juejin.cn/rss",                                   120),
]


def _parse_date(entry) -> str | None:
    for attr in ("published", "updated"):
        val = getattr(entry, attr, None)
        if val:
            try:
                return parsedate_to_datetime(val).astimezone(timezone.utc).isoformat()
            except Exception:
                pass
    return None


class NewsRssSpider(scrapy.Spider):
    name = "news_rss"

    async def start(self):
        for source, url, ttl in _FEEDS:
            yield scrapy.Request(
                url,
                callback=self.parse,
                cb_kwargs={"source": source},
            )

    def parse(self, response, source: str):
        feed = feedparser.parse(response.text[:5_000_000])
        count = 0
        for rank, entry in enumerate(feed.entries[:30], start=1):
            title = getattr(entry, "title", "").strip()
            link = getattr(entry, "link", "")
            if not title or not link:
                continue
            summary = _strip_html(getattr(entry, "summary", "")[:10000])
            count += 1
            yield HotItem(
                title=title,
                url=link,
                source=source,
                heat_score=rank,
                snippet=summary[:300],
                content="",
                published_at=_parse_date(entry),
            )
        self.logger.info(
            "crawl.parse_done: %s %d items", source, count,
            extra={"stage": "parse", "out_count": count},
        )
