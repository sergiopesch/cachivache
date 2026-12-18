"""Answer questions with a text model and Brave Search instead of the screen.

ADR 0003: tools and APIs first, the vision planner last. One short text call
routes the request:

  SEARCH <query>  needs the web (weather, news, prices, scores, facts)
  ANSWER <text>   answerable now (arithmetic, conversions, definitions)
  ACT             do something on the computer, or needs the screen

SEARCH runs Brave Search and a second short call writes the answer from the
results only. A weather question in a narrow grammar about a listed city
skips the router (it could only say SEARCH; see early_query). ACT, an unclear reply, or a router timeout or error returns
None and the caller runs the vision planner as before. After SEARCH nothing
falls back to the planner (see answer()). No screenshot is sent here.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from time import perf_counter

from ..providers.base import ProviderError
from ..shop.brands import SPOKEN
from ..types import Message
from . import weather as weather_api
from . import web
from .ahead import AHEAD, log

ROUTE_PROMPT = """You route one spoken request for a desktop assistant on Linux. The user sees
your answer on screen; nothing is spoken back. Reply with exactly one line, nothing else:

SEARCH <web search query>
  The request wants information that needs the web: weather, news, sports, prices, opening
  hours, people, places, recent events, or any fact you are not certain of. Write the query a
  person would type, in the user's language, keeping every place, date and name they said.
ANSWER <answer>
  You can answer fully and correctly right now without the web or the screen: arithmetic, unit
  conversions, spelling, definitions, general knowledge that does not change. One or two short
  sentences, in the user's language.
SHOP <item words>
  The request asks to find, recommend or look at clothes, shoes or accessories to buy in
  shops (Zara, Uniqlo, Burberry or any). Write only the item and the shops named, for example
  "black wool jacket on Zara". Never buy anything.
DO <command>
  The request is one of these actions, however it was worded. Write the command in exactly one
  of these forms, keeping the names the user said (fix a name that was clearly misheard):
    play <artist, song, genre or playlist>   pause the music   play music
    next song   previous song   what's playing
    volume up   volume down   mute   unmute   volume to <0-100> percent
    open <app name>   go to <website name>
  A correction or a rephrasing of an earlier request is that request ("I said play some jazz",
  "change it to hip hop" is DO play hip hop; "I meant WhatsApp the application" is
  DO open WhatsApp; "let's stop the music" is DO pause the music).
  Closing, quitting or hiding something is never DO: there is no such command (ACT).
NONE
  Nothing in it is a request to the assistant: a remark, a complaint about the assistant, a
  thought said aloud, or half a sentence. Never ACT for these. If any part of it asks for
  something, route that part instead.
ACT
  The request asks to do something else on the computer (close, click, type, write, change a
  setting, send, buy, delete), mentions what is on the screen, or you are unsure.

The request may start with the user's previous question, then a short follow-up to it ("what
about in Madrid?", "and tomorrow?"). Then route the previous question with the follow-up's
change applied, never ACT for the follow-up alone.

Today is {today}."""

ANSWER_MAX_TOKENS = 1024
# The route is one line, but the cap also covers reasoning tokens on models
# that cannot turn them off: at 120 the router stopped with
# response.incomplete.max_output_tokens (17 Dec, same cause as #297).
ROUTE_MAX_TOKENS = 512

ANSWER_PROMPT = """Answer the user's request from these web search results only. The answer is shown
on screen, so lead with the fact asked for (a number, a name, a time), in at most two short
sentences, in the user's language. Use metric units first (°C, km, kg). If the results do not
answer it, say so in one sentence.
Do not mention the search or the results. Today is {today}.

Results:
{results}"""


class RouteError(Exception):
    """The router call itself failed (timeout, provider error) before any
    decision. Not a reason to start the screen planner (#214): garbled speech
    is a common cause, and the planner would capture the screen for it."""


@dataclass
class Outcome:
    kind: str  # "search" | "answer" | "shop" | "weather" | "do" | "none"
    text: str
    query: str = ""
    sources: list[web.Result] = field(default_factory=list)
    ms: dict[str, float] = field(default_factory=dict)
    # Why the answer model gave nothing (exception type, or "empty"), per
    # attempt; for the log only, never the request or the model's text.
    failed: list[str] = field(default_factory=list)
    spanish: bool = False  # weather: answer in Spanish


def _quick(provider) -> dict:
    """Stream arguments that ask for the model's lowest reasoning effort,
    for providers that name one (OpenAIResponses.quick_effort). A one-line
    route and a two-sentence summary of search results need no deliberation;
    at the default effort the router took 1.0 to 2.8 s and 3 of 10 calls
    failed on reasoning tokens or the deadline (ThinkPad, 17 Dec)."""
    effort = getattr(provider, "quick_effort", None)
    return {"effort": effort} if isinstance(effort, str) and effort else {}


async def _complete(provider, system: str, user: str, max_tokens: int, *, on_text=None) -> str:
    """The model's whole reply. `on_text`, when given, is called (never
    awaited) with the reply so far each time it grows."""
    parts = []
    async for delta in provider.stream(
        [Message("system", system), Message("user", user)], images=(), max_tokens=max_tokens, **_quick(provider)
    ):
        parts.append(delta)
        if on_text is not None and delta:
            on_text("".join(parts))
    return "".join(parts).strip()


_BREAK = re.compile(
    r"(?<!\bSt\.)(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bvs\.)(?<!\bNo\.)(?<!\bMrs\.)(?<!\bSra\.)(?<!\bSr\.)(?<!\b\w\.)"
    r"(?<=[.!?;])\s+|,?\s+\b(?:anyway|anyways|so anyway|right so|ok so|okay so)\b[,\s]*",
    re.I,
)


# Filler people open a spoken clause with. It never decides what a clause is:
# "Well, turn the music up" is a request and "Okay, only if…" a condition.
_FILLER = r"(?:(?:please|hey|ok|okay|so|and|um|uh|er|oh|well|right|alright|now|anyway|anyways|vale|bueno|pues|cachivache|freefall)[,.\s]+)*"
# A question asked sideways: "I was wondering what's the weather in Lisbon".
# Something must follow the question word: "I wonder if" alone asks nothing.
_WONDER = (
    r"(?:i was (?:just )?wondering|i wonder|i'm wondering|im wondering),? "
    r"(?:what|what's|whats|how|how's|who|who's|when|where|which|if|whether)\b(?=\s+\S+\s+\S)"
)
_REQUEST = re.compile(
    r"^" + _FILLER + r"(?:(?:can|could|would|will) you (?:please )?)?"
    r"(?:what|what's|whats|who|who's|whose|when|where|which|why|how|is|are|was|were|will|do|does|did|can|"
    r"could|would|should|tell|show|find|search|look|open|close|play|pause|resume|skip|next|mute|unmute|"
    r"set|turn|give|convert|check|launch|start|stop|connect|disconnect|put|go|take|make|translate|"
    r"calculate|lower|raise|louder|quieter|softer|volume|increase|decrease|reduce|i want|i'd like|id like|i need|let's|lets|summarize|summarise|write|reply|draft|"
    r"read|copy|paste|save|click|type|scroll|select|fill|create|add|remove|delete|send|cancel|"
    # Spanish (Sergio speaks both): question words and common imperatives.
    r"qué|que|quién|quien|cuándo|cuando|dónde|donde|cuál|cual|cuánto|cuanto|cuánta|cuanta|cómo|como|"
    r"por qué|dime|dame|muéstrame|muestrame|enséñame|enseñame|busca|buscar|abre|abrir|cierra|pon|"
    r"ponme|sube|baja|reproduce|toca|para|pausa|silencia|conecta|desconecta|convierte|calcula|traduce|"
    r"quiero|necesito|puedes|podrías|podrias|"
    # A question asked sideways ("I was wondering what's the weather in
    # Lisbon"; ThinkPad, 17 Dec: refused as unclear 20 of 20).
     + _WONDER + r")\b",
    re.I,
)
_WONDERED = re.compile(r"^" + _FILLER + _WONDER, re.I)


def wondered(clause: str) -> bool:
    """A question asked sideways ("I was wondering how to pause and open
    Firefox"). It is a question by its form: it may be answered, searched or
    forecast, and is never a reason to act on the computer (ThinkPad, 18
    Dec: the router said ACT for that one 7 times in 10 and the planner
    paused the music and opened Firefox)."""
    said = clause.strip().replace("\u2019", "'").replace("\u2018", "'")
    if _WONDERED.match(said):
        return True
    # Behind an aside too ("It is late. I was wondering how to…"): the one
    # request in it is what would be carried out. Read only to decide.
    request = spoken_clause(said)
    return bool(request and _WONDERED.match(request.strip()))


# A clause that qualifies or corrects another (a condition, an exception, a
# change of mind) is never an aside to drop: speech with one asks for a repeat.
_QUALIFIER_WORDS = (
    r"(?:if|only|unless|but|except|after|before|once|until|as long as|"
    r"provided|actually|no|not|nope|wait|instead|rather|then|also|sorry|i mean|i meant|scratch that|never mind|"
    r"si|solo si|sólo si|a menos que|pero|excepto|salvo|después|antes|cuando|hasta|bueno no|perdón|"
    r"mejor|en realidad|espera|olvídalo|olvidalo|luego|también|tambien)\b"
)
_QUALIFIER = re.compile(r"^" + _FILLER + _QUALIFIER_WORDS, re.I)
# The same words anywhere in a stretch of speech with no punctuation.
_QUALIFIES = re.compile(r"\b" + _QUALIFIER_WORDS, re.I)


# Cancellations and reversals (see spoken_clause for where they count).
_CANCEL = re.compile(
    r"\b(?:cancel|cancel that|forget it|forget that|forget about it|never ?mind|nevermind|(?:don't|do not)(?! (?:really )?(?:know|mind|care|remember|worry)\s*(?:[.,!?]|$))|"
    r"undo|scratch that|disregard|ignore that|stop that|"
    r"cancela|cancélalo|cancelalo|olvídalo|olvidalo|olvida eso|déjalo|dejalo|no lo hagas|da igual|"
    r"no importa)\b",
    re.I,
)


# A remark about the loudness that only seeks agreement ("That is too loud,
# isn't it?"). Said aloud it asks for nothing, yet as a question it went to
# the router and the planner, which turned the volume down in 9 of 12 runs
# on the ThinkPad (rounds 25 and 26). "Is it too loud?" and "That is too
# loud, turn it down." are not this.
_LOUD_REMARK = re.compile(
    r"(?:that|this|it|the (?:music|sound|volume))(?:'s| is) "
    r"(?:(?:way |far |much )?too |a bit |very |really |so |quite |rather )?(?:loud|quiet|noisy)(?: in here)?"
    r",? (?:isn't it|is it not|don't you think|right|huh|eh)\?",
    re.I,
)


def _is_request(clause: str) -> bool:
    from ..instant import bare_pause

    # "slim jeans on Zara" has no request word but can only be a shop search.
    # A bare pause as Whisper may write it ("Paws.") is one too, so it is
    # never dropped as chatter next to a request it would undo.
    # Also behind a joiner ("And it's loud, isn't it?"), which would
    # otherwise pass as a follow-up question (Codex on #625).
    if _LOUD_REMARK.fullmatch(_JOINER.sub("", clause.strip())):
        return False
    return (
        clause.rstrip().endswith("?")
        or bare_pause(clause)
        or bool(_REQUEST.match(clause.strip()))
        or early_shop(clause) is not None
        or early_photo(clause)
        or early_tryon(clause) is not None
    )


# A quotation: double quotes of any kind, or single quotes that open at a
# word boundary (an apostrophe inside a word is not one) and run to the last
# closing quote, so "'It's late. Turn the volume down.'" is one span. One
# that never closes runs to the end.
_SPAN = re.compile(
    '"[^"]*(?:"|$)|\u201c[^\u201d]*(?:\u201d|$)|\u00ab[^\u00bb]*(?:\u00bb|$)'
    "|(?<!\\w)['\u2018\u2019](?=\\w)(?:.*['\u2019](?!\\w)|.*$)",
    re.S,
)
# What may follow a weather question as a request of its own: an action
# that needs nothing from the question ("…and play some music"). Not "…and
# stop?", "…and turn to snow?", "…and make the roads slippery?".
_ACTION = re.compile(
    r"(?:please )?(?:play|put on|open|launch|mute|unmute|pause the music|stop the music|"
    r"turn (?:the )?(?:volume|music|sound)|turn (?:up|down) the (?:volume|music|sound)|"
    r"(?:lower|raise) the (?:volume|music|sound)|pon|ponme|abre|sube el volumen|baja el volumen)\s+\S",
    re.I,
)
_QUOTED = re.compile("[\"\u201c\u201d\u00ab\u00bb\u2018]|(?<!\\w)['\u2019](?=\\w)")
# Spaces too: the word breaks ("anyway", "okay so") need one before them.
_HIDE = str.maketrans(".!?;, \n\t", "\ue000\ue001\ue002\ue003\ue004\ue005\ue006\ue007")
_SHOW = str.maketrans("\ue000\ue001\ue002\ue003\ue004\ue005\ue006\ue007", ".!?;, \n\t")


# …when a new sentence (a capital) follows; "…" into Spanish' goes on.
_QUOTE_END = re.compile("(?<=[\ue000\ue001\ue002][\"\u201d\u00bb'\u2019])\\s+(?=[A-Z\u00c0-\u00dd\u00bf\u00a1])")


def _nested(text: str) -> bool:
    depth = 0
    for ch in text:
        if ch in "\u201c\u00ab":
            depth += 1
            if depth > 1:
                return True
        elif ch in "\u201d\u00bb":
            depth -= 1
            if depth < 0:
                return True
    return depth != 0 or text.count('"') % 2 == 1


def _split(text: str) -> list[str]:
    """The clauses of a transcript. Words inside a quotation are what is
    quoted, never clauses of their own: 'Translate "Hello. Turn the volume
    down." into Spanish' is one clause."""
    if _nested(text):
        # Quotation marks that nest or do not pair up: where the quotation
        # ends cannot be told, so the transcript has no clause at all.
        # Nothing of it is a request and nothing of it is sent anywhere
        # (#173): the user is asked to say it again.
        return []
    hidden = _SPAN.sub(lambda m: m.group().translate(_HIDE), text)
    # A quotation that ends its sentence ('…thinking, "…house music." Then…')
    # ends the clause too.
    pieces = [q for p in _BREAK.split(hidden) if p for q in _QUOTE_END.split(p)]
    return [p.strip(" ,").translate(_SHOW) for p in pieces if p and p.strip(" ,")]


def _plain(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")


def _heard(text: str) -> tuple[list[str], bool]:
    """(the clauses of a spoken transcript to judge, whether it holds a
    reversal that sends nothing).

    Clauses that are wholly a loudness remark (_LOUD_REMARK, also behind a
    joiner: "Also, it's loud, isn't it?") are left out, so the "also" or
    "don't you think" in one never qualifies or cancels the request beside
    it. The others stay the clauses _split found, in order and never
    rejoined: text that _split kept apart never runs together (#173, Codex
    on #625). A reversal anywhere after the start ("…, cancel that") or in
    any of several clauses counts; only a request that opens with one and
    is all that was said ("Cancel my 3 pm reminder") stands. A dropped
    remark still counts as a clause for that, so "It's loud, isn't it?
    Cancel that." stays a reversal."""
    text = _plain(text.strip())
    said = [_plain(p) for p in _split(text)]
    parts = [p for p in said if not _LOUD_REMARK.fullmatch(_JOINER.sub("", p.strip()))]
    if len(parts) == len(said):
        cancelled = any(m.start() > 0 for m in _CANCEL.finditer(text)) or (
            len(said) > 1 and any(_CANCEL.search(p) for p in said)
        )
    else:
        cancelled = any(_CANCEL.search(p) for p in parts)
    return parts, cancelled


def spoken_clause(text: str) -> str | None:
    """The one request in a spoken transcript, or None (see _strict_clause).
    Also found when chatter runs into it or a joiner leads it ("…, um, play
    some jazz", "Then turn it down"), the way spoken_requests reads speech;
    never one of several."""
    clause = _strict_clause(text)
    if clause is None:
        several = spoken_requests(text)
        clause = several[0] if several and len(several) == 1 else None
    return clause


def _strict_clause(text: str) -> str | None:
    """The one clause of a spoken transcript that a hosted model may see.

    Exactly one clause must read as a request (a question, or a request word
    first), including when the transcript is a single clause; asides around
    it stay on the laptop and clauses are never joined. None (the caller
    asks for a repeat instead of guessing) when no clause or several read as
    a request, when another clause qualifies or corrects it ("only if",
    "unless", "actually"), or when any clause cancels ("cancel that",
    "forget it"), since dropping that would change the request."""
    heard, cancelled = _heard(text)
    parts = _amended(heard)
    # A reversal sends nothing (see _heard).
    if parts is None or cancelled or (len(parts) > 1 and any(_CANCEL.search(p) for p in parts)):
        return None
    requests = [p for p in parts if _is_request(p)]
    if len(requests) != 1:
        return None
    if any(_QUALIFIER.match(p) for p in parts if p is not requests[0]):
        return None
    return requests[0]


# Words that only join one request to the next ("…and then turn it down").
_JOINER = re.compile(
    r"^(?:(?:and|then|also|next|after that|and then|and also|y|luego|después|despues|también|tambien|y luego)[,\s]+)+",
    re.I,
)
# "play some music and turn the volume down": two requests in one sentence.
_AND = re.compile(r",?\s+(?:and then|and also|and|then|y luego|y)\s+|,\s+(?=\S)", re.I)
# A second half that points back at the first ("find the file and open it")
# only makes sense with it: such a sentence stays whole.
_POINTS_BACK = re.compile(r"\b(?:it|its|that|this|them|those|these|there|one|lo|la|los|las|eso|esto|ahí|ahi)\b", re.I)
MAX_REQUESTS = 3
# The only words that may run into a request with just a comma between: the
# speaker thinking aloud. A closed list, matched whole.
_THINKING = re.compile(
    _FILLER + r"(?:(?:so )?(?:i was (?:just )?thinking|i think|i guess|i wonder|you know|let me think|let me see|"
    r"let's see|yeah|yes|yep|hmm+|mm+|honestly|a ver|estaba pensando|pues nada|ya sabes)?)[.!]?",
    re.I,
)
# A sentence that opens as a question is one question, whatever it mentions.
_ASKS = re.compile(
    r"^" + _FILLER + r"(?:what|what's|whats|who|who's|whose|when|where|which|why|how|is|are|was|were|will|do|does|"
    r"did|should|translate|qué|que|quién|quien|cuándo|cuando|dónde|donde|cuál|cual|cómo|como|por qué|traduce|"
    # Asked sideways it is still one question ("I was wondering how to
    # pause and open Firefox" is not a request to open Firefox).
     + _WONDER + r")\b",
    re.I,
)


def _halves(part: str) -> list[str]:
    """A sentence as its requests: split at "and" / "then" / a comma only
    where every piece reads as a request by itself and none points back at
    an earlier one ("rock and roll", "find it and open it" stay whole)."""
    if _QUOTED.search(part):
        return [part]  # words inside a quotation are never requests of their own
    if _ASKS.match(part):
        # A question about "mute and play music" is one question. Only a
        # weather question in the fixed grammar is known to end where a
        # request follows it ("…in London tomorrow and play some music?").
        left, _, right = part.rpartition(" and ")
        # Without a reason: in "… because we might go out and play some
        # music" the last words belong to the reason, not to a request.
        if left and weather_place(left, reason=False) and _ACTION.match(right) and not _POINTS_BACK.search(right):
            return [left, right]
        return [part]
    pieces = [p.strip(" ,") for p in _AND.split(part) if p and p.strip(" ,")]
    if len(pieces) < 2 or not _is_request(pieces[0]) or not all(_REQUEST.match(p) for p in pieces[1:]):
        return [part]  # "…in London and Madrid?" is one question
    if any(_POINTS_BACK.search(p) for p in pieces[1:]):
        return [part]
    return pieces


def spoken_requests(text: str) -> list[str] | None:
    """Every request in a spoken transcript, in the order said, for a client
    that runs them one after another (Sergio, 17 Dec: "run each request in
    order"). At most MAX_REQUESTS; later ones are dropped. The chatter
    around them stays on the laptop, and each request is handled alone, so
    no hosted model sees more than one clause at a time (#173). None under
    the same rules as spoken_clause: nothing that reads as a request, a
    clause that qualifies or corrects another, or a cancellation."""
    heard, cancelled = _heard(text)
    amended = _amend(heard)
    if amended is None or cancelled:
        return None
    parts, split_off = amended
    if len(parts) > 1 and any(_CANCEL.search(p) for p in parts):
        return None
    requests = []
    for part in parts:
        # "Then turn it down" is a request behind a joiner.
        joined = _JOINER.sub("", part)
        # "And tomorrow?" keeps its "and": that is what marks a follow-up.
        if joined != part and _is_request(joined) and follow_up(part) is None:
            part = joined
        if not _is_request(part):
            if _QUALIFIER.match(part):
                return None
            # Chatter that runs into the request with only a comma between
            # ("I was thinking, um, play some house music"): the request is
            # what follows the comma.
            cut = next((m for m in re.finditer(r",\s+", part) if _REQUEST.match(part[m.end() :])), None)
            if cut is None or _QUOTED.search(part):
                continue  # chatter; a clause that quotes something is never cut
            before = [p.strip() for p in part[: cut.start()].split(",")]
            if any(_QUALIFIER.match(p) for p in before):
                return None  # "that was good, no, play it again"
            # A piece that is only a filler word ("Um") has lost the comma
            # the filler pattern ends on: give it its separator back.
            if not all(_THINKING.fullmatch(p) or _THINKING.fullmatch(p + " ") for p in before):
                # Anything else in front may report or reject the words that
                # follow ("My friend said, turn it down", "I was told not
                # to, open Firefox"): not a request of the user's.
                continue
            part = part[cut.end() :]
        requests.extend(_halves(part))
    # A correction split from the action after it stands only when the two
    # are all that was asked: counted here, on the requests as extracted,
    # before the cap could drop one that clashes (Codex on #573).
    if split_off and len(requests) != 2:
        return None
    return requests[:MAX_REQUESTS] or None


def route(reply: str) -> tuple[str, str]:
    """("search", query) / ("answer", text) / ("shop", item words) / ("do", command) /
    ("none", "") / ("act", "") from the router's line."""
    line = reply.strip().splitlines()[0].strip() if reply.strip() else ""
    head, _, rest = line.partition(" ")
    head = head.strip().upper().rstrip(":")
    rest = rest.strip().strip('"').strip()
    if head == "SEARCH" and rest:
        return "search", rest[:300]
    if head == "ANSWER" and rest:
        return "answer", rest[:600]
    if head == "SHOP" and rest:
        return "shop", rest[:200]
    if head == "DO" and rest:
        return "do", rest[:120]
    if head == "NONE":
        return "none", ""
    return "act", ""


def results_text(results: list[web.Result]) -> str:
    return "\n".join(f"[{i}] {r.title}\n{r.url}\n{r.snippet}" for i, r in enumerate(results, 1))


def results_answer(query: str, results: list[web.Result]) -> str:
    """Shown when the results came back but no answer could be written."""
    top = "; ".join(r.title for r in results[:3] if r.title)
    return f"Top results for “{query}”: {top}" if top else f"No web results for “{query}”."


# Weather questions only (#216), in a narrow grammar, searched while the
# router decides. The search never carries the clause: only a query built
# from a place in a fixed list of public city names and a recognised day
# (Codex reviews of #228). A person, a project or any other name waits for
# the router, as do all other requests.
_CITIES = (
    "London",
    "Manchester",
    "Birmingham",
    "Liverpool",
    "Leeds",
    "Glasgow",
    "Edinburgh",
    "Bristol",
    "Cardiff",
    "Belfast",
    "Dublin",
    "Oxford",
    "Cambridge",
    "Brighton",
    "Paris",
    "Lyon",
    "Marseille",
    "Nice",
    "Berlin",
    "Munich",
    "Hamburg",
    "Frankfurt",
    "Amsterdam",
    "Brussels",
    "Lisbon",
    "Porto",
    "Rome",
    "Milan",
    "Venice",
    "Florence",
    "Naples",
    "Vienna",
    "Zurich",
    "Geneva",
    "Prague",
    "Warsaw",
    "Budapest",
    "Copenhagen",
    "Stockholm",
    "Oslo",
    "Helsinki",
    "Athens",
    "Istanbul",
    "Madrid",
    "Barcelona",
    "Valencia",
    "Sevilla",
    "Seville",
    "Málaga",
    "Malaga",
    "Bilbao",
    "Zaragoza",
    "Granada",
    "Córdoba",
    "Cordoba",
    "Alicante",
    "Murcia",
    "Palma",
    "Ibiza",
    "Toledo",
    "Salamanca",
    "Santander",
    "Oviedo",
    "Gijón",
    "Valladolid",
    "Pamplona",
    "Logroño",
    "Vigo",
    "Cádiz",
    "Almería",
    "Tenerife",
    "Marbella",
    "Montevideo",
    "Santiago",
    "Lima",
    "Bogotá",
    "Bogota",
    "Caracas",
    "Quito",
    "Asunción",
    "Guadalajara",
    "Monterrey",
    "Havana",
    "Chicago",
    "Boston",
    "Miami",
    "Washington",
    "Seattle",
    "Toronto",
    "Montreal",
    "Vancouver",
    "Tokyo",
    "Seoul",
    "Beijing",
    "Shanghai",
    "Singapore",
    "Bangkok",
    "Dubai",
    "Sydney",
    "Melbourne",
    "Cairo",
    "Marrakesh",
    "Buenos Aires",
    "La Paz",
    "Mexico City",
    "Ciudad de México",
    "La Habana",
    "São Paulo",
    "Rio de Janeiro",
    "New York",
    "Los Angeles",
    "San Francisco",
    "Hong Kong",
    "Cape Town",
    "San Sebastián",
    "Las Palmas",
)
_PLACES = {name.casefold(): name for name in _CITIES}
_WHEN = {
    "today": "today",
    "tonight": "tonight",
    "tomorrow": "tomorrow",
    "this weekend": "this weekend",
    "hoy": "hoy",
    "esta noche": "esta noche",
    "mañana": "mañana",
    "manana": "mañana",
    "este fin de semana": "este fin de semana",
}
_WEATHER_EN = re.compile(
    r"(?:what(?:'s| is)|how(?:'s| is)) the weather(?: like)?(?: going to be(?: like)?)? (?:in|for) (?P<rest>.+)"
    r"|will it (?:rain|snow) in (?P<rest2>.+)"
    # After a lead-in: "I wonder what the weather is like in Paris".
    r"|(?:what|how) the weather(?:'s| is)(?: like)? (?:in|for) (?P<rest3>.+)",
    re.I,
)
# How a spoken weather question is wrapped: filler and a lead-in before it,
# a reason after it. Neither changes the city or the day asked about.
_WEATHER_LEAD = re.compile(
    r"^(?:(?:please|hey|ok|okay|so|um|uh|well|cachivache|oye|por favor)[,\s]+)*"
    r"(?:(?:i was (?:just )?wondering|i wonder|i'm wondering|im wondering|do you know|can you tell me|"
    r"could you tell me|tell me)[,\s]+(?:if |whether )?)?",
    re.I,
)
# Only a plain reason is dropped. One that goes on to anything else (a
# comma, a joiner, a correction, a second question: "… because we might go
# out, actually make that Paris", "… porque quiero salir, pon música") is
# kept, so the whole clause goes to the router or is asked again.
_WEATHER_REASON = re.compile(
    r",?\s+(?:because|'cause|cause|cos|porque|ya que)\s"
    r"(?:(?!\b(?:and|then|also|but|or|actually|instead|please|y|o|luego|pero|también|tambien|mejor)\b)[^,;:?¿!¡.])+$",
    re.I,
)


def _weather_question(clause: str, *, reason: bool = True):
    """(match, Spanish?) of the weather grammar in a spoken clause, or None.
    `reason=False`: a trailing reason is not dropped (the question must
    end at the city or the day)."""
    text = clause.strip().lstrip("¿¡").rstrip("?.!").strip().replace("\u2019", "'")
    text = _WEATHER_LEAD.sub("", text, count=1)
    plain = text
    why = _WEATHER_REASON.search(text) if reason else None
    # Speech often has no punctuation: a reason holding any word that
    # corrects or qualifies ("… wait make that Paris", "… no en Barcelona")
    # is not dropped either.
    if why and not _QUALIFIES.search(why.group()):
        plain = text[: why.start()].rstrip("?.!, ")
    for candidate in dict.fromkeys((plain, text)):
        for grammar, spanish in ((_WEATHER_EN, False), (_WEATHER_ES, True)):
            m = grammar.fullmatch(candidate)
            if m:
                rest = next((v for v in m.groupdict().values() if v), "")
                return " ".join(rest.split()).casefold(), spanish
    return None


_WEATHER_ES = re.compile(r"(?:qué tiempo (?:hace|hará|va a hacer)|(?:va a llover|lloverá)) en (?P<rest>.+)", re.I)


_FORECAST_WHEN = frozenset({"", "today", "hoy", "tomorrow", "mañana"})


def weather_place(clause: str, *, reason: bool = True) -> tuple[str, str, bool] | None:
    """(listed city, day word or "", Spanish?) for a weather question in the
    narrow grammar about a listed city, else None. Same grammar as early_query."""
    found = _weather_question(clause, reason=reason)
    if found is None:
        return None
    rest, spanish = found
    when = ""
    for phrase in sorted(_WHEN, key=len, reverse=True):
        if rest.endswith(" " + phrase):
            rest, when = rest[: -len(phrase) - 1], _WHEN[phrase]
            break
    place = _PLACES.get(rest)
    # The forecast covers now and tomorrow; "tonight" or "this weekend"
    # stay on the web path rather than show the wrong hours.
    if not place or when not in _FORECAST_WHEN:
        return None
    return place, when, spanish


# A slip of the tongue put right in the next sentence: "What's the weather
# in Madrid? Wait, make that Paris." Only after a weather question in the
# fixed grammar, and only when the whole next clause is a correction word
# and a listed city or a recognised day: the question is asked again with
# that city or day and the correction is spent. The city must be written
# as a name ("No, Nice." but not "No, nice."). Anything else after a
# question ("No, play some music", "Actually never mind", a place that is
# not listed) still asks for a repeat.
_FIX = re.compile(
    r"(?:(?:um|uh|oh|ah|eh)[,\s]+)*"
    r"(?P<lead>(?:(?:wait|no|nope|sorry|actually|espera|perdón|perdon|mejor|bueno no)[,\s]+)*)"
    r"(?P<verb>(?:(?:make (?:that|it)|i mean|i meant|quiero decir|quise decir)[,\s]+)?)"
    r"(?:(?:in|for|en|para)\s+)?(?P<rest>[^\W\d_][\w' -]{0,40})",
    re.I,
)


# A clause that sets out to correct the weather question before it. One
# that cannot be rebuilt ("Make that Springfield", "Quise decir Paris y pon
# música") is never a request or an aside of its own: nothing is carried
# out and the user is asked again. "Make it louder" is not one.
_FIX_OPENS = re.compile(
    r"(?i:(?:(?:um|uh|oh|ah|eh)[,\s]+)*)"
    r"(?:(?i:(?:wait|no|nope|sorry|actually|espera|perdón|perdon|mejor|bueno no|"
    r"i mean|i meant|quiero decir|quise decir)\b)"
    # However it is written ("Make that paris", "Make it, tomorrow"); only
    # "make it" before a word that changes the sound or the screen is a
    # request of its own.
    r"|(?i:make that\b|make it\b(?![,\s]+(?:(?:a (?:little |bit )?|much |way )?"
    r"(?:louder|quieter|lower|higher|bigger|smaller|brighter|darker|full ?screen|stop)\b))))"
)


def _fixed(asked: tuple[str, str, bool], text: str) -> str | None:
    """The weather question `asked` again with the city or day that the
    correction `text` names, or None when `text` is not such a correction."""
    m = _FIX.fullmatch(text.strip().rstrip("?.!").strip())
    if not m or not (m.group("lead") or m.group("verb")):
        return None
    place, when, spanish = asked
    named = m.group("rest")[:1].isupper()
    rest = " ".join(m.group("rest").split()).casefold()
    if rest in _WHEN:
        rest, day = place.casefold(), _WHEN[rest]
    else:
        rest, day = _split_when(rest) if named else ("", "")
    if rest not in _PLACES or (day or when) not in _FORECAST_WHEN:
        return None
    tail = " ".join(w for w in (_PLACES[rest], day or when) if w)
    return f"¿Qué tiempo hace en {tail}?" if spanish else f"What's the weather in {tail}?"


# Whisper often writes a correction and the request after it as one
# sentence: "No, Paris, and play some jazz." (ThinkPad round 17).
_THEN = re.compile(r",?\s+(?:and then|and also|and|then|y luego|y)\s+", re.I)


def _amended(parts: list[str]) -> list[str] | None:
    """`parts` with a weather question and the correction that follows it
    merged into the corrected question. None when a correction of it
    starts and cannot be rebuilt: the whole utterance asks for a repeat."""
    amended = _amend(parts)
    return amended[0] if amended else None


def _amend(parts: list[str]) -> tuple[list[str], bool] | None:
    """(_amended's parts, whether the last one is an action split off a
    correction). With such a split the utterance may hold nothing else
    that is a request: spoken_requests checks that on what it extracts."""
    out: list[str] = []
    joined = False
    for at, part in enumerate(parts):
        asked = weather_place(out[-1], reason=False) if out else None
        if asked:
            fixed = _fixed(asked, part)
            if fixed:
                out[-1] = fixed
                continue
            # The correction, then an action that needs nothing from the
            # question (the closed list a weather question may be followed
            # by): two requests. Only as the last thing said and only one
            # action, with no joiner or comma inside it: anything more
            # ("…and play some music, open Firefox", a later "Pause.") could
            # undo or add to it, so the whole utterance is asked again.
            cut = _THEN.search(part) if at == len(parts) - 1 else None
            fixed = _fixed(asked, part[: cut.start()]) if cut else None
            then = part[cut.end() :].strip() if cut else ""
            one = "," not in then and not _AND.search(then)
            if fixed and one and _ACTION.match(then) and not _POINTS_BACK.search(then):
                out[-1] = fixed
                out.append(then)
                joined = True
                continue
            if _FIX_OPENS.match(part.strip()):
                return None
        out.append(part)
    return out, joined


# Words that tie a question to the screen or to the person asking. Such a
# question waits for the router before anything goes to the search service.
_PERSONAL = re.compile(
    r"\b(?:i|i'm|i've|i'd|me|my|mine|we|our|ours|us|here|screen|window|page|tab|file|email|message|"
    r"yo|mi|mis|me|nos|nuestro|nuestra|aquí|aqui|pantalla|ventana|página|pagina|correo|mensaje)\b",
    re.I,
)
# Nothing that looks like a secret or an identifier is searched early: a
# run of digits, or words for codes, sign-ins, money accounts and addresses.
_SENSITIVE = re.compile(
    r"\d{4,}|\b(?:code|codes|password|passcode|pin|otp|token|key|secret|login|log in|sign in|account|"
    r"clipboard|link|url|address|phone|number|card|bank|iban|ssn|passport|invoice|salary|"
    r"código|codigo|contraseña|clave|cuenta|portapapeles|enlace|dirección|direccion|teléfono|telefono|"
    r"número|numero|tarjeta|banco|pasaporte|factura|sueldo)\b",
    re.I,
)
_HOW_MUCH_ES = re.compile(r"cu[aá]nt[oa]s?\b", re.I)
EARLY_SEARCH_MAX = 160


# A request to translate carries the text itself ("translate Acme deal postponed
# into Spanish"): it opens like a question for the router, but it is a command,
# and its words must not reach the search service before the router has decided.
_TRANSLATION = re.compile(
    r"\b(?:translat\w*|traduc\w*|tradúc\w*|how (?:do|would|can) (?:you|i|we) say|c[oó]mo se dice)\b", re.I
)


def early_search(clause: str) -> str | None:
    """The words to search for while the router is still deciding, or None.

    Only a question in the user's own words (it opens with a question word),
    short, with nothing that points at the screen, at an earlier request or
    at the person asking. For those the router nearly always says SEARCH or
    ANSWER, and the search (0.2 to 0.7 s on the ThinkPad) is the wait the
    answer model starts after. The clause is the one accepted request, which
    the web search service is already named for (session.created
    web_search); a request to do something never qualifies."""
    text = " ".join(clause.split()).lstrip("¿¡ ")
    if not text or len(text) > EARLY_SEARCH_MAX or not (_ASKS.match(text) or _HOW_MUCH_ES.match(text)):
        return None
    if _TRANSLATION.search(text):
        return None  # the words to translate are the user's own text, not a thing to look up
    if _POINTS_BACK.search(text) or _PERSONAL.search(text) or _QUOTED.search(text) or _SENSITIVE.search(text):
        return None
    return text.rstrip("?.! ").strip() or None


def early_query(clause: str) -> str | None:
    """The Brave query to run while the router decides, or None. Only a
    weather question in a fixed grammar about a listed city qualifies, and
    the query is rebuilt from the city's listed name and a recognised day;
    anything else waits for the router."""
    found = _weather_question(clause)
    if found is None:
        return None
    rest, spanish = found
    when = ""
    for phrase in sorted(_WHEN, key=len, reverse=True):
        if rest.endswith(" " + phrase):
            rest, when = rest[: -len(phrase) - 1], _WHEN[phrase]
            break
    place = _PLACES.get(rest)
    return " ".join(p for p in ("tiempo" if spanish else "weather", place, when) if p) if place else None


# A short follow-up to the previous question: "what about in Madrid?",
# "and tomorrow?", "¿y en Madrid?". Only the subject after the lead words is
# taken; the previous question gives it its meaning (17 Dec: "what about in
# Madrid?" after a London weather card went to the screen planner, 14 s).
_FOLLOW_LEAD = r"(?:(?:ok|okay|so|um|uh|right|hmm|vale|bueno)[,\s]+)*"
_FOLLOW_UP = re.compile(
    _FOLLOW_LEAD
    + r"(?:(?:(?:and )?(?:what|how) about|y qué tal|y que tal|qué tal|que tal)\s+(?:(?:in|for|at|en|para)\s+)?"
    r"|(?:and|y)\s+(?:in|for|at|en|para)\s+)"
    r"(?P<subject>[^\W\d_][\w' -]{0,59})",
    re.I,
)
FOLLOW_UP_TTL_S = 5 * 60  # an earlier question is the context of a follow-up for five minutes


def follow_up(clause: str) -> str | None:
    """The subject of a short follow-up ("Madrid" in "what about in
    Madrid?", "tomorrow" in "and tomorrow?"), or None when the clause is
    not one. After a bare "and"/"y" only a place preposition or a
    recognised day counts: "and open Firefox" is a request of its own."""
    text = clause.strip().lstrip("¿¡").rstrip("?.!").strip()
    m = _FOLLOW_UP.fullmatch(text)
    if not m:
        bare = re.fullmatch(_FOLLOW_LEAD + r"(?:and|y)\s+(?P<when>.+)", text, re.I)
        when = " ".join(bare.group("when").split()).casefold() if bare else ""
        return when if when in _WHEN else None
    subject = " ".join(m.group("subject").split())
    return subject if len(subject.split()) <= 4 else None


def _weather_parts(query: str) -> tuple[str, str] | None:
    """(word, day) of a weather query made only of the word, a listed city
    and an optional recognised day ("weather London today"), else None: a
    query with anything more ("next week", a date) keeps the router, which
    can carry that over."""
    word, _, rest = " ".join(query.split()).casefold().partition(" ")
    if word not in ("weather", "tiempo") or not rest:
        return None
    when = ""
    for phrase in sorted(set(_WHEN.values()), key=len, reverse=True):
        if rest.endswith(" " + phrase):
            rest, when = rest[: -len(phrase) - 1], phrase
            break
    return (word, when) if rest in _PLACES else None


def _split_when(rest: str) -> tuple[str, str]:
    """("Madrid", "today") from the "Madrid today" of a rebuilt weather query."""
    for phrase in sorted(set(_WHEN.values()), key=len, reverse=True):
        if rest.endswith(" " + phrase):
            return rest[: -len(phrase) - 1], phrase
    return rest, ""


def follow_up_query(previous: str, subject: str) -> str | None:
    """A weather search rebuilt for a follow-up about a listed city, or None.
    The previous question must be a weather question in the fixed grammar
    (or the query built from one): only its word and day are kept, the place
    comes from the closed city list, so nothing else said ever reaches Brave
    on this path and no date the user gave is dropped."""
    parts = _weather_parts(early_query(previous) or previous)
    if parts is None:
        return None
    word, when = parts
    rest = subject.casefold()
    for phrase in sorted(_WHEN, key=len, reverse=True):
        if rest == phrase:
            # "and tomorrow?": a new day for the same listed city.
            _, _, tail = " ".join((early_query(previous) or previous).split()).partition(" ")
            place = _PLACES.get(_split_when(tail.casefold())[0])
            return " ".join((word, place, _WHEN[phrase])) if place else None
        if rest.endswith(" " + phrase):
            rest, when = rest[: -len(phrase) - 1], _WHEN[phrase]
            break
    place = _PLACES.get(rest)
    return " ".join(p for p in (word, place, when) if p) if place else None


def with_previous(previous: str, request: str) -> str:
    """What the router and the answer model see for a follow-up."""
    return f"Previous question: {previous}\nFollow-up: {request}"


# Shop names as spoken, misheard spellings included (shop/brands.py).
SHOP_ALIASES = SPOKEN
# ASCII-only case folding for the shop token: under re.I, Unicode "İ" and
# "ı" match "i", and no lookup key exists for them (Codex review on #328).
_SHOP = r"(?a:" + "|".join(sorted(SHOP_ALIASES, key=len, reverse=True)) + r")"
_SHOPS = rf"{_SHOP}(?:(?:\s*,\s*|\s+(?:or|and|o|y)\s+){_SHOP})*"
_ITEM = r"(?P<item>[^\W\d_]+(?:[\s'-][^\W\d_]+){0,5})"
# "Let's buy some jackets in Zara" (Sergio, 17 Dec) is a request to see the
# items: SHOP only ever searches and shows cards, it never buys.
_WANT_EN = r"(?:let'?s|let us|i want to|i wanna|i'd like to|i would like to|i need to|help me) "
_WANT_ES = r"(?:vamos a|quiero|quisiera|necesito|me gustaría|ayúdame a) "
_SHOP_EN = re.compile(
    rf"(?:can you |could you )?(?:{_WANT_EN})?"
    rf"(?:(?:(?:find|show|get|buy)(?: me)?|(?:search|look|shop|go shopping) for|look at|see|browse) )?"
    rf"(?:(?:a pair of|an|a|some|new) )?{_ITEM}"
    rf" (?:on|at|from|in) (?P<shops>{_SHOPS})",
    re.I,
)
_SHOP_ES = re.compile(
    rf"(?:{_WANT_ES})?"
    rf"(?:(?:búscame|buscame|busca|buscar|enséñame|enseñame|muéstrame|muestrame|comprar|compra|cómprame|ver|mirar) )?"
    rf"(?:(?:un|una|unos|unas) )?{_ITEM}"
    rf" (?:en|de) (?P<shops>{_SHOPS})",
    re.I,
)

# Garment first, no shop named (Sergio, 17 Dec: "garment specific, not store
# specific"): "find me a black jacket" searches his three shops. With no shop
# to anchor it, a request word is required, so a bare "jeans" in a ramble
# still goes to the router.
_ANY_EN = re.compile(
    rf"(?:can you |could you )?(?:"
    rf"(?:{_WANT_EN})?(?:(?:find|show|get|buy)(?: me)?|(?:search|look|shop|go shopping) for|look at|see|browse)"
    rf"|i want|i need|i'd like|i would like|i'm looking for|i am looking for) "
    rf"(?:(?:a pair of|an|a|some|new) )?{_ITEM}",
    re.I,
)
_ANY_ES = re.compile(
    rf"(?:(?:{_WANT_ES})?(?:búscame|buscame|busca|buscar|enséñame|enseñame|muéstrame|muestrame|comprar|compra|cómprame|ver|mirar)"
    rf"|quiero|quisiera|necesito|busco) "
    rf"(?:(?:un|una|unos|unas) )?{_ITEM}",
    re.I,
)


# Only a request for one of these (a closed list, English and Spanish)
# skips the router; "find me the return policy on Zara" still goes to it.
_GARMENTS = frozenset(
    """jacket coat trench blazer overshirt shirt t-shirt tee top polo sweater jumper knit cardigan
    hoodie sweatshirt gilet vest parka puffer jeans trousers pants chinos joggers shorts skirt dress
    suit sneakers trainers shoes boots loafers sandals heels bag backpack belt scarf hat cap beanie
    socks gloves sunglasses chaqueta cazadora abrigo gabardina americana sobrecamisa camisa camiseta
    jersey sudadera chaleco vaqueros pantalón pantalones falda vestido traje zapatillas zapatos botas
    mocasines sandalias bolso mochila cinturón bufanda gorro gorra sombrero calcetines guantes gafas""".split()
)


# Every other word of the item must be a known modifier (colour, material,
# fit, style), so nothing personal or unrelated ever becomes a shop search.
_MODIFIERS = frozenset(
    """black white navy blue red green grey gray beige brown cream ecru khaki olive pink yellow orange
    purple sage camel ivory charcoal tan burgundy dark light pale wool woollen cotton linen leather
    suede denim cashmere silk knitted corduroy fleece nylon slim straight wide relaxed oversized
    cropped regular skinny fitted tailored long short warm waterproof rain winter summer spring
    autumn casual formal smart running basic plain striped check checked quilted padded bomber biker
    chelsea high low crew v-neck zip hooded trench double-breasted men's mens women's womens
    negro negra blanco blanca azul marino rojo roja verde gris marrón crema rosa amarillo amarilla
    naranja morado morada beis caqui oscuro oscura claro clara lana algodón lino cuero piel ante
    seda pana ajustado ajustada ancho ancha recto recta largo larga corto corta ligero ligera
    acolchado acolchada impermeable invierno verano básico básica liso lisa rayas cuadros punto
    hombre mujer de con""".split()
)


def _known(word: str, words: frozenset) -> bool:
    for form in (word, word.removesuffix("s"), word.removesuffix("es")):
        if form in words:
            return True
    return False


def _garment(item: str) -> bool:
    """A recognised clothing or accessory request: at least one garment word
    and nothing but garment words and known modifiers."""
    words = item.casefold().split()
    return any(_known(w, _GARMENTS) for w in words) and all(
        _known(w, _GARMENTS) or _known(w, _MODIFIERS) for w in words
    )


# Mishearings seen on the ThinkPad's Whisper (17 Dec), corrected only inside
# a clothing phrase that then reads as clothing. A closed list: any other
# unknown word (a name, "no", "cancel", "sin") still keeps the request out
# (Codex review on #333).
_HEARD = {
    "sim": "slim",
    "crinch": "trench",
    "trinch": "trench",
    "crinchcoat": "trench coat",
    "trinchcoat": "trench coat",
    "wallcoat": "wool coat",
}


# Only an explicit request to take a photo of him: the verb is "take" (or
# "snap", "photograph me"), never "get", "show" or "find" (those can mean
# photos that already exist), and never a bare "shot".
_PHOTO_EN = re.compile(
    r"(?:can you |could you |will you )?(?:let's |lets )?"
    r"(?:(?:take|snap) (?:my|a|some|the|a few|three)(?: new)? (?:pictures?|photos?|portraits?)(?: of (?:me|myself))?"
    r"|(?:take|snap) me a (?:picture|photo)|photograph me)"
    r"(?: (?:now|again|for (?:the|my) (?:studio|avatar|wardrobe|profile)))?",
    re.I,
)
_PHOTO_ES = re.compile(
    r"(?:puedes |podrías |podrias )?"
    r"(?:hazme|házme|tómame|tomame|sácame|sacame|échame|echame)"
    r" (?:una|unas|mi|mis|la|las|tres|otra) (?:fotos?|fotografías?|fotografias?)(?: mía| mia| de mí| de mi)?"
    r"(?: (?:ahora|otra vez))?",
    re.I,
)


def early_photo(clause: str) -> bool:
    """True for a request to take his picture, in a fixed grammar ("take my
    picture", "can you take some photos of me", "hazme una foto"). Such a
    request can only start the hands-free capture (studio/shoot.py), so no
    model is asked and nothing about it leaves the machine."""
    text = clause.strip().lstrip("¿¡").rstrip("?.!").strip()
    text = re.sub(r"^(?:(?:please|hey|ok|okay|so|um|uh|cachivache|oye|por favor)[,\s]+)+", "", text, flags=re.I)
    text = re.sub(r"[,\s]+(?:please|por favor)$", "", text, flags=re.I)
    return bool(_PHOTO_EN.fullmatch(text) or _PHOTO_ES.fullmatch(text))


_ORD = {
    "first": 0, "1st": 0, "one": 0, "1": 0, "second": 1, "2nd": 1, "two": 1, "2": 1, "third": 2, "3rd": 2, "three": 2,
    "3": 2, "fourth": 3, "4th": 3, "four": 3, "4": 3, "fifth": 4, "5th": 4, "five": 4, "5": 4, "sixth": 5, "6th": 5,
    "six": 5, "6": 5, "last": -1,
    "primero": 0, "primera": 0, "primer": 0, "uno": 0, "segundo": 1, "segunda": 1, "dos": 1, "tercero": 2,
    "tercera": 2, "tercer": 2, "tres": 2, "cuarto": 3, "cuarta": 3, "cuatro": 3, "quinto": 4, "quinta": 4, "cinco": 4,
    "último": -1, "última": -1, "ultimo": -1, "ultima": -1,
}  # fmt: skip
_ORD_EN = r"first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|last"
_NUM_EN = r"one|two|three|four|five|six|[1-6]"
_THING_EN = (
    rf"(?:(?P<it>it|that|this|that one|this one)|the (?P<ord>{_ORD_EN})(?: (?P<noun>[a-z-]+(?: [a-z-]+)?))?"
    rf"|(?:number|item) (?P<num>{_NUM_EN}))"
)
# Only "try … on": the words for putting clothes on to see them. Not "put"
# or "ponme" (music, lists), and never a bare verb with nothing to try.
_TRYON_EN = re.compile(
    r"(?:can you |could you |can i |let me |i want to |i'd like to |i would like to |let's |lets )?"
    rf"(?:try {_THING_EN} on(?: me)?|try on {_THING_EN.replace('P<', 'P<b_')})",
    re.I,
)
_ORD_ES = r"primero|primera|primer|segundo|segunda|tercero|tercera|tercer|cuarto|cuarta|quinto|quinta|último|última|ultimo|ultima"
_TRYON_ES = re.compile(
    r"(?:quiero |quisiera |puedo |déjame |dejame )?"
    r"(?:(?:pruébame|pruebame|probarme)(?P<it>lo|la)"
    rf"|(?:pruébame|pruebame|probarme) (?:el|la) (?:(?P<ord>{_ORD_ES})|número (?P<num>uno|dos|tres|cuatro|cinco|[1-6])))",
    re.I,
)


def early_tryon(clause: str) -> int | None:
    """Which product of the last shop card to try on (0 = first, -1 = last),
    for a request in a fixed grammar ("try on the second one", "try it on",
    "try the last jacket on", "pruébame el primero"); None for anything
    else. A thing named after the position must be "one", "item" or clothing
    ("try on the first song" is not a try-on). Such a request can only start
    a try-on, so no router is asked; because it sends his photo to the
    try-on provider, anything short of this grammar is not one."""
    text = clause.strip().lstrip("¿¡").rstrip("?.!").strip()
    text = re.sub(r"^(?:(?:please|hey|ok|okay|so|um|uh|cachivache|oye|por favor)[,\s]+)+", "", text, flags=re.I)
    text = re.sub(r"[,\s]+(?:please|por favor)$", "", text, flags=re.I)
    m = _TRYON_EN.fullmatch(text)
    if m:
        for pre in ("", "b_"):
            noun = m.group(pre + "noun")
            if noun and noun.casefold() not in ("one", "item") and not _garment(noun):
                return None
            word = m.group(pre + "ord") or m.group(pre + "num")
            if word:
                return _ORD[word.casefold()]
            if m.group(pre + "it"):
                return 0
        return None
    m = _TRYON_ES.fullmatch(text)
    if m:
        word = m.group("ord") or m.group("num")
        return _ORD[word.casefold()] if word else 0
    return None


def early_shop(clause: str) -> str | None:
    """The SHOP line for a shopping request in a fixed grammar, or None.
    Either it names at least one of the three shops ("find me a black jacket
    on Zara or Uniqlo", or just "slim jeans on Zara" or "Zara slim jeans"), or it names none and
    starts with a request word ("find me a black jacket", "I want a white
    t-shirt"): then the line is the item alone and all three shops are
    searched. The item must be clothing words only (see _garment), so the
    phrase cannot be anything else. Such a request can only be SHOP, so the
    router is skipped. "Buy" and "let's buy" are in the grammar because he
    says them to see the items; SHOP only searches and shows cards, it never
    buys."""
    text = clause.strip().lstrip("¿¡").rstrip("?.!").strip()
    text = re.sub(r"^(?:(?:please|hey|ok|okay|so|um|uh|cachivache|oye|por favor)[,\s]+)+", "", text, flags=re.I)
    text = re.sub(r"[,\s]+(?:please|por favor)$", "", text, flags=re.I)
    for grammar in (_SHOP_EN, _SHOP_ES):
        m = grammar.fullmatch(text)
        if m:
            item = " ".join(m.group("item").split())
            if not _garment(item):
                fixed = " ".join(_HEARD.get(w.casefold(), w) for w in item.split())
                if not _garment(fixed):
                    return None  # not clearly clothing: the router decides
                item = fixed
            shops = re.findall(_SHOP, m.group("shops"), re.I)
            keys = [SHOP_ALIASES.get(s.lower()) for s in shops]
            if not keys or None in keys:
                return None
            names = " or ".join(dict.fromkeys(k.capitalize() for k in keys))
            return f"{item} on {names}"
    # The shop said first and then only clothing ("Burberry trench coats",
    # which Whisper writes "Burberry, trench coats."): nothing else it could
    # be, and the whole clause must be just that. Clothing words alone, with
    # no shop and no request word, stay with the router.
    m = re.fullmatch(rf"(?P<shop>{_SHOP})[,:]?\s+(?P<item>.+)", text, re.I)
    if m:
        key = SHOP_ALIASES.get(m.group("shop").lower())
        item = " ".join(m.group("item").split())
        if not _garment(item):
            item = " ".join(_HEARD.get(w.casefold(), w) for w in item.split())
        if key and _garment(item):
            return f"{item} on {key.capitalize()}"
    for grammar in (_ANY_EN, _ANY_ES):
        m = grammar.fullmatch(text)
        if m:
            item = " ".join(m.group("item").split())
            if not _garment(item):
                item = " ".join(_HEARD.get(w.casefold(), w) for w in item.split())
            # No shop named: the search runs over all three (parse_query).
            return item if _garment(item) else None
    return None


def _failure(exc: BaseException) -> str:
    """A log-safe name for a failed model call: the exception type, an HTTP
    status and a known provider code only, never the provider's message (it
    can echo the request back)."""
    why = type(exc).__name__
    status = re.search(r"\bHTTP (\d{3})\b", str(exc))
    if status:
        why += f"(HTTP {status.group(1)})"
    if isinstance(exc, ProviderError) and exc.code:  # known identifiers only
        why += f"[{exc.code}]"
    return why


async def _route(provider, system: str, request: str, timeout_s: float, t0: float, partial=None) -> str:
    """The router's reply. A model error gets one more try inside the same
    deadline (17 Dec: two of sixteen spoken requests lost to a router error);
    a timeout or a second failure raises RouteError. So does a reply with
    nothing in it: an empty line is no decision and is never planned. The
    request is sent ROUTE_CALLS times at most, counting the calls started
    beside silent ones (see _first_of_two), in ROUTE_TRIES tries.

    Across the retry the card follows the newer call: `partial` always gets
    the whole answer so far, so the second call's text replaces what the
    failed one had shown; `partial.again` only restarts its timing.

    `partial`: an ANSWER is the router's own text, so it is shown as it is
    written (17 Dec, installed app: a two-sentence answer showed nothing
    but Working for 2.6 s). Called with the answer so far once the reply
    has begun with ANSWER, cut exactly as the finished one is. A SEARCH,
    SHOP or ACT line shows nothing."""
    failed: list[str] = []
    made: list[int] = []
    more = {}
    if partial is not None:

        def growing(so_far: str) -> None:
            kind, text = route(so_far)
            if kind == "answer":
                partial(text, [])

        more = {"on_text": growing}
    try:
        async with asyncio.timeout(timeout_s):
            for attempt in range(ROUTE_TRIES):
                try:
                    return await _first_of_two(provider, system, request, more.get("on_text"), t0, made)
                except TimeoutError:
                    raise  # a slow model is not retried: named once below
                except Exception as exc:
                    failed.append(f"{_failure(exc)}@{(perf_counter() - t0) * 1000:.0f}ms")
                    # Two tries after a model error at most, and never more
                    # than ROUTE_CALLS calls for one request, counting the
                    # calls started beside silent ones.
                    if attempt == ROUTE_TRIES - 1 or len(made) >= ROUTE_CALLS:
                        raise
                    again = getattr(partial, "again", None)
                    if again is not None:
                        again()  # what the failed try wrote is not the next try's
    except Exception as exc:
        if isinstance(exc, TimeoutError):
            failed.append(f"TimeoutError@{(perf_counter() - t0) * 1000:.0f}ms")
        # No decision: report it, never plan.
        raise RouteError("router " + ",".join(failed)) from None
    raise RouteError("router gave no reply")  # pragma: no cover - the loop returns or raises


# A router call that has written nothing by now gets a second, identical
# call beside it; the first of the two to write wins and the other is
# cancelled. ThinkPad round 26: 6 router replies ended at the 4 s limit
# while the usual reply takes 0.35 to 1.4 s, so one stalled call cost the
# whole request. Same provider, same single clause, so the scope of what
# leaves the laptop is the same (#173); each extra call is one more
# disclosure of that clause and one more paid call (two extra at most),
# which is why the total is capped.
# 18 Dec, Sergio's spoken test on the installed app: 7 of about 15 router
# calls needed the second call and 3 requests still failed, so the wait is
# shorter (a reply that is coming has begun well inside it: the usual
# whole reply takes about 0.5 s) and a still silent pair gets one more.
ROUTE_HEDGE_S = 0.9
# Calls to the router for one request, the retry after a model error and
# the call beside a silent one counted together.
ROUTE_CALLS = 3
# Tries after a model error (a second error ends the request).
ROUTE_TRIES = 2


class _NoReply(RuntimeError):
    """The router's stream ended without a word."""


async def _first_of_two(provider, system: str, request: str, on_text, t0: float, made: list[int]) -> str:
    """The router's reply from one call, or from the quickest of several: one
    more starts each time every call so far is silent for ROUTE_HEDGE_S and `made` (one entry per call so
    far for this request) leaves room for another. Only the call that
    wrote first is shown through `on_text`; blank text is not writing. A
    call that fails or ends with nothing never ends the wait while another
    could still reply; the first such failure is raised when none is left."""
    tasks: list[asyncio.Task] = []
    leader: list[int] = []

    def call() -> None:
        me = len(tasks)
        made.append(me)

        def wrote(so_far: str) -> None:
            if not so_far.strip():
                return
            if not leader:
                leader.append(me)
                for other, task in enumerate(tasks):
                    if other != me:
                        task.cancel()
            if leader[0] == me and on_text is not None:
                on_text(so_far)

        tasks.append(asyncio.ensure_future(_complete(provider, system, request, ROUTE_MAX_TOKENS, on_text=wrote)))

    call()
    try:
        error: BaseException | None = None
        waiting = set(tasks)
        while waiting:
            # While every call so far is silent and the cap leaves room,
            # the wait ends after ROUTE_HEDGE_S and one more call starts.
            room = not leader and len(made) < ROUTE_CALLS
            done, waiting = await asyncio.wait(
                waiting, timeout=ROUTE_HEDGE_S if room else None, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                if not leader and len(made) < ROUTE_CALLS:
                    # Times only, never the words.
                    nth = "second" if len(made) == 1 else "third"
                    log(f"router: {nth} call at {(perf_counter() - t0) * 1000:.0f}ms")
                    call()
                    waiting.add(tasks[-1])
                continue
            for task in done:
                if task.cancelled():
                    continue
                if task.exception() is not None:
                    error = error or task.exception()
                elif task.result().strip():
                    return task.result()
                else:
                    error = error or _NoReply()
        raise error or asyncio.CancelledError()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _discard(task) -> None:
    """A search started ahead of the router that the route did not need."""
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _early_or(task, search_now):
    """The results of the search started ahead of the router; when it failed
    or found nothing, the router's own query is searched as before. A Stop or
    the deadline while waiting ends the wait and the search: nothing more is
    searched."""
    if task is not None:
        try:
            # wait() leaves the search alone when this caller is cancelled,
            # so a Stop is told apart from a search that was cancelled.
            await asyncio.wait({task})
        finally:
            if not task.done():
                await _discard(task)
        if not task.cancelled() and task.exception() is None and task.result():
            return task.result()
    return await search_now()


def look_ahead(
    request: str,
    provider,
    brave_key: str | None,
    *,
    today: str,
    search=web.search,
    route_timeout_s: float = 4.0,
    weather: bool = True,
    early_questions: bool = False,
) -> list[str]:
    """Start, on a request heard in the speech so far, the lookups answer()
    would begin with for a fresh request: the router call and the web search
    in the question's own words. answer() takes them by the same keys.
    Nothing is answered, shown or planned here. Returns the kinds started.

    A weather question about a listed city starts its forecast instead
    (tools/weather.py `fetch`), unless a fresh one is already kept.

    Not started: a shop search (the shop cache is its own), and a follow-up,
    which needs the previous question and is rare as a first clause."""
    if follow_up(request) is not None:
        return []
    started: list[str] = []
    place = weather_place(request) if weather else None
    if place:
        # Only the listed city's name leaves, never the words. Nothing is
        # kept from it unless the request is accepted (weather.keep).
        city = place[0]
        if not weather_api.fresh(city) and AHEAD.start(("forecast", city), lambda: weather_api.fetch(city)):
            started.append("forecast")
        return started
    guess = early_query(request) if brave_key else None
    if guess:
        if AHEAD.start(("search", guess), lambda: search(guess, brave_key)):
            started.append("search")
        return started
    if early_shop(request) or early_photo(request) or early_tryon(request) is not None:
        return []
    words = early_search(request) if early_questions and brave_key else None
    if words and AHEAD.start(("search", words), lambda: search(words, brave_key)):
        started.append("search")
    if AHEAD.start(
        ("route", request),
        lambda: _route(provider, ROUTE_PROMPT.format(today=today), request, route_timeout_s, perf_counter()),
    ):
        started.append("route")
    return started


async def answer(
    request: str,
    provider,
    brave_key: str | None,
    *,
    today: str,
    search=web.search,
    route_timeout_s: float = 4.0,
    answer_timeout_s: float = 6.0,
    why: list[str] | None = None,
    speculate: bool = False,
    partial: Callable[[str, list[web.Result]], None] | None = None,
    previous: str | None = None,
    weather: bool = False,
    early_questions: bool = False,
) -> Outcome | None:
    """None: not a question, hand it to the planner (ACT or an unrecognised
    reply). A failed router call raises RouteError. Once the router chose SEARCH the request never goes to the
    planner: a missing key or a failed search raises web.SearchError, and a
    failed answer shows the result titles instead.

    speculate: a weather question in the narrow grammar about a listed city
    (see early_query) is searched with the rebuilt query at once, and the
    router is skipped: it could only pick SEARCH. Saves the router call and
    the search wait from the critical path.

    partial: called (never awaited) once the search results are in, with no
    text yet, then with the answer so far as the answer model writes it (cut
    like the final text), so a card can show it before the model finishes.

    previous: the user's previous question (or its search query), when the
    request is a short follow-up to it (see follow_up). A weather follow-up
    about a listed city is searched at once; any other follow-up goes to the
    router and the answer model together with the previous question.

    early_questions: a plain question (see early_search) is searched in its
    own words while the router decides. SEARCH then uses those results (the
    router's query only when they are empty or failed); any other route
    drops them unread."""
    ms: dict[str, float] = {}
    t0 = perf_counter()
    early = maybe = None

    def find(words: str):
        # A search started on the words so far (look_ahead) is taken here.
        return AHEAD.get(("search", words), lambda: search(words, brave_key))

    subject = follow_up(request) if previous else None
    guess = None
    if subject is not None:
        if speculate and (brave_key or weather):
            guess = follow_up_query(previous, subject)
        parts = guess.split(" ", 1) if guess else []
        place, when = _split_when(parts[1]) if parts else ("", "")
        if weather and place and when in _FORECAST_WHEN:
            # A weather follow-up about a listed city: the same forecast card.
            ms["route"] = (perf_counter() - t0) * 1000
            return Outcome("weather", when, place, ms=ms, spanish=parts[0] == "tiempo")
        if not brave_key:
            guess = None
        request = with_previous(previous, request)
    else:
        # weather: a listed-city weather question becomes a forecast card from a
        # weather API (tools/weather.py), not web snippets (Sergio, 17 Dec).
        spot = weather_place(request) if speculate and weather else None
        if spot:
            ms["route"] = (perf_counter() - t0) * 1000
            return Outcome("weather", spot[1], spot[0], ms=ms, spanish=spot[2])
        guess = early_query(request) if speculate and brave_key else None
    shop = early_shop(request) if speculate and not guess and subject is None else None
    if shop:
        # The fixed shopping grammar (a shop named, or a request word and
        # clothing words only): it can only be SHOP.
        # Saves the router call (552 ms median, 1.4 s p95 on the ThinkPad).
        reply = f"SHOP {shop}"
    elif guess:
        # The narrow weather grammar about a listed city can only be a web
        # question: the router could only say SEARCH, so it is skipped and
        # the search starts at once with the rebuilt query. Saves the whole
        # router call (2.0 s of 4.9 s on the ThinkPad, 17 Dec).
        early = asyncio.create_task(find(guess))
        reply = f"SEARCH {guess}"
    else:
        # A plain question is searched in its own words while the router
        # decides: the two waits overlap instead of adding up.
        words = early_search(request) if early_questions and brave_key and subject is None else None
        maybe = asyncio.create_task(find(words)) if words else None
        growing = None
        if partial is not None:

            def growing(text, results):
                # The router's own ANSWER, as it is written (see _route).
                ms.setdefault("first_text", (perf_counter() - t0) * 1000)
                partial(text, results)

            # A second try starts its text again: the figure is its own.
            growing.again = lambda: ms.pop("first_text", None)

        try:
            # The router call may already be running from the words so far.
            reply = await AHEAD.get(
                ("route", request),
                lambda: _route(provider, ROUTE_PROMPT.format(today=today), request, route_timeout_s, t0, growing),
            )
        except BaseException:
            await _discard(maybe)
            raise
    ms["route"] = (perf_counter() - t0) * 1000
    kind, text = route(reply)
    if kind != "answer":
        # A failed first try may have begun an ANSWER: its time is not the
        # time of whatever the route became.
        ms.pop("first_text", None)
    if kind != "search":
        await _discard(maybe)
    if kind == "answer":
        return Outcome("answer", text, ms=ms)
    if kind == "shop":
        # The caller searches the shops and shows product cards (shop.search).
        return Outcome("shop", "", text, ms=ms)
    if kind == "do":
        # One of the fixed commands, in the router's words: the caller runs
        # it only if the instant phrases accept it (instant.match).
        return Outcome("do", text, ms=ms)
    if kind == "none":
        return Outcome("none", "", ms=ms)
    if kind != "search":
        if why is not None:
            label = "ACT" if reply.strip().upper().startswith("ACT") else "unrecognised route"
            why.append(f"router: {label} after {ms['route']:.0f}ms")
        return None
    if not brave_key:
        raise web.SearchKeyError(web.MISSING_KEY)
    t1 = perf_counter()
    deadline = asyncio.get_running_loop().time() + answer_timeout_s
    try:
        async with asyncio.timeout_at(deadline):
            # The early search already has the query (the router was skipped).
            results = await early if early else await _early_or(maybe, lambda: search(text, brave_key))
    except TimeoutError:
        raise web.SearchError("Brave Search did not answer in time") from None
    ms["search"] = (perf_counter() - t1) * 1000  # only the wait after routing
    if not results:
        return Outcome("search", f"No web results for “{text}”.", text, [], ms)
    t2 = perf_counter()
    if partial:
        partial("", results)
    said = ""
    failed: list[str] = []
    end = asyncio.get_running_loop().time() + answer_timeout_s
    # One retry inside the same deadline: a fast failure or an empty reply
    # (17 Dec: a weather answer came back as result titles) gets a second
    # chance before the titles are shown.
    for _ in range(2):
        parts: list[str] = []
        try:
            async with asyncio.timeout_at(end):
                async for delta in provider.stream(
                    [
                        Message("system", ANSWER_PROMPT.format(today=today, results=results_text(results))),
                        Message("user", request),
                    ],
                    images=(),
                    # The prompt keeps replies to two sentences; the cap
                    # also has to cover the model's reasoning tokens. At 200,
                    # 11 of 61 ThinkPad answer calls stopped with
                    # response.incomplete.max_output_tokens (#297).
                    max_tokens=ANSWER_MAX_TOKENS,
                    **_quick(provider),
                ):
                    parts.append(delta)
                    if partial and delta.strip():
                        if "first_text" not in ms:
                            ms["first_text"] = (perf_counter() - t2) * 1000
                        partial("".join(parts).strip()[:600], results)
            said = "".join(parts).strip()
            if said:
                break
            failed.append("empty")
        except TimeoutError:
            failed.append("TimeoutError")
            break
        except Exception as exc:
            # Only a fixed category and a numeric HTTP status reach the log:
            # a provider's message can echo the request back.
            why_failed = _failure(exc)
            # When it failed and whether text had started tell a slow model
            # from a reply cut short.
            why_failed += f"@{(perf_counter() - t2) * 1000:.0f}ms" + ("+text" if parts else "")
            failed.append(why_failed)
    ms["answer"] = (perf_counter() - t2) * 1000
    return Outcome("search", said[:600] or results_answer(text, results), text, results, ms, failed)
