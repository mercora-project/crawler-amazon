import copy
from dataclasses import asdict, is_dataclass
import json
import logging
from typing import Optional
from itemadapter import ItemAdapter

from amazon.services.contracts import ScrapedListingRecord, iso_utc_now
from amazon.services.redis_service import RedisService
from amazon.services.tools import canonicalize_url, sanitize_currency_and_prices

logger = logging.getLogger("AmazonPipelines")


class RedisIngestionPipeline:
    def __init__(
        self,
        save_to_redis: bool = True,
        push_to_backend_queue: bool = True,
        redis_host: str = "localhost",
        redis_port: int = 6379,
        redis_db: int = 0,
        redis_key_prefix: str = "mercora",
        backend_queue_key: str = "mercora:scraped_listings_queue",
        crawler=None,
    ):
        self.save_to_redis = save_to_redis
        self.push_to_backend_queue = push_to_backend_queue
        self.redis_host = redis_host
        self.redis_port = redis_port
        self.redis_db = redis_db
        self.redis_key_prefix = redis_key_prefix
        self.backend_queue_key = backend_queue_key
        self.crawler = crawler
        self.redis_service: Optional[RedisService] = None

    @classmethod
    def from_crawler(cls, crawler):
        s = crawler.settings
        return cls(
            save_to_redis=s.getbool("SAVE_TO_REDIS", True),
            push_to_backend_queue=s.getbool("PUSH_TO_BACKEND_QUEUE", True),
            redis_host=s.get("REDIS_HOST", "localhost"),
            redis_port=s.getint("REDIS_PORT", 6379),
            redis_db=s.getint("REDIS_DB", 0),
            redis_key_prefix=s.get("REDIS_KEY_PREFIX", "mercora"),
            backend_queue_key=s.get("BACKEND_QUEUE_KEY", "mercora:scraped_listings_queue"),
            crawler=crawler,
        )

    def open_spider(self):
        spider = getattr(self.crawler, "spider", None)
        if spider is not None:
            save_override = getattr(spider, "save_to_redis", None)
            if save_override is not None:
                self.save_to_redis = bool(save_override)

            push_override = getattr(spider, "push_to_backend_queue", None)
            if push_override is not None:
                self.push_to_backend_queue = bool(push_override)

        self.redis_service = None
        if not self.save_to_redis:
            return

        key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else self.redis_key_prefix
        svc = RedisService(
            host=self.redis_host,
            port=self.redis_port,
            db=self.redis_db,
            key_prefix=key_root,
        )
        if svc.is_connected():
            self.redis_service = svc

    def process_item(self, item):
        if not self.redis_service:
            return item

        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        c_code = data.get("country_code", "ae")
        sku = data.get("sku")
        if not sku:
            return item

        is_product_detail = "specifications" in data or "seller_name" in data
        if not is_product_detail:
            self.redis_service.push_discovered_item("amazon", c_code, data)
            return item

        self.redis_service.mark_crawled("amazon", c_code, sku)

        variants = data.get("variants") or []
        discovered_key = self.redis_service.get_discovered_set_key("amazon", c_code)
        for var in variants:
            var_sku = var.get("sku")
            if not var_sku:
                continue
            if self.redis_service.client:
                self.redis_service.client.sadd(discovered_key, var_sku)
            self.redis_service.mark_crawled("amazon", c_code, var_sku)

        if self.push_to_backend_queue:
            store_id = data.get("store_id")
            if not store_id:
                logger.warning("Skipping backend queue push for %s (%s): missing StoreId", sku, c_code)
                return item

            raw_attrs = data.get("raw_attributes_json")
            if not raw_attrs:
                raw_attrs = json.dumps(data.get("specifications") or {}, ensure_ascii=False)

            crawled_at = data.get("scraped_at_utc") or iso_utc_now()
            currency = data.get("currency") or "AED"
            countries = self.crawler.settings.getdict("COUNTRIES") if self.crawler is not None else {}
            expected_currency = (countries.get(c_code) or {}).get("currency")
            sanitized = sanitize_currency_and_prices(
                data.get("current_price"),
                data.get("original_price"),
                bool(data.get("in_stock", False)),
                currency,
                expected_currency,
            )
            if sanitized is None:
                logger.warning(
                    "Dropping %s (%s): currency mismatch got=%s expected=%s",
                    sku,
                    c_code,
                    currency,
                    expected_currency,
                )
                return item
            curr_price, orig_price, in_stock = sanitized

            record = ScrapedListingRecord(
                StoreId=store_id,
                StoreSku=sku,
                Url=data.get("url") or "",
                RawTitle=data.get("title") or "",
                RawBrand=data.get("brand"),
                CurrentPrice=curr_price,
                OriginalPrice=orig_price,
                InStock=in_stock,
                SellerName=data.get("seller_name"),
                IsPrimeOrExpress=bool(data.get("express_delivery", False)),
                RawAttributesJson=raw_attrs,
                CrawledAt=crawled_at,
                Currency=currency,
            )
            self.redis_service.push_to_ingestion_queue(record.to_json(), queue_key=self.backend_queue_key)

            try:
                base_envelope = json.loads(raw_attrs)
            except Exception:
                base_envelope = {}

            parent_dims = base_envelope.get("variant_dimensions") or {}
            base_title = data.get("title") or ""
            base_title_lower = base_title.lower()

            _parent_id_keys = {
                "part number",
                "mpn",
                "manufacturer reference",
                "model number",
                "item model number",
                "ean",
                "upc",
                "gtin",
                "barcode",
            }
            _pack_weight_keys = {
                "item weight",
                "unit count",
                "number of pieces",
                "number of items",
                "item package weight",
                "item dimensions",
                "product dimensions",
                "total eaches",
            }
            _dim_spec_keys = {"size", "color", "flavor", "style", "scent", "configuration"}

            for var in variants:
                var_sku = var.get("sku")
                if not var_sku or var_sku == sku:
                    continue
                var_envelope = copy.deepcopy(base_envelope)
                var_envelope.pop("variants", None)
                var_envelope["price_source"] = "twister_ajax"

                var_dims = var.get("dimensions") or {}
                var_envelope["variant_dimensions"] = var_dims
                var_envelope["discount_percent"] = var.get("discount_percent")
                var_envelope["mpn"] = None
                var_envelope["gtin"] = None
                var_envelope["ean_or_upc"] = None
                var_envelope["model_number"] = None

                diff_dims = {
                    k: v
                    for k, v in var_dims.items()
                    if v and str(v).strip().lower() != str(parent_dims.get(k) or "").strip().lower()
                }
                size_or_config_differs = "size" in diff_dims or "configuration" in diff_dims

                var_specs = var_envelope.get("specs")
                if isinstance(var_specs, dict):
                    keys_to_delete = []
                    asin_key = None
                    for sk in list(var_specs.keys()):
                        sk_lower = sk.strip().lower()
                        if sk_lower == "asin":
                            asin_key = sk
                        elif sk_lower in _parent_id_keys:
                            keys_to_delete.append(sk)
                        elif size_or_config_differs and sk_lower in _pack_weight_keys:
                            keys_to_delete.append(sk)
                    for dk in keys_to_delete:
                        var_specs.pop(dk, None)
                    if asin_key is not None:
                        var_specs[asin_key] = var_sku
                    for dim_key in _dim_spec_keys:
                        dim_val = var_dims.get(dim_key)
                        if dim_val:
                            matched_key = next((sk for sk in var_specs if sk.strip().lower() == dim_key), None)
                            var_specs[matched_key or dim_key.capitalize()] = dim_val

                diff_vals = [
                    str(v).strip()
                    for v in diff_dims.values()
                    if str(v).strip() and str(v).strip().lower() not in base_title_lower
                ]
                var_title = f"{base_title} ({', '.join(diff_vals)})" if diff_vals else base_title

                var_record = ScrapedListingRecord(
                    StoreId=store_id,
                    StoreSku=var_sku,
                    Url=canonicalize_url(var.get("url") or ""),
                    RawTitle=var_title,
                    RawBrand=data.get("brand"),
                    CurrentPrice=var.get("current_price"),
                    OriginalPrice=var.get("original_price"),
                    InStock=bool(var.get("in_stock", False)),
                    SellerName=None,
                    IsPrimeOrExpress=False,
                    RawAttributesJson=json.dumps(var_envelope, ensure_ascii=False),
                    CrawledAt=crawled_at,
                    Currency=currency,
                )
                self.redis_service.push_to_ingestion_queue(var_record.to_json(), queue_key=self.backend_queue_key)

        return item
