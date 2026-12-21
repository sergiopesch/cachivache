"""The decision step in a session: a spoken utterance is read whole and the
tool it names runs directly. Offline: the decision and the answer tier are
stubbed, no network."""

import asyncio
import contextlib
import functools
import json
from contextlib import asynccontextmanager

import pytest
from test_firstrun import _frame, _send
from ws_test_server import socket_dir, ws_connection

import freefall.server.session as session_mod
from freefall.config import Config
from freefall.server import Hub
from freefall.tools import answer as answers
from freefall.tools import decide as deciding

CAPS = ("answers.disclosed", "decides.disclosed", "media.mpris", "open.url", "open.app_only", "quit.app")


_REAL_SITE_EXISTS = session_mod.Session._site_exists


@pytest.fixture(autouse=True)
def looked_up(monkeypatch):
    """No test asks a real resolver: every name exists unless a test says
    otherwise. Returns the hosts that were looked up."""
    hosts = []

    async def exists(host):
        hosts.append(host)
        return True

    monkeypatch.setattr(session_mod.Session, "_site_exists", staticmethod(exists))
    return hosts


@asynccontextmanager
async def _session(
    monkeypatch, capabilities=CAPS, on=True, keys=("OPENAI_API_KEY", "TYPESAFE_API_KEY"), mode="dry-run"
):
    for name in ("OPENAI_API_KEY", "TYPESAFE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name in keys:
        monkeypatch.setenv(name, "k-test")
    if mode != "dry-run":
        # A live mode: the decided tools act before any planner; the scripted
        # demo planner, never reached here, would otherwise refuse the mode.
        monkeypatch.setattr(session_mod, "scripted", lambda spec: False)
    cfg = Config(provider="fake:demo", decider="local", answers="fake:router", decide_tools=on)
    hub = Hub(cfg)
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await _send(
                ws,
                "session.create",
                mode=mode,
                modes=sorted({"dry-run", mode}),
                capabilities=list(capabilities),
                platform="linux",
            )
            await ws.send(_frame())
            async with asyncio.timeout(5):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            yield ws, next(iter(hub.sessions))


SILENT = object()
REFUSED = object()  # ok: false with no error text (valid per the protocol)


async def _events(ws, until=("done", "stopped"), unknown=(), observed=None):
    """`unknown`: open lines the client answers with "no such program".
    `observed`: what the client reports it saw for a line, by line."""
    seen = []
    async with asyncio.timeout(5):
        while True:
            ev = json.loads(await ws.recv())
            if ev["type"] == "computer.commands":
                for c in ev["data"]["cmds"]:
                    if observed and observed.get(c["line"]) is SILENT:
                        continue  # the client never answers this line
                    result = dict(cmd_id=c["cmd_id"], at=1, ok=True)
                    if observed and observed.get(c["line"]) is REFUSED:
                        result = dict(cmd_id=c["cmd_id"], at=1, ok=False)
                        await _send(ws, "computer.command.results", results=[result])
                        continue
                    if observed and c["line"] in observed:
                        result["observed"] = observed[c["line"]]
                    if c["line"] in unknown:
                        error = (
                            unknown[c["line"]]
                            if isinstance(unknown, dict)
                            else "unknown_app: no app or folder called that"
                        )
                        result = dict(cmd_id=c["cmd_id"], at=1, ok=False, error=error)
                    await _send(ws, "computer.command.results", results=[result])
            seen.append(ev)
            if ev["type"] == "task.updated" and ev["data"]["state"] in until:
                return seen


def _decides(monkeypatch, *calls, fail=None, heard=None, fast=None, wait=0.0, play=None, backend="jev"):
    """The decision step's answer. `fast`: the route the classifier chose on
    its own, or (route, site) with its answer to "which site" (None: it gave
    no answer), or (route, site, how sure it was of the route[, how sure
    that he asked for something]). `play`: its share for "play music"."""

    async def decide(text, earlier=(), **kw):
        if heard is not None:
            heard.append((text, kw.get("openai_key"), kw.get("typesafe_key")))
        await asyncio.sleep(wait)
        if fail is not None:
            raise fail
        route, site = (fast, "none") if isinstance(fast, str) else (fast or (None, None))[:2]
        sure = fast[2] if isinstance(fast, tuple) and len(fast) >= 3 else 0.95
        asked = fast[3] if isinstance(fast, tuple) and len(fast) == 4 else 0.9
        second = deciding.Fast(route, site, asked, sure, 0.1, backend, play) if route else None
        # The real shape: one time per call made (tools/decide.py).
        return deciding.Decision(
            [deciding.Call(n, a) for n, a in calls], "luna", {"classify": 140.0, "tools": 510.0}, second
        )

    monkeypatch.setattr(deciding, "decide", decide)


def _go(
    monkeypatch,
    said,
    *,
    spoken=True,
    answered=None,
    limit=None,
    slow_clear=0.0,
    ran=None,
    unknown=(),
    observed=None,
    **kw,
):
    """Say `said`; returns (events, planned, requests the answer tier got)."""
    planned, asked = [], []

    async def fake_answer(request, provider, key, **k):
        asked.append(request)
        return answered

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        async with _session(monkeypatch, **kw) as (ws, s):
            original = s.plan

            async def plan(*a, **k):
                planned.append(k.get("request"))
                return await original(*a, **k)

            s.plan = plan
            if limit is not None:
                s.cfg.max_seconds = limit
            if slow_clear:

                async def clear(user=True):
                    await asyncio.sleep(slow_clear)

                s._clear_stage = clear
            if ran is not None:
                run = s.run_instant

                async def run_instant(*a, **k):
                    ran.append(1)
                    return await run(*a, **k)

                s.run_instant = run_instant
            await s.start(said, user=True, stt_ms=5 if spoken else None)
            return await _events(ws, unknown=unknown, observed=observed)

    return asyncio.run(go()), planned, asked


def _lines(seen):
    return [c["line"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]


@pytest.mark.parametrize(
    "call, line",
    [
        (("music_control", {"action": "pause"}), "media pause"),
        (("music_control", {"action": "next"}), "media next"),
        # 19 Dec, "play something, you choose": no search for a made-up name.
        (("play_music", {"query": None}), "media play"),
        (("play_music", {"query": "  "}), "media play"),
        (("play_music", {"query": "null"}), "media play"),  # round 45: the word, not the value
        (("volume", {"action": "up", "amount": None}), "volume +10"),
        (("volume", {"action": "set", "amount": 30}), "volume 30"),
        (("open_site", {"site": "youtube"}), 'open "https://www.youtube.com/"'),
        (("open_app", {"name": "Calculator"}), 'open "Calculator"'),
    ],
)
def test_a_decided_tool_runs_as_one_direct_line_and_nothing_is_planned(monkeypatch, call, line):
    # 18 Dec: a correction was dropped as unclear before any model read it.
    heard = []
    _decides(monkeypatch, call, heard=heard)
    seen, planned, asked = _go(monkeypatch, "No. I said the other one, come on.")
    assert _lines(seen) == [line]
    assert not planned and not asked
    assert seen[-1]["data"]["state"] == "done"
    assert heard == [("No. I said the other one, come on.", "k-test", "k-test")]


def test_talk_that_is_not_a_request_runs_nothing(monkeypatch):
    _decides(monkeypatch, ("ignore", {"reason": "complaint"}))
    seen, planned, asked = _go(monkeypatch, "This is taking twenty seconds, it is so slow.")
    assert not _lines(seen) and not planned and not asked
    assert seen[-1]["data"]["state"] == "stopped"


@pytest.mark.parametrize(
    "call, request_text",
    [
        (("web_answer", {"question": "who won the race on Sunday"}), "who won the race on Sunday"),
        (("shop", {"query": "black jackets"}), "shop for black jackets"),
        (("weather", {"place": "Madrid"}), "what's the weather in Madrid"),
        (("weather", {"place": None}), "what's the weather"),
        (("weather", {"place": "Lisbon", "when": "tomorrow"}), "what's the weather in Lisbon tomorrow"),
        (("weather", {"place": None, "when": "later today"}), "what's the weather later today"),
        (("weather", {"place": "Madrid", "when": "Now"}), "what's the weather in Madrid"),
        (("weather", {"place": "Madrid", "when": None}), "what's the weather in Madrid"),
    ],
)
def test_a_decided_lookup_goes_to_the_answer_tier_as_that_request(monkeypatch, call, request_text):
    _decides(monkeypatch, call)
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, "Um, I meant, you know, that thing.", answered=out)
    assert asked == [request_text] and not planned and not _lines(seen)


@pytest.mark.parametrize(
    "call",
    [
        ("open_site", {"site": "localhost:8080"}),  # never a host that is not a public site name
        ("open_site", {"site": "file:///etc/passwd"}),
        ("volume", {"action": "set", "amount": 900}),
        ("volume", {"action": "set", "amount": None}),
        ("music_control", {"action": "shuffle"}),
    ],
)
def test_a_call_with_no_direct_tool_goes_on_as_before(monkeypatch, call):
    _decides(monkeypatch, call)
    seen, planned, asked = _go(monkeypatch, "Close all the windows please")
    assert asked == ["Close all the windows please"] and planned == ["Close all the windows please"]


def test_a_question_asked_sideways_is_never_run_as_a_command(monkeypatch):
    _decides(monkeypatch, ("music_control", {"action": "pause"}))
    seen, planned, asked = _go(monkeypatch, "I was wondering how to pause the music.")
    assert not _lines(seen)


def test_a_request_to_close_never_opens(monkeypatch):
    _decides(monkeypatch, ("open_app", {"name": "Brave"}))
    seen, planned, asked = _go(monkeypatch, "Close the Brave windows")
    assert not any(line.startswith("open") for line in _lines(seen))


def test_a_failed_decision_goes_on_as_before_and_logs_no_provider_text(monkeypatch, capsys):
    _decides(monkeypatch, fail=deciding.DecideError("http 500"))
    logged = []
    monkeypatch.setattr(session_mod, "log", logged.append)
    seen, planned, asked = _go(monkeypatch, "what's the capital of France?")
    assert asked == ["what's the capital of France?"]
    assert any("decide failed: http 500" in line for line in logged)
    assert not any("France" in line for line in logged)


@pytest.mark.parametrize(
    "kw",
    [
        {"on": False},
        {"capabilities": tuple(c for c in CAPS if c != "decides.disclosed")},
        {"keys": ("TYPESAFE_API_KEY",)},
        {"spoken": False},
    ],
)
def test_the_step_is_off_without_the_setting_the_disclosure_a_key_or_speech(monkeypatch, kw):
    heard = []
    _decides(monkeypatch, ("ignore", {"reason": "unclear"}), heard=heard)
    seen, planned, asked = _go(monkeypatch, "what's the capital of France?", **kw)
    assert heard == [] and asked == ["what's the capital of France?"]


@pytest.mark.parametrize(
    "keys, services",
    [(("OPENAI_API_KEY", "TYPESAFE_API_KEY"), ["typesafe", "openai"]), (("OPENAI_API_KEY",), ["openai"])],
)
def test_the_session_says_where_the_utterance_goes(monkeypatch, keys, services):
    async def go(**kw):
        async with _session(monkeypatch, **kw) as (ws, s):
            return s._decide_services()

    assert asyncio.run(go(keys=keys)) == services
    assert asyncio.run(go(keys=keys, on=False)) == []


def test_the_setting_is_off_by_default_and_not_set_by_a_cloned_repo():
    assert Config().decide_tools is False


def _sure(monkeypatch, yes, asked=None):
    async def sure(text, question, earlier=(), **kw):
        if asked is not None:
            asked.append(question)
        return yes

    monkeypatch.setattr(deciding, "sure", sure)


CLOSE_BRAVE = ("close", {"what": "brave", "scope": "all_windows"})


@pytest.mark.parametrize("said", ["Close or brave windows.", "No, I said close Brave, all of it.", "Close Brave."])
def test_a_close_both_readers_heard_and_the_check_confirms_quits_the_app(monkeypatch, said):
    # Sergio, 18 Dec 21:50 UTC: "close Brave" may quit the whole browser.
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    questions = []
    _sure(monkeypatch, True, questions)
    seen, planned, asked = _go(monkeypatch, said)
    assert _lines(seen) == ['quit "brave"'] and not planned and not asked
    assert len(questions) == 1 and '"brave"' in questions[0]


@pytest.mark.parametrize(
    ("via", "done"),
    [
        ("sigterm-exited", True),
        ("sigterm-open", False),
        ("mpris-quit-exited", True),
        ("mpris-quit-open", False),
        ("sigterm", True),
        ("dry-run", True),
        (None, True),
    ],
)
def test_a_quit_is_done_only_unless_the_client_saw_the_app_stay_open(monkeypatch, via, done):
    # NVIDIA's evidence-gated completion: a quit the client watched and the
    # app did not exit (a "save changes?" prompt) is never reported as done.
    # An older client says nothing either way, so nothing changes for it.
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    _sure(monkeypatch, True)
    observed = {'quit "brave"': {"via": via}} if via else None
    seen, planned, asked = _go(monkeypatch, "Close Brave.", observed=observed)
    assert _lines(seen) == ['quit "brave"'] and not planned
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert seen[-1]["data"]["state"] == ("done" if done else "stopped")
    assert errors == ([] if done else ["Brave did not close. It is still open."])


@pytest.mark.parametrize("mode", ["background", "dry-run"])
def test_a_line_the_client_never_answers_is_reported_as_unknown_and_not_sent_again(monkeypatch, mode):
    # NVIDIA's reconciliation, not replay: no answer is not "did not run".
    # A dry run acted on nothing, so it never says it may have (Codex on #993).
    from freefall.server import dispatch

    monkeypatch.setattr(dispatch, "ACK_TIMEOUT_S", 0.05)
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    _sure(monkeypatch, True)
    seen, planned, _ = _go(monkeypatch, "Close Brave.", observed={'quit "brave"': SILENT}, mode=mode)
    assert _lines(seen) == ['quit "brave"'] and not planned, "one command, never sent again"
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert seen[-1]["data"]["state"] == "stopped" and len(errors) == 1
    if mode == "dry-run":
        assert "dry run" in errors[0] and "may or may not" not in errors[0]
    else:
        assert "may or may not have happened" in errors[0] and "did not run" not in errors[0]


def test_an_explicit_failure_without_detail_is_not_called_no_answer(monkeypatch):
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    _sure(monkeypatch, True)
    seen, _, _ = _go(monkeypatch, "Close Brave.", observed={'quit "brave"': REFUSED}, mode="background")
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert seen[-1]["data"]["state"] == "stopped"
    assert len(errors) == 1 and "did not run" in errors[0] and "no answer" not in errors[0]


def test_the_quit_check_is_asked_at_its_own_measured_line(monkeypatch):
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    lines = []

    async def sure(text, question, earlier=(), **kw):
        lines.append(kw.get("yes_from"))
        return True

    monkeypatch.setattr(deciding, "sure", sure)
    seen, _, _ = _go(monkeypatch, "Close Brave.")
    assert _lines(seen) == ['quit "brave"'] and lines == [deciding.QUIT_SURE_FROM]


@pytest.mark.parametrize(
    "said",
    [
        # Codex on #703: a mistaken close decision for each of these.
        "Hide Brave.",
        "Don't close Brave.",
        "No cierres Brave.",
        "Close just this tab in Brave.",
        "How do I close Brave?",
        "Close Firefox but leave Brave open.",
    ],
)
@pytest.mark.parametrize("fast, yes", [("close", False), ("ignore", True), (None, True)])
def test_a_mistaken_close_quits_nothing_unless_every_check_agrees(monkeypatch, said, fast, yes):
    _decides(monkeypatch, CLOSE_BRAVE, fast=fast)
    _sure(monkeypatch, yes)
    seen, planned, asked = _go(monkeypatch, said)
    assert not any(line.startswith("quit") for line in _lines(seen))


@pytest.mark.parametrize(
    "call, fast, yes",
    [
        # 19 Dec: the classifier at 0.56 and 0.59; the planner pressed keys.
        (("close", {"what": "current", "scope": "window"}), ("close", "none", 0.56), True),
        (("close", {"what": "current", "scope": "window"}), "ignore", True),
        (CLOSE_BRAVE, ("close", "none", 0.59), False),  # leaning: asked, and the check said no
        (CLOSE_BRAVE, ("close", "none", 0.59, 0.3), True),  # leaning, but no request heard
        (CLOSE_BRAVE, "close", False),  # both heard it, the check said no
        (("close", {"what": "firefox", "scope": "all_windows"}), "close", True),  # he did not name that app
        (("close", {"what": "brave"}), "close", True),  # no scope
        (("close", {"what": "brave", "scope": "everything"}), "close", True),  # a scope nobody defined
    ],
)
def test_a_close_the_checks_turned_down_never_reaches_the_planner(monkeypatch, call, fast, yes):
    _decides(monkeypatch, call, fast=fast)
    _sure(monkeypatch, yes)
    seen, planned, asked = _go(monkeypatch, "This is so slow, close it or whatever, Brave I mean.")
    assert not _lines(seen) and not planned and not asked
    assert ["left it alone" in e["data"]["message"] for e in seen if e["type"] == "error"] == [True]


QUIT_SPOTIFY = ("close", {"what": "spotify", "scope": "all_windows"})


def _score(value):
    """A first reader that answers `value`, for the real `deciding.sure`."""

    async def ask(message, question, key):
        return value

    return ask


@pytest.mark.parametrize("said", ["Quit Spotify.", "Shut Spotify down."])
def test_a_classifier_that_leans_to_close_is_asked_at_the_stricter_line(monkeypatch, said):
    # Round 71: the classifier chose close 0.47 to 0.61 sure; nothing quit.
    _decides(monkeypatch, QUIT_SPOTIFY, fast=("close", "none", 0.52))
    lines = []

    async def sure(text, question, earlier=(), **kw):
        lines.append(kw.get("yes_from"))
        return True

    monkeypatch.setattr(deciding, "sure", sure)
    seen, planned, asked = _go(monkeypatch, said)
    assert _lines(seen) == ['quit "spotify"'] and not planned and not asked
    assert lines == [deciding.SURE_FROM]


@pytest.mark.parametrize(
    "fast",
    [
        ("ignore", "none", 0.52),  # another route
        ("close", "none", 0.52, 0.3),  # no request heard
        ("open_app", "none", 0.95),
        None,
    ],
)
def test_only_a_close_the_classifier_chose_is_asked_about(monkeypatch, fast):
    _decides(monkeypatch, QUIT_SPOTIFY, fast=fast)
    questions = []
    _sure(monkeypatch, True, questions)
    seen, _, _ = _go(monkeypatch, "Quit Spotify.")
    assert not questions and not any(line.startswith("quit") for line in _lines(seen))


@pytest.mark.parametrize(
    "said",
    [
        "Close only this Firefox window, leave the others open.",
        "Cierra solo esta ventana de Firefox.",
        "Close this Firefox window.",
    ],
)
@pytest.mark.parametrize("fast", ["close", ("close", "none", 0.52)])
def test_one_window_never_quits_the_app_even_on_a_yes(monkeypatch, said, fast):
    # Codex on #871: a wrong yes must not end every window of the app.
    _decides(monkeypatch, ("close", {"what": "firefox", "scope": "window"}), fast=fast)
    monkeypatch.setattr(deciding, "sure", functools.partial(deciding.sure, ask=_score(0.99)))
    monkeypatch.setattr(session_mod.Session, "screen_unreachable", lambda self: True)
    seen, planned, asked = _go(monkeypatch, said)
    assert not planned and not asked and not _lines(seen)
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    # Both readers agreed: the one-window card; leaning: "left it alone".
    assert len(errors) == 1
    assert (errors[0] == session_mod.Session.CANT_CLOSE_ONE) is (fast == "close")


@pytest.mark.parametrize("said", ["Please close the calculator.", "Cierra la calculadora, calculator."])
def test_a_named_app_with_all_windows_quits_on_the_measured_yes(monkeypatch, said):
    _decides(monkeypatch, ("close", {"what": "calculator", "scope": "all_windows"}), fast="close")
    monkeypatch.setattr(deciding, "sure", functools.partial(deciding.sure, ask=_score(0.9)))
    seen, planned, asked = _go(monkeypatch, said)
    assert _lines(seen) == ['quit "calculator"'] and not planned and not asked


@pytest.mark.parametrize("score, quits", [(0.86, False), (0.91, True)])
def test_a_leaning_close_needs_the_default_line_through_the_real_check(monkeypatch, score, quits):
    _decides(monkeypatch, QUIT_SPOTIFY, fast=("close", "none", 0.52))
    monkeypatch.setattr(deciding, "sure", functools.partial(deciding.sure, ask=_score(score)))
    seen, _, _ = _go(monkeypatch, "Quit Spotify.")
    assert (_lines(seen) == ['quit "spotify"']) is quits


def test_the_tool_caller_is_told_to_name_the_whole_app(monkeypatch):
    scope = next(schema for n, _, schema in deciding.TOOLS if n == "close")["properties"]["scope"]
    assert "all_windows when he names an app" in scope["description"]


def test_one_tab_is_never_asked_about_as_the_whole_app(monkeypatch):
    _decides(monkeypatch, ("close", {"what": "firefox", "scope": "tab"}), fast="close")
    questions = []
    _sure(monkeypatch, True, questions)
    monkeypatch.setattr(session_mod.Session, "screen_unreachable", lambda self: True)
    seen, _, _ = _go(monkeypatch, "Close this Firefox tab.")
    assert not questions and not _lines(seen)


def test_one_window_both_readers_heard_still_goes_to_the_planner(monkeypatch):
    _decides(monkeypatch, ("close", {"what": "current", "scope": "tab"}), fast="close")
    seen, planned, asked = _go(monkeypatch, "Close this tab.")
    assert planned


@pytest.mark.parametrize("scope", ["tab", "window"])
def test_one_window_in_the_full_screen_session_is_declined_at_once(monkeypatch, scope):
    # Sergio's test, 19 Dec 12:28Z: there the client refuses every key, and
    # the planner ran 10 to 16 s and re-opened the app instead.
    _decides(monkeypatch, ("close", {"what": "current", "scope": scope}), fast="close")
    monkeypatch.setattr(session_mod.Session, "screen_unreachable", lambda self: True)
    seen, planned, asked = _go(monkeypatch, "Close this tab.")
    assert not planned and not asked and not _lines(seen)
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert errors == [session_mod.Session.CANT_CLOSE_ONE]


def test_nothing_quits_for_a_client_that_cannot(monkeypatch):
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    _sure(monkeypatch, True)
    caps = tuple(c for c in CAPS if c != "quit.app")
    seen, planned, asked = _go(monkeypatch, "Close all the Brave windows", capabilities=caps)
    # Codex on #734: not by the planner's key presses either.
    assert not _lines(seen) and not planned and not asked


def test_a_question_about_closing_quits_nothing(monkeypatch):
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "I was wondering how to close Brave.")
    assert not any(line.startswith("quit") for line in _lines(seen))


@pytest.mark.parametrize("question", ["try on the second one", "take my picture", "type hello", "open Calculator"])
def test_a_models_wording_is_looked_up_and_never_run(monkeypatch, question):
    # Codex on #699: web_answer("take my picture") reached the camera,
    # web_answer("type hello") reached the planner.
    _decides(monkeypatch, ("web_answer", {"question": question}))
    reached = []

    async def camera(self, t, *a):
        reached.append("camera")
        return await self._answer_finished(t)

    monkeypatch.setattr(session_mod.Session, "_photo", camera)
    monkeypatch.setattr(session_mod.Session, "_tryon", camera)
    for answered in (None, answers.Outcome("do", question, ms={"route": 1.0})):
        seen, planned, asked = _go(monkeypatch, "Is it going to rain later, do you think?", answered=answered)
        assert asked == [question] and not planned and not reached and not _lines(seen)
        errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
        assert errors == [session_mod.LOOKUP_FAILED]


def test_a_made_up_lookup_is_dropped_when_the_classifier_heard_no_request(monkeypatch):
    # Final replay, 19 Dec: a ramble got "I couldn't look that up" for a
    # question the tool caller made up; the classifier said ignore, 0.07.
    _decides(monkeypatch, ("web_answer", {"question": "What was I going to do?"}), fast=("ignore", "none", 1.0, 0.07))
    seen, planned, asked = _go(monkeypatch, "Hmm, what was I going to, oh yeah, pause it for a second.")
    assert not asked and not planned and not _lines(seen)
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert len(errors) == 1 and "didn't sound like a request" in errors[0]


@pytest.mark.parametrize(
    "fast",
    [
        ("ignore", "none", 0.6, 0.9),
        ("weather", "none", 0.5, 0.08),
        ("ignore", "none", 0.43, 0.08),  # round 44: the largest of several small scores
        None,
    ],
)
def test_a_lookup_is_kept_unless_the_classifier_is_sure_nothing_was_asked(monkeypatch, fast):
    _decides(monkeypatch, ("web_answer", {"question": "Will it rain later?"}), fast=fast)
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, "Is it going to rain later, do you think?", answered=out)
    assert asked == ["Will it rain later?"]


def test_a_declined_close_says_nothing_right_after_a_quit_that_ran(monkeypatch):
    # Final replay: the second sentence of "close all Brave windows. Close
    # all windows." put the notice up beside the quit.
    real = session_mod.Session._close_not_sure

    async def just_quit(self, t, *why):
        self._quit_at = session_mod.time.monotonic()
        return await real(self, t, *why)

    monkeypatch.setattr(session_mod.Session, "_close_not_sure", just_quit)
    _decides(monkeypatch, ("close", {"what": "current", "scope": "all_windows"}), fast="close")
    _sure(monkeypatch, False)
    seen, planned, asked = _go(monkeypatch, "Close all windows.")
    assert not _lines(seen) and not planned and not [e for e in seen if e["type"] == "error"]


def test_a_decided_lookup_the_router_calls_whats_playing_shows_it(monkeypatch):
    # 19 Dec, "turn it down and then tell me who's singing": nothing shown.
    _decides(monkeypatch, ("web_answer", {"question": "Who's singing right now?"}))
    out = answers.Outcome("do", "what's playing", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, "Tell me who's singing.", answered=out, capabilities=(*CAPS, "media.now"))
    assert _lines(seen) == ["media now"] and not planned
    assert not [e for e in seen if e["type"] == "error"]


@pytest.mark.parametrize("said", ["I was wondering how to tell who's singing.", "I wonder who sings this song."])
def test_a_sideways_question_the_step_shortened_still_sends_no_command(monkeypatch, said):
    # Codex on #738: the step's shorter wording hid the sideways question.
    _decides(monkeypatch, ("web_answer", {"question": "Who's singing right now?"}))
    out = answers.Outcome("do", "what's playing", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, said, answered=out, capabilities=(*CAPS, "media.now"))
    assert not _lines(seen) and not planned
    assert [e["data"]["message"] for e in seen if e["type"] == "error"] == [session_mod.LOOKUP_FAILED]


@pytest.mark.parametrize("command", ["pause the music", "next song", "volume up", "open Brave", "play jazz"])
def test_no_other_command_runs_from_a_decided_lookup(monkeypatch, command):
    _decides(monkeypatch, ("web_answer", {"question": "Who's singing right now?"}))
    out = answers.Outcome("do", command, ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, "Tell me who's singing.", answered=out, capabilities=(*CAPS, "media.now"))
    assert not _lines(seen) and not planned
    assert [e["data"]["message"] for e in seen if e["type"] == "error"] == [session_mod.LOOKUP_FAILED]


def _camera(monkeypatch):
    reached = []

    async def camera(self, t, *a):
        reached.append(t.title)
        return await self._answer_finished(t)

    monkeypatch.setattr(session_mod.Session, "_photo", camera)
    return reached


def test_the_camera_opens_when_both_readers_heard_a_request_for_a_picture(monkeypatch):
    reached = _camera(monkeypatch)
    _decides(monkeypatch, ("take_photo", {}), fast="take_photo")
    _go(monkeypatch, "No, I meant a picture of me, now.")
    assert len(reached) == 1
    _go(monkeypatch, "I was wondering how to take a picture.")
    assert len(reached) == 1


@pytest.mark.parametrize(
    "said",
    ["Don't take my picture.", "No me saques una foto.", "How do I take a photo?", "Find my old photos."],
)
@pytest.mark.parametrize("fast", [None, "ignore", "web_answer"])
def test_one_mistaken_reader_never_opens_the_camera(monkeypatch, said, fast):
    # Codex on #699: a wrong take_photo from the tool caller alone.
    reached = _camera(monkeypatch)
    _decides(monkeypatch, ("take_photo", {}), fast=fast)
    _go(monkeypatch, said, answered=answers.Outcome("answer", "Done.", ms={"route": 1.0}))
    assert not reached


@pytest.mark.parametrize("fast", [None, "ignore", ("take_photo", "none", 0.4)])
def test_his_fixed_photo_words_do_not_overrule_a_reader_who_heard_no_photo(monkeypatch, fast):
    # Sergio's test, 19 Dec 12:28Z: take_photo was not agreed by both
    # readers, early_photo matched his words, and the camera ran 35 s.
    reached = _camera(monkeypatch)
    _decides(monkeypatch, ("take_photo", {}), fast=fast)
    _go(monkeypatch, "Take my picture.", answered=answers.Outcome("answer", "Done.", ms={"route": 1.0}))
    assert not reached


def test_a_mixed_or_failed_decision_never_falls_back_to_the_camera(monkeypatch):
    # Codex on #831: an unasked play beside take_photo, and a decision error.
    reached = _camera(monkeypatch)
    _decides(monkeypatch, ("play_music", {"query": "test"}), ("take_photo", {}), fast="ignore", play=0.001)
    _go(monkeypatch, "Take my picture.", answered=answers.Outcome("answer", "Done.", ms={"route": 1.0}))
    _decides(monkeypatch, ("take_photo", {}), fail=deciding.DecideError("http 500"))
    _go(monkeypatch, "Take my picture.", answered=answers.Outcome("answer", "Done.", ms={"route": 1.0}))
    assert not reached


def test_his_fixed_photo_words_still_work_without_the_decision_step(monkeypatch):
    reached = _camera(monkeypatch)
    _go(monkeypatch, "Take my picture.", on=False)
    assert len(reached) == 1


def test_the_real_decision_shape_reaches_the_tool(monkeypatch):
    # The session once formatted Decision.ms (a dict) as one number and died.
    async def classify(message, key):
        return deciding.Fast("music_control", "none", 0.9, 0.9, 0.1, "jev")

    async def tools(message, key):
        return [deciding.Call("music_control", {"action": "pause"})]

    real = deciding.decide

    async def decide(text, earlier=(), **kw):
        return await real(text, earlier, classify=classify, tools=tools, **kw)

    monkeypatch.setattr(deciding, "decide", decide)
    seen, planned, asked = _go(monkeypatch, "No, I said stop it, the music.")
    assert _lines(seen) == ["media pause"] and not planned


def test_a_decision_that_outlasts_the_task_limit_runs_nothing(monkeypatch):
    # Codex on #699: deciding counts against the task's one limit.
    _decides(monkeypatch, ("music_control", {"action": "pause"}), wait=0.15)
    seen, planned, asked = _go(monkeypatch, "No, I said pause the music.", limit=0.05)
    assert not _lines(seen) and not planned and not asked
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["timeout"]
    assert seen[-1]["data"]["state"] == "stopped"
    # In time, the same decision runs.
    _decides(monkeypatch, ("music_control", {"action": "pause"}), wait=0.01)
    seen, planned, asked = _go(monkeypatch, "No, I said pause the music.", limit=5)
    assert _lines(seen) == ["media pause"]


def test_a_close_decided_after_the_task_limit_quits_nothing(monkeypatch):
    # Codex on #703: an expired decision must emit no quit line.
    _decides(monkeypatch, CLOSE_BRAVE, fast="close", wait=0.15)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Close Brave.", limit=0.05)
    assert not _lines(seen) and not planned
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["timeout"]


def test_a_confirming_check_that_outlasts_the_limit_quits_nothing(monkeypatch):
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")

    async def slow(text, question, earlier=(), **kw):
        await asyncio.sleep(0.3)
        return True

    monkeypatch.setattr(deciding, "sure", slow)
    seen, planned, asked = _go(monkeypatch, "Close Brave.", limit=0.1)
    assert not _lines(seen) and not planned


def test_a_stage_clear_that_uses_up_the_limit_sends_nothing(monkeypatch):
    # Codex on #699: the action must not start after the limit.
    _decides(monkeypatch, ("music_control", {"action": "pause"}))
    ran = []
    seen, planned, asked = _go(monkeypatch, "No, I said pause the music.", limit=0.05, slow_clear=0.1, ran=ran)
    assert ran == [] and not _lines(seen)
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["timeout"]


def test_a_stage_clear_that_uses_up_the_limit_quits_nothing(monkeypatch):
    _decides(monkeypatch, CLOSE_BRAVE, fast="close")
    _sure(monkeypatch, True)
    ran = []
    seen, planned, asked = _go(monkeypatch, "Close Brave.", limit=0.05, slow_clear=0.1, ran=ran)
    assert ran == [] and not _lines(seen)


def test_a_try_on_request_in_his_own_words_keeps_its_path(monkeypatch):
    # Bot review on #699: there is no try-on tool, so the decision step is not asked.
    heard = []
    _decides(monkeypatch, ("ignore", {"reason": "unclear"}), heard=heard)
    reached = []

    async def tryon(self, t, which, began):
        reached.append(which)
        return await self._answer_finished(t)

    monkeypatch.setattr(session_mod.Session, "_tryon", tryon)
    _go(monkeypatch, "try on the second one")
    assert reached == [1] and heard == []


BOTH = ("open_site", "other")  # the classifier chose open_site too, for a site that is none of its few


@pytest.mark.parametrize(
    "site, line",
    [
        ("x.com", 'open "https://x.com/home"'),  # a name the brain knows keeps its own page
        ("whatsapp.com", 'open "https://web.whatsapp.com/"'),
        ("bbc.co.uk", 'open "https://bbc.co.uk/"'),  # any other site: its front page
        ("x.org", 'open "https://x.org/"'),  # not X: another site stays itself
        ("amazon.com", 'open "https://amazon.com/"'),
        ("www.shop.example", 'open "https://www.shop.example/"'),  # the host is kept exactly
        ("https://www.example.com/a/b?q=his+words#frag", 'open "https://www.example.com/"'),
    ],
)
def test_any_site_the_decision_names_opens_as_a_bare_https_host(monkeypatch, site, line):
    # 18 Dec, Sergio: no hard-coded site cases. The model names the site,
    # the address is the brain's: no path, query, port or user part survives.
    _decides(monkeypatch, ("open_site", {"site": site}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert _lines(seen) == [line] and not planned and not asked
    assert seen[-1]["data"]["state"] == "done"


def _opens(seen):
    return [line for line in _lines(seen) if line.startswith("open")]


@pytest.mark.parametrize(
    "said",
    [
        "Close that site, I am done with it.",  # closing is never an open
        "I wonder if that site is any good.",  # a question asked sideways
        "Open it in Firefox.",  # another browser by name is planned
        "Don't open example.org.",  # a refusal
        "Please do not go to example.org now.",
        "No abras example.org.",
        "No me lleves a example.org.",
        "How do I open example.org?",  # a question about opening
        "Cómo abro example.org?",
        "Llévame a different.example.",  # he named another host than the model's
        "Take me to second.example, not example.org.",  # two hosts: which one is not the brain's call
        "Take me to example.org, actually second.example instead.",
        "Please show me www.example.org.",  # another host than the model's bare one
        "No quiero que abras example.org.",
        "Please explain how to open example.org.",
        "Explícame cómo abrir example.org.",
        "Do I need to open example.org?",
        "Como abro example.org?",
        "I said no, please avoid opening example.org.",
    ],
)
def test_a_decided_site_fails_closed_on_his_own_words(monkeypatch, said):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, said)
    assert not _opens(seen)


@pytest.mark.parametrize(
    "said",
    [
        "Llévame a example.org.",
        "Take me to example.org, please.",
        "Could I see example.org now?",
        "No, I said that site.",
    ],
)
def test_a_plain_request_for_the_site_still_opens_it(monkeypatch, said):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, said)
    assert _opens(seen) == ['open "https://example.org/"'] and not planned


@pytest.mark.parametrize(
    "fast",
    [
        None,  # the classifier gave no answer
        "web_answer",  # it read a question
    ],
)
def test_a_site_off_the_list_needs_both_readers(monkeypatch, fast):
    _sure(monkeypatch, True)
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=fast)
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert not _opens(seen)
    # A listed site keeps opening on the tool caller alone, as measured in round 33.
    _decides(monkeypatch, ("open_site", {"site": "youtube"}), fast=fast)
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert _opens(seen) == ['open "https://www.youtube.com/"']


def test_a_site_off_the_list_needs_a_yes_about_exactly_that_host(monkeypatch):
    questions = []
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, False, questions)
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert not _opens(seen)
    assert len(questions) == 1 and '"example.org"' in questions[0]
    # A listed site asks nothing more (round 33 timings stand).
    questions.clear()
    _decides(monkeypatch, ("open_site", {"site": "youtube.com"}))
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert _opens(seen) == ['open "https://www.youtube.com/"'] and not questions


def test_a_site_both_readers_chose_is_vouched_for_at_the_gate(monkeypatch):
    from freefall.safety.gate import SafetyGate

    seen_lines = []
    real = SafetyGate.assess

    async def assess(self, cmd, frame, context, **kw):
        seen_lines.append((cmd.raw, self.brain_line))
        return await real(self, cmd, frame, context, **kw)

    monkeypatch.setattr(SafetyGate, "assess", assess)
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    _go(monkeypatch, "Take me to that page I like.")
    assert seen_lines == [('open "https://example.org/"', 'open "https://example.org/"')]
    # The same listed site from both readers: vouched for.
    seen_lines.clear()
    _decides(monkeypatch, ("open_site", {"site": "youtube.com"}), fast=("open_site", "youtube"))
    _go(monkeypatch, "Take me to that page I like.")
    assert seen_lines == [('open "https://www.youtube.com/"', 'open "https://www.youtube.com/"')]
    # The tool caller alone, or a classifier that named no site or only
    # "another website" for one of its own: opened, but not vouched for.
    for fast in (None, ("open_site", "none"), ("open_site", "other")):
        seen_lines.clear()
        _decides(monkeypatch, ("open_site", {"site": "youtube.com"}), fast=fast)
        _go(monkeypatch, "Take me to that page I like.")
        assert seen_lines == [('open "https://www.youtube.com/"', None)]


@pytest.mark.parametrize("site", ["gmail", "example.org"])
def test_a_site_the_classifier_contradicts_does_not_open_directly(monkeypatch, site):
    # Codex on e0b192b8: the two readers agreed on the tool, not the place.
    _decides(monkeypatch, ("open_site", {"site": site}), fast=("open_site", "youtube"))
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert not _opens(seen)


def test_an_off_list_site_needs_the_classifier_to_have_meant_another_site(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=("open_site", "none"))
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Take me to that page I like.")
    assert not _opens(seen)


def test_a_bare_spoken_open_keeps_its_shortcut(monkeypatch):
    heard = []
    _decides(monkeypatch, ("ignore", {"reason": "x"}), heard=heard)
    seen, planned, asked = _go(monkeypatch, "Open YouTube.")
    assert _opens(seen) == ['open "https://www.youtube.com/"'] and not heard


@pytest.mark.parametrize(
    "said",
    [
        "How do I open GitHub?",  # round 35: opened it 3 of 3
        "Don't open YouTube, I am working.",
        "No abras YouTube ahora.",
        "Open GitHub in Firefox for me.",  # opened Firefox 3 of 3
        # Codex on #716: a choice, a change of mind, a later time.
        "Open YouTube or Gmail?",
        "Open Gmail no wait",
        "Open YouTube tomorrow",
        "Open the calculator or the files",
        "Abre YouTube mañana",
        "Open YouTube next Friday",  # a known site with a tail is not an app of that name
        "Open YouTube next week",
        "Open YouTube without sound",
    ],
)
def test_a_sentence_that_is_more_than_the_bare_open_is_read_by_the_decision_step(monkeypatch, said):
    heard = []
    _decides(monkeypatch, ("ignore", {"reason": "not a request to open"}), heard=heard)
    seen, planned, asked = _go(monkeypatch, said)
    assert len(heard) == 1 and not _opens(seen) and not planned


@pytest.mark.parametrize(
    "said, line",
    [
        ("Open Webex.", 'open "Webex"'),  # names that only look like site words
        ("Open WebStorm.", 'open "WebStorm"'),
        ("Open Firefox for me.", 'open "Firefox"'),
        ("Open Firefox Developer Edition.", 'open "Firefox Developer Edition"'),
        ("Open the calculator", 'open "calculator"'),
    ],
)
def test_a_plain_app_name_keeps_its_shortcut(monkeypatch, said, line):
    heard = []
    _decides(monkeypatch, ("ignore", {"reason": "x"}), heard=heard)
    seen, planned, asked = _go(monkeypatch, said)
    assert _opens(seen) == [line] and not heard


def test_a_site_named_as_a_website_is_not_looked_up_as_an_app(monkeypatch):
    # Round 35: "open the <name> website" ran open "<name> website" (no such app).
    _decides(monkeypatch, ("open_site", {"site": "bbc.co.uk"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open the BBC website.")
    assert _opens(seen) == ['open "https://bbc.co.uk/"'] and not planned


def test_without_the_decision_step_the_phrase_rule_stands(monkeypatch):
    heard = []
    _decides(monkeypatch, ("ignore", {"reason": "x"}), heard=heard)
    seen, planned, asked = _go(monkeypatch, "Open the calculator website.", on=False)
    assert not heard and _opens(seen)


NO_APP = 'open "El País"'


def _errors(seen):
    return [e["data"]["message"] for e in seen if e["type"] == "error"]


def test_a_spoken_name_that_is_no_program_is_read_again_and_opens_as_a_site(monkeypatch):
    # 18 Dec: a newspaper asked for by its plain name ran as a program of
    # that name and ended with "no app or folder by that name".
    heard = []
    _decides(monkeypatch, ("open_site", {"site": "elpais.com"}), fast=BOTH, heard=heard)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP])
    assert _opens(seen) == [NO_APP, 'open "https://elpais.com/"']
    assert len(heard) == 1 and not planned and not _errors(seen)


def test_a_name_only_the_tool_caller_made_a_site_of_must_exist(monkeypatch, looked_up):
    # Round 39, candidate build: a made-up word opened <word>.com 2 of 3
    # times; the classifier said a program, the yes/no said yes.
    async def missing(host):
        looked_up.append(host)
        return False

    monkeypatch.setattr(session_mod.Session, "_site_exists", staticmethod(missing))
    _decides(monkeypatch, ("open_site", {"site": "blorptastic.com"}), fast="open_app")
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open Blorptastic.", unknown=['open "Blorptastic"'])
    assert _opens(seen) == ['open "Blorptastic"'] and not planned and not asked
    assert len(_errors(seen)) == 1 and looked_up == ["blorptastic.com"]


def test_a_name_the_check_said_no_to_is_never_looked_up(monkeypatch, looked_up):
    # Codex on ab552b24: the resolver saw a model's host before the no.
    _decides(monkeypatch, ("open_site", {"site": "unasked.example"}), fast="open_app")
    _sure(monkeypatch, False)
    seen, planned, asked = _go(monkeypatch, "Open Blorptastic.", unknown=['open "Blorptastic"'])
    assert _opens(seen) == ['open "Blorptastic"'] and not looked_up
    assert len(_errors(seen)) == 1 and "did not run" in _errors(seen)[0]


def test_a_site_both_readers_chose_is_not_looked_up(monkeypatch, looked_up):
    _decides(monkeypatch, ("open_site", {"site": "elpais.com"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, _, _ = _go(monkeypatch, "Open El País.", unknown=[NO_APP])
    assert _opens(seen) == [NO_APP, 'open "https://elpais.com/"'] and not looked_up


def test_a_name_lookup_that_fails_or_is_slow_is_a_no(monkeypatch):
    class Loop:
        def __init__(self, how):
            self.how = how

        async def getaddrinfo(self, host, port):
            if self.how == "slow":
                await asyncio.sleep(5)
            if self.how == "fail":
                raise OSError("no such name")
            return [("x",)]

    async def ask(how):
        monkeypatch.setattr(session_mod.asyncio, "get_running_loop", lambda: Loop(how))
        try:
            return await _REAL_SITE_EXISTS("example.org")
        finally:
            monkeypatch.undo()

    for how, want in (("ok", True), ("fail", False), ("slow", False)):
        monkeypatch.setattr(session_mod.Session, "SITE_EXISTS_S", 0.05)
        assert asyncio.run(ask(how)) is want


def test_the_second_reading_is_told_there_is_no_such_program_and_nothing_of_his_words(monkeypatch):
    notes = []

    async def decide(text, earlier=(), **kw):
        notes.append(kw.get("note"))
        raise deciding.DecideError("x")

    monkeypatch.setattr(deciding, "decide", decide)
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP])
    assert notes == [deciding.NO_APP] and "País" not in deciding.NO_APP
    assert deciding.said("Open it.", ["a"], deciding.NO_APP) == f"Earlier: a\nNow: Open it.\nNote: {deciding.NO_APP}"
    assert deciding.said("Open it.") == "Now: Open it."


@pytest.mark.parametrize(
    "calls, fast, yes",
    [
        ((("open_app", {"name": "El País"}),), None, True),  # the same program again
        ((("ignore", {"reason": "x"}),), None, True),  # he did ask: the old message, not silence
        ((("web_answer", {"question": "El País"}),), None, True),  # a lookup nobody asked for
        ((("open_site", {"site": "elpais.com"}),), "open_app", False),  # the check says no
        ((("open_site", {"site": "elpais.com"}),), BOTH, False),  # the check says no
        # Codex on #723: one reader may not put a listed site in its place.
        ((("open_site", {"site": "youtube"}),), "open_app", False),
        ((("open_site", {"site": "youtube"}),), None, False),
        ((("open_site", {"site": "youtube"}),), BOTH, True),  # the classifier meant another site
        ((("open_site", {"site": "elpais.com"}),), ("open_site", "youtube"), True),
        # Codex on 140076f: the classifier's site answer counts whatever route it chose.
        ((("open_site", {"site": "youtube"}),), ("open_app", "gmail"), True),
        ((("open_site", {"site": "youtube"}),), ("ignore", "gmail"), True),
        ((("open_site", {"site": "elpais.com"}),), ("open_app", "gmail"), True),
        ((("open_site", {"site": "youtube"}),), ("open_site", "youtube"), False),
        # Unsure of open_site, and its own site is not this one: not asked.
        ((("open_site", {"site": "youtube"}),), ("open_site", "other", 0.7), True),
        ((("open_site", {"site": "elpais.com"}),), ("open_site", "other", 0.7), False),
    ],
)
def test_a_second_reading_that_names_no_agreed_site_says_no_such_program(monkeypatch, calls, fast, yes):
    _decides(monkeypatch, *calls, fast=fast)
    _sure(monkeypatch, yes)
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP])
    assert _opens(seen) == [NO_APP] and not planned and not asked
    assert len(_errors(seen)) == 1 and "did not run" in _errors(seen)[0]


def test_a_failed_second_reading_says_no_such_program(monkeypatch):
    _decides(monkeypatch, fail=deciding.DecideError("tool call failed: timeout"))
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP])
    assert _opens(seen) == [NO_APP] and len(_errors(seen)) == 1 and not planned


@pytest.mark.parametrize("kw", [dict(on=False), dict(spoken=False)])
def test_no_second_reading_without_the_step_or_for_typed_text(monkeypatch, kw):
    heard = []
    _decides(monkeypatch, ("open_site", {"site": "elpais.com"}), fast=BOTH, heard=heard)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP], **kw)
    assert not heard and _opens(seen) == [NO_APP] and len(_errors(seen)) == 1


def test_a_program_that_exists_is_never_read_again(monkeypatch):
    heard = []
    _decides(monkeypatch, ("open_site", {"site": "elpais.com"}), fast=BOTH, heard=heard)
    seen, planned, asked = _go(monkeypatch, "Open El País.")
    assert not heard and _opens(seen) == [NO_APP]


def test_a_listed_site_both_readers_name_and_the_check_confirms_opens_after_no_such_program(monkeypatch):
    asked = []
    _decides(monkeypatch, ("open_site", {"site": "youtube"}), fast=("open_site", "youtube"))
    _sure(monkeypatch, True, asked)
    seen, planned, asked_tier = _go(monkeypatch, "Open YouTub.", unknown=['open "YouTub"'])
    assert _opens(seen) == ['open "YouTub"', 'open "https://www.youtube.com/"'] and len(asked) == 1


def test_the_stage_clear_counts_against_the_one_limit_of_an_open_that_may_be_read_again(monkeypatch):
    # Codex on #723: a slow first clear used the whole limit and both lines still went out.
    _decides(monkeypatch, ("open_site", {"site": "elpais.com"}), fast=BOTH, wait=0.05)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP], limit=0.15, slow_clear=0.2)
    assert not _opens(seen) and [e for e in seen if e["type"] == "error" and e["data"]["code"] == "timeout"]


def test_a_second_reading_that_outlasts_the_limit_opens_nothing_more(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "elpais.com"}), fast=BOTH, wait=0.5)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open El País.", unknown=[NO_APP], limit=0.3)
    assert _opens(seen) == [NO_APP]


@pytest.mark.parametrize(
    "site, fast, line",
    [
        # Round 39: the classifier hears "open <name>" as a program, or is
        # under its threshold; the tool caller names the site.
        ("elpais.com", "open_app", 'open "https://elpais.com/"'),
        ("elpais.com", None, 'open "https://elpais.com/"'),
        ("youtube", "open_app", 'open "https://www.youtube.com/"'),
        # Round 39, repeat: it chose open_site for the same site at 0.67 to
        # 0.79; the check was never asked and 6 of 10 runs stayed shut.
        ("elpais.com", ("open_site", "other", 0.7), 'open "https://elpais.com/"'),
    ],
)
def test_the_tool_callers_site_opens_on_a_yes_about_that_host_and_is_not_vouched_for(monkeypatch, site, fast, line):
    asked, lines = [], []
    _decides(monkeypatch, ("open_site", {"site": site}), fast=fast)
    _sure(monkeypatch, True, asked)

    async def go():
        async with _session(monkeypatch) as (ws, s):
            brain = s.brain

            def made(*a, **k):
                b = brain(*a, **k)
                raw = b.raw

                async def seen_raw(ls, **kw):
                    lines.append((list(ls), b.gate.brain_line))
                    return await raw(ls, **kw)

                b.raw = seen_raw
                return b

            s.brain = made
            await s.start("Open El País.", user=True, stt_ms=5)
            return await _events(ws, unknown=[NO_APP])

    seen = asyncio.run(go())
    assert _opens(seen) == [NO_APP, line] and len(asked) == 1
    assert lines[-1] == ([line], None)  # the gate gives its own opinion on this one


RAMBLE = "Um, I meant, you know, that thing and the other thing."
WEATHER_HEARD = ("weather", "none", 0.9, 0.9)
UNMUTE = ("volume", {"action": "unmute", "amount": None})
NEXT = ("music_control", {"action": "next"})
PAUSE = ("music_control", {"action": "pause"})
DOWN = ("volume", {"action": "down", "amount": None})


def test_several_direct_commands_run_in_spoken_order(monkeypatch):
    # Round 37: "unmute and next" ran the first half only.
    _decides(monkeypatch, UNMUTE, NEXT)
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert _lines(seen) == ["volume unmute", "media next"] and not planned and not asked


def test_direct_commands_run_and_then_the_one_lookup_is_answered(monkeypatch):
    # "Turn it down a bit, and who is singing this?"
    _decides(monkeypatch, DOWN, ("web_answer", {"question": "who sings this song"}))
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert _lines(seen) == ["volume -10"] and asked == ["who sings this song"] and not planned


@pytest.mark.parametrize(
    "first, asked_for",
    [
        (("shop", {"query": "white sneakers"}), "shop for white sneakers"),
        (("weather", {"place": "Lisbon"}), "what's the weather in Lisbon"),
    ],
)
def test_a_shop_search_or_the_weather_said_first_still_runs_the_commands(monkeypatch, first, asked_for):
    # 19 Dec: "Show me white sneakers and then put on some lo-fi."
    _decides(monkeypatch, first, NEXT, DOWN)
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert _lines(seen) == ["media next", "volume -10"] and asked == [asked_for] and not planned


def test_two_lookups_beside_a_command_run_the_first_call_only(monkeypatch):
    _decides(monkeypatch, ("shop", {"query": "white sneakers"}), NEXT, ("weather", {"place": "Lisbon"}))
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert asked == ["shop for white sneakers"] and not _lines(seen)


@pytest.mark.parametrize(
    "calls, lines",
    [
        ((DOWN, ("volume", {"action": "up", "amount": None})), ["volume -10"]),  # they undo each other
        ((PAUSE, ("play_music", {"query": None})), ["media pause"]),  # a pause beside a play
        ((NEXT, CLOSE_BRAVE), ["media next"]),  # a close keeps its own checks, alone
        ((NEXT, ("take_photo", {})), ["media next"]),
        ((NEXT, ("open_site", {"site": "example.org"})), ["media next"]),
        ((NEXT, ("volume", {"action": "set", "amount": 900})), ["media next"]),  # one of them is no command
        ((NEXT, ("open_app", {"name": "Calculator"})), ["media next"]),  # an app opens alone
        # Codex on #726: next then previous undo each other.
        ((NEXT, ("music_control", {"action": "previous"})), ["media next"]),
    ],
)
def test_calls_that_are_not_safely_run_together_run_the_first_only_as_before(monkeypatch, calls, lines):
    _decides(monkeypatch, *calls, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert _lines(seen) == lines and not asked


def test_two_lookups_answer_the_first_only_as_before(monkeypatch):
    _decides(monkeypatch, ("weather", {"place": "Lisbon"}), ("weather", {"place": "Madrid"}))
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert asked == ["what's the weather in Lisbon"] and not _lines(seen)


def test_a_question_asked_sideways_runs_none_of_several_commands(monkeypatch):
    _decides(monkeypatch, UNMUTE, NEXT)
    seen, planned, asked = _go(monkeypatch, "I was wondering whether to unmute and skip this song.")
    assert not _lines(seen)


def test_several_commands_stop_at_the_task_limit(monkeypatch):
    _decides(monkeypatch, UNMUTE, NEXT, wait=0.3)
    seen, planned, asked = _go(monkeypatch, RAMBLE, limit=0.2)
    assert not _lines(seen)


def test_a_command_said_after_a_question_does_not_run_ahead_of_it(monkeypatch):
    # Codex on #726: it would change what the question is about.
    _decides(monkeypatch, ("web_answer", {"question": "who sings this song"}), NEXT)
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert asked == ["who sings this song"] and not _lines(seen)


def test_commands_then_a_lookup_end_the_task_once_after_the_answer(monkeypatch):
    # Codex on #726: the task was finished after the commands, so a client
    # could leave before the answer.
    order = []

    async def slow(request, provider, key, **k):
        order.append("asked")
        await asyncio.sleep(0.2)
        order.append("answered")
        return answers.Outcome("answer", "Done.", ms={"route": 1.0})

    _decides(monkeypatch, UNMUTE, ("web_answer", {"question": "who sings this song"}))

    async def go():
        async with _session(monkeypatch) as (ws, s):
            monkeypatch.setattr(answers, "answer", slow)
            await s.start(RAMBLE, user=True, stt_ms=5)
            seen = await _events(ws)
            return seen, list(order)

    seen, at_end = asyncio.run(go())
    ends = [e for e in seen if e["type"] == "task.updated" and e["data"]["state"] in ("done", "stopped")]
    assert _lines(seen) == ["volume unmute"] and len(ends) == 1 and at_end == ["asked", "answered"]


@pytest.mark.parametrize("query", [None, "null"])
def test_a_play_with_nothing_named_beside_other_calls_does_not_start_music(monkeypatch, query):
    # Round 45: two weather questions, and the tool caller added a play.
    _decides(monkeypatch, ("play_music", {"query": query}), ("weather", {"place": "Lisbon"}), fast=WEATHER_HEARD)
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert not _lines(seen) and asked == ["what's the weather in Lisbon"] and not planned


def test_a_play_with_nothing_named_runs_beside_other_calls_when_both_heard_music(monkeypatch):
    _decides(monkeypatch, ("play_music", {"query": None}), DOWN, fast=("play_music", "none", 0.9, 0.9))
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert _lines(seen) == ["media play", "volume -10"]


@pytest.mark.parametrize(
    "calls, fast, lines",
    [
        # Codex on #748: a pause is not a request to play, in either order.
        ((("play_music", {"query": "null"}), PAUSE), ("music_control", "none", 0.93, 0.95), ["media pause"]),
        ((PAUSE, ("play_music", {"query": None})), ("music_control", "none", 0.93, 0.95), ["media pause"]),
        # A weak or unsure classifier is no evidence.
        ((("play_music", {"query": None}), DOWN), ("play_music", "none", 0.49, 0.9), ["volume -10"]),
        ((("play_music", {"query": None}), DOWN), ("play_music", "none", 0.9, 0.2), ["volume -10"]),
        ((("play_music", {"query": None}), DOWN), None, ["volume -10"]),
        # Beside "ignore" alone, nothing is left to run.
        ((("play_music", {"query": None}), ("ignore", {"reason": "rambling"})), ("ignore", "none", 0.9, 0.1), []),
    ],
)
def test_a_play_with_nothing_named_needs_the_classifier_to_have_heard_one(monkeypatch, calls, fast, lines):
    _decides(monkeypatch, *calls, fast=fast)
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert _lines(seen) == lines and not planned and not asked


@pytest.mark.parametrize(
    "words", ["next song", "skip this song", "Skip  this song", "skip current song", "skip the current song"]
)
def test_a_play_whose_music_is_a_playback_command_runs_that_command(monkeypatch, words):
    # Round 46: "skip this song" came back as music to play.
    _decides(monkeypatch, ("play_music", {"query": words}))
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert _lines(seen) == ["media next"] and not planned and not asked


@pytest.mark.parametrize("words", ["skip this song", "skip current song", "skip the current song"])
def test_a_skip_named_as_music_still_runs_beside_a_shop_search(monkeypatch, words):
    _decides(monkeypatch, ("play_music", {"query": words}), ("shop", {"query": "black jacket"}))
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert _lines(seen) == ["media next"] and asked == ["shop for black jacket"] and not planned


def test_a_play_with_no_line_is_left_out_and_the_other_call_runs(monkeypatch):
    # Round 46: the search was dropped with it and the planner opened a browser.
    _decides(monkeypatch, ("play_music", {"query": "next"}), ("shop", {"query": "black jacket"}))
    out = answers.Outcome("answer", "Done.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=out)
    assert not _lines(seen) and asked == ["shop for black jacket"] and not planned


@pytest.mark.parametrize(
    "other",
    [("open_app", {"name": "Calculator"}), ("open_site", {"site": "youtube"}), ("take_photo", {})],
)
def test_leaving_out_a_play_never_promotes_an_open_or_the_camera(monkeypatch, other):
    # Codex on #756: the call behind the unusable play ran as if said alone.
    _decides(monkeypatch, ("play_music", {"query": "next"}), other)
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert not _lines(seen)


QUEUE = (*CAPS, "requests.queue")
FRANCE = ("web_answer", {"question": "What is the capital of France?"})
PERU = ("web_answer", {"question": "What is the capital of Peru?"})


def _all(monkeypatch, said, *, capabilities=QUEUE, fail_on=None, stop_after=None, fail_line=None):
    """Say `said` and wait for every task of the turn; returns (events,
    planned, requests the answer tier got, task titles in order, times the
    decision step was asked). Command lines succeed, except `fail_line`,
    which the client answers with "no such program"."""
    planned, asked = [], []

    async def answer(request, provider, key, **k):
        asked.append(request)
        if request == fail_on:
            return None
        return answers.Outcome("answer", f"About: {request}", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        async with _session(monkeypatch, capabilities=capabilities) as (ws, s):
            original = s.plan

            async def plan(*a, **k):
                planned.append(k.get("request"))
                return await original(*a, **k)

            s.plan = plan
            await s.start(said, user=True, stt_ms=5)
            seen = []
            async with asyncio.timeout(5):
                while s.turn_busy() or (s.chain is not None and not s.chain.done()):
                    try:
                        async with asyncio.timeout(0.1):
                            seen.append(json.loads(await ws.recv()))
                    except TimeoutError:
                        continue
                    if seen[-1]["type"] == "computer.commands":
                        results = []
                        for c in seen[-1]["data"]["cmds"]:
                            result = dict(cmd_id=c["cmd_id"], at=1, ok=True)
                            if c["line"] == fail_line:
                                result.update(ok=False, error="unknown_app: no app or folder called that")
                            results.append(result)
                        await _send(ws, "computer.command.results", results=results)
                    if stop_after and len(asked) >= stop_after and not s.stopping:
                        await s.stop()
            return seen, [t.title for t in s.tasks.list()], [t.status for t in s.tasks.list()]

    seen, titles, states = asyncio.run(go())
    return seen, planned, asked, titles, states


def test_two_questions_in_one_sentence_are_each_looked_up_in_order(monkeypatch):
    # Round 37 and both replay gates: only the first was answered.
    heard = []
    _decides(monkeypatch, FRANCE, PERU, heard=heard)
    said = "What's the capital of France and what's the capital of Peru?"
    seen, planned, asked, titles, states = _all(monkeypatch, said)
    assert asked == ["What is the capital of France?", "What is the capital of Peru?"]
    assert titles == asked and states == ["done", "done"]
    # The second is the step's own wording: not decided again, not planned.
    assert len(heard) == 1 and not planned and not _lines(seen)


def test_three_lookups_of_different_kinds_all_run(monkeypatch):
    _decides(monkeypatch, FRANCE, ("shop", {"query": "white sneakers"}), PERU)
    seen, planned, asked, titles, states = _all(monkeypatch, "Capital of France, white sneakers, capital of Peru.")
    assert asked == ["What is the capital of France?", "shop for white sneakers", "What is the capital of Peru?"]
    assert states == ["done"] * 3 and not planned


@pytest.mark.parametrize(
    "calls, kw",
    [
        ((FRANCE, PERU), {"capabilities": CAPS}),  # a client that would not wait for the second
        ((FRANCE, FRANCE), {}),  # the same thing twice
        ((FRANCE, PERU, FRANCE, PERU), {}),  # more than three
        ((FRANCE, ("open_app", {"name": "Calculator"})), {}),  # not only lookups
        ((FRANCE, ("close", {"what": "brave", "scope": "all_windows"})), {}),
    ],
)
def test_anything_else_keeps_the_first_call_only(monkeypatch, calls, kw):
    _decides(monkeypatch, *calls)
    seen, planned, asked, titles, states = _all(monkeypatch, "Capital of France and the other thing.", **kw)
    assert asked == ["What is the capital of France?"] and len(titles) == 1 and not _lines(seen)


def test_a_question_asked_sideways_is_not_split_into_lookups(monkeypatch):
    _decides(monkeypatch, FRANCE, PERU)
    said = "I wonder what the capital of France is and what the capital of Peru is."
    seen, planned, asked, titles, states = _all(monkeypatch, said)
    assert len(titles) == 1 and len(asked) <= 1


def test_a_lookup_that_fails_ends_the_ones_after_it(monkeypatch):
    _decides(monkeypatch, FRANCE, PERU)
    seen, planned, asked, titles, states = _all(
        monkeypatch, "Capital of France and capital of Peru?", fail_on="What is the capital of France?"
    )
    assert asked == ["What is the capital of France?"] and not planned and states == ["done", "done"]


def test_a_stop_ends_the_lookups_still_waiting(monkeypatch):
    _decides(monkeypatch, FRANCE, PERU, ("shop", {"query": "white sneakers"}))
    seen, planned, asked, titles, states = _all(monkeypatch, "Capital of France, of Peru, and sneakers.", stop_after=1)
    assert "shop for white sneakers" not in asked and not planned


@pytest.mark.parametrize(
    "said, routed",
    [
        # Round 50: the router called it a command, nothing direct ran it,
        # and the planner opened a browser and typed the address.
        ("How do I get to example.org?", answers.Outcome("do", "go to example.org", ms={"route": 1.0})),
        ("How do I get to example.org?", None),  # the router failed or timed out
        ("Please don't take me to example.org.", answers.Outcome("do", "go to example.org", ms={"route": 1.0})),
    ],
)
def test_a_decided_open_his_words_ask_or_refuse_is_never_planned(monkeypatch, said, routed):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, said, answered=routed)
    assert not _opens(seen) and not planned


def test_a_question_about_opening_may_still_be_answered(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    out = answers.Outcome("answer", "Type the address in your browser.", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, "How do I get to example.org?", answered=out)
    assert asked == ["How do I get to example.org?"] and not planned and not _opens(seen)


def test_a_close_of_every_window_says_why_it_was_left(monkeypatch):
    # Round 52: both readers agreed, and the log said they had not.
    _decides(monkeypatch, ("close", {"what": "current", "scope": "all_windows"}), fast="close")
    _sure(monkeypatch, True)
    logged = []
    monkeypatch.setattr(session_mod, "log", logged.append)
    seen, planned, asked = _go(monkeypatch, "Close all windows.")
    assert not planned and not any("did not agree" in line for line in logged)
    assert any("close not planned: no direct tool" in line for line in logged)


def test_an_asked_about_open_is_not_planned_when_the_answer_model_cannot_start(monkeypatch):
    # Codex on #764: each exit to the planner, not only the last one.
    real = session_mod.get_provider

    def get_provider(name, cfg):
        if name == "fake:router":
            raise RuntimeError("no such model")
        return real(name, cfg)

    monkeypatch.setattr(session_mod, "get_provider", get_provider)
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "How do I get to example.org?")
    assert not planned and not _lines(seen)


def test_an_asked_about_open_runs_no_command_the_router_names(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)
    out = answers.Outcome("do", "pause the music", ms={"route": 1.0})
    seen, planned, asked = _go(monkeypatch, "How do I get to example.org to pause the music?", answered=out)
    assert not planned and not _lines(seen)


def test_an_asked_about_open_stays_unplanned_when_its_task_is_activated_again(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "example.org"}), fast=BOTH)
    _sure(monkeypatch, True)

    async def no_answer(request, provider, key, **k):
        return None

    monkeypatch.setattr(answers, "answer", no_answer)

    async def go():
        async with _session(monkeypatch) as (ws, s):
            planned = []
            original = s.plan

            async def plan(*a, **k):
                planned.append(1)
                return await original(*a, **k)

            s.plan = plan
            await s.start("How do I get to example.org?", user=True, stt_ms=5)
            first = await _events(ws)
            key = next(iter(s._asked_about_opening))
            await _send(ws, "task.activate", task_id=key)
            return first + await _events(ws), planned

    seen, planned = asyncio.run(go())
    assert not planned and not _lines(seen)


@pytest.mark.parametrize("when", ["waiting", "completed", "failed", "stopped"])
def test_a_lookup_task_is_never_activated_into_the_planner(monkeypatch, when):
    # Codex on #772: the title is the step's wording, not his instruction.
    _decides(monkeypatch, FRANCE, ("web_answer", {"question": "type hello"}))
    planned, asked = [], []
    gate = asyncio.Event()

    async def answer(request, provider, key, **k):
        asked.append(request)
        if when == "waiting":
            await gate.wait()
        if when == "failed":
            return None
        return answers.Outcome("answer", "Done.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        async with _session(monkeypatch, capabilities=QUEUE) as (ws, s):
            original = s.plan

            async def plan(*a, **k):
                planned.append(1)
                return await original(*a, **k)

            s.plan = plan
            await s.start("Capital of France and the other thing?", user=True, stt_ms=5)
            async with asyncio.timeout(5):
                while len(s.tasks.list()) < 2:
                    await asyncio.sleep(0.01)
                if when == "stopped":
                    await s.stop()
                elif when != "waiting":
                    while s.turn_busy() or s.chain is None or not s.chain.done():
                        await asyncio.sleep(0.01)
            refused = 0
            for task in s.tasks.list():
                try:
                    await s.receive(json.dumps({"type": "task.activate", "data": {"task_id": task.id}}))
                except Exception:
                    refused += 1
                await asyncio.sleep(0.05)
            gate.set()
            await s.stop()
            return refused, len(s.tasks.list())

    refused, listed = asyncio.run(go())
    assert not planned and refused == listed == 2


def test_a_lookup_that_ends_on_an_exception_ends_the_ones_after_it(monkeypatch):
    _decides(monkeypatch, FRANCE, PERU)
    asked = []

    async def answer(request, provider, key, **k):
        asked.append(request)
        if len(asked) == 1:
            raise asyncio.CancelledError()
        return answers.Outcome("answer", "Done.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        async with _session(monkeypatch, capabilities=QUEUE) as (ws, s):
            await s.start("Capital of France and capital of Peru?", user=True, stt_ms=5)
            async with asyncio.timeout(5):
                while s.chain is None or not s.chain.done():
                    await asyncio.sleep(0.01)
            labels = []
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(0.3):
                    while True:
                        ev = json.loads(await ws.recv())
                        if ev["type"] == "computer.label.updated":
                            labels.append(ev["data"])
            return [t.status for t in s.tasks.list()], s.turn_busy(), s.current, labels

    states, busy, current, labels = asyncio.run(go())
    assert asked == ["What is the capital of France?"] and states == ["done", "done"] and not busy
    # The turn is given back: nothing is current and the label is not left on Thinking.
    assert current is None and "Listening" in json.dumps(labels[-1])


def test_several_lookups_the_classifier_heard_no_request_for_are_dropped(monkeypatch):
    # Bot review on #772: the veto for one made-up lookup holds for several.
    _decides(monkeypatch, FRANCE, PERU, fast=("ignore", "none", 1.0, 0.07))
    seen, planned, asked, titles, states = _all(monkeypatch, "So yeah, anyway, never mind all that.")
    assert not asked and not planned and len(titles) == 1 and not _lines(seen)
    # Only when it is sure: a weak "ignore" still lets them run.
    _decides(monkeypatch, FRANCE, PERU, fast=("ignore", "none", 0.43, 0.08))
    seen, planned, asked, titles, states = _all(monkeypatch, "Capital of France and capital of Peru?")
    assert len(asked) == 2


SHOP_HEARD = ("shop", "none", 0.93, 0.97)
SNEAKERS = ("play_music", {"query": "white sneakers"})
JEANS = ("shop", {"query": "black jeans"})
LOFI = ("play_music", {"query": "lo-fi"})
DONE = answers.Outcome("answer", "Done.", ms={"route": 1.0})


@pytest.mark.parametrize("play", [0.0, 0.04, None])
def test_music_named_beside_a_shop_search_does_not_play_when_the_classifier_heard_none(monkeypatch, play):
    # Round 56: "Show me white sneakers and black jeans." played an artist
    # found for "white sneakers" in 10 of 20 runs.
    _decides(monkeypatch, SNEAKERS, JEANS, fast=SHOP_HEARD, play=play)
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE)
    assert not _lines(seen) and asked == ["shop for black jeans"] and not planned


def test_music_named_beside_a_shop_search_does_not_play_with_no_classifier_answer(monkeypatch):
    _decides(monkeypatch, SNEAKERS, JEANS)
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE)
    assert not _lines(seen) and asked == ["shop for black jeans"] and not planned


def _chained(monkeypatch):
    """The tool names of every set of calls the session tried to run as a
    chain (this harness has no music search, so a named play sends no line)."""
    tried = []
    original = session_mod.Session._decided_chain

    def chain(self, calls, said):
        tried.append([c.name for c in calls])
        return original(self, calls, said)

    monkeypatch.setattr(session_mod.Session, "_decided_chain", chain)
    return tried


@pytest.mark.parametrize("fast, play", [(("open_site", "none", 0.5, 0.95), 0.11), (("shop", "none", 0.6, 0.95), 0.23)])
def test_music_he_asked_for_beside_a_shop_search_is_kept(monkeypatch, fast, play):
    # Round 56: "…and then play some lo-fi" scored 0.11 to 0.23 every time.
    tried = _chained(monkeypatch)
    _decides(monkeypatch, ("shop", {"query": "white sneakers"}), LOFI, fast=fast, play=play)
    _go(monkeypatch, RAMBLE, answered=DONE)
    assert tried[0] == ["shop", "play_music"]


def test_the_classifier_naming_music_on_top_keeps_the_play(monkeypatch):
    tried = _chained(monkeypatch)
    _decides(monkeypatch, LOFI, DOWN, fast=("play_music", "none", 0.9, 0.9), backend="decisions", play=0.3)
    _go(monkeypatch, RAMBLE)
    assert tried[0] == ["play_music", "volume"]


def test_unasked_music_is_gone_before_any_chain_is_tried(monkeypatch):
    tried = _chained(monkeypatch)
    _decides(monkeypatch, SNEAKERS, JEANS, DOWN, fast=SHOP_HEARD, play=0.0)
    _go(monkeypatch, RAMBLE, answered=DONE)
    assert tried and all("play_music" not in names for names in tried)


def test_the_second_reader_s_share_alone_does_not_keep_a_play(monkeypatch):
    # It spreads its shares: 0.04 for music on a plain shopping line.
    _decides(monkeypatch, SNEAKERS, JEANS, fast=SHOP_HEARD, play=0.3, backend="decisions")
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE)
    assert not _lines(seen) and asked == ["shop for black jeans"]


@pytest.mark.parametrize(
    "other",
    [("open_app", {"name": "Calculator"}), ("open_site", {"site": "youtube"}), ("take_photo", {})],
)
def test_leaving_out_unasked_music_never_promotes_an_open_or_the_camera(monkeypatch, other):
    _decides(monkeypatch, SNEAKERS, other, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert not _lines(seen)


def test_unasked_music_between_two_lookups_leaves_both_lookups(monkeypatch):
    _decides(monkeypatch, FRANCE, SNEAKERS, PERU, fast=("web_answer", "none", 0.9, 0.9), play=0.0)
    seen, planned, asked, titles, states = _all(monkeypatch, "Capital of France and capital of Peru?")
    assert asked == ["What is the capital of France?", "What is the capital of Peru?"] and not _lines(seen)


def test_a_skip_written_as_music_is_not_held_to_the_music_share(monkeypatch):
    _decides(monkeypatch, ("play_music", {"query": "skip this song"}), JEANS, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE)
    assert _lines(seen) == ["media next"] and asked == ["shop for black jeans"]


NO_REQUEST = ("ignore", "none", 0.90, 0.07)


@pytest.mark.parametrize(
    "calls, play",
    [((SNEAKERS, JEANS), 0.08), ((SNEAKERS, DOWN), 0.0), ((SNEAKERS, DOWN, JEANS), 0.0), ((SNEAKERS, DOWN), 0.08)],
)
def test_music_beside_other_calls_runs_nothing_when_the_classifier_heard_no_request(monkeypatch, calls, play):
    # Codex on #782: the share kept the play, or leaving it out promoted
    # the command beside it, past the "no request" veto.
    monkeypatch.setattr(session_mod.Session, "music_search_ok", lambda self: True)
    ran = []
    _decides(monkeypatch, *calls, fast=NO_REQUEST, play=play)
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE, ran=ran)
    assert not ran and not _lines(seen) and not asked and not planned


def test_a_weak_ignore_does_not_stop_what_stood_beside_unasked_music(monkeypatch):
    # "ignore" as the largest of several small scores is no veto (round 44).
    _decides(monkeypatch, SNEAKERS, DOWN, fast=("ignore", "none", 0.43, 0.07), play=0.0)
    seen, planned, asked = _go(monkeypatch, RAMBLE)
    assert _lines(seen) == ["volume -10"] and not planned


def test_what_was_named_as_music_is_shopped_for_when_the_classifier_heard_shopping(monkeypatch):
    # Round 57: the item read as music got no card in 13 of 20 runs.
    _decides(monkeypatch, SNEAKERS, JEANS, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked, titles, states = _all(monkeypatch, "Show me white sneakers and black jeans.")
    assert asked == ["shop for white sneakers", "shop for black jeans"] and not _lines(seen) and not planned


def test_two_things_both_named_as_music_are_both_shopped_for(monkeypatch):
    # Round 57: nothing was left to run and the not-a-request notice showed.
    trousers = ("play_music", {"query": "blue trousers"})
    _decides(monkeypatch, ("play_music", {"query": "black jacket"}), trousers, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked, titles, states = _all(monkeypatch, "Find me a black jacket and blue trousers.")
    assert asked == ["shop for black jacket", "shop for blue trousers"] and not _lines(seen)


def test_music_naming_what_is_already_shopped_for_adds_no_second_search(monkeypatch):
    _decides(monkeypatch, ("play_music", {"query": "Black  Jeans"}), JEANS, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE)
    assert asked == ["shop for black jeans"] and not _lines(seen)


@pytest.mark.parametrize(
    "fast", [("shop", "none", 0.6, 0.97), ("weather", "none", 0.95, 0.97), ("shop", "none", 0.95, 0.3)]
)
def test_unasked_music_is_only_left_out_when_the_classifier_is_not_sure_of_shopping(monkeypatch, fast):
    _decides(monkeypatch, SNEAKERS, JEANS, fast=fast, play=0.0)
    seen, planned, asked = _go(monkeypatch, RAMBLE, answered=DONE)
    assert asked == ["shop for black jeans"] and not _lines(seen)


@pytest.mark.parametrize("spaced", ["Black  Jeans", " black jeans ", "black jeans"])
def test_music_repeating_a_shop_search_never_costs_another_item(monkeypatch, spaced):
    # Codex on #782: the repeat differed in its spaces, the lookups' own
    # check refused the set and the sneakers were lost with it.
    calls = (("shop", {"query": spaced}), ("play_music", {"query": "black jeans"}), SNEAKERS)
    _decides(monkeypatch, *calls, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked, titles, states = _all(monkeypatch, "Show me black jeans and white sneakers.")
    assert [a.casefold() for a in asked] == ["shop for black jeans", "shop for white sneakers"]
    assert not _lines(seen) and not planned


@pytest.mark.parametrize("words", ["now", "white trainers", "sneakers now"])
def test_music_in_words_he_did_not_say_is_never_shopped_for(monkeypatch, words):
    # Round 57: a play of "now" became a search, it failed, and the two
    # real searches behind it never ran.
    calls = (("play_music", {"query": words}), ("shop", {"query": "running shoes"}), ("shop", {"query": "rain coat"}))
    _decides(monkeypatch, *calls, fast=SHOP_HEARD, play=0.0)
    seen, planned, asked, titles, states = _all(monkeypatch, "Show me running shoes and a rain coat.")
    assert asked == ["shop for running shoes", "shop for rain coat"] and not _lines(seen) and not planned


def test_a_jacket_named_as_music_beside_a_skip_is_shopped_for(monkeypatch):
    # Round 57: play{black jacket} + next; shopping on top at about 0.6.
    calls = (("play_music", {"query": "black jacket"}), NEXT)
    _decides(monkeypatch, *calls, fast=("shop", "none", 0.6, 0.95), play=0.0)
    seen, planned, asked = _go(monkeypatch, "Find me a black jacket and skip this song.", answered=DONE)
    assert asked == ["shop for black jacket"] and _lines(seen) == ["media next"] and not planned


@pytest.mark.parametrize("words", ["white jacket", "jacket black", "black black jacket"])
def test_words_recombined_from_what_he_said_are_never_shopped_for(monkeypatch, words):
    # Codex on #782: the invented item went first, failed, and neither
    # real search ran.
    calls = (
        ("play_music", {"query": words}),
        ("shop", {"query": "black jacket"}),
        ("shop", {"query": "white sneakers"}),
    )
    _decides(monkeypatch, *calls, fast=("shop", "none", 0.60, 0.95), play=0.0)
    seen, planned, asked, titles, states = _all(
        monkeypatch, "Show me a black jacket and white sneakers.", fail_on=f"shop for {words}"
    )
    assert asked == ["shop for black jacket", "shop for white sneakers"] and not _lines(seen) and not planned


IN_APP = (*CAPS, "open.url_in_app")
GITHUB = "https://github.com/"


def _sent(seen):
    """(line, address) of every command sent."""
    return [(c["line"], c.get("address")) for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]


@pytest.mark.parametrize(
    "calls",
    [
        (("open_site", {"site": "github.com", "browser": "Firefox"}),),
        # Round 58: the browser came as a second call.
        (("open_site", {"site": "github.com"}), ("open_app", {"name": "Firefox"})),
        (("open_app", {"name": "firefox"}), ("open_site", {"site": "github.com", "browser": None})),
    ],
)
def test_a_site_in_a_browser_he_named_opens_there_directly(monkeypatch, calls):
    # Round 58: the planner opened Firefox and typed the address.
    _decides(monkeypatch, *calls, fast=BOTH)
    questions = []
    _sure(monkeypatch, True, questions)
    seen, planned, asked = _go(monkeypatch, "Open GitHub in Firefox.", capabilities=IN_APP)
    assert [(line.lower(), address) for line, address in _sent(seen)] == [('open "firefox"', GITHUB)]
    assert not planned and not asked
    # One yes-or-no question, about exactly this site in exactly this browser.
    assert len(questions) == 1 and '"github.com"' in questions[0] and "firefox" in questions[0].lower()


def _no_address(seen):
    return not [address for line, address in _sent(seen) if address]


def test_a_no_about_the_site_in_that_browser_opens_nothing_there(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "github.com", "browser": "Firefox"}), fast=BOTH)
    _sure(monkeypatch, False)
    seen, planned, asked = _go(monkeypatch, "Open GitHub in Firefox.", capabilities=IN_APP)
    assert _no_address(seen)


@pytest.mark.parametrize(
    "said",
    [
        # Codex on #792: a browser he ruled out, or only spoke of.
        "Open GitHub in Chrome, not Firefox.",
        "Firefox is slow. Open GitHub in Chrome.",
        "Open GitHub in Chrome or in Firefox.",
        "Open GitHub, I was in Firefox yesterday.",
        "I am in Firefox. Open GitHub.",
        "Open GitHub and open Firefox separately.",
        "Open GitHub but not in Firefox.",
    ],
)
@pytest.mark.parametrize(
    "calls",
    [
        (("open_site", {"site": "github.com", "browser": "Firefox"}),),
        (("open_site", {"site": "github.com"}), ("open_app", {"name": "Firefox"})),
        (("open_app", {"name": "Firefox"}), ("open_site", {"site": "github.com"})),
    ],
)
def test_a_browser_his_words_do_not_ask_for_is_never_given_the_site(monkeypatch, said, calls):
    _decides(monkeypatch, *calls, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, said, capabilities=IN_APP)
    assert _no_address(seen)


@pytest.mark.parametrize(
    "site, fast",
    [
        # Codex on #792: the tool caller named another site than he did; the
        # gate would only have seen the browser line.
        ("youtube", BOTH),
        ("youtube", ("open_site", "youtube")),
        ("gitlab.com", BOTH),
        # The classifier did not choose this open, or chose another site.
        ("github.com", ("open_app", "none")),
        ("github.com", ("open_site", "youtube")),
        ("github.com", None),
    ],
)
def test_a_site_without_evidence_never_rides_on_a_browser_line(monkeypatch, site, fast):
    _decides(monkeypatch, ("open_site", {"site": site, "browser": "Firefox"}), fast=fast)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open GitHub in Firefox.", capabilities=IN_APP)
    assert _no_address(seen)


@pytest.mark.parametrize(
    "said, site, address",
    [
        # Codex on #792: "Google Maps" also matched "Google", and the
        # question named the host only, the same for both pages.
        ("Open Google Maps in Firefox.", "google", None),
        ("Open Google Drive in Firefox.", "google", None),
        ("Open Google Calendar in Firefox.", "google.com", None),
        ("Open Google Maps in Firefox.", "google maps", "https://www.google.com/maps"),
        ("Open Google in Firefox.", "google", "https://www.google.com/"),
        ("Open Google in Firefox.", "google maps", None),
        ("Open YouTube from GitHub in Firefox.", "github", None),  # two named: a conflict
    ],
)
def test_the_listed_site_he_named_is_the_only_one_that_opens_there(monkeypatch, said, site, address):
    _decides(monkeypatch, ("open_site", {"site": site, "browser": "Firefox"}), fast=BOTH)
    questions = []
    _sure(monkeypatch, True, questions)
    seen, planned, asked = _go(monkeypatch, said, capabilities=IN_APP)
    assert [a for line, a in _sent(seen) if a] == ([address] if address else [])
    if address:
        assert address.split("//")[1].rstrip("/") in questions[0]


YOUTUBE = "https://www.youtube.com/"
SAME = ("open_site", "youtube")  # the classifier chose the open and named the same listed site


@pytest.mark.parametrize(
    "said, browser",
    [
        ("Open YouTube in Firefox.", "firefox"),
        ("Open YouTube in Firefox please.", "firefox"),
        ("Abre YouTube en Chromium.", "chromium"),
        ("Can you put YouTube on in Chrome for me?", "chrome"),
        ("Open the YouTube website in Firefox.", "firefox"),
        ("I want to open YouTube in Firefox.", "firefox"),
    ],
)
@pytest.mark.parametrize("given", [None, "", "null"])
def test_a_listed_site_goes_to_the_one_browser_his_words_ask_for(monkeypatch, said, browser, given):
    # Round 60: the tool caller named the site and left the browser out.
    _decides(monkeypatch, ("open_site", {"site": "youtube", "browser": given}), fast=SAME)
    questions = []
    _sure(monkeypatch, True, questions)
    seen, planned, asked = _go(monkeypatch, said, capabilities=IN_APP)
    assert [(line.lower(), address) for line, address in _sent(seen)] == [(f'open "{browser}"', YOUTUBE)]
    assert not planned and len(questions) == 1 and "www.youtube.com" in questions[0]


@pytest.mark.parametrize(
    "said, fast, yes, caps",
    [
        ("Open YouTube in Firefox.", SAME, False, IN_APP),  # the question came back no
        ("Open YouTube in Firefox.", ("open_site", "x"), True, IN_APP),  # the classifier named another site
        ("Open YouTube in Firefox.", ("open_app", "none"), True, IN_APP),  # it did not choose the open
        ("Open YouTube in Firefox.", SAME, True, CAPS),  # a client that cannot
        ("Open YouTube in Chrome, not Firefox.", SAME, True, IN_APP),  # two browsers named
        ("Open YouTube and Firefox.", SAME, True, IN_APP),  # not asked for in it
        # Codex on #810: a browser named as context, or beside the default one.
        ("Open YouTube in Brave, I'm already in Firefox.", SAME, True, (*IN_APP, "open.url_brave")),
        ("Open YouTube, I'm already in Firefox.", SAME, True, IN_APP),
        ("Open YouTube I'm already in Firefox.", SAME, True, IN_APP),
        ("Open YouTube in Brave and in Firefox.", SAME, True, (*IN_APP, "open.url_brave")),
        ("Open YouTube - I was in Firefox", SAME, True, IN_APP),
        # Codex on #810, second round: the browser belongs to another clause.
        ("Open YouTube and keep this tab in Firefox.", SAME, True, IN_APP),
        ("Abre YouTube que tengo una reunión en Firefox.", SAME, True, IN_APP),
        (
            "Open YouTube because the thing my brother sent me yesterday about the match only plays in Firefox.",
            SAME,
            True,
            IN_APP,
        ),
        ("Open YouTube for the video I started in Firefox.", SAME, True, IN_APP),
        ("Is YouTube open in Firefox?", SAME, True, IN_APP),
        ("Open GitHub in Firefox.", SAME, True, IN_APP),  # he named another listed site
    ],
)
def test_a_listed_site_stays_out_of_a_browser_without_every_check(monkeypatch, said, fast, yes, caps):
    _decides(monkeypatch, ("open_site", {"site": "youtube"}), fast=fast)
    _sure(monkeypatch, yes)
    seen, planned, asked = _go(monkeypatch, said, capabilities=caps)
    # No address in a browser, and no plain open in the default one either.
    assert _no_address(seen) and not [line for line, _ in _sent(seen) if "youtube" in line]


def test_ends_with_site():
    ends = session_mod.instant.ends_with_site
    x, maps, google = "https://x.com/home", "https://www.google.com/maps", "https://www.google.com/"
    assert ends("Open my X feed", x) and ends("put YouTube on", YOUTUBE) and ends("Abre YouTube", YOUTUBE)
    assert ends("open Google Maps", maps) and not ends("open Google Maps", google)
    assert not ends("Open YouTube and keep this tab", YOUTUBE) and not ends("Open GitHub", YOUTUBE)
    assert not ends("", YOUTUBE) and not ends("on on on", YOUTUBE)


def test_sites_said_keeps_the_longest_name():
    assert session_mod.instant.sites_said("Open Google Maps") == {"https://www.google.com/maps"}
    assert session_mod.instant.sites_said("Google and Google Drive") == {
        "https://www.google.com/",
        "https://drive.google.com/",
    }
    assert session_mod.instant.sites_said("open the box") == set()
    # The bot on #792: a spoken domain is not the bare name inside it.
    assert session_mod.instant.sites_said("Open drive.google.com in Firefox") == set()
    assert session_mod.instant.sites_said("Open github.io and Google") == {"https://www.google.com/"}


@pytest.mark.parametrize(
    "said, site, address",
    [
        ("Open drive.google.com in Firefox.", "drive.google.com", "https://drive.google.com/"),
        ("Open amazon.com in Firefox.", "amazon.com", "https://amazon.com/"),
        ("Open github.io in Firefox.", "github.io", "https://github.io/"),
    ],
)
def test_a_spoken_domain_in_a_named_browser_is_not_a_bare_listed_name(monkeypatch, said, site, address):
    _decides(monkeypatch, ("open_site", {"site": site, "browser": "Firefox"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, said, capabilities=IN_APP)
    assert [a for line, a in _sent(seen) if a] == [address]


@pytest.mark.parametrize(
    "calls",
    [
        (("open_site", {"site": "github.com"}), ("open_app", {"name": "Calculator"})),
        (("open_app", {"name": "Calculator"}), ("open_site", {"site": "github.com"})),
    ],
)
def test_a_site_and_a_program_are_two_requests(monkeypatch, calls):
    # Codex on #792: the pair became `open "Calculator"` with the address.
    _decides(monkeypatch, *calls, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open GitHub and Calculator.", capabilities=IN_APP)
    assert _no_address(seen)


@pytest.mark.parametrize(
    "said, browser, yes",
    [
        ("Open GitHub in Firefox.", "Firefox", True),
        ("open github in firefox please", "Firefox", True),
        ("Can you open github.com with the Firefox browser for me?", "firefox", True),
        ("Abre GitHub en Firefox, por favor.", "Firefox", True),
        ("Open GitHub in Firefox Developer Edition.", "Firefox Developer Edition", True),
        ("Open GitHub in Firefox Developer Edition.", "Firefox", False),
        ("Open GitHub in Firefox and then play music.", "Firefox", False),
        ("Open Firefox.", "Firefox", False),
        ("Open GitHub, not in Firefox.", "Firefox", False),
        ("Open GitHub in Firefox, Firefox is faster.", "Firefox", False),
        ("Open GitHub in Chrome in Firefox.", "Firefox", False),
        ("Open GitHub in Firefox.", "", False),
        ("I want to open GitHub in Firefox.", "Firefox", True),
        ("Open GitHub, I'm already in Firefox.", "Firefox", False),
        ("Open GitHub I am in Firefox.", "Firefox", False),
        ("Open GitHub in Brave and in Firefox.", "Firefox", False),
        ("Open GitHub in Brave, in Firefox.", "Firefox", False),
        ("Abre GitHub, ya estoy en Firefox.", "Firefox", False),
    ],
)
def test_asked_in(said, browser, yes):
    assert session_mod.Session._asked_in(said, browser) is yes


def test_a_browser_he_did_not_name_is_never_used(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "github.com", "browser": "Chromium"}), fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Open GitHub in Firefox.", capabilities=IN_APP)
    # No direct line: it goes the older way, as before this change.
    assert not [line for line, address in _sent(seen) if line.startswith("open") or address]


def test_a_client_that_cannot_open_in_a_named_browser_sends_no_open(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "github.com", "browser": "Firefox"}), fast=BOTH)
    seen, planned, asked = _go(monkeypatch, "Open GitHub in Firefox.")
    assert not [o for o in _sent(seen) if o[1] or "github" in o[0]]


@pytest.mark.parametrize("browser", [None, "null", "", "Brave", "brave browser"])
def test_no_browser_or_the_default_one_keeps_the_plain_open(monkeypatch, browser):
    _decides(monkeypatch, ("open_site", {"site": "youtube", "browser": browser}), fast="open_site")
    said = "Open YouTube in Brave." if browser and "rave" in browser else "Put YouTube on."
    caps = (*IN_APP, "open.url_brave")
    seen, planned, asked = _go(monkeypatch, said, capabilities=caps)
    assert _sent(seen) == [('open "https://www.youtube.com/"', None)]


def test_a_question_about_a_site_in_a_browser_opens_nothing(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "github.com", "browser": "Firefox"}), fast=BOTH)
    seen, planned, asked = _go(monkeypatch, "How do I open GitHub in Firefox?", capabilities=IN_APP)
    assert not _sent(seen) and not planned


SITE_AND_APP = (*IN_APP, "requests.queue")
GITHUB_ON = ("open_site", {"site": "github.com"})
YOUTUBE_ON = ("open_site", {"site": "youtube"})
CALCULATOR = ("open_app", {"name": "Calculator"})
FIREFOX = ("open_app", {"name": "Firefox"})
YT = 'open "https://www.youtube.com/"'


@pytest.mark.parametrize(
    "said, calls, fast, lines",
    [
        (
            "Open GitHub and Calculator.",
            (GITHUB_ON, CALCULATOR),
            BOTH,
            ['open "https://github.com/"', 'open "Calculator"'],
        ),
        # His order, whatever order the step named them in.
        (
            "Open GitHub and Calculator.",
            (CALCULATOR, GITHUB_ON),
            BOTH,
            ['open "https://github.com/"', 'open "Calculator"'],
        ),
        (
            "Open Calculator and GitHub.",
            (GITHUB_ON, CALCULATOR),
            BOTH,
            ['open "Calculator"', 'open "https://github.com/"'],
        ),
        (
            "Open the calculator app and then open GitHub, please.",
            (GITHUB_ON, CALCULATOR),
            BOTH,
            ['open "Calculator"', 'open "https://github.com/"'],
        ),
        # Codex on #815: Firefox in the sentence declined the site.
        ("Open YouTube and Firefox.", (YOUTUBE_ON, FIREFOX), SAME, [YT, 'open "Firefox"']),
        ("Abre YouTube y Firefox.", (FIREFOX, YOUTUBE_ON), SAME, [YT, 'open "Firefox"']),
        # Round 61: the tool caller also put the browser on the site call.
        (
            "Open YouTube and Firefox.",
            (("open_site", {"site": "youtube.com", "browser": "Firefox"}), FIREFOX),
            SAME,
            [YT, 'open "Firefox"'],
        ),
    ],
)
def test_a_site_and_a_program_in_one_sentence_both_open_in_his_order(monkeypatch, said, calls, fast, lines):
    # Handoff 19 Dec: "Open GitHub and Calculator" opened one of them.
    _decides(monkeypatch, *calls, fast=fast)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, said, capabilities=SITE_AND_APP)
    assert [line for line, address in _sent(seen)] == lines
    assert _no_address(seen) and not planned and not asked and states == ["done", "done"]


@pytest.mark.parametrize(
    "said, calls, kw",
    [
        # A client that would not wait for the second: the first only, as before.
        ("Open GitHub and Calculator.", (GITHUB_ON, CALCULATOR), {"capabilities": IN_APP}),
        # A program he never named is not opened beside the site.
        ("Open GitHub and the sums app.", (GITHUB_ON, CALCULATOR), {}),
    ],
)
def test_a_site_and_a_program_open_together_only_when_safe(monkeypatch, said, calls, kw):
    _decides(monkeypatch, *calls, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, said, **{"capabilities": SITE_AND_APP, **kw})
    assert 'open "Calculator"' not in [line for line, address in _sent(seen)]
    assert len(titles) == 1


GH = 'open "https://github.com/"'
CALC = 'open "Calculator"'


@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize(
    "said, site, fast, lines",
    [
        ("How do I open GitHub and Calculator?", GITHUB_ON, BOTH, []),
        ("Don't open GitHub and Calculator.", GITHUB_ON, BOTH, []),
        # Codex on #815: a mention, an alternative or a negation is no
        # second open. Only the open his verb leads with runs.
        ("Open GitHub, not Calculator.", GITHUB_ON, BOTH, [GH]),
        ("Open GitHub or Calculator.", GITHUB_ON, BOTH, [GH]),
        ("Open GitHub and leave Calculator alone.", GITHUB_ON, BOTH, [GH]),
        ("Open Calculator, not GitHub.", GITHUB_ON, BOTH, [CALC]),
        ("Open Calculator or GitHub.", GITHUB_ON, BOTH, [CALC]),
        # A word for closing anywhere keeps the site shut, as for a site alone.
        ("Open GitHub and keep Calculator closed.", GITHUB_ON, BOTH, []),
        ("Open Calculator and leave YouTube alone.", YOUTUBE_ON, SAME, [CALC]),
        ("Open Calculator and leave GitHub alone.", GITHUB_ON, BOTH, [CALC]),
        ("Open GitHub and Calculator and Spotify.", GITHUB_ON, BOTH, [GH]),
    ],
)
def test_only_two_requested_opens_open_two_things(monkeypatch, said, site, fast, lines, order):
    _decides(monkeypatch, *(site, CALCULATOR)[::order], fast=fast)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, said, capabilities=SITE_AND_APP)
    assert [line for line, address in _sent(seen)] == lines and len(titles) == 1


@pytest.mark.parametrize(
    "said, calls",
    [
        # Codex on #815: both readers named YouTube for "GitHub", and the
        # listed site's plain open skipped every check.
        ("Open Calculator and GitHub.", (CALCULATOR, YOUTUBE_ON)),
        ("Open GitHub and Calculator.", (YOUTUBE_ON, CALCULATOR)),
        ("Open YouTube and Calculator.", (GITHUB_ON, CALCULATOR)),
    ],
)
def test_the_site_must_be_the_one_his_own_part_names(monkeypatch, said, calls):
    _decides(monkeypatch, *calls, fast=SAME)
    _sure(monkeypatch, False)
    seen, planned, asked, titles, states = _all(monkeypatch, said, capabilities=SITE_AND_APP)
    assert len(titles) == 1
    assert not [line for line, address in _sent(seen) if "github" in line or "youtube" in line]


def test_one_site_in_a_named_browser_stays_one_addressed_open(monkeypatch):
    _decides(monkeypatch, GITHUB_ON, FIREFOX, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, "Open GitHub in Firefox.", capabilities=SITE_AND_APP)
    assert _sent(seen) == [('open "Firefox"', "https://github.com/")] and len(titles) == 1


def test_the_second_open_never_runs_after_the_first_failed(monkeypatch):
    _decides(monkeypatch, CALCULATOR, GITHUB_ON, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(
        monkeypatch, "Open Calculator and GitHub.", capabilities=SITE_AND_APP, fail_line='open "Calculator"'
    )
    assert [line for line, address in _sent(seen)] == ['open "Calculator"'] and not planned


@pytest.mark.parametrize(
    "text, address, yes",
    [
        ("YouTube", "https://www.youtube.com/", True),
        ("the YouTube website", "https://www.youtube.com/", True),
        ("my X feed", "https://x.com/home", True),
        ("github.com", "https://github.com/", True),
        ("example.org", "https://example.org/", True),
        ("leave YouTube alone", "https://www.youtube.com/", False),
        ("YouTube now", "https://www.youtube.com/", False),
        ("example", "https://example.org/", True),  # any other site by its own name
        ("examples", "https://example.org/", False),
        ("the example page now", "https://example.org/", False),
        ("org", "https://example.org/", False),
        ("GitHub", "https://www.youtube.com/", False),
    ],
)
def test_names_site_is_the_whole_part_and_nothing_else(text, address, yes):
    from freefall import instant

    assert instant.names_site(text, address) is yes


ZOOM_SITE = ("open_site", {"site": "zoom.us"})
ZOOM_APP = ("open_app", {"name": "Zoom"})


@pytest.mark.parametrize("yes", [True, False])
@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize("said", ["Open zoom.us, not Zoom.", "Open zoom.us and leave Zoom alone."])
def test_a_spoken_domain_is_one_name_and_never_starts_the_declined_app(monkeypatch, said, order, yes):
    # Codex on #815: "zoom.us" was cut at its dot and read as the program.
    _decides(monkeypatch, *(ZOOM_SITE, ZOOM_APP)[::order], fast=BOTH)
    _sure(monkeypatch, yes)
    seen, planned, asked, titles, states = _all(monkeypatch, said, capabilities=SITE_AND_APP)
    assert [line for line, address in _sent(seen)] == (['open "https://zoom.us/"'] if yes else [])
    assert len(titles) == 1


def test_a_spoken_domain_and_a_program_both_open(monkeypatch):
    _decides(monkeypatch, GITHUB_ON, CALCULATOR, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(
        monkeypatch, "Open github.com and Calculator.", capabilities=SITE_AND_APP
    )
    assert [line for line, address in _sent(seen)] == [GH, CALC] and states == ["done", "done"]


def _classifier_alone(monkeypatch, site, sure=0.95):
    """The classifier, sure of the open and of one of its listed sites,
    decided without the tool caller (tools/decide.py `_fast`)."""

    async def decide(text, earlier=(), **kw):
        fast = deciding.Fast("open_site", site, 0.9, sure, 0.1, "jev")
        return deciding.Decision([deciding.Call("open_site", {"site": site})], "jev", {"classify": 140.0}, fast)

    monkeypatch.setattr(deciding, "decide", decide)


@pytest.mark.parametrize(
    "said, site, address",
    [
        ("Open YouTube in Firefox.", "youtube", "https://www.youtube.com/"),
        ("Open YouTube in Firefox please.", "youtube", "https://www.youtube.com/"),
        ("Open my X feed in Firefox.", "x", "https://x.com/home"),
        ("Abre YouTube en Firefox.", "youtube", "https://www.youtube.com/"),
        ("Open the YouTube website in Firefox.", "youtube", "https://www.youtube.com/"),
        ("I want to open YouTube in Firefox.", "youtube", "https://www.youtube.com/"),
        ("Put YouTube on in Firefox.", "youtube", "https://www.youtube.com/"),
        ("Can you open Gmail in Chromium please?", "gmail", "https://mail.google.com/"),
    ],
)
def test_round_61_a_listed_site_the_classifier_decided_alone_opens_in_his_browser(monkeypatch, said, site, address):
    # Round 61: 0 of 50 got the direct open; the browser path wanted the
    # tool caller's agreement, which a classifier-alone decision never has.
    _classifier_alone(monkeypatch, site)
    asked = []
    _sure(monkeypatch, True, asked)
    seen, planned, _ = _go(monkeypatch, said, capabilities=IN_APP)
    browser = "Chromium" if "Chromium" in said else "Firefox"
    assert _sent(seen) == [(f'open "{browser}"', address)] and not planned
    assert len(asked) == 1  # the yes/no about that page in that browser was still asked


@pytest.mark.parametrize(
    "said",
    [
        "Open YouTube in Brave, I'm already in Firefox.",
        "Open YouTube, I'm already in Firefox.",
        "Open YouTube and keep this tab in Firefox.",
        "Open YouTube in Chrome, not Firefox.",
        "Is YouTube open in Firefox?",
        # Codex on #810: the site and the browser named, the open of something else.
        "Open Calculator without opening YouTube in Firefox.",
        "Abre Calculadora sin abrir YouTube en Firefox.",
        "Open Calculator while watching YouTube in Firefox.",
    ],
)
def test_round_61_a_classifier_alone_still_needs_his_words_to_ask_for_the_browser(monkeypatch, said):
    _classifier_alone(monkeypatch, "youtube")
    _sure(monkeypatch, True)
    seen, planned, _ = _go(monkeypatch, said, capabilities=IN_APP)
    assert _no_address(seen)


def test_round_61_a_no_keeps_a_classifier_alone_site_out_of_the_browser(monkeypatch):
    _classifier_alone(monkeypatch, "youtube")
    _sure(monkeypatch, False)
    seen, planned, _ = _go(monkeypatch, "Open YouTube in Firefox.", capabilities=IN_APP)
    assert _no_address(seen)


def test_round_61_the_classifier_alone_must_have_named_this_site(monkeypatch):
    _classifier_alone(monkeypatch, "netflix")
    _sure(monkeypatch, True)
    seen, planned, _ = _go(monkeypatch, "Open YouTube in Firefox.", capabilities=IN_APP)
    assert _no_address(seen)


FIREFOX_ON_SITE = ("open_site", {"site": "youtube.com", "browser": "Firefox"})


@pytest.mark.parametrize("order", [1, -1])
def test_a_site_in_a_browser_named_twice_stays_one_addressed_open(monkeypatch, order):
    # Codex on #815: with the browser on the site call and as a program
    # call too, "Open YouTube in Firefox." went to the planner.
    _decides(monkeypatch, *(FIREFOX_ON_SITE, FIREFOX)[::order], fast=SAME)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, "Open YouTube in Firefox.", capabilities=SITE_AND_APP)
    assert _sent(seen) == [('open "Firefox"', "https://www.youtube.com/")] and not planned and len(titles) == 1


@pytest.mark.parametrize("order", [1, -1])
def test_a_site_call_naming_another_browser_than_the_program_is_not_joined(monkeypatch, order):
    other = ("open_site", {"site": "youtube.com", "browser": "Chromium"})
    _decides(monkeypatch, *(other, FIREFOX)[::order], fast=SAME)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, "Open YouTube in Firefox.", capabilities=SITE_AND_APP)
    assert not [line for line, address in _sent(seen) if address]


@pytest.mark.parametrize("site_call", [FIREFOX_ON_SITE, YOUTUBE_ON])
@pytest.mark.parametrize("order", [1, -1])
@pytest.mark.parametrize(
    "said",
    [
        "Open Calculator without opening YouTube in Firefox.",
        "Abre Calculadora sin abrir YouTube en Firefox.",
        "Open Calculator while watching YouTube in Firefox.",
    ],
)
def test_a_site_only_mentioned_beside_the_browser_is_never_joined_to_it(monkeypatch, said, order, site_call):
    # Codex on #815: the join checked only how the browser was named.
    _decides(monkeypatch, *(site_call, FIREFOX)[::order], fast=SAME)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, said, capabilities=SITE_AND_APP)
    assert _no_address(seen)


@pytest.mark.parametrize("site_call", [FIREFOX_ON_SITE, YOUTUBE_ON])
@pytest.mark.parametrize("said", ["Open YouTube in Firefox.", "Abre YouTube en Firefox."])
def test_the_direct_site_in_a_browser_still_joins(monkeypatch, said, site_call):
    _decides(monkeypatch, site_call, FIREFOX, fast=SAME)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, said, capabilities=SITE_AND_APP)
    assert _sent(seen) == [('open "Firefox"', "https://www.youtube.com/")] and not planned


def test_an_off_list_site_by_its_own_name_still_joins(monkeypatch):
    _decides(monkeypatch, ("open_site", {"site": "bbc.co.uk"}), FIREFOX, fast=BOTH)
    _sure(monkeypatch, True)
    seen, planned, asked, titles, states = _all(monkeypatch, "Open BBC in Firefox.", capabilities=SITE_AND_APP)
    assert _sent(seen) == [('open "Firefox"', "https://bbc.co.uk/")] and not planned


def test_the_same_lookup_said_again_in_one_go_is_answered_once(monkeypatch):
    # Sergio's test, 19 Dec 12:28Z: the weather asked three times in one
    # breath gave three cards, the last 14 s late.
    _decides(monkeypatch, ("weather", {"place": None}), fast="weather")
    asked, planned = [], []

    async def answer(request, provider, key, **k):
        asked.append(request)
        return answers.Outcome("answer", "Sunny.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        async with _session(monkeypatch, capabilities=QUEUE) as (ws, s):
            said = ["What's the weather?", "How's the weather today?", "What's the weather like?"]
            await s.start_chain(said, stt_ms=5)
            async with asyncio.timeout(5):
                while s.chain is None or not s.chain.done():
                    await asyncio.sleep(0.01)
            first = [t.status for t in s.tasks.list()]
            # The skipped repeats are lookups too: never re-run as a plan.
            original = s.plan

            async def plan(*a, **k):
                planned.append(1)
                return await original(*a, **k)

            s.plan = plan
            for task in s.tasks.list():
                with contextlib.suppress(Exception):
                    await s.receive(json.dumps({"type": "task.activate", "data": {"task_id": task.id}}))
                await asyncio.sleep(0.05)
            # A new utterance is a new chain: asked again, answered again.
            await s.start_chain(["What's the weather?", "Capital of France?"], stt_ms=5)
            async with asyncio.timeout(5):
                while not s.chain.done():
                    await asyncio.sleep(0.01)
            return first

    states = asyncio.run(go())
    assert not planned
    assert asked == ["what's the weather", "what's the weather"]
    assert states == ["done", "done", "done"]


def test_closing_a_listed_site_that_is_no_app_says_it_is_a_tab(monkeypatch):
    # Sergio's test, 19 Dec 12:28Z: "close WhatsApp" quit an app called
    # whatsapp and the client knew none: WhatsApp is WhatsApp Web in Brave.
    _decides(monkeypatch, ("close", {"what": "whatsapp", "scope": "all_windows"}), fast="close")
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Close WhatsApp.", unknown=('quit "whatsapp"',))
    assert _lines(seen) == ['quit "whatsapp"'] and not planned
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert errors == [session_mod.Session.SITE_TAB.format(name="web.whatsapp.com")]


def test_an_installed_site_app_that_is_only_not_running_keeps_the_plain_error(monkeypatch):
    # Codex on #833: an installed WhatsApp app that is not running is no tab.
    _decides(monkeypatch, ("close", {"what": "whatsapp", "scope": "all_windows"}), fast="close")
    _sure(monkeypatch, True)
    not_running = {'quit "whatsapp"': "unknown_app: WhatsApp is not running"}
    seen, planned, asked = _go(monkeypatch, "Close WhatsApp.", unknown=not_running)
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert len(errors) == 1 and "did not run" in errors[0]


def test_only_the_clients_no_such_app_text_counts_as_no_app():
    assert session_mod.Session._no_app_called('unknown_app: no app or folder called "whatsapp"')
    assert not session_mod.Session._no_app_called("unknown_app: WhatsApp is not running")
    assert not session_mod.Session._no_app_called('unknown_app: "whatsapp" is not an app')


def test_an_unknown_app_that_is_no_listed_site_keeps_the_plain_error(monkeypatch):
    _decides(monkeypatch, ("close", {"what": "zorbo", "scope": "all_windows"}), fast="close")
    _sure(monkeypatch, True)
    seen, planned, asked = _go(monkeypatch, "Close Zorbo.", unknown=('quit "zorbo"',))
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert len(errors) == 1 and "did not run" in errors[0]


def test_a_lookup_asked_again_after_its_card_was_hidden_is_answered_again(monkeypatch):
    # Bot review on #829: weather, hide it, weather again in one go.
    calls = iter([("weather", {"place": None}), ("hide_card", {}), ("weather", {"place": None})])

    async def decide(text, earlier=(), **kw):
        name, args = next(calls)
        return deciding.Decision([deciding.Call(name, args)], "luna", {"classify": 1.0}, None)

    monkeypatch.setattr(deciding, "decide", decide)
    asked = []

    async def answer(request, provider, key, **k):
        asked.append(request)
        return answers.Outcome("answer", "Sunny.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        async with _session(monkeypatch, capabilities=QUEUE) as (ws, s):
            await s.start_chain(["What's the weather?", "Hide that.", "What's the weather?"], stt_ms=5)
            async with asyncio.timeout(5):
                while s.chain is None or not s.chain.done():
                    await asyncio.sleep(0.01)

    asyncio.run(go())
    assert asked == ["what's the weather", "what's the weather"]


def test_a_lookup_asked_again_after_an_action_is_answered_again(monkeypatch):
    # Bot review on #829: "who's singing", "next song", "who's singing".
    async def decide(text, earlier=(), **kw):
        # "Next song." may also run by its own instant words, without this step.
        name, args = (
            ("music_control", {"action": "next"})
            if "next" in text.lower()
            else ("web_answer", {"question": "Who is singing?"})
        )
        return deciding.Decision([deciding.Call(name, args)], "luna", {"classify": 1.0}, None)

    monkeypatch.setattr(deciding, "decide", decide)
    asked = []

    async def answer(request, provider, key, **k):
        asked.append(request)
        return answers.Outcome("answer", "Someone.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        async with _session(monkeypatch, capabilities=QUEUE) as (ws, s):

            async def acks():
                while True:
                    ev = json.loads(await ws.recv())
                    if ev["type"] == "computer.commands":
                        results = [dict(cmd_id=c["cmd_id"], at=1, ok=True) for c in ev["data"]["cmds"]]
                        await _send(ws, "computer.command.results", results=results)

            reader = asyncio.create_task(acks())
            await s.start_chain(["Who's singing?", "Next song.", "Who's singing?"], stt_ms=5)
            async with asyncio.timeout(5):
                while s.chain is None or not s.chain.done():
                    await asyncio.sleep(0.01)
            reader.cancel()

    asyncio.run(go())
    assert asked == ["Who is singing?", "Who is singing?"]


MIN_CAPS = (*CAPS, "minimise.app")
MIN_SPOTIFY = ("minimise", {"name": "Spotify"})


@pytest.mark.parametrize("said", ["Minimise Spotify.", "Minimize the Spotify window, please."])
@pytest.mark.parametrize("fast", ["minimise", ("ignore", "none", 0.4, 0.3), None])
def test_minimise_with_the_app_in_his_words_and_a_clear_yes_minimises_it(monkeypatch, said, fast):
    # Sergio's test, 19 Dec 12:28Z: "minimise Spotify" had no tool and nothing happened.
    _decides(monkeypatch, MIN_SPOTIFY, fast=fast)
    questions = []
    _sure(monkeypatch, True, questions)
    seen, planned, asked = _go(monkeypatch, said, capabilities=MIN_CAPS)
    assert _lines(seen) == ['minimise "Spotify"'] and not planned and not asked
    assert len(questions) == 1 and '"Spotify"' in questions[0]


UNSEEN_MIN = "Spotify is still showing. Its window did not minimise."
UNKNOWN_MIN = "Spotify may not have minimised. Its window could not be checked."


@pytest.mark.parametrize(
    ("via", "error"),
    [
        ("x11-iconify-seen", None),
        ("already-minimised", None),
        ("x11-iconify-unseen", UNSEEN_MIN),
        ("x11-iconify-unknown", UNKNOWN_MIN),  # Codex on #993: an unreadable window is no proof
    ],
)
def test_a_minimise_is_done_only_when_the_windows_read_back_minimised(monkeypatch, via, error):
    _decides(monkeypatch, MIN_SPOTIFY, fast="minimise")
    _sure(monkeypatch, True)
    observed = {'minimise "Spotify"': {"via": via}}
    seen, _, _ = _go(monkeypatch, "Minimise Spotify.", capabilities=MIN_CAPS, observed=observed)
    errors = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert seen[-1]["data"]["state"] == ("done" if error is None else "stopped")
    assert errors == ([] if error is None else [error])


@pytest.mark.parametrize(
    "said",
    [
        # Codex on #843, with the tool caller naming Spotify each time.
        "Minimise Spotify, actually cancel that.",
        "Minimise Firefox instead of Spotify.",
        "No minimices Spotify.",
        "Minimise this window.",
        # And the rest of the refusals.
        "Don't minimise Spotify.",
        "How do I minimise Spotify?",
        "Minimise the music player.",
    ],
)
def test_a_minimise_the_confirming_question_turns_down_sends_no_line(monkeypatch, said):
    _decides(monkeypatch, MIN_SPOTIFY, fast="minimise")
    _sure(monkeypatch, False)
    seen, _, _ = _go(monkeypatch, said, capabilities=MIN_CAPS)
    assert not any(line.startswith("minimise") for line in _lines(seen))


@pytest.mark.parametrize(
    "said",
    [
        "Minimise this window.",  # the tool caller's app is not in his words
        "Minimise the music player.",
        "Don't minimise Spotify.",
        "How do I minimise Spotify?",
    ],
)
def test_without_the_app_in_his_affirmative_words_no_question_is_even_asked(monkeypatch, said):
    _decides(monkeypatch, MIN_SPOTIFY, fast="minimise")
    questions = []
    _sure(monkeypatch, True, questions)
    seen, _, _ = _go(monkeypatch, said, capabilities=MIN_CAPS)
    assert not any(line.startswith("minimise") for line in _lines(seen)) and not questions


@pytest.mark.parametrize("name", ["", "current", "Spotify; rm"])
def test_a_minimise_with_no_usable_app_name_sends_no_line(monkeypatch, name):
    _decides(monkeypatch, ("minimise", {"name": name}), fast="minimise")
    _sure(monkeypatch, True)
    seen, _, _ = _go(monkeypatch, "Minimise Spotify.", capabilities=MIN_CAPS)
    assert not any(line.startswith("minimise") for line in _lines(seen))


def test_nothing_is_minimised_for_a_client_that_cannot(monkeypatch):
    _decides(monkeypatch, MIN_SPOTIFY, fast="minimise")
    _sure(monkeypatch, True)
    seen, _, _ = _go(monkeypatch, "Minimise Spotify.")
    assert not any(line.startswith("minimise") for line in _lines(seen))


def test_a_classifier_sure_he_asked_nothing_minimises_nothing(monkeypatch):
    _decides(monkeypatch, MIN_SPOTIFY, fast=("ignore", "none", 0.9, 0.2))
    _sure(monkeypatch, True)
    seen, _, _ = _go(monkeypatch, "Spotify is so annoying.", capabilities=MIN_CAPS)
    assert not any(line.startswith("minimise") for line in _lines(seen))


def test_the_minimise_question_is_asked_at_its_own_measured_line(monkeypatch):
    _decides(monkeypatch, MIN_SPOTIFY, fast="close")
    bars = []

    async def sure(text, question, earlier=(), **kw):
        bars.append(kw.get("yes_from"))
        return True

    monkeypatch.setattr(deciding, "sure", sure)
    seen, _, _ = _go(monkeypatch, "Minimise Spotify.", capabilities=MIN_CAPS)
    assert _lines(seen) == ['minimise "Spotify"'] and bars == [deciding.MINIMISE_SURE_FROM]


@pytest.mark.parametrize(
    "said",
    [
        # Codex on #843: refusal words miss these; a borderline yes must not pass.
        "Hey, should I minimise Spotify?",
        "It is late. Should I minimise Spotify?",
        "Minimise Spotify, actually cancel that.",
        "No minimices Spotify.",
    ],
)
def test_a_borderline_yes_from_the_real_check_minimises_nothing(monkeypatch, said):
    import functools

    async def borderline(message, question, key):
        return 0.84

    monkeypatch.setattr(deciding, "sure", functools.partial(deciding.sure, ask=borderline))
    _decides(monkeypatch, MIN_SPOTIFY, fast="close")
    seen, _, _ = _go(monkeypatch, said, capabilities=MIN_CAPS)
    assert not any(line.startswith("minimise") for line in _lines(seen))


def test_a_clear_yes_from_the_real_check_minimises(monkeypatch):
    import functools

    async def clear(message, question, key):
        return 0.96

    monkeypatch.setattr(deciding, "sure", functools.partial(deciding.sure, ask=clear))
    _decides(monkeypatch, MIN_SPOTIFY, fast="close")
    seen, _, _ = _go(monkeypatch, "Minimise Spotify.", capabilities=MIN_CAPS)
    assert _lines(seen) == ['minimise "Spotify"']
