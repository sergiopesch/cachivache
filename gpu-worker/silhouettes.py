"""Offline three-view geometry check. Both masks must use the same camera and pixel grid."""

import math
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps


@dataclass(frozen=True)
class Score:
    iou: float
    mean_mm: float
    p95_mm: float
    max_mm: float


def _edge(mask):
    # Pad so that foreground touching the frame still has an outer edge.
    eroded = ImageOps.expand(mask, 1).filter(ImageFilter.MinFilter(3))
    inner = eroded.crop((1, 1, mask.width + 1, mask.height + 1))
    outline = ImageChops.subtract(mask, inner)
    return [(i % mask.width, i // mask.width) for i, v in enumerate(outline.get_flattened_data()) if v]


def score(reference: Image.Image, projected: Image.Image, mm_per_pixel: float) -> Score:
    """Compare small binary L masks. Measure both directions to catch missing and extra tissue."""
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
        math.sqrt(min((x - u) ** 2 + (y - v) ** 2 for u, v in target)) * mm_per_pixel
        for source, target in ((a, b), (b, a))
        for x, y in source
    )
    return Score(both / either, math.fsum(gaps) / len(gaps), gaps[math.ceil(0.95 * len(gaps)) - 1], gaps[-1])


def synthetic_view(view: str, *, depth_error: int = 0) -> Image.Image:
    """Orthographic projection of a toy body made of boxes. Units are 10 mm."""
    axes = {"front": (0, 1), "side": (2, 1), "back": (0, -1)}
    axis, sign = axes[view]
    # Each pair gives opposite corners (x, height, depth). One arm is raised.
    boxes = [
        ((-9, 145, -10), (9, 170, 10)),
        ((-18, 78, -12), (18, 144, 12 + depth_error)),
        ((-26, 85, -4), (-19, 144, 4)),
        ((19, 130, -4), (40, 144, 4)),
        ((-16, 0, -7), (-2, 77, 7)),
        ((2, 0, -7), (16, 77, 7)),
    ]
    mask = Image.new("L", (101, 181))
    draw = ImageDraw.Draw(mask)
    for lo, hi in boxes:
        left, right = sorted((50 + sign * lo[axis], 50 + sign * hi[axis]))
        top, bottom = 175 - hi[1], 175 - lo[1]
        draw.polygon([(left, top), (right, top), (right, bottom)], fill=255)
        draw.polygon([(left, top), (right, bottom), (left, bottom)], fill=255)
    return mask


if __name__ == "__main__":
    for name in ("front", "side", "back"):
        print(name, score(synthetic_view(name), synthetic_view(name, depth_error=3), 10))
