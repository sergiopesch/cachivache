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
