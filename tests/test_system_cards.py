"""System actions as stage cards with Undo (#223): a volume change shows
from -> to, and Undo puts the level back through the same gate and client
path as any line. Offline: real stage hub on a private socket, a fake
stage window, a fake Linux client that reports levels."""

import asyncio
import os
from pathlib import Path

from test_server import client, send, until
from test_stage import TOKEN, _next, _stage
from ws_test_server import socket_dir

from freefall.server.cards import undo_volume_lines, volume_card
from freefall.server.dispatch import volume_change
from freefall.server.stage import StageHub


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
    assert undo_volume_lines({"percent": 120, "muted": False}, b) == ["volume 100"]  # lines stop at 100
    card = volume_card(a, b, cid="c_v")
    assert card["data"]["from"] == "45%" and card["data"]["to"] == "35%"
    assert [x["id"] for x in card["actions"]] == ["undo"]


def test_turning_the_volume_down_shows_a_card_and_undo_restores_it():
    async def run():
        hub = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await hub.serve(path):
                reader, writer = await _stage(path)
                assert (await _next(reader))["type"] == "ready"
                async with client("background", platform="linux") as (ws, s):
                    s.stage = hub  # as if the handshake carried this launch's token
                    await send(ws, "input.text.append", text="turn the volume down")
                    cmd = (await until(ws, "computer.commands"))["cmds"][0]
                    assert cmd["line"] == "volume -10"
                    level = {"before": {"percent": 45, "muted": False}, "after": {"percent": 35, "muted": False}}
                    await send(
                        ws,
                        "computer.command.results",
                        results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "wpctl", **level})],
                    )
                    card = await _next(reader)
                    assert card["type"] == "card" and card["kind"] == "system"
                    assert (card["data"]["from"], card["data"]["to"]) == ("45%", "35%")
                    await until(ws, "task.updated", state="done")
                    # Undo from the window: the old level goes back through the client.
                    assert await hub.action(card["id"], "undo") is None  # runs as the session job
                    back = (await until(ws, "computer.commands"))["cmds"][0]
                    assert back["line"] == "volume 45"
                    await send(ws, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=2, ok=True)])
                    await asyncio.wait_for(s.job, 2)
                    # The Undo button is gone everywhere, and a second click is refused.
                    updated = await _next(reader)
                    assert updated["id"] == card["id"] and updated["actions"] == []
                    assert await hub.action(card["id"], "undo") == "not_offered"
                writer.close()

    asyncio.run(run())


def test_a_dry_run_or_an_unknown_level_shows_no_undo_card():
    async def run():
        hub = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await hub.serve(path):
                reader, writer = await _stage(path)
                assert (await _next(reader))["type"] == "ready"
                async with client("background", platform="linux") as (ws, s):
                    s.stage = hub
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
                writer.close()

    asyncio.run(run())


def _volume_card_session(test):
    """Run test(hub, reader, ws, s, card) after "turn the volume down" put a card up."""

    async def run():
        hub = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await hub.serve(path):
                reader, writer = await _stage(path)
                assert (await _next(reader))["type"] == "ready"
                async with client("background", platform="linux") as (ws, s):
                    s.stage = hub
                    await send(ws, "input.text.append", text="turn the volume down")
                    cmd = (await until(ws, "computer.commands"))["cmds"][0]
                    level = {"before": {"percent": 45, "muted": False}, "after": {"percent": 35, "muted": False}}
                    await send(
                        ws,
                        "computer.command.results",
                        results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": "wpctl", **level})],
                    )
                    card = await _next(reader)
                    await until(ws, "task.updated", state="done")
                    await asyncio.wait_for(s.job, 2)
                    await test(hub, reader, ws, s, card)
                writer.close()

    asyncio.run(run())


def test_stop_cancels_an_undo_waiting_for_the_client():
    async def t(hub, reader, ws, s, card):
        assert await hub.action(card["id"], "undo") is None
        await until(ws, "computer.commands")  # sent, not yet acknowledged
        undo_job = s.job
        await s.stop()
        assert undo_job.cancelled() or undo_job.done()
        assert not s.turn_busy() or s.stopping

    _volume_card_session(t)


def test_undo_is_refused_while_another_task_runs():
    async def t(hub, reader, ws, s, card):
        busy = asyncio.Event()
        s.job = asyncio.create_task(busy.wait())  # another task owns the turn
        try:
            assert await hub.action(card["id"], "undo") == "failed"
        finally:
            busy.set()
            await s.job

    _volume_card_session(t)


def test_switching_the_output_takes_down_the_volume_undo():
    """Undo sets the default output's level: after "switch the audio to X"
    it would change the new output, so the card goes."""

    async def t(hub, reader, ws, s, card):
        assert card["id"] in hub.cards
        await send(ws, "input.text.append", text="switch the audio to speakers")
        cmd = (await until(ws, "computer.commands"))["cmds"][0]
        assert cmd["line"].startswith("volume output")
        await send(ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=3, ok=True)])
        gone = await _next(reader)
        assert gone == {"type": "dismiss", "id": card["id"]}
        assert card["id"] not in hub.cards and s.volume_card_id is None

    _volume_card_session(t)


def _bluetooth(via, test):
    async def run():
        hub = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await hub.serve(path):
                reader, writer = await _stage(path)
                assert (await _next(reader))["type"] == "ready"
                async with client("background", platform="linux") as (ws, s):
                    s.stage = hub
                    await send(ws, "input.text.append", text="connect my headphones")
                    cmd = (await until(ws, "computer.commands"))["cmds"][0]
                    assert cmd["line"].startswith("bluetooth connect")
                    await send(
                        ws,
                        "computer.command.results",
                        results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, observed={"via": via})],
                    )
                    await until(ws, "task.updated", state="done")
                    await asyncio.wait_for(s.job, 2)
                    await test(hub, reader, ws, s, cmd)
                writer.close()

    asyncio.run(run())


def test_connecting_bluetooth_shows_a_card_whose_undo_disconnects_the_same_device():
    async def t(hub, reader, ws, s, cmd):
        card = await _next(reader)
        assert card["kind"] == "system" and card["data"]["to"] == "Connected"
        assert await hub.action(card["id"], "undo") is None
        back = (await until(ws, "computer.commands"))["cmds"][0]
        assert back["line"] == cmd["line"].replace("bluetooth connect", "bluetooth disconnect", 1)
        await send(ws, "computer.command.results", results=[dict(cmd_id=back["cmd_id"], at=2, ok=True)])
        await asyncio.wait_for(s.job, 2)

    _bluetooth("bluez", t)


def test_an_already_connected_device_shows_no_undo():
    async def t(hub, reader, ws, s, cmd):
        await asyncio.sleep(0.05)
        assert hub.cards == {}

    _bluetooth("bluez-already-connected", t)
