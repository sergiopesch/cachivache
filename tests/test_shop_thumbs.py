"""Product thumbnails (#439): fetched only from the listed image hosts,
re-encoded small, bounded per picture and per card, never holding the card."""

import asyncio
import base64
import random
from io import BytesIO

import httpx
import pytest
from PIL import Image

from freefall.server.cards import products_card
from freefall.shop import thumbs
from freefall.shop.record import Product
from freefall.tools import cover

IMG = "https://cdn.trychannel3.com/p/1.jpg"


def _image(size=(900, 1200), noise=False) -> bytes:
    im = Image.new("RGB", size, (200, 120, 60))
    if noise:
        rnd = random.Random(1)
        im.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(size[0] * size[1])])
    out = BytesIO()
    im.save(out, "JPEG", quality=95)
    return out.getvalue()


def _http(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


def _product(n=1, image=IMG):
    return Product(
        brand="Zara", name=f"Jacket {n}", url=f"https://buy.trychannel3.com/{n}", images=(image,) if image else ()
    )


@pytest.fixture(autouse=True)
def _empty_cache():
    thumbs._cache.clear()
    thumbs._failed.clear()
    cover._cache.clear()
    yield
    thumbs._cache.clear()
    thumbs._failed.clear()


def test_a_thumbnail_is_a_small_jpeg_within_the_bounds():
    async def run():
        async with _http(lambda r: httpx.Response(200, content=_image())) as http:
            return await thumbs.fetch([_product()], http=http)

    got = asyncio.run(run())
    art = got["https://buy.trychannel3.com/1"]
    assert art.startswith(cover.PREFIX) and len(art) <= thumbs.MAX_DATA_URL
    with Image.open(BytesIO(base64.b64decode(art[len(cover.PREFIX) :]))) as im:
        assert im.format == "JPEG" and max(im.size) <= thumbs.MAX_SIDE
    assert cover._cache == {}  # its own cache, not the album covers'


@pytest.mark.parametrize(
    "image",
    [
        "https://evil.example/p/1.jpg",
        "http://cdn.trychannel3.com/p/1.jpg",
        "https://cdn.trychannel3.com:8443/p/1.jpg",
        "https://cdn.trychannel3.com.evil.example/p/1.jpg",
        None,
    ],
)
def test_other_hosts_are_never_fetched(image):
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(200, content=_image())

    async def run():
        async with _http(handler) as http:
            return await thumbs.fetch([_product(image=image)], http=http)

    assert asyncio.run(run()) == {} and asked == []
    if image:
        assert len(thumbs.skipped_hosts([_product(image=image)])) == 1


def test_a_redirect_a_failure_or_a_picture_too_heavy_is_no_thumbnail():
    def handler(request):
        if request.url.path.endswith("/2.jpg"):
            return httpx.Response(302, headers={"Location": "https://evil.example/x.jpg"})
        if request.url.path.endswith("/3.jpg"):
            return httpx.Response(404)
        if request.url.path.endswith("/4.jpg"):
            return httpx.Response(200, content=b"not an image")
        return httpx.Response(200, content=_image())

    async def run():
        async with _http(handler) as http:
            items = [_product(n, f"https://cdn.trychannel3.com/p/{n}.jpg") for n in (1, 2, 3, 4)]
            return await thumbs.fetch(items, http=http)

    assert list(asyncio.run(run())) == ["https://buy.trychannel3.com/1"]
    # Noise that cannot fit the bound at any quality: nothing, never a cut picture.
    assert cover.encode(_image((240, 240), noise=True), thumbs.MAX_SIDE, 2000) is None


def test_at_most_twelve_and_the_whole_set_stays_under_the_card_bound(monkeypatch):
    async def run():
        async with _http(lambda r: httpx.Response(200, content=_image())) as http:
            items = [_product(n, f"https://cdn.trychannel3.com/p/{n}.jpg") for n in range(20)]
            return await thumbs.fetch(items, http=http)

    got = asyncio.run(run())
    assert len(got) == thumbs.MAX_THUMBS
    monkeypatch.setattr(thumbs, "MAX_TOTAL", 3 * max(len(a) for a in got.values()))
    assert len(thumbs._bounded(got)) == 3


def test_a_slow_host_does_not_hold_the_others():
    async def handler(request):
        if request.url.path.endswith("/2.jpg"):
            await asyncio.sleep(5)
        return httpx.Response(200, content=_image())

    async def run():
        async with _http(handler) as http:
            items = [_product(n, f"https://cdn.trychannel3.com/p/{n}.jpg") for n in (1, 2, 3)]
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            got = await thumbs.fetch(items, http=http, timeout=0.2, all_s=0.5)
            return got, loop.time() - t0

    got, took = asyncio.run(run())
    assert sorted(got) == ["https://buy.trychannel3.com/1", "https://buy.trychannel3.com/3"] and took < 1.0


def test_a_cancelled_batch_stops_its_downloads_and_starts_no_queued_one():
    started: list[str] = []

    async def run():
        release = asyncio.Event()

        async def handler(request):
            started.append(request.url.path)
            await release.wait()
            return httpx.Response(200, content=_image())

        async with _http(handler) as http:
            items = [_product(n, f"https://cdn.trychannel3.com/p/{n}.jpg") for n in range(1, 13)]
            before = asyncio.all_tasks()
            batch = asyncio.create_task(thumbs.fetch(items, http=http, timeout=5, all_s=5))
            while len(started) < thumbs.AT_ONCE:
                await asyncio.sleep(0.01)
            batch.cancel()
            with pytest.raises(asyncio.CancelledError):
                await batch
            left = asyncio.all_tasks() - before - {batch}
            release.set()
            await asyncio.sleep(0.05)
            return left

    left = asyncio.run(run())
    assert not left and len(started) == thumbs.AT_ONCE


def test_the_card_carries_thumb_only_where_one_was_made_and_a_repeat_has_it_at_once():
    async def run():
        async with _http(lambda r: httpx.Response(200, content=_image())) as http:
            return await thumbs.fetch([_product(1)], http=http)

    got = asyncio.run(run())
    items = products_card("jackets", [_product(1), _product(2, None)], thumbs=got)["data"]["items"]
    assert items[0]["thumb"].startswith(cover.PREFIX) and items[0]["image"] == IMG
    assert "thumb" not in items[1]
    assert "thumb" not in products_card("jackets", [_product(1)])["data"]["items"][0]
    # Fetched before: there with the items, no second fetch needed.
    assert thumbs.cached([_product(1), _product(2, None)]) == got


def test_a_picture_that_failed_is_not_asked_for_again_and_the_log_says_why(monkeypatch):
    asked = []

    def handler(request):
        asked.append(request.url.path)
        return httpx.Response(403)

    async def run():
        async with _http(handler) as http:
            items = [_product(1), _product(2, "https://cdn.trychannel3.com/p/2.jpg")]
            assert thumbs.missing(items)
            first = await thumbs.fetch(items, http=http)
            again = await thumbs.fetch(items, http=http)
            return items, first, again

    items, first, again = asyncio.run(run())
    assert first == {} and again == {} and len(asked) == 2  # one try each, no second round
    assert not thumbs.missing(items)  # so a repeat sends no second card
    assert thumbs.failures(items) == ["status 403 x2"]
    # Later it is worth another try.
    clock = thumbs.time.monotonic()
    monkeypatch.setattr(thumbs.time, "monotonic", lambda: clock + thumbs.FAILED_S + 1)
    assert thumbs.missing(items) and thumbs.failures(items) == []


def test_a_very_large_jpeg_original_still_gets_a_thumbnail_but_a_large_png_does_not():
    big = Image.new("RGB", (4200, 4725), (120, 90, 60))
    jpeg, png = BytesIO(), BytesIO()
    big.save(jpeg, "JPEG", quality=60)
    big.save(png, "PNG", compress_level=1)

    def handler(request):
        return httpx.Response(200, content=png.getvalue() if request.url.path.endswith("2.jpg") else jpeg.getvalue())

    async def run():
        async with _http(handler) as http:
            items = [_product(1), _product(2, "https://cdn.trychannel3.com/p/2.jpg")]
            return items, await thumbs.fetch(items, http=http, timeout=10, all_s=20)

    items, got = asyncio.run(run())
    assert list(got) == [items[0].url]
    im = Image.open(BytesIO(base64.b64decode(got[items[0].url].split(",", 1)[1])))
    assert max(im.size) == 240 and im.format == "JPEG"
    assert cover.encode(jpeg.getvalue()) is None  # album art keeps its own cap


def test_a_deadline_cannot_remove_a_cached_picture_behind_slow_downloads(monkeypatch):
    # One new picture makes the brain refresh the list. By then the
    # remaining download slots are all busy, ahead of the cached row.
    monkeypatch.setattr(thumbs, "AT_ONCE", 1)
    items = [_product(n, f"https://cdn.trychannel3.com/p/{n}.jpg") for n in (1, 2, 3)]
    kept = items[2].images[0]
    thumbs._cache[kept] = "already shown"
    requested = []

    async def fast_then_slow(url, **kwargs):
        requested.append(url)
        if url == IMG:
            return "new"
        await asyncio.Event().wait()

    monkeypatch.setattr(cover, "fetch", fast_then_slow)
    got = asyncio.run(thumbs.fetch(items, all_s=0.1))
    assert list(got.items()) == [(items[0].url, "new"), (items[2].url, "already shown")]
    assert requested == [IMG, items[1].images[0]]


@pytest.mark.parametrize("status", [200, 403])
def test_products_sharing_a_picture_use_one_download_but_keep_their_rows(status, monkeypatch):
    requested = []
    body = _image((80, 80))
    items = [_product(n) for n in range(1, 14)]

    async def handler(request):
        requested.append(str(request.url))
        await asyncio.sleep(0)  # the other rows arrive before this download completes
        return httpx.Response(status, content=body)

    async def run():
        async with _http(handler) as http:
            return await thumbs.fetch(items, http=http)

    got = asyncio.run(run())
    assert requested == [IMG]
    if status == 403:
        assert not got and not thumbs.missing(items)
        return
    assert list(got) == [p.url for p in items[:12]]
    assert len(set(got.values())) == 1
    # Repeating the JPEG still costs bytes on the stage wire.
    monkeypatch.setattr(thumbs, "MAX_TOTAL", 2 * len(got[items[0].url]))
    assert list(asyncio.run(run())) == [p.url for p in items[:2]]
    assert requested == [IMG]


def test_early_and_final_pictures_share_slots_and_the_ready_deadline(monkeypatch):
    active, peak, started = set(), [], []
    full = asyncio.Event()
    items = [_product(n, IMG + str(n)) for n in range(12)]

    async def slow(url, **kw):
        active.add(url)
        started.append(url)
        peak.append(len(active))
        if len(active) == thumbs.AT_ONCE:
            full.set()
        try:
            await asyncio.Future()
        finally:
            active.remove(url)

    async def run():
        early = asyncio.Queue()
        for row in items[:8]:
            early.put_nowait(row)
        task = asyncio.create_task(thumbs.fetch(items, early=early, all_s=0.01))
        await asyncio.wait_for(full.wait(), 2)
        await asyncio.sleep(0.03)  # a search longer than the final batch timeout
        assert not task.done()
        early.put_nowait(None)
        assert await asyncio.wait_for(task, 2) == {}

    monkeypatch.setattr(thumbs.cover, "fetch", slow)
    asyncio.run(run())
    assert max(peak) == len(started) == thumbs.AT_ONCE
    assert not active
