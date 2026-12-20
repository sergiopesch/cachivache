"""Offline notice prototype. One outstanding reply on a private Linux pipe."""

import os
import select
import stat
import time
from collections.abc import Callable
from io import FileIO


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
