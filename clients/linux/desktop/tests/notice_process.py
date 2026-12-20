"""Synthetic updates in a separate hub process, launched by the private Shell."""

import asyncio
import json
import os
import select
import signal
import socket
import sys
import tempfile
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from notice_job import StageHub  # noqa: E402
from shell.notice_receipt import NoticeReceipt, job_reader  # noqa: E402


def launcher_matches(name, pid):
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        (owner,) = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "GetConnectionUnixProcessID",
            GLib.Variant("(s)", (name,)),
            GLib.VariantType.new("(u)"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
        ).unpack()
        return owner == pid
    except GLib.Error:
        return False


async def update(hub, owner, reader, name, parent, resume, card, number, deadline, fault):
    kind, ack = card["id"], str(number)
    card = dict(card, data=dict(card["data"], ack=ack))
    seen = hub.expect_shown(kind, ack)
    delivered = await hub.publish(card, owner=owner)
    if delivered != 1 or not await seen:
        raise RuntimeError("Expected one confirmed update")
    print("seen", int(signal.SIGUSR1), flush=True)
    await resume.wait()  # scheduling barrier only, never visibility evidence
    resume.clear()
    socket_ok = False
    matched = await asyncio.to_thread(launcher_matches, name, parent)
    receipt = NoticeReceipt(reader, number, deadline, lambda: matched, lambda: os.getppid() == parent, job=True)

    def check():
        nonlocal socket_ok
        socket_ok = True
        return receipt.take()

    assert hub.bind_notice_check(kind, seen, check)
    if fault == "cancel":
        await hub.clear()
    elif fault == "replace":
        replacement = dict(card, kind="answer", data={"text": "New"})
        assert await hub.publish(replacement, owner=owner) == 1
    pipe = select.poll()
    pipe.register(reader, select.POLLIN)
    events = pipe.poll(0)
    buffered_loss = events == [(reader.fileno(), select.POLLIN | select.POLLHUP)]
    if fault == "vanish":
        assert events == [(reader.fileno(), select.POLLIN)] and not matched
    started = await hub.take_shown(kind, seen, deadline)
    assert not await hub.take_shown(kind, seen, deadline)
    if socket_ok:
        assert not receipt.take()
    # Leave retired jobs unread. Closing this reader discards their bytes.
    if fault in ("cancel", "replace"):
        assert not socket_ok and events == [(reader.fileno(), select.POLLIN)]
        if fault == "replace":
            assert hub.cards[kind].msg["data"] == {"text": "New"}
    print("result", int(socket_ok), int(matched), int(buffered_loss), int(started), flush=True)


async def run():
    # Private stdin carries only bootstrap and update headers, never evidence.
    parent = os.getppid()
    headers = sys.stdin.buffer.raw
    name, number, deadline_us, kind, token, reuse = json.loads(headers.readline())
    os.set_blocking(headers.fileno(), False)
    hub = StageHub(token, require_notice_check=True)
    owner = object()
    data = (
        dict(phase="waiting", pose="front", step=1, of=3, hint="Stand back " * 6, saving=False)
        if kind == "camera"
        else dict(name="Jacket " * 25, provider="FASHN", sending=True)
    )
    card = dict(id=kind, kind=kind, title=kind, state="ready", private=True, actions=[], data=data)
    resume = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGUSR1, resume.set)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "stage.sock"
        async with await hub.serve(path), asyncio.timeout(20 if reuse else 6):
            # Only Shell sees the descriptor socket. GTK gets the stage path.
            address = path.with_name("launcher.sock")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(address))
                listener.listen(1)
                listener.setblocking(False)
                print(json.dumps([str(path), str(address)]), flush=True)
                control, _ = await loop.sock_accept(listener)
            with control:
                address.unlink()
                control.setblocking(False)
                fault = "fresh"
                stage = None
                while True:
                    with job_reader(control, parent) as reader:
                        print("writer", number, flush=True)
                        if stage is None:
                            while not hub.stages:
                                await asyncio.sleep(0.001)
                            (stage,) = hub.stages
                        assert stage in hub.stages
                        await update(
                            hub, owner, reader, name, parent, resume, card, number, deadline_us / 1_000_000, fault
                        )
                    if not reuse:
                        return
                    if not (await asyncio.to_thread(select.select, [headers], [], [], 5))[0]:
                        raise TimeoutError("Missing next notice")
                    header = headers.readline()
                    if not header:
                        return
                    serial, deadline_us, fault = json.loads(header)
                    assert serial == number + 1
                    number = serial


if __name__ == "__main__":
    if Path(os.getenv("WAYLAND_DISPLAY", "")).name != "cv-target-test" or os.getenv("GSETTINGS_BACKEND") != "memory":
        raise SystemExit("Private session required")
    asyncio.run(run())
