"""Cut a capture out onto white, and prove it was not altered.

Sergio's bar (18:30, 16 Dec): "make sure my images are not altered". So the
studio view is pure compositing: out = a * capture + (1 - a) * white, where a
is the matting model's alpha. Where the matte is solid (a = 255) the pixel is
the capture's own pixel, byte for byte, and `check_unaltered` proves it on
every image before it is shown. Only the soft edge (hair, the outline) blends
with white, and that band is reported, not hidden.

The matting model is pluggable (`Matter`): a local ONNX model first, a hosted
one only if the local one misses the step B checks. This module needs only
Pillow, so it runs (and is tested) without any model installed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from PIL import Image, ImageChops

WHITE = (255, 255, 255)
# A matte this close to solid is snapped to solid, and this close to empty to
# empty: the snapped-solid pixels become the capture's exact pixels (more of
# the photo is provably his), and the background loses faint halos. Neither
# repaints anything.
SOLID_FROM = 250
EMPTY_UP_TO = 5
# A person in a full-length shot covers far more than this and far less than
# the whole frame. Outside the band the matte is wrong: never show it.
MIN_COVERAGE = 0.03
MAX_COVERAGE = 0.95


class Matter(Protocol):
    """A matting model: the alpha matte (mode "L", same size) of an RGB image."""

    def alpha(self, image: Image.Image) -> Image.Image: ...


@dataclass(frozen=True)
class Check:
    """What `check_unaltered` found. `ok` only when every solid pixel is the
    capture's own and the matte covers a plausible share of the frame."""

    solid: int  # pixels where the matte is solid (shown exactly as captured)
    edge: int  # pixels blended with white (the soft outline)
    altered: int  # solid pixels that differ from the capture (must be 0)
    coverage: float  # (solid + edge) / all pixels

    @property
    def ok(self) -> bool:
        return self.altered == 0 and self.solid > 0 and MIN_COVERAGE <= self.coverage <= MAX_COVERAGE


class Unaltered(Exception):
    """The studio image failed its check: it is not shown."""


def clean_matte(alpha: Image.Image) -> Image.Image:
    """Snap near-solid alpha to solid and near-empty to empty (see SOLID_FROM)."""
    if alpha.mode != "L":
        raise ValueError("the matte must be a single-channel (L) image")
    return alpha.point(lambda a: 255 if a >= SOLID_FROM else 0 if a <= EMPTY_UP_TO else a)


def on_white(capture: Image.Image, alpha: Image.Image) -> Image.Image:
    """The capture composited onto white through the matte. Where alpha is 255
    the result is the capture's pixel exactly; where it is 0, white."""
    if capture.mode != "RGB":
        raise ValueError("the capture must be RGB")
    if alpha.mode != "L" or alpha.size != capture.size:
        raise ValueError("the matte must be L and the capture's size")
    return Image.composite(capture, Image.new("RGB", capture.size, WHITE), alpha)


def check_unaltered(capture: Image.Image, studio: Image.Image, alpha: Image.Image) -> Check:
    """Compare every pixel under the solid matte with the capture."""
    if capture.size != studio.size or alpha.size != capture.size:
        raise ValueError("capture, studio image and matte must have one size")
    hist = alpha.histogram()
    total = capture.width * capture.height
    solid = hist[255]
    edge = total - solid - hist[0]
    solid_mask = alpha.point(lambda a: 255 if a == 255 else 0)
    # Any channel that differs under the solid matte is an altered pixel.
    diff = ImageChops.difference(capture.convert("RGB"), studio.convert("RGB"))
    r, g, b = diff.split()
    changed = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda d: 255 if d else 0)
    altered = ImageChops.multiply(changed, solid_mask).histogram()[255]
    return Check(solid=solid, edge=edge, altered=altered, coverage=(solid + edge) / total if total else 0.0)


def cut(capture: Image.Image, matter: Matter) -> tuple[Image.Image, Image.Image, Check]:
    """Matte the capture, cut it out onto white and check it: the studio
    image, the cleaned matte it was made with, and the check. Raises
    Unaltered when the check fails, so a bad cut-out is never shown."""
    capture = capture.convert("RGB")  # our own copy: the caller's image is never touched
    # The model gets a copy too: whatever it does to its input in place
    # never reaches the pixels composited and checked here.
    alpha = matter.alpha(capture.copy())
    if alpha.size != capture.size:
        alpha = alpha.resize(capture.size, Image.Resampling.BILINEAR)
    alpha = clean_matte(alpha.convert("L"))
    out = on_white(capture, alpha)
    check = check_unaltered(capture, out, alpha)
    if not check.ok:
        raise Unaltered(f"studio check failed: {check.altered} altered solid pixels, coverage {check.coverage:.1%}")
    return out, alpha, check


def studio(capture: Image.Image, matter: Matter) -> tuple[Image.Image, Check]:
    """``cut`` without the matte."""
    out, _, check = cut(capture, matter)
    return out, check
