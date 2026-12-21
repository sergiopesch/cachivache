"""Per-run bridge from the streaming planner to an acknowledging client."""

import base64
import time
import uuid
from io import BytesIO

from PIL import Image
from .. import draw, instant
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import Brain
from ..clock import ActionTiming
from ..commands import (
    COORD_VERBS,
    ELEMENT_REF_VERBS,
    GUIDE_VERBS,
    MAX_DEVICE_CHARS,
    MUTATING,
    SYSTEM_VERBS,
    Command,
    describe_command,
    parse_line,
)
from ..elements import _clean_text
from ..safety.gate import MODIFIER_KEYS, SafetyGate
from ..types import Frame
from .timing import timed_turn


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


CLIPBOARD_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."


def crop_png(frame, a):
    """`copy X Y W H`: that region of `frame` as a base64 PNG with its size,
    clipped to the frame, or None when nothing of it is inside."""
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (max(0, a["x"]), max(0, a["y"]), min(img.width, a["x"] + a["w"]), min(img.height, a["y"] + a["h"]))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        crop = img.crop(box).convert("RGB")
        buf = BytesIO()
        crop.save(buf, "PNG")
    except Exception:
        return None
    return dict(png=base64.b64encode(buf.getvalue()).decode("ascii"), width=crop.width, height=crop.height)


def stale(cmd, frame, latest, now):
    if cmd.verb in ELEMENT_REF_VERBS:
        return False  # the client re-reads the element itself before acting
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


class WireGate(SafetyGate):
    turn_timing = None

    def user_request(self):
        # Only a task the user started in the app speaks for the user: an
        # MCP run_task (origin "model") cannot authorize a Wi-Fi change.
        return self.s.current is not None and self.s.current in self.s.user_tasks

    async def assess(self, *args, **kwargs):
        timing = self.turn_timing
        if timing is None:
            return await super().assess(*args, **kwargs)
        started = time.monotonic()
        verdict = await super().assess(*args, **kwargs)
        timing.decisions += 1
        timing.decision_s += time.monotonic() - started
        return verdict

    async def risk(self, cmd, frame, context, under="", targets=()):
        """A hosted risk check sees the screen: the stage cards are hidden
        first, as for a planner capture, and only a frame grabbed after that
        goes out. Inside a planner run the stage is already masked; a direct
        line (an instant command, MCP act) masks it here. When no clean frame
        can be had there is no score, so the gate asks."""
        s = self.s
        if frame is None or self.decider is None or getattr(self.decider, "name", "") == "local":
            return await super().risk(cmd, frame, context, under, targets)
        view = getattr(s, "stage", None) or getattr(s, "stage_view", None)
        if view is None or not view.enabled:
            return await super().risk(cmd, frame, context, under, targets)
        from .stage import CaptureRefused

        try:
            if s.capture_after is not None:
                clean = frame if s.frame_allowed(frame) else s.newest_allowed()
                if clean is None:
                    raise CaptureRefused("no frame taken after the cards were hidden", "frame")
                return await super().risk(cmd, clean, context, under, targets)
            async with s._stage_masked():
                await s.fresh()
                clean = s.newest_allowed()
                if clean is None:
                    raise CaptureRefused("no frame taken after the cards were hidden", "frame")
                return await super().risk(cmd, clean, context, under, targets)
        except CaptureRefused as exc:
            return None, 0.0, f"{getattr(self.decider, 'name', 'decider')} (no screen without stage cards: {exc})"

    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
            platform=getattr(session, "platform", None),
            fast_path=cfg.risk_fast_path,
        )

        self.held = session.held

    def reported_held(self) -> set[str]:
        """Keys the client says are down (client.state `held`), named as the
        gate names them (mouse_left is the mouse). A report the gate cannot
        read counts as every modifier held."""
        names = self.s.state.get("held") or []
        if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
            return set(MODIFIER_KEYS)
        return {"mouse" if k.startswith("mouse") else k for k in names}

    # The gate's own held set holds only keys it approved; the client
    # reports what is really down. After a desync (a reconnect with cmd
    # still down, the set cleared on Paused or Listening) either can miss a
    # key, so a key either one holds counts: `press delete` under a reported
    # cmd asks like `press cmd+delete`.
    def held_keys(self, held=()):
        return super().held_keys(set(held) | self.reported_held())

    def mouse_held(self, held=()):
        return super().mouse_held(set(held) | self.reported_held())

    async def ask(self, cmd, verdict):
        s = self.s
        key = uuid.uuid4().hex
        await s.label("Waiting for you")
        # A floor on the target names what the line lands on: `press space
        # (button "Delete selected")`, `press #2 (button "OK" in dialog ...)`.
        target = (
            verdict.reason.removeprefix("target is ")
            if verdict.reason.startswith("target is ")
            else (verdict.reason if verdict.reason.startswith("the focused element") else "")
        )
        what = f"{cmd.raw} ({target})" if target else describe_command(cmd)
        approved = await s.request(
            key,
            "confirm.request",
            60,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=what + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=60,
        )
        await s.label("Working")
        return approved is True

    async def finalize(self, cmd, v):
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        return await super().finalize(cmd, v)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = (
        "The Demo model is scripted and runs in dry-run only. "
        "Switch to Dry-run, or pick a real model for Background or Drive."
    )

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


def volume_change(observed: dict):
    """(before, after) from a volume line's observed result, each
    {"percent": int, "muted": bool}, or None when either is missing or odd."""

    def level(v):
        if not isinstance(v, dict):
            return None
        p, m = v.get("percent"), v.get("muted")
        if isinstance(p, bool) or not isinstance(p, int) or not 0 <= p <= 150 or not isinstance(m, bool):
            return None
        return {"percent": p, "muted": m}

    before, after = level(observed.get("before")), level(observed.get("after"))
    return (before, after) if before and after else None


def now_playing(observed) -> dict | None:
    """The track from a `media now` result: {"status", "title", "artists",
    "album", "art_url", "url"}, {} when nothing is playing, or None when the
    client sent nothing usable (then no card)."""
    if not isinstance(observed, dict) or "now" not in observed:
        return None
    now = observed["now"]
    if now is None:
        return {}
    if not isinstance(now, dict):
        return None

    def text(k, n):
        v = now.get(k)
        return " ".join(v.split())[:n] if isinstance(v, str) else ""

    def https(k):
        v = now.get(k)
        return v if isinstance(v, str) and v.startswith("https://") and len(v) <= 2000 and v.isprintable() else ""

    artists = now.get("artists")
    artists = (
        [" ".join(a.split())[:100] for a in artists if isinstance(a, str) and a.strip()][:8]
        if isinstance(artists, list)
        else []
    )
    title = text("title", 200)
    if not title:
        return {}
    status = text("status", 20)
    return {
        "status": status if status in ("Playing", "Paused", "Stopped") else "",
        "title": title,
        "artists": artists,
        "album": text("album", 200),
        "art_url": https("art_url"),
        "url": https("url"),
    }


def _name(v) -> str | None:
    """A device name an Undo line can carry back (the line parser's limits)."""
    return v if isinstance(v, str) and v.strip() and len(v) <= MAX_DEVICE_CHARS and v.isprintable() else None


def bluetooth_change(op: str, observed) -> tuple[str, str] | None:
    """(op, device alias) when the client says it made exactly this change
    (via "bluez-<op>") and named the device; else None (no card, no Undo)."""
    if not isinstance(observed, dict) or observed.get("via") != f"bluez-{op}":
        return None
    device = _name(observed.get("device"))
    return (op, device) if device else None


# What a client's `via` says about a quit or minimise it ran. Seen: the app
# exited, or its windows read back as minimised (or it had none shown).
# Unseen: the request went, and the result did not show within the client's
# short look. Any other value (an older client, dry run) proves nothing.
SEEN = frozenset({"sigterm-exited", "mpris-quit-exited", "x11-iconify-seen", "already-minimised"})
# A command the client never answered: sent, outcome unknown (never replayed).
NO_ACK = "no acknowledgement"
ACK_TIMEOUT_S = 30
# The client answered that the line did not run, and gave no reason.
NOT_DONE = "not_done"
# "unknown": the client looked but could not read the result (#993 review).
UNSEEN = frozenset({"sigterm-open", "mpris-quit-open", "x11-iconify-unseen", "x11-iconify-unknown"})


def unseen_outcomes(outcomes) -> list[tuple[str, str, str]]:
    """(verb, app, via) of each quit or minimise whose result the client
    looked for and did not see. These must never be reported as done."""
    return [(verb, app, via) for verb, app, via in outcomes or () if via in UNSEEN]


def output_change(observed: dict) -> tuple[str, str] | None:
    """(from, to) output names of a switch that happened, else None."""
    if observed.get("via") != "wpctl":
        return None
    a, b = _name(observed.get("from")), _name(observed.get("to"))
    return (a, b) if a and b and a != b else None


class WireSink(Executor):
    turn_timing = None

    volume_change = None  # (before, after) levels of the last volume line, when the client knew them
    now_playing = None  # what `media now` read: a track dict, or {} for nothing playing
    bluetooth_change = None  # (op, device alias) of the last bluetooth line that changed a device
    output_change = None  # (from, to) output names of the last `volume output` switch
    # (verb, app, via) of each quit or minimise the client ran: its `via`
    # says whether the client saw the result (the app exited, the windows
    # went) or only sent the request (NVIDIA's evidence-gated completion).
    app_outcomes: list | None = None
    exact = False  # a card's Undo: devices and outputs are named exactly (system.exact)

    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.app_only = False
        # Set only for an instant line whose address is on the brain's own
        # list (instant.site_url): a model never picks a web address.
        self.web_ok = False
        # The one address the brain itself built for this run (a bare
        # https host for a site the decision step named), or None.
        self.web_url = None
        # With the brain's own `open "Browser"` line for a request that
        # named that browser: the one address of the brain's it shows there.
        self.address = None
        # True only while the brain runs its own `quit` line for a request
        # that named the app: a model never quits one.
        self.quit_ok = False
        # The same for the brain's own `minimise` line.
        self.minimise_ok = False
        self.no_opens = False  # set per plan: the full-screen Linux session, where the planner opens nothing
        self.clipboard_said = False

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if self.scripted and cmd.verb in SYSTEM_VERBS and s.mode != "dry-run":
            # The fixture exception covers one app; these act outside it.
            return ExecResult(cmd, error="dry_run_only")
        if cmd.verb == "media" and "media.mpris" not in s.capabilities:
            # Only full-screen Linux clients that say they drive music get it.
            return ExecResult(cmd, error="bad_command: this client cannot control music")
        if cmd.verb == "media" and cmd.args.get("op") == "now" and "media.now" not in s.capabilities:
            return ExecResult(cmd, error="bad_command: this client cannot say what is playing")
        if cmd.verb == "open" and "://" in cmd.args.get("text", ""):
            address = cmd.args["text"]
            ours = instant.is_site(address) or address == getattr(self, "web_url", None)
            if not (self.web_ok and "open.url" in s.capabilities and ours):
                return ExecResult(cmd, error="bad_command: open takes an app or folder name, not an address")
        if cmd.verb == "open" and self.address is not None and "open.url_in_app" not in s.capabilities:
            return ExecResult(cmd, error="bad_command: this client cannot open an address in a named browser")
        if cmd.verb == "open" and self.no_opens:
            return ExecResult(cmd, error="bad_command: the planner opens nothing in this session")
        if cmd.verb == "quit" and not (self.quit_ok and "quit.app" in s.capabilities):
            return ExecResult(cmd, error="bad_command: only a spoken request that names the app quits it")
        if cmd.verb == "minimise" and not (self.minimise_ok and "minimise.app" in s.capabilities):
            return ExecResult(cmd, error="bad_command: only a spoken request that names the app minimises it")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb in ("task", "note"):
            await s.publish_tasks()
        if s.local:
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200)
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if cmd.verb == "open" and self.app_only:
            item["app_only"] = True
        if cmd.verb == "open" and self.address is not None:
            item["address"] = self.address
        if self.exact and (cmd.verb == "bluetooth" or cmd.verb == "volume" and cmd.args.get("op") == "output"):
            item["exact"] = True
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.verb == "copy":
            # The picture is cut from the frame the model looked at, so it is
            # exactly what it asked for and nothing the client did not send.
            image = crop_png(frame, cmd.args)
            if image is None:
                return ExecResult(cmd, error="bad_command: nothing to copy in that region")
            item["image"] = image
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
        decided = s.clock.now()
        await s.label("Working")
        timing = self.turn_timing
        if timing is not None:
            started = time.monotonic()
        if cmd.verb in ("wifi", "bluetooth", "volume", "media") and cmd.args.get("op") != "now":
            s.track_undo(s.cmd_id)
        reply = await s.request(s.cmd_id, "computer.commands", ACK_TIMEOUT_S, cmds=[item])
        if timing is not None and reply is not None:
            timing.acks += 1
            timing.ack_s += time.monotonic() - started
        if reply is None:
            return ExecResult(cmd, error=NO_ACK)  # no reply at all: outcome unknown
        if reply.get("ok") is not True:
            return ExecResult(cmd, error=reply.get("error") or NOT_DONE)
        if cmd.verb in MUTATING:
            acked = s.clock.now()
            s.acted.append((acked, cmd.verb, cmd.raw))
            s.action_times.append(
                dict(
                    line=cmd.raw,
                    frame_t=frame.t,
                    decided_t=decided,
                    posted_t=client_to_session(reply.get("at"), s.ring.newest()),
                    acked_t=acked,
                )
            )
        if cmd.verb == "copy" and s.mode != "dry-run" and not self.clipboard_said:
            # The picture replaced whatever the user had copied: say so, once per task.
            self.clipboard_said = True
            await s.emit("say", text=CLIPBOARD_NOTICE)
        if cmd.verb == "volume":
            observed = reply.get("observed")
            observed = observed if isinstance(observed, dict) else {}
            if cmd.args.get("op") == "output":
                # Level Undo targets the default output: once it changed, an
                # older volume card would set the new output's level instead.
                await s.drop_volume_card()
                self.output_change = output_change(observed)
            else:
                # The level around the change, for the stage card's Undo.
                self.volume_change = volume_change(observed)
        if cmd.verb == "media" and cmd.args.get("op") == "now":
            self.now_playing = now_playing(reply.get("observed"))
        if cmd.verb in ("quit", "minimise"):
            observed = reply.get("observed")
            via = observed.get("via") if isinstance(observed, dict) else None
            self.app_outcomes = [*(self.app_outcomes or []), (cmd.verb, cmd.args["text"], via)]
        if cmd.verb == "bluetooth":
            # Only a call that changed the device, named by the client as the
            # exact device it changed (never the user's "headphones", which
            # could pick another headset by the time Undo runs).
            self.bluetooth_change = bluetooth_change(cmd.args["op"], reply.get("observed"))
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        return ExecResult(cmd, posted_t=s.clock.now(), acked=True)


# Client refusals the planner can work around. Nothing was posted for any of
# them, so another turn is safe. A safety denial, a failed post or anything
# unknown still stops the task, and so does every refusal in Drive mode, where
# the real pointer and keyboard are in play.
RECOVERY_HINTS = {
    "no_target_app": 'no app is receiving input yet. Write open "App name" for the app you need, or click '
    "inside one of its windows first; system-wide shortcuts (Spotlight, the Activities search) do not work here.",
    "open_not_found": "no app or folder has that name on this computer. Use the exact app name, or do the job "
    "in an app that is already open.",
    "off_target_app": "this session is limited to one app, so another app or a folder cannot be opened. Do the "
    "task inside the shared app, or tell the user with say what you need them to share.",
    "element_disabled": "that element is disabled right now. Look at the screenshot for what must happen first.",
    "off_target_element": "that element is not in the app you are working in. Use the elements listed this turn.",
}
MAX_RECOVERIES = 2  # refusals in a row before the task stops
FOCUS_REPORT_LAG_S = 1.2  # a client.state this long after a focus move reflects it


def _cmd_serial(cmd_id) -> int:
    """c_000000000012 -> 12; 0 for anything else (no command run yet)."""
    if isinstance(cmd_id, str) and cmd_id.startswith("c_") and cmd_id[2:].isdigit() and len(cmd_id) <= 24:
        return int(cmd_id[2:])
    return 0


def recoverable(error, mode):
    """The planner hint for a client refusal it may recover from, else None."""
    if not isinstance(error, str) or mode not in ("background", "dry-run"):
        return None
    return RECOVERY_HINTS.get(error.split(":")[0].strip())


def client_to_session(at, frame):
    """A client-clock time on the session clock, offset by the newest frame
    (its client timestamp vs when it reached the brain; on loopback the
    upload time, a few ms, is the error). None without both."""
    client_ts = frame.meta.get("client_ts") if frame is not None else None
    if not isinstance(at, (int, float)) or not isinstance(client_ts, (int, float)):
        return None
    return at + (frame.t - client_ts)


class SessionBrain(Brain):
    stt_ms = None
    _recoveries = 0
    stops_on_refused_line = False  # _dispatch below stops or recovers on each line

    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    def notes_app(self):
        """The target app when the session has one (input goes only there),
        else the app the client reports in front."""
        return self.executor.s.target_app or self.frontmost_app()

    def _note_focus_moved(self):
        # Kept on the session, not this brain: each task (and each Insert)
        # gets a new brain, and the client's report may predate any of them.
        super()._note_focus_moved()
        s = self.executor.s
        s.focus_moved_t = self._focus_moved_t
        s.focus_moved_serial = s.serial

    def client_focus(self):
        """The focused element of the target app (the frontmost app without
        one) from the client's last client.state `ax_focus`: {role, title,
        context?}, where context is the title and text of the dialog around
        it. Untrusted app text, read only by the safety gate.

        None when the report may predate the last line that moved focus.
        `after_cmd` names the last command the client had run when it started
        reading focus; a focus-moving line with a later id makes the report
        stale however recently it arrived (a slow read reports old focus).
        A report without `after_cmd` counts only before any line moved focus.
        Also, a report counts only once it arrived FOCUS_REPORT_LAG_S after
        that line ran."""
        s = self.executor.s
        if getattr(s, "state_t", 0.0) < getattr(s, "focus_moved_t", 0.0) + FOCUS_REPORT_LAG_S:
            return None
        f = s.state.get("ax_focus")
        if not isinstance(f, dict):
            return None
        after = _cmd_serial(f.get("after_cmd"))
        if after < getattr(s, "focus_moved_serial", 0) or after > s.serial:
            # Older than the last focus move, or naming a command this
            # session never sent (c_999999999999): not a report to trust.
            return None
        role, title, context = (_clean_text(f.get(k)) for k in ("role", "title", "context"))
        if not role:
            return None
        el = {"role": role[:64]}
        if title:
            el["title"] = title
        if context:
            el["dialog"] = context
        return el

    async def _dispatch(self, cmd, timing, frame, assessment=None):
        if cmd.verb == "point" or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            return await Brain._dispatch(self, cmd, timing, frame, assessment)
        s = self.executor.s
        if (self.interrupted.is_set() or self.killswitch.stopped) and not self._releasing:
            self._not_run(cmd)
            if assessment:
                assessment.cancel()
            return
        if self.refuses_draw(cmd, timing, assessment):
            return  # over a limit or not drawable on this client: no command id, the run goes on
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        await s.emit("computer.safety.started", cmd_id=s.cmd_id)
        await super()._dispatch(cmd, timing, frame, assessment)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        error = timing.extra.get("error")
        if error and cmd.verb in draw.ALL_DRAW_VERBS:
            # A drawing the client could not show (over a password field, too
            # many on screen, drawing paused): the model gets the feedback
            # line, nothing was acted on, the run goes on.
            return
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            self.interrupt("command rejected")
            if error == "stale_target":
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (
                (hint := recoverable(error, s.mode))
                and self._recoveries < MAX_RECOVERIES
                # With no target app on Linux every click and key is refused
                # (the planner was told so up front): another turn only
                # re-opens apps (Sergio's test, 19 Dec 12:28Z).
                and not (error.startswith("no_target_app") and s.screen_unreachable())
            ):
                # The client refused the line and posted nothing: tell the
                # planner why and let it try another way on the next turn.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run ({error.split(':')[0]}): {hint}")
            else:
                self.killswitch.trigger("command failed or denied")
        elif cmd.verb in MUTATING and cmd.verb != "open":
            # Only input that reached an app shows the task is moving. An
            # `open` always works, so it cannot clear the count (18 Dec: open,
            # refused key, open, refused key… for six turns).
            self._recoveries = 0

    async def report(self, timing):
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=timing.extra["cmd_id"],
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        with timed_turn(self, turn):
            result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines, task="Direct commands", exact=False):
        """Run `lines` through the gate and the client. `task` is what the
        gate reads as the user's request: the user's own words for an
        instant command, else "Direct commands" (an MCP or Live batch, which
        asks before a Wi-Fi change)."""
        frame = self.ring.newest()
        if not lines:
            raise ValueError("need at least one command")
        if frame is None:
            # System lines (a card's Undo) act on no pixels: a client standing
            # by between requests sends no frames, and none is needed.
            if not all((line.split(maxsplit=1) or [""])[0] in SYSTEM_VERBS for line in lines):
                raise ValueError("need a frame and at least one command")
            frame = Frame(jpeg=b"", width=1, height=1, t=self.clock.now(), seq=0)
        table = self.elements.for_frame(frame.width, frame.height) if self.elements else None
        commands = [parse_line(line, width=frame.width, height=frame.height, elements=table) for line in lines]
        if any(not isinstance(c, Command) or "\n" in line or "\r" in line for c, line in zip(commands, lines)):
            raise ValueError("invalid command batch")
        self.task = task
        self.executor.exact = exact
        try:
            for i, cmd in enumerate(commands, 1):
                t = self.clock.now()
                await self._dispatch(cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame)
                last = self.timings[-1].extra
                if self.interrupted.is_set() or last["verdict"] == "deny" and not last.get("soft"):
                    break
        finally:
            # MCP act, Live act and Insert end here, and the caller then goes
            # back to Listening: never leave the mouse button down.
            await self._let_go_bounded("direct commands ended")
        return self.confirmed

    async def _release_after_stalled_move(self):
        """The move back stalled: send `release mouse` without waiting for
        its acknowledgement. The client runs lines in order, so the button
        goes up after the move, where it went down."""
        s = self.executor.s
        frame = self.ring.newest()
        if s.local or frame is None:
            return
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        item = dict(cmd_id=s.cmd_id, line="release mouse", seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        await s.emit("computer.commands", cmds=[item])
