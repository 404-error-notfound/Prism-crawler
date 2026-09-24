"""
调度入口 — 使用 Twisted LoopingCall 定期运行各 spider

调度方式：每轮爬取 fork 一个独立的 `python -m scrapy crawl <name>` 子进程，
子进程退出后由 OS 回收其全部句柄、内存和 Chromium 进程——爬虫内部的任何
资源泄漏都随进程消失，调度进程本身极轻，可无限长跑。
（旧架构在同进程内用 CrawlerRunner 反复 crawl，每轮泄漏 Playwright 浏览器、
event loop、torch 模型句柄，跑几天就把服务器句柄/内存耗尽导致宕机。）

防护：
  - 并发上限 3（DeferredSemaphore）：避免多个子进程同时加载 torch 模型 +
    Chromium 把内存峰值拉爆
  - 单轮超时 30 分钟强杀整棵进程树：防止卡死子进程堆积

调度频率：
  news_rss 每 60 分钟（知乎日报/36氪/IT之家/财新/虎嗅/澎湃/网易/腾讯/少数派/爱范儿/机核/掘金）
  baidu    每 30 分钟（百度热搜，HTML 解析）
  toutiao  每 30 分钟（今日头条，JSON API）
  bilibili 每 30 分钟（B站排行榜 + 热搜词，JSON API）
  eastmoney_flash / ths_flash / cls_telegraph 每 30 分钟（东方财富/同花顺/财联社快讯，JSON API）
  sina_flash / wallstreetcn / jinshi_flash / stcn_flash 每 30 分钟（新浪财经7×24/华尔街见闻/金十/证券时报，JSON API）
  nfra     每 60 分钟（金监总局新闻发布，JSON API）
  fxbaogao / hibor 每 60 分钟（发现报告/慧博研报，HTML 列表）
  cleanup  每 24 小时（清理 Elasticsearch 过期文档）
"""
from __future__ import annotations

# 必须在所有 twisted 导入之前安装 asyncio reactor（保持与历史行为一致）
import sys
from twisted.internet import asyncioreactor
if sys.platform == "win32":
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
asyncioreactor.install()

import logging
import os
import signal
import subprocess
import time
import uuid

from scrapy.utils.log import configure_logging
from scrapy.utils.project import get_project_settings
from twisted.internet import defer, reactor, task, threads

configure_logging()

# 触发 settings 导入 → hot_crawler.logutil.setup_logging() 装配文件/ES 日志
settings = get_project_settings()

logger = logging.getLogger(__name__)

# 单轮爬取超时：超过即强杀整棵子进程树（含 Playwright/Chromium 孙子进程）
_CRAWL_TIMEOUT = 30 * 60

# 任意时刻最多 3 个爬虫子进程并发（每个都要加载 torch 模型 + 可能起 Chromium）
_crawl_sem = defer.DeferredSemaphore(3)

# 保留 400 天（比 OneYear 多一点余量），搜索时用 TimeRange 按需过滤
_TTL_DAYS = 400


def _kill_tree(proc: subprocess.Popen):
    """超时后杀掉整棵进程树。POSIX 用进程组（子进程 start_new_session 自立门户，
    组内包含其全部后代）；Windows 用 taskkill /T。"""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=10,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _run_spider_subprocess(spider_name: str):
    """在线程中执行（配合 deferToThread），返回子进程退出码。"""
    proc = subprocess.Popen(
        [sys.executable, "-m", "scrapy", "crawl", spider_name],
        # POSIX: 独立进程组，超时能整组 SIGKILL；Windows 下忽略
        start_new_session=(os.name != "nt"),
    )
    try:
        return proc.wait(timeout=_CRAWL_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        # 强杀后必须 wait 回收，否则僵尸进程/句柄在调度进程里累积
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        raise


@defer.inlineCallbacks
def _crawl(spider_name: str):
    run_id = uuid.uuid4().hex[:8]
    t0 = time.monotonic()
    extra = {"run_id": run_id, "spider": spider_name, "stage": "crawl"}
    logger.info("crawl.start: %s", spider_name, extra=extra)
    try:
        rc = yield _crawl_sem.run(threads.deferToThread, _run_spider_subprocess, spider_name)
        duration_ms = int((time.monotonic() - t0) * 1000)
        if rc == 0:
            logger.info("crawl.done: %s", spider_name,
                        extra={**extra, "duration_ms": duration_ms})
        else:
            logger.error("crawl.failed: %s exit code %s", spider_name, rc,
                         extra={**extra, "duration_ms": duration_ms})
    except subprocess.TimeoutExpired:
        logger.error(
            "crawl.timeout: %s killed after %ds", spider_name, _CRAWL_TIMEOUT,
            extra={**extra, "duration_ms": int((time.monotonic() - t0) * 1000)},
        )
    except Exception as e:
        logger.error(
            "crawl.failed: %s: %s", spider_name, e, exc_info=True,
            extra={**extra, "duration_ms": int((time.monotonic() - t0) * 1000)},
        )


def _cleanup():
    """清理过期文档，防止索引无限增长"""
    try:
        from datetime import datetime, timedelta, timezone
        from hot_crawler.pipelines import _make_es
        url  = settings.get("ES_URL",      "http://localhost:9200")
        user = settings.get("ES_USER",     "")
        pwd  = settings.get("ES_PASSWORD", "")
        es = _make_es(url, user, pwd)
        cutoff_ts = int((datetime.now(timezone.utc) - timedelta(days=_TTL_DAYS)).timestamp())
        resp = es.delete_by_query(
            index=settings.get("ES_INDEX", "hot_news"),
            body={"query": {"range": {"crawled_at_ts": {"lt": cutoff_ts}}}},
        )
        es.close()
        logger.info("cleanup done: deleted %d docs older than %d days",
                    resp.get("deleted", 0), _TTL_DAYS)
    except Exception as e:
        logger.warning("cleanup failed: %s", e)


def main():
    # 启动时错开 2s 预热，避免并发写冲突（另有信号量兜底，最多 3 个并发）
    reactor.callLater(0,  _crawl, "news_rss")
    reactor.callLater(2,  _crawl, "baidu")
    reactor.callLater(4,  _crawl, "toutiao")
    reactor.callLater(6,  _crawl, "bilibili")
    reactor.callLater(8,  _crawl, "bilibili_hot")
    reactor.callLater(10, _crawl, "eastmoney_flash")
    reactor.callLater(12, _crawl, "ths_flash")
    reactor.callLater(14, _crawl, "nfra")
    reactor.callLater(16, _crawl, "cls_telegraph")
    reactor.callLater(18, _crawl, "sina_flash")
    reactor.callLater(20, _crawl, "wallstreetcn")
    reactor.callLater(22, _crawl, "jinshi_flash")
    reactor.callLater(24, _crawl, "stcn_flash")
    reactor.callLater(26, _crawl, "fxbaogao")
    reactor.callLater(28, _crawl, "hibor")

    # 定时调度（LoopingCall 会等上一轮 Deferred 完成再排下一次，不会堆积）
    task.LoopingCall(_crawl, "news_rss")       .start(60 * 60, now=False)
    task.LoopingCall(_crawl, "baidu")          .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "toutiao")        .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "bilibili")       .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "bilibili_hot")   .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "eastmoney_flash").start(30 * 60, now=False)
    task.LoopingCall(_crawl, "ths_flash")      .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "nfra")           .start(60 * 60, now=False)
    task.LoopingCall(_crawl, "cls_telegraph")  .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "sina_flash")     .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "wallstreetcn")   .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "jinshi_flash")   .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "stcn_flash")     .start(30 * 60, now=False)
    task.LoopingCall(_crawl, "fxbaogao")       .start(60 * 60, now=False)
    task.LoopingCall(_crawl, "hibor")          .start(60 * 60, now=False)
    task.LoopingCall(lambda: threads.deferToThread(_cleanup)).start(24 * 60 * 60, now=False)

    logger.info("hot crawler started (spiders: news_rss / baidu / toutiao / bilibili / bilibili_hot / eastmoney_flash / ths_flash / nfra / cls_telegraph / sina_flash / wallstreetcn / jinshi_flash / stcn_flash / fxbaogao / hibor; subprocess isolation, max 3 concurrent)")
    reactor.run()


if __name__ == "__main__":
    main()
