from scrapy.utils.project import get_project_settings

from amazon.items import DiscoveredUrlItem, ProductDetailItem
from amazon.middlewares import is_amazon_captcha_response
from amazon.services.contracts import ProductDetail, ScrapedListingRecord, get_store_id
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
    assert settings.getdict("COUNTRIES")["ae"]["store_id"] == get_store_id("amazon", "ae")
    categories = settings.getdict("CATEGORIES")
    expected_keys = [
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
    assert list(categories.keys()) == expected_keys
    for key in expected_keys:
        node_id = str(categories[key].get("node_id") or "")
        assert node_id.isdigit() and len(node_id) > 0


def test_get_store_id_deterministic_and_env_override(monkeypatch):
    monkeypatch.delenv("MERCORA_STORE_ID_AMAZON_AE", raising=False)
    expected = "bd9ab965-f0e6-523c-8933-c0bc07eecd8d"
    assert get_store_id("amazon", "ae") == expected
    assert get_store_id(" Amazon ", " AE ") == expected

    monkeypatch.setenv("MERCORA_STORE_ID_AMAZON_AE", "custom-store-uuid-123")
    assert get_store_id("amazon", "ae") == "custom-store-uuid-123"


def test_items_and_scraped_listing_record_contract():
    store_id = get_store_id("amazon", "ae")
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
        store_id=store_id,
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
        store_id=store_id,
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
    assert record["StoreId"] == store_id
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


def test_extract_model_and_mpn_rejects_brand_and_digitless_candidates():
    from amazon.services.tools import extract_model_and_mpn

    specs = {
        "Item Model Number": "Nature Valley",
        "Model Name": "Generic",
        "Part Number": "47009991014",
    }
    assert extract_model_and_mpn("Nature Valley Oats & Honey Granola Bars", specs, brand="Nature Valley") == "47009991014"
    assert extract_model_and_mpn("Some Product", {"Model Number": "Unknown"}, brand="Some") is None
