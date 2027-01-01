import json
from unittest.mock import MagicMock
from scrapy.crawler import Crawler
from scrapy.http import HtmlResponse, Request
from scrapy.utils.project import get_project_settings

from amazon.middlewares import is_amazon_blocked, is_amazon_captcha_response
from amazon.pipelines import RedisIngestionPipeline
from amazon.services.tools import sanitize_currency_and_prices
from amazon.spiders.product_spider import ProductSpider


def _make_spider(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="ae", save_to_redis="false")
    return spider, crawler


def test_middleware_does_not_flag_404_or_410_as_blocked():
    assert is_amazon_blocked(b"Access Denied", status=404) is False
    assert is_amazon_blocked(b"Access Denied", status=410) is False
    assert is_amazon_blocked(b"Access Denied", status=403) is True
    assert is_amazon_captcha_response("https://www.amazon.ae/dp/TEST404000", b"Sorry! Something went wrong on our end", status=404) is False
    assert is_amazon_captcha_response("https://www.amazon.ae/dp/TEST410000", b"Sorry! Something went wrong on our end", status=410) is False
    assert is_amazon_captcha_response("https://www.amazon.ae/errors/validateCaptcha", b"captcha", status=404) is True


def test_refresh_404_410_and_soft_404_emit_oos_while_discovery_drops(monkeypatch):
    spider, _ = _make_spider(monkeypatch)
    country = spider.target_countries["ae"]

    for status in (404, 410):
        req_r = spider._make_pdp_request({"sku": "B0DELIST01", "url": "https://www.amazon.ae/dp/B0DELIST01/", "country_code": "ae", "job_type": "refresh", "job_id": "j1"})
        out_r = list(spider.parse_pdp(HtmlResponse(url=req_r.url, status=status, body=b"not found", request=req_r)))
        assert len(out_r) == 1
        assert out_r[0].in_stock is False
        assert out_r[0].current_price is None
        assert json.loads(out_r[0].raw_attributes_json)["availability_reason"] == f"http_{status}"
        assert json.loads(out_r[0].raw_attributes_json)["job_id"] == "j1"

        req_d = spider._make_pdp_request({"sku": "B0DELIST02", "url": "https://www.amazon.ae/dp/B0DELIST02/", "country_code": "ae"})
        assert list(spider.parse_pdp(HtmlResponse(url=req_d.url, status=status, body=b"not found", request=req_d))) == []

    # Soft-404 redirect off PDP
    req_soft = spider._make_pdp_request({"sku": "B0SOFT4041", "url": "https://www.amazon.ae/dp/B0SOFT4041/", "country_code": "ae", "job_type": "refresh"})
    out_soft = list(spider.parse_pdp(HtmlResponse(url="https://www.amazon.ae/", status=200, body=b"<html>home</html>", request=req_soft)))
    assert len(out_soft) == 1
    assert out_soft[0].in_stock is False
    assert json.loads(out_soft[0].raw_attributes_json)["availability_reason"] == "soft_404_redirect"

    # Blank 200 / soft-block never emits OOS
    req_blk = spider._make_pdp_request({"sku": "B0BLOCKED1", "url": "https://www.amazon.ae/dp/B0BLOCKED1/", "country_code": "ae", "job_type": "refresh"})
    assert list(spider.parse_pdp(HtmlResponse(url=req_blk.url, status=200, body=b"", request=req_blk))) == []
    assert list(spider.parse_pdp(HtmlResponse(url=req_blk.url, status=200, body=b"<html>Type the characters you see in this image</html>", request=req_blk))) == []


def test_pipeline_pushes_refresh_oos_and_drops_currency_mismatch(monkeypatch):
    spider, crawler = _make_spider(monkeypatch)
    crawler.spider = spider
    pipeline = RedisIngestionPipeline.from_crawler(crawler)
    pipeline.save_to_redis = True
    pipeline.push_to_backend_queue = True
    mock_svc = MagicMock()
    pipeline.redis_service = mock_svc

    oos = spider._build_refresh_oos_item({"sku": "B0OOS00001", "url": "https://www.amazon.ae/dp/B0OOS00001/", "title": "Old Title"}, spider.target_countries["ae"], "http_404")
    pipeline.process_item(oos)
    mock_svc.push_to_ingestion_queue.assert_called_once()
    payload = json.loads(mock_svc.push_to_ingestion_queue.call_args.args[0])
    assert payload["InStock"] is False
    assert payload["CurrentPrice"] is None
    assert payload["RawTitle"] == "Old Title"

    mock_svc.reset_mock()
    wrong_curr = spider._build_refresh_oos_item({"sku": "B0USD00001", "url": "https://www.amazon.ae/dp/B0USD00001/"}, spider.target_countries["ae"], "http_404")
    wrong_curr.currency = "USD"
    pipeline.process_item(wrong_curr)
    mock_svc.push_to_ingestion_queue.assert_not_called()

    assert sanitize_currency_and_prices(0, 100, True, "AED", "AED") == (None, None, False)
    assert sanitize_currency_and_prices(100, 90, True, "AED", "AED") == (100.0, None, True)
    assert sanitize_currency_and_prices(100, 120, True, "USD", "AED") is None
