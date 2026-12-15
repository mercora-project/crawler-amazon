from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import json
import logging
from typing import Any, Dict, Optional

from itemadapter import ItemAdapter
import redis

logger = logging.getLogger("AmazonPipelines")


def _build_backend_record(data: Dict[str, Any]) -> Dict[str, Any]:
    sale_price = data.get("sale_price")
    list_price = data.get("price")
    if sale_price is not None and sale_price > 0:
        current_price = sale_price
        original_price = list_price if (list_price is not None and list_price > current_price) else current_price
    else:
        current_price = list_price
        original_price = list_price

    raw_attributes = {
        "category_id": data.get("category_id") or "",
        "category_name": data.get("category_name") or "",
        "mpn": data.get("mpn"),
        "model_number": data.get("model_number"),
        "gtin": data.get("ean"),
        "variant_dimensions": data.get("variant_dimensions") or {},
        "images": data.get("images") or [],
        "specs": data.get("specs") or {},
    }

    return {
        "StoreId": data["store_id"],
        "StoreSku": data["sku"],
        "Url": data.get("url") or "",
        "RawTitle": data.get("title") or "",
        "RawBrand": data.get("brand"),
        "CurrentPrice": current_price,
        "OriginalPrice": original_price,
        "InStock": bool(data.get("is_buyable", False)),
        "SellerName": data.get("seller_name"),
        "IsPrimeOrExpress": False,
        "RawAttributesJson": json.dumps(raw_attributes, ensure_ascii=False),
        "CrawledAt": data.get("scraped_at_utc") or datetime.now(timezone.utc).isoformat(),
        "Currency": data.get("currency") or "AED",
    }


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
    ):
        self.save_to_redis = save_to_redis
        self.push_to_backend_queue = push_to_backend_queue
        self.redis_host = redis_host
        self.redis_port = redis_port
        self.redis_db = redis_db
        self.redis_key_prefix = redis_key_prefix
        self.backend_queue_key = backend_queue_key
        self.client: Optional[redis.Redis] = None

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
        )

    def open_spider(self, spider):
        save_override = getattr(spider, "save_to_redis", None)
        if save_override is not None:
            self.save_to_redis = bool(save_override)

        push_override = getattr(spider, "push_to_backend_queue", None)
        if push_override is not None:
            self.push_to_backend_queue = bool(push_override)

        self.client = None
        if not self.save_to_redis:
            return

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
            self.client = client
        except Exception as exc:
            logger.warning("Redis unavailable (%s); continuing without Redis persistence", exc)
            self.client = None

    def process_item(self, item, spider):
        if not self.client:
            return item

        data = asdict(item) if is_dataclass(item) else ItemAdapter(item).asdict()
        c_code = str(data.get("country_code") or "ae").lower()
        sku = data.get("sku")
        if not sku:
            return item

        is_product_detail = "specs" in data or "seller_name" in data
        if not is_product_detail:
            discovered_key = f"{self.redis_key_prefix}:amazon:{c_code}:discovered_skus"
            queue_key = f"{self.redis_key_prefix}:amazon:{c_code}:urls_to_crawl"
            if self.client.sadd(discovered_key, sku):
                self.client.rpush(queue_key, json.dumps(data, ensure_ascii=False))
            return item

        crawled_key = f"{self.redis_key_prefix}:amazon:{c_code}:crawled_skus"
        self.client.sadd(crawled_key, sku)

        if self.push_to_backend_queue:
            if not data.get("store_id"):
                logger.warning("Skipping backend queue push for %s (%s): missing store_id", sku, c_code)
                return item
            record = _build_backend_record(data)
            self.client.rpush(self.backend_queue_key, json.dumps(record, ensure_ascii=False))

        return item
