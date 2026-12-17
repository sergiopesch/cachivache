"""Offline step E job transport. Only synthetic masks on a private loopback socket."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http import HTTPStatus

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from avatar_jobs import Backend, Capture, Phase, Result

# One binary message per synthetic view or result. No proxy or frame compression.
_LIMIT = 1024 * 1024
# WebSocket debug logging can include handshake headers and frame contents.
_LOG = logging.Logger("avatar.loopback", logging.CRITICAL)
_OPTIONS = dict(compression=None, max_size=_LIMIT, max_queue=4, close_timeout=1, logger=_LOG)


@dataclass(frozen=True)
class Loopback:
    port: int
    key: str = field(repr=False)

    def _open(self, path):
        return connect(
            f"ws://127.0.0.1:{self.port}/{path}",
            additional_headers={"Authorization": f"Bearer {self.key}"},
            proxy=None,
            **_OPTIONS,
        )

    async def warm(self) -> None:
        async with self._open("warm") as ws:
            if await ws.recv() != "ready":
                raise ValueError("warm-up failed")

    async def build(self, capture: Capture, progress: Callable[[Phase], None]) -> Result:
        async with self._open("build") as ws:
            await ws.send(capture.revision)
            await ws.send(str(capture.height_mm))
            for view in (capture.front, capture.side, capture.back):
                await ws.send(view)
            while True:
                message = await ws.recv()
                if isinstance(message, bytes) and message:
                    return Result(capture.revision, message)
                if message not in ("body", "appearance"):
                    raise ValueError("unexpected worker message")
                progress(message)


async def _job(ws, backend: Backend) -> None:
    if ws.request.path == "/warm":
        await backend.warm()
        await ws.send("ready")
        return

    revision, height = await ws.recv(), await ws.recv()
    if not isinstance(revision, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", revision):
        raise ValueError("invalid revision")
    if not isinstance(height, str) or not re.fullmatch(r"[1-9][0-9]{0,3}", height):
        raise ValueError("invalid height")
    views = [await ws.recv() for _ in range(3)]
    if not all(isinstance(view, bytes) and view and not view.translate(None, b"\0\1") for view in views):
        raise ValueError("invalid view")
    capture = Capture(revision, int(height), *views)

    # The backend can keep this callback. It only sees a bounded queue of
    # phase names, never the socket, the capture or the result.
    phases = asyncio.Queue(maxsize=2)
    listener = phases
    last_phase: Phase | None = None

    def report(phase: Phase) -> None:
        nonlocal last_phase
        if listener is not None:
            if phase not in ("body", "appearance"):
                raise ValueError("invalid phase")
            # A provider may report each phase many times before the
            # sender runs. Only queue forward steps, at most two per job.
            if phase != last_phase and last_phase != "appearance":
                listener.put_nowait(phase)
                last_phase = phase

    async def send_progress():
        while (phase := await phases.get()) is not None:
            await ws.send(phase)

    async with asyncio.TaskGroup() as group:
        group.create_task(send_progress())
        try:
            result = await backend.build(capture, report)
        finally:
            listener = None
        await phases.put(None)
    if result.revision != revision or not isinstance(result.payload, bytes) or not 0 < len(result.payload) <= _LIMIT:
        raise ValueError("invalid result")
    await ws.send(result.payload)


@asynccontextmanager
async def worker(backend: Backend):
    """Issue a fresh in-memory capability for this test server only."""
    key = secrets.token_urlsafe(32)

    def authenticate(connection, request):
        values = request.headers.get_all("Authorization")
        if len(values) != 1 or not secrets.compare_digest(values[0].encode(), f"Bearer {key}".encode()):
            return connection.respond(HTTPStatus.UNAUTHORIZED, "Unauthorised")
        if request.path not in ("/warm", "/build"):
            return connection.respond(HTTPStatus.NOT_FOUND, "Unknown operation")

    async def handle(ws):
        try:
            async with asyncio.timeout(60), asyncio.TaskGroup() as group:
                job = group.create_task(_job(ws, backend))
                closed = group.create_task(ws.wait_closed())
                _, pending = await asyncio.wait((job, closed), return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
        except Exception:
            # No provider text, inputs or frame contents in the close reason.
            await ws.close(1011, "job failed")

    async with serve(handle, "127.0.0.1", 0, process_request=authenticate, origins=[None], **_OPTIONS) as server:
        yield Loopback(server.sockets[0].getsockname()[1], key)
