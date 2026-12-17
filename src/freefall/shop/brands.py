"""Sergio's shops and how to find their product pages (ADR 0004 step C).

Only these domains are ever fetched, and only over https. Brave Search with
``site:`` finds candidate pages; ``product_url`` drops category, search and
help pages before anything is fetched."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Brand:
    name: str
    domains: tuple[str, ...]  # registrable domains; subdomains allowed
    product_path: re.Pattern  # path shape of a product page
    # The UK storefront (prices in pounds). Brave's country=GB still returns
    # some other regions for Uniqlo (/us/, /sg/, /id/ on 17 Dec).
    uk: re.Pattern = re.compile(r"")


BRANDS = {
    # Zara product pages end in -p<digits>.html
    "zara": Brand(
        "Zara", ("zara.com",), re.compile(r"-p\d{5,}\.html$"), re.compile(r"^https://www\.zara\.com/uk/", re.I)
    ),
    # Uniqlo: /<region>/<lang>/products/<code>
    "uniqlo": Brand(
        "Uniqlo",
        ("uniqlo.com",),
        re.compile(r"/products/[A-Za-z0-9-]+"),
        re.compile(r"^https://www\.uniqlo\.com/uk/", re.I),
    ),
    # Burberry: product slugs end in -p<digits> (with or without .html)
    "burberry": Brand(
        "Burberry",
        ("burberry.com",),
        re.compile(r"-p\d{6,}(\.html)?$"),
        re.compile(r"^https://uk\.burberry\.com/", re.I),
    ),
}


# Spellings the ThinkPad's Whisper produced for the shops on 17 Dec ("Unico",
# "Uniclo"). A closed list: a spoken shop name maps here, nothing looser.
SPOKEN = {
    "zara": "zara",
    "uniqlo": "uniqlo",
    "unico": "uniqlo",
    "uniclo": "uniqlo",
    "uniklo": "uniqlo",
    "uniquelo": "uniqlo",
    "burberry": "burberry",
    "burbery": "burberry",
    "burberri": "burberry",
}


def brand_of(url: str) -> Brand | None:
    """The brand whose domain serves ``url`` over https, else None."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    for brand in BRANDS.values():
        if any(host == d or host.endswith("." + d) for d in brand.domains):
            return brand
    return None


def product_url(url: str) -> Brand | None:
    """The brand if ``url`` looks like one of its product pages."""
    brand = brand_of(url)
    if brand is None:
        return None
    path = urlsplit(url).path
    return brand if brand.product_path.search(path) else None


def site_query(brand_key: str, what: str) -> str:
    """A Brave query for ``what`` on one brand's own site."""
    brand = BRANDS[brand_key]
    what = " ".join(what.split())[:200]
    return f"{what} site:{brand.domains[0]}"
