"""Offline app side of the GNOME Shell placement prototype."""

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop"))

from shell.reveal_sender import RevealSender  # noqa: E402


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


APP = "org.example.TestApp"


@pytest.fixture
def helper_bus(monkeypatch):
    watches, removed, queries = [], [], []
    callbacks, unsubscribed = [], []

    def subscribe(source, interface, member, path, arg, flags, callback):
        assert (source, interface, member, path, arg, flags) == (
            watches[-1][2],
            "org.example.CachivacheTest",
            None,
            "/test",
            None,
            1,
        )
        callbacks.append(callback)
        return len(callbacks)

    def query(destination, path, interface, method, params, reply, flags, timeout, cancel, callback):
        assert destination == interface == "org.freedesktop.DBus" and path == "/org/freedesktop/DBus"
        assert method == "GetConnectionUnixProcessID" and params == ("(s)", (watches[-1][2],))
        assert reply == "(u)" and flags == 0 and 0 < timeout <= 1000
        queries.append(callback)

    def finish(result):
        if isinstance(result, OSError):
            raise result
        return SimpleNamespace(unpack=lambda: (result,))

    probes, timers = [], {}

    def timeout(ms, callback):
        assert ms == 1000
        timers[1] = callback
        return 1

    bus = SimpleNamespace(
        emit_signal=lambda *args: probes.append(args),
        probes=probes,
        app_watches=[],
        app_removed=[],
        get_unique_name=lambda: ":1.9",
        timers=timers,
        is_closed=lambda: False,
        signal_subscribe=subscribe,
        signal_unsubscribe=unsubscribed.append,
        call=query,
        call_finish=finish,
    )

    def watch(connection, name, flags, appeared, vanished):
        assert connection is bus and flags == 0
        if name == APP:
            bus.app_watches.append((appeared, vanished))
            return 100 + len(bus.app_watches)
        watches.append((appeared, vanished, name))
        return len(watches)

    gio = SimpleNamespace(
        bus_watch_name_on_connection=watch,
        bus_unwatch_name=lambda i: bus.app_removed.append(i - 100) if i > 100 else removed.append(i),
        dbus_is_name=lambda name: name == APP or name.startswith(":"),
        dbus_is_unique_name=lambda name: name.startswith(":"),
        BusNameWatcherFlags=SimpleNamespace(NONE=0),
        DBusSignalFlags=SimpleNamespace(NO_MATCH_RULE=1),
        DBusCallFlags=SimpleNamespace(NONE=0),
    )

    def variant(signature, value):
        return signature, value

    variant.is_object_path = lambda path: path.startswith("/")
    glib = SimpleNamespace(
        Variant=variant,
        VariantType=SimpleNamespace(new=str),
        Error=OSError,
        uuid_string_random=lambda: f"nonce-{len(probes)}",
        timeout_add=timeout,
        source_remove=timers.pop,
        SOURCE_REMOVE=False,
    )
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Gio=gio, GLib=glib))
    return bus, watches, queries, callbacks, removed, unsubscribed


def reply_ready(bus, callback, token=None, kind="(s)"):
    peer, path, interface, member, payload = bus.probes[-1]
    assert (path, interface, member) == ("/test", "org.example.CachivacheTest", "Check")
    signature, (value,) = payload
    assert signature == "(s)"
    answer = SimpleNamespace(get_type_string=lambda: kind, unpack=lambda: (token if token is not None else value,))
    callback(bus, peer, path, interface, "Ready", answer)


def test_late_name_notifications_cannot_replace_or_retire_a_new_helper(helper_bus):
    bus, watches, queries, callbacks, removed, unsubscribed = helper_bus
    ready, sent = [], []
    sender = RevealSender()
    sender.watch(bus, APP, ":1.1", "/test", 123, sent.append, lambda: ready.append("old"))
    old_up, old_down, _ = watches[0]
    sender.watch(bus, APP, ":1.2", "/test", 123, sent.append, lambda: ready.append("new"))
    old_up(bus, ":1.1", ":1.1")
    assert sender.queue() is None
    bus.app_watches[1][0](bus, APP, ":1.9")
    watches[1][0](bus, ":1.2", ":1.2")
    assert not ready and sender.queue() is None
    queries.pop()(bus, 123)
    assert bus.probes[-1][0] == ":1.2" and sender.queue() is None and not ready
    reply_ready(bus, callbacks[1])
    pending = sender.queue()
    old_down(bus, ":1.1")
    bus.app_watches[0][1](bus, APP)
    empty = SimpleNamespace(get_type_string=lambda: "()")
    callbacks[0](bus, ":1.1", "/test", "org.example.CachivacheTest", "Disable", empty)
    pending()
    assert ready == ["new"] and sent == [1]

    sender.watch(bus, APP, "org.example.Shared", "/test", 123, sent.append, lambda: ready.append("invalid"))
    assert sender.queue() is None
    sender.bind(None)
    assert len(watches) == 2 and removed == bus.app_removed == unsubscribed == [1, 2]

    # Disable can arrive before the initial name query finishes.
    sender.watch(bus, APP, ":1.3", "/test", 123, sent.append, lambda: ready.append("late"))
    callbacks[2](bus, ":1.3", "/test", "org.example.CachivacheTest", "Disable", empty)
    bus.app_watches[2][0](bus, APP, ":1.9")
    watches[2][0](bus, ":1.3", ":1.3")
    assert sender.queue() is None and ready == ["new"]
    assert removed == bus.app_removed == unsubscribed == [1, 2, 3]


@pytest.mark.parametrize("reply", [124, OSError("timeout"), 123])
def test_late_pid_reply_cannot_touch_a_replacement(helper_bus, reply):
    bus, watches, queries, callbacks, removed, unsubscribed = helper_bus
    sender = RevealSender()
    ready, sent = [], []
    sender.watch(bus, APP, ":1.1", "/test", 123, sent.append, lambda: ready.append("old"))
    bus.app_watches[0][0](bus, APP, ":1.9")
    watches[0][0](bus, ":1.1", ":1.1")
    callbacks[0](
        bus, ":1.1", "/test", "org.example.CachivacheTest", "Disable", SimpleNamespace(get_type_string=lambda: "()")
    )
    assert removed == bus.app_removed == unsubscribed == [1] and sender.queue() is None
    sender.watch(bus, APP, ":1.2", "/test", 123, sent.append, lambda: ready.append("new"))
    bus.app_watches[1][0](bus, APP, ":1.9")
    watches[1][0](bus, ":1.2", ":1.2")
    queries[1](bus, 123)
    reply_ready(bus, callbacks[1])
    held = sender.queue()
    queries[0](bus, reply)
    held()
    assert ready == ["new"] and sent == [1] and removed == bus.app_removed == unsubscribed == [1]


@pytest.mark.parametrize("reply", [124, OSError("timeout")])
def test_wrong_launcher_or_pid_lookup_error_retires_both_watches(helper_bus, reply):
    bus, watches, queries, _, removed, unsubscribed = helper_bus
    sender = RevealSender()
    ready = []
    sender.watch(bus, APP, ":1.1", "/test", 123, lambda _: None, lambda: ready.append(True))
    bus.app_watches[0][0](bus, APP, ":1.9")
    watches[0][0](bus, ":1.1", ":1.1")
    queries[0](bus, reply)
    assert not bus.probes and not ready and sender.queue() is None and removed == bus.app_removed == unsubscribed == [1]


@pytest.mark.parametrize("pid", [0, 1, True, "123"])
def test_missing_or_invalid_launcher_leaves_no_binding(helper_bus, pid):
    bus, watches, queries, callbacks, _, _ = helper_bus
    sender = RevealSender()
    sender.bind(lambda _: None)
    sender.watch(bus, APP, ":1.1", "/test", pid, lambda _: None, lambda: None)
    assert not watches and not queries and not callbacks and sender.queue() is None


def test_only_a_fresh_matching_reply_can_enable_the_sender(helper_bus):
    bus, watches, queries, callbacks, removed, unsubscribed = helper_bus
    sender = RevealSender()
    ready, sent = [], []
    for i in range(2):
        sender.watch(bus, APP, ":1.1", "/test", 123, sent.append, lambda: ready.append(True))
        bus.app_watches[i][0](bus, APP, ":1.9")
        watches[i][0](bus, ":1.1", ":1.1")
        queries[i](bus, 123)
        assert bus.timers and not ready and sender.queue() is None
    assert removed == bus.app_removed == unsubscribed == [1]
    reply_ready(bus, callbacks[0])  # even with the current nonce
    reply_ready(bus, callbacks[1], token=bus.probes[0][-1][1][0])
    reply_ready(bus, callbacks[1], kind="(u)")
    assert not ready and sender.queue() is None and bus.timers
    reply_ready(bus, callbacks[1])
    held = sender.queue()
    reply_ready(bus, callbacks[1])
    held()
    assert ready == [True] and sent == [1] and not bus.timers


@pytest.mark.parametrize("event", ["disable", "timeout", "lost", "send_error"])
def test_no_live_listener_cannot_leave_a_sender_armed(helper_bus, event):
    bus, watches, queries, callbacks, removed, unsubscribed = helper_bus
    sender = RevealSender()
    ready, disabled = [], []
    sender.watch(
        bus, APP, ":1.1", "/test", 123, lambda _: None, lambda: ready.append(True), lambda: disabled.append(True)
    )
    bus.app_watches[0][0](bus, APP, ":1.9")
    watches[0][0](bus, ":1.1", ":1.1")
    if event == "send_error":

        def fail(*args):
            bus.probes.append(args)
            raise OSError("closed")

        bus.emit_signal = fail
    queries[0](bus, 123)
    if event == "timeout":
        assert bus.timers.pop(1)() is False
    elif event == "disable":
        callbacks[0](
            bus, ":1.1", "/test", "org.example.CachivacheTest", "Disable", SimpleNamespace(get_type_string=lambda: "()")
        )
    elif event == "lost":
        watches[0][1](bus, ":1.1")
    reply_ready(bus, callbacks[0])
    assert not bus.timers and not ready and sender.queue() is None
    assert removed == bus.app_removed == unsubscribed == [1] and disabled == ([] if event == "lost" else [True])


@pytest.mark.parametrize("phase", ["absent", "foreign", "pid", "probe", "active"])
def test_app_name_loss_retires_the_sender_without_closing_the_bus(helper_bus, phase):
    bus, watches, queries, callbacks, removed, unsubscribed = helper_bus
    sender = RevealSender()
    sent, ready, disabled = [], [], []
    sender.watch(bus, APP, ":1.1", "/test", 123, sent.append, lambda: ready.append(True), lambda: disabled.append(True))
    up, down = bus.app_watches[0]
    watches[0][0](bus, ":1.1", ":1.1")
    assert not queries and sender.queue() is None
    if phase == "foreign":
        up(bus, APP, ":1.8")
    elif phase == "absent":
        down(bus, APP)
    else:
        up(bus, APP, ":1.9")
        if phase != "pid":
            queries[0](bus, 123)
        if phase == "active":
            reply_ready(bus, callbacks[0])
            held = sender.queue()
        down(bus, APP)
        if phase == "pid":
            queries[0](bus, 123)
        elif phase == "probe":
            reply_ready(bus, callbacks[0])
        else:
            held()
    up(bus, APP, ":1.9")
    assert len(queries) == (0 if phase in ("absent", "foreign") else 1)
    assert ready == ([True] if phase == "active" else [])
    assert disabled == [True] and not sent and sender.queue() is None
    assert not bus.timers and removed == bus.app_removed == unsubscribed == [1]


def test_failure_to_watch_helper_removes_the_app_watch(helper_bus, monkeypatch):
    bus, _, _, callbacks, _, _ = helper_bus
    gio = sys.modules["gi.repository"].Gio
    watch = gio.bus_watch_name_on_connection
    monkeypatch.setattr(
        gio, "bus_watch_name_on_connection", lambda conn, name, *args: watch(conn, name, *args) if name == APP else 0
    )
    sender = RevealSender()
    sender.watch(bus, APP, ":1.1", "/test", 123, lambda _: None, lambda: None)
    assert bus.app_removed == [1] and not callbacks and sender.queue() is None


def test_interrupt_spends_once_per_limit_and_never_crosses_bindings():
    sender, sent = RevealSender(), []

    def cancel(member, number):
        sent.append((member, number))
        sender.interrupt()

    sender.bind(sent.append, cancel=cancel)
    sender.queue()()
    late = sender.queue()
    sender.interrupt(mask=True)
    late()
    sender.interrupt()
    sender.queue()()
    sender.bind(sent.append, cancel=cancel)
    sender.interrupt(mask=True)
    sender.queue()()
    sender.interrupt()
    assert sent == [1, ("Mask", 2), 3, 4, ("Stop", 4)]


@pytest.mark.parametrize("failure", ["closed", "send", None])
def test_verified_withdrawal_retires_on_connection_failure(helper_bus, failure):
    bus, watches, queries, callbacks, removed, unsubscribed = helper_bus
    sender, sent = RevealSender(), []

    def cancel(member, number):
        if failure == "send":
            raise OSError("closed during withdrawal")
        sent.append((member, number))

    sender.watch(bus, APP, ":1.1", "/test", 123, sent.append, lambda: None, cancel=cancel)
    bus.app_watches[0][0](bus, APP, ":1.9")
    watches[0][0](bus, ":1.1", ":1.1")
    queries[0](bus, 123)
    assert sender.queue() is None
    sender.interrupt()
    reply_ready(bus, callbacks[0])
    sender.queue()()
    bus.is_closed = lambda: failure == "closed"
    sender.interrupt()
    if failure:
        assert sent == [1] and sender.queue() is None
        assert removed == unsubscribed == [1]
    else:
        assert sent == [1, ("Stop", 1)]
        sender.queue()()
        sender.interrupt(mask=True)
        assert sent[-2:] == [2, ("Mask", 2)]


@pytest.mark.parametrize(
    "case", ["stop", "mask", "disable", "app_loss", "closed", "replace", "reentrant", "timeout", "wrong_pid"]
)
def test_only_current_launch_can_consume_notice(helper_bus, case):
    bus, watches, queries, callbacks, *_ = helper_bus
    sender = RevealSender()
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    with os.fdopen(reader, "rb", buffering=0) as source, os.fdopen(writer, "wb", buffering=0) as sink:

        def reserve(number):
            return sender.notice(number, time.monotonic() + 5, current)

        def current():
            if case == "reentrant":
                sender.bind(None)
            return True

        sender.watch(bus, APP, ":1.1", "/test", 123, lambda _: None, lambda: None, notice_reader=source)
        bus.app_watches[0][0](bus, APP, ":1.9")
        watches[0][0](bus, ":1.1", ":1.1")
        queries.pop()(bus, 123)
        assert reserve(1) is None
        reply_ready(bus, callbacks[0])
        for invalid in (0, True, -1, 2**32):
            assert reserve(invalid) is None
        held = reserve(1)
        assert held is not None and reserve(1) is None
        decisions = []
        held(decisions.append)
        assert not decisions and len(queries) == 1
        if case == "replace":
            fresh = reserve(2)
            sink.write(b"clear 2\n")
            queries.pop()(bus, 123)
            fresh(decisions.append)
            queries.pop()(bus, 123)
            assert decisions == [False, True]
            return
        sink.write(b"clear 1\n")
        if case in ("stop", "mask"):
            sender.interrupt(mask=case == "mask")
        elif case == "disable":
            callbacks[0](
                bus,
                ":1.1",
                "/test",
                "org.example.CachivacheTest",
                "Disable",
                SimpleNamespace(get_type_string=lambda: "()"),
            )
        elif case == "app_loss":
            bus.app_watches[0][1](bus, APP)
        elif case == "closed":
            bus.is_closed = lambda: True
        queries.pop()(bus, {"timeout": OSError(), "wrong_pid": 456}.get(case, 123))
        held(decisions.append)
        assert decisions == [False, False] and not queries and reserve(1) is None


@pytest.mark.parametrize("case", ["fresh", "wrong_paint", "withdraw", "replace", "disable", "overlap"])
def test_job_record_is_bound_to_the_successful_paint(helper_bus, case):
    bus, watches, queries, callbacks, *_ = helper_bus
    sender = RevealSender()
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    with os.fdopen(reader, "rb", buffering=0) as source, os.fdopen(writer, "wb", buffering=0) as sink:
        sender.watch(bus, APP, ":1.1", "/test", 123, lambda _: None, lambda: None, notice_reader=source)
        bus.app_watches[0][0](bus, APP, ":1.9")
        watches[0][0](bus, ":1.1", ":1.1")
        queries.pop()(bus, 123)
        reply_ready(bus, callbacks[0])
        jobs, decisions = [], []
        deadline = time.monotonic() + 5
        check = sender.notice(1, deadline, lambda: True, on_job=jobs.append)
        sink.write(b"job 1\n" if case == "wrong_paint" else b"clear 1\n")
        check(decisions.append)
        assert not jobs
        queries.pop()(bus, 123)
        check(decisions.append)
        if case == "wrong_paint":
            assert decisions == [False, False] and not jobs
            return
        assert decisions == [True, False] and len(jobs) == 1
        sink.write(b"job 1\n")
        if case == "withdraw":
            sender.withdraw()
        elif case == "replace":
            assert sender.notice(2, deadline, lambda: True)
        elif case == "disable":
            sender.bind(None)
        elif case == "overlap":
            sink.close()
        assert jobs[0].take() is (case == "fresh")
        assert not jobs[0].take()
