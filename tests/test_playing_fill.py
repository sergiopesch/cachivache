"""The Playing card fills in once the music app reports the new track (#436
target 5, #461). "Play house music" shows a card at once with what Spotify
found; the brain then asks the client `media now` a few times, outside the
request, and puts title, artists, album and cover on that same card. The
song that was playing before is never shown as the new one.

Offline: real stage hub on a private socket, a fake stage window, a fake
request client and a fake standby client that answers `media now`."""

import asyncio
import json
from contextlib import asynccontextmanager, suppress

import pytest

from test_server import ack, send, until
from test_spotify import ID, FakeSpotify, _with
from test_system_cards import EXACT, TRACK, _client, _next, _stage_hub
from ws_test_server import socket_dir, ws_connection

from freefall.config import Config
from freefall.server import Hub
from freefall.server import session as session_mod
from freefall.tools import cover, spotify

CAPS = [*EXACT, "media.mpris", "media.now"]
OLD = {**TRACK, "title": "Yesterday's Song", "artists": ["Someone Else"], "album": "Before", "url": TRACK["url"][:-1]}
PLAYLIST = spotify.Found(f"spotify:playlist:{ID}", "House Classics", "playlist")
SONG = spotify.Found("spotify:track:2mxQ3VWWk47YCo9RB2fkOk", "God Gave Me Feet For Dancing", "track")


@asynccontextmanager
async def _standby(hub, mode="background", capabilities=CAPS):
    server = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
    with socket_dir() as tmp:
        async with ws_connection(server.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                platform="linux",
                standby=True,
                capabilities=capabilities,
            )
            await until(ws, "session.created", brain="freefall/0.2")
            s = next(iter(server.standby))
            s.stage = hub
            hub.attach(s)
            try:
                yield ws, s
            finally:
                hub.owner_ended(s)


async def _answer_reads(ws, replies, asked):
    """The standby client: each `media now` gets the next reply (the last
    repeats). A reply of "never" leaves the command unanswered."""
    while True:
        try:
            raw = json.loads(await ws.recv())
        except Exception:  # the socket closed with the test
            return
        if raw["type"] != "computer.commands":
            continue
        cmd = raw["data"]["cmds"][0]
        assert cmd["line"] == "media now", cmd
        now = replies[min(len(asked), len(replies) - 1)]
        asked.append(cmd["line"])
        if now == "never":
            continue
        await send(
            ws,
            "computer.command.results",
            results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "mpris", "now": now})],
        )


async def _cards(reader, quiet=0.15):
    """Every card message the stage window gets until it goes quiet."""
    seen = []
    with suppress(TimeoutError):
        while True:
            msg = await asyncio.wait_for(_next(reader), quiet)
            if msg.get("type") in ("card", "dismiss"):
                seen.append(msg)
    return seen


async def _play(ws, reader):
    """Say it, acknowledge the play, and return the card shown at once."""
    await send(ws, "input.text.append", text="play house music")
    cmd = (await until(ws, "computer.commands"))["cmds"][0]
    await ack(ws, cmd)
    card = await _next(reader)
    while card.get("type") != "card":  # the request first clears the stage
        card = await _next(reader)
    return card


def _scene(monkeypatch, found, reads=(0.01, 0.01, 0.01, 0.01, 0.01)):
    _with(monkeypatch, FakeSpotify(found))
    monkeypatch.setattr(session_mod, "PLAYING_READS_S", reads)


def _unconfirmed(later):
    """The one repaint after the last read when no read showed what was
    asked for: same card, what was asked for, status "Not confirmed"."""
    return [(m["type"], m["data"]["status"]) for m in later] == [("card", session_mod.PLAYING_UNSEEN)]


async def _filled(hub):
    if hub.filling is not None:
        await asyncio.gather(hub.filling, return_exceptions=True)


def test_the_playing_card_fills_in_under_one_id_and_the_old_song_is_never_shown(monkeypatch):
    """Spotify still reports the previous song for the first two reads. The
    card keeps what was asked for until a read differs, then takes the new
    track's details and, after that, its cover: three paints, one id."""
    _scene(monkeypatch, PLAYLIST)
    art = "data:image/jpeg;base64,AAAA"

    async def fetch(url):
        return art

    monkeypatch.setattr(cover, "fetch", fetch)
    monkeypatch.setattr(cover, "cached", lambda url: None)
    monkeypatch.setattr(cover, "allowed", lambda url: True)

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [OLD, OLD, TRACK], asked))
            first = await _play(ws, reader)
            await until(ws, "task.updated", state="done")  # the command never waits for the reads
            await _filled(hub)
            later = await _cards(reader)
            answering.cancel()
            return first, later, asked

    first, later, asked = asyncio.run(run())
    assert first["title"] == "House Classics" and first["data"]["album"] == "Playlist"
    assert first["data"]["status"] == "Starting", "never Playing before a read shows it"
    assert [m["type"] for m in later] == ["card", "card"] and {m["id"] for m in later} == {first["id"]}
    filled, covered = later
    assert filled["title"] == TRACK["title"] and filled["data"]["artists"] == ["Ezra Collective"]
    assert filled["data"]["album"] == TRACK["album"] and "artwork" not in filled["data"]
    assert covered["data"]["artwork"] == art and covered["private"] is True
    assert len(asked) == 3, "no read after the track was confirmed"
    everything = json.dumps([first, *later])
    assert "Yesterday" not in everything and "scdn" not in everything and "open.spotify" not in everything


@pytest.mark.parametrize(
    "found,track,shown",
    [
        (SONG, TRACK, True),  # the very song: trusted on the first read
        (SONG, OLD, False),
        (spotify.Found(f"spotify:album:{ID}", "dance, no one's watching", "album"), TRACK, True),
        (spotify.Found(f"spotify:album:{ID}", "Another Album", "album"), TRACK, False),
        (spotify.Found(f"spotify:artist:{ID}", "Ezra Collective", "artist"), TRACK, True),
        (spotify.Found(f"spotify:artist:{ID}", "Ezra", "artist"), TRACK, False),
        (PLAYLIST, TRACK, False),  # a playlist's first read may be the old song: never trusted
        (SONG, {**TRACK, "status": "Paused"}, False),
    ],
)
def test_a_read_is_shown_only_when_it_is_what_was_asked_for(monkeypatch, found, track, shown):
    _scene(monkeypatch, found)

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [track], asked))
            first = await _play(ws, reader)
            await _filled(hub)
            later = await _cards(reader)
            answering.cancel()
            return first, later, asked

    first, later, asked = asyncio.run(run())
    if shown:
        assert [m["title"] for m in later] == [TRACK["title"]] and later[0]["id"] == first["id"]
        assert len(asked) == 1
    else:
        assert _unconfirmed(later) and later[0]["id"] == first["id"] and later[0]["title"] == first["title"]
        assert len(asked) == 5, "bounded: five reads, then the card says it was not confirmed"


@pytest.mark.parametrize("reply", [None, "never", "times out"])
def test_details_that_never_arrive_leave_the_card_and_end_the_reads(monkeypatch, reply):
    """Nothing playing on every read, or a client that never answers: the
    card stays, the request is long done, Stop ends a read left open, and
    an unanswered read ends by itself and is not repeated."""
    _scene(monkeypatch, PLAYLIST)
    if reply == "times out":
        monkeypatch.setattr(session_mod, "PLAYING_READ_TIMEOUT_S", 0.05)

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, ["never" if reply else None], asked))
            await _play(ws, reader)
            await until(ws, "task.updated", state="done")
            if reply == "times out":
                await _filled(hub)
                assert len(asked) == 1 and not s2.turn_busy()
            elif reply == "never":
                await asyncio.sleep(0.1)
                assert len(asked) == 1 and not hub.filling.done()
                filling = hub.filling
                await s2.stop(notify=False)  # what the Stop shortcut does to a standby session
                await asyncio.gather(filling, return_exceptions=True)
                assert filling.cancelled() and hub.filling is None
            else:
                await _filled(hub)
                assert len(asked) == 5
            later = await _cards(reader)
            answering.cancel()
            return later

    later = asyncio.run(run())
    # Nothing playing on every read is evidence against; no answer is none.
    assert _unconfirmed(later) if reply is None else later == []


def test_a_read_that_times_out_after_a_mismatch_still_ends_not_confirmed(monkeypatch):
    """Codex on #993: an answered read, then one that times out, must not
    leave "Starting" on the card once the reads have ended."""
    _scene(monkeypatch, SONG)
    monkeypatch.setattr(session_mod, "PLAYING_READ_TIMEOUT_S", 0.05)

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [OLD, "never"], asked))
            first = await _play(ws, reader)
            await _filled(hub)
            later = await _cards(reader)
            answering.cancel()
            return first, later, asked

    first, later, asked = asyncio.run(run())
    assert len(asked) == 2, "no read after the one that timed out"
    assert _unconfirmed(later) and later[0]["id"] == first["id"]


@pytest.mark.parametrize("how", ["stop", "dismiss", "newer"])
def test_nothing_is_read_or_shown_after_a_stop_a_dismissal_or_a_newer_card(monkeypatch, how):
    _scene(monkeypatch, PLAYLIST, reads=(0.01, 0.2, 0.01, 0.01, 0.01))

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [OLD, TRACK], asked))
            first = await _play(ws, reader)
            await until(ws, "task.updated", state="done")
            await asyncio.sleep(0.08)  # the first read is in; the second waits
            assert len(asked) == 1
            filling = hub.filling
            if how == "stop":
                await s.stop()
            elif how == "dismiss":
                assert await hub.action(first["id"], "dismiss") is None
            else:
                from freefall.server.cards import volume_card

                level = {"percent": 40, "muted": False}
                await s.show_card(volume_card(level, {"percent": 30, "muted": False}, undo=False))
            await asyncio.gather(filling, return_exceptions=True)
            later = await _cards(reader, quiet=0.3)
            answering.cancel()
            return first, later, asked

    first, later, asked = asyncio.run(run())
    assert len(asked) == 1, "no read after it ended"
    assert not [m for m in later if m["type"] == "card" and m.get("title") == TRACK["title"]]


def test_a_dry_run_or_a_client_that_cannot_read_asks_nothing(monkeypatch):
    _scene(monkeypatch, PLAYLIST)

    async def run(mode, standby_caps):
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub, mode=mode, capabilities=standby_caps) as (ws2, s2),
            _client(hub, mode=mode, capabilities=standby_caps) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [TRACK], asked))
            await send(ws, "input.text.append", text="play house music")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")
            started = hub.filling is not None
            await _filled(hub)
            await asyncio.sleep(0.05)
            answering.cancel()
            return started, asked

    assert asyncio.run(run("dry-run", CAPS)) == (False, [])  # a dry run played nothing: no card, no read
    started, asked = asyncio.run(run("background", [*EXACT, "media.mpris"]))  # older clients without media.now
    assert asked == []


def test_a_request_session_is_never_used_for_the_reads(monkeypatch):
    """With no standby client the request session could answer, but a read
    there would make it busy and refuse the user's next request: no read."""
    _scene(monkeypatch, PLAYLIST)

    async def run():
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=CAPS) as (ws, s):
            await _play(ws, reader)
            await until(ws, "task.updated", state="done")
            await _filled(hub)
            assert s.can_read_now() and hub.reader() is None and not s.turn_busy()
            await send(ws, "input.text.append", text="volume down")  # the next request is taken
            assert (await until(ws, "computer.commands"))["cmds"][0]["line"].startswith("volume")

    asyncio.run(run())


def test_details_that_arrive_during_a_screen_capture_are_not_put_on_the_stage(monkeypatch):
    """Another session holds the stage hidden for a capture when the new
    track is read: the fill waits for the capture to end like any answer
    card, and the hidden stage is sent nothing meanwhile."""
    _scene(monkeypatch, SONG, reads=(0.05, 0.01, 0.01, 0.01, 0.01))

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [TRACK], asked))
            first = await _play(ws, reader)
            hub._masks += 1  # a capture in progress
            during = await _cards(reader, quiet=0.25)
            hub._masks -= 1
            hub._changed.set()  # the capture ended
            await _filled(hub)
            after = await _cards(reader)
            answering.cancel()
            return first, during, after

    first, during, after = asyncio.run(run())
    assert [m for m in during if m["type"] == "card"] == []
    assert [(m["id"], m["title"]) for m in after] == [(first["id"], TRACK["title"])]


@pytest.mark.parametrize(
    "reads",
    [
        [dict(OLD, url=""), OLD],  # the address arrives on the second read
        [OLD, dict(OLD, url="")],
        [dict(OLD, album=""), OLD],
        [OLD, dict(OLD, title=OLD["title"].upper(), url="")],
        [dict(OLD, url="", artists=[]), OLD],  # the artists arrive late too
        [OLD, dict(OLD, url="", artists=[])],
        [dict(OLD, url="", artists=[], album=""), dict(OLD, url="")],
    ],
)
def test_the_same_song_with_more_details_is_not_a_new_song(monkeypatch, reads):
    """Codex on #466: an address that appears between two reads is not a
    change of song. The playlist card keeps what was asked for."""
    _scene(monkeypatch, PLAYLIST)

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, reads, asked))
            await _play(ws, reader)
            await _filled(hub)
            later = await _cards(reader)
            answering.cancel()
            return later, asked

    later, asked = asyncio.run(run())
    assert _unconfirmed(later) and later[0]["title"] == PLAYLIST.name and len(asked) == 5


@pytest.mark.parametrize("ending", ["stop", "socket closes"])
def test_a_cover_still_being_fetched_ends_with_stop_but_not_with_the_socket(monkeypatch, ending):
    """Codex on #466: the cover is fetched by its own task. After an
    explicit Stop it must not paint; the request's socket closing (the
    voice client does that after every request) is not a Stop."""
    _scene(monkeypatch, PLAYLIST)
    release = asyncio.Event()

    async def fetch(url):
        await release.wait()
        return "data:image/jpeg;base64,AAAA"

    monkeypatch.setattr(cover, "fetch", fetch)
    monkeypatch.setattr(cover, "cached", lambda url: None)
    monkeypatch.setattr(cover, "allowed", lambda url: True)

    async def run():
        asked = []
        async with _stage_hub() as (hub, reader), _standby(hub) as (ws2, s2):
            async with _client(hub, capabilities=CAPS) as (ws, s):
                answering = asyncio.create_task(_answer_reads(ws2, [OLD, TRACK], asked))
                first = await _play(ws, reader)
                await _filled(hub)
                filled = await _cards(reader)
                assert [m["title"] for m in filled] == [TRACK["title"]]
                if ending == "stop":
                    await s.stop()
                else:
                    await s.stop(False, ending=True)  # what close() does
            release.set()
            later = await _cards(reader, quiet=0.3)
            answering.cancel()
            return first, later

    first, later = asyncio.run(run())
    painted = [m for m in later if m["type"] == "card"]
    if ending == "stop":
        assert painted == []
    else:
        assert [(m["id"], "artwork" in m["data"]) for m in painted] == [(first["id"], True)]


def test_a_different_title_without_addresses_is_a_new_song(monkeypatch):
    """The positive case of the fallback: no addresses on either read, the
    title changed, so the playlist has moved on to its own first song."""
    _scene(monkeypatch, PLAYLIST)
    new = dict(TRACK, url="")

    async def run():
        asked = []
        async with (
            _stage_hub() as (hub, reader),
            _standby(hub) as (ws2, s2),
            _client(hub, capabilities=CAPS) as (ws, s),
        ):
            answering = asyncio.create_task(_answer_reads(ws2, [dict(OLD, url="", artists=[]), new], asked))
            first = await _play(ws, reader)
            await _filled(hub)
            later = await _cards(reader)
            answering.cancel()
            return first, later

    first, later = asyncio.run(run())
    assert [(m["id"], m["title"]) for m in later] == [(first["id"], TRACK["title"])]
