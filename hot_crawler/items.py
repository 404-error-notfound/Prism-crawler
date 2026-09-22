import scrapy


class HotItem(scrapy.Item):
    title        = scrapy.Field()
    url          = scrapy.Field()
    source       = scrapy.Field()   # weibo / baidu / zhihu / toutiao / pengpai / ...
    heat_score   = scrapy.Field()   # 排名（1=最热），0=无排名
    snippet      = scrapy.Field()   # 摘要
    content      = scrapy.Field()   # 正文（ContentFetchPipeline 填充）
    published_at = scrapy.Field()   # ISO 字符串或 None
    vectors      = scrapy.Field()   # list[float]，EmbedPipeline 填充
    simhash      = scrapy.Field()   # int，DedupPipeline 填充
    extra        = scrapy.Field()   # dict，爬虫可写入额外字段（如 baidu 原始数据）

    def __repr__(self) -> str:
        # 避免 DropItem 时把 content（几千字）和 vectors（512 维数组）打印到日志
        title  = self.get("title", "")
        source = self.get("source", "")
        url    = self.get("url", "")
        return f"HotItem(title={title!r}, source={source!r}, url={url!r})"

    __str__ = __repr__
