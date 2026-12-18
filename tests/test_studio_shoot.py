"""The photo session (studio/shoot.py) and the camera stream reader
(studio/camera.py). Offline: a fake camera process, synthetic frames, a
matte drawn by the test. No camera, no model."""

import asyncio
import io

import pytest
from PIL import Image, ImageDraw

from freefall.studio import camera, shoot
from freefall.studio.camera import Camera, CameraError, Frame
from freefall.studio.capture import Shutter

W, H = 320, 480


def person(pose="front", x=160):
    """A textured figure on a grey wall, and its exact matte."""
    half = 20 if pose == "side" else 80
    img = Image.new("RGB", (W, H), (90, 90, 90))
    d = ImageDraw.Draw(img)
    for y in range(40, 440, 4):
        d.line([(x - half, y), (x + half, y)], fill=(200, 150, 120) if (y // 4) % 2 else (60, 80, 160))
    matte = Image.new("L", (W, H), 0)
    ImageDraw.Draw(matte).rectangle([x - half, 40, x + half, 439], fill=255)
    return img, matte


def jpeg(img):
    out = io.BytesIO()
    img.save(out, "JPEG", quality=95)
    return out.getvalue()


class Matte:
    """A matter that returns the matte of whatever pose is on show."""

    def __init__(self):
        self.matte = None
        self.bad = 0

    def alpha(self, image):
        if self.bad and image.size == (W, H):
            self.bad -= 1
            return Image.new("L", image.size, 255)  # everything is body: fails the check
        return self.matte.resize(image.size)


class Faces:
    def __init__(self):
        self.n = 1

    def count(self, image):
        return self.n


class Cam:
    """Frames at 10 fps on a fake clock; the pose follows the shutter."""

    def __init__(self, shutter, matter, faces, fail_at=None):
        self.t = 0.0
        self.shutter, self.matter, self.faces, self.fail_at = shutter, matter, faces, fail_at
        self.n = 0

    async def next(self):
        self.n += 1
        if self.fail_at and self.n >= self.fail_at:
            raise CameraError("camera stopped")
        self.t += 0.1
        pose = self.shutter.view.pose or "front"
        img, self.matter.matte = person(pose)
        self.faces.n = 0 if pose == "back" else 1
        return Frame(self.t, jpeg(img), self.n)


def session(armed=False, fail_at=None, bad=0, limit=shoot.LIMIT_S, faces=True, note=None):
    sh, m, f = Shutter(armed=armed), Matte(), Faces()
    m.bad = bad
    cam = Cam(sh, m, f, fail_at)
    views = []

    async def show(view):
        views.append(view)

    async def go():
        return await shoot.run(
            cam, m, sh, show, faces=f if faces else None, limit=limit, clock=lambda: cam.t, note=note
        )

    return go, views, sh


def test_three_poses_give_three_checked_studio_photos_and_nothing_is_saved_in_dry_run():
    go, views, sh = session()
    s = asyncio.run(go())
    assert s.ended == "done" and [p.pose for p in s.photos] == ["front", "side", "back"]
    for p in s.photos:
        assert p.check.ok and p.check.altered == 0 and p.save is False
        assert p.studio.size == p.capture.size == (W, H)
        assert p.studio.getpixel((2, 2)) == (255, 255, 255)
        assert p.studio.getpixel((160, 200)) == p.capture.getpixel((160, 200))
    assert views[0].phase == "waiting" and views[-1].phase == "done"
    assert any(v.phase == "countdown" and v.countdown == 3 for v in views)
    # The card is only sent when it changes.
    assert all(a != b for a, b in zip(views, views[1:]))


def test_without_a_face_detector_the_three_poses_are_still_taken():
    """Sergio's first spoken try (18 Dec): no detector is installed, the pose
    check never said "front" and the card waited on "Face the camera" until
    the client gave up. A full-width outline now counts as the front or back
    pose that was asked for; the side is still read from the outline."""
    lines = []
    go, views, sh = session(faces=False, note=lines.append)
    s = asyncio.run(go())
    assert s.ended == "done" and [p.pose for p in s.photos] == ["front", "side", "back"]
    # Every step is logged as it happens, with what was measured and no pixels.
    assert sum("taken " in line for line in lines) == 3
    assert any("countdown 1/3 front" in line and "saw=facing" in line and "aspect=0.4" in line for line in lines)
    assert any("waiting 2/3 side" in line for line in lines) and all(len(line) < 200 for line in lines)


def test_armed_session_marks_photos_to_save():
    go, _, _ = session(armed=True)
    assert all(p.save for p in asyncio.run(go()).photos)


def test_a_cut_out_that_fails_its_check_is_not_kept_and_the_pose_is_taken_again():
    go, views, _ = session(bad=1)
    s = asyncio.run(go())
    assert s.retakes == 1 and s.ended == "done"
    assert [p.pose for p in s.photos] == ["front", "side", "back"]
    assert all(p.check.ok for p in s.photos)


def test_cut_outs_that_keep_failing_stop_the_session():
    go, views, sh = session(bad=99)
    s = asyncio.run(go())
    assert s.ended == "retakes" and s.photos == [] and views[-1].phase == "stopped"


def test_stop_during_the_cut_out_drops_the_late_photo_and_the_armed_view(monkeypatch):
    go, views, sh = session(armed=True)
    real = shoot._cut

    def cut(jpeg_bytes, matter):
        done = real(jpeg_bytes, matter)
        sh.stop()  # Stop lands while the worker is still cutting out the front photo
        return done

    monkeypatch.setattr(shoot, "_cut", cut)
    s = asyncio.run(go())
    assert s.ended == "stopped" and s.photos == []
    assert views[-1].phase == "stopped" and views[-1].armed is False
    assert not any(v.pose == "side" for v in views)


def test_stop_between_frames_ends_the_session_with_the_stopped_card():
    go, views, sh = session(armed=True)
    real_see = sh.see

    def see(look):
        out = real_see(look)
        if out[0].phase == "countdown":
            sh.stop()
        return out

    sh.see = see
    s = asyncio.run(go())
    assert s.ended == "stopped" and s.photos == [] and views[-1].phase == "stopped"


def test_camera_failure_stops_the_shutter_and_is_raised():
    go, views, sh = session(fail_at=5)
    with pytest.raises(CameraError):
        asyncio.run(go())
    assert views[-1].phase == "stopped" and not sh.armed


def test_session_nobody_finishes_times_out():
    go, views, _ = session(limit=1.0)
    s = asyncio.run(go())
    assert s.ended == "timeout" and s.photos == [] and views[-1].phase == "stopped"


def test_studio_card_carries_small_private_copies_and_says_what_was_saved():
    import base64
    import json

    from freefall.server.cards import STUDIO_BYTES, STUDIO_SIDE, studio_card
    from freefall.server.stage import card_message

    go, _, _ = session()
    card = studio_card(asyncio.run(go()).photos, cid="c_studio")
    assert card["kind"] == "profile" and card["private"] is True and card["state"] == "ready"
    assert card["data"]["saved"] is False and card["data"]["dry_run"] is True
    assert "nothing saved" in card["data"]["text"]
    assert [p["pose"] for p in card["data"]["photos"]] == ["front", "side", "back"]
    for p in card["data"]["photos"]:
        raw = base64.b64decode(p["image"].removeprefix("data:image/jpeg;base64,"))
        assert len(raw) <= STUDIO_BYTES and max(p["width"], p["height"]) <= STUDIO_SIDE
        assert Image.open(io.BytesIO(raw)).size == (p["width"], p["height"])
        assert p["unaltered"] is True
    assert len(json.dumps(card_message(card))) < 1 << 20
    assert studio_card([])["state"] == "error"
    # An armed shutter is permission, not a save: only the store's word counts.
    armed, _, _ = session(armed=True)
    photos = asyncio.run(armed()).photos
    unsaved = studio_card(photos)["data"]
    assert unsaved["saved"] is False and unsaved["dry_run"] is False and unsaved["text"].endswith("not saved")
    assert studio_card(photos, saved=True)["data"]["saved"] is True
    dry, _, _ = session()
    assert studio_card(asyncio.run(dry()).photos, saved=True)["data"]["saved"] is False


def test_preview_matter_is_the_same_model_at_a_smaller_side():
    from freefall.studio.onnx_matter import PRESETS, OnnxMatter

    class Sess:
        def get_inputs(self):
            return [type("I", (), {"name": "input"})()]

    m = OnnxMatter(Sess(), PRESETS["modnet"])
    small = m.at(256)
    assert small.session is m.session and small.preset.side == 256 and m.preset.side == 512
    with pytest.raises(ValueError):
        m.at(250)


# ---------------------------------------------------------------- camera


def part(data, boundary=b"--ffmpeg\r\n"):
    return boundary + b"Content-type: image/jpeg\r\nContent-length: %d\r\n\r\n" % len(data) + data + b"\r\n"


class Proc:
    def __init__(self, data, err=b""):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(data)
        self.stdout.feed_eof()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_data(err)
        self.stderr.feed_eof()
        self.returncode = None
        self.terminated = False

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    async def wait(self):
        return self.returncode


def test_command_copies_the_cameras_own_mjpeg_frames():
    cmd = camera.command("/dev/video9", (1280, 720), 30)
    assert cmd[0] == "ffmpeg" and "/dev/video9" in cmd and "1280x720" in cmd
    assert cmd[cmd.index("-c:v") + 1] == "copy" and cmd[cmd.index("-input_format") + 1] == "mjpeg"
    assert cmd[-1] == "-"  # to the pipe: nothing is written to disk


def test_camera_hands_out_the_newest_frame_and_ends_with_an_error():
    a, b = jpeg(person()[0]), jpeg(person("side")[0])
    made = []

    async def go():
        async def spawn():
            made.append(Proc(part(a) + part(b), err=b"/dev/video0: Device or resource busy\n"))
            return made[0]

        async with Camera(spawn=spawn) as cam:
            await asyncio.sleep(0.01)  # both frames arrive before anyone asks
            frame = await cam.next()
            assert frame.jpeg == b and frame.n == 2 and cam.frames == 2
            with pytest.raises(CameraError, match="busy"):
                await cam.next()

    asyncio.run(go())
    assert made[0].terminated


def test_a_camera_opened_again_reads_a_fresh_frame():
    a, b = jpeg(person()[0]), jpeg(person("side")[0])
    feeds = [part(a), part(b)]

    async def go():
        async def spawn():
            return Proc(feeds.pop(0))

        cam = Camera(spawn=spawn)
        got = []
        for _ in range(2):
            await cam.open()
            frame = await cam.next()
            got.append((frame.jpeg, frame.n, cam.frames))
            with pytest.raises(CameraError):
                await cam.next()
            await cam.close()
        return got

    assert asyncio.run(go()) == [(a, 1, 1), (b, 1, 1)]


def test_camera_refuses_a_stream_that_is_not_frames():
    async def go(data):
        async def spawn():
            return Proc(data)

        async with Camera(spawn=spawn) as cam:
            await cam.next()

    for data in (
        b"--ffmpeg\r\nContent-length: 99999999999\r\n\r\n",
        b"--ffmpeg\r\nContent-length: nine\r\n\r\n",
        part(b"not a jpeg at all"),
    ):
        with pytest.raises(CameraError):
            asyncio.run(go(data))


def test_camera_times_out_when_no_frame_comes():
    class Silent(Proc):
        def __init__(self):
            super().__init__(b"")
            self.stdout = asyncio.StreamReader()  # never fed

    async def go():
        async def spawn():
            return Silent()

        async with Camera(spawn=spawn) as cam:
            await cam.next(timeout=0.05)

    with pytest.raises(CameraError, match="no camera frame"):
        asyncio.run(go())
