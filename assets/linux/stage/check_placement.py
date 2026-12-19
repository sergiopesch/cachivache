"""Offline examples for ADR 0005. No desktop access or window operations."""

from itertools import product
from random import Random
from typing import NamedTuple


class Rect(NamedTuple):
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h


def fits(box, area, occupied):
    if box.x < area.x or box.y < area.y or box.right > area.right or box.bottom > area.bottom:
        return False
    return all(box.right <= r.x or r.right <= box.x or box.bottom <= r.y or r.bottom <= box.y for r in occupied)


def place(area, occupied, sizes, current=None):
    """One verified work area, positive logical rectangles, exclusions already padded."""
    if current and (current.w, current.h) in sizes and fits(current, area, occupied):
        return current
    for w, h in sizes:
        # The highest, then rightmost fit touches the work area or a blocker
        # on each axis. Include interior gaps rather than testing corners only.
        ys = sorted({area.y, *(r.bottom for r in occupied)})
        xs = sorted({area.right - w, *(r.x - w for r in occupied)}, reverse=True)
        for y, x in product(ys, xs):
            box = Rect(x, y, w, h)
            if fits(box, area, occupied):
                return box
    return None


def check_examples():
    sizes = [(960, 600), (375, 700)]
    area = Rect(0, 32, 1366, 736)
    left = Rect(0, 32, 960, 736)
    narrow = Rect(991, 32, 375, 700)
    assert place(area, [], sizes) == Rect(406, 32, 960, 600)
    assert place(area, [left], sizes) == narrow
    assert place(area, [], sizes, narrow) == narrow  # keep a safe position
    assert place(area, [left, Rect(991, 32, 1, 1)], sizes, narrow) == narrow._replace(y=33)
    assert place(area, [left, Rect(991, 32, 1, 37)], sizes, narrow) is None
    assert place(area, [area], sizes) is None
    assert place(Rect(-1280, 32, 1280, 640), [], sizes) == Rect(-960, 32, 960, 600)
    assert place(Rect(0, 0, 880, 650), [], sizes) is None
    # Only the centre fits, with touching edges allowed.
    bars = [Rect(0, 0, 12, 2), Rect(0, 8, 12, 2), Rect(0, 0, 3, 10), Rect(9, 0, 3, 10)]
    assert place(Rect(0, 0, 12, 10), bars, [(6, 6)]) == Rect(3, 2, 6, 6)


def check_against_every_position():
    rng = Random(709)
    area = Rect(-5, 2, 11, 9)
    for _ in range(1000):
        occupied = [
            Rect(rng.randint(-8, 6), rng.randint(0, 11), rng.randint(1, 10), rng.randint(1, 9))
            for _ in range(rng.randrange(9))
        ]
        sizes = [(8, 5), (3, 7)]
        boxes = (
            Rect(x, y, w, h)
            for w, h in sizes
            for y in range(area.y, area.bottom - h + 1)
            for x in range(area.right - w, area.x - 1, -1)
        )
        expected = next((box for box in boxes if fits(box, area, occupied)), None)
        assert place(area, occupied, sizes) == expected


if __name__ == "__main__":
    check_examples()
    check_against_every_position()
    print("Placement examples and 1,000 comparisons with exhaustive search passed.")
