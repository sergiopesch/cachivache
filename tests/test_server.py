"""No TCP, external services or real OS input. Exercise actual WebSocket frames."""

import asyncio
import contextlib
import json
import sys
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from PIL import Image
from mcp.shared.memory import create_connected_server_and_client_session

from ws_test_server import socket_dir, ws_connection

from freefall.config import Config
from freefall.mcp import build
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.server.session import HEADER, Session
from freefall.server.dispatch import WireGate, stale
from freefall.commands import parse_line

# Use a shortcut that triggers the real platform's confirmation rule.
DELETE = "press shift+delete" if sys.platform == "win32" else "press cmd+delete"


def frame(seq=17, color="white"):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            assert event["session"] and event["id"] and event["ts"] >= 0
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data
            assert event["type"] != "computer.commands", event


@asynccontextmanager
async def client(mode="dry-run", **create):
    hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                **create,
            )
            await until(ws, "session.created", brain="freefall/0.2")
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True):
    await send(
        ws,
        "computer.command.results",
        results=[dict(cmd_id=c["cmd_id"], at=1, ok=ok, error="" if ok else "stale_target")],
    )


def test_streaming_and_audio(monkeypatch):
    ready = asyncio.Event()

    class Planner(FakeProvider):
        async def stream(self, *a, **kw):
            yield "click 4"
            yield " 6\n"
            await ready.wait()
            yield 'done "ok"'

    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: Planner())

    async def run():
        async with client() as (ws, s):
            # Not silence: the brain skips transcribing a silent recording.
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 40)
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search")
            await until(ws, "computer.safety.started")
            await until(ws, "computer.safety.finished", outcome="allow")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["seq"] == 17 and c["target"] == dict(x=4, y=6, display=7)
            await ack(ws, c)
            assert (await until(ws, "clock.report"))["disp"] >= 0
            ready.set()
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_nack_stops_pending_and_requires_fresh_frame():
    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            await until(ws, "computer.commands")
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "computer.label.updated", label="Paused")
            await until(ws, "task.updated", state="stopped")
            assert not s.pending and s.job.done()
            await send(ws, "input.text.append", text="retry")
            await until(ws, "computer.label.updated", label="Thinking")
            # The ring stamps frames with SessionClock.now(), which on Windows
            # only ticks every ~15.6 ms: wait one tick so this frame is newer.
            await asyncio.sleep(0.02)
            await ws.send(frame(18))
            assert (await until(ws, "computer.commands"))["cmds"][0]["seq"] == 18

    asyncio.run(run())


def test_held_modifier_runs_without_confirmation_but_delete_asks():
    async def run():
        async with client("background") as (ws, s):
            # Holding keys is not irreversible: no prompt (a prompt would
            # stall here until the 3 s timeout).
            lines = ["hold cmd", "press q", "release cmd"]
            work = asyncio.create_task(s.call("act", lines=lines))
            for line in lines:
                command = (await until(ws, "computer.commands"))["cmds"][0]
                assert command["line"] == line
                await ack(ws, command)
            assert all("denied" not in r for r in await work)
            assert not s.held
            # Deleting still asks, and a no is a no.
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[-1]

    asyncio.run(run())


def test_confirmations_off_never_asks():
    async def run():
        async with client("background", confirmations=False) as (ws, s):
            assert s.confirmations is False and s.capture_mode == "screen"
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == DELETE
            await ack(ws, command)
            assert (await work) == [f"{DELETE} (ok)"]

    asyncio.run(run())


def test_consent_confirmation_and_revocation():
    async def run():
        async with client() as (ws, s):
            with pytest.raises(ValueError):
                await s.call("set_mode", mode="drive")
            await send(ws, "client.state", drive_consent=True)
            await send(ws, "bad")
            await until(ws, "error")
            await s.call("set_mode", mode="drive")
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[0]
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            await until(ws, "confirm.request")
            await send(ws, "client.state", drive_consent=False)
            with pytest.raises(ValueError):
                await work
            await until(ws, "computer.label.updated", label="Paused")
            assert not s.pending

    asyncio.run(run())


def test_drive_consent_omitted_from_planner_hints():
    async def run():
        async with client() as (ws, s):
            await send(ws, "client.state", drive_consent=False, frontmost_app="Notes")
            await asyncio.sleep(0.05)
            hints = "\n".join(s.brain(planning=False).hints)
            assert "drive_consent" not in hints
            assert "Notes" in hints

    asyncio.run(run())


def test_stale_replans(monkeypatch):
    planner = FakeProvider(script=["click 2 3\npress space\n", 'done "new"'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="test")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ws.send(frame(18, "red"))
            await ack(ws, c, False)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["seq"] == 18 and c["line"] == 'done "new"'
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_wire_gate_honors_risk_check_off_in_dry_run_only():
    decider = FakeDecider({"risk": 4})
    s = Session(Config(decider="fake", risk_check="off"))
    try:
        s.cmd_id = "c_test"
        assert s.mode == "dry-run"
        gate = WireGate(s, decider)
        assert gate.mode == "off"
        verdict = asyncio.run(gate.check(parse_line('type "hello"')))
        assert verdict.action == "allow" and decider.calls == []
    finally:
        s.tasks.close()


@pytest.mark.parametrize("mode", ["background", "drive"])
def test_wire_gate_still_asks_in_live_modes_with_risk_check_off(mode):
    # A config file must not turn off the send/delete/pay confirmation when input is real.
    decider = FakeDecider({"risk": 4})
    s = Session(Config(decider="fake", risk_check="off"))
    try:
        s.cmd_id = "c_test"
        s.mode = mode
        gate = WireGate(s, decider)
        assert gate.mode == "mutating" and gate.live
        asked = []

        async def confirm(cmd, verdict):
            asked.append(cmd.raw)
            return False

        gate.confirm = confirm
        verdict = asyncio.run(gate.check(parse_line("click 10 10")))
        assert decider.calls and asked == ["click 10 10"]
        assert verdict.action == "deny" and "not confirmed" in verdict.reason
    finally:
        s.tasks.close()


def test_region_freshness():
    s = Session(Config())
    s.media(frame())
    old = s.ring.newest()
    cmd = parse_line("click 5 5")
    s.media(frame(18))
    assert not stale(cmd, old, s.ring.newest(), old.t + 2)
    s.media(frame(19, "red"))
    assert not stale(cmd, old, s.ring.newest(), old.t + 1)
    assert stale(cmd, old, s.ring.newest(), old.t + 2)
    s.tasks.close()


def test_brain_rejects_browser_origins_and_bad_handshakes(monkeypatch):
    from pathlib import Path
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve as listen
    from websockets.exceptions import InvalidStatus, ConnectionClosedError
    from freefall import server

    async def run():
        ready = asyncio.get_running_loop().create_future()

        @asynccontextmanager
        async def capture_port(*args, **kwargs):
            async with listen(*args, **kwargs) as listener:
                ready.set_result(listener.sockets[0].getsockname()[1])
                yield listener

        monkeypatch.setattr(server, "listen", capture_port)
        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config()))
        try:
            uri = f"ws://127.0.0.1:{await asyncio.wait_for(ready, 5)}/v1/session"
            with pytest.raises(InvalidStatus) as error:
                await connect(uri, origin="https://example.invalid", proxy=None)
            assert error.value.response.status_code == 403
            for bad in (b"{}", '{"type":"session.create","data":null}', "[" * 2000):
                async with connect(uri, proxy=None) as ws:
                    await ws.send(bad)
                    with pytest.raises(ConnectionClosedError):
                        await ws.recv()
                    assert ws.close_code == 1008
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    with socket_dir() as directory:
        asyncio.run(run())


def test_http_auth(monkeypatch):
    import httpx
    import secrets

    monkeypatch.delenv("FREEFALL_MCP_TOKEN", raising=False)
    with pytest.raises(ValueError, match="FREEFALL_MCP_TOKEN"):
        build(http=True).streamable_http_app()
    token = secrets.token_hex(32)
    monkeypatch.setenv("FREEFALL_MCP_TOKEN", token)

    async def run():
        app = build(http=True).streamable_http_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8766") as c,
        ):
            auth = ("Authorization", "Bearer " + token)
            for headers in ([], [("Authorization", "Bearer wrong")], [auth, auth]):
                assert (await c.post("/mcp", headers=headers)).status_code == 401
            response = await c.post(
                "/mcp",
                headers=[auth, ("Accept", "application/json, text/event-stream")],
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert response.status_code == 200 and "freefall_observe" in response.text

    asyncio.run(run())


def test_sdk_tools():
    async def run():
        async with (
            client() as (ws, s),
            create_connected_server_and_client_session(build(s)) as c,
        ):
            tools = (await c.list_tools()).tools
            assert len(tools) == 9 and all(t.description and t.inputSchema for t in tools)
            assert (await c.call_tool("freefall_observe", {})).content[1].mimeType == "image/jpeg"
            assert (await c.call_tool("freefall_set_mode", {"mode": "drive"})).isError
            q = dict(name="ok", kind="predicate", instructions="Ready?")
            assert "probability" in (await c.call_tool("freefall_decide", {"questions": [q]})).content[0].text
            assert "denied" in (await c.call_tool("freefall_act", {"lines": ['type "sudo test"']})).content[0].text
            assert (await c.call_tool("freefall_act", {"lines": ["click 500 500"]})).isError
            result = await c.call_tool("freefall_run_task", {"text": "hello"})
            key = json.loads(result.content[0].text)["task_id"]
            await until(ws, "computer.commands")
            assert not (await c.call_tool("freefall_stop", {})).isError
            assert "stopped" in (await c.call_tool("freefall_task_status", {"id": key})).content[0].text
            assert "hello" in (await c.call_tool("freefall_tasks", {})).content[0].text

    asyncio.run(run())


def test_local_observe_uses_capture_settings(monkeypatch):
    from base64 import b64decode

    from freefall.capture.capturer import Capturer
    from freefall.capture.gate import downscale
    from freefall.types import DisplayGeometry

    screen = Image.new("RGB", (128, 96), "white")
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)

    class Backend:
        name = "synthetic"

        def grab(self, display, max_edge):
            return downscale(screen, max_edge)

    def capture_one(self):
        self.capture_once()
        return self

    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("freefall.capture.backends.make_backend", lambda *_: Backend())
    monkeypatch.setattr(Capturer, "start", capture_one)

    async def run():
        cfg = Config(
            fps=1.0,
            max_edge=64,
            jpeg_quality=50,
            change_threshold=4.0,
            heartbeat_s=5.0,
        )
        session = Session(cfg)
        async with create_connected_server_and_client_session(build(session)) as client:
            result = await client.call_tool("freefall_observe", {})
        assert not result.isError
        with Image.open(BytesIO(b64decode(result.content[1].data))) as image:
            assert image.size == (64, 48)
        assert session.capture.fps == cfg.fps
        assert session.capture.jpeg_quality == cfg.jpeg_quality
        assert session.capture.gate.threshold == cfg.change_threshold
        assert session.capture.gate.heartbeat_s == cfg.heartbeat_s

    asyncio.run(run())


def test_fallback_starts_capture_and_simulates(monkeypatch, tmp_path):
    from freefall.mcp import Bridge
    from freefall.capture.capturer import Capturer
    from freefall.types import DisplayGeometry, Frame

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("freefall.mcp.socket_path", lambda _: "unused")
    monkeypatch.setattr("freefall.mcp.load_config", lambda: Config(provider="fake", decider="fake"))
    display = DisplayGeometry(1, 0, 0, 128, 96, 1)
    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda _: display)
    monkeypatch.setattr("freefall.capture.backends.make_backend", lambda *_: None)

    def fake_start(self):
        self.ring.push(Frame(frame()[13:], 128, 96, 0, display=display))
        return self

    monkeypatch.setattr(Capturer, "start", fake_start)

    async def run():
        bridge = Bridge()
        try:
            assert (await bridge.call("observe"))["mode"] == "dry-run"
            assert "simulated" in (await bridge.call("act", lines=["click 2 3"]))[0]
            for mode in ("background", "drive"):
                with pytest.raises(ValueError):
                    await bridge.call("set_mode", mode=mode)
        finally:
            await bridge.close()

    asyncio.run(run())


def test_confirmation_approval_and_task_events(monkeypatch):
    # A background task needs a non-scripted planner (fake: runs in dry-run only),
    # so stand one in under a real-looking spec.
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider())

    async def run():
        async with client("background") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["mode"] == "background" and c["frame_seq"] == 17
            await ack(ws, c)
            assert (await work) == [f"{DELETE} (ok)"]
            task = s.tasks.add("one")
            await send(ws, "task.dismiss", task_id=task.id)
            await until(ws, "task.updated", state="stopped")
            await send(ws, "task.activate", task_id=task.id)
            await until(ws, "task.updated", state="active")
            await until(ws, "computer.commands")
            await send(ws, "task.finish", task_id=task.id)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_malformed_media_does_not_end_session():
    async def run():
        async with client() as (ws, s):
            for bad in (
                b"bad",
                HEADER.pack(1, float("nan"), 18) + frame(18)[HEADER.size :],
                '{"type":"client.state","data":{"held":null}}',
                '{"type":"client.state","data":[]}',
                "[" * 2000 + "]" * 2000,
                frame(16),
                HEADER.pack(2, 1, 2) + b"x",
                HEADER.pack(1, 1, 18) + b"bad",
            ):
                await ws.send(bad)
                await until(ws, "error", code="bad_event")
            await ws.send(frame(18))
            await send(ws, "input.text.append", text="continue")
            assert (await until(ws, "computer.commands"))["cmds"][0]["seq"] == 18

    asyncio.run(run())


def test_inspect_overlay_and_say():
    async def run():
        async with client() as (ws, s):
            result = asyncio.create_task(s.call("act", lines=["inspect 1 2 30 40", 'say "look"']))
            ink = await until(ws, "ink.draw", shape="rect")
            assert ink["params"]["w"] == 30
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "say", text="look")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            assert len(await result) == 2

    asyncio.run(run())


def test_port_probes_do_not_log_handshake_tracebacks(monkeypatch):
    """The app checks the port with a bare connect-and-close; plain HTTP
    clients send Connection: close. Neither is worth a traceback in
    brain.log. A malformed request still is."""
    import logging
    from pathlib import Path
    from websockets.asyncio.server import serve as listen
    from freefall import server

    records: list[logging.LogRecord] = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Keep()
    log = server.ws_logger()
    log.addHandler(handler)

    async def run():
        ready = asyncio.get_running_loop().create_future()

        @asynccontextmanager
        async def capture_port(*args, **kwargs):
            async with listen(*args, **kwargs) as listener:
                ready.set_result(listener.sockets[0].getsockname()[1])
                yield listener

        monkeypatch.setattr(server, "listen", capture_port)
        monkeypatch.setattr(server, "socket_path", lambda port: Path(directory) / "test.sock")
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config()))
        try:
            port = await asyncio.wait_for(ready, 5)

            async def send(data: bytes) -> None:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                if data:
                    writer.write(data)
                    await writer.drain()
                    await reader.read(100)
                writer.close()
                await writer.wait_closed()

            await send(b"")  # BrainProcess.listening: connect, close
            await send(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            await asyncio.sleep(0.2)
            assert [r.getMessage() for r in records] == []
            await send(b"NOT HTTP\r\n\r\n")  # a broken client, not a probe
            for _ in range(50):
                if records:
                    break
                await asyncio.sleep(0.02)
            assert [r.getMessage() for r in records] == ["opening handshake failed"]
            assert records[0].exc_info is not None
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    try:
        with socket_dir() as directory:
            asyncio.run(run())
    finally:
        log.removeHandler(handler)


@pytest.mark.parametrize(
    "stt, label",
    [
        ("openai:gpt-4o-mini-transcribe", "OpenAI"),
        ("groq:whisper-large-v3-turbo", "Groq"),
        ("gemini:gemini-3.5-flash-lite", "Gemini"),
        ("deepseek:asr", "DeepSeek"),
    ],
)
def test_missing_speech_key_names_the_configured_vendor(monkeypatch, stt, label):
    async def run():
        async with client() as (ws, s):
            s.cfg.stt = stt
            monkeypatch.setattr(Config, "api_key", lambda self, vendor: None)
            # Not silence: the brain never transcribes a silent recording.
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 40)
            await send(ws, "input.audio.end")
            message = (await until(ws, "error", code="audio"))["message"]
            assert message == f"Voice needs an API key for {label}. You can still type."

    asyncio.run(run())


@pytest.mark.parametrize("overflow,repeat", [(False, False), (False, True), (True, False)])
def test_stop_drops_the_rest_of_the_recording_until_its_end(monkeypatch, overflow, repeat):
    monkeypatch.setattr("freefall.server.session.MAX_TALK_S", 1)
    chunk = b"\x00\x10\x00\xf0" * 1200  # 100 ms of audible PCM16

    async def run():
        async with client() as (ws, s):
            # The control channel can stop a request while its client is still uploading.
            s.media(HEADER.pack(2, 0, 1) + chunk * (11 if overflow else 1))
            assert s.audio_overflow == overflow
            await s.call("stop")
            assert not s.audio
            s.media(HEADER.pack(2, 0.1, 2) + chunk)
            assert not s.audio
            if repeat:
                await s.call("stop")  # a second Stop must not rearm the same recording
            s.media(HEADER.pack(2, 0.2, 3) + chunk)
            await s.receive(json.dumps({"type": "input.audio.end", "data": {"pointer": {"x": 1, "y": 2}}}))
            assert s.transcription is None and not s.tasks.list()
            assert not s.audio and not s.audio_overflow and s.request_pointer is None

            if repeat:
                await s.call("stop")  # an idle Stop must not discard the next request
            await ws.send(frame(18))
            await ws.send(HEADER.pack(2, 1, 4) + chunk)
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search")

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["escape", "disconnect", "startup"])
def test_swift_first_recording_after_live_off(reason, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    async def run():
        async with client(client="Freefall.app/0.2") as (ws, s):
            heard = asyncio.get_running_loop().create_future()

            async def listen(pcm, peeked=None):
                heard.set_result(pcm)

            s.listen = listen
            old = HEADER.pack(2, 0.1, 1) + b"\x01\x00" * 256
            fresh = b"\x20\x00" * 256

            async def end_live():
                if reason == "startup":
                    await send(ws, "live.start", provider="gemini-live:gemini-4-live")
                else:
                    await send(ws, "live.start", provider="fake:fixture")
                    await until(ws, "live.state", on=True)
                    if reason == "escape":
                        await send(ws, "computer.input.nack", scope="escape")
                    else:
                        await s.live_stop(disconnected=True)
                await ws.send(old)  # queued even before the client sees off
                await until(ws, "live.state", on=False)
                (marker,) = (await until(ws, "computer.commands"))["cmds"]
                assert marker["line"] == "wait 0" and marker["mode"] == "dry-run"
                return marker

            first = await end_live()
            marker = await end_live()
            await ack(ws, first)  # delayed reply from the previous Live
            await ws.send(old)  # mic.stop() flushes a final chunk
            # The Swift client refuses even dry-run commands after Esc.
            await ack(ws, marker, ok=reason != "escape")
            await ws.send(HEADER.pack(2, 0.2, 2) + fresh)
            await send(ws, "input.audio.end")
            assert await asyncio.wait_for(heard, 2) == fresh

    asyncio.run(run())


def test_cancelled_push_to_talk_tail_cannot_reach_live():
    async def run():
        async with client() as (_, s):
            pcm = b"\x00\x10\x00\xf0" * 40
            s.media(HEADER.pack(2, 0, 1) + pcm)
            await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape"}}))
            await s.live_start("fake:fixture")
            s.media(HEADER.pack(2, 0.1, 2) + pcm)
            assert s.live.audio_q.empty()
            await s.receive(json.dumps({"type": "input.audio.end", "data": {}}))
            assert s.transcription is None
            s.media(HEADER.pack(2, 0.2, 3) + pcm)
            assert s.live.audio_q.get_nowait() == pcm

    asyncio.run(run())


def test_push_to_talk_over_the_cap_says_so_and_sends_nothing(monkeypatch):
    """Past 120 s (DeepSeek's cap, and the most the brain keeps) push to talk
    used to answer every extra chunk with "Invalid event or busy session".
    Now the rest is dropped quietly, the end says so plainly, and no audio
    leaves the Mac."""
    from freefall.audio import stt as stt_mod

    sent = []
    monkeypatch.setattr(stt_mod, "client", lambda *_a, **_k: sent.append(1))  # any request would land here

    async def run():
        async with client() as (ws, s):
            s.cfg.stt = "deepseek:asr"
            monkeypatch.setattr(Config, "api_key", lambda self, vendor: "test-key" if vendor == "deepseek" else None)
            # 121 s at 24 kHz, 16-bit mono: audible, sent in chunks like the app does.
            chunk = b"\x00\x10\x00\xf0" * 12000  # 1 s
            for i in range(121):
                await ws.send(HEADER.pack(2, i * 1000, i + 1) + chunk)
            await send(ws, "input.audio.end")
            message = (await until(ws, "error", code="audio"))["message"]
            assert message == (
                "That push to talk ran past 120 s, the most Freefall transcribes at a time. "
                "Nothing was sent. Say it in shorter parts, or type it."
            )
            # The next push to talk works again.
            assert not s.audio_overflow and not s.audio

    asyncio.run(run())
    assert sent == []


@pytest.mark.parametrize(
    "line", ["volume 75", 'open "Terminal"', 'bluetooth disconnect "keyboard"', "wifi off", 'volume output "TV"']
)
def test_a_scripted_fixture_planner_never_sends_system_actions(monkeypatch, line):
    """The scripted planner may act in background only inside its target app:
    a system-wide line (volume, opening an app) is refused before the wire."""
    monkeypatch.setattr("freefall.providers.fake.DEFAULT_SCRIPT", f'{line}\ndone "fixture"\n')
    # Let the gate pass `wifi` (it would otherwise ask, as the task does not
    # request it): the fixture rule itself must refuse the line.
    monkeypatch.setattr("freefall.safety.gate._asks_for_wifi", lambda *_: True)

    async def run():
        async with client("background", platform="linux", target_app="SyntheticFixture") as (ws, s):
            sent = []

            async def drain():
                with contextlib.suppress(Exception):  # until the socket closes
                    while True:
                        sent.append(json.loads(await ws.recv()))

            reader = asyncio.create_task(drain())
            await s.start("set things up for the fixture", user=True)
            async with asyncio.timeout(5):
                await s.job
            await asyncio.sleep(0.05)
            reader.cancel()
            lines = [c["line"] for e in sent if e["type"] == "computer.commands" for c in e["data"]["cmds"]]
            assert lines == [], lines

    asyncio.run(run())


def test_session_turn_times_are_local_and_scoped_to_one_turn(tmp_path, monkeypatch):
    from freefall.telemetry import Telemetry, read_run

    class Metered(FakeProvider):
        async def stream(self, *args, **kwargs):
            async for chunk in super().stream(*args, **kwargs):
                yield chunk
            if len(self.calls) == 1:
                self.timing.input_tokens = 73
                self.timing.output_tokens = 6

    planner = Metered(script=["move 2 3\n", 'done "fixture-result"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            assert s.telemetry is None
            log = s.telemetry = Telemetry(tmp_path, s.clock)
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 40)
            await send(ws, "input.audio.end")
            for _ in range(2):
                await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")
            await s.job
            await send(ws, "input.text.append", text="next tab")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await asyncio.wait_for(s.job, 2)
            return log.path

    rows = [r for r in read_run(asyncio.run(run())) if r["type"] == "turn_timing"]
    first, second, instant = rows
    assert [r["turn"] for r in rows] == [1, 2, 1]
    assert first["task_id"] == second["task_id"] != instant["task_id"]
    assert first["stt_ms"] >= 0 and second["stt_ms"] is instant["stt_ms"] is None
    assert (first["input_tokens"], first["output_tokens"]) == (73, 6)
    for row in [second, instant]:
        assert row["input_tokens"] is row["output_tokens"] is None
    for row in [first, second]:
        assert not row["instant"] and 0 <= row["model_ms"] <= row["turn_ms"]
        assert 0 <= row["planner_ms"] <= row["turn_ms"]
    assert instant["instant"] and instant["model_ms"] is instant["planner_ms"] is None
    for row in rows:
        assert row["decisions"] == row["acks"] == 1
        assert row["decision_ms"] >= 0 and row["ack_ms"] >= 0
        assert set(row) == {
            "t",
            "type",
            "task_id",
            "turn",
            "instant",
            "stt_ms",
            "turn_ms",
            "planner_ms",
            "model_ms",
            "input_tokens",
            "output_tokens",
            "decisions",
            "decision_ms",
            "acks",
            "ack_ms",
        }


@pytest.mark.parametrize(
    "text, target, line, app_only",
    [
        ("set the volume to twenty-five percent", None, "volume 25", None),
        ("Por favor, abre Brave.", None, 'open "Brave"', True),
        ("abre Spotify", None, 'open "Spotify"', True),
        ("open Spotify.desktop", None, 'open "Spotify.desktop"', None),
        ("abre Spotify", "Spotify", 'open "Spotify"', True),
        ("Por favor, abre Google Chrome.", None, 'open "Google Chrome"', True),
        ("por favor abre Spotify", "Spotify", 'open "Spotify"', True),
    ],
)
def test_spoken_linux_command_skips_the_planner_in_dry_run(monkeypatch, text, target, line, app_only):
    def no_model(*args, **kwargs):
        pytest.fail("an instant request built a model")

    monkeypatch.setattr("freefall.server.session.get_provider", no_model)

    async def run():
        async with client(
            "dry-run", platform="linux", target_app=target, capabilities=["open.app_only", "open.brave_snap"]
        ) as (ws, s):
            s.cfg.stt = f"fake:{text}"
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 24000)  # two seconds of synthetic audio
            await send(ws, "input.audio.end")
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["mode"] == "dry-run" and command["line"] == line
            assert command.get("app_only") is app_only
            await ack(ws, command)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


@pytest.mark.parametrize(
    "ids",
    [
        ["chromium", "chromium_chromium"],
        ["chromium", "Chromium Nightly"],
        ["chromium", "type forged text"],
        ["chromium", "Nightly, ESR"],
    ],
)
def test_ambiguous_spanish_app_asks_for_a_choice_without_retrying(monkeypatch, ids):
    def no_model(*args, **kwargs):
        pytest.fail("ambiguity must not trigger an automatic retry")

    monkeypatch.setattr("freefall.server.session.get_provider", no_model)

    async def run():
        async with client("dry-run", platform="linux", capabilities=["open.app_only", "open.desktop_id"]) as (ws, s):
            await send(ws, "input.text.append", text="Por favor, abre Chromium")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["app_only"] and cmd["line"] == 'open "Chromium"'
            error = f"ambiguous_app: {json.dumps(ids)}"
            await send(ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], ok=False, error=error)])
            question = (await until(ws, "say"))["text"]
            assert "¿Qué instalación" in question and "forged" not in question
            assert "abre Chromium (chromium.desktop)" in question
            if "chromium_chromium" in ids:
                assert "abre Chromium (chromium_chromium.desktop)" in question
            else:
                assert "menú de aplicaciones" in question and "Nightly" not in question and "ESR" not in question
            await until(ws, "task.updated", state="stopped")
            await asyncio.wait_for(s.job, 2)

            # Only the user's next request may dispatch a second command.
            choice = "chromium_chromium" if "chromium_chromium" in ids else "chromium"
            await send(ws, "input.text.append", text=f"abre Chromium ({choice}.desktop)")
            chosen = (await until(ws, "computer.commands"))["cmds"][0]
            assert chosen["line"] == f'open "Chromium ({choice}.desktop)"'
            assert chosen["app_only"] and chosen["mode"] == "dry-run"
            await ack(ws, chosen)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


@pytest.mark.parametrize(
    "exact, payload",
    [
        (False, '"Firefox" matches firefox, org.mozilla.firefox'),
        (True, '["firefox",'),
        (True, '{"firefox": 1}'),
        (True, "[null, 3]"),
    ],
)
def test_unsupported_desktop_choices_suggest_the_system_menu(exact, payload):
    async def run():
        caps = ["open.app_only", "open.desktop_id"] if exact else ["open.app_only"]
        async with client("dry-run", platform="linux", capabilities=caps) as (ws, s):
            await send(ws, "input.text.append", text="Por favor, abre Firefox")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            error = f"ambiguous_app: {payload}"
            await send(ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], ok=False, error=error)])
            reply = (await until(ws, "say"))["text"]
            assert "menú de aplicaciones" in reply and ".desktop" not in reply
            await until(ws, "task.updated", state="stopped")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


@pytest.mark.parametrize("session", [{}, {"target_app": "google-chrome", "capabilities": ["open.app_only"]}])
def test_older_clients_and_private_app_aliases_stay_with_the_planner(monkeypatch, session):
    planner = FakeProvider(script='open "google-chrome"\ndone "ok"\n')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client("dry-run", platform="linux", **session) as (ws, _):
            await send(ws, "input.text.append", text="abre Google Chrome")
            for line in ('open "google-chrome"', 'done "ok"'):
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                assert cmd["mode"] == "dry-run" and cmd["line"] == line
                assert "app_only" not in cmd
                await ack(ws, cmd)
            await until(ws, "task.updated", state="done")
            assert len(planner.calls) == 1

    asyncio.run(run())


def test_spoken_instant_turn_counts_negative_reply_without_model(tmp_path):
    from freefall.telemetry import Telemetry, read_run

    async def run():
        async with client() as (ws, s):
            log = s.telemetry = Telemetry(tmp_path, s.clock)
            s.cfg.stt = "fake:next tab"
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 12000)  # one second for both fake STT words
            await send(ws, "input.audio.end")
            command = (await until(ws, "computer.commands"))["cmds"][0]
            await send(
                ws, "computer.command.results", results=[dict(cmd_id=command["cmd_id"], ok=False, error="failed")]
            )
            await asyncio.wait_for(s.job, 2)
            return log.path

    (row,) = [r for r in read_run(asyncio.run(run())) if r["type"] == "turn_timing"]
    assert row["instant"] and row["stt_ms"] >= 0
    assert row["acks"] == 1 and row["model_ms"] is None


def test_mcp_cannot_supply_speech_time_and_canceled_command_is_not_acked(tmp_path):
    from freefall.telemetry import Telemetry, read_run

    async def run():
        async with client() as (ws, s):
            log = s.telemetry = Telemetry(tmp_path, s.clock)
            await s.call("run_task", text="next tab", stt_ms="spoofed")
            await until(ws, "computer.commands")
            await send(ws, "computer.input.nack", scope="user-input", cmd_ids=[])
            await until(ws, "computer.label.updated", label="Paused")
            await asyncio.wait_for(asyncio.gather(s.job, return_exceptions=True), 2)
            return log.path

    (row,) = [r for r in read_run(asyncio.run(run())) if r["type"] == "turn_timing"]
    assert row["stt_ms"] is None
    assert row["decisions"] == 1 and row["acks"] == row["ack_ms"] == 0


@pytest.mark.parametrize("mode", ["background", "dry-run"])
def test_a_spoken_wifi_request_runs_without_asking(monkeypatch, mode):
    """The instant path hands the gate the user's own words, so "turn off
    the wifi" is an explicit request for `wifi off`: no prompt."""
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *a, **k: pytest.fail("planner built"))

    async def run():
        async with client(mode, platform="linux") as (ws, s):
            await send(ws, "input.text.append", text="turn off the wifi")
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == "wifi off"
            await ack(ws, command)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


def test_a_direct_wifi_batch_still_asks():
    """A direct batch (MCP act, Live) carries no request of the user's: a
    Wi-Fi change asks first, and a no is a no."""

    async def run():
        async with client("background", platform="linux") as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["wifi off"]))
            q = await until(ws, "confirm.request")
            assert q["summary"] == "wifi off"
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[-1]

    asyncio.run(run())


def test_a_model_run_task_asking_for_wifi_still_asks():
    """An MCP run_task is the caller's text, not the user's request: even
    "turn off the wifi" asks before the change."""

    async def run():
        async with client("background", platform="linux") as (ws, s):
            work = asyncio.create_task(s.call("run_task", text="turn off the wifi"))
            q = await until(ws, "confirm.request")
            assert q["summary"] == "wifi off"
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            await work
            await asyncio.wait_for(s.job, 3)

    asyncio.run(run())


UNDO_WARNING = "wifi: Stop could not confirm that the Wi-Fi change was undone; check Wi-Fi in Settings"


@pytest.mark.parametrize("scope,reason", [("escape", "stopped"), ("user-input", "interrupted")])
def test_stop_warning_follows_the_original_task(scope, reason):
    async def run():
        async with client(platform="linux") as (ws, s):
            await send(ws, "input.text.append", text="turn off the wifi")
            key = (await until(ws, "computer.commands"))["cmds"][0]["cmd_id"]
            await send(ws, "computer.input.nack", scope=scope, cmd_ids=[key], released=[])
            stopped = await until(ws, "task.updated", state="stopped")
            assert not s.pending and s.current is None
            await ws.send(frame(18))
            await send(ws, "input.text.append", text="volume up")
            newer = (await until(ws, "computer.commands"))["cmds"][0]
            error = f"bad_command: {reason} by the user; {UNDO_WARNING}"
            result = dict(cmd_id=key, ok=False, error=error, at=1)
            await send(ws, "computer.command.results", results=[dict(result, cmd_id="unknown"), result, result])
            updated = await until(ws, "task.updated", task_id=stopped["task_id"], state="stopped", notes=[UNDO_WARNING])
            assert newer["cmd_id"] in s.pending
            await ack(ws, newer)
            done = await until(ws, "task.updated", state="done")
            assert UNDO_WARNING not in done["notes"]
            assert s.tasks.notes(updated["task_id"]) == [UNDO_WARNING]

    asyncio.run(run())


def test_live_stop_warning_after_escape_does_not_reopen_live():
    from freefall.live.base import LiveEvent

    async def run():
        async with client(platform="linux") as (ws, s):
            await send(ws, "live.start", provider="fake:fixture", speak=True)
            await until(ws, "live.state", on=True)
            await s.live.backend.q.put(LiveEvent("tool_call", call_id="test", name="act", args={"lines": ["wifi off"]}))
            key = (await until(ws, "computer.commands"))["cmds"][0]["cmd_id"]
            await send(ws, "computer.input.nack", scope="escape", cmd_ids=[key], released=[])
            await until(ws, "live.state", on=False)
            error = f"bad_command: stopped by the user; {UNDO_WARNING}"
            await send(ws, "computer.command.results", results=[dict(cmd_id=key, ok=False, error=error, at=1)])
            assert (await until(ws, "say"))["text"] == UNDO_WARNING
            assert s.live is None and not s.pending and not s.tasks.list()

    asyncio.run(run())


@pytest.mark.parametrize(
    "ok,error",
    [
        (False, "bad_command: stopped by the user"),
        (False, "wifi_failed: interrupted by the user; other error"),
        (True, "bad_command: interrupted by the user; ignored"),
    ],
)
def test_late_results_without_an_undo_warning_stay_quiet(ok, error):
    async def run():
        async with client(platform="linux") as (ws, s):
            await send(ws, "input.text.append", text="turn off the wifi")
            key = (await until(ws, "computer.commands"))["cmds"][0]["cmd_id"]
            await send(ws, "computer.input.nack", scope="escape", cmd_ids=[key], released=[])
            stopped = await until(ws, "task.updated", state="stopped")
            await send(ws, "computer.command.results", results=[dict(cmd_id=key, ok=ok, error=error, at=1)])
            await send(ws, "live.start", provider="fake:fixture")
            async with asyncio.timeout(3):
                event = json.loads(await ws.recv())
                assert event["type"] == "live.state"
            assert s.tasks.notes(stopped["task_id"]) == []

    asyncio.run(run())


def test_media_lines_reach_only_clients_that_advertise_music():
    from freefall.brain.prompt import _LINUX_APP_PROMPT, MEDIA_HINT
    from freefall.server.dispatch import WireSink

    # The static Linux prompt never offers media: only the per-session hint does.
    assert "media play" not in _LINUX_APP_PROMPT
    s = Session(Config())
    try:
        s.mode = "background"
        s.capabilities = ["open.app_only"]
        res = asyncio.run(WireSink(s).execute(parse_line("media play"), None))
        assert res.error and "cannot control music" in res.error
        s.platform, s.mode, s.local = "linux", "background", False
        b = s.brain(None, None, planning=True)
        assert MEDIA_HINT not in b.hints
        s.capabilities = ["open.app_only", "media.mpris"]
        b = s.brain(None, None, planning=True)
        assert MEDIA_HINT in b.hints
    finally:
        s.tasks.close()


def test_a_media_stop_warning_reaches_the_stopped_task():
    warning = "the music may still be playing: pause it in Spotify"

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            await send(ws, "input.text.append", text="play some music")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == "media play"
            key = cmd["cmd_id"]
            await send(ws, "computer.input.nack", scope="escape", cmd_ids=[key], released=[])
            stopped = await until(ws, "task.updated", state="stopped")
            error = f"bad_command: stopped by the user; {warning}"
            await send(ws, "computer.command.results", results=[dict(cmd_id=key, ok=False, error=error, at=1)])
            await until(ws, "task.updated", task_id=stopped["task_id"], state="stopped", notes=[warning])

    asyncio.run(run())


class CountingSTT:
    def __init__(self, text):
        self.text, self.calls = text, []

    async def transcribe(self, pcm, rate):
        self.calls.append(len(pcm))
        return self.text


@pytest.mark.parametrize("match", [True, False])
def test_a_peek_transcript_is_reused_only_for_the_same_leading_bytes(monkeypatch, capsys, match):
    """Hands-free: the transcript started at input.audio.peek is reused when
    input.audio.end names those exact leading bytes; otherwise the request is
    transcribed whole. A peek alone plans and runs nothing."""
    from freefall.audio import speculative

    monkeypatch.setattr(speculative, "SPECULATIVE", speculative.Speculative())
    monkeypatch.setattr("freefall.server.session.SPECULATIVE", speculative.SPECULATIVE)
    stt = CountingSTT("next tab")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: stt)
    speech = b"\x00\x10\x00\xf0" * 12000  # one second of synthetic audio
    quiet = b"\x00\x00" * 7200  # 0.3 s of silence after the peek

    async def run():
        async with client(platform="linux") as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + speech)
            await send(ws, "input.audio.peek")
            await asyncio.sleep(0.05)
            assert stt.calls == [len(speech)] and s.job is None
            sent = speech if match else b"\x00\x20\x00\xe0" * 12000
            await ws.send(HEADER.pack(2, 0, 2) + sent + quiet)
            await send(ws, "input.audio.end", peeked=len(speech))
            command = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, command)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())
    assert stt.calls == ([len(speech)] if match else [len(speech), len(speech) + len(quiet)])
    # brain.log says whether the peek was used, never what was said.
    err = capsys.readouterr().err
    assert f"speech: peek {'reused' if match else 'missed'} stt=" in err
    assert "next tab" not in err


@pytest.mark.parametrize("peeked", [0, 1, -2, True, 2.0, "96000"])
def test_an_invalid_peeked_length_is_refused(peeked):
    async def run():
        async with client(platform="linux") as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10" * 2400)
            await send(ws, "input.audio.end", peeked=peeked)
            await until(ws, "error")

    asyncio.run(run())


@pytest.mark.parametrize("said", ["stop", "Pause.", "okay, stop"])
@pytest.mark.parametrize("music", [True, False])
def test_a_spoken_bare_stop_pauses_the_music_when_nothing_runs(monkeypatch, said, music):
    """Hands-free with music on: "stop" or "pause" with no task running pauses
    the music and listening goes on. Without music control it stops as before."""
    stt = CountingSTT(said)
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: stt)
    speech = b"\x00\x10\x00\xf0" * 12000
    caps = ["open.app_only", "media.mpris"] if music else ["open.app_only"]

    async def run():
        async with client(platform="linux", capabilities=caps) as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + speech)
            await send(ws, "input.audio.end")
            if music:
                cmd = (await until(ws, "computer.commands"))["cmds"][0]
                assert cmd["line"] == "media pause"
                await ack(ws, cmd)
                await until(ws, "task.updated", state="done")
            else:
                await until(ws, "computer.label.updated", label="Paused")
                assert s.job is None or s.job.done()

    asyncio.run(run())


@pytest.mark.parametrize("said", ["cancel", "never mind", "abort", "cancela"])
def test_a_spoken_withdrawal_never_pauses_the_music(monkeypatch, said):
    stt = CountingSTT(said)
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: stt)
    speech = b"\x00\x10\x00\xf0" * 12000
    seen = []

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + speech)
            await send(ws, "input.audio.end")
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    seen.append(ev["type"])
                    if ev["type"] == "computer.label.updated" and ev["data"].get("label") == "Paused":
                        return

    asyncio.run(run())
    assert "computer.commands" not in seen


def test_spoken_para_la_musica_while_a_task_runs_does_not_stop_the_task(monkeypatch):
    stt = CountingSTT("para la música")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: stt)
    speech = b"\x00\x10\x00\xf0" * 12000

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            await send(ws, "input.text.append", text="play some music")
            await until(ws, "computer.commands")  # left unanswered: the task runs
            job = s.job
            await ws.send(HEADER.pack(2, 0, 1) + speech)
            await send(ws, "input.audio.end")
            await until(ws, "error")  # refused as busy, as before
            assert not job.done()

    asyncio.run(run())


def test_a_spoken_stop_while_a_task_runs_still_stops_it(monkeypatch):
    stt = CountingSTT("stop")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: stt)
    speech = b"\x00\x10\x00\xf0" * 12000

    async def run():
        async with client(platform="linux", capabilities=["open.app_only", "media.mpris"]) as (ws, s):
            await send(ws, "input.text.append", text="play some music")
            await until(ws, "computer.commands")  # left unanswered: the task runs
            await ws.send(HEADER.pack(2, 0, 1) + speech)
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())


def test_a_named_website_is_one_open_line_with_the_brains_own_address(monkeypatch):
    def no_model(*a, **k):
        pytest.fail("a listed site needs no model")

    monkeypatch.setattr("freefall.server.session.get_provider", no_model)

    async def run():
        async with client("dry-run", platform="linux", capabilities=["open.url", "open.url_brave"]) as (ws, s):
            await send(ws, "input.text.append", text="Can you go into my X feed from the Brave browser?")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == 'open "https://x.com/home"'
            await ack(ws, cmd)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


@pytest.mark.parametrize("address", ["https://x.com/home", "https://example.com/?q=secret", "file:///etc/passwd"])
def test_a_model_never_picks_a_web_address(address):
    """Only the instant path's own listed address reaches a client."""
    from freefall import commands
    from freefall.server.dispatch import WireSink

    class S:
        capabilities = ["open.url"]
        mode = "dry-run"
        local = False

        def scripted_ok(self, mode):
            return True

    ex = WireSink.__new__(WireSink)
    ex.s, ex.scripted, ex.web_ok = S(), False, False
    cmd = commands.Command("open", {"text": address}, f'open "{address}"', 0)
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error and res.error.startswith("bad_command: open takes an app or folder name")


@pytest.mark.parametrize("address", ["https://example.com/?q=secret", "https://other.example/", "file:///etc/passwd"])
def test_only_the_one_address_the_brain_built_passes(address):
    """A decided site sets one bare address for the run; no other passes."""
    from freefall import commands
    from freefall.server.dispatch import WireSink

    class S:
        capabilities = ["open.url"]
        mode = "dry-run"
        local = False

        def scripted_ok(self, mode):
            return True

    ex = WireSink.__new__(WireSink)
    ex.s, ex.scripted, ex.web_ok, ex.web_url = S(), False, True, "https://example.com/"
    cmd = commands.Command("open", {"text": address}, f'open "{address}"', 0)
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error and res.error.startswith("bad_command: open takes an app or folder name")


@pytest.mark.parametrize("ok, caps", [(False, ["quit.app"]), (True, [])])
def test_a_model_never_quits_an_app(ok, caps):
    """Only the brain's own line for a spoken request that named the app."""
    from freefall import commands
    from freefall.server.dispatch import WireSink

    class S:
        capabilities = caps
        mode = "dry-run"
        local = False

        def scripted_ok(self, mode):
            return True

    ex = WireSink.__new__(WireSink)
    ex.s, ex.scripted, ex.web_ok, ex.quit_ok = S(), False, False, ok
    cmd = commands.parse_line('quit "Brave"')
    assert cmd.verb == "quit" and cmd.args == {"text": "Brave"}
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error and res.error.startswith("bad_command: only a spoken request")
