"""The status window: what Cachivache is doing, what it heard, and its parts.

GTK 4 + libadwaita, so it follows the system's light or dark style and accent
colour. Closing it keeps Cachivache running in the top bar.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

from . import APP_ID, ICON_DIR  # noqa: E402
from .config import LABELS  # noqa: E402
from .state import Phase, Status, Turn, icon_name  # noqa: E402

CSS = """
.cv-hero {
  margin: 8px 18px 0;
  padding: 24px;
  border-radius: 28px;
  border: 1px solid alpha(@accent_bg_color, .2);
  background:
    radial-gradient(ellipse at 5% 0%, alpha(#51eed7, .24), transparent 66%),
    radial-gradient(ellipse at 105% 120%, alpha(#9974fe, .23), transparent 72%),
    linear-gradient(130deg, alpha(@accent_bg_color, .12), transparent 68%),
    @view_bg_color;
  box-shadow: inset 0 1px alpha(white, .24), 0 4px 12px alpha(black, .06);
}
.cv-orb {
  min-width: 88px; min-height: 88px; border-radius: 50%;
  color: @accent_color;
  background:
    radial-gradient(circle at 36% 14%, alpha(white, .5), transparent 43%),
    linear-gradient(145deg, @view_bg_color, alpha(@accent_bg_color, .16));
  box-shadow: inset 0 1px 2px alpha(white, .7), inset 0 -2px 6px alpha(@accent_bg_color, .24),
              0 0 0 6px alpha(@view_bg_color, .32), 0 7px 16px alpha(@accent_bg_color, .2);
}
.cv-orb.hearing, .cv-orb.working {
  color: @accent_fg_color;
  background: linear-gradient(150deg, alpha(white, .22), transparent 40%), @accent_bg_color;
}
.cv-orb.paused, .cv-orb.off, .cv-orb.starting { color: @view_fg_color; }
.cv-orb.error { color: @error_color; background: @view_bg_color; }
.cv-headline { font-size: 1.85em; font-weight: 800; letter-spacing: -.02em; }
.cv-hint { color: alpha(@view_fg_color, .82); }
.cv-service {
  padding: 4px 10px;
  border-radius: 16px;
  background: alpha(currentColor, .085);
  font-size: .92em;
  font-weight: 600;
}
.cv-contrast .cv-hero, .cv-contrast .cv-orb {
  color: @view_fg_color;
  background: @view_bg_color;
  border: 1px solid currentColor;
  box-shadow: none;
}
"""

TURN_ICONS = {None: "content-loading-symbolic", True: "object-select-symbolic", False: "dialog-warning-symbolic"}

SERVICE_WORDS = {
    "stopped": ("Stopped", "dim-label"),
    "starting": ("Starting…", "dim-label"),
    "running": ("Running", "success"),
    "external": ("Running (already open)", "success"),
    "failed": ("Failed", "error"),
}


class _TurnRow(Adw.ActionRow):
    """One visible position in the history. A turn can change in place."""

    def __init__(self):
        super().__init__(use_markup=False)
        self.icon = Gtk.Image()
        self.add_prefix(self.icon)

    def render(self, turn: Turn) -> None:
        title = turn.heard or ("Listening…" if turn.ok is None else "(nothing heard)")
        self.at = turn.at
        self.suffix = ""
        if turn.seconds is not None:
            self.suffix += f" · {turn.seconds:.1f} s"
        if turn.detail:
            self.suffix += f" · {turn.detail}"
        if self.get_title() != title:
            self.set_title(title)

        icon = TURN_ICONS[turn.ok]
        if self.icon.get_icon_name() != icon:
            self.icon.set_from_icon_name(icon)
            self.icon.remove_css_class("warning")
            self.icon.remove_css_class("success")
            if turn.ok is not None:
                self.icon.add_css_class("success" if turn.ok else "warning")

    def refresh_age(self, now: float) -> float | None:
        """Return seconds until the next label change, if any."""
        elapsed = max(0, now - self.at)
        minutes = int(elapsed // 60)
        if minutes >= 60:
            age = time.strftime("%H:%M", time.localtime(self.at))
        else:
            age = f"{minutes} min ago" if minutes else "just now"
        subtitle = age + self.suffix
        if self.get_subtitle() != subtitle:
            self.set_subtitle(subtitle)
        return 60 - elapsed % 60 if minutes < 60 else None


class StatusWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, on_action: Callable[[str], None]):
        super().__init__(application=app, title="Cachivache", icon_name=APP_ID)
        # The tray publishes IconThemePath separately. GTK needs its own
        # fallback when this copy runs without an installed icon theme.
        theme = Gtk.IconTheme.get_for_display(self.get_display())
        names = [APP_ID, *(icon_name(phase) for phase in Phase)]
        if ICON_DIR.is_dir() and not all(theme.has_icon(name) for name in names):
            theme.add_search_path(str(ICON_DIR))
        self.set_default_size(480, 680)
        self.on_action = on_action
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        manager = Adw.StyleManager.get_default()
        manager.connect_object("notify::high-contrast", StatusWindow._contrast, self)
        self._contrast()
        self.connect("close-request", self._close_status)

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        brand = Gtk.Box(spacing=8)
        brand.append(Gtk.Image(icon_name=APP_ID, pixel_size=24))
        self.brand_label = Gtk.Label(label="Cachivache", css_classes=["heading"])
        brand.append(self.brand_label)
        header.set_title_widget(brand)
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Menu")
        self.menu = Gtk.PopoverMenu.new_from_model(self._menu_model())
        self.menu_generation = 0
        self.menu.connect("map", self._menu_opened)
        menu_btn.set_popover(self.menu)
        header.pack_end(menu_btn)
        self.results = Gtk.ToggleButton(label="Results", visible=False)
        header.pack_start(self.results)
        view.add_top_bar(header)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        hero = Gtk.Box(spacing=24, css_classes=["cv-hero"])
        self.orb = Gtk.Box(valign=Gtk.Align.CENTER, hexpand=False, css_classes=["cv-orb"])
        self.orb_icon = Gtk.Image(pixel_size=46, hexpand=True, vexpand=True)
        self.orb.append(self.orb_icon)
        hero.append(self.orb)
        summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        hero.append(summary)
        self.headline = Gtk.Label(css_classes=["cv-headline"], xalign=0, wrap=True)
        summary.append(self.headline)
        self.hint = Gtk.Label(
            css_classes=["cv-hint"], wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, max_width_chars=32
        )
        summary.append(self.hint)
        self.primary = Gtk.Button(css_classes=["pill", "suggested-action"], halign=Gtk.Align.START, margin_top=12)
        self.primary.connect("clicked", lambda *_: self.on_action(self.primary_action))
        self.primary_action = "pause"
        summary.append(self.primary)
        page.append(hero)

        prefs = Adw.PreferencesPage()
        self.turns_group = Adw.PreferencesGroup(title="Recent requests")
        self.turns_empty = Adw.ActionRow(title="No recent requests", subtitle="Your spoken requests will appear here.")
        self.turns_empty.add_css_class("dim-label")
        self.turn_rows: list[_TurnRow] = []
        self._age_timer = 0
        self.connect("map", self._refresh_ages)
        self.connect("unmap", self._cancel_age_timer)
        self.turns_group.add(self.turns_empty)
        prefs.add(self.turns_group)

        self.svc_group = Adw.PreferencesGroup(title="Services")
        self.svc_rows: dict[str, tuple[Adw.ActionRow, Gtk.Label]] = {}
        for name, label in LABELS.items():
            row = Adw.ActionRow(title=label)
            word = Gtk.Label(css_classes=["cv-service", "dim-label"], valign=Gtk.Align.CENTER)
            row.add_suffix(word)
            self.svc_group.add(row)
            self.svc_rows[name] = (row, word)
        prefs.add(self.svc_group)
        page.append(prefs)
        prefs.set_vexpand(True)

        self.pages = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self.pages.add_named(page, "status")
        view.set_content(self.pages)
        self.set_content(view)
        self.results.connect("toggled", self._toggle_results)
        self.connect("unmap", lambda *_: self.results.set_active(False))

    def _close_status(self, *_):
        if self.results.get_active():
            self.on_action("dismiss_results")
        self.set_visible(False)
        return True

    def _menu_opened(self, _menu):
        # Opening and closing the menu can leave focus and size unchanged.
        self.menu_generation += 1

    def set_notice_waiting(self, waiting):
        self.brand_label.set_label("Click to continue" if waiting else "Cachivache")

    def attach_results(self, webview):
        self.pages.add_named(webview, "results")

    def detach_results(self, webview):
        self.results.set_active(False)
        self.pages.remove(webview)

    def set_results_available(self, available):
        if not available:
            self.results.set_active(False)
        self.results.set_visible(available)

    def _toggle_results(self, button):
        self.pages.set_visible_child_name("results" if button.get_active() else "status")

    def _cancel_age_timer(self, *_):
        if self._age_timer:
            GLib.source_remove(self._age_timer)
            self._age_timer = 0

    def _refresh_ages(self, *_):
        self._cancel_age_timer()
        now = time.time()
        delays = [row.refresh_age(now) for row in self.turn_rows]
        delay = min((d for d in delays if d is not None), default=None)
        if delay is not None and self.get_mapped():
            self._age_timer = GLib.timeout_add(math.ceil(delay * 1000), self._age_tick)

    def _age_tick(self):
        self._age_timer = 0
        self._refresh_ages()
        return GLib.SOURCE_REMOVE

    def _contrast(self, *_):
        if Adw.StyleManager.get_default().get_high_contrast():
            self.add_css_class("cv-contrast")
        else:
            self.remove_css_class("cv-contrast")

    def _menu_model(self):
        from gi.repository import Gio

        m = Gio.Menu()
        m.append("Restart", "app.restart")
        m.append("API keys…", "app.keys")
        m.append("Open logs folder", "app.logs")
        m.append("Quit Cachivache", "app.quit")
        return m

    def render(self, status: Status) -> None:
        for phase in Phase:
            self.orb.remove_css_class(phase.value)
        self.orb.add_css_class(status.phase.value)
        self.orb_icon.set_from_icon_name(icon_name(status.phase))
        self.headline.set_label(status.headline)
        self.hint.set_label(status.hint)
        self.hint.set_visible(bool(status.hint))
        if status.phase == Phase.PAUSED:
            self.primary_action, label = "resume", "Resume listening"
        elif status.phase in (Phase.OFF,) or (status.phase == Phase.ERROR and not status.services_running):
            self.primary_action, label = "start", "Start"
        elif status.phase == Phase.ERROR:
            self.primary_action, label = "restart", "Restart"
        else:
            self.primary_action, label = "pause", "Pause listening"
        self.primary.set_label(label)
        self.primary.set_sensitive(status.controls_available and status.phase != Phase.STARTING)

        turns = list(status.turns)[-6:]
        self.turns_empty.set_visible(not turns)
        while len(self.turn_rows) > len(turns):
            self.turns_group.remove(self.turn_rows.pop())
        for index, turn in enumerate(reversed(turns)):
            if index == len(self.turn_rows):
                row = _TurnRow()
                self.turns_group.add(row)
                self.turn_rows.append(row)
            self.turn_rows[index].render(turn)
        self._refresh_ages()

        for name, (row, word) in self.svc_rows.items():
            state = status.services.get(name)
            row.set_visible(state is not None)
            text, cls = SERVICE_WORDS.get(state or "stopped", (state or "", "dim-label"))
            for c in ("dim-label", "success", "error"):
                word.remove_css_class(c)
            word.add_css_class(cls)
            word.set_label(text)
