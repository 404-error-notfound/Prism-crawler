"""百度热搜榜（每30分钟调度一次）"""
import re

import scrapy
from hot_crawler.items import HotItem


class BaiduSpider(scrapy.Spider):
    name = "baidu"
    start_urls = ["https://top.baidu.com/board?tab=realtime"]
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": "https://www.baidu.com/",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    }

    def parse(self, response):
        count = 0
        for rank, card in enumerate(
            response.css("div.category-wrap_iQLoo"), start=1
        ):
            title = card.css("div.c-single-text-ellipsis::text").get("").strip()
            if not title:
                continue
            snippet = card.css("div.hot-desc_1m_jR::text").get("").strip()
            heat_raw = card.css("div.heat-score_1ixCi::text, span.hot-index_1Bl1a::text").get("")
            try:
                raw_heat = int(re.sub(r"\D", "", heat_raw))
            except ValueError:
                raw_heat = 0

            raw_href = card.css("a::attr(href)").get("").strip()
            url = (
                raw_href
                if raw_href.startswith("http") and "baidu.com/s?" not in raw_href
                else f"https://www.baidu.com/s?wd={title}"
            )

            # 搜索聚合页无法抓全文，用 snippet 兜底；真实文章 URL 留空让 pipeline 抓
            is_search_page = "baidu.com/s?" in url
            count += 1
            yield HotItem(
                title=title,
                url=url,
                source="baidu",
                heat_score=rank,
                snippet=snippet,
                content=snippet or title if is_search_page else "",
                extra={"raw_heat": raw_heat},
            )
            if rank >= 30:
                break
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )
