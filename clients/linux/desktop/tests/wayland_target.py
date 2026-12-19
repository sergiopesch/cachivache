"""Synthetic GTK client for wayland_target.mjs on a private display and bus."""

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

if os.environ.get("WAYLAND_DISPLAY") != "cv-target-test" or os.environ.get("GSETTINGS_BACKEND") != "memory":
    raise SystemExit("Only run inside the headless Shell fixture")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cachivache_desktop.app import CachivacheApp, GLib, StatusWindow  # noqa: E402
from gi.repository import Gtk  # noqa: E402

app = CachivacheApp(None, "Synthetic configuration")
if not app.register() or app.get_is_remote():
    raise SystemExit("Expected an unused private bus")

# Same process, bus connection, application and title. Only the shared
# status window should match, even when the other one is already focused.
other = Gtk.ApplicationWindow(application=app, title="Cachivache")
other.set_default_size(240, 180)
app.window = StatusWindow(app, app.do)
cancel_switch = os.environ.get("CACHIVACHE_TEST_CANCEL_SWITCH") == "1"


def on_results(available, reveal=False, *, unread):
    app._stage_results(available, reveal, unread=unread)
    results = app.stage_window.state.results
    if "c_late" in results:
        expected = {"c_late"} if cancel_switch else {"c_first", "c_late"}
        if app.window.get_visible() or unread != 1 or results != expected:
            raise RuntimeError("hidden update reopened the view or lost a result")
        print("background", flush=True)
    elif "c_first" in results and not unread:
        # Only acknowledge delivery when the renderer reports the card viewed.
        print(f"deliver {active_request}", flush=True)


def answer(cid):
    app.stage_window.show(
        dict(
            type="card",
            id=cid,
            kind="answer",
            state="ready",
            title="Weather",
            data={"text": "14 C", "sources": []},
            actions=[],
            private=False,
        )
    )


if os.environ.get("CACHIVACHE_TEST_WEBKIT") == "1":
    from cachivache_desktop.stage_window import StageWindow

    app.stage_window = StageWindow(app, lambda *_: None, lambda *_: None, on_results=on_results)
    app.stage_window.window.set_child(None)
    result = app.stage_window.view
else:
    result = Gtk.Label()
app.window.attach_results(result)
print(json.dumps(dict(sender=app.get_dbus_connection().get_unique_name(), statusId=app.window.get_id())), flush=True)


# One trusted pipe per launch. The shared window, PID and GTK ID stay
# the same across requests, so none of them identifies a withdrawal.
active_request = None
pending_request = None
ready_request = None


def forget_request(*_):
    global active_request, pending_request, ready_request
    active_request = pending_request = ready_request = None


result.connect("unmap", forget_request)


def command(_source, _condition):
    global active_request, pending_request, ready_request
    line = sys.stdin.readline().removesuffix("\n")
    command_name, _, request_id = line.partition(" ")
    if line == "prepare":
        if result.get_mapped() or not app.window.get_mapped():
            raise RuntimeError("expected the status page before reuse")
        pending_request = uuid4().hex
        print(f"prepare {pending_request}", flush=True)
        return GLib.SOURCE_CONTINUE
    if command_name in ("reuse", "cancel"):
        if request_id != pending_request:
            print("stale", flush=True)
            return GLib.SOURCE_CONTINUE
        pending_request = None
        if command_name == "cancel":
            print(line, flush=True)
            return GLib.SOURCE_CONTINUE
        active_request = request_id
    if command_name == "deliver":
        if request_id != ready_request or request_id != active_request or not result.get_mapped():
            print("stale", flush=True)
            return GLib.SOURCE_CONTINUE
        ready_request = None
        if app.stage_window:
            answer("c_first")
        else:
            result.set_label("Synthetic result")
            print(line, flush=True)
    elif line == "other":
        other.present()
    elif line == "background":
        if app.window.get_visible() or not app.has_results:
            raise RuntimeError("withdrawal lost the result or reopened the view")
        if app.stage_window:
            if cancel_switch:
                if "c_first" in app.stage_window.state.live:
                    raise RuntimeError("cancelled answer reached WebKit")
            elif "c_first" not in app.stage_window.state.results or app.unread_results != 0:
                raise RuntimeError("original answer missing or not viewed")
            answer("c_late")  # wait for the renderer to update the tray
        else:
            if bool(result.get_label()) == cancel_switch:
                raise RuntimeError("unexpected label after withdrawal")
            app._stage_results(True, unread=1 if cancel_switch else 2)
            print("background", flush=True)
    elif line in ("waiting", "clear"):
        app._stage_results(line == "waiting", unread=int(line == "waiting"))
        print(line, flush=True)
    elif line == "status":

        def painted(clock):
            if not result.get_mapped():
                clock.disconnect(handler)
                print(line, flush=True)

        clock = app.window.get_frame_clock()
        handler = clock.connect("after-paint", painted)
        app.window.results.set_active(False)
        app.window.queue_draw()
    elif command_name == "reuse":
        # Switch the empty page first. Shell may already have hidden
        # the actor, so waiting for a frame here can stall withdrawal.
        app._stage_results(True, reveal=True, unread=1)
        if not result.get_mapped() or active_request != request_id:
            raise RuntimeError("switch lost its request")
        ready_request = request_id
        print(line, flush=True)
    elif command_name == "retire":
        if request_id != active_request:
            print("stale", flush=True)
            return GLib.SOURCE_CONTINUE
        forget_request()  # consume before calling GTK, even if a signal re-enters
        # Only this fixture's shared view. Closing it would dismiss the
        # cards, so hide it instead and leave the result available.
        if not (app.window.get_mapped() and result.get_mapped() and app.has_results):
            raise RuntimeError("expected a mapped result before GTK withdrawal")
        app.window.set_visible(False)
        if app.window.get_mapped() or result.get_mapped() or app.window.results.get_active() or not app.has_results:
            raise RuntimeError("GTK did not retire the view with its result intact")
        print(line, flush=True)
    elif line == "result":
        active_request = uuid4().hex
        app._stage_results(True, reveal=True, unread=1)
        print(f"result {active_request}", flush=True)
    else:
        app.quit_all()
        return GLib.SOURCE_REMOVE
    return GLib.SOURCE_CONTINUE


GLib.io_add_watch(sys.stdin, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, command)
GLib.timeout_add_seconds(10, app.quit_all)
app.run(["cachivache-app", "--background"])
