"""Offline Linux benchmark checks. No GPU, audio device or display required."""

import asyncio
import json
import os
import sys
import wave
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import bench_linux as bench
from freefall import bench_live, cli
from freefall.bench_live import Bench, HEADER

ARGS = ["bench", "live", "--modes", "planner", "--planner", "fake:gtk-fixture", "--pause", "0"]


def wav(tmp_path, rate=24000, channels=1, width=2, samples=b"\x00\x20" * 960):
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as w:
        w.setparams((channels, width, rate, 0, "NONE", "NONE"))
        w.writeframes(samples)
    return path


@pytest.mark.parametrize(
    "kwargs", [{"rate": 16000}, {"channels": 2}, {"width": 1}, {"samples": b""}, {"samples": bytes(1920)}]
)
def test_rejects_unsupported_audio(tmp_path, kwargs):
    with pytest.raises(ValueError):
        bench.request_audio(wav(tmp_path, **kwargs))


def test_truncated_audio(tmp_path):
    path = wav(tmp_path)
    path.write_bytes(path.read_bytes()[:-2])
    with pytest.raises(ValueError, match="truncated"):
        bench.request_audio(path)


@pytest.mark.parametrize("ready", [True, False])
def test_desktop_ignores_wrapper_diagnostics_and_fails_on_eof(monkeypatch, tmp_path, ready):
    proc = Mock(wait=AsyncMock())
    lines = [b"dbus-daemon: failed to set fd limit\n", b"[wrapper] starting\n"]
    if ready:
        lines.append(b'FREEFALL_DESKTOP [":99", "/tmp/test", "unix:path=test"]\n')
    proc.stdout.readline = AsyncMock(side_effect=[*lines, b""])

    @asynccontextmanager
    async def wrapper(*args, env, **kwargs):
        assert "DISPLAY" not in env and "WAYLAND_DISPLAY" not in env
        yield proc

    async def run():
        async with bench.desktop(tmp_path) as env:
            assert env["DISPLAY"] == ":99"
            assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=test"

    monkeypatch.setattr(bench, "child", wrapper)
    if ready:
        asyncio.run(run())
    else:
        with pytest.raises(RuntimeError, match="exited before"):
            asyncio.run(run())
    proc.stdin.close.assert_called_once()
    proc.wait.assert_awaited_once()


def test_paced_request_uses_mic_packets_then_audio_end(tmp_path):
    session = Mock(receive=AsyncMock())
    session.clock.now.return_value = 1.5
    pcm = bench.request_audio(wav(tmp_path))
    runner = Bench(bench.Config(), freefall=tmp_path, fixture=tmp_path, out_dir=tmp_path)
    asyncio.run(bench.play_request(runner, session, pcm))
    session.media.assert_called_once_with(HEADER.pack(2, 1.5, 1) + pcm)
    session.receive.assert_awaited_once()
    assert json.loads(session.receive.await_args.args[0]) == {"type": "input.audio.end", "data": {}}


def test_partial_packet_ends_at_the_last_sample(monkeypatch, tmp_path):
    clock = Mock(monotonic=Mock(side_effect=[0.0, 0.0, 0.04]))
    sleep = AsyncMock()
    monkeypatch.setattr(bench_live, "time", clock)
    monkeypatch.setattr(bench_live, "asyncio", Mock(sleep=sleep))
    session = Mock(receive=AsyncMock())
    session.clock.now.return_value = 0.0
    runner = Bench(bench.Config(), freefall=tmp_path, fixture=tmp_path, out_dir=tmp_path)
    asyncio.run(bench.play_request(runner, session, bytes(2400)))  # 50 ms at 24 kHz
    assert [c.args[0] for c in sleep.await_args_list] == pytest.approx([0.04, 0.01])
    session.receive.assert_awaited_once()


def test_accepts_client_frames_and_results_but_no_external_requests():
    assert bench.fixture_event(b"\x01jpeg")
    assert not bench.fixture_event(b"\x02pcm")
    assert bench.fixture_event('{"type":"computer.command.results"}')
    for kind in ["input.text.append", "live.start", "input.audio.end", "task.activate"]:
        assert not bench.fixture_event(json.dumps({"type": kind}))


@pytest.mark.parametrize(
    "flags",
    [
        ["--runs", "0"],
        ["--pause", "-1"],
        ["--timeout", "nan"],
        ["--modes", "live"],
        ["--planner", "openai:test"],
        ["--stt", "cloud"],
        ["--clients", "overlay"],
    ],
)
def test_linux_cli_rejects_unsupported_options_before_opening_a_desktop(monkeypatch, flags):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(bench, "desktop", Mock(side_effect=AssertionError))
    assert cli.main([*ARGS, "--wav", "unused", *flags]) == 2


def test_linux_cli_summary_and_cleanup(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    sessions = []

    @asynccontextmanager
    async def isolated(folder):
        sessions.append(folder)
        yield {"DISPLAY": ":test"}

    async def verify(runner, env, pcm, timeout, index):
        assert runner.cfg.provider == bench.PLANNER
        assert runner.cfg.stt.startswith("fake:") and runner.cfg.decider == "fake"
        assert not runner.cfg.grounder and env["DISPLAY"] == ":test"
        return {"end_to_verified_ms": index + 1}

    monkeypatch.setattr(bench, "desktop", isolated)
    monkeypatch.setattr(bench, "run_one", verify)
    args = [*ARGS, "--wav", str(wav(tmp_path)), "--runs", "20", "--out-dir", str(tmp_path)]
    assert cli.main(args) == 0
    data = json.loads((tmp_path / "results.json").read_text())
    assert data["summary"]["end_to_verified_ms"] == {"median": 10.5, "p95": 19}
    assert not sessions[0].exists()
    monkeypatch.setattr(bench, "run_one", AsyncMock(side_effect=TimeoutError))
    assert cli.main([*args, "--json", str(tmp_path / "failed.json")]) == 1
    assert "TimeoutError" in capsys.readouterr().err
    assert not sessions[-1].exists() and not (tmp_path / "failed.json").exists()


@pytest.mark.skipif(os.environ.get("FREEFALL_BENCH_E2E") != "1", reason="needs release client, GTK, Xvfb and AT-SPI")
def test_linux_private_gtk_audio_roundtrip(tmp_path):
    output = tmp_path / "report.json"
    assert cli.main([*ARGS, "--wav", str(wav(tmp_path)), "--runs", "2", "--json", str(output)]) == 0
    report = json.loads(output.read_text())
    assert len(report["runs"]) == 2
    assert all(row["speech_to_verified_ms"] >= 40 for row in report["runs"])
