"""Offline app side of the GNOME Shell placement prototype."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop/shell"))

from reveal_sender import RevealSender  # noqa: E402


def test_rebind_alone_retires_the_callback_before_a_replacement_is_queued():
    old, fresh = [], []
    sender = RevealSender()
    sender.bind(old.append)
    delayed = sender.queue()
    sender.bind(fresh.append)
    delayed()
    assert old == fresh == []


def test_old_callback_cannot_send_on_either_binding_or_consume_the_new_request():
    old, fresh = [], []
    sender = RevealSender()
    assert sender.queue() is None
    sender.bind(old.append)
    first = sender.queue()
    sender.bind(fresh.append)
    second = sender.queue()
    first()
    assert old == fresh == []
    second()
    first()
    second()
    assert old == [] and fresh == [2]


def test_disconnect_and_replacement_spend_their_numbers():
    sent = []
    sender = RevealSender()
    sender.bind(sent.append)
    lost = sender.queue()
    sender.bind(None)
    lost()
    assert sender.queue() is None
    sender.bind(sent.append)
    replaced = sender.queue()
    latest = sender.queue()
    replaced()
    latest()
    assert sent == [3]


def test_stop_or_mask_covers_queued_and_in_flight_results():
    sent = []
    sender = RevealSender()
    sender.bind(sent.append)
    assert sender.withdraw() is None
    sender.queue()()
    delayed = sender.queue()
    assert sender.withdraw() == 2
    delayed()
    assert sent == [1]
    sender.queue()()
    assert sender.withdraw() == 3
    assert sent == [1, 3]


def test_failed_send_cannot_retry_or_erase_a_reentrant_request():
    sender = RevealSender()
    pending = []
    sent = []

    def emit(number):
        sent.append(number)
        if number == 1:
            pending.append(sender.queue())
            raise OSError("send failed")

    sender.bind(emit)
    first = sender.queue()
    with pytest.raises(OSError):
        first()
    first()
    pending.pop()()
    assert sent == [1, 2]


def test_uint32_exhaustion_stays_closed_across_reconnect():
    sent = []
    sender = RevealSender()
    sender._issued = 2**32 - 2
    sender.bind(sent.append)
    sender.queue()()
    sender.bind(sent.append)
    assert sender.queue() is None
    assert sender.withdraw() == 2**32 - 1
    assert sent == [2**32 - 1]
    sender = RevealSender()
    sender.bind(sent.append)
    sender._issued = 2**32 - 2
    final = sender.queue()
    assert sender.queue() is None
    final()
    assert sent == [2**32 - 1]


def test_late_name_notifications_cannot_replace_or_retire_a_new_helper(monkeypatch):
    watches, removed, ready, sent = [], [], [], []
    callbacks, unsubscribed = [], []

    def subscribe(source, interface, member, path, arg, flags, callback):
        assert (source, interface, member, path, arg, flags) == (
            watches[-1][2],
            "org.example.CachivacheTest",
            "Disable",
            "/test",
            None,
            1,
        )
        callbacks.append(callback)
        return len(callbacks)

    bus = SimpleNamespace(is_closed=lambda: False, signal_subscribe=subscribe, signal_unsubscribe=unsubscribed.append)

    def watch(connection, name, flags, appeared, vanished):
        assert connection is bus and flags == 0
        watches.append((appeared, vanished, name))
        return len(watches)

    gio = SimpleNamespace(
        bus_watch_name_on_connection=watch,
        bus_unwatch_name=removed.append,
        dbus_is_unique_name=lambda name: name.startswith(":"),
        BusNameWatcherFlags=SimpleNamespace(NONE=0),
        DBusSignalFlags=SimpleNamespace(NO_MATCH_RULE=1),
    )
    glib = SimpleNamespace(Variant=SimpleNamespace(is_object_path=lambda path: path.startswith("/")))
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Gio=gio, GLib=glib))
    sender = RevealSender()
    sender.watch(bus, ":1.1", "/test", sent.append, lambda: ready.append("old"))
    old_up, old_down, _ = watches[0]
    sender.watch(bus, ":1.2", "/test", sent.append, lambda: ready.append("new"))
    old_up(bus, ":1.1", ":1.1")
    assert sender.queue() is None
    watches[1][0](bus, ":1.2", ":1.2")
    pending = sender.queue()
    old_down(bus, ":1.1")
    empty = SimpleNamespace(get_type_string=lambda: "()")
    callbacks[0](bus, ":1.1", "/test", "org.example.CachivacheTest", "Disable", empty)
    pending()
    assert ready == ["new"] and sent == [1]

    sender.watch(bus, "org.example.Shared", "/test", sent.append, lambda: ready.append("invalid"))
    assert sender.queue() is None
    sender.bind(None)
    assert len(watches) == 2 and removed == unsubscribed == [1, 2]

    # Disable can arrive before the initial name query finishes.
    sender.watch(bus, ":1.3", "/test", sent.append, lambda: ready.append("late"))
    callbacks[2](bus, ":1.3", "/test", "org.example.CachivacheTest", "Disable", empty)
    watches[2][0](bus, ":1.3", ":1.3")
    assert sender.queue() is None and ready == ["new"]
    assert removed == unsubscribed == [1, 2, 3]
