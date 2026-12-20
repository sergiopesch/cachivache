"""The Linux desktop app's pure parts (clients/linux/desktop): how it reads
the voice client's lines, its settings, its menu, and how it starts and stops
its services. The D-Bus tray and the whole app run in the Linux e2e job
(clients/linux/desktop/tests/), which has the system PyGObject.
"""

from __future__ import annotations

import io
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "clients" / "linux" / "desktop"
sys.path.insert(0, str(DESKTOP))

from cachivache_desktop import APP_ID  # noqa: E402
from cachivache_desktop import menu as menu_mod  # noqa: E402
from cachivache_desktop.config import ConfigError, parse  # noqa: E402
from cachivache_desktop.services import Service, Supervisor, port_open  # noqa: E402
from cachivache_desktop.state import (  # noqa: E402
    ClientRedactor,
    Phase,
    Redactor,
    Status,
    apply_client_line,
    describe_turn,
    icon_name,
    redact,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux desktop app")

READY = "Ready. Hold Super+T, say your request, let go. Super+Escape stops everything. Ctrl+C quits."


def feed(status, *lines):
    for stream, line in lines:
        apply_client_line(status, stream, line)
    return status


def test_the_client_still_prints_the_lines_the_app_reads():
    talk = (ROOT / "clients/linux/src/talk.rs").read_text(encoding="utf-8")
    runner = (ROOT / "clients/core/src/runner.rs").read_text(encoding="utf-8")
    for text in (
        "Ready. Hold {talk_keys}, say your request, let go. {stop_keys} stops everything.",
        '"Listening… let go',
        '"Stopped. Nothing was sent."',
        '"(too short',
        '"✓ done ({:.1} s)"',
        '"✗ {e}"',
        '"Ready. Hold {talk_keys} to talk again."',
    ):
        assert text in talk, text
    assert 'format!("heard: {h}")' in runner
    assert 'var("CACHIVACHE_ORDERED_OUTPUT")' in talk
    assert "@cachivache-output {}" in talk


def test_a_spoken_request_goes_ready_hearing_working_ready():
    s = Status()
    feed(s, ("stderr", READY))
    assert (s.phase, s.talk_keys, s.stop_keys) == (Phase.IDLE, "Super+T", "Super+Escape")
    assert s.hint == "Hold Super+T to talk · tap for hands-free"
    feed(s, ("stderr", "Listening… let go (or press Super+T again) to send."))
    assert s.phase == Phase.HEARING
    feed(s, ("stdout", "heard: abre firefox"))
    assert s.phase == Phase.WORKING and s.last_turn().heard == "abre firefox"
    feed(s, ("stderr", "✓ done (0.7 s)"), ("stderr", "Ready. Hold Super+T to talk again."))
    t = s.last_turn()
    assert (s.phase, t.ok, t.seconds, len(s.turns)) == (Phase.IDLE, True, 0.7, 1)


def test_gnome_shortcut_labels_read_naturally():
    s = feed(
        Status(),
        (
            "stderr",
            "Ready. Hold Press <Super>t, say your request, let go. Press <Super>Escape stops everything. Ctrl+C quits.",
        ),
    )
    assert (s.talk_keys, s.stop_keys, s.hint) == (
        "Super+T",
        "Super+Escape",
        "Hold Super+T to talk · tap for hands-free",
    )


def test_failures_stops_and_slips_are_told_apart():
    s = feed(
        Status(), ("stderr", READY), ("stderr", "Listening…"), ("stderr", "(too short, hold the key while you speak)")
    )
    assert not s.turns and s.phase == Phase.IDLE and "Too short" in s.detail
    feed(s, ("stderr", "Listening…"), ("stderr", "Stopped. Nothing was sent."))
    assert s.last_turn().ok is False and "Stopped" in s.last_turn().detail
    feed(s, ("stderr", "Listening…"), ("stdout", "heard: connect my headphones"), ("stderr", "✗ no paired device"))
    t = s.last_turn()
    assert (t.heard, t.ok, t.detail) == ("connect my headphones", False, "no paired device")


def test_a_stopped_request_shows_as_stopped_not_done():
    # runner.rs prints "stopped: ..." and returns Ok, so talk.rs still says "✓ done".
    s = feed(
        Status(),
        ("stderr", READY),
        ("stderr", "Listening…"),
        ("stdout", "heard: turn off the wifi"),
        ("stdout", "stopped: Esc pressed twice"),
        ("stderr", "✓ done (0.5 s)"),
    )
    t = s.last_turn()
    assert (t.ok, t.stopped, t.detail, len(s.turns)) == (False, True, "Stopped", 1)
    assert describe_turn(t).startswith("■")


def test_logs_keep_no_transcripts_unless_asked():
    assert redact("stdout", "heard: open the door please", False) == "heard: <4 words, not kept>"
    assert redact("stdout", "heard: open the door", True) == "heard: open the door"
    assert redact("stderr", "✓ done (0.4 s)", False) == "✓ done (0.4 s)"
    assert redact("stderr", READY, False) == READY


def test_error_lines_lose_what_was_said_too():
    # The brain's audio error (session.py) as the client prints it.
    line = '✗ speech: Heard "abre firefox por favor". This demo planner cannot act on it'
    assert "firefox" not in redact("stderr", line, False)
    assert redact("stderr", "✗ no paired device called “Sony headphones”", False) == (
        "✗ no paired device called “<2 words, not kept>”"
    )
    assert "abre" not in redact("stderr", "error: heard abre la puerta", False)
    assert redact("stderr", line, True) == line


def test_speech_that_runs_on_after_heard_stays_out_of_the_logs():
    # Codex's cases: a quoted error and a plain transcript that both continue.
    r = Redactor(False)
    out = [r(x) for x in ('✗ speech: Heard "first line', 'SECOND_PRIVATE_LINE". Dry run only', "✗ next error")]
    assert "SECOND_PRIVATE_LINE" not in "".join(out) and "first" not in out[0]
    assert out[2] == "<3 words, not kept>"  # still speech until a status line
    r = Redactor(False)
    lines = ("heard: first line", "SECOND_PRIVATE_LINE and more", "Using synthetic private text", "✓ done (1.0 s)")
    out = [r(x) for x in lines]
    assert out == ["heard: <2 words, not kept>", "<3 words, not kept>", "<4 words, not kept>", "✓ done (1.0 s)"]
    assert r("Using the brain") == "Using the brain"  # after a status line, free text is logged again


def test_the_client_log_keeps_only_its_own_status_lines():
    out, err = ClientRedactor("stdout"), ClientRedactor("stderr")
    # A continuation that looks like a status line, on either stream.
    assert out("heard: first line") == "<3 words, not kept>"
    assert out("Got it. synthetic private text") == "<5 words, not kept>"
    assert out("Ready. Hold Super+T to talk again.") == "<6 words, not kept>"  # status is never on stdout
    assert err("Ready. Hold Super+T to talk again. and private words") == "<9 words, not kept>"
    for line in (
        READY,
        "Ready. Hold Super+T to talk again.",
        "Listening… let go (or press Super+T again) to send.",
        "Stopped. Nothing was sent.",
        "(too short, hold the key while you speak)",
        "✓ done (0.8 s)",
    ):
        assert err(line) == line
    # GNOME's own shortcut labels, as the ThinkPad prints them.
    for line in (
        "Ready. Hold Press <Super>t, say your request, let go. Press <Super>Escape stops everything. Ctrl+C quits.",
        "Ready. Hold Press <Super>t to talk again.",
    ):
        assert err(line) == line
    assert err('✗ speech: Heard "abre firefox"') == "✗ <5 words, not kept>"
    assert ClientRedactor("stdout", keep_transcripts=True)("heard: x") == "heard: x"


def test_a_quote_that_spans_lines_is_taken_out_on_every_line():
    r = Redactor(False)
    out = [r(x) for x in ('✗ the model said "turn the', "volume up and", 'open spotify" and stopped', "Ready. Hold X")]
    assert out == [
        '✗ the model said "<2 words, not kept>',
        "<3 words, not kept>",
        '<2 words, not kept>" and stopped',
        "Ready. Hold X",
    ]


def test_every_phase_has_a_named_tray_icon():
    names = {icon_name(p) for p in Phase}
    marked = {icon_name(p, has_results=True) for p in Phase}
    assert len(marked) == len(names) == 6 and marked.isdisjoint(names)
    assert f"{APP_ID}-idle-symbolic" in names and f"{APP_ID}-muted-symbolic" in names
    shipped = {p.stem for p in (DESKTOP / "icons/hicolor/scalable/status").glob("*.svg")}
    assert names | marked <= shipped


def test_standalone_icons_match_the_full_theme():
    full = ROOT / "assets/linux/icons/hicolor"
    standalone = DESKTOP / "icons/hicolor"
    files = [f"scalable/apps/{APP_ID}.svg", f"symbolic/apps/{APP_ID}-symbolic.svg"]
    for phase in Phase:
        for available in (False, True):
            name = icon_name(phase, has_results=available)
            files.append(f"scalable/status/{name}.svg")
    for path in files:
        assert (standalone / path).read_bytes() == (full / path).read_bytes(), path


def test_settings_parse_and_reject_mistakes(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = parse(
        """
log_dir = "~/logs"
[services.brain]
port = 8792
command = ["~/bin/freefall", "serve"]
[services.client]
command = ["client", "--push-to-talk"]
[keys]
command = ["~/keys.sh"]
"""
    )
    assert [s.name for s in cfg.services] == ["brain", "client"]
    assert cfg.services[0].command[0] == str(tmp_path / "bin/freefall")
    assert cfg.log_dir == tmp_path / "logs" and cfg.keys_command == [str(tmp_path / "keys.sh")]
    assert cfg.keep_transcripts is False
    for bad in (
        "[services.brain]\ncommand=['x']",  # no client
        "[services.client]\ncommand=[]",
        "[services.client]\ncommand=['x']\nport=0",
        "[services.radio]\ncommand=['x']\n[services.client]\ncommand=['x']",
        "not toml [",
    ):
        with pytest.raises(ConfigError):
            parse(bad)


def test_configuration_error_keeps_status_available_without_service_controls():
    status = Status(phase=Phase.ERROR, detail="Missing client configuration", controls_available=False)
    items = menu_mod.build(status, autostart=False, has_keys=False)
    assert items[0].label == "Needs attention: Missing client configuration"
    controls = {item.action: item.enabled for item in items if item.action}
    assert {name for name, enabled in controls.items() if enabled} == {"show_status", "autostart", "quit"}
    assert not controls["start"] and not controls["restart"] and not controls["logs"]
    status.controls_available = True
    items = menu_mod.build(status, autostart=False, has_keys=False)
    assert all(item.enabled for item in items if item.action and item.action != "show_results")


def test_the_menu_offers_what_fits_the_state():
    labels = lambda items: [i.label for i in items if not i.separator]  # noqa: E731
    ready = feed(Status(), ("stderr", READY))
    items = menu_mod.build(ready, autostart=False, has_keys=True)
    assert labels(items)[:4] == [
        "Ready: Hold Super+T to talk · tap for hands-free",
        "Show results",
        "Show status",
        "Pause listening",
    ]
    assert "API keys…" in labels(items) and labels(items)[-1] == "Quit Cachivache"
    paused = menu_mod.build(Status(phase=Phase.PAUSED), autostart=True, has_keys=False)
    assert "Resume listening" in labels(paused) and "API keys…" not in labels(paused)
    assert next(i for i in paused if i.action == "autostart").toggle is True
    off = menu_mod.build(Status(phase=Phase.OFF), autostart=False, has_keys=False)
    assert "Start" in labels(off)
    ids = [i.id for i in items]
    assert len(ids) == len(set(ids))


def test_results_and_status_keep_separate_menu_ids_as_cards_arrive_and_retire():
    for available, unread, label in [
        (False, 0, "Show results"),
        (True, 2, "Show results (2)"),
        (True, 0, "Show results"),
    ]:
        items = menu_mod.build(Status(), False, False, has_results=available, unread=unread)
        actions = {item.action: item for item in items}
        assert actions["show_status"] == menu_mod.Item(10, "Show status", "show_status")
        assert actions["show_results"] == menu_mod.Item(15, label, "show_results", enabled=available)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


FAKE = [sys.executable, str(DESKTOP / "tests" / "fake_service.py")]


@pytest.mark.parametrize("args", [["server", "0"], ["client"]])
def test_app_fixture_exits_if_its_parent_has_already_gone(args, monkeypatch):
    # Model a test that exited before the child started its interpreter.
    monkeypatch.setenv("CACHIVACHE_FIXTURE_PARENT", "-1")
    subprocess.run([*FAKE, *args], check=True, timeout=5)


def _cfg(tmp_path, port, client=True):
    q = lambda xs: "[" + ", ".join(f'"{x}"' for x in xs) + "]"  # noqa: E731
    text = f"""
log_dir = "{tmp_path / "logs"}"
[services.brain]
port = {port}
ready_timeout = 10
command = {q([*FAKE, "server", str(port)])}
[services.client]
command = {q([*FAKE, "client"] if client else [sys.executable, "-c", "import sys; sys.exit(3)"])}
"""
    return parse(text)


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_the_supervisor_starts_in_order_pauses_the_client_and_stops_what_it_started(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    port = _free_port()
    lines, states = [], []
    sup = Supervisor(_cfg(tmp_path, port), lambda *a: lines.append(a), lambda *a: states.append(a))
    try:
        assert sup.start()
        assert port_open(port)
        assert _wait(lambda: ("client", "stderr", READY) in lines)
        order = [s[:2] for s in states]
        assert order.index(("brain", "running")) < order.index(("client", "running"))
        sup.pause()
        assert sup.services["client"].proc is None and port_open(port)
        assert sup.resume()
        assert sup.services["client"].alive()
        log = tmp_path / "logs" / "client.log"
        assert _wait(lambda: "<4 words, not kept>" in log.read_text(encoding="utf-8"))
        assert "open firefox" not in log.read_text(encoding="utf-8")
    finally:
        sup.stop()
    assert not port_open(port)
    assert sup.services["client"].proc is None


def test_a_service_already_running_is_used_and_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    port = _free_port()
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        states = []
        svc = Service(
            _cfg(tmp_path, port).services[0], tmp_path / "logs", False, lambda *a: None, lambda *a: states.append(a)
        )
        assert svc.start()
        assert svc.state == "external" and not svc.ours
        svc.stop()
        assert states[-1][1] == "stopped" and "left running" in states[-1][2]
        assert port_open(port)


def test_a_brain_left_by_an_earlier_run_is_adopted_and_stopped(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    port = _free_port()
    # Like with-keys.sh + the venv's console script: a wrapper that execs an
    # interpreter, so the process's command line is not the configured one.
    wrapper = tmp_path / "with-keys.sh"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    cfg = _cfg(tmp_path, port).services[0]
    cfg.command = [str(wrapper), *FAKE[1:], "server", str(port)]
    first = Service(cfg, tmp_path / "logs", False, lambda *a: None, lambda *a: None)
    assert first.start()
    first.proc = None  # the app died without stopping it
    second = Service(cfg, tmp_path / "logs", False, lambda *a: None, lambda *a: None)
    assert second.start()
    assert second.ours and second.state == "running"
    second.stop()
    assert _wait(lambda: not port_open(port))


def test_a_crashing_client_is_retried_then_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(Supervisor, "CLIENT_RETRIES", 1)
    port = _free_port()
    states = []
    sup = Supervisor(_cfg(tmp_path, port, client=False), lambda *a: None, lambda *a: states.append(a))

    # Keep the real failing processes. Let the test fire the retry timer.
    scheduled = []
    monkeypatch.setattr(threading.Timer, "start", lambda timer: scheduled.append(timer))

    def wait_for_crash():
        # The reaper reports failure before deciding whether to retry.
        reaper = sup.services["client"]._reaper
        reaper.join(timeout=5)
        assert not reaper.is_alive()

    try:
        assert sup.start()
        wait_for_crash()
        (retry,) = scheduled
        assert retry.interval == 2.0
        retry.function(*retry.args, **retry.kwargs)
        wait_for_crash()
        assert sum(s[:2] == ("client", "failed") for s in states) == 2
        assert scheduled == [retry]
    finally:
        sup.stop()


def test_quit_wins_over_a_restart_and_a_pending_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    port = _free_port()
    sup = Supervisor(_cfg(tmp_path, port), lambda *a: None, lambda *a: None)
    assert sup.start()
    sup.shutdown()
    assert not sup.restart() and not sup.start() and not sup.resume()
    sup._restart_client()
    assert not port_open(port)
    assert all(not s.alive() for s in sup.services.values())


def test_hands_free_lines_are_status_and_drive_the_listening_state():
    talk = (ROOT / "clients/linux/src/talk.rs").read_text(encoding="utf-8")
    for text in (
        '"Or tap {talk_keys} once to talk hands-free."',
        '"Listening… hands-free, just speak. Press {talk_keys} again to stop listening."',
        '"Stopped listening."',
        '"✗ the microphone stopped; stopped listening"',
        '"(ignored: not a request)"',
    ):
        assert text in talk, text
    err = ClientRedactor("stderr")
    for line in (
        "Or tap Super+T once to talk hands-free.",
        "Listening… hands-free, just speak. Press Super+T again to stop listening.",
        "Stopped listening.",
        "✗ the microphone stopped; stopped listening",
        "(ignored: not a request)",
    ):
        assert err(line) == line
    assert err("Stopped listening. and private words") == "<5 words, not kept>"
    status = feed(
        Status(),
        ("stderr", READY),
        ("stderr", "Listening… hands-free, just speak. Press Super+T again to stop listening."),
    )
    assert status.phase == Phase.HEARING
    feed(status, ("stderr", "Stopped listening."))
    assert status.phase == Phase.IDLE


def test_a_hands_free_session_leaves_no_unfinished_turn():
    """Ready, a tap (the hold's Listening line), hands-free, one request,
    one bit of talk that was not a request, then off: one finished turn."""
    status = feed(
        Status(),
        ("stderr", READY),
        ("stderr", "Listening… let go (or press Super+T again) to send."),
        ("stderr", "Listening… hands-free, just speak. Press Super+T again to stop listening."),
    )
    assert status.phase == Phase.HEARING and status.hands_free
    assert status.hint == "Just speak · press Super+T again to stop"
    assert not status.turns, "the tap was not a request"
    feed(status, ("stdout", "heard: turn the music down"), ("stderr", "✓ done (0.3 s)"))
    feed(status, ("stderr", "Listening… hands-free, just speak. Press Super+T again to stop listening."))
    feed(status, ("stdout", "heard: so I was thinking about dinner"), ("stderr", "(ignored: not a request)"))
    feed(status, ("stderr", "Listening… hands-free, just speak. Press Super+T again to stop listening."))
    feed(status, ("stderr", "Stopped listening."), ("stderr", "Ready. Hold Super+T to talk again."))
    assert [t.ok for t in status.turns] == [True]
    assert status.phase == Phase.IDLE and not status.hands_free
    assert "tap for hands-free" in status.hint


def test_hands_free_ends_cleanly_when_the_microphone_or_shortcuts_go():
    for last in (
        "✗ the microphone stopped; stopped listening",
        "✗ the stop or talk shortcut went away (GNOME closed the shortcut session or a binding was removed); start again to rebind",
    ):
        status = feed(
            Status(),
            ("stderr", READY),
            ("stderr", "Listening… hands-free, just speak. Press Super+T again to stop listening."),
            ("stderr", last),
        )
        assert not status.hands_free and status.phase == Phase.IDLE
        assert all(t.ok is not None for t in status.turns)


def test_desktop_stop_stays_before_done_even_when_stdout_lags(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cfg = _cfg(tmp_path, _free_port()).services[-1]
    cfg.command = [*FAKE, "client-stop"]
    ready, drained = threading.Event(), threading.Event()
    status = Status()

    def receive(_, stream, line):
        apply_client_line(status, stream, line)
        if line.startswith("Ready."):
            ready.set()
        if line == "end":
            drained.set()

    service = Service(cfg, tmp_path, False, receive, lambda *_: None)
    pump = service._pump

    def delayed(stream, pipe):
        if stream == "stdout":
            ready.wait(5)
        pump(stream, pipe)

    monkeypatch.setattr(service, "_pump", delayed)
    try:
        assert service.start() and ready.wait(5) and drained.wait(5)
        assert status.phase == Phase.IDLE
        (turn,) = status.turns
        assert turn.heard == "PRIVATE_FIXTURE" and turn.stopped and turn.ok is False
        assert turn.seconds == 0.5
        log = service.log_path.read_text()
        assert "PRIVATE_FIXTURE" not in log and "✓ done (0.5 s)" in log
        assert service.last_error.startswith("Ready.")
    finally:
        service.stop()


def test_ordered_client_output_cannot_become_a_log_status_or_last_error(tmp_path):
    lines = []
    client = Service(
        _cfg(tmp_path, _free_port()).services[-1], tmp_path, False, lambda *line: lines.append(line), lambda *_: None
    )
    client._open_log()
    try:
        client._pump("stderr", io.BytesIO(b"@cachivache-output Ready. Hold Super+T to talk again.\n"))
    finally:
        client._close_log()
    assert lines == [("client", "stdout", "Ready. Hold Super+T to talk again.")]
    assert not client.last_error
    assert "Ready." not in client.log_path.read_text()


def _client_service(tmp_path):
    return Service(_cfg(tmp_path, _free_port()).services[-1], tmp_path, False, lambda *_: None, lambda *_: None)


_HANDS_FREE_ON = "Listening… hands-free, just speak. Press Super+T again to stop listening.\n".encode()


class _Ended:
    """A client process that has ended, for Service._reap."""

    stdout = stderr = None

    def wait(self, *_):
        return 0


def _ended(client, lines: bytes, *, stopping=True, pumps=()):
    """Feed the client's last lines, then record its end as _reap does."""
    client.proc = proc = _Ended()
    proc.stderr = io.BytesIO(lines)
    client._open_log()
    client._pump("stderr", proc.stderr)
    client.stopping = stopping
    client._reap(proc, pumps)


def test_hands_free_listening_comes_back_after_a_restart_but_not_after_the_users_off_tap(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    client = _client_service(tmp_path)
    assert not client._was_listening()
    # A restart: the supervisor stops the client, which prints nothing more.
    _ended(client, _HANDS_FREE_ON)
    assert client.listening_path.is_file()
    again = _client_service(tmp_path)
    assert again._was_listening(), "the next start listens hands-free again"
    assert not again._was_listening() and not client.listening_path.exists(), "once"

    # While the client runs there is no mark at all.
    client = _client_service(tmp_path)
    client._open_log()
    client._pump("stderr", io.BytesIO(_HANDS_FREE_ON))
    client._close_log()
    assert not client.listening_path.exists()

    # The user's own off tap ends it for the next start too, also when the
    # line is still in the pipe as the supervisor stops the client.
    client = _client_service(tmp_path)
    _ended(client, _HANDS_FREE_ON + b"Stopped listening.\n")
    assert not _client_service(tmp_path)._was_listening()
    client = _client_service(tmp_path)
    _ended(client, _HANDS_FREE_ON + "✗ the microphone stopped; stopped listening\n".encode())
    assert not _client_service(tmp_path)._was_listening()


def test_a_mark_that_cannot_be_used_up_restores_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    client = _client_service(tmp_path)
    _ended(client, _HANDS_FREE_ON)
    assert client.listening_path.is_file()

    def refuse(path, *a, **k):
        raise PermissionError(path)

    monkeypatch.setattr(os, "unlink", refuse)
    assert not _client_service(tmp_path)._was_listening()


def test_a_mark_left_by_a_failed_start_is_gone_after_the_users_off(tmp_path, monkeypatch):
    # Codex on #680: the mark survived a start that could not remove it,
    # then the user turned listening on and off, and the next restart
    # listened again.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _ended(_client_service(tmp_path), _HANDS_FREE_ON)
    unlink = os.unlink
    with monkeypatch.context() as m:
        m.setattr(os, "unlink", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
        second = _client_service(tmp_path)
        assert not second._was_listening() and second.listening_path.exists()
    assert os.unlink is unlink
    _ended(second, _HANDS_FREE_ON + b"Stopped listening.\n")
    assert not second.listening_path.exists()
    assert not _client_service(tmp_path)._was_listening()

    # The same for an end that was not listening at all, or not fully read.
    for lines, pumps in ((b"Ready.\n", ()), (_HANDS_FREE_ON, "stuck")):
        client = _client_service(tmp_path)
        assert client._mark_listening()
        if pumps == "stuck":
            monkeypatch.setattr(Service, "DRAIN_S", 0.05)
            release = threading.Event()
            reader = threading.Thread(target=release.wait, daemon=True)
            reader.start()
            _ended(client, lines, pumps=(reader,))
            release.set()
        else:
            _ended(client, lines)
        assert not client.listening_path.exists()


def test_the_mark_survives_the_other_services_ending_in_a_full_restart(tmp_path, monkeypatch):
    # The supervisor stops the client, then the brain, then Whisper: only
    # the client's end decides about the mark.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    services = _cfg(tmp_path, _free_port()).services
    client = Service(services[-1], tmp_path, False, lambda *_: None, lambda *_: None)
    _ended(client, _HANDS_FREE_ON)
    assert client.listening_path.is_file()
    for cfg in services[:-1]:
        other = Service(cfg, tmp_path, False, lambda *_: None, lambda *_: None)
        assert other.cfg.name != "client"
        _ended(other, b"bye\n")
    assert client.listening_path.is_file()
    assert Service(services[-1], tmp_path, False, lambda *_: None, lambda *_: None)._was_listening()


def test_lines_not_read_in_time_or_a_replaced_client_leave_no_mark(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(Service, "DRAIN_S", 0.05)
    release = threading.Event()
    stuck = threading.Thread(target=release.wait, daemon=True)
    stuck.start()
    try:
        # A reader still busy: an Off may be among what it has not read.
        client = _client_service(tmp_path)
        _ended(client, _HANDS_FREE_ON, pumps=(stuck,))
        assert client.proc is None and not client.listening_path.exists()

        # Another client was started while the old one's lines were read:
        # the old end touches nothing of the new one.
        client = _client_service(tmp_path)
        client.proc = old = _Ended()
        old.stderr = io.BytesIO(_HANDS_FREE_ON)
        client._open_log()
        client._pump("stderr", old.stderr)
        newer = _Ended()
        # A late line of the old client says nothing about the new one.
        client.proc = newer
        client._hands_free = False
        client._pump("stderr", io.BytesIO(_HANDS_FREE_ON))
        assert not client._hands_free
        client.proc, client._hands_free = old, True

        class Swap(threading.Thread):
            def join(self, timeout=None):
                client.proc = newer

            def is_alive(self):
                return False

        client._reap(old, (Swap(),))
        assert client.proc is newer and client._log is not None and not client.listening_path.exists()
        client._close_log()
    finally:
        release.set()


def test_only_a_plain_fresh_mark_of_ours_restores_listening(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    client = _client_service(tmp_path)
    mark = client.listening_path
    mark.parent.mkdir(parents=True)
    # A directory.
    mark.mkdir()
    assert not client._was_listening()
    mark.rmdir()
    # A link to a fresh file: not followed, and replaced by a real mark.
    target = tmp_path / "elsewhere"
    target.write_text("")
    mark.symlink_to(target)
    assert not client._was_listening() and target.exists() and not mark.is_symlink()
    mark.symlink_to(target)
    before = target.stat().st_mtime_ns
    assert client._mark_listening() and mark.is_file() and not mark.is_symlink()
    assert target.stat().st_mtime_ns == before
    assert client._was_listening()
    # A named pipe never blocks the supervisor.
    os.mkfifo(mark)
    assert client._mark_listening() and mark.is_file()
    mark.unlink()
    os.mkfifo(mark)
    assert not client._was_listening()
    # A time in the future, and one too long ago.
    for shift in (120, -Service.LISTEN_AGAIN_S - 5):
        assert client._mark_listening()
        at = time.time() + shift
        os.utime(mark, (at, at))
        assert not client._was_listening() and not mark.exists()


def test_the_client_is_started_listening_when_hands_free_was_on(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    seen = {}

    def popen(command, *, env, **_):
        seen.update(env)
        raise OSError("not started in this test")

    monkeypatch.setattr(subprocess, "Popen", popen)
    # A flag inherited from the launch environment does not count.
    monkeypatch.setenv("CACHIVACHE_LISTEN_ON_START", "1")
    client = _client_service(tmp_path)
    client.cfg.command = ["true"]
    assert not client.start() and "CACHIVACHE_LISTEN_ON_START" not in seen
    client._mark_listening()
    assert not client.start() and seen.get("CACHIVACHE_LISTEN_ON_START") == "1"
