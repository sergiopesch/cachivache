"""Synthetic post-conversion landmarks, no model or personal measurements."""

from math import dist
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")


@pytest.fixture
def calibrate(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gpu-worker"))
    import rig_alignment

    return rig_alignment.calibrate


REST = {
    "left": (-200, 1400, 0),
    "right": (200, 1400, 0),
    "sternum": (0, 1350, 100),
    "pelvis": (0, 900, 0),
}


def placed(pose):
    # A known quarter turn, unit-preserving, with a different world origin.
    return {key: (z + 300, y - 900, 100 - x) for key, (x, y, z) in reversed(pose.items())}


def test_reference_placement_transfers_to_a_new_pose_and_exposes_drift(calibrate):
    placement = calibrate(REST, placed(REST))
    moved = REST | {"left": (-180, 1425, 35)}
    target = placed(moved)
    exact = dict.fromkeys(REST, 0)
    assert placement.gaps_mm(moved, target) == pytest.approx(exact, abs=1e-8)
    # Fitting again here would erase a whole-body slip during the walk.
    shifted = {key: (x + 3, y, z - 4) for key, (x, y, z) in target.items()}
    assert placement.gaps_mm(moved, shifted) == pytest.approx(dict.fromkeys(REST, 5))
    target["left"] = placed(REST)["left"]
    expected = exact | {"left": dist(moved["left"], REST["left"])}
    assert placement.gaps_mm(moved, target) == pytest.approx(expected, abs=1e-8)


def test_scale_error_remains_visible_even_in_the_reference_pose(calibrate):
    larger = {name: np.array(point) * 1.1 for name, point in REST.items()}
    placement = calibrate(REST, larger)
    centre = np.mean(list(REST.values()), axis=0)
    expected = {name: 0.1 * np.linalg.norm(point - centre) for name, point in REST.items()}
    assert placement.gaps_mm(REST, larger) == pytest.approx(expected)


def test_reflected_or_ambiguous_reference_is_rejected(calibrate):
    swapped = REST | {"left": REST["right"], "right": REST["left"]}
    with pytest.raises(ValueError, match="mirrored"):
        calibrate(REST, swapped)
    flat = REST | {"sternum": (0, 1350, 0)}
    with pytest.raises(ValueError, match="coplanar"):
        calibrate(flat, placed(REST))
    with pytest.raises(ValueError, match="four"):
        calibrate({}, {})


@pytest.mark.parametrize("point", [(0, 1), (0, 2, np.nan), (np.inf, 0, 1)])
def test_invalid_coordinates_are_rejected_at_both_steps(calibrate, point):
    bad = REST | {"left": point}
    with pytest.raises(ValueError):
        calibrate(bad, REST)
    with pytest.raises(ValueError):
        calibrate(REST, REST).gaps_mm(REST, bad)


def test_landmarks_cannot_disappear_between_frames(calibrate):
    partial = REST.copy()
    del partial["left"]
    with pytest.raises(ValueError, match="same named"):
        calibrate(REST, partial)
    with pytest.raises(ValueError, match="same named"):
        calibrate(REST, REST).gaps_mm(partial, partial)
