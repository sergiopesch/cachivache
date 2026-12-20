"""One synthetic update in a separate hub process, launched by the private Shell."""

import asyncio
import json
import os
import select
import signal
import sys
import tempfile
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from notice_job import StageHub  # noqa: E402
from shell.notice_receipt import NoticeReceipt  # noqa: E402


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


async def run():
    # Only Shell holds the write end. Bootstrap and evidence use the
    # same private pipe, never a command line, inherited by no other trial.
    parent = os.getppid()
    reader = sys.stdin.buffer.raw
    name, number, deadline_us, kind, token = json.loads(reader.readline())
    deadline = deadline_us / 1_000_000
    os.set_blocking(reader.fileno(), False)
    hub = StageHub(token)
    ack = str(number)
    data = (
        dict(phase="waiting", pose="front", step=1, of=3, hint="Stand back " * 6, saving=False)
        if kind == "camera"
        else dict(name="Jacket " * 25, provider="FASHN", sending=True)
    )
    card = dict(id=kind, kind=kind, title=kind, state="ready", private=True, actions=[], data=dict(data, ack=ack))
    resume = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGUSR1, resume.set)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "stage.sock"
        async with await hub.serve(path), asyncio.timeout(6):
            # Private return pipe straight to Shell, forwarded only to its GTK child.
            print(path, flush=True)
            while not hub.stages:
                await asyncio.sleep(0.001)
            seen = hub.expect_shown(kind, ack)
            delivered = await hub.publish(card, owner=object())
            if delivered != 1 or not await seen:
                raise RuntimeError("Expected one confirmed update")
            print("seen", int(signal.SIGUSR1), flush=True)
            await resume.wait()  # scheduling barrier only, never visibility evidence
            matched = await asyncio.to_thread(launcher_matches, name, parent)
            receipt = NoticeReceipt(reader, number, deadline, lambda: matched, lambda: os.getppid() == parent, job=True)
            pipe = select.poll()
            pipe.register(reader, select.POLLIN)
            events = pipe.poll(0)
            buffered_loss = events == [(reader.fileno(), select.POLLIN | select.POLLHUP)]
            socket_ok = await hub.take_shown(kind, seen, deadline)
            started = socket_ok and receipt.take()
            assert not await hub.take_shown(kind, seen, deadline)
            if socket_ok:
                assert not receipt.take()
            print("result", int(socket_ok), int(matched), int(buffered_loss), int(started), flush=True)


if __name__ == "__main__":
    if Path(os.getenv("WAYLAND_DISPLAY", "")).name != "cv-target-test" or os.getenv("GSETTINGS_BACKEND") != "memory":
        raise SystemExit("Private session required")
    asyncio.run(run())
