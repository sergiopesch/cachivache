"""Synthetic chest cross-section check for capture clothing. See README.md."""

import math
import statistics
import sys
from pathlib import Path
from time import perf_counter

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shirt import BODY_CHEST, SIZES, shirt  # noqa: E402

# Distances in mm. A finite 3-sigma disc is a proxy for an isotropic splat.
RADIUS = 3.0
LAYERS = (1, 7, 15)


def edges(points):
    """Midpoints and inward unit normals of a convex, anticlockwise ring."""
    for i, (x, y) in enumerate(points):
        a, b = points[i - 1]
        length = math.hypot(x - a, y - b)
        nx, ny = (b - y) / length, (x - a) / length
        if any((u - x) * nx + (v - y) * ny < -1e-6 for u, v in points):
            raise ValueError("expected convex anticlockwise chest ring")
        yield (x + a) / 2, (y + b) / 2, nx, ny


def margin(boundary, x, y):
    """Largest disc radius that fits at (x, y). Negative means outside."""
    return min((x - a) * nx + (y - b) * ny for a, b, nx, ny in boundary)


def measure(size):
    mesh, ring = shirt(size)
    try:
        points = [(mesh.vertices[i].co.x * 1000, mesh.vertices[i].co.y * 1000) for i in ring]
    finally:
        bpy.data.meshes.remove(mesh)
    boundary = list(edges(points))
    # Give both sizes the same 98 cm synthetic body. Scale around the
    # origin, then offset each sample along the local outward normal.
    scale = BODY_CHEST / SIZES[size]
    samples = [(x * scale, y * scale, nx, ny) for x, y, nx, ny in boundary]
    assert len(samples) == 48
    gaps = [margin(boundary, x, y) for x, y, _, _ in samples]
    counts = {}
    for layer in LAYERS:
        clearances = [margin(boundary, x - layer * nx, y - layer * ny) for x, y, nx, ny in samples]
        # A centre-only filter misses a disc crossing the shirt edge.
        counts[layer] = (sum(d < 0 for d in clearances), sum(d < RADIUS for d in clearances))
    return min(gaps), max(gaps), counts


def main():
    square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    boundary = list(edges(square))
    assert margin(boundary, 5, 5) == 5
    assert margin(boundary, 9, 5) == 1
    assert margin(boundary, 10, 5) == 0
    assert margin(boundary, 11, 5) == -1
    timings = []
    for _ in range(20):
        start = perf_counter()
        small, large = measure("M"), measure("L")
        timings.append((perf_counter() - start) * 1000)
        assert small[1] < 0 < large[0]
        assert large[2][1] == (0, 0)
        centres, discs = large[2][7]
        assert centres == 0 and 0 < discs < 48
        assert large[2][15] == (48, 48)
    for size, (minimum, maximum, counts) in (("M", small), ("L", large)):
        print(f"{size} body margin {minimum:.2f} to {maximum:.2f} mm")
        for layer, (centres, discs) in counts.items():
            print(f"{layer} mm layer: {centres}/48 centres outside, {discs}/48 discs protrude")
    print(f"20 pairs: median {statistics.median(timings):.2f} ms, p95 {sorted(timings)[18]:.2f} ms")


if __name__ == "__main__":
    main()
