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
    # What goes after ``site:`` in a search. The UK storefront rather than the
    # bare domain: more product pages and no other regions (ThinkPad, 17 Dec:
    # 126 UK product pages against 34 over 15 searches).
    site: str = ""
    # Narrower kinds of a garment, searched only when the plain word finds no
    # product page. Brave indexes Zara's listing pages for "jacket" and its
    # product pages only for more specific words.
    kinds: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # A word put before the garment unless the request says who it is for.
    # Burberry: "trench coat" found 1 men's product page in 15, "men trench
    # coat" 10 to 12 of its men's coats, at the same cost (ThinkPad, 17 Dec).
    mens: str = ""
    # The shop answers a plain request for a product page truthfully, so a
    # 404 or a redirect to a listing means the product is gone. Zara's bot
    # check and Uniqlo's client-side pages say nothing either way.
    readable: bool = False


BRANDS = {
    # Zara product pages end in -p<digits>.html
    "zara": Brand(
        "Zara",
        ("zara.com",),
        re.compile(r"-p\d{5,}\.html$"),
        re.compile(r"^https://www\.zara\.com/uk/", re.I),
        "zara.com/uk/en",
        (
            ("jacket", ("bomber jacket", "leather jacket", "puffer jacket")),
            ("coat", ("wool coat", "trench coat", "puffer coat")),
            ("jeans", ("slim fit jeans", "straight fit jeans", "baggy jeans")),
            ("shoe", ("leather shoe", "trainer", "loafer")),  # "boot" found none
            ("t-shirt", ("basic t-shirt", "heavyweight t-shirt", "printed t-shirt")),
        ),
    ),
    # Uniqlo: /<region>/<lang>/products/<code>
    "uniqlo": Brand(
        "Uniqlo",
        ("uniqlo.com",),
        re.compile(r"/products/[A-Za-z0-9-]+"),
        re.compile(r"^https://www\.uniqlo\.com/uk/", re.I),
        "uniqlo.com/uk/en",
    ),
    # Burberry: product slugs end in -p<digits> (with or without .html)
    "burberry": Brand(
        "Burberry",
        ("burberry.com",),
        re.compile(r"-p\d{6,}(\.html)?$"),
        re.compile(r"^https://uk\.burberry\.com/", re.I),
        "uk.burberry.com",
        mens="men",
        readable=True,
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
    try:
        port = parts.port
    except ValueError:  # "https://www.zara.com:x/"
        return None
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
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


# Garment plurals whose singular is not "drop the s". A closed list: any
# other word only ever loses a final "s", or is left as it is.
_SINGULAR = {
    "scarves": "scarf",
    "dresses": "dress",
    "watches": "watch",
    "sandals": "sandal",
    "boxes": "box",
    "brushes": "brush",
    "bodies": "body",
}
# Plural in name only, or not safely cut: searched as said.
_KEEP = frozenset(
    "jeans trousers shorts chinos leggings joggers pants tights dungarees glasses sunglasses "
    "pyjamas pajamas braces accessories clothes boxers briefs trunks overalls culottes "
    "pantalones vaqueros gafas leggins".split()
)


def singular(what: str) -> str:
    """``what`` with its last word in the singular ("black jackets" ->
    "black jacket"): shops title product pages in the singular, so it finds
    product pages where the plural finds listing pages. Conservative: a word
    it is not sure of stays as said."""
    head, _, last = what.rpartition(" ")
    low = last.lower()
    if low in _SINGULAR:
        last = _SINGULAR[low]
    elif (
        low in _KEEP
        or len(low) < 4
        or not low.isascii()
        or not low.endswith("s")
        # "-ss"/"-us"/"-is" are singular; "-as"/"-os" may be a Spanish
        # adjective; "-es" after a sibilant needs the list above.
        or low.endswith(("ss", "us", "is", "as", "os", "shes", "ches", "xes", "ses", "zes"))
    ):
        return what
    else:
        last = last[:-1]  # jackets, gloves, ties, hoodies, shoes
    return f"{head} {last}" if head else last


def site_query(brand_key: str, what: str, mens: bool = False) -> str:
    """A Brave query for ``what`` on one brand's UK storefront. ``mens``
    asks for the men's range where the brand needs the word (``Brand.mens``)."""
    brand = BRANDS[brand_key]
    what = singular(" ".join(what.split())[:200])
    if mens and brand.mens:
        what = f"{brand.mens} {what}"
    return f"{what} site:{brand.site or brand.domains[0]}"


def narrower(brand_key: str, what: str) -> tuple[str, ...]:
    """More specific searches for a garment whose plain word found nothing:
    "black jackets" -> ("black bomber jacket", ...). Empty when the shop has
    none for it."""
    what = singular(" ".join(what.split())[:200])
    head, _, last = what.rpartition(" ")
    for word, kinds in BRANDS[brand_key].kinds:
        if last.lower() == word:
            return tuple(f"{head} {k}".strip() for k in kinds)
    return ()
