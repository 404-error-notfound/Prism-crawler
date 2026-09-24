"""
研报 Spider（HTML 列表页 SSR 抓取，每60分钟调度一次）

- FxbaogaoSpider: 发现报告首页最新研报；标题（headline 去品牌前后缀）、发布时间
  （datePublished）和摘要（mainEntity[0].acceptedAnswer.text）都从详情页
  application/ld+json 提取——ContentFetchPipeline 的 trafilatura 对该站会误判
  编码产出乱码，故预填 content 跳过正文抓取管线
- HiborSpider:      慧博投研 宏观/行业 栏目研报；详情页是登录墙，正文抓取只能
  拿到导航模板，故直接从列表页摘要行（td.tab_tdcolor）预填 content

慧博列表页没有结构化发布时间，published_at 留空，以 crawled_at 为准。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import scrapy

from hot_crawler.items import HotItem

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_WHITESPACE = re.compile(r"\s+")

_CST = timezone(timedelta(hours=8))  # 北京时间


def _cst_to_iso(value: str) -> str | None:
    """北京时间字符串 → UTC ISO"""
    try:
        return datetime.strptime(value.strip(), _CST_FMT).replace(tzinfo=_CST).astimezone(timezone.utc).isoformat()
    except (ValueError, AttributeError):
        return None


_CST_FMT = "%Y-%m-%d %H:%M:%S"


class FxbaogaoSpider(scrapy.Spider):
    """发现报告 首页最新研报：https://www.fxbaogao.com/"""

    name = "fxbaogao"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://www.fxbaogao.com/",
        }
    }

    async def start(self):
        yield scrapy.Request("https://www.fxbaogao.com/", callback=self.parse)

    def parse(self, response):
        seen: set[str] = set()
        count = 0
        for a in response.css('a[href^="/detail/"]'):
            if count >= 30:
                break
            href = a.attrib.get("href", "")
            title = (a.attrib.get("title") or "".join(a.css("::text").getall())).strip()
            if not href or not title or href in seen:
                continue
            seen.add(href)
            count += 1
            yield scrapy.Request(
                f"https://www.fxbaogao.com{href}",
                callback=self.parse_detail,
                cb_kwargs={"title": title},
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )

    def parse_detail(self, response, title: str):
        # 详情页含两个 ld+json：Article（headline=带品牌前后缀的标题、datePublished）
        # 和 FAQ（mainEntity[0].acceptedAnswer.text=摘要）
        content = ""
        published_at = None
        for block in response.css('script[type="application/ld+json"]::text').getall():
            try:
                data = json.loads(block)
            except ValueError:
                continue
            headline = (data.get("headline") or "").strip()
            if headline:
                # 格式："发现报告：{真实标题}-发现报告"
                cleaned = headline.removeprefix("发现报告：").removesuffix("-发现报告").strip()
                if cleaned:
                    title = cleaned
                published_at = _cst_to_iso((data.get("datePublished") or "")[:19])
            main = data.get("mainEntity")
            if isinstance(main, list) and main:
                content = ((main[0].get("acceptedAnswer") or {}).get("text") or "").strip()
        yield HotItem(
            title=title,
            url=response.url,
            source="fxbaogao",
            heat_score=0,
            snippet=content[:300],
            content=content or title,
            published_at=published_at,
        )


class HiborSpider(scrapy.Spider):
    """慧博投研 研报列表：https://www.hibor.com.cn/ （宏观 + 行业两个栏目）

    列表行结构：标题行（span.tab_lta a）+ 紧跟的摘要行（td.tab_tdcolor，
    尾部带 [详细] 链接需剔除）。
    """

    name = "hibor"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": _UA,
            "Referer": "https://www.hibor.com.cn/",
        }
    }

    _PAGES = (
        "https://www.hibor.com.cn/microns_13.html",  # 宏观经济
        "https://www.hibor.com.cn/microns_2.html",   # 行业分析
    )

    async def start(self):
        for url in self._PAGES:
            yield scrapy.Request(url, callback=self.parse)

    def parse(self, response):
        count = 0
        for a in response.css("table#tableList span.tab_lta a"):
            if count >= 15:
                break
            href = a.attrib.get("href", "")
            title = "".join(a.css("::text").getall()).strip()
            if not href or not title:
                continue
            parts = a.xpath(
                "ancestor::tr[1]/following-sibling::tr[1]"
                "//td[contains(@class,'tab_tdcolor')]//text()"
            ).getall()
            abstract = _WHITESPACE.sub(" ", "".join(parts)).replace("[详细]", "").strip(" 　")
            count += 1
            yield HotItem(
                title=title,
                url=f"https://www.hibor.com.cn{href}",
                source="hibor",
                heat_score=0,
                snippet=abstract[:300],
                content=abstract or title,  # 预填，跳过正文抓取管线
                published_at=None,
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )
