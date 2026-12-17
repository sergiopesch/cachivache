"""Products with price and sizes from the Channel3 product API (ADR 0004
step C, the "product-data API" source).

Zara's and Uniqlo's own pages give a plain request no product data, so their
cards had no price (ThinkPad, 17 Dec). Channel3 returns structured offers.
Only the item words, the shop's domain and "men's or not" are sent, never the
transcript; only the shops' own offers are kept (by the offer's domain), the
UK market and pounds are asked for, and a price is shown in the currency
Channel3 reports for it, never converted.

Measure coverage and speed before wiring it in:
``python -m freefall.shop.channel3 "black jacket" --shop zara`` (key from
``CHANNEL3_API_KEY``)."""

from __future__ import annotations

import re
import time
from decimal import Decimal, InvalidOperation

from urllib.parse import urlsplit

import httpx

from ..providers._http import client
from .brands import BRANDS, brand_of
from .record import Product
from .search import NOT_MENS, _garment_of, names_garment  # one vocabulary in both shop sources

URL = "https://api.trychannel3.com/v1/search"
TIMEOUT_S = 3.0
LIMIT = 8  # a card shows four a shop; the rest is room for twins and other shops' offers
_CURRENCY = re.compile(r"[A-Z]{3}")


class Channel3Error(Exception):
    """The API did not answer usably. Never carries the key or a response body."""


# Sergio shops in the UK. Without this every price came back in US dollars
# (ThinkPad, 17 Dec); market fields are only accepted inside ``config``.
# (config.offer_refresh_timeout_ms would bound the answer time, but the API
# refuses it with 403 on this account: "restricted and not enabled".)
CONFIG = {"country": "GB", "currency": "GBP", "language": "en"}
# Channel3 gives its own redirect link for every offer, never the shop's page;
# the shop is named by the offer's ``domain`` (ThinkPad, 17 Dec, 12 of 12).
BUY_HOST = "buy.trychannel3.com"


def _keys(brands: str | tuple[str, ...]) -> tuple[str, ...]:
    return (brands,) if isinstance(brands, str) else tuple(brands)


def request_body(what: str, brands: str | tuple[str, ...], limit: int = LIMIT, any_gender: bool = False) -> dict:
    """The search for ``what`` on the shops' own sites, in stock, UK market.
    Several shops go in one request, ranked together by the garment.
    ``any_gender`` leaves the gender filter out (see ``ANY_GENDER``)."""
    filters: dict = {"website_ids": [BRANDS[k].domains[0] for k in _keys(brands)], "availability": ["InStock"]}
    if not NOT_MENS.search(what):
        if not any_gender:
            filters["gender"] = "male"  # as shop.search: Sergio shops for himself unless he says otherwise
        # Asked for, though children's T-shirts still came back with it
        # (ThinkPad, 17 Dec): read() drops them by their age and sizes.
        filters["age"] = ["adult"]
    return {"query": " ".join(what.split())[:200], "filters": filters, "limit": limit, "config": dict(CONFIG)}


def _offer_brand(offer: dict, keys: tuple[str, ...]):
    """The shop (one of ``keys``) an offer is from, or None: its link is on
    the shop's own https site, or it is Channel3's https redirect link and
    the offer's ``domain`` is the shop's."""
    url = offer.get("url")
    if not isinstance(url, str):
        return None
    url = url.split("#", 1)[0]
    brand = brand_of(url)
    if brand is None:
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        host = (parts.hostname or "").lower().rstrip(".")
        if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443) or host != BUY_HOST:
            return None
        domain = offer.get("domain")
        if not isinstance(domain, str):
            return None
        domain = domain.lower().strip().rstrip(".").removeprefix("www.")
        brand = next((b for b in BRANDS.values() if domain in b.domains), None)
    return brand if brand is not None and any(BRANDS[k] is brand for k in keys) else None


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


_ORDER = ("XXXS", "XXS", "XS", "S", "M", "L", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "5XL")


def _ordered(sizes: list[str]) -> list[str]:
    """Letter sizes smallest first ("3XL,L,M,S" came from Uniqlo); any other
    list stays as the shop gave it."""
    return sorted(sizes, key=_ORDER.index) if sizes and all(s in _ORDER for s in sizes) else sizes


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
            if _LETTER_SIZE.fullmatch(label):
                label = label.upper()  # "Xs", "3xl" from Uniqlo
            if not label:
                continue
            if label not in listed:
                listed.append(label)
            # Separately: a repeat of a size may be the one that says it is in stock.
            if isinstance(value, dict) and value.get("available") is True and label not in stocked:
                stocked.append(label)
    return tuple(_ordered(listed)[:24]), tuple(_ordered(stocked)[:24])


_CHILD_SIZE = re.compile(r"[\d½¼¾]\s*(?:years?|yrs?|months?|mths?)\b|^\d+(?:\.5|½)?C$", re.I)
_LETTER_SIZE = re.compile(r"(?:\d?x{0,3}[sml]|\dxl)", re.I)


# A title that opens by saying whose it is: "Kids' Fleece Full-Zip Jacket"
# came with no age and no sizes (17 Dec). Plural or possessive only, at the
# start: "Baby Cashmere Jumper" and "Kid Mohair Cardigan" name a fibre.
_KIDS_TITLE = re.compile(
    r"^\W*(?:(?:kids|boys|girls|children|toddlers|infants|babies|juniors|newborns)(?:['’]s?)?"
    r"|(?:kid|boy|girl|baby|toddler|infant|junior|newborn|child)['’]s)(?![\w-])",
    re.I,
)


# A search with no gender filter returns "Women's Fluffy Hooded Jacket" too.
_WOMENS_TITLE = re.compile(r"(?<![\w-])(?:wom[ae]n(?:['’]?s)?|ladies['’]?|mujer(?:es)?)(?![\w-])", re.I)


def _ages(item: dict) -> list[str]:
    ages = item.get("age")
    ages = [ages] if isinstance(ages, str) else _list(ages)
    return [a.lower() for a in ages if isinstance(a, str)]


def _adult(item: dict) -> bool:
    return "adult" in _ages(item)


def _childrens(item: dict, sizes: tuple[str, ...]) -> bool:
    """Marked for children by the API, or sized in years, months or "5C"."""
    marked = _ages(item)
    return bool(marked and "adult" not in marked) or any(_CHILD_SIZE.search(s) for s in sizes)


def read(body, brands: str | tuple[str, ...], adults_only: bool = True) -> list[Product]:
    """Product records from a search response, in the API's order. Anything
    that is not an offer of one of ``brands`` is dropped; the UK storefront
    and pounds come first when a product has several offers."""
    keys = _keys(brands)
    products = body.get("products") if isinstance(body, dict) else None
    out: list[Product] = []
    for item in products if isinstance(products, list) else []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("title"), 200)
        offers = [(o, b) for o in _list(item.get("offers")) if isinstance(o, dict) and (b := _offer_brand(o, keys))]
        if not name or not offers:
            continue

        def own_page(o) -> bool:
            return brand_of(o["url"].split("#", 1)[0]) is not None

        offers.sort(key=lambda ob: (not (own_page(ob[0]) and ob[1].uk.match(ob[0]["url"])), _price(ob[0])[1] != "GBP"))
        offer, brand = offers[0]
        price, currency = _price(offer)
        stock = offer.get("availability")
        images = tuple(
            i["url"]
            for i in _list(item.get("images"))
            if isinstance(i, dict) and isinstance(i.get("url"), str) and i["url"].startswith("https://")
        )
        if not own_page(offer):
            notes = ("link goes through Channel3, not straight to the shop's page",)
            if currency != "GBP":
                notes += ("price is not in pounds",)
        else:
            notes = () if brand.uk.match(offer["url"]) else ("not the UK shop's page",)
        sizes, stocked = _sizes(
            offer.get("variants") if isinstance(offer.get("variants"), dict) else item.get("variants")
        )
        if adults_only and (
            _childrens(item, sizes) or (not _adult(item) and _KIDS_TITLE.search(name)) or _WOMENS_TITLE.search(name)
        ):
            continue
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
    what: str,
    brand_key: str | tuple[str, ...],
    key: str,
    *,
    limit: int = LIMIT,
    timeout: float = TIMEOUT_S,
    any_gender: bool = False,
) -> list[Product]:
    try:
        resp = await client(URL).post(
            URL,
            json=request_body(what, brand_key, limit, any_gender),
            headers={"x-api-key": key, "Accept": "application/json"},
            timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0)),
        )
    except httpx.HTTPError as exc:
        raise Channel3Error(f"Channel3 unreachable: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise Channel3Error(f"Channel3: HTTP {resp.status_code}")  # never the body: it can quote headers
    try:
        return read(resp.json(), brand_key, adults_only=not NOT_MENS.search(what))
    except ValueError:
        raise Channel3Error("Channel3: not JSON") from None


# Shops whose own pages give no price to a plain request (ThinkPad, 17 Dec).
# Burberry's pages do, and Channel3 had nothing for "trench coat" there.
SHOPS = ("zara", "uniqlo")


# Channel3 tags Uniqlo's unisex hoodies and sweatshirts as female, so the
# men's filter hides them: "hoodie" and "sweatshirt" gave 0 of 8 with it, 2
# and 8 of 8 without (ThinkPad, 17 Dec). For these shops, an answer with none
# of the garment is asked again without the gender filter; read() keeps
# women's and children's items out by title, age and sizes.
ANY_GENDER = frozenset({"uniqlo"})
ANY_GENDER_LIMIT = 16
# Asking twice, one after the other, held the first hoodie card to 3.5 s
# (black jacket: 1.85 s). These garments go without the filter at once.
ANY_GENDER_FIRST = frozenset({"hoodie", "sweatshirt"})


# A search Channel3 has not seen lately took 5 to 10 s, a repeat about 1.2 s
# (ThinkPad, 17 Dec). Answers are kept here for a while, so asking again for
# the same garment is instant and costs no credit. Memory only.
CACHE_S = 900.0
CACHE_MAX = 64
CATALOG_TIMEOUT_S = 10.0
_cache: dict[tuple[str, tuple[str, ...]], tuple[float, list[Product]]] = {}


def catalog(key: str, *, limit: int = LIMIT, timeout: float = CATALOG_TIMEOUT_S, now=time.monotonic):
    """A ``shop.search.Catalog`` backed by Channel3 with ``key``: one request
    (one credit) per call, none for an answer still in the cache, and a
    second one only for a shop in ``ANY_GENDER`` whose men's answer has none
    of the garment asked for."""

    async def run(what: str, brands: tuple[str, ...]) -> list[Product]:
        slot = (" ".join(what.casefold().split()), tuple(brands))
        hit = _cache.get(slot)
        if hit is not None and now() - hit[0] < CACHE_S:
            return list(hit[1])
        garment = _garment_of(what)
        wide = set(brands) <= ANY_GENDER and not NOT_MENS.search(what) and garment is not None
        if wide and ANY_GENDER_FIRST & set(garment):
            # Known to be hidden by the men's filter: one search, without it.
            found = await search(what, brands, key, limit=ANY_GENDER_LIMIT, timeout=timeout, any_gender=True)
        else:
            found = await search(what, brands, key, limit=limit, timeout=timeout)
        if wide and not ANY_GENDER_FIRST & set(garment) and not any(names_garment(what, p.name) for p in found):
            # One more credit, only when the first answer has none of the garment.
            wider = await search(what, brands, key, limit=ANY_GENDER_LIMIT, timeout=timeout, any_gender=True)
            if any(names_garment(what, p.name) for p in wider):
                found = wider
        if found:  # an empty answer may be a bad moment: ask again next time
            while len(_cache) >= CACHE_MAX:
                _cache.pop(next(iter(_cache)))
            _cache[slot] = (now(), found)
        return found

    return run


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
    ap.add_argument("--shop", choices=[*sorted(BRANDS), "all"], default="zara")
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
                found = await search(a.what, tuple(BRANDS) if a.shop == "all" else a.shop, key)
            except Channel3Error as exc:
                print(exc)
                return 1
            times.append((time.perf_counter() - t0) * 1000)
        pounds = sum(1 for p in found if p.currency == "GBP")
        priced = sum(1 for p in found if p.price is not None)
        sized = sum(1 for p in found if p.sizes)
        stocked = sum(1 for p in found if p.sizes_in_stock)
        pictured = sum(1 for p in found if p.images)
        shops = {b: sum(1 for p in found if p.brand == b) for b in sorted({p.brand for p in found})}
        print(
            f"{a.shop} {a.what!r}: {len(found)} products {shops}, {priced} priced, {pounds} in GBP, "
            f"{sized} with sizes, {stocked} with sizes in stock, {pictured} with a picture"
        )
        times.sort()
        p95 = times[min(len(times) - 1, int(len(times) * 0.95))]
        print(f"ms: median {statistics.median(times):.0f}, p95 {p95:.0f}, max {times[-1]:.0f} (n={len(times)})")
        for p in found[:8]:
            print(f"- {p.brand} | {p.name} | {p.price} {p.currency} | sizes {','.join(p.sizes[:8]) or '-'}")
        return 0

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
