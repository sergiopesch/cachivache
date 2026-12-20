"""Exercise synthetic reveals on a disposable bus with /usr/bin/python3."""

import os
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shell.reveal_sender import RevealSender  # noqa: E402

INTERFACE = "org.example.CachivacheTest"
APP = "org.example.TestApp"
LOCAL = "org.example.TestLocal"


def change_name(bus, name, method):
    args = (
        GLib.Variant("(su)", (name, int(Gio.BusNameOwnerFlags.DO_NOT_QUEUE)))
        if method == "RequestName"
        else GLib.Variant("(s)", (name,))
    )
    reply = bus.call_sync(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        method,
        args,
        GLib.VariantType.new("(u)"),
        Gio.DBusCallFlags.NONE,
        1000,
        None,
    )
    assert reply.unpack() == (1,)


def check_name_loss(app, helper, other):
    sender = RevealSender()
    sent, ready, disabled = [], [], []
    listener = listen(helper, app, "/loss")

    def bind():
        sender.watch(
            app,
            APP,
            helper.get_unique_name(),
            "/loss",
            os.getpid(),
            sent.append,
            lambda: ready.append(True),
            lambda: disabled.append(True),
        )

    try:
        for i in range(40):
            bind()
            wait_for(lambda: ready)
            ready.pop()
            sender.queue()()
            held = sender.queue()
            change_name(app, APP, "ReleaseName")
            change_name(other, APP, "RequestName")
            wait_for(lambda: disabled)
            held()
            assert disabled == [True] and sender.queue() is None and sent == [2 * i + 1]
            disabled.clear()
            sent.clear()
            # Same app connection, helper, PID and path, but a different owner.
            bind()
            wait_for(lambda: disabled or ready)
            assert not ready and disabled == [True] and sender.queue() is None
            disabled.clear()
            change_name(other, APP, "ReleaseName")
            change_name(app, APP, "RequestName")
            assert sender._unwatch is None
    finally:
        sender.bind(None)
        helper.signal_unsubscribe(listener)
    print("40 app name losses passed. Only fresh bindings sent after ownership returned.")


def listen(helper, app, path):
    def respond(bus, source, address, interface, _member, payload):
        assert payload.get_type_string() == "(s)"
        bus.emit_signal(source, address, interface, "Ready", payload)

    return helper.signal_subscribe(
        app.get_unique_name(), INTERFACE, "Check", path, None, Gio.DBusSignalFlags.NO_MATCH_RULE, respond
    )


def check_startup(app, helper, other):
    sender = RevealSender()
    peer = helper.get_unique_name()
    ready, disabled, probes, fences = [], [], [], []
    path = "/startup"

    def record(_bus, _source, _path, _interface, _member, payload):
        probes.append(payload)

    def reply(bus, address, payload):
        bus.emit_signal(app.get_unique_name(), address, INTERFACE, "Ready", payload)
        bus.emit_signal(app.get_unique_name(), address, INTERFACE, "Fence", None)
        wait_for(lambda: fences)
        fences.pop()

    observer = helper.signal_subscribe(
        app.get_unique_name(), INTERFACE, "Check", path, None, Gio.DBusSignalFlags.NO_MATCH_RULE, record
    )
    fence = app.signal_subscribe(
        None, INTERFACE, "Fence", None, None, Gio.DBusSignalFlags.NO_MATCH_RULE, lambda *_: fences.append(True)
    )
    try:
        for i in range(2):
            sender.watch(
                app,
                APP,
                peer,
                path,
                os.getpid(),
                lambda _: None,
                lambda: ready.append(True),
                lambda: disabled.append(True),
            )
            wait_for(lambda i=i: len(probes) == i + 1)
            assert sender.queue() is None and not ready
            if not i:
                wait_for(lambda: disabled)
                assert sender._unwatch is None and disabled == [True]
        reply(other, path, probes[1])
        reply(helper, "/old", probes[1])
        reply(helper, path, probes[0])
        reply(helper, path, None)
        assert not ready and sender.queue() is None
        reply(helper, path, probes[1])
        reply(helper, path, probes[1])
        assert ready == [True] and sender.queue() is not None and disabled == [True]
    finally:
        sender.bind(None)
        helper.signal_unsubscribe(observer)
        app.signal_unsubscribe(fence)
    print("Startup check passed. Timeout stayed quiet and only the fresh reply enabled delivery.")


def check(app, helper):
    received = []
    expected = []
    loop = GLib.MainLoop()

    def receive(_bus, _sender, path, _interface, member, payload):
        received.append((path, member, payload.unpack()[0]))
        if member == "End":
            loop.quit()

    subscription = helper.signal_subscribe(
        app.get_unique_name(), INTERFACE, None, None, None, Gio.DBusSignalFlags.NO_MATCH_RULE, receive
    )

    def send(path, member, number):
        app.emit_signal(helper.get_unique_name(), path, INTERFACE, member, GLib.Variant("(u)", (number,)))

    for i in range(40):
        sender = RevealSender()
        sender.bind(lambda n: send("/old", "Reveal", n))
        delayed = sender.queue()
        path = f"/new/{i}"
        sender.bind(lambda n, path=path: send(path, "Reveal", n))
        delayed()
        sender.queue()()
        expected.append((path, "Reveal", 2))
        for number, member in [(3, "Stop"), (4, "Mask")]:
            late = sender.queue()
            send("/test", member, sender.withdraw())
            late()
            expected.append(("/test", member, number))
        sender.queue()()
        expected.append((path, "Reveal", 5))

    # The same connection orders End after every earlier signal.
    send("/test", "End", 1)
    expected.append(("/test", "End", 1))
    GLib.timeout_add_seconds(5, loop.quit)
    loop.run()
    helper.signal_unsubscribe(subscription)
    assert received == expected, received
    print("40 rebinds passed. Only fresh reveals and the expected withdrawals arrived.")


def wait_for(done):
    context = GLib.MainContext.default()
    timeout = GLib.timeout_source_new(2000)
    timeout.set_callback(lambda *_: GLib.SOURCE_REMOVE)
    timeout.attach(context)
    try:
        while not done():
            assert not timeout.is_destroyed(), "missing helper notification"
            context.iteration(True)
    finally:
        timeout.destroy()


def check_launcher(app, helper):
    # Both test connections belong to this process. The name exists, but
    # it cannot belong to the other PID. Check refusal before trying again.
    sender = RevealSender()
    peer = helper.get_unique_name()
    wrong_pid = os.getpid() + 1
    sent, ready = [], []
    for i in range(40):
        sender.watch(app, APP, peer, "/test", wrong_pid, sent.append, lambda: ready.append(False))
        wait_for(lambda: sender._unwatch is None)
        assert not ready and sender.queue() is None
        sender.watch(app, APP, peer, "/test", os.getpid(), sent.append, lambda: ready.append(True))
        wait_for(lambda: ready)
        assert ready.pop()
        sender.queue()()
        assert sent == [i + 1]
        sent.clear()
    sender.bind(None)
    print("40 launcher checks passed. A live peer with the wrong PID never became ready.")


def check_notice_peers(connect, app):
    sender = RevealSender()
    ready = []

    def reserve(number):
        return sender.notice(number, time.monotonic() + 5, lambda: True)

    with ExitStack() as stack:

        def launch(number):
            peer = connect()
            stack.callback(lambda: None if peer.is_closed() else peer.close_sync(None))
            listen(peer, app, "/notice")
            reader, writer = os.pipe()
            os.set_blocking(reader, False)
            source = stack.enter_context(os.fdopen(reader, "rb", buffering=0))
            sink = stack.enter_context(os.fdopen(writer, "wb", buffering=0))
            sender.watch(
                app,
                APP,
                peer.get_unique_name(),
                "/notice",
                os.getpid(),
                lambda _: None,
                lambda: ready.append(True),
                notice_reader=source,
            )
            assert reserve(number) is None
            wait_for(lambda: ready)
            ready.pop()
            receipt = reserve(number)
            assert receipt is not None
            sink.write(f"clear {number}\n".encode())
            return peer, source, receipt

        def accepted(check):
            decisions = []
            check(decisions.append)
            wait_for(lambda: decisions)
            assert len(decisions) == 1
            return decisions[0]

        # Keep both pipe ends alive throughout. Only the bus binding changes.
        first, source, lost = launch(1)
        first.close_sync(None)
        # Start consuming without giving the main loop a turn.
        assert not accepted(lost) and source.read(64) == b"clear 1\n"
        _, source, old = launch(2)
        _, _, fresh = launch(3)
        assert not accepted(old) and source.read(64) == b"clear 2\n"
        assert accepted(fresh) and not accepted(fresh)
        sender.bind(None)
    print("Notice checks passed. Lost and replaced peers could not confirm buffered replies.")


def check_disconnect(connect, app):
    sender = RevealSender()
    sent, ready = [], []

    def watch(bus, name):
        sender.watch(
            bus, APP if bus is app else LOCAL, name, "/test", os.getpid(), sent.append, lambda: ready.append(name)
        )
        assert sender.queue() is None  # No work while appearance is pending.

    for i in range(40):
        helper = connect()
        name = helper.get_unique_name()
        listen(helper, app, "/test")
        try:
            watch(app, name)
            wait_for(lambda i=i: len(ready) == i + 1)
            assert ready[-1] == name
            sender.queue()()
            held = sender.queue()
        finally:
            helper.close_sync(None)
        wait_for(lambda: sender._unwatch is None)
        held()  # Probe before any new request or bind could invalidate it.
        assert sender.queue() is None
        watch(app, name)  # The vanished peer cannot reappear on this bus.
        wait_for(lambda: sender._unwatch is None)
        assert len(ready) == i + 1 and sender.queue() is None

    # Close the local connection without giving the main loop a turn.
    local = connect()
    change_name(local, LOCAL, "RequestName")
    listener = listen(app, local, "/test")
    try:
        watch(local, app.get_unique_name())
        wait_for(lambda: len(ready) == 41)
        held = sender.queue()
    finally:
        app.signal_unsubscribe(listener)
        local.close_sync(None)
    held()
    assert sender.queue() is None
    assert sent == list(range(1, 81, 2)), sent
    print("40 helper disconnects passed. Closed connections and stale callbacks stayed quiet.")


def check_disable(app, helper, other):
    sender = RevealSender()
    ready, sent, disabled, fences = [], [], [], []
    destination = app.get_unique_name()
    peer = helper.get_unique_name()

    def signal(source, path, payload=None):
        source.emit_signal(destination, path, INTERFACE, "Disable", payload)
        # Bound each check by a later unicast from that same connection.
        source.emit_signal(destination, path, INTERFACE, "Fence", None)
        wait_for(lambda: fences)
        assert fences.pop() == (source.get_unique_name(), path)

    observer = app.signal_subscribe(
        None,
        INTERFACE,
        "Fence",
        None,
        None,
        Gio.DBusSignalFlags.NO_MATCH_RULE,
        lambda _bus, source, path, *_: fences.append((source, path)),
    )
    try:
        previous = "/old"
        for i in range(40):
            path = f"/binding/{i}"
            listener = listen(helper, app, path)
            sender.watch(
                app,
                APP,
                peer,
                path,
                os.getpid(),
                sent.append,
                lambda: ready.append(True),
                lambda: disabled.append(True),
            )
            wait_for(lambda: ready)
            ready.pop()
            current = sender.queue()
            signal(other, path)
            signal(helper, previous)
            signal(helper, path, GLib.Variant("(u)", (1,)))
            current()
            assert not disabled and sent == [2 * i + 1]
            sent.clear()
            held = sender.queue()
            signal(helper, path)
            held()
            signal(helper, path)
            assert disabled == [True] and not sent and sender.queue() is None
            disabled.clear()
            helper.signal_unsubscribe(listener)
            previous = path
    finally:
        sender.bind(None)
        app.signal_unsubscribe(observer)
    print("40 explicit disables passed. Only the current helper and path retired the sender.")


if __name__ == "__main__":
    bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    bus.up()
    try:
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION

        def connect():
            return Gio.DBusConnection.new_for_address_sync(bus.get_bus_address(), flags, None, None)

        app, helper = connect(), connect()
        try:
            change_name(app, APP, "RequestName")
            check(app, helper)
            listener = listen(helper, app, "/test")
            check_launcher(app, helper)
            helper.signal_unsubscribe(listener)
            check_disconnect(connect, app)
            check_notice_peers(connect, app)
            other = connect()
            try:
                check_name_loss(app, helper, other)
                check_startup(app, helper, other)
                check_disable(app, helper, other)
            finally:
                other.close_sync(None)
        finally:
            app.close_sync(None)
            helper.close_sync(None)
    finally:
        bus.down()
