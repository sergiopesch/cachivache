"""Stage hub: cards for the cachivache stage window (ADR 0004, protocol/stage.v1.json).

The brain never sends HTML or pixels to the stage, only typed cards. The one
exception is the private info/now_playing card's `artwork`: a JPEG data URL
the brain fetched from Spotify's image host and re-encoded itself (at most
320 x 320 and 96 KiB, tools/cover.py); never a remote URL. The stage
connects over an owner-only Unix socket next to the control socket; every
connection must come from this user (SO_PEERCRED) and present the per-launch
token the desktop app wrote to a 0600 file (FREEFALL_STAGE_TOKEN_FILE). Only
sessions that presented the same token in their WebSocket handshake publish.

Card actions come back on the stage socket. The hub accepts one only for a live
card and an action that card offered, and routes it to the session that
published the card. Undo and dismiss belong to the card, not the session: the
hub keeps the undo callable with the card and runs it on whichever of this
launch's client sessions is live when Undo is clicked (the voice client's
request session may be long gone). With no live client, Undo is refused and
stays offered; an Undo that fails is offered again. Nothing here logs card
content.
"""

from __future__ import annotations

import asyncio
from collections import deque
import hmac
import json
import math
import os
import re
import socket
import stat
import struct
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

TOKEN_ENV = "FREEFALL_STAGE_TOKEN_FILE"
LAUNCH_HEADER = "X-Cachivache-Launch"
MAX_LINE = 1 << 20
HELLO_TIMEOUT_S = 5.0
SEND_TIMEOUT_S = 2.0
MASK_TIMEOUT_S = 1.0  # a stage must confirm it hid its cards within this

KINDS = frozenset(
    {
        "status",
        "answer",
        "results",
        "info",
        "system",
        "confirm",
        "did_you_mean",
        "camera",
        "profile",
        "products",
        "outfit",
        "tryon",
        "avatar3d",
        "compare",
    }
)
STATES = frozenset({"pending", "ready", "error"})
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TOKEN = re.compile(r"[0-9a-f]{64}")
_CARD_KEYS = frozenset({"id", "kind", "state", "title", "data", "actions", "private", "revision"})
_REQUIRED = frozenset({"id", "kind", "state", "title", "data", "actions", "private"})
# Marks that belong to the live send only, never to a replay (#478, #720).
_LIVE_ONLY = frozenset({"accepted_mono_us", "reveal_mono_us", "ack"})

ActionHandler = Callable[[str], Awaitable[None]]
NoticeCheck = Callable[[], bool]
NoticeCheckFactory = Callable[[str, str, str, float], NoticeCheck | None]


def log(line: str) -> None:
    print(f"[stage] {line}", file=sys.stderr, flush=True)


def _is_id(value) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def card_message(card: dict) -> dict:
    """Validate a card from the brain and return its wire form. Raises ValueError."""
    if not isinstance(card, dict):
        raise ValueError("card must be an object")
    keys = set(card)
    if not _REQUIRED <= keys or not keys <= _CARD_KEYS:
        raise ValueError("card fields")
    if not _is_id(card["id"]):
        raise ValueError("card id")
    if card["kind"] not in KINDS or card["state"] not in STATES:
        raise ValueError("card kind or state")
    if not isinstance(card["title"], str) or len(card["title"]) > 200:
        raise ValueError("card title")
    if not isinstance(card["data"], dict) or not isinstance(card["private"], bool):
        raise ValueError("card data or private")
    actions = card["actions"]
    if not isinstance(actions, list) or len(actions) > 6:
        raise ValueError("card actions")
    for a in actions:
        if (
            not isinstance(a, dict)
            or set(a) != {"id", "label"}
            or not _is_id(a["id"])
            or not isinstance(a["label"], str)
            or not 1 <= len(a["label"]) <= 40
        ):
            raise ValueError("card action")
    if "revision" in card and (not isinstance(card["revision"], str) or len(card["revision"]) > 64):
        raise ValueError("card revision")
    msg = {"type": "card", "v": 1, **card}
    line = json.dumps(msg, allow_nan=False, separators=(",", ":"))
    if len(line.encode()) >= MAX_LINE:
        raise ValueError("card too large")
    return msg


def read_token(path: str | os.PathLike | None) -> str | None:
    """The per-launch token, or None when the file is missing, not ours, readable
    by others, or malformed. The stage stays off rather than run unauthenticated."""
    if not path:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        log("token file unavailable: stage off")
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            log("token file must be a private regular file of this user: stage off")
            return None
        token = os.read(fd, 256).decode("ascii", "replace").strip()
    finally:
        os.close(fd)
    if _TOKEN.fullmatch(token) is None:
        log("token file malformed: stage off")
        return None
    return token


def peer_uid(sock) -> int | None:
    """User id of the process at the other end of a Unix socket (Linux SO_PEERCRED)."""
    if sock is None or not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    except OSError:
        return None
    _pid, uid, _gid = struct.unpack("3i", raw)
    return uid


class CaptureRefused(Exception):
    """No screen capture while stage cards might be in it. `cause` says why,
    for the user's message: "stage" (a window did not confirm it hid its
    cards), "client" (the client cannot prove a frame was taken after) or
    "frame" (no frame taken after the cards were hidden arrived in time)."""

    def __init__(self, reason: str, cause: str = "stage"):
        super().__init__(reason)
        self.cause = cause


# Kinds the stage shows one of at a time: a new answer replaces the last one,
# so answers never pile up nor all come back after every capture.
SINGLE_KINDS = frozenset({"answer", "system"})
# Info variants shown once: a new one replaces the last, whoever published it.
SINGLE_VARIANTS = frozenset({"now_playing"})


def _single_key(msg: dict):
    if msg.get("kind") in SINGLE_KINDS:
        return (msg["kind"], None)
    data = msg.get("data")
    # A v1 card from another publisher may carry any JSON here: only a string
    # variant can name a single card (a list or object is unhashable).
    variant = data.get("variant") if isinstance(data, dict) else None
    if msg.get("kind") == "info" and isinstance(variant, str) and variant in SINGLE_VARIANTS:
        return ("info", variant)
    return None


@dataclass
class _Notice:
    ack: str
    seen: asyncio.Future
    launcher_deadline: float | None
    recipients: set[_Stage] = field(default_factory=set)
    confirmed_by: _Stage | None = None
    check: NoticeCheck | None = None


@dataclass
class _Live:
    msg: dict
    offered: frozenset
    owner: object | None
    on_action: ActionHandler | None
    # Undo(session) starts the undo as that session's job and returns it.
    undo: Callable[[object], Awaitable[asyncio.Task]] | None
    card_undo: bool = False  # Undo is the card's own: once claimed it is gone
    # Called (never awaited) after the user closed this card with Dismiss;
    # not when the brain takes it down or replaces it.
    on_dismiss: Callable[[], None] | None = None
    notice: _Notice | None = None


@dataclass(eq=False)
class _Stage:
    writer: asyncio.StreamWriter
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    acks: dict = field(default_factory=dict)  # mask seq -> future set on "masked"


class StageHub:
    """A local launcher can reserve a required check by card id, kind and ack.

    The factory runs synchronously under the publication lock. It must not
    block. The launcher retains responsibility for cleanup on every exit,
    including updates that never reach job start.
    """

    def __init__(
        self,
        token: str | None,
        *,
        require_notice_check: bool = False,
        notice_check_factory: NoticeCheckFactory | None = None,
    ):
        self.token = token
        self._notice_check_factory = notice_check_factory
        self._require_notice_check = require_notice_check or notice_check_factory is not None
        self.cards: dict[str, _Live] = {}
        self.closed: deque[str] = deque(maxlen=64)  # recently dismissed or replaced card ids
        self.stages: set[_Stage] = set()
        # This launch's client sessions (token checked), oldest first: Undo
        # runs on the newest one that can act.
        self.clients: list = []
        self._reports: set[asyncio.Task] = set()  # undo outcomes being reported
        self._timers: set[asyncio.Task] = set()  # notices leaving by themselves
        self.uid = os.getuid() if hasattr(os, "getuid") else None
        self.peer_uid = peer_uid
        # Orders card changes against a stage's replay-then-subscribe, so a
        # stage never misses a change made while it was catching up.
        self._order = asyncio.Lock()
        self.decorating: asyncio.Task | None = None  # the newest late card update (a cover)
        self.filling: asyncio.Task | None = None  # reads the track for a Playing card (session._fill_playing)
        self._shown: dict[tuple[str, str], _Notice] = {}  # (card, ack) -> pending publication
        self._masks = 0  # screen captures in progress: cards are kept but not shown
        self._mask_seq = 0
        # Answers being put on screen (card or notification fallback): a
        # capture waits for them, and they wait for a capture to end.
        self._showing = 0
        self._changed = asyncio.Event()
        # A stage was dropped without confirming it hid its cards: its window
        # may still show them, so no capture until a stage confirms a mask.
        self.suspect = False
        # (monotonic time, question) last answered for this launch, so a
        # spoken follow-up in the next utterance's session has its context.
        self.last_question: tuple[float, str] | None = None
        # This launch's newest studio photos (studio.shoot.Photo) and the
        # products of its newest shop card, in card order, so "try on the
        # first one" has both. Memory only: gone when the app quits.
        self.photos: list = []
        self.products: list = []

    @property
    def enabled(self) -> bool:
        return self.token is not None

    def is_publisher(self, presented) -> bool:
        """True only for a handshake that carried this launch's token."""
        return (
            self.token is not None
            and isinstance(presented, str)
            and hmac.compare_digest(presented.encode(), self.token.encode())
        )

    # Brain side

    async def publish(
        self,
        card: dict,
        *,
        owner,
        on_action: ActionHandler | None = None,
        undo=None,
        keep_undelivered=True,
        replace_only=False,
        on_dismiss=None,
    ) -> int:
        """Show or update a card. A card id belongs to the owner that first published it.
        Returns how many connected stages received it now (0: nobody saw it yet,
        so the caller should fall back). An undelivered card still replays to a
        stage that connects later, unless keep_undelivered is False: then it is
        dropped under the same lock, so a caller that fell back to a notification
        never sees it again as a late duplicate card. replace_only: update the
        card only if it is still up (not dismissed or replaced); otherwise 0."""
        msg = card_message(card)
        offered = frozenset(a["id"] for a in msg["actions"]) | {"dismiss"}
        if undo is not None and "undo" not in offered:
            raise ValueError("an undo handler needs an undo action")
        async with self._order:
            old = self.cards.get(msg["id"])
            if old is not None and old.owner is not owner:
                raise ValueError("card id owned by another publisher")
            if replace_only and old is None:
                return 0
            self._remove_locked(msg["id"])
            key = _single_key(msg)
            if key is not None:
                for cid in [c for c, live in self.cards.items() if _single_key(live.msg) == key]:
                    await self._dismiss_locked(cid)
            # The acceptance mark is for the first paint only (#478): a stage
            # that connects later, or cards coming back after a screen
            # capture, must not count as one. Stored without it before the
            # send, so a publish cancelled mid-send leaves no mark behind.
            kept = msg
            if _LIVE_ONLY & msg["data"].keys():
                kept = dict(msg, data={k: v for k, v in msg["data"].items() if k not in _LIVE_ONLY})
            self.cards[msg["id"]] = _Live(
                kept, offered, owner, on_action, undo, card_undo=undo is not None, on_dismiss=on_dismiss
            )
            # Bind the waiter once, before the first socket write. A replacement
            # under the same id cannot inherit it, even if it repeats the ack.
            ack = msg["data"].get("ack")
            if _is_id(ack):
                notice = self._shown.pop((msg["id"], ack), None)
                if notice is not None and not notice.seen.done():
                    self.cards[msg["id"]].notice = notice
                    deadline = notice.launcher_deadline
                    if (
                        self._notice_check_factory is not None
                        and deadline is not None
                        and math.isfinite(deadline)
                        and time.monotonic() < deadline
                    ):
                        # Only the local launcher can supply a check. Reserve it
                        # before any stage can reply, without forwarding card data.
                        try:
                            notice.check = self._notice_check_factory(msg["id"], msg["kind"], ack, deadline)
                        except Exception:
                            # Still show the disclosure. The job must fail closed.
                            notice.check = None
            delivered = await self._broadcast(msg)
            if not delivered and not keep_undelivered:
                self._remove_locked(msg["id"])
            return delivered

    def expect_shown(self, card_id: str, ack: str, *, launcher_deadline: float | None = None) -> asyncio.Future:
        """A future set when a stage window says it painted the card that
        carries ``data.ack == ack`` (the "shown" message). Ask before
        publishing the card. True means a window reported a paint. Removing
        or replacing the card before that reply resolves the wait with False.
        Stages that predate "shown" never answer, so the caller must still
        give up after a timeout and treat that as unseen. A supervised
        publication needs a local time.monotonic() deadline to reserve
        its check. Never read it from the card or the stage reply."""
        if not _is_id(card_id) or not _is_id(ack):
            raise ValueError("card id or ack")
        fut = asyncio.get_running_loop().create_future()
        key = (card_id, ack)
        notice = _Notice(ack, fut, launcher_deadline)
        self._shown[key] = notice
        fut.add_done_callback(lambda _: self._shown.pop(key, None) if self._shown.get(key) is notice else None)
        return fut

    def _note_shown(self, stage: _Stage, card_id, ack) -> None:
        live = self.cards.get(card_id) if _is_id(card_id) else None
        notice = live.notice if live else None
        if notice is None or notice.ack != ack or notice.seen.done():
            return
        if self._masks or stage not in self.stages or stage not in notice.recipients:
            return
        notice.confirmed_by = stage
        notice.seen.set_result(True)

    def bind_notice_check(self, card_id: str, seen: asyncio.Future, check: NoticeCheck) -> bool:
        """Attach one trusted, synchronous check to this exact publication.

        Called locally on the hub loop, never by a stage socket message.
        The launcher owns the evidence and its cleanup. Only the final
        nonblocking read belongs here, after any asynchronous peer checks.
        A hub using a publication factory never accepts a later override,
        including when the factory could not reserve a check.
        """
        if self._notice_check_factory is not None:
            return False
        live = self.cards.get(card_id)
        notice = live.notice if live else None
        if (
            notice is None
            or notice.seen is not seen
            or notice.check is not None
            or seen.cancelled()
            or not callable(check)
        ):
            return False
        notice.check = check
        return True

    def _notice_visible(self, notice: _Notice, deadline: float) -> bool:
        if notice.check is None:
            return not self._require_notice_check
        try:
            # A positive read cannot extend the original paint deadline.
            return (
                notice.check() is True
                and asyncio.get_running_loop().time() < deadline
                and (notice.launcher_deadline is None or time.monotonic() < notice.launcher_deadline)
            )
        except Exception:
            return False

    async def take_shown(self, card_id: str, seen: asyncio.Future, deadline: float) -> bool:
        """Spend the confirmation at job start, after the session label went out."""
        async with self._order:
            live = self.cards.get(card_id)
            notice = live.notice if live else None
            if live is None or notice is None or notice.seen is not seen:
                return False
            live.notice = None
            stage = notice.confirmed_by
            if (
                stage is not None
                and stage in self.stages
                and stage in notice.recipients
                and not stage.writer.is_closing()
                and not self._masks
                and asyncio.get_running_loop().time() < deadline
                and self._notice_visible(notice, deadline)
            ):
                return True
            # Only retire this exact abandoned update, never its replacement.
            await self._dismiss_locked(card_id)
            return False

    @property
    def masked_now(self) -> bool:
        """A screen capture holds the stage empty right now."""
        return self._masks > 0

    def is_working(self, card_id: str) -> bool:
        """The card under this id is still a request's "working" card (no
        result has replaced it)."""
        live = self.cards.get(card_id)
        return live is not None and live.msg.get("data", {}).get("variant") == "working"

    async def dismiss(self, card_id: str, *, notice: asyncio.Future | None = None) -> bool:
        """Return whether this call took down the requested card."""
        async with self._order:
            if notice is not None:
                # An expired wait must not take down a newer card with the same id.
                live = self.cards.get(card_id)
                if not live or not live.notice or live.notice.seen is not notice:
                    return False
            return await self._dismiss_locked(card_id)

    async def clear(self) -> None:
        """Take every card down: a new request starts on an empty stage
        (Sergio, 17 Dec: show only what he just asked for, never the history).
        Their Undo goes with them, and nothing replays to a later window."""
        async with self._order:
            for cid in list(self.cards):
                await self._dismiss_locked(cid)

    def dismiss_later(self, card_id: str, after: float) -> None:
        """Take a card down by itself after `after` seconds (a notice). The
        hub owns the timer: the session that showed it may be long closed."""

        async def run():
            await asyncio.sleep(after)
            await self.dismiss(card_id)

        task = asyncio.create_task(run())
        self._timers.add(task)
        task.add_done_callback(self._timers.discard)

    @asynccontextmanager
    async def masked(self, timeout: float = MASK_TIMEOUT_S):
        """Hold the stage empty for a screen capture (ADR 0003 masking).

        Every connected stage is asked to hide its window and clear its page; the block runs only once each one answered
        "masked" in time. A stage that does not is dropped and CaptureRefused
        is raised, so a capture never runs while a card may still be on screen.
        Until the block ends no card is shown or replayed; live cards (and
        their Undo) stay in the hub and are shown again when it ends. A card
        published meanwhile counts as not delivered."""
        waits = {}
        seq = None
        counted = False
        try:
            while True:
                async with self._order:
                    if not self._showing:
                        # Counted first and undone in finally, even if a Stop
                        # or the task deadline cancels the broadcast itself.
                        self._masks += 1
                        # Replaying after a mask cannot revive a queued reply
                        # or a confirmation already waiting for its job.
                        for live in self.cards.values():
                            if live.notice is not None:
                                live.notice.recipients.clear()
                        counted = True
                        break
                    self._changed.clear()
                await self._changed.wait()  # an answer is going on screen first
            async with self._order:
                self._mask_seq += 1
                seq = self._mask_seq
                loop = asyncio.get_running_loop()
                for stage in list(self.stages):
                    waits[stage] = stage.acks[seq] = loop.create_future()
                await self._broadcast({"type": "mask", "v": 1, "seq": seq})
            if waits:
                await asyncio.wait(list(waits.values()), timeout=timeout)
            late = [stage for stage, fut in waits.items() if not fut.done()]
            if late:
                for stage in late:
                    self._drop(stage)
                log(f"refused a screen capture: {len(late)} stage(s) did not hide their cards")
                raise CaptureRefused("the stage window did not confirm it hid its cards")
            if waits:
                self.suspect = False  # a stage window confirmed it is empty
            elif self.suspect:
                log("refused a screen capture: a stage window was lost before it hid its cards")
                raise CaptureRefused("a stage window was lost before it confirmed it hid its cards")
            yield len(waits)  # stages that hid their cards (0: none connected)
        finally:
            for stage, fut in waits.items():
                stage.acks.pop(seq, None)
                fut.cancel()
            if counted:
                self._masks -= 1  # before any await: a cancel here cannot leak it
                self._changed.set()
            if not self._masks:
                async with self._order:
                    if not self._masks:
                        # Capture over: live cards (and their Undo) come back.
                        for live in list(self.cards.values()):
                            await self._broadcast(live.msg)

    @asynccontextmanager
    async def showing(self):
        """Put an answer on screen (a card, or its notification fallback) only
        while no capture runs: waits for every mask to end, and a capture that
        starts meanwhile waits for the block to finish."""
        counted = False
        try:
            while True:
                async with self._order:
                    if not self._masks:
                        self._showing += 1
                        counted = True
                        break
                    self._changed.clear()
                await self._changed.wait()
            yield
        finally:
            if counted:
                self._showing -= 1
                self._changed.set()

    def _drop(self, stage: _Stage) -> None:
        """Drop a stage that failed to take a message or confirm a mask. Its
        window may be stalled with cards on it: captures stay refused until a
        stage confirms a mask."""
        self.stages.discard(stage)
        stage.writer.close()
        self.suspect = True

    async def dismiss_revisions_except(self, current: str | None) -> None:
        """Drop every profile-derived card built for another profile revision.
        Decided and removed under one lock, so a card just replaced with the
        current revision is never dismissed."""
        async with self._order:
            stale = [
                cid for cid, live in self.cards.items() if "revision" in live.msg and live.msg["revision"] != current
            ]
            for cid in stale:
                await self._dismiss_locked(cid)

    async def dismiss_where(self, test) -> None:
        """Dismiss every card whose message passes `test`."""
        async with self._order:
            for cid in [c for c, live in self.cards.items() if test(live.msg)]:
                await self._dismiss_locked(cid)

    def _remove_locked(self, card_id: str) -> bool:
        live = self.cards.pop(card_id, None)
        if live is None:
            return False
        # No stage can confirm this update now. Wake only its own waiter,
        # without signalling a user click or cancelling the session task.
        if live.notice is not None and not live.notice.seen.done():
            live.notice.seen.set_result(False)
        return True

    async def _dismiss_locked(self, card_id: str) -> bool:
        if not self._remove_locked(card_id):
            return False
        # Taken down on purpose (Dismiss, a newer answer, the brain): not
        # a card that was dropped because no window took it.
        self.closed.append(card_id)
        await self._broadcast({"type": "dismiss", "id": card_id})
        return True

    def was_closed(self, card_id: str) -> bool:
        """The card was dismissed or replaced, as opposed to never delivered."""
        return card_id in self.closed

    def attach(self, session) -> None:
        """A client session of this launch opened: card Undo may run on it."""
        if session not in self.clients:
            self.clients.append(session)

    def owner_ended(self, owner) -> None:
        """A publishing session closed: its cards stay, session-routed actions stop working."""
        if owner in self.clients:
            self.clients.remove(owner)
        for live in self.cards.values():
            if live.owner is owner:
                live.owner = None
                live.on_action = None

    # Stage side

    async def action(self, card_id, action_id) -> str | None:
        """Run a card action. Returns None when accepted, else the rejection reason."""
        live = self.cards.get(card_id) if _is_id(card_id) else None
        if live is None:
            return "unknown_card"
        if not _is_id(action_id) or action_id not in live.offered:
            return "not_offered"
        if action_id == "dismiss":
            async with self._order:
                # Only while it is still this card: one replaced meanwhile
                # under the same id has its own meaning for Dismiss.
                mine = self.cards.get(card_id) is live
                await self._dismiss_locked(card_id)
            if mine and live.on_dismiss is not None:
                live.on_dismiss()
            return None
        if action_id == "undo" and live.card_undo:
            # Claimed before it runs: a second click, even mid-undo, is refused
            # and never falls through to the session's own action handler. The
            # stored card loses its Undo button and every stage is told, so
            # neither a connected nor a reconnecting window offers it again.
            async with self._order:
                if self.cards.get(card_id) is not live or live.undo is None:
                    return "not_offered"  # replaced or already claimed meanwhile
                runner = self._runner(live.undo)
                if runner is None:
                    # Nothing changed: the button stays. "busy": a request is
                    # running on every client; Stop it or wait.
                    busy = any(getattr(c, "turn_busy", lambda: False)() for c in self.clients)
                    return "busy" if busy else "no_client"
                undo, live.undo = live.undo, None
                live.offered = live.offered - {"undo"}
                live.msg = {**live.msg, "actions": [a for a in live.msg["actions"] if a["id"] != "undo"]}
                await self._broadcast(live.msg)
            try:
                job = await undo(runner)
            except Exception as exc:  # nothing ran: offer it again
                log(f"undo for card {card_id} not started: {type(exc).__name__}")
                await self._offer_undo_again(card_id, live, undo)
                return "busy" if isinstance(exc, ValueError) else "failed"

            # The stage connection must keep reading (a gate check may mask
            # the cards meanwhile), so the outcome is reported when it ends.
            def ended(t):
                report = asyncio.ensure_future(self._undo_ended(card_id, live, undo, t))
                self._reports.add(report)
                report.add_done_callback(self._reports.discard)

            job.add_done_callback(ended)
            return None
        if live.on_action is None:
            return "session_ended"
        try:
            await live.on_action(action_id)
        except Exception as exc:
            log(f"action {action_id} on card {card_id} failed: {type(exc).__name__}")
            return "failed"
        return None

    def is_newest(self, card_id: str) -> bool:
        """The card is still up and no newer card has been shown since."""
        return bool(self.cards) and next(reversed(self.cards)) == card_id

    def reader(self):
        """The live client session to ask what is playing now: a standby
        session only. A request session would be busy for the length of the
        read and refuse the user's next request, and its socket closes when
        the request is done anyway."""
        ready = [
            s for s in self.clients if getattr(s, "standby", False) and getattr(s, "can_read_now", lambda: False)()
        ]
        return ready[-1] if ready else None

    def stop_filling(self) -> None:
        """Stop, or a new request: no further read, nothing more put on the card."""
        for late in (self.filling, self.decorating):
            if late is not None and not late.done() and late is not asyncio.current_task():
                late.cancel()  # a cover being fetched for the card ends with it
        self.filling = self.decorating = None

    def _runner(self, undo):
        """The live client session to run an Undo now: a standby session
        first (it exists for this), else the newest request session."""
        ready = [s for s in self.clients if getattr(s, "can_run_undo", lambda _u: False)(undo)]
        standby = [s for s in ready if getattr(s, "standby", False)]
        return (standby or ready or [None])[-1]

    async def _undo_ended(self, card_id: str, live: _Live, undo, job: asyncio.Task) -> None:
        """An Undo that did not complete (refused, failed, stopped) changed
        nothing that Stop did not put back: offer it again and say so."""
        ok = not job.cancelled() and job.exception() is None and job.result() is True
        if ok:
            return
        log(f"undo for card {card_id} did not complete")
        await self._offer_undo_again(card_id, live, undo)
        await self._broadcast({"type": "rejected", "card": card_id, "reason": "failed"})

    async def _offer_undo_again(self, card_id: str, live: _Live, undo) -> None:
        async with self._order:
            if self.cards.get(card_id) is not live or live.undo is not None:
                return  # replaced or dismissed meanwhile
            live.undo = undo
            live.offered = live.offered | {"undo"}
            live.msg = {**live.msg, "actions": [*live.msg["actions"], {"id": "undo", "label": "Undo"}]}
            await self._broadcast(live.msg)

    async def connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        stage = None
        try:
            if self.uid is not None and self.peer_uid(writer.get_extra_info("socket")) != self.uid:
                log("refused a connection from another user")
                return
            try:
                hello = json.loads(await asyncio.wait_for(reader.readline(), HELLO_TIMEOUT_S))
            except (ValueError, TimeoutError, asyncio.LimitOverrunError):
                log("refused a connection without a valid hello")
                return
            if (
                not isinstance(hello, dict)
                or hello.get("type") != "hello"
                or hello.get("v") != 1
                or not self.is_publisher(hello.get("token"))
            ):
                log("refused a connection with a missing or wrong token")
                return
            stage = _Stage(writer)
            async with self._order:
                await self._send(stage, {"type": "ready", "v": 1})
                if not self._masks:  # while masked, cards come back at the end
                    for live in list(self.cards.values()):
                        await self._send(stage, live.msg)
                self.stages.add(stage)
            while True:
                try:
                    raw = await reader.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    log("dropped a stage that sent an oversized line")
                    return
                if not raw:
                    return
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("type") == "masked" and set(msg) == {"type", "seq"}:
                    fut = stage.acks.get(msg["seq"]) if isinstance(msg["seq"], int) else None
                    if fut is not None and not fut.done():
                        fut.set_result(True)
                    continue
                if isinstance(msg, dict) and msg.get("type") == "shown" and set(msg) == {"type", "card", "ack"}:
                    self._note_shown(stage, msg["card"], msg["ack"])
                    continue
                if (
                    not isinstance(msg, dict)
                    or msg.get("type") != "card_action"
                    or set(msg) != {"type", "card", "action"}
                ):
                    continue
                reason = await self.action(msg["card"], msg["action"])
                if reason is not None:
                    log(f"rejected an action: {reason}")
                    if _is_id(msg["card"]):
                        await self._send(stage, {"type": "rejected", "card": msg["card"], "reason": reason})
        except (ConnectionError, OSError):
            pass
        finally:
            if stage is not None:
                self.stages.discard(stage)
            writer.close()
            try:
                await writer.wait_closed()  # no pending-task warning at teardown
            except (ConnectionError, OSError):
                pass

    async def _send(self, stage: _Stage, msg: dict) -> None:
        data = json.dumps(msg, allow_nan=False, separators=(",", ":")).encode() + b"\n"
        async with stage.lock:
            stage.writer.write(data)
            if msg["type"] == "card" and "ack" in msg["data"]:
                live = self.cards.get(msg["id"])
                if live and live.notice and live.notice.ack == msg["data"]["ack"]:
                    live.notice.recipients.add(stage)
            await asyncio.wait_for(stage.writer.drain(), SEND_TIMEOUT_S)

    async def refresh(self, card: dict) -> int:
        """A late decorative update (a now-playing cover) to a live card: same
        actions, owner and handlers, and only while it is still the newest card,
        so it never moves in front of a newer card or takes its focus, and replay
        order is unchanged. Works after the publishing session closed (the card
        outlives it). Returns how many stages received it; 0 when skipped."""
        msg = card_message(card)
        async with self._order:
            old = self.cards.get(msg["id"])
            if old is None or next(reversed(self.cards)) != msg["id"]:
                return 0
            if frozenset(a["id"] for a in msg["actions"]) | {"dismiss"} != old.offered:
                return 0
            if old.notice is not None or "ack" in msg["data"]:
                return 0  # decorative updates cannot replace or issue a disclosure
            old.msg = msg
            return await self._broadcast(msg)

    async def _broadcast(self, msg: dict) -> int:
        if self._masks and msg.get("type") == "card":
            return 0  # hidden for a screen capture: kept, shown when it ends
        delivered = 0
        for stage in list(self.stages):
            try:
                await self._send(stage, msg)
                delivered += 1
            except (ConnectionError, OSError, TimeoutError):
                self._drop(stage)
        return delivered

    async def serve(self, path: Path):
        """Start the Unix socket server (caller owns the context). Path's directory is 0700."""
        server = await asyncio.start_unix_server(self.connection, str(path), limit=MAX_LINE)
        os.chmod(path, 0o600)
        return server


def stage_path(control_path: Path, port: int) -> Path:
    return control_path.parent / f"stage-{port}.sock"
