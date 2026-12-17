"""Album art for the now-playing card (#267, #292).

The music app reports an https cover URL. The stage never loads remote
images, so the brain fetches the cover from Spotify's image host only,
decodes it with Pillow and re-encodes it as a small baseline JPEG data URL
(at most 320 x 320 and 96 KiB), which is the only picture a card may carry.
Any failure means no cover: the card keeps its record placeholder.
"""

from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from http.cookiejar import CookieJar, DefaultCookiePolicy
from io import BytesIO
from urllib.parse import urlsplit

import httpx

ART_HOSTS = frozenset({"i.scdn.co"})
MAX_FETCH = 2 << 20  # compressed bytes read from the host
MAX_PIXELS = 4096 * 4096  # refuse anything larger before decoding
MAX_SIDE = 320
MAX_JPEG = 96 * 1024
TIMEOUT_S = 1.5
PREFIX = "data:image/jpeg;base64,"

_cache: OrderedDict[str, str] = OrderedDict()  # url -> data URL, newest last
CACHE_SIZE = 16
_pool: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}


def allowed(url: object, hosts: frozenset[str] = ART_HOSTS) -> bool:
    """An https URL on Spotify's image host (or one of ``hosts``), with no
    credentials or port."""
    if not isinstance(url, str) or len(url) > 512:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in hosts
        and port is None
        and not parts.username
        and not parts.password
    )


def encode(raw: bytes, side: int = MAX_SIDE, limit: int = MAX_JPEG, jpeg_pixels: int = MAX_PIXELS) -> str | None:
    """A JPEG data URL of at most ``side`` square and ``limit`` bytes, or None.
    ``jpeg_pixels`` may raise the size cap for a JPEG source only: a JPEG is
    decoded at a reduced scale (``draft``), so a large one stays cheap."""
    from PIL import Image

    try:
        with Image.open(BytesIO(raw)) as im:
            if im.format not in ("JPEG", "PNG", "WEBP"):
                return None
            if im.width * im.height > (max(jpeg_pixels, MAX_PIXELS) if im.format == "JPEG" else MAX_PIXELS):
                return None
            im.draft("RGB", (side, side))  # JPEG: decode at a reduced scale
            rgb = im.convert("RGB")
        rgb.thumbnail((side, side))
        for quality in (82, 70, 55, 40):
            out = BytesIO()
            rgb.save(out, "JPEG", quality=quality, progressive=False)
            if out.tell() <= limit:
                return PREFIX + base64.b64encode(out.getvalue()).decode("ascii")
    except Exception:  # a broken or hostile file is simply no cover
        return None
    return None


def _client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    c = _pool.get(loop)
    if c is None or c.is_closed:
        for old in [k for k in _pool if k.is_closed()]:
            _pool.pop(old, None)
        # No cookies kept or sent back: the image host gets no session.
        jar = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
        c = _pool[loop] = httpx.AsyncClient(follow_redirects=False, cookies=jar)
    return c


def cached(url: object) -> str | None:
    """The cover already fetched for ``url``, so a repeat shows it at once."""
    if not isinstance(url, str):
        return None
    hit = _cache.get(url)
    if hit is not None:
        _cache.move_to_end(url)
    return hit


async def fetch(
    url: str,
    *,
    http: httpx.AsyncClient | None = None,
    timeout: float = TIMEOUT_S,
    hosts: frozenset[str] = ART_HOSTS,
    side: int = MAX_SIDE,
    limit: int = MAX_JPEG,
    cache: OrderedDict[str, str] | None = None,
    cache_size: int = CACHE_SIZE,
    why: list[str] | None = None,
    jpeg_pixels: int = MAX_PIXELS,
) -> str | None:
    """The cover at ``url`` as a JPEG data URL, or None. Cached by URL.
    ``hosts``, ``side``, ``limit`` and ``cache`` let another kind of picture
    (product thumbnails) use the same guarded route with its own bounds.
    ``why`` collects a short reason for a failure (a status, "timeout"; never
    the URL), so a log can say why a picture is missing."""

    def no(reason: str) -> None:
        if why is not None:
            why.append(reason)

    _cache = globals()["_cache"] if cache is None else cache
    if not allowed(url, hosts):
        return None
    hit = _cache.get(url)
    if hit is not None:
        _cache.move_to_end(url)
        return hit
    http = http or _client()
    try:
        async with asyncio.timeout(timeout):
            async with http.stream("GET", url, follow_redirects=False) as resp:
                if resp.status_code != 200:
                    return no(f"status {resp.status_code}")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_FETCH:
                        return no("too large")
            art = await asyncio.to_thread(encode, bytes(body), side, limit, jpeg_pixels)
    except TimeoutError:
        return no("timeout")
    except httpx.HTTPError as e:
        return no(type(e).__name__)
    if art is None:
        no("not a picture within the bounds")
    else:
        _cache[url] = art
        while len(_cache) > cache_size:
            _cache.popitem(last=False)
    return art
