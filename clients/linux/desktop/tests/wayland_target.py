"""Synthetic GTK client for wayland_target.mjs on a private display and bus."""

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

if os.environ.get("WAYLAND_DISPLAY") != "cv-target-test" or os.environ.get("GSETTINGS_BACKEND") != "memory":
    raise SystemExit("Only run inside the headless Shell fixture")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cachivache_desktop.app import CachivacheApp, GLib, StatusWindow  # noqa: E402
from gi.repository import Gio, Gtk  # noqa: E402
from shell.result_request import ShellPageState  # noqa: E402
from shell.reveal_sender import RevealSender  # noqa: E402

# The private Shell launches this child directly. Never learn the parent
# from a later command or adopt a different launcher after reparenting.
launcher_pid = os.getppid()
app = CachivacheApp(None, "Synthetic configuration")
if not app.register() or app.get_is_remote():
    raise SystemExit("Expected an unused private bus")

# Same process, bus connection, application and title. Only the shared
# status window should match, even when the other one is already focused.
other = Gtk.ApplicationWindow(application=app, title="Cachivache")
other.set_default_size(240, 180)
app.window = StatusWindow(app, app.do)
cancel_switch = os.environ.get("CACHIVACHE_TEST_CANCEL_SWITCH") == "1"
cancel_delivery = os.environ.get("CACHIVACHE_TEST_CANCEL_DELIVERY") == "1"
wait_for_headings = (
    os.environ.get("CACHIVACHE_TEST_CANCEL_OBSERVED") == "1" or os.environ.get("CACHIVACHE_TEST_CANCEL_OVERLAP") == "1"
)
cancelled = cancel_switch or cancel_delivery or wait_for_headings
tray_start = None
page_ready = None
minimum_age_us = 350_000 if os.environ.get("CACHIVACHE_TEST_SURFACE") == "tray-settled" else 0


def on_page(loaded):
    global page_ready
    page_ready = GLib.get_monotonic_time() if loaded else None


def on_results(available, reveal=False, *, unread):
    global confirming, populating, tray_start
    shown = GLib.get_monotonic_time() if tray_start is not None else None
    app._stage_results(available, reveal, unread=unread)
    results = app.stage_window.state.results
    if (ready_request or awaiting_confirmation) and unread != len(results):
        raise RuntimeError("view counted before Shell confirmation")
    if shown is not None:
        if not available or reveal or app.window.get_visible() or result.get_mapped():
            raise RuntimeError("timed answer was not delivered in the background")
        if results != {"c_timed"} or unread != 1 or app.unread_results != 1:
            raise RuntimeError("expected one unread background answer")
        print(f"tray-timing {page_ready} {tray_start} {shown}", flush=True)
        tray_start = None
    elif populating:
        if result.get_mapped() or results != prior or unread != 1:
            raise RuntimeError("previous answer did not stay unread behind status")
        populating = False
        print("populate", flush=True)
    elif "c_late" in results:
        expected = (prior if cancel_switch else delivered_ids) | {"c_late"}
        expected_unread = len(expected) if cancelled else 1
        if app.window.get_visible() or unread != expected_unread or results != expected:
            raise RuntimeError("hidden update reopened the view or lost a result")
        print("background", flush=True)
    elif confirming is not None and "c_first" in results and not unread:
        # Only one reply, even if WebKit reports the same state again.
        request, confirming = confirming, None
        print(f"confirm {request}", flush=True)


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
    from cachivache_desktop.stage_page import page_message
    from cachivache_desktop.stage_window import StageWindow

    class FixtureStage(StageWindow):
        # The old heading can reappear as soon as GTK switches pages,
        # even when Shell has already hidden the actor. Hold observations
        # from the switch through confirmation, one per fixture answer.
        def __init__(self, *args, **kwargs):
            self.open_start = self.open_paint = None
            self.held = {}
            self.resetting_tray = False
            super().__init__(*args, **kwargs)

        def _from_page(self, manager, value):
            if ready_request or awaiting_confirmation:
                raw = value.to_string() if value is not None else ""
                message = page_message(raw)
                if message and message["type"] == "viewed":
                    cid = message["card"]
                    live = self.state.live.get(cid)
                    if (
                        cid in self.state.results
                        and live
                        and live.paint_seq == message["paint_seq"]
                        and live.state == message["state"]
                        and self._mapped()
                    ):
                        new_heading = cid not in self.held
                        self.held[cid] = raw
                        # Notify Shell after the last matching heading arrives,
                        # while confirmation is still outstanding. Never send text.
                        if wait_for_headings and new_heading and self.held.keys() == delivered_ids:
                            print(f"observed {awaiting_confirmation}", flush=True)
                    return
            super()._from_page(manager, value)
            if self.resetting_tray and value is not None and page_message(value.to_string()) == {"type": "empty"}:
                self.resetting_tray = False
                if self.state.live or app.has_results or app.unread_results:
                    raise RuntimeError("dismissal left an answer in the stage or tray")
                print("tray-reset", flush=True)

        def open_answer(self):
            if self._mapped() or app.window.get_visible() or app.unread_results != 1:
                raise RuntimeError("expected an unread answer before opening")
            if self.state.results != {"c_timed"} or self.state.unread != 1 or "c_timed" not in self.state.arrived:
                raise RuntimeError("expected a hidden answer awaiting its first paint")
            self.open_paint = None
            row = next(item for item in app.tray.items if item.label == "Show results (1)")
            bus = app.get_dbus_connection()
            self.open_start = GLib.get_monotonic_time()
            bus.call(
                bus.get_unique_name(),
                "/MenuBar",
                "com.canonical.dbusmenu",
                "Event",
                GLib.Variant("(isvu)", (row.id, "clicked", GLib.Variant("s", ""), 0)),
                None,
                Gio.DBusCallFlags.NONE,
                1000,
                None,
            )

        def _apply(self, effects):
            super()._apply(effects)
            if self.open_start is None:
                return
            # Only the validated paint effect counts. The heading observation
            # may arrive on either side of it. Neither alone completes the test.
            if any(effect[:3] == ("painted", "c_timed", "ready") for effect in effects):
                if not self._mapped():
                    raise RuntimeError("painted a hidden answer")
                self.open_paint = GLib.get_monotonic_time()
            if self.open_paint is None or self.state.unread:
                return
            if not self._mapped() or self.state.results != {"c_timed"} or not app.has_results or app.unread_results:
                raise RuntimeError("opening lost the answer or left it unread")
            print(f"tray-open {page_ready} {self.open_start} {self.open_paint}", flush=True)
            self.open_start = None

        def confirm(self):
            held, self.held = self.held, {}
            for raw in held.values():
                self._apply(self.state.from_page(raw, mapped=self._mapped()))

    app.stage_window = FixtureStage(app, lambda *_: None, on_page, on_results=on_results)
    app.stage_window.window.set_child(None)
    result = app.stage_window.view
else:
    result = Gtk.Label()
app.window.attach_results(result)
print(json.dumps(dict(sender=app.get_dbus_connection().get_unique_name(), statusId=app.window.get_id())), flush=True)


# One trusted pipe per launch. The shared window, PID and GTK ID stay
# the same across requests, so none of them identifies a withdrawal.
prior = {"c_prior"} if os.environ.get("CACHIVACHE_TEST_POPULATED") == "1" else set()
delivered_ids = prior | {"c_first"}
populating = False
active_request = None
pending_request = None
ready_request = None
awaiting_confirmation = confirming = None


def forget_request(*_):
    global active_request, pending_request, ready_request, awaiting_confirmation, confirming
    active_request = pending_request = ready_request = awaiting_confirmation = confirming = None
    if app.stage_window:
        app.stage_window.held.clear()


result.connect("unmap", forget_request)


# One real sender for the lifetime of the synthetic GTK child.
sender = RevealSender()
page = ShellPageState(time.monotonic, sender)
renderer = app.stage_window if os.environ.get("CACHIVACHE_TEST_SURFACE") == "lifecycle" else None
if renderer is not None:
    # The private fixture has not started the GTK main loop yet.
    renderer.state = page
else:
    page.from_page('{"type":"loaded"}')
held = None
replacement_mark = None


def start_delivery(destination, path):
    sent = 0

    def emit(member, number):
        nonlocal sent
        sent += 1
        app.get_dbus_connection().emit_signal(
            destination,
            path if member == "Reveal" else "/test",
            "org.example.CachivacheTest",
            member,
            GLib.Variant("(u)", (number,)),
        )

    def disabled():
        # Run the old callback before a new bind could hide a missed reset.
        before = sent
        if held is not None:
            held()
        quiet = sent == before and sender.queue() is None
        print(f"disabled {path}" if quiet else "still bound", flush=True)

    sender.watch(
        app.get_dbus_connection(),
        app.get_application_id(),
        destination,
        path,
        launcher_pid,
        lambda number: emit("Reveal", number),
        deliver,
        disabled,
        cancel=emit,
    )
    return GLib.SOURCE_REMOVE


def deliver():
    # Run the old GTK callback before reserving any new number. Otherwise
    # replacement alone could hide a missing reset on rebind.
    if held is not None:
        held()
    # Shell holds both messages before placement. Exercise the stage's
    # actual withdrawal path after each signal has left GTK.
    sender.queue()()
    page.stop()
    sender.queue()()
    page.mask()
    mark = begin_answer("c_answer")
    finish_answer("c_answer", mark, "14 C")


def begin_answer(cid):
    mark = time.monotonic_ns() // 1000
    working = dict(
        type="card",
        id=cid,
        title="Weather",
        actions=[],
        private=False,
        kind="status",
        state="pending",
        data=dict(variant="working", accepted_mono_us=mark),
    )
    if renderer is not None:
        renderer.show(working)
    else:
        page.from_brain(working)
    return mark


def finish_answer(cid, mark, text):
    # Only the first matching shown reply can send a reveal.
    card = dict(type="card", id=cid, title="Weather", actions=[], private=False)
    data = dict(text=text, sources=[])
    response = dict(card, kind="answer", state="ready", data=dict(data, reveal_mono_us=mark))
    if renderer is not None:
        renderer.show(response)
        return

    # Without WebKit, simulate a duplicate reply and an unmarked replay too.
    for update in (response, dict(response, data=data)):
        page.from_brain(update)
        shown = json.dumps(dict(type="shown", card=card["id"], state="ready", paint_seq=page.paint_seq))
        for _ in range(2):
            if page.from_page(shown) != [("present", False)]:
                raise RuntimeError("Shell delivery requested a GTK window")
            app._stage_results(True, unread=page.unread)
    # Wait for Shell to allocate or paint before sending the next request.


def time_answer():
    global tray_start
    # A live stage accepts cards only after the renderer has loaded.
    if page_ready is None or not app.stage_window.state.loaded:
        return GLib.SOURCE_CONTINUE
    # Only the control run waits. Keep that wait outside the measured path.
    start = GLib.get_monotonic_time()
    remaining = minimum_age_us - (start - page_ready)
    if remaining > 0:
        GLib.timeout_add((remaining + 999) // 1000, time_answer)
        return GLib.SOURCE_REMOVE
    tray_start = start
    answer("c_timed")
    return GLib.SOURCE_REMOVE


def command(_source, _condition):
    global active_request, pending_request, ready_request, awaiting_confirmation, confirming
    global populating, held, replacement_mark
    line = sys.stdin.readline().removesuffix("\n")
    command_name, _, request_id = line.partition(" ")
    if command_name == "sender-wait":
        # Observe the actual Disable before installing the sender. No
        # scheduler timing or sleep determines which event came first.
        destination, path = request_id.split()

        def missed(bus, *_):
            bus.signal_unsubscribe(observer)
            GLib.idle_add(start_delivery, destination, path)

        observer = app.get_dbus_connection().signal_subscribe(
            destination, "org.example.CachivacheTest", "Disable", path, None, Gio.DBusSignalFlags.NO_MATCH_RULE, missed
        )
        print("waiting", flush=True)
        return GLib.SOURCE_CONTINUE
    if command_name == "sender-bind":
        destination, path = request_id.split()
        GLib.idle_add(start_delivery, destination, path)
        return GLib.SOURCE_CONTINUE
    if line in ("release-name", "reclaim-name"):
        # Keep the same child and connection. Never queue behind another owner.
        reclaim = line == "reclaim-name"
        name = app.get_application_id()
        args = (
            GLib.Variant("(su)", (name, int(Gio.BusNameOwnerFlags.DO_NOT_QUEUE)))
            if reclaim
            else GLib.Variant("(s)", (name,))
        )
        reply = app.get_dbus_connection().call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "RequestName" if reclaim else "ReleaseName",
            args,
            GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        print(line if reply.unpack() == (1,) else "name change failed", flush=True)
        return GLib.SOURCE_CONTINUE
    if line == "sender-replace":
        # Hold the answer until Shell has observed the old label gone.
        if result.get_mapped() or page.unread != 1 or app.unread_results != 1:
            raise RuntimeError("expected one unread answer before replacement")
        replacement_mark = begin_answer("c_next")
        print(line, flush=True)
        return GLib.SOURCE_CONTINUE
    if line == "sender-finish":
        finish_answer("c_next", replacement_mark, "18 C")
        replacement_mark = None
        return GLib.SOURCE_CONTINUE
    if line == "sender-pair":
        if result.get_mapped() or page.results != {"c_answer", "c_next"} or page.unread != 2 or app.unread_results != 2:
            raise RuntimeError("replacement exposed GTK or lost an unread answer")
        print(line, flush=True)
        return GLib.SOURCE_CONTINUE
    if line in ("sender-dismiss", "sender-mask"):
        if result.get_mapped() or page.unread != 1 or app.unread_results != 1:
            raise RuntimeError("expected a hidden unread answer before withdrawal")

        def cleared():
            # Private test pipe only. No capture acknowledgement.
            if result.get_mapped() or page.live or page.unread or app.has_results or app.unread_results:
                raise RuntimeError("stage or tray retained a withdrawn answer")
            print(line, flush=True)

        dismiss = dict(type="dismiss", id="c_answer")
        if renderer is None:
            effects = page.mask() if line == "sender-mask" else page.from_brain(dismiss)
            if ("hide",) not in effects:
                raise RuntimeError("stage did not hide")
            app._stage_results(False, unread=page.unread)
            cleared()
        elif line == "sender-mask":
            renderer.mask(cleared)
        else:
            renderer.show(dismiss)
            cleared()
        return GLib.SOURCE_CONTINUE
    if line in ("sender-hold", "sender-hold-empty"):
        expected = 1 if line == "sender-hold" else 0
        if result.get_mapped() or page.unread != expected or app.unread_results != expected:
            raise RuntimeError("unexpected view or unread count")
        sender.queue()()  # Hold this signal in Shell across disable.
        held = sender.queue()  # Still in GTK when the helper goes away.
        return GLib.SOURCE_CONTINUE
    if line == "sender-disabled":
        print(line if sender.queue() is None else "still bound", flush=True)
        return GLib.SOURCE_CONTINUE
    if command_name in ("reveal", "stop", "mask"):
        # Send only a synthetic sequence number to the private Shell runner.
        if command_name == "reveal":
            destination, sequence, path = request_id.split()
        else:
            destination, sequence = request_id.split()
            path = "/test"
        app.get_dbus_connection().emit_signal(
            destination,
            path,
            "org.example.CachivacheTest",
            command_name.title(),
            GLib.Variant("(u)", (int(sequence),)),
        )
        return GLib.SOURCE_CONTINUE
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
        awaiting_confirmation = request_id
        if app.stage_window:
            answer("c_first")
        else:
            result.set_label("Synthetic result")
        print(line, flush=True)  # accepted, without waiting for a visible frame
    elif command_name == "confirm":
        if request_id != awaiting_confirmation or request_id != active_request or not result.get_mapped():
            print("stale", flush=True)
            return GLib.SOURCE_CONTINUE
        awaiting_confirmation = None
        if app.stage_window:
            confirming = request_id
            app.stage_window.confirm()
        else:
            print(line, flush=True)
    elif line == "tray-timing":
        if time_answer():
            GLib.timeout_add(10, time_answer)
    elif line == "tray-open":
        app.stage_window.open_answer()
    elif line == "tray-reset":
        # Wait for WebKit's empty page before timing a fresh card.
        app.stage_window.resetting_tray = True
        app.stage_window.show({"type": "dismiss", "v": 1, "id": "c_timed"})
    elif line == "populate":
        populating = True
        answer("c_prior")
    elif line == "other":
        other.present()
    elif line == "background":
        if app.window.get_visible() or not app.has_results:
            raise RuntimeError("withdrawal lost the result or reopened the view")
        if app.stage_window:
            state = app.stage_window.state
            if app.stage_window.held:
                raise RuntimeError("retired view retained heading observations")
            expected = prior if cancel_switch else delivered_ids
            # The delivery reply can precede WebKit's "shown" message.
            # Check all live IDs now and the full result set on c_late.
            if set(state.live) != expected or not prior.issubset(state.results):
                raise RuntimeError("withdrawal lost an answer")
            if cancelled:
                if state.unread != len(state.results) or app.unread_results != max(1, state.unread):
                    raise RuntimeError("masked answer counted as viewed")
            elif state.results != expected or state.unread or app.unread_results:
                raise RuntimeError("confirmed headings were not counted")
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
        ready_request = request_id
        # Switch before sending a new answer. Shell may already have hidden
        # the actor, so waiting for a frame here can stall withdrawal.
        app._stage_results(True, reveal=True, unread=1)
        if not result.get_mapped() or active_request != request_id:
            raise RuntimeError("switch lost its request")
        print(line, flush=True)
    elif command_name == "retire":
        if request_id != active_request:
            print("stale", flush=True)
            return GLib.SOURCE_CONTINUE
        if wait_for_headings:
            stage = app.stage_window
            if awaiting_confirmation != request_id or stage.held.keys() != delivered_ids:
                raise RuntimeError("retired before WebKit observed every heading")
            if stage.state.unread != len(stage.held) or app.unread_results != len(stage.held):
                raise RuntimeError("observed heading counted without confirmation")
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
