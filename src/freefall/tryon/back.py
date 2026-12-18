"""Put a try-on back into Sergio's own photo (ADR 0004 step D).

His rule: his image is never altered, and a try-on is composited back so
that only the clothing is generated. A provider returns a whole new picture
and may quietly redraw a face or smooth skin, so its answer is never shown
as it is. Instead:

1. ``frame`` cuts the studio photo to the shape providers want (2:3, the
   body centred on white) and remembers where that cut came from.
2. ``back`` lays the provider's picture over the photo in that place and
   checks that the head still sits where it was (a picture that moved or
   redrew him is refused).
3. Where clothing may be generated is decided before the proposal is looked
   at, from the photo alone: the band of the body the requested garment
   covers (``BANDS``: a top from the neck line to the hips, trousers from the
   waist down), inside the body's outline plus a margin for a bulkier
   garment. The proposal cannot widen it. Inside the band only pixels that
   changed are taken; a proposal that also changed the body outside the band
   (a top that came back with different legs) is refused, not trimmed.
4. Everything else is the studio photo's own pixels, and ``Kept`` counts it:
   ``altered`` (pixels outside the band's region that differ) must be 0.

Only clothing is generated. Inside the band, pixels may be taken only where
``garment`` says clothing is: a map made from the photo by something that
never saw the proposal and does not go by colour (a human-parsing model).
There is no fallback. Earlier versions guessed the garment from the photo's
colours, and a hand with the tone of the shirt was then repainted (Codex
review on #524); without a map ``back`` declines. Body pixels the map
leaves out stay as photographed, and a proposal that would repaint a large
area of them (long sleeves over bare arms) is refused, not shown with his
arms patched in.

Pillow only. Nothing here calls a provider or writes a file.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .base import TryOnError

SIZE = (1024, 1536)  # 2:3, both sides multiples of 16
PAD = 0.06  # white kept around the body, as a share of its height
BODY_FROM = 128
HEAD = 0.15  # top share of the body's height that is head and neck: never generated
RAMP = 0.02  # the generated region fades in over this share below the neck line
GROW = 0.05  # a garment may reach this far outside the body's outline
CHANGED_FROM = 22  # blurred colour difference (0..255) that counts as changed clothing
ALIGN_MAX = 12.0  # mean difference allowed over the head between photo and proposal
SHIFT_MAX = 24  # pixels (at full size) a proposal may be nudged to line the head up
WORK = 4  # masks are grown at 1/WORK scale
# The part of the body's height (0 = top of the head, 1 = soles) a garment
# of each kind can cover. Chosen from the photo, never from the proposal.
BANDS = {
    "tops": (HEAD, 0.62),  # shirts, knitwear, jackets: neck line to below the hips
    "bottoms": (0.42, 1.0),  # trousers, skirts, shoes: waist down
    "one-pieces": (HEAD, 1.0),  # dresses and long coats
}
OUTSIDE_MAX = 0.02  # share of the body that may differ outside the band before the proposal is refused
SKIN_MAX = 0.03  # share of the body that is skin the proposal repainted, before it is refused


NO_MAP = "try-on needs the clothing map model, which is not installed yet"


class NoMap(TryOnError):
    """Nothing independent says where clothing is in the photo: no try-on."""


class Misaligned(TryOnError):
    """The provider's picture does not line up with the photo: not shown."""


@dataclass(frozen=True)
class Framed:
    image: Image.Image  # what the provider gets
    box: tuple[int, int, int, int]  # where it came from in the photo (may reach past its edges)


@dataclass(frozen=True)
class Kept:
    """What ``back`` did, in pixels of the photo."""

    generated: int  # taken from the provider
    blended: int  # the soft seam between the two
    kept: int  # the photo's own pixels
    altered: int  # kept pixels that differ from the photo (must be 0)
    head_diff: float  # mean difference over the head before compositing
    shift: tuple[int, int]  # nudge applied to the proposal

    @property
    def ok(self) -> bool:
        return self.altered == 0 and self.generated > 0

    @property
    def share(self) -> float:
        total = self.generated + self.blended + self.kept
        return (self.generated + self.blended) / total if total else 0.0


def body_box(matte: Image.Image) -> tuple[int, int, int, int]:
    box = matte.point(lambda v: 255 if v >= BODY_FROM else 0).getbbox()
    if box is None:
        raise TryOnError("try-on: nobody in the photo")
    return box


MAP_MIN = 0.10  # the map must cover this share of the band's body, or it is not a garment's


def mapped(garment, matte: Image.Image, category: str) -> Image.Image:
    """``garment`` if it can say where the clothing of ``category`` is in the
    photo ``matte`` belongs to: an L image of that size covering a real part
    of the band's body. Raises Misaligned otherwise. Called before a
    provider is asked, so a photo that cannot be mapped is never sent."""
    if category not in BANDS:
        raise TryOnError("try-on: say what kind of garment it is (tops, bottoms or one-pieces)")
    no = Misaligned("try-on: I cannot tell where the clothing is in this photo")
    if not isinstance(garment, Image.Image) or garment.mode != "L" or garment.size != matte.size:
        raise no
    x0, y0, x1, y1 = body_box(matte)
    top, bottom = (y0 + round(f * (y1 - y0)) for f in BANDS[category])
    cut = (0, top, matte.size[0], max(top + 1, bottom))
    body = matte.crop(cut).point(lambda v: 255 if v >= BODY_FROM else 0)
    on = ImageChops.multiply(garment.crop(cut).point(lambda v: 255 if v >= 250 else 0), body)
    if on.histogram()[255] < MAP_MIN * max(1, body.histogram()[255]):
        raise no
    return garment


def frame(studio: Image.Image, matte: Image.Image, size: tuple[int, int] = SIZE) -> Framed:
    """The studio photo cut to ``size``'s shape around the body, on white."""
    if studio.mode != "RGB" or matte.mode != "L" or matte.size != studio.size:
        raise ValueError("frame needs the RGB studio photo and its L matte, one size")
    x0, y0, x1, y1 = body_box(matte)
    h = (y1 - y0) * (1 + 2 * PAD)
    w = max((x1 - x0) * (1 + 2 * PAD), h * size[0] / size[1])
    h = max(h, w * size[1] / size[0])
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    box = (round(cx - w / 2), round(cy - h / 2), round(cx - w / 2) + round(w), round(cy - h / 2) + round(h))
    cut = Image.new("RGB", (box[2] - box[0], box[3] - box[1]), (255, 255, 255))
    cut.paste(studio, (-box[0], -box[1]))
    return Framed(cut.resize(size, Image.Resampling.LANCZOS), box)


def _gray(image: Image.Image, blur: float) -> Image.Image:
    return image.convert("L").filter(ImageFilter.GaussianBlur(blur))


def _line_up(
    photo: Image.Image, prop: Image.Image, head: tuple[int, int, int, int], body: Image.Image
) -> tuple[tuple[int, int], float]:
    """The small shift of ``prop`` that best matches the photo over the head,
    and the mean difference left there."""
    x0, y0, x1, y1 = head
    k = WORK
    size = (max(1, (x1 - x0) // k), max(1, (y1 - y0) // k))
    a = _gray(photo.crop(head), 1.5).resize(size, Image.Resampling.BILINEAR)
    reach = SHIFT_MAX // k
    # A wider cut of the proposal, so a shifted window never reads past it.
    wide = (x0 - reach * k, y0 - reach * k, x1 + reach * k, y1 + reach * k)
    b = _gray(prop.crop(wide), 1.5).resize((size[0] + 2 * reach, size[1] + 2 * reach), Image.Resampling.BILINEAR)
    best, at = None, (0, 0)
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            win = b.crop((reach + dx, reach + dy, reach + dx + size[0], reach + dy + size[1]))
            d = ImageStat.Stat(ImageChops.difference(a, win)).mean[0]
            # Prefer no shift unless a shift is clearly better.
            d += 0.05 * (abs(dx) + abs(dy))
            if best is None or d < best:
                best, at = d, (dx, dy)
    shift = (-at[0] * k, -at[1] * k)
    moved = ImageChops.offset(prop, *shift) if shift != (0, 0) else prop
    # Measured on the head itself, not the white around it.
    on = body.crop(head).point(lambda v: 255 if v >= BODY_FROM else 0)
    gap = ImageChops.difference(_gray(photo.crop(head), 1.5), _gray(moved.crop(head), 1.5))
    return shift, ImageStat.Stat(gap, on).mean[0]


def back(
    studio: Image.Image,
    matte: Image.Image,
    framed: Framed,
    generated: Image.Image,
    category: str,
    garment: Image.Image | None = None,
) -> tuple[Image.Image, Kept]:
    """The photo with only the changed clothing of ``category`` (a key of
    BANDS) taken from ``generated``. ``garment`` (L, the photo's size, 255
    where clothing may be generated) comes from a source that never saw the
    proposal; without it nothing is composited (NoMap). Raises Misaligned
    when the proposal does not line up with the photo, changed the body
    outside that garment or repainted what the map says is not clothing."""
    if garment is None:
        raise NoMap(NO_MAP)
    if studio.mode != "RGB" or matte.mode != "L" or matte.size != studio.size:
        raise ValueError("back needs the RGB studio photo and its L matte, one size")
    mapped(garment, matte, category)
    if category not in BANDS:
        # "auto" would let the proposal say where the garment is.
        raise TryOnError("try-on: say what kind of garment it is (tops, bottoms or one-pieces)")
    if studio.mode != "RGB" or matte.mode != "L" or matte.size != studio.size:
        raise ValueError("back needs the RGB studio photo and its L matte, one size")
    gw, gh = generated.size
    fw, fh = framed.image.size
    if gw < 64 or gh < 64 or abs(gw / gh - fw / fh) > 0.02 * fw / fh:
        raise Misaligned("try-on: the picture came back in another shape")
    bx0, by0, bx1, by1 = framed.box
    prop = Image.new("RGB", studio.size, (255, 255, 255))
    prop.paste(generated.convert("RGB").resize((bx1 - bx0, by1 - by0), Image.Resampling.LANCZOS), (bx0, by0))

    x0, y0, x1, y1 = body_box(matte)
    height = y1 - y0
    neck = y0 + max(1, round(HEAD * height))
    shift, head_diff = _line_up(studio, prop, (x0, y0, x1, neck), matte)
    if head_diff > ALIGN_MAX:
        raise Misaligned(f"try-on: the picture moved or redrew the head (difference {head_diff:.0f})")
    if shift != (0, 0):
        prop = ImageChops.offset(prop, *shift)

    w, h = studio.size
    small = (max(1, w // WORK), max(1, h // WORK))
    # Where a garment may be: the body's outline, grown, below the neck line.
    grow = max(1, round(GROW * height / WORK)) * 2 + 1
    allowed = (
        matte.point(lambda v: 255 if v >= BODY_FROM else 0)
        .resize(small, Image.Resampling.BILINEAR)
        .point(lambda v: 255 if v else 0)
        .filter(ImageFilter.MaxFilter(grow))
    )
    # What changed: blurred, so encoder noise and a one-pixel wobble do not count.
    blur = max(1.0, 0.004 * height)
    diff = ImageChops.difference(
        studio.filter(ImageFilter.GaussianBlur(blur)), prop.filter(ImageFilter.GaussianBlur(blur))
    )
    r, g, b = diff.split()
    changed = (
        ImageChops.lighter(ImageChops.lighter(r, g), b)
        .resize(small, Image.Resampling.BILINEAR)
        .point(lambda v: 255 if v >= CHANGED_FROM else 0)
    )
    # The garment's band, from the photo alone. Outside it nothing is taken,
    # and a proposal that changed the body there is refused whole.
    top, bottom = (y0 + round(f * height) for f in BANDS[category])
    band = Image.new("L", small, 0)
    band.paste(255, (0, top // WORK, small[0], max(top // WORK + 1, -(-bottom // WORK))))
    body_small = matte.resize(small, Image.Resampling.BILINEAR).point(lambda v: 255 if v >= BODY_FROM else 0)
    below_neck = Image.new("L", small, 0)
    below_neck.paste(255, (0, -(-neck // WORK), small[0], small[1]))
    elsewhere = ImageChops.multiply(ImageChops.multiply(changed, body_small), below_neck)
    elsewhere = ImageChops.multiply(elsewhere, ImageChops.invert(band.filter(ImageFilter.MaxFilter(5))))
    outside = elsewhere.histogram()[255] / max(1, body_small.histogram()[255])
    if outside > OUTSIDE_MAX:
        raise Misaligned(f"try-on: the picture changed more than the garment ({outside:.0%} of the body elsewhere)")
    # Where clothing may be: the map (made without the proposal), and the
    # white beside the body where a bulkier item would reach. Every other
    # body pixel is his.
    worn = garment.point(lambda v: 255 if v >= 250 else 0)
    worn_small = garment.resize(small, Image.Resampling.BILINEAR).point(lambda v: 255 if v >= 250 else 0)
    safe = ImageChops.lighter(worn_small, ImageChops.invert(body_small))
    # Measured away from outlines, which the small copy cannot place exactly.
    bare = ImageChops.multiply(body_small, ImageChops.invert(worn_small)).filter(ImageFilter.MinFilter(3))
    # The exact limit, at the photo's own size: the mapped garment, or off the body.
    exact = ImageChops.lighter(worn, ImageChops.invert(matte.point(lambda v: 255 if v >= BODY_FROM else 0)))
    repainted = ImageChops.multiply(ImageChops.multiply(changed, bare), ImageChops.multiply(band, below_neck))
    skin_share = repainted.histogram()[255] / max(1, body_small.histogram()[255])
    if skin_share > SKIN_MAX:
        raise Misaligned(f"try-on: the item would cover parts of you I must not redraw ({skin_share:.0%} of the body)")
    region = ImageChops.multiply(ImageChops.multiply(allowed, band), safe)
    seam = max(1, round(0.012 * height / WORK)) * 2 + 1
    mask = ImageChops.multiply(changed.filter(ImageFilter.MaxFilter(seam)), region)
    mask = mask.resize((w, h), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(max(1.0, 0.003 * height)))
    # Hard limits again after the blur: nothing above the band's top or below
    # its bottom, with a soft start at each end inside the band.
    ramp = max(2, round(RAMP * height))
    gate = Image.new("L", (w, h), 0)
    gate.paste(255, (0, top, w, bottom))
    fade = Image.linear_gradient("L").resize((w, ramp))
    gate.paste(fade, (0, top))
    if bottom < y1:
        gate.paste(fade.transpose(Image.Transpose.FLIP_TOP_BOTTOM), (0, bottom - ramp))
    mask = ImageChops.multiply(mask, gate)
    # Snap the ends: near-zero is the photo exactly, near-full the proposal.
    mask = mask.point(lambda v: 0 if v <= 5 else 255 if v >= 250 else v)
    # The independent check: a mask made only from the photo (band, body
    # outline and garment map, no proposal in it). Outside it the result must
    # be the photo. Nearest-neighbour up, so it never grows past the map.
    limit = ImageChops.multiply(region.resize((w, h), Image.Resampling.NEAREST), gate.point(lambda v: 255 if v else 0))
    limit = ImageChops.multiply(limit, exact)
    mask = ImageChops.multiply(mask, limit)

    out = Image.composite(prop, studio, mask)
    hist = mask.histogram()
    total = w * h
    untouched = ImageChops.invert(limit)  # from the photo alone, not from what the proposal changed
    d = ImageChops.difference(out, studio)
    r, g, b = d.split()
    differs = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v else 0)
    altered = ImageChops.multiply(differs, untouched).histogram()[255]
    kept = Kept(
        generated=hist[255],
        blended=total - hist[255] - hist[0],
        kept=hist[0],
        altered=altered,
        head_diff=head_diff,
        shift=shift,
    )
    if not kept.ok:
        raise Misaligned("try-on: nothing changed in the picture" if kept.altered == 0 else "try-on: check failed")
    return out, kept
