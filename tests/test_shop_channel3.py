"""Channel3 product API adapter: offline, a canned response and a fake transport."""

import asyncio
from decimal import Decimal

import httpx
import pytest

from freefall.shop.record import Product

from freefall.shop import channel3

ZARA_UK = "https://www.zara.com/uk/en/check-bomber-jacket-p01234567.html"
ZARA_US = "https://www.zara.com/us/en/check-bomber-jacket-p01234567.html"


def product(**over):
    base = {
        "id": "p_1",
        "title": "  Check Bomber   Jacket ",
        "brands": [{"id": "b1", "name": "Somebody Else"}],
        "materials": ["Polyester"],
        "images": [{"url": "https://static.zara.net/a.jpg"}, {"url": "http://insecure.example/b.jpg"}, "junk"],
        "offers": [
            {
                "url": ZARA_US,
                "domain": "zara.com",
                "availability": "InStock",
                "price": {"price": 89.9, "currency": "USD"},
            },
            {
                "url": ZARA_UK + "#reviews",
                "domain": "zara.com",
                "availability": "InStock",
                "price": {"price": 69.99, "currency": "GBP"},
                "variants": {
                    "options": [
                        {
                            "name": "Size",
                            "values": [
                                {"label": "S", "exists": True, "available": True},
                                {"label": "M", "exists": True, "available": None},
                                {"label": "L", "exists": True, "available": False},
                                {"label": "XXL", "exists": False, "available": False},
                                {"label": "M", "exists": True, "available": True},
                                "XL",
                            ],
                        },
                        {"name": "Color", "values": [{"label": "Black", "exists": True, "available": True}]},
                    ]
                },
            },
            {
                "url": "https://reseller.example/x",
                "domain": "reseller.example",
                "price": {"price": 1, "currency": "GBP"},
            },
        ],
    }
    base.update(over)
    return base


def test_request_names_the_shop_and_only_the_item_words():
    body = channel3.request_body("  black   jackets ", "zara")
    assert body == {
        "query": "black jackets",
        "filters": {"website_ids": ["zara.com"], "availability": ["InStock"], "gender": "male", "age": ["adult"]},
        "limit": channel3.LIMIT,
        # Inside `config`: at the top level the API answers 422 (ThinkPad, 17 Dec).
        "config": {"country": "GB", "currency": "GBP", "language": "en"},
    }
    assert "gender" not in channel3.request_body("women's jackets", "zara")["filters"]
    kids = channel3.request_body("kids jackets", "zara")["filters"]
    assert "gender" not in kids and "age" not in kids


def test_the_uk_offer_on_the_shops_own_site_becomes_the_record():
    (p,) = channel3.read({"products": [product()]}, "zara")
    assert (p.brand, p.name, p.url) == ("Zara", "Check Bomber Jacket", ZARA_UK)
    assert (p.price, p.currency, p.in_stock) == (Decimal("69.99"), "GBP", True)
    assert p.sizes == ("S", "M", "L", "XL") and p.sizes_in_stock == ("S", "M")  # the second M says in stock
    assert p.images == ("https://static.zara.net/a.jpg",)
    assert (p.source, p.material, p.notes) == ("channel3", "Polyester", ())


def test_another_regions_offer_is_kept_and_says_so_and_its_price_is_not_converted():
    only_us = product(offers=[product()["offers"][0]])
    (p,) = channel3.read({"products": [only_us]}, "zara")
    assert (p.price, p.currency, p.notes) == (Decimal("89.9"), "USD", ("not the UK shop's page",))


@pytest.mark.parametrize(
    "bad",
    [
        {"offers": [{"url": "https://reseller.example/x", "price": {"price": 5, "currency": "GBP"}}]},
        {"offers": [{"url": "http://www.zara.com/uk/en/x-p01234567.html", "price": {"price": 5, "currency": "GBP"}}]},
        {"offers": []},
        {"title": ""},
        {"offers": "nope"} if False else {"offers": [None, 3]},
    ],
)
def test_products_with_no_offer_on_the_shops_https_site_are_dropped(bad):
    assert channel3.read({"products": [product(**bad)]}, "zara") == []


@pytest.mark.parametrize(
    "price",
    [
        None,
        {},
        {"price": "abc", "currency": "GBP"},
        {"price": -1, "currency": "GBP"},
        {"price": 5, "currency": "pounds"},
        {"price": True, "currency": "GBP"},
        {"price": float("nan"), "currency": "GBP"},
    ],
)
def test_a_price_that_is_not_a_positive_amount_with_an_iso_currency_is_unknown(price):
    offer = {"url": ZARA_UK, "availability": "OutOfStock", "price": price}
    (p,) = channel3.read({"products": [product(offers=[offer])]}, "zara")
    assert (p.price, p.currency, p.in_stock) == (None, None, False)


@pytest.mark.parametrize("body", [None, [], {"products": "x"}, {"products": [1, "a", None]}])
def test_junk_responses_give_no_products(body):
    assert channel3.read(body, "zara") == []


def _with_transport(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(channel3, "client", lambda url: httpx.AsyncClient(transport=transport))


def test_search_sends_the_key_as_a_header_and_reads_the_products(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"], seen["key"], seen["body"] = str(request.url), request.headers["x-api-key"], request.read()
        return httpx.Response(200, json={"products": [product()]})

    _with_transport(monkeypatch, handler)
    (p,) = asyncio.run(channel3.search("black jacket", "zara", "k3"))
    assert p.url == ZARA_UK and seen["url"] == channel3.URL and seen["key"] == "k3"
    assert b"k3" not in seen["body"] and b"zara.com" in seen["body"]


@pytest.mark.parametrize("status", [401, 429, 500])
def test_an_error_never_carries_the_key_or_the_body(monkeypatch, status):
    _with_transport(monkeypatch, lambda request: httpx.Response(status, text="echo x-api-key: k3-secret"))
    with pytest.raises(channel3.Channel3Error) as err:
        asyncio.run(channel3.search("black jacket", "zara", "k3-secret"))
    assert str(err.value) == f"Channel3: HTTP {status}"


def test_unreachable_and_not_json(monkeypatch):
    def down(request):
        raise httpx.ConnectError("no route")

    _with_transport(monkeypatch, down)
    with pytest.raises(channel3.Channel3Error, match="unreachable: ConnectError"):
        asyncio.run(channel3.search("x", "zara", "k"))
    _with_transport(monkeypatch, lambda request: httpx.Response(200, text="<html>"))
    with pytest.raises(channel3.Channel3Error, match="not JSON"):
        asyncio.run(channel3.search("x", "zara", "k"))


def test_the_measuring_command_needs_a_key_and_prints_none(monkeypatch, capsys):
    monkeypatch.delenv("CHANNEL3_API_KEY", raising=False)
    assert channel3.main(["black jacket"]) == 2
    monkeypatch.setenv("CHANNEL3_API_KEY", "k3-secret")
    _with_transport(monkeypatch, lambda request: httpx.Response(200, json={"products": [product()]}))
    assert channel3.main(["black jacket", "--shop", "zara", "-n", "2"]) == 0
    out = capsys.readouterr().out
    assert (
        "1 products {'Zara': 1}, 1 priced, 1 in GBP, 1 with sizes, 1 with sizes in stock" in out
        and "k3-secret" not in out
    )


@pytest.mark.parametrize(
    "broken",
    [
        {"offers": 42},
        {"images": True},
        {"offers": [{"url": ZARA_UK, "availability": ["InStock"], "price": {"price": 5, "currency": "GBP"}}]},
        {
            "offers": [
                {"url": "https://www.zara.com:x/uk/en/a-p01234567.html", "price": {"price": 5, "currency": "GBP"}}
            ]
        },
        {"variants": {"options": [{"name": "Size", "values": 12}]}},
        {"materials": [7]},
        {"title": 9},
    ],
)
def test_a_malformed_record_never_loses_the_good_one_after_it(monkeypatch, broken):
    """Mixed data (#425): bad containers and URLs are skipped or left unknown."""
    body = {"products": [product(id="bad", **broken), product(id="good")]}
    _with_transport(monkeypatch, lambda request: httpx.Response(200, json=body))
    found = asyncio.run(channel3.search("black jacket", "zara", "k"))
    assert found[-1].sku == "good" and found[-1].price == Decimal("69.99")
    for p in found:
        assert p.url.startswith("https://www.zara.com/") and p.in_stock in (True, None)


@pytest.mark.parametrize("values", ["XL", 12, None, {"label": "M"}, [3, None, ["S"], {"label": 7}]])
def test_malformed_sizes_never_invent_labels(values):
    offer = {
        "url": ZARA_UK,
        "availability": "InStock",
        "price": {"price": 5, "currency": "GBP"},
        "variants": {"options": [{"name": "Size", "values": values}]},
    }
    (p,) = channel3.read({"products": [product(offers=[offer])]}, "zara")
    assert p.sizes == () and p.sizes_in_stock == ()


@pytest.mark.parametrize(
    "what,mens",
    [
        ("coats", True),
        ("black jackets", True),
        ("boyfriend jeans", True),
        ("men's shoes", True),
        ("women's coats", False),
        ("womens coats", False),
        ("toddler coat", False),
        ("infant shoes", False),
        ("teen jacket", False),
        ("juniors trousers", False),
        ("children's coats", False),
        ("ropa de bebé", False),
        ("boys trousers", False),
    ],
)
def test_the_gender_filter_agrees_with_the_shop_ranking(what, mens):
    from freefall.shop import search as shop_search

    assert ("gender" in channel3.request_body(what, "zara")["filters"]) is mens
    assert (shop_search.NOT_MENS.search(what) is None) is mens


BUY = "https://buy.trychannel3.com/abc123"


def _buy(domain, price=59.99, currency="GBP", url=BUY, **over):
    return product(
        offers=[
            {"url": url, "domain": domain, "availability": "InStock", "price": {"price": price, "currency": currency}}
        ],
        **over,
    )


def test_channel3s_own_link_counts_when_the_offer_domain_is_the_shops():
    # What the live API returns (ThinkPad, 17 Dec): every url is a redirect
    # link, the shop is in `domain`.
    [p] = channel3.read({"products": [_buy("zara.com")]}, "zara")
    assert (p.brand, p.url, p.price, p.currency) == ("Zara", BUY, Decimal("59.99"), "GBP")
    assert p.notes == ("link goes through Channel3, not straight to the shop's page",)
    [p] = channel3.read({"products": [_buy("www.Zara.com", currency="USD")]}, "zara")
    assert "price is not in pounds" in p.notes


@pytest.mark.parametrize(
    "offer",
    [
        {"domain": "reseller.example"},
        {"domain": "zara.com.evil.example"},
        {"domain": None},
        {"domain": "zara.com", "url": "http://buy.trychannel3.com/abc"},
        {"domain": "zara.com", "url": "https://buy.trychannel3.com.evil.example/abc"},
        {"domain": "zara.com", "url": "https://user" + "@" + "buy.trychannel3.com/abc"},  # userinfo in the url
        {"domain": "zara.com", "url": "https://buy.trychannel3.com:x/abc"},
        {"domain": "uniqlo.com"},  # a real shop, but not one that was asked for
    ],
)
def test_a_redirect_link_for_anything_but_the_shop_asked_for_is_dropped(offer):
    item = _buy(offer.get("domain"), url=offer.get("url", BUY))
    assert channel3.read({"products": [item]}, "zara") == []


def test_one_request_covers_several_shops_and_keeps_the_apis_order():
    body = channel3.request_body("jeans", ("zara", "uniqlo", "burberry"))
    assert body["filters"]["website_ids"] == ["zara.com", "uniqlo.com", "burberry.com"]
    found = channel3.read(
        {"products": [_buy("uniqlo.com", title="Slim jeans"), _buy("zara.com", title="Baggy jeans"), _buy("asos.com")]},
        ("zara", "uniqlo", "burberry"),
    )
    assert [(p.brand, p.name) for p in found] == [("Uniqlo", "Slim jeans"), ("Zara", "Baggy jeans")]


def _sized(labels, **over):
    item = _buy("zara.com", **over)
    item["variants"] = {"options": [{"name": "Size", "values": [{"label": x, "exists": True} for x in labels]}]}
    return item


@pytest.mark.parametrize(
    "item",
    [
        _sized(["6-7 years", "8-9 years"]),
        _sized(["1½ years (86 cm)"]),
        _sized(["1C", "6.5C"]),
        _sized(["S", "M"], age="kids"),
        _sized(["S"], age=["toddler", "kids"]),
    ],
)
def test_childrens_items_are_dropped_unless_asked_for(item):
    assert channel3.read({"products": [item]}, "zara") == []
    assert len(channel3.read({"products": [item]}, "zara", adults_only=False)) == 1


def test_adult_sizes_stay_and_letter_sizes_are_upper_case():
    [p] = channel3.read({"products": [_sized(["Xs", "m", "3xl", "32", "UK 9", "28inch"], age="adult")]}, "zara")
    assert p.sizes == ("XS", "M", "3XL", "32", "UK 9", "28inch")


def test_a_repeated_garment_is_answered_from_memory_and_an_empty_answer_is_not_kept(monkeypatch):
    calls = []
    answers = iter([[], ["first"], ["second"], ["third"]])

    async def fake(what, brands, key, **kw):
        calls.append((what, brands))
        return list(next(answers))

    monkeypatch.setattr(channel3, "search", fake)
    monkeypatch.setattr(channel3, "_cache", {})
    clock = [0.0]
    run = channel3.catalog("k", now=lambda: clock[0])
    assert asyncio.run(run("Black  Jacket", ("zara",))) == []
    assert asyncio.run(run("black jacket", ("zara",))) == ["first"]
    assert asyncio.run(run("BLACK jacket", ("zara",))) == ["first"] and len(calls) == 2
    assert asyncio.run(run("black jacket", ("burberry",))) == ["second"]  # another shop is another search
    clock[0] = channel3.CACHE_S + 1
    assert asyncio.run(run("black jacket", ("zara",))) == ["third"]  # too old: asked again


def test_letter_sizes_are_put_in_order_and_other_lists_left_alone():
    [p] = channel3.read({"products": [_sized(["3XL", "L", "M", "S", "XL", "XS", "XXL"])]}, "zara")
    assert p.sizes == ("XS", "S", "M", "L", "XL", "XXL", "3XL")
    [p] = channel3.read({"products": [_sized(["32", "30", "M"])]}, "zara")
    assert p.sizes == ("32", "30", "M")


def test_a_title_that_says_kids_is_dropped_even_with_no_age_and_no_sizes():
    kids = product(title="Kids' Fleece Full-Zip Jacket (Printed)")
    assert channel3.read({"products": [kids, product()]}, "zara")[0].name == "Check Bomber Jacket"
    assert len(channel3.read({"products": [kids, product()]}, "zara")) == 1
    assert len(channel3.read({"products": [kids]}, "zara", adults_only=False)) == 1


@pytest.mark.parametrize(
    "title", ["Men’s Baby Cashmere Jumper", "Men's Kid Mohair Cardigan", "Baby Alpaca Sweater", "Kid Mohair Cardigan"]
)
def test_a_fibre_name_is_not_a_childrens_item(title):
    assert len(channel3.read({"products": [product(title=title)]}, "zara")) == 1
    assert len(channel3.read({"products": [product(title=title, age=["adult"])]}, "zara")) == 1


@pytest.mark.parametrize(
    "title", ["Kids' Fleece Jacket", "Boys’ Puffer Jacket", "Baby's Knit Jumper", "KIDS Down Parka"]
)
def test_a_title_that_opens_with_whose_it_is_is_dropped_unless_marked_adult(title):
    assert channel3.read({"products": [product(title=title)]}, "zara") == []
    assert len(channel3.read({"products": [product(title=title, age=["adult"])]}, "zara")) == 1


def test_a_womens_title_is_dropped_unless_the_request_asked_for_it():
    items = {"products": [product(title="Women's Fluffy Hooded Jacket"), product()]}
    assert [p.name for p in channel3.read(items, "zara")] == ["Check Bomber Jacket"]
    assert len(channel3.read(items, "zara", adults_only=False)) == 2


def test_the_gender_filter_can_be_left_out_and_the_age_filter_stays():
    f = channel3.request_body("hoodie", "uniqlo", any_gender=True)["filters"]
    assert "gender" not in f and f["age"] == ["adult"]


def _named(*names):
    return [Product(brand="Uniqlo", name=n, url=f"https://buy.trychannel3.com/{i}") for i, n in enumerate(names)]


@pytest.mark.parametrize(
    ("what", "shop", "first", "second", "calls", "kept"),
    [
        # None of the garment with the men's filter: asked again without it.
        ("wool jumper", "uniqlo", ("Fleece Jacket",), ("Unisex Wool Jumper", "Windbreaker"), 2, "Unisex Wool Jumper"),
        # The wider answer has none either: the first stands.
        ("wool jumper", "uniqlo", ("Fleece Jacket",), ("Windbreaker",), 2, "Fleece Jacket"),
        # The garment is there, another shop, a women's request or an unknown garment: one search.
        ("wool jumper", "uniqlo", ("Zip Jumper",), (), 1, "Zip Jumper"),
        ("grey hoodie", "zara", ("Fleece Sweater",), (), 1, "Fleece Sweater"),
        ("women's hoodie", "uniqlo", ("Fleece Sweater",), (), 1, "Fleece Sweater"),
        ("something warm", "uniqlo", ("Fleece Sweater",), (), 1, "Fleece Sweater"),
    ],
)
def test_uniqlo_is_asked_again_without_the_gender_filter_only_when_the_garment_is_missing(
    monkeypatch, what, shop, first, second, calls, kept
):
    asked = []

    async def fake(what, brands, key, **kw):
        asked.append(kw.get("any_gender", False))
        return _named(*(second if kw.get("any_gender") else first))

    monkeypatch.setattr(channel3, "search", fake)
    monkeypatch.setattr(channel3, "_cache", {})
    run = channel3.catalog("k")
    found = asyncio.run(run(what, (shop,)))
    assert asked == [False, True][:calls] and found[0].name == kept
    assert asyncio.run(run(what, (shop,)))[0].name == kept and len(asked) == calls  # the repeat is free


@pytest.mark.parametrize("what", ["grey hoodie", "sweatshirts", "sudadera gris"])
def test_hoodies_and_sweatshirts_go_to_uniqlo_without_the_gender_filter_in_one_search(monkeypatch, what):
    asked = []

    async def fake(what, brands, key, **kw):
        asked.append((kw.get("any_gender", False), kw.get("limit")))
        return _named("Fleece Sweater")  # even an answer without the garment is not asked for twice

    monkeypatch.setattr(channel3, "search", fake)
    monkeypatch.setattr(channel3, "_cache", {})
    asyncio.run(channel3.catalog("k")(what, ("uniqlo",)))
    assert asked == [(True, channel3.ANY_GENDER_LIMIT)]
