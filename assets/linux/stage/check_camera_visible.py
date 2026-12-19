"""Check camera instructions in real WebKit with synthetic cards and no camera."""

import time
from statistics import median
from unittest.mock import patch

from cachivache_desktop.app import CachivacheApp
from cachivache_desktop.stage_window import StageWindow
from gi.repository import GLib


def wait_for(done):
    deadline = time.monotonic() + 8
    while not done():
        if time.monotonic() > deadline:
            raise TimeoutError("WebKit update timed out")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def main():
    app = CachivacheApp(None)
    app.register()
    replies = []
    stage = StageWindow(app, lambda *_: None, lambda *_: None, lambda *args: replies.append(args))
    wait_for(lambda: stage.state.loaded and not stage.view.is_loading())
    data = dict(phase="waiting", saving=False, hint="Face the camera", ack="first")
    card = dict(type="card", v=1, id="camera", kind="camera", state="ready", private=True, title="Front", data=data)
    with patch.object(stage.window, "present") as present:
        stage.show(card)
        wait_for(lambda: present.called)
        assert not replies and not stage.view.get_mapped()
        masked = []
        stage.mask(lambda: masked.append(True))
        wait_for(lambda: masked)
        assert not replies
    samples = []
    for i in range(22):
        start = time.monotonic()
        stage.show(card | {"data": data | {"ack": f"trial{i}"}})
        wait_for(lambda: not stage.state.arrived)
        if i >= 2:
            samples.append(1000 * (time.monotonic() - start))
    print("Camera paint (ms) median / p95", round(median(samples), 2), round(sorted(samples)[18], 2))
    print("Visible replies", len(replies))
    assert replies == [("camera", f"trial{i}") for i in range(22)]
    stage.close()
    app.tray.close()
    app.release()


if __name__ == "__main__":
    main()
