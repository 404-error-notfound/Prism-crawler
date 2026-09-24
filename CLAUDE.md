# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **架构、命令、设计决策的单一事实源是 [AGENTS.md](AGENTS.md)** —— 本文件只保留最常用速查，细节一律读 AGENTS.md，避免两处文档漂移。面向使用者的功能/配置说明见 [README.md](README.md)。

## 项目速览

基于 Scrapy 的热点新闻爬虫：15 个 spider 定时抓取国内平台热榜 / RSS / 财经快讯 / 研报，经四级 Pipeline（正文抓取 → 向量 → SimHash 去重 → ES 写入）索引进 Elasticsearch（IK 分词），供 [Prism](https://github.com/404-error-notfound/Prism) 热点索引热路查询。

## 常用命令

```bash
pip install -r requirements.txt   # 安装依赖
python main.py                    # 启动调度器（所有 spider 定时运行）
scrapy crawl <spider>             # 单独运行某个 spider（15 个，名单见 AGENTS.md）
docker compose up -d --build      # Docker 部署（ES 为独立集群，不在 compose 内）
ruff check . && ruff format .     # Lint 与格式化
deploy/deploy.sh <环境> [restart|stop|status]   # 部署（test → .env.test，prod → .env.prod）
```

## 关键约定（细节见 AGENTS.md）

- 每轮爬取 fork 独立 `scrapy crawl` 子进程（并发 ≤ 3，单轮 30 分钟强杀进程树）——不要在同进程 `CrawlerRunner` 里反复 crawl。
- Pipeline hook 方法不带 `spider` 参数（Scrapy 2.13+ 新签名），不要加回去。
- 日志由 `hot_crawler/logutil.py` 装配：文件按进程角色分文件，DEBUG+ 同时写 ES `crawler_log` 索引（Kibana，按 `run_id` 检索一轮全阶段）。
- 新增 spider 后需同步三处：`main.py` 调度（callLater 错峰 + LoopingCall）、`hot_crawler/logutil.py` 的 `_SPIDER_LOGGERS`、AGENTS.md/README.md 的爬虫清单。

## Agent skills

- **Issue tracker**：自建 GitLab（`glab` CLI），见 `docs/agents/issue-tracker.md`。
- **Triage labels**：五标签词表，见 `docs/agents/triage-labels.md`。
- **Domain docs**：`CONTEXT.md` + `docs/adr/`（可能尚不存在），见 `docs/agents/domain.md`。
