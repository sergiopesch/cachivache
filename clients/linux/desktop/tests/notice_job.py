"""Private Shell test only. Put a real stage socket between paint and a simulated job."""

import asyncio
import runpy
import secrets
import tempfile
from pathlib import Path

from cachivache_desktop.stage_link import StageLink

# The GTK interpreter has no brain dependencies. Load the standalone
# standard-library hub without importing the WebSocket session package.
ROOT = Path(__file__).resolve().parents[4]
StageHub = runpy.run_path(str(ROOT / "src/freefall/server/stage.py"))["StageHub"]


async def trial(card, deadline, paint, interrupt):
    loop = asyncio.get_running_loop()
    hub = StageHub(secrets.token_hex(32), require_notice_check=True)
    messages = asyncio.Queue()
    cid, ack = card["id"], card["data"]["ack"]

    def incoming(msg):
        loop.call_soon_threadsafe(messages.put_nowait, msg)

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "stage.sock"
        link = StageLink(path, hub.token, incoming, lambda _: None)
        async with await hub.serve(path), asyncio.timeout(5):
            link.start()
            try:
                while not hub.stages or not link.ready:
                    await asyncio.sleep(0.001)
                seen = hub.expect_shown(cid, ack)
                assert await hub.publish(card, owner=object()) == 1
                receipt = paint(await messages.get())
                socket_ok = False

                def check():
                    nonlocal socket_ok
                    socket_ok = True
                    return receipt.take()

                assert hub.bind_notice_check(cid, seen, check)
                assert link.send_shown(cid, ack) and await seen
                # Pause after the hub received the reply, as if the
                # task label were still going out. No job has run yet.
                interrupt()
                started = await hub.take_shown(cid, seen, deadline)
                if not socket_ok:
                    assert not receipt.take()  # drain the expired record
                assert not receipt.take() and not await hub.take_shown(cid, seen, deadline)
                return socket_ok, started
            finally:
                await asyncio.to_thread(link.stop)
