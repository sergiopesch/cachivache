"""Local pose check (ADR 0004 step B): one preview frame -> one ``capture.Look``.

Runs on the laptop for every preview frame, so it works on a small copy
(``SIDE`` pixels on the long side) and uses the matting model's matte, which
the studio view needs anyway, for the body: present, framed head to feet,
where its centre is. Light and blur are measured on the body only, so a dark
wall or a blurry background never blocks the shutter.

Which way he faces comes from a ``Facing`` check. The silhouette alone tells
a side view (a narrow outline) from front or back, but not front from back;
that needs a face detector, plugged in as ``faces``. Without one a
full-width outline is reported as ``FACING`` and the shutter takes it as the
front or back pose it asked for (capture.py): the card tells him which way to
stand, and a photo taken the wrong way round shows in the studio view.

PIL only, nothing leaves the machine, and no frame is kept.
"""

from __future__ import annotations

from typing import Protocol

from PIL import Image, ImageFilter, ImageStat

from .capture import Look

SIDE = 256  # long side of the working copy
BODY_FROM = 128  # matte value counted as body
DARK = 0.08  # mean luma of the whole frame under which nothing is judged
COVERAGE_MIN = 0.03  # less body than this is nobody
MARGIN = 0.02  # body box must keep this share of the frame from every edge
HEIGHT_MIN = 0.45  # body height as a share of the frame: farther away is too small
# Body box width / height under this reads as a side view. A standing adult
# seen from the front is about 0.26 to 0.35 wide for his height (shoulders,
# arms at the sides) and about 0.15 to 0.19 from the side (chest depth, feet),
# so the line sits between. Provisional like SHARP_SCALE: the capture log
# prints the measured value at every change, to set it from Sergio's photos.
SIDE_ASPECT = 0.22
FACING = "facing"  # a full-width outline with no face detector to say front or back
SHARP_SCALE = 60.0  # provisional: calibrate on the real camera (ThinkPad)
ERODE = 7  # odd: pixels of outline left out of the sharpness measure  # Laplacian variance giving a sharpness of 0.5

_LAPLACE = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


class Faces(Protocol):
    """A local face detector: how many frontal faces are in the (small) RGB image."""

    def count(self, image: Image.Image) -> int: ...


def small(image: Image.Image) -> Image.Image:
    w, h = image.size
    k = SIDE / max(w, h)
    if k >= 1:
        return image
    # reducing_gap box-reduces by an integer factor first: ~10x cheaper on a full HD frame.
    size = (max(1, round(w * k)), max(1, round(h * k)))
    return image.resize(size, Image.Resampling.BILINEAR, reducing_gap=2.0)


def decode_small(jpeg: bytes) -> Image.Image:
    """Decode a preview JPEG (webcam MJPEG) straight at about SIDE pixels.

    JPEG can be decoded at 1/2, 1/4 or 1/8 scale by skipping DCT detail
    (``draft``), which is far cheaper than a full decode and a resize."""
    import io

    image = Image.open(io.BytesIO(jpeg))
    w, h = image.size
    scale = max(1, max(w, h) // SIDE)
    image.draft("RGB", (w // scale, h // scale))
    return small(image.convert("RGB"))


def sharpness(gray: Image.Image, mask: Image.Image) -> float:
    """Laplacian variance inside ``mask``, mapped to 0..1 (0.5 at SHARP_SCALE).

    The mask is shrunk first so the body's own outline (a hard step against
    any background) never counts as detail: only texture inside the body does."""
    # Erosion as a box blur that only stays solid deep inside: cheaper than MinFilter.
    inner = mask.filter(ImageFilter.BoxBlur(ERODE // 2)).point(lambda v: 255 if v >= 254 else 0)
    if inner.getbbox() is None:
        inner = mask
    lap = gray.filter(_LAPLACE)
    var = ImageStat.Stat(lap, inner).var[0]
    return var / (var + SHARP_SCALE)


def facing(frame: Image.Image, box: tuple[int, int, int, int], faces: Faces | None) -> str | None:
    x0, y0, x1, y1 = box
    if (x1 - x0) / max(1, y1 - y0) < SIDE_ASPECT:
        return "side"
    if faces is None:
        # Front and back have the same outline. Without a detector the
        # shutter takes this as whichever of the two it asked for: the card
        # says "Face the camera" or "Turn your back", and he does.
        return FACING
    # The head is in the top part of the body box; look there only.
    head = frame.crop((x0, y0, x1, y0 + max(1, (y1 - y0) // 3)))
    n = faces.count(head)
    if n == 1:
        return "front"
    if n == 0:
        return "back"
    return None  # more than one face: not sure who is posing


def look(t: float, frame: Image.Image, matte: Image.Image, faces: Faces | None = None) -> Look:
    """What the shutter needs from one preview frame and its matte."""
    frame = small(frame.convert("RGB"))
    matte = matte.convert("L")
    if matte.size != frame.size:
        matte = matte.resize(frame.size, Image.Resampling.BILINEAR, reducing_gap=2.0)
    gray = frame.convert("L")
    scene = ImageStat.Stat(gray).mean[0] / 255
    if scene < DARK:
        # A near-black frame: whatever the matte picked out is not evidence of
        # a person (seen on the ThinkPad at night). Ask for light, nothing else.
        return Look(t=t, person=True, light=scene)
    body = matte.point(lambda v: 255 if v >= BODY_FROM else 0)
    w, h = frame.size
    coverage = ImageStat.Stat(body).mean[0] / 255
    box = body.getbbox()
    if box is None or coverage < COVERAGE_MIN:
        return Look(t=t, person=False)
    x0, y0, x1, y1 = box
    mx, my = MARGIN * w, MARGIN * h
    framed = x0 >= mx and y0 >= my and x1 <= w - mx and y1 <= h - my and (y1 - y0) >= HEIGHT_MIN * h
    light = ImageStat.Stat(gray, body).mean[0] / 255
    return Look(
        t=t,
        person=True,
        pose=facing(frame, box, faces),
        framed=framed,
        x=(x0 + x1) / 2 / h,
        y=(y0 + y1) / 2 / h,
        sharp=sharpness(gray, body),
        light=light,
        aspect=(x1 - x0) / max(1, y1 - y0),
    )
