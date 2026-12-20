""" "Try on the second one" in a session (ADR 0004 step D): this launch's
front photo and a product of the last shop card, a fake provider, the real
compositing and the real stage hub. Offline."""

import asyncio
import io
import json
import os
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

import test_answers as ta
import test_tryon as tt
from freefall.config import Config
from freefall.shop.record import Product
from freefall.studio import cutout
from freefall.studio.shoot import Photo
from freefall.tools import answer as answers
from freefall.tryon import back
from freefall.tryon import run as tryon
from freefall.tryon.base import TryOnError

JACKET = Product(
    brand="Zara",
    name="Bomber Jacket",
    url="https://www.zara.com/uk/en/bomber-p1.html",
    price=Decimal("59.99"),
    currency="GBP",
    images=("https://cdn.trychannel3.com/a.jpg",),
)
JEANS = Product(brand="Uniqlo", name="Slim Fit Jeans", url="https://www.uniqlo.com/uk/en/products/E1", images=())


@pytest.mark.parametrize(
    "said, which",
    [
        ("try it on", 0),
        ("try on the second one", 1),
        ("try the first one on", 0),
        ("try the last jacket on me", -1),
        ("can you try on number three?", 2),
        ("try on the first hoodie", 0),
        ("let me try on the third jacket", 2),
        ("pruébame el primero", 0),
        ("quiero probarme la segunda", 1),
        ("pruébamelo", 0),
    ],
)
def test_try_on_requests_in_the_fixed_grammar(said, which):
    assert answers.early_tryon(said) == which and answers.spoken_clause(said) is not None


@pytest.mark.parametrize(
    "said",
    [
        "try again",
        "try on",
        "try harder",
        "put it on the list",
        "put it on me",
        "put the second one on me",
        "try on the Zara one",
        "try on the first song",
        "try the last track on",
        "ponme",
        "ponme el primero",
        "pruébame",
        "probarme",
    ],
)
def test_other_requests_are_not_try_on_requests(said):
    assert answers.early_tryon(said) is None


@pytest.mark.parametrize(
    "name, kind",
    [
        ("Bomber Jacket", "tops"),
        ("Cotton Gabardine Trench Coat", "one-pieces"),
        ("Slim Fit Jeans", "bottoms"),
        ("Zip Hoodie", "tops"),
        ("Wool Coat", "tops"),
    ],
)
def test_kind_reads_the_band_from_the_products_name(name, kind):
    assert tryon.kind(name) == kind


def test_kind_refuses_what_it_does_not_know():
    with pytest.raises(TryOnError):
        tryon.kind("Leather Belt")
    assert tryon.kind("Leather Belt", "black jacket") == "tops"  # the request says what it is


def front():
    studio, matte = tt.photo()
    return Photo("front", studio, studio, matte, cutout.check_unaltered(studio, studio, matte), False, 1.0)


class Wears:
    """A provider that returns the framed photo with a new, wider top."""

    name = "fashn"

    def __init__(self, fail=None, **kw):
        self.fail, self.kw, self.got = fail, kw, None

    async def wear(self, person, garment, category="auto"):
        self.got = (person[:3], garment, category)
        if self.fail:
            raise self.fail
        studio, matte = tt.photo()
        out = io.BytesIO()
        tt.worn(back.frame(studio, matte), **self.kw).save(out, "PNG")
        return out.getvalue()


def test_wear_returns_the_photo_with_only_the_garment_generated():
    using = Wears()

    async def fetch(product):
        return b"\xff\xd8\xffcloth"

    worn = asyncio.run(tryon.wear(front(), JACKET, using, tt.tops, fetch=fetch))
    assert worn.category == "tops" and worn.provider == "fashn" and worn.kept.ok and worn.kept.altered == 0
    assert using.got == (b"\xff\xd8\xff", b"\xff\xd8\xffcloth", "tops")
    assert worn.image.getpixel((300, 340))[0] > 140
    assert tt.same(worn.image, tt.photo()[0], (0, 0, tt.W, tt.HEAD[3]))
    assert set(worn.ms) == {"prepare", "provider", "back", "total"}


def test_provider_prefers_the_dedicated_key(monkeypatch):
    for name in ("FASHN_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(TryOnError, match="no try-on key"):
        tryon.provider(Config())
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    assert tryon.provider(Config()).name == "openai"
    monkeypatch.setenv("FASHN_API_KEY", "f-x")
    assert tryon.provider(Config()).name == "fashn"


def _run(
    monkeypatch,
    text,
    mode="background",
    photos=True,
    products=(JACKET, JEANS),
    using=None,
    answer=None,
    window=True,
    parse=tt.tops,
    silent=False,
    reveal_after=0,
    dismiss=False,
):
    from freefall.server.stage import StageHub
    from test_stage import TOKEN, _next

    async def never(*a, **kw):
        raise AssertionError("a model or search was asked for a try-on request")

    async def fetch(product):
        if not product.images:
            raise TryOnError("try-on: the shop's picture of this item could not be read")
        return b"\xff\xd8\xffcloth"

    using = using or Wears()
    monkeypatch.setattr(answers, "answer", answer or never)
    monkeypatch.setattr(tryon, "provider", lambda cfg: using)
    monkeypatch.setattr(tryon, "garment", fetch)
    real = tryon.wear
    if parse:
        monkeypatch.setattr(tryon, "parser", lambda: parse)
    monkeypatch.setattr(
        tryon, "wear", lambda photo, product, p, parse, asked="": real(photo, product, p, parse, asked, fetch=fetch)
    )

    async def window_reads(reader, writer, lines):
        """The stage window: keeps every line and, unless silent, answers
        "shown" for a card that asks for it (as a window that painted it)."""
        while True:
            try:
                msg = await _next(reader, timeout=5)
            except asyncio.TimeoutError:
                return
            if msg is None:
                return
            lines.append(msg)
            ack = msg.get("data", {}).get("ack") if msg.get("type") == "card" else None
            if ack and dismiss:
                writer.write(
                    json.dumps({"type": "card_action", "card": msg["id"], "action": "dismiss"}).encode() + b"\n"
                )
                await writer.drain()
            elif ack and not silent:
                if reveal_after:
                    await asyncio.sleep(reveal_after)
                    assert using.got is None
                writer.write(json.dumps({"type": "shown", "card": msg["id"], "ack": ack}).encode() + b"\n")
                await writer.drain()

    async def go():
        stage = StageHub(TOKEN)
        stage.photos = [front()] if photos else []
        stage.products = list(products)
        with ta.socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await stage.serve(path):
                reader = writer = None
                shown: list = []
                if window:
                    reader, writer = await asyncio.open_unix_connection(str(path), limit=1 << 20)
                    writer.write(json.dumps({"type": "hello", "v": 1, "token": TOKEN}).encode() + b"\n")
                    await writer.drain()
                    assert (await _next(reader))["type"] == "ready"
                    reading = asyncio.ensure_future(window_reads(reader, writer, shown))
                cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
                async with ta._session(cfg, "dry-run") as (ws, s):
                    s.stage = stage
                    # As if the app had been started to act (its usual mode). The
                    # scripted planner is never reached: a try-on plans nothing.
                    s.modes = s.modes | {mode}
                    s.scripted_ok = lambda m: True
                    s.mode = mode
                    await ta._send(ws, "input.text.append", text=text)
                    seen = await ta._events(ws)
                if window:
                    await asyncio.sleep(0.3)  # the last card and any notice arrive
                    reading.cancel()
                    writer.close()
                return seen, shown

    seen, shown = asyncio.run(go())
    return seen, [m for m in shown if m.get("type") == "card" and not ta._is_working(m)], using


def test_try_it_on_shows_a_private_tryon_card(monkeypatch):
    seen, cards, using = _run(monkeypatch, "try it on")
    sending, card = cards
    # First, before anything is sent, the card that says where his photo goes.
    assert sending["kind"] == "tryon" and sending["private"] is True and sending["data"]["sending"] is True
    assert "FASHN" in sending["data"]["text"] and "image" not in sending["data"]
    assert sending["id"] == card["id"]
    assert card["kind"] == "tryon" and card["private"] is True and card["state"] == "ready"
    d = card["data"]
    assert d["brand"] == "Zara" and d["price"] == "£59.99" and d["provider"] == "FASHN"
    assert 0 < d["generated"] < 0.5 and d["unaltered"] is True and "your photo" in d["text"]
    assert d["image"].startswith("data:image/jpeg;base64,")
    assert using.got[2] == "tops"
    assert not [e for e in seen if e["type"] in ("say", "error", "computer.commands")]


@pytest.mark.parametrize(
    "kw, words",
    [
        (dict(mode="dry-run"), "Dry run"),
        (dict(photos=False), "Take your picture first"),
        (dict(products=()), "Find something to try first"),
        (dict(text="try on number three"), "Find something to try first"),
        (dict(text="try on the second one"), "could not be read"),
        (dict(using=Wears(new_face=True)), "head"),
        (dict(using=Wears(fail=TryOnError("try-on: FASHN failed (PoseError)"))), "PoseError"),
    ],
)
def test_a_try_on_that_cannot_keep_the_photo_or_run_is_a_notice(monkeypatch, kw, words):
    text = kw.pop("text", "try it on")
    seen, cards, using = _run(monkeypatch, text, **kw)
    notice = cards[-1]
    assert (notice["kind"], notice["state"]) == ("status", "error") and words in notice["data"]["text"]
    if "mode" in kw or "photos" in kw or "products" in kw or "number three" in text:
        assert using.got is None and len(cards) == 1  # nothing left the machine, nothing said it would
    else:
        assert [c["kind"] for c in cards] == ["tryon", "status"] and cards[0]["data"]["sending"] is True


@pytest.mark.parametrize("said", ["ponme", "ponme el primero", "try on the first song"])
@pytest.mark.parametrize("mode", ["background", "dry-run"])
def test_speech_that_is_not_a_clothing_try_on_never_reaches_the_provider(monkeypatch, said, mode):
    """Codex review on #524: incomplete or unrelated speech must not send the photo."""

    async def answer(request, provider, key, **kw):
        return answers.Outcome("answer", "ok", "", [], {"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)
    using = Wears()
    seen, cards, using = _run(monkeypatch, said, mode=mode, using=using, answer=answer)
    assert using.got is None and not [c for c in cards if c["kind"] == "tryon"]


def test_with_no_window_to_say_where_the_photo_goes_nothing_is_sent(monkeypatch):
    """Codex review on #524: the provider is disclosed, and seen, before the upload."""
    seen, cards, using = _run(monkeypatch, "try it on", window=False)
    assert using.got is None and cards == []
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["tryon"]


def test_without_the_clothing_map_model_nothing_is_sent_or_said_to_be(monkeypatch):
    """Codex review on #524: no guess from colours. Until a parsing model is
    installed the try-on declines before a provider is named."""
    seen, cards, using = _run(monkeypatch, "try it on", parse=None)
    assert using.got is None and [(c["kind"], c["state"]) for c in cards] == [("status", "error")]
    assert "clothing map model" in cards[0]["data"]["text"]
    with pytest.raises(back.NoMap):
        tryon.parser()


def test_a_photo_the_model_cannot_map_is_never_sent(monkeypatch):
    seen, cards, using = _run(monkeypatch, "try it on", parse=lambda studio, matte, category: None)
    assert using.got is None and "cannot tell where the clothing is" in cards[-1]["data"]["text"]


def test_explicit_reveal_after_the_old_paint_deadline_still_works(monkeypatch):
    _, cards, using = _run(monkeypatch, "try it on", reveal_after=2.2)
    assert using.got is not None
    assert [c["kind"] for c in cards] == ["tryon", "tryon"]


def test_dismiss_while_waiting_for_reveal_finishes_without_upload(monkeypatch):
    seen, cards, using = _run(monkeypatch, "try it on", dismiss=True)
    assert using.got is None and [c["kind"] for c in cards] == ["tryon"]
    assert seen[-1]["data"]["state"] == "done"


@pytest.mark.parametrize("short_task", [False, True])
def test_a_window_that_never_says_it_drew_the_sending_card_gets_no_upload(monkeypatch, short_task):
    """Codex review on #524: a connected but stalled window is not a
    disclosure. The line being written is not enough; without "shown"
    nothing is sent and the card comes down."""
    from freefall.server import session

    if short_task:
        monkeypatch.setattr(session.Session, "_left", lambda self, started: 0.2)
    else:
        monkeypatch.setattr(session, "TRYON_SHOWN_S", 0.2)
    seen, cards, using = _run(monkeypatch, "try it on", silent=True)
    assert using.got is None
    assert [c["kind"] for c in cards] == ["tryon", "status"] and "nothing was sent" in cards[-1]["data"]["text"]


@pytest.mark.parametrize(
    "bad",
    [
        lambda studio, matte, category: Image.new("L", studio.size, 0),
        lambda studio, matte, category: Image.new("L", (1, 1), 255),
        lambda studio, matte, category: Image.new("RGB", studio.size, (255, 255, 255)),
        lambda studio, matte, category: "everything",
    ],
)
def test_a_map_that_maps_nothing_usable_is_refused_before_the_upload(monkeypatch, bad):
    seen, cards, using = _run(monkeypatch, "try it on", parse=bad)
    assert using.got is None and "cannot tell where the clothing is" in cards[-1]["data"]["text"]


def test_closing_the_sending_card_before_the_upload_sends_nothing(monkeypatch):
    from freefall.server.session import Session

    real = Session.label

    async def label(self, text):
        if text == "Trying on":
            cid = next(i for i, c in self.stage.cards.items())
            await self.stage.action(cid, "dismiss")
        return await real(self, text)

    monkeypatch.setattr(Session, "label", label)
    seen, cards, using = _run(monkeypatch, "try it on")
    assert using.got is None and [c["data"].get("sending") for c in cards] == [True]
    assert seen[-1]["data"]["state"] == "done"


def test_garment_pictures_come_only_from_allowed_hosts():
    other = Product(brand="X", name="Jacket", url="https://x.example/p", images=("https://evil.example/a.jpg",))
    with pytest.raises(TryOnError, match="could not be read"):
        asyncio.run(tryon.garment(other))


def test_clear_during_the_tryon_label_retires_the_confirmed_notice(monkeypatch):
    from freefall.server.session import Session

    real = Session.label

    async def label(self, text):
        if text == "Trying on":
            await self.stage.clear()
        return await real(self, text)

    monkeypatch.setattr(Session, "label", label)
    _, cards, using = _run(monkeypatch, "try it on")
    assert cards[0]["data"]["sending"] and using.got is None
