"""The desktop app's side of the stage contract (ADR 0004, protocol/stage.v1.json).

Standard library only, so it runs under the system Python with the GTK app.

- LaunchToken: a random per-launch token in a 0600 file under
  $XDG_RUNTIME_DIR/cachivache/. The supervisor hands its path to the brain and
  the voice client as FREEFALL_STAGE_TOKEN_FILE: the brain serves the stage
  only with it, and only sessions that present it may publish cards.
- StageLink: connects to the brain's owner-only stage socket, says hello with
  the token, and calls back on every card, dismiss and rejection. The stage
  counts as ready only after the brain answered "ready" to this launch's
  token; a socket left by an earlier launch that refuses it is not ready.
  It reconnects by itself and never signals or stops the brain.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import threading
from collections.abc import Callable
from pathlib import Path

TOKEN_ENV = "FREEFALL_STAGE_TOKEN_FILE"
MAX_LINE = 1 << 20

OnMessage = Callable[[dict], None]
OnReady = Callable[[bool], None]


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base:
        raise RuntimeError("XDG_RUNTIME_DIR is not set: no private place for the launch token")
    return Path(base) / "cachivache"


class LaunchToken:
    """Create the token file for this launch; remove() deletes it."""

    def __init__(self, directory: Path | None = None):
        self.directory = directory or runtime_dir()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.directory.lstat()
        if not os.path.isdir(self.directory) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError(f"{self.directory} must be a private directory of this user (0700)")
        self.value = secrets.token_hex(32)
        # One file per launch, so overlapping launches never share or delete
        # each other's token. O_EXCL: never reuse or follow an existing path.
        self.path = self.directory / f"launch-{os.getpid()}-{secrets.token_hex(8)}.token"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, self.value.encode())
        finally:
            os.close(fd)

    def env(self) -> dict[str, str]:
        return {TOKEN_ENV: str(self.path)}

    def remove(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def stage_socket(brain_port: int) -> Path:
    """Where the brain on brain_port serves its stage (next to its control socket)."""
    return Path.home() / ".freefall" / f"stage-{brain_port}.sock"


class StageLink:
    """One connection to the brain's stage, kept up by a worker thread.

    Callbacks run on the worker thread; the GTK app hands them to its main loop.
    """

    RETRY_S = (0.2, 0.5, 1.0, 2.0)
    HANDSHAKE_TIMEOUT_S = 2.0  # connect plus the brain's ready answer

    def __init__(self, path: Path, token: str, on_message: OnMessage, on_ready: OnReady):
        self.path = path
        self.token = token
        self.on_message = on_message
        self.on_ready = on_ready
        self.ready = False
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="stage-link", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)

    def send_action(self, card: str, action: str) -> bool:
        """Send a click or key on a card. False when the stage is not connected."""
        return self._send({"type": "card_action", "card": card, "action": action})

    def send_shown(self, card: str, ack: str) -> bool:
        """Confirm the provider disclosure for this specific card update."""
        return self._send({"type": "shown", "card": card, "ack": ack})

    def send_masked(self, seq: int) -> bool:
        """Confirm a mask: sent only once the window is hidden and the page
        holds no card (ADR 0003). Until then the brain captures nothing."""
        return self._send({"type": "masked", "seq": seq})

    def _send(self, msg: dict) -> bool:
        sock = self._sock
        if sock is None or not self.ready:
            return False
        line = json.dumps(msg).encode() + b"\n"
        try:
            with self._send_lock:
                sock.sendall(line)
            return True
        except OSError:
            return False

    def _set_ready(self, ready: bool) -> None:
        if ready != self.ready:
            self.ready = ready
            self.on_ready(ready)

    def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            got_ready = self._session()
            self._set_ready(False)
            attempt = 0 if got_ready else min(attempt + 1, len(self.RETRY_S) - 1)
            self._stop.wait(self.RETRY_S[attempt])

    def _session(self) -> bool:
        """One connection: True if the brain accepted this launch's token."""
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError:
            return False
        accepted = False
        try:
            sock.settimeout(self.HANDSHAKE_TIMEOUT_S)
            sock.connect(str(self.path))
            self._sock = sock
            hello = {"type": "hello", "v": 1, "token": self.token}
            sock.sendall(json.dumps(hello).encode() + b"\n")
            reader = sock.makefile("rb")
            # The first line must be the v1 ready answer, within the handshake
            # timeout; anything else (another version, silence) ends this try.
            try:
                first = json.loads(reader.readline(MAX_LINE + 1))
            except (ValueError, TimeoutError):
                return False
            if first != {"type": "ready", "v": 1}:
                return False
            accepted = True
            sock.settimeout(None)
            self._set_ready(True)
            while not self._stop.is_set():
                raw = reader.readline(MAX_LINE + 1)
                if not raw or len(raw) > MAX_LINE:
                    return accepted
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("type") in ("card", "dismiss", "rejected", "mask"):
                    self.on_message(msg)
            return accepted
        except OSError:
            return accepted
        finally:
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass
