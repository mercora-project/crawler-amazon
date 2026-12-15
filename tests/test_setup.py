from scrapy.utils.project import get_project_settings

from amazon.items import DiscoveredUrlItem, ProductItem
from amazon.middlewares import is_amazon_captcha_response
from amazon.pipelines import _build_backend_record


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
    assert settings.getdict("CATEGORIES") == {}


def test_items_instantiate_and_backend_record_contract():
    discovered = DiscoveredUrlItem(
        sku="B0DGHMNQ5Z",
        url="https://www.amazon.ae/dp/B0DGHMNQ5Z",
        title="Apple iPhone 16 Pro Max",
        brand="Apple",
        price=5099.0,
        sale_price=4699.0,
        category_id="electronics",
        category_name="Electronics",
        store_id="11111111-1111-1111-1111-111111111111",
    )
    assert discovered.sku == "B0DGHMNQ5Z"
    assert discovered.currency == "AED"

    product = ProductItem(
        sku="B0DGHMNQ5Z",
        url="https://www.amazon.ae/dp/B0DGHMNQ5Z",
        title="Apple iPhone 16 Pro Max",
        brand="Apple",
        price=5099.0,
        sale_price=4699.0,
        seller_name="Amazon.ae",
        store_id="11111111-1111-1111-1111-111111111111",
        ean="0195949821234",
        specs={"Storage": "256 GB"},
    )
    record = _build_backend_record(product.__dict__)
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
    assert record["CurrentPrice"] == 4699.0
    assert record["OriginalPrice"] == 5099.0
    assert record["Currency"] == "AED"


def test_amazon_captcha_detection():
    assert is_amazon_captcha_response("https://www.amazon.ae/errors/validateCaptcha", b"") is True
    assert is_amazon_captcha_response(
        "https://www.amazon.ae/dp/B0DGHMNQ5Z",
        b"<html><body><p>Type the characters you see in this image:</p></body></html>",
    ) is True
    assert is_amazon_captcha_response(
        "https://www.amazon.ae/dp/B0DGHMNQ5Z",
        b"<html><head><title>Apple iPhone 16 Pro Max</title></head></html>",
    ) is False
