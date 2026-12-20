"""Exercise the desktop delivery path with a private bus and synthetic results."""

import time
from types import SimpleNamespace
from unittest.mock import patch

from cachivache_desktop import stage_window
from cachivache_desktop.app import CachivacheApp
from gi.repository import GLib


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError("GTK did not deliver the expected update")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def main():
    app = CachivacheApp(None)
    app.register()
    background = SimpleNamespace(get_arguments=lambda: ["cachivache-app", "--background"])
    for _ in range(2):
        app.do_command_line(background)
        assert app.window is None
    reported = []
    actions = []
    stage = app.stage_window = stage_window.create(
        app,
        lambda *args: actions.append(args),
        lambda *_: None,
        lambda *args: reported.append(args),
        on_results=app._stage_results,
    )
    wait_for(lambda: stage.state.loaded and not stage.view.is_loading())
    maps = []
    stage.window.connect("map", lambda *_: maps.append("stage"))
    working = dict(type="card", id="work", kind="status", state="pending", title="Working", data={"variant": "working"})
    result = dict(type="card", id="work", kind="answer", state="ready", title="Answer", data={"text": "Synthetic"})
    notice = dict(
        type="card",
        id="tryon",
        kind="tryon",
        state="ready",
        private=True,
        title="Jacket",
        data=dict(name="Jacket", provider="FASHN", sending=True, ack="synthetic"),
    )
    with patch.object(stage, "on_results", wraps=stage.on_results) as update:
        stage.show(working)
        wait_for(lambda: update.called)
        assert not app.has_results and app.window is None
    stage.show(result)
    wait_for(lambda: app.has_results)
    assert app.window is None
    assert app.unread_results == 1
    # A requested answer is also the first window after a cold start.
    mark = time.monotonic_ns() // 1000
    stage.show(working | {"data": dict(working["data"], accepted_mono_us=mark)})
    wait_for(lambda: not app.has_results)
    assert app.window is None
    stage.show(result | {"data": dict(result["data"], reveal_mono_us=mark)})
    # The final text can arrive before WebKit replies to the first chunk.
    stage.show(result | {"data": {"text": "Synthetic answer"}})
    wait_for(lambda: app.window is not None and stage.view.get_mapped())
    assert app.window.results.get_active()
    wait_for(lambda: not app.unread_results)
    assert app.has_results
    stage.show({"type": "dismiss", "id": "work"})
    wait_for(lambda: not app.window.get_mapped())
    assert not app.has_results
    stage.show(result)
    wait_for(lambda: app.has_results)
    assert not app.window.get_mapped()
    app.show_window()
    status = app.window
    wait_for(lambda: status.get_mapped() and status.results.get_mapped())
    assert not stage.view.get_mapped()
    assert stage.view.get_root() == status
    # This notice hides the earlier answer. Reading it cannot clear both.
    stage.show(dict(type="card", id="note", kind="status", state="error", title="Notice", data={"variant": "notice"}))
    wait_for(lambda: app.unread_results == 2)
    status.results.set_active(True)
    wait_for(lambda: app.unread_results == 1 and "note" not in stage.state.arrived)
    assert "note" in stage.state._viewed and "work" not in stage.state._viewed
    stage.show({"type": "dismiss", "id": "note"})
    wait_for(lambda: not app.unread_results)
    assert app.has_results
    status.results.set_active(False)
    with patch.object(stage, "on_results", wraps=stage.on_results) as update:
        stage.show(result)
        wait_for(lambda: update.called)
        assert not app.unread_results
    with patch.object(status, "present", wraps=status.present) as present:
        status.close()
        wait_for(lambda: not status.get_mapped())
        mark = time.monotonic_ns() // 1000
        stage.show(working | {"data": dict(working["data"], accepted_mono_us=mark)})
        wait_for(lambda: not app.has_results)
        assert not status.get_mapped()
        asked = result | {"data": dict(result["data"], reveal_mono_us=mark)}
        stage.show(asked)
        wait_for(lambda: status.get_mapped() and status.results.get_active())
        status.results.set_active(False)
        with patch.object(stage, "on_results", wraps=stage.on_results) as update:
            stage.show(asked)
            wait_for(lambda: update.called)
            assert not status.results.get_active()
        status.results.set_active(True)
        wait_for(lambda: stage.view.get_mapped() and not stage.state.arrived)
        assert stage.view.get_root() == status
        stage.show(result | {"id": "another"})
        wait_for(lambda: not stage.state.arrived)
        assert status.results.get_active()
        # A WebView can map before its Wayland surface. This positive
        # control needs a visible notice on both paint callbacks.
        wait_for(stage._mapped)
        stage.show(notice)
        wait_for(lambda: bool(reported))
        assert reported.pop() == ("tryon", "synthetic")
        wait_for(lambda: not app.unread_results)
        confirmed = []
        app.stage = SimpleNamespace(send_masked=confirmed.append)
        app._stage_msg({"type": "mask", "seq": 1})
        wait_for(lambda: confirmed == [1])
        assert not status.get_mapped()
        assert not stage.view.get_mapped() and not app.has_results
        assert not status.results.get_visible() and not status.results.get_active()
        stage.show(notice)
        wait_for(lambda: app.has_results)
        assert not stage.view.get_mapped() and not status.get_mapped()
        assert not app.unread_results
        present.assert_not_called()
        deadline = time.monotonic() + 2.5
        wait_for(lambda: time.monotonic() >= deadline)
        assert not reported
        app.show_window()
        wait_for(lambda: status.get_mapped() and status.get_surface().get_mapped())
        assert not stage.view.get_mapped() and not reported
        status.results.set_active(True)
        wait_for(lambda: bool(reported))
        assert reported.pop() == ("tryon", "synthetic")
        stage.clear()
        status.close()
        present.reset_mock()
        assert not reported
        stage.show(result)
        wait_for(lambda: app.has_results)
        app.show_window()
        present.assert_called_once_with()
        present.reset_mock()
        wait_for(lambda: status.get_mapped())
        assert app.window is status and not stage.view.get_mapped()
        status.results.set_active(True)
        wait_for(lambda: stage.view.get_mapped())
        status.close()
        wait_for(lambda: not status.get_mapped())
        assert not status.results.get_active() and not app.has_results
        assert actions == [("work", "dismiss")]
        stage.show(result | {"id": "later"})
        wait_for(lambda: app.has_results)
        assert not status.get_mapped()
        stage.clear()
        assert not app.has_results
        present.assert_not_called()
    assert not maps and not reported
    status.detach_results(stage.view)
    stage.close()
    status.destroy()
    app.tray.close()
    app.release()
    print("Quiet delivery passed")


if __name__ == "__main__":
    main()
