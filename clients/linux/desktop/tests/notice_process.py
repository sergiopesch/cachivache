"""Synthetic updates in a separate hub process, launched by Shell or the desktop supervisor."""

import asyncio
import json
import os
import secrets
import select
import socket
import sys
import tempfile
from contextlib import ExitStack, asynccontextmanager, redirect_stdout
from functools import partial
from pathlib import Path

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from notice_job import StageHub  # noqa: E402
from shell.notice_owner import watch_launcher, watch_shell  # noqa: E402
from shell.notice_receipt import NoticeLauncher, verify_peer  # noqa: E402


ALIAS = "org.example.CachivacheTest.Shell"


def lookup(bus, method, name):
    reply = bus.call_sync(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        method,
        GLib.Variant("(s)", (name,)),
        None,
        Gio.DBusCallFlags.NONE,
        500,
        None,
    ).unpack()
    return reply[0] if reply else None


def read_header(headers):
    if not select.select([headers], [], [], 5)[0]:
        raise TimeoutError("Missing notice header")
    return headers.readline()


class Launcher:
    def __init__(self, bus, name, shell, headers):
        self.headers = headers
        self.bus = bus
        self.name = name
        self.shell = shell
        self.parent = os.getppid()
        self.pid = shell.pid if shell else self.parent
        self.reader = None

    def bind(self, control, binding):
        self.binding = binding
        self.reserve = NoticeLauncher(control, self.pid, lambda: self.matched, partial(self.bound, binding))

    def notice_check(self, card_id, kind, ack, deadline):
        assert self.reader is None
        # The private one-second trial can only shorten the brain's budget.
        take = self.reserve(card_id, kind, ack, min(deadline, self.trial_deadline))
        if take is None:
            return None

        # Observe the pipe at the actual decision, even when the session
        # runs straight from shown to job start without a test callback.
        pipe = select.poll()
        self.reader = reader = take.reader
        self.fd = reader.fileno()
        pipe.register(reader, select.POLLIN)

        def check():
            self.checked = True
            # Never poll a recycled descriptor after deadline cleanup.
            self.events = None if reader.closed else pipe.poll(0)
            return take()

        return check

    async def observed(self):
        if await asyncio.to_thread(read_header, self.headers) != b"observed\n":
            raise RuntimeError("Expected Shell to observe the publication")

    async def resume(self, number):
        print("seen", number, flush=True)
        # A scheduling barrier only. No header can substitute for the job pipe.
        if await asyncio.to_thread(read_header, self.headers) != b"resume\n":
            raise RuntimeError("Expected a resume header")

    async def retire(self, number):
        print("checked", number, flush=True)
        if await asyncio.to_thread(read_header, self.headers) != b"retired\n":
            raise RuntimeError("Expected launcher loss")
        # Fence delivery on this bus without changing the successful PID check.
        assert not await asyncio.to_thread(lookup, self.bus, "NameHasOwner", self.name)

    def matches(self):
        try:
            pid = lookup(self.bus, "GetConnectionUnixProcessID", self.name)
            return pid == self.pid and (self.shell is None or self.shell.current())
        except GLib.Error:
            return False

    def bound(self, binding):
        # Local only. A change can arrive after matches() but before take_shown().
        return (
            os.getppid() == self.parent
            and (self.shell is None or self.shell.live())
            and (binding is None or binding.live())
        )


async def update(hub, owner, launcher, headers, card, number, deadline, fault):
    cid, ack = card["id"], secrets.token_hex(8)
    card = dict(card, data=dict(card["data"], ack=ack))
    seen = hub.expect_shown(cid, ack, launcher_deadline=deadline)
    delivered = await hub.publish(card, owner=owner)
    reader = launcher.reader
    if reader is None:
        raise RuntimeError("Missing publication writer")
    print("writer", number, flush=True)
    if delivered != 1 or not await seen:
        raise RuntimeError("Expected one confirmed update")
    await launcher.resume(number)
    matched = launcher.matched = await asyncio.to_thread(launcher.matches)
    if fault == "cancel":
        await hub.clear()
    elif fault == "replace":
        replacement = dict(card, kind="answer", data={"text": "New"})
        assert await hub.publish(replacement, owner=owner) == 1
    if reader.closed:
        # A one-shot hub receives the deadline but no fault label.
        assert asyncio.get_running_loop().time() >= deadline
        events = None
    else:
        pipe = select.poll()
        pipe.register(reader, select.POLLIN)
        events = pipe.poll(0)
    buffered_loss = events == [(launcher.fd, select.POLLIN | select.POLLHUP)]
    if fault in ("vanish", "owner"):
        assert events == [(reader.fileno(), select.POLLIN)] and not matched
    if fault == "restored":
        assert events == [(reader.fileno(), select.POLLIN)] and matched
        print("checked", number, flush=True)
        if await asyncio.to_thread(read_header, headers) != b"restored\n":
            raise RuntimeError("Expected owner restoration")
        # Fence delivery on this bus. Both point-in-time owner lookups still agree.
        owner_now = await asyncio.to_thread(lookup, launcher.bus, "GetNameOwner", ALIAS)
        assert owner_now == launcher.name
    started = await hub.take_shown(cid, seen, deadline)
    assert not await hub.take_shown(cid, seen, deadline)
    socket_ok = launcher.checked
    # Leave retired jobs unread. Task exit discards their bytes.
    if fault in ("cancel", "replace"):
        assert not socket_ok and events == [(reader.fileno(), select.POLLIN)]
        if fault == "replace":
            assert hub.cards[cid].msg["data"] == {"text": "New"}
    print("result", int(socket_ok), int(matched), int(buffered_loss), int(started), flush=True)


@asynccontextmanager
async def stage_only(token, launcher):
    """The transport-only trials have no session or control server."""
    hub = StageHub(token, notice_check_factory=launcher.notice_check)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "stage.sock"
        async with await hub.serve(path):
            yield hub, path, None


async def run(bus, headers, shell=None):
    name, number, deadline_us, kind, token, reuse = json.loads(read_header(headers))
    assert reuse == (shell is not None)
    launcher = Launcher(bus, name, shell, headers)
    trials = (
        session_trials(token, kind, launcher) if os.getenv("NOTICE_JOB") == "session" else stage_only(token, launcher)
    )
    owner = object()
    data = (
        dict(phase="waiting", pose="front", step=1, of=3, hint="Stand back " * 6, saving=False)
        if kind == "camera"
        else dict(name="Jacket " * 25, provider="FASHN", sending=True)
    )
    card = dict(id=kind, kind=kind, title=kind, state="ready", private=True, actions=[], data=data)
    loop = asyncio.get_running_loop()
    async with trials as (hub, path, trial):
        async with asyncio.timeout(20 if reuse else 6):
            # Only Shell sees the descriptor socket. GTK gets the stage path.
            address = path.with_name("launcher.sock")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                listener.bind(str(address))
                listener.listen(1)
                listener.setblocking(False)
                print(json.dumps([str(path), str(address)]), flush=True)
                control, _ = await loop.sock_accept(listener)
            with control, ExitStack() as resources, ExitStack() as watches:
                address.unlink()
                control.setblocking(False)
                binding = None
                if trial:
                    requests = resources.enter_context(
                        Path(os.environ["NOTICE_HEADERS"]).with_name("requests").open("rb", buffering=0)
                    )
                    assert number == deadline_us == 0
                    binding = watches.enter_context(watch_launcher(bus, partial(query, bus), shell, name))
                launcher.bind(control, binding)
                fault = "fresh"
                stage = None
                while True:
                    if trial:
                        header = await asyncio.to_thread(read_header, requests)
                        if not header:
                            return
                        serial, deadline_us, fault = json.loads(header)
                        assert serial == number + 1
                        number = serial
                    if shell and not await asyncio.to_thread(launcher.matches):
                        raise PermissionError("Shell changed before notice")
                    if stage is None:
                        while not hub.stages:
                            await asyncio.sleep(0.001)
                        (stage,) = hub.stages
                    assert stage in hub.stages
                    launcher.matched = launcher.checked = False
                    launcher.trial_deadline = deadline_us / 1_000_000
                    launcher.reader = None
                    if trial:
                        await trial(number, deadline_us, fault)
                    else:
                        # Model the session's separate task per request. The
                        # launcher owns cleanup even if take is skipped.
                        job = asyncio.create_task(
                            update(hub, owner, launcher, headers, card, number, launcher.trial_deadline, fault)
                        )
                        await job
                        await asyncio.sleep(0)  # let task completion callbacks run
                    assert launcher.reader.closed
                    if not reuse:
                        return
                    if trial:
                        if fault in ("vanish", "retire"):
                            # Only Shell may supply a replacement after loss.
                            replacement = json.loads(await asyncio.to_thread(read_header, headers))
                            assert not launcher.binding.live() and replacement != launcher.name
                            watches.close()
                            binding = watches.enter_context(
                                watch_launcher(bus, partial(query, bus), shell, replacement)
                            )
                            launcher.bind(control, binding)
                            launcher.name = replacement
                        continue
                    header = await asyncio.to_thread(read_header, headers)
                    if not header:
                        return
                    serial, deadline_us, fault = json.loads(header)
                    assert serial == number + 1
                    number = serial


def query(bus, method, name):
    try:
        return lookup(bus, method, name)
    except GLib.Error as exc:
        raise OSError("Shell lookup failed") from exc


def supervised(bus, address):
    # The supervisor owns stdin and logs stdout. Keep fixture commands and
    # launch credentials off both, on a separate connection straight to Shell.
    # Keep checking the real Shell name even while replacing a private alias.
    extra = (ALIAS,) if os.getenv("NOTICE_JOB") in ("owner", "restored") else ()
    with watch_shell(bus, partial(query, bus), *extra) as shell:
        serve_supervised(bus, address, shell)


def serve_supervised(bus, address, shell):
    assert shell.pid != os.getppid()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        temporary = address.with_suffix(".starting")
        listener.bind(str(temporary))
        listener.listen(1)
        listener.settimeout(5)
        temporary.rename(address)
        connection, _ = listener.accept()
    with connection:
        address.unlink()
        verify_peer(connection, shell.pid)
        connection.settimeout(5)
        with connection.makefile("rb") as headers, connection.makefile("w") as output, redirect_stdout(output):
            asyncio.run(run(bus, headers, shell))


if __name__ == "__main__":
    if Path(os.getenv("WAYLAND_DISPLAY", "")).name != "cv-target-test" or os.getenv("GSETTINGS_BACKEND") != "memory":
        raise SystemExit("Private session required")
    if os.getenv("NOTICE_JOB") == "session":
        from notice_session import session_trials
    session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    if path := os.getenv("NOTICE_HEADERS"):
        supervised(session, Path(path))
    else:
        asyncio.run(run(session, sys.stdin.buffer.raw))
