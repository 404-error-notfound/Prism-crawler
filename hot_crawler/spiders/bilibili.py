"""B站热门视频排行榜（每30分钟调度一次）"""
import scrapy
from hot_crawler.items import HotItem

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",
}


class BilibiliSpider(scrapy.Spider):
    """B站全站排行榜 TOP30"""
    name = "bilibili"
    custom_settings = {"DEFAULT_REQUEST_HEADERS": _HEADERS}

    async def start(self):
        yield scrapy.Request(
            "https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all",
            callback=self.parse_ranking,
        )

    def parse_ranking(self, response):
        items = (response.json().get("data") or {}).get("list") or []
        count = 0
        for rank, entry in enumerate(items[:30], start=1):
            bvid = entry.get("bvid", "")
            title = entry.get("title", "").strip()
            if not title or not bvid:
                continue
            owner = entry.get("owner") or {}
            stat = entry.get("stat") or {}
            snippet = f"{owner.get('name', '')} · {stat.get('view', 0):,} 播放"
            desc = entry.get("desc", "").strip()
            count += 1
            yield HotItem(
                title=title,
                url=f"https://www.bilibili.com/video/{bvid}",
                source="bilibili",
                heat_score=rank,
                snippet=snippet,
                content=desc,  # 空时 ESPipeline 用 snippet 兜底；不含播放量避免扰乱 simhash
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )


class BilibiliHotSpider(scrapy.Spider):
    """B站热搜词榜（独立 spider，避免与排行榜共享 dedup batch_seen）"""
    name = "bilibili_hot"
    custom_settings = {"DEFAULT_REQUEST_HEADERS": _HEADERS}

    async def start(self):
        yield scrapy.Request(
            "https://s.search.bilibili.com/main/hotword",
            callback=self.parse_hotword,
        )

    def parse_hotword(self, response):
        items = response.json().get("list") or []
        count = 0
        for entry in items[:30]:
            keyword = entry.get("show_name") or entry.get("keyword", "")
            if not keyword:
                continue
            pos = entry.get("pos", 99)
            heat = entry.get("heat_score", 0)
            count += 1
            yield HotItem(
                title=keyword,
                url=f"https://search.bilibili.com/all?keyword={keyword}",
                source="bilibili_hot",
                heat_score=pos,
                snippet=f"热度 {heat:,}",
                content=f"热度 {heat:,}",
            )
        self.logger.info(
            "crawl.parse_done: %d items", count,
            extra={"stage": "parse", "out_count": count},
        )
