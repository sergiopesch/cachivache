"""Products with price and sizes from the Channel3 product API (ADR 0004
step C, the "product-data API" source).

Zara's and Uniqlo's own pages give a plain request no product data, so their
cards had no price (ThinkPad, 17 Dec). Channel3 returns structured offers.
Only the item words, the shop's domain and "men's or not" are sent, never the
transcript; only offers on the shop's own https site are kept, and a price is
shown in the currency Channel3 reports for it, never converted.

Measure coverage and speed before wiring it in:
``python -m freefall.shop.channel3 "black jacket" --shop zara`` (key from
``CHANNEL3_API_KEY``)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

import httpx

from ..providers._http import client
from .brands import BRANDS, brand_of
from .record import Product
from .search import NOT_MENS  # one vocabulary for "not men's" in both shop sources

URL = "https://api.trychannel3.com/v1/search"
TIMEOUT_S = 3.0
LIMIT = 12
_CURRENCY = re.compile(r"[A-Z]{3}")


class Channel3Error(Exception):
    """The API did not answer usably. Never carries the key or a response body."""


def request_body(what: str, brand_key: str, limit: int = LIMIT) -> dict:
    """The search for ``what`` on one shop's own site, in stock."""
    filters: dict = {"website_ids": [BRANDS[brand_key].domains[0]], "availability": ["InStock"]}
    if not NOT_MENS.search(what):
        filters["gender"] = "male"  # as shop.search: Sergio shops for himself unless he says otherwise
    return {"query": " ".join(what.split())[:200], "filters": filters, "limit": limit}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _text(value, n: int) -> str:
    return " ".join(value.split())[:n] if isinstance(value, str) else ""


def _price(offer: dict) -> tuple[Decimal | None, str | None]:
    price = offer.get("price")
    if not isinstance(price, dict):
        return None, None
    amount, currency = price.get("price"), price.get("currency")
    if isinstance(amount, bool) or not isinstance(amount, (int, float, str)):
        return None, None
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        return None, None
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        return None, None
    if not value.is_finite() or value <= 0:
        return None, None
    return value, currency


def _sizes(variants) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(sizes listed, sizes in stock). A value is an object with ``label``
    (and ``exists`` / ``available``) in Channel3's variant model; a plain
    string or ``value`` / ``name`` is read too, since the public docs do not
    show the shape. In stock only when ``available`` is true."""
    options = variants.get("options") if isinstance(variants, dict) else None
    listed: list[str] = []
    stocked: list[str] = []
    for option in options if isinstance(options, list) else []:
        if not isinstance(option, dict) or _text(option.get("name"), 20).lower() not in ("size", "sizes", "talla"):
            continue
        values = option.get("values")
        for value in values if isinstance(values, list) else []:  # a bare "XL" is not a list of sizes
            if isinstance(value, dict):
                if value.get("exists") is False:
                    continue
                label = _text(value.get("label") or value.get("value") or value.get("name"), 20)
            else:
                label = _text(value, 20)
            if not label:
                continue
            if label not in listed:
                listed.append(label)
            # Separately: a repeat of a size may be the one that says it is in stock.
            if isinstance(value, dict) and value.get("available") is True and label not in stocked:
                stocked.append(label)
    return tuple(listed[:24]), tuple(stocked[:24])


def read(body, brand_key: str) -> list[Product]:
    """Product records from a search response, best first. Anything that is
    not an offer on the shop's own https site is dropped; the UK storefront
    and pounds come first when a product has several offers."""
    brand = BRANDS[brand_key]
    products = body.get("products") if isinstance(body, dict) else None
    out: list[Product] = []
    for item in products if isinstance(products, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("title"), 200)
        offers = [
            o
            for o in _list(item.get("offers"))
            if isinstance(o, dict) and isinstance(o.get("url"), str) and brand_of(o["url"].split("#", 1)[0]) is brand
        ]
        if not name or not offers:
            continue
        offers.sort(key=lambda o: (not brand.uk.match(o["url"]), _price(o)[1] != "GBP"))
        offer = offers[0]
        price, currency = _price(offer)
        stock = offer.get("availability")
        images = tuple(
            i["url"]
            for i in _list(item.get("images"))
            if isinstance(i, dict) and isinstance(i.get("url"), str) and i["url"].startswith("https://")
        )
        notes = () if brand.uk.match(offer["url"]) else ("not the UK shop's page",)
        sizes, stocked = _sizes(
            offer.get("variants") if isinstance(offer.get("variants"), dict) else item.get("variants")
        )
        materials = item.get("materials")
        out.append(
            Product(
                brand=brand.name,  # from the domain the offer is on, never from what the API claims
                name=name,
                url=offer["url"].split("#", 1)[0][:2000],
                price=price,
                currency=currency,
                in_stock={"InStock": True, "OutOfStock": False, "SoldOut": False}.get(stock)
                if isinstance(stock, str)
                else None,
                sizes=sizes,
                sizes_in_stock=stocked,
                images=images[:4],
                material=_text(materials[0], 60) or None if isinstance(materials, list) and materials else None,
                sku=_text(item.get("id"), 64) or None,
                source="channel3",
                notes=notes,
            )
        )
    return out


async def search(
    what: str, brand_key: str, key: str, *, limit: int = LIMIT, timeout: float = TIMEOUT_S
) -> list[Product]:
    try:
        resp = await client(URL).post(
            URL,
            json=request_body(what, brand_key, limit),
            headers={"x-api-key": key, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0)),
        )
    except httpx.HTTPError as exc:
        raise Channel3Error(f"Channel3 unreachable: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise Channel3Error(f"Channel3: HTTP {resp.status_code}")  # never the body: it can quote headers
    try:
        return read(resp.json(), brand_key)
    except ValueError:
        raise Channel3Error("Channel3: not JSON") from None


def main(argv: list[str] | None = None) -> int:
    """Coverage and latency of one search, n times: no key, body or image is
    printed, only counts, names, prices and milliseconds."""
    import argparse
    import asyncio
    import os
    import statistics
    import time

    ap = argparse.ArgumentParser(prog="python -m freefall.shop.channel3")
    ap.add_argument("what")
    ap.add_argument("--shop", choices=sorted(BRANDS), default="zara")
    ap.add_argument("-n", type=int, default=1)
    a = ap.parse_args(argv)
    key = os.environ.get("CHANNEL3_API_KEY", "")
    if not key:
        print("no CHANNEL3_API_KEY (save it with the Cachivache keys window)")
        return 2

    async def run() -> int:
        times, found = [], []
        for _ in range(max(1, a.n)):
            t0 = time.perf_counter()
            try:
                found = await search(a.what, a.shop, key)
            except Channel3Error as exc:
                print(exc)
                return 1
            times.append((time.perf_counter() - t0) * 1000)
        uk = sum(1 for p in found if not p.notes)
        priced = sum(1 for p in found if p.price is not None)
        sized = sum(1 for p in found if p.sizes)
        print(f"{a.shop} {a.what!r}: {len(found)} products, {uk} on the UK shop, {priced} priced, {sized} with sizes")
        print(f"ms: median {statistics.median(times):.0f}, max {max(times):.0f} (n={len(times)})")
        for p in found[:6]:
            print(
                f"- {p.name} | {p.price} {p.currency} | sizes {len(p.sizes)} | {'UK' if not p.notes else 'other region'}"
            )
        return 0

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
