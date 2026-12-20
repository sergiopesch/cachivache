"""Time synthetic disclosures on a private headless Shell, including first open."""

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

if Path(os.getenv("WAYLAND_DISPLAY", "")).name != "cv-target-test" or os.getenv("GSETTINGS_BACKEND") != "memory":
    raise SystemExit("Only run inside the headless Shell fixture")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cachivache_desktop import stage_window  # noqa: E402
from cachivache_desktop.app import CachivacheApp, GLib  # noqa: E402


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("Missing GTK or WebKit update")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def main():
    app = CachivacheApp(None)
    if not app.register() or app.get_is_remote():
        raise SystemExit("Expected an unused private bus")
    app.do_command_line(SimpleNamespace(get_arguments=lambda: ["cachivache-app", "--background"]))
    assert app.window is None
    events = []
    stage = app.stage_window = stage_window.create(
        app,
        lambda *_: None,
        lambda *_: None,
        lambda cid, ack: events.append((cid, ack, stage._mapped(), time.monotonic_ns())),
        on_results=app._stage_results,
    )
    wait_for(lambda: stage.state.loaded and not stage.view.is_loading())
    working = dict(type="card", kind="status", state="pending", title="Working")
    notice = dict(type="card", state="ready", private=True)
    provider = dict(name="Jacket", provider="FASHN", sending=True)
    camera = dict(phase="waiting", pose="front", step=1, of=3, hint="Stand back", saving=False)

    def open_notice(kind, data, token):
        assert not app.has_results and not stage._mapped()
        mark = time.monotonic_ns() // 1000
        stage.show(dict(working, id=kind, data=dict(variant="working", accepted_mono_us=mark)))
        start = time.monotonic_ns()
        stage.show(dict(notice, id=kind, kind=kind, title=kind, data=dict(data, ack=token, reveal_mono_us=mark)))
        wait_for(lambda: stage._mapped() and kind not in stage.state.arrived)
        return start

    def dismiss(kind):
        stage.show(dict(type="dismiss", id=kind))
        wait_for(lambda: not app.window.get_mapped() and not app.has_results)

    trials = [("tryon", provider), ("camera", camera)]
    confirmed = 0
    for n in range(20):
        for kind, data in trials:
            token = f"test_{n}"
            start = open_notice(kind, data, token)
            elapsed = 0
            if events:
                [(cid, ack, mapped, when)] = events
                assert (cid, ack, mapped) == (kind, token, True)
                elapsed = (when - start) // 1000
                confirmed += 1
            print(kind, n, elapsed, flush=True)
            events.clear()
            dismiss(kind)
        trials.reverse()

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
    print(f"{confirmed}/40 confirmed")
    assert confirmed == 40


if __name__ == "__main__":
    main()
