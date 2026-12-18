"""Try-on with OpenAI's image edit endpoint (API reference read 17 Dec 2026).

``POST /v1/images/edits`` (JSON) takes the person picture and the garment
picture as two ``images`` and a prompt, and returns one picture as
``b64_json``. It is a general image model, not a try-on model: it may
redraw more than the clothes, so its answer is only ever shown after
tryon/back.py has put it back into the real photo and the face check there
passed. It is here because Sergio already has an OpenAI key; FASHN is the
dedicated provider.
"""

from __future__ import annotations

import base64
import binascii
import time

import httpx

from ..providers._http import client
from .base import CATEGORIES, TryOnError, data_uri

URL = "https://api.openai.com"
MODEL = "gpt-image-2.6-sunburst"
TIMEOUT = httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0)

PROMPT = (
    "Image 1 is a full-length photo of a person on a white background. Image 2 is a product photo of {what}. "
    "Edit image 1 so the person wears the item from image 2, with realistic fit, drape and fabric. "
    "Change only the clothing that the item replaces. Keep the person's face, hair, skin, hands, body shape, "
    "pose, position, scale, framing and the plain white background exactly as they are in image 1. "
    "Do not beautify, slim, reshape or relight the person. Keep the item's colour, pattern, logo and details "
    "exactly as in image 2."
)
WHAT = {
    "auto": "a garment",
    "tops": "a top or jacket",
    "bottoms": "trousers or a skirt",
    "one-pieces": "a one-piece garment",
}


def body(
    person: bytes,
    garment: bytes,
    size: tuple[int, int],
    category: str = "auto",
    model: str = MODEL,
    quality: str = "medium",
) -> dict:
    if category not in CATEGORIES:
        raise TryOnError(f"try-on: unknown category {category!r}")
    w, h = size
    if w % 16 or h % 16 or not 1 / 3 <= w / h <= 3:
        raise TryOnError("try-on: the picture size must be a multiple of 16 on both sides")
    return {
        "model": model,
        "images": [{"image_url": data_uri(person)}, {"image_url": data_uri(garment)}],
        "prompt": PROMPT.format(what=WHAT[category]),
        "size": f"{w}x{h}",
        "quality": quality,
        "input_fidelity": "high",
        "background": "opaque",
        "output_format": "png",
        "n": 1,
    }


class OpenAIEdit:
    name = "openai"

    def __init__(self, key: str, size: tuple[int, int], model: str = MODEL, quality: str = "medium"):
        if not key:
            raise TryOnError("try-on: no OpenAI key")
        self._key = key
        self.size = size
        self.model = model
        self.quality = quality
        self.ms: dict[str, float] = {}

    async def wear(self, person: bytes, garment: bytes, category: str = "auto") -> bytes:
        t0 = time.monotonic()
        try:
            resp = await client(URL).post(
                URL + "/v1/images/edits",
                json=body(person, garment, self.size, category, self.model, self.quality),
                headers={"authorization": f"Bearer {self._key}"},
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise TryOnError(f"try-on: OpenAI unreachable ({type(exc).__name__})") from None
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if resp.status_code != 200 or not isinstance(payload, dict):
            code = ""
            err = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(err, dict) and isinstance(err.get("code"), str) and err["code"].replace("_", "").isalnum():
                code = " " + err["code"][:40]
            raise TryOnError(f"try-on: OpenAI HTTP {resp.status_code}{code}")
        data = payload.get("data")
        b64 = data[0].get("b64_json") if isinstance(data, list) and data and isinstance(data[0], dict) else None
        if not isinstance(b64, str):
            raise TryOnError("try-on: OpenAI answered without a picture")
        try:
            out = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            raise TryOnError("try-on: OpenAI answered without a picture") from None
        self.ms = {"total": (time.monotonic() - t0) * 1000}
        return out
