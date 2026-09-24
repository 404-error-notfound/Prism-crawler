# hot-crawler（Prism-crawler）

Prism 热点索引爬虫 —— 定时抓取国内主流平台热榜与新闻 RSS，写入 Elasticsearch，为 [Prism](https://github.com/404-error-notfound/Prism) 提供 <10ms 热路查询能力。

## 功能

- **多源聚合**：知乎日报、36氪、IT之家、虎嗅（RSSHub）+ 澎湃/网易/腾讯/少数派/爱范儿/机核/掘金（官方 RSS）+ 百度热搜（HTML）+ 今日头条、B站排行榜 & 热搜词、东方财富 7×24 快讯、同花顺快讯、财联社电报、新浪财经 7×24、华尔街见闻、金十数据、证券时报快讯、金监总局新闻发布（JSON API）+ 发现报告、慧博投研（研报列表 HTML）
- **四级 Pipeline**：正文抓取（trafilatura → readability → crawl4ai 三级）→ 向量生成（bge-small-zh-v1.5）→ SimHash 去重 → Elasticsearch 批量写入
- **两层去重**：同批次内存缓存（零网络） + ES kNN/BM25 召回候选 → SimHash 海明距离比对（阈值 ≤ 3）
- **Kibana 日志**：DEBUG 及以上日志（仅 hot_crawler.* / __main__）异步写入 ES `crawler_log` 索引，可在 Kibana 中实时查看
- **自动清理**：每 24 小时清理超过 400 天的过期文档，保持索引精简

## 快速开始

### 前置条件：Elasticsearch 集群

生产环境使用 3 节点 VM 集群，IK 分词器需在 **每个节点** 提前安装（ES 启动前安装，省去重启）：

```bash
# 每个节点执行，版本号必须与 ES 严格一致
/opt/elasticsearch/bin/elasticsearch-plugin install \
  https://get.infini.cloud/elasticsearch/analysis-ik/9.3.3

# 验证
/opt/elasticsearch/bin/elasticsearch-plugin list  # 应显示 analysis-ik
```

集群 `elasticsearch.yml` 关键配置（三节点各改 `node.name`）：

```yaml
cluster.name: prism-es
node.name: node-1          # node-2 / node-3
node.roles: [master, data]
network.host: 0.0.0.0
discovery.seed_hosts: ["<node1_ip>:9300", "<node2_ip>:9300", "<node3_ip>:9300"]
cluster.initial_master_nodes: ["node-1", "node-2", "node-3"]  # 仅首次启动用
```

验证集群与 IK：

```bash
curl http://<node_ip>:9200/_cluster/health?pretty          # 期望 "status": "green"
curl -X POST "http://<node_ip>:9200/_analyze" \
  -H "Content-Type: application/json" \
  -d '{"analyzer":"ik_max_word","text":"今日头条热榜"}'    # 验证 IK 生效
```

### 本地开发

```bash
pip install -r requirements.txt
cp .env.example .env   # 填写 ES_URL 指向集群任意节点

# 启动调度器（所有 spider 定时运行）
python main.py

# 单独运行某个 spider
scrapy crawl baidu
scrapy crawl toutiao
scrapy crawl news_rss
scrapy crawl bilibili
scrapy crawl bilibili_hot
scrapy crawl eastmoney_flash
scrapy crawl ths_flash
scrapy crawl cls_telegraph
scrapy crawl nfra
scrapy crawl sina_flash
scrapy crawl wallstreetcn
scrapy crawl jinshi_flash
scrapy crawl stcn_flash
scrapy crawl fxbaogao
scrapy crawl hibor
```

### Docker（爬虫容器）

ES 是独立 VM 集群，只需部署爬虫容器：

```bash
cp .env.example .env   # ES_URL 填集群内网地址，如 http://<ES_NODE_IP>:9200
docker compose up -d --build
docker compose logs -f crawler
```

> **部署注意**：请使用 `docker compose` v2（compose v1 在新版 Docker 上重建容器会报 `KeyError: 'ContainerConfig'`；遇到时 `docker rm -f $(docker ps -aq --filter name=prism-crawler)` 删掉残留容器后重新 `up -d`）。Docker 的 veth/bridge 事件是 INFO 级内核日志，容器每次启动都会刷到宿主机 console，可执行 `echo 'kernel.printk = 4 4 1 7' > /etc/sysctl.d/99-printk.conf && sysctl -p /etc/sysctl.d/99-printk.conf` 静音。

## 调度频率

| Spider | 频率 | 来源 |
|--------|------|------|
| `news_rss` | 每 60 分钟 | 知乎日报/36氪/IT之家/虎嗅（RSSHub）+ 澎湃/网易/腾讯/少数派/爱范儿/机核/掘金（官方 RSS，共 11 源）|
| `baidu` | 每 30 分钟 | 百度热搜（HTML CSS selectors）|
| `toutiao` | 每 30 分钟 | 今日头条热榜（JSON API）|
| `bilibili` | 每 30 分钟 | B站全站排行榜 TOP30（JSON API）|
| `bilibili_hot` | 每 30 分钟 | B站热搜词榜 TOP30（JSON API）|
| `eastmoney_flash` | 每 30 分钟 | 东方财富 7×24 快讯（JSON API）|
| `ths_flash` | 每 30 分钟 | 同花顺快讯（JSON API）|
| `cls_telegraph` | 每 30 分钟 | 财联社电报（JSON API，带签名）|
| `nfra` | 每 60 分钟 | 金监总局新闻发布（JSON API）|
| `sina_flash` | 每 30 分钟 | 新浪财经 7×24 快讯（JSON API）|
| `wallstreetcn` | 每 30 分钟 | 华尔街见闻全球宏观信息流（JSON API）|
| `jinshi_flash` | 每 30 分钟 | 金十数据快讯（JSON API，需 x-app-id 等头）|
| `stcn_flash` | 每 30 分钟 | 证券时报快讯（JSON API）|
| `fxbaogao` | 每 60 分钟 | 发现报告最新研报（HTML 列表）|
| `hibor` | 每 60 分钟 | 慧博投研宏观/行业研报（HTML 列表）|
| 清理任务 | 每 24 小时 | 删除 `crawled_at_ts` > 400 天的过期文档 |

启动时十五个 spider 错开 0/2/4/.../28 秒启动，避免并发写冲突。

## 数据流

```
Spider → HotItem
  → ContentFetchPipeline (200)   trafilatura 抓全文，截取 2000 字
  → EmbedPipeline        (300)   bge-small-zh-v1.5 生成 512 维向量（可选）
  → DedupPipeline        (400)   两层 SimHash 去重
  → ESPipeline           (500)   批量写入 ES（50 条/批）
```

## Elasticsearch 文档结构

索引名：`hot_news`（IK 分词，`ik_max_word` 写入 / `ik_smart` 搜索）

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | keyword | sha1(url)[:16] |
| `title` | text(ik) | 标题 |
| `snippet` | text(ik) | 摘要 |
| `content` | text(ik) | 正文（最多 2000 字）|
| `url` | keyword | 原始 URL |
| `source` | keyword | 来源平台（weibo / baidu / …）|
| `heat_score` | integer | 热度分（爬虫抓取时平台排名）|
| `simhash` | long | 64-bit 内容指纹 |
| `crawled_at` | date | 抓取时间（ISO8601）|
| `crawled_at_ts` | long | 抓取时间（Unix 秒，用于 TimeRange 过滤）|
| `published_at` | date | 发布时间（ISO8601）|
| `published_at_ts` | long | 发布时间（Unix 秒）|
| `vectors` | dense_vector(512, cosine) | 语义向量（可选，启用 kNN 去重）|

## 环境变量

复制 `.env.example` 到 `.env` 配置：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `ES_URL` | `http://localhost:9200` | Elasticsearch 地址 |
| `ES_USER` | `""` | ES 认证用户名（可选）|
| `ES_PASSWORD` | `""` | ES 认证密码（可选）|
| `ES_INDEX` | `hot_news` | 索引名称 |
| `RSSHUB_BASE` | `https://rsshub.app` | RSSHub 实例地址（自建可加速）|
| `EMBED_MODEL` | `BAAI/bge-small-zh-v1.5` | 向量模型，空字符串禁用 EmbedPipeline |
| `HF_HUB_OFFLINE` | `""` | compose 中固定为 `1`：模型已烘焙进镜像，离线加载，避免每次 crawl 卡在 HF Hub 超时重试 |
| `FETCH_CONTENT` | `true` | 是否抓取全文（关闭可节省约 5 倍代理流量）|
| `CONTENT_MAX_CHARS` | `2000` | 正文最大字符数 |
| `SIMHASH_THRESHOLD` | `3` | SimHash 海明距离阈值（≤ 此值视为重复）|
| `HTTP_PROXY` / `HTTPS_PROXY` | `""` | 代理地址，Scrapy 直接读取 |
| `LOG_DIR` | `logs/` | 日志目录 |

## 与 Prism 的关系

```
hot-crawler  ──写──►  Elasticsearch (hot_news 索引)  ──读──►  prism-gateway
                       IK BM25 全文检索                        app/services/hot_index.py
                       kNN 向量检索                            HOT_INDEX_ENABLED=true
```

Prism 在 orchestrator 中检查热点索引：命中 ≥ `hot_index_min_hits`（默认 3）条时，直接返回 ES 结果，跳过 SearXNG 冷路径，响应延迟 <10ms。

## 开发说明

```bash
# 安装开发依赖（含 ruff）
pip install -r requirements.txt ruff

# 代码检查
ruff check .
ruff format .

# 查看文件日志
tail -f logs/crawler.log

# 单独运行某个 spider
scrapy crawl bilibili
scrapy crawl bilibili_hot
```

### Kibana 日志监控

DEBUG 及以上日志（`hot_crawler.*` / `__main__` / 各 spider 名；Scrapy 框架日志不采集）自动写入 ES `crawler_log` 索引（可通过 `ES_LOG_INDEX` 配置）。在 Kibana 中创建 Data View：
- Index pattern: `crawler_log`
- Timestamp field: `@timestamp`

文档字段：`level` / `logger` / `msg`（人读短句，不内嵌时间戳）/ `service`（crawler）+ 追踪与阶段字段 `run_id`（一轮爬取）/ `spider` / `stage`（parse/fetch/embed/dedup/es_write）/ `duration_ms` / `in_count` / `out_count` / `exc`（异常堆栈，可选）。

**按 `run_id : "xxx"` 检索可拉出一轮爬取的全阶段**：`crawl.start → crawl.parse_done → crawl.fetch_done → crawl.embed_done → crawl.dedup_done → crawl.es_write_done → crawl.done`。建议建保存视图，列只留 `@timestamp/level/spider/stage/msg/duration_ms`。

> 历史文档（改造前）的字段是 `message`/`exception`，与新字段 `msg`/`exc` 并存，查旧日志注意区分。
