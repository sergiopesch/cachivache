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


def test_a_failed_peek_is_dropped_at_once_and_costs_nothing():
    async def go():
        async def broken(pcm):
            raise RuntimeError("provider text")

        s = Speculative()
        s.start("a", b"\x00\x01", broken)
        await asyncio.sleep(0.01)
        assert len(s) == 0  # no request needed to let go of its traceback
        s.start("a", b"\x00\x01", broken)
        assert await s.take("a", b"\x00\x01", 2) is None

    run(go())


def test_idle_entries_expire_on_their_own():
    async def go():
        started = []

        async def ok(pcm):
            return "x"

        async def blocked(pcm):
            started.append(pcm)
            await asyncio.Event().wait()

        s = Speculative(ttl=0.05)
        s.start("a", b"\x01", ok)
        s.start("a", b"\x02", blocked)
        await asyncio.sleep(0.01)
        tasks = [e.task for e in s._items.values()]
        assert len(s) == 2 and started
        await asyncio.sleep(0.1)  # nothing else touches the store
        assert len(s) == 0
        assert all(t.done() for t in tasks)
        assert tasks[1].cancelled()  # the unused running task was cancelled

    run(go())


def test_expiry_spares_a_taken_task_and_a_replacement():
    async def go():
        async def slow(pcm):
            await asyncio.sleep(0.08)
            return "late"

        s = Speculative(ttl=0.05)
        s.start("a", b"\x01", slow)
        old = next(iter(s._items.values())).task
        # Taken before its timer: the timer passes while it runs, harmlessly.
        assert await s.take("a", b"\x01", 1) == "late"
        s.start("a", b"\x01", slow)  # the same bytes again: a new entry
        key, entry = next(iter(s._items.items()))
        s._drop(key, old)  # a stale drop for the same key keeps the new one
        assert len(s) == 1 and s._items[key] is entry and not entry.task.cancelled()
        await asyncio.sleep(0.07)
        assert len(s) == 0  # then its own timer drops it

    run(go())


def test_the_cap_cancels_the_oldest():
    async def go():
        async def slow(pcm):
            await asyncio.sleep(10)
            return "late"

        s = Speculative()
        for i in range(MAX_ENTRIES + 2):
            s.start("a", bytes([i, 0]), slow)
        assert len(s) == MAX_ENTRIES
        assert await s.take("a", bytes([0, 0]), 2) is None  # evicted
        for key in list(s._items):
            s._drop(key, s._items[key].task)
        await asyncio.sleep(0)

    run(go())


def test_default_ttl():
    assert Speculative()._ttl == TTL_S
