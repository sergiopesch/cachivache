"""Where the photo shows skin, from the photo alone (no model, no proposal).

A try-on may only generate clothing. Until a local human-parsing model is
on the machine, the one thing known about Sergio's skin is its colour in
this very photo: the middle of his face. Every body pixel close to that
tone (hands, forearms, neck, chest at an open collar) is marked as skin and
tryon/back.py never takes it from a provider.

It errs on the side of keeping the photo: clothing of the same tone as his
skin is marked too and stays as photographed. A parsing model would do
better; this needs nothing downloaded and cannot be fooled by a proposal.
"""

from __future__ import annotations

from PIL import Image, ImageChops, ImageFilter

BODY_FROM = 128
FACE = (0.30, 0.90, 0.25, 0.75)  # the part of the head box sampled: rows from..to, columns from..to
CHROMA = 11  # distance in Cb and in Cr from the face tone that still reads as skin
LUMA_DOWN, LUMA_UP = 80, 70  # skin in shade and in light
SAMPLE_MIN = 50  # fewer face pixels than this: no tone, so no skin map


def _median(channel: Image.Image, mask: Image.Image) -> int | None:
    hist = channel.histogram(mask)
    total = sum(hist)
    if total < SAMPLE_MIN:
        return None
    half, seen = total / 2, 0
    for value, n in enumerate(hist):
        seen += n
        if seen >= half:
            return value
    return None


def tone(photo: Image.Image, matte: Image.Image, head: tuple[int, int, int, int]) -> tuple[int, int, int] | None:
    """The face's median (Y, Cb, Cr), sampled in the middle of the head box."""
    x0, y0, x1, y1 = head
    w, h = x1 - x0, y1 - y0
    box = (
        x0 + round(FACE[2] * w),
        y0 + round(FACE[0] * h),
        x0 + max(round(FACE[3] * w), round(FACE[2] * w) + 1),
        y0 + max(round(FACE[1] * h), round(FACE[0] * h) + 1),
    )
    on = matte.crop(box).point(lambda v: 255 if v >= BODY_FROM else 0)
    y, cb, cr = photo.crop(box).convert("YCbCr").split()
    got = tuple(_median(c, on) for c in (y, cb, cr))
    return None if None in got else got  # type: ignore[return-value]


def skin(photo: Image.Image, matte: Image.Image, head: tuple[int, int, int, int]) -> Image.Image | None:
    """An L mask of the photo's size: 255 where a body pixel has the face's
    tone. None when the face gave no tone (a back view, a covered face):
    the caller must then not composite at all."""
    found = tone(photo, matte, head)
    if found is None:
        return None
    y0, cb0, cr0 = found
    y, cb, cr = photo.filter(ImageFilter.GaussianBlur(1.2)).convert("YCbCr").split()
    near = ImageChops.multiply(
        cb.point(lambda v: 255 if abs(v - cb0) <= CHROMA else 0),
        cr.point(lambda v: 255 if abs(v - cr0) <= CHROMA else 0),
    )
    near = ImageChops.multiply(near, y.point(lambda v: 255 if y0 - LUMA_DOWN <= v <= y0 + LUMA_UP else 0))
    near = ImageChops.multiply(near, matte.point(lambda v: 255 if v >= BODY_FROM else 0))
    # Drop specks, then cover the outline of what is left.
    return near.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(7))
