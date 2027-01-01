FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV PYTHONUNBUFFERED=1 \
    UV_NO_SYNC=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY scrapy.cfg ./
COPY amazon/ ./amazon/

RUN groupadd --system crawler && useradd --system --gid crawler --create-home --home-dir /home/crawler crawler \
    && chown -R crawler:crawler /app

USER crawler

ENTRYPOINT ["scrapy"]
CMD ["list"]
