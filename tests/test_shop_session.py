"""Step C: a shopping request becomes a products card filled as pages arrive
(offline: fake router outcome, fake shop stream, real stage hub)."""

import asyncio
from collections import OrderedDict
from decimal import Decimal

import pytest

from freefall.shop import search as shop
from freefall.shop.record import Product
from freefall.tools import answer as answers

from test_answers import _stage_session_answer

ZARA = "https://www.zara.com/uk/en/jacket-p01234567.html"
UNIQLO = "https://www.uniqlo.com/uk/en/products/E465185-000"


@pytest.mark.parametrize(
    "text,brands,what",
    [
        ("black jacket on Zara", ("zara",), "black jacket"),
        ("white sneakers at Zara or Uniqlo", ("zara", "uniqlo"), "white sneakers"),
        ("Burberry's trench coat", ("burberry",), "trench coat"),
        ("slim jeans", ("zara", "uniqlo", "burberry"), "slim jeans"),
        ("chaqueta negra de Zara y Uniqlo", ("zara", "uniqlo"), "chaqueta negra"),
    ],
)
def test_parse_query(text, brands, what):
    assert shop.parse_query(text) == (brands, what)


def test_route_reads_shop():
    assert answers.route("SHOP black jacket on Zara") == ("shop", "black jacket on Zara")
    assert answers.route("SHOP") == ("act", "")


def test_a_shop_route_returns_without_searching_the_web():
    from freefall.providers.fake import FakeProvider

    async def no_search(*a, **kw):
        raise AssertionError("web search for a shop request")

    out = asyncio.run(
        answers.answer(
            "find me a black jacket on Zara",
            FakeProvider(script="SHOP black jacket on Zara\n"),
            "k",
            today="today",
            search=no_search,
        )
    )
    assert out.kind == "shop" and out.query == "black jacket on Zara" and out.text == ""


def _shop_run(monkeypatch, connect_window, key="k"):
    calls = {}

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket on Zara or Uniqlo", ms={"route": 1.0})

    async def fake_stream(what, search, brands=(), **kw):
        calls["what"], calls["brands"] = what, brands
        for url, brand in ((ZARA, "Zara"), (UNIQLO, "Uniqlo")):
            await asyncio.sleep(0.01)
            yield Product(brand=brand, name="Jacket", url=url, price=Decimal("59.9"), currency="GBP", in_stock=True)

    monkeypatch.setattr(shop, "stream", fake_stream)
    monkeypatch.setattr(shop, "brave", lambda k: ("brave", k))
    if key:
        monkeypatch.setenv("BRAVE_SEARCH_API_KEY", key)
    else:
        monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
        monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    seen, shown, replay = _stage_session_answer(monkeypatch, connect_window, fake_answer)
    return seen, shown, replay, calls


def test_a_shop_request_fills_one_products_card_as_products_arrive(monkeypatch):
    seen, shown, _, calls = _shop_run(monkeypatch, connect_window=True)
    assert calls == {"what": "black jacket", "brands": ("zara", "uniqlo")}
    cards = [m for m in shown if m.get("type") == "card"]
    assert [c["state"] for c in cards] == ["pending", "pending", "pending", "ready"]
    assert len({c["id"] for c in cards}) == 1 and cards[0]["kind"] == "products"
    assert [len(c["data"]["items"]) for c in cards] == [0, 1, 2, 2]
    assert cards[-1]["data"]["text"] == "2 from Zara, Uniqlo"
    assert [e for e in seen if e["type"] == "say"] == []
    assert not any(e["type"] == "computer.commands" for e in seen)
    assert seen[-1]["data"]["state"] == "done"


def test_with_no_stage_the_result_is_one_say_line(monkeypatch):
    seen, _, replay, _ = _shop_run(monkeypatch, connect_window=False)
    assert [e["data"]["text"] for e in seen if e["type"] == "say"] == ["black jacket: 2 from Zara, Uniqlo"]
    assert replay == [{"type": "ready", "v": 1}]


def test_no_brave_key_is_reported_not_planned(monkeypatch):
    seen, shown, _, calls = _shop_run(monkeypatch, connect_window=True, key=None)
    # With the stage up the failure is a notice card, not a notification (#410).
    (notice,) = [m for m in shown if m.get("type") == "card"]
    assert (notice["kind"], notice["state"]) == ("status", "error")
    assert notice["title"] == "Cachivache keys" and notice["data"]["text"] == "Check your Brave Search key."
    assert calls == {} and not [e for e in seen if e["type"] == "error"]
    assert not any(e["type"] == "computer.commands" for e in seen)


def test_missing_key_keeps_the_full_notification_without_a_window(monkeypatch):
    seen, _, replay, calls = _shop_run(monkeypatch, connect_window=False, key=None)
    (error,) = [e["data"] for e in seen if e["type"] == "error"]
    assert error["code"] == "search" and "BRAVE_SEARCH_API_KEY" in error["message"]
    assert not calls and replay == [{"type": "ready", "v": 1}]


def _hub_spy(monkeypatch):
    from freefall.server import cards
    from freefall.server.stage import StageHub

    hubs = []
    orig = StageHub.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        hubs.append(self)

    monkeypatch.setattr(StageHub, "__init__", init)
    monkeypatch.setattr(cards, "card_id", lambda: "c_shop")
    return hubs


def test_a_search_that_fails_midway_takes_its_card_down(monkeypatch):
    _hub_spy(monkeypatch)

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket", ms={"route": 1.0})

    async def broken(what, search, brands=(), **kw):
        yield Product(brand="Zara", name="Jacket", url=ZARA)
        raise RuntimeError("network fell over")

    monkeypatch.setattr(shop, "stream", broken)
    monkeypatch.setattr(shop, "brave", lambda k: None)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    seen, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    types = [(m.get("type"), m.get("id"), m.get("state")) for m in shown]
    # The half-filled card comes down, then the failure shows as a notice
    # card (#410). The products card took the working card's id; this test
    # gives every other new card the id c_shop.
    filling = next(m["id"] for m in shown if m.get("kind") == "products")
    assert filling.startswith("w_")
    assert types[-2:] == [("dismiss", filling, None), ("card", "c_shop", "error")]
    assert shown[-1]["kind"] == "status" and shown[-1]["title"] == "Shop search failed"
    assert shown[-1]["data"]["text"] == "Try again later."
    assert [m.get("kind") for m in replay if m.get("type") == "card"] == ["status"]  # no products card replays
    assert not [e for e in seen if e["type"] == "error"]
    assert not any(e["type"] == "computer.commands" for e in seen)


def test_a_card_the_user_closed_while_it_filled_gets_no_notification(monkeypatch):
    hubs = _hub_spy(monkeypatch)

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket", ms={"route": 1.0})

    async def closes(what, search, brands=(), **kw):
        yield Product(brand="Zara", name="Jacket", url=ZARA)
        await asyncio.sleep(0.05)
        (filling,) = hubs[0].cards  # the products card, under the working card's id
        await hubs[0].dismiss(filling)  # as a Dismiss click does
        yield Product(brand="Uniqlo", name="Tee", url=UNIQLO)

    monkeypatch.setattr(shop, "stream", closes)
    monkeypatch.setattr(shop, "brave", lambda k: None)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    seen, shown, _ = _stage_session_answer(monkeypatch, True, fake_answer)
    assert [e for e in seen if e["type"] == "say"] == []
    assert not [m for m in shown if m.get("type") == "card" and m["state"] == "ready"]
    assert seen[-1]["data"]["state"] == "done"


def test_the_summary_waits_for_another_sessions_capture(monkeypatch):
    """#289: with no window the first card is never delivered, so the result
    goes out as one say line; that line must not go out while another
    session captures the screen, and no card is kept for a late window."""
    from freefall.server.session import Session

    hubs = _hub_spy(monkeypatch)
    said = []
    emit = Session.emit

    async def spy(self, type_, **data):
        if type_ == "say":
            said.append((data["text"], hubs[0]._masks))
        return await emit(self, type_, **data)

    monkeypatch.setattr(Session, "emit", spy)
    masked = []

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket", ms={"route": 1.0})

    async def capture(entered):
        async with hubs[0].masked():
            entered.set()
            await asyncio.sleep(0.3)
            masked.append(list(said))  # what went out while the capture ran

    async def under_capture(what, search, brands=(), **kw):
        yield Product(brand="Zara", name="Jacket", url=ZARA)
        entered = asyncio.Event()
        asyncio.get_running_loop().create_task(capture(entered))
        await entered.wait()

    monkeypatch.setattr(shop, "stream", under_capture)
    monkeypatch.setattr(shop, "brave", lambda k: None)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    seen, _, replay = _stage_session_answer(monkeypatch, False, fake_answer)
    assert masked == [[]]
    assert said == [("black jacket: 1 from Zara", 0)]
    assert [e["data"]["text"] for e in seen if e["type"] == "say"] == ["black jacket: 1 from Zara"]
    assert replay == [{"type": "ready", "v": 1}] and hubs[0].cards == {}


@pytest.mark.parametrize(
    "said,line,brands,what",
    [
        (
            "Find me a black jacket on Zara or Uniqlo.",
            "black jacket on Zara or Uniqlo",
            ("zara", "uniqlo"),
            "black jacket",
        ),
        ("can you show me some white sneakers at Uniqlo?", "white sneakers on Uniqlo", ("uniqlo",), "white sneakers"),
        ("hey, look for a trench coat from Burberry please", "trench coat on Burberry", ("burberry",), "trench coat"),
        (
            "get me a pair of slim jeans on Zara, Uniqlo and Burberry",
            "slim jeans on Zara or Uniqlo or Burberry",
            ("zara", "uniqlo", "burberry"),
            "slim jeans",
        ),
        (
            "búscame una chaqueta negra en Zara y Uniqlo",
            "chaqueta negra on Zara or Uniqlo",
            ("zara", "uniqlo"),
            "chaqueta negra",
        ),
    ],
)
def test_a_shopping_request_naming_a_shop_skips_the_router(said, line, brands, what):
    assert answers.early_shop(said) == line
    if line:  # None: an unknown word ("overcoat") leaves it to the router
        assert shop.parse_query(line) == (brands, what)


@pytest.mark.parametrize(
    "said",
    [
        "find me a black jacket on Zara and then email it to Ana",
        "find me the cheapest black jacket on Zara under 50 pounds",
        "find me 2 jackets on Zara",
        "open Zara",
        "find me a jacket on Amazon",
        "find me the return policy on Zara",  # not clothing (Codex bot on #307)
        "show me opening hours at Uniqlo",
        "búscame el horario de tiendas en Zara",
        "show me my saved password for Alice at Uniqlo",  # Codex review on #307
        "busca mi pedido en Zara",
        "find store opening hours at Zara",
        "find a jacket and buy it at Zara",
        "find me a jacket for Alice on Zara",
    ],
)
def test_anything_else_still_goes_to_the_router(said):
    assert answers.early_shop(said) is None


def test_the_router_is_not_called_for_a_named_shop():
    from freefall.providers.fake import FakeProvider

    class NoRouter(FakeProvider):
        async def stream(self, *a, **k):
            raise AssertionError("router called")
            yield ""

    out = asyncio.run(
        answers.answer("find me a black jacket on Zara", NoRouter(script=""), "k", today="today", speculate=True)
    )
    assert out.kind == "shop" and out.query == "black jacket on Zara" and out.ms["route"] < 50


def test_unrelated_words_never_reach_a_speculative_shop_search():
    """With a fake router that would say ACT, none of these may search the shops."""
    from freefall.providers.fake import FakeProvider

    for said in (
        "show me my saved password for Alice at Uniqlo",
        "busca mi pedido en Zara",
        "find a jacket and buy it at Zara",
    ):
        out = asyncio.run(answers.answer(said, FakeProvider(script="ACT\n"), "k", today="today", speculate=True))
        assert out is None  # the router's ACT: handed to the planner, no shop search


@pytest.mark.parametrize(
    "said, line",
    [
        # ThinkPad Whisper transcripts of spoken shop requests (17 Dec).
        ("Find me a black jacket on Zara or Unico.", "black jacket on Zara or Uniqlo"),
        ("Show me white sneakers on Uniclo.", "white sneakers on Uniqlo"),
        # No request word: clothing words and a shop can only be a search.
        ("Slim jeans on Zara.", "Slim jeans on Zara"),
        ("trench coat on Burberry", "trench coat on Burberry"),
        ("vaqueros negros en Zara", "vaqueros negros on Zara"),
    ],
)
def test_spoken_shop_requests_and_misheard_shop_names(said, line):
    assert answers.early_shop(said) == line
    assert answers.spoken_clause(said) == said.strip()


@pytest.mark.parametrize(
    "said",
    ["my sister on Zara", "Sara on Zara", "the jacket I bought on Zara", "Unico"],
)
def test_bare_phrases_that_are_not_clothing_stay_unclear(said):
    assert answers.early_shop(said) is None
    assert answers.spoken_clause(said) is None


def test_misheard_shop_names_pick_the_right_shop():
    assert shop.parse_query("black jacket on Zara or Unico") == (("zara", "uniqlo"), "black jacket")
    assert shop.parse_query("coat from Burbery") == (("burberry",), "coat")


@pytest.mark.parametrize("said", ["jacket on UNİQLO", "coat on Unıqlo", "find me a jacket on ZARA or UNİQLO"])
def test_non_ascii_lookalikes_of_a_shop_name_are_a_miss_not_an_error(said):
    # re.I alone lets "İ" and "ı" match "i" (Codex review on #328).
    assert answers.early_shop(said) is None
    # A bare phrase is unclear; with a request word the router decides.
    assert answers.spoken_clause(said) == (said if said.startswith("find") else None)
    # Not read as Uniqlo: no shop named means all three, as for any query.
    assert shop.parse_query(said)[0] == (("zara",) if "ZARA" in said else ("zara", "uniqlo", "burberry"))


def test_accented_spanish_still_names_the_shop():
    assert answers.early_shop("búscame una chaqueta en Zara") == "chaqueta on Zara"
    assert answers.early_shop("cinturón de cuero en ZARA") == "cinturón de cuero on Zara"


@pytest.mark.parametrize(
    "said, line",
    [
        # Mishearings seen on the ThinkPad (17 Dec), corrected in a clothing phrase.
        ("Sim Jeans on Zara.", "slim Jeans on Zara"),
        ("Crinchcoat on Burberry.", "trench coat on Burberry"),
        ("Crinch coat on Burberry", "trench coat on Burberry"),
        ("Find me a Navy wallcoat on Burberry.", "Navy wool coat on Burberry"),
    ],
)
def test_observed_mishearings_are_corrected_in_a_clothing_phrase(said, line):
    assert answers.early_shop(said) == line
    assert answers.spoken_clause(said) == said


@pytest.mark.parametrize(
    "said",
    [
        "my sister on Zara",
        "Alice password on Zara",
        "Alice jeans on Zara",
        "find me Alice jeans on Zara",
        "two unknown jeans on Zara",
        "find me a blak jacket on Uniqlo",  # not an observed mishearing
        "not jeans on Zara",
        "no jeans on Zara",
        "cancel jeans on Zara",
        "avoid coats on Burberry",
        "find me no jeans on Zara",
        "no vaqueros en Zara",
        "sin vaqueros en Zara",
        "búscame sin vaqueros en Zara",
        "never jeans on Zara",
        "sim card on Zara",
    ],
)
def test_unknown_words_negations_and_cancellations_never_skip_the_router(said):
    assert answers.early_shop(said) is None


@pytest.mark.parametrize(
    "said,line,what",
    [
        ("let's buy some jackets in Zara", "jackets on Zara", "jackets"),  # Sergio's words, 17 Dec
        ("Let's buy some jackets in Zara.", "jackets on Zara", "jackets"),
        ("buy me a black jacket on Zara", "black jacket on Zara", "black jacket"),
        ("I want to buy a black wool coat from Burberry", "black wool coat on Burberry", "black wool coat"),
        ("vamos a comprar unas zapatillas blancas en Zara", "zapatillas blancas on Zara", "zapatillas blancas"),
        ("quiero ver chaquetas en Uniqlo", "chaquetas on Uniqlo", "chaquetas"),
    ],
)
def test_buy_wording_shows_the_items_and_never_buys(said, line, what):
    """He says "let's buy some jackets in Zara" to see the jackets. The SHOP
    path only searches and shows cards; the search words carry no "buy"."""
    assert answers.spoken_clause(said) is not None
    assert answers.early_shop(said) == line
    assert shop.parse_query(line)[1] == what


@pytest.mark.parametrize(
    "said",
    ["buy me a pizza on Zara", "let's buy the return policy on Zara", "buy a house in London", "buy it on Zara"],
)
def test_buy_wording_about_anything_else_still_goes_to_the_router(said):
    assert answers.early_shop(said) is None


@pytest.mark.parametrize(
    "line,what",
    [
        ("buy some jackets on Zara", "jackets"),
        ("let's buy some jackets Zara", "jackets"),
        ("a pair of white sneakers at Uniqlo", "white sneakers"),
        ("comprar unas zapatillas blancas en Zara", "zapatillas blancas"),
        ("jackets", "jackets"),
        # "new" can be the product's own name: it stays.
        ("New Balance trainers", "New Balance trainers"),
        ("find me New Balance trainers on Zara", "New Balance trainers"),
        ("New York Yankees cap on Zara", "New York Yankees cap"),
    ],
)
def test_ask_words_the_router_echoes_never_reach_the_shop_search(line, what):
    assert shop.parse_query(line)[1] == what


def test_new_before_a_garment_is_still_dropped_by_the_closed_grammar():
    assert answers.early_shop("let's buy new jackets in Zara") == "jackets on Zara"


@pytest.mark.parametrize(
    "said, line",
    [
        ("Find me a black jacket.", "black jacket"),
        ("show me slim jeans", "slim jeans"),
        ("Let's buy some jackets", "jackets"),
        ("I want a white t-shirt", "white t-shirt"),
        ("I need new leather shoes, please", "leather shoes"),
        ("I'm looking for a trench coat", "trench coat"),
        ("búscame una chaqueta negra", "chaqueta negra"),
        ("quiero unos vaqueros", "vaqueros"),
    ],
)
def test_a_garment_with_a_request_word_needs_no_shop(said, line):
    assert answers.early_shop(said) == line
    assert shop.parse_query(line) == (("zara", "uniqlo", "burberry"), line)


@pytest.mark.parametrize(
    "said",
    [
        "jeans",  # bare word, no shop: the router decides
        "black jacket",
        "find me a jacket for Alice",
        "I want to wash my jeans",
        "I need a lawyer",
        "show me the weather",
        "find my jacket",
        "I want a jacket and a refund",
        "get me a taxi",
    ],
)
def test_without_a_shop_anything_else_still_goes_to_the_router(said):
    assert answers.early_shop(said) is None


def test_pictures_arrive_as_one_refresh_after_the_ready_card(monkeypatch):
    from freefall.shop import thumbs

    art = "data:image/jpeg;base64,AAAA"
    asked = []

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket on Zara", ms={"route": 1.0})

    async def fake_stream(what, search, brands=(), **kw):
        yield Product(brand="Zara", name="Jacket", url=ZARA, images=("https://cdn.trychannel3.com/a.jpg",))
        yield Product(brand="Zara", name="Coat", url=ZARA + "?v=2")  # no picture to fetch
        # A picture on a host that is not on the list is never a reason to fetch.
        yield Product(brand="Zara", name="Parka", url=ZARA + "?v=3", images=("https://elsewhere.example/b.jpg",))

    async def fake_thumbs(products, **kw):
        asked.append([p.url for p in products])
        await asyncio.sleep(0.05)  # after the ready card: it never waits
        return {ZARA: art}

    monkeypatch.setattr(shop, "stream", fake_stream)
    monkeypatch.setattr(shop, "brave", lambda k: ("brave", k))
    monkeypatch.setattr(thumbs, "fetch", fake_thumbs)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    _, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    cards = [m for m in shown if m.get("type") == "card"]
    ready = [c for c in cards if c["state"] == "ready"]
    assert len(asked) == 1 and len(ready) == 2 and len({c["id"] for c in cards}) == 1
    assert "thumb" not in ready[0]["data"]["items"][0]  # shown without waiting
    assert [i.get("thumb") for i in ready[1]["data"]["items"]] == [art, None, None]
    assert ready[1]["data"]["items"][0]["image"] == "https://cdn.trychannel3.com/a.jpg"  # still inert data
    # A window that connects later gets the card with its picture.
    assert [m["data"]["items"][0].get("thumb") for m in replay if m.get("type") == "card"] == [art]


def test_pictures_already_kept_mean_no_second_ready_card(monkeypatch):
    from freefall.shop import thumbs

    kept = "https://cdn.trychannel3.com/kept.jpg"
    asked = []

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket on Zara", ms={"route": 1.0})

    async def fake_stream(what, search, brands=(), **kw):
        yield Product(brand="Zara", name="Jacket", url=ZARA, images=(kept,))
        yield Product(brand="Burberry", name="Coat", url=ZARA + "?v=2", images=("https://elsewhere.example/b.jpg",))

    async def fake_thumbs(products, **kw):
        asked.append(1)
        return {}

    monkeypatch.setitem(thumbs._cache, kept, "data:image/jpeg;base64,AAAA")
    monkeypatch.setattr(shop, "stream", fake_stream)
    monkeypatch.setattr(shop, "brave", lambda k: ("brave", k))
    monkeypatch.setattr(thumbs, "fetch", fake_thumbs)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    _, shown, _replay = _stage_session_answer(monkeypatch, True, fake_answer)
    ready = [m for m in shown if m.get("type") == "card" and m["state"] == "ready"]
    assert not asked and len(ready) == 1
    assert [i.get("thumb") for i in ready[0]["data"]["items"]] == ["data:image/jpeg;base64,AAAA", None]


@pytest.mark.parametrize("second_arrives", [False, True])
def test_a_fetch_that_adds_no_picture_sends_no_second_ready_card(monkeypatch, second_arrives):
    from freefall.shop import thumbs

    kept, new = "https://cdn.trychannel3.com/kept.jpg", "https://cdn.trychannel3.com/new.jpg"
    art = "data:image/jpeg;base64,AAAA"

    async def fake_answer(request, provider, k, **kw):
        return answers.Outcome("shop", "", "black jacket on Zara", ms={"route": 1.0})

    async def fake_stream(what, search, brands=(), **kw):
        yield Product(brand="Zara", name="Jacket", url=ZARA, images=(kept,))
        yield Product(brand="Zara", name="Coat", url=ZARA + "?v=2", images=(new,))

    async def fake_thumbs(products, **kw):  # the kept one again; the new one only when it arrives
        return {ZARA: art, **({ZARA + "?v=2": art} if second_arrives else {})}

    monkeypatch.setitem(thumbs._cache, kept, art)
    monkeypatch.setattr(shop, "stream", fake_stream)
    monkeypatch.setattr(shop, "brave", lambda k: ("brave", k))
    monkeypatch.setattr(thumbs, "fetch", fake_thumbs)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    _, shown, _replay = _stage_session_answer(monkeypatch, True, fake_answer)
    ready = [m for m in shown if m.get("type") == "card" and m["state"] == "ready"]
    assert len(ready) == (2 if second_arrives else 1)
    assert [i.get("thumb") for i in ready[-1]["data"]["items"]] == [art, art if second_arrives else None]


def _picture_search(monkeypatch, stream, fetch, *, connected=True):
    from freefall.shop import thumbs

    async def answer(*a, **kw):
        return answers.Outcome("shop", "", "black jacket", ms={"route": 1.0})

    monkeypatch.setattr(shop, "stream", stream)
    monkeypatch.setattr(shop, "brave", lambda k: None)
    monkeypatch.setattr(thumbs, "_cache", OrderedDict())
    monkeypatch.setattr(thumbs, "_failed", OrderedDict())
    monkeypatch.setattr(thumbs.cover, "fetch", fetch)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "k")
    _, shown, _ = _stage_session_answer(monkeypatch, connected, answer)
    return [c for c in shown if c.get("kind") == "products" and c["state"] == "ready"]


def _jacket(n, priced=True):
    return Product(
        brand="Zara",
        name="Jacket",
        url=f"{ZARA}?v={n}",
        images=(f"https://cdn.trychannel3.com/{n}.jpg",),
        price=Decimal(25) if priced else None,
    )


def test_a_priced_picture_can_arrive_during_search_and_a_swap_skips_the_old_picture(monkeypatch):
    art = "data:image/jpeg;base64,AAAA"
    started = asyncio.Event()
    asked = []

    async def stream(*a, **kw):
        yield _jacket(0, priced=False)
        yield _jacket(1)
        await asyncio.wait_for(started.wait(), 2)
        yield shop.Swap(_jacket(0).url, _jacket(2))

    async def fetch(url, *, cache, **kw):
        asked.append(url)
        cache[url] = art
        started.set()
        return art

    ready = _picture_search(monkeypatch, stream, fetch)
    assert asked == [_jacket(i).images[0] for i in (1, 2)]
    assert ready[0]["data"]["items"][1]["thumb"] == art
    assert all(i.get("thumb") == art for i in ready[-1]["data"]["items"])


@pytest.mark.parametrize("end", ["dismiss", "stop", "error"])
def test_an_interrupted_search_drops_the_picture_queue(monkeypatch, end):
    hubs = _hub_spy(monkeypatch)
    started, cancelled = asyncio.Event(), asyncio.Event()
    asked = []

    async def stream(*a, **kw):
        yield _jacket(1)
        await asyncio.wait_for(started.wait(), 2)
        hub = hubs[0]
        if end == "error":
            raise ValueError
        if end == "dismiss":
            await hub.action(next(iter(hub.cards)), "dismiss")
        else:
            hub.stop_filling()
        await asyncio.wait_for(cancelled.wait(), 2)
        yield _jacket(2)

    async def fetch(url, **kw):
        asked.append(url)
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    ready = _picture_search(monkeypatch, stream, fetch)
    assert cancelled.is_set() and asked == [_jacket(1).images[0]]
    assert len(ready) == (1 if end == "stop" else 0)


def test_a_search_without_a_window_starts_no_pictures(monkeypatch):
    asked = []

    async def stream(*a, **kw):
        yield _jacket(1)

    async def fetch(url, **kw):
        asked.append(url)

    assert not _picture_search(monkeypatch, stream, fetch, connected=False)
    assert not asked


def test_a_picture_finishing_during_ready_publish_still_reaches_the_window(monkeypatch):
    from freefall.server.stage import StageHub

    art = "data:image/jpeg;base64,AAAA"
    publishing, finished = asyncio.Event(), asyncio.Event()
    publish = StageHub.publish

    async def hold_ready(hub, card, **kw):
        if card["kind"] == "products" and card["state"] == "ready":
            publishing.set()
            await asyncio.wait_for(finished.wait(), 2)
        return await publish(hub, card, **kw)

    async def stream(*a, **kw):
        yield _jacket(1)

    async def fetch(url, *, cache, **kw):
        await publishing.wait()
        cache[url] = art
        finished.set()
        return art

    monkeypatch.setattr(StageHub, "publish", hold_ready)
    ready = _picture_search(monkeypatch, stream, fetch)
    assert [c["data"]["items"][0].get("thumb") for c in ready] == [None, art]


@pytest.mark.parametrize(
    "said, line",
    [
        ("Burberry trench coats", "trench coats on Burberry"),
        ("Burberry, trench coats.", "trench coats on Burberry"),  # as Whisper wrote it (ThinkPad, 18 Dec)
        ("Zara slim jeans", "slim jeans on Zara"),
        ("Burberry crinch coat", "trench coat on Burberry"),
    ],
)
def test_a_shop_followed_only_by_clothing_is_a_shop_request(said, line):
    assert answers.early_shop(said) == line and answers._is_request(said)


@pytest.mark.parametrize(
    "said",
    [
        "Burberry",
        "Zara is expensive",
        "Zara jackets are nice",
        "Burberry perfume",
        "Zara home",
        "Burberry, the trench coats",
        "trench coats",
        "sneakers",
    ],
)
def test_a_shop_with_anything_else_or_clothing_alone_is_not(said):
    assert answers.early_shop(said) is None and not answers._is_request(said)
