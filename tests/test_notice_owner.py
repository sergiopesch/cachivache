"""The supervisor and a stale bus connection cannot authorize a notice."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop"))

from shell.notice_owner import ShellOwner  # noqa: E402


@pytest.mark.parametrize("failure", ["replaced", "unavailable"])
def test_supervised_notice_retires_a_lost_binding(failure):
    owner = ":1.2"

    def lookup(method, name):
        if method == "GetConnectionUnixProcessID":
            # Both connections belong to the same live process.
            assert name in (":1.2", ":1.3")
            return 42
        assert (method, name) == ("GetNameOwner", "org.gnome.Shell")
        if owner is None:
            raise OSError("Bus unavailable")
        return owner

    binding = ShellOwner(lookup)
    assert binding.pid == 42 and binding.current()
    owner = ":1.3" if failure == "replaced" else None
    assert not binding.current()
    owner = ":1.2"
    assert not binding.current()
    assert ShellOwner(lookup).current()


def test_replacement_during_pid_lookup_refuses_binding():
    owners = iter([":1.2", ":1.3"])

    def lookup(method, name):
        return next(owners) if method == "GetNameOwner" else 42

    with pytest.raises(PermissionError):
        ShellOwner(lookup)


def test_private_alias_cannot_replace_the_real_shell_identity():
    replies = iter([":1.2", 42, ":1.3", 43])
    with pytest.raises(PermissionError):
        ShellOwner(lambda *_: next(replies), "org.example.CachivacheTest.Shell")
