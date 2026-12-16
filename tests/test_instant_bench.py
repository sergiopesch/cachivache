"""Offline Linux dry runs. Run this file directly for paired text-to-command timings."""

import asyncio
from contextlib import nullcontext
from functools import partial
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

import pytest
from test_server import ack, client, send, until

from freefall.bench_live import p95
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider

CASES = [
    ("Por favor, abre Spotify.", 'open "Spotify"'),
    ("Pon el volumen al treinta por ciento, por favor.", "volume 30"),
    ("Pon el volumen a un 30%", "volume 30"),
    ("Pon el volumen a 30%.", "volume 30"),
    ("Ajusta el volumen a treinta por ciento, por favor.", "volume 30"),
    ("Cambia el volumen al 30%.", "volume 30"),
    ("Turn the volume to thirty per cent", "volume 30"),
    ("Set the volume to thirty per cent", "volume 30"),
    ("Switch the audio to my headphones", 'volume output "headphones"'),
    ("Por favor, conecta mis auriculares Bluetooth.", 'bluetooth connect "auriculares"'),
    ("Connect to Wi-Fi Office Guest", 'wifi connect "Office Guest"'),
]


async def measure(text, line, *, planner):
    provider = FakeProvider(script=f'{line}\ndone "ok"\n')
    async with client("dry-run", platform="linux", capabilities=["open.app_only"]) as (ws, session):
        # Naming a provider skips only the initial instant lookup. Both paths
        # still run the real safety gate, including any matching it does.
        planned = patch.object(session, "start", partial(session.start, provider="fake"))
        with (
            planned if planner else nullcontext(),
            patch("freefall.server.session.get_provider", return_value=provider),
            patch("freefall.server.session.get_decider", return_value=FakeDecider()),
        ):
            start = perf_counter_ns()
            await send(ws, "input.text.append", text=text)
            verdict = await until(ws, "computer.safety.finished")
            (cmd,) = (await until(ws, "computer.commands"))["cmds"]
            ms = (perf_counter_ns() - start) / 1e6
            assert verdict["cmd_id"] == cmd["cmd_id"] and verdict["outcome"] == "allow", verdict
            assert cmd["mode"] == "dry-run" and cmd["line"] == line, cmd
            if not planner and line.startswith("open "):
                assert cmd.get("app_only") is True
            await ack(ws, cmd)
            if planner:
                (done,) = (await until(ws, "computer.commands"))["cmds"]
                assert done["mode"] == "dry-run" and done["line"] == 'done "ok"', done
                await ack(ws, done)
            await until(ws, "task.updated", state="done")
            await asyncio.wait_for(session.job, 3)
            assert len(provider.calls) == int(planner), text
            return ms


@pytest.mark.parametrize("text,line", CASES)
def test_instant_and_planned_dry_runs(text, line):
    for planner in (True, False):
        asyncio.run(measure(text, line, planner=planner))


async def benchmark():
    print("Median / p95 in ms over 100 dry runs per route")
    print("Request | Fake planner (1 call per run) | Instant (0 calls)")
    for text, line in CASES:
        planned, instant = [], []
        for i in range(105):
            for planner in (True, False):
                ms = await measure(text, line, planner=planner)
                if i >= 5:
                    (planned if planner else instant).append(ms)
        print(f"{text} | {median(planned):.2f} / {p95(planned):.2f} | {median(instant):.2f} / {p95(instant):.2f}")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so the dry-run checks are enabled.")
    asyncio.run(benchmark())
