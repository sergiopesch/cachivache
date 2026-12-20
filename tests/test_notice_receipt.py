"""The compositor can withdraw a notice after writing its positive reply."""

import asyncio
import json
import os
import socket
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop"))

from shell.notice_receipt import NoticeLauncher, NoticeReceipt, NoticeRequest, job_reader  # noqa: E402


@pytest.fixture
def channel():
    with job_pipe() as pair:
        yield pair


@contextmanager
def job_pipe():
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    with os.fdopen(reader, "rb", buffering=0) as source, os.fdopen(writer, "wb", buffering=0) as sink:
        yield source, sink


@contextmanager
def receive_writer(launcher):
    data, fds, flags, _ = socket.recv_fds(launcher, 1, 1, socket.MSG_CMSG_CLOEXEC)
    (fd,) = fds
    with os.fdopen(fd, "wb", buffering=0) as sink:
        assert data == b"\0" and not flags & socket.MSG_CTRUNC
        yield sink


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
def test_launcher_can_withdraw_one_queued_job_without_losing_the_other():
    control, launcher = socket.socketpair()
    with control, launcher:
        with job_reader(control, os.getpid()) as first, job_reader(control, os.getpid()) as second:
            with receive_writer(launcher) as one, receive_writer(launcher) as two:
                two.write(b"job 2\n")
                one.write(b"job 1\n")
                one.close()
                deadline = time.monotonic() + 5
                assert not NoticeReceipt(first, 1, deadline, lambda: True, lambda: True, job=True).take()
                assert NoticeReceipt(second, 2, deadline, lambda: True, lambda: True, job=True).take()
        assert first.closed and second.closed


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
def test_only_the_launcher_gets_a_writer_and_failed_transfers_do_not_leak():
    control, launcher = socket.socketpair()
    with control, launcher:
        launcher.setblocking(False)
        with pytest.raises(PermissionError), job_reader(control, os.getpid() + 1):
            pytest.fail("Sent a writer to another process")
        with pytest.raises(BlockingIOError):
            launcher.recv(1)
        launcher.close()
        before = set(os.listdir("/proc/self/fd"))
        with pytest.raises(BrokenPipeError), job_reader(control, os.getpid()):
            pytest.fail("Accepted a disconnected launcher")
        assert set(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize("withdraw", [False, True])
def test_queued_positive_requires_a_live_writer(channel, withdraw):
    source, sink = channel
    receipt = NoticeReceipt(source, 1, time.monotonic() + 5, lambda: True, lambda: True)
    sink.write(b"clear 1\n")
    if withdraw:
        sink.close()
    assert receipt.take() is (not withdraw)
    assert not receipt.take()


def test_withdrawal_during_local_check(channel):
    source, sink = channel

    def current():
        sink.close()
        return True

    receipt = NoticeReceipt(source, 1, time.monotonic() + 5, current, lambda: True)
    sink.write(b"clear 1\n")
    assert not receipt.take()


@pytest.mark.parametrize("reply", [b"", b"clear 1\n", b"denied\n", b"clear 2", b"clear 2\nextra"])
def test_missing_or_malformed_reply_cannot_be_retried(channel, reply):
    source, sink = channel
    receipt = NoticeReceipt(source, 2, time.monotonic() + 5, lambda: True, lambda: True)
    sink.write(reply)
    assert not receipt.take()
    sink.write(b"clear 2\n")
    assert not receipt.take()


@pytest.mark.parametrize("case", ["expired", "cancelled", "closed", "blocking"])
def test_invalid_delivery_cannot_be_retried(channel, case):
    source, sink = channel
    deadline = time.monotonic() + (-1 if case == "expired" else 5)
    receipt = NoticeReceipt(source, 2, deadline, lambda: case != "cancelled", lambda: True)
    sink.write(b"clear 2\n")
    if case == "closed":
        source.close()
    if case == "blocking":
        os.set_blocking(source.fileno(), True)
    assert not receipt.take()
    assert not receipt.take()


@pytest.mark.parametrize("reply", [b"clear 1\n", b"job 2\n", b"", b"job 1\n", b"job 1\njob 1\n"])
def test_job_requires_its_own_record_once(channel, reply):
    source, sink = channel
    receipt = NoticeReceipt(source, 1, time.monotonic() + 5, lambda: True, lambda: True, job=True)
    sink.write(reply)
    assert receipt.take() is (reply == b"job 1\n")
    sink.write(b"job 1\n")
    assert not receipt.take()


@pytest.mark.parametrize("withdraw", ["camera", "tryon", None])
@pytest.mark.parametrize("reverse", [False, True])
def test_out_of_order_jobs_consume_only_their_own_pipe(withdraw, reverse):
    from test_stage import _next, _notice_fence, _stage, _with_stage, card

    async def run(hub, path):
        reader, writer = await _stage(path)
        try:
            await _next(reader)
            await _notice_fence(reader, writer)
            deadline = asyncio.get_running_loop().time() + 3
            with job_pipe() as camera, job_pipe() as tryon:
                jobs = {}
                for number, (kind, (source, sink)) in enumerate((("camera", camera), ("tryon", tryon)), 1):
                    ack = str(number)
                    seen = hub.expect_shown(kind, ack)
                    notice = card(kind, kind=kind, private=True, data={"ack": ack})
                    assert await hub.publish(notice, owner=object()) == 1
                    assert (await _next(reader))["id"] == kind
                    receipt = NoticeReceipt(source, number, deadline, lambda: True, lambda: True, job=True)
                    jobs[kind] = seen, sink, receipt, ack

                # Both are outstanding. Deliver the second reply first.
                for kind in reversed(jobs):
                    seen, sink, receipt, ack = jobs[kind]
                    other = "camera" if kind == "tryon" else "tryon"
                    assert not hub.bind_notice_check(other, seen, receipt.take)
                    assert hub.bind_notice_check(kind, seen, receipt.take)
                    assert not hub.bind_notice_check(kind, seen, lambda: True)
                    sink.write(f"job {ack}\n".encode())
                    writer.write(json.dumps(dict(type="shown", card=kind, ack=ack)).encode() + b"\n")
                await writer.drain()
                await _notice_fence(reader, writer)
                if withdraw:
                    jobs[withdraw][1].close()
                for kind in reversed(jobs) if reverse else jobs:
                    seen, _, receipt, _ = jobs[kind]
                    assert seen.result() is True
                    assert await hub.take_shown(kind, seen, deadline) is (kind != withdraw)
                    assert not receipt.take()
                    assert not await hub.take_shown(kind, seen, deadline)
                    assert not hub.bind_notice_check(kind, seen, lambda: True)
                assert set(hub.cards) == set(jobs) - {withdraw}
        finally:
            writer.close()

    _with_stage(run, require_notice_check=True)


def run_notice_session(monkeypatch, kind, reserve, respond, starts):
    from functools import partial

    import test_studio_session
    import test_tryon_session
    from freefall.server import stage
    from freefall.server.session import Session
    from freefall.studio import shoot

    opened = []
    label = Session.label

    async def after_paint(self, value):
        if value == ("Camera" if kind == "camera" else "Trying on"):
            respond()
        await label(self, value)

    async def photos(show, *, armed=False, **kwargs):
        opened.append(armed)
        return shoot.Session(ended="stopped")

    monkeypatch.setattr(Session, "label", after_paint)
    monkeypatch.setattr(stage, "StageHub", partial(stage.StageHub, notice_check_factory=reserve))
    if kind == "camera":
        events, lines = test_studio_session._run(monkeypatch, photos)
        cards = [line for line in lines if line["type"] == "card"]
        assert opened == ([False] if starts else [])
    else:
        events, cards, using = test_tryon_session._run(monkeypatch, "try it on")
        assert (using.got is not None) is starts
    assert events[-1]["data"]["state"] == "done"
    return cards[0]


@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("case", ["fresh", "covered", "owner", "stale", "expired", "missing", "error"])
def test_session_spends_the_publication_check_after_paint(monkeypatch, channel, kind, case):
    from unittest.mock import Mock

    from test_notice_owner import owner_change, watch_shell

    bus = Mock()
    bus.add_filter.return_value = 1
    bus.is_closed.return_value = False

    def lookup(method, name):
        return 42 if method == "GetConnectionUnixProcessID" else ":1.2"

    reader, writer = channel
    reserved = []
    painted = []

    def reserve(card_id, card_kind, ack, deadline):
        reserved.append((card_id, card_kind, ack))
        if case == "missing":
            return None
        if case == "error":
            raise OSError("Launcher unavailable")
        if case == "expired":
            deadline = time.monotonic() - 1
        return NoticeReceipt(reader, 1, deadline, lambda: True, shell.live, job=True).take

    def respond():
        # The real socket has confirmed. Revoke before the job can run.
        painted.append(list(reserved))
        writer.write(b"job 2\n" if case == "stale" else b"job 1\n")
        if case == "covered":
            writer.close()
        if case == "owner":
            owner_change(bus, "org.gnome.Shell")

    with watch_shell(bus, lookup) as shell:
        card = run_notice_session(monkeypatch, kind, reserve, respond, case == "fresh")
    assert reserved == [(card["id"], kind, card["data"]["ack"])]
    assert painted == [reserved]


def test_failed_reservation_cannot_be_overridden_or_repeated():
    from unittest.mock import Mock

    from freefall.server.stage import StageHub
    from test_stage import card

    async def run():
        reserve = Mock(side_effect=OSError)
        hub = StageHub(None, notice_check_factory=reserve)
        owner = object()
        notice = card("c_1", kind="camera", private=True, data={"ack": "a"})
        deadline = time.monotonic() + 5
        seen = hub.expect_shown("c_1", "a", launcher_deadline=deadline)
        await hub.publish(notice, owner=owner)
        assert not hub.bind_notice_check("c_1", seen, lambda: True)
        await hub.publish(notice, owner=owner)
        assert seen.result() is False
        reserve.assert_called_once_with("c_1", "camera", "a", deadline)

    asyncio.run(run())


@pytest.mark.parametrize("deadline", [None, float("nan"), float("inf"), 99.0, 100.0, 101.0])
def test_supervised_deadline_cannot_be_extended_by_paint_or_check(monkeypatch, deadline):
    from unittest.mock import Mock

    from freefall.server import stage
    from test_stage import TOKEN, _next, _notice_fence, _stage, card
    from ws_test_server import socket_dir

    clock = Mock()
    clock.monotonic.return_value = 100.0
    monkeypatch.setattr(stage, "time", clock)

    def check():
        clock.monotonic.return_value = 101.0
        return True

    async def run(path):
        reserve = Mock(return_value=check)
        hub = stage.StageHub(TOKEN, notice_check_factory=reserve)
        async with await hub.serve(path):
            reader, writer = await _stage(path)
            try:
                await _next(reader)
                seen = hub.expect_shown("c_1", "a", launcher_deadline=deadline)
                notice = card(kind="camera", private=True, data={"ack": "a", "deadline": 999})
                assert await hub.publish(notice, owner=object()) == 1
                assert (await _next(reader))["data"] == notice["data"]
                await _notice_fence(reader, writer, "a")
                assert seen.result() is True
                if deadline == 101.0:
                    reserve.assert_called_once_with("c_1", "camera", "a", deadline)
                else:
                    reserve.assert_not_called()
                assert not await hub.take_shown("c_1", seen, asyncio.get_running_loop().time() + 10)
                assert clock.monotonic.return_value == (101.0 if deadline == 101.0 else 100.0)
                assert await _next(reader) == {"type": "dismiss", "id": "c_1"}
            finally:
                writer.close()

    with socket_dir() as tmp:
        asyncio.run(run(Path(tmp) / "stage.sock"))


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("case", ["fresh", "withdrawn", "wrong_ack", "disconnect"])
def test_session_transfers_the_actual_notice_identity_and_writer(monkeypatch, kind, case):
    control, launcher = socket.socketpair()
    received = []
    expected = []

    def respond():
        if case == "disconnect":
            return
        # Read like Shell, one byte with the fd, then the publication identity.
        writer = stack.enter_context(receive_writer(launcher))
        packet = launcher.recv(256)
        received.append(json.loads(packet))
        ack = received[-1][2] if case != "wrong_ack" else "stale"
        writer.write(f"job {ack}\n".encode())
        if case == "withdrawn":
            writer.close()

    request = None
    with control, launcher, ExitStack() as stack:
        control.setblocking(False)
        launcher.setblocking(False)
        if case == "disconnect":
            launcher.close()

        def reserve(cid, name, ack, deadline):
            nonlocal request
            expected.append([cid, name, ack, int(Fraction(deadline) * 1_000_000)])
            request = stack.enter_context(
                closing(NoticeRequest(control, os.getpid(), deadline, lambda: True, lambda: True))
            )
            return request.reserve(cid, name, ack)

        card = run_notice_session(monkeypatch, kind, reserve, respond, case == "fresh")
        assert request.reserve("other", kind, "new") is None
    if case == "disconnect":
        assert request.reader is None
    else:
        assert received == expected
        assert received[0][:3] == [card["id"], kind, card["data"]["ack"]]
        assert request.reader.closed


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
def test_writer_deadline_never_rounds_up(monkeypatch):
    from types import SimpleNamespace

    from shell import notice_receipt

    monkeypatch.setattr(notice_receipt, "time", SimpleNamespace(monotonic=lambda: 999.0))
    # This float lies just below the next microsecond, even though
    # multiplying it by 1_000_000 gives exactly 1_000_000_001.0.
    control, peer = socket.socketpair()
    with (
        control,
        peer,
        closing(NoticeRequest(control, os.getpid(), 1000.000001, lambda: True, lambda: True)) as request,
    ):
        control.setblocking(False)
        peer.setblocking(False)
        assert request.reserve("c_1", "camera", "0123456789abcdef")
        with receive_writer(peer):
            assert json.loads(peer.recv(256)) == ["c_1", "camera", "0123456789abcdef", 1_000_000_000]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
@pytest.mark.parametrize("fault", ["blocking", "unbound", "late", "partial", "nan", "inf", "unsafe"])
def test_notice_request_refuses_unsafe_transfer(monkeypatch, fault):
    control, launcher = socket.socketpair()
    deadline = time.monotonic() + (-1 if fault == "late" else 5)
    deadline = {"nan": float("nan"), "inf": float("inf"), "unsafe": 2**34}.get(fault, deadline)
    request = NoticeRequest(control, os.getpid(), deadline, lambda: True, lambda: fault != "unbound")
    with control, launcher, closing(request):
        control.setblocking(fault == "blocking")
        launcher.setblocking(False)
        if fault == "partial":
            monkeypatch.setattr(socket, "send_fds", lambda *_: 1)
            with pytest.raises(OSError):
                request.reserve("c_1", "camera", "a")
            assert control.fileno() == -1
        else:
            assert request.reserve("c_1", "camera", "a") is None
            with pytest.raises(BlockingIOError):
                launcher.recv(1)
        assert request.reader is None
        assert request.reserve("c_1", "camera", "a") is None


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
def test_cancelled_request_closes_reader_before_next_publication():
    control, launcher = socket.socketpair()
    with control, launcher:
        control.setblocking(False)
        launcher.setblocking(False)
        deadline = time.monotonic() + 5
        with closing(NoticeRequest(control, os.getpid(), deadline, lambda: True, lambda: True)) as request:
            check = request.reserve("c_1", "camera", "first")
        with receive_writer(launcher) as writer:
            assert json.loads(launcher.recv(256)) == ["c_1", "camera", "first", int(Fraction(deadline) * 1_000_000)]
            with pytest.raises(BrokenPipeError):
                writer.write(b"job first\n")
            assert not check()
        with closing(NoticeRequest(control, os.getpid(), deadline, lambda: True, lambda: True)) as fresh:
            take = fresh.reserve("c_1", "camera", "next")
            with receive_writer(launcher) as writer:
                assert json.loads(launcher.recv(256)) == ["c_1", "camera", "next", int(Fraction(deadline) * 1_000_000)]
                writer.write(b"job next\n")
                assert not check() and take() and not take()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
@pytest.mark.parametrize("case", ["fresh", "error", "cancel", "cancelling", "return", "deadline"])
def test_job_reservation_retires_the_reader_without_driver_cleanup(case):
    def current():
        if case == "error":
            raise RuntimeError("lost owner")
        return True

    async def job():
        if case == "error":
            with pytest.raises(RuntimeError, match="lost owner"):
                check()
        else:
            assert check()
        assert request.reader.closed  # before the publishing task finishes

    async def publish():
        nonlocal request, check, writer
        deadline = time.monotonic() + (0.1 if case == "deadline" else 5)
        request = NoticeRequest(control, os.getpid(), deadline, current, lambda: True)
        check = request.reserve_for_job("c_1", "camera", "first")
        writer = stack.enter_context(receive_writer(launcher))
        assert json.loads(launcher.recv(256)) == ["c_1", "camera", "first", int(Fraction(deadline) * 1_000_000)]
        writer.write(b"job first\n")
        if case in ("fresh", "error"):
            await asyncio.create_task(job())  # like the real session
        elif case in ("cancel", "cancelling"):
            asyncio.current_task().cancel()
            if case == "cancelling":
                assert not check()  # cancellation requested but not delivered
            await asyncio.sleep(0)
        elif case == "deadline":
            # Neither a check nor task completion can retire this pipe.
            async with asyncio.timeout(1):
                while not request.reader.closed:
                    await asyncio.sleep(0.005)

    async def run():
        task = asyncio.create_task(publish())
        if case in ("cancel", "cancelling"):
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        await asyncio.sleep(0)  # run completion callbacks
        assert request.reader.closed
        with pytest.raises(BrokenPipeError):
            writer.write(b"job first\n")
        assert not check()

    request = check = writer = None
    control, launcher = socket.socketpair()
    with control, launcher, ExitStack() as stack:
        control.setblocking(False)
        launcher.setblocking(False)
        asyncio.run(run())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("loss", ["none", "local", "peer", "half_close", "during_check"])
def test_launcher_requires_control_connection_even_with_live_writer(monkeypatch, kind, loss):
    control, peer = socket.socketpair()
    checked = []

    def current():
        checked.append(True)
        if loss == "during_check":
            peer.close()
        return True

    def respond():
        writer = stack.enter_context(receive_writer(peer))
        _, received_kind, ack, cutoff = json.loads(peer.recv(256))
        assert cutoff > time.monotonic() * 1_000_000
        assert received_kind == kind
        writer.write(f"job {ack}\n".encode())
        # Keep the writer alive. A pipe hangup must not be the reason for refusal.
        if loss == "local":
            control.close()
        elif loss == "peer":
            peer.close()
        elif loss == "half_close":
            peer.shutdown(socket.SHUT_WR)

    with control, peer, ExitStack() as stack:
        control.setblocking(False)
        peer.setblocking(False)
        factory = NoticeLauncher(control, os.getpid(), current, lambda: True)
        run_notice_session(monkeypatch, kind, factory, respond, loss == "none")
        assert checked == ([True] if loss in ("none", "during_check") else [])


@pytest.mark.skipif(sys.platform != "linux", reason="Linux launcher credentials")
def test_factory_pins_each_deadline_and_binding_across_replacement():
    async def run():
        deadline = time.monotonic() + 5
        live = True
        wrong = NoticeLauncher(control, os.getpid() + 1, lambda: True, lambda: live)
        with pytest.raises(PermissionError):
            wrong("same", "camera", "wrong", deadline)
        first = NoticeLauncher(control, os.getpid(), lambda: True, lambda: live)
        pending = first("same", "camera", "first", deadline)
        with receive_writer(peer) as old:
            assert json.loads(peer.recv(256)) == ["same", "camera", "first", int(Fraction(deadline) * 1_000_000)]
            old.write(b"job first\n")
            deadline = time.monotonic() - 1
            assert first("same", "camera", "late", deadline) is None
            assert pending() and not pending() and pending.reader.closed

        deadline = time.monotonic() + 5
        pending = first("same", "tryon", "second", deadline)
        with receive_writer(peer) as old:
            assert json.loads(peer.recv(256)) == ["same", "tryon", "second", int(Fraction(deadline) * 1_000_000)]
            old.write(b"job second\n")
            live = False
            assert first("same", "tryon", "retired", deadline) is None
            replacement = NoticeLauncher(control, os.getpid(), lambda: True, lambda: True)
            fresh = replacement("same", "tryon", "third", deadline)
            with receive_writer(peer) as new:
                assert json.loads(peer.recv(256)) == ["same", "tryon", "third", int(Fraction(deadline) * 1_000_000)]
                new.write(b"job third\n")
                assert fresh() and not pending()
                assert fresh.reader.closed and pending.reader.closed

    control, peer = socket.socketpair()
    with control, peer:
        control.setblocking(False)
        peer.setblocking(False)
        asyncio.run(run())


@pytest.fixture
def fake_job_starts(monkeypatch):
    import test_studio_session as studio
    import test_tryon_session as wardrobe
    from freefall.studio import live
    from freefall.tryon import run as tryon

    starts = []
    wear = tryon.wear

    async def photos(show, *, armed, **kwargs):
        assert not armed
        starts.append("camera")
        return studio.shoot.Session(ended="stopped")

    async def garment(product):
        return b"synthetic garment"

    async def dress(photo, product, using, parse):
        starts.append("tryon")
        return await wear(photo, product, using, parse, fetch=garment)

    monkeypatch.setattr(live, "matter", studio._ready)
    monkeypatch.setattr(live, "photos", photos)
    monkeypatch.setattr(tryon, "provider", lambda cfg: wardrobe.Wears())
    monkeypatch.setattr(tryon, "parser", lambda: wardrobe.tt.tops)
    monkeypatch.setattr(tryon, "wear", dress)

    return starts


@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("evidence", ["missing", "error", "withdrawn", "fresh"])
@pytest.mark.parametrize("task_limit", [10.0, 60.0])
def test_supervised_startup_requires_notice_evidence(kind, evidence, task_limit, fake_job_starts, monkeypatch):
    from unittest.mock import Mock

    import test_answers as brain
    import test_tryon_session as wardrobe
    from freefall.config import Config
    from freefall.server import session, stage
    from notice_launch import notice_session
    from test_stage import TOKEN, _next, _stage

    monkeypatch.setattr(session, "CAMERA_SHOWN_S", 15.0)
    monkeypatch.setattr(session, "TRYON_SHOWN_S", 20.0)
    # Let routing and stage cleanup consume three seconds before
    # entering the camera or try-on handler. Only the paint timer
    # starts afresh when the disclosure is ready to publish.
    started = time.monotonic()
    clock = Mock(wraps=time)
    clock.monotonic.return_value = started
    monkeypatch.setattr(session, "time", clock)
    monkeypatch.setattr(stage, "time", clock)
    clear = session.Session._clear_stage

    async def delayed_clear(self, user):
        await clear(self, user)
        clock.monotonic.return_value = started + 3

    monkeypatch.setattr(session.Session, "_clear_stage", delayed_clear)
    paint_limit = 15.0 if kind == "camera" else 20.0
    reserved = []
    checked = []

    def reserve(cid, name, ack, deadline):
        reserved.append((cid, name, ack, deadline))
        if evidence == "missing":
            return None
        if evidence == "error":
            raise OSError("launcher unavailable")

        def check():
            checked.append(cid)
            return evidence == "fresh"

        return check

    async def run():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router", max_seconds=task_limit)
        mode = "guide" if kind == "tryon" else "dry-run"
        async with notice_session(cfg, mode, TOKEN, notice_check_factory=reserve) as launched:
            hub, path, ws, *_ = launched
            hub.photos, hub.products = [wardrobe.front()], [wardrobe.JACKET]
            reader, writer = await _stage(path)
            try:
                assert (await _next(reader))["type"] == "ready"
                text = "take my picture" if kind == "camera" else "try it on"
                await brain._send(ws, "input.text.append", text=text)
                while (msg := await _next(reader)).get("kind") != kind:
                    assert brain._is_working(msg)
                cid, ack = msg["id"], msg["data"]["ack"]
                (reservation,) = reserved
                assert reservation[:3] == (cid, kind, ack) and not checked and not fake_job_starts
                assert reservation[3] == min(started + task_limit, started + 3 + paint_limit)
                assert "launcher_deadline" not in msg["data"]
                writer.write(json.dumps(dict(type="shown", card=cid, ack=ack)).encode() + b"\n")
                await writer.drain()
                events = await brain._events(ws)
                assert events[-1]["data"]["state"] == "done"
                assert not any(event["type"] in ("computer.commands", "error", "say") for event in events)
                assert checked == ([cid] if evidence in ("fresh", "withdrawn") else [])
                assert fake_job_starts == ([kind] if evidence == "fresh" else [])
                if evidence != "fresh":
                    assert cid not in hub.cards
                    assert await _next(reader) == {"type": "dismiss", "id": cid}
            finally:
                writer.close()
                await writer.wait_closed()

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("when", ["waiting", "other_clients", "painted", "scheduled", "replaced", "disconnect"])
def test_interruption_retires_only_the_pending_disclosure(monkeypatch, kind, when, fake_job_starts):
    import test_answers as brain
    import test_tryon_session as wardrobe
    from notice_launch import notice_session
    from freefall.config import Config
    from test_stage import TOKEN, _next, _notice_fence, _stage, card

    starts = fake_job_starts

    async def run():
        cfg = Config(provider="fake:demo", decider="local", answers="fake:router")
        # Also exercise the ordinary launch path without a compositor factory.
        async with asyncio.timeout(10):
            async with notice_session(cfg, "guide", TOKEN, notice_check_factory=None) as launched:
                hub, path, ws, session, check_other_clients, reconnect = launched
                hub.photos, hub.products = [wardrobe.front()], [wardrobe.JACKET]
                held = asyncio.Event()
                label = session.label

                async def hold(value):
                    await label(value)
                    if when != "scheduled" and value == ("Camera" if kind == "camera" else "Trying on"):
                        held.set()
                        await asyncio.Future()

                async def hold_child(*args):
                    held.set()
                    await asyncio.Future()

                session.label = hold
                if when == "scheduled":
                    monkeypatch.setattr(hub, "take_shown", hold_child)
                reader, writer = await _stage(path)
                try:
                    assert (await _next(reader))["type"] == "ready"
                    text = "take my picture" if kind == "camera" else "try it on"
                    await brain._send(ws, "input.text.append", text=text)
                    while (msg := await _next(reader)).get("kind") != kind:
                        assert brain._is_working(msg)
                    cid = msg["id"]
                    if when == "other_clients":
                        await check_other_clients(kind, text)
                    if when != "waiting":
                        reply = dict(type="shown", card=cid, ack=msg["data"]["ack"])
                        writer.write(json.dumps(reply).encode() + b"\n")
                        await writer.drain()
                        await asyncio.wait_for(held.wait(), 2)
                    if when == "replaced":
                        await hub.publish(card(cid), owner=session)
                        assert (await _next(reader))["kind"] == "info"
                    if when == "disconnect":
                        fresh, publisher = await reconnect()
                        assert cid not in hub.cards
                        assert await _next(reader) == {"type": "dismiss", "id": cid}
                        await brain._send(fresh, "input.text.append", text=text)
                        while (retry := await _next(reader)).get("kind") != kind:
                            assert brain._is_working(retry)
                        pending = hub.cards[retry["id"]]
                        assert pending.owner is publisher and retry["data"]["ack"] != reply["ack"]
                        # Even with the new card ID, the previous paint cannot
                        # release the new job. Fence the reply on the same socket.
                        writer.write(json.dumps(dict(reply, card=retry["id"])).encode() + b"\n")
                        await _notice_fence(reader, writer)
                        assert not pending.notice.seen.done() and not starts
                        valid = dict(type="shown", card=retry["id"], ack=retry["data"]["ack"])
                        writer.write(json.dumps(valid).encode() + b"\n")
                        await writer.drain()
                        events = await brain._events(fresh)
                        assert not any(event["type"] in ("computer.commands", "error", "say") for event in events)
                        assert events[-1]["data"]["state"] == "done" and starts == [kind]
                        return
                    await brain._send(ws, "computer.input.nack", scope="escape", cmd_ids=[], released=[])
                    events = await brain._events(ws)
                    assert events[-1]["data"]["state"] == "stopped" and not starts
                    if when == "replaced":
                        assert hub.cards[cid].msg["kind"] == "info"
                    else:
                        assert cid not in hub.cards
                        assert await _next(reader) == {"type": "dismiss", "id": cid}
                finally:
                    writer.close()
                    await writer.wait_closed()

    asyncio.run(run())
