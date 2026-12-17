from scrapy.utils.project import get_project_settings

from amazon.items import DiscoveredUrlItem, ProductDetailItem
from amazon.middlewares import is_amazon_captcha_response
from amazon.services.contracts import ProductDetail, ScrapedListingRecord
from amazon.services.redis_service import RedisService


def test_settings_load_cleanly(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "amazon.settings")
    settings = get_project_settings()

    assert settings.get("BOT_NAME") == "amazon"
    assert settings.get("TWISTED_REACTOR") == "twisted.internet.asyncioreactor.AsyncioSelectorReactor"
    assert settings.get("CURL_CFFI_IMPERSONATE") == "chrome"
    assert settings.get("PROXY_ENV_VAR") == "MERCORA_PROXY_AE"
    assert settings.getint("PROXY_ROTATE_EVERY") == 15
    assert settings.getint("CONCURRENT_REQUESTS") == 2
    assert settings.getfloat("DOWNLOAD_DELAY") == 1.5
    assert settings.get("BACKEND_QUEUE_KEY") == "mercora:scraped_listings_queue"
    assert "ae" in settings.getdict("COUNTRIES")
    categories = settings.getdict("CATEGORIES")
    assert "health_personal_care" in categories
    assert "diet_nutrition" in categories


def test_items_and_scraped_listing_record_contract():
    discovered = DiscoveredUrlItem(
        sku="B0DGHMNQ5Z",
        url="https://www.amazon.ae/dp/B0DGHMNQ5Z/",
        title="Apple iPhone 16 Pro Max",
        brand="Apple",
        price=5099.0,
        sale_price=4699.0,
        category_id="electronics",
        category_name="Electronics",
        country_code="ae",
        currency="AED",
        store_id="11111111-1111-1111-1111-111111111111",
    )
    assert discovered.sku == "B0DGHMNQ5Z"
    assert discovered.currency == "AED"

    item = ProductDetailItem(
        sku="B0DGHMNQ5Z",
        url="https://www.amazon.ae/dp/B0DGHMNQ5Z/",
        title="Apple iPhone 16 Pro Max",
        brand="Apple",
        current_price=4699.0,
        original_price=5099.0,
        currency="AED",
        country_code="ae",
        in_stock=True,
        seller_name="Amazon.ae",
        express_delivery=True,
        specifications={"Storage": "256 GB"},
        store_id="11111111-1111-1111-1111-111111111111",
    )
    assert item.sku == "B0DGHMNQ5Z"

    detail = ProductDetail(
        sku=item.sku,
        url=item.url,
        title=item.title,
        brand=item.brand,
        current_price=item.current_price,
        original_price=item.original_price,
        currency=item.currency,
        country_code=item.country_code,
        in_stock=item.in_stock,
        seller_name=item.seller_name,
        express_delivery=item.express_delivery,
        specifications=item.specifications,
        store_id=item.store_id,
    )
    record = ScrapedListingRecord.from_product_detail(detail).to_backend_dict()
    assert list(record.keys()) == [
        "StoreId",
        "StoreSku",
        "Url",
        "RawTitle",
        "RawBrand",
        "CurrentPrice",
        "OriginalPrice",
        "InStock",
        "SellerName",
        "IsPrimeOrExpress",
        "RawAttributesJson",
        "CrawledAt",
        "Currency",
    ]
    assert record["StoreId"] == "11111111-1111-1111-1111-111111111111"
    assert record["CurrentPrice"] == 4699.0
    assert record["OriginalPrice"] == 5099.0
    assert record["IsPrimeOrExpress"] is True
    assert record["Currency"] == "AED"


def test_redis_service_keys_and_amazon_captcha_detection():
    svc = RedisService(host="127.0.0.1", port=6399, key_prefix="mercora")
    assert svc.get_discovery_queue_key("amazon", "ae") == "mercora:amazon:ae:urls_to_crawl"
    assert svc.get_discovered_set_key("amazon", "ae") == "mercora:amazon:ae:discovered_skus"
    assert svc.get_crawled_set_key("amazon", "ae") == "mercora:amazon:ae:crawled_skus"

    assert is_amazon_captcha_response("https://www.amazon.ae/errors/validateCaptcha", b"") is True
    assert is_amazon_captcha_response(
        "https://www.amazon.ae/dp/B0DGHMNQ5Z",
        b"<html><body><p>Type the characters you see in this image:</p></body></html>",
    ) is True
    assert is_amazon_captcha_response(
        "https://www.amazon.ae/dp/B0DGHMNQ5Z",
        b"<html><head><title>Apple iPhone 16 Pro Max</title></head></html>",
    ) is False


def test_normalize_specs_cellular_5g_not_grams():
    from amazon.services.tools import normalize_specs

    normalized = normalize_specs({"Cellular Technology": "5.5G", "Item Weight": "698g"})
    assert normalized == {"Cellular Technology": "5.5G", "Item Weight": "698 g"}
