"""Hands-free capture (ADR 0004 step B): the auto shutter decides from local
pose-check results alone. Offline: synthetic Looks on a fake clock."""

import time

import pytest

from freefall.server.cards import camera_card
from freefall.studio.capture import COUNTDOWN_S, HINTS, HOLD_S, Look, Shutter

STEP = 1 / 15  # preview at 15 fps


def good(t, pose="front", **kw):
    return Look(t=t, person=True, pose=pose, framed=True, x=0.5, y=0.5, **kw)


def run(sh, pose, t0, seconds, **kw):
    """Feed good looks for ``seconds``; return (views, shots, end time)."""
    views, shots, t = [], [], t0
    while t < t0 + seconds:
        v, s = sh.see(good(t, pose, **kw))
        views.append(v)
        if s:
            shots.append(s)
        t += STEP
    return views, shots, t


def test_three_good_poses_give_three_saved_shots_in_order():
    sh = Shutter(armed=True)
    t, shots = 0.0, []
    for pose in ("front", "side", "back"):
        _, s, t = run(sh, pose, t, HOLD_S + COUNTDOWN_S + 0.2)
        shots += s
    assert [s.pose for s in shots] == ["front", "side", "back"]
    assert all(s.save for s in shots)
    assert sh.done and sh.view.phase == "done"


def test_one_shot_per_pose_however_long_he_stands_there():
    sh = Shutter(armed=True)
    _, shots, _ = run(sh, "front", 0.0, 20)
    assert [s.pose for s in shots] == ["front"]
    assert sh.view.pose == "side" and sh.view.hint == HINTS["side"]


def test_countdown_is_visible_and_counts_down_in_whole_seconds():
    sh = Shutter(armed=True)
    views, _, _ = run(sh, "front", 0.0, HOLD_S + COUNTDOWN_S - 0.05)
    counts = [v.countdown for v in views if v.phase == "countdown"]
    assert counts[0] == 3 and counts[-1] == 1
    assert counts == sorted(counts, reverse=True)
    assert views[0].phase == "steady"


def test_dry_run_reaches_every_shot_and_saves_nothing():
    sh = Shutter(armed=False)
    t, shots = 0.0, []
    for pose in ("front", "side", "back"):
        _, s, t = run(sh, pose, t, HOLD_S + COUNTDOWN_S + 0.2)
        shots += s
    assert len(shots) == 3 and not any(s.save for s in shots)
    assert camera_card(sh.view)["title"] == "Dry run: no photo saved"


@pytest.mark.parametrize(
    "look,hint",
    [
        (Look(t=1, person=False), "nobody"),
        (Look(t=1, person=True, pose="front", framed=False), "frame"),
        (Look(t=1, person=True, pose="side", framed=True), "front"),
        (Look(t=1, person=True, pose=None, framed=True), "front"),
        (Look(t=1, person=True, pose="front", framed=True, light=0.05), "light"),
        (Look(t=1, person=True, pose="front", framed=True, light=0.99), "light"),
        (Look(t=1, person=True, pose="front", framed=True, sharp=0.1), "blur"),
    ],
)
def test_each_failed_check_waits_with_its_own_hint(look, hint):
    sh = Shutter(armed=True)
    v, s = sh.see(look)
    assert s is None and v.phase == "waiting" and v.hint == HINTS[hint]


def test_moving_during_the_countdown_starts_over():
    sh = Shutter(armed=True)
    _, _, t = run(sh, "front", 0.0, HOLD_S + 1.5)
    assert sh.view.phase == "countdown"
    v, s = sh.see(Look(t=t, person=True, pose="front", framed=True, x=0.6, y=0.5))
    assert s is None and v.phase == "waiting" and v.hint == HINTS["still"]
    views, shots, _ = run(sh, "front", t + STEP, HOLD_S + 1.0)
    assert not shots and views[0].phase == "steady"


def test_turning_away_during_the_countdown_never_shoots():
    sh = Shutter(armed=True)
    _, _, t = run(sh, "front", 0.0, HOLD_S + 2.5)
    _, shots, _ = run(sh, "side", t, 10)
    assert not shots


def test_stop_during_the_countdown_disarms_for_good():
    sh = Shutter(armed=True)
    _, _, t = run(sh, "front", 0.0, HOLD_S + 2.0)
    assert sh.view.phase == "countdown"
    v = sh.stop()
    assert v.phase == "stopped" and not sh.armed
    _, shots, _ = run(sh, "front", t, 20)
    assert not shots and sh.shots == {}
    assert sh.again().phase == "stopped"
    assert camera_card(sh.view)["title"] == "Capture stopped"


def test_again_retakes_the_last_pose():
    sh = Shutter(armed=True)
    _, first, t = run(sh, "front", 0.0, HOLD_S + COUNTDOWN_S + 0.2)
    assert sh.view.pose == "side"
    v = sh.again()
    assert v.pose == "front" and "front" not in sh.shots
    _, retake, _ = run(sh, "front", t, HOLD_S + COUNTDOWN_S + 0.2)
    assert [s.pose for s in retake] == ["front"] and retake[0].t > first[0].t


def test_again_after_the_last_pose_retakes_the_back():
    sh = Shutter(armed=True)
    t = 0.0
    for pose in ("front", "side", "back"):
        _, _, t = run(sh, pose, t, HOLD_S + COUNTDOWN_S + 0.2)
    assert sh.done
    assert sh.again().pose == "back" and not sh.done
    _, s, _ = run(sh, "back", t, HOLD_S + COUNTDOWN_S + 0.2)
    assert [x.pose for x in s] == ["back"] and sh.done


def test_only_known_poses():
    with pytest.raises(ValueError):
        Shutter(armed=True, poses=("front", "upside-down"))
    with pytest.raises(ValueError):
        Shutter(armed=True, poses=())


def test_camera_card_is_private_data_with_no_pixels():
    sh = Shutter(armed=True)
    run(sh, "front", 0.0, HOLD_S + 1.0)
    card = camera_card(sh.view, cid="c_cam")
    assert card["kind"] == "camera" and card["private"] is True
    assert card["title"] == "Front · 1 of 3"
    assert card["data"] == {
        "phase": "countdown",
        "pose": "front",
        "step": 1,
        "of": 3,
        "hint": "",
        "countdown": 3,
        "saving": True,
        "text": "3",
    }
    assert all(isinstance(v, (str, int, bool, type(None))) for v in card["data"].values())


def test_a_frame_decision_is_cheap():
    """The shutter runs on every preview frame: it must cost microseconds."""
    sh = Shutter(armed=False, hold=1e9)
    looks = [good(i * STEP) for i in range(2000)]
    t0 = time.perf_counter()
    for lk in looks:
        sh.see(lk)
    per = (time.perf_counter() - t0) / len(looks)
    assert per < 200e-6


@pytest.mark.parametrize("field", ["t", "x", "y", "sharp", "light"])
def test_a_non_finite_measurement_never_shoots_and_starts_over(field):
    sh = Shutter(armed=True)
    _, _, t = run(sh, "front", 0.0, HOLD_S + 2.5)
    assert sh.view.phase == "countdown"
    kw = {"t": t, "person": True, "pose": "front", "framed": True, "x": 0.5, "y": 0.5}
    kw[field] = float("nan")
    v, s = sh.see(Look(**kw))
    assert s is None and v.phase == "waiting"
    v, s = sh.see(good(t + STEP))
    assert s is None and v.phase == "steady"


def test_a_lone_nan_time_cannot_skip_hold_and_countdown():
    sh = Shutter(armed=True)
    for _ in range(5):
        _, s = sh.see(Look(float("nan"), True, "front", True))
        assert s is None


def test_a_preview_stall_restarts_the_hold_and_the_countdown():
    sh = Shutter(armed=True)
    assert sh.see(good(0.0))[1] is None
    assert sh.see(good(0.5))[1] is None
    v, s = sh.see(good(25.0))
    assert s is None and v.phase == "steady"
    views, shots, _ = run(sh, "front", 25.0 + STEP, HOLD_S + COUNTDOWN_S + 0.2)
    counts = [x.countdown for x in views if x.phase == "countdown"]
    assert counts[0] == 3 and counts[-1] == 1 and len(shots) == 1


def test_time_going_backwards_starts_over():
    sh = Shutter(armed=True)
    _, _, t = run(sh, "front", 10.0, HOLD_S + 2.5)
    v, s = sh.see(good(1.0))
    assert s is None and v.phase == "steady"


def test_a_hint_that_flips_between_frames_is_not_shown_until_it_stays():
    """ThinkPad, 18 Dec: with nobody posing, "Step into view" and "Step back"
    swapped 22 times in 8 s. The card keeps its hint until another one has
    been due for HINT_HOLD_S; the first frame's hint shows at once."""
    from freefall.studio.capture import HINT_HOLD_S

    sh = Shutter(armed=False)
    nobody = dict(person=False)
    edge = dict(person=True, pose="front", framed=False)
    v, _ = sh.see(Look(0.0, **nobody))
    assert v.hint == HINTS["nobody"]  # at once, not the pose's own hint first
    shown = []
    for i in range(1, 41):  # 2 s of looks that disagree every frame, ending on "nobody"
        v, s = sh.see(Look(i * 0.05, **(edge if i % 2 else nobody)))
        assert s is None and v.phase == "waiting"
        shown.append(v.hint)
    assert set(shown) == {HINTS["nobody"]}
    start, t = 2.05, 2.05
    while t - start < HINT_HOLD_S - 0.01:
        v, _ = sh.see(Look(t, **edge))
        assert v.hint == HINTS["nobody"], t
        t = round(t + 0.05, 2)
    v, _ = sh.see(Look(t, **edge))
    assert v.hint == HINTS["frame"]  # it stayed: now it is shown


def test_holding_a_hint_never_delays_the_shutter():
    sh = Shutter(armed=False, hold=0.2, countdown=0.3)
    sh.see(Look(0.0, person=False))
    good = dict(person=True, pose="front", framed=True, x=0.5, y=0.5)
    phases = [sh.see(Look(0.1 + i * 0.05, **good))[0].phase for i in range(12)]
    assert phases[0] == "steady" and "countdown" in phases and sh.shots  # no wait for the old hint to expire


def test_a_retake_or_a_stalled_preview_starts_the_hint_afresh():
    """Codex review on #622: what was pending before a retake must not
    decide the text after it, and a gap in the preview is not hold time."""
    edge = dict(person=True, pose="front", framed=False)

    def after_retake(before):
        sh = Shutter(armed=False)
        sh.see(Look(0.0, person=False))
        for t in before:
            sh.see(Look(t, **edge))
        assert sh.again().hint == HINTS["front"]
        return [sh.see(Look(t, **edge))[0].hint for t in (0.82, 0.87)]

    assert after_retake((0.10, 0.45, 0.78)) == after_retake(()) == [HINTS["frame"]] * 2

    sh = Shutter(armed=False)
    sh.see(Look(0.0, person=False))
    sh.see(Look(0.1, **edge))  # pending since 0.1
    v, _ = sh.see(Look(5.0, person=False))  # the preview stalled for seconds
    assert v.hint == HINTS["nobody"]
    v, _ = sh.see(Look(5.05, **edge))
    assert v.hint == HINTS["nobody"]  # the stall did not count as "stayed"


def test_a_full_width_outline_is_the_front_or_back_that_was_asked_for_never_the_side():
    wide = dict(person=True, pose="facing", framed=True, x=0.5, y=0.5)
    for pose in ("front", "back"):
        sh = Shutter(armed=False, poses=(pose,), hold=0.1, countdown=0.2)
        shots = [s for i in range(10) if (s := sh.see(Look(i * 0.05, **wide))[1])]
        assert [s.pose for s in shots] == [pose]
    sh = Shutter(armed=False, poses=("side",), hold=0.1, countdown=0.2)
    assert all(sh.see(Look(i * 0.05, **wide)) == (sh.view, None) for i in range(10))
    assert sh.view.hint == HINTS["side"] and not sh.shots
