"""The compositor can withdraw a notice after writing its positive reply."""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop/shell"))

from notice_receipt import NoticeReceipt  # noqa: E402


@pytest.fixture
def channel():
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as source, os.fdopen(writer, "wb", buffering=0) as sink:
        yield source, sink


@pytest.mark.parametrize("withdraw", [False, True])
def test_queued_positive_requires_a_live_writer(channel, withdraw):
    source, sink = channel
    receipt = NoticeReceipt(source.fileno(), 1, time.monotonic() + 5, lambda: True)
    sink.write(b"clear 1\n")
    if withdraw:
        sink.close()
    reply = source.readline().decode().strip()
    assert reply == "clear 1"
    assert receipt.take(reply) is (not withdraw)
    assert not receipt.take(reply)


def test_withdrawal_during_local_check(channel):
    source, sink = channel

    def current():
        sink.close()
        return True

    receipt = NoticeReceipt(source.fileno(), 1, time.monotonic() + 5, current)
    assert not receipt.take("clear 1")


@pytest.mark.parametrize("case", ["expired", "stale", "denied", "cancelled", "closed"])
def test_invalid_delivery_cannot_be_retried(channel, case):
    source, _ = channel
    deadline = time.monotonic() + (-1 if case == "expired" else 5)
    receipt = NoticeReceipt(source.fileno(), 2, deadline, lambda: case != "cancelled")
    if case == "closed":
        source.close()
    assert not receipt.take({"stale": "clear 1", "denied": "denied"}.get(case, "clear 2"))
    assert not receipt.take("clear 2")
