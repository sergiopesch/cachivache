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
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .stage_page import SCHEME, START_URI, FrameTimes, PageState, allowed_navigation, asset, receive_script  # noqa: E402

try:
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit  # noqa: E402
except (ValueError, ImportError):
    WebKit = None

OnShown = Callable[[str, str], None]
OnAction = Callable[[str, str], None]
OnPage = Callable[[bool], None]  # True: page loaded and renderer present; False: page gone


def available() -> bool:
    return WebKit is not None


def _sync_contrast(view, *_):
    # Only a boolean crosses the bridge. Reapply it after a page reload.
    enabled = "true" if Adw.StyleManager.get_default().get_high_contrast() else "false"
    script = f'document.documentElement.classList.toggle("cc-high-contrast", {enabled})'
    view.evaluate_javascript(script, -1, None, None, None, None, None)


class StageWindow:
    def __init__(
        self,
        app: Gtk.Application,
        on_action: OnAction,
        on_page: OnPage,
        on_shown: OnShown | None = None,
        *,
        on_results=None,
    ):
        self.on_action = on_action
        self.on_page = on_page
        self.on_shown = on_shown
        self.on_results = on_results
        self.state = PageState(time.monotonic, embedded=on_results is not None)

        self.session = WebKit.NetworkSession.new_ephemeral()  # nothing kept on disk
        # A scheme handler lives as long as its context. Keep it local to
        # the view so WebKit can release the Python callback before exit.
        context = WebKit.WebContext.new()
        context.register_uri_scheme(SCHEME, self._serve)
        self.view = WebKit.WebView(network_session=self.session, web_context=context)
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
        # The page is gone if its web process dies or it starts loading again:
        # the app stops counting as a stage until "loaded" comes back.
        self.view.connect("web-process-terminated", self._terminated)
        self.view.connect("load-changed", self._load_changed)
        self._mapping = None
        self._waiting_window = None
        self._confirmation = None
        self._sampling_notice = None
        self.view.connect("map", self._watch_mapping)
        self.view.connect("unmap", self._unmapped)

        self.window = Gtk.ApplicationWindow(application=app, title="Cachivache")
        self.window.set_default_size(960, 600)
        self.window.connect("close-request", self._close_request)
        self.window.set_child(self.view)
        self._contrast_handler = Adw.StyleManager.get_default().connect_object(
            "notify::high-contrast", _sync_contrast, self.view
        )
        self.view.load_uri(START_URI)

    def _close_request(self, _window) -> bool:
        self.dismiss_all()
        return True  # keep the prewarmed window for the next request

    def dismiss_all(self) -> None:
        self._apply(self.state.close_window())

    def close(self) -> None:
        """Release the prewarmed stage on final quit, never on Dismiss."""
        Adw.StyleManager.get_default().disconnect(self._contrast_handler)
        manager = self.view.get_user_content_manager()
        manager.unregister_script_message_handler("stage")
        manager.disconnect_by_func(self._from_page)
        self.view.disconnect_by_func(self._terminated)
        self.view.disconnect_by_func(self._load_changed)
        self.view.disconnect_by_func(self._watch_mapping)
        self.view.disconnect_by_func(self._unmapped)
        self._forget_mapping()
        self._cancel_confirmation()
        self.window.disconnect_by_func(self._close_request)
        self.window.destroy()

    # -- page plumbing ------------------------------------------------------
    @staticmethod
    def _serve(request) -> None:
        found = asset(request.get_path() or "")
        if found is None:
            request.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), "not found", Gio.IOErrorEnum.NOT_FOUND))
            return
        data, mime = found
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        request.finish(stream, len(data), mime)

    @staticmethod
    def _policy(_view, decision, kind) -> bool:
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if kind == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION or not allowed_navigation(uri):
                decision.ignore()
                return True
        return False

    def _terminated(self, *_) -> None:
        self._apply(self.state.gone())

    def _load_changed(self, _view, event) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            _sync_contrast(self.view)
        if event == WebKit.LoadEvent.STARTED and self.state.loaded:
            self._apply(self.state.gone())

    def _from_page(self, _manager, value) -> None:
        raw = value.to_string() if value is not None else ""
        self._apply(self.state.from_page(raw, mapped=self._mapped()))

    def _watch_mapping(self, view):
        # On Wayland the WebView can report a heading before its native
        # surface maps. That observation is discarded. Ask for a fresh one
        # when the surface catches up, never replay a paint or disclosure.
        surface = view.get_root().get_surface()
        if self.on_results is not None and surface is not None and not surface.get_mapped():
            self._mapping = (surface, surface.connect("notify::mapped", self._surface_mapped))
        elif self._mapped():
            self._start_notice_paint()

    def _start_notice_paint(self):
        # On remap both GTK and WebKit can still have the previous size.
        # Track layout on every embedded map. A notice can arrive while
        # GTK is still allocating the window for a different card.
        if self.on_results is None:
            return
        clock = self.view.get_frame_clock()
        if clock.get_frame_counter() <= 0:
            # A new surface can stall after its first paint while Shell
            # starts up. Don't start sampling against that first layout.
            self._mapping = (clock, clock.connect_after("after-paint", self._first_paint))
            clock.request_phase(Gdk.FrameClockPhase.AFTER_PAINT)
            return
        self._wait_for_layout(clock)

    def _first_paint(self, clock):
        self._forget_mapping()
        self._wait_for_layout(clock)

    def _wait_for_layout(self, clock):
        self._mapping = (clock, clock.connect_after("layout", self._laid_out))
        clock.request_phase(Gdk.FrameClockPhase.LAYOUT)

    def _laid_out(self, _clock):
        self._forget_mapping()
        # Unmap, Stop or a replacement can retire the notice while we wait.
        seq = self.state.pending_notice
        if seq is not None and self._mapped() and not self._wait_for_notice_view():
            self._sampling_notice = self._notice_sample()
            script = f"window.cachivacheStage?.startNoticePaint({seq})"
            self.view.evaluate_javascript(script, -1, None, None, None, None, None)

    def _notice_sample(self):
        return self.state.paint_seq, self.view.get_width(), self.view.get_height(), self.view.get_root().menu_generation

    def _cancel_confirmation(self):
        if self._confirmation is not None:
            tick, timeout = self._confirmation
            self._confirmation = None
            self.view.remove_tick_callback(tick)
            GLib.source_remove(timeout)

    def _notice_active(self):
        # Wayland can deliver frames for just the exposed title bar.
        # Require compositor activation without asking for it. X11
        # may have no window manager to report that state.
        surface = self.view.get_root().get_surface()
        return surface.get_display().__gtype__.name == "GdkX11Display" or bool(
            surface.get_state() & Gdk.ToplevelState.FOCUSED
        )

    def _wait_for_notice_view(self):
        # GTK can keep the window active while its menu covers the text.
        # Wait for unmap, including the closing animation, then recheck
        # activation and layout before letting WebKit take either sample.
        window = self.view.get_root()
        if window.menu.get_mapped():
            self._waiting_window = window
            self._mapping = (window.menu, window.menu.connect_after("unmap", self._menu_closed))
            return True
        # A spoken request can reveal Results behind another app. Defer
        # the first samples until activation, within the original request
        # budget. Never restart a check that has already sampled the page.
        if self._notice_active():
            return False
        self._waiting_window = window
        surface = window.get_surface()
        self._mapping = (surface, surface.connect("notify::state", self._activation_changed))
        self._waiting_window.set_notice_waiting(True)
        return True

    def _menu_closed(self, _menu):
        self._forget_mapping()
        if self._mapped():
            self._wait_for_layout(self.view.get_frame_clock())

    def _activation_changed(self, _surface, _prop):
        if self._mapped() and self._notice_active():
            self._forget_mapping()
            self._wait_for_layout(self.view.get_frame_clock())

    def _confirm_after_frame(self, cid, ack):
        # Mutter can leave a minimised WebView mapped without reporting
        # MINIMIZED. One tick can already be queued. Request a redraw
        # and require the frame clock to advance again before confirming.
        self._cancel_confirmation()
        sample = self._sampling_notice
        # Drop a stalled check rather than confirming it on a later restore.
        limit_ms = 1000
        deadline = time.monotonic() + limit_ms / 1000
        first = True

        def check(view, _clock):
            nonlocal first
            valid = (
                time.monotonic() < deadline
                and self._mapped()
                and self._notice_active()
                and not view.get_root().menu.get_mapped()
                and not view.get_root().is_suspended()
                and cid in self.state.live
                and sample == self._notice_sample()
            )
            if valid and first:
                first = False
                view.queue_draw()
                return GLib.SOURCE_CONTINUE
            self._confirmation = None
            GLib.source_remove(timeout)
            if valid:
                self.on_shown(cid, ack)
            return GLib.SOURCE_REMOVE

        def expire():
            self._confirmation = None
            self.view.remove_tick_callback(tick)
            return GLib.SOURCE_REMOVE

        tick = self.view.add_tick_callback(check)
        timeout = GLib.timeout_add(limit_ms, expire)
        self._confirmation = tick, timeout

    def _unmapped(self, _view):
        self._cancel_confirmation()
        self._forget_mapping()
        # A reply from this view can arrive after Results reopens at a
        # different size. Notices still waiting for layout can start then.
        if self._sampling_notice is not None:
            self.state.interrupt_notice(self._sampling_notice[0])
            self._sampling_notice = None

    def _forget_mapping(self):
        if self._mapping is not None:
            source, handler = self._mapping
            self._mapping = None
            source.disconnect(handler)
        if self._waiting_window is not None:
            self._waiting_window.set_notice_waiting(False)
            self._waiting_window = None

    def _surface_mapped(self, surface, _prop):
        if surface.get_mapped():
            self._forget_mapping()
            if not self._mapped():
                return
            self._start_notice_paint()
            if self.state.unread:
                script = "window.cachivacheStage?.observeHeadings()"
                self.view.evaluate_javascript(script, -1, None, None, None, None, None)

    def _mapped(self):
        root = self.view.get_root()
        surface = root.get_surface() if root else None
        return (
            self.view.get_mapped()
            and surface is not None
            and surface.get_mapped()
            and not surface.get_state() & Gdk.ToplevelState.MINIMIZED
        )

    def _apply(self, effects) -> None:
        if self._waiting_window is not None and self.state.pending_notice is None:
            self._forget_mapping()
        for effect in effects:
            what = effect[0]
            if what == "run":
                msg = effect[1]
                notice = (
                    msg.get("kind") in ("camera", "tryon")
                    and self.state.pending_notice is not None
                    and msg.get("paint_seq") == self.state.paint_seq
                )
                wait = notice and (self._mapping is not None or not self._mapped() or self._wait_for_notice_view())
                if notice and not wait:
                    self._sampling_notice = self._notice_sample()
                script = receive_script(msg, wait_for_map=wait)
                self.view.evaluate_javascript(script, -1, None, None, None, None, None)
            elif what in ("present", "hide", "results"):
                if self.on_results is not None:
                    # In the desktop app, only an explicit user action can
                    # reveal the view inside the existing status window.
                    self.on_results(what != "hide", *effect[1:], unread=self.state.unread if what != "hide" else 0)
                elif what == "present":
                    self.window.present()  # standalone renderer fixtures
                else:
                    self.window.set_visible(False)
            elif what == "clear":
                self.view.evaluate_javascript(
                    "window.cachivacheStage && window.cachivacheStage.clear();", -1, None, None, None, None, None
                )
            elif what == "page":
                self.on_page(effect[1])
            elif what == "action":
                self.on_action(effect[1], effect[2])
            elif what == "painted":
                # No product names, image data or URLs in the local log.
                timing = ""
                if isinstance(effect[-1], FrameTimes):
                    first, gap = effect[-1]
                    timing = f" first_callback={first / 1000:.1f} ms frame_gap={gap / 1000:.1f} ms"
                    effect = effect[:-1]
                suffix = f" thumbnails={effect[4]}" if len(effect) >= 5 else ""
                if len(effect) == 7:
                    suffix += f" thumbnails_next={effect[5]} thumbnails_expected={effect[6]}"
                elapsed = effect[3] * 1000
                print(
                    f"stage: card {effect[1]} {effect[2]} painted in {elapsed:.0f} ms{timing}{suffix}", file=sys.stderr
                )
            elif what == "disclosed" and self.on_shown is not None:
                # The window can also shrink without unmapping while
                # the reply is in transit. A stale check cannot confirm.
                if self._mapped():
                    if self.on_results is None:
                        self.on_shown(effect[1], effect[2])
                    elif self._sampling_notice == self._notice_sample():
                        self._confirm_after_frame(effect[1], effect[2])
            elif what == "working_latency":
                print(f"stage: working card acceptance to paint {effect[1] * 1000:.1f} ms", file=sys.stderr)

    # -- from the brain -----------------------------------------------------
    def show(self, msg: dict) -> None:
        """A card, dismiss or rejected message from StageLink (main thread)."""
        self._apply(self.state.from_brain(msg))

    def mask(self, done: Callable[[], None]) -> None:
        """Hide the window and remove every card from the page (pixels and
        accessibility tree), then call done(); not called if clearing fails,
        so the brain refuses the capture instead (ADR 0003)."""
        self._apply(self.state.mask())
        if not self.state.loaded:
            done()  # no renderer: the page never held a card
            return

        def finished(view, result, *_):
            try:
                view.evaluate_javascript_finish(result)
            except GLib.Error as e:
                print(f"stage: could not clear the page for a capture: {e.message}", file=sys.stderr)
                return
            done()

        self.view.evaluate_javascript("window.cachivacheStage.clear(); true;", -1, None, None, None, finished, None)

    def clear(self) -> None:
        self._apply(self.state.disconnected())


def create(
    app, on_action: OnAction, on_page: OnPage, on_shown: OnShown | None = None, *, on_results
) -> StageWindow | None:
    if WebKit is None:
        print("stage off: WebKitGTK 6.0 (gir1.2-webkit-6.0) is not installed", file=sys.stderr)
        return None
    if not isinstance(app, Gtk.Application):  # tray-only app (no GTK 4 / libadwaita)
        return None
    return StageWindow(app, on_action, on_page, on_shown, on_results=on_results)
