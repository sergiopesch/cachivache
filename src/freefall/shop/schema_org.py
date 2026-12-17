"""schema.org Product data from a product page's JSON-LD (ADR 0004 step C).

Shops publish their product data for search engines as JSON-LD; reading it
is one plain request and no browsing. Handles Product, ProductGroup with
``hasVariant`` (one variant per size), ``@graph`` wrappers, Offer and
AggregateOffer. Bounded: the page, the number of blocks and the variants
read are capped so a hostile page cannot make it slow."""

from __future__ import annotations

import html as html_lib
import json
import re
from decimal import Decimal, InvalidOperation

from .brands import brand_of
from .record import Product

PAGE_MAX = 3_000_000  # bytes of HTML read
BLOCKS_MAX = 20
VARIANTS_MAX = 80
IMAGES_MAX = 8

_LD = re.compile(
    r"<script\b[^>]*\btype\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script\s*>",
    re.IGNORECASE | re.DOTALL,
)
_IN_STOCK = {"instock", "limitedavailability", "onlineonly", "instoreonly", "preorder", "presale"}


def blocks(page: str) -> list:
    """Parsed JSON-LD objects, flattened through lists and @graph."""
    out: list = []
    for m in _LD.finditer(page[:PAGE_MAX]):
        if len(out) >= BLOCKS_MAX:
            break
        text = m.group(1).strip()
        if text.startswith("<!--"):
            text = text.removeprefix("<!--").removesuffix("-->")
        try:
            data = json.loads(text)
        except ValueError:
            continue
        stack = [data]
        while stack and len(out) < BLOCKS_MAX:
            item = stack.pop(0)
            if isinstance(item, list):
                stack[:0] = item
            elif isinstance(item, dict):
                if isinstance(item.get("@graph"), list):
                    stack[:0] = item["@graph"]
                else:
                    out.append(item)
    return out


def _types(obj: dict) -> set[str]:
    t = obj.get("@type")
    items = t if isinstance(t, list) else [t]
    return {str(x).rsplit("/", 1)[-1].lower() for x in items if x}


def _text(v, n: int = 300) -> str | None:
    if isinstance(v, dict):
        v = v.get("name") or v.get("@value")
    if isinstance(v, list):
        v = next((x for x in v if isinstance(x, str)), None)
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        return None
    s = " ".join(html_lib.unescape(str(v)).split())
    return s[:n] or None


def _https(urls, limit: int) -> tuple[str, ...]:
    if isinstance(urls, (str, dict)):
        urls = [urls]
    out = []
    for u in urls or []:
        if isinstance(u, dict):
            u = u.get("contentUrl") or u.get("url")
        if isinstance(u, str) and u.startswith("//"):
            u = "https:" + u
        if isinstance(u, str) and u.startswith("https://") and len(u) <= 2000 and u not in out:
            out.append(u)
        if len(out) >= limit:
            break
    return tuple(out)


def _offers(obj: dict) -> list[dict]:
    offers = obj.get("offers")
    if isinstance(offers, dict):
        if "aggregateoffer" in _types(offers) and isinstance(offers.get("offers"), list):
            return [o for o in offers["offers"] if isinstance(o, dict)] or [offers]
        return [offers]
    if isinstance(offers, list):
        return [o for o in offers if isinstance(o, dict)]
    return []


def _price(offer: dict) -> tuple[Decimal | None, str | None]:
    raw = offer.get("price", offer.get("lowPrice"))
    spec = offer.get("priceSpecification")
    if raw is None and isinstance(spec, dict):
        raw = spec.get("price")
    currency = offer.get("priceCurrency") or (spec.get("priceCurrency") if isinstance(spec, dict) else None)
    try:
        price = Decimal(str(raw).replace(",", ".")) if raw is not None else None
    except InvalidOperation:
        price = None
    if price is not None and (not price.is_finite() or price < 0):
        price = None
    cur = currency.upper() if isinstance(currency, str) and re.fullmatch(r"[A-Za-z]{3}", currency) else None
    return price, cur


def _available(offer: dict) -> bool | None:
    a = offer.get("availability")
    if not isinstance(a, str):
        return None
    return a.rsplit("/", 1)[-1].lower() in _IN_STOCK


def _size(obj: dict) -> str | None:
    s = obj.get("size")
    if isinstance(s, dict):
        s = s.get("name")
    return _text(s, 20)


def _variant_of(obj: dict, main: dict) -> bool:
    """True when ``obj`` names ``main`` as its group by @id or productGroupID."""
    ref = obj.get("isVariantOf")
    keys = {str(k) for k in (main.get("@id"), main.get("productGroupID")) if isinstance(k, (str, int))}
    if not keys:
        return False
    refs = ref if isinstance(ref, list) else [ref]
    for r in refs:
        if isinstance(r, dict):
            r = r.get("@id") or r.get("productGroupID")
        if isinstance(r, (str, int)) and str(r) in keys:
            return True
    return False


def product(page: str, url: str) -> Product | None:
    """The page's product as a record, or None if it carries no usable Product.

    ``url`` is the page that was fetched; the record keeps it rather than any
    URL the page claims, so a page cannot point the card somewhere else."""
    brand = brand_of(url)
    if brand is None:
        return None
    objs = blocks(page)
    main = next((o for o in objs if _types(o) & {"productgroup"}), None) or next(
        (o for o in objs if _types(o) & {"product"}), None
    )
    if main is None:
        return None
    name = _text(main.get("name"), 200)
    if not name:
        return None
    has = main.get("hasVariant") or []
    if isinstance(has, dict):  # JSON-LD allows a single value without a list
        has = [has]
    variants = [v for v in has[:VARIANTS_MAX] if isinstance(v, dict)] if isinstance(has, list) else []
    if not variants:
        # Separate Product blocks count only when they say they belong to this group.
        variants = [o for o in objs if o is not main and _types(o) & {"product"} and _variant_of(o, main)][
            :VARIANTS_MAX
        ]
    offers = _offers(main)
    price, currency = _price(offers[0]) if offers else (None, None)
    sizes: list[str] = []
    in_stock_sizes: list[str] = []
    stock_flags: list[bool] = []
    for v in variants:
        s = _size(v)
        voffers = _offers(v)
        avail = _available(voffers[0]) if voffers else None
        if price is None and voffers:
            price, currency = _price(voffers[0])
        if avail is not None:
            stock_flags.append(avail)
        if s and s not in sizes:
            sizes.append(s)
        # Separate from the size list: an earlier sold-out colour of the same
        # size must not hide a later one in stock.
        if s and avail and s not in in_stock_sizes:
            in_stock_sizes.append(s)
    if not stock_flags:
        stock_flags = [a for a in (_available(o) for o in offers) if a is not None]
    if (s := _size(main)) and s not in sizes:
        sizes.append(s)
        if not variants and any(stock_flags) and s not in in_stock_sizes:
            in_stock_sizes.append(s)
    in_stock = any(stock_flags) if stock_flags else None
    images = _https(main.get("image"), IMAGES_MAX) or _https(
        [img for v in variants for img in _https(v.get("image"), 2)], IMAGES_MAX
    )
    notes = []
    if price is None:
        notes.append("no price")
    if variants and not sizes:
        notes.append("variants without sizes")
    return Product(
        brand=brand.name,  # from the domain fetched, never from what the page claims
        name=name,
        url=url,
        price=price,
        currency=currency,
        in_stock=in_stock,
        sizes=tuple(sizes),
        sizes_in_stock=tuple(in_stock_sizes),
        images=images,
        colour=_text(main.get("color"), 60),
        material=_text(main.get("material"), 120),
        sku=_text(main.get("sku") or main.get("productGroupID"), 60),
        category=_text(main.get("category"), 120),
        source="schema.org",
        notes=tuple(notes),
    )
