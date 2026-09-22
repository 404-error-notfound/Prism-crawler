"""
财经快讯 Spider（JSON API，无官方 RSS）

- EastmoneyFlashSpider: 东方财富 7×24 快讯（每30分钟调度一次）
- ThsFlashSpider:       同花顺快讯（每30分钟调度一次）
- ClsTelegraphSpider:   财联社电报（每30分钟调度一次）
- NfraSpider:           国家金融监督管理总局 新闻发布（每60分钟调度一次）

快讯类的摘要即全文，预填 content 让 ContentFetchPipeline 跳过正文抓取；
金监总局是公文，留空 content 走正文抓取管线。

注：财联社原本走 RSSHub /cls/telegraph 路由，但镜像内版本的上游接口
（nodeapi/updateTelegraphList）已被财联社下线（404），故改为直连官方
api/cache 接口，签名算法与 RSSHub 新版路由一致：md5(sha1(排序后的query))。
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone

import scrapy

from hot_crawler.items import HotItem

_CST = timezone(timedelta(hours=8))  # 北京时间

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _cst_to_iso(value: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> str | None:
    """北京时间字符串 → UTC ISO"""
    try:
        return datetime.strptime(value.strip(), fmt).replace(tzinfo=_CST).astimezone(timezone.utc).isoformat()
    except (ValueError, AttributeError):
        return None


class EastmoneyFlashSpider(scrapy.Spider):
    """东方财富 7×24 快讯：https://kuaixun.eastmoney.com/7_24.html"""

    name = "eastmoney_flash"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://kuaixun.eastmoney.com/",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
            f"?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize=20&req_trace={int(time.time() * 1000)}",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for entry in (response.json().get("data") or {}).get("fastNewsList") or []:
            if count >= 50:
                break
            title = entry.get("title", "").strip()
            code = entry.get("code", "")
            if not title or not code:
                continue
            summary = entry.get("summary", "").strip()
            count += 1
            yield HotItem(
                title=title,
                url=f"https://finance.eastmoney.com/a/{code}.html",
                source="eastmoney_flash",
                heat_score=0,
                snippet=summary[:300],
                content=summary or title,
                published_at=_cst_to_iso(entry.get("showTime", "")),
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class ThsFlashSpider(scrapy.Spider):
    """同花顺快讯：https://news.10jqka.com.cn/realtimenews.html"""

    name = "ths_flash"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://news.10jqka.com.cn/realtimenews.html",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://news.10jqka.com.cn/tapp/news/push/stock/?page=1&tag=&track=website",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for entry in (response.json().get("data") or {}).get("list") or []:
            if count >= 50:
                break
            title = entry.get("title", "").strip()
            url = entry.get("url", "")
            if not title or not url:
                continue
            digest = entry.get("digest", "").strip()
            published_at = None
            try:
                published_at = datetime.fromtimestamp(int(entry.get("ctime", "")), tz=timezone.utc).isoformat()
            except (ValueError, TypeError, OverflowError, OSError):
                pass
            count += 1
            yield HotItem(
                title=title,
                url=url,
                source="ths_flash",
                heat_score=0,
                snippet=digest[:300],
                content=digest or title,
                published_at=published_at,
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class ClsTelegraphSpider(scrapy.Spider):
    """财联社电报（全部分类）：https://www.cls.cn/telegraph

    直连官方 api/cache 接口；sign = md5(sha1(排序后 query 字符串))，与 RSSHub 新版路由一致。
    """

    name = "cls_telegraph"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://www.cls.cn/telegraph",
        }
    }

    async def start(self):
        qs = "appName=CailianpressWeb&name=telegraph&os=web&sv=7.7.5"
        sign = hashlib.md5(hashlib.sha1(qs.encode()).hexdigest().encode()).hexdigest()
        yield scrapy.Request(
            f"https://www.cls.cn/api/cache?{qs}&sign={sign}",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for entry in (response.json().get("data") or {}).get("roll_data") or []:
            if count >= 50:
                break
            content = (entry.get("content") or "").strip()
            title = (entry.get("title") or "").strip() or content
            doc_id = entry.get("id")
            url = entry.get("shareurl") or (f"https://www.cls.cn/detail/{doc_id}" if doc_id else "")
            if not title or not url:
                continue
            published_at = None
            try:
                published_at = datetime.fromtimestamp(int(entry.get("ctime", "")), tz=timezone.utc).isoformat()
            except (ValueError, TypeError, OverflowError, OSError):
                pass
            count += 1
            yield HotItem(
                title=title,
                url=url,
                source="cls_telegraph",
                heat_score=0,
                snippet=content[:300],
                content=content or title,
                published_at=published_at,
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class NfraSpider(scrapy.Spider):
    """国家金融监督管理总局 新闻发布：https://www.nfra.gov.cn/ （itemId=925 含全部子栏目）"""

    name = "nfra"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://www.nfra.gov.cn/",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://www.nfra.gov.cn/cbircweb/DocInfo/SelectDocByItemIdAndChild"
            "?itemId=925&pageSize=18&pageIndex=1",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for entry in (response.json().get("data") or {}).get("rows") or []:
            if count >= 50:
                break
            title = entry.get("docTitle", "").strip()
            doc_id = entry.get("docId")
            if not title or not doc_id:
                continue
            count += 1
            yield HotItem(
                title=title,
                url=f"https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId={doc_id}&itemId=925&generaltype=0",
                source="nfra",
                heat_score=0,
                snippet="",
                content="",  # 公文有实际内容，走 ContentFetchPipeline 抓正文
                published_at=_cst_to_iso(entry.get("publishDate", "")),
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )
