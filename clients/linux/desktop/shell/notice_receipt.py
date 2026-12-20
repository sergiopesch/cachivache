"""Offline notice prototype. One outstanding reply on a private Linux pipe."""

import os
import select
import socket
import stat
import struct
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import FileIO


def verify_peer(control: socket.socket, launcher_pid: int) -> None:
    credentials = struct.Struct("iII")
    pid, uid, _ = credentials.unpack(control.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size))
    if pid != launcher_pid or uid != os.geteuid():
        raise PermissionError("Unexpected notice launcher")


@contextmanager
def job_reader(control: socket.socket, launcher_pid: int) -> Iterator[FileIO]:
    """Give only the original launcher a writer. Retire this reader on every exit."""
    verify_peer(control, launcher_pid)
    reader, writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    with FileIO(reader, "rb") as source:
        try:
            # Gio.UnixConnection.receive_fd expects exactly one payload byte.
            if socket.send_fds(control, [b"\0"], [writer]) != 1:
                raise OSError("Notice writer transfer failed")
        finally:
            # A duplicate writer here would hide withdrawal from poll().
            os.close(writer)
        yield source


class NoticeReceipt:
    """Read one atomic reply from the launcher's dedicated, nonblocking pipe.

    The caller owns the reader. Only the compositor owns a writer. It closes
    that writer on withdrawal, even with a positive reply still buffered.
    """

    def __init__(
        self,
        reader: FileIO,
        number: int,
        deadline: float,
        current: Callable[[], bool],
        bound: Callable[[], bool],
        *,
        job: bool = False,
    ):
        self._reader = reader
        tag = "job" if job else "clear"
        self._expected = f"{tag} {number}\n".encode()
        self._deadline = deadline
        self._current = current
        self._bound = bound
        self._used = False

    def take(self) -> bool:
        if self._used:
            return False
        self._used = True
        if not self._bound() or self._reader.closed:
            return False
        try:
            # Fail closed on missing, partial, extra or stale bytes. A late
            # callback must never block GTK waiting for a second write.
            fd = self._reader.fileno()
            if os.get_blocking(fd) or not stat.S_ISFIFO(os.fstat(fd).st_mode):
                return False
            if self._reader.read(len(self._expected) + 1) != self._expected:
                return False
            if not self._current() or not self._bound() or self._reader.closed:
                return False
            pipe = select.poll()
            pipe.register(self._reader, 0)  # Always reports HUP, ERR and NVAL.
            return not pipe.poll(0) and time.monotonic() < self._deadline
        except (OSError, ValueError):
            return False
