"""Hands-free three-pose capture (ADR 0004 step B): the auto shutter.

Sergio never touches the computer or the phone. He says "take my picture",
the camera card shows which pose is next, and the shutter fires by itself when
the local checks see him in that pose, fully framed, sharp, lit and still,
after a short visible countdown. "Again" retakes the last pose; Stop disarms.

This module is the decision logic only: no camera, no model, no pixels. A
local pose check turns each preview frame into a ``Look``; ``Shutter.see``
turns looks into what the camera card shows and, at most once per pose, a
``Shot``. A shot only says *save this frame* when the shutter was armed, which
the caller does only after the safety gate's live-mode decision; in dry run
every pose still runs to the shot so the flow can be tested, and nothing is
saved.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

POSES = ("front", "side", "back")

# What the camera card says while it waits. Short, shown not spoken.
HINTS = {
    "nobody": "Step into view",
    "frame": "Step back so I can see all of you",
    "front": "Face the camera",
    "side": "Turn to your side",
    "back": "Turn your back to the camera",
    "light": "More light, please",
    "blur": "Hold still",
    "still": "Hold still",
}

HOLD_S = 0.5  # still and in pose this long before the countdown starts
COUNTDOWN_S = 3.0
MOVE_MAX = 0.03  # body centre drift allowed while still, as a share of frame height
SHARP_MIN = 0.35  # local blur score in [0, 1]
LIGHT_RANGE = (0.18, 0.92)  # mean luma in [0, 1]
HINT_HOLD_S = 0.7  # a different hint must be due this long before it replaces the one on the card
GAP_MAX = 0.5  # longest gap between preview frames before hold and countdown start over


@dataclass(frozen=True)
class Look:
    """What the local pose check saw in one preview frame (normalised, no pixels).

    ``pose`` is the facing the check estimated, or None when unsure. ``framed``
    means head to feet inside the frame with a margin. ``x``/``y`` is the body
    centre as a share of the frame height, used for the stillness test."""

    t: float
    person: bool
    pose: str | None = None
    framed: bool = False
    x: float = 0.0
    y: float = 0.0
    sharp: float = 1.0
    light: float = 0.5
    aspect: float = 0.0  # body box width / height, for the log only


@dataclass(frozen=True)
class Shot:
    """The frame of ``look`` is the photo for ``pose``. ``save`` is False in dry run."""

    pose: str
    t: float
    save: bool


@dataclass(frozen=True)
class View:
    """What the camera card shows now."""

    phase: str  # waiting, steady, countdown, done, stopped
    pose: str | None
    step: int  # 1-based pose number
    of: int
    hint: str = ""
    countdown: int = 0  # whole seconds left, shown while phase == countdown
    armed: bool = False


class Shutter:
    """One capture request. Feed it every preview frame's Look, in time order."""

    def __init__(
        self,
        armed: bool,
        poses: tuple[str, ...] = POSES,
        hold: float = HOLD_S,
        countdown: float = COUNTDOWN_S,
    ) -> None:
        if not poses or any(p not in POSES for p in poses):
            raise ValueError("poses must be a non-empty subset of front, side, back")
        self.armed = bool(armed)
        self.poses = tuple(poses)
        self.hold = hold
        self.countdown = countdown
        self.shots: dict[str, Shot] = {}
        self._i = 0
        self._stopped = False
        self._since: float | None = None  # first look of the current still stretch
        self._anchor: tuple[float, float] | None = None
        self._count_from: float | None = None
        self._last_t: float | None = None
        self._next_hint: tuple[str, float] | None = None  # a hint waiting to replace the shown one, and since when
        self._view = self._waiting(None)

    # -- controls -----------------------------------------------------------

    def stop(self) -> View:
        """Disarm for good (the Stop shortcut). No shot is ever produced after this."""
        self._stopped = True
        self.armed = False
        self._reset()
        self._view = View("stopped", None, min(self._i + 1, len(self.poses)), len(self.poses))
        return self._view

    def again(self) -> View:
        """Retake the last pose taken (or restart the current one)."""
        if self._stopped:
            return self._view
        if self._i > 0 and (self._i >= len(self.poses) or self.poses[self._i] not in self.shots):
            self._i -= 1
        self.shots.pop(self.poses[self._i], None)
        self._reset()
        # A retake starts fresh: the next frame's hint shows at once and no
        # hint that was pending before it carries over.
        self._last_t = self._next_hint = None
        self._view = self._waiting(None)
        return self._view

    @property
    def view(self) -> View:
        return self._view

    @property
    def done(self) -> bool:
        return self._i >= len(self.poses)

    # -- frames -------------------------------------------------------------

    def see(self, look: Look) -> tuple[View, Shot | None]:
        if self._stopped or self.done:
            return self._view, None
        if not _finite(look):
            # A broken measurement is never evidence of a pose: start over.
            self._reset()
            self._last_t = self._next_hint = None
            self._view = self._waiting("still")
            return self._view, None
        last, self._last_t = self._last_t, look.t
        if last is not None and not 0 <= look.t - last <= GAP_MAX:
            # Preview stalled or the clock jumped: he may have moved meanwhile,
            # and the countdown he saw did not run. Count from this frame, and
            # the time nobody looked does not count toward a hint's hold.
            self._reset()
            last = self._next_hint = None
        problem = self._problem(look)
        if problem:
            self._reset()
            self._view = self._settled(self._waiting(problem), look.t, first=last is None)
            return self._view, None
        self._next_hint = None
        if self._since is None:
            self._since, self._anchor = look.t, (look.x, look.y)
        if look.t - self._since < self.hold:
            self._view = self._make("steady", hint=HINTS["still"])
            return self._view, None
        if self._count_from is None:
            self._count_from = look.t
        left = self.countdown - (look.t - self._count_from)
        if left > 0:
            self._view = self._make("countdown", countdown=int(-(-left // 1)))
            return self._view, None
        pose = self.poses[self._i]
        shot = Shot(pose, look.t, self.armed)
        self.shots[pose] = shot
        self._i += 1
        self._reset()
        if self.done:
            self._view = View("done", None, len(self.poses), len(self.poses), armed=self.armed)
        else:
            self._view = self._waiting(None)
        return self._view, shot

    # -- helpers ------------------------------------------------------------

    def _problem(self, look: Look) -> str | None:
        want = self.poses[self._i]
        if not look.person:
            return "nobody"
        # Light first: in a dark or blown-out frame the framing and the pose
        # cannot be judged, and "more light" is the only hint that helps.
        if not LIGHT_RANGE[0] <= look.light <= LIGHT_RANGE[1]:
            return "light"
        if not look.framed:
            return "frame"
        # "facing": a full-width outline seen without a face detector. It is
        # the front or the back, whichever was asked for; never the side.
        if look.pose != want and not (look.pose == "facing" and want in ("front", "back")):
            return want
        if look.sharp < SHARP_MIN:
            return "blur"
        if self._anchor is not None:
            ax, ay = self._anchor
            if max(abs(look.x - ax), abs(look.y - ay)) > MOVE_MAX:
                return "still"
        return None

    def _settled(self, view: View, t: float, first: bool = False) -> View:
        """The waiting view to show: a hint that differs from the one on the
        card replaces it only after it has been due for HINT_HOLD_S. At the
        edge of the frame the checks can disagree from one frame to the next
        (seen on the ThinkPad, 18 Dec: "Step into view" and "Step back"
        swapping 22 times in 8 s), and text that flips cannot be read. Only
        the words are held back; what the shutter decides is unchanged. The
        first frame of a stretch, a new pose and a view that was not waiting
        show their hint at once."""
        shown = self._view
        if (
            first
            or shown.phase != "waiting"
            or (shown.pose, shown.step) != (view.pose, view.step)
            or shown.hint == view.hint
        ):
            self._next_hint = None
            return view
        if self._next_hint is None or self._next_hint[0] != view.hint or t < self._next_hint[1]:
            self._next_hint = (view.hint, t)
        if t - self._next_hint[1] >= HINT_HOLD_S:
            self._next_hint = None
            return view
        return shown

    def _reset(self) -> None:
        self._since = self._anchor = self._count_from = None

    def _waiting(self, why: str | None) -> View:
        """``why`` is the check that failed; None asks for the next pose."""
        return self._make("waiting", hint=HINTS[why or self.poses[self._i]])

    def _make(self, phase: str, hint: str = "", countdown: int = 0) -> View:
        return View(
            phase,
            self.poses[self._i] if not self.done else None,
            min(self._i + 1, len(self.poses)),
            len(self.poses),
            hint,
            countdown,
            self.armed,
        )


def _finite(look: Look) -> bool:
    return all(math.isfinite(v) for v in (look.t, look.x, look.y, look.sharp, look.light))
