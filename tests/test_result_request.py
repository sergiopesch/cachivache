"""A requested result may use only the Shell binding present at acceptance."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop"))

from shell.result_request import ShellPageState  # noqa: E402
from shell.reveal_sender import RevealSender  # noqa: E402


def working(page, mark=1, cid="c_1"):
    page.from_brain(
        dict(type="card", id=cid, kind="status", state="pending", data=dict(variant="working", accepted_mono_us=mark))
    )


def answer(page, cid="c_1", **data):
    effects = page.from_brain(dict(type="card", id=cid, kind="answer", state="ready", data=dict(text="14 C", **data)))
    assert "reveal_mono_us" not in effects[0][1]["data"]
    return json.dumps(dict(type="shown", card=cid, state="ready", paint_seq=page.paint_seq))


@pytest.fixture
def stage():
    sender, sent = RevealSender(), []
    sender.bind(sent.append)
    page = ShellPageState(lambda: 2, sender)
    page.from_page('{"type":"loaded"}')
    return page, sender, sent


def test_only_matching_shown_can_send_and_the_tray_keeps_the_result_unread(stage):
    page, _, sent = stage
    working(page)
    old = answer(page, reveal_mono_us=1)
    current = answer(page)
    assert page.from_page(old) == [] and not sent
    assert page.from_page(current) == [("present", False)]
    assert sent == [1] and page.unread == 1
    assert page.from_page(current) == [("present", False)]
    assert page.from_page(answer(page)) == [("present", False)]
    assert page.from_page(answer(page, reveal_mono_us=1)) == [("present", False)]
    assert sent == [1]


@pytest.mark.parametrize("when", ["unbound", "before_result", "before_shown", "withdraw"])
def test_late_result_cannot_acquire_new_authority(stage, when):
    page, sender, sent = stage
    fresh = []
    if when == "unbound":
        sender.bind(None)
    working(page)
    if when in ("unbound", "before_result"):
        sender.bind(fresh.append)
    reply = answer(page, reveal_mono_us=1)
    if when == "before_shown":
        sender.bind(fresh.append)
    if when == "withdraw":
        sender.withdraw()
    assert page.from_page(reply) == [("present", False)]
    assert not sent and not fresh and page.unread == 1
    working(page, 2)
    assert page.from_page(answer(page, reveal_mono_us=2)) == [("present", False)]
    assert (sent if when == "withdraw" else fresh) == [1 if when == "unbound" else 2]


@pytest.mark.parametrize("event", ["mask", "close_window", "disconnected", "gone", "dismiss", "expiry", "newer"])
def test_retired_result_cannot_consume_the_next_request(stage, event):
    page, _, sent = stage
    working(page)
    reply = answer(page, reveal_mono_us=1)
    if event == "dismiss":
        page.from_brain(dict(type="dismiss", id="c_1"))
    elif event == "expiry":
        page.clock = lambda: 31
    elif event == "newer":
        working(page, 2, "c_2")
    else:
        getattr(page, event)()
    assert page.from_page(reply) in ([], [("present", False)])
    assert not sent
    page.from_page('{"type":"loaded"}')
    if event != "newer":
        working(page, 31_000_000 if event == "expiry" else 2, "c_2")
    fresh = answer(page, "c_2", reveal_mono_us=page.latest_acceptance_us)
    assert page.from_page(fresh) == [("present", False)]
    assert sent == [2]


def test_background_replay_and_mismatched_marks_never_send(stage):
    page, _, sent = stage
    assert page.from_page(answer(page)) == [("present", False)]
    working(page)
    assert page.from_page(answer(page, reveal_mono_us=True)) == [("present", False)]
    working(page)
    assert page.from_page(answer(page, reveal_mono_us=1)) == [("present", False)]
    assert not sent


@pytest.mark.parametrize("shown", [False, True])
@pytest.mark.parametrize(
    "event", ["dismiss", "evicted", "gone", "stop", "mask", "disconnected", "close_window", "newer"]
)
def test_withdrawal_covers_the_requested_card_before_and_after_delivery(stage, event, shown):
    page, sender, sent = stage
    sender.bind(sent.append, cancel=lambda member, number: sent.append((member, number)))
    working(page)
    reply = answer(page, reveal_mono_us=1)
    if shown:
        page.from_page(reply)
    answer(page, "c_other")
    page.from_brain(dict(type="dismiss", id="c_other"))
    assert sent == ([1] if shown else [])
    if event == "dismiss":
        page.from_brain(dict(type="dismiss", id="c_1"))
    elif event == "evicted":
        page.from_page(reply.replace("shown", "evicted"))
    elif event == "newer":
        working(page, 2, "c_2")
    else:
        getattr(page, event)()
    page.from_page(reply)
    member = "Mask" if event in ("mask", "disconnected", "close_window") else "Stop"
    assert sent == ([1] if shown else []) + [(member, 1)]
    if event == "newer":
        page.from_brain(dict(type="dismiss", id="c_1"))
        page.from_page(answer(page, "c_2", reveal_mono_us=2))
        assert sent[-2:] == [("Stop", 1), 2]
