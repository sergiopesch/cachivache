"""Offline notice prototype. One outstanding reply on a private Linux pipe."""

import asyncio
import json
import os
import select
import socket
import stat
import struct
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from io import FileIO


def verify_peer(control: socket.socket, launcher_pid: int) -> None:
    credentials = struct.Struct("iII")
    pid, uid, _ = credentials.unpack(control.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size))
    if pid != launcher_pid or uid != os.geteuid():
        raise PermissionError("Unexpected notice launcher")


@contextmanager
def job_reader(
    control: socket.socket, launcher_pid: int, *, identity: tuple[str, str, str] | None = None
) -> Iterator[FileIO]:
    """Give only the original launcher a writer. Retire this reader on every exit."""
    verify_peer(control, launcher_pid)
    packet = b"\0"  # Gio.UnixConnection.receive_fd consumes this byte.
    if identity is not None:
        packet += json.dumps(identity, separators=(",", ":")).encode() + b"\n"
    reader, writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    with FileIO(reader, "rb") as source:
        try:
            if socket.send_fds(control, [packet], [writer]) != len(packet):
                # A partial identity would desynchronise the next transfer.
                control.close()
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
        number: int | str,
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


class NoticeRequest:
    """One publication on a verified, nonblocking launcher connection.

    Use reserve_for_job from the task that owns the job, or scope a
    manual reservation with contextlib.closing.
    Neither the card ID nor its random acknowledgement is known in advance.
    """

    def __init__(
        self,
        control: socket.socket,
        launcher_pid: int,
        deadline: float,
        current: Callable[[], bool],
        bound: Callable[[], bool],
    ):
        self._control = control
        self._pid = launcher_pid
        self._deadline = deadline
        self._current = current
        self._bound = bound
        self._stack = ExitStack()
        self._spent = False
        self.reader: FileIO | None = None

    def reserve(self, card_id: str, kind: str, ack: str) -> Callable[[], bool] | None:
        if self._spent:
            return None
        self._spent = True
        if self._control.gettimeout() != 0 or not self._bound() or time.monotonic() >= self._deadline:
            return None
        self.reader = self._stack.enter_context(job_reader(self._control, self._pid, identity=(card_id, kind, ack)))
        return NoticeReceipt(self.reader, ack, self._deadline, self._current, self._bound, job=True).take

    def reserve_for_job(self, card_id: str, kind: str, ack: str) -> Callable[[], bool] | None:
        """The publishing task must own the job through its final visibility check."""
        owner = asyncio.current_task()
        if owner is None:
            return None
        take = self.reserve(card_id, kind, ack)
        if take is None:
            return None

        def finished(_task):
            self.close()

        # The session can stop after paint but before the child job runs.
        # A stalled owner must not keep the reader beyond the notice deadline.
        owner.add_done_callback(finished)
        self._stack.callback(owner.remove_done_callback, finished)
        timer = owner.get_loop().call_later(max(0, self._deadline - time.monotonic()), self.close)
        self._stack.callback(timer.cancel)

        def check() -> bool:
            try:
                return not owner.done() and not owner.cancelling() and take()
            finally:
                self.close()

        return check

    def close(self) -> None:
        self._spent = True
        self._stack.close()
