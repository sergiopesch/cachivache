"""Studio cut-out (ADR 0004 step B): the capture on white through the matte,
with every solid-matte pixel proven identical to the capture. Offline: a
synthetic noisy capture (so any change shows) and a fake matting model."""

import os
import random
import time

import pytest
from PIL import Image, ImageDraw, ImageFilter

from freefall.studio.cutout import (
    EMPTY_UP_TO,
    SOLID_FROM,
    Unaltered,
    check_unaltered,
    clean_matte,
    on_white,
    studio,
)


def _capture(w=640, h=480, seed=7):
    rng = random.Random(seed)
    return Image.frombytes("RGB", (w, h), bytes(rng.randrange(256) for _ in range(w * h * 3)))


class Person:
    """A fake matting model: a solid figure with a soft (blurred) outline."""

    def alpha(self, image):
        w, h = image.size
        m = Image.new("L", (w, h), 0)
        ImageDraw.Draw(m).rectangle([w // 4, h // 8, 3 * w // 4, h - 1], fill=255)
        return m.filter(ImageFilter.GaussianBlur(3))


def test_solid_matte_pixels_are_the_captures_own_and_the_background_is_white():
    cap = _capture()
    out, check = studio(cap, Person())
    assert check.ok and check.altered == 0 and check.solid > 0 and check.edge > 0
    w, h = cap.size
    inner = (w // 4 + 20, h // 8 + 20, 3 * w // 4 - 20, h - 21)
    assert out.crop(inner).tobytes() == cap.crop(inner).tobytes()  # byte for byte
    assert out.getpixel((2, 2)) == (255, 255, 255)
    assert out.getpixel((w - 3, 2)) == (255, 255, 255)


def test_the_check_catches_a_single_changed_pixel_under_the_matte():
    cap = _capture()
    alpha = clean_matte(Person().alpha(cap))
    out = on_white(cap, alpha)
    w, h = cap.size
    x, y = w // 2, h // 2
    r, g, b = out.getpixel((x, y))
    out.putpixel((x, y), (r, g, b ^ 1))  # one bit of one channel
    assert check_unaltered(cap, out, alpha).altered == 1
    assert not check_unaltered(cap, out, alpha).ok


def test_a_model_that_edits_its_input_in_place_never_changes_the_studio_image():
    class Meddler:
        def alpha(self, image):
            image.putpixel((4, 4), (222, 0, 0))  # in-place preprocessing gone wrong
            m = Image.new("L", image.size, 0)
            ImageDraw.Draw(m).rectangle([2, 2, 7, 7], fill=255)
            return m

    cap = Image.new("RGB", (10, 10), (12, 34, 56))
    out, check = studio(cap, Meddler())
    assert out.getpixel((4, 4)) == (12, 34, 56) and check.ok and check.altered == 0
    assert cap.getpixel((4, 4)) == (12, 34, 56)  # the caller's image too


def test_a_repainting_matter_never_reaches_the_screen():
    """A model that hands back an empty or full-frame matte is refused."""

    class Empty:
        def alpha(self, image):
            return Image.new("L", image.size, 0)

    class Everything:
        def alpha(self, image):
            return Image.new("L", image.size, 255)

    for bad in (Empty(), Everything()):
        with pytest.raises(Unaltered):
            studio(_capture(), bad)


def test_near_solid_and_near_empty_alpha_snap_without_touching_the_rest():
    m = Image.new("L", (4, 1))
    m.putdata([SOLID_FROM, SOLID_FROM - 1, EMPTY_UP_TO, EMPTY_UP_TO + 1])
    assert list(clean_matte(m).tobytes()) == [255, SOLID_FROM - 1, 0, EMPTY_UP_TO + 1]


def test_a_matte_of_another_size_is_scaled_to_the_capture():
    class Small(Person):
        def alpha(self, image):
            return super().alpha(image.resize((image.width // 2, image.height // 2)))

    out, check = studio(_capture(), Small())
    assert out.size == (640, 480) and check.ok


@pytest.mark.skipif(not os.environ.get("FREEFALL_TIMINGS"), reason="timing run: FREEFALL_TIMINGS=1")
def test_cut_out_and_check_time_for_a_12_megapixel_photo():
    cap = _capture(4000, 3000)
    matte = Person().alpha(cap)

    class Fixed:
        def alpha(self, image):
            return matte

    runs = []
    for _ in range(20):
        t = time.perf_counter()
        studio(cap, Fixed())
        runs.append(time.perf_counter() - t)
    runs.sort()
    print(f"cut-out + check, 4000x3000: median {runs[10] * 1000:.0f} ms, p95 {runs[18] * 1000:.0f} ms")
