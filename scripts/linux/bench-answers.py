#!/usr/bin/env python3
"""Time typed requests against a running brain, in dry run, with no client.

    bench-answers.py ws://127.0.0.1:8793/v1/session 5 "what's the weather in London" ...

For each request: time from sending the text to the first answer (`say`), the
first planned command, or an error, then the median and p95 per request.
Sends one plain white frame, never the real screen. Nothing acts: the session
is dry-run only. Prints what came back so the answers can be checked by eye.
"""

import math
import asyncio
import json
import statistics
import struct
import sys
import time
from io import BytesIO

import websockets
from PIL import Image

HEADER = struct.Struct(">BdI")


def frame(seq: int) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (1280, 800), "white").save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps({"type": kind, "data": data}))


async def one(url: str, text: str) -> tuple[float, str, str]:
    async with websockets.connect(url, max_size=None) as ws:
        await send(
            ws,
            "session.create",
            mode="dry-run",
            modes=["dry-run"],
            platform="linux",
            capabilities=["answers.disclosed"],
        )
        await ws.send(frame(1))
        await asyncio.sleep(0.2)
        t = time.perf_counter()
        await send(ws, "input.text.append", text=text)
        async with asyncio.timeout(60):
            while True:
                raw = await ws.recv()
                if isinstance(raw, bytes):
                    continue
                ev = json.loads(raw)
                kind, d = ev["type"], ev.get("data") or {}
                if kind == "say":
                    return (time.perf_counter() - t) * 1000, "answer", d.get("text", "")
                if kind == "computer.commands":
                    lines = "; ".join(c["line"] for c in d.get("cmds", []))
                    return (time.perf_counter() - t) * 1000, "command", lines
                if kind == "error":
                    return (time.perf_counter() - t) * 1000, "error", f"{d.get('code')}: {d.get('message')}"


async def main() -> None:
    url, runs, requests = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
    for text in requests:
        kinds: dict[str, list[float]] = {}
        for _ in range(runs):
            t = time.perf_counter()
            try:
                ms, kind, what = await one(url, text)
            except (TimeoutError, OSError, websockets.ConnectionClosed) as exc:
                # A slow or dropped trial is its own outcome; the run goes on.
                ms, kind, what = (time.perf_counter() - t) * 1000, "failed", type(exc).__name__
            kinds.setdefault(kind, []).append(ms)
            print(f"{ms:8.0f} ms  {kind:7}  {text!r} -> {what[:200]}", flush=True)
        # Percentiles per outcome: a fast error or a misroute never hides in
        # the answer times.
        for kind, times in sorted(kinds.items()):
            times.sort()
            p95 = times[max(0, math.ceil(0.95 * len(times)) - 1)]
            print(
                f"== {text!r} [{kind}]: median {statistics.median(times):.0f} ms, p95 {p95:.0f} ms, "
                f"n={len(times)} of {runs}",
                flush=True,
            )
        print(flush=True)


if __name__ == "__main__":
    asyncio.run(main())
