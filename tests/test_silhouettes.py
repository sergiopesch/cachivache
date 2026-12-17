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


def _outline(geometry, mask):
    return geometry._edge(geometry._pack(mask), geometry._stride(mask.width))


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
        first, second = _outline(geometry, left), _outline(geometry, right)
        source, target = geometry._points(first, a.size), geometry._points(second, a.size)
        expected = [min((x - u) ** 2 + (y - v) ** 2 for u, v in target) for x, y in source]
        assert list(geometry._squared_gaps(source, target)) == expected
        assert sorted(geometry._gaps(first, second, a.size)) == sorted(expected)


@pytest.mark.parametrize("width", [8, 9, 10, 11])
def test_short_and_long_matches_share_targets_without_wrapping_rows(geometry, width):
    a = Image.new("L", (width, 3))
    for point in [(3, 0), (3, 1), (width - 1, 1)]:
        a.putpixel(point, 255)
    b = Image.new("L", a.size)
    b.putpixel((0, 0), 255)
    b.putpixel((0, 2), 255)
    # One match at radius three, one tie just outside and one at the far border.
    gaps = geometry._gaps(_outline(geometry, a), _outline(geometry, b), a.size)
    assert sorted(gaps) == [9, 10, (width - 1) ** 2 + 1]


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
        assert geometry._points(_outline(geometry, mask), size) == expected


def test_indexed_mesh_matches_independent_box_masks(geometry):
    vertices, faces = geometry.synthetic_mesh(depth_error_mm=30)
    masks = geometry.project_mesh(vertices, faces, size=(101, 181), origin=(50, 175), mm_per_pixel=10)
    assert set(masks) == {"front", "side", "back"}
    for view, projected in masks.items():
        assert projected == geometry.synthetic_view(view, depth_error=3)
        result = geometry.score(geometry.synthetic_view(view), projected, 10)
        assert result.max_mm == (30 if view == "side" else 0)


def test_mesh_uses_shared_origin_scale_and_triangle_interior(geometry):
    # This face slopes in all three axes. Its bounding box includes empty space.
    vertices = [(-20, 0, -10), (40, 0, 30), (0, 60, 0)]
    grid = dict(size=(16, 12), origin=(7, 8), mm_per_pixel=10)
    masks = geometry.project_mesh(vertices, [(0, 1, 2)], **grid)
    assert masks["front"].getbbox() == (5, 2, 12, 9)
    assert masks["side"].getbbox() == (6, 2, 11, 9)
    assert masks["back"].getbbox() == (3, 2, 10, 9)
    assert masks["front"].getpixel((10, 2)) == 0
    assert masks["front"].getpixel((7, 6)) == 255
    # Winding and an overlapping face cannot cancel coverage.
    assert masks == geometry.project_mesh(vertices, [(2, 1, 0), (0, 1, 2)], **grid)


def test_mesh_rejects_broken_topology_empty_views_and_clipping(geometry):
    vertices = [(0, 0, 0), (1, 0, 1), (0, 1, 0)]
    grid = dict(size=(5, 5), origin=(2, 2), mm_per_pixel=1)
    for faces in ([], [(-1, 0, 1)], [(0, 1, 3)], [(0, 1, 1)], [(0, 1, 1.5)]):
        with pytest.raises(ValueError):
            geometry.project_mesh(vertices, faces, **grid)
    for last in ((0, 0, 1), (0, 3, 0), (3, 0, 0), (0, 1, -3), (float("nan"), 1, 0)):
        with pytest.raises(ValueError):
            geometry.project_mesh([*vertices[:2], last], [(0, 1, 2)], **grid)


def test_sloping_edge_rasterisation_is_independent_of_face_order(geometry):
    from itertools import permutations

    # Pillow can round an edge differently when its endpoints are reversed.
    points = [(-15, -12, -16), (9, -7, 18), (20, 18, -18)]
    grid = dict(size=(45, 45), origin=(22, 22), mm_per_pixel=1)
    expected = geometry.project_mesh(points, [(0, 1, 2)], **grid)
    for order in permutations(points):
        assert geometry.project_mesh(order, [(0, 1, 2)], **grid) == expected


@pytest.mark.parametrize("scale", [0, -1, float("inf"), float("nan")])
def test_mesh_rejects_invalid_grid_scale(geometry, scale):
    with pytest.raises(ValueError, match="pixel scale"):
        geometry.project_mesh(*geometry.synthetic_mesh(), size=(101, 181), origin=(50, 175), mm_per_pixel=scale)


@pytest.mark.parametrize("width,cx", [(45, 22), (44, 21.5), (52, 22), (52, 29.5)])
def test_back_outline_reflects_about_the_calibrated_origin(geometry, width, cx):
    # Independent polygons disagree on this sloping edge. At half-pixel
    # origins even the rounded vertex coordinates can disagree.
    vertices = [(0, 12, -19), (-20, 20, 2), (12, 14, 20)]
    views = geometry.project_mesh(vertices, [(0, 1, 2)], size=(width, 45), origin=(cx, 22), mm_per_pixel=1)
    expected = {(int(2 * cx) - x, y) for x in range(width) for y in range(45) if views["front"].getpixel((x, y))}
    assert expected == {(x, y) for x in range(width) for y in range(45) if views["back"].getpixel((x, y))}


def test_back_still_checks_clipping_when_front_and_side_fit(geometry):
    vertices = [(0, 0, 0), (5, 0, 1), (0, 1, 0)]
    with pytest.raises(ValueError, match="outside back"):
        geometry.project_mesh(vertices, [(0, 1, 2)], size=(10, 5), origin=(3.5, 2), mm_per_pixel=1)


def test_subpixel_origin_uses_the_back_cameras_own_rounding(geometry):
    # At cx=5.25, reflecting a pixel centre lands between pixels.
    vertices = [(0.3, 0, 0), (2.3, 0, 2), (0.3, 2, 0)]
    views = geometry.project_mesh(vertices, [(0, 1, 2)], size=(12, 6), origin=(5.25, 4), mm_per_pixel=1)
    assert views["front"].getbbox() == (6, 2, 9, 5)
    assert views["back"].getbbox() == (3, 2, 6, 5)
