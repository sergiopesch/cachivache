"""Offline notice prototype. One outstanding reply on a private Linux pipe."""

import select
import time
from collections.abc import Callable


class NoticeReceipt:
    """Consume a matching reply once, while the sender still holds the guard.

    The caller owns the read end and must keep it open until consumption.
    Only the compositor owns a writer. It closes that writer on withdrawal,
    including while a positive reply is still buffered.
    """

    def __init__(self, reader: int, number: int, deadline: float, current: Callable[[], bool]):
        self._pipe = select.poll()
        self._pipe.register(reader, 0)  # Always reports HUP, ERR and NVAL.
        self._number = number
        self._deadline = deadline
        self._current = current
        self._used = False

    def take(self, reply: str) -> bool:
        if self._used:
            return False
        self._used = True
        if reply != f"clear {self._number}" or not self._current():
            return False
        try:
            # A readable reply alone does not imply a live writer.
            return not self._pipe.poll(0) and time.monotonic() < self._deadline
        except OSError:
            return False
