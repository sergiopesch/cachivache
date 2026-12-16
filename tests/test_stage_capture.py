"""Stage masking across sessions and Live (ADR 0003): what the hosted models
may see while the stage window shows answers. Offline: real stage hub on a
private socket, a fake stage window that confirms masks, fake Live backend."""

import asyncio
import os
from pathlib import Path

import pytest
from test_live import jpeg, local_session
from test_stage import TOKEN, Owner, _answer_masks, _next, _stage, card
from ws_test_server import socket_dir

from freefall.server.session import LiveStartError
from freefall.server.stage import CaptureRefused, StageHub
from freefall.types import Frame


async def _until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.005)


async def _with_window(test):
    """Run test(hub, path, window) with one stage window that confirms masks."""
    hub = StageHub(TOKEN)
    with socket_dir() as tmp:
        os.chmod(tmp, 0o700)
        path = Path(tmp) / "stage.sock"
        async with await hub.serve(path):
            reader, writer = await _stage(path)
            window = []
            task = asyncio.create_task(_answer_masks(reader, writer, window))
            try:
                await _until(lambda: window)
                assert window[0]["type"] == "ready"
                return await test(hub, path, window)
            finally:
                task.cancel()
                writer.close()


def test_after_a_lost_stage_an_immediate_retry_stays_refused_until_a_stage_confirms():
    async def t(hub, path):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        reader, writer = await _stage(path)  # stalled: never confirms
        assert (await _next(reader))["type"] == "ready"
        await asyncio.sleep(0.05)
        with pytest.raises(CaptureRefused):
            async with hub.masked(timeout=0.2):
                pass
        # Retry at once, no reconnect: the lost window may still show the card.
        with pytest.raises(CaptureRefused):
            async with hub.masked(timeout=0.2):
                pass
        # A window that connects and confirms a mask clears the doubt.
        reader2, writer2 = await _stage(path)
        window = []
        confirming = asyncio.create_task(_answer_masks(reader2, writer2, window))
        await asyncio.sleep(0.05)
        async with hub.masked(timeout=1) as hid:
            assert hid == 1
        assert not hub.suspect
        confirming.cancel()
        writer.close()
        writer2.close()

    async def run():
        hub = StageHub(TOKEN)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await hub.serve(path):
                await t(hub, path)

    asyncio.run(run())


def test_an_answer_waits_for_another_sessions_capture_and_a_capture_waits_for_an_answer():
    async def t(hub, path, window):
        order = []
        capturing, release = asyncio.Event(), asyncio.Event()

        async def capture(name):
            async with hub.masked():
                order.append(f"{name} masked")
                capturing.set()
                await release.wait()
            order.append(f"{name} done")

        async def answer():
            async with hub.showing():
                order.append("answer shown")
                await asyncio.sleep(0.1)  # the card or notification goes up
                order.append("answer done")

        first = asyncio.create_task(capture("A"))
        await capturing.wait()
        shown = asyncio.create_task(answer())
        await asyncio.sleep(0.1)
        assert "answer shown" not in order  # not while A captures
        release.set()
        await first
        capturing.clear()
        release.clear()
        await asyncio.sleep(0.02)
        second = asyncio.create_task(capture("B"))  # starts while the answer is going up
        await asyncio.sleep(0.02)
        release.set()
        await asyncio.gather(shown, second)
        return order

    order = asyncio.run(_with_window(t))
    assert order == ["A masked", "A done", "answer shown", "answer done", "B masked", "B done"]


def _live_session(hub, capabilities):
    s, _ = local_session()
    s.stage_view = hub
    s.capabilities = set(capabilities)
    return s


def test_live_keeps_the_stage_masked_and_streams_only_frames_grabbed_after():
    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        await s.live_start()
        try:
            assert hub._masks == 1 and window[-1]["type"] == "mask"
            assert s.capture_after is not None
            backend = s.live.backend
            # Let Live process the fixture’s unstamped frame before adding
            # the late one. Otherwise the stream can coalesce the two.
            metrics = s.live.metrics
            await _until(lambda: metrics.frames_skipped == 1)
            assert backend.frames_sent == 0 and s.newest_allowed() is None
            late = Frame(jpeg(), 1280, 831, s.clock.now(), meta={"after_brain_ts": s.capture_after - 1})
            s.ring.push(late)
            await _until(lambda: metrics.frames_skipped == 2)
            assert backend.frames_sent == 0 and s.newest_allowed() is None
            ok = Frame(jpeg(640, 400), 640, 400, s.clock.now(), meta={"after_brain_ts": s.capture_after})
            s.ring.push(ok)
            await _until(lambda: backend.frames_sent == 1)
            assert s.newest_allowed() is ok
            # A card published during Live is kept and not shown.
            assert await hub.publish(card("c_2"), owner=Owner()) == 0
        finally:
            await s.live_stop()
        await _until(lambda: any(m.get("id") == "c_2" for m in window))
        assert hub._masks == 0
        assert [m["id"] for m in window if m["type"] == "card"][-2:] == ["c_1", "c_2"]

    asyncio.run(_with_window(t))


def test_live_without_acquisition_stamps_does_not_start_while_cards_would_hide():
    async def t(hub, path, window):
        await hub.publish(card("c_1"), owner=Owner())
        s = _live_session(hub, {"ax.query"})
        with pytest.raises(LiveStartError):
            await s.live_start()
        assert s.live is None and hub._masks == 0

    asyncio.run(_with_window(t))


def test_with_no_stage_connected_frames_from_before_still_never_reach_a_model():
    """A window that showed an answer may be gone (closed, lost after a mask
    timeout): frames this session took while it was up must not be used."""

    async def run():
        hub = StageHub(TOKEN)  # enabled, nothing connected
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        old = s.ring.newest()  # taken before, possibly with a card on screen
        async with s._stage_masked():
            assert s.capture_after is not None
            assert not s.frame_allowed(old) and s.newest_allowed() is None
            new = Frame(jpeg(), 1280, 831, s.clock.now(), meta={"after_brain_ts": s.capture_after})
            s.ring.push(new)
            assert s.newest_allowed() is new
        assert s.capture_after is None

    asyncio.run(run())


def test_live_check_never_shows_the_decider_a_frame_from_before_the_mask():
    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        await s.live_start()
        try:
            seen = []

            async def decide(questions, images=()):
                seen.append(list(images))
                return []

            s.live.decider.decide = decide
            s.live.last_act_t = -1e9  # no recent action to wait for
            assert (await s.live.tool_check("is it done?"))["ok"] is False  # only the old frame
            assert seen == []
            ok = Frame(jpeg(), 1280, 831, s.clock.now(), meta={"after_brain_ts": s.capture_after})
            s.ring.push(ok)
            await s.live.tool_check("is it done?")
            assert seen == [[ok]]
        finally:
            await s.live_stop()

    asyncio.run(_with_window(t))


def test_a_live_replacement_keeps_its_own_mask_when_the_old_stream_finishes_closing():
    from unittest.mock import AsyncMock

    from freefall.live.base import LiveEvent

    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        await s.live_start()
        s.emit = AsyncMock()
        old = s.live
        closing, release = asyncio.Event(), asyncio.Event()

        async def slow_close():
            closing.set()
            await release.wait()

        old.backend.close = slow_close
        await old.backend.q.put(LiveEvent("closed"))
        try:
            await asyncio.wait_for(closing.wait(), 2)
            await s.live_stop()
            await s.live_start()
            replacement = s.live
            assert replacement is not old and hub._masks == 2
            release.set()
            await asyncio.wait_for(old.loops[0], 2)
            await asyncio.sleep(0.05)
            # The old stream let go of its mask only; the replacement's holds.
            assert s.live is replacement and hub._masks == 1
            assert s.capture_after is not None and s.newest_allowed() is None
        finally:
            release.set()
            await s.live_stop()
        await asyncio.sleep(0.05)
        assert hub._masks == 0 and s.capture_after is None and s.live_masks == 0

    asyncio.run(_with_window(t))


async def _stamp_when_masked(s, size=(640, 400)):
    """Push one frame grabbed after the boundary as soon as the stage is masked."""
    for _ in range(200):
        if s.capture_after is not None:
            f = Frame(jpeg(*size), size[0], size[1], s.clock.now(), meta={"after_brain_ts": s.capture_after})
            s.ring.push(f)
            return f
        await asyncio.sleep(0.005)
    raise AssertionError("never masked")


class _SeeingDecider:
    name = "hosted"

    def __init__(self):
        self.seen = []

    async def decide(self, questions, text="", images=()):
        self.seen.append(list(images))
        return []


def test_mcp_decide_masks_the_stage_and_sends_only_frames_grabbed_after(monkeypatch):
    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        s.local = False  # a client's frames, as on Linux
        old = s.ring.newest()  # may show the card
        decider = _SeeingDecider()
        monkeypatch.setattr("freefall.server.session.get_decider", lambda *a, **k: decider)
        stamped = asyncio.create_task(_stamp_when_masked(s))
        await s.call("decide", questions=[{"name": "q", "kind": "predicate", "instructions": "is it open?"}])
        ok = await stamped
        assert decider.seen == [[ok]] and old not in decider.seen[0]
        assert any(m["type"] == "mask" for m in window)
        await asyncio.sleep(0.05)
        assert hub._masks == 0 and window[-1]["type"] == "card"  # shown again after

    asyncio.run(_with_window(t))


def test_mcp_decide_and_observe_are_refused_without_a_frame_grabbed_after(monkeypatch):
    monkeypatch.setattr("freefall.server.session.STAGE_FRAME_TIMEOUT_S", 0.2)

    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        s.local = False  # a client's frames, as on Linux
        decider = _SeeingDecider()
        monkeypatch.setattr("freefall.server.session.get_decider", lambda *a, **k: decider)
        with pytest.raises(CaptureRefused):
            await s.call("decide", questions=[{"name": "q", "kind": "predicate", "instructions": "is it open?"}])
        with pytest.raises(CaptureRefused):
            await s.call("observe")
        assert decider.seen == []

    asyncio.run(_with_window(t))


def test_mcp_observe_returns_only_a_frame_grabbed_after_the_mask():
    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        s.local = False  # a client's frames, as on Linux
        stamped = asyncio.create_task(_stamp_when_masked(s))
        out = await s.call("observe")
        assert out["seq"] == (await stamped).seq

    asyncio.run(_with_window(t))


def test_a_hosted_risk_check_on_a_direct_line_sees_only_a_frame_grabbed_after_the_mask():
    from freefall.commands import parse_line
    from freefall.server.dispatch import WireGate

    async def t(hub, path, window):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        s = _live_session(hub, {"ax.query", "capture.after_ts"})
        s.local = False  # a client's frames, as on Linux
        old = s.ring.newest()
        decider = _SeeingDecider()
        gate = WireGate(s, decider)
        cmd = parse_line("click 10 10", width=old.width, height=old.height)
        stamped = asyncio.create_task(_stamp_when_masked(s))
        await gate.risk(cmd, old, "Task: open the menu")
        assert decider.seen == [[await stamped]]
        assert s.capture_after is None and hub._masks == 0
        # No clean frame in time: no score (the gate asks), nothing sent.
        s.capabilities = {"ax.query"}
        score, _, backend = await gate.risk(cmd, s.ring.newest(), "Task: open the menu")
        assert score is None and "stage" in backend and len(decider.seen) == 1

    asyncio.run(_with_window(t))
