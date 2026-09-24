"""
财经快讯 Spider（JSON API，无官方 RSS）

- EastmoneyFlashSpider: 东方财富 7×24 快讯（每30分钟调度一次）
- ThsFlashSpider:       同花顺快讯（每30分钟调度一次）
- ClsTelegraphSpider:   财联社电报（每30分钟调度一次）
- NfraSpider:           国家金融监督管理总局 新闻发布（每60分钟调度一次）
- SinaFlashSpider:      新浪财经 7×24 快讯（每30分钟调度一次）
- WallstreetcnSpider:   华尔街见闻 全球宏观信息流（每30分钟调度一次）
- JinshiFlashSpider:    金十数据快讯（每30分钟调度一次）
- StcnFlashSpider:      证券时报快讯（每30分钟调度一次）

快讯类的摘要即全文，预填 content 让 ContentFetchPipeline 跳过正文抓取；
金监总局是公文，留空 content 走正文抓取管线。

注：财联社原本走 RSSHub /cls/telegraph 路由，但镜像内版本的上游接口
（nodeapi/updateTelegraphList）已被财联社下线（404），故改为直连官方
api/cache 接口，签名算法与 RSSHub 新版路由一致：md5(sha1(排序后的query))。
金十 flash-api 必须带 x-app-id/x-version/Origin 头，否则网关直接 502。
"""
from __future__ import annotations

import hashlib
import re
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


_SINA_TITLE = re.compile(r"^【(.+?)】")
_HTML_TAG = re.compile(r"<[^>]+>")


def _epoch_to_iso(value) -> str | None:
    """epoch 秒/毫秒 → UTC ISO"""
    try:
        ts = int(value)
        if ts > 10_000_000_000:  # 毫秒
            ts //= 1000
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class SinaFlashSpider(scrapy.Spider):
    """新浪财经 7×24 快讯：https://finance.sina.com.cn/7x24/"""

    name = "sina_flash"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://finance.sina.com.cn/7x24/",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://zhibo.sina.com.cn/api/zhibo/feed"
            "?page=1&page_size=50&zhibo_id=152&tag_id=0&dire=f&dpc=1",
            callback=self.parse,
        )

    def parse(self, response):
        feed = (((response.json() or {}).get("result") or {}).get("data") or {}).get("feed") or {}
        count = 0
        for entry in feed.get("list") or []:
            if count >= 50:
                break
            text = (entry.get("rich_text") or "").strip()
            url = (entry.get("docurl") or "").strip()
            if not text or not url:
                continue
            m = _SINA_TITLE.match(text)
            title = m.group(1) if m else text[:30]
            count += 1
            yield HotItem(
                title=title,
                url=url,
                source="sina_flash",
                heat_score=0,
                snippet=text[:300],
                content=text,
                published_at=_cst_to_iso(entry.get("create_time", "")),
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class WallstreetcnSpider(scrapy.Spider):
    """华尔街见闻 全球宏观信息流：https://wallstreetcn.com/live/global

    信息流混合 live（快讯）与 article（文章）；均预填 content（live 用
    content_text，article 用 summary），避免正文抓取撞上付费墙。
    """

    name = "wallstreetcn"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://wallstreetcn.com/",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://api-one-wscn.awtmt.com/apiv1/content/information-flow"
            "?channel=global-channel&accept=article&limit=30",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for item in (response.json().get("data") or {}).get("items") or []:
            if count >= 50:
                break
            res = item.get("resource") or {}
            title = (res.get("title") or "").strip()
            url = (res.get("uri") or "").strip()
            if not title or not url:
                continue
            text = (res.get("content_text") or "").strip()
            if not text:
                # article 类型：退而用 summary / content（剥 HTML）
                text = _HTML_TAG.sub(" ", res.get("summary") or res.get("content") or "").strip()
            count += 1
            yield HotItem(
                title=title,
                url=url,
                source="wallstreetcn",
                heat_score=0,
                snippet=text[:300],
                content=text or title,
                published_at=_epoch_to_iso(res.get("display_time")),
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class JinshiFlashSpider(scrapy.Spider):
    """金十数据快讯：https://www.jin10.com/

    flash-api 必须带 x-app-id / x-version / Origin 头，否则网关 502。
    金十快讯没有公开详情页（/flash_detail/{id}.html 为 404），url 用首页
    + fragment 保证 sha1(url) 去重键唯一，点击落在首页快讯区。
    """

    name = "jinshi_flash"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "x-app-id": "rU6QIu7JHe2gOUeR",
            "x-version": "1.0.0",
            "Origin": "https://www.jin10.com",
            "Referer": "https://www.jin10.com/",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1&max_time=&rn=50",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for entry in response.json().get("data") or []:
            if count >= 50:
                break
            data = entry.get("data") or {}
            text = (data.get("content") or "").strip()
            flash_id = entry.get("id") or ""
            if not text or not flash_id:
                continue
            title = (data.get("title") or "").strip()
            content = f"{title} {text}".strip() if title else text
            count += 1
            yield HotItem(
                title=title or text[:30],
                url=f"https://www.jin10.com/#flash-{flash_id}",
                source="jinshi_flash",
                heat_score=0,
                snippet=text[:300],
                content=content,
                published_at=_cst_to_iso(entry.get("time", "")),
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class StcnFlashSpider(scrapy.Spider):
    """证券时报快讯：https://www.stcn.com/article/list/kx.html"""

    name = "stcn_flash"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://www.stcn.com/article/list/kx.html",
            "X-Requested-With": "XMLHttpRequest",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://www.stcn.com/article/list.html?type=kx&page=1",
            callback=self.parse,
        )

    def parse(self, response):
        count = 0
        for entry in response.json().get("data") or []:
            if count >= 50:
                break
            title = (entry.get("title") or "").strip()
            web_url = (entry.get("web_url") or "").strip()
            if not title or not web_url:
                continue
            content = (entry.get("content") or "").strip()
            count += 1
            yield HotItem(
                title=title,
                url=f"https://www.stcn.com{web_url}",
                source="stcn_flash",
                heat_score=0,
                snippet=content[:300],
                content=content or title,
                published_at=_epoch_to_iso(entry.get("time")),
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )
