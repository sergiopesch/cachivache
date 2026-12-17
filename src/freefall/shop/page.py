"""One plain request per chosen product page (ADR 0004 step C).

Only product pages of Sergio's three shops, only https, redirects followed
by hand and only within the same shop, the body read up to PAGE_MAX. No
cookies, no scripts run, nothing about Sergio is sent."""

from __future__ import annotations

from urllib.parse import urljoin

import httpx

from ..providers._http import client
from .brands import brand_of, product_url
from .record import Product
from .schema_org import PAGE_MAX, product

REDIRECTS_MAX = 3


class PageError(RuntimeError):
    pass


async def fetch_product(url: str, *, timeout: float = 4.0) -> Product | None:
    """The product record from ``url``'s JSON-LD, or None when the page has none."""
    brand = product_url(url)
    if brand is None:
        raise PageError("not a product page of a known shop")
    http = client(f"https://{httpx.URL(url).host}")
    t = httpx.Timeout(timeout, connect=min(timeout, 3.0))
    headers = {"Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-GB,en;q=0.8"}
    for _ in range(REDIRECTS_MAX + 1):
        try:
            async with http.stream("GET", url, headers=headers, timeout=t, follow_redirects=False) as resp:
                if resp.is_redirect:
                    nxt = urljoin(url, resp.headers.get("location", ""))
                    if brand_of(nxt) is not brand:
                        raise PageError("redirect left the shop")
                    url = nxt
                    continue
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
