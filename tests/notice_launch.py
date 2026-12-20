"""Real launch handshake for the offline camera and try-on session fixtures."""

import asyncio
import json
import secrets
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from websockets.asyncio.client import connect

from test_firstrun import _frame, _send
from ws_test_server import socket_dir

from freefall import server
from freefall.server.stage import LAUNCH_HEADER


@asynccontextmanager
async def notice_session(cfg, mode, token, *, notice_check_factory):
    """Exercise launched sessions and other clients on the same brain."""

    @asynccontextmanager
    async def client(headers):
        async with connect(uri, additional_headers=headers, proxy=None) as ws:
            await _send(ws, "session.create", mode=mode, modes=[mode], capabilities=["answers.disclosed"])
            await ws.send(_frame())
            async with asyncio.timeout(5):
                created = json.loads(await ws.recv())
                assert created["type"] == "session.created"
                # Hub registers the session after sending session.created.
                session_id = created["data"]["session"]
                while not (session := next((s for s in hub.sessions if s.id == session_id), None)):
                    await asyncio.sleep(0.001)
            yield ws, session

    async def check_other_clients(kind, text):
        # A missing or unrelated launch header must leave the original
        # publication intact, even while GTK has yet to report its paint.
        (pending,) = stage.cards.values()
        notice = pending.notice
        assert notice is not None and pending.owner is publisher and pending.msg["kind"] == kind
        for headers in ({}, {LAUNCH_HEADER: secrets.token_hex(32)}):
            async with client(headers) as (other, session), asyncio.timeout(5):
                assert session.stage is None and session.stage_view is stage
                assert stage.clients == [publisher]
                await _send(other, "input.text.append", text=text)
                errors = []
                while True:
                    event = json.loads(await other.recv())
                    assert event["type"] not in ("computer.commands", "say")
                    data = event["data"]
                    if event["type"] == "error":
                        errors.append(data["code"])
                    if event["type"] == "task.updated" and data["state"] in ("done", "stopped"):
                        assert data["state"] == "stopped" and errors == [kind]
                        break
            assert len(stage.cards) == 1 and stage.cards.get(pending.msg["id"]) is pending
            assert pending.owner is publisher and pending.notice is notice
            assert not notice.seen.done()

    async def launch():
        ws, session = await resources.enter_async_context(client({LAUNCH_HEADER: token}))
        assert session.stage is stage and session.stage_view is stage
        assert stage.clients == [session]
        return ws, session

    async def reconnect():
        nonlocal ws, publisher
        job = publisher.job
        assert job is not None and not job.done()
        async with asyncio.timeout(5):
            # Drain repeated task updates while closing. Otherwise flow control
            # can leave the closing handshake behind a full receive queue.
            async with asyncio.TaskGroup() as closing:
                closing.create_task(ws.close())
                async for frame in ws:
                    assert json.loads(frame)["type"] not in ("computer.commands", "error", "say")
            # The close handshake can finish before Hub.websocket tears down
            # the publisher. Observe the task without cancelling it ourselves.
            await asyncio.wait({job})
            if not job.cancelled():
                job.result()
            assert publisher not in hub.sessions and not stage.clients
            ws, publisher = await launch()
            return ws, publisher

    # Leave the launch token in memory and the control socket in a private
    # directory. Use the real startup path and an OS-assigned loopback port.
    with socket_dir() as tmp:
        control = Path(tmp) / "control.sock"
        async with AsyncExitStack() as resources:
            with (
                patch.object(server, "socket_path", return_value=control),
                patch.object(server, "read_token", return_value=token),
            ):
                brain = server.running_server("127.0.0.1", 0, cfg, notice_check_factory=notice_check_factory)
                hub, listener = await resources.enter_async_context(brain)
            stage = hub.stage
            uri = f"ws://127.0.0.1:{listener.sockets[0].getsockname()[1]}/v1/session"
            ws, publisher = await launch()
            yield stage, server.stage_path(control, 0), ws, publisher, check_other_clients, reconnect
    assert not listener.is_serving() and not stage.clients
