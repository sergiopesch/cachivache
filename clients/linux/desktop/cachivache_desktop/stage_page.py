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
    """A validated message from the page, or None. Kinds: loaded, empty,
    painted {card, state}, card_action {card, action}."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    kind = msg.get("type")
    if kind in ("loaded", "empty") and set(msg) == {"type"}:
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
