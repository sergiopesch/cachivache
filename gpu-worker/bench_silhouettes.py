"""Time one complete three-view comparison with a small error in every view."""

import math
import statistics
from time import perf_counter

from PIL import Image, ImageChops

import silhouettes


def views(scale):
    def enlarge(mask):
        return mask.resize((mask.width * scale, mask.height * scale), Image.Resampling.NEAREST)

    pairs = []
    for view in ("front", "side", "back"):
        reference = enlarge(silhouettes.synthetic_view(view))
        projected = enlarge(silhouettes.synthetic_view(view, depth_error=3))
        # A 10 mm lateral shift keeps even front and back non-identical.
        pairs.append((reference, ImageChops.offset(projected, scale, 0)))
    return pairs


def measure(scale, runs=30):
    pairs = views(scale)
    times = []
    for _ in range(runs):
        start = perf_counter()
        scores = [silhouettes.score(a, b, 10 / scale) for a, b in pairs]
        times.append((perf_counter() - start) * 1000)
        if any(s.iou == 1 for s in scores):
            raise RuntimeError("expected a mismatch in every view")
    p95 = sorted(times)[math.ceil(0.95 * runs) - 1]
    print(f"{pairs[0][0].size} n={runs} median={statistics.median(times):.2f} ms p95={p95:.2f} ms")


if __name__ == "__main__":
    measure(1)
    measure(3)
