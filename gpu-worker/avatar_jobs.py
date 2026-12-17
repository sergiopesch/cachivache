"""Offline step E experiment. No server, external calls, photo decoder or product imports."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

Phase = Literal["warming", "body", "appearance"]
Outcome = Literal["delivered", "stale", "failed"]


@dataclass(frozen=True)
class Capture:
    """Three synthetic masks. The caller assigns a fresh opaque revision at every capture."""

    revision: str
    height_mm: int
    front: bytes = field(repr=False)
    side: bytes = field(repr=False)
    back: bytes = field(repr=False)


@dataclass(frozen=True)
class Result:
    revision: str
    payload: bytes = field(repr=False)


class Backend(Protocol):
    async def warm(self) -> None: ...

    async def build(self, capture: Capture, progress: Callable[[Phase], None]) -> Result: ...


def submit(
    backend: Backend,
    capture: Capture,
    *,
    current: Callable[[], str | None],
    progress: Callable[[Phase], None],
    deliver: Callable[[Result], None],
) -> asyncio.Task[Outcome]:
    """The caller owns the task. Its only retained result is an outcome code.

    Run revision changes and synchronous delivery on the same event loop. No
    suspension is allowed between checking the revision and handing off the
    result. A remote adapter would have to enforce this again at local commit.
    """
    if not capture.revision or capture.height_mm <= 0 or not all((capture.front, capture.side, capture.back)):
        raise ValueError("expected revision, positive height and three non-empty views")

    async def run() -> Outcome:
        task = asyncio.current_task()
        assert task is not None

        def active() -> bool:
            if task.cancelling():
                # A provider may have finished despite a cancellation request.
                raise asyncio.CancelledError
            return current() == capture.revision

        def report(phase: Phase) -> None:
            if active():
                progress(phase)

        try:
            if not active():
                return "stale"
            report("warming")
            await backend.warm()
            if not active():
                return "stale"
            # A backend may retain its listener. Give it only a detachable
            # reference so a queued call cannot keep the capture or task alive.
            listener: Callable[[Phase], None] | None = report

            def forward(phase: Phase) -> None:
                if listener is not None:
                    listener(phase)

            try:
                result = await backend.build(capture, forward)
            finally:
                listener = None
            if not active() or result.revision != capture.revision:
                return "stale"
            deliver(result)
            return "delivered"
        except Exception:
            # Do not retain a provider traceback with frame locals on the task.
            if task.cancelling():
                raise asyncio.CancelledError from None
            return "failed"

    return asyncio.create_task(run())


class SyntheticBackend:
    """Use foreground counts to detect missing or swapped views, never to estimate a body."""

    async def warm(self) -> None:
        await asyncio.sleep(0)

    async def build(self, capture: Capture, progress: Callable[[Phase], None]) -> Result:
        progress("body")
        await asyncio.sleep(0)
        counts = [view.count(1) for view in (capture.front, capture.side, capture.back)]
        progress("appearance")
        await asyncio.sleep(0)
        payload = b"".join(n.to_bytes(4, "big") for n in [capture.height_mm, *counts])
        return Result(capture.revision, payload)
