# Mercora Amazon Crawler

Standalone Scrapy crawler (`mercora-crawler-amazon`) for **Amazon.ae (`ae`, `AED`)**, built with `uv`, `Scrapy`, `curl_cffi` (`AsyncSession`), and `Redis`.

- **Phase 1 (`category_urls`)**: Discovers organic ASINs and canonical `/dp/{ASIN}/` URLs from Amazon.ae browse-node search grids (`/s?rh=n:<NODE_ID>&fs=true`) and child subcategories, pushing deduplicated targets to `mercora:amazon:ae:urls_to_crawl`.
- **Phase 2 (`products`)**: Scrapes Amazon.ae PDPs (`/dp/{ASIN}`) and fetches all same-model variant prices/stock via a single Twister AJAX call (`twisterDimensionSlotsDefault`), fanning out each variant as a `ScrapedListingRecord` onto `mercora:scraped_listings_queue`.

For middleware, browse-node discovery, Twister Option A, and parser details, see [docs/AMAZON_CRAWLER.md](docs/AMAZON_CRAWLER.md).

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

## Running Spiders

```bash
# List spiders (category_urls, products)
uv run scrapy list

# Phase 1: Dry run on a single browse node (skip Redis, export JSONL)
uv run scrapy crawl category_urls -a countries=ae -a categories=small_appliances -a max_pages=2 -a subcategories=false -a save_to_redis=false -O data/smoke_cat.jsonl

# Phase 1: Discover browse nodes into Redis
uv run scrapy crawl category_urls -a countries=ae -a categories=electronics,mobiles,small_appliances -a max_pages=10

# Phase 1: Discover directly from raw Amazon.ae node ID or URL
uv run scrapy crawl category_urls -a nodes=16566535031 -a max_pages=5

# Phase 2: Direct smoke test (skip Redis, export JSONL)
uv run scrapy crawl products -a countries=ae -a asins=B0HLLBYPTX,B09TQG813W -a save_to_redis=false -O data/smoke_pdp.jsonl

# Phase 2: Redis queue consumer mode (one-shot with limit)
uv run scrapy crawl products -a countries=ae -a limit=100

# Always-On Daemon Mode (48h max lifecycle, polls every 2s, 180s idle seen-memory reset)
uv run scrapy crawl category_urls
uv run scrapy crawl products

# Trigger a daemon sweep via Redis control plane:
redis-cli RPUSH mercora:amazon:start_url '["ae","sa"]'
```

---

## Configuration & Testing

`amazon/settings.py` is the single source of truth for `COUNTRIES`, `CATEGORIES`, `MAX_PAGES_PER_CATEGORY`, `MAX_SUBCATEGORY_DEPTH`, `CURL_CFFI_IMPERSONATE`, `SESSION_WARMUP_ENABLED`, `DISCOVER_VARIANT_ASINS`, and Redis settings.

```bash
uv run pytest -v
uv run scrapy list
```
