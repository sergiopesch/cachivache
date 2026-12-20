"""Time synthetic disclosures on a private headless Shell, including first open."""

import argparse
import json
import os
import select
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

if Path(os.getenv("WAYLAND_DISPLAY", "")).name != "cv-target-test" or os.getenv("GSETTINGS_BACKEND") != "memory":
    raise SystemExit("Only run inside the headless Shell fixture")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cachivache_desktop import stage_page, stage_window  # noqa: E402
from cachivache_desktop.app import CachivacheApp, GLib, StatusWindow  # noqa: E402


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("Missing GTK or WebKit update")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


@contextmanager
def supervised_hub():
    """Use the desktop supervisor, with only a synthetic brain and disposable state."""
    from cachivache_desktop.config import AppConfig, ServiceConfig
    from cachivache_desktop.services import Supervisor

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        address = root / "headers.sock"
        session = os.getenv("NOTICE_JOB") == "session"
        python = os.environ["NOTICE_SESSION_PYTHON"] if session else sys.executable
        brain = ServiceConfig("brain", [python, str(Path(__file__).with_name("notice_process.py"))])
        supervisor = Supervisor(
            AppConfig([brain], root), lambda *_: None, lambda *_: None, {"NOTICE_HEADERS": str(address)}
        )
        service = supervisor.services["brain"]
        service.pid_path = root / "brain.pid"
        requests = None
        try:
            if session:
                # Send synthetic inputs straight to the brain. Shell gets no
                # advance notice, sequence number or deadline from GTK.
                path = root / "requests"
                os.mkfifo(path, 0o600)
                requests = os.fdopen(os.open(path, os.O_RDWR | os.O_NONBLOCK), "wb", buffering=0)
            if not supervisor.start():
                raise RuntimeError("Could not launch supervised hub")
            proc = service.proc
            wait_for(lambda: address.exists() or proc.poll() is not None)
            assert proc.poll() is None
            print("supervisor", json.dumps([proc.pid, str(address)]), flush=True)
            yield requests
            if requests:
                requests.close()
            wait_for(lambda: proc.poll() is not None)
            assert proc.returncode == 0
        finally:
            if requests:
                requests.close()
            supervisor.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--minimise", action="store_true", help="test minimisation and occlusion with the private Shell script"
    )
    mode.add_argument("--above", action="store_true", help="measure GTK replies under a pinned Shell helper")
    mode.add_argument("--guard", action="store_true", help="recheck queued notices in the private Shell")
    mode.add_argument("--delivery", choices=("camera", "tryon"), help="withdraw a positive reply in transit")
    mode.add_argument("--menu", action="store_true", help="test the shared window menu over Results")
    mode.add_argument("--focus", action="store_true", help="use the private Shell focus helper")
    mode.add_argument("--switch", choices=("tray", "button"), help="open quiet notices from the Status page")
    mode.add_argument("--redraw", choices=("tray", "button"), help="time confirmations on a settled desktop")
    mode.add_argument("--first-switch", choices=("tray", "button"), help="time the first switch without interruption")
    mode.add_argument("--resize", choices=("direct", "late"), help="resize with a notice at or just after map")
    mode.add_argument("--first-open", choices=("camera", "tryon"), help="time the first pair in a fresh app")
    parser.add_argument("--prepare", action="store_true", help="build the hidden GTK window while WebKit loads")
    parser.add_argument("--commit", action="store_true", help="interrupt delivery after a positive receipt")
    parser.add_argument("--job", action="store_true", help="interrupt after shown has reached the stage hub")
    parser.add_argument("--process", action="store_true", help="use a separate hub and evidence pipe")
    parser.add_argument(
        "--reuse",
        choices=("overlap", "vanish", "owner", "restored", "session"),
        help="keep one hub and stage connection across notices",
    )
    args = parser.parse_args()
    if args.reuse and not args.process:
        parser.error("--reuse requires --process")
    if args.process and not args.job:
        parser.error("--process requires --job")
    if args.job and not args.commit:
        parser.error("--job requires --commit")
    if args.commit and not args.delivery:
        parser.error("--commit requires --delivery")
    overlay = args.minimise or args.menu or args.above or args.guard or args.delivery
    switch = "button" if overlay else args.redraw or args.first_switch or args.switch
    if args.prepare and not args.first_open:
        parser.error("--prepare requires --first-open")

    launcher_pid = os.getppid()
    app = CachivacheApp(None)
    if not app.register() or app.get_is_remote():
        raise SystemExit("Expected an unused private bus")
    app.do_command_line(SimpleNamespace(get_arguments=lambda: ["cachivache-app", "--background"]))
    assert app.window is None
    events = []
    queued = []
    delayed = []
    delay_reply = False
    replies = []
    ticks = []
    paints = {}

    # Time native mapping before GTK layout. Do not add a surface watcher
    # or start the two visibility samples from the fixture.
    class TimedStage(stage_window.StageWindow):
        def _apply(self, effects):
            if args.redraw and any(effect[0] == "disclosed" for effect in effects):
                replies.append(time.monotonic_ns())
            super()._apply(effects)

        def _from_page(self, manager, value):
            if delay_reply:
                msg = stage_page.page_message(value.to_string())
                if msg and msg.get("disclosed"):
                    delayed.append((manager, value))
                    return
            super()._from_page(manager, value)

        def _start_notice_paint(self):
            if self.state.pending_notice is not None:
                mapped.append(time.monotonic_ns())
            super()._start_notice_paint()
            if queued:
                # Simulate a notice replacing the answer just as the
                # window maps. Deliver from the main loop, outside map.
                GLib.idle_add(self.deliver_notice, priority=GLib.PRIORITY_HIGH)

        def _laid_out(self, clock):
            if args.first_switch:
                layouts.append(time.monotonic_ns())
            super()._laid_out(clock)

        def deliver_notice(self):
            self.show(queued.pop())
            return GLib.SOURCE_REMOVE

    def prepare():
        app.window = StatusWindow(app, app.do)
        stage.window.set_child(None)
        app.window.attach_results(stage.view)
        return GLib.SOURCE_REMOVE

    mapped = []
    layouts = []
    started = time.monotonic_ns()
    stage = app.stage_window = TimedStage(
        app,
        lambda *_: None,
        lambda *_: None,
        lambda cid, ack: events.append((cid, ack, stage._mapped(), time.monotonic_ns())),
        on_results=app._stage_results,
    )
    if args.prepare:
        GLib.idle_add(prepare)
    wait_for(lambda: stage.state.loaded and not stage.view.is_loading())
    ready = time.monotonic_ns()
    if args.prepare:
        assert app.window and not app.window.get_visible() and not app.window.get_realized()
    else:
        assert app.window is None
    assert not stage.view.get_mapped() and not app.has_results and not events
    working = dict(type="card", kind="status", state="pending", title="Working")
    notice = dict(type="card", state="ready", private=True)
    provider = dict(name="Jacket", provider="FASHN", sending=True)
    camera = dict(phase="waiting", pose="front", step=1, of=3, hint="Stand back", saving=False)

    if args.focus:
        for kind, data in (("camera", camera), ("tryon", provider)):
            for case in ("hidden", "open", "withdraw"):
                if case != "hidden":
                    stage.show(dict(notice, id="earlier", kind="answer", data=dict(text="Test")))
                    wait_for(lambda: app.has_results)
                    app.show_window(results=True)
                    wait_for(lambda: stage._mapped() and "earlier" not in stage.state.arrived)
                else:
                    assert not app.window or not app.window.get_mapped()
                print("other", flush=True)
                assert input() == "ok"
                if case != "hidden":
                    wait_for(lambda: not stage._notice_active())
                mark = time.monotonic_ns() // 1000
                stage.show(dict(working, id=kind, data=dict(variant="working", accepted_mono_us=mark)))
                payload = dict(data, ack=case, reveal_mono_us=mark)
                stage.show(dict(notice, id=kind, kind=kind, title=kind, data=payload))
                wait_for(lambda kind=kind: stage._mapped() and kind in stage.state.results)
                deadline = time.monotonic() + 1.2
                wait_for(lambda deadline=deadline: time.monotonic() >= deadline)
                active = stage._notice_active()
                print("revealed", case, kind, "active", active, "confirmed", len(events), flush=True)
                assert not events or (case == "hidden" and active)
                if not active:
                    assert app.window.brand_label.get_label() == "Click to continue"
                if case == "withdraw":
                    stage.show(dict(type="dismiss", id=kind))
                    assert app.window.brand_label.get_label() == "Cachivache"
                print("return", flush=True)
                assert input() == "ok"
                wait_for(lambda: stage._notice_active())
                deadline = time.monotonic() + 0.6
                wait_for(lambda deadline=deadline: time.monotonic() >= deadline)
                assert app.window.brand_label.get_label() == "Cachivache"
                print("returned", case, kind, len(events), flush=True)
                if case != "withdraw":
                    assert [event[:3] for event in events] == [(kind, case, True)]
                    events.clear()
                    stage.show(dict(type="dismiss", id=kind))
                assert not events
                if case != "hidden":
                    stage.show(dict(type="dismiss", id="earlier"))
                wait_for(lambda: not app.has_results)
                app.window.set_visible(False)
                wait_for(lambda: not app.window.get_mapped())
        app.window.detach_results(stage.view)
        stage.close()
        app.window.destroy()
        app.tray.close()
        app.release()
        return

    if switch:
        app.do("show_status")
        window = app.window
        wait_for(lambda: window.get_mapped() and window.get_surface().get_mapped())
        if args.redraw or overlay:
            print("renderer", type(window.get_renderer()).__name__, flush=True)
        if args.redraw:
            # Let Status settle once. Observe the existing clock without
            # requesting a phase or ticking the WebView ourselves.
            until = time.monotonic() + 1
            wait_for(lambda: time.monotonic() >= until)
            clock = window.get_frame_clock()
            before = clock.connect(
                "before-paint",
                lambda c: ticks.append((time.monotonic_ns(), c.get_frame_counter(), time.thread_time_ns())),
            )

            def painted(c):
                paints[c.get_frame_counter()] = time.thread_time_ns()

            after = clock.connect_after("after-paint", painted)
        unexpected = []
        window.connect("unmap", lambda *_: unexpected.append("Status closed"))
        stage.window.connect("map", lambda *_: unexpected.append("Separate stage opened"))

    def select_results(active):
        if switch == "tray":
            app.do("show_results" if active else "show_status")
        else:
            window.results.set_active(active)
        assert stage._mapped() == active and window.results.get_active() == active
        assert app.window is window and stage.view.get_root() == window and window.get_mapped() and not unexpected

    def open_notice(kind, data, token):
        assert not app.has_results and not stage._mapped()
        mapped.clear()
        layouts.clear()
        replies.clear()
        ticks.clear()
        paints.clear()
        mark = time.monotonic_ns() // 1000
        stage.show(dict(working, id=kind, data=dict(variant="working", accepted_mono_us=mark)))
        start = time.monotonic_ns()
        card = dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack=token))
        if switch:
            stage.show(card)
            wait_for(lambda: kind in stage.state.results)
            assert not stage.view.get_mapped() and not events and not mapped
            start = time.monotonic_ns()
            select_results(True)
        elif args.resize == "late":
            queued.append(card)
            stage.show(
                dict(notice, id=kind, kind="answer", title="Answer", data=dict(text="Test", reveal_mono_us=mark))
            )
        else:
            card["data"]["reveal_mono_us"] = mark
            stage.show(card)
        wait_for(lambda: not queued and stage._mapped() and kind not in stage.state.arrived)
        wait_for(lambda: getattr(stage, "_confirmation", None) is None)
        return start

    def dismiss(kind):
        stage.show(dict(type="dismiss", id=kind))
        if switch:
            wait_for(lambda: not app.has_results)
            assert window.get_mapped() and not stage.view.get_mapped() and not unexpected
        else:
            wait_for(lambda: not app.window.get_mapped() and not app.has_results)

    def interrupt(kind, data):
        # Go back to Status in the same turn, before GTK lays out Results.
        # The next trial reuses the ID with a different confirmation token.
        stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack="withdrawn")))
        wait_for(lambda: kind in stage.state.results)
        assert not stage.view.get_mapped() and not events
        select_results(True)
        select_results(False)
        dismiss(kind)
        assert not events

    resizing = bool(args.resize or (switch and not args.redraw))
    if resizing:
        # Both disclosures fit in the tall window but extend below the
        # short viewport. Resize only while the WebView is hidden.
        provider["name"] = "Jacket " * 25
        camera["hint"] = "Stand back " * 6
    trials = [("tryon", provider), ("camera", camera)]
    if args.first_open == "camera":
        trials.reverse()
    pairs = 1 if args.first_open or args.first_switch or overlay else 20
    confirmed = 0
    clipped = 0
    stale = 0
    for n in range(pairs):
        for index, (kind, data) in enumerate(trials):
            short = resizing and index == 1
            if args.switch and not short:
                interrupt(kind, data)
            if resizing and app.window:
                app.window.set_default_size(480, 235 if short else 680)
                if switch:
                    # Wait for Status to resize, never for the hidden WebView.
                    wait_for(lambda short=short: 0 < window.get_height() < 350 if short else window.get_height() > 500)
            token = f"test_{kind}_{n}"
            start = open_notice(kind, data, token)
            if resizing:
                # An early reply can arrive before GTK leaves the old height.
                height = stage.view.get_height()
                if (short and not 0 < height < 300) or (not short and height <= 500):
                    stale += 1
                print("resize", kind, "short" if short else "tall", height, (time.monotonic_ns() - start) // 1000)
            elapsed = 0
            if events:
                [(cid, ack, visible, when)] = events
                assert (cid, ack, visible) == (kind, token, True)
                if args.redraw:
                    [reply] = replies
                    assert start <= reply <= when
                    frames = [tick for tick in ticks if reply <= tick[0] <= when]
                    [(first, frame, cpu), (second, _, _)] = frames
                    assert paints[frame] >= cpu
                    print(
                        f"redraw {switch} {kind} reply_us={(reply - start) // 1000} "
                        f"wait_us={(when - reply) // 1000} total_us={(when - start) // 1000} "
                        f"first_us={(first - reply) // 1000} redraw_us={(second - first) // 1000} "
                        f"cpu_us={(paints[frame] - cpu) // 1000}",
                        flush=True,
                    )
                if args.first_switch and not short:
                    [native] = mapped
                    [layout] = layouts
                    assert start <= native <= layout <= when
                    print(
                        f"switch {switch} map_us={(native - start) // 1000} "
                        f"layout_us={(layout - native) // 1000} after_layout_us={(when - layout) // 1000} "
                        f"total_us={(when - start) // 1000}",
                        flush=True,
                    )
                if kind == args.first_open:
                    [native] = mapped
                    assert ready <= start <= native <= when
                    mode = "prepared" if args.prepare else "cold"
                    print(
                        f"first {kind} {mode} ready_us={(ready - started) // 1000} "
                        f"map_us={(native - start) // 1000} after_map_us={(when - native) // 1000} "
                        f"total_us={(when - start) // 1000}",
                        flush=True,
                    )
                elapsed = (when - start) // 1000
                if short:
                    clipped += 1
                else:
                    confirmed += 1
            print(kind, n, elapsed, flush=True)
            events.clear()
            if switch:
                select_results(False)
            dismiss(kind)
        trials.reverse()

    if args.redraw:
        clock.disconnect(before)
        clock.disconnect(after)

    def show_menu():
        window.menu.popup()
        wait_for(window.menu.get_mapped)
        assert stage._notice_active()

    def hide_menu():
        window.menu.popdown()
        wait_for(lambda: not window.menu.get_mapped())

    def delayed_check(kind, data, change):
        # Interrupt a real disclosure either side of its WebKit reply.
        nonlocal delay_reply
        hidden = change in ("minimise", "cover", "partial", "above")
        window.set_default_size(480, 680)
        wait_for(lambda: window.get_height() > 500)
        if args.above:
            # Park the helper away from Results and return focus before
            # WebKit samples. Only the helper moves during the check.
            # Let the compositor receive the tall size before moving it.
            settle = time.monotonic() + 0.4
            wait_for(lambda: time.monotonic() >= settle)
            print("pin", flush=True)
            assert input() == "ok"
            wait_for(stage._notice_active)
        if kind == "camera":
            # Also cover an update sent to an already open view.
            stage.show(dict(notice, id=kind, kind="answer", title="Answer", data=dict(text="Test")))
            wait_for(lambda: kind in stage.state.results)
            select_results(True)
            wait_for(lambda: kind not in stage.state.arrived)
        delay_reply = True
        stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack="interrupted")))
        if kind == "tryon":
            wait_for(lambda: kind in stage.state.results)
            # Leaving before layout starts no samples. A subsequent
            # visit must still be able to show this same notice.
            select_results(True)
            select_results(False)
            select_results(True)
        wait_for(lambda: delayed)
        delay_reply = False
        assert stage.view.get_height() > 500 and not events
        if hidden:
            if kind == "camera":
                # Let pending WebKit draws drain. With a surface-only
                # redraw, GTK can keep ticking even while hidden.
                settle = time.monotonic() + 0.6
                wait_for(lambda: time.monotonic() >= settle)
            if change in ("partial", "above"):
                # Shell will expose the top 30 pixels of the window.
                ok, bounds = stage.view.compute_bounds(window)
                assert ok and bounds.get_y() >= 30
            print(change, flush=True)
            assert input() == "ok"
        elif change in ("reopen", "both"):
            select_results(False)
        if change in ("resize", "both"):
            window.set_default_size(480, 235)
            wait_for(lambda: 0 < window.get_height() < 350)
        if change in ("reopen", "both"):
            select_results(True)
        if change in ("resize", "both"):
            wait_for(lambda: 0 < stage.view.get_height() < 300)
        elif change == "reopen":
            wait_for(lambda: stage._mapping is None and stage.view.get_height() > 500)
        if change in ("menu", "menu-closed"):
            show_menu()
            settled = time.monotonic() + 0.4
            wait_for(lambda: time.monotonic() >= settled)
            assert window.menu.get_mapped() and stage._notice_active()
            if change == "menu-closed":
                hide_menu()
        [reply] = delayed
        delayed.clear()
        stage._from_page(*reply)
        if change in ("leave", "replace"):
            assert stage._confirmation is not None and not events
            if change == "leave":
                select_results(False)
                assert stage._confirmation is None
                select_results(True)
        if hidden:
            # Give GTK time to expire any pending confirmation. Check for
            # a late callback again after Shell restores the same view.
            deadline = time.monotonic() + 1.2
            wait_for(lambda: time.monotonic() >= deadline)
            assert getattr(stage, "_confirmation", None) is None
            if args.above:
                assert stage._notice_active()
                assert [e[:3] for e in events] in ([], [(kind, "interrupted", True)])
                print("pinned delayed", kind, len(events), flush=True)
                events.clear()
                # Also sample a notice delivered entirely under cover.
                # These are observations of GTK, never real permissions.
                stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack="covered")))
                deadline = time.monotonic() + 1.2
                wait_for(lambda: time.monotonic() >= deadline)
                assert stage._notice_active() and stage._confirmation is None
                assert [e[:3] for e in events] in ([], [(kind, "covered", True)])
                print("pinned new", kind, len(events), flush=True)
                events.clear()
            print("restore", flush=True)
            assert input() == "ok"
        if args.menu:
            if change == "menu-tick":
                assert stage._confirmation is not None
                show_menu()
            wait_for(lambda: stage._confirmation is None)
            if change != "menu-closed":
                assert window.menu.get_mapped() and stage._notice_active()
                hide_menu()
        if hidden or args.menu or change in ("leave", "replace"):
            stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack="fresh")))
            wait_for(lambda: any(event[1] == "fresh" for event in events))
            assert events.pop()[0:3] == (kind, "fresh", True)
        if not args.above:
            print("interrupted", change, kind, len(events), flush=True)
        assert kind not in stage.state.arrived and not events
        select_results(False)
        dismiss(kind)

    if args.menu:
        # Use a short product name so the provider line sits near the menu.
        provider["name"] = "Jacket"
        for change in ("menu", "menu-closed", "menu-tick"):
            for kind, data in trials:
                delayed_check(kind, data, change)

        def under_menu(kind, data, withdraw):
            stage.show(dict(notice, id=kind, kind="answer", data=dict(text="Test")))
            wait_for(lambda: kind in stage.state.results)
            select_results(True)
            wait_for(lambda: kind not in stage.state.arrived and stage._mapping is None)
            show_menu()
            stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack="waiting")))
            deadline = time.monotonic() + 1.2
            wait_for(lambda: time.monotonic() >= deadline)
            assert window.menu.get_mapped() and stage._notice_active()
            print("under menu", kind, "withdraw", withdraw, "confirmed", len(events), flush=True)
            assert not events and stage.state.pending_notice is not None
            if withdraw:
                dismiss(kind)
            hide_menu()
            if not withdraw:
                wait_for(lambda: events)
                assert events.pop()[:3] == (kind, "waiting", True)
                dismiss(kind)
            assert not events and stage._waiting_window is None

        for kind, data in trials:
            under_menu(kind, data, False)
            under_menu(kind, data, True)
        print("Menu checks passed", flush=True)

    if args.delivery:
        from gi.repository import Gio
        from shell.reveal_sender import RevealSender

        kind, data = args.delivery, dict(trials)[args.delivery]
        window.set_default_size(480, 680)
        wait_for(lambda: window.get_height() > 500)
        stage.show(dict(notice, id=kind, kind="answer", title="Answer", data=dict(text="Test")))
        wait_for(lambda: kind in stage.state.results)
        select_results(True)
        wait_for(lambda: kind not in stage.state.arrived and stage.view.get_height() > 500)

        bus = app.get_dbus_connection()
        print("launch", json.dumps(dict(sender=bus.get_unique_name(), statusId=window.get_id())), flush=True)
        destination, path = input().split()
        reader = sys.stdin.buffer.raw
        os.set_blocking(reader.fileno(), False)
        ready, steps = [], []
        listener = bus.signal_subscribe(
            destination,
            "org.example.CachivacheTest",
            "Step",
            path,
            None,
            Gio.DBusSignalFlags.NO_MATCH_RULE,
            lambda *args: steps.append(args[-1].unpack()[0]),
        )
        sender = RevealSender()
        sender.watch(
            bus,
            app.get_application_id(),
            destination,
            path,
            launcher_pid,
            lambda _: None,
            lambda: ready.append(True),
            notice_reader=reader,
        )
        wait_for(lambda: ready)

        def step(expected):
            wait_for(lambda: steps)
            result = steps.pop(0)
            assert result == expected, (result, expected)
            return result

        link = messages = None

        def delivery(number, case):
            nonlocal link, messages
            hidden = case in ("delayed", "covered", "queued")
            if hidden or case == "overlap":
                print("pin", flush=True)
                step("ok")
                wait_for(stage._notice_active)
                ok, bounds = stage.view.compute_bounds(window)
                assert ok and bounds.get_y() >= 30
                if case == "covered":
                    print("above", flush=True)
                    step("ok")
            if args.commit:
                deadline_us = GLib.get_monotonic_time() + 1_000_000
                if requests:
                    requests.write((json.dumps([number, deadline_us, case]) + "\n").encode())
                else:
                    print("watch", number, deadline_us, *([case] if args.process else []), flush=True)
            else:
                print("watch", number, flush=True)
            if args.process and link is None:
                from queue import Queue

                from cachivache_desktop.stage_link import StageLink

                wait_for(lambda: select.select([reader], [], [], 0)[0])
                socket_path, token = json.loads(reader.readline())
                messages = Queue()
                link = StageLink(Path(socket_path), token, messages.put, lambda _: None)
                link.start()
            # A session renders from StageLink as soon as the card arrives.
            if not requests:
                step("armed")
            cid = kind
            deadline = deadline_us / 1_000_000 if args.commit else time.monotonic() + 1
            sample = None

            def current():
                return (
                    stage._mapped()
                    and stage._notice_active()
                    and stage._sampling_notice is sample
                    and sample == stage._notice_sample()
                    and cid in stage.state.live
                    and not window.menu.get_mapped()
                    and not window.is_suspended()
                )

            receipts = []
            check = sender.notice(
                number, deadline, current, on_job=receipts.append if args.job and not args.process else None
            )
            assert check is not None
            card = dict(
                id=kind,
                kind=kind,
                title=kind,
                data=dict(data, ack=str(number)),
                state="ready",
                private=True,
                actions=[],
            )

            def paint(message):
                nonlocal sample, delay_reply
                delay_reply = case == "delayed"
                stage.show(message)
                if delay_reply:
                    wait_for(lambda: delayed)
                    delay_reply = False
                    print("above", flush=True)
                    step("ok")
                    assert not events and len(delayed) == 1
                    stage._from_page(*delayed.pop())
                wait_for(lambda: events)
                ack = message["data"]["ack"]
                assert events.pop()[:3] == (cid, ack, True) and not events
                sample = stage._sampling_notice
                assert current()
                print("check", number, *([cid, ack] if args.process else []), flush=True)
                assert select.select([sys.stdin], [], [], 0.5)[0]

            def accept():
                decisions = []
                check(decisions.append)
                wait_for(lambda: decisions)
                accepted = decisions.pop()
                print("delivery", kind, case, int(accepted), flush=True)
                check(decisions.append)
                assert decisions == [False]
                return accepted

            def interrupt():
                if case == "overlap":
                    print("above", flush=True)
                    step("ok")
                    assert current() and time.monotonic() < deadline
                    if args.job:
                        # Both the buffered record and the closed writer must
                        # still be observable when the view is clear again.
                        if not args.process:
                            pipe = select.poll()
                            pipe.register(reader, select.POLLIN)
                            assert pipe.poll(0) == [(reader.fileno(), select.POLLIN | select.POLLHUP)]
                        print("restore", flush=True)
                        step("ok")
                        assert current() and time.monotonic() < deadline
                elif case == "late":
                    wait_for(lambda: time.monotonic() >= deadline)
                    assert current()

            def commit(expected):
                print("commit", number, flush=True)
                outcome = step("recorded" if expected else "refused")
                print("commit", number, flush=True)
                step("refused")
                print("final", kind, case, int(outcome == "recorded"), flush=True)

            if args.process:
                session = args.reuse == "session"
                while True:
                    wait_for(lambda: not messages.empty())
                    message = messages.get_nowait()
                    if not session or message.get("data", {}).get("ack"):
                        break
                    assert (
                        message["type"] == "dismiss"
                        or message["data"].get("variant") == "working"
                        or message["kind"] == "tryon"
                    )
                ack = message["data"]["ack"]
                if session:
                    cid = message["id"]
                    assert message["private"] and message["kind"] == kind
                    assert message["data"]["sending" if kind == "tryon" else "saving"] == (kind == "tryon")
                else:
                    card["data"]["ack"] = ack
                    assert message == dict(card, type="card", v=1)
                paint(message)
                assert accept() == (not hidden) and current()
                if hidden and case != "queued":
                    print("restore", flush=True)
                    step("ok")
                    assert current() and time.monotonic() < deadline
                commit(not hidden)
                # Even a raw GTK paint reply sent despite a denial must
                # never start work, including after the cover has gone.
                direct = session and os.getenv("NOTICE_DIRECT") == "1"
                if direct:
                    interrupt()
                    if case in ("lost", "vanish", "retire"):
                        print("interrupt", flush=True)
                        step("interrupted")
                assert link.send_shown(cid, ack)
                print("sent", flush=True)
                if not direct:
                    step("seen")
                    interrupt()
                    print("resume", flush=True)
                expected = (
                    (case not in ("stop", "publisher")) if session else case not in ("late", "cancel", "replace"),
                    case not in ("peer", "vanish", "owner"),
                    case in ("overlap", "lost"),
                    case == "fresh",
                )
                result = step("result " + " ".join(str(int(flag)) for flag in expected))
                print("session" if session else "process", kind, case, result, flush=True)
                if case != "late":
                    assert current() and time.monotonic() < deadline
                if args.reuse and case != "fresh":
                    # Leave GTK on the old view until the hub has decided.
                    wait_for(lambda: not messages.empty())
                    change = messages.get_nowait()
                    assert change["id"] == cid
                    if case == "replace":
                        assert change["type"] == "card" and change["data"] == {"text": "New"}
                    else:
                        assert change["type"] == "dismiss"
                if not args.reuse or number == len(cases):
                    link.stop()
                    link = None
                return

            if args.job:
                import asyncio

                from notice_job import trial

                def confirm(message):
                    paint(message)
                    assert accept() and current()
                    commit(True)
                    assert len(receipts) == 1
                    return receipts.pop()

                socket_ok, started = asyncio.run(trial(card, deadline, confirm, interrupt))
                print("job", kind, case, int(socket_ok), int(started), flush=True)
                assert socket_ok == (case != "late") and started == (case == "fresh")
                if case == "overlap":
                    assert current() and time.monotonic() < deadline
                return

            paint(dict(card, type="card"))
            # Leave the positive line unread while the original notice
            # expires, is interrupted locally or gets covered in Shell.
            if case == "leave":
                select_results(False)
                select_results(True)
            elif case == "replace":
                stage.show(dict(notice, id=kind, kind="answer", title="Answer", data=dict(text="New")))
                wait_for(lambda: kind not in stage.state.arrived)
            elif case == "disconnect":
                stage.clear()
                assert not app.has_results and not stage._mapped()
            elif case == "expired":
                wait_for(lambda: time.monotonic() >= deadline)
                assert current()
            elif case == "overlap" and not args.commit:
                closed = select.poll()
                closed.register(sys.stdin, 0)
                assert closed.poll(1500) == [(sys.stdin.fileno(), select.POLLHUP)]
                assert current() and time.monotonic() < deadline
            if case in ("leave", "replace", "disconnect"):
                assert not current() and time.monotonic() < deadline
            accepted = accept()
            if args.commit:
                assert accepted and current() and time.monotonic() < deadline
                interrupt()
                commit(case == "fresh")
            else:
                assert accepted == (case == "fresh")

        def finish_delivery(case):
            print("received", flush=True)
            if case == "overlap" and not args.job:
                wait_for(lambda: not stage._notice_active())
            else:
                step("ok")

        cases = (
            ("fresh", "late", "overlap")
            if args.commit
            else ("leave", "replace", "disconnect", "expired", "fresh", "overlap")
        )
        if args.job:
            cases = ("fresh", "missing", "late", "overlap")
        if args.reuse == "session":
            cases = (
                "fresh",
                "missing",
                "stale",
                "late",
                "lost",
                "overlap",
                "fresh",
                "vanish",
                "replay",
                "retire",
                "fresh",
                "delayed",
                "covered",
                "fresh",
                "queued",
                "fresh",
            )
            if os.getenv("NOTICE_DIRECT") != "1":
                cases += ("stop", "fresh", "publisher", "fresh")
        elif args.reuse:
            # Losing the bus name ends a launch. Overlap retires just one job.
            ending = ("fresh", args.reuse) if args.reuse != "overlap" else ("overlap", "fresh")
            cases = ("fresh", "cancel", "missing", "replace", "late", "stale", *ending)
        elif args.process:
            cases += ("peer", "stale", "lost", "fresh")
        with supervised_hub() if args.reuse else nullcontext() as requests:
            try:
                for number, case in enumerate(cases, 1):
                    delivery(number, case)
                    finish_delivery(case)
                    if case == "disconnect":
                        stage.show(dict(notice, id=kind, kind="answer", title="Answer", data=dict(text="Test")))
                        wait_for(lambda: kind in stage.state.results)
                        select_results(True)
                        wait_for(lambda: kind not in stage.state.arrived)
            finally:
                if link is not None:
                    link.stop()
        sender.bind(None)
        bus.signal_unsubscribe(listener)
        assert not events and not unexpected
        app.window.detach_results(stage.view)
        stage.close()
        app.window.destroy()
        app.tray.close()
        app.release()
        return

    if args.guard:
        # Only the synthetic callback crosses these fixture pipes, as a
        # sequence number. Keep all waits outside GTK callbacks.
        serial = 0

        def guarded_notice(kind, data, case):
            nonlocal delay_reply, serial
            serial += 1
            token = str(serial)
            print("watch", token, flush=True)
            assert input() == ("blocked" if case == "covered" else "armed")
            delay_reply = case == "queued"
            stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack=token)))
            if delay_reply:
                wait_for(lambda: delayed)
                delay_reply = False
                stage._from_page(*delayed.pop())
                assert stage._confirmation is not None and not events
                # Pause dispatch with GTK's frame check already queued.
                print("above", flush=True)
                assert input() == "ok"
            wait_for(lambda: events)
            [event] = events
            events.clear()
            assert event[:3] == (kind, token, True)
            action = case if case in ("stale", "drop") else "check"
            print(action, token, flush=True)
            reply = input() if select.select([sys.stdin], [], [], 0.5)[0] else None
            accepted = reply == f"clear {token}"
            print("guard", kind, case, int(accepted), flush=True)
            assert accepted == (case == "fresh")
            if case == "drop":
                assert reply is None
            elif case == "stale":
                assert reply == f"clear {serial - 1}"
            elif not accepted:
                assert reply == "denied"
            return token

        for kind, data in trials:
            window.set_default_size(480, 680)
            wait_for(lambda: window.get_height() > 500)
            stage.show(dict(notice, id=kind, kind="answer", title="Answer", data=dict(text="Test")))
            wait_for(lambda kind=kind: kind in stage.state.results)
            select_results(True)
            wait_for(lambda kind=kind: kind not in stage.state.arrived and stage.view.get_height() > 500)
            print("pin", flush=True)
            assert input() == "ok"
            wait_for(stage._notice_active)
            ok, bounds = stage.view.compute_bounds(window)
            assert ok and bounds.get_y() >= 30
            queued_id = guarded_notice(kind, data, "queued")
            guarded_notice(kind, data, "covered")
            print("restore", flush=True)
            assert input() == "ok"
            print("check", queued_id, flush=True)
            assert input() == "denied"
            fresh_id = guarded_notice(kind, data, "fresh")
            print("check", fresh_id, flush=True)
            assert input() == "denied"
            guarded_notice(kind, data, "stale")
            guarded_notice(kind, data, "drop")
            assert not events and not delayed
            select_results(False)
            dismiss(kind)

    if args.above:
        for kind, data in trials:
            delayed_check(kind, data, "above")

    if args.minimise:
        for change in ("minimise", "cover", "partial"):
            for kind, data in trials:
                delayed_check(kind, data, change)
    if args.switch:
        for change in ("reopen", "resize", "both", "leave", "replace"):
            for kind, data in trials:
                delayed_check(kind, data, change)

    # Withdraw a hidden notice before remapping with a clipped replacement.
    stage.show(dict(notice, id="tryon", kind="tryon", title="Jacket", data=dict(provider, ack="hidden")))
    wait_for(lambda: app.has_results)
    assert not stage._mapped() and not events
    dismiss("tryon")
    open_notice("tryon", dict(provider, name="Long jacket " * 400), "clipped")
    dismiss("tryon")
    assert not events
    app.window.detach_results(stage.view)
    stage.close()
    app.window.destroy()
    app.tray.close()
    app.release()
    expected = pairs if resizing else 2 * pairs
    print(f"{confirmed}/{expected} confirmed")
    if resizing:
        print(f"{clipped}/{pairs} clipped notices confirmed")
        print(f"{stale} replies at the wrong height")
        assert not clipped and not stale
    assert confirmed == expected


if __name__ == "__main__":
    main()
