"""Answer tier (ADR 0003): questions go to a text model and Brave Search, not
the screen planner. Offline: fake provider, stubbed search, no network."""

import asyncio
import json
import time
import os
from pathlib import Path

import pytest

from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.tools import answer as answers
from freefall.tools import web

from contextlib import asynccontextmanager

from ws_test_server import socket_dir, ws_connection

from freefall.server import Hub

from test_firstrun import _frame, _send

TODAY = "Wednesday 16 December 2026, 18:00 GMT"
WEATHER = [web.Result("London weather", "https://example.org/london", "12°C, cloudy, light wind")]


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    "reply,expected",
    [
        ("SEARCH weather in London today", ("search", "weather in London today")),
        ('SEARCH: "tiempo en Madrid"', ("search", "tiempo en Madrid")),
        ("ANSWER 12 inches is 30.48 cm.\nextra", ("answer", "12 inches is 30.48 cm.")),
        ("ACT", ("act", "")),
        ("DO play hip hop", ("do", "play hip hop")),
        ("DO", ("act", "")),
        ("NONE", ("none", "")),
        ("NONE of this is a route", ("none", "")),
        ("SEARCH", ("act", "")),
        ("", ("act", "")),
        ("I think you should open Firefox", ("act", "")),
    ],
)
def test_route_reads_one_line_and_defaults_to_the_planner(reply, expected):
    assert answers.route(reply) == expected


def test_brave_results_are_parsed_without_markup():
    body = {
        "web": {
            "results": [
                {"title": "<strong>London</strong> weather", "url": "https://a.example/x", "description": "12&deg;C"},
                {"title": "bad", "url": "javascript:alert(1)", "description": "x"},
                {"title": "B", "url": "https://b.example", "description": "d", "extra_snippets": ["more", 3]},
            ]
        }
    }
    got = web.parse(body)
    assert [r.url for r in got] == ["https://a.example/x", "https://b.example"]
    assert got[0].title == "London weather" and got[0].snippet == "12°C"
    assert got[1].snippet == "d more"
    assert web.parse({}) == []


def test_a_question_is_searched_and_answered_from_the_results_only():
    provider = FakeProvider(script=["SEARCH weather London\n", "12°C and cloudy in London.\n"])
    queries = []

    async def search(query, key):
        queries.append((query, key))
        return WEATHER

    out = run(answers.answer("what's the weather in London", provider, "k", today=TODAY, search=search))
    assert out.kind == "search" and out.text == "12°C and cloudy in London." and out.query == "weather London"
    assert queries == [("weather London", "k")]
    second = provider.calls[1]["messages"]
    assert "12°C, cloudy" in second[0].content and TODAY in second[0].content
    assert second[1].content == "what's the weather in London"
    assert all(c["images"] == 0 for c in provider.calls)  # never the screen
    assert set(out.ms) == {"route", "search", "answer"}


def test_actions_and_unrecognised_routes_go_to_the_planner():
    async def search(query, key):
        raise AssertionError("no search for an action")

    for script in ("ACT\n", "something odd\n"):
        out = run(answers.answer("open Firefox", FakeProvider(script=script), "k", today=TODAY, search=search))
        assert out is None

    class Broken:
        async def stream(self, *a, **k):
            raise RuntimeError("HTTP 500")
            yield ""

    # A router call that fails before deciding is reported, never planned (#214).
    with pytest.raises(answers.RouteError, match="router RuntimeError"):
        run(answers.answer("weather", Broken(), "k", today=TODAY, search=search))
    slow = FakeProvider(script="SEARCH weather\n", first_token_s=1.0)
    with pytest.raises(answers.RouteError, match="router TimeoutError"):
        run(answers.answer("weather", slow, "k", today=TODAY, search=search, route_timeout_s=0.05))


def test_after_search_is_chosen_nothing_goes_to_the_planner():
    async def slow_search(query, key):
        await asyncio.sleep(1)

    with pytest.raises(web.SearchKeyError, match="no Brave Search key"):
        run(answers.answer("weather", FakeProvider(script="SEARCH weather\n"), None, today=TODAY))
    with pytest.raises(web.SearchError, match="in time"):
        run(
            answers.answer(
                "weather",
                FakeProvider(script="SEARCH weather\n"),
                "k",
                today=TODAY,
                search=slow_search,
                answer_timeout_s=0.05,
            )
        )

    async def search(query, key):
        return WEATHER

    # The answer call fails or says nothing: the result titles are shown instead.
    empty = FakeProvider(script=["SEARCH weather London\n", ""])
    out = run(answers.answer("weather", empty, "k", today=TODAY, search=search))
    assert out.kind == "search" and "London weather" in out.text


def test_a_direct_answer_needs_no_search():
    out = run(answers.answer("12 inches in cm", FakeProvider(script="ANSWER 30.48 cm\n"), None, today=TODAY))
    assert (out.kind, out.text) == ("answer", "30.48 cm")


@pytest.mark.parametrize(
    "status, code",
    [
        (None, None),
        (401, None),
        (403, None),
        (422, "SUBSCRIPTION_TOKEN_INVALID"),
        (422, "VALIDATION"),
        (429, None),
        (503, None),
    ],
)
def test_search_failure_prompt_distinguishes_key_problems_from_temporary_errors(monkeypatch, status, code):
    import httpx

    class Client:
        async def get(self, *args, **kwargs):
            assert status is not None, "A missing key must not start a search"
            return httpx.Response(status, json={"error": {"code": code, "detail": "private response body"}})

    monkeypatch.setattr(web, "client", lambda url: Client())
    answer = answers.answer

    async def search(*a, **kw):
        key = "synthetic" if status is not None else None
        return await answer("sample", FakeProvider(script="SEARCH sample\n"), key, today=TODAY, search=web.search)

    seen, shown, _ = _stage_session_answer(monkeypatch, True, search)
    (notice,) = [m for m in shown if m["type"] == "card"]
    assert notice["state"] == "error"
    if status in (None, 401, 403) or code == "SUBSCRIPTION_TOKEN_INVALID":
        assert notice["title"] == "Cachivache keys" and notice["data"]["text"] == "Check your Brave Search key."
    else:
        assert notice["title"] == "Web search failed" and notice["data"]["text"] == "Try again later."
    assert not any(e["type"] in ("computer.commands", "error") for e in seen)


@pytest.mark.parametrize(
    "body",
    ["private", "[]", '{"error":null}', '{"error":{"code":"VALIDATION","detail":"SUBSCRIPTION_TOKEN_INVALID"}}'],
)
def test_other_422_responses_keep_only_the_status(monkeypatch, body):
    import httpx

    class Client:
        async def get(self, *args, **kwargs):
            return httpx.Response(422, text=body)

    monkeypatch.setattr(web, "client", lambda url: Client())
    with pytest.raises(web.SearchError, match=r"^Brave Search: HTTP 422$") as caught:
        run(web.search("sample", "synthetic"))
    assert not isinstance(caught.value, web.SearchKeyError)


def test_a_search_failure_is_reported_not_retried_through_a_browser():
    async def search(query, key):
        raise web.SearchError("Brave Search: HTTP 401")

    with pytest.raises(web.SearchError):
        run(answers.answer("weather", FakeProvider(script="SEARCH weather\n"), "k", today=TODAY, search=search))


@asynccontextmanager
async def _session(cfg, mode, capabilities=("answers.disclosed",)):
    hub = Hub(cfg)
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await _send(ws, "session.create", mode=mode, modes=[mode], capabilities=list(capabilities))
            await ws.send(_frame())
            async with asyncio.timeout(5):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            yield ws, next(iter(hub.sessions))


def test_a_client_that_cannot_disclose_the_answer_model_goes_to_the_planner(monkeypatch):
    async def fake_answer(*a, **kw):
        raise AssertionError("answer tier used without disclosure")

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run", capabilities=()) as (ws, s):
            await _send(ws, "input.text.append", text="show me a dry run")
            return await _events(ws)

    assert any(e["type"] == "computer.commands" for e in asyncio.run(go()))


async def _events(ws, until=("done", "stopped")):
    seen = []
    async with asyncio.timeout(5):
        while True:
            ev = json.loads(await ws.recv())
            if ev["type"] == "computer.commands":
                for c in ev["data"]["cmds"]:
                    await _send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            seen.append(ev)
            if ev["type"] == "task.updated" and ev["data"]["state"] in until:
                return seen


def test_session_shows_the_answer_and_never_plans(monkeypatch):
    async def fake_answer(request, provider, key, **kw):
        assert request == "what's the weather in London"
        return answers.Outcome("search", "12°C and cloudy.", "weather London", WEATHER, {"route": 1.0})

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="what's the weather in London")
            return await _events(ws)

    seen = asyncio.run(go())
    kinds = [e["type"] for e in seen]
    assert "computer.commands" not in kinds
    assert {"type": "say", "text": "12°C and cloudy."} in [
        {"type": e["type"], **e["data"]} for e in seen if e["type"] == "say"
    ]
    assert seen[-1]["data"]["state"] == "done"


def test_session_falls_back_to_the_planner_for_actions(monkeypatch):
    async def fake_answer(*a, **kw):
        return None

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="show me a dry run")
            return await _events(ws)

    seen = asyncio.run(go())
    assert any(e["type"] == "computer.commands" for e in seen)


@pytest.mark.parametrize("spoken", [False, True])
def test_a_failed_router_call_never_starts_a_planner_run(monkeypatch, spoken):
    from freefall.providers.base import ProviderError

    class Broken:
        async def stream(self, *a, **k):
            raise ProviderError("garbled transcript refused")
            yield ""

    import freefall.server.session as session_mod

    real = session_mod.get_provider
    monkeypatch.setattr(
        session_mod, "get_provider", lambda spec, cfg: Broken() if spec == "fake:router" else real(spec, cfg)
    )
    planned = []

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            original = s.plan

            async def plan(*a, **kw):
                planned.append(a)
                return await original(*a, **kw)

            s.plan = plan
            await s.start("what's the weather in London?", user=True, stt_ms=5 if spoken else None)
            return await _events(ws)

    seen = asyncio.run(go())
    errors = [e["data"] for e in seen if e["type"] == "error"]
    assert errors == [{"code": "unclear", "message": session_mod.ROUTE_FAILED}]
    assert "garbled" not in errors[0]["message"]
    assert planned == [] and not any(e["type"] == "computer.commands" for e in seen)
    assert [e for e in seen if e["type"] == "task.updated"][-1]["data"]["state"] == "stopped"


def test_session_reports_an_unexpected_answer_failure_without_planning(monkeypatch):
    async def fake_answer(*a, **kw):
        raise RuntimeError("boom with secret-ish text")

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="weather")
            return await _events(ws)

    seen = asyncio.run(go())
    errors = [e["data"] for e in seen if e["type"] == "error"]
    assert errors and errors[0]["code"] == "search" and "RuntimeError" in errors[0]["message"]
    assert "secret-ish" not in errors[0]["message"]
    assert not any(e["type"] == "computer.commands" for e in seen)


def test_answers_cannot_be_turned_on_by_a_cloned_repo_config():
    from freefall.config import CWD_CONFIG_UNTRUSTED

    assert "answers" in CWD_CONFIG_UNTRUSTED


def test_session_reports_a_search_failure(monkeypatch):
    async def fake_answer(*a, **kw):
        raise web.SearchError("Brave Search: HTTP 429")

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="weather")
            return await _events(ws)

    seen = asyncio.run(go())
    errors = [e["data"] for e in seen if e["type"] == "error"]
    assert errors and errors[0]["code"] == "search" and "HTTP 429" in errors[0]["message"]
    assert not any(e["type"] == "computer.commands" for e in seen)


def test_the_answer_tier_counts_against_the_task_limit(monkeypatch):
    async def slow_answer(*a, **kw):
        await asyncio.sleep(5)

    monkeypatch.setattr(answers, "answer", slow_answer)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router", max_seconds=0.2)
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="weather")
            return await _events(ws)

    seen = asyncio.run(go())
    errors = [e["data"] for e in seen if e["type"] == "error"]
    assert errors and "time limit" in errors[0]["message"]
    assert not any(e["type"] == "computer.commands" for e in seen)


@pytest.mark.parametrize(
    "text,clause",
    [
        ("PRIVATE_ASIDE. What is the weather in London?", "What is the weather in London?"),
        ("PRIVATE_ASIDE. Weather tomorrow?", "Weather tomorrow?"),
        ("What is the weather in London? PRIVATE_ASIDE.", "What is the weather in London?"),
        (
            "Um, so I was thinking about dinner, anyway, who won the last Formula One race?",
            "who won the last Formula One race?",
        ),
        ("What's the weather. In London?", None),  # two requests: ask again, never join
        ("PRIVATE_ASIDE. ANOTHER_ASIDE.", None),
        ("how many centimetres are 12 inches", "how many centimetres are 12 inches"),
        ("", None),
        ("My appointment is on Tuesday.", None),  # a lone statement is not a request
        ("Open the calculator. Only if the meeting has ended.", None),  # conditions are never dropped
        ("Play some jazz. Actually, no.", None),
        ("Turn the volume down.", "Turn the volume down."),
        ("Open the calculator please.", "Open the calculator please."),
        ("Open St. Louis Public Library.", "Open St. Louis Public Library."),
        (
            "Estaba pensando en la cena. Dime la previsión de lluvia para mañana.",
            "Dime la previsión de lluvia para mañana.",
        ),
        ("¿Qué tiempo hace en Madrid?", "¿Qué tiempo hace en Madrid?"),
        ("Abre la calculadora. Solo si ha terminado la reunión.", None),
        ("Open the calculator. Cancel that.", None),
        ("Open the calculator, cancel that.", None),
        ("Open the calculator. Don\u2019t do that.", None),
        ("Summarize this page.", "Summarize this page."),
        ("Write a reply to this email.", "Write a reply to this email."),
        ("Open the calculator. Forget it.", None),
        ("Nevermind. Open the calculator.", None),
        ("Abre la calculadora. Olvídalo.", None),
        ("Abre Brave.", "Abre Brave."),
        ("Don't open the calculator.", None),  # not a request form: ask again
    ],
)
def test_only_the_one_spoken_request_clause_is_kept(text, clause):
    assert answers.spoken_clause(text) == clause


@pytest.mark.parametrize(
    "spoken",
    [
        "PRIVATE_ASIDE. What is the weather in London?",
        "What is the weather in London? PRIVATE_ASIDE.",
    ],
)
def test_a_spoken_aside_never_reaches_the_answer_model_or_brave(monkeypatch, spoken):
    """Every outbound call (route, search, answer) for a spoken request with an
    aside before it carries only the last clause (Codex review of #171)."""
    import freefall.server.session as session_mod

    provider = FakeProvider(script=["Sunny, 12°C.\n"])
    queries = []

    async def search(query, key):
        queries.append(query)
        return WEATHER

    monkeypatch.setattr(session_mod, "get_provider", lambda spec, cfg: provider)
    monkeypatch.setattr(web, "search", search)
    real_answer = answers.answer

    async def answer(*a, **kw):
        kw["search"] = search
        return await real_answer(*a, **kw)

    monkeypatch.setattr(answers, "answer", answer)
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "test-key")

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await s.start(spoken, user=True, stt_ms=5)
            return await _events(ws)

    seen = asyncio.run(go())
    assert any(e["type"] == "say" for e in seen)
    assert len(provider.calls) == 1  # a listed weather question skips the router
    for call in provider.calls:
        for m in call["messages"]:
            assert "PRIVATE_ASIDE" not in m.content
    # The search query is rebuilt from the listed place (#216, #228): still
    # only the request clause, never the aside.
    assert queries == ["weather London"]


@pytest.mark.parametrize(
    "clause,query",
    [
        ("What's the weather in London?", "weather London"),
        ("what is the weather like in New York tomorrow", "weather New York tomorrow"),
        ("Will it rain in Madrid tomorrow?", "weather Madrid tomorrow"),
        ("¿Qué tiempo hace en Madrid mañana?", "tiempo Madrid mañana"),
        ("¿Va a llover en Sevilla hoy?", "tiempo Sevilla hoy"),
        # Anything else waits for the router (Codex review of #228).
        ("What does the selected email say?", None),
        ("What does the selected email say about the weather?", None),
        ("¿Cuánto tiempo queda para la cita médica de Ana?", None),
        ("what is the weather in the office", None),  # not a capitalised place
        ("qué tiempo hace en San Sebastián", "tiempo San Sebastián"),
        ("what's the weather in London this weekend", "weather London this weekend"),
        ("¿Qué tiempo hace en Madrid esta noche?", "tiempo Madrid esta noche"),
        ("what is the weather like in new york tomorrow", "weather New York tomorrow"),  # canonical name
        # Only listed public city names (Codex reviews of #228): people,
        # projects and anything appended wait for the router.
        ("What's the weather for Alice Smith?", None),
        ("What's the weather for Project Falcon?", None),
        ("What's the weather in London access code AB123?", None),
        ("¿Qué hay en el portapapeles?", None),
        ("What is inside /tmp/example/taxes.pdf?", None),
        ("¿Cuál es nuestra contraseña de correo?", None),
        ("what is the weather in my documents", None),
        ("what's the weather in London and open firefox", None),
        ("qué tiempo hace en Madrid y abre Spotify", None),
        ("what is the weather in 10 Downing Street", None),
        ("who won the last Formula One race?", None),
        ("how many centimetres are 12 inches", None),
        ("Open Firefox", None),
        ("The weather is nice.", None),
    ],
)
def test_only_weather_questions_are_searched_early_with_a_rebuilt_query(clause, query):
    assert answers.early_query(clause) == query


def _timed_search(results, delay=0.05, fail=None):
    calls = []

    async def search(query, key):
        calls.append(query)
        await asyncio.sleep(delay)
        if fail:
            raise fail
        return results

    return calls, search


def test_a_listed_weather_question_skips_the_router_and_searches_at_once():
    calls, search = _timed_search(WEATHER, delay=0.2)
    provider = FakeProvider(script=["12°C and cloudy.\n"], first_token_s=0.2)

    async def go():
        t = asyncio.get_running_loop().time()
        out = await answers.answer(
            "What's the weather in London?", provider, "k", today=TODAY, search=search, speculate=True
        )
        return out, asyncio.get_running_loop().time() - t

    out, took = run(go())
    assert calls == ["weather London"]  # one search, rebuilt from the place
    assert out.kind == "search" and out.text == "12°C and cloudy." and out.query == calls[0]
    # Search 0.2 s + answer 0.2 s; no router call before them.
    assert took < 0.5
    assert len(provider.calls) == 1
    assert provider.calls[0]["messages"][0].content.startswith("Answer the user's request")
    assert out.ms["route"] < 5


@pytest.mark.parametrize("reply", ["ACT\n", "ANSWER 30.48 cm.\n", "something odd\n"])
def test_anything_outside_the_grammar_is_routed_and_never_searched_early(reply):
    calls, search = _timed_search(WEATHER, delay=0.5)
    out = run(
        answers.answer(
            "what is the weather like in the office",
            FakeProvider(script=reply, first_token_s=0.05),
            "k",
            today=TODAY,
            search=search,
            speculate=True,
        )
    )
    assert calls == []
    assert (out is None) == (not reply.startswith("ANSWER"))


@pytest.mark.parametrize(
    "said, words",
    [
        ("Who won the last Formula 1 race?", "Who won the last Formula 1 race"),
        ("¿Cuánto es un euro en libras hoy?", "Cuánto es un euro en libras hoy"),
        (
            "what time does the Zara on Oxford Street close today",
            "what time does the Zara on Oxford Street close today",
        ),
        # Something to do, never a search before the router says so.
        ("open the weather app", None),
        ("search for flights to Madrid", None),
        ("play some music", None),
        # The screen, an earlier request or the person asking.
        ("what does this say?", None),
        ("what is on the screen?", None),
        ("when is my next meeting?", None),
        ("where did I save the report?", None),
        ("¿qué pone en la pantalla?", None),
        ('how do you say "good morning" in Spanish?', None),
        ("what is " + "very " * 40 + "long?", None),
        # Anything that could be a secret or an identifier.
        ("What is the verification code 123456 for?", None),
        ("What does the password reset link in the clipboard say?", None),
        ("what is the phone number of the dentist", None),
        ("which bank has sort code 40-47-84", None),
        ("¿cuál es la contraseña del wifi?", None),
    ],
)
def test_only_a_plain_question_is_searched_before_the_router_decides(said, words):
    assert answers.early_search(said) == words


def _routed(question, reply, search, **kw):
    provider = FakeProvider(script=[reply, "It was him.\n"], first_token_s=0.2)
    return provider, answers.answer(
        question, provider, "k", today=TODAY, search=search, speculate=True, early_questions=True, **kw
    )


def test_a_plain_question_is_searched_while_the_router_decides():
    """Router 0.2 s and search 0.2 s overlap: the answer model starts at
    about 0.2 s, not 0.4 s. The results searched in the user's words are
    used; the router's query is kept as the question for follow-ups."""
    calls, search = _timed_search(WEATHER, delay=0.2)

    async def go():
        t0 = asyncio.get_running_loop().time()
        _, coro = _routed("Who won the last Formula 1 race?", "SEARCH last Formula 1 race winner\n", search)
        out = await coro
        return out, asyncio.get_running_loop().time() - t0

    out, took = run(go())
    assert calls == ["Who won the last Formula 1 race"]  # one search, started before the route
    assert out.kind == "search" and out.text == "It was him." and out.query == "last Formula 1 race winner"
    assert out.ms["search"] < 100  # only the wait left after routing
    assert took < 0.75  # 0.2 (both) + 0.2 + answer 0.2, never 0.2 + 0.2 + ...


@pytest.mark.parametrize("reply", ["ANSWER 391.\n", "ACT\n", "SHOP black coat\n"])
def test_an_early_search_the_route_did_not_need_is_dropped_unread(reply):
    done = []

    async def search(query, key):
        try:
            await asyncio.sleep(1)
            done.append(query)
        except asyncio.CancelledError:
            done.append("cancelled")
            raise
        return WEATHER

    _, coro = _routed("What is 17 times 23?", reply, search)
    out = run(coro)
    assert done == ["cancelled"]
    assert (out.kind if out else None) == {"ANSWER": "answer", "ACT": None, "SHOP": "shop"}[reply.split()[0]]


@pytest.mark.parametrize("fail", [None, web.SearchError("Brave Search: HTTP 503")])
def test_an_early_search_that_fails_or_finds_nothing_falls_back_to_the_routers_query(fail):
    calls = []

    async def search(query, key):
        calls.append(query)
        if len(calls) == 1:
            if fail:
                raise fail
            return []
        return WEATHER

    _, coro = _routed("Who won the last Formula 1 race?", "SEARCH last Formula 1 race winner\n", search)
    out = run(coro)
    assert calls == ["Who won the last Formula 1 race", "last Formula 1 race winner"]
    assert out.text == "It was him."


def test_a_router_failure_reads_no_early_search():
    done = []

    async def search(query, key):
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            done.append("cancelled")
            raise

    class Broken:
        async def stream(self, *a, **k):
            await asyncio.sleep(0.05)
            raise RuntimeError("HTTP 500")
            yield ""

    with pytest.raises(answers.RouteError):
        run(
            answers.answer(
                "Who won the last Formula 1 race?", Broken(), "k", today=TODAY, search=search, early_questions=True
            )
        )
    assert done == ["cancelled"]


@pytest.mark.parametrize(
    "said",
    [
        "What is the verification code 123456 for?",
        "What does the password reset link in the clipboard say?",
        "Translate Acme acquisition postponed until Friday into Spanish",
        "How do you say the merger is off in French?",
        "Traduce la reunión se cancela al inglés",
        "¿Cómo se dice despido en inglés?",
    ],
)
@pytest.mark.parametrize("reply", ["ANSWER I can't tell.\n", "ACT\n", "SEARCH something\n"])
def test_a_sensitive_question_is_never_searched_before_the_route(said, reply):
    calls, search = _timed_search(WEATHER, delay=0.01)
    _, coro = _routed(said, reply, search)
    run(coro)
    assert calls == (["something"] if reply.startswith("SEARCH") else [])


@pytest.mark.parametrize("how", ["stop", "deadline"])
def test_a_stop_or_the_deadline_during_the_early_search_searches_nothing_more(how):
    """Router says SEARCH at 0.1 s while the early search is still out. A
    Stop, or the answer deadline, in that wait ends the request: the caller
    is told, and the router's own query is never searched as a fallback."""
    calls = []

    async def search(query, key):
        calls.append(query)
        await asyncio.sleep(5)
        return WEATHER

    async def go():
        provider = FakeProvider(script=["SEARCH last Formula 1 race winner\n", "It was him.\n"], first_token_s=0.1)
        job = asyncio.create_task(
            answers.answer(
                "Who won the last Formula 1 race?",
                provider,
                "k",
                today=TODAY,
                search=search,
                early_questions=True,
                answer_timeout_s=0.3 if how == "deadline" else 6.0,
            )
        )
        if how == "stop":
            await asyncio.sleep(0.3)
            job.cancel()
        with pytest.raises(asyncio.CancelledError if how == "stop" else web.SearchError):
            await job

    run(go())
    assert calls == ["Who won the last Formula 1 race"]


def test_the_setting_is_off_unless_the_user_turns_it_on():
    assert Config().answers_early_search is False


def test_with_the_setting_off_nothing_is_searched_before_the_route():
    calls, search = _timed_search(WEATHER, delay=0.01)
    provider = FakeProvider(script=["ANSWER 391.\n"], first_token_s=0.05)
    out = run(answers.answer("What is 17 times 23?", provider, "k", today=TODAY, search=search, speculate=True))
    assert calls == [] and out.kind == "answer"


def test_a_router_failure_searches_nothing():
    calls, search = _timed_search(WEATHER, delay=0.5)

    class Broken:
        async def stream(self, *a, **k):
            raise RuntimeError("HTTP 500")
            yield ""

    with pytest.raises(answers.RouteError):
        run(answers.answer("What's on in Leeds?", Broken(), "k", today=TODAY, search=search, speculate=True))
    assert calls == []


def test_no_early_search_without_speculate_a_key_or_an_information_question():
    for request, key, speculate in (
        ("What's the weather in Leeds?", "k", False),
        ("What's the weather in Leeds?", None, True),
        ("open Firefox", "k", True),
    ):
        calls, search = _timed_search(WEATHER)
        try:
            run(
                answers.answer(
                    request, FakeProvider(script="ACT\n"), key, today=TODAY, search=search, speculate=speculate
                )
            )
        except web.SearchError:
            pass
        assert calls == []


def test_empty_or_failed_early_searches_stand_without_a_second_try():
    calls, search = _timed_search([])
    provider = FakeProvider(script=["Cloudy.\n"])
    out = run(
        answers.answer("What's the weather in London?", provider, "k", today=TODAY, search=search, speculate=True)
    )
    assert calls == ["weather London"] and out.kind == "search" and "No web results" in out.text
    assert provider.calls == []  # no model call for nothing

    calls, search = _timed_search(WEATHER, fail=web.SearchError("Brave Search: HTTP 429"))
    with pytest.raises(web.SearchError, match="429"):
        run(
            answers.answer(
                "What's the weather in Leeds?",
                FakeProvider(script="x\n"),
                "k",
                today=TODAY,
                search=search,
                speculate=True,
            )
        )
    assert len(calls) == 1  # no second quota hit for the same failure

    calls, search = _timed_search(WEATHER, delay=1.0)
    with pytest.raises(web.SearchError, match="in time"):
        run(
            answers.answer(
                "What's the weather in Leeds?",
                FakeProvider(script="x\n"),
                "k",
                today=TODAY,
                search=search,
                speculate=True,
                answer_timeout_s=0.1,
            )
        )
    assert len(calls) == 1


def test_a_spoken_aside_stays_out_of_the_planner_fallback_and_unclear_speech_sends_nothing(monkeypatch):
    import freefall.server.session as session_mod

    router = FakeProvider(script="ACT\n")
    planned, providers = [], []
    real = session_mod.get_provider

    def get_provider(spec, cfg):
        p = router if spec == "fake:router" else real(spec, cfg)
        providers.append(p)
        return p

    monkeypatch.setattr(session_mod, "get_provider", get_provider)

    async def go(text):
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            original = s.plan

            async def plan(b, t, budget=None, request=None):
                planned.append(request)
                return await original(b, t, budget=budget, request=request)

            s.plan = plan
            await s.start(text, user=True, stt_ms=5)
            return await _events(ws)

    asyncio.run(go("PRIVATE_ASIDE. Summarize this page please."))
    assert planned == ["Summarize this page please."]
    sent = [str(m.content) for p in providers for c in getattr(p, "calls", []) for m in c["messages"]]
    assert sent and [m for m in sent if "PRIVATE_ASIDE" in m] == []
    for unclear in (
        "PRIVATE_ASIDE. ANOTHER_ASIDE.",
        "My appointment with PRIVATE_ASIDE is on Tuesday.",
        "Open the calculator PRIVATE_ASIDE. Cancel that.",
        "Open the calculator PRIVATE_ASIDE, cancel that.",
        "Open the calculator PRIVATE_ASIDE. Don\u2019t do that.",
    ):
        router.calls.clear()
        providers.clear()
        seen = asyncio.run(go(unclear))
        assert [c for p in providers for c in getattr(p, "calls", [])] == []
        assert planned == ["Summarize this page please."]
        errors = [e["data"] for e in seen if e["type"] == "error"]
        assert errors and errors[0]["code"] == "unclear"
        assert all("PRIVATE_ASIDE" not in str(e["data"]) for e in seen if e["type"] == "task.updated")


def test_a_task_refused_as_unclear_cannot_be_reactivated(monkeypatch):
    import freefall.server.session as session_mod

    providers = []
    real = session_mod.get_provider

    def get_provider(spec, cfg):
        p = real(spec, cfg)
        providers.append(p)
        return p

    monkeypatch.setattr(session_mod, "get_provider", get_provider)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await s.start("PRIVATE_ASIDE. ANOTHER_ASIDE.", user=True, stt_ms=5)
            await _events(ws)
            (task,) = s.tasks.list()
            assert "PRIVATE_ASIDE" not in task.title
            with pytest.raises(ValueError, match="unclear"):
                await s.receive(json.dumps({"type": "task.activate", "data": {"task_id": task.id}}))
            assert s.tasks.get(task.id).title == session_mod.UNCLEAR_TITLE

    asyncio.run(go())
    assert [c for p in providers for c in getattr(p, "calls", [])] == []


def test_a_broken_answer_model_still_keeps_spoken_asides_from_the_planner(monkeypatch):
    import freefall.server.session as session_mod

    planned, providers = [], []
    real = session_mod.get_provider

    def get_provider(spec, cfg):
        if spec == "fake:router":
            raise ValueError("no answer model")
        p = real(spec, cfg)
        providers.append(p)
        return p

    monkeypatch.setattr(session_mod, "get_provider", get_provider)

    async def go(text):
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            original = s.plan

            async def plan(b, t, budget=None, request=None):
                planned.append(request)
                return await original(b, t, budget=budget, request=request)

            s.plan = plan
            await s.start(text, user=True, stt_ms=5)
            return await _events(ws)

    seen = asyncio.run(go("PRIVATE_ASIDE. Summarize this page please."))
    assert planned == ["Summarize this page please."]
    sent = [str(m.content) for p in providers for c in getattr(p, "calls", []) for m in c["messages"]]
    assert sent and [m for m in sent if "PRIVATE_ASIDE" in m] == []
    assert all("PRIVATE_ASIDE" not in str(e["data"]) for e in seen if e["type"] == "task.updated")
    providers.clear()
    seen = asyncio.run(go("PRIVATE_ASIDE. ANOTHER_ASIDE."))
    assert planned == ["Summarize this page please."]
    assert [c for p in providers for c in getattr(p, "calls", [])] == []
    errors = [e["data"] for e in seen if e["type"] == "error"]
    assert errors and errors[0]["code"] == "unclear"


SUMMARY = "Grey all afternoon, around twelve degrees."  # in no snippet or title


def _stage_session_answer(monkeypatch, connect_window, fake_answer=None):
    """A launch-tied session answers through a real stage hub, with or without
    a stage window on the socket. Returns the session events, the stage's
    lines and the lines a window that connects afterwards gets on replay."""
    from freefall.server.stage import StageHub

    from test_stage import TOKEN, _next, _stage

    async def summary(request, provider, key, **kw):
        return answers.Outcome("search", SUMMARY, "weather London", WEATHER, {"route": 1.0})

    monkeypatch.setattr(answers, "answer", fake_answer or summary)

    async def read_all(reader):
        lines = []
        try:
            while True:
                lines.append(await _next(reader, timeout=0.3))
        except asyncio.TimeoutError:
            return lines

    async def go():
        stage = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await stage.serve(path):
                window = None
                if connect_window:
                    window = await _stage(path)
                    assert (await _next(window[0]))["type"] == "ready"
                cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
                async with _session(cfg, "dry-run") as (ws, s):
                    s.stage = stage  # as if the handshake carried this launch's token
                    await _send(ws, "input.text.append", text="what's the weather in London")
                    seen = await _events(ws)
                shown = await read_all(window[0]) if window else []
                late = await _stage(path)
                replay = await read_all(late[0])
                for _, w in [p for p in (window, late) if p]:
                    w.close()
                return seen, shown, replay

    seen, shown, replay = asyncio.run(go())
    # Every request first shows its "working" card, which the result then
    # replaces under the same id. The tests of the result read what follows
    # it; the working card has its own tests (EVERYTHING_SHOWN).
    EVERYTHING_SHOWN[:] = shown
    return seen, [m for m in shown if not _is_working(m)], replay


EVERYTHING_SHOWN: list = []


def _is_working(m) -> bool:
    return m.get("type") == "card" and m.get("data", {}).get("variant") == "working"


def test_a_launch_tied_session_shows_the_answer_as_a_card_not_a_say_line(monkeypatch):
    seen, shown, _ = _stage_session_answer(monkeypatch, connect_window=True)
    assert [e for e in seen if e["type"] == "say"] == []  # no notification as well
    (card,) = shown  # no partial text given: one card, as before
    assert card["kind"] == "answer" and card["title"] == "what's the weather in London"
    # The answer itself is on the card, not only the sources it came from.
    assert card["data"]["text"] == SUMMARY and card["data"]["sources"]
    assert all(SUMMARY not in r.snippet and SUMMARY not in r.title for r in WEATHER)
    assert seen[-1]["data"]["state"] == "done"


def test_with_no_stage_window_connected_the_answer_falls_back_to_say_and_never_replays(monkeypatch):
    seen, shown, replay = _stage_session_answer(monkeypatch, connect_window=False)
    assert [e["data"]["text"] for e in seen if e["type"] == "say"] == [SUMMARY]
    # A window that connects later does not get the same answer again as a card.
    assert replay == [{"type": "ready", "v": 1}]


def test_answer_cards_validate_against_the_stage_schema():
    from jsonschema import Draft202012Validator

    from freefall.server.cards import answer_card
    from freefall.server.stage import card_message

    spec = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "stage.v1.json").read_text())
    v = Draft202012Validator(spec)
    long = answers.Outcome("answer", "x" * 5000, "", [web.Result("t" * 500, "https://a.example/x", "s" * 900)] * 9)
    for out in (
        answers.Outcome("search", "12°C", "weather London", WEATHER),
        answers.Outcome("answer", "30.48 cm"),
        answers.Outcome("search", "No web results.", "zzz", []),
        long,
    ):
        msg = card_message(answer_card("q" * 400, out))
        assert not list(v.iter_errors(msg))
        assert len(msg["title"]) <= 200 and len(msg["data"]["text"]) <= 1200
    assert len(answer_card("q", long)["data"]["sources"]) == 5
    bad = answers.Outcome("answer", "x", "", [web.Result("t", "javascript:alert(1)", "")])
    assert answer_card("q", bad)["data"]["sources"] == []


def _frame_at(t, seq):
    from test_firstrun import HEADER

    return HEADER.pack(1, t, seq) + _frame()[HEADER.size :]


def _masked_plan(monkeypatch, late_frame_only=False, capabilities=("answers.disclosed", "capture.after_ts")):
    """An action request goes to the planner while a confirming stage window
    shows two earlier answers. Returns the session events and what the
    planner's frame choice saw: hub cards, the boundary, the frames kept and
    what the window received."""
    from freefall.server.cards import answer_card
    from freefall.server.stage import StageHub

    from test_stage import TOKEN, _answer_masks, _stage

    async def fake_answer(*a, **kw):
        return None  # an action: goes to the planner

    monkeypatch.setattr(answers, "answer", fake_answer)
    monkeypatch.setattr(StageHub, "masked", _short_mask(StageHub.masked))
    monkeypatch.setattr("freefall.server.session.STAGE_FRAME_TIMEOUT_S", 0.5)
    order = []

    async def go():
        stage = StageHub(TOKEN)
        owner = object()
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await stage.serve(path):
                # One answer card (the stage keeps only the latest) and an info card.
                rail = answer_card("earlier", answers.Outcome("answer", "SECRET-RAIL-7f3"), cid="c_rail")
                await stage.publish(dict(rail, kind="info", data={"text": "SECRET-RAIL-7f3"}), owner=owner)
                out = answers.Outcome("answer", "SECRET-FOCUS-9b1")
                await stage.publish(answer_card("earlier", out, cid="c_focus"), owner=owner)
                reader, writer = await _stage(path)
                window = []
                confirming = asyncio.create_task(_answer_masks(reader, writer, window))
                await asyncio.sleep(0.05)
                cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
                try:
                    async with _session(cfg, "dry-run", capabilities=capabilities) as (ws, s):
                        s.stage_view = stage  # not a publisher: the hub is only there to mask
                        real_fresh = s.fresh

                        async def fresh():
                            boundary = s.capture_after
                            # A frame grabbed before the boundary but delivered after it.
                            await ws.send(_frame_at(s.clock.now(), seq=2))
                            await _send(ws, "media.frame.meta", seq=2, after_brain_ts=boundary - 0.001)
                            if not late_frame_only:
                                await ws.send(_frame_at(s.clock.now(), seq=3))
                                await _send(ws, "media.frame.meta", seq=3, after_brain_ts=boundary)
                            await real_fresh()
                            kept = [f.seq for f in s.ring.latest(99)]
                            order.append((dict(stage.cards), boundary, kept, list(window)))

                        s.fresh = fresh
                        await _send(ws, "input.text.append", text="show me a dry run")
                        return await _events(ws, until=("done", "stopped", "failed"))
                finally:
                    confirming.cancel()
                    writer.close()

    return asyncio.run(go()), order


def test_stage_cards_are_taken_down_before_the_planner_captures_the_screen(monkeypatch):
    """An answer left on the stage must not reach a hosted planner's frame
    (ADR 0003): the stage is masked and confirms, and only a frame whose grab
    started after a brain event past that point is used. Sessions that do not
    publish are masked too."""
    seen, order = _masked_plan(monkeypatch)
    assert any(e["type"] == "computer.commands" for e in seen)
    ((cards, boundary, kept, window),) = order
    assert set(cards) == {"c_rail", "c_focus"}  # kept in the hub, not on screen
    assert window[-1]["type"] == "mask"  # the last thing the window got: hide, and it confirmed
    assert boundary is not None and kept == [3]  # the late pre-boundary frame and older ones are gone


def test_a_frame_grabbed_before_the_cards_were_hidden_never_reaches_the_planner(monkeypatch):
    seen, order = _masked_plan(monkeypatch, late_frame_only=True)
    assert order == [] and not any(e["type"] == "computer.commands" for e in seen)
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["stage"]
    # The window did hide its cards: the message names the missing frame.
    (msg,) = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert msg.startswith("No new screen frame arrived")


def test_a_client_without_acquisition_stamps_cannot_be_captured_while_cards_hide(monkeypatch):
    seen, order = _masked_plan(monkeypatch, capabilities=("answers.disclosed",))
    assert order == [] and not any(e["type"] == "computer.commands" for e in seen)
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["stage"]
    # The window confirmed; the client is what cannot prove freshness.
    (msg,) = [e["data"]["message"] for e in seen if e["type"] == "error"]
    assert "screen client" in msg and "cards window did not" not in msg


def test_without_the_stage_confirming_it_hid_its_cards_the_planner_never_captures(monkeypatch):
    """A stage window that is connected but does not confirm the mask keeps
    capture off: the request fails with a clear error and nothing is planned."""
    from freefall.server.stage import StageHub

    from test_stage import TOKEN, _next, _stage

    async def fake_answer(*a, **kw):
        return None  # an action: would go to the planner

    monkeypatch.setattr(answers, "answer", fake_answer)
    monkeypatch.setattr(StageHub, "masked", _short_mask(StageHub.masked))

    async def go():
        stage = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await stage.serve(path):
                reader, writer = await _stage(path)  # never answers "masked"
                assert (await _next(reader))["type"] == "ready"
                await asyncio.sleep(0.05)
                cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
                try:
                    async with _session(cfg, "dry-run") as (ws, s):
                        s.stage_view = stage
                        await _send(ws, "input.text.append", text="show me a dry run")
                        return await _events(ws, until=("done", "stopped", "failed"))
                finally:
                    writer.close()

    seen = asyncio.run(go())
    assert not any(e["type"] == "computer.commands" for e in seen)
    errors = [e["data"] for e in seen if e["type"] == "error"]
    assert errors and errors[0]["code"] == "stage"
    assert errors[0]["message"].startswith("The cards window did not hide its cards")


def _short_mask(masked):
    def short(self, timeout=None):
        return masked(self, timeout=0.2)

    return short


def test_answer_reports_the_results_then_the_growing_answer_before_it_returns():
    provider = FakeProvider(script=["SEARCH weather London\n", "Grey all afternoon, about twelve degrees."], chunk=6)
    seen = []

    async def search(q, key):
        return WEATHER

    out = asyncio.run(
        answers.answer(
            "what's the weather in London",
            provider,
            "key",
            today="Wednesday",
            search=search,
            partial=lambda text, results: seen.append((text, results)),
        )
    )
    assert out.text == "Grey all afternoon, about twelve degrees."
    assert seen[0] == ("", WEATHER)  # a loading card as soon as the results are in
    texts = [text for text, _ in seen[1:]]
    assert texts[0] and texts[-1] == out.text
    assert all(b.startswith(a) for a, b in zip(texts, texts[1:]))  # only ever grows
    assert all(r is WEATHER for _, r in seen)
    assert 0 <= out.ms["first_text"] <= out.ms["answer"]


def test_without_a_partial_callback_answer_is_unchanged():
    provider = FakeProvider(script=["SEARCH weather London\n", "Cloudy.\n"])

    async def search(q, key):
        return WEATHER

    out = asyncio.run(answers.answer("weather in London?", provider, "key", today="x", search=search))
    assert out.text == "Cloudy." and "first_text" not in out.ms


@pytest.mark.parametrize(
    "said,clause",
    [
        (
            "Okay so, um, I was wondering what's the weather in Lisbon because we might go out.",
            "Okay so, um, I was wondering what's the weather in Lisbon because we might go out.",
        ),
        ("I wonder how tall the Eiffel Tower is.", "I wonder how tall the Eiffel Tower is."),
        (
            "It was a long day. I was just wondering if it will rain in Paris.",
            "I was just wondering if it will rain in Paris.",
        ),
        # Wondering that asks nothing stays chatter.
        ("I wonder why he said that.", None),
        ("I was wondering about that jacket.", None),
        ("Yeah, I wonder.", None),
        # Codex on #536: an unfinished one asks nothing.
        ("I wonder if", None),
        ("I was wondering whether.", None),
        ("I wonder what.", None),
    ],
)
def test_a_question_asked_sideways_is_a_request(said, clause):
    assert answers.spoken_clause(said) == clause


def test_a_request_inside_a_weather_questions_reason_is_not_run():
    """Bot review on #536: "… because we might go out and play some music"
    was split, and the music played. Those words are the reason."""
    said = "What's the weather in Lisbon because we might go out and play some music."
    assert answers.spoken_requests(said) == [said]
    assert answers.weather_place(said) is None  # whole to the router, no forecast guessed
    # The split that was meant (#433) still works.
    assert answers.spoken_requests("What's the weather in London tomorrow and play some music?") == [
        "What's the weather in London tomorrow",
        "play some music?",
    ]


@pytest.mark.parametrize(
    "said",
    [
        "I was wondering how to pause and open Firefox.",
        "I wonder what happens if I close this and then delete it.",
        "I was just wondering who sang that, and when.",
    ],
)
def test_a_sideways_question_is_never_split_into_requests(said):
    """Bot review on #536: "…how to pause" and "open Firefox" were run as
    two requests. A question is one question, however it is asked."""
    assert answers.spoken_requests(said) == [said]


@pytest.mark.parametrize(
    "said",
    [
        "what's the weather in Lisbon because we might go out, actually make that Paris",
        "what's the weather in Lisbon because we might go out, please play some jazz",
        "qué tiempo hace en Madrid porque quiero salir, pon música",
        "what's the weather in London because we might go out wait make that Paris",
        "qué tiempo hace en Madrid porque quiero salir no en Barcelona",
    ],
)
def test_a_weather_question_with_more_after_its_reason_is_neither_forecast_nor_searched_early(said):
    clause = answers.spoken_clause(said) or said
    assert answers.weather_place(clause) is None and answers.early_query(clause) is None


def test_the_sideways_weather_question_becomes_a_forecast_and_its_web_query_has_only_the_city():
    said = "Okay so, um, I was wondering what's the weather in Lisbon this weekend because we might go out."
    assert answers.weather_place(answers.spoken_clause(said)) is None  # the weekend is not on the forecast card
    assert answers.early_query(answers.spoken_clause(said)) == "weather Lisbon this weekend"  # none of his other words


def test_a_direct_answer_is_reported_as_the_router_writes_it():
    """17 Dec, installed app: a two-sentence answer showed only Working
    for 2.6 s, then all of it at once. It is the router's own line."""
    text = "A jet engine draws air in, compresses it, burns fuel in it and pushes the hot gas out the back."
    provider = FakeProvider(script=[f"ANSWER {text}\n"], chunk=7)
    seen = []
    out = asyncio.run(
        answers.answer(
            "how does a jet engine work",
            provider,
            None,
            today="Wednesday",
            partial=lambda text, results: seen.append((text, results)),
        )
    )
    assert (out.kind, out.text) == ("answer", text)
    texts = [t for t, _ in seen]
    assert len(texts) > 3 and texts[-1] == text and all(r == [] for _, r in seen)
    assert all(t and not t.upper().startswith("ANSWER") for t in texts)  # never the route word, never empty
    assert all(b.startswith(a) for a, b in zip(texts, texts[1:]))
    assert 0 <= out.ms["first_text"] <= out.ms["route"]


@pytest.mark.parametrize("line", ["ACT\n", "SHOP black jacket on Zara\n", "ANSWERS are not a route\n", "answer\n"])
def test_no_other_route_line_is_ever_shown_while_it_is_written(line):
    provider = FakeProvider(script=[line], chunk=3)
    seen = []
    out = asyncio.run(
        answers.answer("open the calculator", provider, None, today="x", partial=lambda *a: seen.append(a))
    )
    assert seen == [] and (out is None or out.kind == "shop")
    assert out is None or "first_text" not in out.ms


def test_an_answer_begun_by_a_failed_router_try_does_not_stay_when_the_second_try_plans(monkeypatch):
    """The first try writes "ANSWER Half" and fails; the second says ACT.
    The half answer leaves the stage before anything is planned."""

    from freefall.server import session as session_mod

    async def fake_answer(request, provider, key, partial=None, **kw):
        partial("Half an", [])
        await asyncio.sleep(0.2)
        return None

    planned = []

    async def plan(self, b, t, **kw):
        # What the stage holds when planning begins.
        planned.append(self.stage is not None and bool(self.stage.cards))
        return await self._answer_finished(t)

    monkeypatch.setattr(session_mod.Session, "plan", plan)
    seen, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    assert planned == [False]
    kinds = [m["type"] for m in shown]
    assert kinds[:2] == ["card", "dismiss"] and shown[0]["data"]["text"] == "Half an"
    assert shown[1]["id"] == shown[0]["id"]
    assert not any(m.get("type") == "card" and m["data"].get("text") == "Half an" for m in replay)


def test_a_forecast_that_fails_still_streams_its_web_answer(monkeypatch):
    """Codex on #527: the clean-up for a half answer closed the unused
    stream of a weather route, so the web fallback showed only its end."""
    from freefall.server import session as session_mod

    calls = []

    async def fake_answer(request, provider, key, partial=None, weather=True, **kw):
        calls.append(weather)
        if weather:
            return answers.Outcome("weather", "", "London", ms={"route": 1.0})
        partial("Grey all", WEATHER)
        await asyncio.sleep(0.2)
        return answers.Outcome("search", SUMMARY, "weather London", WEATHER, {"route": 1.0})

    async def no_forecast(self, t, out):
        return False

    monkeypatch.setattr(session_mod.Session, "_weather", no_forecast)
    seen, shown, _ = _stage_session_answer(monkeypatch, True, fake_answer)
    texts = [m["data"]["text"] for m in shown if m.get("type") == "card"]
    assert calls == [True, False] and texts == ["Grey all", SUMMARY]


def test_the_first_text_time_belongs_to_the_route_that_answered():
    """Codex on #527: a first router try wrote "ANSWER partial" and failed;
    the search that followed reported that try's time as its own."""

    class Flaky:
        name, model = "fake", "router"

        def __init__(self):
            self.calls = 0

        async def stream(self, *a, **k):
            self.calls += 1
            if self.calls == 1:
                yield "ANSWER partial"
                raise RuntimeError("stream broke")
            if self.calls == 2:
                yield "SEARCH weather London"
                return
            await asyncio.sleep(0.1)
            yield "Cloudy."

    async def search(q, key):
        return WEATHER

    seen = []
    out = asyncio.run(
        answers.answer(
            "is it cloudy in London", Flaky(), "key", today="x", search=search, partial=lambda *a: seen.append(a)
        )
    )
    assert out.kind == "search" and out.text == "Cloudy."
    assert seen[0] == ("partial", []) and seen[1] == ("", WEATHER)
    assert out.ms["first_text"] >= 90  # the web answer's own first token


def test_a_second_router_try_that_answers_reports_its_own_first_text():
    """Codex on #527: "ANSWER I", an error, then "ANSWER Second" 100 ms
    later reported the failed try's time."""

    class Flaky:
        name, model = "fake", "router"
        calls = 0

        async def stream(self, *a, **k):
            self.calls += 1
            if self.calls == 1:
                yield "ANSWER I"
                raise RuntimeError("stream broke")
            await asyncio.sleep(0.1)
            yield "ANSWER Second"

    seen = []
    out = asyncio.run(answers.answer("say something", Flaky(), None, today="x", partial=lambda *a: seen.append(a[0])))
    assert out.text == "Second" and seen == ["I", "Second"]
    assert 90 <= out.ms["first_text"] <= out.ms["route"]


def _streaming(steps, final=SUMMARY, fail=None):
    async def fake_answer(request, provider, key, partial=None, **kw):
        for text in steps:
            partial(text, WEATHER)
            await asyncio.sleep(0.2)  # longer than the update gap: each one is shown
        if fail:
            raise fail
        return answers.Outcome("search", final, "weather London", WEATHER, {"route": 1.0})

    return fake_answer


def test_the_answer_streams_into_one_card_that_the_final_answer_replaces(monkeypatch):
    seen, shown, replay = _stage_session_answer(monkeypatch, True, _streaming(["", "Grey all", "Grey all afternoon,"]))
    assert [e for e in seen if e["type"] == "say"] == []
    cards = [m for m in shown if m["type"] == "card"]
    assert len({c["id"] for c in cards}) == 1, "every update and the final answer use the same card"
    assert [c["state"] for c in cards] == ["pending", "ready", "ready", "ready"]
    assert [c["data"].get("text") for c in cards[1:]] == ["Grey all", "Grey all afternoon,", SUMMARY]
    assert all(c["data"]["sources"] for c in cards)
    assert not [m for m in shown if m["type"] == "dismiss"]
    assert [m["data"]["text"] for m in replay if m.get("type") == "card"] == [SUMMARY]
    assert seen[-1]["data"]["state"] == "done"


def test_a_failed_answer_takes_its_half_written_card_down(monkeypatch):
    seen, shown, replay = _stage_session_answer(
        monkeypatch, True, _streaming(["", "Grey all"], fail=web.SearchError("Brave Search did not answer in time"))
    )
    cards = [m for m in shown if m["type"] == "card"]
    # The half-written answer comes down; the failure shows as a notice card
    # instead of a notification (#410).
    answer, notice = cards[0], cards[-1]
    assert answer["kind"] == "answer" and {"type": "dismiss", "id": answer["id"]} in shown
    assert (notice["kind"], notice["state"]) == ("status", "error")
    assert notice["title"] == "Web search failed" and notice["data"]["text"] == "Try again later."
    assert not [e for e in seen if e["type"] == "error"]
    assert [m["kind"] for m in replay if m.get("type") == "card"] == ["status"]


def test_with_no_stage_window_a_streamed_answer_is_one_say_line(monkeypatch):
    seen, shown, replay = _stage_session_answer(monkeypatch, False, _streaming(["", "Grey all"]))
    assert [e["data"]["text"] for e in seen if e["type"] == "say"] == [SUMMARY]
    assert replay == [{"type": "ready", "v": 1}]


class _FakeStageSession:
    """Just what AnswerStream uses: a stage with cards, _showing() and show_card()."""

    def __init__(self, block=None):
        self.stage = type("Hub", (), {})()
        self.stage.cards = {}
        self.stage.closed = []
        self.stage.was_closed = lambda cid: cid in self.stage.closed
        self.block = block
        self.published = []

    @asynccontextmanager
    async def _showing(self):
        if self.block is not None:
            await self.block.wait()  # another session holds the stage masked
        yield True

    async def show_card(self, card, *, keep_undelivered=True, replace_only=False):
        if replace_only and card["id"] not in self.stage.cards:
            return False
        self.stage.cards[card["id"]] = card
        self.published.append(card)
        return True


def test_closing_a_stream_never_waits_for_another_sessions_screen_capture():
    from freefall.server.answer_stream import AnswerStream

    async def go():
        s = _FakeStageSession(block=asyncio.Event())  # never released
        stream = AnswerStream(s, "weather in London")
        stream.update("", WEATHER)
        await asyncio.sleep(0.05)  # the update is waiting to go on screen
        async with asyncio.timeout(1):
            await stream.close()
        return s, stream

    s, stream = asyncio.run(go())
    assert s.published == [] and not stream.shown


def test_a_closed_stream_is_not_brought_back_by_later_updates():
    from freefall.server.answer_stream import AnswerStream

    async def go():
        s = _FakeStageSession()
        stream = AnswerStream(s, "weather in London", gap_s=0.01)
        stream.update("", WEATHER)
        await asyncio.sleep(0.05)
        assert stream.shown and not stream.dismissed()
        del s.stage.cards[stream.cid]  # the user pressed Dismiss
        s.stage.closed.append(stream.cid)
        stream.update("Grey all", WEATHER)
        await asyncio.sleep(0.05)
        await stream.close()
        return s, stream

    s, stream = asyncio.run(go())
    assert [c["state"] for c in s.published] == ["pending"]
    assert stream.dismissed() and s.stage.cards == {}


def test_replace_only_never_brings_back_a_card_that_is_gone():
    from freefall.server.cards import answer_card
    from freefall.server.stage import StageHub

    async def go():
        hub = StageHub("tok")
        owner = object()
        out = answers.Outcome("search", "Grey.", "q", WEATHER)
        assert await hub.publish(answer_card("q", out, cid="c_x"), owner=owner, replace_only=True) == 0
        return hub

    assert "c_x" not in asyncio.run(go()).cards


def test_dismissing_a_streaming_answer_keeps_it_closed_with_no_notification(monkeypatch):
    async def fake_answer(request, provider, key, partial=None, **kw):
        stream = partial.__self__  # AnswerStream.update
        partial("", WEATHER)
        await asyncio.sleep(0.2)
        partial("Grey all", WEATHER)
        await asyncio.sleep(0.2)
        assert await stream.session.stage.action(stream.cid, "dismiss") is None  # the user closes it
        partial("Grey all afternoon,", WEATHER)
        await asyncio.sleep(0.2)
        return answers.Outcome("search", SUMMARY, "weather London", WEATHER, {"route": 1.0})

    seen, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    kinds = [(m["type"], m.get("state")) for m in shown]
    assert kinds == [("card", "pending"), ("card", "ready"), ("dismiss", None)], kinds
    assert [e for e in seen if e["type"] == "say"] == []  # no fallback notification either
    assert [m for m in replay if m.get("type") == "card"] == []
    assert seen[-1]["data"]["state"] == "done"


def test_a_stop_between_updates_takes_the_half_written_card_down(monkeypatch):
    async def fake_answer(request, provider, key, partial=None, **kw):
        stream = partial.__self__
        partial("", WEATHER)
        await asyncio.sleep(0.05)  # shown; now inside the gap between updates
        partial("Grey all", WEATHER)
        asyncio.get_running_loop().create_task(stream.session.stop())
        await asyncio.sleep(5)  # the provider is still writing when Stop lands
        return answers.Outcome("search", SUMMARY, "weather London", WEATHER, {"route": 1.0})

    seen, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    assert shown and shown[0]["type"] == "card"
    assert shown[-1] == {"type": "dismiss", "id": shown[0]["id"]}, shown
    assert [m for m in replay if m.get("type") == "card"] == []
    assert [e for e in seen if e["type"] == "say"] == []


def test_a_card_no_window_took_is_not_a_dismissal_so_the_answer_still_arrives():
    from freefall.server.answer_stream import AnswerStream

    async def go():
        s = _FakeStageSession()
        stream = AnswerStream(s, "weather in London", gap_s=0.01)
        stream.update("", WEATHER)
        await asyncio.sleep(0.05)
        del s.stage.cards[stream.cid]  # the window went away: dropped, not closed
        stream.update("Grey all", WEATHER)
        await asyncio.sleep(0.05)
        await stream.close()
        return stream

    stream = asyncio.run(go())
    assert stream.shown and not stream.dismissed()  # the session falls back to a say line


def test_an_empty_or_failed_answer_gets_one_retry_before_the_titles():
    calls, search = _timed_search(WEATHER, delay=0)

    class Flaky:
        def __init__(self, replies):
            self.replies = list(replies)

        async def stream(self, *a, **k):
            r = self.replies.pop(0)
            if isinstance(r, Exception):
                raise r
            yield r

    out = run(
        answers.answer(
            "What's the weather in London?", Flaky(["", "12°C."]), "k", today=TODAY, search=search, speculate=True
        )
    )
    assert out.text == "12°C." and out.failed == ["empty"]

    out = run(
        answers.answer(
            "What's the weather in London?",
            Flaky([RuntimeError("HTTP 500"), RuntimeError("HTTP 500")]),
            "k",
            today=TODAY,
            search=search,
            speculate=True,
        )
    )
    assert out.text.startswith("Top results") and _why(out) == ["RuntimeError(HTTP 500)"] * 2


def test_a_provider_error_names_its_status_in_the_log_line():
    from freefall.providers.base import ProviderError

    calls, search = _timed_search(WEATHER, delay=0)

    class Failing:
        async def stream(self, *a, **k):
            raise ProviderError("OpenAI Responses: HTTP 503")
            yield ""

    out = run(
        answers.answer("What's the weather in London?", Failing(), "k", today=TODAY, search=search, speculate=True)
    )
    assert _why(out) == ["ProviderError(HTTP 503)"] * 2


def test_a_provider_message_never_reaches_the_log():
    from freefall.providers.base import ProviderError

    calls, search = _timed_search(WEATHER, delay=0)

    class Echoing:
        async def stream(self, *a, **k):
            raise ProviderError("Service rejected sample-private-query")
            yield ""

    out = run(
        answers.answer("What's the weather in London?", Echoing(), "k", today=TODAY, search=search, speculate=True)
    )
    assert _why(out) == ["ProviderError", "ProviderError"]
    assert not any("sample-private-query" in f for f in out.failed)


def _why(out):
    """Failure categories without the elapsed-time suffix."""
    import re

    return [re.sub(r"@\d+ms$", "", f) for f in out.failed]


def test_a_failure_logs_its_code_when_and_whether_text_had_started():
    from freefall.providers.base import ProviderError

    calls, search = _timed_search(WEATHER, delay=0)

    class CutShort:
        def __init__(self):
            self.n = 0

        async def stream(self, *a, **k):
            self.n += 1
            if self.n == 1:
                yield "Heavy rain and"
                raise ProviderError(
                    "OpenAI Responses: response.incomplete", code="response.incomplete.max_output_tokens"
                )
            raise ProviderError("sample-private-query", code="Not an identifier: sample-private-query")
            yield ""

    out = run(
        answers.answer("What's the weather in London?", CutShort(), "k", today=TODAY, search=search, speculate=True)
    )
    first, second = out.failed
    assert first.startswith("ProviderError[response.incomplete.max_output_tokens]@") and first.endswith("ms+text")
    assert second.startswith("ProviderError[other]@") and second.endswith("ms")
    assert not any("sample-private-query" in f for f in out.failed)


def test_responses_stop_reasons_are_identifiers_only():
    from freefall.providers.openai_responses import _why as why

    incomplete = {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}}
    assert why("response.incomplete", incomplete) == "response.incomplete.max_output_tokens"
    failed = {"type": "response.failed", "response": {"error": {"code": "server_error", "message": "x"}}}
    assert why("response.failed", failed) == "response.failed.server_error"
    assert why("error", {"type": "error", "code": "rate_limit_exceeded", "message": "x"}) == "error.rate_limit_exceeded"
    assert why("error", {"type": "error", "message": "x"}) == "error"


def test_only_known_stop_reasons_reach_the_log():
    from freefall.providers.base import ProviderError

    key = "sk-" + "abcdefgh12345678" * 2
    assert ProviderError(key, code=key).code == "other"
    assert ProviderError("x", code="sample-private-query").code == "other"
    assert ProviderError("x", code="response.incomplete.sample-private-query").code == "response.incomplete.other"
    assert ProviderError("x", code="server_error").code == "server_error"
    assert ProviderError("x", code="response.incomplete.max_output_tokens").code == (
        "response.incomplete.max_output_tokens"
    )
    assert ProviderError("x").code is None


def test_a_code_on_any_other_exception_is_never_logged():
    from freefall.providers.base import ProviderError

    calls, search = _timed_search(WEATHER, delay=0)

    class Coded(Exception):
        code = "sample private query\nextra"

    class Leaky:
        def __init__(self):
            self.n = 0

        async def stream(self, *a, **k):
            self.n += 1
            if self.n == 1:
                raise Coded()
            raise ProviderError("x", code="sample-private-query")
            yield ""

    out = run(answers.answer("What's the weather in London?", Leaky(), "k", today=TODAY, search=search, speculate=True))
    assert _why(out) == ["Coded", "ProviderError[other]"]
    assert not any("sample" in f for f in out.failed)


def test_ignored_speech_keeps_the_card_and_a_real_request_clears_it(monkeypatch):
    """Background speech that is not a request must not take down the last
    card or its Undo (Codex review on #395); the next real request does."""
    from freefall.server.stage import StageHub

    from test_stage import TOKEN, Owner, card, undo_job

    async def fake_answer(request, provider, key, **kw):
        return answers.Outcome("answer", "Ada Lovelace wrote the first program.", ms={"route": 1.0})

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        hub = StageHub(TOKEN)
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            s.stage = hub
            await hub.publish(
                card("c_vol", kind="system", actions=[{"id": "undo", "label": "Undo"}]),
                owner=Owner(),
                undo=undo_job([]),
            )
            await s.start("That was nice.", user=True, stt_ms=5)
            await s.job
            kept = "c_vol" in hub.cards and "undo" in hub.cards["c_vol"].offered
            await s.start("Who is Ada Lovelace?", user=True, stt_ms=5)
            await s.job
            return kept, "c_vol" in hub.cards

    assert asyncio.run(go()) == (True, False)


@pytest.mark.parametrize("text", ["scroll down", "Who is Ada Lovelace?"])
def test_stop_before_the_first_step_leaves_no_unawaited_coroutine(text, recwarn):
    import gc

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await s.start(text, user=True)
            await s.stop()

    asyncio.run(go())
    gc.collect()
    assert not [w for w in recwarn if "never awaited" in str(w.message)]


def test_a_router_error_gets_one_more_try_before_failing():
    from freefall.providers.base import ProviderError

    class FlakyOnce:
        def __init__(self):
            self.calls = 0

        async def stream(self, *a, **k):
            self.calls += 1
            if self.calls == 1:
                raise ProviderError("the request text echoed back")
            yield "ANSWER 30.48 cm."

    p = FlakyOnce()
    out = run(answers.answer("12 inches in cm", p, "k", today=TODAY, speculate=True))
    assert p.calls == 2 and out.kind == "answer" and out.text == "30.48 cm."


def test_two_router_errors_fail_and_name_only_the_error_types():
    from freefall.providers.base import ProviderError

    class Broken:
        calls = 0

        async def stream(self, *a, **k):
            Broken.calls += 1
            raise ProviderError("the request text echoed back (HTTP 503)")
            yield ""

    with pytest.raises(answers.RouteError) as err:
        run(answers.answer("12 inches in cm", Broken(), "k", today=TODAY, speculate=True))
    assert Broken.calls == 2
    assert "echoed" not in str(err.value) and "12 inches" not in str(err.value)
    assert str(err.value).count("ProviderError(HTTP 503)") == 2


def test_a_router_timeout_is_not_retried_past_the_deadline():
    class Slow:
        calls = 0

        async def stream(self, *a, **k):
            Slow.calls += 1
            await asyncio.sleep(5)
            yield "ACT"

    t = asyncio.run
    with pytest.raises(answers.RouteError) as err:
        t(answers.answer("12 inches in cm", Slow(), "k", today=TODAY, speculate=True, route_timeout_s=0.1))
    assert Slow.calls == 1 and "TimeoutError" in str(err.value)


def test_a_provider_raised_timeout_is_not_retried_and_never_plans():
    class TimesOut:
        calls = 0

        async def stream(self, *a, **k):
            TimesOut.calls += 1
            if TimesOut.calls == 1:
                raise TimeoutError
            yield "ACT"

    with pytest.raises(answers.RouteError) as err:
        run(answers.answer("12 inches in cm", TimesOut(), "k", today=TODAY, speculate=True))
    assert TimesOut.calls == 1
    assert str(err.value).count("TimeoutError") == 1


# Follow-ups (17 Dec: "what about in Madrid?" after a London weather card
# went to the screen planner, which opened a browser for 14 s).


@pytest.mark.parametrize(
    "clause,subject",
    [
        ("Okay, what about in Madrid?", "Madrid"),
        ("what about Paris", "Paris"),
        ("and in Paris?", "Paris"),
        ("How about tomorrow?", "tomorrow"),
        ("¿Y en Madrid?", "Madrid"),
        ("¿Qué tal en Barcelona?", "Barcelona"),
        ("and tomorrow?", "tomorrow"),
        ("¿Y mañana?", "mañana"),
        ("okay, and this weekend", "this weekend"),
        ("and open Firefox", None),
        ("and Firefox", None),
        ("what's the weather in Madrid", None),
        ("what about the news in Spain today and also the football results", None),
    ],
)
def test_short_follow_ups_are_recognised(clause, subject):
    assert answers.follow_up(clause) == subject


@pytest.mark.parametrize(
    "previous,subject,query",
    [
        ("weather London today", "Madrid", "weather Madrid today"),
        ("What's the weather in London tomorrow?", "madrid", "weather Madrid tomorrow"),
        ("weather London", "Madrid tomorrow", "weather Madrid tomorrow"),
        ("tiempo Sevilla hoy", "Madrid", "tiempo Madrid hoy"),
        ("weather London next week", "Madrid", None),  # a day we cannot keep: the router carries it
        ("weather London December 25 2026", "Madrid", None),
        ("weather in London tomorrow", "Madrid", None),  # not the rebuilt form
        ("weather London", "tomorrow", "weather London tomorrow"),  # a new day, the same listed city
        ("weather London next week", "tomorrow", None),  # the previous day is not one we keep
        ("weather London", "Gotham", None),  # not a listed city
        ("news London", "Madrid", None),  # not a weather question
    ],
)
def test_a_weather_follow_up_about_a_listed_city_is_rebuilt(previous, subject, query):
    assert answers.follow_up_query(previous, subject) == query


def test_a_weather_follow_up_skips_the_router_and_searches_the_new_city():
    calls, search = _timed_search(WEATHER, delay=0.05)
    provider = FakeProvider(script=["14°C and sunny.\n"], first_token_s=0.05)
    out = run(
        answers.answer(
            "Okay, what about in Madrid?",
            provider,
            "k",
            today=TODAY,
            search=search,
            speculate=True,
            previous="weather London today",
        )
    )
    assert calls == ["weather Madrid today"]
    assert out.kind == "search" and out.query == "weather Madrid today"
    assert len(provider.calls) == 1  # the answer model only, no router call
    assert "London" in provider.calls[0]["messages"][1].content  # it sees what is followed up


def test_any_other_follow_up_reaches_the_router_with_the_previous_question():
    calls, search = _timed_search(WEATHER, delay=0.01)
    provider = FakeProvider(script=["SEARCH Real Madrid score\n", "2-1.\n"], first_token_s=0.01)
    out = run(
        answers.answer(
            "what about Real Madrid?",
            provider,
            "k",
            today=TODAY,
            search=search,
            speculate=True,
            previous="Barcelona score",
        )
    )
    routed = provider.calls[0]["messages"][1].content
    assert routed == "Previous question: Barcelona score\nFollow-up: what about Real Madrid?"
    assert calls == ["Real Madrid score"] and out.query == "Real Madrid score"


def test_without_a_previous_question_a_follow_up_is_routed_as_it_is():
    provider = FakeProvider(script=["ACT\n"], first_token_s=0.01)
    out = run(answers.answer("what about in Madrid?", provider, "k", today=TODAY, speculate=True))
    assert out is None
    assert provider.calls[0]["messages"][1].content == "what about in Madrid?"


def test_a_follow_up_in_the_next_session_reuses_the_launchs_last_question(monkeypatch):
    from freefall.server.stage import StageHub

    seen_previous = []

    async def fake_answer(request, provider, key, **kw):
        seen_previous.append(kw.get("previous"))
        city = "Madrid" if "Madrid" in request else "London"
        return answers.Outcome("search", "Mild.", f"weather {city} today", WEATHER, {"route": 1.0})

    monkeypatch.setattr(answers, "answer", fake_answer)
    stage = StageHub(None)

    async def ask(text):
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            s.stage = stage  # each utterance is its own session in the voice client
            await _send(ws, "input.text.append", text=text)
            return await _events(ws)

    run(ask("what's the weather in London"))
    run(ask("what about in Madrid?"))
    run(ask("and in Paris?"))
    assert seen_previous == [None, "weather London today", "weather Madrid today"]


def test_an_old_question_is_not_followed_up(monkeypatch):
    import freefall.server.session as session_mod

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            s.keep_question("weather London today")
            assert s.previous_question() == "weather London today"
            now = session_mod.time.monotonic()
            monkeypatch.setattr(session_mod.time, "monotonic", lambda: now + answers.FOLLOW_UP_TTL_S + 1)
            return s.previous_question()

    assert run(go()) is None


@pytest.mark.parametrize("previous", [None, "weather London today"])
def test_a_follow_up_the_router_calls_an_action_never_starts_the_planner(monkeypatch, previous):
    async def fake_answer(*a, **kw):
        return None

    monkeypatch.setattr(answers, "answer", fake_answer)
    planned = []

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            if previous:
                s.keep_question(previous)

            async def plan(*a, **kw):
                planned.append(a)

            s.plan = plan
            await _send(ws, "input.text.append", text="what about in Madrid?")
            return await _events(ws)

    seen = run(go())
    assert planned == [] and not any(e["type"] == "computer.commands" for e in seen)
    (err,) = [e["data"] for e in seen if e["type"] == "error"]
    assert err["code"] == "unclear" and "in full" in err["message"]
    assert seen[-1]["data"]["state"] == "stopped"


@pytest.mark.parametrize("previous", [None, "weather London today"])
def test_a_follow_up_never_reaches_the_planner_when_the_answer_model_cannot_start(monkeypatch, previous):
    import freefall.server.session as session_mod

    real = session_mod.get_provider

    def broken(spec, cfg):
        if spec == "fake:router":
            raise ValueError("no such model")
        return real(spec, cfg)

    monkeypatch.setattr(session_mod, "get_provider", broken)
    planned = []

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            if previous:
                s.keep_question(previous)

            async def plan(*a, **kw):
                planned.append(a)

            s.plan = plan
            await s.start("Okay, what about in Madrid?", user=True, stt_ms=5)
            return await _events(ws)

    seen = run(go())
    assert planned == [] and not any(e["type"] == "computer.commands" for e in seen)
    (err,) = [e["data"] for e in seen if e["type"] == "error"]
    assert err == {"code": "unclear", "message": session_mod.FOLLOW_UP_NO_MODEL}


def test_a_bare_day_follow_up_reaches_the_router_with_the_previous_question():
    calls, search = _timed_search(WEATHER, delay=0.01)
    provider = FakeProvider(script=["SEARCH weather London tomorrow\n", "Rain.\n"], first_token_s=0.01)
    out = run(
        answers.answer(
            "and tomorrow?", provider, "k", today=TODAY, search=search, speculate=True, previous="weather London today"
        )
    )
    assert (
        provider.calls[0]["messages"][1].content == "Previous question: weather London today\nFollow-up: and tomorrow?"
    )
    assert calls == ["weather London tomorrow"] and out.query == calls[0]


def test_a_weather_follow_up_about_a_listed_city_gets_the_forecast_card():
    out = run(
        answers.answer(
            "Okay, what about in Madrid?",
            FakeProvider(script=["ACT\n"]),
            None,
            today=TODAY,
            speculate=True,
            weather=True,
            previous="weather London tomorrow",
        )
    )
    assert (out.kind, out.query, out.text, out.spanish) == ("weather", "Madrid", "tomorrow", False)


def test_a_forecast_card_is_the_question_a_follow_up_refers_to(monkeypatch):
    import freefall.server.session as session_mod

    async def shown(self, t, out):
        return True

    monkeypatch.setattr(session_mod.Session, "_weather", shown)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="what's the weather in London tomorrow")
            await _events(ws)
            return s.previous_question()

    assert run(go()) == "weather London tomorrow"


class _Window:
    """A connected stage window that records what it is sent."""

    def __init__(self):
        self.got = []

    def write(self, data):
        self.got += [json.loads(line) for line in data.decode().splitlines() if line.strip()]

    async def drain(self):
        pass

    def close(self):
        pass


@pytest.mark.parametrize(
    "capabilities,connected,carded",
    [
        (("answers.disclosed",), True, True),
        (("answers.disclosed",), False, False),
        (("answers.disclosed", "speech.hands_free"), True, False),
    ],
)
def test_unclear_speech_is_a_short_lived_card_unless_heard_hands_free(monkeypatch, capabilities, connected, carded):
    """With the stage up a refusal is a small card that leaves by itself, and
    no notification (#410). Hands-free speech that was no request stays quiet:
    the error event goes out as before and the client ignores it."""
    from freefall.server import session as session_mod
    from freefall.server.stage import StageHub, _Stage

    from test_stage import TOKEN

    monkeypatch.setattr(session_mod, "NOTICE_S", 0.05)

    async def go():
        hub = StageHub(TOKEN)
        window = _Window()
        if connected:
            hub.stages.add(_Stage(writer=window))
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run", capabilities) as (ws, s):
            s.stage = hub
            await s.start("That was nice.", user=True, stt_ms=5)
            await s.job
            seen = await _events(ws)
            cards = [m for m in window.got if m["type"] == "card"]
            await asyncio.sleep(0.2)
            gone = [m["id"] for m in window.got if m["type"] == "dismiss"]
            return seen, cards, gone, dict(hub.cards)

    seen, cards, gone, left = asyncio.run(go())
    errors = [e for e in seen if e["type"] == "error"]
    if carded:
        assert not errors
        (card,) = cards
        assert (card["kind"], card["state"], card["data"]["variant"]) == ("status", "error", "notice")
        assert card["data"]["text"] == "Please say one request."
        assert gone == [card["id"]] and not left
    else:
        assert [e["data"]["code"] for e in errors] == ["unclear"]
        assert errors[0]["data"]["message"].startswith("I heard more than one thing")
        assert not cards and not left


@pytest.mark.parametrize(
    "said,reason,title,prompt",
    [
        ("I was wondering how to pause and open Firefox.", None, "Question or command?", "Ask your question directly."),
        ("What about in Madrid?", None, "Missing context", "Ask the full question."),
        ("What about in Madrid?", "missing", "Answers unavailable", "Ask the full question."),
        ("Who is Ada Lovelace?", "failed", "No response", "Please try again."),
    ],
)
def test_speech_notice_gives_one_short_next_step(monkeypatch, said, reason, title, prompt):
    from freefall.server import session as session_mod
    from freefall.server.stage import StageHub, _Stage

    from test_stage import TOKEN

    real = session_mod.get_provider

    def provider(spec, cfg):
        if spec == "fake:router" and reason == "missing":
            raise ValueError("no such model")
        return real(spec, cfg)

    async def answer(*a, **kw):
        if reason == "failed":
            raise answers.RouteError("private diagnostic")
        return None

    monkeypatch.setattr(session_mod, "get_provider", provider)
    monkeypatch.setattr(answers, "answer", answer)

    async def go():
        hub = StageHub(TOKEN)
        window = _Window()
        hub.stages.add(_Stage(writer=window))
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            s.stage = hub
            await s.start(said, user=True, stt_ms=5)
            seen = await _events(ws)
            assert not any(e["type"] in ("error", "computer.commands") for e in seen)
            return [m for m in window.got if m["type"] == "card"]

    working, notice = asyncio.run(go())
    assert _is_working(working) and working["id"] == notice["id"]
    assert notice["title"] == title and notice["data"] == {"variant": "notice", "text": prompt}
    assert len(notice["data"]["text"].split()) <= 5


def test_a_failed_search_is_a_card_hands_free_too(monkeypatch):
    from freefall.server import session as session_mod
    from freefall.server.stage import StageHub, _Stage
    from freefall.tools.web import SearchError

    from test_stage import TOKEN

    async def failing(request, provider, key, **kw):
        raise SearchError("HTTP 429")

    monkeypatch.setattr(answers, "answer", failing)
    monkeypatch.setattr(session_mod, "NOTICE_S", 5.0)

    async def go():
        hub = StageHub(TOKEN)
        window = _Window()
        hub.stages.add(_Stage(writer=window))
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run", ("answers.disclosed", "speech.hands_free")) as (ws, s):
            s.stage = hub
            await s.start("Who is Ada Lovelace?", user=True, stt_ms=5)
            await s.job
            seen = await _events(ws)
            return seen, [m for m in window.got if m["type"] == "card"]

    seen, cards = asyncio.run(go())
    assert not [e for e in seen if e["type"] == "error"]
    assert cards[-1]["title"] == "Web search failed" and cards[-1]["data"]["text"] == "Try again later."


def test_a_request_shows_a_working_card_at_once_and_the_answer_takes_its_place(monkeypatch):
    """#436: something is on screen the moment a request is accepted. The
    working card carries nothing the user said, and the result replaces it
    under the same id, so the stage never holds both."""
    from jsonschema import Draft202012Validator

    seen, shown, replay = _stage_session_answer(monkeypatch, connect_window=True)
    first, last = EVERYTHING_SHOWN[0], EVERYTHING_SHOWN[-1]
    assert (first["kind"], first["state"], first["title"]) == ("status", "pending", "")
    assert first["data"]["variant"] == "working" and first["data"]["label"] == "weather"
    assert isinstance(first["data"]["accepted_ms"], int) and 0 <= first["data"]["accepted_ms"] < 1000
    mark = first["data"]["accepted_mono_us"]  # #478: the acceptance point itself, in microseconds
    assert type(mark) is int and 0 < mark <= int(time.monotonic() * 1_000_000)
    assert mark + first["data"]["accepted_ms"] * 1000 <= int(time.monotonic() * 1_000_000)
    assert not [m for m in replay if "accepted_mono_us" in m.get("data", {})]
    assert "London" not in json.dumps(first) and "weather in" not in json.dumps(first)
    schema = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "stage.v1.json").read_text())
    Draft202012Validator(schema).validate(first)
    assert last["kind"] == "answer" and last["id"] == first["id"]
    assert not [m for m in EVERYTHING_SHOWN if m["type"] == "dismiss"]
    assert [m["kind"] for m in replay if m.get("type") == "card"] == ["answer"]
    assert shown == [last]


def test_a_stopped_request_takes_its_working_card_down(monkeypatch):
    async def fake_answer(request, provider, key, partial=None, **kw):
        asyncio.get_running_loop().create_task(partial.__self__.session.stop())
        await asyncio.sleep(5)

    seen, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    working, gone = EVERYTHING_SHOWN
    assert working["data"]["variant"] == "working"
    assert gone == {"type": "dismiss", "id": working["id"]}
    assert replay == [{"type": "ready", "v": 1}]


def test_an_answer_that_falls_back_to_a_notification_leaves_no_working_card(monkeypatch):
    """With no stage window nothing is delivered: no working card is kept
    for a window that connects later, and the answer is one say line."""
    seen, shown, replay = _stage_session_answer(monkeypatch, connect_window=False)
    assert [e["data"]["text"] for e in seen if e["type"] == "say"] == [SUMMARY]
    assert replay == [{"type": "ready", "v": 1}]


def test_the_planner_never_runs_under_a_working_card(monkeypatch):
    from freefall.server.session import Session

    async def to_planner(request, provider, key, **kw):
        return None  # ACT: the screen planner takes it

    from freefall.server.session import CaptureRefused

    up = []

    @asynccontextmanager
    async def capture(self):
        # Where the planner hides the stage before it captures the screen.
        up.append(dict(self.stage.cards))
        raise CaptureRefused("no capture in this test", "stage")
        yield

    monkeypatch.setattr(Session, "_stage_masked", capture)
    seen, shown, replay = _stage_session_answer(monkeypatch, True, to_planner)
    working = EVERYTHING_SHOWN[0]
    assert working["data"]["variant"] == "working" and working["data"]["label"] == "weather"
    assert {"type": "dismiss", "id": working["id"]} in EVERYTHING_SHOWN
    assert up == [{}], "the working card was still up when the planner began"
    assert not [m for m in replay if m.get("type") == "card" and _is_working(m)]


@pytest.mark.parametrize("still_working_s", [0, 5])
def test_closing_the_working_card_stops_the_request_and_nothing_comes_back(monkeypatch, still_working_s):
    """The user closes "working" while the request is still running: it is
    a Stop. No result re-opens the card, and no notification replaces it,
    whether the result is ready in that same instant (0) or still seconds
    away (5)."""

    async def fake_answer(request, provider, key, partial=None, **kw):
        session = partial.__self__.session
        (working,) = session.stage.cards
        assert await session.stage.action(working, "dismiss") is None  # as a Dismiss click does
        if still_working_s:
            await asyncio.sleep(still_working_s)
        return answers.Outcome("search", SUMMARY, "weather London", WEATHER, {"route": 1.0})

    seen, shown, replay = _stage_session_answer(monkeypatch, True, fake_answer)
    working, gone = EVERYTHING_SHOWN
    assert _is_working(working) and gone == {"type": "dismiss", "id": working["id"]}
    assert [e for e in seen if e["type"] in ("say", "error")] == []
    assert seen[-1]["data"]["state"] == "stopped"
    assert replay == [{"type": "ready", "v": 1}]


def test_a_working_card_closed_by_the_user_does_not_block_the_next_request(monkeypatch):
    """The mark that keeps a closed request's result away belongs to that
    request only: once its Stop has run, the next request shows as usual."""
    from freefall.server.stage import StageHub

    from test_stage import TOKEN

    calls = []

    async def fake_answer(request, provider, key, partial=None, **kw):
        session = partial.__self__.session
        calls.append(request)
        if len(calls) == 1:
            (working,) = session.stage.cards
            await session.stage.action(working, "dismiss")
        return answers.Outcome("search", SUMMARY, "weather London", WEATHER, {"route": 1.0})

    monkeypatch.setattr(answers, "answer", fake_answer)

    async def go():
        stage = StageHub(TOKEN)
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run") as (ws, s):
            s.stage = stage
            stage._broadcast = lambda msg: asyncio.sleep(0, 1)  # one window, always delivered
            await _send(ws, "input.text.append", text="what's the weather in London")
            first = await _events(ws)
            await _send(ws, "input.text.append", text="what's the weather in Madrid")
            # The first request's Stop may still report "stopped" once more.
            second = await _events(ws, until=("done",))
            return (
                first[-1]["data"]["state"],
                second[-1]["data"]["state"],
                [c.msg["kind"] for c in stage.cards.values()],
            )

    assert asyncio.run(go()) == ("stopped", "done", ["answer"])


def test_a_stop_while_the_working_card_is_being_written_still_takes_it_down(monkeypatch):
    """Stop can land while the card is on its way to the stage window: the
    hub already holds it, so the clean-up must know its id by then."""
    from freefall.server.stage import StageHub

    real = StageHub._broadcast
    held = []

    async def slow(self, msg):
        if msg.get("type") == "card" and _is_working(msg) and not held:
            held.append(msg["id"])
            asyncio.get_running_loop().create_task(self.cards[msg["id"]].owner.stop())
            await asyncio.sleep(0.2)  # the socket write the Stop interrupts
        return await real(self, msg)

    monkeypatch.setattr(StageHub, "_broadcast", slow)
    hubs = []
    init = StageHub.__init__
    monkeypatch.setattr(StageHub, "__init__", lambda self, *a, **k: (init(self, *a, **k), hubs.append(self))[0])
    seen, shown, replay = _stage_session_answer(monkeypatch, True)
    assert held and hubs[0].cards == {}
    assert not [m for m in replay if m.get("type") == "card"]
    assert seen[-1]["data"]["state"] == "stopped"


def test_router_and_answer_ask_for_the_lowest_reasoning_effort_the_model_has():
    """GPT-6 Luna reasons at medium effort unless told otherwise: seconds
    before a one-line route. Providers that name a quick effort get it on both
    calls; providers that name none get no extra argument."""

    class Quick:
        quick_effort = "none"

        def __init__(self):
            self.calls = []

        async def stream(self, messages, **k):
            self.calls.append(k)
            yield "SEARCH who won" if len(self.calls) == 1 else "They won."

    class Plain(Quick):
        quick_effort = None

    async def search(query, key):
        return [answers.web.Result("T", "https://example.com", "They won.")]

    for provider, expected in ((Quick(), {"effort": "none"}), (Plain(), {})):
        out = run(answers.answer("who won the match", provider, "k", today=TODAY, search=search))
        assert out.text == "They won."
        route, summary = provider.calls
        assert route["max_tokens"] == answers.ROUTE_MAX_TOKENS
        assert {k: v for k, v in route.items() if k == "effort"} == expected
        assert {k: v for k, v in summary.items() if k == "effort"} == expected


@pytest.mark.parametrize(
    "said, planned",
    [
        ("I was wondering how to pause and open Firefox.", False),
        ("Um, I wonder if you could open Firefox for me.", False),
        ("Open Firefox and go to the news.", True),  # told, not wondered: the planner as before
    ],
)
def test_a_sideways_question_the_router_reads_as_an_action_is_never_acted_on(monkeypatch, said, planned):
    """ThinkPad, 18 Dec, #536: "I was wondering how to pause and open
    Firefox." went router ACT -> planner 7 times in 10, which paused the
    music and opened Firefox. A sentence of that form asks; nothing is done."""
    from freefall.server import session as session_mod

    from test_server import HEADER, client, send

    class Heard:
        async def transcribe(self, pcm, rate):
            return said

    async def act(request, provider, key, **kw):
        return None  # the router said ACT

    plans = []

    async def plan(self, b, t, **kw):
        plans.append(kw.get("request"))
        return await self._answer_finished(t)

    monkeypatch.setattr(session_mod, "make_stt", lambda *a, **k: Heard())
    monkeypatch.setattr(answers, "answer", act)
    monkeypatch.setattr(session_mod.Session, "plan", plan)

    async def run():
        async with client(platform="linux", capabilities=["answers.disclosed"]) as (ws, s):
            s.cfg.answers = "fake:router"
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 12000)
            await send(ws, "input.audio.end")
            errors = []
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev["type"] == "error":
                        errors.append(ev["data"]["code"])
                    if ev["type"] == "task.updated" and ev["data"]["state"] in ("done", "stopped", "failed"):
                        break
            return errors

    errors = asyncio.run(run())
    assert bool(plans) is planned
    assert errors == ([] if planned else ["unclear"])


def test_wondered_reads_only_the_sideways_form():
    assert answers.wondered("Okay so, um, I was wondering how to pause and open Firefox")
    assert answers.wondered("I wonder if you could open Firefox")
    assert not answers.wondered("How do I pause and open Firefox?")
    assert not answers.wondered("Open Firefox, I wonder what is on")
    assert not answers.wondered("I wonder if")
    # Codex on #536: behind an aside it is still the request.
    assert answers.wondered("It is late. I was wondering how to pause and open Firefox.")
    assert not answers.wondered("I was wondering about that. Open Firefox and go to the news.")


@pytest.mark.parametrize("said", [None, "It is late. I was wondering how to pause and open Firefox."])
@pytest.mark.parametrize("typed", [True, False])
@pytest.mark.parametrize(
    "case", ["no answer model", "activated again", "activated after an answer", "no answer tier", "told"]
)
def test_no_other_path_takes_a_sideways_question_to_the_planner(monkeypatch, case, typed, said):
    """Codex on #536: with the answer model missing the request went
    straight to the planner, and task.activate on the refused (or answered)
    task planned its title."""
    from freefall.server import session as session_mod

    from test_server import HEADER, client, send

    said = said or "I was wondering how to pause and open Firefox."
    if case == "told":  # the control: an instruction still plans, also behind an aside
        said = "It is late. Open Firefox and go to the news."

    class Heard:
        async def transcribe(self, pcm, rate):
            return said

    async def routed(request, provider, key, **kw):
        if case == "activated after an answer":
            return answers.Outcome("answer", "Press the pause key, then open it from the app grid.", ms={"route": 1.0})
        return None

    plans = []

    async def plan(self, b, t, **kw):
        plans.append(t.title)
        return await self._answer_finished(t)

    real = session_mod.get_provider

    def no_model(name, *a, **k):
        if name == "fake:router":  # the answer model only: the planner's own is there
            raise RuntimeError("no key")
        return real(name, *a, **k)

    monkeypatch.setattr(session_mod, "make_stt", lambda *a, **k: Heard())
    monkeypatch.setattr(answers, "answer", routed)
    monkeypatch.setattr(session_mod.Session, "plan", plan)
    if case == "no answer model":
        monkeypatch.setattr(session_mod, "get_provider", no_model)

    async def finished(ws):
        errors = []
        async with asyncio.timeout(5):
            while True:
                ev = json.loads(await ws.recv())
                if ev["type"] == "error":
                    errors.append(ev["data"]["code"])
                if ev["type"] == "task.updated" and ev["data"]["state"] in ("done", "stopped", "failed"):
                    return errors, ev["data"]["task_id"]

    async def run():
        async with client(platform="linux", capabilities=["answers.disclosed"]) as (ws, s):
            s.cfg.answers = "" if case == "no answer tier" else "fake:router"
            if typed:
                await send(ws, "input.text.append", text=said)
            else:
                await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 12000)
                await send(ws, "input.audio.end")
            errors, task = await finished(ws)
            if case != "no answer model":
                await send(ws, "task.activate", task_id=task)
                more, _ = await finished(ws)
                errors += more
            return errors

    errors = asyncio.run(run())
    if case == "told":
        assert len(plans) == 2 and errors == []  # planned, and planned again when activated
        return
    expected = {
        "no answer model": ["unclear"],
        "activated again": ["unclear", "unclear"],
        "activated after an answer": ["unclear"],
        "no answer tier": ["unclear", "unclear"],
    }
    assert plans == [] and errors == expected[case]


@pytest.mark.parametrize(
    "said",
    [
        "That is too loud, isn't it?",
        "It's loud, isn't it?",
        "That's way too loud, don't you think?",
        "The music is quite loud, right?",
        "It is very quiet in here, isn't it?",
        "It’s too loud, isn’t it?",
    ],
)
def test_a_remark_about_the_loudness_that_seeks_agreement_asks_for_nothing(said):
    # ThinkPad rounds 25 and 26: the planner turned the volume down for these.
    assert answers.spoken_requests(said) is None


@pytest.mark.parametrize(
    "said",
    [
        "Is it too loud?",
        "Paris is the capital of France, isn't it?",
        "It's cold in London, isn't it?",
        "That is too loud, isn't it? Turn the volume down.",
        "Can you turn it down, it is too loud, isn't it?",
    ],
)
def test_other_questions_and_a_request_beside_the_remark_stay_requests(said):
    assert answers.spoken_requests(said)


@pytest.mark.parametrize(
    ("said", "requests"),
    [
        # Codex on #625: behind a joiner, without the comma, in both orders.
        ("What time is it? And it's loud, isn't it?", ["What time is it?"]),
        ("It's loud, isn't it? And what time is it?", ["what time is it?"]),
        ("That is too loud isn't it?", None),
        ("And that is too loud isn't it?", None),
        ("That is too loud, isn't it? Turn the volume down.", ["Turn the volume down."]),
        ("Turn the volume down. That is too loud, isn't it?", ["Turn the volume down."]),
        # Codex's recheck: the remark's own "also", "then" or "don't you
        # think" never qualifies or cancels the request beside it.
        ("What time is it? Also, it's loud, isn't it?", ["What time is it?"]),
        ("What time is it? Then it's loud, isn't it?", ["What time is it?"]),
        ("Also, it's loud, isn't it? What time is it?", ["What time is it?"]),
        ("What time is it? It's loud, don't you think?", ["What time is it?"]),
        ("It's loud, don't you think? What time is it?", ["What time is it?"]),
        # A real withdrawal or a real "don't" beside it still refuses.
        ("Turn the volume down. It's loud, isn't it? Never mind.", None),
        ("Turn the volume down. It's loud, isn't it? Cancel that.", None),
        ("It's loud, isn't it? Don't turn it down.", None),
        ("Turn the volume down. It's loud, isn't it? Actually, don't.", None),
        # Codex's second recheck: a withdrawal left alone after the remark
        # is still a withdrawal, never a request of its own.
        ("It's loud, isn't it? Cancel that.", None),
        ("It's loud, isn't it? Stop that.", None),
        ("It's loud, isn't it? Never mind.", None),
        ("Cancel that. It's loud, isn't it?", None),
        # And clauses kept apart stay apart (#173): the aside never joins
        # the question.
        ("My private aside anyway what time is it? It's loud, isn't it?", ["what time is it?"]),
        ("It's loud, isn't it? My private aside anyway what time is it?", ["what time is it?"]),
        # A quoted remark is text to use, not a remark of the user's.
        ("Type \"It's loud, isn't it?\"", ["Type \"It's loud, isn't it?\""]),
        ("Type \"It's loud, isn't it?\" Cancel that.", None),
    ],
)
def test_the_loudness_remark_is_dropped_whole_and_only_the_request_is_left(said, requests):
    assert answers.spoken_requests(said) == requests
    clause = answers.spoken_clause(said)
    # The single-clause entry point keeps a leading joiner ("And what…").
    assert (clause and clause.removeprefix("And ")) == (requests[0] if requests else None)


class _StallingRouter:
    """A router whose listed calls (counted from 1) never write; the others
    reply after `after_s`."""

    def __init__(self, stalled, reply="ANSWER Four.", after_s=0.0, fails=()):
        self.stalled, self.reply, self.after_s, self.fails = set(stalled), reply, after_s, set(fails)
        self.calls = 0
        self.cancelled = 0

    async def stream(self, *a, **k):
        self.calls += 1
        me = self.calls
        try:
            if me in self.stalled:
                await asyncio.sleep(30)
            await asyncio.sleep(self.after_s)
            if me in self.fails:
                raise RuntimeError("HTTP 500")
            for word in self.reply.split(" "):
                yield word + " "
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


def _hedged_route(provider, monkeypatch, hedge_s=0.05, timeout_s=1.0, calls=2):
    monkeypatch.setattr(answers, "ROUTE_HEDGE_S", hedge_s)
    monkeypatch.setattr(answers, "ROUTE_CALLS", calls)
    shown = []

    async def go():
        t0 = time.perf_counter()
        reply = await answers._route(
            provider, "system", "two plus two", timeout_s, t0, lambda text, sources: shown.append(text)
        )
        return reply, time.perf_counter() - t0

    return *asyncio.run(go()), shown


def test_a_silent_router_call_gets_a_second_one_and_the_quicker_reply_is_used(monkeypatch):
    provider = _StallingRouter({1})
    reply, took, shown = _hedged_route(provider, monkeypatch)
    assert reply == "ANSWER Four." and provider.calls == 2 and provider.cancelled == 1
    assert took < 0.5 and shown and shown[-1] == "Four."


def test_two_silent_router_calls_get_a_third_and_no_more(monkeypatch):
    # 18 Dec, Sergio's spoken test: 7 of about 15 router calls stalled, and
    # with one spare call two requests still ended at the limit.
    provider = _StallingRouter({1, 2})
    reply, took, shown = _hedged_route(provider, monkeypatch, calls=3)
    assert reply == "ANSWER Four." and provider.calls == 3 and provider.cancelled == 2
    assert took < 0.5 and shown[-1] == "Four."
    provider = _StallingRouter({1, 2, 3})
    with pytest.raises(answers.RouteError, match="router TimeoutError"):
        _hedged_route(provider, monkeypatch, timeout_s=0.3, calls=3)
    assert provider.calls == 3 and provider.cancelled == 3


def test_the_router_cap_and_bound_in_use():
    assert (answers.ROUTE_HEDGE_S, answers.ROUTE_CALLS) == (0.9, 3)


def test_a_router_that_replies_in_time_is_called_once(monkeypatch):
    provider = _StallingRouter(set(), after_s=0.01)
    reply, _, shown = _hedged_route(provider, monkeypatch, hedge_s=0.5)
    assert reply == "ANSWER Four." and provider.calls == 1 and shown[-1] == "Four."


def test_only_the_call_that_wrote_first_is_shown(monkeypatch):
    # Both calls reply, the second one sooner: the first is cancelled at the
    # second's first word and never shows a word of its own.
    class Race(_StallingRouter):
        async def stream(self, *a, **k):
            self.calls += 1
            me = self.calls
            try:
                await asyncio.sleep(0.3 if me == 1 else 0.02)
                for word in (f"ANSWER from{me} ", "done."):
                    yield word
                    await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise

    provider = Race(set())
    reply, _, shown = _hedged_route(provider, monkeypatch, hedge_s=0.05)
    assert reply == "ANSWER from2 done." and provider.cancelled == 1
    assert all("from1" not in text for text in shown)


def test_two_silent_router_calls_still_end_at_the_deadline_and_never_plan(monkeypatch):
    provider = _StallingRouter({1, 2})
    with pytest.raises(answers.RouteError, match="router TimeoutError"):
        _hedged_route(provider, monkeypatch, timeout_s=0.2)
    assert provider.calls == 2 and provider.cancelled == 2


def test_a_second_call_that_fails_leaves_the_first_to_reply(monkeypatch):
    class Late(_StallingRouter):
        async def stream(self, *a, **k):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("HTTP 500")
            await asyncio.sleep(0.15)
            yield "ACT"

    provider = Late(set())
    reply, _, _ = _hedged_route(provider, monkeypatch, hedge_s=0.05)
    assert reply == "ACT" and provider.calls == 2


class _Scripted:
    """Router calls by number (from 1): (seconds before the first delta,
    deltas, error to raise after them or None)."""

    def __init__(self, *calls):
        self.script, self.calls, self.running = calls, 0, 0

    async def stream(self, *a, **k):
        self.calls += 1
        wait_s, deltas, error = self.script[self.calls - 1]
        self.running += 1
        try:
            await asyncio.sleep(wait_s)
            for delta in deltas:
                yield delta
                await asyncio.sleep(0)
            if error is not None:
                raise error
        finally:
            self.running -= 1


@pytest.mark.parametrize(
    "calls",
    [
        # Codex on #627: the second call ends at once with nothing, or with
        # blanks only; the first, still on its way, is the reply.
        ((0.1, ["ANSWER ", "Good."], None), (0.0, [], None)),
        ((0.1, ["ANSWER ", "Good."], None), (0.0, [" ", "\n"], None)),
        # And the other way round: the first ends empty after the second began.
        ((0.08, [], None), (0.1, ["ANSWER ", "Good."], None)),
        ((0.08, ["  "], None), (0.1, ["ANSWER ", "Good."], None)),
    ],
)
def test_a_call_that_ends_with_nothing_never_beats_one_that_can_still_reply(monkeypatch, calls):
    provider = _Scripted(*calls)
    reply, _, shown = _hedged_route(provider, monkeypatch, hedge_s=0.03)
    assert reply == "ANSWER Good." and provider.calls == 2 and provider.running == 0
    assert shown[-1] == "Good."


@pytest.mark.parametrize(
    "calls",
    [
        ((0.0, [], None), (0.0, [], None)),
        ((0.0, [" "], None), (0.0, ["\n"], None)),
        ((0.08, [], None), (0.0, [], None)),
    ],
)
def test_empty_router_replies_are_reported_and_never_planned(monkeypatch, calls):
    provider = _Scripted(*calls)
    with pytest.raises(answers.RouteError, match="_NoReply"):
        _hedged_route(provider, monkeypatch, hedge_s=0.03)
    assert provider.calls == 2 and provider.running == 0


@pytest.mark.parametrize(
    "calls",
    [
        # Both fail after the second began: no third call.
        ((0.1, [], RuntimeError("HTTP 500")), (0.0, [], RuntimeError("HTTP 500")), (0.0, ["ACT"], None)),
        ((0.1, [], RuntimeError("HTTP 500")), (0.2, [], RuntimeError("HTTP 500")), (0.0, ["ACT"], None)),
    ],
)
def test_the_router_is_called_twice_at_most_for_one_request(monkeypatch, calls):
    provider = _Scripted(*calls)
    with pytest.raises(answers.RouteError, match="router RuntimeError"):
        _hedged_route(provider, monkeypatch, hedge_s=0.03)
    assert provider.calls == 2 and provider.running == 0


def test_a_retry_after_an_early_error_has_no_call_beside_it(monkeypatch):
    # The first call fails at once; the retry is the second and last call,
    # so its silence is waited out to the deadline alone.
    provider = _Scripted((0.0, [], RuntimeError("HTTP 500")), (5.0, ["ACT"], None), (0.0, ["ACT"], None))
    with pytest.raises(answers.RouteError, match="TimeoutError"):
        _hedged_route(provider, monkeypatch, hedge_s=0.03, timeout_s=0.3)
    assert provider.calls == 2 and provider.running == 0


# The router as the decision step (18 Dec: "Let's change it to hip hop" was
# refused by the planner, "let's stop the music" took 10 s, and complaints
# were run as commands that opened more windows).


async def _decided(monkeypatch, said, reply, capabilities, planned):
    async def fake_answer(request, provider, key, **kw):
        kind, text = answers.route(reply)
        return answers.Outcome(kind, text, ms={"route": 1.0}) if kind != "act" else None

    monkeypatch.setattr(answers, "answer", fake_answer)
    cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
    hub = Hub(cfg)
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            caps = ["answers.disclosed", *capabilities]
            await _send(ws, "session.create", mode="dry-run", modes=["dry-run"], capabilities=caps, platform="linux")
            await ws.send(_frame())
            async with asyncio.timeout(5):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            s = next(iter(hub.sessions))
            original = s.plan

            async def plan(*a, **kw):
                planned.append(1)
                return await original(*a, **kw)

            s.plan = plan
            await _send(ws, "input.text.append", text=said)
            return await _events(ws)


@pytest.mark.parametrize(
    "said, reply, line",
    [
        ("Let's change it to something calmer", "DO pause the music", "media pause"),
        ("I said turn that racket down a notch", "DO volume down", "volume -10"),
        ("I meant YouTube the website", "DO go to YouTube", 'open "https://www.youtube.com/"'),
    ],
)
def test_a_command_the_router_wrote_runs_as_its_instant_line_and_never_plans(monkeypatch, said, reply, line):
    planned = []
    seen = asyncio.run(_decided(monkeypatch, said, reply, ["media.mpris", "open.url"], planned))
    lines = [c["line"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert lines == [line] and not planned
    assert seen[-1]["data"]["state"] == "done"


@pytest.mark.parametrize(
    "reply",
    [
        'DO type "rm -rf" in the terminal',  # typed text needs the user's own words
        "DO click the first link",
        "DO next tab",
        "DO go to https://example.com/?q=secret",  # only sites on the brain's list
        "DO go to YouTube",  # this client cannot open addresses (see capabilities below)
    ],
)
def test_a_router_command_outside_the_fixed_ones_is_planned_like_any_action(monkeypatch, reply):
    planned = []
    asyncio.run(_decided(monkeypatch, "do the thing on the screen", reply, ["media.mpris"], planned))
    assert planned == [1]


@pytest.mark.parametrize(
    "said, reply",
    [
        # Codex on #694: a question asked sideways is never a command.
        ("I was wondering how to pause and open Firefox.", "DO pause the music"),
        ("I was wondering how to open Firefox.", "DO open Firefox"),
        # Operations outside the listed ones, though the instant phrases know them.
        ("Could you make that music quieter?", "DO switch the audio to headphones"),
        ("Show me my files", "DO open Downloads folder"),
        # The user named a browser that the router's form dropped.
        ("Can you go to YouTube in Brave?", "DO go to YouTube"),
        ("Can you go to YouTube in Firefox?", "DO go to YouTube"),
        # Round 31: a request to close must never open anything.
        ("Close or brave windows.", "DO open brave windows"),
        ("Close all the YouTube tabs", "DO go to YouTube"),
        # Codex on #694: the same in Spanish.
        ("Cierra todas las ventanas de Firefox.", "DO open Firefox"),
        ("Cierra todas las ventanas de YouTube.", "DO go to YouTube"),
        ("Quita YouTube de ahí.", "DO go to YouTube"),
        ("Oculta la calculadora.", "DO open Calculator"),
    ],
)
def test_a_router_command_never_runs_past_the_guards(monkeypatch, said, reply):
    planned = []
    caps = ["media.mpris", "open.url", "open.app_only", "system.exact"]
    seen = asyncio.run(_decided(monkeypatch, said, reply, caps, planned))
    sent = [c for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    # The one line that may go out names an app and can never reach a folder.
    assert all(c["line"] == 'open "Downloads"' and c["app_only"] for c in sent if not planned)
    assert not any(c["line"].startswith(("media", "volume")) or "https://" in c["line"] for c in sent)


@pytest.mark.parametrize(
    "said, reply",
    [
        ("How do I open GitHub?", "DO go to GitHub"),  # round 35c: opened it 3 of 3
        ("Please don't put YouTube on.", "DO go to YouTube"),
        ("No pongas YouTube ahora.", "DO go to YouTube"),
        ("Explain how to open the calculator.", "DO open Calculator"),
        # Codex on #716: whatever wording the router used for the open.
        ("Please don't put YouTube on.", "DO launch YouTube"),
        ("Please don't put YouTube on.", "DO take me to YouTube"),
        ("Please don't put YouTube on.", "DO go  to YouTube"),
    ],
)
def test_a_question_or_refusal_about_opening_opens_nothing_and_is_not_planned(monkeypatch, said, reply):
    # With and without the capabilities that would run it (Codex on #716).
    for caps in (["media.mpris", "open.url", "open.app_only", "system.exact"], ["media.mpris"], []):
        planned = []
        seen = asyncio.run(_decided(monkeypatch, said, reply, caps, planned))
        assert not [c for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
        assert not planned


def test_an_app_the_router_names_opens_app_only(monkeypatch):
    planned = []
    caps = ["media.mpris", "open.app_only"]
    seen = asyncio.run(_decided(monkeypatch, "I meant the calculator thing", "DO open Calculator", caps, planned))
    (cmd,) = [c for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert cmd["line"] == 'open "Calculator"' and cmd["app_only"] and not planned
    # A client that cannot promise app-only resolution gets no shortcut.
    planned = []
    asyncio.run(_decided(monkeypatch, "I meant the calculator thing", "DO open Calculator", ["media.mpris"], planned))
    assert planned == [1]


def test_brave_named_and_brave_the_default_opens_the_site(monkeypatch):
    planned = []
    caps = ["open.url", "open.url_brave"]
    seen = asyncio.run(_decided(monkeypatch, "Can you go to YouTube in Brave?", "DO go to YouTube", caps, planned))
    lines = [c["line"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert lines == ['open "https://www.youtube.com/"'] and not planned


def test_talk_the_router_calls_no_request_runs_nothing(monkeypatch):
    planned = []
    seen = asyncio.run(_decided(monkeypatch, "why does this keep going wrong", "NONE", ["media.mpris"], planned))
    assert not planned and not any(e["type"] == "computer.commands" for e in seen)
    assert seen[-1]["data"]["state"] == "stopped"


def test_a_spanish_request_to_open_still_runs(monkeypatch):
    planned = []
    seen = asyncio.run(_decided(monkeypatch, "Abre YouTube, por favor.", "DO go to YouTube", ["open.url"], planned))
    lines = [c["line"] for e in seen if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
    assert lines == ['open "https://www.youtube.com/"'] and not planned


def _asked_session(monkeypatch, said, *, spoken=True, fake=None, second=None):
    """One request through a real hub with a window on it; returns the cards
    the window got live and the cards a later window gets on replay."""
    from freefall.server.stage import StageHub, _Stage

    from test_stage import TOKEN

    async def summary(request, provider, key, partial=None, **kw):
        if partial is not None:
            partial("First words", [])  # the answer grows: the same card again
            await asyncio.sleep(0.05)
        return answers.Outcome("search", SUMMARY, "who", WEATHER, {"route": 1.0})

    monkeypatch.setattr(answers, "answer", fake or summary)

    async def go():
        hub = StageHub(TOKEN)
        window, late = _Window(), _Window()
        hub.stages.add(_Stage(writer=window))
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        async with _session(cfg, "dry-run", ("answers.disclosed",)) as (ws, s):
            s.stage = hub
            for text in (said, second) if second else (said,):
                await s.start(text, user=True, stt_ms=5 if spoken else None)
                await s.job
            await _events(ws)
            for live in hub.cards.values():
                late.got.append(live.msg)
        return [m for m in window.got if m["type"] == "card"], late.got

    return asyncio.run(go())


def _marks(cards):
    return [(m["kind"], m["data"].get("reveal_mono_us")) for m in cards]


def test_the_first_result_of_a_spoken_request_carries_the_working_cards_mark_once(monkeypatch):
    """Sergio, 18 Dec: what he asked for aloud may appear once by itself
    (#709, #720). The mark is the working card's own acceptance point, on
    the same card id, on the first result only, and never kept for replay."""
    cards, replay = _asked_session(monkeypatch, "Who is Ada Lovelace?")
    working, results = cards[0], cards[1:]
    assert working["data"]["variant"] == "working" and "reveal_mono_us" not in working["data"]
    assert results and {m["id"] for m in results} == {working["id"]}
    assert results[0]["data"]["reveal_mono_us"] == working["data"]["accepted_mono_us"]
    assert type(results[0]["data"]["reveal_mono_us"]) is int
    assert not [m for m in results[1:] if "reveal_mono_us" in m["data"]]  # later updates of the same answer
    assert replay and not [m for m in replay if "reveal_mono_us" in m["data"] or "accepted_mono_us" in m["data"]]


def test_a_typed_request_is_not_marked(monkeypatch):
    cards, replay = _asked_session(monkeypatch, "Who is Ada Lovelace?", spoken=False)
    assert len(cards) > 1 and not [m for m in cards if "reveal_mono_us" in m["data"]]


def test_an_error_uses_the_mark_up_and_is_never_revealed(monkeypatch):
    from freefall.tools.web import SearchError

    async def failing(request, provider, key, **kw):
        raise SearchError("HTTP 429")

    cards, replay = _asked_session(monkeypatch, "Who is Ada Lovelace?", fake=failing)
    assert cards[-1]["state"] == "error" and not [m for m in cards if "reveal_mono_us" in m["data"]]


def test_each_spoken_request_marks_only_its_own_result(monkeypatch):
    cards, replay = _asked_session(monkeypatch, "Who is Ada Lovelace?", second="Who is Alan Turing?")
    working = [m for m in cards if m["data"].get("variant") == "working"]
    marked = [m for m in cards if "reveal_mono_us" in m["data"]]
    assert len(working) == 2 and len(marked) == 2
    assert [(m["id"], m["data"]["reveal_mono_us"]) for m in marked] == [
        (w["id"], w["data"]["accepted_mono_us"]) for w in working
    ]
