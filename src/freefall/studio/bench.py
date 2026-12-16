"""Time a matting model on real photos and save the studio images to look at.

    python -m freefall.studio.bench --model models/matting/modnet.onnx \
        --preset modnet --runs 20 --out artifacts/claude/studio photo1.jpg ...

Prints median and p95 for the model and for the whole cut-out, plus the
check (solid, edge, coverage) per photo. Runs on the laptop's CPU only; no
photo leaves the machine. Delete the outputs after looking (AGENTS.md).
"""

from __future__ import annotations

import argparse
import os
import statistics
import time
from pathlib import Path

from PIL import Image, ImageOps

from .cutout import studio
from .onnx_matter import PRESETS, OnnxMatter


def save_new(image: Image.Image, folder: Path, stem: str) -> Path:
    """Save as a new owner-only PNG in `folder`, never over an existing file
    (an input photo may sit there): stem.png, else stem-2.png, and so on."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for n in range(1, 1000):
        path = folder / (f"{stem}.png" if n == 1 else f"{stem}-{n}.png")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as f:
            image.save(f, format="PNG")
        return path
    raise FileExistsError(f"no free name for {stem} in {folder}")


def p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(0.95 * (len(xs) - 1)))]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", required=True)
    ap.add_argument("--preset", required=True, choices=sorted(PRESETS))
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--threads", type=int, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("photos", nargs="+", type=Path)
    a = ap.parse_args(argv)

    t = time.perf_counter()
    matter = OnnxMatter.load(a.model, a.preset, a.threads)
    print(f"load {(time.perf_counter() - t) * 1000:.0f} ms")
    for photo in a.photos:
        capture = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
        model_ms, total_ms = [], []
        for _ in range(a.runs):
            t0 = time.perf_counter()
            matter.alpha(capture.copy())
            t1 = time.perf_counter()
            out, check = studio(capture, matter)
            t2 = time.perf_counter()
            model_ms.append((t1 - t0) * 1000)
            total_ms.append((t2 - t1) * 1000)
        print(
            f"{photo.name} {capture.width}x{capture.height}: model median {statistics.median(model_ms):.0f} ms"
            f" p95 {p95(model_ms):.0f} ms; cut-out with check median {statistics.median(total_ms):.0f} ms"
            f" p95 {p95(total_ms):.0f} ms; solid {check.solid} edge {check.edge} coverage {check.coverage:.1%}"
        )
        if a.out:
            print(f"saved {save_new(out, a.out, f'{photo.stem}-{a.preset}')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
