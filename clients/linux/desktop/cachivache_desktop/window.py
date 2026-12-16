"""The status window: what Cachivache is doing, what it heard, and its parts.

GTK 4 + libadwaita, so it follows the system's light or dark style and accent
colour. Closing it keeps Cachivache running in the top bar.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from . import APP_ID  # noqa: E402
from .config import LABELS  # noqa: E402
from .state import Phase, Status, icon_name  # noqa: E402

CSS = """
.cv-hero { padding: 28px 24px 18px 24px; }
.cv-orb {
  min-width: 112px; min-height: 112px; border-radius: 999px;
  background: radial-gradient(circle at 50% 40%, alpha(@accent_bg_color, 0.30), alpha(@accent_bg_color, 0.04) 70%);
  box-shadow: 0 0 0 1px alpha(@accent_bg_color, 0.25), 0 0 32px alpha(@accent_bg_color, 0.20);
  transition: box-shadow 300ms ease, background 300ms ease;
}
.cv-orb .cv-orb-icon { color: @accent_color; }
.cv-orb.hearing {
  box-shadow: 0 0 0 2px alpha(@accent_bg_color, 0.70), 0 0 56px alpha(@accent_bg_color, 0.55);
  animation: cv-pulse 1.1s ease-in-out infinite;
}
.cv-orb.working { box-shadow: 0 0 0 2px alpha(@accent_bg_color, 0.55), 0 0 40px alpha(@accent_bg_color, 0.35); }
.cv-orb.paused, .cv-orb.off, .cv-orb.starting { background: alpha(@view_fg_color, 0.05); box-shadow: 0 0 0 1px alpha(@view_fg_color, 0.10); }
.cv-orb.paused .cv-orb-icon, .cv-orb.off .cv-orb-icon, .cv-orb.starting .cv-orb-icon { color: alpha(@view_fg_color, 0.55); }
.cv-orb.error { background: alpha(@error_bg_color, 0.12); box-shadow: 0 0 0 1px alpha(@error_bg_color, 0.45), 0 0 32px alpha(@error_bg_color, 0.25); }
.cv-orb.error .cv-orb-icon { color: @error_color; }
@keyframes cv-pulse {
  0% { box-shadow: 0 0 0 2px alpha(@accent_bg_color, 0.70), 0 0 24px alpha(@accent_bg_color, 0.35); }
  50% { box-shadow: 0 0 0 4px alpha(@accent_bg_color, 0.85), 0 0 64px alpha(@accent_bg_color, 0.65); }
  100% { box-shadow: 0 0 0 2px alpha(@accent_bg_color, 0.70), 0 0 24px alpha(@accent_bg_color, 0.35); }
}
.cv-headline { font-size: 22pt; font-weight: 800; letter-spacing: -0.02em; }
.cv-keys { font-family: monospace; font-weight: 700; padding: 2px 8px; border-radius: 6px;
           background: alpha(@view_fg_color, 0.08); }
"""

SERVICE_WORDS = {
    "stopped": ("Stopped", "dim-label"),
    "starting": ("Starting…", "dim-label"),
    "running": ("Running", "success"),
    "external": ("Running (already open)", "success"),
    "failed": ("Failed", "error"),
}


def _ago(t: float) -> str:
    s = int(time.time() - t)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    return time.strftime("%H:%M", time.localtime(t))


class StatusWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, on_action: Callable[[str], None]):
        super().__init__(application=app, title="Cachivache", icon_name=APP_ID)
        self.set_default_size(440, 640)
        self.on_action = on_action
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.connect("close-request", lambda *_: (self.set_visible(False), True)[1])

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Menu")
        menu = Gtk.PopoverMenu.new_from_model(self._menu_model())
        menu_btn.set_popover(menu)
        header.pack_end(menu_btn)
        view.add_top_bar(header)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # Hero: the state at a glance.
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        hero.add_css_class("cv-hero")
        self.orb = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.orb.add_css_class("cv-orb")
        self.orb_icon = Gtk.Image(pixel_size=56, hexpand=True, vexpand=True, css_classes=["cv-orb-icon"])
        self.orb.append(self.orb_icon)
        hero.append(self.orb)
        self.headline = Gtk.Label(css_classes=["cv-headline"])
        hero.append(self.headline)
        self.hint = Gtk.Label(
            css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=40
        )
        hero.append(self.hint)
        self.primary = Gtk.Button(css_classes=["pill", "suggested-action"], halign=Gtk.Align.CENTER, margin_top=6)
        self.primary.connect("clicked", lambda *_: self.on_action(self.primary_action))
        self.primary_action = "pause"
        hero.append(self.primary)
        page.append(hero)

        prefs = Adw.PreferencesPage()
        self.turns_group = Adw.PreferencesGroup(title="Recent requests")
        self.turns_empty = Adw.ActionRow(title="Nothing yet", subtitle="Requests you speak show up here")
        self.turns_empty.add_css_class("dim-label")
        self.turn_rows: list[Adw.ActionRow] = []
        self.turns_group.add(self.turns_empty)
        prefs.add(self.turns_group)

        self.svc_group = Adw.PreferencesGroup(title="Parts")
        self.svc_rows: dict[str, tuple[Adw.ActionRow, Gtk.Label]] = {}
        for name, label in LABELS.items():
            row = Adw.ActionRow(title=label)
            word = Gtk.Label(css_classes=["dim-label"])
            row.add_suffix(word)
            self.svc_group.add(row)
            self.svc_rows[name] = (row, word)
        prefs.add(self.svc_group)
        page.append(prefs)
        prefs.set_vexpand(True)

        view.set_content(page)
        self.set_content(view)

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
        self.hint.set_label(status.hint or " ")
        if status.phase == Phase.PAUSED:
            self.primary_action, label = "resume", "Resume listening"
        elif status.phase in (Phase.OFF,) or (status.phase == Phase.ERROR and not status.services_running):
            self.primary_action, label = "start", "Start"
        elif status.phase == Phase.ERROR:
            self.primary_action, label = "restart", "Restart"
        else:
            self.primary_action, label = "pause", "Pause listening"
        self.primary.set_label(label)
        self.primary.set_sensitive(status.phase != Phase.STARTING)

        for row in self.turn_rows:
            self.turns_group.remove(row)
        self.turn_rows = []
        self.turns_empty.set_visible(not status.turns)
        for t in list(status.turns)[::-1][:6]:
            title = t.heard or ("Listening…" if t.ok is None else "(nothing heard)")
            bits = [_ago(t.at)]
            if t.seconds is not None:
                bits.append(f"{t.seconds:.1f} s")
            if t.detail:
                bits.append(t.detail)
            row = Adw.ActionRow(title=GLib_escape(title), subtitle=GLib_escape(" · ".join(bits)))
            icon = {None: "content-loading-symbolic", True: "object-select-symbolic", False: "dialog-warning-symbolic"}[
                t.ok
            ]
            img = Gtk.Image(icon_name=icon)
            if t.ok is False:
                img.add_css_class("warning")
            elif t.ok:
                img.add_css_class("success")
            row.add_prefix(img)
            self.turns_group.add(row)
            self.turn_rows.append(row)

        for name, (row, word) in self.svc_rows.items():
            state = status.services.get(name)
            row.set_visible(state is not None)
            text, cls = SERVICE_WORDS.get(state or "stopped", (state or "", "dim-label"))
            for c in ("dim-label", "success", "error"):
                word.remove_css_class(c)
            word.add_css_class(cls)
            word.set_label(text)


def GLib_escape(text: str) -> str:  # noqa: N802 - rows take markup
    from gi.repository import GLib

    return GLib.markup_escape_text(text)
