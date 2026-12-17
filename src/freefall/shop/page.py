"""One plain request per chosen product page (ADR 0004 step C).

Only product pages of Sergio's three shops, only https, redirects followed
by hand and only within the same shop, the body read up to PAGE_MAX. No
cookies, no scripts run, nothing about Sergio is sent."""

from __future__ import annotations

import asyncio
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import urljoin

import httpx

from ..providers._http import USER_AGENT
from .brands import brand_of, product_url
from .record import Product
from .schema_org import PAGE_MAX, product

REDIRECTS_MAX = 3


class PageError(RuntimeError):
    pass


class PageGone(PageError):
    """The shop says the product is no longer there: 404, 410, or a redirect
    from the product page to a page that is not a product (Burberry sends a
    withdrawn product to its listing page; ThinkPad, 17 Dec: 9 of 30 product
    pages a search returned were gone)."""


_pool: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}


def _no_cookies() -> CookieJar:
    """A jar that refuses every cookie, so no shop session ever forms."""
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"user-agent": USER_AGENT},
        cookies=_no_cookies(),
        transport=transport,
        follow_redirects=False,
    )


def client() -> httpx.AsyncClient:
    """One pooled, cookie-less client per event loop (TLS sessions reused across shops)."""
    loop = asyncio.get_running_loop()
    c = _pool.get(loop)
    if c is None or c.is_closed:
        for old in [k for k in _pool if k.is_closed()]:
            _pool.pop(old, None)
        c = _pool[loop] = make_client()
    return c


async def fetch_product(url: str, *, timeout: float = 4.0) -> Product | None:
    """The product record from ``url``'s JSON-LD, or None when the page has none."""
    brand = product_url(url)
    if brand is None:
        raise PageError("not a product page of a known shop")
    http = client()
    t = httpx.Timeout(timeout, connect=min(timeout, 3.0))
    headers = {"Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-GB,en;q=0.8"}
    for _ in range(REDIRECTS_MAX + 1):
        try:
            async with http.stream("GET", url, headers=headers, timeout=t, follow_redirects=False) as resp:
                if resp.is_redirect:
                    nxt = urljoin(url, resp.headers.get("location", ""))
                    if brand_of(nxt) is not brand:
                        raise PageError("redirect left the shop")
                    if product_url(nxt) is not brand:
                        raise PageGone("redirected to a page that is not a product")
                    url = nxt
                    continue
                if resp.status_code in (404, 410):
                    raise PageGone(f"HTTP {resp.status_code}")
                if resp.status_code != 200:
                    raise PageError(f"HTTP {resp.status_code}")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) >= PAGE_MAX:
                        break
                text = body[:PAGE_MAX].decode(resp.encoding or "utf-8", "replace")
                return product(text, url)
        except httpx.HTTPError as exc:
            raise PageError(f"unreachable: {type(exc).__name__}") from None
    raise PageError("too many redirects")
