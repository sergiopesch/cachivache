"""The decision step for spoken requests (18 Dec, Sergio: one fast model that
hears the whole utterance and triggers the tool).

Two hosted calls start together when the utterance closes:

  classifier   TypeSafe Jev (about 0.14 s), or OpenAI Decisions on gpt-6-luna
               (about 0.2 s) when TypeSafe has no key, fails or is slow. It
               answers four fixed questions: which tool, which listed site,
               is it a request, are there several requests.
  tool caller  gpt-6-luna on the Responses API with strict tools, reasoning
               off, the fast tier (about 0.5 s). It writes the arguments.

The classifier's answer is used at once, and the tool call dropped, only for
a tool that needs no words of its own and only when it is sure (see
`_fast`). Everything else waits for the tool caller. Nothing is ever dropped
on the classifier's "is it a request" score alone: a correction such as
"I meant WhatsApp the application" scores low there.

Numbers, prompt and questions come from the benchmark on Sergio's recorded
requests (48 cases, 3 runs): Jev 93/96 tools right at 139 ms median; Luna
95/96 at 507 ms median.

Nothing here runs anything. `decide` returns calls; the session turns each
into one of its own fixed actions and refuses what it does not know.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from time import perf_counter

import httpx

from ..providers._http import client
from .ahead import log

SYSTEM = (
    "You are the decision step of a voice assistant on a Linux laptop. The user only speaks; "
    "you never reply in words. You get what he just said, transcribed (it may be misheard, cut off, "
    "rambling, or hold several requests), and the two things he said before for context. "
    "Call the tool or tools that carry out what he wants now, one call per request, in spoken order. "
    "If he is complaining, thinking aloud, talking to someone else, or the sentence is an unfinished "
    "fragment with no clear request, call ignore. "
    'A correction of an earlier request ("I said...", "I meant...") is that request again. '
    "The transcript often mishears the names of sites, apps and artists as ordinary words; when a "
    "sentence only makes sense as a request with such a name, act on the name it sounds like. "
    "Websites open with open_site; installed programs with open_app. "
    "A question about the news or any fact is web_answer, even when he also names the browser."
)


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": props,
        "required": list(props) if required is None else required,
        "additionalProperties": False,
    }


_STR = {"type": "string"}
TOOLS: list[tuple[str, str, dict]] = [
    (
        "play_music",
        "Start music on Spotify: a genre, mood, artist, song or playlist. "
        "Not for skipping, going back, pausing or resuming what is playing: that is music_control.",
        _schema(
            {
                "query": {
                    "type": ["string", "null"],
                    "description": "what he named, e.g. 'jazz'; null when he named nothing in particular",
                }
            }
        ),
    ),
    (
        "music_control",
        "Control the music that is playing.",
        _schema({"action": {"type": "string", "enum": ["play", "pause", "next", "previous"]}}),
    ),
    (
        "volume",
        "Change the system volume.",
        _schema(
            {
                "action": {"type": "string", "enum": ["set", "up", "down", "mute", "unmute"]},
                "amount": {"type": ["integer", "null"], "description": "percent for set, else null"},
            }
        ),
    ),
    (
        "open_site",
        "Open a website in his browser.",
        _schema(
            {
                "site": {"type": "string", "description": "the site's domain, e.g. 'x.com' or 'youtube.com'"},
                "browser": {
                    "type": ["string", "null"],
                    "description": "the browser he asked to have this site opened in ('in Firefox'), in his words, "
                    "for any site, well known or not; null when he named none",
                },
            }
        ),
    ),
    ("open_app", "Open an installed program by name (Brave, WhatsApp, Files, Terminal...).", _schema({"name": _STR})),
    (
        "close",
        "Close windows or a tab.",
        _schema(
            {
                "what": {"type": "string", "description": "app or thing to close, e.g. 'brave', or 'current'"},
                "scope": {
                    "type": "string",
                    "enum": ["all_windows", "window", "tab"],
                    "description": "all_windows when he names an app to close or quit; "
                    "window or tab only when he says one window or one tab",
                },
            }
        ),
    ),
    (
        "minimise",
        "Minimise a running program to the dock by name (it keeps running; minimising is never close).",
        _schema({"name": {"type": "string", "description": "the program, e.g. 'Spotify'"}}),
    ),
    (
        "web_answer",
        "Answer a question from the web and show it on a card (news, facts, anything to look up).",
        _schema({"question": _STR}),
    ),
    (
        "weather",
        "Show the weather.",
        _schema(
            {
                "place": {"type": ["string", "null"], "description": "place, or null for where he is"},
                "when": {"type": ["string", "null"], "description": "the day or time he asked about, or null for now"},
            }
        ),
    ),
    ("shop", "Search his clothes shops for an item.", _schema({"query": _STR})),
    ("take_photo", "Take his picture with the camera.", _schema({})),
    ("hide_card", "Hide the card or panel currently shown (for example the now-playing card).", _schema({})),
    (
        "ignore",
        "Nothing to do: complaint, rambling, fragment or unclear.",
        _schema({"reason": {"type": "string", "enum": ["complaint", "rambling", "fragment", "unclear"]}}),
    ),
]
NAMES = frozenset(name for name, _, _ in TOOLS)
# Tools only the tool caller is offered. Round 65: with minimise among the
# classifier's routes its confidence in close fell (0.87-0.93 -> 0.76-0.87,
# "Close Spotify" did nothing 4 of 20) and "Hide it." lost the fast route
# (134 -> 462 ms). A minimise needs his words to name the app and its own
# yes/no question anyway, so the classifier is not asked about it.
CALLER_ONLY = frozenset({"minimise"})
ROUTES = {name: text for name, text, _ in TOOLS if name not in CALLER_ONLY}
# The classifier's own short list is only a head start for the commonest
# sites (it answers in about 0.15 s); any other site comes from the tool
# caller as a domain. It is never the limit of what opens.
SITES = {
    "x": "X (Twitter)",
    "youtube": "YouTube",
    "whatsapp": "WhatsApp",
    "gmail": "Gmail",
    "other": "another website",
    "none": "no website is asked for",
}
Q_ROUTE = SYSTEM + " Which single tool fits what he wants NOW?"
Q_SITE = "Which website or app does he want opened now?"
Q_REQUEST = (
    "Is he asking the assistant to do or show something now (not complaining, rambling or an unfinished fragment)?"
)
Q_MULTI = (
    "Does what he says NOW contain two or more separate requests for the assistant "
    "(for example play music AND change the volume)?"
)

# The classifier alone decides only when all of these hold (thresholds from
# the recorded scores: true multi-request cases score 0.94 to 1.00 on
# `multi`, everything else at most 0.49).
FAST_MULTI_BELOW = 0.7
FAST_REQUEST_FROM = 0.5
FAST_CONFIDENCE_FROM = 0.8
# Tools the classifier may trigger alone: they take no words of their own.
# `music_control` and `volume` need an action the classifier is not asked
# for, and `close` needs a target, so they wait for the tool caller.
FAST_ROUTES = frozenset({"hide_card"})
# How sure the classifier is of "ignore" before its "no request" outweighs a
# lookup the tool caller named.
IGNORE_SURE = 0.5
# A play that names no music, said beside other calls, runs only when the
# classifier put "play music" on top with at least this confidence.
PLAY_HEARD = 0.5
# A play that names music, said beside other calls, runs only when the
# first reader gave "play music" at least this share for the same sentence.
# Round 56 on the laptop (110 runs): two things to shop for ("white sneakers
# and black jeans") came back as a shop search and a play of one of them in
# half the runs, and a track played; the first reader gave "play music" 0.00
# on every one of those and 0.11 to 0.23 whenever music was asked for.
PLAY_ASKED = 0.05
# Tools that cannot be taken back or that touch his privacy (quitting an app
# loses unsaved text; the camera): one model's word is not enough. The
# classifier and the tool caller, asked separately, must both name the tool
# (`agreed`), or the session falls back to the older, stricter path.
SENSITIVE = frozenset({"close", "take_photo"})
# Calls whose direct path reads the classifier's answer too (agreement on
# the tool, and for open_site on the site): decide() waits for it, within
# the classifier's own short limit, when the tool caller answers first.
SECOND_READER = SENSITIVE | {"open_site"}
FAST_SITES = frozenset(SITES) - {"other", "none"}

CLASSIFY_TIMEOUT_S = 0.6  # a classifier slower than the tool caller is no use
TOOLS_TIMEOUT_S = 4.0
MAX_CALLS = 3
OPENAI = "https://api.openai.com/v1"
TYPESAFE = "https://api.typesafe.ai/v1"
JEV_MODEL = "jev-1.13.0"
LUNA_MODEL = "gpt-6-luna"


class DecideError(Exception):
    """Neither call gave a usable answer. The message is a fixed category
    (never the provider's text, which can echo the request)."""


@dataclass
class Call:
    name: str
    args: dict = field(default_factory=dict)


@dataclass
class Fast:
    """The classifier's four answers."""

    route: str | None
    site: str | None
    request: float | None
    confidence: float | None
    multi: float | None
    backend: str = ""
    play: float | None = None  # its share for the route "play_music", when it gave shares


@dataclass
class Decision:
    calls: list[Call]
    source: str  # "jev" | "decisions" | "luna"
    ms: dict[str, float] = field(default_factory=dict)
    fast: Fast | None = None  # the classifier's own answer, when it gave one


def agreed(decision: Decision, name: str) -> bool:
    """Both readers named the tool `name`: the tool caller called it and the
    classifier, asked separately, chose the same route as one sure request."""
    f = decision.fast
    if decision.source != "luna" or f is None or not any(c.name == name for c in decision.calls):
        return False
    if f.route != name or f.confidence is None or f.request is None or f.multi is None:
        return False
    return f.confidence >= FAST_CONFIDENCE_FROM and f.request >= FAST_REQUEST_FROM and f.multi < FAST_MULTI_BELOW


def leaning(decision: Decision, name: str) -> bool:
    """The tool caller called `name` and the classifier chose the same route
    for one request, but below its own confidence line (round 71: "Quit
    Spotify" 0.47 to 0.61). Not agreement: only grounds to ask."""
    f = decision.fast
    if decision.source != "luna" or f is None or not any(c.name == name for c in decision.calls):
        return False
    if f.route != name or f.confidence is None or f.request is None or f.multi is None:
        return False
    return f.request >= FAST_REQUEST_FROM and f.multi < FAST_MULTI_BELOW


# What the computer found out about the request, never the user's words.
NO_APP = "No program with the name he said is installed on this computer."


def said(text: str, earlier: list[str] | tuple[str, ...] = (), note: str | None = None) -> str:
    """The user message: up to two earlier utterances, then this one, then
    a fact about this computer that bears on it (`note`)."""
    message = "".join(f"Earlier: {line}\n" for line in list(earlier)[-2:]) + f"Now: {text}"
    return message + (f"\nNote: {note}" if note else "")


def _failure(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _share(shares, route: str) -> float | None:
    """The classifier's share for one route. The first reader gives a dict
    (route -> number), the second a list of {value, probability}."""
    if isinstance(shares, dict):
        return _number(shares.get(route))
    if isinstance(shares, list):
        for row in shares:
            if isinstance(row, dict) and row.get("value") == route:
                return _number(row.get("probability"))
    return None


async def jev(message: str, key: str, base_url: str = TYPESAFE) -> Fast:
    body = {
        "model": JEV_MODEL,
        "state": message,
        "questions": {
            "route": {"type": "choice", "instructions": Q_ROUTE, "criteria": ROUTES},
            "site": {"type": "choice", "instructions": Q_SITE, "criteria": SITES},
            "req": {
                "type": "noul",
                "instructions": Q_REQUEST,
                "criteria": {
                    "true": "a request to act or show something now",
                    "false": "complaint, rambling, fragment or talk not meant for the assistant",
                },
            },
            "multi": {
                "type": "noul",
                "instructions": Q_MULTI,
                "criteria": {"true": "two or more separate requests", "false": "one request or none"},
            },
        },
    }
    response = await client(base_url).post(
        f"{base_url}/systemone", json=body, headers={"Authorization": f"Bearer {key}"}
    )
    response.raise_for_status()
    a = response.json()["answers"]
    return Fast(
        a["route"].get("choice"),
        a["site"].get("choice"),
        _number(a["req"].get("noul")),
        _number(a["route"].get("confidence")),
        _number(a["multi"].get("noul")),
        "jev",
        _share(a["route"].get("probabilities"), "play_music"),
    )


async def decisions(message: str, key: str, base_url: str = OPENAI) -> Fast:
    body = {
        "model": LUNA_MODEL,
        "input": message,
        "questions": [
            {
                "type": "choice",
                "name": "route",
                "instructions": Q_ROUTE,
                "choices": [{"value": k, "description": v} for k, v in ROUTES.items()],
            },
            {
                "type": "choice",
                "name": "site",
                "instructions": Q_SITE,
                "choices": [{"value": k, "description": v} for k, v in SITES.items()],
            },
            {"type": "predicate", "name": "req", "instructions": Q_REQUEST},
            {"type": "predicate", "name": "multi", "instructions": Q_MULTI},
        ],
    }
    response = await client(base_url).post(
        f"{base_url}/decisions", json=body, headers={"Authorization": f"Bearer {key}"}
    )
    response.raise_for_status()
    a = {row.get("name"): row for row in response.json()["answers"]}
    return Fast(
        a["route"].get("choice"),
        a["site"].get("choice"),
        _number(a["req"].get("probability")),
        _number(a["route"].get("confidence")),
        _number(a["multi"].get("probability")),
        "decisions",
        _share(a["route"].get("probabilities"), "play_music"),
    )


SURE_FROM = 0.9  # a yes below this is a no
# The quit question, measured on the laptop (round 51, 139 answers): real
# close requests scored 0.90 to 0.97, the nearest non-request ("how do I
# close it?") 0.74 to 0.78. At 0.9 his "let's close all browser windows"
# (0.90 to 0.91) was a coin flip; halfway between the two groups is not.
# Those are the first reader's scores: the second reader keeps SURE_FROM.
# Round 71 (19 Dec, 5 answers each, the wording below): real requests
# 0.89 to 0.97 ("Close the calculator" 0.89 to 0.91), the nearest no
# ("Close Spotify later") 0.73; the old wording let "You should have
# closed Spotify" through at 0.85 to 0.87 (one quit in 5 runs).
# Round 72: without "every window" in the question, "Let's close all
# browser windows from Brave" (his own words) fell under the bar; the
# last sentence of Q_QUIT brings it back (10/10).
QUIT_SURE_FROM = 0.85
# The minimise question (rounds 65-66, 5-10 answers each): real requests
# 0.82-0.97 ("Hide Spotify" 0.88-0.91, "Esconde Spotify" 0.82-0.86),
# "did you / you should have minimised" 0.26-0.38. Kept at the default
# bar: Codex on #843 showed that at 0.8 a question or a withdrawal that
# the refusal words miss ("It is late. Should I minimise Spotify?") would
# pass on a score the real requests also reach. A lower bar needs those
# sentences measured first.
MINIMISE_SURE_FROM = SURE_FROM
SURE_TIMEOUT_S = 1.0


async def jev_yes(message: str, question: str, key: str, base_url: str = TYPESAFE) -> float | None:
    body = {
        "model": JEV_MODEL,
        "state": message,
        "questions": {"q": {"type": "noul", "instructions": question, "criteria": {"true": "yes", "false": "no"}}},
    }
    response = await client(base_url).post(
        f"{base_url}/systemone", json=body, headers={"Authorization": f"Bearer {key}"}
    )
    response.raise_for_status()
    return _number(response.json()["answers"]["q"].get("noul"))


async def decisions_yes(message: str, question: str, key: str, base_url: str = OPENAI) -> float | None:
    body = {
        "model": LUNA_MODEL,
        "input": message,
        "questions": [{"type": "predicate", "name": "q", "instructions": question}],
    }
    response = await client(base_url).post(
        f"{base_url}/decisions", json=body, headers={"Authorization": f"Bearer {key}"}
    )
    response.raise_for_status()
    rows = {row.get("name"): row for row in response.json()["answers"]}
    return _number(rows["q"].get("probability"))


Q_QUIT = (
    'Does he ask, now, for the app named "{what}" to be closed or quit (all of it)? '
    "Answer no if he says not to, asks how it is done, asks whether he should, asks whether it was done, "
    "says it should have been done, means only one tab or one window of it, means a different app, "
    "or wants this one kept open. Closing all of its windows is closing the app."
)

Q_MINIMISE = (
    'Does he ask, now, for the windows of the app named "{what}" to be minimised (hidden, not closed)? '
    "Answer no if he says not to, takes it back, asks how it is done, asks whether it was done, "
    "asks whether he should do it, "
    "says it should have been done, means a different app, or means only the window in front "
    "without naming this app."
)

Q_OPEN_SITE = (
    'Does he want the website "{host}" on his screen now (to open it, go to it, see it or read it)? '
    "Answer no if he says not to, only asks how it is done or asks a question about the site, "
    "names a different site, or took the request back."
)

Q_OPEN_SITE_IN = (
    'Does he ask, now, for the website "{host}" to be opened in the browser named "{browser}"? '
    "He may call the site by its name alone instead of its address. "
    "Answer no if he says not to, only asks how it is done or asks a question, names a different site, "
    "wants a different browser for it, or speaks of that browser for another reason."
)


async def sure(
    text: str,
    question: str,
    earlier: list[str] | tuple[str, ...] = (),
    *,
    openai_key: str | None,
    typesafe_key: str | None = None,
    ask=jev_yes,
    fallback=decisions_yes,
    yes_from: float = SURE_FROM,
) -> bool:
    """One yes-or-no question about what he said, for an action that cannot
    be taken back. True only for a clear yes; any failure is a no.
    `yes_from` is the first reader's line only: it was measured on that
    model's scores, and the second reader (another model, another score)
    keeps SURE_FROM (Codex on #762)."""
    message = said(text, earlier)
    for name, call, key, line in (
        ("jev", ask, typesafe_key, yes_from),
        ("decisions", fallback, openai_key, max(yes_from, SURE_FROM)),
    ):
        if not key:
            continue
        try:
            async with asyncio.timeout(SURE_TIMEOUT_S):
                p = await call(message, question, key)
        except Exception as exc:
            log(f"decide: {name} could not confirm ({_failure(exc)})")
            continue
        # The score only (never his words): how close a "no" was.
        log(f"decide: {name} sure score={'none' if p is None else format(p, '.2f')} (yes from {line})")
        return p is not None and p >= line
    return False


def plays_anything(call: Call) -> bool:
    """A play that names no music. The tool caller sometimes writes the
    missing value as a word ("null") instead of leaving it out: that is not
    something to search for. Beside other calls such a play needs the
    classifier's word (PLAY_HEARD), so `decide` waits for it."""
    if call.name != "play_music":
        return False
    return str(call.args.get("query") or "").strip().lower() in ("", "null", "none")


def play_asked(fast: Fast | None) -> bool:
    """The classifier's word that he asked for music, for a play the tool
    caller named beside other calls. Its top route says so, or the first
    reader gave "play music" a share (PLAY_ASKED). The second reader spreads
    its shares over every route (0.04 for "play music" on a plain shopping
    line, round 56), so there only its top route counts. No answer: no."""
    if fast is None:
        return False
    if fast.route == "play_music":
        return True
    return fast.backend == "jev" and (fast.play or 0.0) >= PLAY_ASKED


def _checked(name, args) -> Call | None:
    """A call whose name and argument names are ours; anything else is dropped."""
    if name not in NAMES or not isinstance(args, dict):
        return None
    allowed = next(schema for n, _, schema in TOOLS if n == name)["properties"]
    return Call(name, {k: v for k, v in args.items() if k in allowed})


async def luna(message: str, key: str, base_url: str = OPENAI) -> list[Call]:
    body = {
        "model": LUNA_MODEL,
        "input": [{"role": "developer", "content": SYSTEM}, {"role": "user", "content": message}],
        "tools": [
            {"type": "function", "name": n, "description": d, "parameters": p, "strict": True} for n, d, p in TOOLS
        ],
        "tool_choice": "required",
        "parallel_tool_calls": True,
        "store": False,
        "max_output_tokens": 400,
        "reasoning": {"effort": "none"},
        "service_tier": "fast",
    }
    response = await client(base_url).post(
        f"{base_url}/responses", json=body, headers={"Authorization": f"Bearer {key}"}
    )
    response.raise_for_status()
    calls = []
    for item in response.json().get("output", []):
        if item.get("type") != "function_call":
            continue
        try:
            args = json.loads(item.get("arguments") or "{}")
        except ValueError:
            continue
        call = _checked(item.get("name"), args)
        if call is not None:
            calls.append(call)
    return calls[:MAX_CALLS]


def _fast(fast: Fast) -> Call | None:
    """The one call the classifier may trigger without the tool caller, or None."""
    if fast.multi is None or fast.request is None or fast.confidence is None:
        return None
    if fast.multi >= FAST_MULTI_BELOW or fast.request < FAST_REQUEST_FROM or fast.confidence < FAST_CONFIDENCE_FROM:
        return None
    if fast.route in FAST_ROUTES:
        return Call(fast.route)
    if fast.route == "open_site" and fast.site in FAST_SITES:
        return Call("open_site", {"site": fast.site})
    return None


async def _classify(message, typesafe_key, openai_key, classify, fallback) -> Fast | None:
    """Jev, then Decisions with the same questions; None when neither answers in time."""
    for name, call, key in (("jev", classify, typesafe_key), ("decisions", fallback, openai_key)):
        if not key:
            continue
        try:
            async with asyncio.timeout(CLASSIFY_TIMEOUT_S):
                return await call(message, key)
        except Exception as exc:
            log(f"decide: {name} gave nothing ({_failure(exc)})")
    return None


async def decide(
    text: str,
    earlier: list[str] | tuple[str, ...] = (),
    *,
    openai_key: str | None,
    typesafe_key: str | None = None,
    note: str | None = None,
    classify=jev,
    fallback=decisions,
    tools=luna,
) -> Decision:
    """The calls for one spoken utterance. Raises DecideError when the tool
    caller fails and the classifier could not decide alone."""
    if not openai_key:
        raise DecideError("no OpenAI key")
    message = said(text, earlier, note)
    t0 = perf_counter()
    ms: dict[str, float] = {}
    slow = asyncio.create_task(tools(message, openai_key))
    quick = asyncio.create_task(_classify(message, typesafe_key, openai_key, classify, fallback))
    fast = None
    try:
        done, _ = await asyncio.wait({slow, quick}, return_when=asyncio.FIRST_COMPLETED)
        if quick in done and not slow.done():
            fast = quick.result()
            ms["classify"] = (perf_counter() - t0) * 1000
            call = _fast(fast) if fast is not None else None
            # With a note (a second reading, after "no such program") both
            # readers are wanted: the classifier never decides that alone.
            if call is not None and note is None:
                return Decision([call], fast.backend, ms, fast)
        try:
            async with asyncio.timeout(TOOLS_TIMEOUT_S):
                calls = await slow
        except Exception as exc:
            raise DecideError(f"tool call failed: {_failure(exc)}") from None
        ms["tools"] = (perf_counter() - t0) * 1000
        if not calls:
            raise DecideError("tool call empty")
        if fast is None and (
            any(c.name in SECOND_READER for c in calls)
            or (len(calls) > 1 and any(c.name == "play_music" for c in calls))
        ):
            # The second reader's word is needed: its own short limit applies.
            fast = await quick
            ms["classify"] = (perf_counter() - t0) * 1000
        elif fast is None and quick.done() and not quick.cancelled() and quick.exception() is None:
            fast = quick.result()
        return Decision(calls, "luna", ms, fast)
    finally:
        for task in (slow, quick):
            if not task.done():
                task.cancel()
        await asyncio.gather(slow, quick, return_exceptions=True)
