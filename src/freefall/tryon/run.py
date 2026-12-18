"""One try-on from start to finish: a studio photo and a shop product in,
the photo with the item on out (ADR 0004 step D).

The provider sees two pictures and nothing else: the photo cut 2:3 on white
and the shop's own product picture. What comes back goes through
tryon/back.py, so the result is Sergio's photo with only the garment's area
generated, or no result at all.

Where clothing is in his photo comes from ``parser()``: a local model that
reads the photo alone. None is installed yet (it is a download, so Sergio's
decision), and until one is, ``parser()`` raises and no photo is sent.
"""

from __future__ import annotations

import asyncio
import base64
import io
import re
import time
from collections import OrderedDict
from dataclasses import dataclass

from PIL import Image

from . import back
from .base import Provider, TryOnError

GARMENT_SIDE = 1024
GARMENT_BYTES = 600 * 1024
GARMENT_TIMEOUT_S = 4.0
PERSON_QUALITY = 95
RESULT_PIXELS = 40_000_000  # a provider's answer larger than this is not decoded

# Which band of the body a product covers (back.BANDS), from its name. A
# closed list: a product that names none of these is not tried on.
_KINDS = (
    (
        "one-pieces",
        r"trench|overcoat|long coat|car coat|duffle|parka|dress|jumpsuit|robe|gabardina|abrigo|vestido|mono",
    ),
    ("bottoms", r"jeans?|trousers?|chinos?|shorts?|joggers?|pants?|skirt|leggings?|vaqueros?|pantal[oó]n(?:es)?|falda"),
    (
        "tops",
        r"jacket|blazer|coat|bomber|gilet|vest|hoodie|sweatshirt|sweater|jumper|cardigan|knit|shirt|t-shirt|tee|polo|top|"
        r"fleece|puffer|chaqueta|cazadora|camisa|camiseta|sudadera|jersey|polo",
    ),
)
_cache: OrderedDict[str, str] = OrderedDict()


@dataclass(frozen=True)
class Worn:
    image: Image.Image  # the photo with the item on
    kept: back.Kept
    category: str
    provider: str
    ms: dict


def kind(name: str, asked: str = "") -> str:
    """The band a product covers, from its name (then from the request)."""
    for text in (name, asked):
        low = " ".join((text or "").casefold().split())
        for category, words in _KINDS:
            if re.search(rf"(?<![\w-])(?:{words})(?![\w-])", low):
                return category
    raise TryOnError("try-on: this item is not something I can put on a photo yet")


def provider(cfg, size: tuple[int, int] = back.SIZE) -> Provider:
    """The dedicated provider when its key is saved, else the general image
    model Sergio already has a key for."""
    key = cfg.api_key("fashn")
    if key:
        from .fashn import Fashn

        return Fashn(key)
    key = cfg.api_key("openai")
    if key:
        from .openai_edit import OpenAIEdit

        return OpenAIEdit(key, size)
    raise TryOnError("try-on: no try-on key saved (FASHN_API_KEY or OPENAI_API_KEY in the Cachivache keys window)")


def parser():
    """What maps the clothing in a photo: ``parse(studio, matte, category)``
    giving an L image of the photo's size, 255 where the garment of that
    band is. It must not go by colour and never sees a provider's answer.
    Raises back.NoMap while no such model is on the machine."""
    raise back.NoMap(back.NO_MAP)


async def garment(product) -> bytes:
    """The shop's picture of the product as JPEG bytes, through the same
    guarded route as card thumbnails (allowed image hosts only)."""
    from ..shop import thumbs
    from ..tools import cover

    why: list[str] = []
    for url in product.images[:2]:
        got = await cover.fetch(
            url,
            timeout=GARMENT_TIMEOUT_S,
            hosts=thumbs.HOSTS,
            side=GARMENT_SIDE,
            limit=GARMENT_BYTES,
            cache=_cache,
            cache_size=8,
            why=why,
            jpeg_pixels=thumbs.JPEG_PIXELS,
        )
        if got:
            return base64.b64decode(got.removeprefix(cover.PREFIX))
    raise TryOnError("try-on: the shop's picture of this item could not be read" + (f" ({why[0]})" if why else ""))


def _jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=PERSON_QUALITY, subsampling=0)
    return out.getvalue()


def _decode(raw: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(raw))
        if image.format not in ("PNG", "JPEG", "WEBP") or image.width * image.height > RESULT_PIXELS:
            raise TryOnError("try-on: the answer is not a picture I can use")
        image.load()
        return image.convert("RGB")
    except TryOnError:
        raise
    except Exception:
        raise TryOnError("try-on: the answer is not a picture I can use") from None


async def wear(photo, product, using: Provider, parse, asked: str = "", fetch=garment) -> Worn:
    """``photo`` is a studio.shoot.Photo (its ``studio`` image and ``matte``);
    ``product`` a shop.record.Product; ``parse`` what ``parser()`` gave.
    The clothing map is made before the provider is asked, so a photo that
    cannot be mapped is never sent. Raises TryOnError (back.Misaligned
    included) when there is no result that keeps the photo."""
    t0 = time.monotonic()
    category = kind(product.name, asked)
    framed, worn, cloth = await asyncio.gather(
        asyncio.to_thread(back.frame, photo.studio, photo.matte),
        asyncio.to_thread(parse, photo.studio, photo.matte, category),
        fetch(product),
    )
    if worn is None:
        raise back.Misaligned("try-on: I cannot tell where the clothing is in this photo")
    person = await asyncio.to_thread(_jpeg, framed.image)
    t1 = time.monotonic()
    raw = await using.wear(person, cloth, category)
    t2 = time.monotonic()

    def finish():
        return back.back(photo.studio, photo.matte, framed, _decode(raw), category, worn)

    image, kept = await asyncio.to_thread(finish)
    t3 = time.monotonic()
    ms = {
        "prepare": (t1 - t0) * 1000,
        "provider": (t2 - t1) * 1000,
        "back": (t3 - t2) * 1000,
        "total": (t3 - t0) * 1000,
    }
    return Worn(image, kept, category, using.name, ms)
