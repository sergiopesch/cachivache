"""Weather as a forecast card (Sergio, 17 Dec: the weather card was messy).
Offline: synthetic Open-Meteo replies through httpx's MockTransport."""

import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from freefall.server.cards import weather_card
from freefall.tools import answer as answers
from freefall.tools import weather


def body(now="2026-12-17T09:15", code=61, is_day=1):
    times = [f"2026-12-17T{h:02d}:00" for h in range(24)] + [f"2026-12-18T{h:02d}:00" for h in range(24)]
    return {
        "utc_offset_seconds": 0,
        "current": {"time": now, "temperature_2m": 8.6, "weather_code": code, "is_day": is_day},
        "hourly": {
            "time": times,
            "temperature_2m": [5 + (i % 24) * 0.4 for i in range(48)],
            "weather_code": [3] * 48,
            "is_day": [1 if 8 <= i % 24 < 16 else 0 for i in range(48)],
        },
        "daily": {
            "time": ["2026-12-17", "2026-12-18"],
            "temperature_2m_max": [10.2, 12.7],
            "temperature_2m_min": [4.1, 6.4],
            "weather_code": [61, 0],
        },
    }


@pytest.mark.parametrize(
    "said,spot",
    [
        ("what's the weather in London", ("London", "", False)),
        ("What's the weather like in Madrid tomorrow?", ("Madrid", "tomorrow", False)),
        ("¿Qué tiempo hace en Madrid hoy?", ("Madrid", "hoy", True)),
        ("what's the weather in Atlantis", None),
        ("what's the weather in London tonight", None),
        ("what's the weather in London this weekend", None),
        ("¿Qué tiempo hace en Madrid esta noche?", None),
        ("qué tiempo hará en Madrid este fin de semana", None),
        ("qué tiempo hará en Madrid mañana", ("Madrid", "mañana", True)),
        ("what's the weather in London and book a table", None),
        # ThinkPad, 17 Dec: Whisper writes a spoken question with its lead-in and
        # its reason as one sentence; refused as unclear 20 of 20.
        ("Okay so, um, I was wondering what's the weather in Lisbon because we might go out.", ("Lisbon", "", False)),
        ("What's the weather in Lisbon, because we might go out.", ("Lisbon", "", False)),
        ("I wonder what the weather is like in Paris", ("Paris", "", False)),
        ("Do you know what's the weather in Madrid tomorrow?", ("Madrid", "tomorrow", False)),
        ("Can you tell me how's the weather in London today?", ("London", "today", False)),
        ("¿Qué tiempo hace en Madrid porque quiero salir?", ("Madrid", "", True)),
        # A reason that goes on to something else is not dropped.
        ("what's the weather in London because I want to go out and then book a table", None),
        ("I was wondering what's the weather in London this weekend because we might go out", None),
        ("what's the weather in Because", None),
        # Codex on #536: a tail that corrects or asks for more is not a reason.
        ("what's the weather in Lisbon because we might go out, actually make that Paris", None),
        ("what's the weather in Lisbon because we might go out, please play some jazz", None),
        ("what's the weather in Lisbon because we might go out but actually Paris", None),
        ("what's the weather in Lisbon because we might go out? What about Paris", None),
        ("qué tiempo hace en Madrid porque quiero salir, pon música", None),
        # And with no punctuation at all, as speech is often written.
        ("what's the weather in London because we might go out wait make that Paris", None),
        ("qué tiempo hace en Madrid porque quiero salir no en Barcelona", None),
        ("what's the weather in London because we might go out never mind", None),
    ],
)
def test_weather_place(said, spot):
    assert answers.weather_place(said) == spot


def test_now_and_the_next_hours():
    fc = weather.read(body(), "London")
    assert (fc.temp_c, fc.icon, fc.summary) == (9, "rain", "Light rain")
    assert [h["t"] for h in fc.hours] == ["10:00", "11:00", "12:00", "13:00", "14:00"]
    assert all(set(h) == {"t", "icon", "temp_c"} for h in fc.hours)


def test_clear_at_night_shows_the_moon_and_spanish_words():
    fc = weather.read(body(now="2026-12-17T22:00", code=0, is_day=0), "Madrid", spanish=True)
    assert (fc.icon, fc.summary) == ("moon", "Despejado")


def test_tomorrow_shows_its_high_low_and_daytime_hours():
    fc = weather.read(body(), "Madrid", "tomorrow")
    assert fc.temp_c == 13 and fc.summary == "Clear · low 6°" and fc.icon == "clear"
    assert [h["t"] for h in fc.hours] == ["09:00", "12:00", "15:00", "18:00", "21:00"]


@pytest.mark.parametrize("broken", [{}, {"current": {}}, {"current": {"time": "x"}, "hourly": {}}])
def test_a_broken_reply_is_an_error_not_a_card(broken):
    with pytest.raises(weather.WeatherError):
        weather.read(broken, "London")


def test_the_card_holds_only_the_place_asked_for():
    card = weather_card(weather.read(body(), "London"), cid="c_w")
    assert card["kind"] == "info" and card["title"] == "London" and card["private"] is False
    d = card["data"]
    assert d["variant"] == "weather" and d["now"] == {"temp_c": 9, "summary": "Light rain", "icon": "rain"}
    assert d["text"] == "London: 9°C, light rain" and len(d["hours"]) == 5
    assert "sources" not in d


def test_card_validates_against_the_stage_schema():
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    from freefall.server.stage import card_message

    spec = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "stage.v1.json").read_text())
    msg = card_message(weather_card(weather.read(body(), "Madrid", "tomorrow")))
    assert not list(Draft202012Validator(spec).iter_errors(msg))


def _with_transport(handler, monkeypatch):
    seen = []

    def wrap(request):
        seen.append(request)
        return handler(request)

    c = httpx.AsyncClient(transport=httpx.MockTransport(wrap))
    monkeypatch.setattr(weather, "client", lambda url: c)
    monkeypatch.setattr(weather, "_coords", {})
    monkeypatch.setattr(weather, "_bodies", {})
    CLOCK[0] = datetime(2026, 12, 17, 9, 17, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(weather, "_wall", lambda: CLOCK[0])
    return seen


CLOCK = [0.0]  # the wall clock the cache reads, set by each test


def test_forecast_looks_the_city_up_once_and_sends_only_its_name_and_coordinates(monkeypatch):
    def h(r):
        if r.url.host.startswith("geocoding"):
            return httpx.Response(200, json={"results": [{"latitude": 51.5085, "longitude": -0.1257}]})
        return httpx.Response(200, json=body())

    seen = _with_transport(h, monkeypatch)

    async def go():
        await weather.forecast("London")
        return await weather.forecast("London", "tomorrow")

    fc = asyncio.run(go())
    assert fc.temp_c == 13
    hosts = [r.url.host for r in seen]
    # One reply holds today and tomorrow: the second question asks nobody.
    assert hosts.count("geocoding-api.open-meteo.com") == 1 and hosts.count("api.open-meteo.com") == 1
    assert dict(seen[0].url.params)["name"] == "London"
    assert dict(seen[1].url.params)["latitude"] == "51.5085"


def test_a_recent_forecast_answers_when_the_service_fails_and_an_old_one_does_not(monkeypatch):
    """17 Dec: one HTTP 503 from the weather service cost a 3 s web answer.
    Within ten minutes nothing is asked again; after that a failure is
    covered by the last reply for half an hour, then reported as before."""
    up = [True]

    def h(r):
        if r.url.host.startswith("geocoding"):
            return httpx.Response(200, json={"results": [{"latitude": 51.5085, "longitude": -0.1257}]})
        return httpx.Response(200, json=body()) if up[0] else httpx.Response(503)

    seen = _with_transport(h, monkeypatch)

    async def go():
        loop = asyncio.get_running_loop()
        first = await weather.forecast("London")
        up[0] = False
        spot = next(iter(weather._bodies))

        def aged(seconds):
            weather._bodies[spot] = (loop.time() - seconds, *weather._bodies[spot][1:])

        aged(weather.FRESH_S - 5)
        fresh = await weather.forecast("London", "tomorrow")
        asked = len(seen)
        aged(weather.FRESH_S + 5)
        covered = await weather.forecast("London")
        assert len(seen) == asked + 1  # it did ask; the answer was a 503
        aged(weather.STALE_S + 5)
        with pytest.raises(weather.WeatherError):
            await weather.forecast("London")
        return first, fresh, covered, asked

    first, fresh, covered, asked = asyncio.run(go())
    assert asked == 2  # the city, then one forecast
    assert covered.temp_c == first.temp_c and fresh.when == "tomorrow"


def _london(replies):
    """A transport that answers the city lookup, then `replies()` each time."""

    def h(r):
        if r.url.host.startswith("geocoding"):
            return httpx.Response(200, json={"results": [{"latitude": 51.5085, "longitude": -0.1257}]})
        return replies()

    return h


def _age(seconds):
    """Make the kept London reply `seconds` old on the loop's clock."""
    loop = asyncio.get_running_loop()
    spot = next(iter(weather._bodies))
    weather._bodies[spot] = (loop.time() - seconds, *weather._bodies[spot][1:])


def test_an_unreadable_reply_is_a_failure_the_kept_forecast_covers(monkeypatch):
    """Codex on #453: a 200 reply with an empty forecast raised past the
    kept one. It is a failure like a 503: the kept reply answers."""
    replies = [httpx.Response(200, json=body()), httpx.Response(200, json={"current": {}})]
    _with_transport(_london(lambda: replies.pop(0)), monkeypatch)

    async def go():
        first = await weather.forecast("London")
        _age(weather.FRESH_S + 50)
        return first, await weather.forecast("London")

    first, covered = asyncio.run(go())
    assert covered.temp_c == first.temp_c and not replies


def test_a_reply_without_tomorrow_is_shown_for_now_but_not_kept(monkeypatch):
    half = body()
    del half["daily"]
    replies = [httpx.Response(200, json=half), httpx.Response(200, json=body())]
    seen = _with_transport(_london(lambda: replies.pop(0)), monkeypatch)

    async def go():
        now = await weather.forecast("London")
        assert weather._bodies == {}  # it could not answer "tomorrow": not kept
        return now, await weather.forecast("London", "tomorrow")

    now, tomorrow = asyncio.run(go())
    assert now.temp_c == 9 and tomorrow.temp_c == 13
    assert [r.url.host for r in seen].count("api.open-meteo.com") == 2


@pytest.mark.parametrize("service_up", [True, False])
@pytest.mark.parametrize("age", [240, weather.FRESH_S + 180])
def test_a_forecast_kept_across_the_citys_midnight_is_never_reused(monkeypatch, service_up, age):
    """Fetched at 23:58 on the wall clock, asked again after midnight: the
    kept reply's "tomorrow" is now today. The reply's own `current.time` is
    the 23:45 observation slot, so the date comes from the wall clock, not
    from it (Codex on #453). It is asked again; when the service is down
    the failure is reported, never yesterday's days."""
    late = body(now="2026-12-17T23:45")
    replies = [httpx.Response(200, json=late)]
    replies.append(httpx.Response(200, json=body()) if service_up else httpx.Response(503))
    seen = _with_transport(_london(lambda: replies.pop(0)), monkeypatch)

    async def go():
        CLOCK[0] = datetime(2026, 12, 17, 23, 58, tzinfo=timezone.utc).timestamp()
        await weather.forecast("London")
        assert weather._bodies
        _age(age)
        CLOCK[0] += age
        return await weather.forecast("London", "tomorrow")

    if service_up:
        assert asyncio.run(go()).when == "tomorrow"
    else:
        with pytest.raises(weather.WeatherError):
            asyncio.run(go())
    assert [r.url.host for r in seen].count("api.open-meteo.com") == 2


def test_the_citys_own_offset_decides_its_day(monkeypatch):
    """Madrid is an hour ahead: at 23:30 UTC it is already the 18th there,
    so a reply whose days start on the 17th is not kept, and one fetched at
    22:30 UTC stops being used once Madrid passes midnight."""
    madrid = body() | {"utc_offset_seconds": 3600}
    seen = _with_transport(_london(lambda: httpx.Response(200, json=madrid)), monkeypatch)

    async def go():
        CLOCK[0] = datetime(2026, 12, 17, 22, 30, tzinfo=timezone.utc).timestamp()
        await weather.forecast("London")
        await weather.forecast("London")
        kept = [r.url.host for r in seen].count("api.open-meteo.com")
        CLOCK[0] += 1900
        _age(300)
        await weather.forecast("London")
        return kept

    assert asyncio.run(go()) == 1
    assert [r.url.host for r in seen].count("api.open-meteo.com") == 2


@pytest.mark.parametrize("offset", [None, "3600", True, 10**6])
def test_a_reply_with_no_usable_offset_is_shown_but_never_kept(monkeypatch, offset):
    odd = body() | {"utc_offset_seconds": offset}
    _with_transport(_london(lambda: httpx.Response(200, json=odd)), monkeypatch)
    assert asyncio.run(weather.forecast("London")).temp_c == 9
    assert weather._bodies == {}


def test_a_reply_that_cannot_be_read_is_never_kept(monkeypatch):
    def h(r):
        if r.url.host.startswith("geocoding"):
            return httpx.Response(200, json={"results": [{"latitude": 51.5085, "longitude": -0.1257}]})
        return httpx.Response(200, json={"current": {}})

    _with_transport(h, monkeypatch)
    with pytest.raises(weather.WeatherError):
        asyncio.run(weather.forecast("London"))
    assert weather._bodies == {}


@pytest.mark.parametrize(
    "reply",
    [httpx.Response(503), httpx.Response(200, text="nope"), httpx.Response(200, json={"results": []})],
)
def test_service_failures_raise_weather_error(monkeypatch, reply):
    _with_transport(lambda r: reply, monkeypatch)
    with pytest.raises(weather.WeatherError):
        asyncio.run(weather.forecast("Paris"))


def test_answer_hands_a_listed_city_weather_question_to_the_forecast():
    async def no_search(*a, **kw):
        raise AssertionError("web search")

    out = asyncio.run(
        answers.answer(
            "what's the weather in London tomorrow",
            None,
            "k",
            today="t",
            search=no_search,
            speculate=True,
            weather=True,
        )
    )
    assert (out.kind, out.query, out.text) == ("weather", "London", "tomorrow")


def test_session_shows_the_forecast_card_and_falls_back_to_the_web_when_the_service_fails(monkeypatch):
    from test_answers import _stage_session_answer

    async def ok(place, when="", spanish=False):
        return weather.read(body(), place, when, spanish)

    monkeypatch.setattr(weather, "forecast", ok)
    real = answers.answer
    calls = []

    async def spy(*a, **kw):
        calls.append(kw.get("weather"))
        if kw.get("weather"):
            return await real(*a, **kw)
        return answers.Outcome("search", "Web answer.", "weather London", [], {"route": 1.0})

    seen, shown, _ = _stage_session_answer(monkeypatch, True, spy)
    cards = [m for m in shown if m.get("type") == "card"]
    assert [c["data"].get("variant") for c in cards] == ["weather"] and calls == [True]

    async def down(place, when="", spanish=False):
        raise weather.WeatherError("weather service: HTTP 503")

    monkeypatch.setattr(weather, "forecast", down)
    calls.clear()
    seen, shown, _ = _stage_session_answer(monkeypatch, True, spy)
    cards = [m for m in shown if m.get("type") == "card"]
    assert calls == [True, False] and cards[-1]["kind"] == "answer"


def test_a_slow_forecast_stops_at_the_task_limit_and_starts_nothing_new(monkeypatch):
    from freefall.config import Config

    from test_answers import _events, _send, _session

    calls = []

    async def slow(place, when="", spanish=False):
        calls.append("forecast")
        await asyncio.sleep(5)

    real = answers.answer

    async def spy(*a, **kw):
        calls.append(("answer", kw.get("weather")))
        return await real(*a, **kw)

    monkeypatch.setattr(weather, "forecast", slow)
    monkeypatch.setattr(answers, "answer", spy)

    async def go():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router", max_seconds=0.3)
        async with _session(cfg, "dry-run") as (ws, s):
            await _send(ws, "input.text.append", text="what's the weather in London")
            return await _events(ws)

    seen = asyncio.run(go())
    assert calls == [("answer", True), "forecast"]
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["search"]
    assert not any(e["type"] == "computer.commands" for e in seen)


@pytest.mark.parametrize(
    "said,requests",
    [
        # ThinkPad round 15: the correction was refused as unclear.
        ("What's the weather in Madrid? Wait, make that Paris.", ["What's the weather in Paris?"]),
        ("What's the weather in Madrid tomorrow? No, Paris.", ["What's the weather in Paris tomorrow?"]),
        ("What's the weather in Madrid? Actually, I meant Lisbon.", ["What's the weather in Lisbon?"]),
        ("What's the weather in Madrid? Sorry, in Paris tomorrow.", ["What's the weather in Paris tomorrow?"]),
        ("What's the weather in Madrid tomorrow? Sorry, today.", ["What's the weather in Madrid today?"]),
        ("Will it rain in London? I mean Dublin.", ["What's the weather in Dublin?"]),
        ("¿Qué tiempo hace en Madrid? No, en Barcelona.", ["¿Qué tiempo hace en Barcelona?"]),
        ("What's the weather in Madrid? No, Paris. No, Rome.", ["What's the weather in Rome?"]),
        (
            "Okay so, what's the weather in Madrid? Wait, no, make that Paris. And play some jazz.",
            ["What's the weather in Paris?", "play some jazz."],
        ),
        # Anything that is not a correction word and a listed city or day
        # still asks for a repeat.
        ("What's the weather in Madrid? Wait.", None),
        ("What's the weather in Madrid? No.", None),
        ("What's the weather in Madrid? No, play some music.", None),
        ("What's the weather in Madrid? No, Springfield.", None),
        ("What's the weather in Madrid? No, this weekend.", None),
        ("What's the weather in Madrid? Actually never mind.", None),
        ("What's the weather in Madrid? No, Paris and Rome.", None),
        # Codex on #561: a correction that starts and cannot be rebuilt
        # refuses everything, also after one that was honoured.
        (
            "What's the weather in Madrid? No, Paris. Make that Paris and play music.",
            ["What's the weather in Paris?", "play music."],
        ),
        ("¿Qué tiempo hace en Madrid? No, en Barcelona. Quise decir Springfield.", None),
        ("What's the weather in Madrid? No, Paris. Make that Springfield.", None),
        ("What's the weather in Madrid? Make it Springfield.", None),
        (
            "What's the weather in Madrid? Quiero decir Paris y pon música.",
            ["What's the weather in Paris?", "pon música."],
        ),
        ("What's the weather in Madrid? Perdon, Springfield.", None),
        ("What's the weather in Madrid? I meant the other one.", None),
        ("What's the weather in Madrid? No, Paris. Nope.", None),
        ("What's the weather in Madrid? No, Paris. Make that paris and play music.", None),
        (
            "What's the weather in Madrid? No, Paris. Make it tomorrow and play music.",
            ["What's the weather in Paris tomorrow?", "play music."],
        ),
        ("What's the weather in Madrid? No, Paris. Make that this weekend.", None),
        (
            "What's the weather in Madrid? No, Paris. Make that, Paris and play music.",
            ["What's the weather in Paris?", "play music."],
        ),
        ("What's the weather in Madrid? make it, springfield", None),
        ("What's the weather in Madrid? Make it louder.", ["What's the weather in Madrid?", "Make it louder."]),
        (
            "What's the weather in Madrid? Make it a bit quieter.",
            ["What's the weather in Madrid?", "Make it a bit quieter."],
        ),
        # ThinkPad round 17: Whisper joins the correction and the next
        # request with a comma. Only an action from the closed list follows.
        (
            "What's the weather in Madrid? No, Paris, and play some jazz.",
            ["What's the weather in Paris?", "play some jazz."],
        ),
        (
            "What's the weather in Madrid tomorrow? Sorry, Lisbon and then turn the volume down.",
            ["What's the weather in Lisbon tomorrow?", "turn the volume down."],
        ),
        ("What's the weather in Madrid? No, Paris, and book a table.", None),
        ("What's the weather in Madrid? No, Paris and Rome.", None),
        ("What's the weather in Madrid? No, Paris, and play it again.", None),
        ("What's the weather in Madrid? No, Paris, and play some jazz and open Firefox.", None),
        ("What's the weather in Madrid? No, Springfield, and play some jazz.", None),
        # Codex on #573: one action only, and nothing after it.
        ("What's the weather in Madrid? No, Paris, and play some music, open Firefox.", None),
        ("What's the weather in Madrid? No, Paris, and play some music, book a table.", None),
        ("What's the weather in Madrid? No, Paris, and play some music. Turn the volume down. Pause.", None),
        ("What's the weather in Madrid? No, Paris, and play some music. Pause.", None),
        ("What's the weather in Madrid? No, Paris, and play some music,open Firefox.", None),
        (
            "Turn the volume up. Play some music. What's the weather in Madrid? No, Paris, and turn the volume down.",
            None,
        ),
        (
            "Turn the volume up and play some music. What's the weather in Madrid? No, Paris, and turn the volume down.",
            None,
        ),
        ("Turn the volume up. What's the weather in Madrid? No, Paris, and turn the volume down.", None),
        (
            "I was thinking, turn the volume up and play some music. "
            "What's the weather in Madrid? No, Paris, and turn the volume down.",
            None,
        ),
        (
            "Then turn the volume up. Then play some music. "
            "What's the weather in Madrid? No, Paris, and turn the volume down.",
            None,
        ),
        # Chatter before the question does not count as a request.
        (
            "It looks grey outside. What's the weather in Madrid? No, Paris, and play some jazz.",
            ["What's the weather in Paris?", "play some jazz."],
        ),
        # A request of its own after a valid correction still runs.
        (
            "What's the weather in Madrid? No, Paris. Play some jazz.",
            ["What's the weather in Paris?", "Play some jazz."],
        ),
        # "nice" is not the city unless it is written as a name.
        ("What's the weather in Madrid? No, nice.", None),
        ("What's the weather in Madrid? No, Nice.", ["What's the weather in Nice?"]),
        # Not a correction: the question stands as asked.
        ("What's the weather in Madrid? Paris.", ["What's the weather in Madrid?"]),
        ("What's the weather in Madrid? Rather nice.", None),
        # Only a weather question in the fixed grammar is corrected this way.
        ("Who won the race in Madrid? Wait, make that Paris.", None),
        ("Play some jazz. No, Paris.", None),
    ],
)
def test_a_city_or_day_put_right_in_the_next_sentence_is_the_question_asked(said, requests):
    assert answers.spoken_requests(said) == requests
    one = requests[0] if requests and len(requests) == 1 else None
    assert answers.spoken_clause(said) == one
