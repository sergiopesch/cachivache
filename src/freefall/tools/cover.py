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


def allowed(url: object) -> bool:
    """An https URL on Spotify's image host, with no credentials or port."""
    if not isinstance(url, str) or len(url) > 512:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname in ART_HOSTS
        and port is None
        and not parts.username
        and not parts.password
    )


def encode(raw: bytes) -> str | None:
    """A JPEG data URL of at most MAX_SIDE square and MAX_JPEG bytes, or None."""
    from PIL import Image

    try:
        with Image.open(BytesIO(raw)) as im:
            if im.width * im.height > MAX_PIXELS or im.format not in ("JPEG", "PNG", "WEBP"):
                return None
            im.draft("RGB", (MAX_SIDE, MAX_SIDE))  # JPEG: decode at a reduced scale
            rgb = im.convert("RGB")
        rgb.thumbnail((MAX_SIDE, MAX_SIDE))
        for quality in (82, 70, 55):
            out = BytesIO()
            rgb.save(out, "JPEG", quality=quality, progressive=False)
            if out.tell() <= MAX_JPEG:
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


async def fetch(url: str, *, http: httpx.AsyncClient | None = None, timeout: float = TIMEOUT_S) -> str | None:
    """The cover at ``url`` as a JPEG data URL, or None. Cached by URL."""
    if not allowed(url):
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
                    return None
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_FETCH:
                        return None
            art = await asyncio.to_thread(encode, bytes(body))
    except (TimeoutError, httpx.HTTPError):
        return None
    if art is not None:
        _cache[url] = art
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return art
