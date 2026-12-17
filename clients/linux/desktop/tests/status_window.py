"""Check the real GTK status window on an isolated display with no services."""

import sys
import time
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP))

from cachivache_desktop import APP_ID  # noqa: E402
from cachivache_desktop.state import Phase, Status, Turn, icon_name  # noqa: E402
from cachivache_desktop.window import Adw, Gdk, Gtk, StatusWindow  # noqa: E402
from gi.repository import Gio, GLib  # noqa: E402


def settle(window):
    # The first tick precedes layout. Wait for the next frame to read bounds.
    frames = []

    def tick(*_):
        frames.append(True)
        return len(frames) < 2

    window.add_tick_callback(tick)
    deadline = time.monotonic() + 5
    while len(frames) < 2:
        if time.monotonic() >= deadline:
            raise TimeoutError("GTK window did not draw")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def check_bounds(window, widget):
    ok, rect = widget.compute_bounds(window)
    assert ok and widget.get_mapped()
    assert 0 <= rect.get_x() < rect.get_x() + rect.get_width() <= window.get_width()
    assert 0 <= rect.get_y() < rect.get_y() + rect.get_height() <= window.get_height()


def main():
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        raise RuntimeError("Run the fixture on an isolated display")
    app = Adw.Application(application_id="org.example.StatusCheck", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register()
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    events = []
    window = StatusWindow(app, events.append)
    for name in {APP_ID, *(icon_name(phase) for phase in Phase)}:
        icon = theme.lookup_icon(name, None, 24, 1, Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0))
        assert icon.get_icon_name() == name, f"{name} resolved to {icon.get_icon_name()}"
    status = Status(talk_keys="Super+T", services={"brain": "running"})
    status.turns.append(Turn(heard="Set the volume to 30%", ok=True))
    cases = [
        (Phase.IDLE, "Pause listening", "pause"),
        (Phase.STARTING, "Pause listening", None),
        (Phase.HEARING, "Pause listening", "pause"),
        (Phase.WORKING, "Pause listening", "pause"),
        (Phase.PAUSED, "Resume listening", "resume"),
        (Phase.ERROR, "Restart", "restart"),
        (Phase.OFF, "Start", "start"),
    ]
    assert {case[0] for case in cases} == set(Phase)
    manager = Adw.StyleManager.get_default()
    try:
        for scheme in (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK):
            manager.set_color_scheme(scheme)
            for phase, label, action in cases:
                status.phase = phase
                status.hands_free = phase == Phase.HEARING
                status.detail = "Could not start " + "a" * 90 if phase == Phase.ERROR else ""
                window.render(status)
                if not window.get_visible():
                    window.present()
                settle(window)
                assert manager.get_dark() == (scheme == Adw.ColorScheme.FORCE_DARK)
                assert window.has_css_class("cv-contrast") == manager.get_high_contrast()
                assert window.headline.get_label() == status.headline
                assert window.orb_icon.get_icon_name() == icon_name(phase)
                assert window.primary.get_label() == label
                assert window.primary.get_sensitive() == (action is not None)
                for widget in (window.orb_icon, window.headline, window.primary):
                    check_bounds(window, widget)
                if status.hint:
                    check_bounds(window, window.hint)
                    assert window.hint.get_label() == status.hint
                if phase in (Phase.IDLE, Phase.HEARING):
                    assert "Super+T" in window.hint.get_label()
                if action:
                    window.primary.emit("clicked")
                    assert events == [action]
                    events.clear()
            print(f"{scheme.value_nick} passed {len(cases)} states, high contrast={manager.get_high_contrast()}")
        window.close()
        assert not window.get_visible() and not events
    finally:
        window.destroy()


if __name__ == "__main__":
    main()
