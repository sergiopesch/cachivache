"""A listed city's forecast asked for at the pause (17 Dec, the 100x bar):
nothing of it is kept unless the request is accepted. Offline: synthetic
Open-Meteo replies through httpx's MockTransport."""

import asyncio

import httpx
import pytest

from freefall.tools import answer as answers
from freefall.tools import weather
from freefall.tools.ahead import AHEAD

from test_ahead import _fake_route, _Provider
from test_server import client, until
from test_weather_card import _age, _london, _with_transport
from test_weather_card import body as forecast_body


@pytest.fixture(autouse=True)
def _empty():
    AHEAD.carriers = 1  # as with the desktop app running
    yield
    AHEAD._items.clear()
    AHEAD.carriers = 0


def _weather_service(monkeypatch, replies=None):
    """Open-Meteo as a transport: every request made is in the list returned."""
    return _with_transport(_london(replies or (lambda: httpx.Response(200, json=forecast_body()))), monkeypatch)


def _forecasts(seen):
    return [r for r in seen if r.url.host == "api.open-meteo.com"]


def test_a_forecast_fetched_at_a_pause_keeps_nothing_until_the_request_is_accepted(monkeypatch):
    """17 Dec: the first forecast for a city costs about 0.3 s after the
    last word. Asked for at the pause instead, and only the city's name
    leaves. Words taken back leave no forecast and no coordinates behind."""
    seen = _weather_service(monkeypatch)

    async def run():
        assert answers.look_ahead("What's the weather in London?", None, None, today="t") == ["forecast"]
        assert answers.look_ahead("What's the weather in London tomorrow?", None, None, today="t") == []  # one call
        await asyncio.sleep(0.05)
        assert len(seen) == 2 and len(_forecasts(seen)) == 1
        assert dict(seen[0].url.params)["name"] == "London"
        assert "What" not in str(seen[0].url) + str(seen[1].url)  # the city, never his words
        assert weather._coords == {} and weather._bodies == {}
        AHEAD.stop()  # "never mind", or Stop
        assert weather._coords == {} and weather._bodies == {} and len(AHEAD) == 0
        assert not weather.fresh("London")

    asyncio.run(run())


def test_the_accepted_request_takes_the_early_forecast_and_asks_nobody_again(monkeypatch):
    seen = _weather_service(monkeypatch)

    async def none():
        return None

    async def run():
        answers.look_ahead("What's the weather in London?", None, None, today="t")
        await asyncio.sleep(0.05)
        asked = len(seen)
        weather.keep(await AHEAD.get(("forecast", "London"), none))
        fc = await weather.forecast("London")
        again = await weather.forecast("London", "tomorrow")
        assert len(seen) == asked == 2  # the city and one forecast, both at the pause
        assert fc.temp_c == 9 and again.temp_c == 13 and fc.ms < 50
        # Kept now: the next pause asks nobody either.
        assert weather.fresh("London")
        assert answers.look_ahead("What's the weather in London?", None, None, today="t") == []
        # Its ten minutes count from when it was fetched, as for any forecast.
        _age(weather.FRESH_S + 1)
        assert not weather.fresh("London")
        assert answers.look_ahead("What's the weather in London?", None, None, today="t") == ["forecast"]
        AHEAD.clear()

    asyncio.run(run())


def test_an_early_forecast_that_failed_or_cannot_be_read_leaves_the_usual_one(monkeypatch):
    replies = [
        httpx.Response(503),
        httpx.Response(200, json=forecast_body()),
        httpx.Response(200, json={"current": {}}),
    ]
    seen = _weather_service(monkeypatch, lambda: replies.pop(0))

    async def none():
        return None

    async def run():
        answers.look_ahead("What's the weather in London?", None, None, today="t")
        await asyncio.sleep(0.05)
        early = await AHEAD.get(("forecast", "London"), none)
        assert early is None  # the 503: nothing to keep
        weather.keep(early)
        assert (await weather.forecast("London")).temp_c == 9
        assert len(_forecasts(seen)) == 2
        # A reply that reads as nothing is never kept over the good one.
        _age(weather.FRESH_S + 1)
        answers.look_ahead("What's the weather in London?", None, None, today="t")
        await asyncio.sleep(0.05)
        kept = dict(weather._bodies)
        weather.keep(await AHEAD.get(("forecast", "London"), none))
        assert weather._bodies == kept

    asyncio.run(run())


def test_an_early_forecast_never_replaces_a_newer_kept_one(monkeypatch):
    _weather_service(monkeypatch)

    async def run():
        early = await weather.fetch("London")
        assert weather._bodies == {} and weather._coords == {}
        await asyncio.sleep(0.01)
        await weather.forecast("London")  # asked and kept after the early one
        kept = dict(weather._bodies)
        weather.keep(early)
        assert weather._bodies == kept and kept[early.spot][0] > early.fetched

    asyncio.run(run())


def test_a_peek_starts_the_forecast_and_the_spoken_request_shows_it_from_that_reply(monkeypatch):
    from freefall.server import session as session_mod

    seen = _weather_service(monkeypatch)
    provider = _Provider("ACT")
    _fake_route(monkeypatch, provider)
    monkeypatch.setattr(session_mod, "get_provider", lambda spec, cfg: provider)

    async def run():
        caps = ["open.app_only", "answers.disclosed", "lookups.ahead"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            assert s.look_ahead("Um, what's the weather in London?") == ["forecast"]
            await asyncio.sleep(0.05)
            assert len(seen) == 2 and provider.calls == 0 and weather._bodies == {}
            await s.start("Um, what's the weather in London?", user=True, stt_ms=4)
            said = await until(ws, "say")
            assert "London" in said["text"] and "9" in said["text"]
            assert len(seen) == 2 and provider.calls == 0  # nothing asked after the last word
            assert weather.fresh("London") and len(AHEAD) == 0

    asyncio.run(run())


def test_a_peek_without_the_answers_notice_starts_no_forecast(monkeypatch):
    seen = _weather_service(monkeypatch)

    async def run():
        async with client(platform="linux", capabilities=["lookups.ahead", "media.mpris"]) as (ws, s):
            s.cfg.answers = "fake:router"
            assert s.look_ahead("What's the weather in London?") == []
            await asyncio.sleep(0.02)
            assert seen == []

    asyncio.run(run())


@pytest.mark.parametrize("field", ["temperature_2m", "weather_code", "is_day"])
def test_an_early_reply_with_broken_hourly_rows_is_dropped_and_the_usual_forecast_answers(monkeypatch, field):
    """Codex on #519: `hourly.temperature_2m: null` raised TypeError out of
    `keep`, before the accepted request got its usual lookup."""
    bad = forecast_body()
    bad["hourly"][field] = None if field != "is_day" else 7
    replies = [httpx.Response(200, json=bad), httpx.Response(200, json=forecast_body())]
    seen = _weather_service(monkeypatch, lambda: replies.pop(0))

    async def run():
        early = await weather.fetch("London")
        weather.keep(early)
        assert weather._bodies == {} and weather._coords == {}
        assert (await weather.forecast("London")).temp_c == 9
        assert len(_forecasts(seen)) == 2 and weather.fresh("London")

    asyncio.run(run())


def test_the_wait_for_a_forecast_still_on_its_way_is_in_the_logged_time(monkeypatch, capsys):
    """Codex on #519: accepted 200 ms before the early reply came, the log
    said forecast=0ms."""
    from freefall.server import session as session_mod

    _weather_service(monkeypatch)
    real = weather.fetch

    async def slow(place):
        await asyncio.sleep(0.2)
        return await real(place)

    monkeypatch.setattr(weather, "fetch", slow)
    provider = _Provider("ACT")
    monkeypatch.setattr(session_mod, "get_provider", lambda spec, cfg: provider)

    async def run():
        caps = ["open.app_only", "answers.disclosed", "lookups.ahead"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            assert s.look_ahead("What's the weather in London?") == ["forecast"]
            await s.start("What's the weather in London?", user=True, stt_ms=4)
            await until(ws, "say")

    asyncio.run(run())
    import re

    line = re.search(r"weather: route=\d+ms forecast=(\d+)ms ahead=(\d+)ms", capsys.readouterr().err)
    assert line and int(line[1]) >= 180 and int(line[2]) >= 180
