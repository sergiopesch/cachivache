"""WebSocket sessions and an owner-only local control channel.

POSIX uses a unix socket in ~/.freefall (0700). Windows has no asyncio unix
server, so there the control channel is a loopback TCP port; its port and a
random per-run token go to ~/.freefall/control-<port>.json, protected by the
user profile's ACLs, and every request must carry that token.
"""

import asyncio
import hmac
import json
import logging
import os
import secrets
import struct
import sys
import tempfile
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed, InvalidMessage, InvalidUpgrade

from .dispatch import DryRunOnly
from ..tools.ahead import AHEAD
from .session import Session
from .stage import LAUNCH_HEADER, TOKEN_ENV, CaptureRefused, NoticeCheckFactory, StageHub, log, read_token, stage_path


def socket_path(port):
    directory = Path.home() / ".freefall"
    if sys.platform == "win32":
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"control-{port}.json"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid == os.getuid() and info.st_mode & 0o077 and not info.st_mode & 0o022:
        # Made earlier under the default umask: others could read it but never
        # write to it, so nothing can have been planted and tightening is safe.
        directory.chmod(0o700)
        info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.freefall must be private (0700)")
    return directory / f"control-{port}.sock"


class Hub:
    def __init__(self, cfg, stage=None):
        self.cfg = cfg
        self.sessions = set()
        # Capture-free standby sessions (session.create standby): they only run
        # a stage card's Undo, so MCP control never routes to them.
        self.standby = set()
        # Cards for the stage window (ADR 0004). Off unless the desktop app
        # handed this brain a launch token.
        self.stage = stage if stage is not None else StageHub(None)

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        s = Session(self.cfg, ws)
        # Every session takes the stage's cards down before its planner
        # captures the screen, publisher or not (ADR 0003 masking).
        s.stage_view = self.stage
        if self.stage.is_publisher(ws.request.headers.get(LAUNCH_HEADER)):
            s.stage = self.stage
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            await s.create(first["data"])
            (self.standby if s.standby else self.sessions).add(s)
            if s.standby:
                AHEAD.carrier(True)
            if s.stage is not None:
                self.stage.attach(s)  # a card's Undo may run on this client
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            if s in self.standby:
                # A standby session is what carries a Stop pressed while
                # nothing runs. With it gone that Stop cannot arrive, so
                # speech heard before now starts no lookup (tools/ahead.py).
                AHEAD.carrier(False)
            self.standby.discard(s)
            self.stage.owner_ended(s)
            await s.close()

    async def _stop_standby(self):
        """Cancel standby Undo jobs without writing to their sockets (no
        Paused label), each on its own: a broken or slow standby socket
        never holds up or breaks the Stop of anything else."""
        for s in list(self.standby):
            try:
                await asyncio.wait_for(s.stop(notify=False), 2)
            except Exception as exc:  # noqa: BLE001 - one standby never blocks another
                log(f"standby stop failed: {type(exc).__name__}")

    async def control(self, reader, writer, *, token=None):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if token is not None:  # Windows loopback port: anyone local can connect
                presented = req.pop("token", None) if isinstance(req, dict) else None
                if not isinstance(presented, str) or not hmac.compare_digest(presented, token):
                    raise ValueError("unauthorized")
            stop = isinstance(req, dict) and req.get("op") == "stop"
            try:
                if not self.sessions:
                    result = {"offline": True}
                elif len(self.sessions) > 1:
                    raise ValueError("connect only one app for MCP control")
                else:
                    result = {"value": await next(iter(self.sessions)).call(**req)}
            finally:
                if stop:
                    # With no app connected too: a peek whose short socket
                    # has closed must start no lookup after this Stop.
                    AHEAD.stop()
                    # After the request's own Stop, and whatever happened to
                    # it: end an Undo running on a standby session too.
                    await self._stop_standby()
        except (ValueError, CaptureRefused) as exc:
            result = {"error": str(exc)}  # CaptureRefused: no screen without the stage cards
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


class _WindowsControl:
    """Loopback control server plus its endpoint file, removed on exit."""

    def __init__(self, server, path):
        self.server = server
        self.path = path

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.path.unlink(missing_ok=True)
        self.server.close()
        await self.server.wait_closed()
        return False


async def _start_windows_control(hub, path):
    token = secrets.token_hex(32)
    server = await asyncio.start_server(lambda r, w: hub.control(r, w, token=token), "127.0.0.1", 0, limit=256 << 10)
    path = Path(path)
    tmp = None
    try:
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        tmp = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"port": server.sockets[0].getsockname()[1], "token": token}))
        os.replace(tmp, path)
    except BaseException:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        server.close()
        await server.wait_closed()
        raise
    return _WindowsControl(server, path)


class _ProbeFilter(logging.Filter):
    """Drop websockets' "opening handshake failed" traceback when the peer was
    only checking the port: the macOS app connects and closes to see whether a
    brain is listening, and plain HTTP clients send `Connection: close`. Any
    other handshake failure keeps its traceback."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.getMessage() != "opening handshake failed" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        probe = isinstance(exc, InvalidUpgrade) or (
            isinstance(exc, InvalidMessage) and isinstance(exc.__cause__, EOFError)
        )
        return not probe


def ws_logger() -> logging.Logger:
    log = logging.getLogger("freefall.server.ws")
    if not any(isinstance(f, _ProbeFilter) for f in log.filters):
        log.addFilter(_ProbeFilter())
    return log


@asynccontextmanager
async def running_server(host, port, cfg, *, notice_check_factory: NoticeCheckFactory | None = None):
    """Start the brain and its local sockets for the lifetime of this context.

    A supervising launcher can supply a per-publication visibility check.
    Keep the factory installed even when its channel fails. Returning no
    check for a notice blocks that job. Ordinary launches use GTK alone.
    """
    token = None if sys.platform == "win32" else read_token(os.environ.get(TOKEN_ENV))
    hub = Hub(cfg, StageHub(token, notice_check_factory=notice_check_factory))
    path = socket_path(port)
    async with listen(hub.websocket, host, port, max_size=8 << 20, origins=[None], logger=ws_logger()) as listener:
        if sys.platform == "win32":
            control = await _start_windows_control(hub, path)
        else:
            control = await asyncio.start_unix_server(hub.control, path)
        async with control:
            stage = await hub.stage.serve(stage_path(path, port)) if hub.stage.enabled else nullcontext()
            async with stage:
                yield hub, listener


async def serve(host, port, cfg):
    async with running_server(host, port, cfg):
        await asyncio.Future()
