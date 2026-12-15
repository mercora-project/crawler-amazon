from scrapy.crawler import Crawler
from scrapy.utils.project import get_project_settings

from amazon.middlewares import is_amazon_captcha_response
from amazon.parsers import (
    extract_asin,
    extract_sibling_variant_asins,
    parse_pdp_page,
    parse_price,
)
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


def test_parse_pdp_comma_prices_amazon_seller_and_breadcrumbs():
    html = """
    <html><body>
      <div id="wayfinding-breadcrumbs_feature_div">
        <ul>
          <li><a href="/electronics">Electronics</a></li>
          <li><a href="/headphones">Headphones</a></li>
        </ul>
      </div>
      <span id="productTitle">  Sony WH-1000XM5 Wireless Headphones  </span>
      <a id="bylineInfo">Visit the Sony Store</a>
      <div id="availability"><span>In Stock</span></div>
      <input id="add-to-cart-button" type="submit" />
      <div id="corePriceDisplay_desktop_feature_div">
        <span class="apex-pricetopay-value"><span aria-hidden="true">AED 1,299.00</span></span>
        <span class="apex-basisprice-value"><span class="a-offscreen">AED 1,599.00</span></span>
      </div>
      <div id="tabular-buybox">
        <div tabular-attribute-name="Sold by">
          <span class="tabular-buybox-text"><span>Amazon.ae</span></span>
        </div>
      </div>
      <img id="landingImage" data-old-hires="https://m.media-amazon.com/images/I/highres.jpg"
           data-a-dynamic-image='{"https://m.media-amazon.com/images/I/dyn1.jpg":[500,500]}'
           src="https://m.media-amazon.com/images/I/fallback.jpg" />
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B09XS7JWHH", country=AE_COUNTRY)
    assert parsed["title"] == "Sony WH-1000XM5 Wireless Headphones"
    assert parsed["brand"] == "Sony"
    assert parsed["is_buyable"] is True
    assert parsed["price"] == 1599.0
    assert parsed["sale_price"] == 1299.0
    assert parsed["seller_name"] == "Amazon.ae"
    assert parsed["category_name"] == "Electronics > Headphones"
    assert parsed["images"] == [
        "https://m.media-amazon.com/images/I/highres.jpg",
        "https://m.media-amazon.com/images/I/dyn1.jpg",
        "https://m.media-amazon.com/images/I/fallback.jpg",
    ]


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
    assert parsed["is_buyable"] is False
    assert parsed["availability"] == "Currently unavailable."
    assert parsed["price"] is None
    assert parsed["sale_price"] is None


def test_parse_pdp_3p_seller_and_detail_bullets_bidi_marks():
    html = """
    <html><body>
      <span id="productTitle">Perfume Eau de Parfum 100ml</span>
      <span id="bylineInfo">Brand: Generic</span>
      <div id="availability"><span>Only 2 left in stock - order soon.</span></div>
      <div id="corePrice_feature_div">
        <span class="a-price"><span class="a-offscreen">AED 450.00</span></span>
      </div>
      <a id="sellerProfileTriggerId">Dubai Luxury Scents LLC</a>
      <div id="detailBullets_feature_div">
        <ul>
          <li><span class="a-list-item"><span class="a-text-bold">Manufacturer\u200f : \u200e</span><span>Maison Demo</span></span></li>
          <li><span class="a-list-item"><span class="a-text-bold">Item model number\u200f : \u200e</span><span>MD-100-EDP</span></span></li>
          <li><span class="a-list-item"><span class="a-text-bold">Manufacturer reference\u200f : \u200e</span><span>REF-9988</span></span></li>
          <li><span class="a-list-item"><span class="a-text-bold">EAN\u200f : \u200e</span><span>3348901234567</span></span></li>
        </ul>
      </div>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B00TEST123", country=AE_COUNTRY)
    assert parsed["brand"] == "Maison Demo"
    assert parsed["is_buyable"] is True
    assert parsed["price"] == 450.0
    assert parsed["sale_price"] == 450.0
    assert parsed["seller_name"] == "Dubai Luxury Scents LLC"
    assert parsed["model_number"] == "MD-100-EDP"
    assert parsed["mpn"] == "REF-9988"
    assert parsed["ean"] == "3348901234567"


def test_parse_pdp_twister_dimensions_and_sibling_asins():
    html = """
    <html><body>
      <span id="productTitle">Luxury Fragrance</span>
      <div id="twister_feature_div">
        <div id="variation_size_name">
          <label class="a-form-label">Size:</label>
          <span class="selection">100 ml</span>
        </div>
        <div id="variation_style_name">
          <label class="a-form-label">Style:</label>
          <span class="selection">Eau de Parfum</span>
        </div>
        <ul data-a-button-group='{"name":"size_name"}'>
          <li data-asin="B0CURRENT1" class="swatchSelect"></li>
          <li data-asin="B0SIBLING1" class="swatchAvailable"></li>
          <li data-asin="B0UNAVAIL1" data-initiallyunavailable="true"></li>
          <li data-asin="B0UNAVAIL2" class="a-button-unavailable"></li>
          <li data-asin="B0UNAVAIL3" class="default-slot-unavailable"></li>
          <li data-asin="B0UNAVAIL4" class="a-button-disabled"></li>
          <li data-asin="B0SIBLING2" class="swatchAvailable"></li>
        </ul>
      </div>
    </body></html>
    """
    parsed = parse_pdp_page(html, asin="B0CURRENT1", country=AE_COUNTRY)
    assert parsed["variant_dimensions"] == {
        "Size": "100 ml",
        "Style": "Eau de Parfum",
    }

    siblings = extract_sibling_variant_asins(html, "B0CURRENT1")
    assert siblings == ["B0SIBLING1", "B0SIBLING2"]


def test_captcha_signatures_and_product_spider_init(monkeypatch):
    assert is_amazon_captcha_response("https://www.amazon.ae/dp/B0TEST", b"api-services-support@amazon.com") is True
    assert is_amazon_captcha_response("https://www.amazon.ae/dp/B0TEST", b"Sorry! Something went wrong on our end") is True

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(
        crawler,
        countries="ae",
        asins="b09xs7jwhh,B0DGHMNQ5Z",
        max_items="5",
        discover_variants="false",
        save_to_redis="false",
    )
    assert spider.direct_mode is True
    assert spider.asins_list == ["B09XS7JWHH", "B0DGHMNQ5Z"]
    assert spider.max_items == 5
    assert spider.discover_variants is False
    assert spider.effective_save_to_redis is False
