"""Step C: parallel shop search with fake Brave results and fake pages (offline)."""

import asyncio
import time
from decimal import Decimal

import pytest

from freefall.server.cards import products_card
from freefall.shop import search as search_mod
from freefall.shop.page import PageError, PageGone
from freefall.shop.record import Product
from freefall.shop.search import candidates, stream
from freefall.tools.web import Result, SearchError

PAGES = {
    "zara": [f"https://www.zara.com/uk/en/jacket-{i}-p0123456{i}.html" for i in range(6)],
    "uniqlo": [f"https://www.uniqlo.com/uk/en/products/E46{i}" for i in range(6)],
    "burberry": [f"https://uk.burberry.com/coat-{i}-p8012345{i}" for i in range(6)],
}


def results(brand):
    junk = [
        Result("Jackets", "https://www.zara.com/uk/en/man-jackets-l640.html", ""),
        Result("Other", "https://evil.example/x-p01234567.html", ""),
    ]
    return junk + [Result(f"Jacket {u}", u, "") for u in PAGES[brand]]


def fake_search(delays=None, fail=()):
    queries = []

    async def run(q):
        queries.append(q)
        site = q.rsplit("site:", 1)[1]
        brand = next(k for k in ("zara", "uniqlo", "burberry") if k in site)
        await asyncio.sleep((delays or {}).get(brand, 0))
        if brand in fail:
            raise SearchError("down")
        return results(brand)

    return run, queries


def fake_fetch(delay=0.01, slow=(), broken=(), gone=(), garment="Jacket"):
    live = {"now": 0, "max": 0}

    async def run(url):
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        try:
            await asyncio.sleep(1.0 if url in slow else delay)
            if url in broken:
                raise PageError("HTTP 403")
            if url in gone:
                raise PageGone("HTTP 404")
            return Product(
                brand="X", name=f"{garment} {url}", url=url, price=Decimal("10"), currency="GBP", in_stock=True
            )
        finally:
            live["now"] -= 1

    return run, live


async def collect(what="black jacket", **kw):
    out = []
    async for p in stream(what, **kw):
        search_mod.apply(out, p)
    return out


def test_candidates_keep_only_that_shops_product_pages_in_order():
    assert candidates(results("zara"), "zara", 3) == PAGES["zara"][:3]
    assert candidates(results("zara"), "uniqlo") == []


def test_all_three_shops_are_searched_at_once_and_pages_read_in_parallel():
    s, queries = fake_search(delays={"zara": 0.2, "uniqlo": 0.2, "burberry": 0.2})
    f, live = fake_fetch(delay=0.1)
    t0 = time.perf_counter()
    got = asyncio.run(collect(search=s, fetch=f))
    took = time.perf_counter() - t0
    assert sorted(q.split(" site:")[1] for q in queries) == ["uk.burberry.com", "uniqlo.com/uk/en", "zara.com/uk/en"]
    assert len(got) == 12  # 4 per shop
    assert 2 <= live["max"] <= search_mod.PAGES_AT_ONCE
    assert took < 0.6  # 0.2 search + two waves of 0.1 pages, not 3 x 0.2 + 12 x 0.1


def test_the_first_product_arrives_before_slow_pages_finish():
    s, _ = fake_search()
    slow = set(PAGES["zara"][1:4])
    f, _ = fake_fetch(slow=slow)

    async def first():
        t0 = time.perf_counter()
        async for p in stream("jacket", search=s, fetch=f):
            return p, time.perf_counter() - t0

    p, took = asyncio.run(first())
    assert p.url not in slow and took < 0.3


def test_the_deadline_returns_what_is_ready_and_cancels_the_rest():
    s, _ = fake_search()
    slow = set(PAGES["burberry"])
    f, live = fake_fetch(slow=slow)
    t0 = time.perf_counter()
    got = asyncio.run(collect(search=s, fetch=f, deadline=0.3))
    assert time.perf_counter() - t0 < 0.5
    assert got and not any(p.url in slow for p in got)
    assert live["now"] == 0  # nothing left running


def test_a_failed_shop_search_is_skipped_and_an_unreadable_page_keeps_its_search_result():
    s, _ = fake_search(fail=("uniqlo",))
    f, _ = fake_fetch(broken={PAGES["zara"][0]})
    got = asyncio.run(collect(search=s, fetch=f))
    assert not any("uniqlo" in p.url for p in got) and len(got) == 8
    (unread,) = [p for p in got if p.url == PAGES["zara"][0]]
    assert unread.source == "search result" and unread.price is None and unread.in_stock is None
    assert unread.brand == "Zara"


def test_a_page_with_no_product_data_shows_the_search_result_name_only():
    from freefall.shop.search import from_result

    zara = Result("Cropped Wool Blend Jacket - Black | ZARA United Kingdom", PAGES["zara"][1] + "#top", "£59.90")
    uniqlo = Result("Utility Jacket | UNIQLO UK", PAGES["uniqlo"][0], "")
    burberry = Result(
        "Short Cotton Gabardine Trench Coat in Honey - Women | Burberry® Official", PAGES["burberry"][0], ""
    )
    assert from_result(zara, "zara").name == "Cropped Wool Blend Jacket - Black"
    assert from_result(zara, "zara").url == PAGES["zara"][1]
    assert from_result(zara, "zara").price is None  # never guessed from the snippet
    assert from_result(uniqlo, "uniqlo").name == "Utility Jacket"
    assert from_result(burberry, "burberry").name == "Short Cotton Gabardine Trench Coat in Honey - Women"
    assert from_result(Result("ZARA", PAGES["zara"][2], ""), "zara") is None
    assert from_result(Result("Burberry® Official", PAGES["burberry"][2], ""), "burberry") is None
    # A brand inside the product name is part of the name (Codex review on #305).
    for title, name in [
        ("UNIQLO U Crew Neck T-Shirt | UNIQLO UK", "UNIQLO U Crew Neck T-Shirt"),
        ("Burberry Check Cotton Shirt | Burberry® Official", "Burberry Check Cotton Shirt"),
        ("NAZARA Jacket | ZARA UK", "NAZARA Jacket"),
        ("Basic T-Shirt - ZARA United Kingdom", "Basic T-Shirt"),
        ("Zara-style Linen Blazer - Uniqlo", "Zara-style Linen Blazer"),
    ]:
        assert from_result(Result(title, PAGES["uniqlo"][3], ""), "uniqlo").name == name

    async def nothing(url):
        return None

    async def search(q):
        return [zara] if "zara" in q else []

    got = asyncio.run(collect(search=search, fetch=nothing, brands=("zara",)))
    assert [(p.name, p.source) for p in got] == [("Cropped Wool Blend Jacket - Black", "search result")]


def test_stopping_early_cancels_outstanding_pages():
    s, _ = fake_search()
    f, live = fake_fetch(delay=0.2)

    async def take_one():
        gen = stream("jacket", search=s, fetch=f)
        async for _ in gen:
            break
        await gen.aclose()
        await asyncio.sleep(0)
        return live["now"]

    assert asyncio.run(take_one()) == 0


def test_products_card():
    ps = [
        Product(
            brand="Zara",
            name="Overshirt",
            url=PAGES["zara"][0],
            price=Decimal("49.9"),
            currency="GBP",
            in_stock=True,
            sizes_in_stock=("M", "L"),
            images=("https://static.zara.net/a.jpg",),
        ),
        Product(brand="Uniqlo", name="Tee", url=PAGES["uniqlo"][0], price=Decimal("1234"), currency="JPY"),
    ]
    card = products_card("black jacket", ps, cid="c_p")
    assert card["kind"] == "products" and card["state"] == "ready" and card["private"] is False
    a, b = card["data"]["items"]
    assert a["price"] == "£49.90" and a["sizes"] == ["M", "L"] and a["image"].startswith("https://")
    assert b["price"] == "1,234.00 JPY" and b["image"] is None
    assert card["data"]["text"] == "2 from Zara, Uniqlo"
    assert products_card("x", [], state="pending")["data"]["text"] == "Looking…"


def test_shop_searches_ask_brave_for_twenty_uk_results(monkeypatch):
    # Bare categories ("trench coat") fill the first 10 with listing pages,
    # and without a country Brave returns the US storefronts.
    seen = {}

    async def fake(query, key, **kw):
        seen.update(kw, query=query)
        return []

    monkeypatch.setattr(search_mod.web, "search", fake)
    asyncio.run(search_mod.brave("k")("trench coat site:zara.com"))
    assert seen == {"query": "trench coat site:zara.com", "count": 20, "country": "GB"}


def test_web_search_sends_country_only_when_given(monkeypatch):
    from freefall.tools import web

    sent = []

    class Resp:
        status_code = 200

        def json(self):
            return {"web": {"results": []}}

    class Client:
        async def get(self, url, params, **kw):
            sent.append(params)
            return Resp()

    monkeypatch.setattr(web, "client", lambda _url: Client())
    asyncio.run(web.search("q", "k", country="GB"))
    asyncio.run(web.search("q", "k"))
    assert sent[0]["country"] == "GB" and "country" not in sent[1]


def test_only_uk_storefront_pages_are_candidates():
    other = [
        Result("x", "https://www.uniqlo.com/us/en/products/E465", ""),
        Result("x", "https://www.uniqlo.com/sg/en/products/E466", ""),
        Result("x", "https://us.burberry.com/coat-p80123456", ""),
        Result("x", "https://int.burberry.com/coat-p80123457", ""),
        Result("x", "https://www.zara.com/us/en/coat-p01234567.html", ""),
    ]
    assert candidates(other + results("uniqlo"), "uniqlo") == PAGES["uniqlo"][:4]
    assert candidates(other + results("burberry"), "burberry") == PAGES["burberry"][:4]
    assert candidates(other + results("zara"), "zara") == PAGES["zara"][:4]
    assert candidates(other, "uniqlo") == candidates(other, "burberry") == candidates(other, "zara") == []


def test_a_slow_page_shows_its_search_result_instead_of_holding_the_card():
    s, _ = fake_search()
    slow = set(PAGES["zara"][:2])
    f, live = fake_fetch(slow=slow)  # 1.0 s pages
    t0 = time.perf_counter()
    got = asyncio.run(collect(search=s, fetch=f, page_wait=0.2))
    assert time.perf_counter() - t0 < 0.6
    assert len(got) == 12 and live["now"] == 0
    late = [p for p in got if p.url in slow]
    assert len(late) == 2 and all(p.source == "search result" and p.price is None for p in late)


def test_listing_pages_only_then_the_narrower_kinds_are_searched_at_once():
    """Brave indexes Zara's listing pages for "jackets" (ThinkPad, 17 Dec):
    the plain search finds no product page, so the kinds are tried."""
    queries, live = [], {"now": 0, "max": 0}
    listing = Result("Jackets", "https://www.zara.com/uk/en/man-jackets-l640.html", "")

    async def run(q):
        queries.append(q)
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        await asyncio.sleep(0.01)
        live["now"] -= 1
        if "bomber" in q or "leather" in q:
            n = 1 if "bomber" in q else 2
            return [listing, Result(f"Jacket {n} | ZARA", f"https://www.zara.com/uk/en/jacket-p0000000{n}.html", "")]
        return [listing]

    f, _ = fake_fetch()
    got = asyncio.run(collect(what="black jackets", search=run, fetch=f, brands=("zara",)))
    assert queries[0] == "black jacket site:zara.com/uk/en"
    assert live["max"] == 3  # the plain search first, then the kinds at once
    assert sorted(queries[1:]) == [
        "black bomber jacket site:zara.com/uk/en",
        "black leather jacket site:zara.com/uk/en",
        "black puffer jacket site:zara.com/uk/en",
    ]
    assert sorted(p.url[-14:] for p in got) == ["p00000001.html", "p00000002.html"]


def test_a_search_that_finds_products_asks_nothing_more():
    s, queries = fake_search()
    f, _ = fake_fetch()
    asyncio.run(collect(what="black jackets", search=s, fetch=f, brands=("zara",)))
    assert queries == ["black jacket site:zara.com/uk/en"]


def test_singular_is_conservative():
    from freefall.shop.brands import narrower, singular

    pairs = {
        "black jackets": "black jacket",
        "white t-shirts": "white t-shirt",
        "shoes": "shoe",
        "dresses": "dress",
        "scarves": "scarf",
        "black gloves": "black glove",
        "ties": "tie",
        "hoodies": "hoodie",
        "New Balance trainers": "New Balance trainer",
    }
    assert {w: singular(w) for w in pairs} == pairs
    for same in ("jeans", "slim chinos", "dress", "zapatillas blancas", "vaqueros negros", "bus", "blouses", "pyjamas"):
        assert singular(same) == same
    assert narrower("uniqlo", "jackets") == ()


def test_a_slow_narrower_search_does_not_hold_back_the_others():
    listing = Result("Jackets", "https://www.zara.com/uk/en/man-jackets-l640.html", "")

    async def run(q):
        if "puffer" in q:
            await asyncio.sleep(2)
        if "bomber" in q:
            return [Result("Bomber | ZARA", "https://www.zara.com/uk/en/bomber-p00000001.html", "")]
        return [listing]

    f, _ = fake_fetch(delay=0)
    t0 = time.perf_counter()
    got = asyncio.run(collect(what="jackets", search=run, fetch=f, brands=("zara",), deadline=0.25))
    assert [p.url[-14:] for p in got] == ["p00000001.html"]
    assert time.perf_counter() - t0 < 0.5


def test_narrower_searches_share_the_shops_cap():
    async def run(q):
        kind = q.split()[0]
        if kind == "jacket":
            return []
        return [
            Result(f"{kind} {i} | ZARA", f"https://www.zara.com/uk/en/{kind}-p0000000{i}.html", "") for i in range(4)
        ]

    f, _ = fake_fetch()
    got = asyncio.run(collect(what="jackets", search=run, fetch=f, brands=("zara",), per_brand=4))
    assert len(got) == 4


def test_a_bare_garment_word_sends_its_kinds_with_the_first_search():
    live = {"now": 0, "max": 0}

    async def run(q):
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        await asyncio.sleep(0.01)
        live["now"] -= 1
        kind = q.split()[0]
        if kind == "jacket":
            return []
        return [
            Result(f"{kind} {i} | ZARA", f"https://www.zara.com/uk/en/{kind}-p0000000{i}.html", "") for i in range(4)
        ]

    f, _ = fake_fetch()
    got = asyncio.run(collect(what="jackets", search=run, fetch=f, brands=("zara",)))
    assert live["max"] == 4
    kinds = sorted(p.url.rsplit("/", 1)[1].split("-")[0] for p in got)
    assert len(kinds) == 4 and len(set(kinds)) >= 2  # never four of one kind


def test_a_refused_search_sends_no_narrower_searches():
    calls = []

    async def run(q):
        calls.append(q)
        raise SearchError("HTTP 429")

    f, _ = fake_fetch()
    assert asyncio.run(collect(what="black jackets", search=run, fetch=f, brands=("zara",))) == []
    assert calls == ["black jacket site:zara.com/uk/en"]


def test_names_are_tidied_for_the_card_without_inventing_words():
    def named(name, colour=None):
        p = search_mod.tidy(
            Product(brand="Zara", name=name, url="https://www.zara.com/uk/en/x-p01234567.html", colour=colour)
        )
        return p.name, p.colour

    assert named("PRINTED BOMBER JACKET - Multicoloured") == ("Printed bomber jacket · Multicoloured", None)
    assert named("80% DOWN - 20% FEATHER WATER-REPELLENT JACKET - Black") == (
        "80% down - 20% feather water-repellent jacket · Black",
        None,
    )
    assert named("CHECK BOMBER JACKET - Black / Ecru", "Ecru") == ("Check bomber jacket · Black / Ecru", "Ecru")
    # The tail may be a size or a price: shown, never stored as a colour.
    assert named("DENIM JACKET - Size 10") == ("Denim jacket · Size 10", None)
    assert named("WOMEN'S JACKET - £49.99") == ("Women's jacket · £49.99", None)
    assert named("Hooded Puffer Jacket in Navy blue - Men, Nylon | Burberry® Official") == (
        "Hooded Puffer Jacket in Navy blue · Men, Nylon",
        None,
    )
    assert named("Long Kensington Heritage Trench Coat in Honey beige - Women, Cotton Gabardine")[0] == (
        "Long Kensington Heritage Trench Coat in Honey beige · Women, Cotton Gabardine"
    )
    assert named("Check Scarf - Men")[0] == "Check Scarf · Men"
    assert named("Jacket - Mens Fit Guide")[0] == "Jacket - Mens Fit Guide"
    assert named("SOFT BOMBER JACKET") == ("Soft bomber jacket", None)
    # Already fine: the same record comes back.
    same = Product(brand="Uniqlo", name="Ultra Light Down Jacket", url="https://www.uniqlo.com/uk/en/products/E1")
    assert search_mod.tidy(same) is same
    assert named("New Balance 550 - White") == ("New Balance 550 - White", None)


def test_mens_and_unmarked_pages_come_before_womens_unless_asked():
    base = "https://uk.burberry.com/"
    found = [
        Result(
            "Long Trench Coat in Sepia brown - Women, Cotton | Burberry® Official",
            base + "long-trench-coat-p81112221",
            "",
        ),
        Result(
            "Kensington Trench Coat - Men, Cotton | Burberry® Official", base + "kensington-trench-coat-p81112222", ""
        ),
        Result("Castleford Trench Coat | Burberry® Official", base + "castleford-trench-coat-p81112223", ""),
        Result("Trench Coat | Burberry® Official", base + "womens-short-trench-coat-p81112224", ""),
    ]
    order = [u[-1] for u in candidates(found, "burberry", 4, "trench coats")]
    assert order == ["2", "3", "1", "4"]
    assert [u[-1] for u in candidates(found, "burberry", 2, "trench coats")] == ["2", "3"]
    assert [u[-1] for u in candidates(found, "burberry", 4, "women's trench coats")] == ["1", "2", "3", "4"]
    kids = [
        Result("Children\u2019s Check Coat | Burberry® Official", base + "check-coat-p81112225", ""),
        Result("Men\u2019s Wool Coat | Burberry® Official", base + "wool-coat-p81112226", ""),
        Result("Toddler Puffer Coat | Burberry® Official", base + "puffer-coat-p81112227", ""),
    ]
    assert [u[-1] for u in candidates(kids, "burberry", 1, "coats")] == ["6"]
    assert [u[-1] for u in candidates(kids, "burberry", 3, "coats")] == ["6", "5", "7"]
    assert [u[-1] for u in candidates(kids, "burberry", 1, "children's coats")] == ["5"]


def test_a_search_with_too_few_products_also_tries_the_narrower_kinds():
    queries = []

    async def run(q):
        queries.append(q)
        kind = q.split()[1]  # coat, wool, trench, puffer
        n = 2 if q.startswith("black coat ") else 4
        return [
            Result(f"{kind} {i} | ZARA", f"https://www.zara.com/uk/en/{kind}-p0000000{i}.html", "") for i in range(n)
        ]

    f, _ = fake_fetch(garment="Coat")
    got = asyncio.run(collect(what="black coats", search=run, fetch=f, brands=("zara",)))
    assert len(queries) == 4 and len(got) == 4


def _priced(brand, name):
    return Product(
        brand=brand,
        name=name,
        url="https://buy.trychannel3.com/" + name.replace(" ", "-"),
        price=Decimal("49.99"),
        currency="GBP",
        source="channel3",
    )


def _unreadable():
    async def fetch(url):
        raise PageError("HTTP 403")

    return fetch


async def events(what="black jacket", **kw):
    t0, out = time.monotonic(), []
    async for e in stream(what, **kw):
        out.append((time.monotonic() - t0, e))
    return out


def test_nothing_waits_for_the_catalog_and_its_prices_take_unpriced_places():
    run, _ = fake_search()

    async def catalog(what, brands):
        assert (what, brands) == ("black jacket", ("zara",))
        await asyncio.sleep(0.3)
        return [_priced("Zara", "PUFFER JACKET"), _priced("Zara", "Wool jacket"), _priced("Burberry", "Not asked for")]

    got = asyncio.run(events(search=run, fetch=_unreadable(), brands=("zara",), catalog=catalog))
    first = [e for t, e in got if t < 0.25]
    # Four search-result records at once, then two of them give way to priced ones.
    assert len(first) == 4 and all(isinstance(e, Product) and e.price is None for e in first)
    swaps = [e for _, e in got[4:]]
    assert [type(e) for e in swaps] == [search_mod.Swap, search_mod.Swap]
    found = []
    for _, e in got:
        search_mod.apply(found, e)
    assert len(found) == 4 and sorted(p.source for p in found) == [
        "channel3",
        "channel3",
        "search result",
        "search result",
    ]
    assert {p.name for p in found if p.price} == {"Puffer jacket", "Wool jacket"}


def test_a_fast_catalog_fills_the_shop_and_web_records_only_take_what_is_left():
    async def run(query):
        await asyncio.sleep(0.1)
        return results("zara")

    async def catalog(what, brands):
        return [_priced("Zara", f"Jacket {i}") for i in range(3)]

    out = asyncio.run(collect(search=run, fetch=_unreadable(), brands=("zara",), catalog=catalog))
    assert [p.source for p in out] == ["channel3"] * 3 + ["search result"]


@pytest.mark.parametrize("how", ["error", "slow"])
def test_a_failed_or_slow_catalog_changes_nothing(how):
    run, _ = fake_search()

    async def catalog(what, brands):
        if how == "error":
            raise RuntimeError("down")
        await asyncio.sleep(5)

    t0 = time.monotonic()
    out = asyncio.run(collect(search=run, fetch=_unreadable(), brands=("zara",), catalog=catalog, catalog_wait=0.2))
    assert len(out) == 4 and all(p.source == "search result" for p in out)
    assert time.monotonic() - t0 < 1.0


@pytest.mark.parametrize("catalog_delay", [0.0, 0.2])
def test_an_unpriced_twin_gives_its_place_to_the_priced_record(catalog_delay):
    async def run(query):
        await asyncio.sleep(0.05)
        return [Result("PUFFER JACKET - Black", "https://www.zara.com/uk/en/puffer-jacket-p01234567.html", "")]

    async def catalog(what, brands):
        await asyncio.sleep(catalog_delay)
        return [_priced("Zara", "PUFFER JACKET")]

    out = asyncio.run(collect(search=run, fetch=_unreadable(), brands=("zara",), catalog=catalog))
    assert [(p.name, p.source) for p in out] == [("Puffer jacket", "channel3")]


@pytest.mark.parametrize("catalog_delay", [0.0, 0.2])
def test_a_priced_page_and_its_catalog_twin_show_once_in_either_order(catalog_delay):
    url = "https://www.zara.com/uk/en/puffer-jacket-p01234567.html"
    brown = "https://www.zara.com/uk/en/puffer-jacket-p07654321.html"

    async def run(query):
        return [Result("PUFFER JACKET - Black", url, ""), Result("PUFFER JACKET - Brown", brown, "")]

    async def fetch(page):
        await asyncio.sleep(0.03)
        colour = "Black" if page == url else "Brown"
        return Product(brand="Zara", name=f"PUFFER JACKET - {colour}", url=page, price=Decimal("49.99"), currency="GBP")

    async def catalog(what, brands):
        await asyncio.sleep(catalog_delay)
        return [_priced("Zara", "PUFFER JACKET"), _priced("Zara", "Wool jacket")]

    out = asyncio.run(collect(search=run, fetch=fetch, brands=("zara",), catalog=catalog))
    names = sorted(p.name for p in out)
    if catalog_delay:
        # The pages won: both colours stay, the catalog's twin is not added.
        assert names == ["Puffer jacket · Black", "Puffer jacket · Brown", "Wool jacket"]
    else:
        assert names == ["Puffer jacket", "Wool jacket"]


@pytest.mark.parametrize("catalog_delay", [0.0, 0.2])
def test_different_colours_from_the_two_sources_are_two_products(catalog_delay):
    url = "https://www.zara.com/uk/en/puffer-jacket-p01234567.html"

    async def run(query):
        return [Result("PUFFER JACKET - Black", url, "")]

    async def fetch(page):
        await asyncio.sleep(0.03)
        return Product(brand="Zara", name="PUFFER JACKET - Black", url=page, price=Decimal("49.99"), currency="GBP")

    async def catalog(what, brands):
        await asyncio.sleep(catalog_delay)
        return [_priced("Zara", "PUFFER JACKET - Brown"), _priced("Zara", "PUFFER JACKET - Black")]

    out = asyncio.run(collect(search=run, fetch=fetch, brands=("zara",), catalog=catalog))
    assert sorted(p.name for p in out) == ["Puffer jacket · Black", "Puffer jacket · Brown"]


def test_the_catalogs_own_repeat_shows_once():
    async def run(query):
        return []

    async def catalog(what, brands):
        return [_priced("Zara", "Leather jacket"), _priced("Zara", "Leather jacket")]

    out = asyncio.run(collect(search=run, fetch=_unreadable(), brands=("zara",), catalog=catalog))
    assert len(out) == 1


def test_each_shop_is_asked_on_its_own():
    run, _ = fake_search()
    asked = []

    async def catalog(what, brands):
        asked.append(brands)
        await asyncio.sleep(0.05 if brands == ("zara",) else 0.3)
        return [_priced(brands[0].capitalize(), f"Wool jacket {i}") for i in range(4)]

    out = asyncio.run(collect(search=run, fetch=_unreadable(), brands=("zara", "uniqlo"), catalog=catalog))
    assert sorted(asked) == [("uniqlo",), ("zara",)]
    assert len(out) == 8 and all(p.price is not None for p in out)
    assert sum(p.brand == "Zara" for p in out) == 4


def test_a_shop_outside_the_catalog_is_not_asked():
    run, _ = fake_search()
    asked = []

    async def catalog(what, brands):
        asked.append(brands)
        return []

    out = asyncio.run(
        collect(search=run, fetch=_unreadable(), brands=("burberry",), catalog=catalog, catalog_brands=("zara",))
    )
    assert len(out) == 4 and asked == []


def test_one_coat_read_from_its_page_and_its_search_result_shows_once():
    a = "https://uk.burberry.com/bideford-puffer-jacket-p80012341"
    b = "https://uk.burberry.com/bideford-puffer-jacket-p80012342"

    async def run(query):
        return [
            Result("Bideford Puffer Jacket in Black - Men, Nylon", a, ""),
            Result("Bideford Puffer Jacket in Black - Men", b, ""),
        ]

    out = asyncio.run(collect(search=run, fetch=_unreadable(), brands=("burberry",)))
    # Either reading may arrive first: one of the two, never both.
    assert len(out) == 1 and out[0].name.startswith("Bideford Puffer Jacket in Black · Men")


def test_a_listing_crumb_is_not_shown_as_the_colour():
    p = search_mod.tidy(
        Product(
            brand="Zara",
            name="BASIC SLIM JEANS - View All-JEANS-MAN",
            url="https://www.zara.com/uk/en/x-p01234567.html",
        )
    )
    assert p.name == "Basic slim jeans"


def test_the_card_lists_the_shops_sizes_when_stock_per_size_is_unknown():
    p = Product(brand="Zara", name="Jacket", url="https://buy.trychannel3.com/x", sizes=("S", "M"), in_stock=True)
    assert products_card("jackets", [p])["data"]["items"][0]["sizes"] == ["S", "M"]
    q = Product(
        brand="Zara", name="Jacket", url="https://buy.trychannel3.com/y", sizes=("S", "M"), sizes_in_stock=("M",)
    )
    assert products_card("jackets", [q])["data"]["items"][0]["sizes"] == ["M"]


@pytest.mark.parametrize("catalog_delay", [0.0, 0.2])
def test_an_unpriced_catalog_offer_takes_nobodys_place(catalog_delay):
    url = "https://www.zara.com/uk/en/puffer-jacket-p01234567.html"

    async def run(query):
        return [Result("PUFFER JACKET", url, "")]

    async def fetch(page):
        await asyncio.sleep(0.03)
        return Product(brand="Zara", name="PUFFER JACKET", url=page, price=Decimal("49.99"), currency="GBP")

    async def catalog(what, brands):
        await asyncio.sleep(catalog_delay)
        return [Product(brand="Zara", name="PUFFER JACKET", url=url, source="channel3")]

    out = asyncio.run(collect(search=run, fetch=fetch, brands=("zara",), catalog=catalog))
    assert [(p.name, p.price) for p in out] == [("Puffer jacket", Decimal("49.99"))]


def test_the_web_deadline_holds_with_a_catalog_and_only_the_catalog_may_finish_later():
    async def slow(query):
        await asyncio.sleep(0.5)
        return results("burberry" if "burberry" in query else "zara")

    async def catalog(what, brands):
        await asyncio.sleep(0.2)
        return [_priced("Zara", "Wool jacket")]

    # No catalog task for Burberry: over at the deadline, as without a catalog.
    t0 = time.monotonic()
    out = asyncio.run(
        collect(
            search=slow,
            fetch=_unreadable(),
            brands=("burberry",),
            deadline=0.05,
            catalog=catalog,
            catalog_brands=("zara",),
        )
    )
    assert out == [] and time.monotonic() - t0 < 0.2
    # Zara: the slow web search is dropped at the deadline, the catalog still lands.
    t0 = time.monotonic()
    out = asyncio.run(collect(search=slow, fetch=_unreadable(), brands=("zara",), deadline=0.05, catalog=catalog))
    assert [p.source for p in out] == ["channel3"] and time.monotonic() - t0 < 0.4


def test_the_item_crumb_is_dropped_from_a_zara_name():
    p = search_mod.tidy(
        Product(
            brand="Zara",
            name="CROPPED BUTTONED JACKET - THE ITEM ZARA WOMAN - Black",
            url="https://www.zara.com/uk/en/x-p01234567.html",
        )
    )
    assert p.name == "Cropped buttoned jacket · Black"


def test_priced_products_replace_the_womens_record_first_and_must_name_the_garment():
    async def run(query):
        return [
            Result("WOOL JACKET - Grey", "https://www.zara.com/uk/en/wool-jacket-p01234561.html", ""),
            Result(
                "VELVET JACKET ZARA WOMAN - Black", "https://www.zara.com/uk/en/woman-velvet-jacket-p01234562.html", ""
            ),
            Result("DENIM JACKET - Blue", "https://www.zara.com/uk/en/denim-jacket-p01234563.html", ""),
            Result("RAIN JACKET - Navy", "https://www.zara.com/uk/en/rain-jacket-p01234564.html", ""),
        ]

    async def catalog(what, brands):
        await asyncio.sleep(0.2)
        return [_priced("Zara", "Leather belt"), _priced("Zara", "Suede jacket")]

    out = asyncio.run(
        collect(what="jackets", search=run, fetch=_unreadable(), brands=("zara",), per_brand=4, catalog=catalog)
    )
    names = [p.name for p in out]
    # The jacket takes the women's record's place; the belt is not a jacket and is dropped.
    assert "Suede jacket" in names and not any("woman" in n.casefold() for n in names)
    assert len(out) == 4 and sum(p.price is not None for p in out) == 1


@pytest.mark.parametrize(
    "what, name, ok",
    [
        ("leather shoes", "Italian Leather Slide Buckle Belt", False),
        ("leather shoes", "Leather Derby Shoes", True),
        ("leather shoes", "LEATHER SNEAKERS", True),
        ("grey hoodie", "Men's Seamless Down Parka", False),
        ("grey hoodie", "Sweat Pullover Hoodie", True),
        ("slim jeans", "Men's Slim Chino Trousers", False),
        ("slim jeans", "Basic Slim Jeans", True),
        ("wool coat", "Men's 100% Merino Wool Sweater", False),
        ("wool coat", "Long Wool Coat", True),
        ("white t-shirts", "Basic Heavyweight T-shirt", True),
        ("white t-shirt", "Supima® Cotton T-Shirts", True),
        ("black jackets", "Regular Fit Rib Jacket", True),
        # Codex review on #435: the garment is not always the last word,
        ("chaqueta negra", "Black Denim Jacket", True),
        ("vaqueros negros", "Basic Slim Jeans", True),
        # a garment word inside another word is not that garment,
        ("coat", "Sleeveless Waistcoat", False),
        ("white shirt", "White Cotton Sweatshirt", False),
        ("white shirt", "Basic Heavyweight T-shirt", False),
        ("white shirt", "Oxford Shirt", True),
        # and a material is not a garment.
        ("black jumper", "Black Knit Scarf", False),
        ("black jumper", "Knit Sweater", True),
        # A garment this list does not know filters nothing.
        ("silk scarf", "Printed Bandana", True),
    ],
)
def test_a_catalog_product_must_name_the_garment(what, name, ok):
    assert search_mod.names_garment(what, name) is ok


def test_hidden_characters_are_dropped_from_names():
    p = search_mod.tidy(
        Product(brand="Burberry", name="Terrace Sneakers\u200b", url="https://uk.burberry.com/x-p80012345")
    )
    assert p.name == "Terrace Sneakers"


def test_burberry_is_asked_for_its_mens_range_unless_the_request_says_who_it_is_for():
    s, queries = fake_search()
    f, _ = fake_fetch()
    asyncio.run(collect("trench coats", search=s, fetch=f))
    assert "men trench coat site:uk.burberry.com" in queries
    assert "trench coat site:zara.com/uk/en" in queries  # the other shops as before
    s, queries = fake_search()
    asyncio.run(collect("women's trench coats", search=s, fetch=f, brands=("burberry",)))
    assert queries[0] == "women's trench coat site:uk.burberry.com"


@pytest.mark.parametrize(
    ("said", "query"),
    [
        ("men's trench coats", "men's trench coat"),
        ("men trench coats", "men trench coat"),
        ("mens trench coats", "mens trench coat"),
        ("kids trench coats", "kids trench coat"),
    ],
)
def test_a_request_that_says_who_it_is_for_gets_no_second_audience_word(said, query):
    s, queries = fake_search()
    f, _ = fake_fetch()
    asyncio.run(collect(said, search=s, fetch=f, brands=("burberry",)))
    assert queries[0] == f"{query} site:uk.burberry.com"


def test_a_product_burberry_no_longer_sells_is_not_shown_and_the_next_page_takes_its_place():
    s, _ = fake_search()
    f, _ = fake_fetch(gone=PAGES["burberry"][:2] + PAGES["zara"][:1])
    got = asyncio.run(collect(search=s, fetch=f, brands=("burberry", "zara")))
    burberry = [p.url for p in got if p.url in PAGES["burberry"]]
    assert sorted(burberry) == PAGES["burberry"][2:6]  # the two gone ones replaced by the next two
    # Zara's pages cannot be read at all, so its answer says nothing: the search result stays.
    zara = [p for p in got if p.url in PAGES["zara"]]
    assert len(zara) == 4 and next(p for p in zara if p.url == PAGES["zara"][0]).source == "search result"


def test_a_web_item_that_is_another_garment_is_not_shown():
    async def search(q):
        return [
            Result("Nylon Hooded Jacket | Burberry® Official", PAGES["burberry"][0], ""),
            Result("Check Trim Hoodie | Burberry® Official", PAGES["burberry"][1], ""),
        ]

    async def fetch(url):
        raise PageError("HTTP 403")

    got = asyncio.run(collect("grey hoodie", search=search, fetch=fetch, brands=("burberry",)))
    assert [p.name for p in got] == ["Check Trim Hoodie"]


def test_burberry_reads_two_pages_ahead_so_a_gone_product_costs_no_second_round_trip():
    s, _ = fake_search()
    f, live = fake_fetch(delay=0.2, gone=PAGES["burberry"][:2])
    t0 = time.perf_counter()
    got = asyncio.run(collect(search=s, fetch=f, brands=("burberry",)))
    took = time.perf_counter() - t0
    assert sorted(p.url for p in got) == PAGES["burberry"][2:6]
    assert live["max"] == 6 and took < 0.35  # one round of pages, not two


def test_a_page_read_ahead_is_not_waited_for_once_the_shop_has_its_four():
    s, _ = fake_search()
    f, live = fake_fetch(slow=PAGES["burberry"][4:6])  # the two extra ones take 1 s
    t0 = time.perf_counter()
    got = asyncio.run(collect(search=s, fetch=f, brands=("burberry",)))
    took = time.perf_counter() - t0
    assert sorted(p.url for p in got) == PAGES["burberry"][:4] and took < 0.5 and live["now"] == 0
    # A shop that does not say when a product is gone reads no page ahead.
    f, live = fake_fetch()
    asyncio.run(collect(search=s, fetch=f, brands=("zara",)))
    assert live["max"] == 4


def _zara(kind, i, title):
    return Result(
        f"{title} | ZARA", f"https://www.zara.com/uk/en/{kind}-{i}-p0000{'jblp'.index(kind[0])}00{i}.html", ""
    )


async def _unreadable_page(url):
    raise PageError("HTTP 403")


def test_a_shop_reads_eight_pages_at_most_even_when_every_spare_is_the_wrong_garment():
    fetched = []

    async def search(q):
        return [_zara(q.split()[0], i, "A shirt") for i in range(8)]

    async def fetch(url):
        fetched.append(url)
        raise PageError("HTTP 403")

    got = asyncio.run(collect("jackets", search=search, fetch=fetch, brands=("zara",)))
    assert got == [] and len(fetched) == 8


def test_a_narrower_kinds_spare_page_replaces_only_that_kinds_own_item():
    async def search(q):
        kind = q.split()[0]
        if kind == "jacket":
            return []
        if kind == "bomber":
            return [_zara(kind, i, f"Bomber Jacket {i}") for i in range(6)]
        if kind == "leather":
            await asyncio.sleep(0.04)
            wrong = [_zara(kind, i, f"Leather Trousers {i}") for i in range(2)]
            return wrong + [_zara(kind, i, f"Leather Jacket {i}") for i in range(2, 6)]
        await asyncio.sleep(0.08)
        return [_zara(kind, i, f"Puffer Jacket {i}") for i in range(6)]

    got = asyncio.run(collect("jackets", search=search, fetch=_unreadable_page, brands=("zara",)))
    names = sorted(p.name for p in got)
    assert names == ["Bomber Jacket 0", "Bomber Jacket 1", "Leather Jacket 2", "Leather Jacket 3"]


@pytest.mark.parametrize(
    ("gone", "shown"),
    [
        ((), ["Men 0", "Men 1", "Men 2", "Men 3"]),
        ((1,), ["Men 0", "Men 2", "Men 3", "Women 4"]),
        ((1, 3), ["Men 0", "Men 2", "Women 4", "Women 5"]),
    ],
)
def test_pages_read_ahead_only_fill_a_place_a_first_page_gave_back(gone, shown):
    base = "https://uk.burberry.com/"
    pages = [f"{base}trench-coat-p8000000{i}" for i in range(6)]
    who = ["Men", "Men", "Men", "Men", "Women", "Women"]

    async def search(q):
        return [Result(f"{who[i]}\u2019s Trench Coat {i} | Burberry® Official", pages[i], "") for i in range(6)]

    async def fetch(url):
        i = pages.index(url)
        await asyncio.sleep(0.001 if i >= 4 else 0.01 * (i + 1))  # the women's pages answer first
        if i in gone:
            raise PageGone("HTTP 404")
        return Product(brand="Burberry", name=f"{who[i]} {i} trench coat", url=url, price=Decimal("1"), currency="GBP")

    got = asyncio.run(collect("trench coats", search=search, fetch=fetch, brands=("burberry",)))
    assert sorted(p.name.removesuffix(" trench coat") for p in got) == shown


def test_womens_pages_come_first_when_the_request_asks_for_them():
    base = "https://uk.burberry.com/"
    pages = [f"{base}trench-coat-p8000000{i}" for i in range(6)]

    async def search(q):
        return [Result(f"Women\u2019s Trench Coat {i} | Burberry® Official", pages[i], "") for i in range(6)]

    async def fetch(url):
        i = pages.index(url)
        await asyncio.sleep(0.001 if i >= 4 else 0.01)
        return Product(brand="Burberry", name=f"Women {i} trench coat", url=url, price=Decimal("1"), currency="GBP")

    got = asyncio.run(collect("women's trench coats", search=search, fetch=fetch, brands=("burberry",)))
    assert sorted(p.name[6] for p in got) == ["0", "1", "2", "3"]


def _kinds(bomber, leather):
    """A Zara search where the bare word finds nothing and each kind answers
    in turn; ``bomber`` and ``leather`` say which of their results are trousers."""

    async def search(q):
        kind = q.split()[0]
        if kind == "jacket":
            return []
        wrong = {"bomber": bomber, "leather": leather}.get(kind, ())
        await asyncio.sleep({"bomber": 0, "leather": 0.04}.get(kind, 0.08))
        return [
            _zara(kind, i, f"{kind.title()} Trousers {i}" if i in wrong else f"{kind.title()} Jacket {i}")
            for i in range(6)
        ]

    return search


@pytest.mark.parametrize(
    ("bomber", "leather", "shown"),
    [
        # Bomber's first two are wrong: its spares replace them, and leather still gets its two places.
        ((0, 1), (), ["Bomber Jacket 2", "Bomber Jacket 3", "Leather Jacket 0", "Leather Jacket 1"]),
        # Wrong items among bomber's spares and leather's first two: each kind replaces only its own.
        ((2, 3), (0, 1), ["Bomber Jacket 0", "Bomber Jacket 1", "Leather Jacket 2", "Leather Jacket 3"]),
    ],
)
def test_each_narrower_kind_keeps_its_two_places_whichever_of_its_pages_fail(bomber, leather, shown):
    fetched = []

    async def fetch(url):
        fetched.append(url)
        raise PageError("HTTP 403")

    got = asyncio.run(collect("jackets", search=_kinds(bomber, leather), fetch=fetch, brands=("zara",)))
    assert sorted(p.name for p in got) == shown and len(fetched) <= 8


def test_an_earlier_page_read_ahead_goes_before_a_later_one_that_answered_sooner():
    base = "https://uk.burberry.com/"
    pages = [f"{base}trench-coat-p8000000{i}" for i in range(6)]
    who = ["Men"] * 5 + ["Women"]
    wait = [0.008, 0.016, 0.024, 0.032, 0.040, 0.001]

    async def search(q):
        return [Result(f"{who[i]}\u2019s Trench Coat {i} | Burberry® Official", pages[i], "") for i in range(6)]

    async def fetch(url):
        i = pages.index(url)
        await asyncio.sleep(wait[i])
        if i == 0:
            raise PageGone("HTTP 404")
        return Product(brand="Burberry", name=f"{who[i]} {i} trench coat", url=url, price=Decimal("1"), currency="GBP")

    for _ in range(10):
        got = asyncio.run(collect("trench coats", search=search, fetch=fetch, brands=("burberry",)))
        assert sorted(p.name[:-12] for p in got) == ["Men 1", "Men 2", "Men 3", "Men 4"]
