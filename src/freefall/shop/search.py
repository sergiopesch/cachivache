"""Find products on Sergio's shops fast (ADR 0004 step C).

One Brave ``site:`` search per shop, all at once; product pages from the
results fetched in parallel; each product yielded the moment its page is
read, so the first card can show while the rest are still on the way. Only
the search words leave the machine, never the transcript."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace

from ..tools import web
from .brands import BRANDS, SPOKEN, narrower, product_url, site_query
from .page import PageError, PageGone, fetch_product
from .record import Product

PER_BRAND = 4  # product pages read per shop
PAGES_AT_ONCE = 8
DEADLINE_S = 4.5  # whole search, end to end
# One product page. A slower page shows its search-result record instead of
# holding the card open (ThinkPad: a rare page took 3.9 s of a 0.6 s search).
PAGE_WAIT_S = 1.5
# A shop that tells us when a product is gone (Burberry: 9 of 30 pages) has
# this many more pages read from the start, so a gone one costs no second
# round trip: reading the spare only afterwards took the card's end from 0.7
# to 1.0 s median and 1.2 to 1.85 s p95 (ThinkPad, 17 Dec, n=18).
PAGES_AHEAD = 2
# The product-data API answered a repeated search in about 1.2 s and a new
# one in 5 to 10 s (ThinkPad, 17 Dec). Nothing is held for it: the card is
# complete without it and stays open this long for its prices to swap in.
CATALOG_WAIT_S = 8.0


@dataclass(frozen=True)
class Swap:
    """The record at ``url`` on the card gives its place to ``product``
    (the same shop's priced record from the catalog)."""

    url: str
    product: Product


def apply(found: list[Product], event: Product | Swap) -> None:
    """Keep ``found`` (what the card shows, in order) up to date with one
    event from ``stream``."""
    if isinstance(event, Swap):
        for i, p in enumerate(found):
            if p.url == event.url:
                found[i] = event.product
                return
        found.append(event.product)
    else:
        found.append(event)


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


# The garment a request names (English or Spanish) and what a shop's title
# may call it. The catalog answered "leather shoes" with belts and "grey
# hoodie" with a parka and a T-shirt on Uniqlo (ThinkPad, 17 Dec): its
# products must name the garment as a word ("coat" is not in "waistcoat",
# "shirt" not in "sweatshirt" or "T-shirt"). Materials are never garments.
_JACKET, _COAT, _SHOE = (
    ("jacket",),
    ("coat", "overcoat", "parka"),
    ("shoe", "sneaker", "trainer", "loafer", "derby", "boot"),
)
_GARMENT = {
    "jacket": _JACKET,
    "chaqueta": _JACKET,
    "cazadora": _JACKET,
    "blazer": ("blazer",),
    "americana": ("blazer",),
    "coat": _COAT,
    "abrigo": _COAT,
    "trench": ("trench",),
    "gabardina": ("trench",),
    "shirt": ("shirt",),
    "camisa": ("shirt",),
    "t-shirt": ("t-shirt", "tee"),
    "tee": ("t-shirt", "tee"),
    "camiseta": ("t-shirt", "tee"),
    "jeans": ("jeans", "jean"),
    "vaqueros": ("jeans", "jean"),
    "trousers": ("trousers", "chinos", "chino", "pants"),
    "pants": ("trousers", "chinos", "chino", "pants"),
    "pantalones": ("trousers", "chinos", "chino", "pants"),
    "pantalón": ("trousers", "chinos", "chino", "pants"),
    "chinos": ("chinos", "chino"),
    "shoe": _SHOE,
    "zapato": _SHOE,
    "sneaker": ("sneaker", "trainer"),
    "trainer": ("sneaker", "trainer"),
    "zapatilla": ("sneaker", "trainer"),
    "boot": ("boot",),
    "bota": ("boot",),
    "loafer": ("loafer",),
    "hoodie": ("hoodie",),
    "sudadera": ("hoodie", "sweatshirt"),
    "sweatshirt": ("sweatshirt", "hoodie"),
    "jumper": ("jumper", "sweater"),
    "sweater": ("jumper", "sweater"),
    "jersey": ("jumper", "sweater"),
}


def _garment_of(what: str) -> tuple[str, ...] | None:
    """What titles may call the last garment word in ``what``, or None when
    it names none this list knows (then nothing is filtered)."""
    for word in reversed(what.casefold().split()):
        for form in (word, word.removesuffix("s"), word.removesuffix("es")):
            if form in _GARMENT:
                return _GARMENT[form]
    return None


def names_garment(what: str, name: str) -> bool:
    """``name`` says, as a word of its own, that it is the garment ``what``
    asks for. A request whose garment is not recognised passes everything."""
    words = _garment_of(what)
    if words is None:
        return True
    alts = "|".join(re.escape(w) for w in words)
    return re.search(rf"(?<![\w-])(?:{alts})(?:e?s)?(?![\w-])", name.casefold()) is not None


def _longer(a: str, b: str) -> bool:
    """One tail is the other plus ", more" ("men" and "men, nylon")."""
    short, long = sorted((a, b), key=len)
    return bool(short) and long.startswith(short + ",")


_HIDDEN = re.compile("[\u200b-\u200d\u2060\ufeff]")  # zero-width characters in a shop's title

# A listing-page crumb read as the colour: "Basic slim jeans - View All-JEANS-MAN".
_CRUMB = re.compile(r"\s+[-·]\s+view all\b.*$|\s+-\s+the item\b(?:(?!\s[-·]\s).)*", re.I)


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
    name = " ".join(_CRUMB.sub("", _SHOP_TAIL.sub("", _HIDDEN.sub("", product.name))).split())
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
    r"\b(?:wom[ae]ns?|zw|ladies|girls?|boys?|child(?:rens?)?|kids?|toddlers?|infants?|newborns?|bab(?:y|ies)|juniors?|teens?"
    r"|mujer(?:es)?|niñ[ao]s?|beb[eé]s?)\b",
    re.I,
)


# A request that already says who the clothes are for gets no audience word
# added to its search ("men's trench coats" stays as said).
_FOR_WHOM = re.compile(NOT_MENS.pattern + r"|\b(?:m[ae]n(?:['’]?s)?|hombres?|caballeros?|unisex)\b", re.I)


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
) -> AsyncIterator[Product | Swap]:
    """Products for ``what`` as soon as each page is read, until ``deadline``.

    ``search`` takes a query and returns web results (``web.search`` with the
    key bound); a shop whose search fails is skipped, not fatal.

    ``catalog`` (a product-data API) is asked once per shop in
    ``catalog_brands`` (default: every shop searched), next to the web
    searches: one request for several shops came back almost all Zara
    (ThinkPad, 17 Dec). Nothing waits for it: its answer took 0.8 to 6 s in
    one hour, and holding the card for it left most cards unpriced and 1 s
    slower. Web records show as they arrive; when a shop's catalog answer
    comes (within ``catalog_wait``, which may outlast ``deadline``), its priced products take the places
    left, then the places of that shop's unpriced records, as ``Swap``
    events. Use ``apply`` to keep a list of what is on the card."""
    end = time.monotonic() + deadline  # for searches and pages; a catalog task ends by its own wait
    gate = asyncio.Semaphore(PAGES_AT_ONCE)
    seen: set[str] = set()

    fallback: dict[str, Product] = {}  # url -> record from its search result

    async def one_page(url: str) -> tuple[str, Product | None]:
        async with gate:
            try:
                found = await asyncio.wait_for(fetch(url), page_wait)
            except PageGone:
                # A shop whose pages we can read says the product is gone:
                # the search result is stale, not a product to show.
                return url, None if BRANDS[shop_of[url]].readable else fallback.get(url)
            except (PageError, TimeoutError):
                found = None
        # A page that gives no product data still names a real product page.
        return url, found if found is not None else fallback.get(url)

    taken: dict[str, int] = {}  # shop -> pages started for its places (first pages and pages ahead)
    reads: dict[str, int] = {}  # shop -> every page started, spares too: 2 * per_brand at most
    flying: dict[str, int] = {}  # shop -> product pages being read now, pages read ahead not counted
    # Pages read ahead (``PAGES_AHEAD``) rank below the shop's first pages:
    # their products wait here and take only a place a first page gave back,
    # so two fast women's pages never push out two men's coats still loading.
    # Kept per shop in search rank, as [url, product or None, answered?]: an
    # earlier rank goes first even when a later one answered sooner.
    ahead_of: dict[str, list[list]] = {}
    reserve: set[str] = set()  # their urls, while unanswered
    # Further product pages of one search, for a place one of ITS pages gave
    # back: a narrower kind's spare never takes another kind's place, so the
    # card keeps its variety.
    spare: dict[tuple[str, str], list[str]] = {}
    asked_by: dict[str, tuple[str, str]] = {}  # page url -> (shop, query) that found it

    def next_page(failed: str) -> asyncio.Task | None:
        """The next unread product page of the search that found ``failed``,
        a page that gave nothing to show (gone, or not the garment asked
        for). A shop reads ``2 * per_brand`` pages at the very most."""
        key = shop_of[failed]
        mine = spare.get(asked_by.get(failed, (key, "")), [])
        coming = flying.get(key, 0) + len(ahead_of.get(key, ()))
        while mine and reads.get(key, 0) < 2 * per_brand and len(card[key]) + coming < per_brand:
            url = mine.pop(0)
            if url not in seen:
                seen.add(url)
                shop_of[url] = key
                asked_by[url] = asked_by[failed]
                reads[key] = reads.get(key, 0) + 1
                flying[key] = flying.get(key, 0) + 1
                return asyncio.create_task(one_page(url), name=f"page {key}")
        return None

    shop_of: dict[str, str] = {}  # page url -> shop key
    by_name = {BRANDS[k].name: k for k in brands}
    # What is on the card, per shop: [name, tail, url, from the web?, priced?, not men's?].
    card: dict[str, list[list]] = {k: [] for k in brands}

    def mark(product: Product, web: bool) -> list:
        name, _, tail = tidy(product).name.partition(" · ")
        other = bool(NOT_MENS.search(product.name) or NOT_MENS.search(product.url)) and not NOT_MENS.search(what)
        return [name.casefold(), tail.casefold(), product.url, web, product.price is not None, other]

    def twin(mine: list, other: list) -> bool:
        """The same product. Across sources: the same url, or the same name
        unless both go on to name different tails ("· Black" and "· Brown"
        are two products; "Puffer jacket" and "Puffer jacket · Black" are
        one). Within one source: the same name and tail, or a tail that goes
        on after a comma ("· Men" and "· Men, Nylon": one Burberry coat read
        from its page and from its search result)."""
        if mine[2] == other[2]:
            return True
        if mine[0] != other[0]:
            return False
        if mine[3] != other[3]:
            return not mine[1] or not other[1] or mine[1] == other[1]
        return mine[1] == other[1] or _longer(mine[1], other[1])

    def fresh(key: str, product: Product) -> bool:
        """A web record takes a place if its shop has one and it is new."""
        mine = mark(product, True)
        if len(card[key]) >= per_brand or any(twin(mine, other) for other in card[key]):
            return False
        card[key].append(mine)
        return True

    def priced(key: str, product: Product) -> Product | Swap | None:
        """A catalog product: added, swapped in for an unpriced web record
        (its own twin first, else the last one shown), or dropped."""
        if product.price is None:
            return None  # the catalog is there for prices: an unpriced offer takes nobody's place
        mine = mark(product, False)
        twins = [o for o in card[key] if twin(mine, o)]
        if any(o[4] or not o[3] for o in twins):
            return None  # already there with a price, or twice in the catalog's own answer
        out = twins[0] if twins else None
        if out is None and len(card[key]) < per_brand:
            card[key].append(mine)
            return tidy(product)
        if out is None:
            # A record kept only for want of better (a women's page) goes first.
            unpriced = [o for o in reversed(card[key]) if o[3] and not o[4]]
            out = next((o for o in unpriced if o[5]), unpriced[0] if unpriced else None)
        if out is None:
            return None
        card[key][card[key].index(out)] = mine
        return Swap(out[2], tidy(product))

    async def one_catalog(key: str) -> tuple[str, list[Product]]:
        try:
            return key, await asyncio.wait_for(catalog(what, (key,)), catalog_wait)
        except Exception:  # down, slow or malformed: the web results stand alone
            return key, []

    async def one_search(key: str, query: str, first: bool) -> tuple[str, list[str], bool, str]:
        try:
            results = await search(site_query(key, query, mens=not _FOR_WHOM.search(what)))
        except web.SearchError:
            return key, [], False, query  # a refused search is not "only listing pages": no more are sent
        # A narrower kind takes half the shop's places at most, so the card
        # is not four bomber jackets because that search answered first.
        limit = per_brand if first else max(1, per_brand // 2)
        if first and BRANDS[key].readable:
            limit += PAGES_AHEAD
        urls = candidates(results, key, limit + per_brand, what)
        spare[(key, query)] = urls[limit:]
        for r in results:
            url = r.url.split("#", 1)[0]
            if url in urls and url not in fallback:
                record = from_result(r, key)
                if record is not None:
                    fallback[url] = record
        return key, urls[:limit], first, query

    def searching(key: str, query: str, first: bool) -> asyncio.Task:
        return asyncio.create_task(one_search(key, query, first), name="search")

    pending: set[asyncio.Task] = {searching(k, what, True) for k in brands}
    # A bare garment word with narrower kinds ("jackets" on Zara) found no
    # product page in any query shape (ThinkPad, 17 Dec), and waiting for that
    # empty answer cost 0.6 to 0.8 s: its kinds go out at the same time.
    early = {k for k in brands if " " not in " ".join(what.split()) and narrower(k, what)}
    for k in early:
        pending |= {searching(k, q, False) for q in narrower(k, what)}
    if catalog is not None:
        asked = [k for k in brands if catalog_brands is None or k in catalog_brands]
        pending |= {asyncio.create_task(one_catalog(k), name="catalog") for k in asked}
    try:
        while pending:
            left = end - time.monotonic()
            late = {t for t in pending if t.get_name() != "catalog"} if left <= 0 else set()
            if late:
                # Past the deadline only a catalog still out is waited for.
                for task in late:
                    task.cancel()
                await asyncio.gather(*late, return_exceptions=True)
                pending -= late
                if not pending:
                    return
            done, pending = await asyncio.wait(
                pending, timeout=left if left > 0 else None, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if task.cancelled() or task.exception() is not None:
                    continue
                result = task.result()
                if task.get_name() == "catalog":
                    shop, products = result
                    products = [p for p in products if names_garment(what, p.name)]
                    for product in products:
                        event = priced(shop, product) if by_name.get(product.brand) == shop else None
                        if event is not None:
                            yield event
                elif task.get_name() == "search":
                    key, urls, first, query = result
                    if first and len(urls) < per_brand and key not in early:
                        # Listing pages mostly (Zara "coat": 2 product pages
                        # on 17 Dec): the narrower kinds, all at once, each
                        # feeding the card as it answers.
                        pending |= {searching(key, q, False) for q in narrower(key, what)}
                    for url in urls:
                        ahead = PAGES_AHEAD if BRANDS[key].readable else 0
                        if (
                            url not in seen
                            and taken.get(key, 0) < per_brand + ahead
                            and reads.get(key, 0) < 2 * per_brand
                        ):
                            seen.add(url)
                            shop_of[url] = key
                            asked_by[url] = (key, query)  # the search that started it, for its spares
                            reads[key] = reads.get(key, 0) + 1
                            if taken.get(key, 0) >= per_brand:
                                reserve.add(url)
                                ahead_of.setdefault(key, []).append([url, None, False])
                            else:
                                flying[key] = flying.get(key, 0) + 1
                            taken[key] = taken.get(key, 0) + 1
                            pending.add(asyncio.create_task(one_page(url), name=f"page {key}"))
                else:
                    url, product = result
                    key = shop_of[url]
                    # A web item must name the garment too: "Nylon Hooded
                    # Jacket" sat on a hoodie card. Over 87 web items on the
                    # ThinkPad (17 Dec) this dropped 2, both wrong.
                    good = product is not None and names_garment(what, product.name)
                    if url in reserve:
                        reserve.discard(url)
                        for entry in ahead_of.get(key, ()):
                            if entry[0] == url:
                                entry[1:] = [product if good else None, True]
                    else:
                        flying[key] = max(0, flying.get(key, 0) - 1)
                        if good and fresh(key, product):
                            yield tidy(product)
                    # A place no first page can still take goes to a product read ahead.
                    line = ahead_of.get(key, [])
                    while line and line[0][2] and len(card[key]) + flying.get(key, 0) < per_brand:
                        ahead_product = line.pop(0)[1]  # None: that page had nothing to show
                        if ahead_product is not None and fresh(key, ahead_product):
                            yield tidy(ahead_product)
                    if len(card[key]) >= per_brand:
                        # The shop's places are taken: pages read ahead are
                        # not waited for.
                        rest = {t for t in pending if t.get_name() == f"page {key}"}
                        for t in rest:
                            t.cancel()
                        await asyncio.gather(*rest, return_exceptions=True)
                        pending -= rest
                        flying[key] = 0
                        reserve -= {u for u in reserve if shop_of[u] == key}
                        ahead_of.pop(key, None)
                    elif not good and (more := next_page(url)) is not None:
                        pending.add(more)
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
