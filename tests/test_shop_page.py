"""Step C: product page fetch rules, with httpx's mock transport (offline)."""

import asyncio
import json

import httpx
import pytest

from freefall.providers import _http
from freefall.shop import page as page_mod
from freefall.shop.page import PageError, fetch_product

URL = "https://www.zara.com/uk/en/overshirt-p01234567.html"
LD = json.dumps({"@type": "Product", "name": "Overshirt", "offers": {"price": "39.99", "priceCurrency": "GBP"}})
HTML = f'<script type="application/ld+json">{LD}</script>'


def run(handler, url=URL, again=False):
    seen = []

    def wrap(request):
        seen.append(request)
        return handler(request)

    async def go():
        c = page_mod.make_client(httpx.MockTransport(wrap))
        orig = page_mod.client
        page_mod.client = lambda: c
        try:
            out = await fetch_product(url)
            if again:
                await fetch_product(url)
            return out
        finally:
            page_mod.client = orig
            await c.aclose()

    return asyncio.run(go()), seen


def test_reads_the_product_and_sends_no_cookie_or_personal_header():
    p, seen = run(lambda r: httpx.Response(200, html=HTML))
    assert p.name == "Overshirt" and str(p.price) == "39.99"
    assert len(seen) == 1 and "cookie" not in seen[0].headers and "authorization" not in seen[0].headers


def test_redirect_within_the_shop_is_followed_and_kept_as_the_url():
    target = "https://www.zara.com/gb/en/overshirt-p01234567.html"

    def h(r):
        if str(r.url) == URL:
            return httpx.Response(301, headers={"location": "/gb/en/overshirt-p01234567.html"})
        return httpx.Response(200, html=HTML)

    p, seen = run(h)
    assert p.url == target and len(seen) == 2


def test_redirect_off_the_shop_is_refused():
    with pytest.raises(PageError, match="left the shop"):
        run(lambda r: httpx.Response(302, headers={"location": "https://evil.example/p01234567.html"}))


def test_redirect_loop_stops():
    with pytest.raises(PageError, match="too many"):
        run(lambda r: httpx.Response(302, headers={"location": URL}))


def test_only_product_pages_of_the_three_shops():
    for bad in (
        "https://evil.example/x-p01234567.html",
        "http://www.zara.com/x-p01234567.html",
        "https://www.zara.com/uk/en/man-l640.html",
    ):
        with pytest.raises(PageError):
            run(lambda r: httpx.Response(200, html=HTML), bad)


def test_http_errors_are_named_without_the_body():
    with pytest.raises(PageError, match="HTTP 403"):
        run(lambda r: httpx.Response(403, text="secret body"))


def test_a_shop_cookie_is_never_sent_back():
    def h(r):
        if r.url.path.startswith("/uk/"):
            return httpx.Response(
                302,
                headers={"location": "/gb/en/overshirt-p01234567.html", "set-cookie": "sid=abc; Path=/; Secure"},
            )
        return httpx.Response(200, html=HTML, headers={"set-cookie": "track=1; Path=/"})

    p, seen = run(h, again=True)
    assert p.name == "Overshirt" and len(seen) == 4
    assert all("cookie" not in r.headers for r in seen)


def test_the_shop_client_is_its_own_not_the_model_pool():
    assert page_mod.client is not _http.client


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, html="<html>not found</html>"),
        httpx.Response(410),
        httpx.Response(301, headers={"location": "/uk/en/man-jackets-l640.html"}),  # its listing page
    ],
)
def test_a_product_that_is_gone_is_told_apart_from_a_page_that_cannot_be_read(answer):
    with pytest.raises(page_mod.PageGone):
        run(lambda r: answer)
    with pytest.raises(PageError) as other:
        run(lambda r: httpx.Response(403))
    assert not isinstance(other.value, page_mod.PageGone)
