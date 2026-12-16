"""Pure helpers for the stage window: which local files the page may load and
what the page may send back. No GTK here, so they are tested offline."""

from __future__ import annotations

import json
import re
from pathlib import Path

SCHEME = "cachivache-stage"
START_URI = f"{SCHEME}://stage/index.html"
STAGE_DIR = Path(__file__).resolve().parent.parent / "stage"

# The only files the page can load: a fixed list, never a path from the page.
ASSETS = {
    "index.html": "text/html",
    "stage.js": "text/javascript",
    "stage.css": "text/css",
    "cards.js": "text/javascript",  # Codex's renderer (#185)
    "cards.css": "text/css",
}

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def asset(path: str, root: Path = STAGE_DIR) -> tuple[bytes, str] | None:
    """Bytes and MIME type for a request path like "/index.html", or None."""
    name = path.lstrip("/")
    mime = ASSETS.get(name)
    if mime is None:
        return None
    try:
        return (root / name).read_bytes(), mime
    except OSError:
        return None


def allowed_navigation(uri: str) -> bool:
    """The view may only ever show the stage page itself."""
    return uri == START_URI or uri.startswith(f"{SCHEME}://stage/")


def page_message(raw: str) -> dict | None:
    """A validated message from the page, or None. Kinds: loaded, shown,
    empty, painted {card, state}, card_action {card, action}."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    kind = msg.get("type")
    if kind in ("loaded", "empty", "shown") and set(msg) == {"type"}:
        return msg
    if kind == "card_action" and set(msg) == {"type", "card", "action"}:
        if all(isinstance(msg[k], str) and _ID.fullmatch(msg[k]) for k in ("card", "action")):
            return msg
    if kind == "painted" and set(msg) == {"type", "card", "state"}:
        if (
            isinstance(msg["card"], str)
            and _ID.fullmatch(msg["card"])
            and msg["state"] in ("pending", "ready", "error")
        ):
            return msg
    return None


def receive_script(msg: dict) -> str:
    """JavaScript that hands one brain message to the page. JSON is a JS
    literal; the page renders text with textContent only."""
    return "window.cachivacheStage && window.cachivacheStage.receive(" + json.dumps(msg, ensure_ascii=True) + ");"


class PageState:
    """What the stage window does, decided without GTK so it is tested offline.

    Each method returns effects in order, for the window to apply:
      ("run", msg)            hand a brain message to the page
      ("present",) ("hide",)  window visibility
      ("page", bool)          page usable (renderer loaded) or gone: the app
                              starts or stops its link to the brain on this
      ("action", card, id)    a checked click to forward to the brain
      ("painted", card, state, seconds)  card-to-paint time, for the speed log

    Visibility follows only the page's own ordered messages, sent right after
    each DOM change ("shown" after a card, "empty" after the last dismiss),
    so a late "empty" can never hide a newer card, nothing waits on animation
    frames a hidden view may hold back, and queued messages flushed on load
    do not show the window by themselves. "painted" is for timing only.
    """

    def __init__(self, clock):
        self.clock = clock
        self.loaded = False
        self.pending: list[dict] = []
        self.arrived: dict[str, float] = {}
        # Between a mask and the next card nothing may show the window: a late
        # "shown" can only belong to a card from before the mask.
        self.masked = False

    def mask(self) -> list[tuple]:
        """The brain is about to capture the screen: hide now, forget queued
        cards; the window then clears the page before it confirms."""
        self.masked = True
        self.pending.clear()
        self.arrived.clear()
        return [("hide",)]

    def from_brain(self, msg: dict) -> list[tuple]:
        if msg.get("type") == "card":
            self.masked = False
            self.arrived[str(msg.get("id", ""))] = self.clock()
        elif msg.get("type") == "dismiss":
            self.arrived.pop(str(msg.get("id", "")), None)
        if self.loaded:
            return [("run", msg)]
        self.pending.append(msg)
        return []

    def from_page(self, raw: str) -> list[tuple]:
        msg = page_message(raw)
        if msg is None:
            return []
        kind = msg["type"]
        if kind == "loaded":
            if self.loaded:
                return []
            self.loaded = True
            out = [("run", m) for m in self.pending]
            self.pending.clear()
            return out + [("page", True)]
        if not self.loaded:
            return []  # nothing counts before the page said it can render
        if kind == "empty":
            return [("hide",)]
        if kind == "shown":
            return [] if self.masked else [("present",)]
        if kind == "painted":
            t0 = self.arrived.pop(msg["card"], None)
            return [] if t0 is None else [("painted", msg["card"], msg["state"], self.clock() - t0)]
        return [("action", msg["card"], msg["action"])]

    def gone(self) -> list[tuple]:
        """The web process died or the page started loading again."""
        was = self.loaded
        self.loaded = False
        self.pending.clear()
        self.arrived.clear()
        return [("hide",)] + ([("page", False)] if was else [])
