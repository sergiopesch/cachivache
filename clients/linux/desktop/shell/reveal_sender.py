"""Offline Shell prototype. One sender per app launch, on the GTK main loop."""

from collections.abc import Callable


class RevealSender:
    def __init__(self):
        self._issued = 0
        self._pending: int | None = None
        self._emit: Callable[[int], None] | None = None

    def bind(self, emit: Callable[[int], None] | None) -> None:
        """Install a verified unicast sender, or None on disable or owner loss."""
        self._pending = None
        self._emit = emit

    def queue(self) -> Callable[[], None] | None:
        """Reserve a number now. Schedule the returned callback only for this result."""
        if self._emit is None or self._issued == 0xFFFFFFFF:
            self._pending = None
            return None
        self._issued += 1
        number = self._pending = self._issued

        def deliver() -> None:
            # A new request, withdrawal or rebind invalidates this callback.
            if self._pending == number and self._emit is not None:
                # Spend before calling out, even if it fails or re-enters.
                self._pending = None
                self._emit(number)

        return deliver

    def withdraw(self) -> int | None:
        """Cancel queued work and return the inclusive Stop or Mask limit."""
        self._pending = None
        return self._issued or None
