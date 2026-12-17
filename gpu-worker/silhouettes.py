"""Offline three-view geometry check. Both masks must use the same camera and pixel grid."""

import math
import re
from bisect import bisect_left
from dataclasses import dataclass
from itertools import product
from operator import index

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps


@dataclass(frozen=True)
class Score:
    iou: float
    mean_mm: float
    p95_mm: float
    max_mm: float


# Binary L pixels are 0 or 255. Eight times the centre minus the eight
# neighbours is positive only on foreground next to at least one zero.
_EDGE = ImageFilter.Kernel((3, 3), (-1, -1, -1, -1, 8, -1, -1, -1, -1), scale=1)


def _edge(mask):
    # The zero border makes the outermost foreground pixels count as edges.
    width = mask.width + 2
    outline = ImageOps.expand(mask, 1).filter(_EDGE).tobytes()
    # Scan bytes in C and create Python objects only for the edge pixels.
    return [(m.start() % width - 1, m.start() // width - 1) for m in re.finditer(b"\xff", outline)]


def _squared_gaps(source, target):
    """Exact squared distance from each source pixel to its nearest target."""
    rows = {}
    for x, y in target:
        rows.setdefault(y, []).append(x)
    for xs in rows.values():
        xs.sort()
    ys = sorted(rows)

    for x, y in source:
        pivot = bisect_left(ys, y)
        best = math.inf
        # Walk away from y on each side. The vertical distance alone
        # rules out this row and all later rows in the same direction.
        for indices in (range(pivot, len(ys)), range(pivot - 1, -1, -1)):
            for i in indices:
                dy2 = (ys[i] - y) ** 2
                if dy2 >= best:
                    break
                xs = rows[ys[i]]
                # Only the immediate neighbours of x can win on this row.
                j = bisect_left(xs, x)
                if j < len(xs):
                    best = min(best, dy2 + (xs[j] - x) ** 2)
                if j:
                    best = min(best, dy2 + (xs[j - 1] - x) ** 2)
        yield best


def score(reference: Image.Image, projected: Image.Image, mm_per_pixel: float) -> Score:
    """Compare binary L masks. Measure both directions to catch missing and extra tissue."""
    if not math.isfinite(mm_per_pixel) or mm_per_pixel <= 0:
        raise ValueError("a positive finite pixel scale is required")
    if reference.size != projected.size:
        raise ValueError("use the same grid for both masks")
    for mask in (reference, projected):
        if mask.mode != "L" or not mask.getbbox() or any(mask.histogram()[1:255]):
            raise ValueError("expected a non-empty binary L mask (0 or 255)")
    both = ImageChops.darker(reference, projected).histogram()[255]
    either = ImageChops.lighter(reference, projected).histogram()[255]
    a, b = _edge(reference), _edge(projected)
    gaps = sorted(
        math.sqrt(distance) * mm_per_pixel
        for source, target in ((a, b), (b, a))
        for distance in _squared_gaps(source, target)
    )
    return Score(both / either, math.fsum(gaps) / len(gaps), gaps[math.ceil(0.95 * len(gaps)) - 1], gaps[-1])


def project_mesh(vertices_mm, faces, *, size, origin, mm_per_pixel):
    """Rasterise three orthographic views on the same calibrated pixel grid.

    Vertices are (right, up, depth) in mm. The model origin lands on the
    given pixel centre. Reject cropping instead of hiding a fitting error.
    """
    if not math.isfinite(mm_per_pixel) or mm_per_pixel <= 0:
        raise ValueError("a positive finite pixel scale is required")
    width, height = size
    cx, cy = origin
    # Orthographic projection of the same pose reverses horizontal
    # coordinates about cx. Only an integer 2*cx maps centres to centres.
    twice_cx = round(2 * cx)
    reflect = twice_cx == 2 * cx
    points = {"front": [], "side": []}
    if not reflect:
        points["back"] = []
    for vertex in vertices_mm:
        x, y, z = map(float, vertex)
        if not all(map(math.isfinite, (x, y, z))):
            raise ValueError("non-finite vertex")
        v = round(cy - y / mm_per_pixel)
        front = round(cx + x / mm_per_pixel)
        side = round(cx + z / mm_per_pixel)
        back = twice_cx - front if reflect else round(cx - x / mm_per_pixel)
        if not (0 <= front < width and 0 <= v < height):
            raise ValueError("mesh outside front grid")
        if not 0 <= side < width:
            raise ValueError("mesh outside side grid")
        if not 0 <= back < width:
            raise ValueError("mesh outside back grid")
        points["front"].append((front, v))
        points["side"].append((side, v))
        if not reflect:
            points["back"].append((back, v))

    triangles = []
    count = len(points["front"])
    for face in faces:
        try:
            i, j, k = map(index, face)
        except TypeError as exc:
            raise ValueError("expected integer vertex indices") from exc
        if not (0 <= i < count and 0 <= j < count and 0 <= k < count) or len({i, j, k}) != 3:
            raise ValueError("expected three distinct vertex indices")
        triangles.append((i, j, k))

    masks = {}
    for name, xy in points.items():
        mask = Image.new("L", size)
        draw = ImageDraw.Draw(mask)
        for i, j, k in triangles:
            # Give Pillow a stable edge order even when a face is reversed.
            a, b, c = sorted((xy[i], xy[j], xy[k]))
            # Edge-on faces have no area. A silhouette needs the union of
            # the remaining triangles regardless of depth or winding.
            if (b[0] - a[0]) * (c[1] - a[1]) != (c[0] - a[0]) * (b[1] - a[1]):
                draw.polygon((a, b, c), fill=255)
        if not mask.getbbox():
            raise ValueError(f"empty {name} projection")
        masks[name] = mask
    if reflect:
        # Rasterise only once so tie-breaking on sloping edges agrees.
        # Mirror gives width - 1 - u. Shift to 2*cx - u, padding with
        # zeroes. The bounds check above ensures no foreground is lost.
        rear = ImageOps.mirror(masks["front"])
        left = width - 1 - twice_cx
        masks["back"] = rear.crop((left, 0, left + width, height)) if left else rear
    return masks


def synthetic_mesh(*, depth_error_mm=0):
    """The six boxes as indexed triangles in mm, with shared corners per box."""
    vertices, faces = [], []
    for lo, hi in _boxes(depth_error_mm / 10):
        base = len(vertices)
        for x, y, z in product(*zip(lo, hi, strict=True)):
            vertices.append((10 * x, 10 * y, 10 * z))
        for quad in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)):
            a, b, c, d = (base + i for i in quad)
            faces.extend(((a, b, c), (a, c, d)))
    return vertices, faces


def _boxes(depth_error):
    # Each pair gives opposite corners (x, height, depth). One arm is raised.
    return [
        ((-9, 145, -10), (9, 170, 10)),
        ((-18, 78, -12), (18, 144, 12 + depth_error)),
        ((-26, 85, -4), (-19, 144, 4)),
        ((19, 130, -4), (40, 144, 4)),
        ((-16, 0, -7), (-2, 77, 7)),
        ((2, 0, -7), (16, 77, 7)),
    ]


def synthetic_view(view: str, *, depth_error: int = 0) -> Image.Image:
    """Orthographic projection of a toy body made of boxes. Units are 10 mm."""
    axes = {"front": (0, 1), "side": (2, 1), "back": (0, -1)}
    axis, sign = axes[view]
    mask = Image.new("L", (101, 181))
    draw = ImageDraw.Draw(mask)
    for lo, hi in _boxes(depth_error):
        left, right = sorted((50 + sign * lo[axis], 50 + sign * hi[axis]))
        top, bottom = 175 - hi[1], 175 - lo[1]
        draw.polygon([(left, top), (right, top), (right, bottom)], fill=255)
        draw.polygon([(left, top), (right, bottom), (left, bottom)], fill=255)
    return mask


if __name__ == "__main__":
    views = project_mesh(*synthetic_mesh(depth_error_mm=30), size=(101, 181), origin=(50, 175), mm_per_pixel=10)
    for name, mask in views.items():
        print(name, score(synthetic_view(name), mask, 10))
