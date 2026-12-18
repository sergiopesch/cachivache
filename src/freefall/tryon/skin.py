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


# ----------------------------------------------------------------- clothing

# Where the garment he is wearing is sampled, as shares of the body box:
# rows from..to and columns from..to. The middle of the chest for a top,
# both thighs for trousers: places that are clothing in a standing photo.
PATCHES = {
    "tops": ((0.27, 0.42, 0.38, 0.62),),
    "bottoms": ((0.60, 0.72, 0.28, 0.44), (0.60, 0.72, 0.56, 0.72)),
    "one-pieces": ((0.27, 0.42, 0.38, 0.62), (0.60, 0.72, 0.28, 0.44), (0.60, 0.72, 0.56, 0.72)),
}
BIN_MIN = 0.02  # a colour must fill this share of the sample to count as the garment's
RIM = 7  # odd: pixels of the body's outline that may belong to the garment beside them
CLOTHING_MIN = 0.35  # the garment's colours must cover this share of the band's body, or the map is not trusted


def _bins(photo: Image.Image, blur: float = 1.5) -> Image.Image:
    """Every pixel's colour as one of 256 coarse bins (3 bits red, 3 green, 2 blue)."""
    r, g, b = (photo.filter(ImageFilter.GaussianBlur(blur)) if blur else photo).split()
    return ImageChops.add(
        ImageChops.add(r.point(lambda v: (v >> 5) << 5), g.point(lambda v: (v >> 5) << 2)), b.point(lambda v: v >> 6)
    )


def clothing(
    photo: Image.Image,
    matte: Image.Image,
    box: tuple[int, int, int, int],
    band: tuple[int, int],
    category: str,
    bare: Image.Image | None,
) -> Image.Image | None:
    """An L mask of the photo's size: 255 on body pixels in ``band`` (rows
    top..bottom) that have the colours of the garment he is wearing there,
    sampled from the photo at fixed places of the body ``box``. ``bare`` (the
    skin map) is taken out. None when the garment's colours do not account
    for most of the band's body: then nothing says where clothing is.

    A positive map on purpose: a hand in shadow, a watch, a bag strap or
    anything else that is not the sampled garment is simply not clothing."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    body = matte.point(lambda v: 255 if v >= BODY_FROM else 0)
    if bare is not None:
        body = ImageChops.multiply(body, ImageChops.invert(bare))
    binned = _bins(photo)
    counts = [0] * 256
    total = 0
    for r0, r1, c0, c1 in PATCHES[category]:
        cut = (x0 + round(c0 * w), y0 + round(r0 * h), x0 + round(c1 * w), y0 + round(r1 * h))
        if cut[2] <= cut[0] or cut[3] <= cut[1]:
            continue
        hist = binned.crop(cut).histogram(body.crop(cut))
        counts = [a + n for a, n in zip(counts, hist)]
        total += sum(hist)
    if total < SAMPLE_MIN:
        return None
    worn = {i for i, n in enumerate(counts) if n >= BIN_MIN * total}
    inside = Image.new("L", photo.size, 0)
    inside.paste(255, (0, band[0], photo.size[0], band[1]))
    inside = ImageChops.multiply(inside, body)
    found = ImageChops.multiply(binned.point(lambda v: 255 if v in worn else 0), inside)
    found = found.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5))
    found = ImageChops.multiply(found, inside)
    if found.histogram()[255] < CLOTHING_MIN * max(1, inside.histogram()[255]):
        return None
    # The blur that steadies the colours also smears the garment's outline
    # into the background. On the body's outer rim, beside the garment, take
    # the pixels whose own (unblurred) colour is the garment's. The rim of
    # anything else (a hand next to it) has other colours and is left alone.
    whole = matte.point(lambda v: 255 if v >= BODY_FROM else 0)
    rim = ImageChops.multiply(whole, ImageChops.invert(whole.filter(ImageFilter.MinFilter(RIM))))
    sharp = _bins(photo, 0).point(lambda v: 255 if v in worn else 0)
    edge = ImageChops.multiply(ImageChops.multiply(rim, found.filter(ImageFilter.MaxFilter(RIM))), inside)
    edge = ImageChops.multiply(edge, sharp)
    return ImageChops.lighter(found, edge)
