# Amazon.ae Crawler Technical Reference

> **Global Standard**: Follows [docs/CRAWLER_BLUEPRINT.md](../../docs/CRAWLER_BLUEPRINT.md).

Standalone Scrapy project (`mercora-crawler-amazon`) targeting **Amazon.ae (`ae`, `AED`, `StoreId: 11111111-1111-1111-1111-111111111111`)**. All configuration lives in [`amazon/settings.py`](../amazon/settings.py).

---

## 1. Status & Scope

- **Implemented**: Phase 2 (`products` spider — `ProductSpider` in `amazon/spiders/product_spider.py`), PDP parser, Twister AJAX variant pricing, and `RedisIngestionPipeline`.
- **Planned**: Phase 1 (`category_urls` spider for Amazon.ae browse nodes; `CATEGORIES = {}` placeholder in `amazon/settings.py`).

---

## 2. Anti-Bot, Headers & Session Lifecycle (`amazon/middlewares.py`)

`CurlCffiDownloaderMiddleware` uses `curl_cffi.requests.AsyncSession` with `CURL_CFFI_IMPERSONATE = "chrome"`:

- **No Conflicting Headers**: `USER_AGENT = None` and `DEFAULT_REQUEST_HEADERS = {}` in `amazon/settings.py`. `_build_request_headers()` never forwards `User-Agent`, `Accept-Encoding`, or `Sec-Ch-Ua*`, letting `curl_cffi` emit consistent TLS/HTTP2 and header fingerprints.
- **Context-Aware Header Builders**:
  - `build_document_headers(referer)` (`is_ajax` unset): `Accept: text/html,...`, `Accept-Language: en-AE,en-US;q=0.9,en;q=0.8`, `Upgrade-Insecure-Requests: 1`, `Sec-Fetch-Dest: document`, `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Site: same-origin` (if `referer`) or `none`, `Sec-Fetch-User: ?1`.
  - `build_ajax_headers(referer)` (`request.meta["is_ajax"] = True`): `Accept: text/html,application/json,text/javascript,*/*;q=0.8`, `X-Requested-With: XMLHttpRequest`, `Sec-Fetch-Dest: empty`, `Sec-Fetch-Mode: cors`, `Sec-Fetch-Site: same-origin`.
- **Concurrency-Safe Session Lifecycle (`asyncio.Lock`)**:
  - Seeds UAE locale/currency cookies on `.amazon.ae`: `i18n-prefs=AED` and `lc-acbae=en_AE`.
  - Executes a single homepage warmup `GET` to `SESSION_WARMUP_URL` (`https://www.amazon.ae/`) when `SESSION_WARMUP_ENABLED = True`.
  - Rotates `AsyncSession` and `{session_id}` proxy session every `PROXY_ROTATE_EVERY` (`15`) requests, on `request.meta["rotate_session"]`, or on transport errors.
- **Soft-Block & CAPTCHA Detection**:
  - `is_amazon_blocked(body, status)` / `is_amazon_captcha_response(url, body)` flag `{403, 429, 503}` and body/URL markers (`/errors/validateCaptcha`, `"Type the characters you see in this image"`, `"api-services-support@amazon.com"`, `"Sorry! Something went wrong on our end"`).
  - Forces immediate session rotation on the next request and returns HTTP `503` on soft-blocked `200` responses so Scrapy's `RetryMiddleware` (`RETRY_TIMES = 3`) retries on a fresh session.

---

## 3. Option A Variant Strategy (1 PDP + 1 Twister AJAX + Pipeline Fan-Out)

Rather than crawling separate ~2 MB `/dp/{ASIN}` pages for every sibling variant, `ProductSpider` fetches the main PDP once and fires at most **one** Twister AJAX call:

1. **Main PDP Extraction (`parse_pdp_page` in `amazon/parsers.py`)**:
   - **Prices**: `_extract_selling_price` checks `.priceToPay:not([data-a-strike='true']):not(.a-text-price)` (`.a-offscreen` first, then `.a-price-whole` + `.a-price-fraction` reconstruction), then `.apex-pricetopay-*`, then non-struck `span.a-price`. Basis price uses `BASIS_PRICE_SELECTORS`.
   - **Availability**: Scoped via XPath `//*[@id="availability"]//text()[not(ancestor::script) and not(ancestor::style)]`, `#outOfStock`, and `#add-to-cart-button` / `#buy-now-button`.
   - **Seller Name**: Leaf selectors (`#sellerProfileTriggerId`, `#merchantInfoFeature_feature_div .offer-display-feature-text-message`, `desktop-merchant-info`, `#tabular-buybox` `"Sold by"` spans, `#merchant-info` XPath), stripping `"Shipper / Seller"`, `"Sold by"`, `"Ships from and sold by"`, and `"and Fulfilled by ..."`.
   - **Images**: Inserts `#landingImage` (`data-old-hires` or largest `data-a-dynamic-image`) as `images[0]`, appends `colorImages.initial` (`hiRes` -> `large`), and falls back to `#altImages` thumbnails (upgraded to `._AC_SL1500_.`, skipping `play-icon`, `360_icon`, `transparent-pixel`, `.gif`, and `11...` UI icon hashes) when `len(urls) <= 1`. Deduplicates by `/images/I/<asset_id>.`.
   - **Specs & Dimensions**: Extracts from `#productOverview_feature_div`, `prodDetTable`, `#prodDetails`, `#productDetails_*`, `#technicalSpecifications_section_1`, and `#detailBullets*_feature_div` (excluding `script`/`style` and skipping `Customer Reviews` / `Best Sellers Rank`). Normalizes via `normalize_specs()`, sets `parent_asin` as `family_id`, and normalizes `variant_dimensions` to lowercase `snake_case` (`color`, `style`, `size`, `scent`, `storage`, `ram`, `screen_size`, `regional_spec`).
2. **Twister Context & AJAX (`extract_twister_context`, `build_twister_ajax_url`, `parse_twister_ajax_response`)**:
   - Collects `available_asins` and `unavailable_asins` from `color_name`, `size_name`, `scent_name`, `configuration`, `flavor_name` rows (skipping `style_name` and cross-style unavailable swatches unless `include_styles=True`).
   - Single-SKU PDPs (`len(all_variant_asins) <= 1`) emit `ProductDetailItem` immediately with no AJAX call.
   - Multi-variant PDPs fire **one** `GET` to `/gp/product/ajax/twisterDimensionSlotsDefault` (`MAX_TWISTER_ASINS = 50`, `is_ajax=True`, `referer=response.url`), parsing the `&&&`-delimited stream. On error (`handle_twister_error`), gracefully falls back to the PDP price.
   - `build_variants_payload` and `attach_variants_to_parsed` canonicalize variant URLs (`https://www.amazon.ae/dp/<ASIN>/`), compute per-variant `discount_percent`, and reconcile the active SKU's top-level `current_price` / `original_price` / `in_stock`.
3. **Pipeline Fan-Out (`RedisIngestionPipeline` in `amazon/pipelines.py`)**:
   - Marks the main SKU and all sibling variant SKUs in `mercora:amazon:ae:discovered_skus` and `mercora:amazon:ae:crawled_skus`.
   - Pushes the main `ScrapedListingRecord` plus one `ScrapedListingRecord` per sibling variant (`var_sku != sku`) onto `mercora:scraped_listings_queue`, setting each sibling's own `variant_dimensions`, `discount_percent`, canonicalized `Url`, and removing `"variants"` from sibling `RawAttributesJson`.

---

## 4. Configuration (`amazon/settings.py`) & CLI Arguments

| Setting | Default | Notes |
| :--- | :--- | :--- |
| `CONCURRENT_REQUESTS` / `_PER_DOMAIN` | `2` / `2` | Conservative Amazon.ae concurrency |
| `DOWNLOAD_DELAY` / `DOWNLOAD_DELAY_JITTER` | `1.5` / `0.5` | Base delay with jitter |
| `AUTOTHROTTLE_ENABLED` | `True` | `START=1.5`, `MAX=30.0`, `TARGET=1.5` |
| `PROXY_ENV_VAR` / `PROXY_ROTATE_EVERY` | `MERCORA_PROXY_AE` / `15` | Session rotation threshold |
| `DISCOVER_VARIANT_ASINS` | `True` | Enables single Twister AJAX call |
| `QUEUE_IDLE_TIMEOUT` | `30.0` | Seconds to wait on empty Redis queue |

### `products` Spider `-a` Arguments

| Argument | Example | Description |
| :--- | :--- | :--- |
| `countries` | `ae` | Comma-separated country codes (default `DEFAULT_COUNTRIES`) |
| `sku` / `skus` / `asins` | `B0HLLBYPTX,B09TQG813W` | Direct-mode ASINs (skips Redis queue polling) |
| `url` / `urls` | `https://www.amazon.ae/dp/...` | Direct-mode PDP URLs |
| `limit` / `max_items` | `10` | Max targets to schedule |
| `discover_variants` | `true` / `false` | Override `DISCOVER_VARIANT_ASINS` |
| `include_styles` | `false` | Include `style_name` siblings (default `false`) |
| `save_to_redis` | `true` / `false` | Override `SAVE_TO_REDIS` |
| `push_to_backend_queue` | `true` / `false` | Override `PUSH_TO_BACKEND_QUEUE` |

---

## 5. Runbook & Tests

```bash
# List spiders
uv run scrapy list

# Smoke test (skip Redis, write JSONL)
uv run scrapy crawl products -a countries=ae -a asins=B0HLLBYPTX,B09TQG813W -a save_to_redis=false -O data/smoke_pdp.jsonl

# Redis queue consumer mode
uv run scrapy crawl products -a countries=ae -a limit=100

# Run unit tests
uv run pytest -v
```
