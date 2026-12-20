"""Pin a supervised hub to the original compositor on one session bus."""

from collections.abc import Callable


class ShellOwner:
    """Resolve the well-known name independently of any fixture header.

    The lookup uses one bus connection and raises OSError on bus failure.
    The private replacement test can require an additional name as well.
    """

    def __init__(self, lookup: Callable, *additional_names: str):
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

    def current(self) -> bool:
        # Losing a well-known name need not disconnect its former owner.
        # Retire this binding permanently on the first mismatch or failure.
        try:
            if self._owners and all(self._lookup("GetNameOwner", n) == v for n, v in self._owners.items()):
                return True
        except OSError:
            pass
        self._owners.clear()
        return False
