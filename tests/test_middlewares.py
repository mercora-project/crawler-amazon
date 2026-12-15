import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import scrapy

from amazon.middlewares import (
    CurlCffiDownloaderMiddleware,
    build_ajax_headers,
    build_document_headers,
    is_amazon_blocked,
)


def _has_forbidden_headers(headers: dict) -> bool:
    for k in headers:
        kl = k.lower()
        if kl in ("user-agent", "accept-encoding") or kl.startswith("sec-ch-ua"):
            return True
    return False


def test_build_document_headers_without_and_with_referer():
    h_none = build_document_headers(None)
    assert h_none["Sec-Fetch-Site"] == "none"
    assert h_none["Sec-Fetch-Mode"] == "navigate"
    assert h_none["Sec-Fetch-Dest"] == "document"
    assert "Referer" not in h_none
    assert not _has_forbidden_headers(h_none)

    ref = "https://www.amazon.ae/s?k=dyson"
    h_ref = build_document_headers(ref)
    assert h_ref["Sec-Fetch-Site"] == "same-origin"
    assert h_ref["Referer"] == ref
    assert not _has_forbidden_headers(h_ref)


def test_build_ajax_headers():
    ref = "https://www.amazon.ae/dp/B09TQG813W"
    h = build_ajax_headers(ref)
    assert h["X-Requested-With"] == "XMLHttpRequest"
    assert h["Sec-Fetch-Mode"] == "cors"
    assert h["Sec-Fetch-Dest"] == "empty"
    assert h["Referer"] == ref
    assert "Upgrade-Insecure-Requests" not in h
    assert not _has_forbidden_headers(h)


def test_middleware_ignores_scrapy_injected_headers():
    mw = CurlCffiDownloaderMiddleware(warmup_enabled=False)
    req = scrapy.Request(
        "https://www.amazon.ae/dp/B09TQG813W",
        headers={
            "User-Agent": "Scrapy/2.20.0",
            "Accept-Encoding": "gzip",
            "Sec-Ch-Ua": '"Fake"',
        },
        meta={
            "extra_headers": {
                "User-Agent": "ShouldBeIgnored",
                "X-Custom-Safe": "ok",
            }
        },
    )
    merged = mw._build_request_headers(req)
    assert not _has_forbidden_headers(merged)
    assert merged["X-Custom-Safe"] == "ok"


def test_session_cookies_warmup_once_under_concurrency(monkeypatch):
    created_sessions = []

    class FakeSession:
        def __init__(self, impersonate=None):
            self.impersonate = impersonate
            self.cookies = MagicMock()
            self.calls = []
            created_sessions.append(self)

        async def request(self, **kwargs):
            self.calls.append(kwargs["url"])
            await asyncio.sleep(0.01)
            return SimpleNamespace(
                url=kwargs["url"],
                status_code=200,
                headers={"Content-Type": "text/html"},
                content=b"<html><body><span id='productTitle'>OK</span></body></html>",
            )

        async def close(self):
            pass

    monkeypatch.setattr("amazon.middlewares.AsyncSession", FakeSession)

    async def _run():
        mw = CurlCffiDownloaderMiddleware(warmup_enabled=True, warmup_url="https://www.amazon.ae/")
        req1 = scrapy.Request("https://www.amazon.ae/dp/B000000001")
        req2 = scrapy.Request("https://www.amazon.ae/dp/B000000002")
        res1, res2 = await asyncio.gather(mw.process_request(req1), mw.process_request(req2))
        assert res1.status == 200
        assert res2.status == 200
        assert len(created_sessions) == 1
        sess = created_sessions[0]
        sess.cookies.set.assert_any_call("i18n-prefs", "AED", domain=".amazon.ae")
        sess.cookies.set.assert_any_call("lc-acbae", "en_AE", domain=".amazon.ae")
        assert sess.calls.count("https://www.amazon.ae/") == 1
        await mw.spider_closed()

    asyncio.run(_run())


def test_is_amazon_blocked_and_forced_rotation(monkeypatch):
    assert is_amazon_blocked("<html>Type the characters you see in this image</html>", 200) is True
    assert is_amazon_blocked("<html>api-services-support@amazon.com</html>", 200) is True
    assert is_amazon_blocked("<html>Sorry! Something went wrong on our end</html>", 200) is True
    assert is_amazon_blocked("<html>ok</html>", 503) is True
    assert is_amazon_blocked("<html><span id='productTitle'>Sony</span></html>", 200) is False

    sessions = []

    class FakeBlockThenOkSession:
        def __init__(self, impersonate=None):
            self.cookies = MagicMock()
            self.idx = len(sessions)
            sessions.append(self)

        async def request(self, **kwargs):
            if self.idx == 0:
                return SimpleNamespace(
                    url=kwargs["url"],
                    status_code=200,
                    headers={},
                    content=b"<html>Type the characters you see in this image</html>",
                )
            return SimpleNamespace(
                url=kwargs["url"],
                status_code=200,
                headers={},
                content=b"<html><span id='productTitle'>Valid Product</span></html>",
            )

        async def close(self):
            pass

    monkeypatch.setattr("amazon.middlewares.AsyncSession", FakeBlockThenOkSession)

    async def _run():
        mw = CurlCffiDownloaderMiddleware(warmup_enabled=False)
        first_sid = mw.session_id

        r1 = await mw.process_request(scrapy.Request("https://www.amazon.ae/dp/B09TQG813W"))
        assert r1.status == 503
        assert mw._force_rotate is True

        r2 = await mw.process_request(scrapy.Request("https://www.amazon.ae/dp/B09TQG813W"))
        assert r2.status == 200
        assert mw.session_id != first_sid
        assert len(sessions) == 2
        await mw.spider_closed()

    asyncio.run(_run())
