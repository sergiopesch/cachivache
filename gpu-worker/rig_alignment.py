"""Measure an avatar against its collider after rig conversion. Synthetic spike only."""

from dataclasses import dataclass, field

import numpy as np


def _points(landmarks, names):
    if set(landmarks) != set(names):
        raise ValueError("expected the same named landmarks in every pose")
    xyz = np.asarray([landmarks[name] for name in names], dtype=float)
    if xyz.shape != (len(names), 3) or not np.isfinite(xyz).all():
        raise ValueError("expected finite 3D positions in millimetres")
    return xyz


@dataclass(frozen=True, eq=False)
class Placement:
    """One fixed transform from avatar coordinates to collider coordinates."""

    names: tuple[str, ...]
    rotation: np.ndarray = field(repr=False)
    offset_mm: np.ndarray = field(repr=False)

    def gaps_mm(self, avatar, collider) -> dict[str, float]:
        """Compare a new pose without fitting again or changing either rig."""
        source = _points(avatar, self.names)
        target = _points(collider, self.names)
        residual = source @ self.rotation + self.offset_mm - target
        distances = np.linalg.norm(residual, axis=1)
        return dict(zip(self.names, map(float, distances), strict=True))


def calibrate(avatar, collider) -> Placement:
    """Fit one rigid placement to corresponding landmarks in a common rest pose.

    Both inputs map names to (x, y, z) in mm. Require depth as well as
    height and width so a reflected reference cannot pass as a rotation.
    """
    names = tuple(sorted(avatar))
    if len(names) < 4:
        raise ValueError("need at least four landmarks")
    source = _points(avatar, names)
    target = _points(collider, names)
    centre, origin = source.mean(axis=0), target.mean(axis=0)
    # Kabsch with row vectors. Never absorb scale or a change of handedness.
    covariance = (source - centre).T @ (target - origin)
    u, singular, vt = np.linalg.svd(covariance)
    if singular[-1] <= singular[0] * 3 * np.finfo(float).eps:
        raise ValueError("need non-coplanar landmarks")
    rotation = u @ vt
    if np.linalg.det(rotation) < 0:
        raise ValueError("mirrored reference, check axes and landmark pairs")
    offset = origin - centre @ rotation
    rotation.setflags(write=False)
    offset.setflags(write=False)
    return Placement(names, rotation, offset)
