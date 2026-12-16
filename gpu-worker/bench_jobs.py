"""Compare first task and reused-backend overhead with three synthetic 720p masks."""

import asyncio
import statistics
from time import perf_counter_ns

from avatar_jobs import Capture, SyntheticBackend, submit


async def measure(backend, capture):
    results = []
    phases = []
    start = perf_counter_ns()
    outcome = await submit(
        backend, capture, current=lambda: capture.revision, progress=phases.append, deliver=results.append
    )
    elapsed_ms = (perf_counter_ns() - start) / 1_000_000
    if outcome != "delivered" or len(results) != 1 or phases != ["warming", "body", "appearance"]:
        raise RuntimeError("unexpected job lifecycle")
    return elapsed_ms


async def main():
    def mask(width):
        return (b"\x01" * width + b"\x00" * (1280 - width)) * 720

    capture = Capture("sample", 1700, mask(340), mask(200), mask(325))
    reused = SyntheticBackend()
    await reused.warm()
    samples = {"fresh": [], "reused": []}
    for i in range(50):
        order = ("fresh", "reused") if i % 2 == 0 else ("reused", "fresh")
        for label in order:
            backend = SyntheticBackend() if label == "fresh" else reused
            samples[label].append(await measure(backend, capture))
    for label, times in samples.items():
        print(f"{label} n={len(times)} median={statistics.median(times):.3f} ms p95={sorted(times)[47]:.3f} ms")


if __name__ == "__main__":
    asyncio.run(main())
