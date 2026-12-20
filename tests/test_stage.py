"""Stage hub (ADR 0004, protocol/stage.v1.json): auth, card routing and rejections, offline."""

import asyncio
import json
import os
import secrets
import sys
from contextlib import suppress
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from ws_test_server import socket_dir

from freefall.config import Config
from freefall.server import Hub
from freefall.server.session import Session
from freefall.server.stage import LAUNCH_HEADER, StageHub, card_message, read_token

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="stage is Linux only (Unix socket)")

SPEC = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "stage.v1.json").read_text())
VALIDATOR = Draft202012Validator(SPEC)
TOKEN = secrets.token_hex(32)


def valid(msg) -> bool:
    return not list(VALIDATOR.iter_errors(msg))


def card(cid="c_1", **over):
    base = dict(id=cid, kind="info", state="ready", title="Weather", data={"text": "14 C"}, actions=[], private=False)
    base.update(over)
    return base


class Owner:
    def __init__(self):
        self.actions = []

    async def on_action(self, action):
        self.actions.append(action)


class Runner:
    """A live client session of this launch that can run a card's Undo."""

    def can_run_undo(self, undo=None):
        return True

    def turn_busy(self):
        return False


def undo_job(undone, gate=None, ok=True):
    """A card's Undo as the session runs it: starts a job and returns it."""

    async def undo(session):
        undone.append(1)

        async def run():
            if gate is not None:
                await gate.wait()
            return ok

        return asyncio.create_task(run())

    return undo


def _with_runner(hub):
    hub.attach(Runner())
    return hub


async def _stage(path, token=TOKEN):
    reader, writer = await asyncio.open_unix_connection(str(path))
    writer.write(json.dumps({"type": "hello", "v": 1, "token": token}).encode() + b"\n")
    await writer.drain()
    return reader, writer


async def _closed(reader, writer) -> bool:
    """The brain hung up without sending anything."""
    try:
        return await asyncio.wait_for(reader.read(), 2) == b""
    except ConnectionResetError:
        return True
    finally:
        writer.close()
        with suppress(ConnectionResetError):
            await writer.wait_closed()


async def _next(reader, timeout=2):
    line = await asyncio.wait_for(reader.readline(), timeout)
    return json.loads(line) if line else None


def _with_stage(test, *, require_notice_check=False):
    """Run test(hub, path) against a live stage socket in a private temp dir."""

    async def run():
        hub = StageHub(TOKEN, require_notice_check=require_notice_check)
        with socket_dir() as tmp:
            os.chmod(tmp, 0o700)
            path = Path(tmp) / "stage.sock"
            async with await hub.serve(path):
                await test(hub, path)

    asyncio.run(run())


def test_schema_examples_validate_and_messages_match():
    for name, d in SPEC["$defs"].items():
        for ex in d.get("examples", []):
            assert valid(ex), name
    assert valid(card_message(card(actions=[{"id": "undo", "label": "Undo"}], revision="r1")))
    assert valid({"type": "rejected", "card": "c_1", "reason": "not_offered"})


@pytest.mark.parametrize(
    "bad",
    [
        card(kind="html"),
        card(id="../x"),
        card(state="done"),
        card(title="x" * 201),
        card(data="<b>hi</b>"),
        card(actions=[{"id": "a", "label": ""}]),
        card(actions=[{"id": f"a{i}", "label": "x"} for i in range(7)]),
        {**card(), "html": "<script>"},
    ],
)
def test_bad_cards_are_refused(bad):
    with pytest.raises(ValueError):
        card_message(bad)


def test_token_file_must_be_private_and_well_formed(tmp_path):
    f = tmp_path / "token"
    assert read_token(None) is None
    assert read_token(f) is None  # missing
    f.write_text(TOKEN)
    f.chmod(0o644)
    assert read_token(f) is None  # readable by others
    f.chmod(0o600)
    assert read_token(f) == TOKEN
    f.write_text("short")
    assert read_token(f) is None
    link = tmp_path / "link"
    f.write_text(TOKEN)
    link.symlink_to(f)
    assert read_token(link) is None  # never follow a link


def test_stage_gets_ready_and_replay_then_live_cards():
    async def t(hub, path):
        owner = Owner()
        await hub.publish(card("c_old"), owner=owner)
        reader, writer = await _stage(path)
        assert await _next(reader) == {"type": "ready", "v": 1}
        assert (await _next(reader))["id"] == "c_old"
        await asyncio.sleep(0.05)
        await hub.publish(card("c_new", state="pending"), owner=owner)
        msg = await _next(reader)
        assert msg["id"] == "c_new" and valid(msg)
        await hub.dismiss("c_new")
        assert await _next(reader) == {"type": "dismiss", "id": "c_new"}
        writer.close()

    _with_stage(t)


def test_the_acceptance_mark_goes_with_the_live_working_card_and_never_with_a_replay():
    """#478: a stage on this machine measures acceptance to first paint from
    the brain's own monotonic point. A reconnect or the end of a screen
    capture must not look like a first paint."""
    from freefall.server.cards import working_card

    made = working_card("searching", 3.4, accepted_mono=81234.567890123)
    assert made["data"]["accepted_mono_us"] == 81234567890 and made["data"]["accepted_ms"] == 3
    assert "accepted_mono_us" not in working_card("searching", 3.4)["data"]

    async def t(hub, path):
        owner = Owner()
        reader, writer = await _stage(path)
        assert await _next(reader) == {"type": "ready", "v": 1}
        await asyncio.sleep(0.05)
        assert await hub.publish(made, owner=owner) == 1
        live = await _next(reader)
        assert live["data"]["accepted_mono_us"] == 81234567890 and valid(live)
        assert made["data"]["accepted_mono_us"] == 81234567890  # the caller's card is not changed
        # A second window: the same card, without the mark.
        late_reader, late_writer = await _stage(path)
        assert await _next(late_reader) == {"type": "ready", "v": 1}
        replayed = await _next(late_reader)
        assert replayed["id"] == made["id"] and replayed["data"] == {
            "variant": "working",
            "label": "searching",
            "accepted_ms": 3,
        }
        # What comes back after a screen capture is the stored card: no mark either.
        assert "accepted_mono_us" not in hub.cards[made["id"]].msg["data"]
        writer.close()
        late_writer.close()

    _with_stage(t)


def test_a_publish_cancelled_mid_send_leaves_no_acceptance_mark_to_replay():
    """Codex, #504: the stored card never holds the mark, even for a moment."""
    from freefall.server.cards import working_card

    async def run():
        hub = StageHub(TOKEN)
        sending, release = asyncio.Event(), asyncio.Event()
        sent = []

        async def blocked(stage, msg):
            sent.append(msg)
            sending.set()
            await release.wait()

        hub._send = blocked
        hub.stages.add(object())
        made = working_card("searching", 1, accepted_mono=5.0)
        publish = asyncio.create_task(hub.publish(made, owner=Owner(), keep_undelivered=False))
        await asyncio.wait_for(sending.wait(), 2)
        assert sent[0]["data"]["accepted_mono_us"] == 5_000_000  # the live send carries it
        publish.cancel()
        with suppress(asyncio.CancelledError):
            await publish
        async with hub._order:
            assert all("accepted_mono_us" not in live.msg["data"] for live in hub.cards.values())

    asyncio.run(run())


@pytest.mark.parametrize("token", [None, "0" * 64, TOKEN.upper()])
def test_wrong_or_missing_token_is_refused_and_sees_no_cards(token):
    async def t(hub, path):
        await hub.publish(card("c_secret", private=True), owner=Owner())
        reader, writer = await asyncio.open_unix_connection(str(path))
        hello = {"type": "hello", "v": 1}
        if token is not None:
            hello["token"] = token
        writer.write(json.dumps(hello).encode() + b"\n")
        await writer.drain()
        assert await _closed(reader, writer)
        assert not hub.stages

    _with_stage(t)


def test_another_users_peer_is_refused():
    async def t(hub, path):
        hub.peer_uid = lambda sock: os.getuid() + 1
        await hub.publish(card(), owner=Owner())
        reader, writer = await _stage(path)
        assert await _closed(reader, writer)
        assert not hub.stages

    _with_stage(t)


def test_real_peer_uid_is_this_user():
    async def t(hub, path):
        reader, writer = await _stage(path)
        assert await _next(reader) == {"type": "ready", "v": 1}
        writer.close()

    _with_stage(t)


def test_socket_file_is_owner_only():
    async def t(hub, path):
        assert path.stat().st_mode & 0o077 == 0

    _with_stage(t)


def test_disabled_hub_never_accepts_a_publisher():
    hub = StageHub(None)
    assert not hub.enabled
    assert not hub.is_publisher(None) and not hub.is_publisher("")
    assert StageHub(TOKEN).is_publisher(TOKEN)
    assert not StageHub(TOKEN).is_publisher("0" * 64)


def test_action_rejections():
    async def run():
        hub = StageHub(TOKEN)
        owner = Owner()
        await hub.publish(
            card("c_1", actions=[{"id": "open", "label": "Open"}]), owner=owner, on_action=owner.on_action
        )
        assert await hub.action("c_9", "open") == "unknown_card"
        assert await hub.action("c_1", "buy") == "not_offered"
        assert await hub.action("c_1", "../open") == "not_offered"
        assert await hub.action("c_1", "open") is None
        assert owner.actions == ["open"]
        hub.owner_ended(owner)
        assert await hub.action("c_1", "open") == "session_ended"
        assert await hub.action("c_1", "dismiss") is None
        assert await hub.action("c_1", "open") == "unknown_card"  # dismissed

    asyncio.run(run())


def test_undo_belongs_to_the_card_and_runs_once_after_the_session_ended():
    async def run():
        hub = StageHub(TOKEN)
        owner, undone = Owner(), []
        undo = undo_job(undone)

        with pytest.raises(ValueError):
            await hub.publish(card("c_x"), owner=owner, undo=undo)  # no Undo offered
        await hub.publish(
            card("c_vol", kind="system", actions=[{"id": "undo", "label": "Undo"}]), owner=owner, undo=undo
        )
        hub.owner_ended(owner)
        # No client of this launch is live: refused, and still offered.
        assert await hub.action("c_vol", "undo") == "no_client"
        assert undone == []
        runner = Runner()
        hub.attach(runner)
        assert await hub.action("c_vol", "undo") is None
        assert undone == [1]
        assert await hub.action("c_vol", "undo") == "not_offered"  # undone once only
        assert undone == [1]
        hub.owner_ended(runner)
        assert hub.clients == []

    asyncio.run(run())


def test_an_undo_that_does_not_complete_is_offered_again():
    async def run():
        hub = _with_runner(StageHub(TOKEN))
        owner, undone = Owner(), []
        actions = [{"id": "undo", "label": "Undo"}]
        await hub.publish(card("c_vol", kind="system", actions=actions), owner=owner, undo=undo_job(undone, ok=False))
        assert await hub.action("c_vol", "undo") is None
        for _ in range(20):
            await asyncio.sleep(0)
        assert "undo" in hub.cards["c_vol"].offered
        assert await hub.action("c_vol", "undo") is None and undone == [1, 1]

    asyncio.run(run())


def test_card_ids_cannot_be_taken_over_by_another_publisher():
    async def run():
        hub = StageHub(TOKEN)
        a, b = Owner(), Owner()
        await hub.publish(card("c_1"), owner=a)
        with pytest.raises(ValueError):
            await hub.publish(card("c_1", title="spoofed"), owner=b)
        await hub.publish(card("c_1", title="updated"), owner=a)
        assert hub.cards["c_1"].msg["title"] == "updated"

    asyncio.run(run())


def test_cards_from_an_old_profile_revision_are_dismissed():
    async def run():
        hub = StageHub(TOKEN)
        o = Owner()
        await hub.publish(card("c_try", kind="tryon", revision="r1"), owner=o)
        await hub.publish(card("c_now", kind="tryon", revision="r2"), owner=o)
        await hub.publish(card("c_plain"), owner=o)
        await hub.dismiss_revisions_except("r2")
        assert set(hub.cards) == {"c_now", "c_plain"}

    asyncio.run(run())


def test_stage_action_over_the_socket_and_rejection_reply():
    async def t(hub, path):
        owner = Owner()
        await hub.publish(
            card("c_1", actions=[{"id": "open", "label": "Open"}]), owner=owner, on_action=owner.on_action
        )
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        assert (await _next(reader))["id"] == "c_1"
        writer.write(b'{"type":"card_action","card":"c_1","action":"open"}\n')
        writer.write(b'{"type":"card_action","card":"c_1","action":"pay"}\n')
        await writer.drain()
        msg = await _next(reader)
        assert msg == {"type": "rejected", "card": "c_1", "reason": "not_offered"} and valid(msg)
        assert owner.actions == ["open"]
        writer.close()

    _with_stage(t)


async def _session_cards(headers, monkeypatch):
    """Open a /v1/session with these handshake headers; return whether its
    session could publish a card, and the stage hub."""
    stage = StageHub(TOKEN)
    hub = Hub(Config(provider="fake:demo", decider="local"), stage)
    seen = []
    orig_create = Session.create

    async def create(self, data):
        await orig_create(self, data)
        seen.append(await self.show_card(card("c_0")))

    monkeypatch.setattr(Session, "create", create)
    with socket_dir() as tmp:
        async with unix_serve(hub.websocket, tmp + "/ws"):
            async with unix_connect(tmp + "/ws", uri="ws://localhost/v1/session", additional_headers=headers) as ws:
                await ws.send(json.dumps({"type": "session.create", "data": {"mode": "dry-run", "modes": ["dry-run"]}}))
                async with asyncio.timeout(5):
                    while not seen:
                        await asyncio.sleep(0.01)
        # the server closed the session with its socket
    return seen[0], stage


def test_only_sessions_with_the_launch_credential_publish(monkeypatch):
    published, stage = asyncio.run(_session_cards({LAUNCH_HEADER: TOKEN}, monkeypatch))
    assert not published and "c_0" in stage.cards  # accepted, but no stage connected to see it
    published, stage = asyncio.run(_session_cards({}, monkeypatch))
    assert not published and not stage.cards
    published, stage = asyncio.run(_session_cards({LAUNCH_HEADER: "0" * 64}, monkeypatch))
    assert not published and not stage.cards


def test_cards_outlive_their_session_but_its_actions_do_not(monkeypatch):
    published, stage = asyncio.run(_session_cards({LAUNCH_HEADER: TOKEN}, monkeypatch))
    assert "c_0" in stage.cards
    live = stage.cards["c_0"]
    assert live.owner is None and live.on_action is None  # session closed with the socket


def test_a_claimed_undo_never_falls_through_to_the_live_session():
    async def run():
        hub = _with_runner(StageHub(TOKEN))
        owner, undone, gate = Owner(), [], asyncio.Event()
        undo = undo_job(undone, gate)

        actions = [{"id": "undo", "label": "Undo"}]
        await hub.publish(
            card("c_vol", kind="system", actions=actions), owner=owner, on_action=owner.on_action, undo=undo
        )
        assert await hub.action("c_vol", "undo") is None
        assert await hub.action("c_vol", "undo") == "not_offered"  # while the first still runs
        gate.set()
        await asyncio.sleep(0.01)
        assert await hub.action("c_vol", "undo") == "not_offered"
        assert undone == [1] and owner.actions == []

    asyncio.run(run())


def test_changes_during_replay_reach_the_connecting_stage_in_order():
    async def t(hub, path):
        owner = Owner()
        for i in range(50):
            await hub.publish(card(f"c_{i}"), owner=owner)
        reader, writer = await _stage(path)

        async def churn():
            await asyncio.sleep(0)
            await hub.dismiss("c_0")
            await hub.publish(card("c_late"), owner=owner)

        churner = asyncio.create_task(churn())
        shown = set()
        async with asyncio.timeout(5):
            while "c_late" not in shown:
                msg = await _next(reader)
                if msg["type"] == "card":
                    shown.add(msg["id"])
                elif msg["type"] == "dismiss":
                    shown.discard(msg["id"])
        await churner
        assert shown == set(hub.cards)
        writer.close()

    _with_stage(t)


def test_racing_publishers_cannot_both_claim_a_new_card_id():
    async def run():
        hub = StageHub(TOKEN)
        a, b = Owner(), Owner()
        async with hub._order:  # as if a replay or broadcast were running
            first = asyncio.create_task(hub.publish(card("c_new"), owner=a, on_action=a.on_action))
            second = asyncio.create_task(hub.publish(card("c_new"), owner=b, on_action=b.on_action))
            await asyncio.sleep(0)
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert results[0] == 0 and isinstance(results[1], ValueError)
        assert hub.cards["c_new"].owner is a

    asyncio.run(run())


def test_revision_cleanup_never_dismisses_a_card_just_moved_to_the_current_revision():
    async def run():
        hub = StageHub(TOKEN)
        o = Owner()
        await hub.publish(card("c_try", kind="tryon", revision="old"), owner=o)
        async with hub._order:
            update = asyncio.create_task(hub.publish(card("c_try", kind="tryon", revision="current"), owner=o))
            await asyncio.sleep(0)
            cleanup = asyncio.create_task(hub.dismiss_revisions_except("current"))
            await asyncio.sleep(0)
        await asyncio.gather(update, cleanup)
        assert hub.cards["c_try"].msg["revision"] == "current"

    asyncio.run(run())


class _DeadWriter:
    def write(self, data):
        raise ConnectionResetError

    async def drain(self):
        pass

    def close(self):
        pass


def test_publish_reports_delivery_so_callers_can_fall_back():
    async def t(hub, path):
        owner = Owner()
        assert await hub.publish(card("c_0"), owner=owner) == 0  # nobody connected
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        assert (await _next(reader))["id"] == "c_0"  # replayed later
        await asyncio.sleep(0.05)
        assert await hub.publish(card("c_1"), owner=owner) == 1
        (only,) = hub.stages
        only.writer = _DeadWriter()  # the last stage's writer fails
        assert await hub.publish(card("c_2"), owner=owner) == 0
        assert not hub.stages
        writer.close()

    _with_stage(t)


def test_claimed_undo_disappears_from_connected_and_replayed_stages():
    async def t(hub, path):
        owner, undone = Owner(), []
        undo = undo_job(undone)
        _with_runner(hub)

        a_reader, a_writer = await _stage(path)
        b_reader, b_writer = await _stage(path)
        for r in (a_reader, b_reader):
            assert (await _next(r))["type"] == "ready"
        await asyncio.sleep(0.05)
        actions = [{"id": "open", "label": "Open"}, {"id": "undo", "label": "Undo"}]
        await hub.publish(card("c_vol", kind="system", actions=actions), owner=owner, undo=undo)
        for r in (a_reader, b_reader):
            assert [a["id"] for a in (await _next(r))["actions"]] == ["open", "undo"]
        assert await hub.action("c_vol", "undo") is None
        for r in (a_reader, b_reader):
            msg = await _next(r)
            assert msg["id"] == "c_vol" and [a["id"] for a in msg["actions"]] == ["open"] and valid(msg)
        c_reader, c_writer = await _stage(path)
        assert (await _next(c_reader))["type"] == "ready"
        assert [a["id"] for a in (await _next(c_reader))["actions"]] == ["open"]
        assert undone == [1]
        for w in (a_writer, b_writer, c_writer):
            w.close()

    _with_stage(t)


def test_undo_claim_does_not_touch_a_card_replaced_meanwhile():
    async def run():
        hub = _with_runner(StageHub(TOKEN))
        owner, undone = Owner(), []
        undo = undo_job(undone)

        actions = [{"id": "undo", "label": "Undo"}]
        await hub.publish(card("c_vol", kind="system", actions=actions), owner=owner, undo=undo)
        async with hub._order:
            click = asyncio.create_task(hub.action("c_vol", "undo"))
            await asyncio.sleep(0)
            hub.cards["c_vol"] = hub.cards["c_vol"].__class__(
                card_message(card("c_vol", title="replaced")), frozenset({"dismiss"}), owner, None, None
            )
        assert await click == "not_offered"
        assert undone == [] and hub.cards["c_vol"].msg["title"] == "replaced"

    asyncio.run(run())


def test_an_undelivered_card_can_be_dropped_so_it_never_replays_later():
    async def t(hub, path):
        owner = Owner()
        assert await hub.publish(card("c_gone"), owner=owner, keep_undelivered=False) == 0
        assert "c_gone" not in hub.cards  # nothing accumulates while no window is up
        assert await hub.publish(card("c_kept"), owner=owner) == 0
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        assert (await _next(reader))["id"] == "c_kept"  # only the kept card replays
        await asyncio.sleep(0.05)
        assert await hub.publish(card("c_seen"), owner=owner, keep_undelivered=False) == 1
        assert (await _next(reader))["id"] == "c_seen"
        assert "c_seen" in hub.cards  # a delivered card stays for later replays
        writer.close()

    _with_stage(t)


async def _answer_masks(reader, writer, seen):
    """A stage that hides on request: records what it got, confirms each mask."""
    while (msg := await _next(reader, timeout=5)) is not None:
        seen.append(msg)
        if msg["type"] == "mask":
            writer.write(json.dumps({"type": "masked", "seq": msg["seq"]}).encode() + b"\n")
            await writer.drain()


def test_a_mask_hides_every_card_until_the_capture_ends_then_shows_them_again():
    async def t(hub, path):
        owner = Owner()
        undone = []
        undo = undo_job(undone)
        _with_runner(hub)

        # A distinctive answer in the rail and another, with Undo, in focus.
        await hub.publish(card("c_rail", data={"text": "SECRET-RAIL-7f3"}), owner=owner)
        await hub.publish(
            card("c_focus", data={"text": "SECRET-FOCUS-9b1"}, actions=[{"id": "undo", "label": "Undo"}]),
            owner=owner,
            undo=undo,
        )
        reader, writer = await _stage(path)
        seen = []
        task = asyncio.create_task(_answer_masks(reader, writer, seen))
        try:
            await _masked_then_shown_again(hub, path, owner, seen)
            assert await hub.action("c_focus", "undo") is None and undone == [1]  # Undo survived
        finally:
            task.cancel()
            writer.close()

    _with_stage(t)


async def _masked_then_shown_again(hub, path, owner, seen):
    await asyncio.sleep(0.1)
    async with hub.masked():
        assert seen[-1]["type"] == "mask" and seen[-1]["v"] == 1
        sent = len(seen)
        # Nothing reaches a window while masked: not a new card, not a replay.
        assert await hub.publish(card("c_during"), owner=owner) == 0
        assert await hub.publish(card("c_gone"), owner=owner, keep_undelivered=False) == 0
        late_reader, late_writer = await _stage(path)
        assert await _next(late_reader) == {"type": "ready", "v": 1}
        with pytest.raises(asyncio.TimeoutError):
            await _next(late_reader, timeout=0.2)
        late_writer.close()
        await asyncio.sleep(0.05)
        assert len(seen) == sent
        assert set(hub.cards) == {"c_rail", "c_focus", "c_during"}  # kept, not dropped
    await asyncio.sleep(0.1)
    # The capture is over: live cards come back, in order.
    assert [m["id"] for m in seen[sent:]] == ["c_rail", "c_focus", "c_during"]
    assert await hub.publish(card("c_after"), owner=owner) == 1


def test_a_stage_that_does_not_confirm_the_mask_refuses_the_capture():
    from freefall.server.stage import CaptureRefused

    async def t(hub, path):
        await hub.publish(card("c_1", data={"text": "SECRET"}), owner=Owner())
        reader, writer = await _stage(path)  # never answers "masked"
        assert (await _next(reader))["type"] == "ready"
        await asyncio.sleep(0.05)
        ran = False
        with pytest.raises(CaptureRefused):
            async with hub.masked(timeout=0.2):
                ran = True
        assert not ran and not hub.stages  # dropped: it reconnects and clears itself
        # A wrong sequence number does not count as a confirmation either.
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        await asyncio.sleep(0.05)

        async def wrong():
            while (msg := await _next(reader))["type"] != "mask":
                pass  # the replayed card first
            writer.write(json.dumps({"type": "masked", "seq": msg["seq"] + 1}).encode() + b"\n")
            await writer.drain()

        answer = asyncio.create_task(wrong())
        with pytest.raises(CaptureRefused):
            async with hub.masked(timeout=0.3):
                pass
        await answer
        writer.close()

    _with_stage(t)


def test_with_no_stage_connected_a_capture_needs_no_confirmation():
    async def t(hub, path):
        await hub.publish(card("c_1"), owner=Owner())
        async with hub.masked(timeout=0.1) as hid:
            assert hid == 0 and "c_1" in hub.cards  # kept for when a window connects

    _with_stage(t)


class _StuckWriter(_DeadWriter):
    def write(self, data):
        pass

    async def drain(self):
        await asyncio.Event().wait()  # a stage that stopped reading


@pytest.mark.parametrize("stuck", ["broadcast", "ack"])
def test_a_cancelled_capture_never_leaves_the_stage_masked(stuck):
    """Stop or the task deadline can cancel a capture while the mask is being
    sent or confirmed: the stage must not stay masked for every later card."""

    async def t(hub, path):
        owner = Owner()
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        await asyncio.sleep(0.05)
        if stuck == "broadcast":
            (only,) = hub.stages
            only.writer = _StuckWriter()

        async def capture():
            async with hub.masked(timeout=30):
                pass

        task = asyncio.create_task(capture())
        await asyncio.sleep(0.1)
        assert hub._masks == 1 and not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert hub._masks == 0
        hub.stages.clear()
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        await asyncio.sleep(0.05)
        assert await hub.publish(card("c_after"), owner=owner) == 1
        assert (await _next(reader))["id"] == "c_after"
        writer.close()

    _with_stage(t)


def test_a_new_answer_replaces_the_last_one_so_answers_never_pile_up():
    """Answers have no dismiss of their own: one answer card at a time, so a
    mask re-shows only the latest answer, not every answer since launch."""

    async def t(hub, path):
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        a, b = Owner(), Owner()
        await hub.publish(card("c_a1", kind="answer", data={"text": "14 C", "sources": []}), owner=a)
        await hub.publish(card("c_info"), owner=a)
        await hub.publish(card("c_a2", kind="answer", data={"text": "9 C", "sources": []}), owner=b)
        got = [await _next(reader) for _ in range(4)]
        assert [(m["type"], m["id"]) for m in got] == [
            ("card", "c_a1"),
            ("card", "c_info"),
            ("dismiss", "c_a1"),
            ("card", "c_a2"),
        ]
        assert set(hub.cards) == {"c_info", "c_a2"}
        writer.close()

    _with_stage(t)


@pytest.mark.parametrize("variant", [["now_playing"], {"a": 1}, 7, None])
def test_an_info_card_with_an_odd_variant_is_published_not_dropped(variant):
    async def t(hub, path):
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        owner = Owner()
        await hub.publish(card("c_one", data={"text": "x", "variant": variant}), owner=owner)
        await hub.publish(card("c_two", data={"text": "y", "variant": variant}), owner=owner)
        got = [await _next(reader) for _ in range(2)]
        assert [(m["type"], m["id"]) for m in got] == [("card", "c_one"), ("card", "c_two")]
        assert set(hub.cards) == {"c_one", "c_two"}
        writer.close()

    _with_stage(t)


def test_a_card_whose_data_is_not_an_object_never_breaks_publishing():
    from freefall.server.stage import _single_key

    assert _single_key({"kind": "info", "data": ["now_playing"]}) is None
    assert _single_key({"kind": "info", "data": {"variant": ["now_playing"]}}) is None
    assert _single_key({"kind": "info", "data": {"variant": "now_playing"}}) == ("info", "now_playing")


def test_a_new_request_starts_on_an_empty_stage():
    """Sergio, 17 Dec: the stage shows only what he just asked for. Earlier
    cards (and their Undo) come down when his next request starts, nothing of
    them replays to a window that connects later, and later updates to an
    old card (a say, a late cover) cannot bring it back."""
    from types import SimpleNamespace

    from freefall.server.session import Session

    async def run():
        hub = StageHub(TOKEN)
        owner, undone = Owner(), []
        await hub.publish(card("c_weather"), owner=owner)
        await hub.publish(
            card("c_vol", kind="system", actions=[{"id": "undo", "label": "Undo"}]), owner=owner, undo=undo_job(undone)
        )
        ran = []

        async def work():
            ran.append(dict(hub.cards))
            return "done"

        fake = SimpleNamespace(stage=hub)
        fake._clear_stage = lambda user=True: Session._clear_stage(fake, user)
        assert await Session._fresh_stage(fake, True, work) == "done"
        assert ran == [{}] and hub.cards == {}
        assert hub.was_closed("c_weather") and hub.was_closed("c_vol")
        assert await hub.publish(card("c_weather"), owner=owner, replace_only=True) == 0
        assert await hub.action("c_vol", "undo") == "unknown_card" and undone == []

        # A task the user did not start (MCP, Live delegation) leaves the stage alone.
        await hub.publish(card("c_keep"), owner=owner)
        assert await Session._fresh_stage(fake, False, work) == "done"
        assert "c_keep" in hub.cards

    asyncio.run(run())


def test_shown_is_heard_only_for_the_card_that_is_up_and_its_own_ack():
    """A window says it painted a card that asked (data.ack). An answer for
    another ack, another card or a card already replaced counts for nothing."""

    async def t(hub, path):
        owner = Owner()
        reader, writer = await _stage(path)
        assert (await _next(reader))["type"] == "ready"
        await asyncio.sleep(0.05)

        async def say(cid, ack):
            writer.write(json.dumps({"type": "shown", "card": cid, "ack": ack}).encode() + b"\n")
            await writer.drain()
            await asyncio.sleep(0.05)

        seen = hub.expect_shown("c_1", "a1")
        assert await hub.publish(card(data={"text": "x", "ack": "a1"}), owner=owner) == 1
        assert (await _next(reader))["data"]["ack"] == "a1"
        assert not seen.done()  # written to the socket is not painted
        await say("c_1", "zz")
        await say("c_2", "a1")
        writer.write(b'{"type":"shown","card":"c_1","ack":"a1","more":1}\n')
        await say("c_1", 7)
        assert not seen.done()
        await say("c_1", "a1")
        assert seen.done() and seen.result() is True

        late = hub.expect_shown("c_1", "a2")
        await hub.publish(card(data={"text": "x", "ack": "a2"}), owner=owner)
        await hub.publish(card(data={"text": "y"}), owner=owner)  # replaced before the window answered
        await say("c_1", "a2")
        assert late.result() is False
        await asyncio.sleep(0)
        assert hub._shown == {}
        with pytest.raises(ValueError):
            hub.expect_shown("c 1", "a1")

    _with_stage(t)


async def _notice_fence(reader, writer, ack=None):
    """Wait for the same socket to process any queued shown line."""
    if ack:
        writer.write(json.dumps({"type": "shown", "card": "c_1", "ack": ack}).encode() + b"\n")
    writer.write(b'{"type":"card_action","card":"absent","action":"dismiss"}\n')
    await writer.drain()
    assert (await _next(reader))["type"] == "rejected"


@pytest.mark.parametrize("kind", ["camera", "tryon"])
def test_only_a_recipient_of_the_live_notice_can_confirm(kind):
    async def run(hub, path):
        first = await _stage(path)
        await _next(first[0])
        await _notice_fence(*first)
        late = None
        try:
            seen = hub.expect_shown("c_1", "first")
            notice = card(kind=kind, private=True, data={"text": "test", "ack": "first"})
            assert await hub.publish(notice, owner=Owner()) == 1
            assert (await _next(first[0]))["data"]["ack"] == "first"
            late = await _stage(path)
            await _next(late[0])
            replay = await _next(late[0])
            await _notice_fence(*late, "first")
            assert not seen.done()
            assert replay["data"] == {"text": "test"}
            await _notice_fence(*first, "first")
            assert seen.result() is True
            assert await hub.take_shown("c_1", seen, asyncio.get_running_loop().time() + 2)
            assert not await hub.take_shown("c_1", seen, asyncio.get_running_loop().time() + 2)
        finally:
            first[1].close()
            if late:
                late[1].close()

    _with_stage(run)


@pytest.mark.parametrize("phase", ["during", "after", "confirmed"])
def test_mask_retires_even_a_buffered_notice_confirmation(phase):
    async def run(hub, path):
        reader, writer = await _stage(path)
        await _next(reader)
        await _notice_fence(reader, writer)
        seen = hub.expect_shown("c_1", "first")
        await hub.publish(card(kind="camera", private=True, data={"ack": "first"}), owner=Owner())
        await _next(reader)
        if phase == "confirmed":
            await _notice_fence(reader, writer, "first")
            assert seen.result() is True

        async def hide():
            mask = await _next(reader)
            assert mask["type"] == "mask"
            if phase == "during":
                await _notice_fence(reader, writer, "first")
            writer.write(json.dumps({"type": "masked", "seq": mask["seq"]}).encode() + b"\n")
            await writer.drain()

        hidden = asyncio.create_task(hide())
        async with hub.masked():
            await hidden
        replay = await _next(reader)
        await _notice_fence(reader, writer, "first")
        writer.close()
        if phase == "confirmed":
            assert not await hub.take_shown("c_1", seen, asyncio.get_running_loop().time() + 2)
        else:
            assert not seen.done()
            seen.cancel()
        assert "ack" not in replay["data"]

    _with_stage(run)


@pytest.mark.parametrize("case", ["expired", "replaced", "repeat_ack", "cancelled"])
def test_notice_belongs_to_one_publication_and_deadline(case):
    async def run(hub, path):
        reader, writer = await _stage(path)
        try:
            await _next(reader)
            await _notice_fence(reader, writer)
            owner = Owner()
            seen = hub.expect_shown("c_1", "first")
            made = card(kind="tryon", private=True, data={"ack": "first"})
            await hub.publish(made, owner=owner)
            await _next(reader)
            assert await hub.refresh(made) == 0
            if case == "cancelled":
                seen.cancel()
            if case == "repeat_ack":
                await hub.publish(made, owner=owner)
                await _next(reader)
            await _notice_fence(reader, writer, "first")
            if case == "repeat_ack":
                assert seen.result() is False
            elif case == "cancelled":
                assert seen.cancelled()
            else:
                assert seen.result() is True
            if case == "replaced":
                await hub.publish(card(), owner=owner)
                await _next(reader)
            deadline = asyncio.get_running_loop().time() + (0 if case == "expired" else 2)
            assert not await hub.take_shown("c_1", seen, deadline)
            if case in ("replaced", "repeat_ack"):
                await hub.dismiss("c_1", notice=seen)
                assert "c_1" in hub.cards
            else:
                assert "c_1" not in hub.cards
        finally:
            writer.close()

    _with_stage(run)


@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("confirmed", [False, True])
def test_new_notice_on_the_same_id_owns_the_next_reply(kind, confirmed):
    async def run(hub, path):
        reader, writer = await _stage(path)
        try:
            await _next(reader)
            await _notice_fence(reader, writer)
            owner = Owner()

            async def publish(ack):
                seen = hub.expect_shown("c_1", ack)
                assert await hub.publish(card(kind=kind, private=True, data={"ack": ack}), owner=owner) == 1
                assert (await _next(reader))["data"]["ack"] == ack
                return seen

            first = await publish("first")
            if confirmed:
                await _notice_fence(reader, writer, "first")
                assert first.result()
            second = await publish("second")
            assert first.done() and first.result() is confirmed
            await _notice_fence(reader, writer, "first")
            assert not second.done()
            deadline = asyncio.get_running_loop().time() + 2
            assert not await hub.take_shown("c_1", first, deadline)
            assert not await hub.dismiss("c_1", notice=first)
            await _notice_fence(reader, writer, "second")
            assert second.result() and await hub.take_shown("c_1", second, deadline)
            assert not await hub.take_shown("c_1", second, deadline)
        finally:
            writer.close()

    _with_stage(run)


@pytest.mark.parametrize("kind", ["camera", "tryon"])
@pytest.mark.parametrize("when", ["waiting", "timeout"])
def test_superseded_request_never_posts_a_late_refusal(monkeypatch, kind, when):
    """A newer request clears the stage either before the paint reply or
    just as the expired request tries to dismiss its own notice."""
    import test_studio_session
    import test_tryon_session
    from freefall.server import session

    monkeypatch.setattr(session, "CAMERA_SHOWN_S", 0.2)
    monkeypatch.setattr(session, "TRYON_SHOWN_S", 0.2)
    publish, dismiss = StageHub.publish, StageHub.dismiss

    async def newer_request(hub):
        await hub.clear()
        await publish(hub, card("new", kind="answer"), owner=Owner())

    async def after_publish(hub, message, **kwargs):
        delivered = await publish(hub, message, **kwargs)
        if when == "waiting" and message["kind"] == kind:
            await newer_request(hub)
        return delivered

    async def before_dismiss(hub, cid, *, notice=None):
        if when == "timeout" and notice is not None:
            await newer_request(hub)
        return await dismiss(hub, cid, notice=notice)

    async def photos(*args, **kwargs):
        pytest.fail("camera started after the request was superseded")

    monkeypatch.setattr(StageHub, "publish", after_publish)
    monkeypatch.setattr(StageHub, "dismiss", before_dismiss)
    if kind == "camera":
        events, lines = test_studio_session._run(monkeypatch, photos, reveal=False)
        cards = [line for line in lines if line["type"] == "card"]
    else:
        events, cards, using = test_tryon_session._run(monkeypatch, "try it on", silent=True)
        assert using.got is None
    assert [c["kind"] for c in cards] == [kind, "answer"]
    assert not any(e["type"] == "error" for e in events)
    assert events[-1]["data"]["state"] == "done"


@pytest.mark.parametrize("case", ["missing", "error", "truthy", "expired", "during", "replaced"])
def test_required_notice_check_fails_closed(monkeypatch, case):
    async def run(hub, path):
        reader, writer = await _stage(path)
        try:
            await _next(reader)
            await _notice_fence(reader, writer)
            owner = Owner()
            seen = hub.expect_shown("c_1", "first")
            await hub.publish(card(kind="camera", data={"ack": "first"}), owner=owner)
            await _next(reader)
            await _notice_fence(reader, writer, "first")
            assert seen.result()
            calls = []

            def check():
                calls.append(1)
                if case == "error":
                    raise OSError
                if case == "during":
                    # Expire exactly while the final read is in progress.
                    loop = asyncio.get_running_loop()
                    now = loop.time
                    monkeypatch.setattr(loop, "time", lambda: now() + 3)
                return 1 if case == "truthy" else True

            if case != "missing":
                assert hub.bind_notice_check("c_1", seen, check)
            if case == "replaced":
                await hub.publish(card(), owner=owner)
                assert not hub.bind_notice_check("c_1", seen, check)
            deadline = asyncio.get_running_loop().time() + (0 if case == "expired" else 2)
            assert not await hub.take_shown("c_1", seen, deadline)
            assert not await hub.take_shown("c_1", seen, deadline + 2)
            assert calls == ([1] if case in ("error", "truthy", "during") else [])
            assert ("c_1" in hub.cards) is (case == "replaced")
        finally:
            writer.close()

    _with_stage(run, require_notice_check=True)


@pytest.mark.parametrize("kind", ["camera", "tryon"])
def test_paint_alone_cannot_start_a_job_when_the_launcher_requires_evidence(monkeypatch, kind):
    from functools import partial

    import test_studio_session
    import test_tryon_session
    from freefall.server import stage
    from freefall.studio.camera import CameraError

    opened = []

    async def photos(*args, **kwargs):
        opened.append(True)
        raise CameraError("unexpected capture")

    monkeypatch.setattr(stage, "StageHub", partial(StageHub, require_notice_check=True))
    if kind == "camera":
        events, lines = test_studio_session._run(monkeypatch, photos)
        assert not opened
        cards = [line for line in lines if line["type"] == "card"]
    else:
        events, cards, using = test_tryon_session._run(monkeypatch, "try it on")
        assert using.got is None
    assert [c["kind"] for c in cards] == [kind]
    assert events[-1]["data"]["state"] == "done"
