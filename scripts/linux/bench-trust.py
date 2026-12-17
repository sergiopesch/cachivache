#!/usr/bin/env python3
"""Time a planner-routed system request with and without the step_done check.

    with-keys.sh python scripts/linux/bench-trust.py openai:gpt-6-luna 20

The planner is scripted (`volume -10` then `done`), so only the brain loop
and the real hosted decider are timed. Nothing acts on the machine: the
executor is the offline dry-run backend, and the client's confirmation is
simulated (before: unconfirmed, so the check runs as it did before #284;
after: confirmed, so the done is trusted). One plain grey frame is the
screenshot, never the real screen.
"""

import asyncio
import math
import statistics
import sys
import time
from io import BytesIO

from PIL import Image

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.config import Config
from freefall.decide import get_decider
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

SYSTEM = ("volume", "media", "bluetooth", "wifi")


class Confirming(Executor):
    """Marks system lines as confirmed, as the client's reply does (WireSink)."""

    async def execute(self, cmd, frame):
        res = await super().execute(cmd, frame)
        res.acked = res.error is None and cmd.verb in SYSTEM
        return res


def jpeg() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (1280, 800), (128, 128, 128)).save(buf, "JPEG")
    return buf.getvalue()


async def once(decider, confirmed: bool, picture: bytes) -> tuple[float, int]:
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(picture, 1280, 800, clock.now(), display=DisplayGeometry(1, 0, 0, 1280, 800, 1.0)))
    ks = KillSwitch()
    kind = Confirming if confirmed else Executor
    brain = Brain(
        provider=FakeProvider(script='volume -10\ndone "quieter"\n'),
        decider=decider,
        ring=ring,
        executor=kind(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=1, dry_run=False),
        printer=lambda msg: None,
    )
    t = time.perf_counter()
    result = await brain.run("turn the music lower")
    return (time.perf_counter() - t) * 1000, int(result.verified_p is not None)


def p95(xs: list[float]) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, math.ceil(0.95 * len(s)) - 1)]


async def main() -> None:
    spec, n = sys.argv[1], int(sys.argv[2])
    decider = get_decider(spec, Config())
    picture = jpeg()
    for label, confirmed in (("before (checked)", False), ("after (trusted)", True)):
        times, checks = [], 0
        for _ in range(n):
            ms, checked = await once(decider, confirmed, picture)
            times.append(ms)
            checks += checked
        print(
            f"{label:18} n={n} median {statistics.median(times):7.1f} ms  p95 {p95(times):7.1f} ms  "
            f"step_done calls {checks}"
        )


if __name__ == "__main__":
    asyncio.run(main())
