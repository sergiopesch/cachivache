"""Real session and fake jobs for the private GNOME notice fixture."""

import asyncio
import json
import select
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tests"))

import test_answers as brain  # noqa: E402
import test_tryon_session as wardrobe  # noqa: E402
from freefall.config import Config  # noqa: E402
from freefall.studio import live, shoot  # noqa: E402
from freefall.tryon import run as tryon  # noqa: E402


async def wait_for_completion(ws, previous):
    # Each update repeats previous tasks, including completed ones.
    while True:
        event = json.loads(await ws.recv())
        assert event["type"] not in ("computer.commands", "error", "say")
        if event["type"] == "task.updated" and event["data"]["task_id"] not in previous:
            state = event["data"]["state"]
            if state in ("done", "stopped"):
                assert state == "done"
                return


@asynccontextmanager
async def session_trials(hub, kind, launcher):
    """Keep a WebSocket session and its real stage across successive requests."""
    cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
    # Dry-run refuses even synthetic try-on. Guide permits the fake
    # provider while still prohibiting desktop input.
    mode = "guide" if kind == "tryon" else "dry-run"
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
        async with brain._session(cfg, mode) as (ws, session):
            session.stage = hub
            if kind == "tryon":
                hub.photos = [wardrobe.front()]
                hub.products = [wardrobe.JACKET]
            label = session.label

            async def trial(request, number, deadline_us, fault):
                starts.clear()
                provider.got = None
                painted = buffered_loss = False

                async def hold_job(value):
                    nonlocal painted, buffered_loss
                    await label(value)
                    if value == ("Camera" if kind == "camera" else "Trying on"):
                        assert not painted and not starts
                        painted = True
                        await launcher.resume(number)
                        launcher.matched = await asyncio.to_thread(launcher.matches)
                        if fault == "retire":
                            assert launcher.matched
                            await launcher.retire(number)
                        pipe = select.poll()
                        pipe.register(request.reader, select.POLLIN)
                        events = pipe.poll(0)
                        if fault in ("delayed", "covered", "queued"):
                            assert events == [(request.reader.fileno(), select.POLLHUP)]
                        if fault == "retire":
                            assert events == [(request.reader.fileno(), select.POLLIN)]
                        buffered_loss = events == [(request.reader.fileno(), select.POLLIN | select.POLLHUP)]

                session.label = hold_job
                launcher.request = request
                try:
                    text = "take my picture" if kind == "camera" else "try it on"
                    previous = {task.id for task in session.tasks.list()}
                    await brain._send(ws, "input.text.append", text=text)
                    while request.reader is None:
                        await asyncio.sleep(0.001)
                    # Test metadata follows the writer. Shell arms on the
                    # descriptor socket before consulting this channel.
                    await launcher.observed()
                    print(json.dumps([number, deadline_us, fault]), flush=True)
                    await wait_for_completion(ws, previous)
                finally:
                    launcher.request = None
                    session.label = label
                assert painted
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

            yield trial
