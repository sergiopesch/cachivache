"""Synthetic GTK client for wayland_target.mjs on a private display and bus."""

import json
import os
import sys
from pathlib import Path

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
result = Gtk.Label(label="Synthetic result")
app.window.attach_results(result)
print(json.dumps(dict(sender=app.get_dbus_connection().get_unique_name(), statusId=app.window.get_id())), flush=True)


def command(_source, _condition):
    line = sys.stdin.readline().strip()
    if line == "other":
        other.present()
    elif line in ("waiting", "clear"):
        app._stage_results(line == "waiting", unread=int(line == "waiting"))
        print("updated", flush=True)
    elif line in ("status", "reuse"):

        def painted(clock):
            if result.get_mapped() == (line == "reuse"):
                clock.disconnect(handler)
                print(line, flush=True)

        clock = app.window.get_frame_clock()
        handler = clock.connect("after-paint", painted)
        if line == "status":
            app.window.results.set_active(False)
        else:
            app._stage_results(True, reveal=True, unread=1)
        app.window.queue_draw()
    elif line == "result":
        app._stage_results(True, reveal=True, unread=1)
    else:
        app.quit_all()
        return GLib.SOURCE_REMOVE
    return GLib.SOURCE_CONTINUE


GLib.io_add_watch(sys.stdin, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, command)
GLib.timeout_add_seconds(10, app.quit_all)
app.run(["cachivache-app", "--background"])
