"""Lookups started on the words so far.

Sergio, 17 Dec 20:54 UTC ("Yes, start early"): a Spotify search, a web
search or the router call may start before he has finished speaking, on a
request heard in the speech so far, so the result is there when he stops.
Words he then takes back may already have gone to that service; that is
the trade he chose. What does not change: nothing is acted on or shown
from here. The request itself, once complete and accepted, asks for the
same lookup by the same key and takes the one already running; a lookup
nobody asks for is cancelled when its time is up and its result dropped.
A Stop cancels the lookups not yet taken, and a transcript that comes in
after it starts none (`stop`, `generation`).

Entries live in memory only, at most `MAX_ENTRIES`, each for `TTL_S`
seconds from its start. Keys hold the words (they are the lookup); nothing
here is logged but the kind of lookup and whether it was reused.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Hashable
from typing import Any

TTL_S = 20.0
MAX_ENTRIES = 8


def log(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _retrieve(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


class Ahead:
    def __init__(self, ttl: float = TTL_S):
        self._ttl = ttl
        self._items: dict[Hashable, tuple[asyncio.Task, asyncio.TimerHandle]] = {}
        # Counts Stops. A peek remembers the count when its audio came in
        # and starts nothing once it has moved on (Session._heard_so_far).
        self.generation = 0
        # Standby sessions connected to the brain now. One of them is what
        # carries a Stop pressed while nothing runs, so with none there is
        # no lookup ahead at all (Session.look_ahead).
        self.carriers = 0
        # Lookups that an utterance already heard to its end could have
        # taken. They are not for the next one (see `heard`).
        self._passed: set[Hashable] = set()

    def __len__(self) -> int:
        return len(self._items)

    def _drop(self, key: Hashable, task: asyncio.Task) -> None:
        held = self._items.get(key)
        if held is None or held[0] is not task:
            return
        del self._items[key]
        self._passed.discard(key)
        held[1].cancel()
        task.cancel()
        task.add_done_callback(_retrieve)

    def start(self, key: Hashable, lookup: Callable[[], Awaitable[Any]]) -> bool:
        """Start `lookup` under `key` unless one is already held. True if started."""
        if key in self._items:
            if key not in self._passed:
                return False
            # Left over from words that were taken back: asked again.
            self._drop(key, self._items[key][0])
        while len(self._items) >= MAX_ENTRIES:
            oldest = next(iter(self._items))
            self._drop(oldest, self._items[oldest][0])
        loop = asyncio.get_running_loop()
        task = loop.create_task(lookup())
        task.add_done_callback(_retrieve)
        self._items[key] = (task, loop.call_later(self._ttl, self._drop, key, task))
        return True

    async def get(self, key: Hashable, lookup: Callable[[], Awaitable[Any]]) -> Any:
        """The result of the lookup started ahead under `key`; when there is
        none, or it failed, `lookup` runs now as it always did. Whoever asks
        owns the wait: a Stop that cancels the caller cancels the lookup."""
        held = self._items.pop(key, None)
        self._passed.discard(key)
        if held is None:
            return await lookup()
        task, timer = held
        timer.cancel()
        kind = key[0] if isinstance(key, tuple) and key and isinstance(key[0], str) else "lookup"
        try:
            result = await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                task.cancel()
                raise
            log(f"ahead: {kind} cancelled, looked up again")
            return await lookup()
        except Exception as exc:
            # A lookup that failed early gets its usual try now.
            log(f"ahead: {kind} failed early ({type(exc).__name__}), looked up again")
            return await lookup()
        log(f"ahead: {kind} reused")
        return result

    def stop(self) -> None:
        """A Stop: no lookup is started afterwards for speech heard before
        it, and the ones nobody has taken yet are cancelled. A lookup a
        request already took is that request's and ends with it."""
        self.generation += 1
        self.clear()

    def heard(self) -> None:
        """An utterance was heard to its end. The lookups started on its
        words are its requests' to take. Those an earlier utterance left
        untaken were for words that were not a request in the end ("Play
        some jazz. Never mind."): they are dropped now, so a lookup for
        withdrawn words never serves a later request."""
        for key in list(self._passed):
            held = self._items.get(key)
            if held is not None:
                self._drop(key, held[0])
        self._passed = set(self._items)

    def carrier(self, connected: bool) -> None:
        """A standby session came (True) or went (False). Its going counts
        as a Stop: the Stop it would have carried can no longer arrive."""
        if connected:
            self.carriers += 1
        else:
            self.carriers = max(0, self.carriers - 1)
            self.stop()

    def clear(self) -> None:
        for key, (task, _) in list(self._items.items()):
            self._drop(key, task)


AHEAD = Ahead()
