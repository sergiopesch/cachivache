"""The whole app on a private session bus with fake parts: it starts them in
order, the top bar item follows the client's lines, Pause stops only the
client, and Quit stops everything it started and nothing else.

    dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/app_e2e.py
(use xvfb-run when GTK 4 and libadwaita are installed). Add --check-stage
with WebKitGTK 6.0 to exercise Quit after the renderer loads.
"""

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

# Isolate the stage socket, WebKit cache and launch token as well as
# the app settings. GLib can cache these directories on import.
# A deep TMPDIR can exceed the Unix socket path limit in WebKit.
sandbox = tempfile.TemporaryDirectory(prefix="cv-app-", dir="/tmp")
tmp = Path(sandbox.name)
os.environ["HOME"] = str(tmp)
os.environ["XDG_CACHE_HOME"] = str(tmp / "cache")
os.environ["XDG_RUNTIME_DIR"] = str(tmp)
os.environ["CACHIVACHE_FIXTURE_PARENT"] = str(os.getpid())
os.environ["XDG_CONFIG_HOME"] = str(tmp / "config")
os.environ["XDG_STATE_HOME"] = str(tmp / "state")
os.environ["XDG_DATA_HOME"] = str(tmp / "data")

import gi  # noqa: E402

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), 0.2).close()
        return True
    except OSError:
        return False


# The external one: already running before the app starts, must survive Quit.
ext_port = free_port()
fake = [sys.executable, str(HERE / "fake_service.py")]
external = subprocess.Popen([*fake, "server", str(ext_port)])
deadline = time.monotonic() + 10
while not port_open(ext_port):
    if external.poll() is not None or time.monotonic() >= deadline:
        raise RuntimeError("The external fixture did not start")
    time.sleep(0.05)
brain_port = free_port()  # the external service now holds its port
cfg = tmp / "config" / "cachivache" / "app.toml"
cfg.parent.mkdir(parents=True)
q = lambda xs: "[" + ", ".join(f'"{x}"' for x in xs) + "]"  # noqa: E731
cfg.write_text(
    f"""
[services.whisper]
port = {ext_port}
command = {q([*fake, "server", str(ext_port)])}
[services.brain]
port = {brain_port}
command = {q([*fake, "server", str(brain_port)])}
[services.client]
command = {q([*fake, "client"])}
[keys]
command = ["/bin/true"]
"""
)

WATCHER_XML = """<node><interface name="org.kde.StatusNotifierWatcher">
<method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
</interface></node>"""
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
item = {}


def watcher_call(_c, _s, _p, _i, _m, params, invocation):
    item["name"] = params.unpack()[0]
    invocation.return_value(None)


bus.register_object(
    "/StatusNotifierWatcher", Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).interfaces[0], watcher_call, None, None
)
Gio.bus_own_name_on_connection(bus, "org.kde.StatusNotifierWatcher", Gio.BusNameOwnerFlags.NONE, None, None)

from cachivache_desktop.app import CachivacheApp, StageLink, main  # noqa: E402
from cachivache_desktop.state import Phase, icon_name  # noqa: E402

errors = []
client = Gio.DBusConnection.new_for_address_sync(
    Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
    None,
    None,
)


def prop(name):
    v = client.call_sync(
        item["name"],
        "/StatusNotifierItem",
        "org.freedesktop.DBus.Properties",
        "Get",
        GLib.Variant("(ss)", ("org.kde.StatusNotifierItem", name)),
        None,
        0,
        2000,
        None,
    )
    return v.unpack()[0]


def rows():
    _rev, (_r, _p, children) = client.call_sync(
        item["name"],
        "/MenuBar",
        "com.canonical.dbusmenu",
        "GetLayout",
        GLib.Variant("(iias)", (0, -1, [])),
        None,
        0,
        2000,
        None,
    ).unpack()
    return {props["label"]: (row_id, props["enabled"]) for row_id, props, _ in children if "label" in props}


def click(label):
    row_id, enabled = rows()[label]
    assert enabled, label
    client.call_sync(
        item["name"],
        "/MenuBar",
        "com.canonical.dbusmenu",
        "Event",
        GLib.Variant("(isvu)", (row_id, "clicked", GLib.Variant("s", ""), 0)),
        None,
        0,
        2000,
        None,
    )


def wait(cond, what, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if cond():
                return
        except GLib.Error:
            pass
        time.sleep(0.05)
    raise AssertionError(
        f"timed out waiting for {what}; icon={prop('IconName') if 'name' in item else None} menu={list(rows()) if 'name' in item else None}"
    )


# Remember the actual processes before Pause and Quit. Merely checking
# that the supervisor removed its PID file would miss a surviving child.
clients = []


def remember_client():
    pid_file = tmp / "state" / "cachivache" / "client.pid"
    pid = int(pid_file.read_text().split()[0])
    process = Path(f"/proc/{pid}")
    assert process.is_dir(), "expected a running voice client"
    clients.append(process)


check_stage = "--check-stage" in sys.argv
stage_loaded = threading.Event()
stage_refs = {}
mapped_pages = []


def check_quiet_errors():
    # A failed client can retry several times. Keep the reason available
    # without raising the window or sending the same banner on each retry.
    app = CachivacheApp(SimpleNamespace(keys_command=None))
    app.tray = Mock()
    service = SimpleNamespace(detail="fixture unavailable")
    app.supervisor = SimpleNamespace(services={"client": service}, paused=False, running=True)
    with patch.object(app, "send_notification") as notify:
        app._service_state("client", "failed", service.detail)
        assert app.window is None
        assert app.tray.update.call_args.args[:2] == (icon_name(Phase.ERROR), True)
        assert "fixture unavailable" in app.tray.update.call_args.args[3]
        app.window = Mock()
        app._service_state("client", "failed", service.detail)
        app.window.render.assert_called_once_with(app.status)
        app.window.present.assert_not_called()
        app.window.set_visible.assert_not_called()
        app._service_state("client", "running", "")
        assert app.tray.update.call_args.args[1] is False
        assert "fixture unavailable" not in app.status.hint
        notify.assert_not_called()

    # Even a queued action that bypasses the disabled menu must stay quiet.
    app = CachivacheApp(None, "Missing client configuration")
    app.refresh()
    with patch("cachivache_desktop.app.StatusWindow", None), patch.object(app, "send_notification") as notify:
        for action in ("start", "restart", "pause", "resume", "logs", "keys"):
            assert not app.lookup_action(action).get_enabled()
            app.do(action)
        app.do("show_results")
        notify.assert_not_called()
        assert app.lookup_action("show").get_enabled()
        app.do("show")
        notify.assert_called_once_with("status", ANY)


def check_stale_results():
    app = CachivacheApp(None)
    app.stage_window = Mock()
    with patch.object(app, "show_window") as show:
        app._stage_results(True, unread=1)
        app._stage_results(False, unread=0)
        app.do("show_results")  # after Stop
        app.stage_window.state.results = set()
        app._stage_results(True, unread=0)  # between eviction and replacement
        app.do("show_results")
        app.stage_window.state.results = {"c_next"}
        app.quitting = True
        app.do("show_results")
        show.assert_not_called()


def check_stage_reload():
    # Hold GTK delivery until the new page has replaced the old link.
    app = CachivacheApp(None)
    app.launch = SimpleNamespace(value="fixture")
    app.stage_port = brain_port
    app.stage_window = Mock()
    app.stage_window.mask.side_effect = lambda done: done()
    pending = []

    def drain():
        for callback, args in pending:
            assert callback(*args) is GLib.SOURCE_REMOVE
        pending.clear()

    with patch.object(StageLink, "start"), patch.object(GLib, "idle_add", lambda f, *args: pending.append((f, args))):
        app._stage_page(True)
        old = app.stage
        old.on_ready(True)
        drain()
        assert app.stage_ready
        old.on_message({"type": "card", "id": "old"})
        old.on_message({"type": "mask", "seq": 1})
        app._stage_page(False)
        assert not app.stage_ready
        app._stage_page(True)
        new = app.stage
        new.send_masked = Mock()
        new.on_ready(True)
        card = {"type": "card", "id": "current"}
        new.on_message(card)
        old.on_ready(False)  # stop() runs on a separate thread
        drain()
        assert app.stage_ready
        app.stage_window.show.assert_called_once_with(card)
        app.stage_window.clear.assert_not_called()
        app.stage_window.mask.assert_not_called()
        new.send_masked.assert_not_called()
        new.on_message({"type": "mask", "seq": 2})
        new.on_ready(False)
        drain()
        new.send_masked.assert_called_once_with(2)
        app.stage_window.clear.assert_called_once_with()
        assert not app.stage_ready
        new.on_ready(True)
        new.on_message(card)
        app.quitting = True
        drain()
        assert not app.stage_ready
        app.stage_window.show.assert_called_once_with(card)


def watch_stage():
    # Inspect GTK objects only on the main loop. The fake brain never
    # authenticates a stage link, so wait for the renderer itself.
    app = Gio.Application.get_default()
    stage = app.stage_window if app else None
    if stage is None or not stage.state.loaded:
        return GLib.SOURCE_CONTINUE

    def added(_app, window):
        window.connect("map", lambda w: mapped_pages.append(w.pages.get_visible_child_name()))

    app.connect("window-added", added)
    stage_refs.update(
        window=stage.window.weak_ref(),
        view=stage.view.weak_ref(),
        session=stage.session.weak_ref(),
        context=stage.view.get_context().weak_ref(),
    )
    stage_loaded.set()
    return GLib.SOURCE_REMOVE


def open_page(label, page):
    opened = threading.Event()

    def check():
        window = Gio.Application.get_default().window
        if window and window.get_mapped() and window.pages.get_visible_child_name() == page:
            opened.set()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    click(label)
    GLib.timeout_add(25, check)
    assert opened.wait(5), f"{label} did not open {page}"


def drive():
    try:
        wait(lambda: "name" in item, "the tray item")
        # AppIndicators searches a custom path directly, without the
        # system hicolor index that describes the theme subdirectories.
        icons = Path(prop("IconThemePath"))
        assert icons.is_absolute()
        for phase in Phase:
            for available in (False, True):
                svg = icons / f"{icon_name(phase, has_results=available)}.svg"
                assert svg.is_file(), f"Panel cannot find {svg.name} in {icons}"
        wait(lambda: prop("IconName").endswith("-idle-symbolic"), "the idle icon")
        wait(lambda: "✓ “open firefox please” 0.8 s" in rows(), "the finished request in the menu")
        wait(lambda: "Ready: Hold Super+T to talk · tap for hands-free" in rows(), "the ready line")
        assert port_open(brain_port), "brain not started"
        assert len(list((tmp / "cachivache").glob("launch-*.token"))) == 1, "expected a private launch token"
        log = (tmp / "state" / "cachivache" / "logs" / "client.log").read_text()
        assert "open firefox" not in log and "<4 words, not kept>" in log, log
        # A background result marks the current phase without activating
        # the tray. The dot follows a phase change until the last result goes.
        GLib.idle_add(lambda: Gio.Application.get_default()._stage_results(True, unread=2))
        wait(lambda: prop("IconName") == icon_name(Phase.IDLE, has_results=True), "ready with results")
        result_id, enabled = rows()["Show results (2)"]
        assert enabled and rows()["Show status"] == (10, True)
        assert prop("Status") == "Active"
        remember_client()
        click("Pause listening")
        wait(lambda: prop("IconName") == icon_name(Phase.PAUSED, has_results=True), "muted with results")
        GLib.idle_add(lambda: Gio.Application.get_default()._stage_results(True, unread=0))
        wait(lambda: rows().get("Show results") == (result_id, True), "read cards remain available")
        assert prop("IconName") == icon_name(Phase.PAUSED)
        GLib.idle_add(lambda: Gio.Application.get_default()._stage_results(False, unread=0))
        wait(lambda: prop("IconName").endswith("-muted-symbolic"), "the paused icon")
        wait(lambda: rows().get("Show results") == (result_id, False), "last card retired")
        wait(lambda: not clients[0].exists(), "the client to stop")
        assert port_open(brain_port), "pause must keep the brain warm"
        click("Resume listening")
        wait(lambda: prop("IconName").endswith("-idle-symbolic"), "idle after resume")
        click("Start at login")
        auto = tmp / "config" / "autostart" / "io.github.sergiopesch.Cachivache.desktop"
        wait(auto.exists, "the autostart entry")
        assert "--background" in auto.read_text()
        remember_client()
        if check_stage:
            assert stage_loaded.wait(10)

            # Reopen the same window. On Wayland the WebView can become
            # visible before the native surface catches up on remap.
            def deliver(msg):
                Gio.Application.get_default().stage_window.show(msg)

            for i in range(3):
                cid = f"c_test_{i}"
                answer = dict(type="card", id=cid, kind="answer", state="ready", title="Answer", data={"text": "Test"})
                GLib.idle_add(deliver, answer)
                wait(lambda: rows().get("Show results (1)") == (result_id, True), "unread answer")
                open_page("Show results (1)", "results")
                wait(lambda: rows().get("Show results") == (result_id, True), "viewed answer")
                if i < 2:
                    GLib.idle_add(deliver, {"type": "dismiss", "id": cid})
                    wait(lambda: rows().get("Show results") == (result_id, False), "dismissal")
            open_page("Show status", "status")
            open_page("Show results", "results")
            assert mapped_pages == ["results"] * 3, mapped_pages
        click("Quit Cachivache")
    except BaseException as e:  # noqa: BLE001
        errors.append(e)
        import traceback

        traceback.print_exc()
        os._exit(1)


if check_stage:
    GLib.timeout_add(25, watch_stage)
threading.Thread(target=drive, daemon=True).start()
timer = threading.Timer(30, lambda: (print("app e2e: timed out"), os._exit(1)))
timer.start()
code = main(["cachivache-app", "--background"])
timer.cancel()
try:
    assert code == 0, code
    assert not errors, errors
    assert not port_open(brain_port), "Quit must stop the brain it started"
    assert len(clients) == 2 and not any(p.exists() for p in clients), "Quit must stop the client"
    assert port_open(ext_port) and external.poll() is None, "Quit must leave a service it did not start"
    assert not any((tmp / "cachivache").glob("launch-*.token")), "Quit must remove the launch token"
    if check_stage:
        retained = [name for name, ref in stage_refs.items() if ref() is not None]
        assert not retained, f"Quit retained stage objects: {retained}"
    check_stale_results()
    check_stage_reload()
    check_quiet_errors()
    print("app e2e: OK")
finally:
    external.kill()
    external.wait(timeout=5)
    sandbox.cleanup()
