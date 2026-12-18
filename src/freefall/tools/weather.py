"""Weather as data, not web snippets (Sergio, 17 Dec: the weather card was messy).

A weather question about a listed city (tools/answer.py ``weather_place``)
gets a forecast from Open-Meteo (free, no key, no account) and becomes a
clean card: the temperature, a few words, an icon and the next hours. Only
the city's listed name and its coordinates leave the machine, never what
was said. Coordinates are looked up once per city and kept for the run.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time
from datetime import date, datetime, timedelta, timezone

import httpx

from ..providers._http import client

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT_S = 2.5

_coords: dict[str, tuple[float, float]] = {}


class WeatherError(RuntimeError):
    pass


# WMO weather interpretation codes (Open-Meteo ``weather_code``).
_CODES = {
    0: ("clear", "Clear", "Despejado"),
    1: ("clear", "Mostly clear", "Casi despejado"),
    2: ("cloud", "Partly cloudy", "Parcialmente nublado"),
    3: ("cloud", "Cloudy", "Nublado"),
    45: ("cloud", "Fog", "Niebla"),
    48: ("cloud", "Freezing fog", "Niebla helada"),
    51: ("rain", "Light drizzle", "Llovizna ligera"),
    53: ("rain", "Drizzle", "Llovizna"),
    55: ("rain", "Heavy drizzle", "Llovizna intensa"),
    56: ("rain", "Freezing drizzle", "Llovizna helada"),
    57: ("rain", "Freezing drizzle", "Llovizna helada"),
    61: ("rain", "Light rain", "Lluvia ligera"),
    63: ("rain", "Rain", "Lluvia"),
    65: ("rain", "Heavy rain", "Lluvia intensa"),
    66: ("rain", "Freezing rain", "Lluvia helada"),
    67: ("rain", "Freezing rain", "Lluvia helada"),
    71: ("snow", "Light snow", "Nieve ligera"),
    73: ("snow", "Snow", "Nieve"),
    75: ("snow", "Heavy snow", "Nieve intensa"),
    77: ("snow", "Snow grains", "Granizo fino"),
    80: ("rain", "Showers", "Chubascos"),
    81: ("rain", "Showers", "Chubascos"),
    82: ("rain", "Heavy showers", "Chubascos fuertes"),
    85: ("snow", "Snow showers", "Chubascos de nieve"),
    86: ("snow", "Snow showers", "Chubascos de nieve"),
    95: ("rain", "Thunderstorm", "Tormenta"),
    96: ("rain", "Thunderstorm, hail", "Tormenta con granizo"),
    99: ("rain", "Thunderstorm, hail", "Tormenta con granizo"),
}


def describe(code, day: bool = True, spanish: bool = False) -> tuple[str, str]:
    """(icon, words) for a WMO code. Clear at night shows the moon."""
    icon, en, es = _CODES.get(code if isinstance(code, int) else -1, ("cloud", "Mixed", "Variable"))
    if icon == "clear" and not day:
        icon = "moon"
    return icon, es if spanish else en


@dataclass
class Forecast:
    place: str
    when: str  # "" (now), "today", "tonight", "tomorrow", ...
    temp_c: int
    icon: str
    summary: str
    hours: list[dict] = field(default_factory=list)  # [{"t": "15:00", "icon": ..., "temp_c": 11}]
    ms: float = 0.0


def _round(v) -> int:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or v != v:
        raise WeatherError("bad temperature")
    return int(round(v))


async def _get(url: str, params: dict) -> dict:
    try:
        resp = await client(url).get(url, params=params, timeout=httpx.Timeout(TIMEOUT_S, connect=2.0))
    except httpx.HTTPError as exc:
        raise WeatherError(f"weather service unreachable: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise WeatherError(f"weather service: HTTP {resp.status_code}")
    try:
        body = resp.json()
    except ValueError:
        raise WeatherError("weather service: not JSON") from None
    if not isinstance(body, dict):
        raise WeatherError("weather service: unexpected reply")
    return body


async def coordinates(place: str, *, keep: bool = True) -> tuple[float, float]:
    """`keep=False`: for a lookup made before the request is accepted, a
    place already known is read but a new one is not remembered."""
    key = place.casefold()
    if key in _coords:
        return _coords[key]
    body = await _get(GEO_URL, {"name": place, "count": 1, "language": "en", "format": "json"})
    hits = body.get("results") or []
    if not hits or not isinstance(hits[0], dict):
        raise WeatherError("place not found")
    lat, lon = hits[0].get("latitude"), hits[0].get("longitude")
    if not all(isinstance(v, (int, float)) for v in (lat, lon)):
        raise WeatherError("place not found")
    spot = (float(lat), float(lon))
    if keep:
        _coords[key] = spot
    return spot


def _hour(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


def read(body: dict, place: str, when: str = "", spanish: bool = False, hours: int = 5) -> Forecast:
    """A Forecast from Open-Meteo's reply (current + hourly + daily, local time)."""
    try:
        cur = body["current"]
        hourly = body["hourly"]
        now = _hour(cur["time"])
        times = [_hour(t) for t in hourly["time"]]
        temps, codes, days = hourly["temperature_2m"], hourly["weather_code"], hourly.get("is_day") or []
        if not all(isinstance(rows, list) for rows in (temps, codes, days)):
            raise TypeError
    except (KeyError, TypeError, ValueError):
        raise WeatherError("weather service: unexpected reply") from None
    tomorrow = when in ("tomorrow", "mañana")
    if tomorrow:
        daily = body.get("daily") or {}
        try:
            hi, lo = _round(daily["temperature_2m_max"][1]), _round(daily["temperature_2m_min"][1])
            icon, words = describe(daily["weather_code"][1], True, spanish)
            day = _hour(daily["time"][1]).date()
        except (KeyError, IndexError, TypeError, ValueError):
            raise WeatherError("weather service: no forecast for tomorrow") from None
        pick = [i for i, t in enumerate(times) if t.date() == day and t.hour in (9, 12, 15, 18, 21)]
        low = "mín" if spanish else "low"
        summary = f"{words} · {low} {lo}°"
        temp = hi
    else:
        icon, summary = describe(cur.get("weather_code"), bool(cur.get("is_day", 1)), spanish)
        temp = _round(cur.get("temperature_2m"))
        pick = [i for i, t in enumerate(times) if t > now][:hours]
    strip = []
    for i in pick[:hours]:
        try:
            h_icon, _ = describe(codes[i], bool(days[i]) if i < len(days) else True, spanish)
            strip.append({"t": times[i].strftime("%H:%M"), "icon": h_icon, "temp_c": _round(temps[i])})
        except (IndexError, TypeError, ValueError, WeatherError):
            continue
    return Forecast(place, when, temp, icon, summary, strip)


# The last reply per city. One reply holds now, the next hours and tomorrow,
# so "and tomorrow?" after "weather in London" needs no second call; and when
# the service fails (17 Dec: one HTTP 503 cost a 3 s web fallback) a recent
# reply still answers. The service's own "current" values move every 15 min.
FRESH_S = 600.0  # served without asking again
STALE_S = 1800.0  # served only when asking again failed
_bodies: dict[tuple[float, float], tuple] = {}
_wall = time.time  # the wall clock; tests set their own


def _usable(held, today, age: float, limit: float) -> bool:
    """A kept reply may answer: young enough, and its first day is still
    today in its city. Its "tomorrow" is the day after that first day, so a
    reply kept across the city's midnight would show today as tomorrow."""
    return held is not None and age < limit and today is not None and held[2] == today


def _first_day(body: dict):
    """The date the reply's daily rows start on; None when it does not say."""
    try:
        return date.fromisoformat(body["daily"]["time"][0])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _city_day(body: dict):
    """The city's date now: this machine's clock moved by the reply's own
    UTC offset. Not the reply's `current.time`, which is the observation
    slot and can be a quarter of an hour behind the wall clock. None when
    the reply gives no usable offset."""
    offset = body.get("utc_offset_seconds") if isinstance(body, dict) else None
    if isinstance(offset, bool) or not isinstance(offset, (int, float)) or abs(offset) > 16 * 3600:
        return None
    return (datetime.fromtimestamp(_wall(), timezone.utc) + timedelta(seconds=offset)).date()


_PARAMS = {
    "current": "temperature_2m,weather_code,is_day",
    "hourly": "temperature_2m,weather_code,is_day",
    "daily": "temperature_2m_max,temperature_2m_min,weather_code",
    "forecast_days": 2,
    "timezone": "auto",
}


async def _ask(spot: tuple[float, float]) -> dict:
    return await _get(FORECAST_URL, {"latitude": f"{spot[0]:.4f}", "longitude": f"{spot[1]:.4f}", **_PARAMS})


def fresh(place: str) -> bool:
    """A reply for `place` is kept and would be served without asking
    again. Nothing is sent. For the lookup ahead: no call when this holds."""
    spot = _coords.get(place.casefold())
    held = _bodies.get(spot) if spot is not None else None
    if held is None:
        return False
    try:
        age = asyncio.get_running_loop().time() - held[0]
    except RuntimeError:
        return False
    return _usable(held, _city_day(held[1]), age, FRESH_S)


@dataclass(frozen=True)
class Early:
    """A reply fetched before the request was accepted (tools/ahead.py).
    Nothing of it is kept until `keep` is called for the accepted request."""

    place: str
    spot: tuple[float, float]
    fetched: float
    body: dict = field(compare=False)


async def fetch(place: str) -> Early:
    """Ask for `place` now and remember nothing: not the place's
    coordinates, not the reply. Only the listed city's name and its
    coordinates leave the machine, as for any forecast."""
    spot = await coordinates(place, keep=False)
    body = await _ask(spot)
    return Early(place, spot, asyncio.get_running_loop().time(), body)


def keep(early: Early | None) -> None:
    """The accepted request took an early reply: keep it as if `forecast`
    had fetched it then, under the time it was really fetched. A reply
    that cannot give both views, or is older than a kept one, is dropped,
    and `forecast` asks as usual."""
    if early is None:
        return
    try:
        read(early.body, early.place, "")
        read(early.body, early.place, "tomorrow")
    except WeatherError:
        return
    first = _first_day(early.body)
    if first is None or first != _city_day(early.body):
        return
    held = _bodies.get(early.spot)
    if held is not None and held[0] >= early.fetched:
        return
    _coords[early.place.casefold()] = early.spot
    _bodies[early.spot] = (early.fetched, early.body, first)


async def forecast(place: str, when: str = "", spanish: bool = False) -> Forecast:
    """Open-Meteo forecast for a listed city, local time, within TIMEOUT_S per call."""
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    spot = await coordinates(place)
    held = _bodies.get(spot)  # (fetched, reply, the date its daily rows start on)
    age = loop.time() - held[0] if held else 0.0
    today = _city_day(held[1]) if held else None
    out = None
    if _usable(held, today, age, FRESH_S):
        try:
            out = read(held[1], place, when, spanish)
        except WeatherError:
            out = None  # the kept reply lacks what is asked now: ask again
    if out is None:
        try:
            body = await _ask(spot)
            # Read inside the same guard: a reply that cannot give what was
            # asked is a failure like any other, and is never kept.
            out = read(body, place, when, spanish)
            read(body, place, "tomorrow" if when not in ("tomorrow", "mañana") else "", spanish)
        except WeatherError:
            if out is not None:
                pass  # gives what was asked, but not the other view: shown, not kept
            elif _usable(held, today, age, STALE_S):
                out = read(held[1], place, when, spanish)
            else:
                raise
        else:
            first = _first_day(body)
            if first is not None and first == _city_day(body):
                _bodies[spot] = (loop.time(), body, first)
    out.ms = (loop.time() - t0) * 1000
    return out
