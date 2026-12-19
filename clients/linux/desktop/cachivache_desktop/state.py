"""What Cachivache is doing, worked out from the lines its processes print.

The voice client (`freefall-linux --push-to-talk`) says what it is doing on
stderr and prints results on stdout. Those lines are the contract here; the
tests pin them against the client's own wording.
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

from . import APP_ID


class Phase(Enum):
    OFF = "off"  # nothing running
    STARTING = "starting"  # services coming up
    IDLE = "idle"  # ready, waiting for Sergio
    HEARING = "hearing"  # recording a request
    WORKING = "working"  # transcribing or acting
    PAUSED = "paused"  # microphone off by choice
    ERROR = "error"  # needs attention


# Icon per phase (symbolic, recoloured by GNOME). Names are the contract with
# the design in assets/linux/icons (issue #166).
ICON_STATE = {
    Phase.OFF: "off",
    Phase.STARTING: "off",
    Phase.IDLE: "idle",
    Phase.HEARING: "hearing",
    Phase.WORKING: "working",
    Phase.PAUSED: "muted",
    Phase.ERROR: "error",
}


def icon_name(phase: Phase, *, has_results: bool = False) -> str:
    # Some panel hosts ignore overlays. Keep the phase and dot in one glyph.
    suffix = "-results" if has_results else ""
    return f"{APP_ID}-{ICON_STATE[phase]}{suffix}-symbolic"


@dataclass
class Turn:
    """One spoken request."""

    heard: str = ""
    ok: bool | None = None  # None while it runs
    detail: str = ""
    seconds: float | None = None
    at: float = field(default_factory=time.time)
    stopped: bool = False  # Stop (key or spoken) ended it; the client still says "done"


@dataclass
class Status:
    phase: Phase = Phase.OFF
    detail: str = ""  # one line under the phase
    talk_keys: str = ""
    stop_keys: str = ""
    turns: deque[Turn] = field(default_factory=lambda: deque(maxlen=20))
    services: dict[str, str] = field(default_factory=dict)  # name -> state word
    hands_free: bool = False  # listening after a tap; each utterance is a request
    controls_available: bool = True  # false when the service configuration could not load

    @property
    def headline(self) -> str:
        return {
            Phase.OFF: "Not running",
            Phase.STARTING: "Starting…",
            Phase.IDLE: "Ready",
            Phase.HEARING: "Listening…",
            Phase.WORKING: "Working…",
            Phase.PAUSED: "Paused",
            Phase.ERROR: "Needs attention",
        }[self.phase]

    @property
    def hint(self) -> str:
        if self.phase == Phase.IDLE and self.talk_keys:
            return f"Hold {self.talk_keys} to talk · tap for hands-free"
        if self.phase == Phase.HEARING and self.hands_free and self.talk_keys:
            return f"Just speak · press {self.talk_keys} again to stop"
        if self.phase == Phase.HEARING and self.talk_keys:
            return "Let go to send"
        if self.phase == Phase.PAUSED:
            return "The microphone is off"
        return self.detail

    @property
    def services_running(self) -> bool:
        return any(v in ("starting", "running", "external") for v in self.services.values())

    def last_turn(self) -> Turn | None:
        return self.turns[-1] if self.turns else None


_READY = re.compile(r"^Ready\. Hold (?P<talk>.+?)(?:,| to talk again)")
_STOP_KEYS = re.compile(r"let go\. (?P<stop>.+?) stops everything")
_DONE = re.compile(r"^✓ done \((?P<s>[0-9.]+) s\)")


def pretty_keys(label: str) -> str:
    """GNOME's portal label ("Press <Super>t") as people write it ("Super+T")."""
    label = label.strip()
    if label.startswith("Press "):
        label = label[len("Press ") :]
    mods = re.findall(r"<([^<>]+)>", label)
    key = re.sub(r"<[^<>]+>", "", label).strip()
    if not mods:
        return label
    key = key.upper() if len(key) == 1 else key
    return "+".join([*mods, key])


def apply_client_line(status: Status, stream: str, line: str) -> bool:
    """Update `status` from one line of the voice client. True if it changed."""
    line = line.strip()
    if not line:
        return False
    if stream == "stderr":
        m = _READY.match(line)
        if m:
            status.talk_keys = pretty_keys(m["talk"])
            s = _STOP_KEYS.search(line)
            if s:
                status.stop_keys = pretty_keys(s["stop"])
            status.phase, status.detail, status.hands_free = Phase.IDLE, "", False
            return True
        if line.startswith("Listening… hands-free"):
            # Not a request yet: the tap that started it said nothing, and
            # each utterance opens its own turn when it is heard.
            _drop_open_turn(status)
            status.phase, status.detail, status.hands_free = Phase.HEARING, "", True
            return True
        if line.startswith("Listening…") or line.startswith("Listening..."):
            status.phase, status.detail, status.hands_free = Phase.HEARING, "", False
            status.turns.append(Turn())
            return True
        if line.startswith("Stopped listening."):
            _drop_open_turn(status)
            status.phase, status.detail, status.hands_free = Phase.IDLE, "", False
            return True
        if line.startswith("(ignored: not a request)"):
            # Hands-free heard talk that was not for it: no turn, no error.
            t = status.last_turn()
            if t is not None and t.ok is None:
                status.turns.pop()
            return True
        if line.startswith("Stopped."):
            _finish(status, ok=False, detail="Stopped, nothing was sent")
            status.phase = Phase.IDLE
            return True
        if line.startswith("(too short"):
            _drop_open_turn(status)
            status.phase, status.detail = Phase.IDLE, "Too short: hold the key while you speak"
            return True
        m = _DONE.match(line)
        if m:
            t = status.last_turn()
            if t is not None and t.ok is None and t.stopped:
                _finish(status, ok=False, detail="Stopped", seconds=float(m["s"]))
            else:
                _finish(status, ok=True, seconds=float(m["s"]))
            status.phase, status.detail = Phase.IDLE, ""
            return True
        if line.startswith("✗"):
            detail = line.lstrip("✗ ").strip()
            if "stopped listening" in detail:
                _drop_open_turn(status)  # the microphone went away, no request
            else:
                _finish(status, ok=False, detail=detail)
            # Hands-free resumes with its own line if it is still on.
            status.phase, status.detail, status.hands_free = Phase.IDLE, detail, False
            return True
        return False
    # stdout: the request's own output
    if line.startswith("heard: "):
        turn = _open_turn(status)
        turn.heard = line[len("heard: ") :].strip()
        status.phase = Phase.WORKING
        return True
    if line.startswith("stopped:"):
        _open_turn(status).stopped = True
        return True
    if status.phase == Phase.HEARING:
        status.phase = Phase.WORKING
        return True
    return False


def _open_turn(status: Status) -> Turn:
    t = status.last_turn()
    if t is None or t.ok is not None:
        t = Turn()
        status.turns.append(t)
    return t


def _drop_open_turn(status: Status) -> None:
    t = status.last_turn()
    if t is not None and t.ok is None and not t.heard:
        status.turns.pop()


def _finish(status: Status, ok: bool, detail: str = "", seconds: float | None = None) -> None:
    t = status.last_turn()
    if t is None or t.ok is not None:
        if ok or detail:
            t = Turn()
            status.turns.append(t)
        else:
            return
    t.ok, t.detail, t.seconds = ok, detail, seconds


# Status lines the client prints that never carry what was said. They are
# logged as they are; every other line has its quoted text and anything after
# "heard" taken out (ADR 0003: no transcripts kept).
SAFE_PREFIXES = (
    "Ready. Hold ",
    "Listening…",
    "Listening...",
    "Stopped. Nothing was sent.",
    "(too short",
    "✓ done (",
    "Got it.",
    "exited with code ",
)
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”|«[^»]*»')
_HEARD = re.compile(r"(?i)\bheard\b\s*:?\s*")


def _words(text: str) -> str:
    return f"<{len(text.split())} words, not kept>"


class Redactor:
    """Takes transcripts out of one stream's lines, across line breaks.

    After "heard" or an opening quote, every following line is treated as
    more of what was said until the quote closes or one of the client's own
    status lines (`SAFE_PREFIXES`, such as "Ready." after every request)
    comes. Nothing in free text counts as a boundary.
    """

    def __init__(self, keep_transcripts: bool = False):
        self.keep = keep_transcripts
        self.open_quote = ""  # closing mark of a quote left open on an earlier line
        self.run_on = False  # text after "heard" may continue on the next lines

    def __call__(self, line: str) -> str:
        if self.keep:
            return line
        if line.startswith(SAFE_PREFIXES):
            self.open_quote, self.run_on = "", False
            return line
        if self.open_quote:
            end = line.find(self.open_quote)
            if end < 0:
                return _words(line)
            self.open_quote = ""
            return _words(line[:end]) + line[end] + self(line[end + 1 :])
        if self.run_on:
            return _words(line)
        m = _HEARD.search(line)
        if m:
            # Everything after "heard" may be speech, quoted or not, and may
            # run on to the next lines.
            self.run_on = True
            return line[: m.end()] + _words(line[m.end() :])
        line = _QUOTED.sub(lambda q: q[0][0] + _words(q[0][1:-1]) + q[0][-1], line)
        for opening, closing in (('"', '"'), ("“", "”"), ("«", "»")):
            i = line.rfind(opening)
            if opening == closing:
                unclosed = line.count(opening) % 2 == 1
            else:
                unclosed = i >= 0 and closing not in line[i + 1 :]
            if unclosed:
                # A quote that goes on past this line: the rest is speech too.
                self.open_quote = closing
                return line[: i + 1] + _words(line[i + 1 :])
        return line


# The voice client's own status lines on stderr, matched whole. With
# transcripts off, these are the only client lines written as they are.
_KEYS = r"[\w+<> ]{1,40}"  # e.g. "Super+T" or the portal's "Press <Super>t"
_CLIENT_STATUS = [
    re.compile(p)
    for p in (
        rf"Ready\. Hold {_KEYS}, say your request, let go\. {_KEYS} stops everything\. Ctrl\+C quits\.",
        rf"Ready\. Hold {_KEYS} to talk again\.",
        rf"Listening… let go \(or press {_KEYS} again\) to send\.",
        r"Stopped\. Nothing was sent\.",
        rf"Or tap {_KEYS} once to talk hands-free\.",
        rf"Listening… hands-free, just speak\. Press {_KEYS} again to stop listening\.",
        r"Stopped listening\.",
        r"✗ the microphone stopped; stopped listening",
        r"\(ignored: not a request\)",
        r"\(too short, hold the key while you speak\)",
        r"✓ done \(\d{1,4}\.\d s\)",
        r"exited with code -?\d{1,3}",
    )
]


class ClientRedactor:
    """Strict log filter for the voice client: whole known status lines on
    stderr are kept; any other line becomes a mark and a word count, so no
    free text (which may be speech, on any line) reaches the disk."""

    def __init__(self, stream: str, keep_transcripts: bool = False):
        self.stream = stream
        self.keep = keep_transcripts

    def __call__(self, line: str) -> str:
        if self.keep:
            return line
        if self.stream == "stderr" and any(p.fullmatch(line) for p in _CLIENT_STATUS):
            return line
        mark = "✗ " if line.startswith("✗") else ""
        return f"{mark}<{len(line.split())} words, not kept>"


def redact(stream: str, line: str, keep_transcripts: bool) -> str:
    """One line on its own (see `Redactor` for text that spans lines)."""
    return Redactor(keep_transcripts)(line)


def describe_turn(t: Turn, width: int = 48) -> str:
    text = t.heard or ("…" if t.ok is None else "(nothing heard)")
    if len(text) > width:
        text = text[: width - 1] + "…"
    mark = "■" if t.stopped and t.ok is False else {None: "…", True: "✓", False: "✗"}[t.ok]
    secs = f" {t.seconds:.1f} s" if t.seconds is not None else ""
    return f"{mark} “{text}”{secs}"
