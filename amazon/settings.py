import os
from dotenv import load_dotenv
from amazon.services.contracts import get_store_id

load_dotenv()

BOT_NAME = "amazon"

SPIDER_MODULES = ["amazon.spiders"]
NEWSPIDER_MODULE = "amazon.spiders"

ROBOTSTXT_OBEY = False
USER_AGENT = None
DEFAULT_REQUEST_HEADERS = {}

TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

CURL_CFFI_IMPERSONATE = "chrome"
PROXY_ENV_VAR = "MERCORA_PROXY_AE"
PROXY_ROTATE_EVERY = 15
SESSION_WARMUP_ENABLED = True
SESSION_WARMUP_URL = "https://www.amazon.ae/"
DOWNLOAD_TIMEOUT = 20

CONCURRENT_REQUESTS = 2
CONCURRENT_REQUESTS_PER_DOMAIN = 2
DOWNLOAD_DELAY = 1.5
DOWNLOAD_DELAY_JITTER = 0.5

AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 1.5
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.5

RETRY_ENABLED = True
RETRY_TIMES = 3
RETRY_HTTP_CODES = [403, 429, 500, 502, 503, 504]

DOWNLOADER_MIDDLEWARES = {
    "scrapy.downloadermiddlewares.httpcompression.HttpCompressionMiddleware": None,
    "amazon.middlewares.CurlCffiDownloaderMiddleware": 543,
}

ITEM_PIPELINES = {
    "amazon.pipelines.RedisIngestionPipeline": 400,
}

SAVE_TO_REDIS = True
PUSH_TO_BACKEND_QUEUE = True
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_DB = int(os.getenv("REDIS_DB", "0"))
REDIS_KEY_PREFIX = "mercora"
BACKEND_QUEUE_KEY = "mercora:scraped_listings_queue"

DEFAULT_COUNTRIES = ["ae"]
MAX_PAGES_PER_CATEGORY = 2000
MAX_CONSECUTIVE_EMPTY_PAGES = 2
CRAWL_SUBCATEGORIES = True
MAX_SUBCATEGORY_DEPTH = 5
DISCOVER_VARIANT_ASINS = True
QUEUE_IDLE_TIMEOUT = 0.0
DAEMON_MAX_RUNTIME_SECONDS = int(os.getenv("DAEMON_MAX_RUNTIME_SECONDS", "172800"))
DAEMON_POLL_INTERVAL_SECONDS = float(os.getenv("DAEMON_POLL_INTERVAL_SECONDS", "2.0"))
SEEN_RESET_IDLE_SECONDS = int(os.getenv("SEEN_RESET_IDLE_SECONDS", "180"))

COUNTRIES = {
    "ae": {
        "code": "ae",
        "name": "United Arab Emirates",
        "prefix": "ae-en",
        "domain": "www.amazon.ae",
        "currency": "AED",
        "store_id": get_store_id("amazon", "ae"),
    },
}

IGNORED_BRANDS = {"generic", "unbranded", "no brand", "oem", "unknown", "other"}
CATEGORIES = {
    "health_personal_care": {
        "id": "health_personal_care",
        "name": "Health & Personal Care",
        "node_id": "11601440031",
    },
    "diet_nutrition": {
        "id": "diet_nutrition",
        "name": "Diet & Nutrition Products",
        "node_id": "12373019031",
    },
}

LOG_LEVEL = "INFO"
FEED_EXPORT_ENCODING = "utf-8"
MAX_IDLE_TIME_BEFORE_CLOSE = 3600 * 30
