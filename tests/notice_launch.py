"""Real launch handshake for the offline camera and try-on session fixtures."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager

from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve

from test_firstrun import _frame, _send
from ws_test_server import socket_dir

from freefall.server import Hub
from freefall.server.stage import LAUNCH_HEADER


@asynccontextmanager
async def notice_session(cfg, mode, stage):
    """Keep one launched session and probe other clients on the same brain."""
    hub = Hub(cfg, stage)

    @asynccontextmanager
    async def client(headers):
        async with unix_connect(path, uri="ws://localhost/v1/session", additional_headers=headers) as ws:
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

    with socket_dir() as tmp:
        path = tmp + "/ws"
        async with unix_serve(hub.websocket, path), client({LAUNCH_HEADER: stage.token}) as (ws, publisher):
            assert publisher.stage is stage and publisher.stage_view is stage
            assert stage.clients == [publisher]
            yield ws, publisher, check_other_clients
    assert not stage.clients
