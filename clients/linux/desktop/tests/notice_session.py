"""Real session and fake jobs for the private GNOME notice fixture."""

import asyncio
import json
import os
import select
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tests"))

from notice_launch import notice_session  # noqa: E402
from test_firstrun import _send  # noqa: E402
import test_tryon_session as wardrobe  # noqa: E402
from freefall.config import Config  # noqa: E402
from freefall.studio import live, shoot  # noqa: E402
from freefall.tryon import run as tryon  # noqa: E402


async def wait_for_completion(ws, previous, *, stopped):
    paused = False
    # Each update repeats previous tasks, including completed ones.
    while True:
        event = json.loads(await ws.recv())
        assert event["type"] not in ("computer.commands", "error", "say")
        if event["type"] == "computer.label.updated" and event["data"]["label"] == "Paused":
            paused = True
        if event["type"] == "task.updated" and event["data"]["task_id"] not in previous:
            state = event["data"]["state"]
            if state in ("done", "stopped"):
                assert state == ("stopped" if stopped else "done")
                assert paused == stopped
                return


@asynccontextmanager
async def session_trials(token, kind, launcher):
    """Keep the same stage even when the publishing WebSocket changes."""
    cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
    # Dry-run refuses even synthetic try-on. Guide permits the fake
    # provider while still prohibiting desktop input.
    mode = "guide" if kind == "tryon" else "dry-run"
    direct = os.getenv("NOTICE_DIRECT") == "1"
    starts = []
    provider = wardrobe.Wears()
    wear = tryon.wear

    async def photos(show, *, armed, **kwargs):
        assert not armed
        starts.append("camera")
        return shoot.Session(ended="stopped")

    async def garment(product):
        return b"synthetic garment"

    async def dress(photo, product, using, parse):
        assert using is provider
        starts.append("tryon")
        return await wear(photo, product, using, parse, fetch=garment)

    with (
        patch.object(live, "matter", return_value=object()),
        patch.object(live, "photos", photos),
        patch.object(tryon, "provider", return_value=provider),
        patch.object(tryon, "parser", return_value=wardrobe.tt.tops),
        patch.object(tryon, "wear", dress),
    ):
        async with notice_session(cfg, mode, token, notice_check_factory=launcher.notice_check) as launched:
            hub, path, ws, session, check_other_clients, reconnect = launched
            if kind == "tryon":
                hub.photos = [wardrobe.front()]
                hub.products = [wardrobe.JACKET]

            async def trial(number, deadline_us, fault):
                nonlocal ws, session
                original = session
                label = original.label
                job_label = "Camera" if kind == "camera" else "Trying on"
                ready = asyncio.Event()
                starts.clear()
                provider.got = None
                painted = False

                async def hold_job(value):
                    nonlocal painted
                    await label(value)
                    if value == job_label:
                        assert not painted and not starts
                        painted = True
                        await launcher.resume(number)
                        launcher.matched = await asyncio.to_thread(launcher.matches)
                        if fault in ("stop", "publisher"):
                            # Hold the publisher after shown with a live, queued
                            # record until Escape or WebSocket teardown cancels it.
                            pipe = select.poll()
                            pipe.register(launcher.reader, select.POLLIN)
                            launcher.events = pipe.poll(0)
                            if fault == "publisher":
                                ready.set()
                            else:
                                await _send(ws, "computer.input.nack", scope="escape", cmd_ids=[], released=[])
                            await asyncio.Future()
                        if fault == "retire":
                            assert launcher.matched
                            await launcher.retire(number)

                if not direct:
                    session.label = hold_job
                try:
                    text = "take my picture" if kind == "camera" else "try it on"
                    previous = {task.id for task in session.tasks.list()}
                    await _send(ws, "input.text.append", text=text)
                    while launcher.reader is None:
                        await asyncio.sleep(0.001)
                    # Test metadata follows the writer. Shell arms on the
                    # descriptor socket before consulting this channel.
                    await launcher.observed()
                    if number == 1:
                        await check_other_clients(kind, text)
                        assert not starts and provider.got is None and not launcher.checked
                    if direct:
                        # Keep the live binding and pipe checks local at job start.
                        launcher.matched = await asyncio.to_thread(launcher.matches)
                        assert launcher.matched
                    print(json.dumps([number, deadline_us, fault]), flush=True)
                    if direct and fault in ("vanish", "retire"):
                        await launcher.retire(number)
                        if fault == "vanish":
                            launcher.matched = await asyncio.to_thread(launcher.matches)
                            assert not launcher.matched
                        print("retired", number, flush=True)
                    if fault == "publisher":
                        await ready.wait()
                        ws, session = await reconnect()
                    else:
                        await wait_for_completion(ws, previous, stopped=fault == "stop")
                finally:
                    if not direct:
                        original.label = label
                assert direct or painted
                assert launcher.checked == (fault not in ("stop", "publisher"))
                assert launcher.reader.closed
                fd = launcher.fd
                if fault in ("delayed", "covered", "queued"):
                    assert launcher.events == [(fd, select.POLLHUP)]
                elif fault == "missing":
                    assert launcher.events == []
                elif fault == "late":
                    assert launcher.events in (None, [(fd, select.POLLIN)])
                elif fault not in ("lost", "overlap"):
                    assert launcher.events == [(fd, select.POLLIN)]
                buffered_loss = launcher.events == [(fd, select.POLLIN | select.POLLHUP)]
                assert starts == ([kind] if fault == "fresh" else [])
                assert (provider.got is not None) == (kind == "tryon" and bool(starts))
                print(
                    "result",
                    int(launcher.checked),
                    int(launcher.matched),
                    int(buffered_loss),
                    int(bool(starts)),
                    flush=True,
                )

            yield hub, path, trial
