""" "Take my picture" in a session (ADR 0004 step B): the camera card, then
the studio view, on the real stage hub. Offline: the photo session itself is
the fake camera and matte of test_studio_shoot."""

import asyncio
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
        "show me photos of Madrid",
        "hazme una lista",
        "find me a black jacket",
    ],
)
def test_other_requests_are_not_photo_requests(said):
    assert not answers.early_photo(said)


def _run(monkeypatch, photos, text="take my picture"):
    from freefall.server.stage import StageHub
    import json

    from test_stage import TOKEN, _next

    async def never(*a, **kw):
        raise AssertionError("a model or search was asked for a photo request")

    monkeypatch.setattr(answers, "answer", never)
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
                lines.append(await _next(reader, timeout=0.3))
        except asyncio.TimeoutError:
            return lines

    async def go():
        stage = StageHub(TOKEN)
        with ta.socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await stage.serve(path):
                window = await _stage(path)
                assert (await _next(window[0]))["type"] == "ready"
                cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
                async with ta._session(cfg, "dry-run") as (ws, s):
                    s.stage = stage
                    await ta._send(ws, "input.text.append", text=text)
                    seen = await ta._events(ws)
                shown = await read_all(window[0])
                window[1].close()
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


@pytest.mark.parametrize(
    "exc, words",
    [
        (live.NotReady("The studio model is not installed yet."), "studio model is not installed"),
        (CameraError("camera stopped: /dev/video0: Device or resource busy"), "camera did not work"),
    ],
)
def test_a_studio_that_cannot_run_is_a_short_notice(monkeypatch, exc, words):
    async def photos(show, **kw):
        raise exc

    seen, shown = _run(monkeypatch, photos)
    (notice,) = [m for m in shown if m.get("type") == "card"]
    assert (notice["kind"], notice["state"]) == ("status", "error") and words in notice["data"]["text"]
    assert not any(e["type"] == "computer.commands" for e in seen)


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
