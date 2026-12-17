"""Probe a fresh stage with synthetic points. Run on an isolated display only."""

import argparse
import json
import time
from pathlib import Path
from threading import Event

from cachivache_desktop.stage_window import Adw, GLib, StageWindow
from gi.repository import Gio


def wait(condition, timeout=15):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("stage did not respond")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def evaluate(view, script, *, timeout=15):
    replies = []

    def finish(_view, result, *_):
        replies.append(result)

    view.call_async_javascript_function(script, -1, None, None, None, None, finish, None)
    wait(lambda: replies, timeout)
    return view.call_async_javascript_function_finish(replies[0]).to_string()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--large", action="store_true", help="exercise point IDs beyond 65,535")
    parser.add_argument("--controls", action="store_true", help="compare repeated rotation updates with one draw")
    args = parser.parse_args()
    rows = 320 if args.large else 64
    app = Adw.Application(application_id="org.example.AvatarProbe", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register()
    stage = StageWindow(app, lambda *_: None, lambda *_: None)
    try:
        wait(lambda: stage.state.loaded and not stage.view.is_loading())
        stage.show(
            dict(
                type="card",
                v=1,
                id="probe",
                kind="info",
                state="ready",
                private=True,
                title="Synthetic geometry",
                data={},
                actions=[],
            )
        )
        wait(lambda: "probe" not in stage.state.arrived)
        script = Path(__file__).with_name("orbit.js").read_text()
        if args.controls:
            script = Path(__file__).with_name("orbit_controls.js").read_text() + "\n" + script
        timeout = 90 if args.controls else 45 if args.large else 15
        result = evaluate(stage.view, f"const pointRows = {rows};\n" + script, timeout=timeout)
        cleared = Event()
        stage.mask(cleared.set)
        wait(cleared.is_set)
        remaining = evaluate(stage.view, "return document.querySelectorAll('canvas,article,button,input').length")
        if stage.window.get_visible() or remaining != "0":
            raise RuntimeError("mask left the stage or its contents visible")
        for sample in json.loads(result):
            print(
                f"{sample['mode']} {sample['points']} points n=30 "
                f"median={sample['median']:.1f} ms p95={sample['p95']:.1f} ms"
            )
        view = stage.view.weak_ref()
    finally:
        stage.close()
    # Check native teardown outside the timed draws. A failed probe
    # still closes the stage and propagates its original error.
    stage = None
    wait(lambda: view() is None)


if __name__ == "__main__":
    main()
