"""Local pose check (ADR 0004 step B): synthetic frames and mattes, a fake
face detector. Offline, PIL only."""

import random
import statistics
import time

from PIL import Image, ImageDraw, ImageFilter

from freefall.studio.capture import COUNTDOWN_S, HOLD_S, SHARP_MIN, LIGHT_RANGE, Shutter
from freefall.studio.look import SIDE, look

W, H = 1280, 720


def scene(box, level=150, blur=0, bg=60, seed=3):
    """A frame with a textured body in ``box`` (pixel noise around ``level``) and its matte."""
    rng = random.Random(seed)
    frame = Image.new("RGB", (W, H), (bg, bg, bg))
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    noise = bytes(max(0, min(255, level + rng.randint(-40, 40))) for _ in range(bw * bh))
    body = Image.frombytes("L", (bw, bh), noise).convert("RGB")
    if blur:
        body = body.filter(ImageFilter.GaussianBlur(blur))
    frame.paste(body, (x0, y0))
    matte = Image.new("L", (W, H), 0)
    ImageDraw.Draw(matte).rectangle([x0, y0, x1 - 1, y1 - 1], fill=255)
    return frame, matte


FRONT = (520, 60, 760, 680)  # width/height 0.39
SIDE_BOX = (580, 60, 700, 680)  # 0.19


class Faces:
    def __init__(self, n):
        self.n, self.seen = n, []

    def count(self, image):
        self.seen.append(image.size)
        return self.n


def test_nobody():
    frame, _ = scene(FRONT)
    lk = look(0.0, frame, Image.new("L", (W, H), 0))
    assert not lk.person


def test_a_narrow_outline_is_a_side_view_without_any_face_detector():
    lk = look(0.0, *scene(SIDE_BOX))
    assert lk.person and lk.framed and lk.pose == "side"


def test_front_and_back_need_the_face_detector():
    frame, matte = scene(FRONT)
    # Without one a full-width outline is "facing": front or back, never side.
    assert look(0.0, frame, matte).pose == "facing" and look(0.0, frame, matte).aspect > 0.22
    one = Faces(1)
    assert look(0.0, frame, matte, one).pose == "front"
    assert look(0.0, frame, matte, Faces(0)).pose == "back"
    assert look(0.0, frame, matte, Faces(2)).pose is None
    # only the top third of the body box is searched, on the small copy
    (fw, fh), k = one.seen[0], SIDE / W
    assert fh <= round((FRONT[3] - FRONT[1]) * k / 3) + 1 and fw <= round((FRONT[2] - FRONT[0]) * k) + 1


def test_cut_off_or_too_far_is_not_framed():
    assert not look(0.0, *scene((520, 0, 760, 680))).framed  # head out of frame
    assert not look(0.0, *scene((520, 60, 760, H))).framed  # feet out of frame
    assert not look(0.0, *scene((600, 300, 700, 600))).framed  # too small: step closer
    assert look(0.0, *scene(FRONT)).framed


def test_light_is_measured_on_the_body_only():
    dark_on_bright = look(0.0, *scene(FRONT, level=25, bg=240))
    bright_on_dark = look(0.0, *scene(FRONT, level=150, bg=5))
    assert dark_on_bright.light < LIGHT_RANGE[0]
    assert LIGHT_RANGE[0] < bright_on_dark.light < LIGHT_RANGE[1]


def test_blur_lowers_sharpness_below_the_shutter_threshold():
    crisp = look(0.0, *scene(FRONT)).sharp
    soft = look(0.0, *scene(FRONT, blur=12)).sharp
    assert crisp > SHARP_MIN > soft


def test_body_centre_follows_the_body_in_frame_height_units():
    a = look(0.0, *scene(FRONT))
    b = look(0.0, *scene((FRONT[0] + 72, FRONT[1], FRONT[2] + 72, FRONT[3])))
    assert abs((b.x - a.x) - 72 / H) < 0.01 and abs(b.y - a.y) < 0.01


def test_a_still_side_pose_fires_the_shutter_end_to_end():
    sh = Shutter(armed=False, poses=("side",))
    frame, matte = scene(SIDE_BOX)
    shots, t = [], 0.0
    while t < HOLD_S + COUNTDOWN_S + 0.3:
        _, s = sh.see(look(t, frame, matte))
        if s:
            shots.append(s)
        t += 1 / 15
    assert [s.pose for s in shots] == ["side"] and not shots[0].save


def test_a_full_hd_frame_is_checked_in_a_few_milliseconds():
    frame, matte = scene((800, 80, 1120, 1000))
    frame = frame.resize((1920, 1080))
    matte = matte.resize((1920, 1080))
    times = []
    for i in range(25):
        t0 = time.perf_counter()
        look(float(i), frame, matte, Faces(1))
        times.append(time.perf_counter() - t0)
    times = sorted(times[5:])
    p95 = times[int(0.95 * (len(times) - 1))]
    print(f"look() 1920x1080: median {statistics.median(times) * 1e3:.1f} ms, p95 {p95 * 1e3:.1f} ms (n=20)")
    assert statistics.median(times) < 0.05


def test_a_preview_jpeg_decodes_small_and_gives_the_same_answer():
    import io

    from freefall.studio.look import decode_small

    frame, matte = scene(SIDE_BOX)
    frame = frame.resize((1920, 1080))
    matte = matte.resize((1920, 1080))
    buf = io.BytesIO()
    frame.save(buf, "JPEG", quality=90)
    jpeg = buf.getvalue()
    img = decode_small(jpeg)
    assert max(img.size) == SIDE
    a, b = look(0.0, frame, matte), look(0.0, img, matte)
    assert a.pose == b.pose == "side" and a.framed and b.framed
    assert abs(a.light - b.light) < 0.03

    full, fast = [], []
    for _ in range(25):
        t0 = time.perf_counter()
        look(0.0, Image.open(io.BytesIO(jpeg)).convert("RGB"), matte)
        full.append(time.perf_counter() - t0)
        t0 = time.perf_counter()
        look(0.0, decode_small(jpeg), matte)
        fast.append(time.perf_counter() - t0)
    full, fast = sorted(full[5:]), sorted(fast[5:])
    print(
        f"JPEG 1920x1080 -> look: full decode median {statistics.median(full) * 1e3:.1f} ms "
        f"p95 {full[18] * 1e3:.1f}; draft decode median {statistics.median(fast) * 1e3:.1f} ms "
        f"p95 {fast[18] * 1e3:.1f} (n=20)"
    )
    assert statistics.median(fast) < statistics.median(full)


def test_a_near_black_frame_asks_for_light_whatever_the_matte_says():
    """Seen on the ThinkPad at night: the matte picked something out of a
    black frame and the card asked him to face the camera."""
    from PIL import Image

    from freefall.studio import look as lk
    from freefall.studio.capture import HINTS, Shutter

    frame = Image.new("RGB", (192, 256), (18, 18, 20))
    matte = Image.new("L", (192, 256), 0)
    matte.paste(255, (60, 20, 130, 240))
    seen = lk.look(0.0, frame, matte)
    assert seen.person and seen.light < lk.DARK and not seen.framed
    view, shot = Shutter(armed=False).see(seen)
    assert view.hint == HINTS["light"] and shot is None
