# Mercora Amazon Crawler

Standalone Scrapy crawler (`mercora-crawler-amazon`) for **Amazon.ae (`ae`, `AED`)**, built with `uv`, `Scrapy`, `curl_cffi` (`AsyncSession`), and `Redis`.

- **Phase 2 (`products`)**: Scrapes Amazon.ae PDPs (`/dp/{ASIN}`) and fetches all same-model variant prices/stock via a single Twister AJAX call (`twisterDimensionSlotsDefault`), fanning out each variant as a `ScrapedListingRecord` onto `mercora:scraped_listings_queue`.

For middleware, Twister Option A, and parser details, see [docs/AMAZON_CRAWLER.md](docs/AMAZON_CRAWLER.md).

---

## Setup

```bash
uv sync
cp .env.example .env
```

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MERCORA_PROXY_AE` | `None` | Proxy URL template; supports `{session_id}` placeholder |
| `REDIS_HOST` | `localhost` | Redis server hostname |
| `REDIS_PORT` | `6379` | Redis server port |
| `REDIS_DB` | `0` | Redis database index |

---

## Running `products`

```bash
# List spiders
uv run scrapy list

# Direct smoke test (skip Redis, export JSONL)
uv run scrapy crawl products -a countries=ae -a asins=B0HLLBYPTX,B09TQG813W -a save_to_redis=false -O data/smoke_pdp.jsonl

# Direct smoke test pushing to Redis & backend queue
uv run scrapy crawl products -a countries=ae -a asins=B09TQG813W

# Redis queue consumer mode (pops from mercora:amazon:ae:urls_to_crawl)
uv run scrapy crawl products -a countries=ae -a limit=100
```

---

## Configuration & Testing

`amazon/settings.py` is the single source of truth for `COUNTRIES`, `CATEGORIES`, `CURL_CFFI_IMPERSONATE`, `SESSION_WARMUP_ENABLED`, `DISCOVER_VARIANT_ASINS`, and Redis settings.

```bash
uv run pytest -v
uv run scrapy list
```
