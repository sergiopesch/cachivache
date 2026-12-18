"""Cards the brain builds for the stage window (ADR 0004, protocol/stage.v1.json).

Plain data only; the stage renders text with textContent. Sizes are capped
here so a long answer or web snippet can never exceed the stage line limit.
"""

from __future__ import annotations

import uuid

TITLE_MAX = 200
TEXT_MAX = 1200
SOURCES_MAX = 5


def card_id() -> str:
    return "c_" + uuid.uuid4().hex[:24]


def _cut(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def answer_card(request: str, outcome, cid: str | None = None) -> dict:
    """The answer tier's result (tools.answer.Outcome) as one answer card: the
    answer text first, then its sources. Web search summaries use this kind too,
    because the answer is the point and the results renderer shows only items."""
    sources = [
        {"title": _cut(r.title, TITLE_MAX), "url": r.url[:2000]}
        for r in (outcome.sources or [])[:SOURCES_MAX]
        if r.url.startswith(("https://", "http://"))
    ]
    return {
        "id": cid or card_id(),
        "kind": "answer",
        "state": "ready",
        "title": _cut(request, TITLE_MAX),
        "data": {"text": _cut(outcome.text, TEXT_MAX), "sources": sources},
        "actions": [],
        "private": False,
    }


WORKING_LABELS = ("working", "searching", "shopping", "weather")


def working_card(label: str, accepted_ms: float, cid: str | None = None, accepted_mono: float | None = None) -> dict:
    """Shown the moment a request is accepted, until its result replaces it
    under the same id (#436, #439). Carries nothing the user said: only a
    label from a closed list and how long after acceptance the brain
    published it (the stage adds its paint time for the 100 ms goal).
    accepted_mono: the acceptance point on this machine's monotonic clock
    (#478), sent as whole microseconds so a stage on the same machine can
    measure acceptance to paint with the socket and its own queue included.
    The hub sends it with the live card only, never on replay."""
    mark = {} if accepted_mono is None else {"accepted_mono_us": int(accepted_mono * 1_000_000)}
    return {
        "id": cid or "w_" + uuid.uuid4().hex[:24],
        "kind": "status",
        "state": "pending",
        "title": "",
        "data": {
            "variant": "working",
            "label": label if label in WORKING_LABELS else "working",
            "accepted_ms": max(0, round(accepted_ms)),
            **mark,
        },
        "actions": [],
        "private": False,
    }


# Public, short-lived cards. Never echo the transcript or provider diagnostics.
_NOTICE_PROMPTS = {
    "unclear": ("I didn't get that", "Please say one request."),
    "indirect": ("Question or command?", "Ask your question directly."),
    "follow_up": ("Missing context", "Ask the full question."),
    "no_model": ("Answers unavailable", "Ask the full question."),
    "no_response": ("No response", "Please try again."),
    "search_key": ("Cachivache keys", "Check your Brave Search key."),
    "search": ("Web search failed", "Try again later."),
    "shop": ("Shop search failed", "Try again later."),
}


def notice_card(code: str, message: str, cid: str | None = None) -> dict:
    """Show short recovery prompts for speech and search. Preserve other setup guidance."""
    title, message = _NOTICE_PROMPTS.get(code, ("Cachivache", message))
    return {
        "id": cid or card_id(),
        "kind": "status",
        "state": "error",
        "title": title,
        "data": {"variant": "notice", "text": _cut(message, 300)},
        "actions": [],
        "private": False,
    }


def _level(v: dict) -> str:
    return f"Muted ({v['percent']}%)" if v["muted"] else f"{v['percent']}%"


def _system_card(title: str, what: str, frm: str, to: str, text: str, undo: bool, cid: str | None) -> dict:
    return {
        "id": cid or card_id(),
        "kind": "system",
        "state": "ready",
        "title": _cut(title, TITLE_MAX),
        "data": {"what": what, "from": _cut(frm, 80), "to": _cut(to, 80), "text": _cut(text, TEXT_MAX)},
        "actions": [{"id": "undo", "label": "Undo"}] if undo else [],
        "private": False,
    }


def volume_card(before: dict, after: dict, cid: str | None = None, undo: bool = True) -> dict:
    """A volume change as a system card: from -> to, with Undo when it can
    honestly put back what the card shows (see undo_volume_lines)."""
    return _system_card("Volume", "Volume", _level(before), _level(after), f"Volume {_level(after)}", undo, cid)


def undo_volume_lines(before: dict, after: dict) -> list[str] | None:
    """The lines that put the volume back to `before`: [] when nothing
    changed, None when they cannot (a level above 100%, which lines never
    set: the card then offers no Undo rather than a different level)."""
    lines = []
    if before["percent"] != after["percent"]:
        if before["percent"] > 100:
            return None
        lines.append(f"volume {before['percent']}")
    if before["muted"] != after["muted"]:
        lines.append("volume mute" if before["muted"] else "volume unmute")
    return lines


def output_card(frm: str, to: str, cid: str | None = None) -> dict:
    """A switch of the sound output as a system card, with Undo (switch back)."""
    return _system_card("Sound output", "Sound output", frm, to, f"Sound on {to}", True, cid)


def undo_output_line(frm: str) -> str:
    """Switch back to the output by its full name, as the client reported it."""
    from ..commands import quote

    return f"volume output {quote(frm)}"


def bluetooth_card(op: str, device: str, cid: str | None = None) -> dict:
    """A Bluetooth connect or disconnect as a system card, with Undo. The
    device is in the title, which the stage always shows, so two cards for
    two headsets never look the same."""
    name = _cut(device, 80)
    done = "Connected" if op == "connect" else "Disconnected"
    was = "Disconnected" if op == "connect" else "Connected"
    return _system_card(f"Bluetooth · {name}", "Bluetooth", was, done, f"{done} {name}", True, cid)


def undo_bluetooth_line(op: str, device: str) -> str:
    """The line that reverses a Bluetooth change, for the same device name."""
    from ..commands import quote

    return f"bluetooth {'disconnect' if op == 'connect' else 'connect'} {quote(device)}"


def now_playing_card(track: dict, cid: str | None = None, artwork: str | None = None) -> dict:
    """What is playing, from the music app (`media now`): an info card with
    variant now_playing. data.text is the plain fallback for renderers that
    do not know the variant. {} means nothing is playing. The track's URLs
    stay in the brain (#261): the stage gets only the re-encoded artwork."""
    if not track:
        return {
            "id": cid or card_id(),
            "kind": "info",
            "state": "ready",
            "title": "Nothing playing",
            "data": {"variant": "now_playing", "text": "Spotify is not playing anything right now."},
            "actions": [],
            "private": True,
        }
    artists = ", ".join(track.get("artists") or [])
    line = " · ".join(x for x in (artists, track.get("album") or "") if x)
    data = {
        "variant": "now_playing",
        "track": _cut(track["title"], TITLE_MAX),
        "artists": list(track.get("artists") or []),
        "album": _cut(track.get("album") or "", TITLE_MAX),
        "status": track.get("status") or "",
        "source": "Spotify",
        "text": _cut(line or track["title"], TEXT_MAX),
    }
    if artwork:  # the brain's own re-encoded JPEG (tools/cover.py), never a remote URL
        data["artwork"] = artwork
    return {
        "id": cid or card_id(),
        "kind": "info",
        "state": "ready",
        "title": _cut(track["title"], TITLE_MAX),
        "data": data,
        "actions": [],
        # What someone listens to is personal: kept out of hosted captures
        # and out of the window's spoken status line.
        "private": True,
    }


_POSE_NAMES = {"front": "Front", "side": "Side", "back": "Back"}


def camera_card(view, cid: str | None = None) -> dict:
    """The hands-free capture's state (studio.capture.View) as a camera card.

    Data only: which pose, the hint or the countdown, and whether photos are
    being saved. The live preview never travels in a card. Private, so it is
    masked like everything else before a hosted screen capture."""
    if view.phase == "done":
        title = "Photos taken" if view.armed else "Dry run: no photo saved"
    elif view.phase == "stopped":
        title = "Capture stopped"
    else:
        title = f"{_POSE_NAMES.get(view.pose, 'Pose')} · {view.step} of {view.of}"
    data = {
        "phase": view.phase,
        "pose": view.pose,
        "step": view.step,
        "of": view.of,
        "hint": _cut(view.hint, 80),
        "countdown": view.countdown,
        "saving": view.armed,
        # Plain line for the generic template until Codex's camera look lands (#261).
        "text": str(view.countdown) if view.phase == "countdown" else _cut(view.hint, 80),
    }
    return {
        "id": cid or card_id(),
        "kind": "camera",
        "state": "ready",
        "title": title,
        "data": data,
        "actions": [],
        "private": True,
    }


STUDIO_SIDE = 720  # long side of a studio picture on the card
STUDIO_BYTES = 96 * 1024  # per picture: three fit well inside one stage line


def _picture(image, side: int = STUDIO_SIDE, limit: int = STUDIO_BYTES) -> dict | None:
    """A display copy of ``image`` (a PIL image) as a baseline JPEG data URL.
    The copy is only for the card; the photo itself is never touched."""
    import base64
    from io import BytesIO

    view = image.convert("RGB")
    view.thumbnail((side, side))
    for quality in (90, 82, 70, 55):
        out = BytesIO()
        view.save(out, "JPEG", quality=quality, progressive=False)
        if out.tell() <= limit:
            return {
                "image": "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii"),
                "width": view.width,
                "height": view.height,
            }
    return None


def studio_card(photos, cid: str | None = None, *, saved: bool = False) -> dict:
    """The photos of one capture (studio.shoot.Photo), cut out on white, as a
    profile card. Each picture is a small display copy made here; where the
    matte is solid its pixels came straight from the camera frame
    (``unaltered`` repeats the check's result). ``saved`` is True only when
    the profile store confirmed it wrote them: an armed shutter alone
    (``Photo.save``) is permission to keep a photo, not a record of it.
    Private, like the camera card."""
    shown = []
    for p in photos:
        pic = _picture(p.studio)
        if pic is None:
            continue
        shown.append(
            {
                "pose": p.pose,
                **pic,
                "unaltered": bool(p.check.ok),
                "edge": round(p.check.edge / max(1, p.check.solid + p.check.edge), 4),
            }
        )
    armed = bool(photos) and all(p.save for p in photos)
    saved = bool(saved) and armed and len(shown) == len(photos)
    n = len(shown)
    note = "saved" if saved else "not saved" if armed else "dry run, nothing saved"
    return {
        "id": cid or card_id(),
        "kind": "profile",
        "state": "ready" if shown else "error",
        "title": "Studio view",
        "data": {
            "photos": shown,
            "saved": saved,
            "dry_run": not armed,
            "text": f"{n} photo{'' if n == 1 else 's'} on white · {note}",
        },
        "actions": [],
        "private": True,
    }


TRYON_SIDE = 1024
TRYON_BYTES = 256 * 1024
_PROVIDERS = {"fashn": "FASHN", "openai": "OpenAI"}


def provider_name(key: str) -> str:
    return _PROVIDERS.get(key, "a hosted model")


def tryon_sending_card(product, provider: str, cid: str | None = None, ack: str | None = None) -> dict:
    """Shown before his photo leaves the machine: which provider it goes to
    and for which item. ``ack`` asks the window to answer "shown" once it
    has painted this card (protocol/stage.v1.json), and nothing is sent
    until it does. The try-on replaces the card."""
    by = provider_name(provider)
    card = {
        "id": cid or card_id(),
        "kind": "tryon",
        "state": "ready",
        "title": _cut(product.name, TITLE_MAX),
        "data": {
            "sending": True,
            "brand": _cut(product.brand, 40),
            "name": _cut(product.name, 120),
            "provider": by,
            "text": f"Sending your photo and this item's picture to {by} for the try-on…",
        },
        "actions": [],
        "private": True,
    }
    if ack:
        card["data"]["ack"] = ack
    return card


def tryon_card(product, worn, cid: str | None = None) -> dict:
    """A try-on (tryon.run.Worn) of a shop product as a tryon card: the photo
    with the item on, what the item is, who generated the clothing and how
    much of the picture that is. Everything outside that share is the photo's
    own pixels (tryon/back.py checked it). Private."""
    pic = _picture(worn.image, TRYON_SIDE, TRYON_BYTES)
    share = round(worn.kept.share, 4)
    by = provider_name(worn.provider)
    return {
        "id": cid or card_id(),
        "kind": "tryon",
        "state": "ready" if pic else "error",
        "title": _cut(product.name, TITLE_MAX),
        "data": {
            **(pic or {}),
            "brand": _cut(product.brand, 40),
            "name": _cut(product.name, 120),
            "price": _money(product.price, product.currency),
            "url": product.url[:2000],
            "provider": by,
            "generated": share,
            "unaltered": bool(worn.kept.ok),
            "text": f"Clothing generated by {by} · {share:.0%} of the picture · the rest is your photo",
        },
        "actions": [],
        "private": True,
    }


ITEMS_MAX = 12


def _money(price, currency) -> str:
    if price is None:
        return ""
    sym = {"GBP": "£", "EUR": "€", "USD": "$"}.get(currency or "", "")
    return f"{sym}{price:,.2f}" if sym else f"{price:,.2f} {currency or ''}".strip()


def products_card(query: str, products, state: str = "ready", cid: str | None = None, thumbs=None) -> dict:
    """Shop products (shop.record.Product) as one products card, best first.

    ``image`` is the shop's URL, inert data: the stage never loads a remote
    image itself. ``thumb`` (from ``thumbs``: product url -> data URL made by
    shop.thumbs) is the only picture an item may show."""
    thumbs = thumbs or {}
    items = [
        {
            "brand": _cut(p.brand, 40),
            "name": _cut(p.name, 120),
            "price": _money(p.price, p.currency),
            "url": p.url[:2000],
            "image": p.images[0] if p.images else None,
            **({"thumb": thumbs[p.url]} if p.url in thumbs else {}),
            "in_stock": p.in_stock,
            # In stock where the source says so; else the sizes the shop lists
            # (the product-data API gives no stock per size).
            "sizes": list((p.sizes_in_stock or p.sizes)[:12]),
        }
        for p in list(products)[:ITEMS_MAX]
    ]
    brands = ", ".join(dict.fromkeys(i["brand"] for i in items))
    text = f"{len(items)} from {brands}" if items else ("Looking…" if state == "pending" else "Nothing found")
    return {
        "id": cid or card_id(),
        "kind": "products",
        "state": state,
        "title": _cut(query, TITLE_MAX),
        "data": {"items": items, "text": text},
        "actions": [],
        "private": False,
    }


_WHEN_TITLE = {"": "", "today": "today", "tonight": "tonight", "tomorrow": "tomorrow", "this weekend": "this weekend"}


def weather_card(fc, cid: str | None = None) -> dict:
    """A forecast (tools.weather.Forecast) as the info card's weather variant:
    only the asked place and day, the temperature, a few words, the next hours."""
    when = fc.when
    title = f"{fc.place} {when}".strip() if when else fc.place
    if when in ("tomorrow", "mañana"):
        text = f"{fc.place} {when}: {fc.summary}, high {fc.temp_c}°C"
    else:
        text = f"{fc.place}: {fc.temp_c}°C, {fc.summary.lower()}"
    return {
        "id": cid or card_id(),
        "kind": "info",
        "state": "ready",
        "title": _cut(title, TITLE_MAX),
        "data": {
            "variant": "weather",
            "place": _cut(fc.place, 80),
            "now": {"temp_c": fc.temp_c, "summary": _cut(fc.summary, 80), "icon": fc.icon},
            "hours": [dict(h) for h in fc.hours[:6]],
            "text": _cut(text, 200),
        },
        "actions": [],
        "private": False,
    }
