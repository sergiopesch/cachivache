"""The compositor can withdraw a notice after writing its positive reply."""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients/linux/desktop"))

from shell.notice_receipt import NoticeReceipt  # noqa: E402


@pytest.fixture
def channel():
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    with os.fdopen(reader, "rb", buffering=0) as source, os.fdopen(writer, "wb", buffering=0) as sink:
        yield source, sink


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
