"""The decision step (tools/decide.py): the classifier decides alone only for
a tool with no words of its own and only when sure; the tool caller decides
everything else. Offline: both hosted calls are fakes."""

import asyncio

import pytest

from freefall.tools import decide
from freefall.tools.decide import Call, DecideError, Fast


def _run(
    text, *, fast=None, calls=None, fast_s=0.0, calls_s=0.02, typesafe="t", fast_error=None, calls_error=None, note=None
):
    seen = {"classify": 0, "fallback": 0, "tools": 0, "cancelled": False}

    async def classify(message, key):
        seen["classify"] += 1
        await asyncio.sleep(fast_s)
        if fast_error:
            raise fast_error
        return fast

    async def fallback(message, key):
        seen["fallback"] += 1
        return fast

    async def tools(message, key):
        seen["tools"] += 1
        try:
            await asyncio.sleep(calls_s)
        except asyncio.CancelledError:
            seen["cancelled"] = True
            raise
        if calls_error:
            raise calls_error
        return calls or []

    async def go():
        return await decide.decide(
            text, ["Let's play some jazz."], openai_key="o", typesafe_key=typesafe,
            classify=classify, fallback=fallback, tools=tools, note=note,
        )  # fmt: skip

    return asyncio.run(go()), seen


SURE = dict(request=0.9, confidence=0.95, multi=0.1, backend="jev")


def test_a_sure_listed_site_is_decided_by_the_classifier_and_the_tool_call_is_dropped():
    out, seen = _run("Let's go to YouTube.", fast=Fast("open_site", "youtube", **SURE), calls=[Call("ignore")])
    assert out.source == "jev" and out.calls == [Call("open_site", {"site": "youtube"})]
    assert seen["cancelled"] and "classify" in out.ms and "tools" not in out.ms


def test_a_second_reading_always_waits_for_the_tool_caller():
    # Bot on #723: after "no such program" the session needs both readers;
    # a classifier that answered first with a listed site ended it alone.
    site = Call("open_site", {"site": "youtube"})
    out, seen = _run("Open YouTub.", fast=Fast("open_site", "youtube", **SURE), calls=[site], note=decide.NO_APP)
    assert out.source == "luna" and out.calls == [site] and out.fast.site == "youtube"
    assert not seen["cancelled"] and "tools" in out.ms


@pytest.mark.parametrize("route", ["hide_card"])
def test_tools_without_words_are_decided_by_the_classifier(route):
    out, _ = _run("hide that", fast=Fast(route, "none", **SURE), calls=[Call("ignore")])
    assert out.calls == [Call(route)]


@pytest.mark.parametrize(
    "fast",
    [
        Fast("open_site", "youtube", request=0.9, confidence=0.95, multi=0.94),  # several requests
        Fast("open_site", "youtube", request=0.14, confidence=0.95, multi=0.1),  # a complaint routed to a site
        Fast("open_site", "youtube", request=0.9, confidence=0.6, multi=0.1),  # not sure
        Fast("open_site", "other", **SURE),  # a site off the list needs its name
        Fast("open_site", "none", **SURE),
        Fast("music_control", "none", **SURE),  # needs an action
        Fast("volume", "none", **SURE),
        Fast("close", "none", **SURE),  # needs a target
        Fast("play_music", "none", **SURE),  # needs the words
        Fast("ignore", "none", request=0.05, confidence=0.99, multi=0.0),  # never dropped on the score alone
        Fast("take_photo", "none", request=None, confidence=0.9, multi=0.1),  # an answer with a hole in it
        Fast("rm -rf", "none", **SURE),
    ],
)
def test_everything_else_waits_for_the_tool_caller(fast):
    calls = [Call("open_app", {"name": "WhatsApp"})]
    out, seen = _run("I meant WhatsApp the application.", fast=fast, calls=calls)
    assert out.source == "luna" and out.calls == calls and not seen["cancelled"]


def test_a_classifier_slower_than_the_tool_caller_is_not_waited_for():
    calls = [Call("music_control", {"action": "pause"})]
    out, _ = _run("stop the music", fast=Fast("take_photo", "none", **SURE), calls=calls, fast_s=0.3, calls_s=0.01)
    assert out.source == "luna" and out.calls == calls


def test_jev_failing_or_missing_falls_back_to_decisions_with_the_same_questions():
    fast = Fast("open_site", "x", **SURE)
    out, seen = _run("look at my ex feed", fast=fast, fast_error=RuntimeError("boom"), calls=[Call("ignore")])
    assert seen["classify"] == 1 and seen["fallback"] == 1 and out.calls == [Call("open_site", {"site": "x"})]
    out, seen = _run("look at my ex feed", fast=fast, typesafe=None, calls=[Call("ignore")])
    assert seen["classify"] == 0 and seen["fallback"] == 1 and out.calls == [Call("open_site", {"site": "x"})]


def test_a_failed_or_empty_tool_call_is_an_error_with_no_provider_text():
    with pytest.raises(DecideError) as err:
        _run("x", fast=None, calls_error=RuntimeError("the user said: secret words"))
    assert "secret" not in str(err.value) and "RuntimeError" in str(err.value)
    with pytest.raises(DecideError):
        _run("x", fast=None, calls=[])
    with pytest.raises(DecideError):
        asyncio.run(decide.decide("x", openai_key=None))


def test_the_message_carries_two_earlier_utterances_at_most():
    assert decide.said("c", ["x", "a", "b"]) == "Earlier: a\nEarlier: b\nNow: c"
    assert decide.said("c") == "Now: c"


def test_only_our_tool_names_and_argument_names_come_back():
    assert decide._checked("play_music", {"query": "jazz", "shell": "rm"}) == Call("play_music", {"query": "jazz"})
    assert decide._checked("run_shell", {"cmd": "x"}) is None
    assert decide._checked("take_photo", "no") is None


def test_the_request_bodies_match_the_benchmark(monkeypatch):
    sent = []

    class Reply:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class Client:
        async def post(self, url, json, headers):
            sent.append((url, json, headers))
            if url.endswith("/systemone"):
                a = {"route": {"choice": "open_site", "confidence": 0.9}, "site": {"choice": "x"}}
                return Reply({"answers": {**a, "req": {"noul": 0.8}, "multi": {"noul": 0.1}}})
            if url.endswith("/decisions"):
                rows = [
                    {"name": "route", "choice": "hide_card", "confidence": 0.9},
                    {"name": "site", "choice": "none"},
                    {"name": "req", "probability": 0.7},
                    {"name": "multi", "probability": 0.2},
                ]
                return Reply({"answers": rows})
            out = [
                {"type": "reasoning"},
                {"type": "function_call", "name": "volume", "arguments": '{"action": "set", "amount": 30}'},
                {"type": "function_call", "name": "nope", "arguments": "{}"},
                {"type": "function_call", "name": "shop", "arguments": "not json"},
            ]
            return Reply({"output": out})

    monkeypatch.setattr(decide, "client", lambda base: Client())

    async def go():
        return (
            await decide.jev("Now: a", "tk"),
            await decide.decisions("Now: a", "ok"),
            await decide.luna("Now: a", "ok"),
        )

    fast, second, calls = asyncio.run(go())
    assert fast == Fast("open_site", "x", 0.8, 0.9, 0.1, "jev")
    assert second == Fast("hide_card", "none", 0.7, 0.9, 0.2, "decisions")
    assert calls == [Call("volume", {"action": "set", "amount": 30})]
    (jev_url, jev_body, jev_head), (dec_url, dec_body, _), (luna_url, luna_body, _) = sent
    assert jev_url == "https://api.typesafe.ai/v1/systemone" and jev_head == {"Authorization": "Bearer tk"}
    assert jev_body["model"] == "jev-1.13.0" and set(jev_body["questions"]) == {"route", "site", "req", "multi"}
    # The classifier keeps its 12 routes; minimise is the tool caller's alone.
    assert "minimise" not in jev_body["questions"]["route"]["criteria"]
    assert len(jev_body["questions"]["route"]["criteria"]) == 12
    assert dec_url == "https://api.openai.com/v1/decisions" and [q["name"] for q in dec_body["questions"]] == [
        "route",
        "site",
        "req",
        "multi",
    ]
    assert luna_url == "https://api.openai.com/v1/responses"
    assert luna_body["reasoning"] == {"effort": "none"} and luna_body["service_tier"] == "fast"
    assert luna_body["tool_choice"] == "required" and luna_body["store"] is False
    # 13 since minimise (19 Dec).
    assert all(t["strict"] for t in luna_body["tools"]) and len(luna_body["tools"]) == 13


def test_a_sensitive_tool_needs_both_readers():
    calls = [Call("take_photo", {})]
    sure = Fast("take_photo", "none", **SURE)
    assert decide.agreed(decide.Decision(calls, "luna", {}, sure), "take_photo")
    for fast in (
        None,
        Fast("ignore", "none", **SURE),
        Fast("take_photo", "none", request=0.9, confidence=0.5, multi=0.1),
    ):
        assert not decide.agreed(decide.Decision(calls, "luna", {}, fast), "take_photo")
    # The classifier alone is one reader, and a call the tool caller did not make is none.
    assert not decide.agreed(decide.Decision(calls, "jev", {}, sure), "take_photo")
    assert not decide.agreed(decide.Decision([Call("ignore", {"reason": "unclear"})], "luna", {}, sure), "take_photo")


def test_the_classifier_is_waited_for_when_the_tool_caller_names_a_sensitive_tool():
    sure = Fast("close", "none", **SURE)
    out, _ = _run(
        "close it all",
        fast=sure,
        calls=[Call("close", {"what": "brave", "scope": "all_windows"})],
        fast_s=0.05,
        calls_s=0.01,
    )
    assert out.source == "luna" and out.fast == sure


def test_a_check_is_yes_only_for_a_clear_yes_and_any_failure_is_a_no():
    def ask(p=None, error=None):
        async def call(message, question, key):
            if error:
                raise error
            return p

        return call

    def sure(**kw):
        return asyncio.run(decide.sure("close brave", "q?", openai_key="o", typesafe_key="t", **kw))

    assert sure(ask=ask(0.97)) is True
    assert sure(ask=ask(0.6)) is False and sure(ask=ask(None)) is False
    # The first reader's answer stands: a clear no is not asked again.
    assert sure(ask=ask(0.1), fallback=ask(0.99)) is False
    # It failed: the second is asked; both failing is a no.
    assert sure(ask=ask(error=RuntimeError("secret text")), fallback=ask(0.95)) is True
    assert sure(ask=ask(error=RuntimeError("x")), fallback=ask(error=RuntimeError("y"))) is False
    assert asyncio.run(decide.sure("close brave", "q?", openai_key=None)) is False
    # The quit question has its own line, measured between real close
    # requests and the nearest non-request; every other question keeps 0.9.
    assert decide.QUIT_SURE_FROM < decide.SURE_FROM
    assert sure(ask=ask(0.87)) is False
    assert sure(ask=ask(0.87), yes_from=decide.QUIT_SURE_FROM) is True
    assert sure(ask=ask(0.78), yes_from=decide.QUIT_SURE_FROM) is False
    # That line was measured on the first reader only: the second, asked
    # because the first failed or has no key, keeps 0.9 (Codex on #762).
    quit_line = {"yes_from": decide.QUIT_SURE_FROM, "fallback": ask(0.87)}
    assert sure(ask=ask(error=TimeoutError()), **quit_line) is False
    assert asyncio.run(decide.sure("close brave", "q?", openai_key="o", typesafe_key=None, **quit_line)) is False
    assert sure(ask=ask(error=TimeoutError()), yes_from=decide.QUIT_SURE_FROM, fallback=ask(0.93)) is True


def test_the_classifier_is_waited_for_when_the_tool_caller_names_a_site():
    # Bot review on #705: the site's direct path reads both readers; a tool
    # caller that answers first must not lose the classifier's answer.
    calls = [Call("open_site", {"site": "example.org"})]
    other = Fast("open_site", "other", **SURE)
    out, _ = _run("take me to that page", fast=other, calls=calls, fast_s=0.05, calls_s=0.01)
    assert out.source == "luna" and out.calls == calls and out.fast == other


def test_music_may_be_asked_for_without_naming_any():
    schema = next(p for n, _, p in decide.TOOLS if n == "play_music")
    assert schema["properties"]["query"]["type"] == ["string", "null"]
    assert decide._checked("play_music", {"query": None}) == Call("play_music", {"query": None})


def test_the_classifier_is_waited_for_when_a_play_names_nothing_beside_other_calls():
    # Bot on #748: with the tool caller first, the play had no second word
    # and was dropped from "turn it down and play anything".
    calls = [Call("volume", {"action": "down", "amount": None}), Call("play_music", {"query": None})]
    heard = Fast("play_music", "none", **SURE)
    out, _ = _run("turn it down and play anything", fast=heard, calls=calls, fast_s=0.05, calls_s=0.01)
    assert out.source == "luna" and out.calls == calls and out.fast == heard
    # Round 56: music named beside another call needs that word as well.
    named = [calls[0], Call("play_music", {"query": "jazz"})]
    out, _ = _run("turn it down and play jazz", fast=heard, calls=named, fast_s=0.05, calls_s=0.01)
    assert out.calls == named and out.fast == heard
    # Alone, the tool caller is enough.
    out, _ = _run("play", fast=heard, calls=[Call("play_music", {"query": None})], fast_s=0.3, calls_s=0.01)
    assert out.fast is None


def test_the_share_for_playing_music_is_read_from_either_reader():
    assert decide._share({"play_music": 0.14, "shop": 0.6}, "play_music") == 0.14
    assert (
        decide._share(
            [{"value": "shop", "probability": 0.31}, {"value": "play_music", "probability": 0.04}], "play_music"
        )
        == 0.04
    )
    for missing in (None, {}, [], "x", {"play_music": True}, [{"value": "play_music"}]):
        assert decide._share(missing, "play_music") is None


def test_music_beside_other_calls_needs_the_first_reader_s_share_or_its_top_route():
    asked = lambda **k: decide.play_asked(Fast(k.pop("route", "shop"), "none", **{**SURE, **k}))  # noqa: E731
    assert asked(play=0.11) and asked(play=0.05) and asked(route="play_music")
    assert not asked(play=0.0) and not asked(play=0.04) and not asked() and not decide.play_asked(None)
    # The second reader spreads its shares over every route: its top route only.
    assert not asked(play=0.3, backend="decisions") and asked(route="play_music", backend="decisions")
