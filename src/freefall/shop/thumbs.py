"""Small pictures for the products card (#439).

The stage never loads a remote image, so the brain fetches each product's
first picture by the same guarded route as album art (``tools/cover.py``):
https only, no credentials or port, no redirects, no cookies, from a closed
list of the shops' own image hosts and the product-data API's, decoded with
Pillow and re-encoded as a baseline JPEG data URL (metadata dropped). A
picture over a bound is no picture, never a cut one. Nothing here holds the
card: priced items can start their downloads as the list fills. Any
remaining pictures arrive as one refresh.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from ..tools import cover
from .record import Product

# Where product pictures may come from: Channel3's image host and each shop's.
# Only hosts seen serving the pictures on the ThinkPad (17 Dec): the catalog's
# CDN (Zara, Uniqlo) and Burberry's own product pages. Any other host is
# named in the log (``skipped_hosts``), never fetched.
HOSTS = frozenset({"cdn.trychannel3.com", "media.assets.burberry.com"})
MAX_SIDE = 240
MAX_DATA_URL = 16 * 1024  # characters of one thumbnail's data URL
MAX_THUMBS = 12
MAX_TOTAL = 200 * 1024  # all thumbnails of one card (the card line stays under 256 KiB)
TIMEOUT_S = 1.5
ALL_S = 3.0  # the whole set: past this the card keeps what arrived
AT_ONCE = 6
# Burberry serves 4200 x 4725 JPEG originals (19.8 MP, up to 1 MB; measured
# 17 Dec, thumbnail in 70 ms median). Decoded at 1/8 scale, never in full.
JPEG_PIXELS = 32_000_000
# base64 grows bytes by 4/3: the JPEG itself may be this large.
_MAX_JPEG = (MAX_DATA_URL - len(cover.PREFIX)) * 3 // 4

_cache: OrderedDict[str, str] = OrderedDict()  # image url -> data URL
CACHE_SIZE = 96
# A picture that could not be had is not asked for again for a while: a
# repeated request must not fetch it, or show the same card twice, each time.
_failed: OrderedDict[str, tuple[float, str]] = OrderedDict()  # image url -> (when, why)
FAILED_S = 600.0


def _gave_up(url: str) -> str | None:
    hit = _failed.get(url)
    if hit is None:
        return None
    if time.monotonic() - hit[0] > FAILED_S:
        _failed.pop(url, None)
        return None
    return hit[1]


def cached(products: list[Product]) -> dict[str, str]:
    """product url -> thumbnail, for pictures fetched before (a repeated
    request shows them with the items)."""
    out: dict[str, str] = {}
    for p in products[:MAX_THUMBS]:
        hit = _cache.get(p.images[0]) if p.images else None
        if hit is not None:
            out[p.url] = hit
    return _bounded(out)


def missing(products: list[Product]) -> bool:
    """True when a fetch could add a picture: a product whose picture is on
    an allowed host, not cached yet and not just found unobtainable."""
    return any(
        p.images
        and cover.allowed(p.images[0], HOSTS)
        and _cache.get(p.images[0]) is None
        and _gave_up(p.images[0]) is None
        for p in products[:MAX_THUMBS]
    )


def _bounded(thumbs: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    total = 0
    for url, art in thumbs.items():
        if len(art) <= MAX_DATA_URL and total + len(art) <= MAX_TOTAL and len(out) < MAX_THUMBS:
            out[url] = art
            total += len(art)
    return out


async def fetch(
    products: list[Product],
    *,
    http=None,
    timeout: float = TIMEOUT_S,
    all_s: float = ALL_S,
    early: asyncio.Queue[Product | None] | None = None,
) -> dict[str, str]:
    """product url -> thumbnail data URL for the first ``MAX_THUMBS``
    products that have a picture on an allowed host. Failures are simply
    missing. When streaming, ``early`` carries stable rows already on the
    card. None marks the final list in ``products`` and starts its usual
    batch timeout, so a slow search cannot use up a late row's time."""
    gate = asyncio.Semaphore(AT_ONCE)
    pictures: dict[str, str] = {}

    async def one(url: str) -> None:
        why: list[str] = []
        async with gate:
            art = await cover.fetch(
                url,
                why=why,
                jpeg_pixels=JPEG_PIXELS,
                http=http,
                timeout=timeout,
                hosts=HOSTS,
                side=MAX_SIDE,
                limit=_MAX_JPEG,
                cache=_cache,
                cache_size=CACHE_SIZE,
            )
        if art:
            pictures[url] = art
        elif why:
            _failed[url] = (time.monotonic(), why[0])
            while len(_failed) > CACHE_SIZE:
                _failed.popitem(last=False)

    # Different products can share an image. Give each URL one place in
    # the queue, in card order. A picture already shown must survive the
    # batch deadline even if all download slots are busy.
    tasks = []
    seen: set[str] = set()

    def enqueue(p: Product) -> None:
        if not p.images:
            return
        url = p.images[0]
        if url in seen or not cover.allowed(url, HOSTS):
            return
        seen.add(url)
        if url in _cache:
            pictures[url] = _cache[url]
            _cache.move_to_end(url)
        elif _gave_up(url) is None:
            tasks.append(asyncio.create_task(one(url)))

    try:
        if early is not None:
            while (product := await early.get()) is not None:
                enqueue(product)
        rows = products[:MAX_THUMBS]
        for row in rows:
            enqueue(row)
        if tasks:
            await asyncio.wait(tasks, timeout=all_s)
    finally:
        # Stop or dismissal can also arrive while the search is still running.
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    # Count the bytes for every row, including shared pictures.
    return _bounded({p.url: pictures[p.images[0]] for p in rows if p.images and p.images[0] in pictures})


def failures(products: list[Product]) -> list[str]:
    """Why pictures on allowed hosts are missing, as "reason xN" (no URLs),
    for the log."""
    count: dict[str, int] = {}
    for p in products[:MAX_THUMBS]:
        why = _gave_up(p.images[0]) if p.images else None
        if why:
            count[why] = count.get(why, 0) + 1
    return [f"{why} x{n}" for why, n in sorted(count.items())]


def skipped_hosts(products: list[Product]) -> list[str]:
    """Image hosts not on the list (host names only), for the log: a shop
    that moves its pictures shows up here, not as a silent gap."""
    from urllib.parse import urlsplit

    hosts = set()
    for p in products[:MAX_THUMBS]:
        if p.images and not cover.allowed(p.images[0], HOSTS):
            try:
                hosts.add((urlsplit(p.images[0]).hostname or "?")[:60])
            except ValueError:
                hosts.add("?")
    return sorted(hosts)
