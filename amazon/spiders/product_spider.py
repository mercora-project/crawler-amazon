import json
import logging
import time
from typing import Any, Dict, List, Optional
import redis
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider

from amazon.items import ProductItem, iso_utc_now
from amazon.parsers import extract_asin, extract_sibling_variant_asins, parse_pdp_page

logger = logging.getLogger("AmazonProductSpider")

REDIS_BATCH_SIZE = 16


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class ProductSpider(scrapy.Spider):
    name = "products"
    allowed_domains = ["amazon.ae"]

    def __init__(
        self,
        countries: Optional[str] = None,
        asins: Optional[str] = None,
        urls: Optional[str] = None,
        max_items: Optional[str] = None,
        discover_variants: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries
        self.asins_list = [a.strip().upper() for a in asins.split(",") if a.strip()] if asins else []
        self.urls_list = [u.strip() for u in urls.split(",") if u.strip()] if urls else []
        self.max_items = int(max_items) if max_items is not None else None
        self._discover_variants_arg = _parse_bool(discover_variants)
        self.save_to_redis = _parse_bool(save_to_redis)

        self.discover_variants = True
        self.idle_timeout = 30.0
        self.redis_host = "localhost"
        self.redis_port = 6379
        self.redis_db = 0
        self.redis_key_prefix = "mercora"
        self.effective_save_to_redis = True

        self.target_countries: Dict[str, Dict[str, Any]] = {}
        self.default_country: Dict[str, Any] = {
            "code": "ae",
            "name": "United Arab Emirates",
            "domain": "www.amazon.ae",
            "currency": "AED",
            "store_id": "11111111-1111-1111-1111-111111111111",
        }

        self.redis_client: Optional[redis.Redis] = None
        self.direct_mode = bool(self.asins_list or self.urls_list)
        self.streaming_redis = False
        self.scheduled_count = 0
        self.idle_since: Optional[float] = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider._init_from_settings(crawler.settings)
        crawler.signals.connect(spider.spider_idle, signal=signals.spider_idle)
        return spider

    def _init_from_settings(self, settings) -> None:
        self.discover_variants = (
            self._discover_variants_arg
            if self._discover_variants_arg is not None
            else settings.getbool("DISCOVER_VARIANT_ASINS", True)
        )
        self.idle_timeout = settings.getfloat("QUEUE_IDLE_TIMEOUT", 30.0)
        self.redis_host = settings.get("REDIS_HOST", "localhost")
        self.redis_port = settings.getint("REDIS_PORT", 6379)
        self.redis_db = settings.getint("REDIS_DB", 0)
        self.redis_key_prefix = settings.get("REDIS_KEY_PREFIX", "mercora")
        self.effective_save_to_redis = (
            self.save_to_redis
            if self.save_to_redis is not None
            else settings.getbool("SAVE_TO_REDIS", True)
        )

        countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or list(countries_map.keys())
        selected_codes = (
            [c.strip() for c in self._countries_arg.split(",") if c.strip()]
            if self._countries_arg
            else default_codes
        )
        self.target_countries = {
            code: countries_map[code] for code in selected_codes if code in countries_map
        }
        if self.target_countries:
            self.default_country = next(iter(self.target_countries.values()))

    def _get_redis_client(self) -> Optional[redis.Redis]:
        if self.redis_client is not None:
            return self.redis_client
        try:
            client = redis.Redis(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=5.0,
            )
            client.ping()
            self.redis_client = client
            return client
        except Exception as exc:
            self.logger.warning("Redis unavailable (%s)", exc)
            return None

    def _make_pdp_request(self, target: Dict[str, Any]) -> Optional[scrapy.Request]:
        asin = (target.get("sku") or extract_asin(target.get("url") or "") or "").upper()
        if not asin:
            return None

        c_code = str(target.get("country_code") or self.default_country.get("code", "ae")).lower()
        country = self.target_countries.get(c_code, self.default_country)
        domain = country.get("domain", "www.amazon.ae")
        url = target.get("url") or f"https://{domain}/dp/{asin}"
        category = None
        if target.get("category_id") or target.get("category_name"):
            category = {
                "id": target.get("category_id", ""),
                "name": target.get("category_name", ""),
            }

        return scrapy.Request(
            url=url,
            callback=self.parse_pdp,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "asin": asin,
                "country": country,
                "category": category,
            },
        )

    def _load_direct_targets(self) -> List[Dict[str, Any]]:
        targets: List[Dict[str, Any]] = []
        c_code = self.default_country.get("code", "ae")
        for asin in self.asins_list:
            targets.append({"sku": asin, "country_code": c_code})
        for url in self.urls_list:
            asin = extract_asin(url)
            if asin:
                targets.append({"sku": asin, "url": url, "country_code": c_code})
            else:
                self.logger.warning("Could not extract ASIN from URL: %s", url)
        return targets

    def _pop_redis_batch(self) -> List[Dict[str, Any]]:
        client = self._get_redis_client()
        if not client:
            return []

        remaining = (self.max_items - self.scheduled_count) if self.max_items is not None else REDIS_BATCH_SIZE
        if remaining <= 0:
            return []

        batch_limit = min(REDIS_BATCH_SIZE, remaining)
        targets: List[Dict[str, Any]] = []
        for c_code in self.target_countries:
            queue_key = f"{self.redis_key_prefix}:amazon:{c_code}:urls_to_crawl"
            while len(targets) < batch_limit:
                raw = client.lpop(queue_key)
                if not raw:
                    break
                if raw.startswith("{"):
                    try:
                        targets.append(json.loads(raw))
                        continue
                    except Exception:
                        pass
                asin = extract_asin(raw) or (raw.strip().upper() if len(raw.strip()) == 10 else None)
                if asin:
                    targets.append({"sku": asin, "url": raw if raw.startswith("http") else None, "country_code": c_code})
        return targets

    async def start(self):
        if self.direct_mode:
            targets = self._load_direct_targets()
            self.logger.info("ProductSpider direct mode: scheduling %d target(s)", len(targets))
            for target in targets:
                if self.max_items is not None and self.scheduled_count >= self.max_items:
                    break
                req = self._make_pdp_request(target)
                if req:
                    self.scheduled_count += 1
                    yield req
            return

        client = self._get_redis_client()
        if not client:
            self.logger.warning("No direct ASINs/URLs provided and Redis is unavailable. Exiting.")
            return

        self.streaming_redis = True
        for target in self._pop_redis_batch():
            req = self._make_pdp_request(target)
            if req:
                self.scheduled_count += 1
                yield req

    def spider_idle(self, spider):
        if not self.streaming_redis:
            return
        if self.max_items is not None and self.scheduled_count >= self.max_items:
            return

        batch = self._pop_redis_batch()
        if batch:
            self.idle_since = None
            for target in batch:
                req = self._make_pdp_request(target)
                if req:
                    self.scheduled_count += 1
                    self.crawler.engine.crawl(req)
            raise DontCloseSpider

        if self.idle_since is None:
            self.idle_since = time.monotonic()
            self.logger.info("Redis queue empty; waiting up to %.1fs for new items...", self.idle_timeout)

        if (time.monotonic() - self.idle_since) < self.idle_timeout:
            raise DontCloseSpider

        self.logger.info("Idle timeout (%.1fs) reached. Closing ProductSpider.", self.idle_timeout)

    def _enqueue_sibling_variants(self, html: str, asin: str, country: Dict[str, Any], category: Optional[Dict[str, Any]]) -> None:
        if not self.discover_variants or self.direct_mode or not self.effective_save_to_redis:
            return

        client = self._get_redis_client()
        if not client:
            return

        c_code = country.get("code", "ae").lower()
        domain = country.get("domain", "www.amazon.ae")
        discovered_key = f"{self.redis_key_prefix}:amazon:{c_code}:discovered_skus"
        queue_key = f"{self.redis_key_prefix}:amazon:{c_code}:urls_to_crawl"

        for sibling_asin in extract_sibling_variant_asins(html, asin):
            if client.sadd(discovered_key, sibling_asin):
                payload = {
                    "sku": sibling_asin,
                    "url": f"https://{domain}/dp/{sibling_asin}",
                    "country_code": c_code,
                    "category_id": (category or {}).get("id", ""),
                    "category_name": (category or {}).get("name", ""),
                }
                client.rpush(queue_key, json.dumps(payload, ensure_ascii=False))

    def parse_pdp(self, response):
        asin = response.meta["asin"]
        country = response.meta["country"]
        category = response.meta.get("category")

        parsed = parse_pdp_page(response.text, asin=asin, country=country, category=category)

        if not parsed["title"] or (parsed["is_buyable"] and parsed["price"] is None):
            self.logger.warning(
                "Incomplete PDP for %s (%s): title=%r, price=%r (possible geo/delivery-location or layout mismatch)",
                asin,
                response.url,
                parsed["title"],
                parsed["price"],
            )

        self._enqueue_sibling_variants(response.text, asin, country, category)

        yield ProductItem(
            sku=parsed["sku"],
            url=parsed["url"],
            title=parsed["title"],
            brand=parsed["brand"],
            price=parsed["price"],
            sale_price=parsed["sale_price"],
            currency=parsed["currency"],
            is_buyable=parsed["is_buyable"],
            availability=parsed["availability"],
            seller_name=parsed["seller_name"],
            category_id=parsed["category_id"],
            category_name=parsed["category_name"],
            country_code=parsed["country_code"],
            store_id=parsed["store_id"],
            mpn=parsed["mpn"],
            model_number=parsed["model_number"],
            ean=parsed["ean"],
            images=parsed["images"],
            specs=parsed["specs"],
            variant_dimensions=parsed["variant_dimensions"],
            scraped_at_utc=iso_utc_now(),
        )

    def handle_request_error(self, failure):
        asin = failure.request.meta.get("asin", "UNKNOWN")
        self.logger.error("Request failed for ASIN %s: %s", asin, failure.value)
