import asyncio
from unittest.mock import MagicMock

import pytest
from scrapy.crawler import Crawler
from scrapy.exceptions import DontCloseSpider
from scrapy.utils.project import get_project_settings

from amazon.spiders.category_url_spider import CategoryUrlSpider


def test_category_urls_daemon_default_and_start_url_log(monkeypatch, caplog):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)

    spider = CategoryUrlSpider.from_crawler(crawler, countries="ae", save_to_redis="true")
    mock_svc = MagicMock()
    mock_svc.get_start_url_key.return_value = "mercora:amazon:start_url"
    mock_svc.pop_start_job.side_effect = [None, {"country": "ae"}]
    spider.redis_service = mock_svc
    spider.daemon_mode = True
    spider.daemon_poll_interval = 0.0
    spider.crawler.engine = MagicMock()

    async def collect():
        return [r async for r in spider.start()]

    with caplog.at_level("INFO"):
        initial_reqs = asyncio.run(collect())
    assert initial_reqs
    assert "mercora:amazon:start_url" in caplog.text
    assert "daemon=True" in caplog.text

    spider.visited_nodes.clear()
    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count == 0

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count >= 1
    assert spider.active_job_countries == ["ae"]

    one_shot = CategoryUrlSpider.from_crawler(crawler, countries="ae", one_shot="true")
    assert one_shot.daemon_mode is False
    assert one_shot.spider_idle() is None

    dry = CategoryUrlSpider.from_crawler(crawler, countries="ae", save_to_redis="false")
    assert dry.daemon_mode is False
    assert dry.spider_idle() is None
