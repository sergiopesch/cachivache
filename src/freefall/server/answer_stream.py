"""Put a web answer on the stage while the answer model is still writing it
(#216): a loading card as soon as the search results are in, then the text
as it grows, then the final card in the same place.

Updates are coalesced (the newest text wins) and spaced at least `gap_s`
apart, and each one goes on screen under the session's _showing(), like
the final card, so a screen capture never runs while one is being shown.
The first update the stage does not take (no window, masked for a capture,
refused) ends the stream; the final card then goes out as before.
"""

from __future__ import annotations

import asyncio

from ..redact import redact
from ..tools.answer import Outcome
from .cards import answer_card, card_id

GAP_S = 0.12  # at most about eight repaints a second


def log(msg: str) -> None:
    import sys

    print(f"[answer-stream] {msg}", file=sys.stderr, flush=True)


class AnswerStream:
    def __init__(self, session, request: str, gap_s: float = GAP_S):
        self.session = session
        self.request = request
        self.cid = card_id()
        self.gap_s = gap_s
        self.shown = False  # some update reached a stage window
        self.final = False  # the finished answer replaced it on the stage
        self.updates = 0
        self._text: str | None = None
        self._results: list = []
        self._dirty = asyncio.Event()
        self._closing = asyncio.Event()
        self._dead = False
        self._task: asyncio.Task | None = None

    def update(self, text: str, results: list) -> None:
        """From answer(): never blocks the model's stream."""
        if self._dead:
            return
        self._text, self._results = text, results
        self._dirty.set()
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            await self._dirty.wait()
            if self._closing.is_set():
                return
            self._dirty.clear()
            card = answer_card(self.request, Outcome("search", self._text or "", sources=self._results), self.cid)
            if not self._text:
                card["state"] = "pending"
            try:
                async with self.session._showing() as ok:
                    delivered = ok and await self.session.show_card(card, keep_undelivered=False)
            except ValueError as exc:  # the hub refused the card
                log(f"refused: {redact(str(exc))}")
                delivered = False
            if not delivered:
                self._dead = True
                return
            self.shown = True
            self.updates += 1
            try:
                await asyncio.wait_for(self._closing.wait(), self.gap_s)
                return
            except TimeoutError:
                pass

    async def close(self) -> None:
        """Stop updating; an update already on its way finishes first (a
        cancelled publish could leave a stage half updated)."""
        self._dead = True
        self._closing.set()
        self._dirty.set()
        if self._task is not None:
            await asyncio.shield(self._task)
