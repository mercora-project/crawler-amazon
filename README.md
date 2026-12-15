# mercora-crawler-amazon

Standalone Scrapy crawler scaffold for **Amazon.ae** (`ae`, `AED`).

## Setup

```bash
uv sync
cp .env.example .env
```

Edit `.env` with your proxy and Redis configuration (`MERCORA_PROXY_AE`, `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB`).

## Verification & Tests

```bash
uv run pytest -v
uv run scrapy list
```
