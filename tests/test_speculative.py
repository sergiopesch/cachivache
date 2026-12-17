"""Speculative transcripts: reused only for the same bytes, kept briefly."""

import asyncio

from freefall.audio.speculative import MAX_ENTRIES, TTL_S, Speculative


def run(coro):
    return asyncio.run(coro)


def test_reused_once_for_the_same_leading_bytes_and_stt():
    async def go():
        calls = []

        async def stt(pcm):
            calls.append(pcm)
            return "hello"

        s = Speculative()
        s.start("a", b"\x01\x02", stt)
        s.start("a", b"\x01\x02", stt)  # the same bytes are not transcribed twice
        assert await s.take("b", b"\x01\x02\x00\x00", 2) is None  # another STT
        assert await s.take("a", b"\x01\x02\x00\x00", 2) == "hello"
        assert await s.take("a", b"\x01\x02\x00\x00", 2) is None  # taken once
        assert len(calls) == 1

    run(go())


def test_no_peek_bad_length_or_other_bytes_fall_back():
    async def go():
        async def stt(pcm):
            return "x"

        s = Speculative()
        s.start("a", b"\x01\x02", stt)
        for pcm, n in ((b"\x01\x02", None), (b"\x01\x02", 0), (b"\x01\x02", 4), (b"\x09\x02\x00\x00", 2)):
            assert await s.take("a", pcm, n) is None

    run(go())


def test_failures_expiry_and_the_cap():
    async def go():
        now = [0.0]
        s = Speculative(clock=lambda: now[0])

        async def broken(pcm):
            raise RuntimeError("provider text")

        s.start("a", b"\x00\x01", broken)
        assert await s.take("a", b"\x00\x01", 2) is None  # a failed peek costs nothing

        async def slow(pcm):
            await asyncio.sleep(10)
            return "late"

        for i in range(MAX_ENTRIES + 2):
            s.start("a", bytes([i, 0]), slow)
        assert len(s) == MAX_ENTRIES
        now[0] = TTL_S + 1
        s._prune()
        assert len(s) == 0
        await asyncio.sleep(0)

    run(go())
