"""'Play <something>' through Spotify's search (#186). Offline: httpx mock
transport, no network, no keyring."""

import asyncio
import json

import httpx
import pytest

from freefall import instant
from freefall.tools import spotify

from test_server import ack, client, send, until

ID = "0123456789abcdefghijkl"


@pytest.mark.parametrize(
    "text,query",
    [
        ("play house music", "house music"),
        ("Okay, play some house music.", "house music"),
        ("can you play Daft Punk please", "daft punk"),
        ("listen to Radiohead on Spotify", "radiohead"),
        ("ponme algo de jazz", "jazz"),
        ("play Bohemian Rhapsody by Queen", "bohemian rhapsody by queen"),
    ],
)
def test_play_something_asks_spotify(text, query):
    intent = instant.match(text, platform="linux", supports_media=True, supports_music_search=True)
    assert intent == instant.Intent("music", text=query)


@pytest.mark.parametrize(
    "text",
    [
        "play the video",
        "play it again",
        "play house music on youtube",
        "play jazz on Apple Music",
        "play jazz on the tv",
        "play chess and open firefox",
        "play the game",
        "Play jazz. Meet me downstairs.",
        "Play jazz. Never mind.",
        "pon el volumen al 101%",
        "pon el volumen al ciento uno por ciento",
        "pon el brillo al máximo",
    ],
)
def test_other_things_to_play_stay_with_the_planner(text):
    assert instant.match(text, platform="linux", supports_media=True, supports_music_search=True) is None


@pytest.mark.parametrize("text,op", [("play some music", "play"), ("play the next song", "next")])
def test_music_commands_keep_their_mpris_line(text, op):
    assert instant.match(text, platform="linux", supports_media=True, supports_music_search=True) == instant.Intent(
        "media", text=op
    )


@pytest.mark.parametrize("text", ["pon el volumen al 30%", "pon el volumen al treinta por ciento"])
def test_spanish_volume_stays_a_volume_command(text):
    kw = dict(platform="linux", supports_media=True, supports_app_only=True)
    plain = instant.match(text, **kw)
    assert plain is not None and plain.kind == "volume"
    assert instant.match(text, supports_music_search=True, **kw) == plain


def test_without_a_spotify_sign_in_nothing_is_searched():
    assert instant.match("play house music", platform="linux", supports_media=True) is None


class Fake:
    """Spotify's token and search endpoints."""

    def __init__(self, search=None, token_status=200, rotate=None, first_search_401=False):
        self.calls = []
        self.search = search or {
            "playlists": {"items": [None, {"uri": f"spotify:playlist:{ID}", "type": "playlist", "name": "House"}]}
        }
        self.token_status, self.rotate, self.first_401 = token_status, rotate, first_search_401

    def __call__(self, request: httpx.Request):
        self.calls.append(request)
        if request.url.host == "accounts.spotify.com":
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant", "error_description": "secret"})
            body = {"access_token": f"at{len(self.calls)}", "expires_in": 3600}
            if self.rotate:
                body["refresh_token"] = self.rotate
            return httpx.Response(200, json=body)
        if self.first_401:
            self.first_401 = False
            return httpx.Response(401, json={})
        return httpx.Response(200, json=self.search)


@pytest.fixture
def fake(monkeypatch):
    holder = {}

    def make(**kw):
        f = Fake(**kw)
        transport = httpx.MockTransport(f)
        monkeypatch.setattr(spotify, "client", lambda url: httpx.AsyncClient(transport=transport))
        holder["f"] = f
        return f

    return make


def test_a_genre_plays_a_playlist_and_the_token_is_reused(fake):
    f = fake()
    sp = spotify.Spotify("cid", "rt", save=lambda t: None)

    async def go():
        return await sp.find("house music"), await sp.find("techno music")

    a, b = asyncio.run(go())
    assert a == spotify.Found(f"spotify:playlist:{ID}", "House", "playlist")
    hosts = [r.url.host for r in f.calls]
    assert hosts == ["accounts.spotify.com", "api.spotify.com", "api.spotify.com"]  # one refresh only
    search = f.calls[1]
    assert search.url.params["type"] == "playlist" and search.url.params["q"] == "house music"
    assert search.headers["authorization"] == "Bearer at1"
    form = dict(httpx.QueryParams(f.calls[0].content.decode()))
    assert form == {"grant_type": "refresh_token", "refresh_token": "rt", "client_id": "cid"}


def _searches(f):
    return sum(r.url.host == "api.spotify.com" for r in f.calls)


def test_a_search_already_answered_is_not_asked_again_for_a_while(fake):
    f = fake()
    now = [100.0]
    sp = spotify.Spotify("cid", "rt", save=lambda t: None, clock=lambda: now[0])

    async def go():
        first = await sp.find("house music")
        assert await sp.find("  House   MUSIC ") == first and _searches(f) == 1  # the same words
        now[0] += spotify.CACHE_S - 1
        assert await sp.find("house music") == first and _searches(f) == 1
        now[0] += 2  # too old: asked again, and kept again
        assert await sp.find("house music") == first and _searches(f) == 2
        assert await sp.find("house music") == first and _searches(f) == 2
        for n in range(spotify.CACHE_MAX):  # the oldest answers make room
            await sp.find(f"mix {n}")
        assert len(sp._found) == spotify.CACHE_MAX and "house music" not in sp._found
        sp._forget_all()

    sp._forget_all = lambda: [sp._forget(k, e) for k, e in list(sp._found.items())]
    asyncio.run(go())


def test_kept_words_are_gone_after_their_time_with_no_later_request(fake, monkeypatch):
    """Codex on #508: expiry must not wait for the same words to be asked,
    and asking again must not move it forward."""
    f = fake()
    monkeypatch.setattr(spotify, "CACHE_S", 0.06)
    sp = spotify.Spotify("cid", "rt", save=lambda t: None)

    async def go():
        found = await sp.find("house music")
        first = sp._found["house music"]
        await asyncio.sleep(0.03)
        await sp.find("jazz music")  # another request does not extend the first
        assert await sp.find("house music") == found  # nor does a hit
        sp.keep("house music", found)  # nor the accepted request keeping it again
        assert sp._found["house music"] is first and _searches(f) == 2
        await asyncio.sleep(0.04)
        assert set(sp._found) == {"jazz music"}  # gone 0.06 s after it was first kept
        await asyncio.sleep(0.04)
        assert sp._found == {}

    asyncio.run(go())


def test_an_old_timer_never_removes_a_newer_answer(fake, monkeypatch):
    fake()
    now = [0.0]
    monkeypatch.setattr(spotify, "CACHE_S", 0.05)
    sp = spotify.Spotify("cid", "rt", save=lambda t: None, clock=lambda: now[0])

    async def go():
        found = await sp.find("house music")
        old = sp._found["house music"]
        old[2].cancel()  # hold the old timer back and fire it by hand below
        now[0] = 1.0  # by the clock the answer is too old: kept anew
        sp.keep("house music", found)
        new = sp._found["house music"]
        assert new is not old
        sp._forget("house music", old)  # the old entry's timer, late
        assert sp._found.get("house music") is new
        await asyncio.sleep(0.07)
        assert sp._found == {}

    asyncio.run(go())


def test_a_lookup_made_before_the_request_is_accepted_leaves_nothing_behind(fake):
    f = fake()
    sp = spotify.Spotify("cid", "rt", save=lambda t: None)

    async def go():
        early = await sp.find("house music", keep=False)
        assert early is not None and sp._found == {}  # withdrawn words: nothing kept
        assert sp.kept("house music") is None
        sp.keep("House  music", early)  # the accepted request took the result
        assert sp.kept(" house MUSIC") == early and _searches(f) == 1  # asked without a request
        # An early lookup is always a fresh search, never a kept answer
        # handed back to be kept for another 15 minutes.
        assert await sp.find("house music", keep=False) == early and _searches(f) == 2
        sp._forget("house music", sp._found["house music"])

    asyncio.run(go())


def test_an_empty_or_failed_search_is_asked_again(fake):
    f = fake(search={"playlists": {"items": []}})
    sp = spotify.Spotify("cid", "rt", save=lambda t: None)
    house = {"playlists": {"items": [{"uri": f"spotify:playlist:{ID}", "type": "playlist", "name": "House"}]}}

    async def go():
        assert await sp.find("house music") is None and sp._found == {}
        f.search = "not an object"  # a reply nothing can be read from
        with pytest.raises(spotify.SpotifyError):
            await sp.find("house music")
        assert sp._found == {} and _searches(f) == 2
        f.search = house  # recovery: asked a third time, and only now kept
        found = await sp.find("house music")
        assert found.name == "House" and _searches(f) == 3
        assert await sp.find("house music") == found and _searches(f) == 3
        sp._forget("house music", sp._found["house music"])

    asyncio.run(go())


def test_a_name_plays_spotifys_best_match(fake):
    f = fake(
        search={
            "best_match": {"items": [{"uri": f"spotify:artist:{ID}", "type": "artist", "name": "Daft Punk"}]},
            "tracks": {"items": [{"uri": f"spotify:track:{ID}", "type": "track", "name": "x"}]},
        }
    )
    found = asyncio.run(spotify.Spotify("cid", "rt", save=lambda t: None).find("daft punk"))
    assert found.kind == "artist"
    assert f.calls[1].url.params["best_match"] == "true"


def test_a_rotated_refresh_token_is_kept_and_saved(fake):
    fake(rotate="rt2")
    saved = []
    sp = spotify.Spotify("cid", "rt", save=saved.append)
    asyncio.run(sp.find("house music"))
    assert saved == ["rt2"] and sp._refresh == "rt2"


def test_an_expired_sign_in_says_to_sign_in_again_without_the_reply(fake):
    fake(token_status=400)
    with pytest.raises(spotify.SpotifyError) as err:
        asyncio.run(spotify.Spotify("cid", "rt", save=lambda t: None).find("house music"))
    assert "sign-in" in str(err.value) and "secret" not in str(err.value)


def test_a_rejected_access_token_is_refreshed_once(fake):
    f = fake(first_search_401=True)
    found = asyncio.run(spotify.Spotify("cid", "rt", save=lambda t: None).find("house music"))
    assert found is not None
    assert [r.url.host for r in f.calls] == [
        "accounts.spotify.com",
        "api.spotify.com",
        "accounts.spotify.com",
        "api.spotify.com",
    ]


def test_malformed_uris_are_never_played():
    body = {
        "playlists": {
            "items": [{"uri": "spotify:playlist:bad id", "type": "playlist"}, {"uri": "https://x", "type": "playlist"}]
        }
    }
    assert spotify.pick(body, True) is None


class FakeSpotify:
    def __init__(self, found):
        self.found, self.words = found, []

    async def find(self, words, *, keep=True):
        self.words.append(words)
        if isinstance(self.found, Exception):
            raise self.found
        return self.found

    def keep(self, words, found):
        pass


def _with(monkeypatch, fake_sp):
    monkeypatch.setattr(spotify, "shared", lambda: fake_sp)


def test_play_house_music_opens_the_playlist_spotify_found(monkeypatch):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "House", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            await send(ws, "input.text.append", text="play house music")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == f'media open "spotify:playlist:{ID}"'
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert sp.words == ["house music"]


@pytest.mark.parametrize(
    "said",
    [
        "Okay, so I'm play jazz not now.",
        "Okay, so I'm play jazz I changed my mind.",
        "Okay, so I'm play jazz just kidding.",
        "Okay, so I'm play jazz no wait.",
    ],
)
def test_an_um_after_an_opener_never_starts_a_music_search(monkeypatch, said):
    # Codex on #604: with Spotify signed in, the opener rewrite must not
    # turn a withdrawn "play jazz" into a search for "jazz not".
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "Jazz", "playlist"))
    _with(monkeypatch, sp)
    planned = []
    assert instant.heard_play(said) == said

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris", "answers.disclosed"]) as (
            ws,
            s,
        ):
            s.cfg.answers = "fake:router"

            async def plan(b, t, *a, **kw):
                planned.append(t.title)

            s.plan = plan
            await s.start(said, user=True, stt_ms=4)
            await asyncio.sleep(0.3)
            await s.stop()
            seen = []
            try:
                async with asyncio.timeout(0.5):
                    while True:
                        seen.append(json.loads(await ws.recv()))
            except TimeoutError:
                pass
            assert not [e for e in seen if e["type"] == "computer.commands"]

    asyncio.run(run())
    assert not sp.words and not planned


def test_play_jazz_said_plainly_still_searches(monkeypatch):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "Jazz", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris", "answers.disclosed"]) as (
            ws,
            s,
        ):
            s.cfg.answers = "fake:router"
            await s.start("Play jazz.", user=True, stt_ms=4)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == f'media open "spotify:playlist:{ID}"'

    asyncio.run(run())
    assert sp.words == ["jazz"]


@pytest.mark.parametrize(
    "found,message",
    [(None, "nothing found"), (spotify.SpotifyError("HTTP 503"), "HTTP 503")],
)
def test_nothing_found_or_a_failed_search_says_so_and_plays_nothing(monkeypatch, found, message):
    _with(monkeypatch, FakeSpotify(found))

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            await send(ws, "input.text.append", text="play house music")
            seen = []
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    seen.append(ev)
                    if ev["type"] == "error":
                        # `search` is a code every voice client shows; the
                        # message starts the way the Linux popup expects and
                        # never carries the words asked for.
                        assert ev["data"]["code"] == "search"
                        assert ev["data"]["message"].startswith("Spotify search failed: ")
                        assert message in ev["data"]["message"] and "house" not in ev["data"]["message"]
                        break
            assert not any(e["type"] == "computer.commands" for e in seen)

    asyncio.run(run())


def test_with_no_sign_in_play_something_goes_to_the_planner_as_before(monkeypatch):
    _with(monkeypatch, None)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            assert not s.music_search_ok()

    asyncio.run(run())


@pytest.mark.parametrize(
    "said,words",
    [
        ("Play jazz. Meet me downstairs.", ["jazz"]),  # the aside never leaves the machine
        ("Okay, play some house music.", ["house music"]),
        ("Playhouse music.", ["house music"]),  # how Whisper hears "Play house music."
        ("okay, playhouse music", ["house music"]),
        ("That was nice. Playhouse music.", ["house music"]),
        ("Play jazz. Never mind.", []),  # withdrawn: nothing is searched
        ("Play jazz. Actually, play rock.", []),  # two requests: nothing is searched
    ],
)
def test_spoken_only_the_one_request_clause_reaches_spotify(monkeypatch, said, words):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            if words:
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                assert cmd["line"].startswith("media open ")
                await ack(ws, cmd)
                await until(ws, "task.updated", state="done")
            else:
                assert (await until(ws, "error"))["code"] == "unclear"

    asyncio.run(run())
    assert sp.words == words


def test_typed_text_with_a_second_sentence_is_not_a_spotify_search(monkeypatch):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            assert (
                instant.match(
                    "Play jazz. Meet me downstairs.",
                    platform="linux",
                    supports_media=True,
                    supports_music_search=s.music_search_ok(),
                )
                is None
            )

    asyncio.run(run())
    assert sp.words == []


def test_a_spoken_aside_is_not_kept_in_the_task_or_replayed_to_the_planner(monkeypatch):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)
    planned = []

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            started = await s.start("Play jazz. Meet me downstairs.", user=True, stt_ms=4)
            assert "downstairs" not in json.dumps(started)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, cmd)
            done = await until(ws, "task.updated", state="done")
            assert "downstairs" not in json.dumps(done)

            async def plan(b, t, *a, **kw):
                planned.append(t.title)

            s.plan = plan
            await send(ws, "task.activate", task_id=done["task_id"])
            async with asyncio.timeout(5):
                while not planned:
                    await asyncio.sleep(0.01)

    asyncio.run(run())
    assert planned and all("downstairs" not in title for title in planned)


def test_playing_something_shows_what_is_coming_at_once(monkeypatch):
    from test_system_cards import EXACT, _client, _next, _stage_hub

    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "House Classics", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=[*EXACT, "media.mpris"]) as (ws, s):
            await send(ws, "input.text.append", text="play house music")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, cmd)
            card = await _next(reader)
            while card.get("type") != "card":  # the request first clears the stage
                card = await _next(reader)
            assert card["title"] == "House Classics" and card["private"] is True
            assert card["data"]["variant"] == "now_playing" and card["data"]["status"] == "Starting"
            assert card["data"]["album"] == "Playlist" and "uri" not in json.dumps(card)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


@pytest.mark.parametrize(
    "said,line",
    [
        ("That is too loud. Turn the music down.", "volume -10"),
        ("Okay so, um, turn the music down a bit please.", "volume -10"),
        ("Hmm nice song. Can you turn the volume up?", "volume +10"),
        ("Lower the music please.", "volume -10"),
        ("Well, turn the music down.", "volume -10"),
    ],
)
def test_a_spoken_request_inside_filler_still_gets_its_instant_line(said, line):
    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            started = await s.start(said, user=True, stt_ms=4)
            assert "too loud" not in json.dumps(started) and "nice song" not in json.dumps(started)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == line

    asyncio.run(run())


@pytest.mark.parametrize("said", ["I'm turn the music down.", "Im, turn the music down a bit please."])
def test_a_misheard_um_gets_its_instant_line_with_no_spotify_sign_in(monkeypatch, said):
    """Codex bot, #471: volume needs no Spotify account."""
    _with(monkeypatch, None)

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            assert not s.music_search_ok()
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == "volume -10"

    asyncio.run(run())


@pytest.mark.parametrize(
    "said",
    [
        'Type "Hello. Unplay some jazz."',
        "Type “Hello. I'm play some jazz. Playhouse music.”",
        'She said "I\'m turn the music down."',
        'Type "Playhouse music."',
        "Type 'Hello. Unplay some jazz.'",  # Codex, #471: single marks too
        "Type 'Hi. I'm turn the music down.'",
        "Type ' Hello. Unplay some jazz.'",  # a space after the opening mark
        "Type ‘Hello. Playhouse music.’",
    ],
)
def test_words_inside_a_quotation_are_never_corrected(said):
    """Codex bot, #471: dictated text is typed as given."""
    assert instant.heard_play(said) == said
    assert instant.heard_play(said, music=False) == said
    typed = instant.match(instant.heard_play(said), platform="linux")
    if said.startswith("Type '"):
        assert typed.kind == "type" and typed.text.strip() == said[6:-1].strip()


@pytest.mark.parametrize(
    "said",
    [
        "I'm so I was thinking play is good for children.",
        "I'm so I was thinking play was a good idea.",
        "I'm so I was just thinking play time matters.",
        "I'm so I was thinking search results are worse now.",
        "I'm so I was thinking play.",
        "I'm so I was thinking play really is important.",  # Codex, #488
        "I'm so I was thinking play matters for children.",
        "I'm so I was thinking play builds confidence.",
        "I'm so I was thinking turn signals are underrated.",
    ],
)
def test_a_remark_behind_the_misheard_opener_is_never_a_request(monkeypatch, said):
    """Codex, #486: the comma is put back only in front of request wording."""
    from freefall.tools import answer as answers

    heard = instant.heard_play(said)
    assert "thinking," not in heard
    assert answers.spoken_requests(heard) is None
    assert (
        instant.match(instant.spoken_form(heard), platform="linux", supports_media=True, supports_music_search=True)
        is None
    )

    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            assert (await until(ws, "error"))["code"] == "unclear"

    asyncio.run(run())
    assert sp.words == []


def test_house_music_behind_the_misheard_opener_reaches_spotify(monkeypatch):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start("I'm so I was thinking play some house music.", user=True, stt_ms=4)
            await until(ws, "computer.commands")

    asyncio.run(run())
    assert sp.words == ["house music"]


def test_an_opener_before_a_quotation_is_still_corrected_and_no_sign_in_leaves_playhouse():
    assert instant.heard_play('Unplay some jazz. Type "Unplay."') == 'Um, play some jazz. Type "Unplay."'
    assert instant.heard_play("Playhouse music.", music=False) == "Playhouse music."
    assert instant.heard_play("Unplay some jazz.", music=False) == "Um, play some jazz."


@pytest.mark.parametrize(
    "said",
    [
        "Turn the music down. Actually, never mind.",
        "Turn the music down. Turn it up.",
        # Filler in front of the second clause hides nothing (Codex, #414).
        "Turn the volume down. Well, turn the music up.",
        "Turn the music down. Okay, only if the meeting has ended.",
        "Turn the music down. Okay, wait.",
    ],
)
def test_a_withdrawn_or_double_spoken_request_gets_no_instant_line(said):
    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            assert (await until(ws, "error"))["code"] == "unclear"

    asyncio.run(run())


def test_a_quotation_is_never_cut_into_clauses(monkeypatch):
    instant_runs = []

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            monkeypatch.setattr(s, "start_instant", lambda *a, **k: instant_runs.append(a))
            await s.start('That was nice. Type "Hello. World."', user=True, stt_ms=4)

    asyncio.run(run())
    # The whole quotation is typed, not the part before its first full stop.
    assert [a[0] for a in instant_runs] == ['Type "Hello. World."']


@pytest.mark.parametrize(
    "text",
    [
        "the playhouse is open",
        "open Playhouse",
        "playhouses",
        "Playhouse opening hours?",
        "Playhouse tickets for Friday.",
        "Playhouse.",
        "Playhouse music festival tickets",
        # "I'm" and "un" as really said stay as heard.
        "I'm open to ideas",
        "I'm set for today",
        "I'm turning the volume down now",
        "I'm playing some jazz later",
        "I'm so tired",
        "I think I'm play acting",
        "Unplayable, that song.",
        "undo that",
    ],
)
def test_only_a_leading_playhouse_is_read_as_play_house(text):
    assert instant.heard_play(text) == text


def test_typed_playhouse_is_left_alone(monkeypatch):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)
    assert instant.match("Playhouse music", platform="linux", supports_media=True, supports_music_search=True) is None


@pytest.mark.parametrize("said", ["Playhouse opening hours?", "Playhouse tickets for Friday.", "Playhouse."])
def test_other_spoken_playhouse_requests_never_reach_spotify(monkeypatch, said):
    sp = FakeSpotify(spotify.Found(f"spotify:playlist:{ID}", "x", "playlist"))
    _with(monkeypatch, sp)

    async def run():
        caps = ["open.app_only", "media.mpris", "answers.disclosed"]
        async with client(platform="linux", capabilities=caps) as (ws, s):
            s.cfg.answers = "fake:router"
            await s.start(said, user=True, stt_ms=4)
            await until(ws, "task.updated")
            await s.stop()

    asyncio.run(run())
    assert sp.words == []


@pytest.mark.parametrize(
    "heard,said",
    [
        ("I'm turn the music down.", "Um, turn the music down."),
        ("Im play some jazz", "Um, play some jazz"),
        ("I'm so I was thinking, turn the volume down", "Um, so I was thinking, turn the volume down"),
        ("Unplay some jazz.", "Um, play some jazz."),
        ("Unturn the music down.", "Um, turn the music down."),  # round 8, 10 of 10
        ("I'm so I was thinking play some house music.", "Um, so I was thinking, play some house music."),
        ("Unpause the music.", "Unpause the music."),
        ("Um, so I was thinking play is good for children.", "Um, so I was thinking play is good for children."),
        ("That was nice. Un play some jazz.", "That was nice. Um, play some jazz."),
        ("Playhouse music, turn the volume down a bit.", "Play house music, turn the volume down a bit."),
        ("Playhouse music and turn it up", "Play house music and turn it up"),
    ],
)
def test_a_leading_um_and_play_house_are_read_as_said(heard, said):
    """17 Dec, installed-app check with the test voice: these four were
    refused as unclear. Whisper base writes "um" as "I'm" or "Un"."""
    assert instant.heard_play(heard) == said
