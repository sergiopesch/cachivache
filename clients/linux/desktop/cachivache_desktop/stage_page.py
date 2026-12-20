"""Pure helpers for the stage window: which local files the page may load and
what the page may send back. No GTK here, so they are tested offline."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple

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
_STATES = ("pending", "ready", "error")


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
    shown/painted/viewed/evicted {card, state, paint_seq}, card_action {card, action, paint_seq}.
    Only painted may carry frame timings or picture counts."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    kind = msg.get("type")
    if kind in ("loaded", "empty") and set(msg) == {"type"}:
        return msg
    if kind == "card_action" and set(msg) == {"type", "card", "action", "paint_seq"}:
        if type(msg["paint_seq"]) is not int or msg["paint_seq"] <= 0:
            return None
        if all(isinstance(msg[k], str) and _ID.fullmatch(msg[k]) for k in ("card", "action")):
            return msg
    if kind in ("shown", "painted", "viewed", "evicted"):
        fields = {"type", "card", "state", "paint_seq"}
        if kind == "painted" and msg.get("disclosed") is True:
            fields.add("disclosed")
        if kind == "painted" and ("first_us" in msg or "gap_us" in msg):
            for key in ("first_us", "gap_us"):
                if type(msg.get(key)) is not int or not 0 <= msg[key] <= 60_000_000:
                    return None
                fields.add(key)
        if kind == "painted" and "thumbnails" in msg:
            if type(msg["thumbnails"]) is not int or not 0 <= msg["thumbnails"] <= 12:
                return None
            fields.add("thumbnails")
            # The two extra counts travel together. Older pages only
            # report the first frame. No row can lose its picture between
            # samples without a new paint sequence.
            if "thumbnails_next" in msg and "thumbnails_expected" in msg:
                following, expected = msg["thumbnails_next"], msg["thumbnails_expected"]
                if type(following) is not int or type(expected) is not int:
                    return None
                if not msg["thumbnails"] <= following <= expected <= 12:
                    return None
                fields.update(("thumbnails_next", "thumbnails_expected"))
        if (
            set(msg) == fields
            and isinstance(msg["card"], str)
            and _ID.fullmatch(msg["card"])
            and msg["state"] in _STATES
            and type(msg["paint_seq"]) is int
            and msg["paint_seq"] > 0
        ):
            return msg
    return None


def receive_script(msg: dict, *, wait_for_map: bool = False) -> str:
    """JavaScript that hands one brain message to the page. JSON is a JS
    literal; the page renders text with textContent only."""
    args = json.dumps(msg, ensure_ascii=True) + (", true" if wait_for_map else "")
    return f"window.cachivacheStage && window.cachivacheStage.receive({args});"


class FrameTimes(NamedTuple):
    first_us: int
    gap_us: int


class _LiveCard(NamedTuple):
    first_seq: int
    paint_seq: int
    state: str
    working: bool
    accepted_us: int | None


class _Arrival(NamedTuple):
    paint_seq: int
    state: str
    received: float
    accepted: float | None
    picture_limit: int
    ack: str | None
    stream: str | None
    reveal_until: float | None
    reveal_stream: str | None


def _result_stream(msg: dict) -> str | None:
    """Only passive result updates may leave another window in front."""
    data = msg.get("data")
    if not isinstance(data, dict) or msg.get("actions") or msg["state"] == "error":
        return None
    kind = msg.get("kind")
    if kind == "products" and data.get("items"):
        return "products"
    if msg["state"] != "ready":
        return None  # only shop rows are visible while pending
    # Dry-run hints and ticks belong to the same hands-free session.
    # Still raise the stage for an armed shutter, completion or Stop.
    if kind == "camera" and data.get("saving") is False and data.get("phase") in ("waiting", "steady", "countdown"):
        return "camera"
    if kind == "answer" and data.get("text"):
        return "answer"
    if kind == "info" and data.get("variant") == "now_playing" and data.get("track"):
        return "now_playing"
    return None


class PageState:
    """What the stage window does, decided without GTK so it is tested offline.

    Each method returns effects in order, for the window to apply:
      ("run", msg)            hand a brain message to the page
      ("present",) ("hide",)  window visibility
      ("results",)           refresh the embedded indicator without revealing
      ("clear",)             remove the cards from WebKit
      ("page", bool)          page usable (renderer loaded) or gone: the app
                              starts or stops its link to the brain on this
      ("action", card, id)    a checked click to forward to the brain
      ("painted", card, state, seconds[, thumbnails[, next, expected]][, FrameTimes])
      ("disclosed", card, ack)   confirm only after checking the native window
      ("working_latency", seconds)  acceptance to paint, including delivery

    Only a matching "shown" from the page can present the window. The
    host hides it immediately on the last dismissal. The page still
    sends "empty" in DOM order if a dismissal overtakes an eviction.
    Neither direction waits on animation frames a hidden view may hold
    back. A disclosure also needs a matching paint report. The one-use
    acknowledgement stays in the host.
    """

    def __init__(self, clock, *, embedded=False):
        self.embedded = embedded
        self.clock = clock
        self.loaded = False
        self.pending: list[dict] = []
        self.paint_seq = 0
        self.latest_acceptance_us = -1
        # A painted slot stays live until dismissed or evicted. A late
        # eviction must never remove a replacement with the same ID.
        self.live: dict[str, _LiveCard] = {}
        # Only count results WebKit has accepted, once per live ID. Keep
        # recent read IDs (no payloads) across a mask or link replay.
        self.results: set[str] = set()
        self._viewed: dict[str, None] = {}
        self.arrived: dict[str, _Arrival] = {}
        # Between a mask and the next card nothing may show the window: a late
        # "shown" can only belong to a card from before the mask.
        self.masked = False
        self._presented_stream: tuple[str, str] | None = None
        # IDs awaiting the hub's dismissal after closing a card or the window.
        self.closing: set[str] = set()

    @property
    def unread(self) -> int:
        return len(self.results.difference(self._viewed))

    @property
    def pending_notice(self) -> int | None:
        """Only the latest embedded notice can still confirm a visible paint."""
        if self.embedded and any(a.paint_seq == self.paint_seq and a.ack for a in self.arrived.values()):
            return self.paint_seq
        return None

    def interrupt_notice(self, seq: int) -> None:
        """Retire only the interrupted confirmation. Still accept paint timing."""
        for cid, arrival in self.arrived.items():
            if arrival.paint_seq == seq:
                self.arrived[cid] = arrival._replace(ack=None)
                return

    def _retire_result(self, cid: str) -> list[tuple]:
        # WebKit evicts a notice just before reporting its replacement.
        # Keep the open view in place during that handover.
        self.results.remove(cid)
        if all(card.working for card in self.live.values()):
            return [("hide",)]
        return [("results",)]

    def close_window(self) -> list[tuple]:
        """Close the whole stage, including the rail. Hide before sending
        Dismiss so a queued paint cannot reopen it or confirm a provider."""
        cards = tuple(self.live)
        self.closing.update(cards)
        return self.mask() + [("clear",)] + [("action", cid, "dismiss") for cid in cards]

    def disconnected(self) -> list[tuple]:
        # No more replies from this link. The next connection replays
        # whatever the hub still has, possibly from a new brain.
        self.closing.clear()
        return self.mask() + ([("clear",)] if self.loaded else [])

    def mask(self) -> list[tuple]:
        """The brain is about to capture the screen: hide now, forget queued
        cards; the window then clears the page before it confirms."""
        self.masked = True
        self.pending.clear()
        self.arrived.clear()
        self.live.clear()
        self.results.clear()
        return [("hide",)]

    def from_brain(self, msg: dict) -> list[tuple]:
        if msg.get("type") == "card":
            cid = msg.get("id")
            if not isinstance(cid, str) or not _ID.fullmatch(cid) or msg.get("state") not in _STATES:
                return []
            if cid in self.closing:
                return []  # a refresh already on its way when the user closed the card
            self.masked = False
            # Two updates can share both id and state before the first paint.
            # Only the local page needs the sequence, never the stage hub.
            self.paint_seq += 1
            # A new slot (including replay or ID reuse) needs a first presentation.
            previous = self.live.get(cid)
            if previous is None:
                self._presented_stream = None
            first = previous.first_seq if previous else self.paint_seq
            msg = dict(msg, paint_seq=self.paint_seq)
            now = self.clock()
            accepted_us = None
            data = msg.get("data")
            # Only the newest card can confirm visibility. Keep the token
            # out of WebKit, even for unsupported or malformed requests.
            ack = None
            if isinstance(data, dict) and "ack" in data:
                data = msg["data"] = data.copy()
                token = data.pop("ack")
                if (
                    isinstance(token, str)
                    and _ID.fullmatch(token)
                    and msg["state"] == "ready"
                    and msg.get("private") is True
                    and "image" not in data
                ):
                    if (
                        msg.get("kind") == "tryon"
                        and data.get("sending") is True
                        and isinstance(data.get("provider"), str)
                        and data["provider"].strip()
                    ):
                        ack = token
                    elif msg.get("kind") == "camera" and data.get("phase") == "waiting" and data.get("saving") is False:
                        ack = token
            if isinstance(data, dict) and "accepted_mono_us" in data:
                # The brain and host share Linux's monotonic clock. Keep the
                # timestamp out of WebKit without modifying the original card.
                msg["data"] = data.copy()
                mark = msg["data"].pop("accepted_mono_us")
                if (
                    msg.get("kind") == "status"
                    and msg["state"] == "pending"
                    and data.get("variant") == "working"
                    and type(mark) is int
                    and 0 <= mark <= int(now * 1_000_000)
                ):
                    accepted_us = mark
            kind = msg.get("kind")
            working = kind == "status" and isinstance(data, dict) and data.get("variant") == "working"
            # The brain marks just the requested result. Never infer permission
            # from its contents, or let a repeated Working renew an old request.
            reveal = None
            if isinstance(data, dict) and "reveal_mono_us" in data:
                msg["data"] = msg["data"].copy()
                reveal = msg["data"].pop("reveal_mono_us")
            fresh = accepted_us is not None and accepted_us > self.latest_acceptance_us
            if fresh:
                self.latest_acceptance_us = accepted_us
                self._viewed.pop(cid, None)
            if self.embedded and not working and cid not in self._viewed:
                msg["track_view"] = True
            self.live[cid] = _LiveCard(first, self.paint_seq, msg["state"], working, accepted_us if fresh else None)
            reveal_until = None
            if (
                self.embedded
                and previous
                and type(reveal) is int
                and reveal == previous.accepted_us == self.latest_acceptance_us
                and msg["state"] != "error"
                and (
                    kind in ("answer", "products")
                    or kind == "info"
                    and isinstance(data, dict)
                    and data.get("variant") == "weather"
                    or msg.get("private") is True
                    and (kind in ("camera", "profile") or ack)
                )
            ):
                reveal_until = reveal / 1_000_000 + 30
            # WebKit may not have replied to the first chunk yet. Carry the
            # original deadline only across contiguous updates of that same
            # answer or list. A shown reply consumes it, even when expired.
            pending = self.arrived.get(cid)
            if (
                pending is not None
                and pending.reveal_until is not None
                and pending.paint_seq == self.paint_seq - 1
                and kind in ("answer", "products")
                and pending.reveal_stream == kind
                and isinstance(data, dict)
                and "reveal_mono_us" not in data
                and msg["state"] != "error"
                and not (pending.state == "ready" and msg["state"] == "pending")
            ):
                reveal_until = pending.reveal_until
            self.arrived[cid] = _Arrival(
                self.paint_seq,
                msg["state"],
                now,
                accepted=accepted_us / 1_000_000 if accepted_us is not None else None,
                ack=ack,
                stream=_result_stream(msg),
                reveal_until=reveal_until,
                reveal_stream=kind if kind in ("answer", "products") else None,
                picture_limit={"products": 12, "profile": 3, "tryon": 1}.get(kind, 0) if isinstance(kind, str) else 0,
            )
        elif msg.get("type") == "dismiss":
            cid = msg.get("id")
            if isinstance(cid, str):
                self._viewed.pop(cid, None)
            if isinstance(cid, str) and cid in self.closing:
                self.closing.remove(cid)
                return []  # the local slot was already cleared
            if isinstance(cid, str) and cid in self.live:
                del self.live[cid]
                self.arrived.pop(cid, None)
                if cid in self.results:
                    return [*self._retire_result(cid), ("run", msg)]
                if self.loaded and (not self.live or self.embedded and all(c.working for c in self.live.values())):
                    return [("hide",), ("run", msg)]
        if self.loaded:
            return [("run", msg)]
        self.pending.append(msg)
        return []

    def from_page(self, raw: str, *, mapped=False) -> list[tuple]:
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
            self._presented_stream = None
            return [("hide",)]
        if kind == "viewed":
            cid = msg["card"]
            live = self.live.get(cid)
            if (
                mapped
                and cid in self.results
                and cid not in self._viewed
                and live
                and not live.working
                and live.paint_seq == msg["paint_seq"]
                and live.state == msg["state"]
            ):
                self._viewed[cid] = None
                # One foreground slot and at most eight in the rail. Never
                # turn a still visible result unread when another arrives.
                if len(self._viewed) > 9:
                    for key in self._viewed:
                        if key not in self.results:
                            del self._viewed[key]
                            break
                return [("results",)]
            return []
        if kind == "evicted":
            cid = msg["card"]
            live = self.live.get(cid)
            if live and live.paint_seq == msg["paint_seq"] and live.state == msg["state"]:
                del self.live[cid]
                self.arrived.pop(cid, None)
                if cid in self.results:
                    return self._retire_result(cid)
                if self.embedded and all(c.working for c in self.live.values()):
                    return [("hide",)]
            return []
        if kind in ("shown", "painted"):
            arrival = self.arrived.get(msg["card"])
            if arrival is None or arrival.paint_seq != msg["paint_seq"] or arrival.state != msg["state"]:
                return []
            # A dismissal may have overtaken WebKit's reply, even if a
            # fresh card has since reused the ID. Keep the timer for paint.
            if kind == "shown":
                if self.masked:
                    return []
                if self.embedded:
                    if self.live[msg["card"]].working:
                        if msg["card"] in self.results:
                            return self._retire_result(msg["card"])
                        return [("hide",)] if all(c.working for c in self.live.values()) else []
                    self.results.add(msg["card"])
                    self.arrived[msg["card"]] = arrival._replace(reveal_until=None)
                    reveal = (
                        arrival.paint_seq == self.paint_seq
                        and arrival.reveal_until is not None
                        and self.clock() <= arrival.reveal_until
                    )
                    return [("present", reveal)]
                # GTK present also requests keyboard focus. Once the result is
                # visible, let updates paint without raising it.
                stream = (msg["card"], arrival.stream) if arrival.stream else None
                if stream and stream == self._presented_stream:
                    return []
                self._presented_stream = stream
                return [("present",)]
            # A slot can change kind. Check the current update before
            # consuming its timer, even when the reported count is zero.
            if "thumbnails" in msg and (
                not arrival.picture_limit or msg.get("thumbnails_expected", msg["thumbnails"]) > arrival.picture_limit
            ):
                return []
            del self.arrived[msg["card"]]
            now = self.clock()
            paint = ("painted", msg["card"], msg["state"], now - arrival.received)
            if "thumbnails" in msg:
                paint += (msg["thumbnails"],)
                if "thumbnails_next" in msg:
                    paint += (msg["thumbnails_next"], msg["thumbnails_expected"])
            if "first_us" in msg:
                paint += (FrameTimes(msg["first_us"], msg["gap_us"]),)
            effects = [paint]
            if arrival.ack and arrival.paint_seq == self.paint_seq and msg.get("disclosed") is True:
                effects.append(("disclosed", msg["card"], arrival.ack))
            if arrival.accepted is not None:
                effects.append(("working_latency", now - arrival.accepted))
            return effects
        cid, action = msg["card"], msg["action"]
        live = self.live.get(cid)
        if live is None or not live.first_seq <= msg["paint_seq"] <= live.paint_seq:
            return []  # removed or replayed while the click was in transit
        if action == "dismiss":
            # A stream can refresh faster than clicks arrive. Dismiss still
            # applies to the same uninterrupted card, even across updates.
            # The hub always offers Dismiss. Apply its normal removal now,
            # then ignore refreshes until the hub confirms it. Other actions
            # (including Undo) still wait for the brain to update the card.
            effects = self.from_brain({"type": "dismiss", "v": 1, "id": cid})
            self.closing.add(cid)
            return [*effects, ("action", cid, action)]
        # Undo and other actions belong to the exact update the user saw.
        if msg["paint_seq"] != live.paint_seq:
            return []
        return [("action", cid, action)]

    def gone(self) -> list[tuple]:
        """The web process died or the page started loading again."""
        was = self.loaded
        self.loaded = False
        self.closing.clear()
        self.pending.clear()
        self.arrived.clear()
        self.live.clear()
        self.results.clear()
        return [("hide",)] + ([("page", False)] if was else [])
