"""System actions as stage cards with Undo (#223, #236): a volume change,
an output switch or a Bluetooth change shows from -> to, and Undo puts it
back through the same gate and client path as any line, on whichever client
session of this launch is live when Undo is clicked (the voice client's
request session is usually gone by then). Offline: real stage hub on a
private socket, a fake stage window, fake Linux clients."""

import asyncio

import pytest
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

from test_server import client, frame, send, until
from test_stage import TOKEN, _next, _stage
from ws_test_server import socket_dir, ws_connection

from freefall.config import Config
from freefall.server import Hub
from freefall.server.cards import bluetooth_card, undo_volume_lines, volume_card
from freefall.server.dispatch import bluetooth_change, output_change, volume_change
from freefall.server.stage import StageHub

LEVELS = {"before": {"percent": 45, "muted": False}, "after": {"percent": 35, "muted": False}}


def test_volume_change_reads_only_well_formed_levels():
    ok = {"percent": 45, "muted": False}
    assert volume_change({"before": ok, "after": {"percent": 35, "muted": False}}) == (
        ok,
        {"percent": 35, "muted": False},
    )
    for bad in (
        {},
        {"before": ok},
        {"before": ok, "after": {"percent": "35", "muted": False}},
        {"before": ok, "after": {"percent": True, "muted": False}},
        {"before": ok, "after": {"percent": 900, "muted": False}},
        {"before": ok, "after": {"percent": 35}},
    ):
        assert volume_change(bad) is None, bad


def test_undo_lines_put_back_the_level_and_mute_state():
    a, b = {"percent": 45, "muted": False}, {"percent": 35, "muted": False}
    assert undo_volume_lines(a, b) == ["volume 45"]
    assert undo_volume_lines(a, {"percent": 45, "muted": True}) == ["volume unmute"]
    assert undo_volume_lines({"percent": 30, "muted": True}, {"percent": 30, "muted": False}) == ["volume mute"]
    assert undo_volume_lines(a, a) == []  # nothing changed: no card
    card = volume_card(a, b, cid="c_v")
    assert card["data"]["from"] == "45%" and card["data"]["to"] == "35%"
    assert [x["id"] for x in card["actions"]] == ["undo"]


def test_a_level_above_100_gets_no_undo_rather_than_a_different_level():
    """Lines stop at 100%: an Undo to 100 would not restore the 120% the card shows."""
    loud, quiet = {"percent": 120, "muted": False}, {"percent": 60, "muted": False}
    assert undo_volume_lines(loud, quiet) is None
    card = volume_card(loud, quiet, undo=False)
    assert card["data"]["from"] == "120%" and card["actions"] == []


def test_bluetooth_and_output_changes_need_the_clients_exact_report():
    assert bluetooth_change("connect", {"via": "bluez-connect", "device": "WH-1000XM5"}) == ("connect", "WH-1000XM5")
    for bad in (
        {"via": "bluez", "device": "WH-1000XM5"},  # not the op it claims
        {"via": "bluez-disconnect", "device": "WH-1000XM5"},
        {"via": "noop", "device": "WH-1000XM5"},
        {"via": "", "device": "WH-1000XM5"},
        {"via": "bluez-already-connected", "device": "WH-1000XM5"},
        {"via": "dry-run"},
        {"via": "bluez-connect"},  # no device named: no Undo by the user's words
        {"via": "bluez-connect", "device": "x" * 101},
        {"via": "bluez-connect", "device": "bad\nname"},
        None,
    ):
        assert bluetooth_change("connect", bad) is None, bad
    assert output_change({"via": "wpctl", "from": "Speakers", "to": "TV"}) == ("Speakers", "TV")
    for bad in ({"via": "wpctl"}, {"via": "dry-run", "from": "A", "to": "B"}, {"via": "wpctl", "from": "A", "to": "A"}):
        assert output_change(bad) is None, bad
    # Two headsets never look the same: the device is in the title.
    assert bluetooth_card("connect", "WH-1000XM5")["title"] == "Bluetooth · WH-1000XM5"


@asynccontextmanager
async def _stage_hub():
    hub = StageHub(TOKEN)
    with socket_dir() as tmp:
        os.chmod(tmp, 0o700)
        path = Path(tmp) / "stage.sock"
        async with await hub.serve(path):
            reader, writer = await _stage(path)
            assert (await _next(reader))["type"] == "ready"
            try:
                yield hub, reader
            finally:
                writer.close()


EXACT = ["system.exact"]


@asynccontextmanager
async def _client(hub, mode="background", capabilities=EXACT):
    """A request session of this launch (as the voice client opens one)."""
    async with client(mode, platform="linux", capabilities=capabilities) as (ws, s):
        s.stage = hub  # as if the handshake carried this launch's token
        hub.attach(s)
        try:
            yield ws, s
        finally:
            hub.owner_ended(s)  # what the server does when the socket closes


@asynccontextmanager
async def _standby(hub, mode="background"):
    """A client of this launch standing by between requests: no frames."""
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
                capabilities=EXACT,
            )
            await until(ws, "session.created", brain="freefall/0.2")
            s = next(iter(server.standby))
            s.stage = hub
            hub.attach(s)
            try:
                yield ws, s
            finally:
                hub.owner_ended(s)


async def _volume_down(hub, reader, ws, s):
    await send(ws, "input.text.append", text="turn the volume down")
    cmd = (await until(ws, "computer.commands"))["cmds"][0]
    assert cmd["line"] == "volume -10"
    await send(
        ws,
        "computer.command.results",
        results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "wpctl", **LEVELS})],
    )
    card = await _next(reader)
    assert card["type"] == "card" and card["kind"] == "system"
    assert (card["data"]["from"], card["data"]["to"]) == ("45%", "35%")
    await until(ws, "task.updated", state="done")
    await asyncio.wait_for(s.job, 2)
    return card


def test_turning_the_volume_down_shows_a_card_and_undo_restores_it():
    async def run():
        async with _stage_hub() as (hub, reader), _client(hub) as (ws, s):
            card = await _volume_down(hub, reader, ws, s)
            # Undo from the window: the old level goes back through the client.
            assert await hub.action(card["id"], "undo") is None  # runs as the session job
            updated = await _next(reader)  # the button is gone everywhere at once
            assert updated["id"] == card["id"] and updated["actions"] == []
            back = (await until(ws, "computer.commands"))["cmds"][0]
            assert back["line"] == "volume 45"
            await send(ws, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=2, ok=True)])
            assert await asyncio.wait_for(s.job, 2) is True
            await asyncio.sleep(0.05)
            assert await hub.action(card["id"], "undo") == "not_offered"  # once only

    asyncio.run(run())


def test_undo_after_the_voice_request_closed_runs_once_on_the_client_standing_by():
    """#236: the voice client closes its request socket at task done. Undo
    then needs a live client of this launch: none -> refused and still
    offered; a standby client (no frames) -> the old level goes back once."""

    async def run():
        async with _stage_hub() as (hub, reader):
            async with _client(hub) as (ws, s):
                card = await _volume_down(hub, reader, ws, s)
            assert hub.clients == []
            assert await hub.action(card["id"], "undo") == "no_client"
            assert "undo" in hub.cards[card["id"]].offered  # nothing claimed
            async with _standby(hub) as (ws2, s2):
                assert s2.ring.newest() is None
                assert await hub.action(card["id"], "undo") is None
                assert (await _next(reader))["actions"] == []
                back = (await until(ws2, "computer.commands"))["cmds"][0]
                assert back["line"] == "volume 45" and back["mode"] == "background"
                await send(ws2, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=2, ok=True)])
                assert await asyncio.wait_for(s2.job, 2) is True
                assert await hub.action(card["id"], "undo") == "not_offered"

    asyncio.run(run())


def test_an_undo_the_client_refuses_is_reported_and_offered_again():
    async def run():
        async with _stage_hub() as (hub, reader):
            async with _client(hub) as (ws, s):
                card = await _volume_down(hub, reader, ws, s)
            async with _standby(hub) as (ws2, s2):
                assert await hub.action(card["id"], "undo") is None
                assert (await _next(reader))["actions"] == []
                back = (await until(ws2, "computer.commands"))["cmds"][0]
                await send(
                    ws2,
                    "computer.command.results",
                    results=[dict(cmd_id=back["cmd_id"], at=2, ok=False, error="volume_failed: wpctl exited 1")],
                )
                assert await asyncio.wait_for(s2.job, 2) is False
                again = await _next(reader)
                assert again["id"] == card["id"] and [a["id"] for a in again["actions"]] == ["undo"]
                assert await _next(reader) == {"type": "rejected", "card": card["id"], "reason": "failed"}

    asyncio.run(run())


def test_a_dry_run_client_never_runs_an_undo():
    async def run():
        async with _stage_hub() as (hub, reader):
            async with _client(hub) as (ws, s):
                card = await _volume_down(hub, reader, ws, s)
            async with _standby(hub, mode="dry-run"):
                assert await hub.action(card["id"], "undo") == "no_client"

    asyncio.run(run())


def test_a_dry_run_or_an_unknown_level_shows_no_undo_card():
    async def run():
        async with _stage_hub() as (hub, reader), _client(hub) as (ws, s):
            await send(ws, "input.text.append", text="turn the volume down")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "wpctl"})],
            )
            await until(ws, "task.updated", state="done")
            await asyncio.sleep(0.05)
            assert hub.cards == {}

    asyncio.run(run())


def _with_volume_card(test):
    async def run():
        async with _stage_hub() as (hub, reader), _client(hub) as (ws, s):
            card = await _volume_down(hub, reader, ws, s)
            await test(hub, reader, ws, s, card)

    asyncio.run(run())


def test_stop_cancels_an_undo_waiting_for_the_client_and_offers_it_again():
    async def t(hub, reader, ws, s, card):
        assert await hub.action(card["id"], "undo") is None
        assert (await _next(reader))["actions"] == []
        await until(ws, "computer.commands")  # sent, not yet acknowledged
        undo_job = s.job
        await s.stop()
        assert undo_job.cancelled() or undo_job.done()
        assert not s.turn_busy() or s.stopping
        again = await _next(reader)
        assert [a["id"] for a in again["actions"]] == ["undo"]

    _with_volume_card(t)


def test_undo_is_refused_while_another_task_runs_and_stays_offered():
    async def t(hub, reader, ws, s, card):
        busy = asyncio.Event()
        s.job = asyncio.create_task(busy.wait())  # another task owns the turn
        try:
            assert await hub.action(card["id"], "undo") == "busy"
            assert "undo" in hub.cards[card["id"]].offered
        finally:
            busy.set()
            await s.job

    _with_volume_card(t)


def test_switching_the_output_replaces_the_volume_card_with_a_switch_back_undo():
    """Level Undo sets the default output's level: after "switch the audio
    to X" it would change the new output, so that card goes. The switch has
    its own card, whose Undo names the old output in full."""

    async def t(hub, reader, ws, s, card):
        await send(ws, "input.text.append", text="switch the audio to the tv")
        cmd = (await until(ws, "computer.commands"))["cmds"][0]
        assert cmd["line"].startswith("volume output")
        observed = {"via": "wpctl", "from": "Ryzen HD Audio Controller Speaker", "to": "LG TV HDMI"}
        await send(
            ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=3, ok=True, observed=observed)]
        )
        assert await _next(reader) == {"type": "dismiss", "id": card["id"]}
        out = await _next(reader)
        assert out["title"] == "Sound output"
        assert (out["data"]["from"], out["data"]["to"]) == ("Ryzen HD Audio Controller Speaker", "LG TV HDMI")
        await until(ws, "task.updated", state="done")
        await asyncio.wait_for(s.job, 2)
        assert card["id"] not in hub.cards
        assert await hub.action(out["id"], "undo") is None
        back = (await until(ws, "computer.commands"))["cmds"][0]
        assert back["line"] == 'volume output "Ryzen HD Audio Controller Speaker"'
        assert back["exact"] is True  # the client matches the full name only
        await send(ws, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=4, ok=True)])
        assert await asyncio.wait_for(s.job, 2) is True

    _with_volume_card(t)


def _bluetooth(observed, test, capabilities=EXACT):
    async def run():
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=capabilities) as (ws, s):
            await send(ws, "input.text.append", text="connect my headphones")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"].startswith("bluetooth connect")
            await send(
                ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed=observed)]
            )
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 2)
            await test(hub, reader, ws, s, cmd)

    asyncio.run(run())


def test_connecting_bluetooth_shows_a_card_whose_undo_disconnects_the_exact_device():
    """The user said "headphones"; Undo names the device the client changed."""

    async def t(hub, reader, ws, s, cmd):
        card = await _next(reader)
        assert card["kind"] == "system" and card["data"]["to"] == "Connected"
        assert card["title"] == "Bluetooth · Sony WH-1000XM5"
        assert await hub.action(card["id"], "undo") is None
        back = (await until(ws, "computer.commands"))["cmds"][0]
        assert back["line"] == 'bluetooth disconnect "Sony WH-1000XM5"'
        assert back["exact"] is True  # never "Sony WH-1000XM5 Pro" if this one went away
        await send(ws, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=2, ok=True)])
        assert await asyncio.wait_for(s.job, 2) is True

    _bluetooth({"via": "bluez-connect", "device": "Sony WH-1000XM5"}, t)


def test_a_bluetooth_change_without_an_exact_report_shows_no_undo():
    async def t(hub, reader, ws, s, cmd):
        await asyncio.sleep(0.05)
        assert hub.cards == {}

    for observed in ({"via": "bluez-already-connected"}, {"via": "bluez-connect"}, {"via": "bluez"}):
        _bluetooth(observed, t)


def test_a_standby_session_only_answers_commands_and_is_preferred_for_undo():
    async def run():
        async with _stage_hub() as (hub, reader), _client(hub) as (ws, s):
            card = await _volume_down(hub, reader, ws, s)
            async with _standby(hub) as (ws2, s2):
                assert s2.standby and not s.standby
                await send(ws2, "input.text.append", text="open the terminal")
                await until(ws2, "error", code="bad_event")
                await ws2.send(b"not a frame")
                await until(ws2, "error", code="bad_event")
                assert s2.ring.newest() is None and s2.job is None
                # Both could run it: the standby session does, not the request one.
                assert await hub.action(card["id"], "undo") is None
                back = (await until(ws2, "computer.commands"))["cmds"][0]
                assert back["line"] == "volume 45"
                await send(ws2, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=2, ok=True)])
                assert await asyncio.wait_for(s2.job, 2) is True

    asyncio.run(run())


def test_a_client_that_cannot_name_devices_exactly_gets_no_bluetooth_undo():
    """An older client re-resolves names loosely ("Studio" -> "Studio Pro")."""

    async def t(hub, reader, ws, s, cmd):
        card = await _next(reader)
        assert card["title"] == "Bluetooth · Sony WH-1000XM5" and card["actions"] == []

    _bluetooth({"via": "bluez-connect", "device": "Sony WH-1000XM5"}, t, capabilities=[])


def test_an_exact_undo_never_runs_on_a_client_without_exact_names():
    async def run():
        async with _stage_hub() as (hub, reader):
            async with _client(hub) as (ws, s):
                await send(ws, "input.text.append", text="connect my headphones")
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                observed = {"via": "bluez-connect", "device": "Sony WH-1000XM5"}
                await send(
                    ws,
                    "computer.command.results",
                    results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed=observed)],
                )
                card = await _next(reader)
                await until(ws, "task.updated", state="done")
                await asyncio.wait_for(s.job, 2)
            async with _client(hub, capabilities=[]) as (ws2, s2):
                assert await hub.action(card["id"], "undo") == "no_client"
                assert "undo" in hub.cards[card["id"]].offered

    asyncio.run(run())


class _Writer:
    def __init__(self):
        self.data = b""

    def write(self, b):
        self.data += b

    async def drain(self):
        pass

    def close(self):
        pass


async def _control(server, req):
    reader = asyncio.StreamReader()
    reader.feed_data(json.dumps(req).encode() + b"\n")
    reader.feed_eof()
    writer = _Writer()
    await server.control(reader, writer)
    return json.loads(writer.data)


def test_one_hub_with_a_request_and_a_standby_socket_routes_stop_to_both():
    """MCP control ignores the standby socket (no "connect only one app"),
    and Stop reaches both the request and an Undo running on standby."""

    async def run():
        server = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
        modes = ["dry-run", "background", "drive"]
        with socket_dir() as tmp:
            async with (
                ws_connection(server.websocket, tmp + "/a") as ws,
                ws_connection(server.websocket, tmp + "/b") as ws2,
            ):
                await send(ws, "session.create", mode="background", modes=modes, platform="linux")
                await until(ws, "session.created", brain="freefall/0.2")
                await ws.send(frame())
                await send(ws, "media.frame.meta", seq=17, display=7)
                await send(ws2, "session.create", mode="background", modes=modes, platform="linux", standby=True)
                await until(ws2, "session.created", brain="freefall/0.2")
                assert len(server.sessions) == 1 and len(server.standby) == 1
                request, standby = next(iter(server.sessions)), next(iter(server.standby))
                assert await _control(server, {"op": "set_mode", "mode": "background"}) == {
                    "value": {"mode": "background"}
                }
                undo = await standby.start_undo(["volume 45"], "Undo volume")
                await until(ws2, "computer.commands")  # sent, never acknowledged
                assert await _control(server, {"op": "stop"}) == {"value": {"stopped": True}}
                assert undo.cancelled() or undo.done()
                assert request.stopping or not request.turn_busy()

    asyncio.run(run())


def test_a_broken_standby_socket_never_keeps_stop_from_the_request():
    """Stop reaches the request (its partial voice upload is dropped) even
    when the standby socket fails as Stop runs."""

    async def run():
        server = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
        modes = ["dry-run", "background", "drive"]
        with socket_dir() as tmp:
            async with (
                ws_connection(server.websocket, tmp + "/a") as ws,
                ws_connection(server.websocket, tmp + "/b") as ws2,
            ):
                await send(ws, "session.create", mode="background", modes=modes, platform="linux")
                await until(ws, "session.created", brain="freefall/0.2")
                await send(ws2, "session.create", mode="background", modes=modes, platform="linux", standby=True)
                await until(ws2, "session.created", brain="freefall/0.2")
                request, standby = next(iter(server.sessions)), next(iter(server.standby))
                request.audio.extend(b"\x00" * 240)  # a partial voice upload
                standby.emit = AsyncMock(side_effect=BrokenPipeError())
                standby.ws.send = AsyncMock(side_effect=BrokenPipeError())
                undo = await standby.start_undo(["volume 45"], "Undo volume")
                await asyncio.sleep(0)
                assert await _control(server, {"op": "stop"}) == {"value": {"stopped": True}}
                assert len(request.audio) == 0 and request.audio_cancelled
                await asyncio.gather(undo, return_exceptions=True)  # it broke with its socket

    asyncio.run(run())


TRACK = {
    "status": "Playing",
    "title": "God Gave Me Feet For Dancing (feat. Yazmin Lacey)",
    "artists": ["Ezra Collective"],
    "album": "Dance, No One's Watching",
    "art_url": "https://i.scdn.co/image/ab67616d0000b273e8e913bf1a4776a5fe27ce28",
    "url": "https://open.spotify.com/track/2mxQ3VWWk47YCo9RB2fkOk",
}


def test_now_playing_reads_only_well_formed_tracks():
    from freefall.server.dispatch import now_playing

    assert now_playing({"via": "mpris", "now": TRACK}) == TRACK
    assert now_playing({"via": "mpris", "now": None}) == {}
    assert now_playing({"via": "mpris", "now": {**TRACK, "title": "  "}}) == {}
    assert now_playing({"via": "mpris"}) is None
    assert now_playing("odd") is None
    odd = now_playing(
        {"now": {**TRACK, "url": "javascript:alert(1)", "art_url": 5, "artists": ["A", 3, " "], "status": "x"}}
    )
    assert (odd["url"], odd["art_url"], odd["artists"], odd["status"]) == ("", "", ["A"], "")


def test_whats_playing_shows_a_now_playing_card_and_changes_nothing():
    async def run():
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=caps) as (ws, s):
            await send(ws, "input.text.append", text="who's this artist?")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == "media now"
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "mpris", "now": TRACK})],
            )
            card = await _next(reader)
            assert (card["kind"], card["title"], card["actions"]) == ("info", TRACK["title"], [])
            data = card["data"]
            assert data["variant"] == "now_playing" and data["artists"] == ["Ezra Collective"]
            assert data["text"] == "Ezra Collective · Dance, No One's Watching"
            assert data["source"] == "Spotify" and "url" not in data and "art_url" not in data
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_nothing_playing_says_so_and_without_a_window_one_say_line():
    async def run():
        caps = [*EXACT, "media.mpris", "media.now"]
        async with client("background", platform="linux", capabilities=caps) as (ws, s):
            await send(ws, "input.text.append", text="what's playing")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "mpris", "now": None})],
            )
            said = await until(ws, "say")
            assert said["text"] == "Nothing is playing."
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_media_now_needs_the_capability():
    from freefall.commands import parse_line
    from freefall.server.dispatch import WireSink
    from freefall.server.session import Session

    s = Session(Config())
    try:
        s.mode = "background"
        s.capabilities = ["open.app_only", "media.mpris"]
        res = asyncio.run(WireSink(s).execute(parse_line("media now"), None))
        assert res.error and "cannot say what is playing" in res.error
    finally:
        s.tasks.close()


def test_now_playing_waits_for_another_sessions_capture_even_for_its_notification():
    async def run():
        hub = StageHub(TOKEN)  # no window: masking needs no confirmation
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _client(hub, capabilities=caps) as (ws, s):
            async with hub.masked():
                await send(ws, "input.text.append", text="what's playing")
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                await send(
                    ws,
                    "computer.command.results",
                    results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "mpris", "now": TRACK})],
                )
                # No notification while another session's capture runs.
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(until(ws, "say"), 0.3)
            said = await until(ws, "say")
            assert said["text"].startswith(TRACK["title"])
            await until(ws, "task.updated", state="done")
            assert hub.cards == {}

    asyncio.run(run())


def test_without_a_window_the_say_line_goes_out_and_no_card_waits_for_a_late_one():
    async def run():
        hub = StageHub(TOKEN)  # no window connected
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _client(hub, capabilities=caps) as (ws, s):
            await send(ws, "input.text.append", text="who sings this")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            await send(
                ws,
                "computer.command.results",
                results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "mpris", "now": TRACK})],
            )
            said = await until(ws, "say")
            assert said["text"] == f"{TRACK['title']} by Ezra Collective"
            await until(ws, "task.updated", state="done")
            assert hub.cards == {}, "a late window must not get a duplicate"

    asyncio.run(run())


def test_a_new_track_replaces_only_the_last_now_playing_card_whoever_published_it():
    from freefall.server.cards import now_playing_card

    async def run():
        async with _stage_hub() as (hub, reader):
            a, b = object(), object()
            weather = {
                "id": "c_weather",
                "kind": "info",
                "state": "ready",
                "title": "Weather",
                "data": {"variant": "weather", "text": "14 C"},
                "actions": [],
                "private": False,
            }
            await hub.publish(weather, owner=a)
            first = now_playing_card(TRACK)
            await hub.publish(first, owner=a)
            second = now_playing_card({**TRACK, "title": "Another song"})
            await hub.publish(second, owner=b)
            nothing = now_playing_card({})
            await hub.publish(nothing, owner=a)
            assert set(hub.cards) == {"c_weather", nothing["id"]}
            assert all(c.msg["private"] for k, c in hub.cards.items() if k != "c_weather")

    asyncio.run(run())


ART = "data:image/jpeg;base64,/9j/AAAA"


async def _ask_whats_playing(ws, track=TRACK):
    await send(ws, "input.text.append", text="what's playing")
    cmd = (await until(ws, "computer.commands"))["cmds"][0]
    await send(
        ws,
        "computer.command.results",
        results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "mpris", "now": track})],
    )


def test_the_cover_follows_the_card_and_a_repeat_shows_it_at_once(monkeypatch):
    from freefall.tools import cover

    gate = asyncio.Event()
    asked = []

    async def fetch(url, **kw):
        asked.append(url)
        await gate.wait()  # the card is up before the cover arrives
        cover._cache[url] = ART
        return ART

    monkeypatch.setattr(cover, "fetch", fetch)

    async def run():
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=caps) as (ws, s):
            await _ask_whats_playing(ws)
            card = await _next(reader)
            assert "artwork" not in card["data"]
            await until(ws, "task.updated", state="done")  # the task never waits for the cover
            gate.set()
            update = await _next(reader)
            assert update["id"] == card["id"] and update["data"]["artwork"] == ART
            await _ask_whats_playing(ws)
            again = await _next(reader)
            if again["type"] == "dismiss":  # the single now-playing slot replaces the old card
                again = await _next(reader)
            assert again["data"]["artwork"] == ART and asked == [TRACK["art_url"]]

    asyncio.run(run())


def test_a_closed_card_gets_no_cover_and_other_hosts_are_never_asked(monkeypatch):
    from freefall.tools import cover

    gate = asyncio.Event()
    asked = []

    async def fetch(url, **kw):
        asked.append(url)
        await gate.wait()
        return ART

    monkeypatch.setattr(cover, "fetch", fetch)

    async def run():
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=caps) as (ws, s):
            await _ask_whats_playing(ws, {**TRACK, "art_url": "https://example.com/cover.jpg"})
            await _next(reader)
            await until(ws, "task.updated", state="done")
            await _ask_whats_playing(ws)
            card = await _next(reader)
            if card["type"] == "dismiss":
                card = await _next(reader)
            await hub.dismiss(card["id"])  # closed before the cover came
            gate.set()
            await asyncio.sleep(0.05)
            assert card["id"] not in hub.cards
            assert asked == [TRACK["art_url"]]

    asyncio.run(run())


def test_a_late_cover_never_moves_the_card_in_front_of_a_newer_one(monkeypatch):
    from freefall.tools import cover

    gate = asyncio.Event()

    async def fetch(url, **kw):
        await gate.wait()
        return ART

    monkeypatch.setattr(cover, "fetch", fetch)

    async def run():
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _stage_hub() as (hub, reader), _client(hub, capabilities=caps) as (ws, s):
            await _ask_whats_playing(ws)
            album = await _next(reader)
            await until(ws, "task.updated", state="done")
            newer = volume_card({"percent": 45, "muted": False}, {"percent": 35, "muted": False}, undo=False)
            assert await s.show_card(newer)
            assert (await _next(reader))["id"] == newer["id"]
            gate.set()
            await asyncio.sleep(0.05)
            assert list(hub.cards) == [album["id"], newer["id"]]  # order kept, no update sent
            assert "artwork" not in hub.cards[album["id"]].msg["data"]
            with pytest.raises(asyncio.TimeoutError):
                await _next(reader, timeout=0.2)

    asyncio.run(run())


def test_the_cover_still_arrives_after_the_request_session_closed(monkeypatch):
    from freefall.tools import cover

    gate = asyncio.Event()

    async def fetch(url, **kw):
        await gate.wait()
        return ART

    monkeypatch.setattr(cover, "fetch", fetch)

    async def run():
        caps = [*EXACT, "media.mpris", "media.now"]
        async with _stage_hub() as (hub, reader):
            async with _client(hub, capabilities=caps) as (ws, s):
                await _ask_whats_playing(ws)
                card = await _next(reader)
                await until(ws, "task.updated", state="done")
            # The voice client's request socket is gone; the card stays up.
            gate.set()
            update = await _next(reader)
            assert update["id"] == card["id"] and update["data"]["artwork"] == ART
            assert hub.cards[card["id"]].owner is None

    asyncio.run(run())
