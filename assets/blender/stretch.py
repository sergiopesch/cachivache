"""Calibrate a per-triangle stretch map on synthetic shirts. See README.md."""

import statistics
import sys
from pathlib import Path
from time import perf_counter

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shirt import BODY_CHEST, SIZES, shirt  # noqa: E402


def stretches(rest, posed):
    """Largest and smallest length ratios per matching pair of 3D triangles."""
    if rest.shape != posed.shape or rest.ndim != 3 or rest.shape[1:] != (3, 3):
        raise ValueError("expected matching batches of triangles in XYZ")

    def edges(triangles):
        matrix = (triangles[:, 1:] - triangles[:, :1]).transpose(0, 2, 1)
        if not np.isfinite(matrix).all() or (np.linalg.matrix_rank(matrix) < 2).any():
            raise ValueError("non-finite or collapsed triangle")
        return matrix

    # Express the two rest edges in an orthonormal frame in their plane.
    # The map to the new edges can bend out of that plane without stretching.
    local = np.linalg.qr(edges(rest), mode="r")
    gradient = edges(posed) @ np.linalg.inv(local)
    return np.linalg.svd(gradient, compute_uv=False)


def torso(size):
    """Impose a chest circumference floor, tapering to zero displacement at the hem."""
    mesh, ring = shirt(size)
    try:
        vertices = np.array([tuple(v.co) for v in mesh.vertices])
        faces = np.array([tuple(t.vertices) for t in mesh.loop_triangles])
    finally:
        bpy.data.meshes.remove(mesh)
    z = vertices[:, 2]
    chest = z[ring[0]]
    # Only measure the straight torso from hem to chest. Keep the top
    # strip at constant scale so its circumferential ratio is known.
    # The sleeve tips also dip below the chest, outside the side seams.
    inside = (z <= chest) & (np.abs(vertices[:, 0]) <= np.abs(vertices[ring, 0]).max())
    faces = faces[inside[faces].all(axis=1)]
    strip = z[inside & (z < chest)].max()
    posed = vertices.copy()
    chest_edges = vertices[ring] - vertices[ring[1:] + ring[:1]]
    girth = np.linalg.norm(chest_edges, axis=1).sum()
    expansion = max(0, BODY_CHEST / girth - 1)
    posed[:, :2] *= 1 + expansion * np.minimum(z[:, None] / strip, 1)
    return vertices[faces], posed[faces], (z[faces] >= strip).all(axis=1)


def check():
    # Two triangles share an edge. Fold one through 90 degrees and translate both.
    rest = np.array([[[0.0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0.0, 0, 0], [1, 0, 0], [0, -1, 0]]])
    folded = rest.copy()
    folded[1, 2] = [0, 0, 1]
    np.testing.assert_allclose(stretches(rest, folded + 3), 1)
    # Unit shear has principal stretches phi and 1/phi, despite unchanged area.
    sheared = rest.copy()
    sheared[0, 2, 0] = 1
    phi = (1 + 5**0.5) / 2
    np.testing.assert_allclose(stretches(rest, sheared), [[phi, 1 / phi], [1, 1]])
    # Change the reference corner, reversing the winding of both triangles.
    order = [1, 0, 2]
    np.testing.assert_allclose(stretches(rest[:, order], sheared[:, order]), [[phi, 1 / phi], [1, 1]])
    for bad in (rest * 0, np.full_like(rest, np.nan)):
        with np.testing.assert_raises(ValueError):
            stretches(rest, bad)
        with np.testing.assert_raises(ValueError):
            stretches(bad, rest)


def main():
    check()
    for size in ("M", "L"):
        rest, posed, band = torso(size)
        assert len(rest) == 2016 and band.sum() == 96
        timings = []
        for _ in range(20):
            start = perf_counter()
            ratios = stretches(rest, posed)
            timings.append((perf_counter() - start) * 1000)
        expected = max(BODY_CHEST / SIZES[size], 1)
        np.testing.assert_allclose(ratios[band, 0], expected)
        np.testing.assert_allclose(ratios[band, 1], 1)
        if size == "L":
            np.testing.assert_allclose(ratios, 1)
        print(
            f"{size} chest extension {100 * (ratios[band, 0].mean() - 1):.3f}%, "
            f"torso map median {statistics.median(timings):.2f} ms, p95 {sorted(timings)[18]:.2f} ms"
        )


if __name__ == "__main__":
    main()
