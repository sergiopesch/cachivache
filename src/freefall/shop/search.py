"""Find products on Sergio's shops fast (ADR 0004 step C).

One Brave ``site:`` search per shop, all at once; product pages from the
results fetched in parallel; each product yielded the moment its page is
read, so the first card can show while the rest are still on the way. Only
the search words leave the machine, never the transcript."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import replace
from collections.abc import AsyncIterator, Awaitable, Callable

from ..tools import web
from .brands import BRANDS, SPOKEN, narrower, product_url, site_query
from .page import PageError, fetch_product
from .record import Product

PER_BRAND = 4  # product pages read per shop
PAGES_AT_ONCE = 8
DEADLINE_S = 4.5  # whole search, end to end
# One product page. A slower page shows its search-result record instead of
# holding the card open (ThinkPad: a rare page took 3.9 s of a 0.6 s search).
PAGE_WAIT_S = 1.5
# The product-data API answered in 1.2 s median, 1.5 s p95, 3.0 s worst
# (ThinkPad, 17 Dec, n=20): past this the card stops waiting for prices.
CATALOG_WAIT_S = 2.0

Search = Callable[[str], Awaitable[list[web.Result]]]
# (item words, shop keys) -> product records, ranked by the item across shops.
Catalog = Callable[[str, tuple[str, ...]], Awaitable[list[Product]]]
Fetch = Callable[[str], Awaitable[Product | None]]


# ASCII-only case folding for the shop token (see tools/answer.py _SHOP).
_BRAND_WORD = re.compile(
    r"\b(?:(?:on|at|from|in|en|de)\s+)?((?a:" + "|".join(sorted(SPOKEN, key=len, reverse=True)) + r"))('s)?\b", re.I
)
_JOIN = re.compile(r"\s*(?:,|\band\b|\bor\b|\by\b|\bo\b)\s*(?=$)|^\s*(?:,|\band\b|\bor\b)\s*", re.I)


# Words around the item that are not part of it (the router can echo them).
_ASK = re.compile(
    r"^(?:(?:let'?s|let us|i want to|i wanna|i'd like to|i would like to|i need to|help me|can you|could you|please|"
    r"vamos a|quiero|quisiera|necesito)\s+)*"
    r"(?:(?:find|show|get|buy|search for|look for|look at|shop for|go shopping for|see|browse|"
    r"busca|buscar|búscame|comprar|compra|ver|mirar)(?:\s+me)?\s+)?"
    r"(?:(?:a pair of|an|a|some|un|una|unos|unas)\s+)?(?=\S)",
    re.I,
)


def parse_query(text: str) -> tuple[tuple[str, ...], str]:
    """(shops named, item words): "black jacket on Zara or Uniqlo" ->
    (("zara", "uniqlo"), "black jacket"). No shop named: all three."""
    named = tuple(dict.fromkeys(k for k in (SPOKEN.get(m.group(1).lower()) for m in _BRAND_WORD.finditer(text)) if k))
    what = _BRAND_WORD.sub(" ", text)
    what = " ".join(what.split())
    what = _ASK.sub("", what)  # "let's buy some jackets" searches for "jackets"
    for _ in range(3):
        what = _JOIN.sub("", what).strip()
    return (named or tuple(BRANDS)), (what or text.strip())[:200]


# A distinct retailer suffix only: separator, then the shop's name and what
# follows it ("- ZARA United Kingdom"). A brand inside the name stays.
_TITLE_TAIL = re.compile(r"\s+[|·–—-]\s+(?:zara|uniqlo|burberry)\b[^|·–—-]*$", re.I)
_BRAND_ONLY = re.compile(r"(?:zara|uniqlo|burberry)\W*(?:official|uk|united kingdom)?\W*", re.I)


def from_result(result: web.Result, brand_key: str) -> Product | None:
    """A minimal record from the search result itself, for a product page the
    shop will not let us read (Zara's bot check, Uniqlo's client-side pages):
    the name from the page title and the link, nothing guessed. Price, stock
    and sizes stay unknown, and the card says so."""
    name = result.title.split(" | ")[0]
    name = " ".join(_TITLE_TAIL.sub("", name).split()).strip(" -|·–—")
    if not name or _BRAND_ONLY.fullmatch(name):
        return None
    return Product(
        brand=BRANDS[brand_key].name,
        name=name[:200],
        url=result.url.split("#", 1)[0],
        source="search result",
        notes=("product page not readable: price, stock and sizes unknown",),
    )


def _longer(a: str, b: str) -> bool:
    """One tail is the other plus ", more" ("men" and "men, nylon")."""
    short, long = sorted((a, b), key=len)
    return bool(short) and long.startswith(short + ",")


# A listing-page crumb read as the colour: "Basic slim jeans - View All-JEANS-MAN".
_CRUMB = re.compile(r"\s+[-·]\s+view all\b.*$", re.I)


# Shop and marketing words after a separator: "| Burberry® Official".
_SHOP_TAIL = re.compile(r"\s+[|·]\s+[^|·]*\b(?:zara|uniqlo|burberry)\b[^|·]*$", re.I)


# A shop's own tail naming who the garment is for: "Men, Nylon".
_WHO_TAIL = re.compile(r"(?:men|women|boys?|girls?|children|kids|baby|unisex)\b(?:,|$)", re.I)


def tidy(product: Product) -> Product:
    """The same product with a name fit for a card: no shop tail, and a shop's
    ALL-CAPS name ("PRINTED BOMBER JACKET - Multicoloured") in sentence case
    with what follows it after a dot. Display only: no word is added or
    dropped, and no field is guessed from the name (the tail may be a colour,
    a size or a price)."""
    name = " ".join(_CRUMB.sub("", _SHOP_TAIL.sub("", product.name)).split())
    head, sep, tail = name.rpartition(" - ")
    letters = [c for c in head if c.isalpha()]
    if sep and len(letters) >= 3 and all(c.isupper() for c in letters):
        name = f"{head[0]}{head[1:].lower()} · {tail}"
    elif not sep and len(name) > 3 and name.isupper():
        name = name[0] + name[1:].lower()
    elif sep and _WHO_TAIL.match(tail):
        # "… in Honey beige - Women, Cotton Gabardine": who it is for and
        # the fabric read as a second line, like a Zara colour.
        name = f"{head} · {tail}"
    if not name or name == product.name:
        return product
    return replace(product, name=name[:200])


# Sergio shops for himself. Until the profile card says who the clothes are
# for, pages a shop marks as women's or children's go after the rest (they
# are kept: a short list beats an empty card), unless the request names them.
NOT_MENS = re.compile(
    r"\b(?:wom[ae]ns?|ladies|girls?|boys?|child(?:rens?)?|kids?|toddlers?|infants?|newborns?|bab(?:y|ies)|juniors?|teens?"
    r"|mujer(?:es)?|niñ[ao]s?|beb[eé]s?)\b",
    re.I,
)


def candidates(results: list[web.Result], brand_key: str, limit: int = PER_BRAND, what: str = "") -> list[str]:
    """UK product page URLs of one shop from its search results, in rank
    order, men's and unmarked pages first (see ``NOT_MENS``)."""
    brand = BRANDS[brand_key]
    first: list[str] = []
    after: list[str] = []
    asked = bool(NOT_MENS.search(what))
    for r in results:
        url = r.url.split("#", 1)[0]
        if product_url(url) is brand and brand.uk.match(url) and url not in first and url not in after:
            other = not asked and bool(NOT_MENS.search(f"{r.title} {url.replace('-', ' ').replace('/', ' ')}"))
            (after if other else first).append(url)
    return (first + after)[:limit]


async def stream(
    what: str,
    search: Search,
    fetch: Fetch = fetch_product,
    brands: tuple[str, ...] = tuple(BRANDS),
    per_brand: int = PER_BRAND,
    deadline: float = DEADLINE_S,
    page_wait: float = PAGE_WAIT_S,
    catalog: Catalog | None = None,
    catalog_wait: float = CATALOG_WAIT_S,
    catalog_brands: tuple[str, ...] | None = None,
) -> AsyncIterator[Product]:
    """Products for ``what`` as soon as each page is read, until ``deadline``.

    ``search`` takes a query and returns web results (``web.search`` with the
    key bound); a shop whose search fails is skipped, not fatal.

    ``catalog`` (a product-data API) is asked once per shop in
    ``catalog_brands`` (default: every shop searched), next to the web
    searches: one request for several shops came back almost all Zara
    (ThinkPad, 17 Dec). While a shop's answer is out, its records with no
    price (Zara's and Uniqlo's pages give none) are held back, so the card
    fills with priced items and is not full of unpriced ones by the time the
    prices arrive; priced pages (Burberry) still show at once. When the
    catalog answers for a shop, fails or passes ``catalog_wait``, that shop's
    held records fill whatever places it has left."""
    end = time.monotonic() + deadline
    gate = asyncio.Semaphore(PAGES_AT_ONCE)
    seen: set[str] = set()

    fallback: dict[str, Product] = {}  # url -> record from its search result

    async def one_page(url: str) -> tuple[str, Product | None]:
        async with gate:
            try:
                found = await asyncio.wait_for(fetch(url), page_wait)
            except (PageError, TimeoutError):
                found = None
        # A page that gives no product data still names a real product page.
        return url, found if found is not None else fallback.get(url)

    taken: dict[str, int] = {}  # shop -> product pages started, capped at per_brand
    shop_of: dict[str, str] = {}  # page url -> shop key
    shown: dict[str, int] = {}  # shop -> products yielded, capped at per_brand
    held: list[tuple[str, Product]] = []  # unpriced records waiting for the catalog
    by_name = {BRANDS[k].name: k for k in brands}
    # One product from both sources shows once, whichever answered first.
    # Compared across sources only: the same url, or the same shop and name
    # unless both go on to name different tails ("· Black" and "· Brown" are
    # two products; "Puffer jacket" and "Puffer jacket · Black" are one).
    told: dict[bool, list[tuple[str, str, str, str]]] = {True: [], False: []}  # web? -> shown

    def mark(key: str, product: Product) -> tuple[str, str, str, str]:
        name, _, tail = tidy(product).name.partition(" · ")
        return key, name.casefold(), tail.casefold(), product.url

    def fresh(key: str, product: Product, web: bool = True) -> bool:
        mine = mark(key, product)
        if shown.get(key, 0) >= per_brand:
            return False
        for shop, name, tail, url in told[not web]:
            if shop == key and (url == mine[3] or (name == mine[1] and (not tail or not mine[2] or tail == mine[2]))):
                return False
        # Within one source only an exact repeat, or a tail that goes on
        # after a comma ("· Men" and "· Men, Nylon": one Burberry coat, read
        # once from its page and once from its search result).
        for shop, name, tail, _url in told[web]:
            if shop == key and name == mine[1] and (tail == mine[2] or _longer(tail, mine[2])):
                return False
        told[web].append(mine)
        shown[key] = shown.get(key, 0) + 1
        return True

    async def one_catalog(key: str) -> tuple[str, list[Product]]:
        try:
            return key, await asyncio.wait_for(catalog(what, (key,)), catalog_wait)
        except Exception:  # down, slow or malformed: the web results stand alone
            return key, []

    async def one_search(key: str, query: str, first: bool) -> tuple[str, list[str], bool]:
        try:
            results = await search(site_query(key, query))
        except web.SearchError:
            return key, [], False  # a refused search is not "only listing pages": no more are sent
        # A narrower kind takes half the shop's places at most, so the card
        # is not four bomber jackets because that search answered first.
        urls = candidates(results, key, per_brand if first else max(1, per_brand // 2), what)
        for r in results:
            url = r.url.split("#", 1)[0]
            if url in urls and url not in fallback:
                record = from_result(r, key)
                if record is not None:
                    fallback[url] = record
        return key, urls, first

    def searching(key: str, query: str, first: bool) -> asyncio.Task:
        return asyncio.create_task(one_search(key, query, first), name="search")

    pending: set[asyncio.Task] = {searching(k, what, True) for k in brands}
    # A bare garment word with narrower kinds ("jackets" on Zara) found no
    # product page in any query shape (ThinkPad, 17 Dec), and waiting for that
    # empty answer cost 0.6 to 0.8 s: its kinds go out at the same time.
    early = {k for k in brands if " " not in " ".join(what.split()) and narrower(k, what)}
    for k in early:
        pending |= {searching(k, q, False) for q in narrower(k, what)}
    # Shops whose catalog answer is still out.
    waiting = set() if catalog is None else {k for k in brands if catalog_brands is None or k in catalog_brands}
    pending |= {asyncio.create_task(one_catalog(k), name="catalog") for k in waiting}
    try:
        while pending:
            left = end - time.monotonic()
            if left <= 0:
                return
            done, pending = await asyncio.wait(pending, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.cancelled() or task.exception() is not None:
                    continue
                result = task.result()
                if task.get_name() == "catalog":
                    shop, products = result
                    waiting.discard(shop)
                    for product in products:
                        if by_name.get(product.brand) == shop and fresh(shop, product, web=False):
                            yield tidy(product)
                    for key, product in held:
                        if key == shop and fresh(key, product):
                            yield tidy(product)
                    held[:] = [h for h in held if h[0] != shop]
                elif task.get_name() == "search":
                    key, urls, first = result
                    if first and len(urls) < per_brand and key not in early:
                        # Listing pages mostly (Zara "coat": 2 product pages
                        # on 17 Dec): the narrower kinds, all at once, each
                        # feeding the card as it answers.
                        pending |= {searching(key, q, False) for q in narrower(key, what)}
                    for url in urls:
                        if url not in seen and taken.get(key, 0) < per_brand:
                            seen.add(url)
                            taken[key] = taken.get(key, 0) + 1
                            shop_of[url] = key
                            pending.add(asyncio.create_task(one_page(url), name="page"))
                elif result[1] is not None:
                    key, product = shop_of[result[0]], result[1]
                    if key in waiting and product.price is None:
                        held.append((key, product))
                    elif fresh(key, product):
                        yield tidy(product)
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


# A bare category ("trench coat") fills the first 10 results with listing
# pages on Zara and Burberry; product pages rank 4th to 10th even when found
# (ThinkPad, 17 Dec). 20 is Brave's maximum and costs one request all the same.
SEARCH_COUNT = 20
# Sergio shops in the UK: without this Brave returns the US storefronts.
SHOP_COUNTRY = "GB"


def brave(key: str, count: int = SEARCH_COUNT, country: str = SHOP_COUNTRY) -> Search:
    """A ``Search`` backed by the Brave Search API with ``key``."""

    async def run(query: str) -> list[web.Result]:
        return await web.search(query, key, count=count, country=country)

    return run
