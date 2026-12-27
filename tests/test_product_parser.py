import json
import scrapy
from scrapy.crawler import Crawler
from scrapy.http import HtmlResponse
from scrapy.utils.project import get_project_settings

from amazon.items import ProductDetailItem
from amazon.middlewares import is_amazon_captcha_response
from amazon.parsers import (
    extract_asin,
    extract_sibling_variant_asins,
    extract_twister_context,
    parse_pdp_page,
    parse_price,
)
from amazon.services.tools import normalize_specs
from amazon.spiders.product_spider import ProductSpider

AE_COUNTRY = {
    "code": "ae",
    "name": "United Arab Emirates",
    "domain": "www.amazon.ae",
    "currency": "AED",
    "store_id": "11111111-1111-1111-1111-111111111111",
}


def test_extract_asin_and_parse_price():
    assert extract_asin("https://www.amazon.ae/dp/b0dghmnq5z/ref=sr_1_1") == "B0DGHMNQ5Z"
    assert extract_asin("https://www.amazon.ae/gp/product/B09V3KXJPB?th=1") == "B09V3KXJPB"
    assert extract_asin("https://www.amazon.ae/s?k=iphone") is None

    assert parse_price("AED\xa01,299.00") == 1299.0
    assert parse_price("AED 1,299.00") != 1.0
    assert parse_price("AED&nbsp;1,599.50") == 1599.5
    assert parse_price("0.00") is None
    assert parse_price("") is None
    assert parse_price(None) is None


def test_parse_pdp_noon_parity_fields_and_raw_attributes():
    html = """
    <html><body>
      <div id="wayfinding-breadcrumbs_feature_div">
        <ul>
          <li><a href="/electronics">Electronics</a></li>
          <li><a href="/headphones">Headphones</a></li>
        </ul>
      </div>
      <span id="productTitle">  Sony WH-1000XM5 Wireless Headphones (UAE Version) </span>
      <a id="bylineInfo">Visit the sony Store</a>
      <div id="availability"><span>In Stock</span><script type="a-state">{"isInternal":false}</script></div>
      <input id="add-to-cart-button" type="submit" />
      <div id="corePriceDisplay_desktop_feature_div">
        <span class="apex-pricetopay-value"><span aria-hidden="true">AED 1,299.00</span></span>
        <span class="apex-basisprice-value"><span class="a-offscreen">AED 1,599.00</span></span>
      </div>
      <div id="priceBadging_feature_div"><i class="a-icon-prime"></i></div>
      <span id="acrPopover" title="4.6 out of 5 stars"></span>
      <span id="acrCustomerReviewText">1,234 ratings</span>
      <div id="merchantInfoFeature_feature_div">
        <span class="offer-display-feature-text-message">Shipper / Seller Amazon.ae</span>
      </div>
      <div id="feature-bullets">
        <ul>
          <li><span class="a-list-item">Industry-leading noise cancellation</span></li>
          <li><span class="a-list-item">Up to 30 hours battery life</span></li>
          <li class="aok-hidden"><span class="a-list-item">Hidden item</span></li>
        </ul>
      </div>
      <script>
        var cfg = {"parentAsin": "B0PARENT01"};
      </script>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B09XS7JWHH", country=AE_COUNTRY)
    assert parsed["title"] == "Sony WH-1000XM5 Wireless Headphones (UAE Version)"
    assert parsed["brand"] == "Sony"
    assert parsed["in_stock"] is True
    assert parsed["current_price"] == 1299.0
    assert parsed["original_price"] == 1599.0
    assert parsed["seller_name"] == "Amazon.ae"
    assert parsed["express_delivery"] is True
    assert parsed["rating"] == 4.6
    assert parsed["rating_count"] == 1234
    assert parsed["availability"] == "In Stock"
    assert parsed["category_name"] == "Electronics > Headphones"

    attrs = json.loads(parsed["raw_attributes_json"])
    assert attrs["family_id"] == "B0PARENT01"
    assert attrs["breadcrumbs"] == ["Electronics", "Headphones"]
    assert attrs["category_path"] == "Electronics > Headphones"
    assert attrs["feature_bullets"] == [
        "Industry-leading noise cancellation",
        "Up to 30 hours battery life",
    ]
    assert attrs["variant_dimensions"]["regional_spec"] == "UAE_TDRA"
    assert attrs["price_source"] == "pdp"
    assert "ean_or_upc" in attrs


def test_parse_pdp_oos_ignores_carousel_in_stock():
    html = """
    <html><body>
      <span id="productTitle">Dyson Airwrap Multi-Styler</span>
      <div id="outOfStock">
        <div id="availability"><span>Currently unavailable.</span></div>
      </div>
      <div id="sp_detail">
        <div>Recommended item: In Stock - Ships from Amazon.ae</div>
      </div>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0B1234567", country=AE_COUNTRY)
    assert parsed["in_stock"] is False
    assert parsed["availability"] == "Currently unavailable."
    assert parsed["current_price"] is None
    assert parsed["original_price"] is None


def test_specs_case_dedup_and_extended_units():
    html = """
    <html><body>
      <span id="productTitle">Huawei Nova 16s Pro</span>
      <a id="bylineInfo">Brand: HUAWEI</a>
      <div id="productOverview_feature_div">
        <table>
          <tr><td>Screen size</td><td>6.84 inches</td></tr>
          <tr><td>Battery Capacity</td><td>5000 milliamp hours</td></tr>
          <tr><td>Depth</td><td>0.75 centimeters</td></tr>
        </table>
      </div>
      <table class="prodDetTable">
        <tr><th>Screen Size</th><td>6.84"</td></tr>
        <tr><th>EAN</th><td>012345678905</td></tr>
        <tr><th>Item model number</th><td>BRP-LX9</td></tr>
        <tr><th>Customer Reviews</th><td>4.5 out of 5 stars</td></tr>
      </table>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0HLLBYPTX", country=AE_COUNTRY)
    assert parsed["brand"] == "Huawei"
    assert parsed["specifications"]["Screen Size"] == "6.84 in"
    assert list(k.lower() for k in parsed["specifications"]).count("screen size") == 1
    assert parsed["specifications"]["Battery Capacity"] == "5000 mAh"
    assert parsed["specifications"]["Depth"] == "0.75 cm"
    assert "Customer Reviews" not in parsed["specifications"]

    attrs = json.loads(parsed["raw_attributes_json"])
    assert attrs["gtin"] == "012345678905"
    assert attrs["model_number"] == "BRP-LX9"
    assert attrs["mpn"] == "BRP-LX9"


def test_color_images_extracts_all_gallery_angles_and_dedups():
    html = """
    <html><body>
      <span id="productTitle">Camera</span>
      <script>
        var data = {
          'colorImages': { 'initial': [
            {"hiRes": "https://m.media-amazon.com/images/I/71FirstImgL._AC_SL1500_.jpg", "large": "https://m.media-amazon.com/images/I/71FirstImgL._AC_SX425_.jpg"},
            {"hiRes": null, "large": "https://m.media-amazon.com/images/I/81SecondImgL._AC_SX425_.jpg"}
          ] },
          'colorToAsin': {}
        };
      </script>
      <img id="landingImage" data-old-hires="https://m.media-amazon.com/images/I/71FirstImgL._AC_SL1200_.jpg" />
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0IMG00001", country=AE_COUNTRY)
    assert parsed["images"] == [
        "https://m.media-amazon.com/images/I/71FirstImgL._AC_SL1200_.jpg",
        "https://m.media-amazon.com/images/I/81SecondImgL._AC_SX425_.jpg",
    ]


def test_extract_siblings_skips_style_name_by_default():
    html = """
    <html><body>
      <div id="twister-plus-inline-twister">
        <div id="inline-twister-row-color_name">
          <ul>
            <li data-asin="B0CURRENT1" class="swatchSelect"></li>
            <li data-asin="B0COLOR002" class="swatchAvailable"></li>
            <li data-asin="B0UNAVAIL1" data-initiallyunavailable="true"></li>
          </ul>
        </div>
        <div id="inline-twister-row-size_name">
          <ul>
            <li data-asin="B0SIZE0002" class="swatchAvailable"></li>
          </ul>
        </div>
        <div id="inline-twister-row-style_name">
          <ul>
            <li data-asin="B0STYLE002" class="swatchAvailable"></li>
          </ul>
        </div>
      </div>
    </body></html>
    """
    assert extract_sibling_variant_asins(html, "B0CURRENT1", include_styles=False) == [
        "B0COLOR002",
        "B0SIZE0002",
    ]
    assert extract_sibling_variant_asins(html, "B0CURRENT1", include_styles=True) == [
        "B0COLOR002",
        "B0SIZE0002",
        "B0STYLE002",
    ]


def test_extract_twister_context_and_ajax_url():
    html = """
    <html><body>
      <div id="twister-plus-inline-twister">
        <div id="inline-twister-row-color_name">
          <span class="dimension-heading">Color:</span>
          <ul>
            <li data-asin="B0HLLBYPTX" class="swatchSelect"><img alt="Black" /></li>
            <li data-asin="B0BQ23C32D" class="swatchAvailable"><img alt="Silver" /></li>
            <li data-asin="B0UNAVAIL9" class="a-button-disabled"><img alt="Gold" /></li>
          </ul>
        </div>
        <div id="inline-twister-row-style_name">
          <span class="dimension-heading">Style:</span>
          <ul>
            <li data-asin="B0OTHERMDL" class="swatchAvailable"><img alt="Lite" /></li>
          </ul>
        </div>
      </div>
      <script>
        var twisterInit = {
          "parentAsin": "B0PARENT99",
          "productTypeDefinition": "CELLULAR_PHONE",
          "productGroupID": "wireless_display_on_website",
          "dimensions": ["color_name"],
          "dimensionValuesDisplayData": {"B0HLLBYPTX": ["Black"], "B0BQ23C32D": ["Silver"]}
        };
      </script>
    </body></html>
    """
    ctx = extract_twister_context(html, "B0HLLBYPTX", include_styles=False)
    assert ctx["parent_asin"] == "B0PARENT99"
    assert ctx["product_type_definition"] == "CELLULAR_PHONE"
    assert ctx["product_group_id"] == "wireless_display_on_website"
    assert ctx["available_asins"] == ["B0HLLBYPTX", "B0BQ23C32D"]
    assert ctx["unavailable_asins"] == ["B0UNAVAIL9"]
    assert ctx["all_variant_asins"] == ["B0HLLBYPTX", "B0BQ23C32D", "B0UNAVAIL9"]
    assert "B0OTHERMDL" not in ctx["all_variant_asins"]
    assert ctx["variant_labels"]["B0BQ23C32D"] == {"color": "Silver"}

    from amazon.parsers import build_twister_ajax_url

    url = build_twister_ajax_url(
        parent_asin=ctx["parent_asin"],
        landing_asin="B0HLLBYPTX",
        variant_asins=ctx["available_asins"],
        product_type_definition=ctx["product_type_definition"],
        product_group_id=ctx["product_group_id"],
    )
    assert "twisterDimensionSlotsDefault" in url
    assert "asinList=B0HLLBYPTX%2CB0BQ23C32D" in url
    assert "productTypeDefinition=CELLULAR_PHONE" in url
    assert "productGroupId=wireless_display_on_website" in url


def test_parse_twister_ajax_response_stream():
    from amazon.parsers import parse_twister_ajax_response

    raw = (
        '&&&{"ASIN":"B0HLLBYPTX","Value":{"content":{"twisterSlotJson":{"price":"AED 1,299.00","isAvailable":true,"inStock":true},'
        '"twisterSlotDiv":"<span class=\\"apex-basisprice-value\\"><span class=\\"a-offscreen\\">AED 1,599.00</span></span>"}}}'
        '&&&{"ASIN":"B0BQ23C32D","Value":{"content":{"twisterSlotJson":{"price":"","isAvailable":false,"inStock":false},'
        '"twisterSlotDiv":"<span>Currently unavailable</span>"}}}'
    )
    parsed = parse_twister_ajax_response(raw)
    assert parsed["B0HLLBYPTX"] == {
        "current_price": 1299.0,
        "original_price": 1599.0,
        "in_stock": True,
    }
    assert parsed["B0BQ23C32D"] == {
        "current_price": None,
        "original_price": None,
        "in_stock": False,
    }


def test_product_spider_option_a_single_sku_multi_variant_and_error_fallback(monkeypatch):
    from twisted.python.failure import Failure

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="ae", asins="B0SINGLE01", save_to_redis="false")
    assert spider.discover_variants is True

    # 1. Single-SKU PDP yields 1 ProductDetailItem immediately with no Twister AJAX
    single_html = """
    <html><body>
      <span id="productTitle">Single Item</span>
      <div id="availability"><span>In Stock</span></div>
      <input id="add-to-cart-button" type="submit" />
      <div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">AED 250.00</span></span></div>
    </body></html>
    """
    req_single = scrapy.Request(
        "https://www.amazon.ae/dp/B0SINGLE01",
        meta={"asin": "B0SINGLE01", "country": AE_COUNTRY, "category": None},
    )
    resp_single = HtmlResponse(url=req_single.url, request=req_single, body=single_html.encode("utf-8"), encoding="utf-8")
    out_single = list(spider.parse_pdp(resp_single))
    assert len(out_single) == 1
    assert isinstance(out_single[0], ProductDetailItem)
    assert len(out_single[0].variants) == 1
    assert out_single[0].variants[0]["sku"] == "B0SINGLE01"

    # 2. Multi-variant PDP schedules exactly 1 Twister AJAX request
    multi_html = """
    <html><body>
      <span id="productTitle">Multi Item</span>
      <div id="availability"><span>In Stock</span></div>
      <input id="add-to-cart-button" type="submit" />
      <div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">AED 999.00</span></span></div>
      <div id="twister-plus-inline-twister">
        <div id="inline-twister-row-color_name">
          <ul>
            <li data-asin="B0HLLBYPTX" class="swatchSelect"><img alt="Black" /></li>
            <li data-asin="B0SIBLINGA" class="swatchAvailable"><img alt="Blue" /></li>
          </ul>
        </div>
      </div>
    </body></html>
    """
    req_multi = scrapy.Request(
        "https://www.amazon.ae/dp/B0HLLBYPTX",
        meta={"asin": "B0HLLBYPTX", "country": AE_COUNTRY, "category": None},
    )
    resp_multi = HtmlResponse(url=req_multi.url, request=req_multi, body=multi_html.encode("utf-8"), encoding="utf-8")
    out_multi = list(spider.parse_pdp(resp_multi))
    assert len(out_multi) == 1
    assert isinstance(out_multi[0], scrapy.Request)
    ajax_req = out_multi[0]
    assert ajax_req.meta["is_ajax"] is True
    assert ajax_req.meta["referer"] == "https://www.amazon.ae/dp/B0HLLBYPTX"

    # 3. parse_twister_variants yields 1 ProductDetailItem with both variants
    ajax_body = (
        '&&&{"ASIN":"B0HLLBYPTX","Value":{"content":{"twisterSlotJson":{"price":"AED 999.00","isAvailable":true,"inStock":true},"twisterSlotDiv":""}}}'
        '&&&{"ASIN":"B0SIBLINGA","Value":{"content":{"twisterSlotJson":{"price":"AED 899.00","isAvailable":true,"inStock":true},"twisterSlotDiv":""}}}'
    )
    ajax_resp = HtmlResponse(url=ajax_req.url, request=ajax_req, body=ajax_body.encode("utf-8"), encoding="utf-8")
    out_twister = list(spider.parse_twister_variants(ajax_resp))
    assert len(out_twister) == 1
    item = out_twister[0]
    assert isinstance(item, ProductDetailItem)
    assert [v["sku"] for v in item.variants] == ["B0HLLBYPTX", "B0SIBLINGA"]
    assert item.variants[1]["current_price"] == 899.0

    # 4. handle_twister_error still yields 1 ProductDetailItem gracefully
    err_failure = Failure(RuntimeError("timeout"))
    err_failure.request = ajax_req
    out_err = list(spider.handle_twister_error(err_failure))
    assert len(out_err) == 1
    assert isinstance(out_err[0], ProductDetailItem)
    assert out_err[0].variants[0]["current_price"] == 999.0


def test_redis_pipeline_marks_siblings_crawled_and_fans_out():
    from unittest.mock import MagicMock
    from amazon.pipelines import RedisIngestionPipeline

    mock_client = MagicMock()
    mock_svc = MagicMock()
    mock_svc.client = mock_client
    mock_svc.get_discovered_set_key.return_value = "mercora:amazon:ae:discovered_skus"

    pipeline = RedisIngestionPipeline(save_to_redis=True, push_to_backend_queue=True)
    pipeline.redis_service = mock_svc

    envelope = json.dumps({
        "family_id": "B0PARENT01",
        "discount_percent": 30.0,
        "variant_dimensions": {"color": "Black"},
        "variants": [],
    })
    item = ProductDetailItem(
        sku="B0HLLBYPTX",
        url="https://www.amazon.ae/dp/B0HLLBYPTX/",
        title="Test Phone",
        brand="Huawei",
        current_price=999.0,
        original_price=1099.0,
        currency="AED",
        country_code="ae",
        in_stock=True,
        seller_name="Amazon.ae",
        express_delivery=True,
        specifications={"Color": "Black"},
        store_id="11111111-1111-1111-1111-111111111111",
        raw_attributes_json=envelope,
        scraped_at_utc="2026-12-15T00:00:00+00:00",
        variants=[
            {
                "sku": "B0HLLBYPTX",
                "url": "https://www.amazon.ae/dp/B0HLLBYPTX/",
                "current_price": 999.0,
                "original_price": 1099.0,
                "discount_percent": 30.0,
                "in_stock": True,
                "dimensions": {"color": "Black"},
            },
            {
                "sku": "B0SIBLINGA",
                "url": "https://www.amazon.ae/dp/B0SIBLINGA",
                "current_price": 899.0,
                "original_price": 899.0,
                "discount_percent": 0.0,
                "in_stock": True,
                "dimensions": {"color": "Blue"},
            },
        ],
    )

    pipeline.process_item(item)

    mock_svc.mark_crawled.assert_any_call("amazon", "ae", "B0HLLBYPTX")
    mock_svc.mark_crawled.assert_any_call("amazon", "ae", "B0SIBLINGA")
    mock_client.sadd.assert_any_call("mercora:amazon:ae:discovered_skus", "B0SIBLINGA")
    assert mock_svc.push_to_ingestion_queue.call_count == 2

    pushed_records = [json.loads(call.args[0]) for call in mock_svc.push_to_ingestion_queue.call_args_list]
    assert [r["StoreSku"] for r in pushed_records] == ["B0HLLBYPTX", "B0SIBLINGA"]
    assert pushed_records[1]["CurrentPrice"] == 899.0
    assert pushed_records[1]["Url"] == "https://www.amazon.ae/dp/B0SIBLINGA/"
    sibling_attrs = json.loads(pushed_records[1]["RawAttributesJson"])
    assert sibling_attrs["variant_dimensions"] == {"color": "Blue"}
    assert sibling_attrs["discount_percent"] == 0.0
    assert "variants" not in sibling_attrs


def test_pricetopay_whole_fraction_and_discount_percent():
    html = """
    <html><body>
      <span id="productTitle">Gaming Mouse</span>
      <div id="availability"><span>In Stock</span></div>
      <input id="add-to-cart-button" type="submit" />
      <div id="corePriceDisplay_desktop_feature_div">
        <span class="priceToPay">
          <span class="a-offscreen"></span>
          <span class="a-price-whole">188<span class="a-price-decimal">.</span></span>
          <span class="a-price-fraction">99</span>
        </span>
        <span class="a-price a-text-price" data-a-strike="true">
          <span class="a-offscreen">AED 269.99</span>
        </span>
        <span class="apex-basisprice-value"><span class="a-offscreen">AED 269.99</span></span>
      </div>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0PRICETP1", country=AE_COUNTRY)
    assert parsed["current_price"] == 188.99
    assert parsed["original_price"] == 269.99
    attrs = json.loads(parsed["raw_attributes_json"])
    assert attrs["discount_percent"] == 30.0


def test_top_level_and_variant_price_reconciliation():
    from amazon.parsers import attach_variants_to_parsed, build_variants_payload

    parsed = {
        "sku": "B0ACTIVE01",
        "current_price": 269.99,
        "original_price": 269.99,
        "in_stock": True,
        "raw_attributes_json": json.dumps({"variant_dimensions": {"Color": "Black"}}),
    }
    ctx = {
        "all_variant_asins": ["B0ACTIVE01"],
        "unavailable_asins": [],
        "variant_labels": {"B0ACTIVE01": {"Color": "Black"}},
    }
    twister_prices = {
        "B0ACTIVE01": {"current_price": 188.99, "original_price": 269.99, "in_stock": True},
    }
    variants = build_variants_payload(parsed, ctx, twister_prices)
    attach_variants_to_parsed(parsed, variants)

    assert parsed["current_price"] == 188.99
    assert parsed["original_price"] == 269.99
    assert parsed["variants"][0]["current_price"] == 188.99
    assert parsed["variants"][0]["discount_percent"] == 30.0
    attrs = json.loads(parsed["raw_attributes_json"])
    assert attrs["discount_percent"] == 30.0


def test_cross_style_unavailable_variants_filtered():
    html = """
    <html><body>
      <div id="twister-plus-inline-twister">
        <div id="inline-twister-row-color_name">
          <span class="dimension-heading">Color:</span>
          <ul>
            <li data-asin="B0PROBLACK" class="swatchSelect"></li>
            <li data-asin="B0HLL6HRWP" class="a-button-unavailable"></li>
            <li data-asin="B0PROSILVR" class="a-button-unavailable"></li>
          </ul>
        </div>
      </div>
      <script>
        var twisterInit = {
          "parentAsin": "B0PARENT01",
          "dimensions": ["color_name", "style_name"],
          "dimensionValuesDisplayData": {
            "B0PROBLACK": ["Obsidian Black", "nova 16s Pro"],
            "B0HLL6HRWP": ["Crystal Blue", "nova 16s"],
            "B0PROSILVR": ["Moonlight Silver", "nova 16s Pro"]
          }
        };
      </script>
    </body></html>
    """
    ctx = extract_twister_context(html, "B0PROBLACK", include_styles=False)
    assert "B0HLL6HRWP" not in ctx["unavailable_asins"]
    assert "B0HLL6HRWP" not in ctx["all_variant_asins"]
    assert "B0PROSILVR" in ctx["unavailable_asins"]


def test_alt_images_thumbnail_upgrade_fallback():
    html = """
    <html><body>
      <span id="productTitle">Headphones</span>
      <div id="altImages">
        <ul>
          <li class="imageThumbnail"><img src="https://m.media-amazon.com/images/I/71FirstImgL._SS40_.jpg" /></li>
          <li class="imageThumbnail"><img src="https://m.media-amazon.com/images/I/81SecondImgL._AC_US40_.jpg" /></li>
          <li class="imageThumbnail"><img src="https://m.media-amazon.com/images/G/01/play-icon-overlay.png" /></li>
          <li class="imageThumbnail"><img src="https://m.media-amazon.com/images/I/91Spinner.gif" /></li>
        </ul>
      </div>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0ALTIMG01", country=AE_COUNTRY)
    assert parsed["images"] == [
        "https://m.media-amazon.com/images/I/71FirstImgL._AC_SL1500_.jpg",
        "https://m.media-amazon.com/images/I/81SecondImgL._AC_SL1500_.jpg",
    ]


def test_hero_image_first_and_skips_11_icon_hashes():
    html = """
    <html><body>
      <span id="productTitle">Laptop</span>
      <img id="landingImage" data-old-hires="https://m.media-amazon.com/images/I/91HeroImgL._AC_SL1500_.jpg" />
      <div id="altImages">
        <ul>
          <li class="imageThumbnail"><img src="https://m.media-amazon.com/images/I/11UiIconHash._SS40_.png" /></li>
          <li class="imageThumbnail"><img src="https://m.media-amazon.com/images/I/71SecondImgL._SS40_.jpg" /></li>
        </ul>
      </div>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0HERO0001", country=AE_COUNTRY)
    assert parsed["images"] == [
        "https://m.media-amazon.com/images/I/91HeroImgL._AC_SL1500_.jpg",
        "https://m.media-amazon.com/images/I/71SecondImgL._AC_SL1500_.jpg",
    ]


def test_variant_urls_are_canonicalized():
    from amazon.parsers import build_variants_payload

    parsed = {"sku": "B0VARURL01", "current_price": 100.0, "original_price": 100.0, "in_stock": True}
    ctx = {"all_variant_asins": ["B0VARURL01", "B0VARURL02", "B0VARURL03"], "unavailable_asins": [], "variant_labels": {}}
    twister_prices = {"B0VARURL02": {"current_price": 120.0, "original_price": 120.0, "in_stock": True}}
    variants = build_variants_payload(parsed, ctx, twister_prices=twister_prices, domain="www.amazon.ae")
    assert [v["sku"] for v in variants] == ["B0VARURL01", "B0VARURL02"]
    assert variants[0]["url"] == "https://www.amazon.ae/dp/B0VARURL01/"
    assert variants[1]["url"] == "https://www.amazon.ae/dp/B0VARURL02/"


def test_product_spider_idle_forever_when_timeout_zero(monkeypatch):
    import pytest
    from scrapy.exceptions import DontCloseSpider

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="ae")
    assert spider.idle_timeout == 0.0

    spider.streaming_redis = True
    spider.daemon_poll_interval = 0.0
    spider._pop_redis_batch = lambda: []
    with pytest.raises(DontCloseSpider):
        spider.spider_idle(spider)


def test_product_spider_daemon_skips_crawled_resets_after_180s_and_exits_at_48h(monkeypatch):
    import pytest
    import time
    from unittest.mock import MagicMock
    from scrapy.crawler import Crawler
    from scrapy.exceptions import DontCloseSpider
    from scrapy.utils.project import get_project_settings

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="ae", daemon="true")
    spider.daemon_poll_interval = 0.0
    spider.streaming_redis = True
    crawler.engine = MagicMock()

    mock_svc = MagicMock()
    spider.redis_service = mock_svc
    mock_svc.pop_crawl_targets.side_effect = [
        [
            {"sku": "B0CRAWLED1", "country_code": "ae"},
            {"sku": "B0FRESHSKU", "country_code": "ae"},
        ],
        [],
        [],
        [],
        [],
    ]
    mock_svc.is_crawled.side_effect = lambda store, c, sku: sku == "B0CRAWLED1"

    batch = spider._pop_redis_batch()
    assert [t["sku"] for t in batch] == ["B0FRESHSKU"]

    # First idle call sets idle_since; after >= 180s, resets seen memory + Redis crawled_skus once
    spider.idle_since = time.monotonic() - 181.0
    with pytest.raises(DontCloseSpider):
        spider.spider_idle(spider)

    mock_svc.reset_crawled_set.assert_called_once_with("amazon", "ae")
    assert spider.seen_asins == set()
    assert spider.seen_reset_done is True

    # Subsequent idle in same stretch does not reset again
    with pytest.raises(DontCloseSpider):
        spider.spider_idle(spider)
    assert mock_svc.reset_crawled_set.call_count == 1

    # Exceeding 48h max runtime exits cleanly without raising DontCloseSpider
    spider.started_at = time.monotonic() - spider.daemon_max_runtime - 1.0
    spider.spider_idle(spider)


def test_redis_pipeline_twister_fanout_sanitization():
    from unittest.mock import MagicMock
    from amazon.items import ProductDetailItem
    from amazon.pipelines import RedisIngestionPipeline
    from amazon.services.contracts import get_store_id

    mock_svc = MagicMock()
    mock_client = MagicMock()
    mock_svc.client = mock_client
    mock_svc.get_discovered_set_key.return_value = "mercora:amazon:ae:discovered_skus"

    pipeline = RedisIngestionPipeline(save_to_redis=True, push_to_backend_queue=True)
    pipeline.redis_service = mock_svc

    parent_specs = {
        "Asin": "B0PARENT99",
        "Size": "6 Count",
        "Color": "Honey",
        "Part Number": "47009991014",
        "EAN": "0016000275287",
        "Item Weight": "252 g",
        "Unit Count": "6 Count",
        "Brand": "Nature Valley",
    }
    envelope = json.dumps({
        "family_id": "B0FAMILY99",
        "discount_percent": 15.0,
        "price_source": "pdp",
        "mpn": "47009991014",
        "gtin": "0016000275287",
        "ean_or_upc": "0016000275287",
        "model_number": "47009991014",
        "variant_dimensions": {"size": "6 Count", "color": "Honey"},
        "specs": parent_specs,
        "variants": [],
    })
    item = ProductDetailItem(
        sku="B0PARENT99",
        url="https://www.amazon.ae/dp/B0PARENT99/",
        title="Nature Valley Oats & Honey Granola Bars",
        brand="Nature Valley",
        current_price=17.0,
        original_price=20.0,
        currency="AED",
        country_code="ae",
        in_stock=True,
        seller_name="Amazon.ae",
        express_delivery=True,
        specifications=parent_specs,
        store_id=get_store_id("amazon", "ae"),
        raw_attributes_json=envelope,
        scraped_at_utc="2026-12-17T00:00:00+00:00",
        variants=[
            {
                "sku": "B0PARENT99",
                "url": "https://www.amazon.ae/dp/B0PARENT99/",
                "current_price": 17.0,
                "original_price": 20.0,
                "discount_percent": 15.0,
                "in_stock": True,
                "dimensions": {"size": "6 Count", "color": "Honey"},
            },
            {
                "sku": "B0SIBLING99",
                "url": "https://www.amazon.ae/dp/B0SIBLING99/",
                "current_price": 32.0,
                "original_price": 32.0,
                "discount_percent": 0.0,
                "in_stock": True,
                "dimensions": {"size": "12 Count", "color": "Honey"},
            },
        ],
    )

    pipeline.process_item(item)

    pushed = [json.loads(c.args[0]) for c in mock_svc.push_to_ingestion_queue.call_args_list]
    assert len(pushed) == 2

    parent_rec, sibling_rec = pushed[0], pushed[1]
    parent_attrs = json.loads(parent_rec["RawAttributesJson"])
    sibling_attrs = json.loads(sibling_rec["RawAttributesJson"])

    # Parent record must remain untouched
    assert parent_attrs["price_source"] == "pdp"
    assert parent_attrs["mpn"] == "47009991014"
    assert parent_attrs["specs"]["Asin"] == "B0PARENT99"
    assert parent_attrs["specs"]["Item Weight"] == "252 g"
    assert parent_rec["SellerName"] == "Amazon.ae"
    assert parent_rec["IsPrimeOrExpress"] is True

    # Sibling record must be sanitized
    assert sibling_rec["StoreSku"] == "B0SIBLING99"
    assert sibling_rec["RawTitle"] == "Nature Valley Oats & Honey Granola Bars (12 Count)"
    assert sibling_rec["SellerName"] is None
    assert sibling_rec["IsPrimeOrExpress"] is False

    assert sibling_attrs["price_source"] == "twister_ajax"
    assert "variants" not in sibling_attrs
    assert sibling_attrs["mpn"] is None
    assert sibling_attrs["gtin"] is None
    assert sibling_attrs["ean_or_upc"] is None
    assert sibling_attrs["model_number"] is None
    assert sibling_attrs["specs"]["Asin"] == "B0SIBLING99"
    assert sibling_attrs["specs"]["Size"] == "12 Count"
    assert "Part Number" not in sibling_attrs["specs"]
    assert "EAN" not in sibling_attrs["specs"]
    assert "Item Weight" not in sibling_attrs["specs"]
    assert "Unit Count" not in sibling_attrs["specs"]
    assert sibling_attrs["specs"]["Brand"] == "Nature Valley"


def test_parse_pdp_drops_empty_title(monkeypatch):
    from scrapy.http import HtmlResponse

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="ae", asins="B0EMPTY0001", save_to_redis="false")
    resp = HtmlResponse(
        url="https://www.amazon.ae/dp/B0EMPTY0001/",
        body=b"<html><body><div>stub page</div></body></html>",
        request=spider._make_pdp_request({"sku": "B0EMPTY0001", "country_code": "ae"}),
    )
    assert list(spider.parse_pdp(resp)) == []


def test_build_variants_skips_unpriced_non_active_unless_unavailable():
    from amazon.parsers import build_variants_payload

    parsed = {"sku": "B0ACTIVE01", "current_price": 100.0, "original_price": 100.0, "in_stock": True}
    ctx = {
        "all_variant_asins": ["B0ACTIVE01", "B0UNKNOWN1", "B0UNAVAIL1"],
        "unavailable_asins": ["B0UNAVAIL1"],
        "variant_labels": {},
    }
    variants = build_variants_payload(parsed, ctx, twister_prices=None, domain="www.amazon.ae")
    assert [v["sku"] for v in variants] == ["B0ACTIVE01", "B0UNAVAIL1"]
    assert variants[1]["in_stock"] is False


def test_twister_error_does_not_mark_skipped_siblings_as_seen(monkeypatch):
    from scrapy.http import Request
    from twisted.python.failure import Failure

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="ae", asins="B0ACTIVE01", save_to_redis="false")

    parsed = {
        "sku": "B0ACTIVE01",
        "url": "https://www.amazon.ae/dp/B0ACTIVE01/",
        "title": "Test Product",
        "brand": "TestBrand",
        "model_number": None,
        "current_price": 100.0,
        "original_price": 100.0,
        "currency": "AED",
        "country_code": "ae",
        "in_stock": True,
        "seller_name": "Amazon.ae",
        "express_delivery": True,
        "rating": None,
        "rating_count": None,
        "images": [],
        "specifications": {},
        "store_id": AE_COUNTRY["store_id"],
        "category_id": "",
        "category_name": "",
        "raw_attributes_json": "{}",
        "scraped_at_utc": "2026-01-01T00:00:00+00:00",
    }
    twister_ctx = {
        "all_variant_asins": ["B0ACTIVE01", "B0SKIPPED1"],
        "available_asins": ["B0ACTIVE01", "B0SKIPPED1"],
        "unavailable_asins": [],
        "variant_labels": {},
    }
    req = Request(
        url="https://www.amazon.ae/gp/product/ajax/twisterDimensionSlotsDefault",
        meta={"parsed": parsed, "twister_ctx": twister_ctx, "country": AE_COUNTRY},
    )
    failure = Failure(RuntimeError("Timeout"), type(RuntimeError("Timeout")))
    failure.request = req

    items = list(spider.handle_twister_error(failure))
    assert len(items) == 1
    assert "B0ACTIVE01" in spider.seen_asins
    assert "B0SKIPPED1" not in spider.seen_asins


def test_amazon_refresh_bypass_and_country_scoped_seen_keys(monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="all", save_to_redis="false")
    assert "ae" in spider.target_countries

    mock_svc = MagicMock()
    spider.redis_service = mock_svc
    spider.seen_keys = {("ae", "B0REFRESH1")}
    mock_svc.is_crawled.return_value = True
    mock_svc.pop_crawl_targets.side_effect = [
        [
            {"sku": "B0REFRESH1", "country_code": "ae"},
            {"sku": "B0REFRESH1", "country_code": "ae", "job_type": "refresh"},
        ],
        [],
    ]
    batch = spider._pop_redis_batch()
    assert [(b["country_code"], b["sku"], b.get("job_type")) for b in batch] == [
        ("ae", "B0REFRESH1", "refresh"),
    ]


