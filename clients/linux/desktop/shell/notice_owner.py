"""Pin a supervised hub to the original compositor on one session bus."""

import re
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from threading import Event

_BUS = "org.freedesktop.DBus"
_PATH = "/org/freedesktop/DBus"


class ShellOwner:
    """Resolve the well-known name independently of any fixture header.

    The lookup uses one bus connection and raises OSError on bus failure.
    The private replacement test can require an additional name as well.
    """

    def __init__(self, lookup: Callable, *additional_names: str, active: Callable[[], bool] = lambda: True):
        self._active = active
        self._lookup = lookup
        self._owners = {}
        for name in ("org.gnome.Shell", *additional_names):
            owner = lookup("GetNameOwner", name)
            if not owner.startswith(":"):
                raise PermissionError("Missing unique Shell owner")
            pid = lookup("GetConnectionUnixProcessID", owner)
            if pid <= 0 or (self._owners and pid != self.pid):
                raise PermissionError("Unexpected Shell process")
            self.pid = pid
            self._owners[name] = owner
        if not self.current():
            raise PermissionError("Shell owner changed during lookup")

    def live(self) -> bool:
        """Local check only, safe inside the job-start decision."""
        return bool(self._owners) and self._active()

    def current(self) -> bool:
        # Losing a well-known name need not disconnect its former owner.
        # Retire this binding permanently on the first mismatch or failure.
        try:
            if self.live() and all(self._lookup("GetNameOwner", n) == v for n, v in self._owners.items()):
                return self.live()
        except OSError:
            pass
        self._owners.clear()
        return False


@contextmanager
def watch_shell(bus, lookup: Callable, *additional_names: str):
    """Watch before resolving names. Use the same bus for matches and queries."""
    names = ("org.gnome.Shell", *additional_names)
    changed = Event()

    def observe(_bus, message, incoming, _data):
        # GDBus runs filters on its message thread, before delivering replies.
        # No GLib main loop needs to run while the hub waits for GTK.
        if (
            incoming
            and message.get_sender() == _BUS
            and message.get_path() == _PATH
            and message.get_interface() == _BUS
            and message.get_member() == "NameOwnerChanged"
            and message.get_body().unpack()[0] in names
        ):
            changed.set()
        return message

    def active():
        return not changed.is_set() and not bus.is_closed()

    with ExitStack() as stack:
        handle = bus.add_filter(observe, None)
        if not handle:
            raise OSError("Missing Shell owner watch")
        stack.callback(bus.remove_filter, handle)
        for name in names:
            rule = (
                f"type='signal',sender='{_BUS}',path='{_PATH}',interface='{_BUS}',"
                f"member='NameOwnerChanged',arg0='{name}'"
            )
            lookup("AddMatch", rule)
            stack.callback(lookup, "RemoveMatch", rule)
        stack.callback(changed.set)
        yield ShellOwner(lookup, *additional_names, active=active)


@contextmanager
def watch_launcher(bus, lookup: Callable, shell: ShellOwner, name: str):
    """Pin one auxiliary connection while the original Shell stays alive."""
    # Only accept a unique name, never a movable alias or a match-rule fragment.
    if not re.fullmatch(r":[a-zA-Z0-9_-]+(?:[.][a-zA-Z0-9_-]+)+", name):
        raise PermissionError("Expected a unique launcher name")
    with watch_shell(bus, lookup, name) as binding:
        if binding.pid != shell.pid or not shell.current():
            raise PermissionError("Launcher no longer belongs to the original Shell")
        yield binding
