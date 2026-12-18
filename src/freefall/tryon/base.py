"""What every try-on provider looks like to the rest of the brain.

A provider gets two pictures, the person and the garment, and returns one
picture of the person wearing it, framed like the person picture it was
given. It never sees more than that: no name, no sizes, no shop link.
What it returns is treated as a proposal only: tryon/back.py puts it back
into Sergio's own photo so that his face, hair and everything outside the
clothing stay his real pixels.
"""

from __future__ import annotations

from typing import Protocol

CATEGORIES = ("auto", "tops", "bottoms", "one-pieces")


class TryOnError(Exception):
    """The provider gave no usable picture. The message is safe to show."""


class Provider(Protocol):
    name: str

    async def wear(self, person: bytes, garment: bytes, category: str = "auto") -> bytes:
        """``person`` and ``garment`` are JPEG or PNG bytes; the answer is
        JPEG or PNG bytes. Raises TryOnError."""
        ...


def data_uri(image: bytes) -> str:
    import base64

    if image[:3] == b"\xff\xd8\xff":
        kind = "jpeg"
    elif image[:8] == b"\x89PNG\r\n\x1a\n":
        kind = "png"
    else:
        raise TryOnError("try-on: the picture is neither JPEG nor PNG")
    return f"data:image/{kind};base64," + base64.b64encode(image).decode("ascii")


def from_data_uri(value: object, limit: int = 32 * 1024 * 1024) -> bytes:
    """The bytes of a base64 image data URI, or TryOnError."""
    import base64
    import binascii

    if not isinstance(value, str) or not value.startswith("data:image/"):
        raise TryOnError("try-on: the answer is not an image")
    head, sep, body = value.partition(";base64,")
    if not sep or len(body) > limit * 4 // 3 + 4:
        raise TryOnError("try-on: the answer is not an image")
    try:
        return base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise TryOnError("try-on: the answer is not an image") from None
