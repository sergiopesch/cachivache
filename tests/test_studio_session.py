""" "Take my picture" in a session (ADR 0004 step B): the camera card, then
the studio view, on the real stage hub. Offline: the photo session itself is
the fake camera and matte of test_studio_shoot."""

import asyncio
import json
import os
from pathlib import Path

import pytest

import test_answers as ta
import test_studio_shoot as ts
from freefall.config import Config
from freefall.studio import live, shoot
from freefall.studio.camera import CameraError
from freefall.studio.capture import Shutter
from freefall.tools import answer as answers


@pytest.mark.parametrize(
    "said",
    [
        "take my picture",
        "Take my picture.",
        "can you take some photos of me?",
        "hey, take a picture of me please",
        "photograph me",
        "let's take my pictures",
        "take a picture",
        "snap a photo of me",
        "hazme una foto",
        "tómame unas fotos",
        "sácame una foto ahora",
    ],
)
def test_photo_requests_in_the_fixed_grammar(said):
    assert answers.early_photo(said) and answers.spoken_clause(said) is not None


@pytest.mark.parametrize(
    "said",
    [
        "take my jacket",
        "take a picture of the screen",
        "take a screenshot",
        "take a photo of this",
        "get my photos",
        "get the pictures",
        "take a shot",
        "get me some photos",
        "shoot a picture",
        "toma una foto",
        "show me photos of Madrid",
        "hazme una lista",
        "find me a black jacket",
    ],
)
def test_other_requests_are_not_photo_requests(said):
    assert not answers.early_photo(said)


async def _ready():
    return object()


def _run(monkeypatch, photos, text="take my picture", window=True, during=None, answer=None, before=None, reveal=True):
    if getattr(live.matter, "__module__", "") == live.__name__:
        monkeypatch.setattr(live, "matter", _ready)  # a loaded model, unless the test set its own
    from freefall.server.stage import StageHub
    import json

    from test_stage import TOKEN, _next

    async def never(*a, **kw):
        raise AssertionError("a model or search was asked for a photo request")

    monkeypatch.setattr(answers, "answer", answer or never)
    monkeypatch.setattr(live, "photos", photos)

    async def _stage(path):
        # A studio card is one long line: read with the hub's own line limit.
        reader, writer = await asyncio.open_unix_connection(str(path), limit=1 << 20)
        writer.write(json.dumps({"type": "hello", "v": 1, "token": TOKEN}).encode() + b"\n")
        await writer.drain()
        return reader, writer

    async def read_all(reader):
        lines = []
        try:
            while True:
                msg = await _next(reader, timeout=0.3)
                if msg is None:
                    return lines
                lines.append(msg)
        except asyncio.TimeoutError:
            return lines

    async def go():
        stage = StageHub(TOKEN)
        with ta.socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await stage.serve(path):
                win = await _stage(path) if window else None
                if win:
                    assert (await _next(win[0]))["type"] == "ready"
                cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
                async with ta._session(cfg, "dry-run") as (ws, s):
                    s.stage = stage
                    if before:
                        await before(stage, win)
                    await ta._send(ws, "input.text.append", text=text)
                    initial = []
                    if win and reveal and text == "take my picture":
                        while True:
                            msg = await _next(win[0])
                            initial.append(msg)
                            if not ta._is_working(msg):
                                break
                        if msg.get("kind") == "camera":
                            reply = {"type": "shown", "card": msg["id"], "ack": msg["data"]["ack"]}
                            win[1].write(json.dumps(reply).encode() + b"\n")
                            await win[1].drain()
                    if during:
                        await during(stage, win)
                    seen = await ta._events(ws)
                shown = initial + await read_all(win[0]) if win else []
                if win:
                    win[1].close()
                return seen, shown

    seen, shown = asyncio.run(go())
    return seen, [m for m in shown if not ta._is_working(m)]


def test_take_my_picture_shows_the_camera_card_then_the_studio_view(monkeypatch):
    async def photos(show, *, armed=False, **kw):
        assert armed is False  # nothing is saved until the profile store exists
        sh, m, f = Shutter(armed=armed), ts.Matte(), ts.Faces()
        cam = ts.Cam(sh, m, f)
        return await shoot.run(cam, m, sh, show, faces=f, clock=lambda: cam.t)

    seen, shown = _run(monkeypatch, photos)
    cards = [m for m in shown if m.get("type") == "card"]
    assert len({c["id"] for c in cards}) == 1  # one card, replaced in place
    assert cards[0]["kind"] == "camera" and cards[0]["data"]["phase"] == "waiting"
    assert any(c["kind"] == "camera" and c["data"]["phase"] == "countdown" for c in cards)
    last = cards[-1]
    assert last["kind"] == "profile" and last["private"] is True
    assert [p["pose"] for p in last["data"]["photos"]] == ["front", "side", "back"]
    assert last["data"]["saved"] is False
    assert all(c["private"] for c in cards)
    assert not [e for e in seen if e["type"] in ("say", "error", "computer.commands")]
    assert seen[-1]["data"]["state"] == "done"


def test_a_studio_with_no_model_is_only_a_short_notice(monkeypatch):
    async def photos(show, **kw):
        raise AssertionError("the camera was opened without a model")

    async def matter():
        raise live.NotReady("The studio model is not installed yet.")

    monkeypatch.setattr(live, "matter", matter)
    seen, shown = _run(monkeypatch, photos)
    (notice,) = [m for m in shown if m.get("type") == "card"]
    assert (notice["kind"], notice["state"]) == ("status", "error")
    assert "studio model is not installed" in notice["data"]["text"]
    assert not any(e["type"] == "computer.commands" for e in seen)


def test_a_camera_that_fails_takes_its_card_down_and_leaves_a_notice(monkeypatch):
    async def photos(show, **kw):
        raise CameraError("camera stopped: /dev/video0: Device or resource busy")

    seen, shown = _run(monkeypatch, photos)
    cards = [m for m in shown if m.get("type") == "card"]
    assert [c["kind"] for c in cards] == ["camera", "status"]
    assert "camera did not work" in cards[1]["data"]["text"]
    assert {"type": "dismiss", "id": cards[0]["id"]} in [{k: m[k] for k in ("type", "id") if k in m} for m in shown]


def test_closing_the_camera_card_stops_the_capture_and_nothing_more_is_shown(monkeypatch):
    state = {"cancelled": False, "shows": 0}

    async def photos(show, **kw):
        from freefall.studio.capture import View

        try:
            n = 0
            while True:  # a camera that would run for ever
                n += 1
                await show(View("waiting", "front", 1, 3, hint=f"frame {n}"))
                state["shows"] += 1
                await asyncio.sleep(0.02)
        except asyncio.CancelledError:
            state["cancelled"] = True  # live.photos closes the camera on this path
            raise

    async def during(stage, win):
        reader, writer = win
        from test_stage import _next

        while True:
            m = await _next(reader)
            if m.get("type") == "card" and m["kind"] == "camera":
                break
        writer.write(json.dumps({"type": "card_action", "card": m["id"], "action": "dismiss"}).encode() + b"\n")
        await writer.drain()

    seen, shown = _run(monkeypatch, photos, during=during)
    assert state["cancelled"]
    # Cards already on their way when he closed it may still arrive; once the
    # hub took the card down, nothing of this request is published again.
    kinds = [m.get("type") for m in shown]
    assert "dismiss" in kinds and "card" not in kinds[kinds.index("dismiss") :]
    assert seen[-1]["data"]["state"] == "done"
    assert not [e for e in seen if e["type"] == "error"]


def test_a_card_closed_before_the_capture_starts_never_opens_the_camera(monkeypatch):
    """Codex review on #524: Dismiss can land while the label goes out,
    before there is a capture to cancel."""
    from freefall.server.session import Session

    async def photos(show, **kw):
        raise AssertionError("the camera was opened after the card was closed")

    real = Session.label
    hold = {}

    async def label(self, text):
        if text == "Camera":
            # The window dismisses the camera card now; wait until the hub has taken it down.
            reader, writer = hold["win"]
            cid = next(iter(self.stage.cards))
            writer.write(json.dumps({"type": "card_action", "card": cid, "action": "dismiss"}).encode() + b"\n")
            await writer.drain()
            async with asyncio.timeout(2):
                while cid in self.stage.cards:
                    await asyncio.sleep(0.01)
        return await real(self, text)

    monkeypatch.setattr(Session, "label", label)

    async def during(stage, win):
        hold["win"] = win

    hold_run = _run  # the window must be known before the request is sent
    seen, shown = hold_run(monkeypatch, photos, during=None, before=during)
    assert seen[-1]["data"]["state"] == "done" and not [e for e in seen if e["type"] == "error"]


@pytest.mark.parametrize("reply", ["silent", "wrong", "dismiss"])
def test_camera_stays_closed_until_the_instructions_are_visible(monkeypatch, reply):
    from freefall.server import session
    from test_stage import _next

    opened = []

    async def photos(*a, **kw):
        opened.append(True)
        raise AssertionError("opened without a visible camera card")

    async def respond(stage, win):
        while True:
            card = await _next(win[0])
            if card.get("kind") == "camera":
                break
        assert card["data"]["ack"] and not opened
        if reply == "silent":
            return
        msg = (
            {"type": "shown", "card": card["id"], "ack": "wrong"}
            if reply == "wrong"
            else {"type": "card_action", "card": card["id"], "action": "dismiss"}
        )
        win[1].write(json.dumps(msg).encode() + b"\n")
        await win[1].drain()

    if reply != "dismiss":
        monkeypatch.setattr(session, "CAMERA_SHOWN_S", 0.2)
    _, shown = _run(monkeypatch, photos, during=respond, reveal=False)
    assert not opened
    assert any(m["type"] == "dismiss" for m in shown)
    assert any(m.get("kind") == "status" for m in shown) == (reply != "dismiss")


def test_with_no_window_connected_the_camera_never_opens(monkeypatch):
    async def photos(show, **kw):
        raise AssertionError("the camera was opened with no window to show the card")

    seen, _ = _run(monkeypatch, photos, window=False)
    assert [e["data"]["code"] for e in seen if e["type"] == "error"] == ["camera"]


@pytest.mark.parametrize("said", ["get my photos", "can you get the pictures?", "take a shot"])
def test_requests_that_only_mention_photos_never_open_the_camera(monkeypatch, said):
    async def photos(show, **kw):
        raise AssertionError("the camera was opened for a request that did not ask for a photo")

    async def answer(request, provider, key, **kw):
        return answers.Outcome("answer", "ok", "", [], {"route": 1.0})

    seen, _ = _run(monkeypatch, photos, text=said, answer=answer)
    assert seen[-1]["data"]["state"] == "done"


def test_live_refuses_plainly_without_a_model(monkeypatch, tmp_path):
    monkeypatch.delenv(live.ENV, raising=False)
    work = tmp_path / "base" / "worktrees" / "claude-voice"
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    with pytest.raises(live.NotReady, match="not installed"):
        live.model_path()
    shared = tmp_path / "base" / "models" / "matting"
    shared.mkdir(parents=True)
    (shared / "modnet.onnx").write_bytes(b"x")
    assert live.model_path() == shared / "modnet.onnx"  # the shared models folder of LOCAL-LAYOUT.md
    monkeypatch.setenv(live.ENV, str(tmp_path / "none.onnx"))
    with pytest.raises(live.NotReady, match="missing"):
        live.model_path()
    bad = tmp_path / "modnet.onnx"
    bad.write_bytes(b"not a model")
    monkeypatch.setenv(live.ENV, str(bad))
    with pytest.raises(live.NotReady):
        asyncio.run(live.matter())


def test_camera_stays_closed_if_confirming_socket_disconnects_during_label(monkeypatch):
    from freefall.server.session import Session

    real = Session.label
    opened = []

    async def photos(*args, **kwargs):
        opened.append(True)
        raise AssertionError("opened after the stage disconnected")

    async def label(self, text):
        if text == "Camera":
            window.close()
            async with asyncio.timeout(2):
                while self.stage.stages:
                    await asyncio.sleep(0)
        return await real(self, text)

    async def remember(stage, win):
        nonlocal window
        window = win[1]

    window = None
    monkeypatch.setattr(Session, "label", label)
    _, shown = _run(monkeypatch, photos, before=remember)
    assert shown[0]["kind"] == "camera" and not opened
