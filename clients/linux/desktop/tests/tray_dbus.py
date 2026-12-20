"""The tray on a private session bus: a fake top bar (StatusNotifierWatcher)
takes the item, reads its icon and menu, and clicks a menu entry.

Run with the system Python (it needs PyGObject):
    dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/tray_dbus.py
"""

import queue
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gi  # noqa: E402

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from cachivache_desktop import APP_ID  # noqa: E402
from cachivache_desktop.menu import build  # noqa: E402
from cachivache_desktop.state import Phase, Status, icon_name  # noqa: E402
from cachivache_desktop.tray import Tray  # noqa: E402

WATCHER_XML = """<node><interface name="org.kde.StatusNotifierWatcher">
<method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
</interface></node>"""

loop = GLib.MainLoop()
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
# The checks call the tray from their own thread and connection, as the top bar would.
client = Gio.DBusConnection.new_for_address_sync(
    Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
    None,
    None,
)
seen = {}
actions = []


def watcher_call(_c, sender, _p, _i, method, params, invocation):
    seen["item"] = params.unpack()[0]
    invocation.return_value(None)
    threading.Thread(target=run_check, daemon=True).start()


def run_check():
    try:
        check()
    except BaseException as e:  # report from the main loop
        seen["error"] = e
    GLib.idle_add(finish)


iface = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).interfaces[0]
bus.register_object("/StatusNotifierWatcher", iface, watcher_call, None, None)

status = Status(phase=Phase.IDLE, talk_keys="Super+T")
tray = Tray(APP_ID, "Cachivache", actions.append, lambda: actions.append("activate"))
# Deliver page choices before the next main-loop turn can replay other
# cards. A cached click on the now disabled row must do nothing.
items = build(status, False, True, has_results=True, unread=1)
tray.update(icon_name(status.phase, has_results=True), False, "Cachivache", status.hint, items)
results = next(i.id for i in items if i.label == "Show results (1)")
tray._event(results, "clicked")
tray._event(next(i.id for i in items if i.label == "Show status"), "clicked")
tray.update(icon_name(status.phase), False, "Cachivache", status.hint, build(status, False, True))
tray._event(results, "clicked")
assert actions == ["show_results", "show_status"], actions
actions.clear()
Gio.bus_own_name_on_connection(bus, "org.kde.StatusNotifierWatcher", Gio.BusNameOwnerFlags.NONE, None, None)


def get(path, iface, prop, name):
    v = client.call_sync(
        name, path, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (iface, prop)), None, 0, 2000, None
    )
    return v.unpack()[0]


def check_icons(name):
    path = "/StatusNotifierItem"
    iface = "org.kde.StatusNotifierItem"
    signals = queue.Queue()

    def received(_connection, _sender, _path, _interface, member, params):
        signals.put((member, params.unpack()))

    def refresh(phase):
        items = build(Status(phase=phase), False, True)
        # A distinct tooltip marks the end of both identical refreshes.
        for hint in (phase.value, phase.value, "done"):
            tray.update(icon_name(phase), phase == Phase.ERROR, "Cachivache", hint, items)
        return False

    subscription = client.signal_subscribe(name, iface, None, path, None, Gio.DBusSignalFlags.NONE, received)
    try:
        # Like a panel, cache each property until its own signal arrives.
        attention = get(path, iface, "AttentionIconName", name)
        assert attention == f"{APP_ID}-muted-symbolic"
        for phase, status, icon in (
            (Phase.ERROR, "NeedsAttention", "error"),
            (Phase.IDLE, "Active", "idle"),
        ):
            GLib.idle_add(refresh, phase)
            events = []
            for _ in range(2):
                while True:
                    member, args = signals.get(timeout=2)
                    if member == "NewToolTip":
                        break
                    events.append((member, args))
                    if member == "NewAttentionIcon":
                        attention = get(path, iface, "AttentionIconName", name)
            expected = f"{APP_ID}-{icon}-symbolic"
            assert get(path, iface, "IconName", name) == expected
            assert attention == expected, (attention, expected, events)
            assert events == [("NewIcon", ()), ("NewAttentionIcon", ()), ("NewStatus", (status,))], events
    finally:
        client.signal_unsubscribe(subscription)


def check():
    name = seen["item"]
    assert name.startswith("org.kde.StatusNotifierItem-"), name
    icon = get("/StatusNotifierItem", "org.kde.StatusNotifierItem", "IconName", name)
    assert icon == f"{APP_ID}-idle-symbolic", icon
    assert get("/StatusNotifierItem", "org.kde.StatusNotifierItem", "Menu", name) == "/MenuBar"
    tip = get("/StatusNotifierItem", "org.kde.StatusNotifierItem", "ToolTip", name)
    assert tip[2] == "Cachivache" and tip[3] == "Hold Super+T to talk · tap for hands-free", tip
    rev, (root, props, children) = client.call_sync(
        name,
        "/MenuBar",
        "com.canonical.dbusmenu",
        "GetLayout",
        GLib.Variant("(iias)", (0, -1, [])),
        None,
        0,
        2000,
        None,
    ).unpack()
    labels = [c[1].get("label") for c in children]
    assert labels[0] == "Ready: Hold Super+T to talk · tap for hands-free", labels
    assert "Pause listening" in labels and "Quit Cachivache" in labels, labels
    pause = next(c[0] for c in children if c[1].get("label") == "Pause listening")
    client.call_sync(
        name,
        "/MenuBar",
        "com.canonical.dbusmenu",
        "Event",
        GLib.Variant("(isvu)", (pause, "clicked", GLib.Variant("s", ""), 0)),
        None,
        0,
        2000,
        None,
    )
    props = client.call_sync(
        name,
        "/MenuBar",
        "com.canonical.dbusmenu",
        "GetGroupProperties",
        GLib.Variant("(aias)", ([pause], [])),
        None,
        0,
        2000,
        None,
    ).unpack()[0]
    assert props[0][1]["label"] == "Pause listening", props
    # A new state reaches the bus.
    done = threading.Event()
    GLib.idle_add(
        lambda: (
            tray.update(
                icon_name(Phase.PAUSED), False, "Cachivache", "", build(Status(phase=Phase.PAUSED), False, True)
            ),
            done.set(),
            False,
        )[-1]
    )
    done.wait(2)
    icon = get("/StatusNotifierItem", "org.kde.StatusNotifierItem", "IconName", name)
    assert icon == f"{APP_ID}-muted-symbolic", icon
    check_icons(name)
    client.call_sync(
        name,
        "/StatusNotifierItem",
        "org.kde.StatusNotifierItem",
        "Activate",
        GLib.Variant("(ii)", (0, 0)),
        None,
        0,
        2000,
        None,
    )
    import time

    time.sleep(0.3)


def finish():
    if "error" not in seen and actions != ["pause", "activate"]:
        seen["error"] = f"actions were {actions}"
    loop.quit()
    return False


GLib.timeout_add_seconds(10, lambda: (seen.setdefault("error", "timed out"), loop.quit(), False)[-1])
loop.run()
if "error" in seen:
    sys.exit(f"tray over D-Bus: FAILED: {seen['error']!r}")
print("tray over D-Bus: OK")
