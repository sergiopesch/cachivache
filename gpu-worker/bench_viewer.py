"""Probe a fresh stage with synthetic points. Run on an isolated display only."""

import json
import time
from pathlib import Path
from threading import Event

from cachivache_desktop.stage_window import Adw, GLib, StageWindow
from gi.repository import Gio


def wait(condition):
    deadline = time.monotonic() + 15
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("stage did not respond")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def evaluate(view, script):
    replies = []

    def finish(_view, result, *_):
        replies.append(result)

    view.call_async_javascript_function(script, -1, None, None, None, None, finish, None)
    wait(lambda: replies)
    return view.call_async_javascript_function_finish(replies[0]).to_string()


def main():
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
        result = evaluate(stage.view, script)
        cleared = Event()
        stage.mask(cleared.set)
        wait(cleared.is_set)
        remaining = evaluate(stage.view, "return document.querySelectorAll('canvas,article').length")
        if stage.window.get_visible() or remaining != "0":
            raise RuntimeError("mask left the stage or its contents visible")
        for sample in json.loads(result):
            print(
                f"{sample['mode']} {sample['points']} points n=30 "
                f"median={sample['median']:.1f} ms p95={sample['p95']:.1f} ms"
            )
    finally:
        stage.window.destroy()


if __name__ == "__main__":
    main()
