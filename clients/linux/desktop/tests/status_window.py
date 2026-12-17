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


def tray_pixels(renderer, theme, name, size, ink):
    """Paint a single symbolic icon on transparency, without reading the display."""
    icon = theme.lookup_icon(name, None, size, 1, Gtk.TextDirection.NONE, Gtk.IconLookupFlags(0))
    colour = Gdk.RGBA()
    colour.parse("white" if ink else "black")
    snapshot = Gtk.Snapshot()
    icon.snapshot_symbolic(snapshot, size, size, [colour] * 4)
    node = snapshot.to_node()
    assert node is not None, f"{name} did not draw"
    texture = renderer.render_texture(node, None)
    assert (texture.get_width(), texture.get_height()) == (size, size), name
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    pixels, stride = downloader.download_bytes()
    data = pixels.get_data()
    shape = set()
    for y in range(size):
        for x in range(size):
            start = y * stride + x * 4
            r, g, b, alpha = data[start : start + 4]
            if alpha >= 192:
                assert max(abs(c - ink) for c in (r, g, b)) <= 3, f"{name} ignored the panel colour"
                shape.add((x, y))
    return shape


def check_tray(renderer, theme):
    names = sorted({icon_name(phase) for phase in Phase})
    assert len(names) == 6  # Starting and Off share the power symbol.
    for size in (16, 20, 24):
        for ink in (0, 255):
            shapes = {}
            for name in names:
                shape = tray_pixels(renderer, theme, name, size, ink)
                # Ignore faint edges. Require substantial ink and separation
                # between states even on a 16 px panel.
                assert len(shape) >= size * size / 8, f"{name} faint at {size}px"
                for other, previous in shapes.items():
                    assert len(shape ^ previous) >= size * size / 10, f"{name} too close to {other} at {size}px"
                shapes[name] = shape
        print(f"{size}px passed {len(names)} tray icons in black and white")


def main():
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        raise RuntimeError("Run the fixture on an isolated display")
    app = Adw.Application(application_id="org.example.StatusCheck", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register()
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    events = []
    window = StatusWindow(app, events.append)
    for name in {APP_ID, *(icon_name(phase) for phase in Phase)}:
        assert theme.has_icon(name), f"Missing icon {name}"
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
        check_tray(window.get_renderer(), theme)
        window.close()
        assert not window.get_visible() and not events
    finally:
        window.destroy()


if __name__ == "__main__":
    main()
