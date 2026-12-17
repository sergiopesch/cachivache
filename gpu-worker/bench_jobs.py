"""Time synthetic 720p jobs with fresh, reused or loopback backends."""

import argparse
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


async def main(loopback=None):
    def mask(width):
        return (b"\x01" * width + b"\x00" * (1280 - width)) * 720

    capture = Capture("sample", 1700, mask(340), mask(200), mask(325))
    reused = SyntheticBackend()
    await reused.warm()
    backends = {"direct": reused, "loopback": loopback} if loopback else {"fresh": None, "reused": reused}
    samples = {label: [] for label in backends}
    for i in range(50):
        order = backends if i % 2 == 0 else reversed(backends)
        for label in order:
            backend = backends[label] or SyntheticBackend()
            samples[label].append(await measure(backend, capture))
    for label, times in samples.items():
        print(f"{label} n={len(times)} median={statistics.median(times):.3f} ms p95={sorted(times)[47]:.3f} ms")


async def compare_loopback():
    from avatar_loopback import worker

    async with worker(SyntheticBackend()) as client:
        await main(client)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--loopback", action="store_true", help="Compare direct and authenticated loopback jobs")
    asyncio.run(compare_loopback() if parser.parse_args().loopback else main())
