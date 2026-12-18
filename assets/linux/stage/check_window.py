"""Exercise the actual stage with fictional cards on an isolated display."""

import argparse
import itertools
import json
import math
import re
import statistics
import time
from contextlib import redirect_stderr
from io import StringIO
from itertools import chain, permutations
from threading import Event

from cachivache_desktop.stage_page import receive_script
from cachivache_desktop.stage_window import Adw, GLib, StageWindow, WebKit
from gi.repository import Gdk, Gio


def wait_for(condition):
    deadline = time.monotonic() + 5
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("No response from the stage")
        GLib.MainContext.default().iteration(False)
        time.sleep(0.001)


def card(kind, title, **data):
    return dict(type="card", v=1, id=kind, kind=kind, state="ready", private=True, title=title, data=data, actions=[])


def snapshot(view):
    """Only the synthetic web view, never the desktop or the running app."""
    replies = []
    view.get_snapshot(
        WebKit.SnapshotRegion.VISIBLE,
        WebKit.SnapshotOptions.NONE,
        None,
        lambda _view, result, *_: replies.append(result),
    )
    wait_for(lambda: replies)
    return view.get_snapshot_finish(replies[0])


def luminance(image):
    downloader = Gdk.TextureDownloader.new(image)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    pixels, stride = downloader.download_bytes()
    data = pixels.get_data()

    def linear(value):
        x = value / 255
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

    def at(x, y):
        start = y * stride + x * 4
        red, green, blue = map(linear, data[start : start + 3])
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    return at


def check_contrast(view, evaluate, targets):
    # Compare the same pixels with and without the ink. The glass, gradients
    # and button backgrounds stay in place. CSS colours alone miss occlusion.
    wait_for(lambda: evaluate("!document.getAnimations().length"))
    selectors = json.dumps(list(targets))
    bounds = f"""JSON.stringify({selectors}.map(selector => {{
        const node = document.querySelector(selector);
        const {{left, top, right, bottom}} = node.getBoundingClientRect();
        return [left / innerWidth, top / innerHeight, right / innerWidth, bottom / innerHeight];
    }}))"""
    boxes = json.loads(evaluate(bounds, text=True))
    ink = snapshot(view)
    try:
        evaluate(f"for (const s of {selectors}) document.querySelector(s).style.visibility = 'hidden'; true")
        paper = snapshot(view)
        assert json.loads(evaluate(bounds, text=True)) == boxes, "Layout changed during contrast check"
    finally:
        evaluate(f"for (const s of {selectors}) document.querySelector(s).style.removeProperty('visibility'); true")
    w, h = ink.get_width(), ink.get_height()
    assert (w, h) == (paper.get_width(), paper.get_height())
    foreground, background = luminance(ink), luminance(paper)
    for (name, threshold), (left, top, right, bottom) in zip(targets.values(), boxes, strict=True):
        assert 0 <= left < right <= 1 and 0 <= top < bottom <= 1, f"{name} outside viewport"
        count = 0
        for y in range(round(top * h), round(bottom * h)):
            for x in range(round(left * w), round(right * w)):
                a, b = foreground(x, y), background(x, y)
                if (max(a, b) + 0.05) / (min(a, b) + 0.05) >= threshold:
                    count += 1
        # Require several painted pixels, allowing anti-aliased edges.
        print(f"{name} contrast ≥ {threshold}:1 in {count} pixels")
        assert count >= 8, f"{name} missing or faint"


def check_answer(show, evaluate):
    """Partial text and sources grow downwards without moving the reader's first line."""
    answer = card("answer", "How do I care for wool?", text="")
    show(answer | {"state": "pending"})
    wait_for(lambda: evaluate("!document.getAnimations().length"))
    evaluate("document.querySelector('#focus .cc-close').focus(); true")

    def positions():
        script = """JSON.stringify(['h2', '.cc-close', '.cc-loading, .cc-message'].map(s => {
            const rect = document.querySelector('#focus article').querySelector(s).getBoundingClientRect();
            return [rect.x, rect.y];
        }))"""
        return json.loads(evaluate(script, text=True))

    start = positions()
    sources = [{"title": "Wool care", "url": "https://example.org/wool"}]
    for n in (1, 4, 15, 48):
        text = "Leave it flat to dry. " * n
        show(answer | {"data": {"text": text, "sources": sources if n >= 15 else []}})
        assert evaluate("document.activeElement.matches('#focus .cc-close')")
        assert evaluate(
            "document.querySelectorAll('article').length === 1 && !document.querySelector('article').getAnimations().length"
        )
        current = positions()
        assert current == start, (start, current)
        assert evaluate("document.querySelector('#focus .cc-message').textContent", text=True) == text
        if n == 1:
            evaluate("""
                (() => {
                    const words = document.querySelector('#focus .cc-message').firstChild;
                    getSelection().setBaseAndExtent(words, 9, words, 20);
                })()
            """)
        assert evaluate("getSelection().toString() === 'flat to dry'"), "Streaming cleared the selected words"
    assert evaluate("document.querySelectorAll('#focus .cc-sources').length === 1")
    evaluate("window.scrollTo(0, document.documentElement.scrollHeight); true")
    wait_for(lambda: evaluate("window.scrollY > 0"))
    offset = evaluate("window.scrollY", text=True)
    show(answer | {"data": {"text": "Leave it flat to dry. " * 52, "sources": sources}})
    assert evaluate("window.scrollY", text=True) == offset
    assert evaluate("document.activeElement.matches('#focus .cc-close')")
    # A retry can replace a partial answer under the same ID.
    show(answer | {"data": {"text": "Check the label first."}})
    assert evaluate("document.querySelector('#focus .cc-message').textContent === 'Check the label first.'")
    assert evaluate("!document.querySelector('#focus .cc-sources') && getSelection().isCollapsed")


def check_playback(show, evaluate, track):
    """A private Playing card fills in without moving its controls or replaying entry."""
    playlist = "Quiet evenings by the north coast"
    playing = card(
        "info",
        playlist,
        variant="now_playing",
        track=playlist,
        artists=[],
        album="Playlist",
        status="Playing",
        source="Spotify",
    )
    show(playing)
    wait_for(lambda: evaluate("!document.getAnimations().length"))
    assert evaluate("document.querySelector('#focus .cc-close').focus(); !!document.querySelector('.cc-record')")

    def bounds():
        script = """JSON.stringify(['article', '.cc-cover', '.cc-close', '.cc-playback'].map(s => {
            const {x, y, width, height} = document.querySelector('#focus ' + s).getBoundingClientRect();
            return [x, y, width, height];
        }))"""
        return json.loads(evaluate(script, text=True))

    initial = bounds()
    artwork = evaluate("document.createElement('canvas').toDataURL('image/jpeg')", text=True)
    covered = track | {"data": {**track["data"], "artwork": artwork}}
    for update in (track, covered):
        if "artwork" in update["data"]:
            assert evaluate("""
                getSelection().selectAllChildren(document.querySelector('#focus .cc-artist'));
                !getSelection().isCollapsed
            """)
        show(update)
        if "artwork" in update["data"]:
            wait_for(lambda: evaluate("!!document.querySelector('#focus .cc-cover img')"))
            assert evaluate("getSelection().toString()", text=True) == ", ".join(track["data"]["artists"]), (
                "Late cover cleared the selected artist"
            )
        assert evaluate(
            "document.querySelectorAll('article').length === 1 && !document.querySelector('article').getAnimations().length"
        )
        assert evaluate("document.activeElement.matches('#focus .cc-close')")
        assert evaluate("document.querySelector('#focus h2').textContent", text=True) == track["title"]
        artists = evaluate("document.querySelector('#focus .cc-artist').textContent", text=True)
        assert artists == ", ".join(track["data"]["artists"])
        current = bounds()
        assert current == initial, (initial, current)
    evaluate("window.loadedCover = document.querySelector('#focus .cc-cover img'); true")
    show(covered)
    assert evaluate("window.loadedCover === document.querySelector('#focus .cc-cover img')")
    evaluate("delete window.loadedCover")
    show(track)
    assert evaluate("!!document.querySelector('#focus .cc-record') && !document.querySelector('#focus .cc-cover img')")
    show(track | {"data": {**track["data"], "status": "Paused"}})
    assert evaluate("document.querySelector('#focus .cc-playback').textContent.includes('Paused')")
    evaluate("document.activeElement.blur(); true")


def working_timings(stage, show, evaluate, scheme, case):
    """Measure the first Working caption, with or without an earlier result."""
    shop = card("products", "Jackets", items=jacket_items())
    working = card("status", "", variant="working", label="weather") | {"state": "pending", "private": False}
    first = case == "first"
    for sample in range(1 if first else 24):
        if first:
            assert not stage.window.get_visible() and not stage.state.live
        else:
            stage.clear()
        if case == "shop":
            with redirect_stderr(StringIO()):
                show(shop)
        # Start at the host, excluding the brain and transport. The stage
        # removes the synthetic timestamp before sending the card to WebKit.
        with redirect_stderr(StringIO()) as log:
            working["data"]["accepted_mono_us"] = time.monotonic_ns() // 1000
            show(working)
        assert evaluate("document.querySelector('#focus .cc-working h2').textContent === 'Checking the weather…'")
        count = 12 if case == "shop" else 0
        assert evaluate(f"document.querySelectorAll('#rail .cc-product').length === {count}")
        report = log.getvalue().strip()
        assert re.fullmatch(
            r"stage: card status pending painted in [0-9]+ ms first_callback=[0-9]+\.[0-9] ms "
            r"frame_gap=[0-9]+\.[0-9] ms\nstage: working card acceptance to paint [0-9]+\.[0-9] ms",
            report,
        ), "Expected one Working timing pair"
        if first or sample >= 4:
            assert stage.window.get_mapped()
            print(f"{scheme.value_nick} working {case}")
            print(report)


def shop_timings(show, evaluate, scheme, batches):
    """Compare pictures in the first result with pictures filling in a priced list."""
    working = card("status", "", variant="working", label="shopping") | {
        "id": "products",
        "state": "pending",
        "private": False,
    }
    rows = [dict(name=f"Jacket {i + 1}", brand="North Street", price="£65", sizes=["S", "M", "L"]) for i in range(12)]
    for case in ("together", "late"):
        times = []
        callbacks = []
        gaps = []
        first = following = 0
        for sample in range(22):
            # Give every picture its own bit pattern, even across themes. Generate outside the timed update.
            pictures = json.loads(
                evaluate(
                    f"""JSON.stringify(Array.from({{length: 12}}, (_, i) => {{
                      const c = document.createElement("canvas");
                      c.width = 240; c.height = 180;
                      const ctx = c.getContext("2d");
                      const id = {next(batches) * 12} + i;
                      ctx.fillStyle = "#5146df";
                      ctx.fillRect(0, 0, 240, 180);
                      ctx.fillStyle = "white";
                      for (let bit = 0; bit < 11; bit++)
                        if (id & (1 << bit)) ctx.fillRect(12 + bit * 20, 40, 12, 100);
                      return c.toDataURL("image/jpeg");
                    }}))""",
                    text=True,
                )
            )
            items = [dict(row, thumb=jpeg) for row, jpeg in zip(rows, pictures, strict=True)]
            show(working)
            if case == "late":
                show(card("products", "Jackets", items=rows))
                assert evaluate("""(() => {
                    document.querySelector('#focus .cc-close').focus();
                    getSelection().selectAllChildren(document.querySelector('#focus .cc-product-name'));
                    return getSelection().toString() === 'Jacket 1';
                })()""")
            with redirect_stderr(StringIO()) as log:
                show(card("products", "Jackets", items=items))
            report = log.getvalue().strip()
            match = re.fullmatch(
                r"stage: card products ready painted in (\d+) ms "
                r"first_callback=(\d+\.\d+) ms frame_gap=(\d+\.\d+) ms "
                r"thumbnails=(\d+) thumbnails_next=(\d+) thumbnails_expected=12",
                report,
            )
            assert match, report
            # A late decode is a measurement. A missing picture is a failure.
            wait_for(lambda: evaluate("document.querySelectorAll('#focus .cc-thumb img').length === 12"))
            if case == "late":
                assert evaluate("""getSelection().toString() === 'Jacket 1'
                    && document.activeElement.matches('#focus .cc-close')""")
            if sample >= 2:
                elapsed, callback, gap, before, after = match.groups()
                times.append(int(elapsed))
                callbacks.append(float(callback))
                gaps.append(float(gap))
                first += int(before) == 12
                following += int(after) == 12
        viewport = evaluate("innerWidth + 'x' + innerHeight", text=True)
        p95 = sorted(times)[math.ceil(0.95 * len(times)) - 1]
        print(
            f"{viewport} {scheme.value_nick} {case} n={len(times)} median={statistics.median(times)} ms "
            f"p95={p95} ms first_callback_median={statistics.median(callbacks):.1f} ms "
            f"frame_gap_median={statistics.median(gaps):.1f} ms complete_first={first} complete_next={following}"
        )


def check_thumbnails(show, evaluate):
    """Only small inline JPEGs can replace the local shopping bag."""

    def jpeg(width):
        return evaluate(
            f"(() => {{ const c = document.createElement('canvas'); c.width = {width}; "
            "c.height = 180; return c.toDataURL('image/jpeg'); })()",
            text=True,
        )

    def bounds():
        return evaluate(
            """JSON.stringify(Array.from(document.querySelectorAll('#focus .cc-product, #focus .cc-thumb'),
            el => [el.offsetTop, el.offsetLeft, el.offsetWidth, el.offsetHeight]))""",
            text=True,
        )

    def check_log(items, count, cid="products"):
        # Replay after load so the stage reuses the images. The first
        # paint is allowed to precede a slow JPEG decoder.
        log = StringIO()
        with redirect_stderr(log):
            show(card("products", "Jackets", items=items) | {"id": cid})
        suffix = f" ms thumbnails={count} thumbnails_next={count} thumbnails_expected={count}"
        assert log.getvalue().strip().endswith(suffix), log.getvalue()

    remote = "https://shop.example/coat.jpg"
    item = dict(name="Cotton jacket", price="£69.99", sizes=["S", "M"], image=remote, url=remote)
    good = jpeg(240)
    thumbs = [good, remote, jpeg(241), good + "A" * 22000, "data:image/jpeg;base64,AAAA"]
    # Two updates in the same turn race the JPEG load event. A price
    # must preserve the pending picture. A different JPEG must replace it.
    assert evaluate("""(() => {
      const host = window.thumbHost = document.createElement("div");
      const canvas = document.createElement("canvas");
      const item = {name: "Jacket"};
      const second = {name: "Coat"};
      const data = {items: [item, second]};
      const draw = () => renderCard(host, {id: "shop", kind: "products", state: "pending", data});
      const frame = () => host.querySelector(".cc-thumb");
      canvas.width = 236;
      item.thumb = second.thumb = canvas.toDataURL("image/jpeg");
      draw();
      const original = frame();
      item.price = "£25";
      draw();
      if (frame() !== original || !frame().querySelector("svg") || !host.querySelector(".cc-price")) return false;
      canvas.width = 237;
      item.thumb = canvas.toDataURL("image/jpeg");
      draw();
      return frame() !== original && !!frame().querySelector("svg");
    })()"""), "Price update restarted a picture or a replacement reused the old one"
    wait_for(
        lambda: evaluate("""(() => {
      const pictures = window.thumbHost.querySelectorAll(".cc-thumb img");
      return pictures.length === 2 && pictures[0].naturalWidth === 237 && pictures[1].naturalWidth === 236;
    })()""")
    )
    evaluate("delete window.thumbHost")
    check_log([item] * len(thumbs), 0)
    assert evaluate("document.querySelectorAll('.cc-thumb svg').length === 5 && !document.querySelector('img,a')")
    wait_for(lambda: evaluate("!document.getAnimations().length"))
    empty = bounds()
    evaluate("""getSelection().selectAllChildren(document.querySelector('#focus .cc-product-name')); true""")
    assert evaluate("getSelection().toString() === 'Cotton jacket'")
    mixed = [dict(item, thumb=t) for t in thumbs]
    # Check a fresh load against the first frame even when decoding
    # finishes between that frame and the paint acknowledgement.
    evaluate("""(() => {
      const focus = document.querySelector("#focus");
      const observer = new MutationObserver(() => {
        observer.disconnect();
        requestAnimationFrame(() => {
          window.firstCount = focus.querySelectorAll(".cc-thumb img").length;
          requestAnimationFrame(() => {
            window.nextCount = focus.querySelectorAll(".cc-thumb img").length;
          });
        });
      });
      // The first JPEG can start loading in the existing bag.
      observer.observe(focus, {childList: true, subtree: true, attributeFilter: ["data-inline-jpeg"]});
    })()""")
    log = StringIO()
    with redirect_stderr(log):
        show(card("products", "Jackets", items=mixed))
    assert evaluate("getSelection().toString() === 'Cotton jacket'"), "Late pictures cleared the selected name"
    evaluate("getSelection().removeAllRanges(); true")
    first = evaluate("window.firstCount", text=True)
    following = evaluate("window.nextCount", text=True)
    assert first in ("0", "1") and following in ("0", "1")
    suffix = f" ms thumbnails={first} thumbnails_next={following} thumbnails_expected=1"
    assert log.getvalue().strip().endswith(suffix), log.getvalue()
    evaluate("delete window.firstCount; delete window.nextCount")
    wait_for(lambda: evaluate("document.querySelector('.cc-thumb img')?.naturalWidth === 240"))
    assert evaluate("document.querySelectorAll('.cc-thumb svg').length === 4 && !document.querySelector('a')")
    assert evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert bounds() == empty, "Product layout moved as pictures arrived"
    check_log(mixed, 1)
    # A changed picture must replace the old one, and a removal must
    # bring the bag back. A price change still updates the text.
    changed = [dict(item, thumb=jpeg(215)), *mixed[1:]]
    show(card("products", "Jackets", items=changed))
    wait_for(lambda: evaluate("document.querySelector('.cc-thumb img')?.naturalWidth === 215"))
    check_log([item] * len(thumbs), 0)
    assert evaluate("!document.querySelector('.cc-thumb img')")
    show(card("products", "Jackets", items=[dict(item, price="£42", thumb=good), *mixed[1:]]))
    wait_for(lambda: evaluate("document.querySelector('.cc-thumb img')?.naturalWidth === 240"))
    assert evaluate("document.querySelector('.cc-price').textContent === '£42'")
    evaluate("window.firstThumb = document.querySelector('.cc-thumb img'); true")
    show(card("products", "Jackets", items=[dict(item, thumb=good)] * 13))
    wait_for(lambda: evaluate("document.querySelectorAll('.cc-thumb img').length === 12"))
    check_log([dict(item, thumb=good)] * 13, 12)
    assert evaluate("!!document.querySelector('.cc-product:last-child .cc-thumb svg')")
    assert evaluate("window.firstThumb === document.querySelector('.cc-thumb img')")
    # A new search must not count the first list's pictures in the rail.
    check_log([item], 0, cid="second")
    assert evaluate("document.querySelectorAll('#rail .cc-thumb img').length === 12")
    check_log([item], 0)
    assert evaluate("!window.firstThumb.isConnected && !document.querySelector('.cc-thumb img')")
    evaluate("delete window.firstThumb")


def check_camera_dismiss(stage, show, evaluate, actions):
    """A tick between taking the button and activating it must not lose Dismiss."""
    stage.clear()
    show(card("camera", "Front · 1 of 3", phase="waiting", saving=False, hint="Step into view"))
    evaluate("window.poseClose = document.querySelector('#focus .cc-close'); poseClose.focus(); true")
    show(card("camera", "Front · 1 of 3", phase="steady", saving=False, hint="Hold still"))
    show(card("camera", "Front · 1 of 3", phase="countdown", saving=False, countdown=2))
    assert evaluate("""document.activeElement === poseClose &&
        document.querySelector('#focus .cc-lens').textContent === '2'""")
    show(card("camera", "Side · 2 of 3", phase="waiting", saving=False, hint="Turn to your side"))
    assert evaluate("""document.activeElement === poseClose &&
        document.querySelector('#focus h2').textContent === 'Side · 2 of 3' &&
        document.querySelector('#focus .cc-message').textContent === 'Turn to your side'""")
    evaluate("poseClose.click(); true")
    wait_for(lambda: bool(actions))
    assert actions == [("camera", "dismiss")]
    actions.clear()
    assert evaluate("!document.querySelector('#focus article')")
    stage.show({"type": "dismiss", "v": 1, "id": "camera"})

    # A shutter mode change must retire the old control.
    show(card("camera", "Front", phase="waiting", saving=False))
    evaluate("window.poseClose = document.querySelector('#focus .cc-close'); true")
    show(card("camera", "Front", phase="countdown", saving=True, countdown=1))
    assert evaluate("""!poseClose.isConnected &&
        document.querySelector('#focus .cc-mode').textContent === 'Auto shutter on'""")
    evaluate("poseClose.click(); delete window.poseClose")
    assert evaluate("!!document.querySelector('#focus .cc-camera')") and not actions
    stage.clear()


def studio_photos(evaluate, tint=81):
    photos = []
    for pose, width, height in (("front", 405, 720), ("side", 310, 620), ("back", 700, 410)):
        image = evaluate(
            f"""(() => {{
                const c = document.createElement("canvas");
                c.width = {width}; c.height = {height};
                const pen = c.getContext("2d");
                pen.fillStyle = "white"; pen.fillRect(0, 0, c.width, c.height);
                pen.fillStyle = "rgb({tint}, 90, 186)"; pen.fillRect(24, 24, c.width - 48, c.height - 48);
                return c.toDataURL("image/jpeg");
            }})()""",
            text=True,
        )
        photos.append(dict(pose=pose, image=image, width=width, height=height, unaltered=True))
    return photos


def studio_timings(show, evaluate, scheme, batches):
    """Measure the full set after the final camera step using fresh synthetic JPEGs."""
    done = card("camera", "Dry run: no photo saved", phase="done", saving=False)
    for n in range(24):
        photos = studio_photos(evaluate, 4 * next(batches))
        with redirect_stderr(StringIO()):
            show(done)
        preview = card("profile", "Studio view", photos=photos, saved=False) | {"id": "camera"}
        report, elapsed = time_pictures(show, evaluate, preview)
        if n >= 4:
            print(f"{scheme.value_nick} studio attachment={elapsed:.1f} ms")
            print(report)


def check_studio(stage, show, evaluate, *, contrast=False):
    """Use only synthetic colour panels. The last camera card becomes the private studio view."""
    photos = studio_photos(evaluate)

    def profile(items):
        return card("profile", "Studio view", photos=items, saved=False) | {"id": "camera"}

    # Without a Working caption, the first pose sets the position.
    # A long instruction wraps on narrow screens but the countdown
    # and Dismiss should stay where they were.
    front = "Front · 1 of 3"
    show(card("camera", front, phase="waiting", saving=False, hint="Step back so I can see all of you"))
    evaluate("document.querySelector('#focus .cc-close').focus(); true")
    close = "document.querySelector('#focus .cc-close').getBoundingClientRect().top"
    lens = "document.querySelector('#focus .cc-lens').getBoundingClientRect().top"
    if contrast:
        check_contrast(
            stage.view,
            evaluate,
            {
                "#focus .cc-camera .cc-message": ("Camera hint", 4.5),
                "#focus .cc-mode": ("Shutter mode", 4.5),
                "#focus .cc-close svg": ("Camera Dismiss", 3.0),
            },
        )
    close_top = float(evaluate(close, text=True))
    lens_top = float(evaluate(lens, text=True))
    for update in (
        card("camera", front, phase="countdown", saving=False, countdown=3),
        card("camera", "Back · 3 of 3", phase="waiting", saving=False, hint="Turn your back to the camera"),
        card("camera", "Dry run: no photo saved", phase="done", saving=False),
    ):
        show(update)
        assert evaluate("document.activeElement.matches('#focus .cc-close')")
        assert abs(float(evaluate(close, text=True)) - close_top) <= 1
        assert abs(float(evaluate(lens, text=True)) - lens_top) <= 1
    for count in (1, 2, 3):
        evaluate("""(() => {
          const focus = document.querySelector("#focus");
          window.studioBounds = () => JSON.stringify([...focus.querySelectorAll(".cc-portrait, figcaption, .cc-close")]
            .map(el => [el.offsetTop, el.offsetLeft, el.offsetWidth, el.offsetHeight]));
          const observer = new MutationObserver(() => {
            observer.disconnect();
            window.beforeStudioLoad = studioBounds();
            requestAnimationFrame(() => {
              window.firstStudio = focus.querySelectorAll(".cc-portrait img").length;
              requestAnimationFrame(() => {
                window.nextStudio = focus.querySelectorAll(".cc-portrait img").length;
              });
            });
          });
          observer.observe(focus, {childList: true, subtree: true});
        })()""")
        log = StringIO()
        with redirect_stderr(log):
            show(profile(photos[:count]))
        assert abs(float(evaluate(close, text=True)) - close_top) <= 1
        first = evaluate("window.firstStudio", text=True)
        following = evaluate("window.nextStudio", text=True)
        suffix = f" thumbnails={first} thumbnails_next={following} thumbnails_expected={count}"
        assert log.getvalue().strip().endswith(suffix), log.getvalue()
        wait_for(lambda n=count: evaluate(f"document.querySelectorAll('.cc-portrait img').length === {n}"))
        assert evaluate("studioBounds() === beforeStudioLoad"), "The studio layout moved as the photos loaded"
        assert evaluate("""document.querySelectorAll('article').length === 1
            && document.activeElement.matches('#focus .cc-close')
            && document.querySelector('#focus article').dataset.private === 'true'
            && document.querySelector('#focus .cc-muted').textContent === 'Dry run · Nothing saved'
            && document.documentElement.scrollWidth <= innerWidth
            && document.querySelector('#focus article').getBoundingClientRect().bottom <= innerHeight
            && [...document.querySelectorAll('.cc-portrait img')].every(img => getComputedStyle(img).objectFit === 'contain')
        """)
        labels = evaluate("[...document.querySelectorAll('figcaption')].map(el => el.textContent).join(' ')", text=True)
        assert labels == " ".join(p["pose"].title() for p in photos[:count])

    evaluate(
        "delete window.studioBounds; delete window.beforeStudioLoad; delete window.firstStudio; delete window.nextStudio"
    )
    if contrast:
        check_contrast(
            stage.view,
            evaluate,
            {
                "#focus .cc-studio figure:first-child figcaption": ("Front caption", 4.5),
                "#focus .cc-studio figure:nth-child(2) figcaption": ("Side caption", 4.5),
                "#focus .cc-studio figure:last-child figcaption": ("Back caption", 4.5),
                "#focus .cc-muted": ("Studio save status", 4.5),
                "#focus .cc-close svg": ("Studio Dismiss", 3.0),
            },
        )
    # A bounded baseline frame header with no scan passes the size check
    # but fails in WebKit. Never leave just the other pose labelled Saved.
    damaged = "data:image/jpeg;base64,/9j/wAAICAABAAEA"
    assert evaluate(f"isInlineJpeg('{damaged}', 720, 98304, true)")
    partial = profile([photos[0], photos[1] | {"image": damaged}])
    partial["data"]["saved"] = True
    show(partial)
    wait_for(lambda: evaluate("!!document.querySelector('#focus .cc-notice')"))
    assert evaluate("""document.querySelector('#focus .cc-message').textContent === 'Try taking the photos again.'
        && !document.querySelector('.cc-studio, img, .cc-muted')
        && document.querySelector('#focus .cc-status').textContent === 'Card failed to load'
        && document.activeElement.matches('#focus .cc-close')""")

    # Force the second pose to fail between paint samples. Reuse the
    # loaded first pose so this does not depend on decoder scheduling.
    show(profile(photos[:1]))
    wait_for(lambda: evaluate("!!document.querySelector('.cc-portrait img')"))
    evaluate("""(() => {
        const focus = document.querySelector('#focus');
        const loaded = focus.querySelector('.cc-portrait img');
        const observer = new MutationObserver(() => {
            observer.disconnect();
            const [front, side] = focus.querySelectorAll('.cc-portrait');
            front.replaceChildren(loaded);
            const fail = side.pendingImage.onerror;
            side.pendingImage.onerror = null;
            requestAnimationFrame(fail);
        });
        observer.observe(focus, {childList: true, subtree: true});
    })()""")
    log = StringIO()
    with redirect_stderr(log):
        show(partial)
    assert log.getvalue().strip().endswith(" thumbnails=1"), log.getvalue()
    assert evaluate("!!document.querySelector('#focus .cc-notice') && !document.querySelector('img')")

    # A decoder callback from an earlier card must leave its replacement alone.
    assert evaluate(f"""(() => {{
        const host = document.createElement('div');
        renderCard(host, {json.dumps(partial)});
        const fail = host.querySelector('.cc-portrait').pendingImage.onerror;
        renderCard(host, {json.dumps(profile(photos[:1]))});
        fail();
        return !!host.querySelector('.cc-studio') && !host.querySelector('.cc-notice')
            && host.querySelector('.cc-status').textContent === '';
    }})()""")
    for msg in (
        profile([]),
        profile(photos) | {"state": "error"},
        profile(photos) | {"private": False},
        profile(photos + photos[:1]),
        profile([photos[0], photos[0]]),
        profile([photos[0] | {"image": photos[0]["image"] + "A" * 132000}]),
        profile([photos[0] | {"unaltered": False}]),
        profile([photos[0] | {"image": "https://example.invalid/photo.jpg"}]),
    ):
        show(msg)
        assert evaluate("!!document.querySelector('#focus .cc-notice') && !document.querySelector('img')")
    stage.clear()


def delay_photo_error(evaluate):
    evaluate("""(() => {
        const observer = new MutationObserver(() => {
            observer.disconnect();
            const image = document.querySelector('#focus .cc-portrait').pendingImage;
            window.failLook = image.onerror;
            image.onerror = null;
        });
        observer.observe(document.querySelector('#focus'), {childList: true, subtree: true});
    })()""")


def time_pictures(show, evaluate, preview):
    """Time attachment of the last fresh JPEG on WebKit's clock, even if it misses both callbacks."""
    # Arm before delivery so the clock excludes canvas generation, IPC and observer setup.
    # Match this update's JPEGs, since a previous preview may still be visible.
    assert evaluate("""(() => {
        const stage = window.cachivacheStage;
        const receive = stage.receive;
        const focus = document.querySelector("#focus");
        window.attachmentMs = null;
        let start, sources;
        const observer = new MutationObserver(() => {
            const now = performance.now();
            const images = focus.querySelectorAll(".cc-portrait img");
            if (sources && images.length === sources.length &&
                sources.every((src, i) => images[i].src === src)) {
                window.attachmentMs = now - start;
                observer.disconnect();
            }
        });
        observer.observe(focus, {childList: true, subtree: true});
        stage.receive = msg => {
            stage.receive = receive;
            sources = msg.kind === "profile" ? msg.data.photos.map(photo => photo.image) : [msg.data.image];
            start = performance.now();
            receive.call(stage, msg);
        };
        return true;
    })()""")
    with redirect_stderr(StringIO()) as log:
        show(preview)
    report = log.getvalue().strip()
    expected = len(preview["data"]["photos"]) if preview["kind"] == "profile" else 1
    counts = re.search(r"thumbnails=(\d+) thumbnails_next=(\d+) thumbnails_expected=(\d+)$", report)
    assert counts and int(counts[1]) <= int(counts[2]) <= int(counts[3]) == expected, report
    wait_for(lambda: evaluate("Number.isFinite(window.attachmentMs)"))
    return report, float(evaluate("window.attachmentMs", text=True))


def check_tryon(stage, show, evaluate, *, timing_scheme=None, contrast=False):
    """A single private JPEG with a visible provider, no product link or purchase action."""

    def picture(width, height, tint=0):
        return evaluate(
            f"""(() => {{
                const c = document.createElement("canvas");
                c.width = {width}; c.height = {height};
                const ctx = c.getContext("2d");
                ctx.fillStyle = "white";
                ctx.fillRect(0, 0, c.width, c.height);
                ctx.fillStyle = "rgb({tint}, 45, 156)";
                ctx.fillRect(46, 60, c.width - 93, c.height - 120);
                return c.toDataURL("image/jpeg");
            }})()""",
            text=True,
        )

    name = "Bomber jacket · <em>Blue</em>"
    result = card(
        "tryon",
        name,
        name=name,
        brand="Zara",
        price="£59.99",
        url="https://example.invalid/shop",
        provider="FASHN",
        generated=0.11,
        unaltered=True,
        image=picture(683, 1024),
    )
    result["actions"] = [{"id": "buy", "label": "Buy"}]

    def changed(**fields):
        return result | {"data": result["data"] | fields}

    confirmed = []
    stage.on_shown = lambda cid, ack: confirmed.append((cid, ack))
    sending = card("tryon", name, name=name, provider="FASHN", sending=True, ack="notice_1")
    if timing_scheme is not None:
        # Use distinct JPEGs across both paths and themes to avoid decoded image reuse.
        tints = itertools.count(128 if timing_scheme == Adw.ColorScheme.FORCE_DARK else 4, 4)
        for case in ("direct", "after_notice"):
            samples = []
            for n in range(14):
                preview = changed(image=picture(683, 1024, next(tints)))
                if case == "after_notice":
                    ack = f"notice_{n}"
                    with redirect_stderr(StringIO()):
                        show(sending | {"data": sending["data"] | {"ack": ack}})
                    assert confirmed == [("tryon", ack)]
                    confirmed.clear()
                report, elapsed = time_pictures(show, evaluate, preview)
                if n >= 4:
                    samples.append(elapsed)
                    print(f"{timing_scheme.value_nick} {case} attachment={elapsed:.1f} ms")
                    print(report)  # Keep the paint record intact for paint_report.py.
            p95 = sorted(samples)[math.ceil(0.95 * len(samples)) - 1]
            print(
                f"{timing_scheme.value_nick} {case} n={len(samples)} "
                f"attachment_median={statistics.median(samples):.1f} ms attachment_p95={p95:.1f} ms "
                f"within_16ms={sum(ms <= 16 for ms in samples)}"
            )
            stage.clear()
        return

    show(sending)
    assert confirmed == [("tryon", "notice_1")]
    # An oversized item pushes the provider line outside the viewport.
    show(sending | {"data": sending["data"] | {"ack": "clipped", "name": "Long jacket " * 400}})
    assert evaluate("document.querySelector('.cc-disclosure').getBoundingClientRect().top >= innerHeight")
    show(sending | {"data": sending["data"] | {"ack": "notice_2"}})
    assert confirmed == [("tryon", "notice_1"), ("tryon", "notice_2")]
    assert evaluate("""(() => {
        const note = document.querySelector('#focus [data-private=true] .cc-message');
        return note && note.textContent.includes('your photo') && note.textContent.includes('FASHN')
            && !document.querySelector('img, a');
    })()""")
    for msg in (result, changed(image=picture(1024, 580), provider="OpenAI")):
        evaluate("""(() => {
          const focus = document.querySelector("#focus");
          window.lookBounds = () => JSON.stringify([...focus.querySelectorAll(".cc-portrait, .cc-credit, .cc-close")]
            .map(el => [el.offsetTop, el.offsetLeft, el.offsetWidth, el.offsetHeight]));
          const observer = new MutationObserver(() => {
            observer.disconnect();
            window.beforeLook = lookBounds();
          });
          observer.observe(focus, {childList: true, subtree: true});
        })()""")
        log = StringIO()
        with redirect_stderr(log):
            show(msg)
        assert log.getvalue().strip().endswith(" thumbnails_next=1 thumbnails_expected=1"), log.getvalue()
        assert evaluate("""(() => {
            const look = document.querySelector("#focus .cc-tryon");
            return look && lookBounds() === beforeLook && look.closest('[data-private=true]')
                && getComputedStyle(look.querySelector('img')).objectFit === 'contain'
                && look.textContent.includes("£59.99") && look.textContent.includes("11%")
                && look.querySelector('.cc-credit').getBoundingClientRect().bottom <= innerHeight
                && document.documentElement.scrollWidth <= innerWidth
                && !document.querySelector("a, em, [data-action=buy]");
        })()""")
        assert evaluate("document.querySelector('.cc-item strong').textContent", text=True) == name
        assert msg["data"]["provider"] in evaluate("document.querySelector('.cc-credit').textContent", text=True)
        evaluate("document.querySelector('#focus .cc-close').focus(); true")
    if contrast:
        check_contrast(
            stage.view,
            evaluate,
            {
                "#focus .cc-credit": ("Provider credit", 4.5),
                "#focus .cc-price": ("Try-on price", 4.5),
                "#focus .cc-close svg": ("Try-on Dismiss", 3.0),
            },
        )
    # A damaged JPEG may pass the header check and fail after the first
    # announcement. Delay the callback to exercise that order every time.
    damaged = changed(image="data:image/jpeg;base64,/9j/wAAICAABAAEA")
    delay_photo_error(evaluate)
    show(damaged)
    assert evaluate("document.querySelector('#focus .cc-status').textContent === 'Card ready'")
    assert evaluate("""failLook();
        document.querySelector('#focus .cc-status').textContent === 'Card failed to load'
        && document.querySelector('#focus .cc-message').textContent === 'Try another item.'
        && !document.querySelector('.cc-tryon, img, .cc-credit')
        && document.activeElement.matches('#focus .cc-close')""")
    show(result)
    assert evaluate("""failLook();
        document.querySelector('#focus .cc-status').textContent === 'Card ready'
        && !!document.querySelector('#focus .cc-tryon') && !document.querySelector('.cc-notice')""")
    evaluate("delete window.failLook; delete window.lookBounds; delete window.beforeLook")
    for msg in (
        result | {"state": "error"},
        result | {"private": False},
        changed(unaltered=False),
        changed(unaltered=1),
        changed(sending=True),
        sending | {"private": False},
        changed(image=""),
        changed(image="https://example.invalid/photo.jpg"),
        changed(image=picture(1025, 600)),
        changed(image=result["data"]["image"] + "A" * 350000),
        changed(provider=""),
        changed(generated=1.1),
    ):
        show(msg)
        assert evaluate("""!!document.querySelector('#focus .cc-notice') && !document.querySelector('img, a, [data-action=buy]')
            && document.activeElement.matches('#focus .cc-close')""")
    assert len(confirmed) == 2
    stage.on_shown = None
    stage.clear()


def check_rail_selection(stage, show, evaluate, dismiss_focused, volume, track):
    """A reader can finish copying when another result arrives or leaves."""
    stage.clear()
    show(care_answer())
    assert evaluate("""(() => {
        const words = document.querySelector('#focus .cc-message').firstChild;
        getSelection().setBaseAndExtent(words, 19, words, 10);
        return getSelection().toString() === 'dried mud';
    })()""")
    selected = """getSelection().toString() === 'dried mud' &&
        getSelection().anchorOffset === 19 && getSelection().focusOffset === 10"""
    show(volume)
    assert evaluate(selected), "Moving the answer into the rail lost the selection"
    # Let the newer card leave without a user click. Focusing its
    # Dismiss button would clear the selection before the card moves.
    stage.show({"type": "dismiss", "v": 1, "id": volume["id"]})
    assert evaluate("!!document.querySelector('#focus .cc-answer')")
    assert evaluate(selected), "Returning the answer lost the selection"

    # A newer selection takes precedence. A price refresh can bring
    # the selected product back from the rail without a dismissal.
    item = dict(name="Field jacket", price="£79")
    show(card("products", "Jackets", items=[item]))
    show(track)
    assert evaluate("""getSelection().selectAllChildren(document.querySelector('#rail .cc-product-name'));
        getSelection().toString() === 'Field jacket'""")
    show(card("products", "Jackets", items=[item | {"price": "£69"}]))
    assert evaluate("getSelection().toString() === 'Field jacket'")
    dismiss_focused("products", "#focus .cc-playing")
    assert evaluate("getSelection().isCollapsed")
    dismiss_focused(track["id"], "#focus .cc-answer")
    assert evaluate("getSelection().isCollapsed"), "A discarded selection came back"
    stage.clear()


def check_notice_selection(stage, show, evaluate, dismiss_focused, notice, forecast):
    """A temporary refusal should let the reader finish copying the same result."""
    answer = card("answer", "Care", text="Leave it flat to dry. " * 64)
    for case in ("expiry", "dismiss", "twice", "selected_notice", "new_result", "clear", "cross"):
        stage.clear()
        if case == "cross":
            show(forecast)
        show(answer)
        assert evaluate("""(() => {
            const words = document.querySelector('#focus .cc-message').firstChild;
            window.scrollTo(0, 120);
            getSelection().setBaseAndExtent(words, 20, words, 9);
            return getSelection().toString() === 'flat to dry';
        })()""")
        if case == "cross":
            assert evaluate("""getSelection().extend(document.querySelector('#rail h2').firstChild, 2);
                !getSelection().isCollapsed""")
        offset = evaluate("window.scrollY", text=True)
        show(notice)
        assert evaluate("getSelection().toString() === ''")
        if case == "clear":
            stage.clear()
            show(answer)
        elif case == "new_result":
            show(forecast)
            dismiss_focused(forecast["id"], "#focus .cc-answer")
        elif case == "dismiss":
            dismiss_focused(notice["id"], "#focus .cc-answer")
        else:
            current = notice
            if case == "twice":
                current = notice | {"id": "next"}
                show(current)
            if case == "selected_notice":
                assert evaluate("""getSelection().selectAllChildren(document.querySelector('#focus .cc-message'));
                    !getSelection().isCollapsed""")
            stage.show({"type": "dismiss", "v": 1, "id": current["id"]})
        assert evaluate("!!document.querySelector('#focus .cc-answer')")
        if case in ("selected_notice", "new_result", "clear", "cross"):
            assert evaluate("getSelection().isCollapsed"), case
        else:
            assert evaluate("""getSelection().toString() === 'flat to dry' &&
                getSelection().anchorOffset === 20 && getSelection().focusOffset === 9"""), case
            assert evaluate("window.scrollY", text=True) == offset, case
    stage.clear()


def check_covered_rail(stage, show, evaluate, dismiss_focused, notice, forecast):
    """A notice also covers earlier results that stay in the rail."""
    discard = ("new_result", "removed", "selected_notice", "selected_dismiss", "selected_refresh")
    for case in ("expiry", "dismiss", "twice", "in_place", *discard):
        stage.clear()
        show(care_answer())
        if case == "in_place":
            show(card("status", "", variant="working") | {"id": notice["id"], "state": "pending"})
        else:
            show(forecast)
        assert evaluate("""(() => {
            const words = document.querySelector('#rail .cc-answer .cc-message').firstChild;
            getSelection().setBaseAndExtent(words, 19, words, 10);
            return getSelection().toString() === 'dried mud';
        })()""")
        show(notice)
        assert evaluate("getSelection().isCollapsed"), "Hidden rail still has a selection"
        current = notice
        if case == "twice":
            current = notice | {"id": "next"}
            show(current)
        elif case == "new_result":
            show(forecast | {"id": "new"})
        elif case == "removed":
            stage.show({"type": "dismiss", "v": 1, "id": "answer"})
        elif case.startswith("selected_"):
            if case == "selected_dismiss":
                # Allow WebKit to report the selection before moving focus.
                evaluate("""window.choseNotice = false;
                    document.addEventListener('selectionchange', () => { window.choseNotice = true; }, {once: true});
                    true""")
            assert evaluate("""getSelection().selectAllChildren(document.querySelector('#focus .cc-message'));
                !getSelection().isCollapsed""")
            if case == "selected_dismiss":
                wait_for(lambda: evaluate("window.choseNotice"))
                evaluate("delete window.choseNotice; true")
            elif case == "selected_refresh":
                show(notice)
        if case in ("dismiss", "in_place", "selected_dismiss"):
            dismiss_focused(current["id"], "#focus .cc-answer" if case == "in_place" else "#focus article")
        else:
            stage.show({"type": "dismiss", "v": 1, "id": current["id"]})
        assert evaluate("!document.querySelector('#focus .cc-notice')"), case
        if case in discard:
            assert evaluate("getSelection().isCollapsed"), case
        else:
            assert evaluate("""getSelection().toString() === 'dried mud' &&
                getSelection().anchorOffset === 19 && getSelection().focusOffset === 10"""), case
    stage.clear()


def check_scrolled_rail_selection(stage, show, evaluate, dismiss_focused, notice, forecast, volume, track):
    """A notice can preserve a selection but leave it below the visible rail."""
    for case in ("expiry", "dismiss", "twice", "in_place"):
        stage.clear()
        show(care_answer())
        show(card("answer", "Storage", text="Hang the dry jacket somewhere cool.") | {"id": "storage"})
        show(volume)
        show(track)
        show(forecast)
        if case == "in_place":
            show(card("status", "", variant="working") | {"id": notice["id"], "state": "pending"})
        wait_for(lambda: evaluate("!document.getAnimations().length"))
        assert evaluate("""(() => {
            const rail = document.querySelector('#rail');
            const words = rail.querySelector('[data-card-id=answer] .cc-message').firstChild;
            rail.scrollTop = rail.scrollHeight - rail.clientHeight - 40;
            getSelection().setBaseAndExtent(words, 19, words, 10);
            const box = getSelection().getRangeAt(0).getBoundingClientRect();
            return rail.scrollTop > 0 && box.top > 0 && box.bottom < innerHeight;
        })()""")
        top = "getSelection().getRangeAt(0).getBoundingClientRect().top"
        before = float(evaluate(top, text=True))
        show(notice)
        current = notice
        if case == "twice":
            current = notice | {"id": "next"}
            show(current)
        if case == "dismiss":
            dismiss_focused(current["id"], "#focus article")
        else:
            stage.show({"type": "dismiss", "v": 1, "id": current["id"]})
        assert evaluate("getSelection().toString() === 'dried mud'"), case
        assert abs(float(evaluate(top, text=True)) - before) <= 1, case
    stage.clear()


def check_photo_notice_focus(stage, show, evaluate, volume, forecast):
    """A decoder failure hides the rail after the photo card has opened."""
    damaged = "data:image/jpeg;base64,/9j/wAAICAABAAEA"
    photos = [dict(pose="front", unaltered=True, image=damaged)]
    for photo in (
        card("profile", "Studio", photos=photos),
        card("tryon", "Jacket", provider="FASHN", unaltered=True, generated=0.11, image=damaged),
    ):
        # If the photo moves to the rail before the decoder fails,
        # its notice must not shrink or shift the newer result.
        stage.clear()
        working = card("status", "Working", variant="working") | {"state": "pending"}
        show(working | {"id": photo["id"]})
        delay_photo_error(evaluate)
        show(photo)
        show(working | {"id": forecast["id"]})
        show(forecast)
        assert evaluate("""(() => {
            const button = document.querySelector('#focus .cc-close');
            button.focus();
            const before = button.getBoundingClientRect();
            const width = document.querySelector('#focus').offsetWidth;
            failLook();
            delete window.failLook;
            const after = button.getBoundingClientRect();
            return document.querySelector('#rail .cc-notice').offsetWidth > 0
                && document.activeElement === button && document.querySelector('#focus').offsetWidth === width
                && Math.abs(before.x - after.x) <= 1 && Math.abs(before.y - after.y) <= 1;
        })()"""), photo["kind"]
        # A late failure can hide a selection after the photo has opened.
        stage.clear()
        show(care_answer())
        delay_photo_error(evaluate)
        show(photo)
        assert evaluate("""getSelection().selectAllChildren(document.querySelector('#rail .cc-answer h2'));
            getSelection().toString() === 'Care'""")
        assert evaluate("failLook(); delete window.failLook; getSelection().isCollapsed")
        stage.show({"type": "dismiss", "v": 1, "id": photo["id"]})
        assert evaluate("getSelection().toString() === 'Care'"), photo["kind"]
        for outcome in ("dismiss", "replace", "in_place", "new_control", "removed", "moved"):
            stage.clear()
            if outcome == "removed":
                show(forecast)
            show(volume)
            assert evaluate("""window.originalUndo = document.querySelector('[data-action=undo]');
                originalUndo.focus(); document.activeElement === originalUndo""")
            show(photo)
            wait_for(
                lambda: evaluate("""!!document.querySelector('#focus .cc-notice')
                && !document.querySelector('#rail').getClientRects().length
                && document.activeElement === document.body""")
            )
            if outcome == "new_control":
                show(volume)
                assert evaluate("!originalUndo.isConnected && document.activeElement.matches('#focus article')")
            elif outcome == "removed":
                stage.show({"type": "dismiss", "v": 1, "id": volume["id"]})
                stage.show({"type": "dismiss", "v": 1, "id": photo["id"]})
                assert evaluate("!originalUndo.isConnected && document.activeElement.matches('#focus article')")
            elif outcome == "moved":
                evaluate("document.querySelector('#focus .cc-close').focus(); true")
                show(forecast)
                assert evaluate("document.activeElement.matches('#focus article')")
            else:
                if outcome == "dismiss":
                    stage.show({"type": "dismiss", "v": 1, "id": photo["id"]})
                elif outcome == "in_place":
                    show(forecast | {"id": photo["id"]})
                else:
                    show(forecast)
                assert evaluate("document.activeElement === originalUndo"), (photo["kind"], outcome)
            evaluate("delete window.originalUndo")
    stage.clear()


def check_working_position(stage, show, evaluate, track, volume, forecast):
    """Keep the first line, badge and focused Dismiss at the same coordinates."""

    def positions(include_body):
        script = """(includeBody => {
            const header = document.querySelector("#focus .cc-header");
            const line = document.createRange();
            line.selectNodeContents(header.querySelector("h2"));
            const rects = [line.getClientRects()[0], header.querySelector(".cc-badge").getBoundingClientRect(),
                header.querySelector(".cc-close").getBoundingClientRect()];
            if (includeBody) rects.push(header.nextElementSibling.getBoundingClientRect());
            return JSON.stringify(rects.flatMap(r => [r.x, r.y]));
        })"""
        return json.loads(evaluate(f"{script}({json.dumps(include_body)})", text=True))

    # Exercise all stage.v1 kinds, including the plain text previews.
    photo = dict(
        pose="front",
        unaltered=True,
        image=evaluate("document.createElement('canvas').toDataURL('image/jpeg')", text=True),
    )
    refusal = card("status", "That didn't work", variant="notice", text="Please try again.")
    sending = card("tryon", "Jacket", sending=True, name="Jacket", provider="FASHN")
    cases = (
        ("working", volume),
        ("working", track),
        ("weather", forecast),
        ("searching", card("answer", "How do I care for a wool coat?", text="Brush it gently.")),
        ("shopping", card("products", "Jackets", items=[dict(name="Coat", price="£49")])),
        ("searching", refusal | {"state": "error", "private": False}),
        ("searching", card("results", "Wool care", items=[dict(title="Care guide", url="https://example.org")])),
        ("working", card("camera", "Camera", phase="waiting")),
        ("working", card("profile", "Studio view", photos=[photo])),
        ("working", sending),
        ("working", card("confirm", "Start again?", text="Replace this selection?")),
        ("working", card("did_you_mean", "Which one?", text="Coat or jacket?")),
        ("working", card("outfit", "Outfit", text="Jacket and trousers")),
        ("working", card("avatar3d", "Avatar", text="Front view")),
        ("working", card("compare", "Compare", text="Two jackets")),
    )
    transitions = [
        (card("status", "", variant="working", label=label) | {"state": "pending", "private": False}, result)
        for label, result in cases
    ]
    # A plain loading placeholder has a body. Check its position too,
    # keeping the title and variant but withholding the result data.
    empty = card("info", "Nothing playing", variant="now_playing", text="Spotify is not playing anything right now.")
    failed = card("info", "Playback", variant="now_playing", text="Please try again.") | {"state": "error"}
    for result in chain((result for _, result in cases), (empty, failed)):
        data = {key: value for key, value in result["data"].items() if key == "variant"}
        transitions.append((result | {"state": "pending", "data": data}, result))
    # Working can be skipped during capture. The provider notice then
    # establishes the position for both the picture and a failed result.
    preview = card("tryon", "Jacket", provider="FASHN", generated=0.11, unaltered=True, image=photo["image"])
    transitions.extend([(sending, preview), (sending, preview | {"state": "error"})])
    for count in range(3):
        for pending, result in transitions:
            stage.clear()
            for i in range(count):
                show(volume | {"id": f"prior_{i}"})
            show(pending)
            evaluate("document.querySelector('#focus .cc-close').focus(); true")
            check_body = pending["state"] == "pending" and pending["data"].get("variant") != "working"
            start = positions(check_body)
            show(result | {"id": pending["id"]})
            assert evaluate("document.activeElement.matches('#focus .cc-close')")
            if result["state"] == "error" and result is not failed:
                assert evaluate("document.querySelector('#rail').getClientRects().length === 0")
            elif result is preview:
                assert evaluate("!!document.querySelector('#focus .cc-tryon img')")
            end = positions(check_body)
            assert max(abs(a - b) for a, b in zip(start, end, strict=True)) <= 1, (result["title"], start, end)
    stage.clear()


def care_answer():
    return card(
        "answer",
        "Care",
        text="Brush off dried mud with a soft brush. Wipe the jacket with cold water and let it dry away from radiators.",
    )


def jacket_items():
    return [
        dict(brand="North Street", name=f"Waxed cotton jacket {i}", price="£79.90", sizes=["S", "M", "L"])
        for i in range(12)
    ]


def check_scrolled_answer(stage, show, evaluate, volume, track):
    """A new request starts above the earlier answer on a shared, narrow page."""
    stage.clear()
    show(card("answer", "Care", text="Leave the jacket on a broad hanger to dry. " * 32))
    show(volume)
    evaluate("document.querySelector('#focus .cc-close').focus(); window.scrollTo(0, document.body.scrollHeight); true")
    wait_for(lambda: evaluate("window.scrollY > innerHeight / 2"))
    offset = evaluate("window.scrollY", text=True)
    confirmed = []
    stage.on_shown = lambda cid, ack: confirmed.append((cid, ack))
    working = card("status", "", variant="working", label="music") | {"state": "pending", "private": False}
    sending = card("tryon", "Jacket", name="Jacket", provider="FASHN", sending=True, ack="after_scroll")
    disclosure = sending | {"id": working["id"], "data": sending["data"] | {"ack": "after_working"}}
    for sequence in ((track,), (working, track | {"id": working["id"]}), (sending,), (working, disclosure)):
        for index, message in enumerate(sequence):
            if index:
                # While Working is visible, read the earlier answer again.
                evaluate("window.scrollTo(0, document.body.scrollHeight); true")
                wait_for(lambda: evaluate("document.querySelector('.cc-working').getBoundingClientRect().bottom < 0"))
            show(message)
            assert evaluate("""(() => {
                const box = document.querySelector('#focus article').getBoundingClientRect();
                return window.scrollY === 0 && box.top >= 0 && box.bottom <= innerHeight;
            })()"""), "New request appeared above the visible page"
        assert evaluate("""(() => {
            const [result, first, second] = [...document.querySelectorAll('article')].map(x => x.getBoundingClientRect());
            return first.top - result.bottom === second.top - first.bottom;
        })()"""), "The space between cards changed as the third card appeared"
        stage.show({"type": "dismiss", "v": 1, "id": sequence[0]["id"]})
        wait_for(lambda: evaluate("!!document.querySelector('#focus [data-card-id=system]')"))
        assert evaluate("window.scrollY", text=True) == offset, "Dismiss lost the earlier answer"
        assert evaluate("document.activeElement.matches('#focus .cc-close')")
    assert confirmed == [("tryon", "after_scroll"), (working["id"], "after_working")]
    stage.on_shown = None
    stage.clear()


def check_narrow_shop(stage, show, evaluate, duet):
    """When jackets arrive last, the music and care answer are still readable."""
    answer = care_answer()
    items = jacket_items()
    for first, second in permutations((duet, answer)):
        stage.clear()
        show(first)
        show(second)
        shop = card("products", "Jackets", items=items)
        show(shop | {"state": "pending"})
        wait_for(lambda: evaluate("!document.getAnimations().length"))
        assert evaluate("""(() => {
            const list = document.querySelector('#focus .cc-products');
            const cards = document.querySelectorAll('article');
            list.focus();
            return document.activeElement === list && list.tabIndex === 0 &&
              list.scrollHeight > list.clientHeight && document.documentElement.scrollHeight <= innerHeight &&
              cards.length === 3 && [...cards].every(card => {
                const r = card.getBoundingClientRect();
                return r.height > 0 && r.top >= 0 && r.bottom <= innerHeight;
              });
        })()""")
        name = "document.querySelectorAll('#focus .cc-product-name')[5]"
        evaluate(f"{name}.scrollIntoView({{block: 'center'}}); true")
        top = f"{name}.getBoundingClientRect().top"
        before = float(evaluate(top, text=True))
        priced = [item | {"sizes": ["XXS", "XS", "S", "M", "L", "XL", "XXL"]} for item in items[:5]]
        show(card("products", "Jackets", items=priced + items[5:]))
        assert abs(float(evaluate(top, text=True)) - before) <= 1
        assert evaluate("document.activeElement.matches('#focus .cc-products')")
        notice = card("status", "Please repeat", variant="notice", text="Please say that again.")
        show(notice | {"state": "error"})
        stage.show({"type": "dismiss", "v": 1, "id": notice["id"]})
        wait_for(lambda: evaluate("document.activeElement.matches('#focus .cc-products')"))
        assert abs(float(evaluate(top, text=True)) - before) <= 1
        # Cross the breakpoint while reading, then scroll to a different
        # name in the expanded page before returning to a compact list.
        stage.window.set_default_size(960, 600)
        wait_for(lambda: evaluate("innerWidth === 960 && document.activeElement.matches('#focus article.cc-shop')"))
        assert abs(float(evaluate(top, text=True)) - before) <= 1
        stage.window.set_default_size(375, 700)
        wait_for(lambda: evaluate("innerWidth === 375 && document.activeElement.matches('#focus .cc-products')"))
        assert abs(float(evaluate(top, text=True)) - before) <= 1
        stage.window.set_default_size(960, 600)
        wait_for(lambda: evaluate("innerWidth === 960 && document.activeElement.matches('#focus article.cc-shop')"))
        # The first visible name at the bottom of the wide page can be
        # several jackets above the last one. Keep the end through both
        # resizes, then let the reader scroll back up to the seventh.
        evaluate("""window.scrolled = false;
            window.addEventListener('scroll', () => window.scrolled = true, {once: true});
            window.scrollTo(0, document.documentElement.scrollHeight); true""")
        wait_for(lambda: evaluate("window.scrolled"))
        stage.window.set_default_size(375, 700)
        wait_for(lambda: evaluate("innerWidth === 375 && document.activeElement.matches('#focus .cc-products')"))
        assert evaluate("""(() => {
            const list = document.activeElement;
            const row = list.lastElementChild.getBoundingClientRect();
            const box = list.getBoundingClientRect();
            return row.top >= box.top - 1 && row.bottom <= box.bottom + 1 && window.scrollY === 0;
        })()"""), "Narrowing the window hid the last jacket"
        stage.window.set_default_size(960, 600)
        wait_for(lambda: evaluate("innerWidth === 960 && document.activeElement.matches('#focus article.cc-shop')"))
        assert evaluate(
            "document.querySelector('#focus .cc-product:last-child').getBoundingClientRect().bottom <= innerHeight + 1"
        ), "Widening the window hid the last jacket"
        seventh = "document.querySelectorAll('#focus .cc-product-name')[6].getBoundingClientRect().top"
        evaluate(f"""window.scrolled = false;
            window.addEventListener('scroll', () => window.scrolled = true, {{once: true}});
            window.scrollBy(0, Math.round({seventh} - 120)); true""")
        wait_for(lambda: evaluate("window.scrolled"))
        assert abs(float(evaluate(seventh, text=True)) - 120) <= 1
        stage.window.set_default_size(375, 700)
        wait_for(lambda: evaluate("innerWidth === 375 && document.activeElement.matches('#focus .cc-products')"))
        assert abs(float(evaluate(seventh, text=True)) - 120) <= 1
        # A shorter catalogue can fit the page without scrolling, then
        # need keyboard scrolling again when the list becomes compact.
        stage.window.set_default_size(960, 600)
        wait_for(lambda: evaluate("innerWidth === 960 && document.activeElement.matches('#focus article.cc-shop')"))
        show(card("products", "Jackets", items=items[:3]))
        wait_for(lambda: evaluate("window.scrollY === 0"))
        stage.window.set_default_size(375, 700)
        wait_for(lambda: evaluate("innerWidth === 375 && document.activeElement.matches('#focus .cc-products')"))
        assert evaluate("document.activeElement.scrollTop === 0")
        # Read the last jacket while a shop is still adding results.
        show(card("products", "Jackets", items=items[:-1]))
        assert evaluate("""(() => {
            const list = document.activeElement;
            list.scrollTop = list.scrollHeight;
            const last = list.lastElementChild.getBoundingClientRect();
            const box = list.getBoundingClientRect();
            return last.top >= box.top && last.bottom <= box.bottom + 1 && window.scrollY === 0;
        })()""")
        # New sizes wrap onto a second line. Keep them visible, but
        # do not jump to a new jacket when another shop replies.
        updated = items[:-2] + [items[-2] | {"sizes": ["XXS", "XS", "S", "M", "L", "XL", "XXL"]}]
        show(card("products", "Jackets", items=updated))
        assert evaluate("""(() => {
            const list = document.querySelector('#focus .cc-products');
            const box = list.getBoundingClientRect();
            const row = list.lastElementChild.getBoundingClientRect();
            return document.activeElement === list && window.scrollY === 0 &&
                row.top >= box.top - 1 && row.bottom <= box.bottom + 1;
        })()"""), "A size update hid the last jacket"
        last_top = "document.querySelectorAll('#focus .cc-product-name')[10].getBoundingClientRect().top"
        before = float(evaluate(last_top, text=True))
        show(card("products", "Jackets", items=[*updated, items[-1]]))
        assert abs(float(evaluate(last_top, text=True)) - before) <= 1, "A new result moved the previous jacket"
        evaluate("document.activeElement.scrollTop = document.activeElement.scrollHeight; true")
        stage.show({"type": "dismiss", "v": 1, "id": second["id"]})
        wait_for(lambda: evaluate("document.querySelectorAll('#rail article').length === 1"))
        assert evaluate("document.activeElement.matches('#focus article.cc-shop')")
        assert evaluate(
            "document.querySelector('#focus .cc-product:last-child').getBoundingClientRect().bottom <= innerHeight + 1"
        )
    stage.clear()


def check_rail_controls(stage, show, evaluate, notice, forecast, volume, track):
    """Focus can return to a hidden control when WebKit resets the hidden rail."""
    shop = card("products", "Jackets", items=jacket_items())
    for earlier, selector, offset in (
        (volume, "[data-card-id=system] [data-action=undo]", 0),
        (volume, "[data-card-id=system] [data-action=dismiss]", 0),
        (shop, ".cc-products", 245),
        (shop, ".cc-products", 10000),
    ):
        for case in ("expiry", "twice", "working", "replacement"):
            stage.clear()
            show(earlier)
            show(care_answer())
            show(card("answer", "Storage", text="Hang the dry jacket somewhere cool.") | {"id": "storage"})
            show(track)
            show(forecast)
            if case == "working":
                show(card("status", "", variant="working") | {"id": notice["id"], "state": "pending"})
            assert evaluate(f"""
                window.earlierControl = document.querySelector('#rail {selector}');
                earlierControl.focus();
                earlierControl.scrollTop = {offset};
                window.savedOffset = earlierControl.scrollTop;
                document.querySelector('#rail').scrollTop = 10000;
                document.activeElement === earlierControl && (!{offset} || savedOffset > 0)
                    && document.querySelector('#rail').scrollTop > 0
            """)
            show(notice)
            current = notice
            if case == "twice":
                current = notice | {"id": "next"}
                show(current)
            if case == "replacement":
                show(forecast | {"id": "replacement"})
            else:
                stage.show({"type": "dismiss", "v": 1, "id": current["id"]})
            assert evaluate("""(() => {
                const control = earlierControl.getBoundingClientRect();
                const rail = document.querySelector('#rail').getBoundingClientRect();
                return document.activeElement === earlierControl && control.height > 0
                    && earlierControl.scrollTop === savedOffset
                    && control.top >= Math.max(0, rail.top) && control.bottom <= Math.min(innerHeight, rail.bottom);
            })()"""), (case, selector, offset)
            evaluate("delete window.earlierControl; delete window.savedOffset")
    stage.clear()


def check_wide_rail(stage, show, evaluate, duet):
    """Reading a tall result must not push the other two results off screen."""
    stage.clear()
    show(care_answer())
    show(duet)
    pending = card("status", "", variant="working", label="shopping")
    show(pending | {"state": "pending", "private": False})
    wait_for(lambda: evaluate("!document.getAnimations().length"))
    evaluate("document.querySelector('#rail .cc-close').focus(); true")

    def in_view():
        return evaluate("""(() => {
            const cards = document.querySelectorAll('#rail article');
            return cards.length === 2 && document.activeElement.matches('#rail .cc-close')
                && [...cards].every(card => {
                    const r = card.getBoundingClientRect();
                    return r.height > 0 && r.top >= 0 && r.bottom <= innerHeight;
                });
        })()""")

    items = [
        dict(brand="Example", name=f"Waterproof jacket {i}", price="£45", sizes=["S", "M", "L"]) for i in range(12)
    ]
    assert in_view()
    for message in (
        card("products", "Jackets", items=items),
        card("answer", "Care tips", text="Always check the care label. " * 105),
    ):
        show(message | {"id": pending["id"]})
        assert evaluate("window.scrollY === 0 && document.documentElement.scrollHeight > innerHeight")
        assert in_view()
        evaluate("window.scrollTo(0, document.documentElement.scrollHeight); true")
        wait_for(lambda: evaluate("window.scrollY > 0"))
        assert in_view()
        offset = evaluate("window.scrollY", text=True)
        notice = card("status", "Please repeat", variant="notice", text="Please say that again.")
        show(notice | {"state": "error", "id": "warning"})
        assert evaluate("document.querySelector('#rail').getClientRects().length === 0")
        stage.show({"type": "dismiss", "v": 1, "id": "warning"})
        wait_for(in_view)
        assert evaluate("window.scrollY", text=True) == offset
        evaluate("window.scrollTo(0, 0); true")
    stage.clear()


def check_earlier_shop(stage, show, evaluate, duet):
    """Keep the third card on screen while browsing a long list in either rail position."""
    items = jacket_items()
    shop = card("products", "Jackets", items=items)
    answer = care_answer()
    for sequence in permutations((shop, duet, answer)):
        if sequence[-1] is shop:
            continue
        stage.clear()
        for message in sequence:
            show(message)
        wait_for(lambda: evaluate("!document.getAnimations().length"))
        assert evaluate("""
            (() => {
              const cards = document.querySelectorAll('article');
              const list = document.querySelector('#rail .cc-products');
              const inside = (item, box) => {
                const r = item.getBoundingClientRect();
                return r.top >= box.top - 1 && r.bottom <= box.bottom + 1 &&
                       r.left >= box.left - 1 && r.right <= box.right + 1;
              };
              const viewport = {top: 0, left: 0, bottom: innerHeight, right: innerWidth};
              if (cards.length !== 3 || !Array.from(cards).every(c => inside(c, viewport)) ||
                  document.documentElement.scrollHeight > innerHeight + 1 ||
                  list.getAttribute('aria-label') !== 'Jackets' || list.tabIndex !== 0 || list.scrollHeight <= list.clientHeight ||
                  !inside(list.firstElementChild, list.getBoundingClientRect())) return false;
              list.focus();
              list.scrollTop = list.scrollHeight;
              return document.activeElement === list && window.scrollY === 0 &&
                     inside(list.lastElementChild, list.getBoundingClientRect());
            })()
        """), [message["kind"] for message in sequence]
        offset = evaluate("document.querySelector('#rail .cc-products').scrollTop", text=True)
        notice = card("status", "Please repeat", variant="notice", text="Please say that again.")
        show(notice | {"state": "error"})
        assert evaluate("document.querySelector('#rail').getClientRects().length === 0")
        stage.show({"type": "dismiss", "v": 1, "id": "status"})
        wait_for(lambda: evaluate("document.activeElement.matches('#rail .cc-products')"))
        assert evaluate("document.querySelector('#rail .cc-products').scrollTop", text=True) == offset
        if sequence[-1] is duet or sequence[1] is shop:
            # A price refresh or Dismiss can bring this list to the foreground.
            name = "document.querySelectorAll('.cc-product-name')[5]"
            evaluate(f"{name}.scrollIntoView({{block: 'center'}}); true")
            top = f"{name}.getBoundingClientRect().top"
            # A narrow list promoted by a refresh stays compact. Compare
            # the name with its own viewport when the whole card moves.
            compact = sequence[-1] is duet and evaluate("innerWidth <= 760")
            if compact:
                top += " - document.querySelector('.cc-products').getBoundingClientRect().top"
            before = float(evaluate(top, text=True))
            if sequence[-1] is duet:
                priced = [item | {"price": "£65", "sizes": ["XS", "S", "M", "L", "XL", "XXL"]} for item in items]
                show(card("products", "Jackets", items=priced))
            else:
                stage.show({"type": "dismiss", "v": 1, "id": answer["id"]})
            wait_for(lambda: evaluate("!!document.querySelector('#focus .cc-shop')"))
            expected = ".cc-products" if compact else "article.cc-shop"
            assert evaluate(f"document.activeElement.matches('#focus {expected}')")
            assert abs(float(evaluate(top, text=True)) - before) <= 1, "Expanding the list lost the sixth jacket"
            continue
        other = next(m for m in sequence[:2] if m is not shop)
        stage.show({"type": "dismiss", "v": 1, "id": other["id"]})
        wait_for(lambda: evaluate("document.querySelectorAll('#rail article').length === 1"))
        # The list can grow when its neighbour closes. Its last jacket
        # must still be visible, with the keyboard on the same list.
        assert evaluate("""(() => {
            const list = document.querySelector('#rail .cc-products');
            const box = list.getBoundingClientRect();
            const last = list.lastElementChild.getBoundingClientRect();
            return document.activeElement === list && list.tabIndex === 0 &&
                last.top >= Math.max(0, box.top) - 1 && last.bottom <= Math.min(innerHeight, box.bottom) + 1;
        })()""")
        # Closing the main result promotes the list to the full page.
        stage.show({"type": "dismiss", "v": 1, "id": answer["id"]})
        wait_for(lambda: evaluate("document.activeElement.matches('#focus article.cc-shop')"))
        assert evaluate("!document.querySelector('.cc-products[tabindex]')")
        assert evaluate(
            "document.querySelector('.cc-product:last-child').getBoundingClientRect().bottom <= innerHeight + 1"
        )
    stage.clear()


def check_shop_page_end(stage, show, evaluate):
    """Follow late sizes only while reading the end of this full-page list."""
    items = jacket_items()
    sizes = [f"UK {i} Tall" for i in range(4, 28, 2)]
    updated = items[:-2] + [items[-2] | {"sizes": sizes}]
    edge = "document.querySelectorAll('#focus .cc-product')[10].getBoundingClientRect().bottom"
    for older in (False, True):
        stage.clear()
        if older:
            show(card("answer", "Care", text="Air the jacket away from direct heat. " * 36))
        show(card("products", "Jackets", items=items[:-1]))
        wait_for(lambda: evaluate("!document.getAnimations().length"))
        evaluate("document.querySelector('#focus .cc-close').focus(); true")
        if older:
            evaluate("document.querySelector('#focus .cc-products').scrollIntoView({block: 'end'}); true")
        else:
            evaluate("window.scrollTo(0, document.documentElement.scrollHeight); true")
        before = float(evaluate(edge, text=True))
        assert evaluate(f"window.scrollY > 120 && {edge} <= innerHeight + 1")
        show(card("products", "Jackets", items=updated))
        assert abs(float(evaluate(edge, text=True)) - before) <= 1, "Late sizes moved the end of the list"
        show(card("products", "Jackets", items=[*updated, items[-1]]))
        assert abs(float(evaluate(edge, text=True)) - before) <= 1, "A new jacket moved the previous result"
        assert evaluate("document.activeElement.matches('#focus .cc-close')")
        # Scrolling back up releases the end, even if more sizes arrive.
        evaluate("window.scrollBy(0, -160); true")
        offset = evaluate("window.scrollY", text=True)
        show(card("products", "Jackets", items=[*updated, items[-1] | {"sizes": sizes}]))
        assert evaluate("window.scrollY", text=True) == offset
    stage.clear()


def check_return_to_list(stage, show, evaluate, forecast):
    """A fresh shopping list keeps its place through later requests and cancellations."""
    items = [dict(name=f"Jacket {i}") for i in range(12)]
    show(card("products", "Jackets", items=items))
    wait_for(lambda: evaluate("!document.getAnimations().length"))
    name = "document.querySelectorAll('#focus .cc-product-name')[5]"
    evaluate(f"document.querySelector('#focus .cc-close').focus(); {name}.scrollIntoView(); true")
    top = f"{name}.getBoundingClientRect().top"
    wait_for(lambda: evaluate(f"Math.abs({top}) <= 1"))
    pending = card("status", "", variant="working", label="weather")
    for ready in (False, True):
        show(pending | {"state": "pending", "private": False})
        assert evaluate("window.scrollY === 0 && document.activeElement.matches('#rail .cc-close')")
        assert evaluate("""(() => {
            const list = document.querySelector('#rail .cc-products');
            const box = list.getBoundingClientRect();
            const row = list.querySelectorAll('.cc-product-name')[5].getBoundingClientRect();
            return list.tabIndex === 0 && row.top >= Math.max(0, box.top) - 1 &&
                row.bottom <= Math.min(innerHeight, box.bottom) + 1;
        })()"""), "Moving to the rail hid the sixth jacket"
        if ready:
            show(forecast | {"id": pending["id"]})
        stage.show({"type": "dismiss", "v": 1, "id": pending["id"]})
        wait_for(lambda: evaluate("!!document.querySelector('#focus .cc-shop')"))
        wait_for(lambda: evaluate("!document.getAnimations().length"))
        assert abs(float(evaluate(top, text=True))) <= 1, "Returning to the list moved the sixth jacket"
        assert evaluate("document.activeElement.matches('#focus .cc-close')")
    # Browsing the compact list overrides the page position, even at the top.
    for end in ("list.scrollHeight", "0"):
        show(forecast)
        evaluate(
            f"(() => {{ const list = document.querySelector('#rail .cc-products'); list.scrollTop = {end}; }})(); true"
        )
        stage.show({"type": "dismiss", "v": 1, "id": forecast["id"]})
        wait_for(lambda: evaluate("!!document.querySelector('#focus .cc-shop')"))
        if end == "0":
            assert evaluate("window.scrollY === 0")
        else:
            assert evaluate(
                "document.querySelector('.cc-product:last-child').getBoundingClientRect().bottom <= innerHeight + 1"
            )
    stage.clear()

    # On narrow screens the previous answer sits below the expanded
    # shop. The end of the page can be a whole screen past the list.
    show(card("answer", "Care", text="Let the jacket dry away from radiators. " * 32))
    show(card("products", "Jackets", items=items))
    show(forecast)
    assert evaluate("""(() => {
        const list = document.querySelector('#rail .cc-products');
        list.focus();
        list.scrollTop = list.scrollHeight;
        return list.scrollTop > 0 && document.activeElement === list;
    })()""")
    stage.show({"type": "dismiss", "v": 1, "id": forecast["id"]})
    wait_for(lambda: evaluate("document.activeElement.matches('#focus article.cc-shop')"))
    assert evaluate("""(() => {
        const last = document.querySelector('#focus .cc-product:last-child').getBoundingClientRect();
        return !!document.querySelector('#rail .cc-answer') && last.top >= 0 && last.bottom <= innerHeight + 1;
    })()"""), "Restoring the list scrolled past the last jacket into the older answer"
    stage.clear()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--narrow", action="store_true")
    parser.add_argument(
        "--working-timings",
        choices=("first", "empty", "shop"),
        help="Time the first Working card once per launch, or twenty warm cards per theme on an empty stage or over a shop",
    )
    parser.add_argument("--studio-timings", action="store_true", help="Time twenty fresh three-pose sets per theme")
    parser.add_argument("--shop-timings", action="store_true", help="Measure fresh and late shop pictures by theme")
    parser.add_argument(
        "--tryon-timings",
        action="store_true",
        help="Time ten fresh previews per theme directly and after a provider notice",
    )
    parser.add_argument("--timings-only", action="store_true", help="Skip layout assertions on the baseline")
    parser.add_argument("--contrast", action="store_true", help="Check painted controls in the fictional web view")
    args = parser.parse_args()
    if args.working_timings and (
        args.studio_timings or args.shop_timings or args.tryon_timings or args.timings_only or args.contrast
    ):
        parser.error("--working-timings can only be combined with --narrow")
    if args.studio_timings and (args.shop_timings or args.tryon_timings or args.timings_only or args.contrast):
        parser.error("--studio-timings can only be combined with --narrow")
    if args.shop_timings and (args.tryon_timings or args.timings_only or args.contrast):
        parser.error("--shop-timings can only be combined with --narrow")
    app = Adw.Application(application_id="org.example.StageCheck", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register()
    actions = []
    stage = StageWindow(app, lambda *event: actions.append(event), lambda *_: None)
    if args.narrow:
        stage.window.set_default_size(375, 700)
    wait_for(lambda: stage.state.loaded and not stage.view.is_loading())

    def evaluate(script, *, text=False):
        replies = []

        def finish(_view, result, *_):
            replies.append(result)

        stage.view.evaluate_javascript(script, -1, None, None, None, finish, None)
        wait_for(lambda: replies)
        value = stage.view.evaluate_javascript_finish(replies[0])
        return value.to_string() if text else value.to_boolean()

    def show(message):
        start = time.monotonic()
        stage.show(message)
        wait_for(lambda: message["id"] not in stage.state.arrived)
        return (time.monotonic() - start) * 1000

    def dismiss_focused(cid, expected):
        # Exercise the local button and simulate the brain accepting the action.
        assert evaluate(
            f"document.querySelector('[data-card-id={cid}] .cc-close').focus(); "
            "document.activeElement.matches('.cc-close')"
        )
        evaluate("document.activeElement.click(); true")
        wait_for(lambda: bool(actions))
        assert actions.pop() == (cid, "dismiss")
        # The button should work even while the hub is busy.
        assert evaluate(f"!document.querySelector('[data-card-id={cid}]')")
        assert evaluate(f"document.activeElement.matches('{expected}')"), "Focus waited for the hub"
        assert stage.window.get_visible() == (expected != "body")
        stage.show({"type": "dismiss", "v": 1, "id": cid})
        assert evaluate(f"document.activeElement.matches('{expected}')"), f"Lost focus after dismissing {cid}"
        assert not actions

    track = card(
        "info",
        "Tide",
        variant="now_playing",
        track="Tide",
        artists=["Ada Lake"],
        album="Low Sun",
        status="Playing",
        source="Spotify",
    )
    volume = card("system", "Volume changed", what="volume", to="30%", undoable=True)
    volume["data"]["from"] = "40%"
    volume["actions"].append({"id": "undo", "label": "Undo"})
    hours = [
        dict(t=f"{hour}:00", icon=icon, temp_c=temp)
        for hour, (icon, temp) in enumerate(
            zip(("rain", "rain", "cloud", "sun", "sun", "moon"), (12, 12, 13, 14, 13, 11), strict=True), 14
        )
    ]
    forecast = card(
        "info",
        "Weather in London",
        variant="weather",
        place="London",
        now=dict(temp_c=12, summary="Light rain", icon="rain"),
        hours=hours,
    )
    forecast["id"] = "forecast"
    batches = itertools.count()
    # Only one presentation can be the first in this process. Keep the startup theme.
    schemes = (Adw.ColorScheme.FORCE_LIGHT, Adw.ColorScheme.FORCE_DARK)
    if args.working_timings == "first":
        schemes = (Adw.ColorScheme.DEFAULT,)
    for scheme in schemes:
        Adw.StyleManager.get_default().set_color_scheme(scheme)
        dark = scheme == Adw.ColorScheme.FORCE_DARK
        if args.working_timings:
            working_timings(stage, show, evaluate, scheme, args.working_timings)
            assert not actions
            stage.clear()
            continue
        if args.studio_timings:
            studio_timings(show, evaluate, scheme, batches)
            assert not actions
            stage.clear()
            continue
        if args.shop_timings:
            shop_timings(show, evaluate, scheme, batches)
            assert not actions
            stage.clear()
            continue
        if args.tryon_timings:
            check_tryon(stage, show, evaluate, timing_scheme=scheme)
            assert not actions
            continue
        if not args.timings_only:
            name = "Long Kensington Heritage double-breasted cotton trench coat with a detachable lining in honey beige"
            detail = "Women, Cotton Gabardine"
            items = [
                dict(brand="Burberry", name=f"{name} · {detail}", price="£1,250.00", sizes=["M", "L"]),
                dict(brand="Zara", name="Twill jacket · Blue · <em>Navy</em>"),
                dict(brand="Uniqlo", name="Utility jacket"),
            ]
            show(card("products", "Jackets", items=items))
            assert evaluate(
                """(() => {
                  const [coat, twill, plain] = document.querySelectorAll("#focus .cc-product");
                  const name = coat.querySelector(".cc-product-name");
                  const detail = coat.querySelector(".cc-product-detail");
                  return detail && detail.offsetTop >= name.offsetTop + name.offsetHeight - 1
                    && name.offsetHeight <= 2 * parseFloat(getComputedStyle(name).lineHeight) + 1
                    && getComputedStyle(name).color !== getComputedStyle(detail).color
                    && coat.querySelector(".cc-price").textContent === "£1,250.00"
                    && coat.querySelectorAll(".cc-size").length === 2
                    && !twill.querySelector("em") && !plain.querySelector(".cc-product-detail")
                    && document.documentElement.scrollWidth <= innerWidth;
                })()"""
            )
            assert evaluate("document.querySelector('.cc-product-name').textContent", text=True) == name
            assert evaluate("document.querySelector('.cc-product-detail').textContent", text=True) == detail
            assert evaluate("document.querySelectorAll('.cc-product-detail')[1].textContent === 'Blue · <em>Navy</em>'")
            # Changing contrast should restore the outlines without moving the rows or wrapping sizes.
            assert evaluate(
                """(() => {
                  const root = document.documentElement.classList;
                  const original = root.contains("cc-high-contrast");
                  const parts = document.querySelectorAll("#focus .cc-product, #focus .cc-size");
                  const layout = () => JSON.stringify(Array.from(parts, part => part.getBoundingClientRect()));
                  try {
                    root.remove("cc-high-contrast");
                    const before = layout();
                    root.add("cc-high-contrast");
                    return before === layout() && Array.from(parts).every(part => {
                      const style = getComputedStyle(part);
                      return parseFloat(style.borderTopWidth) > 0 && style.borderTopColor !== "rgba(0, 0, 0, 0)";
                    });
                  } finally {
                    root.toggle("cc-high-contrast", original);
                  }
                })()"""
            ), "Product and size borders or layout changed unexpectedly in high contrast"
            stage.clear()
            check_working_position(stage, show, evaluate, track, volume, forecast)
            check_camera_dismiss(stage, show, evaluate, actions)
            check_studio(stage, show, evaluate, contrast=args.contrast)
            check_tryon(stage, show, evaluate, contrast=args.contrast)
            check_shop_page_end(stage, show, evaluate)
            check_return_to_list(stage, show, evaluate, forecast)
            check_thumbnails(show, evaluate)
            stage.clear()
            # Lose the link after queuing a card, before WebKit can tell
            # GTK to present it. Read the DOM after both scripts have run.
            stage.show(track)
            stage.clear()
            assert evaluate("document.querySelectorAll('article').length === 0")
            assert not stage.window.get_visible(), "Late shown reopened a disconnected stage"
            assert not stage.state.arrived
            # Stop can dismiss a card while its visibility message is
            # still on the way. An empty DOM alone would miss a brief flash.
            visible = []
            handler = stage.window.connect(
                "notify::visible", lambda window, _, seen=visible: seen.append(window.get_visible())
            )
            working = card("status", "Working", variant="working") | {"state": "pending"}
            for message in (working, track):
                stage.show(message)
                stage.show({"type": "dismiss", "v": 1, "id": message["id"]})
                assert evaluate("!document.querySelector('article')")
                assert not any(visible) and not stage.window.get_visible() and not stage.state.arrived
            stage.window.disconnect(handler)
            # Native window close covers the rail too. Race the WebKit reply
            # and a second update before the hub confirms either dismissal.
            show(volume)
            show(track)
            stage.show(track)
            stage.window.close()
            assert not stage.window.get_visible()
            assert actions == [(volume["id"], "dismiss"), (track["id"], "dismiss")]
            actions.clear()
            visible = []
            handler = stage.window.connect(
                "notify::visible", lambda window, _, seen=visible: seen.append(window.get_visible())
            )
            stage.show(track)
            assert evaluate("!document.querySelector('article')")
            assert not any(visible) and not stage.state.arrived
            stage.window.disconnect(handler)
            show(forecast)
            for message in (volume, track):
                stage.show({"type": "dismiss", "v": 1, "id": message["id"]})
            assert stage.window.get_visible() and evaluate("document.querySelectorAll('article').length === 1")
            stage.clear()
            # A visible last card must hide in the same GTK turn, before
            # evaluating any more JavaScript or waiting for a page reply.
            for message in (working, track):
                show(message)
                assert stage.window.get_visible()
                stage.show({"type": "dismiss", "v": 1, "id": message["id"]})
                assert not stage.window.get_visible()
                assert evaluate("!document.querySelector('article')")
            # Working labels come from the renderer, never the request.
            show(volume)
            for label, expected in (
                ("working", "Working…"),
                ("searching", "Searching…"),
                ("weather", "Checking the weather…"),
                ("shopping", "Finding items…"),
                ("constructor", "Working…"),
                ("private request", "Working…"),
            ):
                pending = card("status", "private request", variant="working", label=label, query="private request")
                pending.update(id="w_1", state="pending", private=False)
                show(pending)
                assert evaluate("document.querySelector('#focus h2').textContent", text=True) == expected
                assert evaluate(
                    """!document.querySelector('#focus .cc-loading')
                    && !document.querySelector('#focus article').getAnimations().length
                    && !document.body.textContent.includes('private request')
                    && document.querySelector('#focus article').ariaBusy === 'true'
                    && document.documentElement.scrollWidth <= innerWidth"""
                )
            evaluate("window.pendingSlot = document.querySelector('#focus > div'); true")
            evaluate("pendingSlot.querySelector('.cc-close').focus(); true")
            result = card("products", "Jackets", items=[dict(name="Coat", price="£49")])
            result.update(id="w_1", state="pending")
            for state in ("pending", "ready"):
                show(dict(result, state=state))
                assert evaluate(
                    """document.querySelector('#focus > div') === pendingSlot
                    && !pendingSlot.querySelector('.cc-working')
                    && !pendingSlot.querySelector('article').getAnimations().length
                    && pendingSlot.querySelector('.cc-product-name').textContent === 'Coat'
                    && document.activeElement === pendingSlot.querySelector('.cc-close')
                    && document.querySelectorAll('#rail article').length === 1"""
                )
            assert evaluate("document.querySelector('#focus article').ariaBusy === 'false'")
            show(dict(pending, id="w_2"))
            stage.show({"type": "dismiss", "v": 1, "id": "w_2"})
            assert evaluate("document.querySelector('#focus > div') === pendingSlot")
            assert evaluate("document.querySelector('#rail [data-action=undo]').offsetWidth > 0")
            evaluate("delete window.pendingSlot")
            stage.clear()
        # Reconnecting can replay the same card id.
        show(track)
        assert stage.window.get_visible()
        wait_for(lambda dark=dark: evaluate("matchMedia('(prefers-color-scheme: dark)').matches") == dark)
        if not args.timings_only:
            assert evaluate(
                "Math.abs(document.querySelector('#focus').getBoundingClientRect().x + "
                "document.querySelector('#focus').clientWidth / 2 - innerWidth / 2) < 2"
            )
            stage.clear()
            check_answer(show, evaluate)
            stage.clear()
            check_playback(show, evaluate, track)
            stage.clear()
            title = "Under the Northern Lights"
            credits = dict(
                track=title, artists=["Ada Lake", "The Harbour Players"], album="Quiet Evenings by the North Coast"
            )
            duet = track | {"title": title, "data": track["data"] | credits}
            check_playback(show, evaluate, duet)
            check_earlier_shop(stage, show, evaluate, duet)
            if args.narrow:
                check_scrolled_answer(stage, show, evaluate, volume, track)
                check_narrow_shop(stage, show, evaluate, duet)
            else:
                check_wide_rail(stage, show, evaluate, duet)
            # A three-part request should fit whichever result finishes last.
            # The brain keeps the percentage when muted. In the rail
            # the longer label and the original level need two rows.
            muted = volume | {"title": "Volume", "data": {"what": "Volume", "from": "100%", "to": "Muted (100%)"}}
            unmuted = volume | {"title": "Volume", "data": {"what": "Volume", "from": "Muted (100%)", "to": "100%"}}
            cases = [(song, change, forecast) for song in (track, duet) for change in (volume, muted, unmuted)]
            shop = card("products", "Jackets", items=jacket_items())
            # Long conditions wrap in the rail. Keep the icon beside the reading.
            now = forecast["data"]["now"] | {"summary": "Heavy rain showers"}
            showers = forecast | {"data": forecast["data"] | {"now": now}}
            cases.extend((duet, change, weather) for change in (care_answer(), shop) for weather in (forecast, showers))
            if args.narrow:
                # Both levels can wrap onto separate rows while the output stays muted.
                levels = {"what": "Volume", "from": "Muted (40%)", "to": "Muted (30%)"}
                cases.append((duet, volume | {"title": "Volume", "data": levels}, forecast))
            for sequence in chain.from_iterable(map(permutations, cases)):
                stage.clear()
                for message in sequence:
                    show(message)
                wait_for(lambda: evaluate("!document.getAnimations().length"))
                bounds = evaluate(
                    """JSON.stringify([innerWidth, innerHeight, ...Array.from(document.querySelectorAll("article"),
                      node => {
                        const {x, y, right, bottom} = node.getBoundingClientRect();
                        return [node.dataset.cardId, x, y, right, bottom];
                      })])""",
                    text=True,
                )
                width, height, *boxes = json.loads(bounds)
                if duet in sequence:
                    labels = evaluate(
                        """JSON.stringify(['.cc-artist', '.cc-track-copy > .cc-muted'].map(selector =>
                            document.querySelector(selector).innerText))""",
                        text=True,
                    )
                    assert json.loads(labels) == [", ".join(credits["artists"]), credits["album"]]
                assert [box[0] for box in boxes] == [message["id"] for message in reversed(sequence)]
                assert evaluate(
                    """document.querySelectorAll(".cc-hours li").length === 6
                    && document.querySelector(".cc-now") !== null
                    && Array.from(document.querySelectorAll(".cc-hours li")).every(
                      hour => hour.offsetTop === hour.parentNode.firstElementChild.offsetTop
                        && hour.scrollWidth <= hour.clientWidth)
                    && Array.from(document.querySelectorAll(".cc-track-copy > *")).every(
                      item => item.clientHeight > 0 && item.scrollWidth <= item.clientWidth
                        && item.scrollHeight <= item.clientHeight)
                    && document.querySelector("#rail").scrollHeight <= document.querySelector("#rail").clientHeight
                    && Array.from(document.querySelectorAll(".cc-change, .cc-now, .cc-message")).every(
                      el => el.scrollWidth <= el.clientWidth)"""
                ), bounds
                if shop not in sequence:
                    selector = ".cc-message" if any(m["kind"] == "answer" for m in sequence) else ".cc-change"
                    assert evaluate(f"!!document.querySelector('{selector}')"), bounds
                # On a wide page the foreground shop scrolls with the page.
                full_page = not args.narrow and sequence[-1] is shop
                if not full_page:
                    assert evaluate("document.documentElement.scrollHeight <= innerHeight"), bounds
                if shop in sequence and not full_page:
                    assert evaluate("""(() => {
                        const list = document.querySelector('.cc-products');
                        list.focus();
                        list.scrollTop = list.scrollHeight;
                        const last = list.lastElementChild.getBoundingClientRect();
                        const box = list.getBoundingClientRect();
                        return list.children.length === 12 && list.tabIndex === 0 &&
                            document.activeElement === list && window.scrollY === 0 &&
                            last.top >= box.top - 1 && last.bottom <= box.bottom + 1;
                    })()"""), bounds
                for i, (_, left, top, right, bottom) in enumerate(boxes):
                    assert 0 <= left < right <= width and 0 <= top < min(bottom, height), bounds
                    assert bottom <= height or (i == 0 and full_page), bounds
                assert boxes[1][4] <= boxes[2][2], bounds
            stage.clear()
            show(track)
        show(volume)
        show(forecast)
        if not args.timings_only:
            axis, start = ("bottom", "top") if args.narrow else ("right", "left")
            assert evaluate(
                f"document.querySelector('#focus').getBoundingClientRect().{axis} < "
                f"document.querySelector('#rail').getBoundingClientRect().{start}"
            )
            assert evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert evaluate("document.querySelectorAll('article[data-private=true]').length === 3")
        assert evaluate("!!document.querySelector('#rail .cc-action')")
        samples = []
        for i in range(35):
            forecast["data"]["now"]["temp_c"] = 12 + i % 2
            samples.append(show(forecast))
        times = sorted(samples[5:])
        print(f"{scheme.value_nick} n=30 median={statistics.median(times):.1f} ms p95={times[28]:.1f} ms")
        if args.contrast:
            check_contrast(
                stage.view,
                evaluate,
                {
                    "#focus h2": ("title", 4.5),
                    "#focus .cc-close svg": ("Dismiss", 3.0),
                    "#rail [data-action=undo] span": ("Undo", 4.5),
                },
            )
        if not args.timings_only:
            # Exercise the live bridge as well as renderCard. The same Undo
            # must stay focused when its slot moves in either direction.
            assert evaluate("document.activeElement === document.body")
            evaluate("document.querySelector('#rail [data-action=undo]').focus(); true")
            assert evaluate("document.activeElement.matches('#rail [data-action=undo]')")
            evaluate(
                "window.focusCount = 0; window.countFocus = () => window.focusCount++; "
                "document.addEventListener('focusin', window.countFocus); true"
            )
            show(volume)
            assert evaluate("document.activeElement.matches('#focus [data-action=undo]')")
            # An inactive window may emit no focusin event.
            assert evaluate("document.removeEventListener('focusin', window.countFocus); window.focusCount <= 1")
            show(forecast)
            assert evaluate("document.activeElement.matches('#rail [data-action=undo]')")
            assert not actions
            # A newer foreground card must not invalidate a live rail action.
            evaluate("document.activeElement.click(); true")
            wait_for(lambda: bool(actions))
            assert actions.pop() == (volume["id"], "undo")
        evaluate("document.querySelector('#focus .cc-close').click(); true")
        wait_for(lambda: bool(actions))
        assert actions.pop() == ("forecast", "dismiss")
        # A weather update already in flight must not cover the promoted
        # card again while the hub is processing Dismiss.
        stage.show(forecast)
        assert evaluate("document.querySelector('#focus article')?.dataset.cardId === 'system'")
        assert evaluate("!document.querySelector('[data-card-id=forecast]')")
        stage.show({"type": "dismiss", "v": 1, "id": "forecast"})
        wait_for(lambda: evaluate("document.querySelector('#focus article')?.dataset.cardId === 'system'"))
        if not args.timings_only:
            assert evaluate("document.activeElement.matches('#focus [data-action=undo]')")
            # A replacement that removes Undo should keep renderCard's
            # Dismiss fallback when promoted, never restore a stale button.
            show(forecast)
            show(volume | {"data": volume["data"] | {"undoable": False}})
            assert evaluate("document.activeElement.matches('#focus .cc-close')")
            assert not actions
            # Leave a non-actionable starting point for Tab. Updating
            # the promoted card must not put a button under a held key.
            dismiss_focused("system", "#focus article[data-card-id=forecast]")
            show(forecast)
            assert evaluate(
                "document.activeElement.matches('#focus article') && document.activeElement.tabIndex === -1"
            )
            show(volume)
            # The next rail card, the previous one, then the main card.
            dismiss_focused("forecast", "#rail article[data-card-id=info]")
            show(forecast)
            dismiss_focused("info", "#rail article[data-card-id=system]")
            dismiss_focused("system", "#focus article[data-card-id=forecast]")
            dismiss_focused("forecast", "body")
            wait_for(lambda: not stage.window.get_visible())
            # A notice in the same turn hides the rail before its first frame.
            # The working card's clock must run until the rail becomes visible.
            covered = card("status", "Working", variant="working", accepted_mono_us=time.monotonic_ns() // 1000)
            covered.update(id="covered", state="pending")
            warning = card("status", "Please repeat", variant="notice", text="Please say that again.")
            scripts = []
            for message in (covered, warning | {"state": "error"}):
                (effect,) = stage.state.from_brain(message)
                scripts.append(receive_script(effect[1]))
            assert evaluate("".join(scripts) + "!document.querySelector('#rail').getClientRects().length")
            wait_for(lambda: "status" not in stage.state.arrived)
            assert "covered" in stage.state.arrived, "Hidden working card counted as painted"
            log = StringIO()
            with redirect_stderr(log):
                stage.show({"type": "dismiss", "v": 1, "id": "status"})
                wait_for(lambda: "covered" not in stage.state.arrived)
            report = log.getvalue()
            assert report.count("first_callback=") == report.count("frame_gap=") == 1, report
            assert "working card acceptance to paint" in report, report
            assert evaluate("document.querySelector('#focus .cc-working').offsetWidth > 0")
            if args.contrast:
                check_contrast(
                    stage.view,
                    evaluate,
                    {
                        "#focus .cc-working h2": ("Working caption", 4.5),
                        "#focus .cc-working .cc-badge svg": ("Working icon", 3.0),
                        "#focus .cc-working .cc-close svg": ("Working Dismiss", 3.0),
                    },
                )
            stage.clear()
            # A speech notice temporarily replaces the view, keeping
            # earlier cards available for both expiry and manual dismissal.
            notice = card("status", "I didn't get that", variant="notice", text="Please say one request.")
            notice.update(state="error", private=False)
            show(volume)
            show(track)
            for manual in (False, True):
                evaluate("document.querySelector('#rail [data-action=undo]').focus(); true")
                show(notice)
                assert evaluate("""(() => {
                    const message = document.querySelector('#focus .cc-notice .cc-message');
                    const line = document.createRange();
                    line.selectNodeContents(message);
                    return line.getClientRects().length === 1 && message.scrollWidth <= message.clientWidth;
                })()"""), "The speech prompt should fit on one line"
                assert evaluate("document.querySelector('#focus [data-card-id=status]').offsetWidth > 0")
                assert evaluate("document.querySelector('#rail').getClientRects().length === 0")
                assert evaluate("""(() => {
                    const r = document.querySelector('#focus .cc-notice').getBoundingClientRect();
                    return Math.abs(r.x + r.width / 2 - innerWidth / 2) <= 1
                        && Math.abs(r.y + r.height / 2 - innerHeight / 2) <= 1;
                })()"""), "A standalone speech notice should stay centred"
                assert evaluate("document.querySelectorAll('#rail article').length === 2")
                if manual:
                    dismiss_focused("status", "#focus article[data-card-id=info]")
                else:
                    stage.show({"type": "dismiss", "v": 1, "id": "status"})
                    assert evaluate("document.activeElement.matches('#rail [data-action=undo]')")
                assert evaluate("document.querySelector('#focus [data-card-id=info]').offsetWidth > 0")
                assert evaluate("document.querySelector('#rail [data-action=undo]').offsetWidth > 0")
            stage.clear()
            # Stop after a painted notice gave way to a result. Its timer
            # still runs in the brain but it is no longer on the page.
            show(notice)
            show(forecast)
            stage.show({"type": "dismiss", "v": 1, "id": "forecast"})
            assert not stage.window.get_visible()
            assert evaluate("!document.querySelector('article')")
            stage.show({"type": "dismiss", "v": 1, "id": "status"})
            # A new result beats the timer. The old notice must neither
            # reserve rail space nor displace that result on expiry.
            show(notice)
            show(forecast)
            assert evaluate("document.querySelector('#rail').getClientRects().length === 0")
            stage.show({"type": "dismiss", "v": 1, "id": "status"})
            assert evaluate("document.querySelector('#focus [data-card-id=forecast]').offsetWidth > 0")
            stage.clear()
            # Dismiss the newer result before the old notice expires.
            # A hidden notice must never be promoted back into view.
            show(volume)
            show(notice)
            show(forecast)
            dismiss_focused("forecast", "#focus article[data-card-id=system]")
            stage.show({"type": "dismiss", "v": 1, "id": "status"})
            assert evaluate("document.activeElement.matches('#focus article[data-card-id=system]')")
            stage.clear()
            show(notice)
            evaluate("document.querySelector('#focus .cc-close').focus(); true")
            show(forecast)
            assert evaluate("document.activeElement.matches('#focus article[data-card-id=forecast]')")
            dismiss_focused("forecast", "body")
            wait_for(lambda: not stage.window.get_visible())
            stage.show({"type": "dismiss", "v": 1, "id": "status"})
            assert evaluate("!document.querySelector('article')")
            # A result can beat expiry while WebKit has hidden the focused
            # button. Restore only that exact control, never a replacement.
            show(volume)
            evaluate("window.savedUndo = document.querySelector('#focus [data-action=undo]'); savedUndo.focus(); true")
            show(notice)
            show(forecast)
            assert evaluate("document.activeElement === savedUndo && savedUndo.matches('#rail button')")
            stage.show({"type": "dismiss", "v": 1, "id": "status"})
            assert evaluate("document.activeElement === savedUndo")
            show(notice)
            show(volume)
            assert evaluate("!savedUndo.isConnected && document.activeElement.matches('#focus article')")
            assert not actions
            evaluate("delete window.savedUndo")
            stage.clear()
            # A refused request reuses its working ID. The rail disappears
            # in place, without moving the notice between slots.
            for supersede in (False, True):
                show(volume)
                working = card("status", "Working", variant="working", label="weather")
                show(working | {"state": "pending"})
                assert evaluate(
                    "window.savedUndo = document.querySelector('#rail [data-action=undo]'); "
                    "savedUndo.focus(); document.activeElement === savedUndo"
                )
                show(notice)
                assert evaluate("document.querySelector('#rail').getClientRects().length === 0")
                if supersede:
                    show(forecast)
                else:
                    stage.show({"type": "dismiss", "v": 1, "id": "status"})
                assert evaluate("document.activeElement === savedUndo"), "In-place refusal lost the rail control"
                assert not actions
                evaluate("delete window.savedUndo")
                stage.clear()
            check_rail_selection(stage, show, evaluate, dismiss_focused, volume, track)
            check_notice_selection(stage, show, evaluate, dismiss_focused, notice, forecast)
            if not args.narrow:
                check_rail_controls(stage, show, evaluate, notice, forecast, volume, track)
            check_covered_rail(stage, show, evaluate, dismiss_focused, notice, forecast)
            if not args.narrow:
                check_scrolled_rail_selection(stage, show, evaluate, dismiss_focused, notice, forecast, volume, track)
            check_photo_notice_focus(stage, show, evaluate, volume, forecast)
            assert not actions
            # Consecutive notices keep the original control for expiry.
            show(volume)
            evaluate("document.querySelector('#focus [data-action=undo]').focus(); true")
            show(notice)
            show(notice | {"id": "next"})
            stage.show({"type": "dismiss", "v": 1, "id": "next"})
            assert evaluate("document.activeElement.matches('#focus [data-action=undo]')")
            stage.clear()
            # A replacement in the same turn cancels the notice paint.
            scripts = []
            for message in (notice, forecast):
                (effect,) = stage.state.from_brain(message)
                scripts.append(receive_script(effect[1]))
            assert evaluate("".join(scripts) + "!document.querySelector('.cc-notice')")
            wait_for(lambda: "forecast" not in stage.state.arrived)
            assert not stage.state.arrived and not actions
            stage.clear()
            # A shopper can scroll while the other shops are still answering.
            items = [dict(brand="Example", name=f"Jacket {i}", price="Price unavailable") for i in range(12)]
            items[1]["url"] = "https://shop.example/one"
            # Each shop can add a single result. Keep Dismiss and the first
            # item still as the list grows from shorter to taller than the window.
            show(card("products", "Jackets", items=[]) | {"state": "pending"})
            wait_for(lambda: evaluate("!document.getAnimations().length"))
            evaluate("document.querySelector('#focus .cc-close').focus(); true")
            close_top = "document.querySelector('#focus .cc-close').getBoundingClientRect().top"
            initial = float(evaluate(close_top, text=True))
            name_top = "document.querySelector('#focus .cc-product-name').getBoundingClientRect().top"
            first = None
            for count in (1, 2, 5):
                show(card("products", "Jackets", items=items[:count]) | {"state": "pending"})
                assert abs(float(evaluate(close_top, text=True)) - initial) <= 1, "New result moved Dismiss"
                assert evaluate("document.activeElement.matches('#focus .cc-close')")
                if first is None:
                    first = float(evaluate(name_top, text=True))
                else:
                    assert abs(float(evaluate(name_top, text=True)) - first) <= 1, "New result moved the first jacket"
            # Copying a name must survive a new shop, a catalogue swap
            # elsewhere in the list and the final switch out of Loading.
            assert evaluate("""(() => {
                getSelection().selectAllChildren(document.querySelectorAll('#focus .cc-product-name')[1]);
                return getSelection().toString() === 'Jacket 1';
            })()""")
            swapped = [dict(items[0], name="Field jacket", price="£76", in_stock=False), *items[1:6]]
            for rows, state in ((items[:6], "pending"), (swapped, "pending"), (swapped[:4], "ready")):
                show(card("products", "Jackets", items=rows, text=f"{len(rows)} items") | {"state": state})
                assert evaluate("getSelection().toString() === 'Jacket 1'"), "Shop update cleared selected text"
                assert evaluate("document.activeElement.matches('#focus .cc-close')")
                assert evaluate("document.querySelectorAll('#focus .cc-product').length", text=True) == str(len(rows))
                assert evaluate("!!document.querySelector('#focus .cc-searching')") == (state == "pending")
                assert evaluate("document.querySelector('#focus .cc-shop').ariaBusy === 'true'") == (state == "pending")
            assert evaluate("document.querySelector('#focus .cc-status').textContent === 'Card ready'")
            assert evaluate("document.querySelector('#focus .cc-price').textContent === '£76'")
            assert evaluate("document.querySelector('#focus .cc-stock').textContent === 'Sold out'")
            # The selected listing itself can acquire a price, sizes and then sell out.
            rows = swapped[:4]
            rows[1] = dict(rows[1], price="£54", in_stock=True, sizes=["S", "M"], image="https://shop.example/one.jpg")
            show(card("products", "Jackets", items=rows))
            assert evaluate("getSelection().toString() === 'Jacket 1'")
            assert evaluate("document.querySelectorAll('#focus .cc-price')[1].textContent === '£54'")
            assert evaluate("document.querySelectorAll('#focus .cc-stock')[1].textContent === 'SizesSM'")
            assert evaluate("!document.querySelector('#focus .cc-product img, #focus .cc-product a')")
            rows[1] = dict(rows[1], in_stock=False)
            show(card("products", "Jackets", items=rows))
            assert evaluate("getSelection().toString() === 'Jacket 1'")
            assert evaluate("document.querySelectorAll('#focus .cc-stock')[1].textContent === 'Sold out'")
            assert evaluate("document.activeElement.matches('#focus .cc-close')")
            # An identically named listing from another URL is a replacement.
            rows[1] = dict(rows[1], url="https://shop.example/two")
            show(card("products", "Jackets", items=rows))
            assert evaluate("getSelection().isCollapsed")
            evaluate("getSelection().removeAllRanges(); true")
            products = card("products", "Jackets", items=items[:8])
            show(products | {"state": "pending"})
            evaluate("document.querySelector('.cc-close').focus(); window.scrollTo(0, 120); true")
            wait_for(lambda: evaluate("window.scrollY === 120"))
            for count, state in ((9, "pending"), (12, "ready")):
                products["data"]["items"] = items[:count]
                show(products | {"state": state})
                assert evaluate("window.scrollY === 120"), "Product update lost the reading position"
                assert evaluate("document.activeElement.matches('#focus .cc-close')")
            # A catalogue reply can replace earlier rows with taller ones.
            # Read the sixth jacket with its top clipped, then with the tail
            # of the fifth showing above it. In both cases its name is visible.
            row = "document.querySelectorAll('#focus .cc-product')[5]"
            top = f"{row}.getBoundingClientRect().top"
            priced = dict(
                brand="Example",
                name="Lightweight water-repellent utility jacket · Dark green",
                price="£79.90",
                sizes=["XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL"],
            )
            for offset, counts in ((-18, (1, 4, 0)), (24, (5, 4, 0))):
                evaluate(f"{row}.scrollIntoView(); window.scrollBy(0, {-offset}); true")
                wait_for(lambda top=top, offset=offset: abs(float(evaluate(top, text=True)) - offset) <= 1)
                for count in counts:
                    changed = [priced] * count + items[count:]
                    show(card("products", "Jackets", items=changed))
                    assert abs(float(evaluate(top, text=True)) - offset) <= 1, "Price update moved the sixth jacket"
                    assert evaluate("document.activeElement.matches('#focus .cc-close')")
            # The fifth row can also grow while a second list is in front.
            # The sixth jacket was left 24 px below the top of the window.
            show(products | {"id": "coats"})
            assert evaluate("window.scrollY === 0")
            show(card("products", "Jackets", items=items[:4] + [priced] + items[5:]))
            assert abs(float(evaluate(top, text=True)) - 24) <= 1, "Returning from the rail moved the sixth jacket"
            assert evaluate("document.activeElement.matches('#focus .cc-close')")
            stage.show({"type": "dismiss", "v": 1, "id": "coats"})
            wait_for(lambda: evaluate("!document.querySelector('[data-card-id=coats]')"))
            show(products)
            evaluate("window.scrollTo(0, 120); true")
            wait_for(lambda: evaluate("window.scrollY === 120"))
            # A later request in the same utterance can cover the list.
            # Its own results start at the top, even above a focused rail card.
            show(products | {"id": "second"})
            assert evaluate("window.scrollY === 0"), "Second list opened partway down"
            assert evaluate("document.activeElement.matches('#rail .cc-close')")
            dismiss_focused("second", "#focus article[data-card-id=products]")
            assert evaluate("window.scrollY === 120"), "Second request lost the first list position"
            evaluate("document.querySelector('.cc-close').focus(); window.scrollTo(0, 120); true")
            # An unclear spoken request briefly covers the results, then expires.
            notice = card("status", "Please repeat", variant="notice", text="Please say one request.")
            show(notice | {"state": "error"})
            assert evaluate(
                "((rect) => rect.top >= 0 && rect.bottom <= innerHeight)("
                "document.querySelector('#focus [data-card-id=status]').getBoundingClientRect())"
            ), "Notice outside viewport"
            stage.show({"type": "dismiss", "v": 1, "id": "status"})
            wait_for(lambda: evaluate("!!document.querySelector('#focus [data-card-id=products]')"))
            assert evaluate("window.scrollY === 120"), "Notice expiry lost the reading position"
            assert evaluate("document.activeElement.matches('#focus .cc-close')")
            # Closing the notice by hand moves focus to the article. WebKit
            # can scroll its heading into view, losing the last product.
            evaluate("window.scrollTo(0, document.documentElement.scrollHeight); true")
            wait_for(lambda: evaluate("window.scrollY > 120"))
            bottom = evaluate("window.scrollY", text=True)
            show(notice | {"state": "error"})
            dismiss_focused("status", "#focus article[data-card-id=products]")
            assert evaluate("window.scrollY", text=True) == bottom, "Closing the notice lost the last product"
            stage.show({"type": "dismiss", "v": 1, "id": "products"})
            wait_for(lambda: not stage.window.get_visible())
            show(products | {"id": "another"})
            assert evaluate("window.scrollY === 0"), "A new request inherited the previous scroll position"
            stage.show({"type": "dismiss", "v": 1, "id": "another"})
            wait_for(lambda: not stage.window.get_visible())
            # Deliver a burst in one JS turn so the oldest card leaves the
            # eight-slot rail before the page gets an animation frame.
            scripts = []
            for i in range(10):
                (effect,) = stage.state.from_brain(track | {"id": f"burst_{i}"})
                scripts.append(receive_script(effect[1]))
            assert evaluate("".join(scripts) + "document.querySelectorAll('article').length === 9")
            wait_for(lambda: "burst_9" not in stage.state.arrived)
            assert not stage.state.arrived, "Evicted cards left pending paint timers"
            assert evaluate("document.activeElement === document.body")
            # A full rail loses its oldest card on every arrival. Keep the
            # keyboard near that end without selecting another action.
            assert evaluate(
                "document.querySelector('[data-card-id=burst_1] .cc-close').focus(); "
                "document.activeElement.matches('.cc-close')"
            )
            for i in (10, 11):
                show(track | {"id": f"burst_{i}"})
                assert evaluate(
                    f"document.activeElement.matches('#rail article[data-card-id=burst_{i - 8}]') && "
                    "document.activeElement.tabIndex === -1"
                ), "Lost keyboard position when the oldest card left the rail"
            evaluate("document.querySelector('[data-card-id=burst_7] .cc-close').focus(); true")
            show(track | {"id": "burst_12"})
            assert evaluate("document.activeElement.matches('[data-card-id=burst_7] .cc-close')")
            assert not actions and not stage.state.arrived
            assert set(stage.state.live) == {f"burst_{i}" for i in range(4, 13)}
        cleared = Event()
        stage.mask(cleared.set)
        wait_for(cleared.is_set)
        assert not stage.window.get_visible()
        assert evaluate("document.querySelectorAll('article').length === 0")
        assert evaluate("document.activeElement === document.body")
    # A hidden stage stays prewarmed. Final quit must release the native
    # objects too, even if Python has already dropped their wrappers.
    refs = [obj.weak_ref() for obj in (stage.window, stage.view, stage.session, stage.view.get_context())]
    stage.close()
    stage = None
    wait_for(lambda: all(ref() is None for ref in refs))


if __name__ == "__main__":
    main()
