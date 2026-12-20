"""The supervisor and a stale bus connection cannot authorize a notice."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop"))

from shell.notice_owner import ShellOwner, watch_launcher, watch_shell  # noqa: E402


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


@pytest.fixture
def bus():
    connection = Mock()
    connection.add_filter.return_value = 1
    connection.is_closed.return_value = False
    return connection


def owner_change(bus, name, sender="org.freedesktop.DBus"):
    observe, data = bus.add_filter.call_args.args
    message = Mock()
    message.get_sender.return_value = sender
    message.get_path.return_value = "/org/freedesktop/DBus"
    message.get_interface.return_value = "org.freedesktop.DBus"
    message.get_member.return_value = "NameOwnerChanged"
    message.get_body.return_value.unpack.return_value = (name, ":1.2", ":1.3")
    assert observe(bus, message, True, data) is message


def test_watch_retires_even_when_lookups_keep_returning_the_original_owner(bus):
    def lookup(method, name):
        if method == "GetConnectionUnixProcessID":
            return 42
        return ":1.2"

    with watch_shell(bus, lookup) as owner:
        owner_change(bus, "org.example.Other")
        owner_change(bus, "org.gnome.Shell", sender=":1.9")
        assert owner.current()
        owner_change(bus, "org.gnome.Shell")
        assert not owner.live()
        assert not owner.current()
    bus.remove_filter.assert_called_once_with(1)
    with watch_shell(bus, lookup) as fresh:
        assert fresh.live() and not owner.live()
    assert not fresh.live()


def test_watch_catches_changes_during_initial_lookup(bus):
    def lookup(method, name):
        if method == "GetConnectionUnixProcessID":
            owner_change(bus, "org.gnome.Shell")
            return 42
        return ":1.2"

    with pytest.raises(PermissionError), watch_shell(bus, lookup):
        pytest.fail("Accepted an interrupted binding")
    bus.remove_filter.assert_called_once_with(1)


def test_partial_subscription_failure_unwinds_before_lookup(bus):
    rules = []

    def lookup(method, rule):
        if method == "AddMatch":
            if rules:
                raise OSError("Second match refused")
            rules.append(rule)
        else:
            assert method == "RemoveMatch"
            rules.remove(rule)

    with pytest.raises(OSError, match="Second match refused"), watch_shell(bus, lookup, "org.example.Other"):
        pytest.fail("Accepted an incomplete watch")
    assert not rules
    bus.remove_filter.assert_called_once_with(1)


def test_local_decision_rejects_a_closed_bus_without_another_query(bus):
    lookup = Mock(side_effect=[None, ":1.2", 42, ":1.2", None])
    with watch_shell(bus, lookup) as owner:
        assert owner.live()
        bus.is_closed.return_value = True
        assert not owner.live()
    assert lookup.call_count == 5


def test_rebinding_never_revives_a_retired_launcher(bus):
    def lookup(method, name):
        if method == "GetConnectionUnixProcessID":
            return 43 if name == ":1.9" else 42
        if method == "GetNameOwner":
            return name if name.startswith(":") else ":1.1"

    shell = ShellOwner(lookup)
    with watch_launcher(bus, lookup, shell, ":1.2") as original:
        assert original.live()
        owner_change(bus, ":1.2")
        assert not original.live() and shell.live()
    with watch_launcher(bus, lookup, shell, ":1.3") as replacement:
        assert replacement.current() and not original.live()
    assert not replacement.live()
    with pytest.raises(PermissionError), watch_launcher(bus, lookup, shell, ":1.9"):
        pytest.fail("Accepted a different process")
    with pytest.raises(PermissionError), watch_launcher(bus, lookup, shell, "org.example.Other"):
        pytest.fail("Accepted a movable name")
    with watch_shell(bus, lookup) as retired:
        pass
    with pytest.raises(PermissionError), watch_launcher(bus, lookup, retired, ":1.3"):
        pytest.fail("Accepted a launcher after Shell loss")
