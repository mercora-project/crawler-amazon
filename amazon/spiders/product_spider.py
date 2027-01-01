import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider
from scrapy.spidermiddlewares.httperror import HttpError

from amazon.items import ProductDetailItem
from amazon.parsers import (
    attach_variants_to_parsed,
    build_twister_ajax_url,
    build_variants_payload,
    extract_asin,
    extract_twister_context,
    parse_pdp_page,
    parse_twister_ajax_response,
)
from amazon.services.contracts import get_store_id
from amazon.services.redis_service import RedisService

logger = logging.getLogger("AmazonProductSpider")

REDIS_BATCH_SIZE = 4
MAX_TWISTER_ASINS = 50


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
        sku: Optional[str] = None,
        skus: Optional[str] = None,
        asins: Optional[str] = None,
        url: Optional[str] = None,
        urls: Optional[str] = None,
        limit: Optional[str] = None,
        max_items: Optional[str] = None,
        idle_timeout: Optional[str] = None,
        discover_variants: Optional[str] = None,
        include_styles: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        push_to_backend_queue: Optional[str] = None,
        daemon: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries

        raw_asins: List[str] = []
        for raw_group in (sku, skus, asins):
            if raw_group:
                for token in str(raw_group).split(","):
                    cleaned = token.strip().upper()
                    if cleaned and cleaned not in raw_asins:
                        raw_asins.append(cleaned)
        self.asins_list = raw_asins

        raw_urls: List[str] = []
        for raw_group in (url, urls):
            if raw_group:
                for token in str(raw_group).split(","):
                    cleaned = token.strip()
                    if cleaned and cleaned not in raw_urls:
                        raw_urls.append(cleaned)
        self.urls_list = raw_urls

        effective_limit = limit if limit is not None else max_items
        self.max_items = int(effective_limit) if effective_limit is not None else None
        self._idle_timeout_arg = float(idle_timeout) if idle_timeout is not None else None
        self._discover_variants_arg = _parse_bool(discover_variants)
        self.include_styles = bool(_parse_bool(include_styles))
        self.save_to_redis = _parse_bool(save_to_redis)
        self.push_to_backend_queue = _parse_bool(push_to_backend_queue)
        self._daemon_arg = _parse_bool(daemon)

        self.direct_mode = bool(self.asins_list or self.urls_list)
        self.discover_variants = True
        self.idle_timeout = 0.0
        self.daemon_mode = False
        self.daemon_max_runtime = 172800.0
        self.daemon_poll_interval = 2.0
        self.seen_reset_idle_seconds = 180.0
        self.started_at = time.monotonic()
        self.seen_reset_done = False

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
            "store_id": get_store_id("amazon", "ae"),
        }

        self.redis_service: Optional[RedisService] = None
        self.streaming_redis = False
        self.scheduled_count = 0
        self.seen_asins: set[str] = set()
        self.seen_keys: set[tuple[str, str]] = set()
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
        self.idle_timeout = (
            self._idle_timeout_arg
            if self._idle_timeout_arg is not None
            else settings.getfloat("QUEUE_IDLE_TIMEOUT", 0.0)
        )
        self.daemon_max_runtime = settings.getfloat("DAEMON_MAX_RUNTIME_SECONDS", 172800.0)
        self.daemon_poll_interval = settings.getfloat("DAEMON_POLL_INTERVAL_SECONDS", 2.0)
        self.seen_reset_idle_seconds = settings.getfloat("SEEN_RESET_IDLE_SECONDS", 180.0)

        if self._daemon_arg is not None:
            self.daemon_mode = bool(self._daemon_arg) and (not self.direct_mode)
        else:
            self.daemon_mode = (not self.direct_mode) and (self.max_items is None)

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
        if self._countries_arg:
            selected_codes: List[str] = []
            for raw in self._countries_arg.split(","):
                code = raw.strip().lower()
                if code == "all":
                    for k in countries_map:
                        if k not in selected_codes:
                            selected_codes.append(k)
                elif code and code not in selected_codes:
                    selected_codes.append(code)
        else:
            selected_codes = list(default_codes)
        self.target_countries = {
            code: countries_map[code] for code in selected_codes if code in countries_map
        }
        if self.target_countries:
            self.default_country = next(iter(self.target_countries.values()))

    def _get_redis_service(self) -> Optional[RedisService]:
        if self.redis_service is None:
            key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else self.redis_key_prefix
            svc = RedisService(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                key_prefix=key_root,
            )
            if svc.is_connected():
                self.redis_service = svc
        return self.redis_service

    def _make_pdp_request(self, target: Dict[str, Any], referer: Optional[str] = None) -> Optional[scrapy.Request]:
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

        is_refresh = str(target.get("job_type") or "").strip().lower() == "refresh"
        meta: Dict[str, Any] = {
            "asin": asin,
            "country": country,
            "category": category,
            "target": target,
            "is_refresh": is_refresh,
            "handle_httpstatus_list": [404, 410],
        }
        if referer:
            meta["referer"] = referer

        return scrapy.Request(
            url=url,
            callback=self.parse_pdp,
            errback=self.handle_request_error,
            dont_filter=True,
            meta=meta,
        )

    def _load_direct_targets(self) -> List[Dict[str, Any]]:
        targets: List[Dict[str, Any]] = []
        c_code = self.default_country.get("code", "ae")
        for asin in self.asins_list:
            if asin not in self.seen_asins:
                self.seen_asins.add(asin)
                targets.append({"sku": asin, "country_code": c_code})
        for url in self.urls_list:
            asin = extract_asin(url)
            if asin:
                if asin not in self.seen_asins:
                    self.seen_asins.add(asin)
                    targets.append({"sku": asin, "url": url, "country_code": c_code})
            else:
                self.logger.warning("Could not extract ASIN from URL: %s", url)
        return targets

    def _pop_redis_batch(self) -> List[Dict[str, Any]]:
        svc = self._get_redis_service()
        if not svc:
            return []

        remaining = (self.max_items - self.scheduled_count) if self.max_items is not None else REDIS_BATCH_SIZE
        if remaining <= 0:
            return []

        batch_limit = min(REDIS_BATCH_SIZE, remaining)
        targets: List[Dict[str, Any]] = []
        max_pops = batch_limit * 4
        pops = 0
        for c_code in self.target_countries:
            while len(targets) < batch_limit and pops < max_pops:
                popped = svc.pop_crawl_targets("amazon", c_code, batch_size=batch_limit - len(targets))
                if not popped:
                    break
                pops += len(popped)
                for item in popped:
                    sku = (item.get("sku") or "").strip().upper()
                    item_country = (item.get("country_code") or c_code).strip().lower()
                    is_refresh = str(item.get("job_type") or "").strip().lower() == "refresh"
                    if sku and not is_refresh and (
                        (item_country, sku) in self.seen_keys
                        or svc.is_crawled("amazon", item_country, sku)
                    ):
                        self.logger.debug("Skipping already-crawled sibling %s (%s)", sku, item_country)
                        continue
                    if sku:
                        self.seen_asins.add(sku)
                        self.seen_keys.add((item_country, sku))
                    targets.append(item)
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

        svc = self._get_redis_service()
        if not svc:
            self.logger.warning("No direct ASINs/URLs provided and Redis is unavailable. Exiting.")
            return

        self.streaming_redis = True
        for target in self._pop_redis_batch():
            req = self._make_pdp_request(target)
            if req:
                self.scheduled_count += 1
                yield req

    def spider_idle(self, spider=None):
        if not self.streaming_redis:
            return
        if self.max_items is not None and self.scheduled_count >= self.max_items:
            return

        batch = self._pop_redis_batch()
        if batch:
            self.idle_since = None
            self.seen_reset_done = False
            for target in batch:
                req = self._make_pdp_request(target)
                if req:
                    self.scheduled_count += 1
                    self.crawler.engine.crawl(req)
            raise DontCloseSpider

        if self.idle_since is None:
            self.idle_since = time.monotonic()
            if self.daemon_mode:
                self.logger.info(
                    "Redis queue empty; daemon idling (poll=%.1fs, seen_reset=%.0fs, max_runtime=%.0fs)...",
                    self.daemon_poll_interval,
                    self.seen_reset_idle_seconds,
                    self.daemon_max_runtime,
                )
            elif self.idle_timeout > 0:
                self.logger.info("Redis queue empty; waiting up to %.1fs for new items...", self.idle_timeout)

        if not self.daemon_mode:
            if self.idle_timeout > 0:
                if (time.monotonic() - self.idle_since) < self.idle_timeout:
                    if self.daemon_poll_interval > 0:
                        time.sleep(min(self.daemon_poll_interval, self.idle_timeout))
                    raise DontCloseSpider
            self.logger.info("Queue empty; closing ProductSpider.")
            return

        if not self.seen_reset_done and (time.monotonic() - self.idle_since) >= self.seen_reset_idle_seconds:
            self.seen_asins.clear()
            self.seen_keys.clear()
            svc = self._get_redis_service()
            if svc:
                for c_code in self.target_countries:
                    svc.reset_crawled_set("amazon", c_code)
            self.seen_reset_done = True
            self.logger.info(
                "Idle for %ds; reset seen/crawled memory in Redis and RAM.",
                int(self.seen_reset_idle_seconds),
            )

        if (time.monotonic() - self.started_at) >= self.daemon_max_runtime:
            self.logger.info("Daemon max runtime (48h) reached. Exiting cleanly.")
            return

        if self.daemon_poll_interval > 0:
            time.sleep(self.daemon_poll_interval)
        raise DontCloseSpider

    @staticmethod
    def _build_product_item(parsed: Dict[str, Any]) -> ProductDetailItem:
        return ProductDetailItem(
            sku=parsed["sku"],
            url=parsed["url"],
            title=parsed["title"],
            brand=parsed["brand"],
            model_number=parsed["model_number"],
            current_price=parsed["current_price"],
            original_price=parsed["original_price"],
            currency=parsed["currency"],
            country_code=parsed["country_code"],
            in_stock=parsed["in_stock"],
            seller_name=parsed["seller_name"],
            express_delivery=parsed["express_delivery"],
            rating=parsed["rating"],
            rating_count=parsed["rating_count"],
            images=parsed["images"],
            specifications=parsed["specifications"],
            store_id=parsed["store_id"],
            category_id=parsed["category_id"],
            category_name=parsed["category_name"],
            raw_attributes_json=parsed["raw_attributes_json"],
            scraped_at_utc=parsed["scraped_at_utc"],
            variants=parsed.get("variants"),
        )

    def _build_refresh_oos_item(
        self,
        target: Dict[str, Any],
        country: Dict[str, Any],
        reason: str,
        url: Optional[str] = None,
    ) -> ProductDetailItem:
        raw_attrs: Dict[str, Any] = {
            "availability_reason": reason,
            "discount_percent": None,
        }
        if target.get("job_id") is not None:
            raw_attrs["job_id"] = target.get("job_id")
        if target.get("listing_id") is not None:
            raw_attrs["listing_id"] = target.get("listing_id")
        return ProductDetailItem(
            sku=str(target.get("sku") or "").strip().upper(),
            url=url or str(target.get("url") or ""),
            title=str(target.get("title") or target.get("raw_title") or ""),
            current_price=None,
            original_price=None,
            currency=str(country.get("currency") or "AED").upper(),
            country_code=str(country.get("code") or "ae").lower(),
            in_stock=False,
            seller_name=None,
            express_delivery=False,
            images=[],
            specifications={"availability_reason": reason},
            store_id=country.get("store_id"),
            category_id=target.get("category_id"),
            category_name=target.get("category_name"),
            raw_attributes_json=json.dumps(raw_attrs, ensure_ascii=False),
            scraped_at_utc=datetime.now(timezone.utc).isoformat(),
        )

    def parse_pdp(self, response):
        asin = response.meta["asin"]
        country = response.meta["country"]
        category = response.meta.get("category")
        target = response.meta.get("target") or {"sku": asin, "url": response.url, "country_code": country.get("code", "ae")}
        is_refresh = bool(response.meta.get("is_refresh"))
        domain = country.get("domain", "www.amazon.ae")

        if response.status in (404, 410):
            reason = f"http_{response.status}"
            self.logger.info("PDP returned %s for %s (refresh=%s)", response.status, asin, is_refresh)
            if is_refresh:
                yield self._build_refresh_oos_item(target, country, reason, url=response.url)
            return

        if not extract_asin(response.url):
            self.logger.info("PDP redirected off-product page for %s -> %s (refresh=%s)", asin, response.url, is_refresh)
            if is_refresh:
                yield self._build_refresh_oos_item(target, country, "soft_404_redirect", url=target.get("url") or response.url)
            return

        self.seen_asins.add(asin)

        parsed = parse_pdp_page(response.text, asin=asin, country=country, category=category)

        if not parsed["title"]:
            self.logger.warning(
                "Dropping PDP for %s (%s): missing title (possible soft-block or stub page)",
                asin,
                response.url,
            )
            return

        if parsed["in_stock"] and parsed["current_price"] is None:
            self.logger.warning(
                "Incomplete PDP for %s (%s): title=%r, current_price=%r",
                asin,
                response.url,
                parsed["title"],
                parsed["current_price"],
            )

        twister_ctx = extract_twister_context(response.text, asin, include_styles=self.include_styles)

        if (
            self.discover_variants
            and len(twister_ctx["all_variant_asins"]) > 1
            and twister_ctx["available_asins"]
        ):
            ajax_url = build_twister_ajax_url(
                parent_asin=twister_ctx["parent_asin"],
                landing_asin=asin,
                variant_asins=twister_ctx["available_asins"][:MAX_TWISTER_ASINS],
                product_type_definition=twister_ctx["product_type_definition"],
                product_group_id=twister_ctx["product_group_id"],
                domain=domain,
            )
            yield scrapy.Request(
                url=ajax_url,
                callback=self.parse_twister_variants,
                errback=self.handle_twister_error,
                dont_filter=True,
                meta={
                    "is_ajax": True,
                    "referer": response.url,
                    "parsed": parsed,
                    "twister_ctx": twister_ctx,
                    "country": country,
                },
            )
            return

        variants = build_variants_payload(parsed, twister_ctx, twister_prices=None, domain=domain)
        for v in variants:
            if v.get("sku"):
                self.seen_asins.add(v["sku"])
        attach_variants_to_parsed(parsed, variants)
        yield self._build_product_item(parsed)

    def parse_twister_variants(self, response):
        parsed = response.meta["parsed"]
        twister_ctx = response.meta["twister_ctx"]
        country = response.meta["country"]
        domain = country.get("domain", "www.amazon.ae")

        twister_prices = parse_twister_ajax_response(response.text)
        variants = build_variants_payload(parsed, twister_ctx, twister_prices, domain=domain)
        for v in variants:
            if v.get("sku"):
                self.seen_asins.add(v["sku"])
        attach_variants_to_parsed(parsed, variants)

        in_stock_count = sum(1 for v in variants if v.get("in_stock"))
        self.logger.info(
            "Twister variants for %s: %d total (%d in stock)",
            parsed["sku"],
            len(variants),
            in_stock_count,
        )
        yield self._build_product_item(parsed)

    def handle_twister_error(self, failure):
        meta = failure.request.meta
        parsed = meta["parsed"]
        twister_ctx = meta["twister_ctx"]
        country = meta["country"]
        domain = country.get("domain", "www.amazon.ae")

        self.logger.warning("Twister AJAX failed for %s (%s); falling back to PDP price", parsed["sku"], failure.value)
        variants = build_variants_payload(parsed, twister_ctx, twister_prices=None, domain=domain)
        for v in variants:
            if v.get("sku"):
                self.seen_asins.add(v["sku"])
        attach_variants_to_parsed(parsed, variants)
        yield self._build_product_item(parsed)

    def handle_request_error(self, failure):
        asin = failure.request.meta.get("asin", "UNKNOWN")
        if failure.check(HttpError):
            response = failure.value.response
            self.logger.error(
                "Request failed for ASIN %s (status=%s, url=%s): %s",
                asin,
                response.status,
                response.url,
                failure.value,
            )
            return
        self.logger.error("Request failed for ASIN %s: %s", asin, failure.value)
