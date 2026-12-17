"""Time synthetic 720p jobs with fresh, reused or loopback backends."""

import argparse
import asyncio
import statistics
from time import perf_counter_ns

from avatar_jobs import Capture, SyntheticBackend, prewarm, submit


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


async def compare_prewarm():
    """Simulate independent preparation and worker start on the loopback transport."""
    from avatar_loopback import worker

    class Delayed(SyntheticBackend):
        async def warm(self):
            await asyncio.sleep(0.04)

    capture = Capture("sample", 1700, *(b"\x01" * (1280 * 720) for _ in range(3)))
    samples = {"serial": [], "overlap": []}
    async with worker(Delayed()) as client:
        for i in range(30):
            for label in samples if i % 2 == 0 else reversed(samples):
                start = perf_counter_ns()
                if label == "serial":
                    await asyncio.sleep(0.04)
                    await measure(client, capture)
                else:
                    async with prewarm(client) as prepared:
                        await asyncio.sleep(0.04)
                        await measure(prepared, capture)
                samples[label].append((perf_counter_ns() - start) / 1_000_000)
    for label, times in samples.items():
        print(f"{label} n={len(times)} median={statistics.median(times):.3f} ms p95={sorted(times)[28]:.3f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--loopback", action="store_true", help="Compare direct and authenticated loopback jobs")
    modes.add_argument("--prewarm", action="store_true", help="Overlap two simulated 40 ms waits on loopback")
    args = parser.parse_args()
    if args.prewarm:
        asyncio.run(compare_prewarm())
    else:
        asyncio.run(compare_loopback() if args.loopback else main())
