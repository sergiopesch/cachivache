"""Offline Linux planner benchmark on a private Xvfb and accessibility bus.

The headless client needs a text request to stay connected. Replace only
our one-time trigger with paced audio at the in-process brain boundary.
The real client still does capture, AT-SPI lookup, dispatch and acknowledgements.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import secrets
import sys
import tempfile
import wave
from contextlib import asynccontextmanager
from pathlib import Path

from websockets.asyncio.server import ServerConnection, serve

from .audio.utterance import heard_speech
from .bench_live import Bench, median, p95, voiced_span
from .config import Config
from .server import Hub
from .server.session import MAX_TALK_S

TARGET = "freefall-fixture"
PLANNER = "fake:gtk-fixture"
RATE = 24000


def request_audio(path):
    with wave.open(str(path)) as wav:
        if wav.getframerate() != RATE or not 0 < wav.getnframes() <= RATE * MAX_TALK_S:
            raise ValueError(f"need a 24 kHz WAV up to {MAX_TALK_S} seconds")
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError("need a 16-bit mono WAV")
        count = wav.getnframes()
        pcm = wav.readframes(count)
    if len(pcm) != count * 2 or not heard_speech(pcm, RATE):
        raise ValueError("empty, silent or truncated WAV")
    return pcm


@asynccontextmanager
async def child(*command, env, **kwargs):
    proc = await asyncio.create_subprocess_exec(*command, env=env, **kwargs)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


@asynccontextmanager
async def desktop(tmp):
    # Keep the wrappers alive until their clients have stopped. Let xvfb-run
    # set up Xauthority and remove it on exit. Never inherit a real display.
    env = dict(
        os.environ,
        XDG_RUNTIME_DIR=str(tmp),
        XDG_SESSION_TYPE="x11",
        GDK_BACKEND="x11",
        NO_AT_BRIDGE="0",
        GTK_A11Y="atspi",
    )
    keys = ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")
    for key in (*keys, "AT_SPI_BUS_ADDRESS", "WAYLAND_DISPLAY", "WAYLAND_SOCKET"):
        env.pop(key, None)
    ready = """
import json, os, sys
print("FREEFALL_DESKTOP", json.dumps([os.environ[key] for key in sys.argv[1:]]), flush=True)
sys.stdin.read()
"""
    async with child(
        "xvfb-run",
        "-a",
        "-s",
        "-screen 0 1280x800x24 -nolisten tcp -noreset",
        "dbus-run-session",
        "--",
        sys.executable,
        "-c",
        ready,
        *keys,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    ) as proc:
        try:
            # D-Bus may print warnings on stdout before the helper starts.
            # Apply one deadline to the whole handshake, even on a noisy bus.
            async with asyncio.timeout(10):
                while line := await proc.stdout.readline():
                    if line.startswith(b"FREEFALL_DESKTOP "):
                        values = json.loads(line.removeprefix(b"FREEFALL_DESKTOP "))
                        break
                else:
                    raise RuntimeError("private desktop exited before it was ready")
            env.update(zip(keys, values, strict=True))
            yield env
        finally:
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), 5)


async def play_request(bench, session, pcm):
    await bench.stream_audio(session, pcm, RATE, tail_s=0, stop=asyncio.Event())
    await session.receive('{"type":"input.audio.end","data":{}}')


def fixture_event(msg):
    # The WAV is the only request. Never accept mic audio, provider switches
    # or live.start from another local process on this temporary port.
    if isinstance(msg, bytes):
        return msg[:1] == b"\x01"
    return json.loads(msg)["type"] in {
        "client.state",
        "media.frame.meta",
        "ax.elements",
        "ax.result",
        "computer.command.results",
        "computer.input.nack",
        "confirm.reply",
    }


async def run_one(bench, env, pcm, timeout, index):
    token = secrets.token_hex(16)
    status = bench.out_dir / f"fixture-{index}.json"
    first, last = voiced_span(pcm, RATE)
    # A final partial 20 ms analysis window cannot extend the recording.
    last = min(last, len(pcm) / (RATE * 2))
    hub = Hub(bench.cfg)
    session = start = None

    class FixtureConnection(ServerConnection):
        async def __aiter__(self):
            nonlocal session, start
            current = next(s for s in hub.sessions if s.ws is self)
            if not (
                current.private_capture
                and current.target_app == TARGET
                and current.platform == "linux"
                and current.mode == "background"
            ):
                return
            audio = None
            try:
                async for msg in super().__aiter__():
                    if fixture_event(msg):
                        yield msg
                    elif isinstance(msg, str) and session is None:
                        event = json.loads(msg)
                        if event["type"] != "input.text.append" or event["data"].get("text") != token:
                            return
                        session = current
                        start = session.clock.now()
                        # Keep reading stop events and frames while the WAV plays.
                        audio = asyncio.create_task(play_request(bench, session, pcm))
                    else:
                        return
            finally:
                if audio is not None:
                    audio.cancel()
                    await asyncio.gather(audio, return_exceptions=True)

    python = env.get("FIXTURE_PYTHON") or "/usr/bin/python3"
    async with child(python, bench.fixture, status, env=env, stdout=asyncio.subprocess.DEVNULL) as gtk:
        while not status.exists():
            if gtk.returncode is not None:
                raise RuntimeError("GTK fixture failed to start")
            await asyncio.sleep(0.02)
        if json.loads(status.read_text())["pid"] != gtk.pid:
            raise RuntimeError("unexpected GTK fixture")
        async with serve(
            hub.websocket, "127.0.0.1", 0, origins=[None], max_size=8 << 20, create_connection=FixtureConnection
        ) as server:
            port = server.sockets[0].getsockname()[1]
            async with child(
                bench.freefall,
                "--brain",
                f"ws://127.0.0.1:{port}/v1/session",
                "--mode",
                "background",
                "--private",
                TARGET,
                "--text",
                token,
                "--seconds",
                str(math.ceil(timeout)),
                env=env,
                stdout=asyncio.subprocess.PIPE,
            ) as client:
                while True:
                    state = json.loads(status.read_text())
                    if state["pressed"] or client.returncode is not None:
                        break
                    await asyncio.sleep(0.005)
                verified = session.clock.now() if session else None
                out, _ = await client.communicate()
                state = json.loads(status.read_text())
                if (
                    client.returncode
                    or out.count(b"ok=true") != 4
                    or b"ok=false" in out
                    or state["pressed"] != 1
                    or state["name"] != "Freefall"
                    or verified is None
                    or not session.action_times
                    or state["pid"] != gtk.pid
                ):
                    raise RuntimeError("GTK action or acknowledgement check failed")
    return {
        "speech_to_verified_ms": round(1000 * (verified - start - first), 2),
        "end_to_verified_ms": round(1000 * (verified - start - last), 2),
        "end_to_first_ack_ms": round(1000 * (session.action_times[0]["acked_t"] - start - last), 2),
    }


async def bench_linux(args):
    if (
        not args.wav
        or args.modes != "planner"
        or args.planner != PLANNER
        or args.clients != "headless"
        or args.fixture
        or args.stt
        or args.decider
        or args.provider
    ):
        print("Linux offline bench requires --modes planner --planner fake:gtk-fixture --wav FILE", file=sys.stderr)
        return 2
    if (
        args.runs < 1
        or not math.isfinite(args.timeout)
        or args.timeout <= 0
        or not math.isfinite(args.pause)
        or args.pause < 0
    ):
        print("need positive runs and timeout and a nonnegative pause", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parents[2]
    client = Path(args.freefall or root / "clients/target/release/freefall-linux").resolve()
    fixture = root / "clients/linux/fixtures/gtk_fixture.py"
    results = []
    try:
        pcm = request_audio(args.wav)
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            cfg = Config(
                provider=PLANNER, stt="fake:run the GTK fixture demo", decider="fake", grounder="", data_dir=folder
            )
            bench = Bench(cfg, freefall=client, fixture=fixture, out_dir=tmp)
            async with desktop(tmp) as env:
                for i in range(args.runs):
                    if i:
                        await asyncio.sleep(args.pause)
                    async with asyncio.timeout(args.timeout):
                        results.append(await run_one(bench, env, pcm, args.timeout, i))
        report = {"planner": PLANNER, "stt": "fake", "runs": results, "summary": {}}
        for key in results[0]:
            times = [row[key] for row in results]
            report["summary"][key] = {"median": round(median(times), 3), "p95": p95(times)}
        if args.out_dir:
            Path(args.out_dir).mkdir(parents=True, exist_ok=True)
            (Path(args.out_dir) / "results.json").write_text(json.dumps(report, indent=2))
        if args.json:
            Path(args.json).write_text(json.dumps(report, indent=2))
        print(f"Offline GTK planner, fake STT, {args.runs} verified runs")
        print(json.dumps(report["summary"], indent=2))
        return 0
    except (OSError, ValueError, EOFError, wave.Error, RuntimeError) as exc:
        print(f"Linux benchmark failed after {len(results)} runs: {str(exc) or type(exc).__name__}", file=sys.stderr)
        return 1
