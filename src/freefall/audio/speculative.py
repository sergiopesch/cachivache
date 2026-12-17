"""Speculative transcription for hands-free speech.

The client's voice detector waits a hangover of quiet (0.45 s) before it
calls an utterance finished. Partway through that quiet it sends the audio so
far in a short session of its own, ending with `input.audio.peek`: the brain
starts transcribing it then and keeps only the pending transcript, keyed by
a digest of the exact bytes. When the real request's `input.audio.end` says
`peeked: n` (the client heard no speech after that point), the brain reuses
the transcript if the first n bytes of the request hash to the same key. So
the speech-to-text time overlaps the hangover instead of following it.

Nothing is planned, shown or run from a peek. Entries live in memory only,
at most `MAX_ENTRIES` at a time. Each one expires on its own timer `TTL_S`
seconds after it starts, with no later request needed: an unused task is
cancelled and its result or failure dropped. A failed peek is dropped as
soon as it fails, so its traceback (which may hold the audio) is not kept.
A request takes its entry out. Audio itself is never kept.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable

TTL_S = 10.0
MAX_ENTRIES = 4


def _key(stt: str, pcm: bytes) -> bytes:
    return hashlib.sha256(stt.encode() + b"\0" + pcm).digest()


def _retrieve(task: asyncio.Task) -> None:
    # Retrieve a failure so an unused peek never logs "exception never retrieved".
    if not task.cancelled():
        task.exception()


class _Entry:
    __slots__ = ("task", "timer")

    def __init__(self, task: asyncio.Task, timer: asyncio.TimerHandle):
        self.task = task
        self.timer = timer


class Speculative:
    def __init__(self, ttl: float = TTL_S):
        self._ttl = ttl
        self._items: dict[bytes, _Entry] = {}

    def __len__(self) -> int:
        return len(self._items)

    def _drop(self, key: bytes, task: asyncio.Task) -> None:
        """Forget `key` only if it still holds `task` (never a replacement or
        a task a request already took): stop its timer, cancel it if it is
        still running and let go of its result or failure."""
        entry = self._items.get(key)
        if entry is None or entry.task is not task:
            return
        del self._items[key]
        entry.timer.cancel()
        task.cancel()
        task.add_done_callback(_retrieve)

    def start(self, stt: str, pcm: bytes, transcribe: Callable[[bytes], Awaitable[str]]) -> asyncio.Task | None:
        """Start transcribing `pcm` unless the same bytes are already pending.
        Returns the new task (None when one was already pending), so the
        caller can look ahead on its words; the entry itself is unchanged."""
        key = _key(stt, pcm)
        if key in self._items:
            return None
        while len(self._items) >= MAX_ENTRIES:
            oldest = next(iter(self._items))
            self._drop(oldest, self._items[oldest].task)
        loop = asyncio.get_running_loop()
        task = loop.create_task(transcribe(pcm))
        timer = loop.call_later(self._ttl, self._drop, key, task)
        self._items[key] = _Entry(task, timer)

        def failed(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                self._drop(key, t)

        task.add_done_callback(failed)
        return task

    async def take(self, stt: str, pcm: bytes, peeked: int | None) -> str | None:
        """The transcript of `pcm[:peeked]` if one was started, else None
        (then the caller transcribes the whole request as usual)."""
        if peeked is None or not 0 < peeked <= len(pcm):
            return None
        entry = self._items.pop(_key(stt, pcm[:peeked]), None)
        if entry is None:
            return None
        entry.timer.cancel()
        try:
            return await entry.task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            return None
        except Exception:
            return None  # a failed peek costs only the usual transcription


SPECULATIVE = Speculative()
