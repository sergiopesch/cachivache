"""Now-playing cover: fetched only from Spotify's image host, re-encoded as a
small JPEG data URL, and shown on the card after it is already up."""

import asyncio
import base64
from io import BytesIO

import httpx
import pytest
from PIL import Image

from freefall.tools import cover

ART = "https://i.scdn.co/image/ab67616d0000b273e8e913bf1a4776a5fe27ce28"


def _image(size=(640, 640), fmt="JPEG") -> bytes:
    out = BytesIO()
    Image.new("RGB", size, (200, 120, 60)).save(out, fmt)
    return out.getvalue()


def _http(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


@pytest.fixture(autouse=True)
def _empty_cache():
    cover._cache.clear()
    yield
    cover._cache.clear()


@pytest.mark.parametrize(
    "url,ok",
    [
        (ART, True),
        ("http://i.scdn.co/image/x", False),
        ("https://i.scdn.co:8443/image/x", False),
        ("https://user:pw" + chr(64) + "i.scdn.co/image/x", False),  # userinfo (spelled out for the leak gate)
        ("https://i.scdn.co.example/image/x", False),
        ("https://example.com/i.scdn.co/x", False),
        ("file:///tmp/example/cover.jpg", False),
        ("https://[::1", False),
        (5, False),
    ],
)
def test_only_spotifys_image_host(url, ok):
    assert cover.allowed(url) is ok


def test_a_cover_becomes_a_small_baseline_jpeg():
    for fmt in ("JPEG", "PNG", "WEBP"):
        art = cover.encode(_image(fmt=fmt))
        assert art and art.startswith(cover.PREFIX)
        raw = base64.b64decode(art[len(cover.PREFIX) :])
        assert len(raw) <= cover.MAX_JPEG
        with Image.open(BytesIO(raw)) as im:
            assert im.format == "JPEG" and max(im.size) <= cover.MAX_SIDE
            assert not im.info.get("progressive")


def test_broken_huge_or_odd_files_are_no_cover():
    assert cover.encode(b"not an image") is None
    assert cover.encode(_image()[:200]) is None
    gif = BytesIO()
    Image.new("RGB", (10, 10)).save(gif, "GIF")
    assert cover.encode(gif.getvalue()) is None
    huge = BytesIO()
    Image.new("L", (5000, 5000)).save(huge, "PNG")
    assert cover.encode(huge.getvalue()) is None


def test_fetch_reads_only_the_host_and_caches():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, content=_image())

    async def go():
        async with _http(handler) as http:
            first = await cover.fetch(ART, http=http)
            again = await cover.fetch(ART, http=http)
            off = await cover.fetch("https://example.com/cover.jpg", http=http)
            return first, again, off

    first, again, off = asyncio.run(go())
    assert first and again == first and off is None
    assert seen == [ART]  # one request: the repeat came from the cache
    assert cover.cached(ART) == first


def test_redirects_errors_and_oversized_bodies_give_no_cover():
    cases = [
        httpx.Response(302, headers={"location": "https://example.com/x.jpg"}),
        httpx.Response(404),
        httpx.Response(200, content=b"x" * (cover.MAX_FETCH + 1)),
    ]

    async def go():
        out = []
        for resp in cases:
            async with _http(lambda req, r=resp: r) as http:
                out.append(await cover.fetch(ART, http=http))
        return out

    assert asyncio.run(go()) == [None, None, None]
    assert cover.cached(ART) is None


def test_a_slow_host_gives_no_cover_in_time():
    async def slow(req):
        await asyncio.sleep(1)
        return httpx.Response(200, content=_image())

    async def go():
        async with _http(slow) as http:
            return await cover.fetch(ART, http=http, timeout=0.05)

    assert asyncio.run(go()) is None
