"""Still-image try-on (ADR 0004 step D): the providers' wire shapes and the
compositing that keeps Sergio's own pixels. Offline: synthetic photos, fake
HTTP."""

import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image, ImageChops, ImageDraw

from freefall.tryon import back, fashn, openai_edit
from freefall.tryon.base import TryOnError, data_uri, from_data_uri

W, H = 600, 900
HEAD = (270, 100, 330, 190)
TORSO = (230, 200, 370, 480)
LEGS = (250, 480, 350, 800)


def photo():
    """A studio photo: a figure with a textured face on white, and its matte."""
    img = Image.new("RGB", (W, H), (255, 255, 255))
    matte = Image.new("L", (W, H), 0)
    d, m = ImageDraw.Draw(img), ImageDraw.Draw(matte)
    d.rectangle(TORSO, fill=(40, 60, 150))
    d.rectangle(LEGS, fill=(50, 50, 55))
    d.ellipse(HEAD, fill=(205, 160, 130))
    for i, y in enumerate(range(HEAD[1] + 12, HEAD[3] - 8, 9)):
        d.line([(HEAD[0] + 14 + 3 * (i % 3), y), (HEAD[2] - 14, y)], fill=(90, 50, 40), width=3)
    d.rectangle((285, 190, 315, 200), fill=(205, 160, 130))
    for box in (TORSO, LEGS, (285, 190, 315, 200)):
        m.rectangle(box, fill=255)
    m.ellipse(HEAD, fill=255)
    return img, matte


def worn(framed, colour=(170, 30, 30), wider=12, shift=(0, 0), new_face=False):
    """A provider's answer: the framed picture with a new, wider top."""
    img, _ = photo()
    d = ImageDraw.Draw(img)
    d.rectangle((TORSO[0] - wider, TORSO[1], TORSO[2] + wider, TORSO[3]), fill=colour)
    if new_face:
        d.ellipse(HEAD, fill=(120, 200, 120))
    cut = Image.new("RGB", (framed.box[2] - framed.box[0], framed.box[3] - framed.box[1]), (255, 255, 255))
    cut.paste(img, (-framed.box[0], -framed.box[1]))
    out = cut.resize(framed.image.size, Image.Resampling.LANCZOS)
    return ImageChops.offset(out, *shift) if shift != (0, 0) else out


def png(img):
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def same(a, b, box):
    return ImageChops.difference(a.crop(box), b.crop(box)).getbbox() is None


def test_frame_is_two_by_three_with_the_whole_body_on_white():
    studio, matte = photo()
    f = back.frame(studio, matte)
    assert f.image.size == back.SIZE
    x0, y0, x1, y1 = f.box
    assert x0 <= TORSO[0] and x1 >= TORSO[2] and y0 < HEAD[1] and y1 > LEGS[3]
    assert abs((x1 - x0) / (y1 - y0) - 2 / 3) < 0.01
    assert f.image.getpixel((5, 5)) == (255, 255, 255)


def test_only_the_changed_clothing_comes_from_the_provider():
    studio, matte = photo()
    f = back.frame(studio, matte)
    out, kept = back.back(studio, matte, f, worn(f), "tops")
    assert kept.ok and kept.altered == 0 and kept.shift == (0, 0) and kept.head_diff < 3
    # The new top is there, wider than the old one.
    r, g, b = out.getpixel((300, 340))
    assert r > 140 and g < 60 and b < 60
    assert out.getpixel((TORSO[0] - 6, 340))[0] > 140
    # Head, legs and background are the photo's own pixels, byte for byte.
    assert same(out, studio, (0, 0, W, HEAD[3]))
    assert same(out, studio, (LEGS[0], LEGS[1] + 30, LEGS[2], LEGS[3]))
    assert same(out, studio, (0, 0, 150, H)) and same(out, studio, (450, 0, W, H))
    assert 0.05 < kept.share < 0.4


def test_a_slightly_shifted_answer_is_lined_up_on_the_head():
    studio, matte = photo()
    f = back.frame(studio, matte)
    scale = f.image.size[0] / (f.box[2] - f.box[0])
    out, kept = back.back(studio, matte, f, worn(f, shift=(round(8 * scale), round(-4 * scale))), "tops")
    assert kept.shift == (-8, 4) and kept.altered == 0
    assert same(out, studio, (0, 0, W, HEAD[3]))
    assert out.getpixel((300, 340))[0] > 140


def test_an_answer_that_redrew_the_face_is_refused():
    studio, matte = photo()
    f = back.frame(studio, matte)
    with pytest.raises(back.Misaligned, match="head"):
        back.back(studio, matte, f, worn(f, new_face=True), "tops")


def test_an_answer_in_another_shape_or_with_no_change_is_refused():
    studio, matte = photo()
    f = back.frame(studio, matte)
    with pytest.raises(back.Misaligned, match="shape"):
        back.back(studio, matte, f, Image.new("RGB", (1024, 1024), (255, 255, 255)), "tops")
    with pytest.raises(back.Misaligned, match="nothing changed"):
        back.back(studio, matte, f, f.image, "tops")


def test_nothing_outside_the_body_region_is_ever_taken():
    studio, matte = photo()
    f = back.frame(studio, matte)
    gen = worn(f)
    ImageDraw.Draw(gen).rectangle((0, 700, 120, 1400), fill=(0, 200, 0))  # a painted background patch
    out, kept = back.back(studio, matte, f, gen, "tops")
    assert kept.altered == 0 and same(out, studio, (0, 0, 150, H))


def leg_edit(base):
    """Codex's reproduction (#524): a green patch painted on the leg."""
    img = base.copy()
    ImageDraw.Draw(img).rectangle((275, 600, 325, 700), fill=(0, 250, 0))
    return img


def test_a_proposal_that_only_repaints_the_leg_is_refused_for_a_top():
    studio, matte = photo()
    f = back.frame(studio, matte)
    with pytest.raises(back.Misaligned):
        back.back(studio, matte, f, back.frame(leg_edit(studio), matte).image, "tops")


def test_a_top_that_comes_back_with_a_changed_leg_is_refused_whole():
    studio, matte = photo()
    f = back.frame(studio, matte)
    red = studio.copy()
    ImageDraw.Draw(red).rectangle(TORSO, fill=(170, 30, 30))
    with pytest.raises(back.Misaligned, match="more than the garment"):
        back.back(studio, matte, f, back.frame(leg_edit(red), matte).image, "tops")


def test_a_small_stray_change_outside_the_band_is_left_as_the_photo():
    studio, matte = photo()
    f = back.frame(studio, matte)
    red = studio.copy()
    d = ImageDraw.Draw(red)
    d.rectangle(TORSO, fill=(170, 30, 30))
    d.rectangle((290, 700, 302, 712), fill=(0, 250, 0))  # under 2% of the body
    out, kept = back.back(studio, matte, f, back.frame(red, matte).image, "tops")
    assert kept.altered == 0 and same(out, studio, (LEGS[0], 640, LEGS[2], LEGS[3]))
    assert out.getpixel((300, 340))[0] > 140


HAND = (175, 350, 229, 420)


def with_hand():
    """Codex's second reproduction (#524): a bare hand beside the torso."""
    studio, matte = photo()
    ImageDraw.Draw(studio).rectangle(HAND, fill=(205, 160, 130))
    ImageDraw.Draw(matte).rectangle(HAND, fill=255)
    return studio, matte


def test_skin_is_found_from_the_face_tone_and_clothing_is_not():
    from freefall.tryon import skin

    studio, matte = with_hand()
    found = skin.skin(studio, matte, (HEAD[0], HEAD[1], HEAD[2], 207))
    assert found.getpixel((200, 385)) == 255 and found.getpixel((300, 195)) == 255  # hand, neck
    assert found.getpixel((300, 340)) == 0 and found.getpixel((300, 650)) == 0  # top, trousers
    assert found.getpixel((100, 385)) == 0  # white background
    assert skin.skin(studio, Image.new("L", studio.size, 0), HEAD) is None  # no face: no map


def test_a_top_with_a_repainted_hand_never_changes_the_hand():
    studio, matte = with_hand()
    f = back.frame(studio, matte)
    new = studio.copy()
    d = ImageDraw.Draw(new)
    d.rectangle(TORSO, fill=(170, 30, 30))
    d.rectangle(HAND, fill=(0, 250, 0))
    with pytest.raises(back.Misaligned, match="must not redraw"):
        back.back(studio, matte, f, back.frame(new, matte).image, "tops")


@pytest.mark.parametrize("fill", [(105, 86, 72), (60, 45, 40), (230, 200, 180), (20, 20, 20), (120, 120, 120)])
def test_a_hand_of_any_tone_is_not_clothing(fill):
    """Codex's third reproduction (#524): a hand in shadow misses the face
    tone. It is still not the garment he wears, so it is never generated."""
    studio, matte = photo()
    ImageDraw.Draw(studio).rectangle(HAND, fill=fill)
    ImageDraw.Draw(matte).rectangle(HAND, fill=255)
    f = back.frame(studio, matte)
    new = studio.copy()
    d = ImageDraw.Draw(new)
    d.rectangle(TORSO, fill=(170, 30, 30))
    d.rectangle(HAND, fill=(0, 250, 0))
    with pytest.raises(back.Misaligned, match="must not redraw"):
        back.back(studio, matte, f, back.frame(new, matte).image, "tops")
    # With the hand only touched up, the top changes and the hand stays his.
    new = studio.copy()
    d = ImageDraw.Draw(new)
    d.rectangle(TORSO, fill=(170, 30, 30))
    d.rectangle((HAND[0] + 10, HAND[1] + 10, HAND[0] + 30, HAND[1] + 40), fill=(0, 250, 0))
    out, kept = back.back(studio, matte, f, back.frame(new, matte).image, "tops")
    assert kept.altered == 0 and same(out, studio, HAND) and out.getpixel((300, 340))[0] > 140


def test_clothing_is_found_by_the_colours_he_is_wearing():
    from freefall.tryon import skin

    studio, matte = with_hand()
    d = ImageDraw.Draw(studio)
    d.rectangle((TORSO[0], 300, TORSO[2], 330), fill=(240, 240, 240))  # a stripe across the chest sample
    box = (175, 100, 370, 800)
    tone = skin.skin(studio, matte, (HEAD[0], HEAD[1], HEAD[2], 205))
    worn = skin.clothing(studio, matte, box, (205, 534), "tops", tone)
    assert worn.getpixel((300, 400)) == 255 and worn.getpixel((300, 315)) == 255  # the top and its stripe
    assert worn.getpixel((200, 385)) == 0 and worn.getpixel((300, 650)) == 0  # hand; legs are outside the band
    assert worn.getpixel((100, 400)) == 0


def test_a_band_the_garments_colours_do_not_explain_is_not_trusted():
    from freefall.tryon import skin

    studio, matte = photo()
    d = ImageDraw.Draw(studio)
    for i, y in enumerate(range(TORSO[1], TORSO[3], 20)):  # every stripe another colour
        d.rectangle((TORSO[0], y, TORSO[2], y + 19), fill=((i * 53) % 256, (i * 97) % 256, (i * 151) % 256))
    d.rectangle((280, 275, 320, 330), fill=(40, 60, 150))  # only a small badge has the sampled colour
    tone = skin.skin(studio, matte, (HEAD[0], HEAD[1], HEAD[2], 205))
    worn = skin.clothing(studio, matte, (230, 100, 370, 800), (205, 534), "tops", tone)
    f = back.frame(studio, matte)
    if worn is None:
        with pytest.raises(back.Misaligned):
            back.back(studio, matte, f, worn_top(studio, matte), "tops")


def worn_top(studio, matte):
    new = studio.copy()
    ImageDraw.Draw(new).rectangle(TORSO, fill=(170, 30, 30))
    return back.frame(new, matte).image


def test_a_hand_the_provider_only_touched_up_stays_the_photos_hand():
    studio, matte = with_hand()
    f = back.frame(studio, matte)
    new = studio.copy()
    d = ImageDraw.Draw(new)
    d.rectangle(TORSO, fill=(170, 30, 30))
    d.rectangle((HAND[0] + 10, HAND[1] + 10, HAND[0] + 30, HAND[1] + 40), fill=(150, 100, 80))  # a redrawn knuckle
    out, kept = back.back(studio, matte, f, back.frame(new, matte).image, "tops")
    assert kept.altered == 0 and same(out, studio, HAND) and out.getpixel((300, 340))[0] > 140


def test_an_independent_garment_map_is_the_only_place_clothing_may_come_from():
    studio, matte = with_hand()
    f = back.frame(studio, matte)
    new = studio.copy()
    d = ImageDraw.Draw(new)
    d.rectangle(TORSO, fill=(170, 30, 30))
    garment = Image.new("L", studio.size, 0)
    ImageDraw.Draw(garment).rectangle((TORSO[0], TORSO[1], 300, TORSO[3]), fill=255)  # the left half only
    out, kept = back.back(studio, matte, f, back.frame(new, matte).image, "tops", garment=garment)
    assert kept.altered == 0 and out.getpixel((260, 340))[0] > 140
    assert same(out, studio, (310, TORSO[1], TORSO[2], TORSO[3])) and same(out, studio, HAND)


def test_a_photo_whose_head_gives_no_skin_tone_is_not_composited():
    studio, matte = photo()
    f = back.frame(studio, matte)
    headless = matte.copy()
    ImageDraw.Draw(headless).rectangle((0, 0, W, 199), fill=0)  # the matte lost the head
    # The "face" sampled is now the top itself, so the top reads as skin: refused, not guessed.
    with pytest.raises(back.Misaligned):
        back.back(studio, headless, f, worn(f), "tops")


def test_trousers_change_the_legs_and_leave_the_top_alone():
    studio, matte = photo()
    f = back.frame(studio, matte)
    new = studio.copy()
    ImageDraw.Draw(new).rectangle(LEGS, fill=(150, 120, 70))
    out, kept = back.back(studio, matte, f, back.frame(new, matte).image, "bottoms")
    assert kept.altered == 0 and out.getpixel((300, 650))[0] > 120
    assert same(out, studio, (0, 0, W, TORSO[1] + 150))


def test_the_kind_of_garment_must_be_named():
    studio, matte = photo()
    f = back.frame(studio, matte)
    with pytest.raises(TryOnError, match="kind of garment"):
        back.back(studio, matte, f, worn(f), "auto")


# ------------------------------------------------------------- providers


def serve(monkeypatch, module, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(module, "client", lambda url: httpx.AsyncClient(transport=transport))


def test_data_uris_round_trip_and_refuse_other_things():
    raw = png(Image.new("RGB", (4, 4)))
    assert from_data_uri(data_uri(raw)) == raw
    with pytest.raises(TryOnError):
        data_uri(b"GIF89a")
    for bad in (None, "https://cdn.example/x.png", "data:image/png;base64,***"):
        with pytest.raises(TryOnError):
            from_data_uri(bad)


def test_fashn_runs_then_polls_and_returns_the_picture(monkeypatch):
    person, garment, result = (
        png(Image.new("RGB", (8, 12))),
        png(Image.new("RGB", (8, 8))),
        png(Image.new("RGB", (2, 3))),
    )
    seen = []

    def handler(request):
        seen.append(request)
        assert request.headers["authorization"] == "Bearer k-test"
        if request.url.path == "/v1/run":
            return httpx.Response(200, json={"id": "abc-123", "error": None})
        assert request.url.path == "/v1/status/abc-123"
        n = sum(r.url.path.startswith("/v1/status") for r in seen)
        if n < 3:
            return httpx.Response(200, json={"id": "abc-123", "status": "processing", "error": None})
        return httpx.Response(
            200, json={"id": "abc-123", "status": "completed", "output": [data_uri(result)], "error": None}
        )

    serve(monkeypatch, fashn, handler)

    async def no_sleep(_):
        pass

    f = fashn.Fashn("k-test", sleep=no_sleep)
    assert asyncio.run(f.wear(person, garment, "tops")) == result
    sent = json.loads(seen[0].content)
    assert sent["model_name"] == "tryon-max"
    assert sent["inputs"]["model_image"] == data_uri(person) and sent["inputs"]["product_image"] == data_uri(garment)
    assert sent["inputs"]["return_base64"] is True and sent["inputs"]["generation_mode"] == "fast"
    assert f.ms["polls"] == 3
    legacy = fashn.body("tryon-v1.6", person, garment, "tops")["inputs"]
    assert (
        legacy["garment_image"] == data_uri(garment)
        and legacy["category"] == "tops"
        and legacy["mode"] == "performance"
    )


@pytest.mark.parametrize(
    "run, status, match",
    [
        (
            httpx.Response(401, json={"error": {"name": "Unauthorized", "message": "key k-test bad"}}),
            None,
            "HTTP 401 Unauthorized",
        ),
        (
            httpx.Response(200, json={"id": None, "error": {"name": "InputValidationError", "message": "x"}}),
            None,
            "InputValidationError",
        ),
        (
            None,
            httpx.Response(200, json={"status": "failed", "error": {"name": "PoseError", "message": "secret detail"}}),
            "PoseError",
        ),
        (None, httpx.Response(200, json={"status": "completed", "output": []}), "without a picture"),
        (
            None,
            httpx.Response(200, json={"status": "completed", "output": ["https://cdn.example/a.png"]}),
            "not an image",
        ),
        (None, httpx.Response(500, text="oops k-test"), "HTTP 500"),
    ],
)
def test_fashn_failures_are_short_and_never_quote_the_answer(monkeypatch, run, status, match):
    def handler(request):
        if request.url.path == "/v1/run":
            return run or httpx.Response(200, json={"id": "r1", "error": None})
        return status

    serve(monkeypatch, fashn, handler)

    async def no_sleep(_):
        pass

    with pytest.raises(TryOnError, match=match) as err:
        asyncio.run(
            fashn.Fashn("k-test", sleep=no_sleep).wear(png(Image.new("RGB", (4, 4))), png(Image.new("RGB", (4, 4))))
        )
    assert "k-test" not in str(err.value) and "secret" not in str(err.value) and "bad" not in str(err.value)


def test_fashn_needs_a_key_and_known_names():
    with pytest.raises(TryOnError, match="FASHN_API_KEY"):
        fashn.Fashn("")
    with pytest.raises(TryOnError):
        fashn.body("tryon-9", b"", b"")
    with pytest.raises(TryOnError):
        fashn.body("tryon-max", png(Image.new("RGB", (4, 4))), png(Image.new("RGB", (4, 4))), "hats")


def test_openai_edit_sends_both_pictures_and_reads_the_answer(monkeypatch):
    person, garment, result = (
        png(Image.new("RGB", (8, 12))),
        png(Image.new("RGB", (8, 8))),
        png(Image.new("RGB", (2, 3))),
    )
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(result).decode()}]})

    serve(monkeypatch, openai_edit, handler)
    p = openai_edit.OpenAIEdit("sk-test", back.SIZE)
    assert asyncio.run(p.wear(person, garment, "tops")) == result
    assert seen[0].url.path == "/v1/images/edits" and seen[0].headers["authorization"] == "Bearer sk-test"
    sent = json.loads(seen[0].content)
    assert [i["image_url"] for i in sent["images"]] == [data_uri(person), data_uri(garment)]
    assert sent["size"] == "1024x1536" and sent["input_fidelity"] == "high" and sent["n"] == 1
    assert "face" in sent["prompt"] and "top or jacket" in sent["prompt"]


def test_openai_edit_failures_are_short(monkeypatch):
    serve(
        monkeypatch,
        openai_edit,
        lambda r: httpx.Response(400, json={"error": {"code": "moderation_blocked", "message": "sk-test"}}),
    )
    with pytest.raises(TryOnError, match="HTTP 400 moderation_blocked") as err:
        asyncio.run(
            openai_edit.OpenAIEdit("sk-test", back.SIZE).wear(
                png(Image.new("RGB", (4, 4))), png(Image.new("RGB", (4, 4)))
            )
        )
    assert "sk-test" not in str(err.value)
    with pytest.raises(TryOnError):
        openai_edit.body(b"", b"", (1000, 1500))
