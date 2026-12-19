"""Offline Shell prototype. One sender per app launch, on the GTK main loop."""

from collections.abc import Callable


class RevealSender:
    def __init__(self):
        self._issued = 0
        self._pending: int | None = None
        self._emit: Callable[[int], None] | None = None
        self._unwatch: Callable[[], None] | None = None

    def bind(self, emit: Callable[[int], None] | None) -> None:
        """Install a verified unicast sender, or None on disable or owner loss."""
        self._pending = None
        self._emit = emit
        unwatch, self._unwatch = self._unwatch, None
        if unwatch:
            unwatch()

    def watch(self, connection, destination: str, emit: Callable[[int], None], ready: Callable[[], None]) -> None:
        """Watch an already verified helper. Discard work until its unique name is present."""
        self.bind(None)
        from gi.repository import Gio

        if connection.is_closed() or not Gio.dbus_is_unique_name(destination):
            return

        def unwatch():
            Gio.bus_unwatch_name(watch_id)

        def vanished(_bus, _name):
            # A late notification must not retire the replacement binding.
            if self._unwatch is unwatch:
                self.bind(None)

        def deliver(number):
            # A close can be visible before the main loop dispatches name loss.
            if connection.is_closed():
                self.bind(None)
            else:
                emit(number)

        def appeared(bus, name, owner):
            if self._unwatch is not unwatch:
                return
            if bus != connection or name != destination or owner != destination or connection.is_closed():
                self.bind(None)
                return
            self._emit = deliver
            ready()

        watch_id = Gio.bus_watch_name_on_connection(
            connection, destination, Gio.BusNameWatcherFlags.NONE, appeared, vanished
        )
        if watch_id:
            self._unwatch = unwatch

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
