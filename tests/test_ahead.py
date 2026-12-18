"""Lookups started on the words so far (Sergio, 17 Dec 20:54 UTC)."""

import asyncio
import contextlib

import pytest

from freefall.tools import answer as answers
from freefall.tools import spotify, weather, web
from freefall.tools.ahead import AHEAD, MAX_ENTRIES, Ahead

from test_server import ack, client, send, until


@pytest.fixture(autouse=True)
def _empty():
    # As with the desktop app running: one standby session on the brain.
    # The tests about its absence set their own.
    AHEAD.carriers = 1
    yield
    AHEAD._items.clear()
    AHEAD.carriers = 0


def test_a_lookup_started_ahead_is_taken_once_and_not_run_again():
    async def run():
        ahead, calls = Ahead(), []

        async def lookup():
            calls.append(1)
            await asyncio.sleep(0.01)
            return "found"

        assert ahead.start(("spotify", "jazz"), lookup)
        assert not ahead.start(("spotify", "jazz"), lookup)  # the same words: one lookup
        assert await ahead.get(("spotify", "jazz"), lookup) == "found"
        assert calls == [1] and len(ahead) == 0
        assert await ahead.get(("spotify", "jazz"), lookup) == "found"  # nothing held: as before
        assert calls == [1, 1]

    asyncio.run(run())


def test_a_lookup_that_failed_early_gets_its_usual_try():
    async def run():
        ahead = Ahead()

        async def broken():
            raise spotify.SpotifyError("HTTP 503")

        async def works():
            return "found"

        ahead.start(("spotify", "jazz"), broken)
        await asyncio.sleep(0)
        assert await ahead.get(("spotify", "jazz"), works) == "found"

    asyncio.run(run())


def test_an_unused_lookup_is_cancelled_when_its_time_is_up_and_the_store_is_bounded(monkeypatch):
    async def run():
        # A pause during setup must not expire a lookup before we test
        # capacity. Keep the real event loop and advance only its clock.
        loop = asyncio.get_running_loop()
        now = loop.time()
        monkeypatch.setattr(loop, "time", lambda: now)
        ahead, cancelled = Ahead(ttl=0.02), []

        async def advance(seconds):
            # Run all timers due by the new time, including the cancelled
            # lookups they wake, before checking the store.
            nonlocal now
            reached = asyncio.Event()
            loop.call_later(seconds, reached.set)
            now += seconds
            await reached.wait()

        async def slow(n):
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.append(n)
                raise

        for n in range(MAX_ENTRIES + 2):
            ahead.start(("search", n), lambda n=n: slow(n))
            await asyncio.sleep(0)  # each one is under way before the next
        await advance(0.01)
        assert len(ahead) == MAX_ENTRIES
        assert sorted(cancelled) == [0, 1]  # the oldest made room
        await advance(0.011)
        assert len(ahead) == 0 and len(cancelled) == MAX_ENTRIES + 2

    asyncio.run(run())


def test_a_stop_while_waiting_for_a_lookup_cancels_it():
    async def run():
        ahead, state = Ahead(), []

        async def slow():
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                state.append("cancelled")
                raise

        ahead.start(("route", "q"), slow)
        waiter = asyncio.create_task(ahead.get(("route", "q"), slow))
        await asyncio.sleep(0.01)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await asyncio.sleep(0)
        assert state == ["cancelled"]

    asyncio.run(run())


def test_a_lookup_for_words_taken_back_never_serves_the_next_utterance():
    """ThinkPad, 17 Dec: "What's the weather in Berlin? Never mind." and
    the same question 1.5 s later was answered from the first one's
    lookup. Each utterance takes only what was started on its own words."""

    async def run():
        ahead, calls = Ahead(), []

        async def lookup():
            calls.append(len(calls))
            return calls[-1]

        ahead.start(("forecast", "Berlin"), lookup)  # a peek of the first utterance
        ahead.heard()  # its end: "never mind", nothing takes it
        await asyncio.sleep(0)
        assert len(ahead) == 1  # still its own, until the next utterance
        # The next utterance says it again: its peek asks afresh.
        assert ahead.start(("forecast", "Berlin"), lookup)
        ahead.heard()
        assert await ahead.get(("forecast", "Berlin"), lookup) == 1 and calls == [0, 1]
        # With no peek of its own, the next utterance finds nothing held.
        ahead.start(("spotify", "jazz"), lookup)
        ahead.heard()
        ahead.heard()
        assert len(ahead) == 0
        assert await ahead.get(("spotify", "jazz"), lookup) == 2  # cancelled before it ran; asked now

    asyncio.run(run())


class _Provider:
    name = "fake"
    model = "router"

    def __init__(self, reply):
        self.reply, self.calls = reply, 0


def _fake_route(monkeypatch, provider):
    async def complete(p, system, user, max_tokens, on_text=None):
        p.calls += 1
        await asyncio.sleep(0.01)
        return p.reply

    monkeypatch.setattr(answers, "_complete", complete)


def test_the_router_call_and_search_started_ahead_are_the_ones_the_request_uses(monkeypatch):
    provider = _Provider("SEARCH tallest building in the world")
    _fake_route(monkeypatch, provider)
    searched = []

    async def search(q, key):
        searched.append(q)
        return [web.Result("Burj Khalifa", "https://example.org/b", "828 m")]

    async def run():
        request = "What is the tallest building in the world?"
        started = answers.look_ahead(request, provider, "k", today="today", search=search, early_questions=True)
        assert started == ["search", "route"]
        await asyncio.sleep(0.05)  # he is still speaking: both finish meanwhile
        assert provider.calls == 1 and len(searched) == 1
        shown = []
        monkeypatch.setattr(answers, "_complete", _answer_text)
        out = await answers.answer(
            request,
            provider,
            "k",
            today="later",
            search=search,
            early_questions=True,
            partial=lambda *a: shown.append(a),
        )
        assert out is not None and out.kind == "search"
        assert provider.calls == 1 and len(searched) == 1  # neither ran again
        assert out.ms["route"] < 10

    asyncio.run(run())


async def _answer_text(p, system, user, max_tokens):
    return "828 metres."


@pytest.mark.parametrize(
    "request_,kinds",
    [
        ("What's the weather in London?", ["forecast"]),  # the city's forecast, not the router
        ("What's the weather in London this weekend?", ["search"]),  # no forecast card: the web search
        ("Show me black jackets from Zara", []),  # the shop cache is its own
        ("And tomorrow?", []),  # a follow-up needs the previous question
        ("Open the calculator and type hello", ["route"]),  # not a plain question: router only
    ],
)
def test_what_is_and_is_not_started_ahead(monkeypatch, request_, kinds):
    provider = _Provider("ACT")
    _fake_route(monkeypatch, provider)

    async def search(q, key):
        return []

    async def fetch(place):
        return None

    monkeypatch.setattr(weather, "fetch", fetch)

    async def run():
        assert answers.look_ahead(request_, provider, "k", today="t", search=search, early_questions=True) == kinds
        AHEAD.clear()

    asyncio.run(run())


class _Music:
    def __init__(self):
        self.words, self.kept_by_find, self.kept_words = [], [], []

    async def find(self, words, *, keep=True):
        self.words.append(words)
        self.kept_by_find.append(keep)
        await asyncio.sleep(0.01)
        return spotify.Found("spotify:playlist:" + "a" * 22, "House", "playlist")

    def keep(self, words, found):
        self.kept_words.append(words)

    def kept(self, words):
        return None


@pytest.mark.parametrize(
    "heard,searched",
    [
        ("Okay so, um, play some house music.", ["house music"]),
        ("That was nice. Playhouse music.", ["house music"]),
        ("Turn the volume down.", []),  # an instant line needs no lookup
        ("Play jazz. Never mind.", []),  # withdrawn in what was heard: nothing leaves
        ("Yeah it was a long day, the meeting ran over again.", []),  # no request
        ("Stop.", []),
        ('Type "play some jazz"', []),
    ],
)
def test_the_spotify_search_starts_on_a_peek_and_the_request_reuses_it(monkeypatch, heard, searched):
    music = _Music()
    monkeypatch.setattr(spotify, "_shared", [music])

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed", "lookups.ahead"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = ""
            s.look_ahead(heard)
            await asyncio.sleep(0.03)
            assert music.words == searched
            if searched:
                await s.start(heard, user=True, stt_ms=4)
                await until(ws, "computer.commands")
                assert music.words == searched  # one search, not two

    asyncio.run(run())


def test_typed_text_never_takes_a_lookup_started_on_speech(monkeypatch):
    """Codex on #519: a search left by words taken back was reused by the
    same request typed within its 20 s."""
    music = _Music()
    monkeypatch.setattr(spotify, "_shared", [music])

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed", "lookups.ahead"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = ""
            assert s.look_ahead("Play some house music.") == ["spotify"]
            await asyncio.sleep(0.03)
            AHEAD.heard()  # the utterance ended without taking it
            await send(ws, "input.text.append", text="Play some house music.")
            await until(ws, "computer.commands")
            assert music.words == ["house music", "house music"] and len(AHEAD) == 0

    asyncio.run(run())


def test_nothing_is_looked_up_ahead_in_guide_mode(monkeypatch):
    music = _Music()
    monkeypatch.setattr(spotify, "_shared", [music])

    async def run():
        async with client(platform="linux", capabilities=["lookups.ahead", "media.mpris"]) as (ws, s):
            s.mode = "guide"
            assert s.look_ahead("Play some house music.") == []
            await asyncio.sleep(0.02)
            assert music.words == []

    asyncio.run(run())


@pytest.mark.parametrize(
    "caps,spotify_calls,router_calls",
    [
        (["lookups.ahead", "media.mpris", "answers.disclosed"], 1, 1),
        # Each check stands alone, as for the request itself (Codex on #507).
        (["lookups.ahead", "answers.disclosed"], 0, 1),  # this client plays no Spotify items
        (["lookups.ahead", "media.mpris"], 1, 0),  # this client does not say where answers are sent
        (["lookups.ahead"], 0, 0),
        # No lookups.ahead: a Guide or Private listener, or an older client.
        # The second list is what such a peek really sends (runner::peek_over).
        (["media.mpris", "answers.disclosed"], 0, 0),
        (["ax.query", "answers.disclosed", "capture.after_ts", "requests.queue"], 0, 0),
    ],
)
def test_a_peek_starts_only_what_its_client_declared(monkeypatch, caps, spotify_calls, router_calls):
    from freefall.server import session as session_mod

    music = _Music()
    monkeypatch.setattr(spotify, "_shared", [music])
    provider = _Provider("SEARCH tallest building in the world")
    _fake_route(monkeypatch, provider)
    monkeypatch.setattr(session_mod, "get_provider", lambda spec, cfg: provider)
    entered = []
    real = answers.look_ahead
    # Brave is started inside answers.look_ahead: not entered, not searched.
    monkeypatch.setattr(answers, "look_ahead", lambda *a, **k: entered.append(1) or real(*a, **k))

    async def run():
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            s.cfg.answers_early_search = True
            assert s.music_search_ok() == ("media.mpris" in caps)
            s.look_ahead("Play some house music.")
            s.look_ahead("What is the tallest building in the world?")
            await asyncio.sleep(0.05)
            assert len(music.words) == spotify_calls
            assert provider.calls == router_calls
            assert len(entered) == router_calls

    asyncio.run(run())


def test_a_music_request_never_goes_to_the_answer_model_ahead(monkeypatch):
    """Without media on the peek's session the request is still an instant
    line on the listening client: the words must not reach the router."""
    from freefall.server import session as session_mod

    monkeypatch.setattr(spotify, "_shared", [_Music()])
    provider = _Provider("ACT")
    _fake_route(monkeypatch, provider)
    monkeypatch.setattr(session_mod, "get_provider", lambda spec, cfg: provider)

    async def run():
        async with client(platform="linux", capabilities=["lookups.ahead", "answers.disclosed"]) as (ws, s):
            s.cfg.answers = "fake:router"
            for heard in ("Play some house music.", "Pause the music.", "Turn the volume down.", "What's playing?"):
                assert s.look_ahead(heard) == []
            await asyncio.sleep(0.03)
            assert provider.calls == 0

    asyncio.run(run())


class _SlowSTT:
    """Speech to text that answers only when the test lets it."""

    def __init__(self, text):
        self.text, self.go, self.done = text, asyncio.Event(), 0

    async def transcribe(self, pcm, rate):
        await self.go.wait()
        self.done += 1
        return self.text


def _peek_rig(monkeypatch):
    from freefall.audio import speculative

    monkeypatch.setattr(speculative, "SPECULATIVE", speculative.Speculative())
    monkeypatch.setattr("freefall.server.session.SPECULATIVE", speculative.SPECULATIVE)
    stt = _SlowSTT("Play some house music.")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: stt)
    music = _Music()
    monkeypatch.setattr(spotify, "_shared", [music])
    return stt, music


_SPEECH = b"\x00\x10\x00\xf0" * 12000
_CAPS = ["media.mpris", "answers.disclosed", "lookups.ahead"]


@pytest.mark.parametrize("stop", ["none", "session", "after close", "control, no app"])
def test_a_stop_before_the_words_are_in_starts_no_lookup(monkeypatch, stop):
    """Codex on #507: the transcript of a peek can come in after a Stop. The
    peek's own short session ending is not a Stop and must still look ahead."""
    from freefall.config import Config
    from freefall.server import Hub

    from test_server import HEADER, send

    stt, music = _peek_rig(monkeypatch)

    async def run():
        async with client(platform="linux", capabilities=_CAPS) as (ws, s):
            s.cfg.answers = ""
            await ws.send(HEADER.pack(2, 0, 1) + _SPEECH)
            await send(ws, "input.audio.peek")
            await asyncio.sleep(0.05)
            assert music.words == []
            if stop == "session":
                await s.stop(notify=False)
        # The short socket has closed (ending=True): never a Stop by itself.
        if stop == "after close":
            async with client(platform="linux", capabilities=_CAPS) as (ws2, other):
                await other.stop(notify=False)  # the Stop reaches another session
        if stop == "control, no app":
            reader = asyncio.StreamReader()
            reader.feed_data(b'{"op": "stop"}\n')
            reader.feed_eof()

            class Writer:
                def write(self, data): ...
                async def drain(self): ...
                def close(self): ...

            await Hub(Config(provider="fake", decider="fake")).control(reader, Writer())
        stt.go.set()
        await asyncio.sleep(0.05)
        assert music.words == ([] if stop != "none" else ["house music"])

    asyncio.run(run())


def test_a_stop_cancels_lookups_nobody_took_and_spares_a_taken_one():
    async def run():
        ahead, ran = Ahead(), []

        async def lookup(name):
            await asyncio.sleep(0.02)
            ran.append(name)
            return name

        ahead.start(("search", "a"), lambda: lookup("a"))
        ahead.start(("search", "b"), lambda: lookup("b"))
        taken = asyncio.create_task(ahead.get(("search", "a"), lambda: lookup("again")))
        await asyncio.sleep(0)
        before = ahead.generation
        ahead.stop()
        assert ahead.generation == before + 1 and len(ahead) == 0
        assert await taken == "a"  # the request's own Stop ends this one, not ours
        await asyncio.sleep(0.03)
        assert ran == ["a"]

    asyncio.run(run())


def _real_spotify(monkeypatch):
    """The real Spotify class over a fake search, counting requests."""
    import httpx

    calls = []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        item = {"uri": "spotify:playlist:" + "a" * 22, "type": "playlist", "name": "House"}
        return httpx.Response(200, json={"playlists": {"items": [item]}})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(spotify, "client", lambda url: httpx.AsyncClient(transport=transport))
    now = [0.0]
    sp = spotify.Spotify("cid", "rt", save=lambda t: None, clock=lambda: now[0])
    sp.now = now
    monkeypatch.setattr(spotify, "_shared", [sp])
    return sp, lambda: calls.count("api.spotify.com")


@pytest.mark.parametrize("ending", ["stop", "unused"])
def test_an_early_search_nobody_accepted_is_not_kept_for_later(monkeypatch, ending):
    """Codex on #508 with #507: words heard at a peek and then withdrawn
    (a Stop, or simply never followed by the request) leave no kept answer."""
    sp, searches = _real_spotify(monkeypatch)

    async def run():
        async with client(platform="linux", capabilities=_CAPS) as (ws, s):
            s.cfg.answers = ""
            assert s.look_ahead("Play some house music.") == ["spotify"]
            await asyncio.sleep(0.05)
            assert searches() == 1 and sp._found == {}
            if ending == "stop":
                await s.stop(notify=False)
                assert len(AHEAD) == 0
            else:
                AHEAD.clear()  # its time ran out
            assert sp._found == {}
            await sp.find("house music", keep=False)
            assert searches() == 2  # nothing was there to reuse

    asyncio.run(run())


def test_the_accepted_request_keeps_the_answer_it_took_from_the_early_search(monkeypatch):
    sp, searches = _real_spotify(monkeypatch)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", *_CAPS]) as (ws, s):
            s.cfg.answers = ""
            s.look_ahead("Play some house music.")
            await asyncio.sleep(0.05)
            assert sp._found == {}
            await s.start("Play some house music.", user=True, stt_ms=4)
            await until(ws, "computer.commands")
            assert searches() == 1 and set(sp._found) == {"house music"}
            for entry in list(sp._found.values()):
                entry[2].cancel()

    asyncio.run(run())


def test_a_peek_near_the_end_of_a_kept_answer_cannot_give_it_a_new_lifetime(monkeypatch):
    """Codex on #507: accept at 0 s, peek at 899.9 s, the answer's time ends
    at 900 s, accept the peek after it. The request must search again, and
    the first answer must not be kept for another 15 minutes."""
    sp, searches = _real_spotify(monkeypatch)

    async def play(ws, s):
        await s.start("Play some house music.", user=True, stt_ms=4)
        command = (await until(ws, "computer.commands"))["cmds"][0]
        await ack(ws, command)
        await asyncio.wait_for(s.job, 2)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", *_CAPS]) as (ws, s):
            s.cfg.answers = ""
            await play(ws, s)
            first = sp._found["house music"]
            assert searches() == 1
            sp.now[0] = spotify.CACHE_S - 0.1
            assert s.look_ahead("Play some house music.") == []  # kept: no early search
            assert len(AHEAD) == 0 and searches() == 1
            sp.now[0] = spotify.CACHE_S + 0.1
            sp._forget("house music", first)  # its timer fires
            await play(ws, s)
            assert searches() == 2  # a new search after the original end
            assert sp._found["house music"] is not first
            # A fresh early result is still reused by the request that follows.
            sp.now[0] += spotify.CACHE_S + 1
            sp._forget("house music", sp._found["house music"])
            assert s.look_ahead("Play some house music.") == ["spotify"]
            await asyncio.sleep(0.05)
            assert searches() == 3 and sp._found == {}
            await play(ws, s)
            assert searches() == 3 and "house music" in sp._found
            for entry in list(sp._found.values()):
                entry[2].cancel()

    asyncio.run(run())


def test_an_ordinary_hit_gets_no_new_lifetime_even_across_its_end(monkeypatch):
    """Codex on #507: no peek, a kept answer, and the clock crossing the
    end between two reads inside the request. Nothing is searched and the
    same entry, with its first time, is still the one held."""
    sp, searches = _real_spotify(monkeypatch)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", *_CAPS]) as (ws, s):
            await sp.find("jazz")
            first = sp._found["jazz"]
            stamp = first[0]
            reads = iter([spotify.CACHE_S - 0.000001, spotify.CACHE_S + 0.000001, spotify.CACHE_S + 0.000002])
            sp._clock = lambda: next(reads, spotify.CACHE_S + 1)
            found = await s._spotify_find("jazz")
            assert found == first[1] and searches() == 1
            assert sp._found.get("jazz") is first and first[0] == stamp
            first[2].cancel()

    asyncio.run(run())


def test_an_early_lookup_that_failed_is_kept_once_by_the_usual_search(monkeypatch):
    sp, searches = _real_spotify(monkeypatch)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", *_CAPS]) as (ws, s):

            async def broken():
                raise spotify.SpotifyError("unreachable")

            assert AHEAD.start(("spotify", "jazz"), broken)
            await asyncio.sleep(0)
            keeps = []
            real = sp.keep
            sp.keep = lambda words, found: keeps.append(words) or real(words, found)
            await s._spotify_find("jazz")
            assert searches() == 1 and keeps == ["jazz"]  # by find itself, not a second time
            sp._found["jazz"][2].cancel()

    asyncio.run(run())


def test_a_standby_session_ending_counts_as_a_stop_for_speech_already_heard(monkeypatch):
    """Codex on #507: the standby session carries an idle Stop. If it drops
    after a peek was uploaded, that Stop can no longer arrive, so the peek's
    words must start nothing when they come in."""
    from freefall.config import Config
    from freefall.server import Hub
    from ws_test_server import socket_dir, ws_connection

    from test_server import HEADER, send

    stt, music = _peek_rig(monkeypatch)

    async def run():
        AHEAD.carriers = 0  # the hub counts its own standby session here
        hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
        modes = ["dry-run", "background", "drive"]
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/standby") as ws2:
                await send(ws2, "session.create", mode="background", modes=modes, platform="linux", standby=True)
                await until(ws2, "session.created", brain="freefall/0.2")
                async with ws_connection(hub.websocket, tmp + "/peek") as ws:
                    await send(ws, "session.create", mode="dry-run", modes=modes, platform="linux", capabilities=_CAPS)
                    await until(ws, "session.created", brain="freefall/0.2")
                    await ws.send(HEADER.pack(2, 0, 1) + _SPEECH)
                    await send(ws, "input.audio.peek")
                    await asyncio.sleep(0.05)
                await asyncio.sleep(0.05)  # the peek's own socket closing is no Stop
                before = AHEAD.generation
            await asyncio.sleep(0.05)  # the standby socket has closed
            assert AHEAD.generation == before + 1
            stt.go.set()
            await asyncio.sleep(0.05)
            assert music.words == []

    asyncio.run(run())


@pytest.mark.parametrize("order", ["standby goes during the upload", "standby stays", "no standby at all"])
def test_lookups_need_the_brains_own_standby_session_from_handshake_to_words(monkeypatch, order):
    """Codex on #507: the client samples its standby before it connects.
    The brain checks for itself: a standby session must be connected when
    the words come in, and none may have gone (nor a Stop come) since the
    peek's handshake, the upload included. Transcription goes on regardless."""
    from freefall.config import Config
    from freefall.server import Hub
    from ws_test_server import socket_dir, ws_connection

    from test_server import HEADER, send

    stt, music = _peek_rig(monkeypatch)

    async def run():
        AHEAD.carriers = 0
        hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
        modes = ["dry-run", "background", "drive"]
        create = dict(mode="dry-run", modes=modes, platform="linux", capabilities=_CAPS)
        with socket_dir() as tmp:
            async with contextlib.AsyncExitStack() as stack:
                standby = contextlib.AsyncExitStack()
                if order != "no standby at all":
                    ws2 = await standby.enter_async_context(ws_connection(hub.websocket, tmp + "/standby"))
                    await send(ws2, "session.create", mode="background", modes=modes, platform="linux", standby=True)
                    await until(ws2, "session.created", brain="freefall/0.2")
                    assert AHEAD.carriers == 1
                stack.push_async_callback(standby.aclose)
                ws = await stack.enter_async_context(ws_connection(hub.websocket, tmp + "/peek"))
                await send(ws, "session.create", **create)
                await until(ws, "session.created", brain="freefall/0.2")
                await ws.send(HEADER.pack(2, 0, 1) + _SPEECH)
                if order == "standby goes during the upload":
                    before = AHEAD.generation
                    await standby.aclose()
                    for _ in range(100):
                        if AHEAD.generation == before + 1:
                            break
                        await asyncio.sleep(0.01)
                    assert AHEAD.generation == before + 1 and AHEAD.carriers == 0
                await send(ws, "input.audio.peek")
                await asyncio.sleep(0.05)
                stt.go.set()
                await asyncio.sleep(0.05)
                assert stt.done == 1  # the peek was still transcribed
                assert music.words == (["house music"] if order == "standby stays" else [])

    asyncio.run(run())


@pytest.mark.parametrize("said", ["Go to YouTube.", "Can you go into my X feed from the Brave browser?", "Open Gmail."])
def test_a_named_website_needs_no_router_call_ahead(monkeypatch, said):
    """Codex on #690: the peek filter must know every instant line."""
    provider = _Provider("ACT")
    _fake_route(monkeypatch, provider)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *a, **k: provider)

    async def run():
        caps = ["lookups.ahead", "answers.disclosed", "open.url"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            assert s.look_ahead(said) == []
            await asyncio.sleep(0.02)

    asyncio.run(run())
    assert provider.calls == 0
