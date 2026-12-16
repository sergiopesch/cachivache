import asyncio

import pytest

from freefall.audio import VoicePipeline

RATE = 16_000
SPEECH = b"\x40\x1f" * (RATE * 90 // 1000)
SILENCE = b"\x00\x00" * (RATE // 2)


class DelayedPartial:
    name = "fixture"

    def __init__(self):
        self.started = asyncio.Event()
        self.resume = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.calls = 0

    async def transcribe(self, pcm, rate):
        self.calls += 1
        if self.calls != 1:
            return "the final verified transcript"
        self.started.set()
        try:
            await self.resume.wait()
            return "an outdated partial transcript"
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def test_late_partial_cannot_emit_an_intent_after_final():
    async def scenario():
        stt = DelayedPartial()
        intents, finals = [], []

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await stt.started.wait()
            yield SILENCE, RATE
            stt.resume.set()

        pipeline = VoicePipeline(stt, None, partial_every_s=0, on_intent=intents.append, on_final=finals.append)
        events = await asyncio.wait_for(pipeline.run(chunks()), 3)
        assert finals == intents == ["the final verified transcript"]
        assert [event.kind for event in events] == ["final"]

    asyncio.run(scenario())


def test_input_failure_cancels_pending_partial():
    async def scenario():
        stt = DelayedPartial()

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await stt.started.wait()
            raise OSError("synthetic input failure")

        pipeline = VoicePipeline(stt, None, partial_every_s=0)
        with pytest.raises(OSError, match="synthetic input failure"):
            await asyncio.wait_for(pipeline.run(chunks()), 3)
        assert stt.cancelled.is_set()

    asyncio.run(scenario())


def test_running_intent_callback_can_receive_final_before_finishing():
    async def scenario():
        stt = DelayedPartial()
        stt.resume.set()
        intent_started = asyncio.Event()
        final_seen = asyncio.Event()
        intent_done = asyncio.Event()

        async def on_intent(_text):
            intent_started.set()
            await final_seen.wait()
            intent_done.set()

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await intent_started.wait()
            yield SILENCE, RATE

        pipeline = VoicePipeline(
            stt,
            None,
            partial_every_s=0,
            on_intent=on_intent,
            on_final=lambda _text: final_seen.set(),
        )
        await asyncio.wait_for(pipeline.run(chunks()), 3)
        assert intent_done.is_set()

    asyncio.run(scenario())


@pytest.fixture
def snapshot_sizes(monkeypatch):
    from freefall.audio import vad

    sizes = []

    def snapshot(buf):
        sizes.append(len(buf))
        return bytes(buf)

    monkeypatch.setattr(vad, "bytes", snapshot, raising=False)
    return sizes


def test_no_unused_pcm_snapshots_between_transcriptions(snapshot_sizes):
    captured = []

    class Recorder:
        async def transcribe(self, pcm, rate):
            captured.append(pcm)
            return "fixture"

    async def chunks():
        for _ in range(10):
            yield SPEECH, RATE
        yield SILENCE, RATE
        yield SPEECH, RATE
        yield SPEECH, RATE  # flush on stream end

    pipe = VoicePipeline(Recorder(), None, partial_every_s=float("inf"))
    asyncio.run(pipe.run(chunks()))
    assert captured == [SPEECH * 10 + SILENCE, SPEECH * 2]
    assert snapshot_sizes == list(map(len, captured))


def test_busy_transcriber_skips_snapshots_but_keeps_every_chunk(snapshot_sizes):
    async def scenario():
        stt = DelayedPartial()

        async def chunks():
            yield SPEECH, RATE
            yield SPEECH, RATE
            await stt.started.wait()
            for _ in range(10):
                yield SPEECH, RATE
            yield SILENCE, RATE

        pipe = VoicePipeline(stt, None, partial_every_s=0)
        await asyncio.wait_for(pipe.run(chunks()), 3)
        assert stt.cancelled.is_set()
        assert snapshot_sizes == [2 * len(SPEECH), 12 * len(SPEECH) + len(SILENCE)]

    asyncio.run(scenario())


def test_partial_due_while_measuring_the_chunk(monkeypatch):
    import time
    from types import SimpleNamespace

    from freefall.audio import vad, voice

    now = 0.0
    measure = vad.rms_dbfs

    def timed_measure(pcm):
        nonlocal now
        now += 1
        return measure(pcm)

    monkeypatch.setattr(vad, "rms_dbfs", timed_measure)
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=lambda: now, perf_counter=time.perf_counter))

    async def chunks():
        yield SPEECH, RATE
        yield SPEECH, RATE  # measuring this chunk crosses the partial deadline
        await asyncio.sleep(0)
        yield SILENCE, RATE

    captured = []

    class Recorder:
        async def transcribe(self, pcm, rate):
            captured.append(pcm)
            return "fixture"

    asyncio.run(VoicePipeline(Recorder(), None, partial_every_s=1).run(chunks()))
    assert captured == [SPEECH * 2, SPEECH * 2 + SILENCE]
