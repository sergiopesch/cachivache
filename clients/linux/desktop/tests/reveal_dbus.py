"""Exercise synthetic reveals on a disposable bus with /usr/bin/python3."""

import sys
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shell"))
from reveal_sender import RevealSender  # noqa: E402

INTERFACE = "org.example.CachivacheTest"


def check(app, helper):
    received = []
    expected = []
    loop = GLib.MainLoop()

    def receive(_bus, _sender, path, _interface, member, payload):
        received.append((path, member, payload.unpack()[0]))
        if member == "End":
            loop.quit()

    helper.signal_subscribe(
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
    assert received == expected, received
    print("40 rebinds passed. Only fresh reveals and the expected withdrawals arrived.")


if __name__ == "__main__":
    bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
    bus.up()
    try:
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION

        def connect():
            return Gio.DBusConnection.new_for_address_sync(bus.get_bus_address(), flags, None, None)

        app, helper = connect(), connect()
        try:
            check(app, helper)
        finally:
            app.close_sync(None)
            helper.close_sync(None)
    finally:
        bus.down()
