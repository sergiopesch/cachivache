"""The desktop app's stage link (clients/linux/desktop/cachivache_desktop/stage_link.py)
against the brain's real stage hub, offline: launch token file, readiness only
for this launch's token, cards and actions both ways, supervisor env."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import socket
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clients" / "linux" / "desktop"))

from cachivache_desktop.config import parse  # noqa: E402
from cachivache_desktop.services import Supervisor  # noqa: E402
from cachivache_desktop.stage_link import TOKEN_ENV, LaunchToken, StageLink  # noqa: E402

from freefall.server.stage import StageHub, read_token  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux desktop app")


def test_launch_token_is_private_readable_by_the_brain_and_removed(tmp_path):
    d = tmp_path / "rt"
    t = LaunchToken(d)
    assert d.stat().st_mode & 0o777 == 0o700
    assert t.path.stat().st_mode & 0o777 == 0o600
    assert read_token(t.path) == t.value  # the brain's own reader accepts it
    assert t.env() == {TOKEN_ENV: str(t.path)}
    other = LaunchToken(d)  # an overlapping launch
    assert other.value != t.value and other.path != t.path
    t.remove()
    assert read_token(other.path) == other.value  # first launch's cleanup leaves it
    other.remove()
    t.remove()  # idempotent
    assert not t.path.exists()


def test_launch_token_refuses_a_shared_directory(tmp_path):
    d = tmp_path / "rt"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    with pytest.raises(PermissionError):
        LaunchToken(d)


class _Brain:
    """A StageHub served on a private socket from its own event loop thread."""

    def __init__(self, token, directory):
        self.hub = StageHub(token)
        self.path = Path(directory) / "stage.sock"
        self._started = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self._started.wait(5)

    def _run(self):
        async def main():
            self.loop = asyncio.get_running_loop()
            self._shutdown = asyncio.Event()
            async with await self.hub.serve(self.path):
                self._started.set()
                await self._shutdown.wait()

        # Finish connection cleanup while the loop is still alive.
        asyncio.run(main())

    def call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    def close(self):
        self.loop.call_soon_threadsafe(self._shutdown.set)
        self.thread.join(5)
        assert not self.thread.is_alive() and self.loop.is_closed()


@pytest.fixture
def private_dir():
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        os.chmod(d, 0o700)
        yield d


class _TestLink(StageLink):
    # Keep the real socket, handshake and retry loop. Skip production backoff.
    RETRY_S = (0.005,)

    def _session(self):
        accepted = super()._session()
        self.attempts.put(accepted)
        return accepted


@contextmanager
def _link(path, token):
    msgs, ready = queue.Queue(), queue.Queue()
    link = _TestLink(path, token, msgs.put, ready.put)
    link.attempts = queue.Queue()
    link.start()
    try:
        yield link, msgs, ready
    finally:
        link.stop()


def _assert_retries_without_ready(path):
    with _link(path, os.urandom(32).hex()) as (link, _, ready):
        for _ in range(3):
            assert link.attempts.get(timeout=5) is False
        assert not link.ready and not link.send_action("c_1", "open")
    assert ready.empty()  # no transient success during any attempt


def test_link_gets_ready_cards_and_sends_actions(private_dir):
    token = os.urandom(32).hex()
    brain = _Brain(token, private_dir)
    clicked = []

    async def on_action(action):
        clicked.append(action)

    try:
        brain.call(
            brain.hub.publish(
                {
                    "id": "c_1",
                    "kind": "info",
                    "state": "ready",
                    "title": "Weather",
                    "data": {"text": "14 C"},
                    "actions": [{"id": "open", "label": "Open"}],
                    "private": False,
                },
                owner=object(),
                on_action=on_action,
            )
        )
        with _link(brain.path, token) as (link, msgs, ready):
            assert ready.get(timeout=5) is True
            msg = msgs.get(timeout=5)
            assert msg["type"] == "card" and msg["id"] == "c_1"
            assert link.send_action("c_1", "open")
            assert link.send_action("c_1", "pay")
            rejected = msgs.get(timeout=5)
            assert rejected == {"type": "rejected", "card": "c_1", "reason": "not_offered"}
            assert clicked == ["open"]
        assert ready.get(timeout=5) is False
    finally:
        brain.close()


def test_a_brain_with_another_launch_token_never_counts_as_ready(private_dir):
    brain = _Brain(os.urandom(32).hex(), private_dir)  # left over from an earlier launch
    try:
        _assert_retries_without_ready(brain.path)
    finally:
        brain.close()


def test_no_brain_stage_means_not_ready_and_no_crash(private_dir, monkeypatch):
    # Keep references so the garbage collector cannot close leaked sockets for us.
    opened = []
    factory = socket.socket

    def track(*args, **kwargs):
        sock = factory(*args, **kwargs)
        opened.append(sock)
        return sock

    monkeypatch.setattr(socket, "socket", track)
    _assert_retries_without_ready(Path(private_dir) / "missing.sock")
    assert len(opened) >= 3 and all(sock.fileno() == -1 for sock in opened)


CONFIG = """
[services.brain]
command = ["true"]
port = 1
[services.client]
command = ["true"]
[services.whisper]
command = ["true"]
port = 2
"""


def test_supervisor_gives_the_launch_env_to_brain_and_client_only(tmp_path):
    cfg = parse(CONFIG)
    sup = Supervisor(cfg, lambda *a: None, lambda *a: None, {TOKEN_ENV: "/run/x/launch-token"})
    assert sup.services["brain"].extra_env == {TOKEN_ENV: "/run/x/launch-token"}
    assert sup.services["client"].extra_env == {TOKEN_ENV: "/run/x/launch-token"}
    assert sup.services["whisper"].extra_env == {}
    assert Supervisor(cfg, lambda *a: None, lambda *a: None).services["brain"].extra_env == {}


class _FakeStage:
    """A Unix socket that answers each connection with a scripted first line
    (None: says nothing), then the next script entry for the next connection."""

    def __init__(self, path, replies):
        import socket as _socket

        self.replies = list(replies)
        self.srv = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen()
        self.conns = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while self.replies:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(conn)
            conn.recv(4096)  # the hello
            reply = self.replies.pop(0)
            if reply is not None:
                conn.sendall(reply)

    def close(self):
        for c in self.conns:
            c.close()
        self.srv.close()


def test_link_needs_the_v1_ready_and_retries_after_a_silent_peer(private_dir, monkeypatch):
    monkeypatch.setattr(StageLink, "HANDSHAKE_TIMEOUT_S", 0.3)
    path = Path(private_dir) / "fake.sock"
    fake = _FakeStage(path, [b'{"type":"ready","v":2}\n', None, b'{"type":"ready","v":1}\n'])
    try:
        with _link(path, os.urandom(32).hex()) as (link, _, ready):
            assert ready.get(timeout=5) is True  # only on the third, compatible answer
            assert not fake.replies and len(fake.conns) == 3
    finally:
        fake.close()


# -- stage page helpers (stage_page.py, no GTK) --------------------------------

from cachivache_desktop import stage_page  # noqa: E402


def test_page_loads_only_listed_local_files(tmp_path):
    (tmp_path / "index.html").write_text("<p>")
    (tmp_path / "secret.txt").write_text("no")
    assert stage_page.asset("/index.html", tmp_path) == (b"<p>", "text/html")
    for bad in ("/secret.txt", "/../index.html", "/stage/../../etc/passwd", "", "/cards.js"):
        assert stage_page.asset(bad, tmp_path) is None  # cards.js listed but absent here
    # The shipped page and bridge exist.
    assert stage_page.asset("/index.html") is not None and stage_page.asset("/stage.js") is not None


def test_view_never_navigates_away():
    assert stage_page.allowed_navigation(stage_page.START_URI)
    for uri in ("https://example.com/", "file:///etc/passwd", "cachivache-stage://other/x", "about:blank"):
        assert not stage_page.allowed_navigation(uri)


@pytest.mark.parametrize(
    "raw,ok",
    [
        ('{"type":"loaded"}', True),
        ('{"type":"empty"}', True),
        ('{"type":"shown"}', False),
        ('{"type":"shown","card":"c_1","state":"ready","paint_seq":1}', True),
        ('{"type":"shown","card":"c_1","state":"ready","paint_seq":true}', False),
        ('{"type":"shown","card":"c_1","state":"ready","paint_seq":1,"disclosed":true}', False),
        ('{"type":"card_action","paint_seq":1,"card":"c_1","action":"undo"}', True),
        ('{"type":"card_action","card":"c_1","action":"undo"}', False),
        ('{"type":"card_action","paint_seq":true,"card":"c_1","action":"undo"}', False),
        ('{"type":"card_action","paint_seq":0,"card":"c_1","action":"undo"}', False),
        ('{"type":"painted","card":"c_1","state":"ready","paint_seq":1}', True),
        ('{"type":"card_action","paint_seq":1,"card":"c_1","action":"rm -rf"}', False),
        ('{"type":"card_action","paint_seq":1,"card":"c_1","action":"undo","extra":1}', False),
        ('{"type":"evicted","card":"c_1","state":"ready","paint_seq":1}', True),
        ('{"type":"evicted","card":"c_1","state":"ready","paint_seq":true}', False),
        ('{"type":"evicted","card":"c_1","state":"ready"}', False),
        ('{"type":"painted","card":"c_1","state":"done","paint_seq":1}', False),
        ('{"type":"painted","card":"c_1","state":"ready"}', False),
        ('{"type":"painted","card":"c_1","state":"ready","paint_seq":true}', False),
        ('{"type":"painted","card":"c_1","state":"ready","paint_seq":0}', False),
        ('{"type":"loaded","x":1}', False),
        ('{"type":"navigate","url":"https://x"}', False),
        ("not json", False),
        ("[1]", False),
    ],
)
def test_page_messages_are_checked(raw, ok):
    assert (stage_page.page_message(raw) is not None) is ok


def test_receive_script_is_a_plain_json_call():
    js = stage_page.receive_script({"type": "card", "title": "</script><script>alert(1)</script> "})
    assert js.startswith("window.cachivacheStage && window.cachivacheStage.receive({")
    assert "</script>" in js and "\\u2028" in js  # data only, escaped; no HTML parsing here


# -- stage window decisions (PageState, no GTK) ---------------------------------


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _card(cid):
    return {"type": "card", "v": 1, "id": cid, "kind": "info", "state": "ready", "title": "T",
            "data": {}, "actions": [], "private": False}  # fmt: skip


def test_missing_renderer_never_makes_the_page_usable():
    st = stage_page.PageState(_Clock())
    assert st.from_brain(_card("c_1")) == []  # queued, nothing shown
    # The page without cards.js never posts "loaded": no effect ever starts the link.
    for raw in ('{"type":"painted","card":"c_1","state":"ready","paint_seq":1}', '{"type":"empty"}',
                '{"type":"card_action","paint_seq":1,"card":"c_1","action":"undo"}'):  # fmt: skip
        assert st.from_page(raw) == []
    assert not st.loaded


def test_loaded_flushes_queued_messages_without_showing_the_window_then_starts_the_link():
    st = stage_page.PageState(_Clock())
    st.from_brain(_card("c_1"))
    st.from_brain({"type": "dismiss", "id": "c_0"})
    effects = st.from_page('{"type":"loaded"}')
    assert [e[0] for e in effects] == ["run", "run", "page"] and effects[-1] == ("page", True)
    assert st.from_page('{"type":"loaded"}') == []  # once


def _shown(cid, seq, state="ready"):
    return json.dumps(dict(type="shown", card=cid, state=state, paint_seq=seq))


def test_cancelled_update_cannot_open_the_window_even_after_id_reuse():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.from_brain({"type": "dismiss", "id": "c_1"})
    assert st.from_page(_shown("c_1", 1)) == []
    st.from_brain(_card("c_1"))
    assert st.from_page(_shown("c_1", 1)) == []
    assert st.from_page(_shown("c_1", 2)) == [("present",)]
    assert st.from_page(_paint(2)) == [("painted", "c_1", "ready", 0.0)]
    assert st.from_page(_shown("c_1", 2)) == []


def test_local_dismiss_removes_only_its_card_before_the_hub_replies():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("earlier"))
    st.from_brain(_sending())
    click = '{"type":"card_action","paint_seq":2,"card":"c_1","action":"dismiss"}'
    reply = {"type": "dismiss", "v": 1, "id": "c_1"}
    assert st.from_page(click) == [("run", reply), ("action", "c_1", "dismiss")]
    assert st.from_page(click) == []  # a repeated key before WebKit removes the button
    assert st.from_page(_shown("c_1", 2)) == []
    assert st.from_page(_paint(2)) == []
    assert st.from_brain(_sending()) == []  # even a new disclosure cannot revive it
    assert st.from_page(_paint(1, card="earlier")) == [("painted", "earlier", "ready", 0.0)]
    assert st.from_brain(reply) == []
    assert st.from_page(click) == []  # no live card
    st.from_brain(_card("c_1"))
    assert st.from_page(_shown("c_1", 3)) == [("present",)]


def test_last_button_dismiss_hides_immediately_but_undo_waits_for_the_hub():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    assert st.from_page('{"type":"card_action","paint_seq":1,"card":"c_1","action":"undo"}') == [
        ("action", "c_1", "undo")
    ]
    reply = {"type": "dismiss", "v": 1, "id": "c_1"}
    assert st.from_page('{"type":"card_action","paint_seq":1,"card":"c_1","action":"dismiss"}') == [
        ("hide",),
        ("run", reply),
        ("action", "c_1", "dismiss"),
    ]
    assert not st.live and not st.arrived
    st.from_brain(_card("new"))
    assert st.from_page(_shown("new", 2)) == [("present",)]
    assert st.from_brain(reply) == []  # no second hide over the new request


def test_native_close_dismisses_the_rail_and_invalidates_a_pending_provider_paint():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("earlier"))
    st.from_page(_shown("earlier", 1))
    st.from_page(_paint(1, card="earlier"))
    st.from_brain(_sending())
    assert st.close_window() == [
        ("hide",),
        ("clear",),
        ("action", "earlier", "dismiss"),
        ("action", "c_1", "dismiss"),
    ]
    assert not st.live and not st.arrived
    assert st.from_page(_shown("c_1", 2)) == []
    assert st.from_page(_paint(2)) == []  # no disclosure acknowledgement
    assert st.from_page('{"type":"card_action","paint_seq":1,"card":"earlier","action":"undo"}') == []
    assert st.from_brain(_sending()) == []
    st.mask()  # a capture may replay the same cards before the hub replies
    assert st.from_brain(_card("earlier")) == []
    st.from_brain(_card("fresh"))
    assert st.from_page(_shown("fresh", 3)) == [("present",)]
    assert st.from_brain({"type": "dismiss", "id": "c_1"}) == []
    assert st.from_brain({"type": "dismiss", "id": "earlier"}) == []
    assert not st.closing
    st.from_brain(_card("c_1"))
    assert st.from_page(_shown("c_1", 4)) == [("present",)]


@pytest.mark.parametrize("reset", ["gone", "disconnected"])
def test_close_does_not_suppress_ids_on_a_new_connection(reset):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.close_window()
    getattr(st, reset)()
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    assert st.from_page(_shown("c_1", 2)) == [("present",)]


@pytest.mark.parametrize("native", [True, False])
def test_close_reaches_the_publishers_dismiss_handler(private_dir, native):
    token = os.urandom(32).hex()
    brain = _Brain(token, private_dir)
    stopped = threading.Event()
    try:
        with _link(brain.path, token) as (link, msgs, ready):
            assert ready.get(timeout=5)
            st = stage_page.PageState(_Clock())
            st.from_page('{"type":"loaded"}')
            working = dict(
                id="c_1",
                kind="status",
                state="pending",
                title="",
                data={"variant": "working"},
                actions=[],
                private=False,
            )
            owner = object()
            assert brain.call(brain.hub.publish(working, owner=owner, on_dismiss=stopped.set)) == 1
            st.from_brain(msgs.get(timeout=5))
            click = '{"type":"card_action","paint_seq":1,"card":"c_1","action":"dismiss"}'
            effects = st.close_window() if native else st.from_page(click)
            for effect in effects:
                if effect[0] == "action":
                    assert link.send_action(*effect[1:])
            assert stopped.wait(5)
            assert st.from_brain(msgs.get(timeout=5)) == []
            assert not st.closing
            assert brain.call(brain.hub.publish(working, owner=owner, replace_only=True)) == 0
    finally:
        brain.close()


def test_last_dismissal_hides_before_webkit_even_after_paint_and_replacement():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.from_page(_shown("c_1", 1))
    st.from_page(_paint(1))
    st.from_brain(_card("c_2"))
    dismiss = {"type": "dismiss", "id": "c_2"}
    assert st.from_brain(dismiss) == [("run", dismiss)]  # c_1 still visible
    assert st.from_page(_shown("c_2", 2)) == []
    st.from_brain(_card("c_1"))
    st.from_page(_shown("c_1", 3))
    st.from_page(_paint(3))
    assert not st.arrived
    last = {"type": "dismiss", "id": "c_1"}
    assert st.from_brain(last) == [("hide",), ("run", last)]
    assert st.from_brain(last) == [("run", last)]


@pytest.mark.parametrize("reset", ["mask", "gone"])
def test_old_card_does_not_delay_hiding_after_reset(reset):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("old"))
    getattr(st, reset)()
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("new"))
    last = {"type": "dismiss", "id": "new"}
    assert st.from_brain(last) == [("hide",), ("run", last)]


def test_a_late_empty_cannot_hide_a_newer_card():
    clock = _Clock()
    st = stage_page.PageState(clock)
    st.from_page('{"type":"loaded"}')
    # dismiss A (the last card) then card B reach the page before its callbacks run
    assert st.from_brain({"type": "dismiss", "id": "c_a"}) == [("run", {"type": "dismiss", "id": "c_a"})]
    assert st.from_brain(_card("c_b")) == [
        ("run", dict(_card("c_b"), paint_seq=1))
    ]  # the host does not present by itself
    clock.t = 0.25
    window = []
    for raw in ('{"type":"empty"}', _shown("c_b", 1)):  # page order, no animation frame needed
        window += [e for e in st.from_page(raw) if e[0] in ("present", "hide")]
    assert window == [("hide",), ("present",)]  # ends visible


@pytest.mark.parametrize("value", [True, False, -1, 13, 1.5, "2", None, [], {}])
def test_thumbnail_count_is_a_bounded_integer(value):
    report = dict(type="painted", card="c_1", state="ready", paint_seq=1, thumbnails=value)
    assert stage_page.page_message(json.dumps(report)) is None


@pytest.mark.parametrize(
    "counts",
    [
        dict(thumbnails_next=1, thumbnails_expected=2),
        dict(thumbnails=0, thumbnails_next=1),
        dict(thumbnails=0, thumbnails_expected=1),
        dict(thumbnails=0, thumbnails_next=True, thumbnails_expected=2),
        dict(thumbnails=0, thumbnails_next=1, thumbnails_expected=True),
        dict(thumbnails=0, thumbnails_next=1.0, thumbnails_expected=2),
        dict(thumbnails=1, thumbnails_next=0, thumbnails_expected=2),
        dict(thumbnails=0, thumbnails_next=2, thumbnails_expected=1),
        dict(thumbnails=0, thumbnails_next=1, thumbnails_expected=13),
    ],
)
def test_bad_thumbnail_samples_do_not_consume_the_paint_timer(counts):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_card("c_1"), kind="products"))
    report = dict(type="painted", card="c_1", state="ready", paint_seq=1)
    assert st.from_page(json.dumps(report | counts)) == []
    sample = dict(report, thumbnails=2, thumbnails_next=10, thumbnails_expected=12)
    for changes in (dict(type="evicted"), dict(paint_seq=2), dict(url="https://shop.example")):
        assert st.from_page(json.dumps(sample | changes)) == []
    assert st.from_page(json.dumps(sample)) == [("painted", "c_1", "ready", 0.0, 2, 10, 12)]


def test_tryon_rejects_a_second_picture_without_consuming_the_paint():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_card("c_1"), kind="tryon"))
    report = dict(type="painted", card="c_1", state="ready", paint_seq=1, thumbnails=1)
    assert st.from_page(json.dumps(dict(report, thumbnails=2))) == []
    assert st.from_page(json.dumps(dict(report, thumbnails_next=1, thumbnails_expected=2))) == []
    valid = dict(report, thumbnails_next=1, thumbnails_expected=1)
    assert st.from_page(json.dumps(valid)) == [("painted", "c_1", "ready", 0.0, 1, 1, 1)]


def test_studio_counts_belong_to_the_new_profile_and_are_limited_to_three():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_card("c_1"), kind="camera"))
    report = dict(type="painted", card="c_1", state="ready", paint_seq=1, thumbnails=1)
    assert st.from_page(json.dumps(report)) == []
    st.from_brain(dict(_card("c_1"), kind="profile"))
    assert st.from_page(json.dumps(report)) == []
    report["paint_seq"] = 2
    assert st.from_page(json.dumps(dict(report, thumbnails=4))) == []
    assert st.from_page(json.dumps(dict(report, thumbnails_next=2, thumbnails_expected=4))) == []
    valid = dict(report, thumbnails_next=2, thumbnails_expected=3)
    assert st.from_page(json.dumps(valid)) == [("painted", "c_1", "ready", 0.0, 1, 2, 3)]


@pytest.mark.parametrize("count", [0, 1, 12])
def test_only_the_current_paint_can_report_loaded_thumbnails(count):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    products = dict(_card("c_1"), kind="products")
    st.from_brain(products)
    st.from_brain(products)
    report = dict(type="painted", card="c_1", state="ready", paint_seq=2, thumbnails=count)
    for changes in (dict(paint_seq=1), dict(type="evicted"), dict(url="https://shop.example")):
        assert st.from_page(json.dumps(report | changes)) == []
    assert st.from_page(json.dumps(report)) == [("painted", "c_1", "ready", 0.0, count)]
    assert st.from_page(json.dumps(report)) == []
    st.from_brain(products)
    st.from_brain(dict(type="dismiss", id="c_1"))
    assert st.from_page(json.dumps(dict(report, paint_seq=3))) == []


@pytest.mark.parametrize("count", [0, 12])
def test_another_card_in_the_same_slot_cannot_report_thumbnails(count):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    card = _card("c_1")
    st.from_brain(dict(card, kind="products"))
    st.from_brain(card)
    report = dict(type="painted", card="c_1", state="ready", paint_seq=2)
    # A malformed acknowledgement must leave the actual paint timer intact.
    assert st.from_page(json.dumps(dict(report, thumbnails=count))) == []
    assert st.from_page(json.dumps(report)) == [("painted", "c_1", "ready", 0.0)]


def _working(**data):
    return dict(_card("w_1"), kind="status", state="pending", data={"variant": "working", "accepted_ms": 3, **data})


def test_working_latency_counts_delivery_and_paint_once():
    clock = _Clock()
    st = stage_page.PageState(clock)
    st.from_page('{"type":"loaded"}')
    clock.t = 10.080
    card = _working(accepted_mono_us=10_000_000)
    shown = st.from_brain(card)[0][1]
    assert shown["data"] == _working()["data"]
    assert card["data"]["accepted_mono_us"] == 10_000_000
    clock.t = 10.105
    paint = '{"type":"painted","card":"w_1","state":"pending","paint_seq":1}'
    # A thumbnail count never belongs to Working, even if it is zero.
    assert st.from_page(json.dumps(dict(json.loads(paint), thumbnails=0))) == []
    assert st.from_page(paint) == [
        ("painted", "w_1", "pending", pytest.approx(0.025)),
        ("working_latency", pytest.approx(0.105)),
    ]
    assert st.from_page(paint) == []


@pytest.mark.parametrize(
    "card",
    [
        _working(),
        _working(variant="other", accepted_mono_us=1),
        dict(_working(accepted_mono_us=1), kind="info"),
        dict(_working(accepted_mono_us=1), state="ready"),
        *[_working(accepted_mono_us=value) for value in (-1, True, 1.5, "1", 1_000_001, 10**400)],
    ],
)
def test_only_stamped_working_cards_report_latency(card):
    clock = _Clock()
    st = stage_page.PageState(clock)
    st.from_page('{"type":"loaded"}')
    clock.t = 1
    st.from_brain(card)
    paint = dict(type="painted", card="w_1", state=card["state"], paint_seq=1)
    assert st.from_page(json.dumps(paint)) == [("painted", "w_1", card["state"], 0)]


def test_replaced_or_evicted_working_card_gives_no_latency():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_working(accepted_mono_us=0))
    st.from_brain(_working(accepted_mono_us=0))
    assert st.from_page('{"type":"painted","card":"w_1","state":"pending","paint_seq":1}') == []
    assert st.from_page('{"type":"evicted","card":"w_1","state":"pending","paint_seq":2}') == []
    assert st.from_page('{"type":"painted","card":"w_1","state":"pending","paint_seq":2}') == []


@pytest.mark.parametrize("bad", [True, -1, 60_000_001, 1.5, "23", None, [], {}])
def test_frame_times_are_a_pair_of_bounded_integers_only_on_the_current_paint(bad):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.from_brain(dict(_card("c_1"), kind="products"))
    report = dict(type="painted", card="c_1", state="ready", paint_seq=2, first_us=0, gap_us=16_667)
    for key in ("first_us", "gap_us"):
        assert st.from_page(json.dumps(report | {key: bad})) == []
        assert st.from_page(json.dumps({k: v for k, v in report.items() if k != key})) == []
    for change in (dict(type="evicted"), dict(paint_seq=1), dict(state="pending")):
        assert st.from_page(json.dumps(report | change)) == []
    sample = json.dumps(dict(report, thumbnails=1, thumbnails_next=2, thumbnails_expected=3))
    assert st.from_page(sample) == [("painted", "c_1", "ready", 0.0, 1, 2, 3, stage_page.FrameTimes(0, 16_667))]
    assert st.from_page(sample) == []


def test_painted_reports_card_to_paint_time_once():
    clock = _Clock()
    st = stage_page.PageState(clock)
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    clock.t = 0.04
    assert st.from_page('{"type":"painted","card":"c_1","state":"ready","paint_seq":1}') == [
        ("painted", "c_1", "ready", 0.04)
    ]
    assert st.from_page('{"type":"painted","card":"c_1","state":"ready","paint_seq":1}') == []  # timing only, once


@pytest.mark.parametrize("previous", ["pending", "ready"])
def test_late_paint_does_not_consume_the_latest_timing(previous):
    clock = _Clock()
    st = stage_page.PageState(clock)
    st.from_page('{"type":"loaded"}')
    card = _card("c_1")
    first = st.from_brain(dict(card, state=previous))[0][1]
    clock.t = 0.030
    latest = st.from_brain(card)[0][1]
    assert "paint_seq" not in card  # only the copy for the page is tagged

    def painted(update):
        return json.dumps(dict(type="painted", card="c_1", state=update["state"], paint_seq=update["paint_seq"]))

    clock.t = 0.031
    assert st.from_page(painted(first)) == []
    assert st.from_page(painted(dict(latest, state="error"))) == []
    clock.t = 0.064
    assert st.from_page(painted(latest)) == [("painted", "c_1", "ready", pytest.approx(0.034))]
    assert st.arrived == {}


def test_rail_eviction_retires_only_its_own_timer_without_reporting_a_paint():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("a"))
    st.from_brain(_card("b"))
    old = '{"type":"evicted","card":"a","state":"ready","paint_seq":1}'
    assert st.from_page(old) == []
    assert set(st.arrived) == {"b"}
    st.from_brain(_card("a"))
    assert st.from_page(old) == []
    assert st.from_page('{"type":"painted","card":"a","state":"ready","paint_seq":3}') == [
        ("painted", "a", "ready", 0.0)
    ]
    assert set(st.arrived) == {"b"}


def test_eviction_after_paint_retires_only_the_matching_slot():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.from_page(_paint(1))
    st.from_brain(_card("c_2"))
    old = dict(type="evicted", card="c_1", state="ready", paint_seq=1)
    assert st.from_page(json.dumps(old)) == []
    last = {"type": "dismiss", "id": "c_2"}
    assert st.from_brain(last) == [("hide",), ("run", last)]
    st.from_brain(_card("c_1"))
    st.from_brain(_card("c_2"))
    for stale in (old, dict(old, state="pending", paint_seq=3)):
        assert st.from_page(json.dumps(stale)) == []
    assert st.from_brain(last) == [("run", last)]
    assert st.from_page(_shown("c_1", 3)) == [("present",)]


def test_malformed_card_cannot_unmask_the_page_or_start_a_timer():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.mask()
    for bad in ({"type": "card"}, dict(_card("c_1"), id=[]), dict(_card("c_1"), state=None)):
        assert st.from_brain(bad) == []
    assert st.masked and not st.arrived


def test_replay_after_mask_does_not_accept_the_original_paint():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.mask()
    st.from_brain(_card("c_1"))
    assert st.from_page('{"type":"painted","card":"c_1","state":"ready","paint_seq":1}') == []
    assert st.from_page('{"type":"painted","card":"c_1","state":"ready","paint_seq":2}') == [
        ("painted", "c_1", "ready", 0.0)
    ]


def test_a_failed_page_stops_counting_as_a_stage_until_it_loads_again():
    st = stage_page.PageState(_Clock())
    assert st.gone() == [("hide",)]  # never loaded: nothing to stop
    st.from_page('{"type":"loaded"}')
    assert st.gone() == [("hide",), ("page", False)]
    assert st.from_page('{"type":"card_action","paint_seq":1,"card":"c_1","action":"undo"}') == []
    assert st.from_brain(_card("c_2")) == []  # queued for the reload
    assert st.from_page('{"type":"loaded"}')[-1] == ("page", True)


@pytest.mark.parametrize("reset", ["dismiss", "mask", "disconnected", "gone", "evicted"])
def test_a_delayed_click_cannot_act_on_a_retired_or_reused_card(reset):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    undo = '{"type":"card_action","card":"c_1","action":"undo","paint_seq":1}'
    close = '{"type":"card_action","card":"c_1","action":"dismiss","paint_seq":1}'
    assert st.from_page(undo) == []
    st.from_brain(_card("c_1"))
    if reset == "dismiss":
        st.from_brain({"type": "dismiss", "id": "c_1"})
    elif reset == "evicted":
        st.from_page('{"type":"evicted","card":"c_1","state":"ready","paint_seq":1}')
    else:
        getattr(st, reset)()
        if reset == "gone":
            st.from_page('{"type":"loaded"}')
    assert st.from_page(undo) == st.from_page(close) == []
    st.from_brain(_card("c_1"))
    assert st.from_page(undo) == st.from_page(close) == []
    assert st.from_page(_shown("c_1", 2)) == [("present",)]
    assert st.from_page(_paint(2)) == [("painted", "c_1", "ready", 0.0)]
    assert st.from_page('{"type":"card_action","card":"c_1","action":"undo","paint_seq":2}') == [
        ("action", "c_1", "undo")
    ]


def test_refresh_retires_undo_but_keeps_dismiss_working_during_a_stream():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    st.from_brain(_card("c_1"))
    assert st.from_page('{"type":"card_action","card":"c_1","action":"undo","paint_seq":1}') == []
    assert st.from_page('{"type":"card_action","card":"c_1","action":"dismiss","paint_seq":3}') == []
    assert st.from_page('{"type":"card_action","card":"c_1","action":"dismiss","paint_seq":1}') == [
        ("hide",),
        ("run", {"type": "dismiss", "v": 1, "id": "c_1"}),
        ("action", "c_1", "dismiss"),
    ]


def test_first_card_and_replacement_show_without_animation_frames():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_1"))
    assert st.from_page(_shown("c_1", 1)) == [("present",)]  # first card, no paint needed
    st.from_brain({"type": "dismiss", "id": "c_1"})
    assert st.from_page('{"type":"empty"}') == [("hide",)]
    st.from_brain(_card("c_2"))
    assert st.from_page(_shown("c_2", 2)) == [("present",)]  # replacement


def test_dismissed_cards_leave_no_arrival_times_behind():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    for i in range(50):
        st.from_brain(_card(f"c_{i}"))
        st.from_brain({"type": "dismiss", "id": f"c_{i}"})
    assert st.arrived == {}


def test_a_mask_hides_the_window_and_a_late_shown_from_before_cannot_present_it():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("c_old"))  # its "shown" is still on the way
    assert st.mask() == [("hide",)]
    assert st.from_page(_shown("c_old", 1)) == []  # from before the mask: stays hidden
    assert st.from_page('{"type":"painted","card":"c_old","state":"ready","paint_seq":1}') == []
    st.from_brain(_card("c_new"))  # the capture is over: cards show again
    assert st.from_page(_shown("c_new", 2)) == [("present",)]


def test_a_mask_drops_cards_queued_before_the_page_loaded():
    st = stage_page.PageState(_Clock())
    st.from_brain(_card("c_1"))
    st.mask()
    assert st.from_page('{"type":"loaded"}') == [("page", True)]  # nothing old is run


def test_link_passes_a_mask_on_and_confirms_it(private_dir):
    token = os.urandom(32).hex()
    brain = _Brain(token, private_dir)
    try:
        with _link(brain.path, token) as (link, msgs, ready):
            assert ready.get(timeout=5) is True

            async def capture():
                async with brain.hub.masked(timeout=3):
                    return "captured"

            fut = asyncio.run_coroutine_threadsafe(capture(), brain.loop)
            mask = msgs.get(timeout=5)
            assert mask["type"] == "mask" and isinstance(mask["seq"], int)
            assert not fut.done()  # nothing is captured before the stage confirms
            assert link.send_masked(mask["seq"])
            assert fut.result(5) == "captured"
    finally:
        brain.close()


def test_only_visible_initial_camera_instructions_can_confirm_startup():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    data = dict(phase="waiting", saving=False, ack="opaque")
    card = dict(_card("c_1"), kind="camera", private=True, data=data)
    for invalid in [
        card | {"private": False},
        card | {"data": data | {"saving": True}},
        card | {"data": data | {"phase": "done"}},
        card | {"data": data | {"image": "unexpected"}},
    ]:
        assert "ack" not in st.from_brain(invalid)[0][1]["data"]
        assert len(st.from_page(_paint(st.paint_seq))) == 1
    assert "ack" not in st.from_brain(card)[0][1]["data"]
    hidden = json.loads(_paint(st.paint_seq))
    del hidden["disclosed"]
    assert len(st.from_page(json.dumps(hidden))) == 1
    st.from_brain(card)
    st.mask()
    assert st.from_page(_paint(st.paint_seq)) == []
    st.from_brain(card)
    assert ("disclosed", "c_1", "opaque") in st.from_page(_paint(st.paint_seq))


def _sending(**fields):
    data = dict(sending=True, provider="FASHN", ack="opaque_token") | fields
    return dict(_card("c_1"), kind="tryon", private=True, data=data)


@pytest.mark.parametrize(
    "card,allowed",
    [
        (_sending(), True),
        (dict(_card("c_1"), kind="profile", private=True), True),
        (dict(_card("c_1"), kind="camera"), False),
        (dict(_card("c_1"), kind="camera", private=True), True),
        (dict(_card("c_1"), kind="answer"), True),
        (dict(_card("c_1"), kind="products"), True),
        (dict(_card("c_1"), data={"variant": "weather"}), True),
        (dict(_card("c_1"), data={"variant": "now_playing"}), False),
    ],
)
def test_embedded_reveal_only_once_for_the_live_request(card, allowed):
    clock = _Clock()
    st = stage_page.PageState(clock, embedded=True)
    st.from_page('{"type":"loaded"}')
    working = dict(_working(accepted_mono_us=0), id="c_1")
    st.from_brain(working)
    assert st.from_page(_shown("c_1", 1, "pending")) == [("hide",)]
    card = dict(card, data=card["data"] | {"reveal_mono_us": 0})
    sent = st.from_brain(card)
    assert "reveal_mono_us" not in sent[0][1]["data"]
    assert st.from_page(_shown("c_1", 2)) == [("present", allowed)]
    assert st.from_page(_shown("c_1", 2)) == [("present", False)]
    st.from_brain(card)
    assert st.from_page(_shown("c_1", 3)) == [("present", False)]
    st.from_brain(working)
    st.mask()
    st.from_brain(card)
    assert st.from_page(_shown("c_1", 5)) == [("present", False)]
    st.from_brain(dict(_working(), id="c_1"))  # replay without the live mark
    st.from_brain(card)
    assert st.from_page(_shown("c_1", 7)) == [("present", False)]
    st.from_brain(working)
    clock.t = 31
    st.from_brain(card)
    assert st.from_page(_shown("c_1", 9)) == [("present", False)]


@pytest.mark.parametrize("mark", [None, True, 0.0, "0", 1, -1, 10**100])
def test_no_spoken_reveal_without_exact_task_mark(mark):
    st = stage_page.PageState(_Clock(), embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_working(accepted_mono_us=0), id="c_1"))
    data = {} if mark is None else {"reveal_mono_us": mark}
    st.from_brain(dict(_card("c_1"), kind="answer", data=data))
    assert st.from_page(_shown("c_1", 2)) == [("present", False)]


def test_only_the_latest_live_spoken_task_can_reveal():
    clock = _Clock()
    st = stage_page.PageState(clock, embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_working(accepted_mono_us=0), id="c_1"))
    clock.t = 1
    working = dict(_working(accepted_mono_us=1_000_000), id="c_2")
    st.from_brain(working)
    st.from_brain(dict(_card("c_1"), kind="answer", data={"reveal_mono_us": 0}))
    assert st.from_page(_shown("c_1", 3)) == [("present", False)]
    result = dict(_card("c_2"), kind="answer", data={"reveal_mono_us": 1_000_000})
    st.from_brain(result)
    assert st.from_page(_shown("c_2", 4)) == [("present", True)]
    st.disconnected()
    st.from_brain(working)
    st.from_brain(result)
    assert st.from_page(_shown("c_2", 6)) == [("present", False)]


@pytest.mark.parametrize("kind", ["answer", "products"])
def test_a_spoken_stream_can_overtake_the_first_shown_reply(kind):
    st = stage_page.PageState(_Clock(), embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_working(accepted_mono_us=0), id="c_1"))
    result = dict(_card("c_1"), kind=kind)
    st.from_brain(dict(result, state="pending", data={"reveal_mono_us": 0}))
    st.from_brain(dict(result, state="pending"))
    st.from_brain(result)
    for seq in (2, 3):
        assert st.from_page(_shown("c_1", seq, "pending")) == []
    assert st.from_page(_shown("c_1", 4)) == [("present", True)]
    st.from_brain(result)
    assert st.from_page(_shown("c_1", 5)) == [("present", False)]


@pytest.mark.parametrize("interrupt", ["error", "kind", "other", "retry", "dismiss", "mask", "expired", "disconnect"])
def test_an_interrupted_stream_cannot_reveal_later(interrupt):
    clock = _Clock()
    st = stage_page.PageState(clock, embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_working(accepted_mono_us=0), id="c_1"))
    answer = dict(_card("c_1"), kind="answer")
    st.from_brain(dict(answer, data={"reveal_mono_us": 0}))
    if interrupt == "mask":
        st.mask()
    elif interrupt == "disconnect":
        st.disconnected()
    elif interrupt == "expired":
        clock.t = 31
    else:
        st.from_brain(
            {
                "error": dict(answer, state="error"),
                "kind": dict(answer, kind="products"),
                "other": dict(answer, id="c_2"),
                "retry": dict(answer, state="pending"),
                "dismiss": {"type": "dismiss", "id": "c_1"},
            }[interrupt]
        )
    st.from_brain(answer)
    assert st.from_page(_shown("c_1", st.paint_seq)) == [("present", False)]


def test_reveal_expires_even_if_the_webkit_reply_is_late():
    clock = _Clock()
    st = stage_page.PageState(clock, embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(dict(_working(accepted_mono_us=0), id="c_1"))
    clock.t = 29
    st.from_brain(dict(_card("c_1"), kind="answer", data={"reveal_mono_us": 0}))
    clock.t = 31
    assert st.from_page(_shown("c_1", 2)) == [("present", False)]


def _paint(seq=1, **fields):
    return json.dumps(dict(type="painted", card="c_1", state="ready", paint_seq=seq, disclosed=True) | fields)


@pytest.mark.parametrize(
    ("kind", "data", "extra"),
    [
        ("answer", {"text": "Dry"}, {"text": "Dry flat."}),
        ("products", {"items": [{"name": "Coat"}]}, {"items": [{"name": "Coat", "price": "£35"}]}),
        ("info", {"variant": "now_playing", "track": "Tide"}, {"artwork": "cover"}),
    ],
)
def test_passive_updates_still_paint_without_taking_focus_again(kind, data, extra):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    first = dict(_card("c_1"), kind=kind, data=data)
    update = dict(first, data=data | extra)
    st.from_brain(first)
    # A refresh can overtake the page's first reply. Still present once.
    st.from_brain(update)
    assert st.from_page(_shown("c_1", 1)) == []
    assert st.from_page(_shown("c_1", 2)) == [("present",)]
    st.from_page(_paint(2))
    assert st.from_brain(update) == [("run", dict(update, paint_seq=3))]
    assert st.from_page(_shown("c_1", 3)) == []
    assert st.from_page(_paint(3)) == [("painted", "c_1", "ready", 0.0)]
    st.from_brain(dict(update, id="c_2"))
    assert st.from_page(_shown("c_2", 4)) == [("present",)]


def test_only_ongoing_dry_run_pose_updates_leave_focus_alone():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')

    def show(phase, saving=False, **fields):
        card = dict(_card("c_1"), kind="camera", private=True, data={"phase": phase, "saving": saving})
        card.update(fields)
        st.from_brain(card)
        effects = st.from_page(_shown("c_1", st.paint_seq))
        assert st.from_page(_paint(st.paint_seq)) == [("painted", "c_1", "ready", 0.0)]
        return effects

    assert show("waiting") == [("present",)]
    assert show("steady") == []
    assert show("countdown") == []
    assert show("waiting") == []  # the next pose
    st.mask()
    assert show("countdown") == [("present",)]
    assert show("countdown", actions=[{"id": "again", "label": "Again"}]) == [("present",)]
    assert show("waiting", saving=True) == [("present",)]
    assert show("steady", saving=True) == [("present",)]
    assert show("waiting", saving=None) == [("present",)]
    assert show("waiting") == [("present",)]
    assert show("done") == [("present",)]
    assert show("steady") == [("present",)]
    assert show("stopped") == [("present",)]


def test_first_shop_rows_present_but_finishing_the_list_does_not():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    shop = dict(_card("c_1"), kind="products", state="pending", data={"items": []})
    st.from_brain(shop)
    assert st.from_page(_shown("c_1", 1, "pending")) == [("present",)]
    rows = dict(shop, data={"items": [{"name": "Coat"}]})
    st.from_brain(rows)
    assert st.from_page(_shown("c_1", 2, "pending")) == [("present",)]
    st.from_brain(dict(rows, state="ready"))
    assert st.from_page(_shown("c_1", 3)) == []
    st.from_brain(dict(rows, state="error"))
    assert st.from_page(_shown("c_1", 4, "error")) == [("present",)]


def test_same_id_replay_and_interactive_cards_still_present():
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    answer = dict(_card("c_1"), kind="answer", data={"text": "Dry flat."})

    def present(card):
        st.from_brain(card)
        assert st.from_page(_shown("c_1", st.paint_seq)) == [("present",)]

    st.from_brain(dict(answer, state="pending"))
    assert st.from_page(_shown("c_1", 1, "pending")) == [("present",)]
    present(answer)
    st.mask()
    present(answer)
    st.from_brain({"type": "dismiss", "id": "c_1"})
    present(answer)
    present(dict(answer, actions=[{"id": "undo", "label": "Undo"}]))
    present(_sending())
    present(_sending(ack="second"))
    assert ("disclosed", "c_1", "second") in st.from_page(_paint(st.paint_seq))


def test_provider_confirmation_is_host_only_and_bound_to_one_paint():
    st = stage_page.PageState(_Clock())
    first = _sending()
    assert st.from_brain(first) == []
    effects = st.from_page('{"type":"loaded"}')
    assert first["data"]["ack"] == "opaque_token"
    assert "opaque_token" not in stage_page.receive_script(effects[0][1])
    assert st.from_page(_shown("c_1", 1)) == [("present",)]
    assert st.from_page('{"type":"shown","card":"c_1","ack":"opaque_token"}') == []
    st.from_brain(_sending(ack="second"))
    assert st.from_page(_paint()) == []
    assert st.from_page(_paint(2, disclosed=1)) == []
    assert st.from_page(_paint(2, ack="forged")) == []
    assert st.from_page(_paint(2)) == [("painted", "c_1", "ready", 0.0), ("disclosed", "c_1", "second")]
    assert st.from_page(_paint(2)) == []


def test_interrupted_notice_keeps_timing_and_cannot_cancel_replacement():
    st = stage_page.PageState(_Clock(), embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(_sending())
    st.interrupt_notice(1)
    assert st.pending_notice is None
    assert st.from_page(_paint()) == [("painted", "c_1", "ready", 0.0)]
    st.from_brain(_sending(ack="second"))
    st.interrupt_notice(1)
    assert st.pending_notice == 2
    assert ("disclosed", "c_1", "second") in st.from_page(_paint(2))


@pytest.mark.parametrize("change", ["mask", "gone", "dismiss", "click", "evicted", "covered", "timing"])
@pytest.mark.parametrize("embedded", [False, True])
def test_hidden_or_superseded_provider_never_confirms(change, embedded):
    st = stage_page.PageState(_Clock(), embedded=embedded)
    st.from_page('{"type":"loaded"}')
    [(action, card)] = st.from_brain(_sending())
    assert action == "run"
    assert st.pending_notice == (1 if embedded else None)
    assert "opaque_token" not in stage_page.receive_script(card, wait_for_map=embedded)
    if change == "mask":
        st.mask()
    elif change == "gone":
        st.gone()
    elif change == "dismiss":
        st.from_brain({"type": "dismiss", "id": "c_1"})
    elif change == "click":
        st.from_page('{"type":"card_action","paint_seq":1,"card":"c_1","action":"dismiss"}')
    elif change == "evicted":
        st.from_page('{"type":"evicted","card":"c_1","state":"ready","paint_seq":1}')
    elif change == "covered":
        st.from_brain(_card("c_2"))
    else:
        assert st.from_page('{"type":"painted","card":"c_1","state":"ready","paint_seq":1}') == [
            ("painted", "c_1", "ready", 0.0)
        ]
    assert st.pending_notice is None
    assert all(effect[0] != "disclosed" for effect in st.from_page(_paint()))


@pytest.mark.parametrize(
    "card",
    [
        _sending(ack=None),
        _sending(ack="bad ack"),
        _sending(ack="x" * 65),
        _sending(provider="  "),
        _sending(sending=1),
        _sending(image=""),
        _sending() | {"private": False},
        _sending() | {"kind": "info"},
    ],
)
def test_no_confirmation_for_unsupported_or_invalid_cards(card):
    st = stage_page.PageState(_Clock())
    st.from_page('{"type":"loaded"}')
    assert "ack" not in st.from_brain(card)[0][1]["data"]
    assert st.from_page(_paint()) == [("painted", "c_1", "ready", 0.0)]


def test_shown_reply_over_the_local_socket():
    link = StageLink(Path("unused"), "test", lambda _: None, lambda _: None)
    assert not link.send_shown("c_1", "token")
    client, server = socket.socketpair()
    with client, server:
        link._sock = client
        link.ready = True
        assert link.send_shown("c_1", "token")
        server.settimeout(1)
        with server.makefile("rb") as reader:
            assert json.loads(reader.readline()) == {"type": "shown", "card": "c_1", "ack": "token"}


def _viewed(cid, seq, **extra):
    return json.dumps(dict(type="viewed", card=cid, state="ready", paint_seq=seq) | extra)


def test_only_the_visible_current_result_is_read_and_cannot_confirm_disclosure():
    st = stage_page.PageState(_Clock(), embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(_working())
    st.from_page(_shown("w_1", 1, "pending"))
    assert not st.unread
    st.from_brain(_card("c_1"))
    assert not st.unread
    st.from_page(_shown("c_1", 2))
    st.from_brain(_sending())
    st.from_page(_shown("c_1", 3))
    st.from_brain(_card("c_2"))
    st.from_page(_shown("c_2", 4))
    assert st.unread == 2
    assert st.from_page(_viewed("c_1", 3)) == []  # hidden native window
    for report in (_viewed("c_1", 2), _viewed("c_1", 3, state="pending"), _viewed("c_1", 3, disclosed=True)):
        assert st.from_page(report, mapped=True) == []
    assert st.unread == 2
    assert st.from_page(_viewed("c_1", 3), mapped=True) == [("results",)]
    assert st.unread == 1
    assert st.from_page(_viewed("c_1", 3), mapped=True) == []
    assert st.from_page(_shown("c_1", 3).replace("shown", "painted")) == [("painted", "c_1", "ready", 0)]
    st.from_brain(_card("c_1"))
    st.from_page(_shown("c_1", 5))
    assert st.unread == 1
    assert st.from_brain({"type": "dismiss", "id": "c_2"})[0] == ("results",)
    assert st.unread == 0 and st.results == {"c_1"}
    st.from_brain({"type": "dismiss", "id": "c_1"})
    st.from_brain(_card("c_1"))
    st.from_page(_shown("c_1", 6))
    assert st.from_page(_viewed("c_1", 3), mapped=True) == []
    assert st.unread == 1


@pytest.mark.parametrize("reset", ["mask", "disconnected", "gone"])
def test_replaying_a_read_result_does_not_mark_it_unread(reset):
    st = stage_page.PageState(_Clock(), embedded=True)
    st.from_page('{"type":"loaded"}')

    def publish_pair(i):
        st.from_brain(_card("seen"))
        st.from_page(_shown("seen", i))
        st.from_brain(_card("waiting"))
        st.from_page(_shown("waiting", i + 1))

    publish_pair(1)
    st.from_page(_viewed("seen", 1), mapped=True)
    assert st.unread == 1
    getattr(st, reset)()
    assert not st.unread and not st.results
    st.from_page('{"type":"loaded"}')
    publish_pair(3)
    assert not st.from_page(_viewed("waiting", 2), mapped=True)
    assert st.unread == 1
    assert st.from_page(_viewed("waiting", 4).replace("viewed", "evicted")) == [("results",)]
    assert not st.unread


def test_notice_eviction_does_not_hide_the_replacement_before_shown():
    st = stage_page.PageState(_Clock(), embedded=True)
    st.from_page('{"type":"loaded"}')
    st.from_brain(_card("notice"))
    st.from_page(_shown("notice", 1))
    st.from_brain(_card("answer"))
    assert st.from_page(_shown("notice", 1).replace("shown", "evicted")) == [("results",)]
    assert st.unread == 0
    assert st.from_page(_shown("answer", 2)) == [("present", False)]
    assert st.unread == 1
