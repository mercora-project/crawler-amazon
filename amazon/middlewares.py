import asyncio
import logging
import os
import uuid
from typing import Dict, Optional, Union

from curl_cffi.requests import AsyncSession
from scrapy import signals
from scrapy.http import HtmlResponse

logger = logging.getLogger("CurlCffiDownloaderMiddleware")

STRIP_RESPONSE_HEADERS = {b"content-encoding", b"content-length", b"transfer-encoding"}
ROTATE_STATUS_CODES = {403, 429, 503}
FORBIDDEN_OVERRIDE_HEADERS = {"user-agent", "accept-encoding"}

CAPTCHA_URL_MARKER = "/errors/validateCaptcha"
BLOCK_BODY_MARKERS = (
    "Type the characters you see in this image",
    "/errors/validateCaptcha",
    "api-services-support@amazon.com",
    "Sorry! Something went wrong on our end",
)


def build_document_headers(referer: Optional[str] = None) -> Dict[str, str]:
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Accept-Language": "en-AE,en-US;q=0.9,en;q=0.8",
        "Cache-Control": "max-age=0",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin" if referer else "none",
        "Sec-Fetch-User": "?1",
        "Priority": "u=0, i",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def build_ajax_headers(referer: str) -> Dict[str, str]:
    return {
        "Accept": "text/html,application/json,text/javascript,*/*;q=0.8",
        "Accept-Language": "en-AE,en-US;q=0.9,en;q=0.8",
        "Referer": referer,
        "X-Requested-With": "XMLHttpRequest",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "Priority": "u=1, i",
    }


def is_amazon_blocked(body: str, status: int) -> bool:
    if status in ROTATE_STATUS_CODES:
        return True
    text = body or ""
    return any(marker in text for marker in BLOCK_BODY_MARKERS)


def is_amazon_captcha_response(url: str, body: Union[bytes, str]) -> bool:
    if CAPTCHA_URL_MARKER in (url or ""):
        return True
    if isinstance(body, bytes):
        text = body.decode("utf-8", errors="ignore")
    else:
        text = body or ""
    return any(marker in text for marker in BLOCK_BODY_MARKERS)


class CurlCffiDownloaderMiddleware:
    def __init__(
        self,
        impersonate: str = "chrome",
        timeout: int = 20,
        proxy_template: Optional[str] = None,
        rotate_every: int = 15,
        warmup_enabled: bool = True,
        warmup_url: str = "https://www.amazon.ae/",
    ):
        self.impersonate = impersonate
        self.timeout = timeout
        self.proxy_template = proxy_template
        self.rotate_every = rotate_every
        self.warmup_enabled = warmup_enabled
        self.warmup_url = warmup_url

        self.session: Optional[AsyncSession] = None
        self.session_id = self._new_session_id()
        self.request_count = 0
        self._force_rotate = False
        self._lock = asyncio.Lock()

    @classmethod
    def from_crawler(cls, crawler):
        settings = crawler.settings
        impersonate = settings.get("CURL_CFFI_IMPERSONATE", "chrome")
        timeout = settings.getint("DOWNLOAD_TIMEOUT", 20)
        proxy_env_var = settings.get("PROXY_ENV_VAR", "MERCORA_PROXY_AE")
        proxy_template = os.environ.get(proxy_env_var) or settings.get("CURL_CFFI_PROXY")
        rotate_every = settings.getint("PROXY_ROTATE_EVERY", 15)
        warmup_enabled = settings.getbool("SESSION_WARMUP_ENABLED", True)
        warmup_url = settings.get("SESSION_WARMUP_URL", "https://www.amazon.ae/")

        mw = cls(
            impersonate=impersonate,
            timeout=timeout,
            proxy_template=proxy_template,
            rotate_every=rotate_every,
            warmup_enabled=warmup_enabled,
            warmup_url=warmup_url,
        )
        crawler.signals.connect(mw.spider_closed, signal=signals.spider_closed)
        return mw

    @staticmethod
    def _new_session_id() -> str:
        return uuid.uuid4().hex[:12]

    def _resolve_proxy(self, override_template: Optional[str] = None) -> Optional[str]:
        template = override_template or self.proxy_template
        if not template:
            return None
        if "{session_id}" in template:
            return template.replace("{session_id}", self.session_id)
        return template

    @staticmethod
    def _seed_uae_cookies(session: AsyncSession) -> None:
        session.cookies.set("i18n-prefs", "AED", domain=".amazon.ae")
        session.cookies.set("lc-acbae", "en_AE", domain=".amazon.ae")

    async def _close_session(self) -> None:
        if self.session is not None:
            try:
                await self.session.close()
            except Exception:
                pass
            self.session = None

    async def _create_and_warmup_session(self, proxy: Optional[str]) -> AsyncSession:
        session = AsyncSession(impersonate=self.impersonate)
        self._seed_uae_cookies(session)

        if self.warmup_enabled and self.warmup_url:
            proxies = {"http": proxy, "https": proxy} if proxy else None
            try:
                await session.request(
                    method="GET",
                    url=self.warmup_url,
                    headers=build_document_headers(referer=None),
                    impersonate=self.impersonate,
                    proxies=proxies,
                    timeout=self.timeout,
                    allow_redirects=True,
                )
            except Exception as exc:
                logger.warning("Session warmup failed for %s: %s", self.warmup_url, exc)

        self.session = session
        return session

    async def spider_closed(self) -> None:
        async with self._lock:
            await self._close_session()

    def _build_request_headers(self, request) -> Dict[str, str]:
        if request.meta.get("is_ajax"):
            headers = build_ajax_headers(referer=request.meta.get("referer") or "https://www.amazon.ae/")
        else:
            headers = build_document_headers(referer=request.meta.get("referer"))

        extra = request.meta.get("extra_headers")
        if isinstance(extra, dict):
            for k, v in extra.items():
                kl = str(k).lower()
                if kl in FORBIDDEN_OVERRIDE_HEADERS or kl.startswith("sec-ch-ua"):
                    continue
                headers[str(k)] = str(v)

        return headers

    async def process_request(self, request):
        async with self._lock:
            if (
                self._force_rotate
                or request.meta.get("rotate_session")
                or (self.rotate_every > 0 and self.request_count >= self.rotate_every)
            ):
                await self._close_session()
                self.session_id = self._new_session_id()
                self.request_count = 0
                self._force_rotate = False

            proxy = self._resolve_proxy(request.meta.get("proxy"))
            if self.session is None:
                session = await self._create_and_warmup_session(proxy)
            else:
                session = self.session

            self.request_count += 1

        headers = self._build_request_headers(request)
        proxies = {"http": proxy, "https": proxy} if proxy else None
        timeout = request.meta.get("download_timeout", self.timeout)

        try:
            res = await session.request(
                method=request.method,
                url=request.url,
                headers=headers,
                data=request.body or None,
                impersonate=self.impersonate,
                proxies=proxies,
                timeout=timeout,
                allow_redirects=not request.meta.get("dont_redirect", False),
            )
        except Exception as exc:
            logger.warning("CurlCffi request failed for %s: %s", request.url, exc)
            async with self._lock:
                if self.session is session:
                    self._force_rotate = True
            raise IOError(f"CurlCffi request error for {request.url}: {exc}") from exc

        final_url = str(res.url or request.url)
        status = res.status_code
        body_text = res.content.decode("utf-8", errors="ignore") if isinstance(res.content, bytes) else str(res.content or "")

        if is_amazon_blocked(body_text, status) or is_amazon_captcha_response(final_url, body_text):
            logger.warning("Amazon block/CAPTCHA detected for %s (status=%d); scheduling session rotation", final_url, status)
            async with self._lock:
                if self.session is session:
                    self._force_rotate = True
            if status == 200:
                status = 503

        clean_headers = {
            k: v
            for k, v in dict(res.headers).items()
            if (k.encode("utf-8") if isinstance(k, str) else k).lower() not in STRIP_RESPONSE_HEADERS
        }

        return HtmlResponse(
            url=final_url,
            status=status,
            headers=clean_headers,
            body=res.content,
            encoding="utf-8",
            request=request,
        )
