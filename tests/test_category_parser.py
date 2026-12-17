from unittest.mock import MagicMock

import scrapy
from scrapy.crawler import Crawler
from scrapy.http import HtmlResponse
from scrapy.utils.project import get_project_settings

from amazon.items import DiscoveredUrlItem
from amazon.parsers import (
    build_browse_node_search_url,
    extract_browse_node_id,
    parse_child_browse_nodes,
    parse_search_next_page,
    parse_search_results_page,
)
from amazon.pipelines import RedisIngestionPipeline
from amazon.spiders.category_url_spider import CategoryUrlSpider

AE_COUNTRY = {
    "code": "ae",
    "name": "United Arab Emirates",
    "prefix": "ae-en",
    "domain": "www.amazon.ae",
    "currency": "AED",
    "store_id": "11111111-1111-1111-1111-111111111111",
}

SAMPLE_CAT = {
    "id": "diet_nutrition",
    "name": "Diet & Nutrition Products",
    "node_id": "12373019031",
}


def test_extract_browse_node_id():
    assert (
        extract_browse_node_id("https://www.amazon.ae/All-Health/b/?ie=UTF8&node=11601440031&ref_=nav_cs_hpc")
        == "11601440031"
    )
    assert (
        extract_browse_node_id("https://www.amazon.ae/Diet-Nutrition-Products/b/?ie=UTF8&node=12373019031&ref_=sv_sv_hpc_all_5")
        == "12373019031"
    )
    assert (
        extract_browse_node_id("https://www.amazon.ae/s?rh=n%3A11601440031%2Cn%3A12373019031&fs=true")
        == "12373019031"
    )
    assert extract_browse_node_id("12373019031") == "12373019031"
    assert extract_browse_node_id("https://www.amazon.ae/dp/B09TQG813W") is None


def test_build_browse_node_search_url():
    assert (
        build_browse_node_search_url("11601440031", page=1)
        == "https://www.amazon.ae/s?rh=n%3A11601440031&fs=true"
    )
    assert (
        build_browse_node_search_url("11601440031", page=2)
        == "https://www.amazon.ae/s?rh=n%3A11601440031&fs=true&page=2"
    )
    assert (
        build_browse_node_search_url("11601440031", page=3, sort="price-asc-rank")
        == "https://www.amazon.ae/s?rh=n%3A11601440031&fs=true&s=price-asc-rank&page=3"
    )


def test_parse_search_results_page_cards_filtering_and_pricing():
    html = """
    <html><body>
      <!-- 1. Sponsored AdHolder (skip) -->
      <div data-component-type="s-search-result" data-asin="B0ADSPONS1" class="s-result-item AdHolder">
        <h2><span>Sponsored Whey Protein</span></h2>
        <span class="a-price"><span class="a-offscreen">AED 99.00</span></span>
      </div>

      <!-- 2. Invalid ASIN (skip) -->
      <div data-component-type="s-search-result" data-asin="BADASIN">
        <h2><span>Invalid</span></h2>
      </div>

      <!-- 3. Available full-price card -->
      <div data-component-type="s-search-result" data-asin="B0FULL0001">
        <h2><a><span>Optimum Nutrition Gold Standard Whey 2.27kg</span></a></h2>
        <span class="a-price"><span class="a-offscreen">AED 299.00</span></span>
      </div>

      <!-- 4. Duplicate ASIN on same page (skip second) -->
      <div data-component-type="s-search-result" data-asin="B0FULL0001">
        <h2><span>Duplicate Card</span></h2>
        <span class="a-price"><span class="a-offscreen">AED 299.00</span></span>
      </div>

      <!-- 5. Discounted card with struck-through basis price + whole/fraction selling price -->
      <div data-component-type="s-search-result" data-asin="B0SALE0002">
        <h2><span>Creatine Monohydrate 500g</span></h2>
        <span class="a-price a-text-price" data-a-strike="true">
          <span class="a-offscreen">AED 150.00</span>
        </span>
        <span class="a-price">
          <span class="a-offscreen"></span>
          <span class="a-price-whole">89<span class="a-price-decimal">.</span></span>
          <span class="a-price-fraction">50</span>
        </span>
      </div>

      <!-- 6. Unavailable / no-price card (emit is_buyable=False, prices=None) -->
      <div data-component-type="s-search-result" data-asin="B0OOS00003">
        <h2><span>Rare Vitamin Complex</span></h2>
        <span>Currently unavailable.</span>
      </div>
    </body></html>
    """
    items = parse_search_results_page(html, country=AE_COUNTRY, category=SAMPLE_CAT)
    assert [i["sku"] for i in items] == ["B0FULL0001", "B0SALE0002", "B0OOS00003"]

    full = items[0]
    assert full["url"] == "https://www.amazon.ae/dp/B0FULL0001/"
    assert full["price"] == 299.0
    assert full["sale_price"] == 299.0
    assert full["is_buyable"] is True
    assert full["country_prefix"] == "ae-en"

    sale = items[1]
    assert sale["price"] == 150.0
    assert sale["sale_price"] == 89.5
    assert sale["is_buyable"] is True

    oos = items[2]
    assert oos["price"] is None
    assert oos["sale_price"] is None
    assert oos["is_buyable"] is False


def test_parse_search_next_page():
    html_active = '<html><body><a class="s-pagination-next" href="/s?rh=n%3A11601440031&page=2">Next</a></body></html>'
    assert parse_search_next_page(html_active) == "https://www.amazon.ae/s?rh=n%3A11601440031&page=2"

    html_disabled = '<html><body><span class="s-pagination-next s-pagination-disabled">Next</span></body></html>'
    assert parse_search_next_page(html_disabled) is None


def test_parse_child_browse_nodes():
    html = """
    <html><body>
      <div id="departments">
        <ul>
          <li><a href="/s?rh=n%3A10000000000"><span class="s-back-arrow"></span>Any Department</a></li>
          <li><a href="/s?rh=n%3A11601440031" aria-label="Go back to Health"><span class="s-back-arrow"></span>Health</a></li>
          <li><a href="/s?rh=n%3A12373019031"><span class="a-text-bold">Diet &amp; Nutrition</span></a></li>
          <li><a href="/s?rh=n%3A11601440031%2Cn%3A12373019031%2Cn%3A12373020031">Protein Powders</a></li>
          <li><a href="/b/?ie=UTF8&node=12373021031">Vitamins &amp; Supplements</a></li>
        </ul>
      </div>
    </body></html>
    """
    children = parse_child_browse_nodes(
        html,
        current_node_id="12373019031",
        ancestor_node_ids={"11601440031"},
    )
    assert children == [
        {"node_id": "12373020031", "name": "Protein Powders"},
        {"node_id": "12373021031", "name": "Vitamins & Supplements"},
    ]


def test_category_spider_init_and_zero_new_pagination_stop(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)

    # Default categories from settings
    spider_default = CategoryUrlSpider.from_crawler(crawler, countries="ae", save_to_redis="false")
    assert [c["id"] for c in spider_default.target_categories] == [
        "electronics",
        "mobiles",
        "tablets",
        "wearables",
        "computers",
        "video_games",
        "mda_clp",
        "small_appliances",
        "vacuums_floor_care",
    ]

    # Direct -a urls=... & -a nodes=...
    spider_direct = CategoryUrlSpider.from_crawler(
        crawler,
        countries="ae",
        nodes="11601440031",
        urls="https://www.amazon.ae/Diet-Nutrition-Products/b/?ie=UTF8&node=12373019031&ref_=sv_sv_hpc_all_5",
        max_pages="5",
        subcategories="false",
        save_to_redis="false",
    )
    assert [c["node_id"] for c in spider_direct.target_categories] == ["11601440031", "12373019031"]
    assert spider_direct.max_pages == 5
    assert spider_direct.crawl_subcategories is False

    # Pagination stops after MAX_CONSECUTIVE_EMPTY_PAGES (2) pages with 0 new items
    html = """
    <html><body>
      <div data-component-type="s-search-result" data-asin="B0REPEAT01">
        <h2><span>Repeated Protein</span></h2>
        <span class="a-price"><span class="a-offscreen">AED 199.00</span></span>
      </div>
      <a class="s-pagination-next" href="/s?rh=n%3A11601440031&page=2">Next</a>
    </body></html>
    """
    req1 = spider_direct._make_search_request(AE_COUNTRY, SAMPLE_CAT, "11601440031", page=1)
    resp1 = HtmlResponse(url=req1.url, request=req1, body=html.encode("utf-8"), encoding="utf-8")
    out1 = list(spider_direct.parse_search_page(resp1))
    assert any(isinstance(o, DiscoveredUrlItem) for o in out1)
    next_reqs1 = [o for o in out1 if isinstance(o, scrapy.Request)]
    assert len(next_reqs1) == 1

    # Page 2 -> 0 new items (consecutive_zero_new becomes 1 < 2 -> still schedules page 3)
    resp2 = HtmlResponse(url=next_reqs1[0].url, request=next_reqs1[0], body=html.encode("utf-8"), encoding="utf-8")
    out2 = list(spider_direct.parse_search_page(resp2))
    next_reqs2 = [o for o in out2 if isinstance(o, scrapy.Request)]
    assert len(next_reqs2) == 1

    # Page 3 -> 0 new items (consecutive_zero_new becomes 2 >= 2 -> stops)
    resp3 = HtmlResponse(url=next_reqs2[0].url, request=next_reqs2[0], body=html.encode("utf-8"), encoding="utf-8")
    out3 = list(spider_direct.parse_search_page(resp3))
    assert [o for o in out3 if isinstance(o, scrapy.Request)] == []


def test_redis_pipeline_routes_discovered_url_item():
    mock_svc = MagicMock()
    pipeline = RedisIngestionPipeline(save_to_redis=True, push_to_backend_queue=True)
    pipeline.redis_service = mock_svc

    item = DiscoveredUrlItem(
        sku="B0FULL0001",
        url="https://www.amazon.ae/dp/B0FULL0001/",
        title="Whey Protein",
        price=299.0,
        sale_price=299.0,
        is_buyable=True,
        category_id="diet_nutrition",
        category_name="Diet & Nutrition Products",
        country_code="ae",
        country_prefix="ae-en",
        currency="AED",
        store_id="11111111-1111-1111-1111-111111111111",
    )
    pipeline.process_item(item)
    mock_svc.push_discovered_item.assert_called_once()
    args = mock_svc.push_discovered_item.call_args.args
    assert args[0] == "amazon"
    assert args[1] == "ae"
    assert args[2]["sku"] == "B0FULL0001"


def test_parse_child_browse_nodes_prevents_category_escape():
    html = """
    <html><body>
      <div id="nav-subnav">
        <a href="/s?rh=n%3A99900000001">Beauty &amp; Fragrance</a>
      </div>
      <div id="s-refinements">
        <a href="/s?rh=n%3A88800000001">Deals &amp; Discounts</a>
      </div>
      <div id="departments">
        <ul>
          <li><a href="/s?rh=n%3A11601440031">Health &amp; Personal Care</a></li>
          <li><a href="/s?rh=n%3A77700000001">Medical Supplies (Sibling Above)</a></li>
          <li><span class="a-text-bold">Diet &amp; Nutrition</span></li>
          <li><a href="/s?rh=n%3A12373020031">Protein Powders</a></li>
          <li><a href="/b/?ie=UTF8&node=12373021031">Vitamins &amp; Supplements</a></li>
        </ul>
      </div>
    </body></html>
    """
    children = parse_child_browse_nodes(
        html,
        current_node_id="12373019031",
        ancestor_node_ids={"11601440031"},
    )
    assert children == [
        {"node_id": "12373020031", "name": "Protein Powders"},
        {"node_id": "12373021031", "name": "Vitamins & Supplements"},
    ]


def test_parse_search_results_title_recipe_no_brand_doubling_and_puis_sponsored():
    html = """
    <html><body>
      <div data-component-type="s-search-result" data-asin="B0PUISAD01">
        <span class="puis-sponsored-label-text">Sponsored</span>
        <div data-cy="title-recipe">
          <h2 class="a-size-mini"><span>AdBrand</span></h2>
          <a href="/dp/B0PUISAD01"><h2><span>AdBrand Creatine</span></h2></a>
        </div>
        <span class="a-price"><span class="a-offscreen">AED 50.00</span></span>
      </div>

      <div data-component-type="s-search-result" data-asin="B0RECIPE01">
        <div data-cy="title-recipe">
          <h2 class="a-size-mini"><span>OPTIMUM NUTRITION</span></h2>
          <a href="/dp/B0RECIPE01"><h2><span>Optimum Nutrition Gold Standard 100% Whey Protein</span></h2></a>
        </div>
        <span class="a-price"><span class="a-offscreen">AED 279.00</span></span>
      </div>
    </body></html>
    """
    items = parse_search_results_page(html, country=AE_COUNTRY, category=SAMPLE_CAT)
    assert len(items) == 1
    assert items[0]["sku"] == "B0RECIPE01"
    assert items[0]["title"] == "Optimum Nutrition Gold Standard 100% Whey Protein"
    assert items[0]["brand"] == "Optimum Nutrition"


def test_redis_pop_start_job_formats():
    from unittest.mock import MagicMock
    from amazon.services.redis_service import RedisService

    svc = RedisService(host="127.0.0.1", port=6399, key_prefix="mercora")
    mock_client = MagicMock()
    svc.client = mock_client

    assert svc.get_start_url_key("amazon") == "mercora:amazon:start_url"

    mock_client.lpop.side_effect = [
        '["ae", "sa"]',
        '{"countries": ["ae"], "categories": ["small_appliances"], "max_pages": 5}',
        "ae,sa",
        None,
    ]
    assert svc.pop_start_job("amazon") == {"countries": ["ae", "sa"]}
    assert svc.pop_start_job("amazon") == {
        "countries": ["ae"],
        "categories": ["small_appliances"],
        "max_pages": 5,
    }
    assert svc.pop_start_job("amazon") == {"countries": ["ae", "sa"]}
    assert svc.pop_start_job("amazon") is None


def test_category_spider_daemon_reset_and_max_runtime(monkeypatch):
    import pytest
    import time
    from unittest.mock import MagicMock
    from scrapy.crawler import Crawler
    from scrapy.exceptions import DontCloseSpider
    from scrapy.utils.project import get_project_settings
    from amazon.spiders.category_url_spider import CategoryUrlSpider

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)
    spider = CategoryUrlSpider.from_crawler(crawler, daemon="true", save_to_redis="false")
    spider.daemon_poll_interval = 0.0
    assert spider.daemon_mode is True

    mock_svc = MagicMock()
    spider.redis_service = mock_svc
    crawler.engine = MagicMock()

    # Simulate an active job finishing and another job waiting in start_url
    spider.active_job_countries = ["ae"]
    spider.visited_nodes.add(("ae", "16566535031", None))
    spider.discovered_keys.add("ae:B0TEST0001")
    spider.total_discovered = 42
    mock_svc.pop_start_job.return_value = {"countries": ["ae"], "categories": ["small_appliances"], "max_pages": 3}

    with pytest.raises(DontCloseSpider):
        spider.spider_idle(spider)

    mock_svc.reset_discovered_set.assert_called_once_with("amazon", "ae")
    assert spider.total_discovered == 0
    assert spider.discovered_keys == set()
    assert spider.active_job_countries == ["ae"]
    assert spider.max_pages == 3
    assert crawler.engine.crawl.call_count >= 1

    # Simulate 48h max runtime reached when idle
    spider.active_job_countries = []
    mock_svc.pop_start_job.return_value = None
    spider.started_at = time.monotonic() - spider.daemon_max_runtime - 1.0
    spider.spider_idle(spider)  # Should return cleanly without raising DontCloseSpider

