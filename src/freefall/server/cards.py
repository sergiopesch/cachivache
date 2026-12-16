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


def _level(v: dict) -> str:
    return f"Muted ({v['percent']}%)" if v["muted"] else f"{v['percent']}%"


def volume_card(before: dict, after: dict, cid: str | None = None) -> dict:
    """A volume change as a system card: from -> to, with Undo."""
    return {
        "id": cid or card_id(),
        "kind": "system",
        "state": "ready",
        "title": "Volume",
        "data": {"what": "Volume", "from": _level(before), "to": _level(after), "text": f"Volume {_level(after)}"},
        "actions": [{"id": "undo", "label": "Undo"}],
        "private": False,
    }


def undo_volume_lines(before: dict, after: dict) -> list[str]:
    """The lines that put the volume back to `before`."""
    lines = [f"volume {min(before['percent'], 100)}"] if before["percent"] != after["percent"] else []
    if before["muted"] != after["muted"]:
        lines.append("volume mute" if before["muted"] else "volume unmute")
    return lines


def bluetooth_card(op: str, device: str, cid: str | None = None) -> dict:
    """A Bluetooth connect or disconnect as a system card, with Undo."""
    name = _cut(device, 80)
    done = "Connected" if op == "connect" else "Disconnected"
    return {
        "id": cid or card_id(),
        "kind": "system",
        "state": "ready",
        "title": "Bluetooth",
        "data": {
            "what": "Bluetooth",
            "from": "Disconnected" if op == "connect" else "Connected",
            "to": done,
            "text": f"{done} {name}",
        },
        "actions": [{"id": "undo", "label": "Undo"}],
        "private": False,
    }


def undo_bluetooth_line(op: str, device: str) -> str:
    """The line that reverses a Bluetooth change, for the same device name."""
    from ..commands import quote

    return f"bluetooth {'disconnect' if op == 'connect' else 'connect'} {quote(device)}"
