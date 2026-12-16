"""The stage window (ADR 0004): one prewarmed GTK 4 window hosting a WebKitGTK
6.0 view that shows cards with Codex's renderer. The page loads only from the
app's own cachivache-stage: scheme, may navigate nowhere else, and talks to
the host only through the "stage" script message handler. The host owns the
brain connection (StageLink) and forwards clicks after checking them.

create() returns None when WebKitGTK 6.0 is not installed: answers then stay
as notifications.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from .stage_page import SCHEME, START_URI, allowed_navigation, asset, page_message, receive_script  # noqa: E402

try:
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit  # noqa: E402
except (ValueError, ImportError):
    WebKit = None

OnAction = Callable[[str, str], None]


def available() -> bool:
    return WebKit is not None


class StageWindow:
    def __init__(self, app: Gtk.Application, on_action: OnAction):
        self.on_action = on_action
        self.loaded = False
        self.pending: list[dict] = []
        self.arrived: dict[str, float] = {}  # card id -> monotonic time it reached the host

        self.session = WebKit.NetworkSession.new_ephemeral()  # nothing kept on disk
        self.view = WebKit.WebView(network_session=self.session)
        context = self.view.get_context()
        context.register_uri_scheme(SCHEME, self._serve)
        settings = self.view.get_settings()
        settings.set_enable_developer_extras(False)
        settings.set_allow_file_access_from_file_urls(False)
        settings.set_allow_universal_access_from_file_urls(False)
        settings.set_enable_write_console_messages_to_stdout(False)
        manager = self.view.get_user_content_manager()
        manager.connect("script-message-received::stage", self._from_page)
        manager.register_script_message_handler("stage", None)
        self.view.connect("decide-policy", self._policy)
        self.view.connect("context-menu", lambda *_: True)  # no Reload or Inspect

        self.window = Gtk.ApplicationWindow(application=app, title="Cachivache")
        self.window.set_default_size(960, 600)
        self.window.set_hide_on_close(True)  # stays prewarmed
        self.window.set_child(self.view)
        self.view.load_uri(START_URI)

    # -- page plumbing ------------------------------------------------------
    def _serve(self, request) -> None:
        found = asset(request.get_path() or "")
        if found is None:
            request.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), "not found", Gio.IOErrorEnum.NOT_FOUND))
            return
        data, mime = found
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        request.finish(stream, len(data), mime)

    def _policy(self, _view, decision, kind) -> bool:
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if kind == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION or not allowed_navigation(uri):
                decision.ignore()
                return True
        return False

    def _from_page(self, _manager, value) -> None:
        msg = page_message(value.to_string() if value is not None else "")
        if msg is None:
            return
        kind = msg["type"]
        if kind == "loaded":
            self.loaded = True
            for queued in self.pending:
                self._run(queued)
            if any(m.get("type") == "card" for m in self.pending):
                self.window.present()
            self.pending.clear()
        elif kind == "empty":
            self.window.set_visible(False)
        elif kind == "painted":
            t0 = self.arrived.pop(msg["card"], None)
            if t0 is not None:
                # Card ids only, never content: for the speed log.
                print(
                    f"stage: card {msg['card']} {msg['state']} painted in {(time.monotonic() - t0) * 1000:.0f} ms",
                    file=sys.stderr,
                )
        elif kind == "card_action":
            self.on_action(msg["card"], msg["action"])

    def _run(self, msg: dict) -> None:
        self.view.evaluate_javascript(receive_script(msg), -1, None, None, None, None, None)

    # -- from the brain -----------------------------------------------------
    def show(self, msg: dict) -> None:
        """A card, dismiss or rejected message from StageLink (main thread)."""
        if msg.get("type") == "card":
            self.arrived[msg.get("id", "")] = time.monotonic()
        if self.loaded:
            self._run(msg)
            if msg.get("type") == "card":
                self.window.present()
        else:
            self.pending.append(msg)

    def clear(self) -> None:
        if self.loaded:
            self.view.evaluate_javascript(
                "window.cachivacheStage && window.cachivacheStage.clear();", -1, None, None, None, None, None
            )
        self.pending.clear()
        self.window.set_visible(False)


def create(app: Gtk.Application, on_action: OnAction) -> StageWindow | None:
    if WebKit is None:
        print("stage off: WebKitGTK 6.0 (gir1.2-webkit-6.0) is not installed", file=sys.stderr)
        return None
    return StageWindow(app, on_action)
