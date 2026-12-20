"""Offline Shell prototype. One sender per app launch, on the GTK main loop."""

from collections.abc import Callable
from io import FileIO

from .notice_receipt import NoticeReceipt


NoticeCheck = Callable[[Callable[[bool], None]], None]


class RevealSender:
    def __init__(self):
        self._notice_reader: FileIO | None = None
        self._connected: Callable[[], bool] | None = None
        self._probe: NoticeCheck | None = None
        self._last_notice = 0
        self._pending_notice: int | None = None
        self._issued = 0
        self._cancelled = 0
        self._cancel: Callable[[str, int], None] | None = None
        self._pending: int | None = None
        self._emit: Callable[[int], None] | None = None
        self._unwatch: Callable[[], None] | None = None

    def bind(self, emit: Callable[[int], None] | None, *, cancel: Callable[[str, int], None] | None = None) -> None:
        """Install a verified unicast sender, or None on disable or owner loss."""
        self._pending = None
        self._pending_notice = None
        self._notice_reader = self._connected = self._probe = None
        self._emit = emit
        # A replacement helper must never receive the previous limit.
        self._cancelled = self._issued
        self._cancel = cancel if emit is not None else None
        unwatch, self._unwatch = self._unwatch, None
        if unwatch:
            unwatch()

    def watch(
        self,
        connection,
        app_name: str,
        destination: str,
        path: str,
        launcher_pid: int,
        emit: Callable[[int], None],
        ready: Callable[[], None],
        disabled: Callable[[], None] | None = None,
        *,
        cancel: Callable[[str, int], None] | None = None,
        notice_reader: FileIO | None = None,
    ) -> None:
        """Require local ownership of the app name and verify the launch peer."""
        self.bind(None)
        from gi.repository import Gio, GLib

        if type(launcher_pid) is not int or launcher_pid <= 1:
            return
        if connection.is_closed() or not Gio.dbus_is_unique_name(destination) or not GLib.Variant.is_object_path(path):
            return

        local = connection.get_unique_name()
        if not local or not Gio.dbus_is_name(app_name) or Gio.dbus_is_unique_name(app_name):
            return

        waiting = {app_name: local, destination: destination}
        watches = []
        challenge = timer = None

        def stop_watches():
            for watch in watches:
                Gio.bus_unwatch_name(watch)

        def stop_timer():
            nonlocal timer
            if timer is not None:
                GLib.source_remove(timer)
                timer = None

        def unwatch():
            stop_timer()
            try:
                connection.signal_unsubscribe(subscription)
            finally:
                stop_watches()

        def retire():
            if self._unwatch is unwatch:
                self.bind(None)
                if disabled:
                    disabled()

        def expired():
            nonlocal timer
            timer = None
            retire()
            return GLib.SOURCE_REMOVE

        def receive(_bus, _source, _path, _interface, member, payload):
            nonlocal challenge
            # Gio filters the unique sender and path. A queued callback
            # from the old subscription must not affect the replacement.
            if self._unwatch is not unwatch:
                return
            if member == "Disable" and payload.get_type_string() == "()":
                retire()
            elif (
                member == "Ready"
                and challenge is not None
                and payload.get_type_string() == "(s)"
                and payload.unpack() == (challenge,)
            ):
                challenge = None
                stop_timer()
                if connection.is_closed():
                    self.bind(None)
                    return
                self._probe = probe
                self._notice_reader = notice_reader
                self._connected = lambda: not connection.is_closed()
                self._emit = deliver
                self._cancel = send_cancel
                ready()

        def vanished(_bus, _name):
            # A late notification must not retire the replacement binding.
            if _name == app_name:
                retire()
            elif self._unwatch is unwatch:
                self.bind(None)

        def deliver(number):
            # A close can be visible before the main loop dispatches name loss.
            if connection.is_closed():
                self.bind(None)
            else:
                emit(number)

        def send_cancel(member, number):
            if connection.is_closed():
                self.bind(None)
            elif cancel is not None:
                try:
                    cancel(member, number)
                except GLib.Error:
                    # A failed withdrawal must not prevent local teardown.
                    retire()

        def verified(matched):
            nonlocal challenge, timer
            # An old reply (including a timeout) belongs to its original watch.
            if self._unwatch is not unwatch:
                return
            if not matched:
                self.bind(None)
                return
            # Shell can outlive the extension. If Disable arrived before
            # subscription, only a live listener can answer a fresh probe.
            challenge = GLib.uuid_string_random()
            timer = GLib.timeout_add(1000, expired)
            try:
                connection.emit_signal(
                    destination, path, "org.example.CachivacheTest", "Check", GLib.Variant("(s)", (challenge,))
                )
            except GLib.Error:
                retire()

        def appeared(bus, name, owner):
            if self._unwatch is not unwatch:
                return
            # Either notification may arrive first. A new owner must
            # never inherit a request or revive this binding.
            if bus != connection or connection.is_closed() or name not in waiting or owner != waiting[name]:
                retire()
                return
            del waiting[name]
            if waiting:
                return
            probe(verified)

        def probe(done):
            def checked(bus, result):
                try:
                    (pid,) = bus.call_finish(result).unpack()
                except GLib.Error:
                    pid = None
                done(bus == connection and not connection.is_closed() and pid == launcher_pid)

            # Ask the bus about the exact connection from the launch pipe.
            # Never take a PID from a signal or block the GTK main loop.
            connection.call(
                "org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus",
                "GetConnectionUnixProcessID",
                GLib.Variant("(s)", (destination,)),
                GLib.VariantType.new("(u)"),
                Gio.DBusCallFlags.NONE,
                1000,
                None,
                checked,
            )

        # Subscribe immediately so Disable can retire even a pending lookup.
        try:
            for name in (app_name, destination):
                watch = Gio.bus_watch_name_on_connection(
                    connection, name, Gio.BusNameWatcherFlags.NONE, appeared, vanished
                )
                if not watch:
                    stop_watches()
                    return
                watches.append(watch)
            subscription = connection.signal_subscribe(
                destination,
                "org.example.CachivacheTest",
                None,
                path,
                None,
                Gio.DBusSignalFlags.NO_MATCH_RULE,
                receive,
            )
        except Exception:
            stop_watches()
            raise
        if not subscription:
            stop_watches()
            return
        self._unwatch = unwatch

    def notice(
        self,
        number: int,
        deadline: float,
        current: Callable[[], bool],
        *,
        on_job: Callable[[NoticeReceipt], None] | None = None,
    ) -> NoticeCheck | None:
        """Reserve before sampling. A new request spends the previous number."""
        reader, connected, probe = self._notice_reader, self._connected, self._probe
        if reader is None or reader.closed or connected is None or probe is None or not connected():
            return None
        if type(number) is not int or not self._last_notice < number <= 0xFFFFFFFF:
            return None
        self._last_notice = self._pending_notice = number

        def valid() -> bool:
            # The local check may itself trigger withdrawal or rebind.
            return self._pending_notice == number and self._connected is connected and connected()

        receipt = NoticeReceipt(reader, number, deadline, current, valid)
        started = False

        def check(done: Callable[[bool], None]) -> None:
            nonlocal started
            if started or not valid():
                done(False)
                return
            started = True

            # The pipe can be readable before GTK dispatches name loss.
            # Recheck the unique launcher on the bus before consuming bytes.
            def checked(matched):
                accepted = matched and receipt.take()
                if accepted and on_job is not None:
                    # Only a successful paint can reserve the second read.
                    # Keep the original launch, view, number and deadline.
                    on_job(NoticeReceipt(reader, number, deadline, current, valid, job=True))
                done(accepted)

            probe(checked)

        return check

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
        self._pending_notice = None
        return self._issued or None

    def interrupt(self, *, mask: bool = False) -> None:
        """Drop queued work and cover in-flight requests on this binding."""
        limit = self.withdraw()
        if limit is not None and limit > self._cancelled and self._cancel is not None:
            self._cancelled = limit
            self._cancel("Mask" if mask else "Stop", limit)
