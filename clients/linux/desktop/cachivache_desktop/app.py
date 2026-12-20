"""Cachivache as one GNOME app: starts its parts, shows a top bar icon and a
status window, and stops everything it started on Quit.

    cachivache-app               start (or show the window if running)
    cachivache-app --background  start without opening the window (login)
    cachivache-app --quit        stop a running Cachivache
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

try:
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw  # noqa: E402

    from .window import StatusWindow  # noqa: E402
except (ValueError, ImportError):  # no GTK 4: tray and notifications only
    Adw = None
    StatusWindow = None

from . import APP_ID, ICON_DIR  # noqa: E402
from . import menu as menu_mod  # noqa: E402
from .config import LABELS, AppConfig, ConfigError, load  # noqa: E402
from .services import Supervisor  # noqa: E402
from .stage_link import LaunchToken, StageLink, stage_socket  # noqa: E402
from .state import Phase, Status, apply_client_line, icon_name  # noqa: E402
from .tray import Tray  # noqa: E402

BaseApp = Adw.Application if Adw else Gio.Application


def autostart_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / f"{APP_ID}.desktop"


def autostart_entry(launcher: str) -> str:
    exe = launcher.replace("\\", "\\\\").replace('"', '\\"')
    return (
        "[Desktop Entry]\nType=Application\nName=Cachivache\n"
        "Comment=Start Cachivache in the top bar at login\n"
        f'Exec="{exe}" --background\nIcon={APP_ID}\nTerminal=false\n'
        "X-GNOME-Autostart-enabled=true\nNoDisplay=true\nX-Cachivache-App=true\n"
    )


class CachivacheApp(BaseApp):
    def __init__(self, config: AppConfig | None, config_error: str = ""):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.config = config
        self.config_error = config_error
        self.status = Status(controls_available=config is not None)
        self.client_phase: Phase | None = None
        self.window = None
        self.tray: Tray | None = None
        self.supervisor: Supervisor | None = None
        self.launch: LaunchToken | None = None
        self.stage: StageLink | None = None
        self._stage_source: object | None = None
        self.stage_ready = False
        self.stage_window = None
        self.has_results = False
        self.unread_results = 0
        self.results_only = False
        self.stage_port: int | None = None
        self.quitting = False
        self.started = False
        self.launcher = os.environ.get("CACHIVACHE_LAUNCHER") or str(Path(sys.argv[0]).resolve())
        for name in ("show", "start", "pause", "resume", "restart", "keys", "logs", "autostart", "quit"):
            action = Gio.SimpleAction.new(name, None)
            if config is None and name in ("start", "pause", "resume", "restart", "keys", "logs"):
                action.set_enabled(False)
            action.connect("activate", lambda _a, _p, n=name: self.do(n))
            self.add_action(action)

    # -- lifecycle ----------------------------------------------------------
    def do_startup(self):
        BaseApp.do_startup(self)
        self.hold()  # live in the top bar with no window open
        # AppIndicators searches a custom path without the system theme
        # index. Point it directly at the bundled status SVGs.
        icons = ICON_DIR / "hicolor" / "scalable" / "status"
        self.tray = Tray(APP_ID, "Cachivache", self.do, lambda: self.do("show"), str(icons) if icons.is_dir() else "")
        if self.config is not None:
            try:
                self.launch = LaunchToken()
            except (OSError, RuntimeError) as e:
                # No stage this launch: answers stay as notifications.
                print(f"stage off: {e}", file=sys.stderr)
            launch_env = self.launch.env() if self.launch else None
            self.supervisor = Supervisor(self.config, self._line_from_thread, self._state_from_thread, launch_env)
            brain = next((s for s in self.config.services if s.name == "brain"), None)
            # The stage needs a GTK app (not tray-only), WebKitGTK 6.0, a launch
            # token and a brain port. The link to the brain starts only once
            # the page has loaded with its renderer: until then the brain sees
            # no stage and answers fall back to notifications.
            if Adw is not None and self.launch is not None and brain is not None and brain.port is not None:
                self.stage_port = brain.port
                try:
                    from . import stage_window

                    self.stage_window = stage_window.create(
                        self, self._stage_action, self._stage_page, self._stage_shown, on_results=self._stage_results
                    )
                except (ValueError, ImportError) as e:
                    print(f"stage off: {e}", file=sys.stderr)
            for svc in self.config.services:
                self.status.services[svc.name] = "stopped"
        else:
            self.status.phase, self.status.detail = Phase.ERROR, self.config_error
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda *_: (self.do("quit"), True)[1])
        self.refresh()

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        if "--quit" in args:
            self.do("quit")
            return 0
        first = not self.started
        if first:
            self.started = True
            if self.supervisor is not None:
                self.do("start")
        if "--background" not in args:
            self.do("show")
        return 0

    # -- events from worker threads --------------------------------------------
    def _line_from_thread(self, service: str, stream: str, line: str) -> None:
        if service == "client":
            GLib.idle_add(self._client_line, stream, line)

    def _state_from_thread(self, service: str, state: str, detail: str) -> None:
        GLib.idle_add(self._service_state, service, state, detail)

    def _stage_msg(self, msg: dict) -> bool:
        if msg.get("type") == "mask":
            seq, link = msg.get("seq"), self.stage
            if not isinstance(seq, int) or link is None:
                return False
            # Removing the embedded view would otherwise expose recent
            # requests on the status page just before a hosted capture.
            if self.window is not None:
                self.window.set_visible(False)
            if self.stage_window is None:
                link.send_masked(seq)  # nothing on screen to hide
            else:
                self.stage_window.mask(lambda: link.send_masked(seq))
            return False
        if self.stage_window is not None:
            self.stage_window.show(msg)
        return False

    def _stage_page(self, loaded: bool) -> None:
        """The page confirmed it can render (True) or went away (False)."""
        if loaded and self.stage is None and not self.quitting:
            # A stopped link can still have callbacks in GTK's idle queue.
            # Check ownership on delivery, before even handling a mask.
            source = self._stage_source = object()

            def deliver(callback, value):
                if self._stage_source is not source or self.quitting:
                    return GLib.SOURCE_REMOVE
                return callback(value)

            self.stage = StageLink(
                stage_socket(self.stage_port),
                self.launch.value,
                lambda msg: GLib.idle_add(deliver, self._stage_msg, msg),
                lambda ready: GLib.idle_add(deliver, self._stage_ready, ready),
            )
            self.stage.start()
        elif not loaded and self.stage is not None:
            link, self.stage = self.stage, None
            self._stage_source = None
            self.stage_ready = False
            # Off the main loop: stop() joins the worker. The brain then sees
            # no stage and answers fall back until the page loads again.
            threading.Thread(target=link.stop, daemon=True).start()

    def _stage_action(self, card: str, action: str) -> None:
        # Checked again by the brain's hub: live card, offered action.
        if self.stage is not None:
            self.stage.send_action(card, action)

    def _stage_shown(self, card: str, ack: str) -> None:
        if self.stage is not None and not self.quitting:
            self.stage.send_shown(card, ack)

    def _stage_results(self, available: bool, reveal: bool = False, *, unread: int) -> None:
        if not self.quitting and (self.has_results != available or self.unread_results != unread):
            # On Stop, never uncover the status history in a window that
            # appeared solely to show a spoken result.
            if not available and self.results_only and self.window.results.get_active():
                self.window.set_visible(False)
            self.has_results = available
            self.unread_results = unread
            self.refresh()

        if available and reveal and not self.quitting and StatusWindow is not None:
            self.show_window(results=True)

    def _stage_ready(self, ready: bool) -> bool:
        # Ready only after the brain accepted this launch's token; an adopted
        # brain without a stage, or one from an earlier launch, never is, and
        # answers stay as notifications.
        self.stage_ready = ready
        if not ready and self.stage_window is not None:
            self.stage_window.clear()  # the brain replays live cards on reconnect
        self.refresh()
        return False

    def _client_line(self, stream: str, line: str) -> bool:
        if apply_client_line(self.status, stream, line):
            self.client_phase = self.status.phase
            self.refresh()
        return False

    def _service_state(self, service: str, state: str, detail: str) -> bool:
        self.status.services[service] = state
        if service == "client" and state != "running":
            self.client_phase = None
        # The tray and any open status view already show the failure.
        # A retry must not post a banner or bring a window forward.
        self.refresh()
        return False

    # -- the one place that decides what is shown ------------------------------
    def compute_phase(self) -> tuple[Phase, str]:
        if self.config is None:
            return Phase.ERROR, self.config_error
        sup = self.supervisor
        states = self.status.services
        for name, state in states.items():
            if state == "failed" and not (name == "client" and sup and sup.paused):
                svc = sup.services[name] if sup else None
                why = svc.detail if svc else ""
                return (
                    Phase.ERROR,
                    f"{LABELS.get(name, name)} failed: {why}" if why else f"{LABELS.get(name, name)} failed",
                )
        for name, state in states.items():
            if state == "starting":
                return Phase.STARTING, f"Starting {LABELS.get(name, name).lower()}…"
        if sup and sup.paused and sup.running:
            return Phase.PAUSED, ""
        if states.get("client") == "running":
            if self.client_phase is None:
                return Phase.STARTING, "Waiting for the voice client…"
            return self.client_phase, self.status.detail
        if sup and sup.running:
            return Phase.STARTING, ""
        return Phase.OFF, ""

    def refresh(self) -> None:
        self.status.phase, self.status.detail = self.compute_phase()
        if self.tray:
            items = menu_mod.build(
                self.status,
                autostart_path().exists(),
                bool(self.config and self.config.keys_command),
                has_results=self.has_results,
                unread=self.unread_results,
            )
            hint = self.status.hint
            self.tray.update(
                icon_name(self.status.phase, has_results=self.unread_results > 0),
                self.status.phase == Phase.ERROR,
                f"Cachivache: {self.status.headline}",
                hint,
                items,
            )
        if self.window is not None:
            self.window.render(self.status)
            self.window.set_results_available(self.has_results)

    # -- actions ---------------------------------------------------------------
    def do(self, action: str) -> None:
        sup = self.supervisor
        if action == "show":
            self.show_window()
        elif action == "show_results":
            # Availability can outlive the last card during a notice swap.
            stage = self.stage_window
            if not self.quitting and self.has_results and stage is not None and stage.state.results:
                self.show_window(results=True)
        elif action == "show_status" and not self.quitting:
            # Only the explicit menu choice switches away from a visible card.
            if self.window is not None:
                self.window.results.set_active(False)
            self.show_window()
        elif action == "dismiss_results":
            if self.stage_window is not None:
                self.stage_window.dismiss_all()
        elif action == "quit":
            self.quit_all()
        elif action == "logs":
            if self.config:
                self.config.log_dir.mkdir(parents=True, exist_ok=True)
                Gio.AppInfo.launch_default_for_uri(self.config.log_dir.as_uri(), None)
        elif action == "autostart":
            p = autostart_path()
            if p.exists():
                p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix(".tmp")
                tmp.write_text(autostart_entry(self.launcher), encoding="utf-8")
                tmp.replace(p)
            self.refresh()
        elif action == "keys":
            self.open_keys()
        elif sup is None:
            # A queued control action is never a request to show status.
            return
        elif action == "start":
            self.in_thread(sup.start)
        elif action == "pause":
            sup.pause()
            self.refresh()
        elif action == "resume":
            self.in_thread(sup.resume)
            self.refresh()
        elif action == "restart":
            self.client_phase = None
            self.in_thread(sup.restart)

    def in_thread(self, fn) -> None:
        def run():
            fn()
            GLib.idle_add(lambda: (self.refresh(), False)[1])

        threading.Thread(target=run, daemon=True).start()

    def show_window(self, *, results: bool = False) -> None:
        if StatusWindow is None:
            n = Gio.Notification.new(f"Cachivache: {self.status.headline}")
            n.set_body(self.status.hint or self.status.detail or "Running in the top bar.")
            self.send_notification("status", n)
            return
        if self.window is None:
            self.window = StatusWindow(self, self.do)
            if self.stage_window is not None:
                self.stage_window.window.set_child(None)
                self.window.attach_results(self.stage_window.view)
        self.window.set_results_available(self.has_results)
        self.window.render(self.status)
        if results:
            # Select the result before mapping, so Recent requests never
            # flashes up. Do not ask the compositor for keyboard activation.
            if not self.window.get_visible():
                self.results_only = True
            self.window.results.set_active(True)
            self.window.set_visible(True)
        else:
            self.results_only = False
            self.window.present()

    def open_keys(self) -> None:
        cmd = self.config.keys_command if self.config else None
        if not cmd:
            return

        def run():
            code = subprocess.call(cmd, stdin=subprocess.DEVNULL)
            sup = self.supervisor
            brain = sup.services.get("brain") if sup else None
            # The brain reads keys when it starts: restart one we own to pick them up.
            if code == 0 and sup and sup.running and brain is not None and brain.ours:
                brain.stop()
                brain.start()
            GLib.idle_add(lambda: (self.refresh(), False)[1])

        threading.Thread(target=run, daemon=True).start()

    def quit_all(self) -> None:
        if self.quitting:
            return
        self.quitting = True
        if self.window is not None:
            self.window.set_visible(False)

        def run():
            if self.stage:
                self.stage.stop()
            if self.supervisor:
                self.supervisor.shutdown()
            if self.launch:
                self.launch.remove()
            GLib.idle_add(self._finish_quit)

        threading.Thread(target=run, daemon=True).start()

    def _finish_quit(self) -> bool:
        if self.stage_window is not None:
            if self.window is not None:
                self.window.detach_results(self.stage_window.view)
            self.stage_window.close()
            self.stage_window = None
        if self.tray:
            self.tray.close()
        self.release()
        self.quit()
        return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if "--help" in argv or "-h" in argv:
        print(__doc__.strip())
        return 0
    try:
        config, error = load(), ""
    except ConfigError as e:
        config, error = None, str(e)
        print(f"cachivache: {error}", file=sys.stderr)
    app = CachivacheApp(config, error)
    return app.run(argv)


if __name__ == "__main__":
    sys.exit(main())
