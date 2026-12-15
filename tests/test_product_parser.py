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
        "https://m.media-amazon.com/images/I/71FirstImgL._AC_SL1500_.jpg",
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


def test_product_spider_direct_mode_defaults_and_variant_yield(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)

    # Default in direct mode: discover_variants=False
    spider_default = ProductSpider.from_crawler(crawler, asins="B0HLLBYPTX", save_to_redis="false")
    assert spider_default.direct_mode is True
    assert spider_default.discover_variants is False

    # Explicit discover_variants=True yields ProductDetailItem + same-model sibling requests
    spider = ProductSpider.from_crawler(
        crawler,
        countries="ae",
        asins="B0HLLBYPTX",
        max_items="2",
        discover_variants="true",
        save_to_redis="false",
    )
    spider.seen_asins.add("B0HLLBYPTX")
    spider.scheduled_count = 1

    html = """
    <html><body>
      <span id="productTitle">Test Phone</span>
      <div id="availability"><span>In Stock</span></div>
      <input id="add-to-cart-button" type="submit" />
      <div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">AED 999.00</span></span></div>
      <div id="twister-plus-inline-twister">
        <div id="inline-twister-row-color_name">
          <ul>
            <li data-asin="B0SIBLINGA" class="swatchAvailable"></li>
            <li data-asin="B0SIBLINGB" class="swatchAvailable"></li>
          </ul>
        </div>
        <div id="inline-twister-row-style_name">
          <ul>
            <li data-asin="B0OTHERMDL" class="swatchAvailable"></li>
          </ul>
        </div>
      </div>
    </body></html>
    """
    req = scrapy.Request(
        "https://www.amazon.ae/dp/B0HLLBYPTX",
        meta={"asin": "B0HLLBYPTX", "country": AE_COUNTRY, "category": None},
    )
    resp = HtmlResponse(url=req.url, request=req, body=html.encode("utf-8"), encoding="utf-8")

    outputs = list(spider.parse_pdp(resp))
    items = [o for o in outputs if isinstance(o, ProductDetailItem)]
    requests = [o for o in outputs if isinstance(o, scrapy.Request)]

    assert len(items) == 1
    assert items[0].sku == "B0HLLBYPTX"
    assert len(requests) == 1
    assert requests[0].meta["asin"] == "B0SIBLINGA"
    assert requests[0].meta["referer"] == "https://www.amazon.ae/dp/B0HLLBYPTX"
