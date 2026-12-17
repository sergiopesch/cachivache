"""Offline checks for the three-view geometry experiment."""

from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture
def geometry(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gpu-worker"))
    import silhouettes

    return silhouettes


def test_torso_depth_changes_only_the_side_projection(geometry):
    for view in ("front", "side", "back"):
        reference = geometry.synthetic_view(view)
        projected = geometry.synthetic_view(view, depth_error=3)
        result = geometry.score(reference, projected, 10)
        if view == "side":
            assert result.iou == pytest.approx(0.94404232)
            assert result.p95_mm == result.max_mm == 30
        else:
            assert result == geometry.Score(1, 0, 0, 0)
    assert geometry.synthetic_view("front").transpose(Image.Transpose.FLIP_LEFT_RIGHT) == geometry.synthetic_view(
        "back"
    )


def test_edges_include_the_border_and_measure_both_directions(geometry):
    a = Image.new("L", (4, 5))
    a.putpixel((0, 0), 255)
    b = a.copy()
    b.putpixel((3, 4), 255)
    # Two coincident samples and one 3-4-5 triangle at 3 mm per pixel.
    for left, right in ((a, b), (b, a)):
        assert geometry.score(left, right, 3) == geometry.Score(0.5, 5, 15, 15)


@pytest.mark.parametrize("scale", [0, -1, float("inf"), float("nan")])
def test_invalid_scale(geometry, scale):
    mask = Image.new("L", (1, 1), 255)
    with pytest.raises(ValueError):
        geometry.score(mask, mask, scale)


def test_invalid_masks(geometry):
    a = Image.new("L", (2, 2), 255)
    for bad in (a.convert("RGB"), a.resize((1, 1)), Image.new("L", a.size), Image.new("L", a.size, 128)):
        with pytest.raises(ValueError):
            geometry.score(a, bad, 1)


def test_nearest_edges_match_exhaustive_search_with_holes_and_detached_pixels(geometry):
    from PIL import ImageDraw

    a = Image.new("L", (24, 31))
    draw = ImageDraw.Draw(a)
    draw.rectangle((0, 3, 17, 17), fill=255)
    draw.rectangle((4, 6, 10, 14), fill=0)
    a.putpixel((21, 28), 255)
    b = Image.new("L", a.size)
    ImageDraw.Draw(b).polygon([(1, 0), (20, 10), (15, 23)], fill=255)
    b.putpixel((23, 30), 255)
    for left, right in ((a, b), (b, a)):
        source, target = geometry._edge(left), geometry._edge(right)
        expected = [min((x - u) ** 2 + (y - v) ** 2 for u, v in target) for x, y in source]
        assert list(geometry._squared_gaps(source, target)) == expected


@pytest.mark.parametrize("size", [(1, 1), (1, 9), (9, 1), (3, 3), (23, 31)])
def test_outline_matches_binary_erosion_at_edges_holes_and_diagonals(geometry, size):
    from PIL import ImageFilter, ImageOps

    mask = Image.new("L", size, 255)
    for hole in (None, (size[0] // 2, size[1] // 2), (0, 0)):
        if hole is not None:
            mask.putpixel(hole, 0)
        inner = ImageOps.expand(mask, 1).filter(ImageFilter.MinFilter(3))
        expected = [
            (x, y)
            for y in range(mask.height)
            for x in range(mask.width)
            if mask.getpixel((x, y)) and not inner.getpixel((x + 1, y + 1))
        ]
        assert geometry._edge(mask) == expected
