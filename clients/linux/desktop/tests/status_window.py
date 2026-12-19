"""Check the real GTK status window on an isolated display with no services."""

import argparse
import os
import statistics
import sys
import time
from pathlib import Path
from unittest.mock import patch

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
    names = {icon_name(phase): icon_name(phase, has_results=True) for phase in Phase}
    assert len(names) == 6  # Starting and Off share the power symbol.
    for size in (16, 20, 24):
        for ink in (0, 255):
            shapes = {}
            for name in (*names, *names.values()):
                assert theme.has_icon(name), f"Missing icon {name}"
                shape = tray_pixels(renderer, theme, name, size, ink)
                # Ignore faint edges. Require substantial ink and separation
                # between states even on a 16 px panel.
                assert len(shape) >= size * size / 8, f"{name} faint at {size}px"
                for other, previous in shapes.items():
                    if names.get(other) != name:
                        assert len(shape ^ previous) >= size * size / 10, f"{name} too close to {other} at {size}px"
                shapes[name] = shape
            for plain, marked in names.items():
                dot = {(x, y) for x, y in shapes[marked] - shapes[plain] if x >= size * 3 / 4 and y < size / 4}
                assert len(dot) >= size * size / 32, f"{marked} missing results dot at {size}px"
        print(f"{size}px passed {len(names)} tray icons with and without results in black and white")


def check_history(window):
    status = Status()
    status.turns.extend(Turn(heard=f"Request {i}", ok=True) for i in range(7))
    window.render(status)
    rows = window.turn_rows.copy()
    assert [row.get_title() for row in rows] == [f"Request {i}" for i in range(6, 0, -1)]
    assert not window.turns_empty.get_visible()
    window.render(status)
    assert rows == window.turn_rows, "unchanged requests replaced their widgets"

    turn = Turn()
    status.turns.append(turn)
    window.render(status)
    assert rows == window.turn_rows
    first = rows[0]
    assert first.get_title() == "Listening…"
    assert first.icon.get_icon_name() == "content-loading-symbolic"
    assert not first.icon.has_css_class("success")
    assert rows[-1].get_title() == "Request 2"

    turn.heard = "A & <B>"
    turn.ok, turn.detail, turn.seconds = False, "<error>", 1.2
    window.render(status)
    assert not first.get_use_markup()
    assert first.get_title() == "A & <B>"
    assert first.get_subtitle() == "just now · 1.2 s · <error>"
    assert first.icon.get_icon_name() == "dialog-warning-symbolic"
    assert first.icon.has_css_class("warning")
    turn.at -= 125
    window.render(status)
    assert first.get_subtitle().startswith("2 min ago · ")

    status.turns.pop()
    window.render(status)
    assert first.get_title() == "Request 6" and first.get_subtitle() == "just now"
    assert first.icon.get_icon_name() == "object-select-symbolic"
    assert first.icon.has_css_class("success") and not first.icon.has_css_class("warning")
    status.turns.clear()
    status.turns.append(Turn(ok=False))
    window.render(status)
    assert window.turn_rows == [first] and first.get_title() == "(nothing heard)"
    assert all(row.get_parent() is None for row in rows[1:])
    status.turns.clear()
    window.render(status)
    assert not window.turn_rows and window.turns_empty.get_visible()
    assert all(row.get_parent() is None for row in rows)


def check_idle_ages(window):
    status = Status()
    now = 1_700_000_000
    status.turns.extend([Turn(at=now - 3599), Turn(at=now - 30, seconds=1.2, detail="<done>")])
    context = GLib.MainContext.default()
    with patch("cachivache_desktop.window.time.time", return_value=now) as clock:
        start = GLib.get_monotonic_time()
        window.render(status)
        recent, old = window.turn_rows
        assert old.get_subtitle() == "59 min ago"
        assert recent.get_subtitle() == "just now · 1.2 s · <done>"
        source = context.find_source_by_id(window._age_timer)
        assert start <= source.get_ready_time() - 1_000_000 <= GLib.get_monotonic_time()

        # Fire the actual GLib source without waiting a minute or rendering again.
        clock.return_value += 1
        source.set_ready_time(0)
        deadline = time.monotonic() + 5
        while not source.is_destroyed():
            if time.monotonic() >= deadline:
                raise TimeoutError("Request age timer did not fire")
            context.iteration(False)
        assert old.get_subtitle() == time.strftime("%H:%M", time.localtime(now - 3599))
        assert recent.get_subtitle().startswith("just now")
        pending = context.find_source_by_id(window._age_timer)
        window.close()
        assert pending.is_destroyed() and not window._age_timer
        window.render(status)
        assert not window._age_timer
        clock.return_value += 30
        window.present()
        settle(window)
        assert recent.get_subtitle() == "1 min ago · 1.2 s · <done>"
        pending = context.find_source_by_id(window._age_timer)
        status.turns.clear()
        window.render(status)
        assert pending.is_destroyed() and not window._age_timer
        status.turns.append(Turn(at=now - 3600))
        window.render(status)
        assert not window._age_timer


def measure_history(window):
    """Time only the synchronous widget updates, excluding layout and drawing."""
    status = Status(phase=Phase.IDLE)
    status.turns.extend(Turn(heard=f"Request {i}", ok=True) for i in range(6))
    window.render(status)
    settle(window)
    samples = {"unchanged": [], "new": [], "completed": []}
    for i in range(35):
        for case, times in samples.items():
            if case == "new":
                status.turns.append(Turn(heard=f"Sample {i}"))
            elif case == "completed":
                status.turns[-1].ok = True
            start = time.perf_counter_ns()
            window.render(status)
            elapsed = (time.perf_counter_ns() - start) / 1e6
            if i >= 5:
                times.append(elapsed)
            settle(window)
    for case, times in samples.items():
        times.sort()
        print(f"{case} n=30 median={statistics.median(times):.3f} ms p95={times[28]:.3f} ms")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true", help="time GTK updates with six recent requests")
    args = parser.parse_args()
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
        if os.environ.get("ADW_DEBUG_HIGH_CONTRAST") == "1":
            assert manager.get_high_contrast(), "High contrast requested but unavailable"
        if args.measure:
            window.present()
            measure_history(window)
            return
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
            window.render(Status(phase=Phase.ERROR, detail="Missing client configuration", controls_available=False))
            assert not window.primary.get_sensitive()
            assert window.hint.get_label() == "Missing client configuration"
            check_history(window)
            check_idle_ages(window)
            print(f"{scheme.value_nick} passed {len(cases)} states, high contrast={manager.get_high_contrast()}")
        check_tray(window.get_renderer(), theme)
        window.close()
        assert not window.get_visible() and not events
    finally:
        window.destroy()


if __name__ == "__main__":
    main()
