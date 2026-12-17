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
at most `MAX_ENTRIES` at a time and `TTL_S` seconds each; a request takes its
entry out. Audio itself is never kept.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable

TTL_S = 10.0
MAX_ENTRIES = 4


def _key(stt: str, pcm: bytes) -> bytes:
    return hashlib.sha256(stt.encode() + b"\0" + pcm).digest()


def _forget(task: asyncio.Task) -> None:
    task.cancel()
    # Retrieve a failure so an unused peek never logs "exception never retrieved".
    task.add_done_callback(lambda t: t.cancelled() or t.exception())


class Speculative:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._items: dict[bytes, tuple[asyncio.Task, float]] = {}

    def __len__(self) -> int:
        return len(self._items)

    def _prune(self) -> None:
        now = self._clock()
        for key, (task, born) in list(self._items.items()):
            if now - born > TTL_S:
                del self._items[key]
                _forget(task)

    def start(self, stt: str, pcm: bytes, transcribe: Callable[[bytes], Awaitable[str]]) -> None:
        """Start transcribing `pcm` unless the same bytes are already pending."""
        self._prune()
        key = _key(stt, pcm)
        if key in self._items:
            return
        while len(self._items) >= MAX_ENTRIES:
            oldest = next(iter(self._items))
            _forget(self._items.pop(oldest)[0])
        self._items[key] = (asyncio.ensure_future(transcribe(pcm)), self._clock())

    async def take(self, stt: str, pcm: bytes, peeked: int | None) -> str | None:
        """The transcript of `pcm[:peeked]` if one was started, else None
        (then the caller transcribes the whole request as usual)."""
        self._prune()
        if peeked is None or not 0 < peeked <= len(pcm):
            return None
        item = self._items.pop(_key(stt, pcm[:peeked]), None)
        if item is None:
            return None
        try:
            return await item[0]
        except asyncio.CancelledError:
            if asyncio.current_task() is not None and asyncio.current_task().cancelling():
                raise
            return None
        except Exception:
            return None  # a failed peek costs only the usual transcription


SPECULATIVE = Speculative()
