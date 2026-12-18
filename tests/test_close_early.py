"""A complete instant command closes the utterance without waiting out the
pause (hands-free, Linux): the brain's side."""

import asyncio

import pytest

from freefall.audio import speculative
from freefall.server.session import Session
from freefall.tools import spotify

from test_server import HEADER, client, send

_SPEECH = b"\x00\x10\x00\xf0" * 12000


@pytest.mark.parametrize(
    "heard",
    [
        "Turn the volume down a bit.",
        "Turn the music down a bit, please.",
        "That is too loud. Okay, turn the music down a little.",
        "Set the volume to twenty percent.",
        "Mute.",
        "Pause.",
        "Stop.",
        "Pause the music.",
        "Next song.",
        "Um, turn the volume up a bit.",
    ],
)
def test_one_whole_instant_command_closes_early(heard):
    assert Session.closes_early(_session(), heard)


@pytest.mark.parametrize(
    "heard",
    [
        "",
        "Turn the volume",  # no end of sentence: he may be mid-phrase
        "Turn the volume down",
        "Turn the volume down...",
        "Turn the volume down\u2026",
        "Turn the volume down,",
        # ThinkPad, 18 Dec: a bare up or down often goes on ("to twenty percent").
        "Turn the volume down.",
        "That is too loud. Okay, turn the music down.",
        "Volume up!",
        "Sube el volumen.",
        "Play.",  # often the start of "play some jazz"
        "Resume.",
        "Pause?",  # asked, not told (Codex on #549)
        "Turn the volume down?",
        "Pause?!",  # still asked
        "Can you turn the volume down?",
        "Play some jazz.",  # a music search often goes on: "by Miles Davis"
        "Um, play some house music.",
        "Play some jazz by.",
        "Play some jazz on.",
        "Play some.",
        "Play some jazz. Or maybe not.",
        "Turn the volume down. Or maybe not.",  # withdrawn after
        "Turn the volume down. It is late.",  # still talking
        "Turn the volume down and play some jazz.",  # two requests
        "Play some jazz. Turn it up.",
        "Play some jazz. Never mind.",  # withdrawn
        "Turn the volume down. No, up.",
        "What's the weather in Paris?",  # a question: the answer path waits as before
        "What time is it in Tokyo?",
        "Open Firefox.",  # not a kind that is whole when heard
        "Type hello world.",
        'Type "pause."',
        "Scroll down.",
        "It was a long day.",  # chatter
        "I think the volume is fine.",
    ],
)
def test_anything_else_waits_out_the_pause(heard):
    assert not Session.closes_early(_session(), heard)


class _S:
    platform = "linux"
    _WHOLE_KINDS = Session._WHOLE_KINDS
    _HOW_MUCH = Session._HOW_MUCH


def _session():
    return _S()


class _STT:
    def __init__(self, text):
        self.text = text

    async def transcribe(self, pcm, rate):
        return self.text


def _rig(monkeypatch, text):
    monkeypatch.setattr(speculative, "SPECULATIVE", speculative.Speculative())
    monkeypatch.setattr("freefall.server.session.SPECULATIVE", speculative.SPECULATIVE)
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **k: _STT(text))
    monkeypatch.setattr(spotify, "_shared", [None])


async def _answers(ws, wait=0.2):
    got = []
    try:
        async with asyncio.timeout(wait):
            while True:
                import json

                msg = await ws.recv()
                if isinstance(msg, str):
                    got.append(json.loads(msg))
    except TimeoutError:
        pass
    return [e for e in got if e["type"] == "input.audio.complete"]


@pytest.mark.parametrize(
    "text, caps, told",
    [
        ("Turn the volume down a bit.", ["speech.close_early"], True),
        ("Turn the volume down a bit.", [], False),  # a client that did not ask is told nothing
        ("What's the weather in Paris?", ["speech.close_early"], False),
        ("Turn the volume down and", ["speech.close_early"], False),
    ],
)
def test_the_peeks_session_is_told_once_with_the_peeks_length(monkeypatch, text, caps, told):
    _rig(monkeypatch, text)

    async def run():
        async with client(platform="linux", capabilities=caps) as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + _SPEECH)
            await send(ws, "input.audio.peek")
            answers = await _answers(ws)
            assert [a["data"] for a in answers] == ([{"peeked": len(_SPEECH)}] if told else [])
            # Nothing was started from the peek: no task, no command.
            assert s.current is None and s.job is None

    asyncio.run(run())
