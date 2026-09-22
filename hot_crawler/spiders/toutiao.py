"""今日头条热榜（每30分钟调度一次）"""
import scrapy
from hot_crawler.items import HotItem


class ToutiaoSpider(scrapy.Spider):
    name = "toutiao"
    custom_settings = {
        "DEFAULT_REQUEST_HEADERS": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": "https://www.toutiao.com/",
        }
    }

    async def start(self):
        yield scrapy.Request(
            "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
            callback=self.parse,
        )

    def parse(self, response):
        data = response.json()
        count = 0
        for rank, entry in enumerate(data.get("data") or [], start=1):
            title = entry.get("Title", "").strip()
            if not title:
                continue
            abstract = entry.get("Abstract", "").strip()
            count += 1
            yield HotItem(
                title=title,
                url=entry.get("Url", ""),
                source="toutiao",
                heat_score=rank,
                snippet=abstract,
                # 热榜 API 已不返回 Abstract，且 toutiao 全站反爬（桌面/移动/Playwright
                # 均无法提取），保持预填兜底：content 退化为标题，保住热榜信号
                content=abstract or title,
            )
            if rank >= 30:
                break
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )
