"""Instant commands: a small grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    abre Spotify | por favor, abre Firefox -> open the named app only (Linux)
    turn the volume to thirty per cent -> volume 30         (Linux)
    set volume to N | volume N [percent] -> volume N        (Linux)
    set volume to thirty percent | volume forty-five per cent -> volume N  (Linux)
    pon el volumen al treinta por ciento | volumen al 30% -> volume 30 (Linux)
    pon el volumen a 30% | cambia el volumen al 30% -> volume 30 (Linux)
    por favor, baja el volumen | volumen al 30%, por favor  (Linux)
    sube el volumen | baja el volumen  -> volume +10 | volume -10  (Linux)
    silencia el sonido | activa el sonido -> volume mute | volume unmute (Linux)
    volume up|down | turn the volume up|down | louder | quieter -> volume +10 | volume -10
    mute | unmute [the sound]  -> volume mute | volume unmute
    switch the audio to X | play the sound through X -> volume output "X"   (Linux)
    turn wi-fi on|off | disconnect from the wi-fi | connect to the X wi-fi -> wifi ...   (Linux)
    por favor, conecta mis auriculares bluetooth | desconecta el altavoz por bluetooth, por favor (Linux)
    connect [to] [my] <device> | disconnect [from] [my] <device>
                               -> bluetooth connect "<device>"   (Linux; paired devices only)
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    scroll down a [full] page | page down | scroll up 2 pages | half a page
                               -> scroll X Y 0 DY   (a page is 85% of the frame height)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-   (ctrl on Windows and Linux)
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)
    another page | one more page -> the same scroll again within 15 s, else one page down

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .act.keys import parse_combo
from .instant_linux import (
    PLANNER,
    VOLUME_ACTIONS_ES,
    VOLUME_STEP,
    as_written,
    audio_request_es,
    spanish_app,
    spanish_bluetooth,
    spanish_volume,
    wifi_request,
)
from .platforms import resolve_platform
from .commands import MAX_TYPE_CHARS, quote

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(
    r"^(?:please\s+|(?:hey|ok|okay)[,\s]+|(?:hey\s+)?(?:freefall|cachivache)[,\s]+|can you\s+|could you\s+)+", re.I
)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
# A recognizer may spell out the amount. Require an explicit percentage for
# words so "volume one" (a book or album) still goes to the planner.
_VOLUME_SET = re.compile(
    r"^(?:set\s+)?(?:the\s+)?volume\s+(?:to\s+)?"
    r"(?:(\d{1,3})\s*(?:%|percent)?|([a-z]+(?:[ -][a-z]+)?)\s+percent)$",
    re.I,
)


def _volume_words() -> dict[str, int]:
    small = (
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen"
    ).split()
    tens = "twenty thirty forty fifty sixty seventy eighty ninety".split()
    levels = {word: n for n, word in enumerate(small)}
    for n, ten in enumerate(tens, start=2):
        levels[ten] = n * 10
        for i, unit in enumerate(small[1:10], start=1):
            levels[f"{ten} {unit}"] = n * 10 + i
    levels["one hundred"] = 100
    return levels


_VOLUME_WORDS = _volume_words()
# The thing being turned: speech often names the music, and speech to text
# hears "the" as "their" ("turn their music down").
_LOUDNESS = r"(?:(?:the|my|their|this|that)\s+)?(?:volume|music|sound|song)"
_A_BIT = r"(?:\s+(?:a\s+(?:little\s+)?bit|a\s+little|slightly|a\s+touch))?"
_VOLUME_STEP = re.compile(
    rf"^(?:(?:turn|put)\s+{_LOUDNESS}\s+(up|down|lower|louder|quieter|softer){_A_BIT}"
    rf"|(?:turn|put)\s+(up|down)\s+{_LOUDNESS}{_A_BIT}"
    rf"|(raise|lower)\s+{_LOUDNESS}{_A_BIT}"
    rf"|(?:make\s+)?{_LOUDNESS}\s+(louder|quieter|softer|lower){_A_BIT}"
    r"|volume\s+(up|down)|(louder|quieter|softer))$",
    re.I,
)
_BLUETOOTH = re.compile(r"^(connect|disconnect)\s+(?:(?:to|from)\s+)?(?:(?:my|the)\s+)?(.+)$", re.I)
# Leave network requests to the planner. Speech can split "Wi Fi" or
# "hot spot", and network names often join words with punctuation.
_NETWORK_WORD = re.compile(r"\b(?:wi[ .-]*fi|hot[ .-]*spot|internet|network|vpn|server|ethernet|lan|ssh)\b", re.I)
_PRONOUNS = {"it", "this", "that", "them"}
MAX_DEVICE_CHARS = 40
_OUTPUT = re.compile(
    r"^(?:(?:switch|change|set|move)\s+(?:the\s+)?(?:audio|sound)(?:\s+output)?\s+to"
    r"|(?:switch|change|set)\s+(?:the\s+)?output\s+to"
    r"|(?:play|send)\s+(?:the\s+)?(?:audio|sound)\s+(?:through|to))"
    r"\s+(?:the\s+|my\s+)?(.+)$",
    re.I,
)
_MUTE = re.compile(r"^(mute|unmute)(?:\s+(?:the\s+)?(?:sound|audio|volume|speakers?))?$", re.I)
_ANOTHER_PAGE = re.compile(r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(double[\s-]?click|right[\s-]?click|click)(?:\s+(?:here|there|it|that))?$", re.I)
_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


@dataclass(frozen=True)
class Intent:
    kind: str  # open | volume | bluetooth | wifi | scroll | press | click | type | repeat
    text: str = ""  # open: the name; type: the text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    app_only: bool = False  # open: never select a same-named folder
    pages: float = 0.0  # scroll: signed pages (down > 0); plan() turns it into pixels of the frame
    remember_outcome: bool = False  # preserve planner follow-ups for newly instant requests
    web: bool = False  # open: `text` is an address the brain itself built
    vouched: bool = False  # open: both readers of the decision step chose this open
    address: str = ""  # open: `text` is a browser he named; it shows this address of the brain's


def _wifi_name_ok(network: str) -> bool:
    """The checks every spoken device name gets, plus no network words."""
    return bool(
        network
        and len(network) <= MAX_DEVICE_CHARS
        and len(network.split()) <= 4
        and _OPEN_NAME.match(network)
        and not _TASKY.search(network)
        and network.lower() not in _PRONOUNS
        and not _ARTICLE.match(network)
        and not re.search(r"\bbluetooth\b", network, re.I)
        and not _NETWORK_WORD.search(network.replace("_", " "))
    )


_MUSIC = r"(?:(?:the|some|my)\s+)?(?:more\s+)?(?:music|song|songs|track|spotify)"
# Each phrase names the music: a bare "stop", "pause" or "next" stays with
# the Stop shortcut and the planner ("next tab", "pause the video").
_MEDIA_EN = [
    (
        re.compile(
            rf"^(?:let'?s\s+|can\s+we\s+|i\s+want\s+to\s+)?(?:play|put\s+on|start|resume|turn\s+on|unpause|listen\s+to)"
            rf"\s+{_MUSIC}(?:\s+on\s+spotify)?$"
        ),
        "play",
    ),
    # A lone "Play." resumes what was playing (18 Dec, Sergio's spoken test:
    # the planner asked "What would you like to play?").
    (re.compile(r"^(?:let'?s\s+)?(?:play|resume|unpause|keep\s+playing|continue\s+playing)$"), "play"),
    (re.compile(rf"^(?:pause|stop|turn\s+off)\s+{_MUSIC}$"), "pause"),
    (
        re.compile(
            r"^(?:next|skip)(?:\s+(?:this|the|current|the\s+current))?\s+(?:song|track)$|^play\s+the\s+next\s+(?:song|track)$"
        ),
        "next",
    ),
    (
        re.compile(
            r"^(?:previous|last)\s+(?:song|track)$|^(?:play|go\s+back\s+to)\s+the\s+(?:previous|last)\s+(?:song|track)$"
        ),
        "previous",
    ),
]
_MUSICA = r"(?:(?:la|algo\s+de|un\s+poco\s+de)\s+)?(?:m[uú]sica|canci[oó]n|spotify)"
_MEDIA_ES = [
    (re.compile(rf"^(?:pon|ponme|reproduce|toca|activa|enciende)\s+{_MUSICA}$"), "play"),
    (re.compile(rf"^(?:para|pausa|det[eé]n|quita|apaga)\s+{_MUSICA}$"), "pause"),
    (re.compile(r"^(?:pasa|salta)\s+(?:la\s+|esta\s+)?canci[oó]n$|^(?:la\s+)?siguiente\s+canci[oó]n$"), "next"),
    (re.compile(r"^(?:pon\s+)?(?:la\s+)?canci[oó]n\s+anterior$"), "previous"),
]
_POLITE_ES = re.compile(r"^(?:por\s+favor,?\s+)|,?\s+por\s+favor$")
_MEDIA_LEAD = re.compile(
    r"^(?:(?:hey|so|ok|okay|right|alright|um|uh|well)[,.]?\s+"
    r"|(?:can|could|would|will)\s+you\s+|please[,]?\s+)+"
)
_MEDIA_TRAIL = re.compile(r"(?:,?\s+(?:please|for\s+me|now|right\s+now))+$")


# "What's playing?" asks the music app; it reads, never acts.
_SONG = r"(?:song|track|music|tune)"
_NOW_EN = re.compile(
    rf"^(?:what(?:'s|\s+is)\s+(?:(?:this|that|the)\s+)?{_SONG}(?:\s+(?:called|playing))?"
    rf"|what\s+{_SONG}\s+is\s+(?:this|that|playing)(?:\s+now)?"
    r"|what(?:'s|\s+is)\s+(?:playing|on)(?:\s+(?:now|right\s+now|on\s+spotify))?"
    r"|who(?:'s|\s+is)\s+(?:this|that|the)\s+(?:artist|singer|band)"
    r"|who(?:'s|\s+is)\s+singing(?:\s+(?:this|that))?"
    r"|who\s+sings\s+(?:this|that)(?:\s+song)?"
    r"|what\s+am\s+i\s+listening\s+to)$"
)
_NOW_ES = re.compile(
    r"^(?:¿\s*)?(?:qu[eé]\s+canci[oó]n\s+es\s+(?:esta|esa)"
    r"|qu[eé]\s+(?:est[aá]\s+sonando|suena|m[uú]sica\s+es\s+esta)"
    r"|qui[eé]n\s+canta(?:\s+(?:esto|esta\s+canci[oó]n))?"
    r"|qui[eé]n\s+es\s+(?:este|el|esta|la)\s+(?:artista|cantante|grupo))$"
)


def now_playing(low: str) -> bool:
    """True for an exact "what's playing / who's this artist" request."""
    low = _POLITE_ES.sub("", low.strip()).strip(" .!,?¿").replace("’", "'")
    low = re.sub(r"^(?:hey|so|ok|okay)[, ]+", "", low)
    return bool(_NOW_EN.match(low) or _NOW_ES.match(low))


# Only these explicit words pause the music when nothing runs. Withdrawals
# ("cancel", "never mind", "abort", "cancela") never touch playback (Codex
# review on #389), and a phrase that names the music ("para la música") is an
# ordinary media request.
# "paws": how Whisper base writes a lone "Pause." about half the time
# (ThinkPad, 18 Dec: refused as unclear 30 of 30 for one clip).
_BARE_PAUSE = re.compile(
    r"^(?:pause|paws|pause it|pause that|pausa|stop|stop it|stop that|stop stop|para|páralo|paralo)$"
)


def bare_pause(text: str) -> bool:
    """A bare "stop" or "pause" (no music named). It pauses the music only
    when no task runs; while one runs it stops the task."""
    low = _MEDIA_TRAIL.sub("", _MEDIA_LEAD.sub("", text.lower().strip(" .!,?¿")))
    return bool(_BARE_PAUSE.match(low))


def heard_bare_pause(text: str) -> bool:
    """bare_pause, also for "Um, pause." written "I'm pause." (ThinkPad
    round 26: the transcript made at the pause read so 12 of 12, missed
    the bare check and went to the router and the planner, about 4.3 s).
    Only when that is all that was said: "I'm pause that.", "I'm pause now."
    and "I'm so pause." stay as heard (Codex on #620)."""
    return bare_pause(text) or bool(_HEARD_IM_PAUSE.fullmatch(text))


_HEARD_IM_PAUSE = re.compile(r"\s*i['’]?m,?\s+pause(?:\s+it)?\s*[.!]?\s*", re.I)


# "Play house music", "put on Daft Punk", "ponme algo de jazz": the words
# after the verb go to Spotify's search and the item found plays (#186).
# Only for a brain signed in to Spotify (session.Session.music_search_ok),
# and only when no other instant command matched (see match).
_PLAY_EN = re.compile(r"^(?:play|put\s+on|listen\s+to)\s+(?:me\s+)?(?:some\s+)?(?P<q>.+?)(?:\s+on\s+spotify)?$")
_PLAY_ES = re.compile(
    r"^(?:pon|ponme|reproduce|toca|quiero\s+escuchar)\s+(?:algo\s+de\s+|un\s+poco\s+de\s+)?(?P<q>.+?)(?:\s+en\s+spotify)?$"
)
# Never a Spotify search (Codex review on #397): things to play that are not
# music, a pointer to the screen, another service or device, a system
# setting ("pon el volumen al 101%"), or more than one thing said (a second
# sentence, "and", punctuation). Those keep the path they had.
_NOT_MUSIC = re.compile(
    r"\b(?:video|videos|v[ií]deo|game|games|juego|level|movie|film|pel[ií]cula|clip|trailer|podcast|episode|tab|"
    r"it|this|that|again|next|previous|last|esto|eso|otra\s+vez|"
    r"youtube|netflix|twitch|apple\s+music|amazon\s+music|tidal|deezer|soundcloud|bandcamp|pandora|vlc|"
    r"rhythmbox|radio|tv|tele|television|chromecast|phone|speaker|speakers|headphones|altavoz|altavoces|"
    r"auriculares|bluetooth|wi-?fi|volume|volumen|sound|sonido|brightness|brillo|mute|silencio|"
    r"percent|por\s+ciento|alarm|alarma|timer|temporizador)\b"
    r"|\b(?:and|then|y|luego|never\s+mind|cancel|cancela|olv[ií]dalo)\b|[,;:!?%]|\.\s"
)


# Whisper joins "play house" into one word (17 Dec, ThinkPad: "Play house
# music." was heard as "Playhouse music." 20 times of 20 and refused).
_PLAYHOUSE = re.compile(
    r"^(\s*(?:(?:hey|so|ok|okay|right|um|uh|well)[,.]?\s+)*)(p)layhouse"
    # Alone, or followed by another request ("Playhouse music, turn the volume down").
    r"(?=\s+music(?:\s+(?:please|now|for\s+me|on\s+spotify))*(?:[\s.!?]*$|\s*,\s|\s+(?:and|then)\s))",
    re.I,
)
# Whisper hears a leading "um" as "I'm" or as "Un" glued to the next word
# (17 Dec, ThinkPad, test voice: "Um, turn the music down." -> "I'm turn the
# music down.", "um, play some jazz" -> "Unplay some jazz", both refused).
# Only where the words cannot be meant as heard: "I'm" before a bare verb
# that is never an adjective ("I'm open", "I'm set" stay), or before the
# thinking-aloud opener, and "unplay", which is not a word.
_HEARD_UM = re.compile(
    r"^(\s*)i['’]?m,?\s+(?=(?:so\s+)?(?:play|turn|pause|show|find|search|skip|raise)\b|so\s+i\s+was\s+(?:just\s+)?thinking\b)",
    re.I,
)
# The same after an opener ("Ok, so, um, turn it down." heard as "Okay, so
# I'm turn it down.", round 23, 20 of 20), but only when that one request is
# all that was said: with more after it ("… A/C.", "… Now 40%.") the words
# stay as heard and are refused as before (Codex on #604).
_HEARD_SO_UM = re.compile(
    r"^(\s*(?:(?:ok|okay|so|well|right|alright),?\s+)+)i['’]?m,?\s+(?=(?:play|turn|pause|skip)\b[^.!?;]*[.!?]?\s*$)",
    re.I,
)
# "Unturn" is no more a word than "unplay" (round 8: "Um, turn the music
# down." heard as "Unturn the music down." 10 times of 10). "Unpause" is one.
_HEARD_UNPLAY = re.compile(r"^(\s*)un[\s-]?(play|turn)\b", re.I)
# Whisper also drops the comma after the misheard opener ("I'm so I was
# thinking play some house music"): the request needs it back to be found.
# Only on positive signs of a request, the words a command goes on with
# ("play some…", "turn the…"); "…thinking play really is important" or
# "…thinking play builds confidence" is a remark and stays unheard.
_HEARD_THINKING = re.compile(
    r"^(\s*Um, so i was (?:just )?thinking)\s+(?="
    r"(?:play\s+(?:some|me|us|my|something|anything|music)"
    r"|turn\s+(?:the|it|that|this|my|up|down|on|off)"
    r"|(?:pause|skip)\s+(?:the|this|that|it|my)"
    r"|(?:show|find)\s+(?:me|us)"
    r"|search\s+for"
    r"|raise\s+the)\b)",
    re.I,
)


# A quotation mark, or a single one that opens a word ("Type 'Hello.'");
# the apostrophe inside "I'm" is not one.
_QUOTE = re.compile(r"[\"“”«»]|(?<!\w)['‘]")


# A lone "Mute." is written "Newt." by Whisper base (ThinkPad, 18 Dec:
# 10 of 10, with either prompt). Only when it is all that was said, with
# at most a hesitation before it: "Hey, Newt!" greets someone (Codex on
# #586). Never at a pause: more may follow ("Newt. Never mind.").
_HEARD_NEWT = re.compile(
    # Rounds 22 and 23: "Mute the sound." is written "Newt the sound." or
    # "Nute the sound.", a rare lone "Mute." as "Nute.".
    r"(?:(?:ok|okay|um|uh)[,.]?\s+)?(?:newt|nute)(?P<what>\s+the\s+(?:sound|volume))?\.?",
    re.I,
)
# "Unmute." comes out as "Un-yout.", "Un-ute.", "Un-Ut." or "Unute."
# (rounds 22 and 23, 40 of 40). Only those spellings: "Un yute." is
# Spanish and "Unut." Turkish (Codex on #604).
# Round 25 wrote it "Un-Newt." or "Un-neut." 19 times of 20.
_HEARD_UNMUTE = re.compile(
    r"(?:(?:ok|okay|um|uh)[,.]?\s+)?(?:un-(?:yout|ute|ut|newt|neut)|unute)(?P<what>\s+the\s+(?:sound|volume))?\.?", re.I
)


# "That is too loud, turn it down." said as one sentence (round 24: written
# exactly so 20 of 20 and refused). Only that remark, only the bare "it"
# request asking the same way, and nothing after it: the comma is read as
# the full stop of the two-sentence form.
_TOO_COMMA = re.compile(
    r"^(\s*(?:(?:ok|okay|so|well|um|uh|hey),?\s+)*(?:that|this|it)(?:'s|\u2019s|\s+is)\s+"
    r"(?:(?:way\s+|far\s+|much\s+)?too|a\s+bit|very|really|so)\s+(loud|quiet)),\s+"
    rf"((?:(?:so|please|can\s+you|could\s+you)\s+)*(?:turn\s+it\s+(up|down)|make\s+it{_A_BIT}\s+(louder|quieter|softer))"
    rf"{_A_BIT}(?:,?\s+please)?[.!]?\s*)$",
    re.I,
)


# "Um, next song." is written "I'm next song." (round 25). Only as the
# whole final utterance: "I'm next song. I changed my mind." and a peek
# stay as heard (Codex on #616).
_HEARD_UM_NEXT = re.compile(
    r"(?:(?:ok|okay|so|well|right|alright),?\s+)*i['’]?m,?\s+(?P<which>next|previous)\s+(?P<what>song|track)"
    r"(?:,?\s+please)?[.!]?",
    re.I,
)


def _too_comma(text: str) -> str:
    m = _TOO_COMMA.match(text)
    if not m or (m.group(2).lower() == "loud") != ((m.group(4) or m.group(5)).lower() in ("down", "quieter", "softer")):
        return text
    # The second part must be the very phrase the instant path reads
    # ("make it quieter a bit" is not): anything else would reach the
    # planner as a clause on its own (Codex on #608).
    if not bare_it(m.group(3)):
        return text
    return f"{m.group(1)}. {m.group(3)[0].upper()}{m.group(3)[1:]}"


def heard_play(text: str, *, music: bool = True, final: bool = True) -> str:
    """What was said, where Whisper is known to write something else: a
    leading "um" heard as "I'm" or "Un" (see _HEARD_UM) and, with `music`
    (this session can search Spotify), a spoken "Playhouse music" as "Play
    house music" (only that phrase: "Playhouse tickets" or a bare
    "Playhouse" stay as heard), and a lone "Newt." / "Newt the sound." as
    "Mute…" and "Un-yout." as "Unmute." (only for a `final` transcript, not
    for the words so far at a pause). Words from the first quotation mark
    on are never touched: they may be text to type as given."""

    # Sentence by sentence, so it is also heard after an aside ("That was
    # nice. Playhouse music.").
    def fix(part: str) -> str:
        said_um = _HEARD_UM.sub(lambda m: f"{m.group(1)}Um, ", part)
        if said_um != part:
            part = _HEARD_THINKING.sub(lambda m: f"{m.group(1)}, ", said_um)
        part = _HEARD_UNPLAY.sub(lambda m: f"{m.group(1)}Um, {m.group(2)}", part)
        if music:
            part = _PLAYHOUSE.sub(lambda m: f"{m.group(1)}{m.group(2)}lay house", part)
        return part

    if final:
        for heard, said in ((_HEARD_NEWT, "Mute"), (_HEARD_UNMUTE, "Unmute")):
            m = heard.fullmatch(text.strip())
            if m:
                return f"{said}{(m.group('what') or '').lower()}."
        m = _HEARD_UM_NEXT.fullmatch(text.strip())
        if m:
            return f"Um, {m.group('which').lower()} {m.group('what').lower()}."
    quote = _QUOTE.search(text)
    if not quote:
        text = _too_comma(text)
    if final and not quote:
        # Only when what is left is one whole volume or music-control line, give or
        # take a polite ending: "…turn it down, I changed my mind." stays
        # as heard and is refused, never planned (Codex on #604).
        so_um = _HEARD_SO_UM.sub(lambda m: f"{m.group(1)}um, ", text)
        if so_um != text and match(
            spoken_form(so_um, so_um),
            platform="linux",
            supports_media=True,
            supports_now_playing=True,
            # Never a free-text music search: "…play jazz not now." would
            # search for "jazz not" (Codex on #604).
            supports_music_search=False,
        ):
            text = so_um
    head, tail = (text[: quote.start()], text[quote.start() :]) if quote else (text, "")
    return " ".join(fix(part) for part in re.split(r"(?<=[.!?;])\s+", head)) + tail


# "Guns and Roses", "Simon and Garfunkel", "Florence and the Machine": an
# "and" inside a name is not a second request (18 Dec, Sergio's spoken
# test: "Let's play some Guns and Roses." went to the planner, which cannot
# search music, and ran 20 s). Only when the whole thing asked for is one
# of these names, optionally with "music" or "songs" after it: nothing
# else joined by "and" can be told from a second request by its words
# (Codex on #684: "Play Queen and I changed my mind", "play jazz and dim
# lights"), so everything else keeps the path it had.
_AND_NAMES = frozenset(
    """
    guns and roses|simon and garfunkel|florence and the machine|hall and oates|earth wind and fire|
    kool and the gang|mumford and sons|echo and the bunnymen|hootie and the blowfish|sly and the family stone|
    bob marley and the wailers|tom petty and the heartbreakers|huey lewis and the news|derek and the dominos|
    emerson lake and palmer|crosby stills and nash|crosby stills nash and young|peter paul and mary|
    belle and sebastian|iron and wine|above and beyond|chase and status|years and years|of monsters and men|
    angus and julia stone|marina and the diamonds|katrina and the waves|siouxsie and the banshees|
    prince and the revolution|salt and pepa|brooks and dunn|she and him|nick cave and the bad seeds|
    gladys knight and the pips|martha and the vandellas|diana ross and the supremes|
    smokey robinson and the miracles|ike and tina turner|sonny and cher|blood sweat and tears|
    king gizzard and the lizard wizard|edward sharpe and the magnetic zeros|dan and shay|tegan and sara|
    matt and kim|sam and dave|jan and dean|gerry and the pacemakers|bill haley and his comets|
    buddy holly and the crickets|kc and the sunshine band|macklemore and ryan lewis|mike and the mechanics|
    joan jett and the blackhearts|bob seger and the silver bullet band|nathaniel rateliff and the night sweats|
    florence and the machines|big brother and the holding company|england dan and john ford coley|
    rock and roll|drum and bass|rhythm and blues|r and b|country and western|soul and funk|
    """.replace("\n", "")
    .replace("    ", "")
    .strip("|")
    .split("|")
)
_NAME_TAIL = re.compile(r"\s+(?:music|songs?|tracks?)$")


def _and_name(q: str) -> bool:
    """`q` is, whole, one of the names with "and" in them."""
    return _NAME_TAIL.sub("", q.replace(",", "")) in _AND_NAMES


def music_query(low: str) -> str | None:
    """The words to search Spotify for in an exact "play <something>"
    request, or None. Bare "play music" is media_op's (resume)."""
    low = _POLITE_ES.sub("", low.strip()).strip(" .!,?¿¡")
    low = _MEDIA_TRAIL.sub("", _MEDIA_LEAD.sub("", low))
    low = re.sub(r"^(?:let'?s|i\s+want\s+to)\s+", "", low)
    for grammar in (_PLAY_EN, _PLAY_ES):
        m = grammar.match(low)
        if not m:
            continue
        q = " ".join(m.group("q").split())
        if not q or len(q) > 80:
            return None
        if _and_name(q):
            return q
        if len(q.split()) > 6 or _NOT_MUSIC.search(q):
            return None
        return q
    return None


_SPOKEN_LEAD = re.compile(
    r"^(?:(?:hey|so|ok|okay|right|alright|um|uh|er|well|and|now|anyway|anyways|cachivache)[,.]?\s+"
    r"|(?:can|could|would|will)\s+you\s+(?:please\s+)?|please[,]?\s+)+",
    re.I,
)
_SPOKEN_TRAIL = re.compile(r"(?:,?\s+(?:please|for\s+me|now|right\s+now|thanks|thank\s+you))+[.!?]*$", re.I)


def spoken_form(clause: str, said: str | None = None) -> str:
    """A spoken request without the filler around it ("Okay so, um, turn the
    music down a bit please." -> "turn the music down a bit"), so the fixed
    instant phrases match the way people say them. `said` is everything the
    user said: only with it can "it" be read as the sound (see below)."""
    plain = _SPOKEN_TRAIL.sub("", _SPOKEN_LEAD.sub("", clause.strip())).strip(" .!?,")
    # Said aloud, "it" is the sound: "turn it up", "make it a bit louder"
    # (ThinkPad, 18 Dec: "Make it louder." took the planner and three
    # hosted calls). Only when that is all that was said: after "The
    # screen is too bright." or as one of several requests the same words
    # may mean something else and keep the planner (Codex on #568).
    # Typed text keeps the planner too, which can see the screen.
    m = _SPOKEN_IT.match(plain)
    if m and said is not None and _about_sound(said, clause):
        amount = " ".join((m.group("a1") or m.group("a2") or "").split())
        return f"turn the volume {m.group('w1') or m.group('w2')}{' ' + amount if amount else ''}".lower()
    return plain


_WORD = re.compile(r"[^\W\d_]{2,}")
_FILL = re.compile(
    r"\b(?:and|then|also|y|luego|please|thanks|thank\s+you|ok|okay|um|uh|er|so|hey|right|alright|well|now"
    r"|anyway|anyways|cachivache|for\s+me|(?:can|could|would|will)\s+you)\b",
    re.I,
)
_SOUND = re.compile(
    r"\b(?:music|volume|sound|songs?|audio|speakers?|stereo|headphones|música|volumen)\b"
    r"|^\s*(?:that|this|it)(?:'s|\u2019s|\s+is)\s+(?:(?:way\s+)?too|a\s+bit|very|really|so)?\s*(?:loud|quiet)\b",
    re.I,
)


def bare_it(clause: str) -> bool:
    """Whether a spoken clause is only "turn it up|down" or "make it
    louder|quieter|softer": a sound request whose "it" is not named."""
    plain = _SPOKEN_TRAIL.sub("", _SPOKEN_LEAD.sub("", clause.strip())).strip(" .!?,")
    return bool(_SPOKEN_IT.match(plain))


_IT_WAY = re.compile(
    r"\bturn\s+(?:it|the\s+(?:volume|sound|music))\s+(up|down)\b"
    r"|\bturn\s+(up|down)\s+the\s+(?:volume|sound|music)\b"
    r"|\bmake\s+(?:it|the\s+(?:volume|sound|music))\s+(?:\w+\s+){0,3}?(louder|quieter|softer)\b",
    re.I,
)
_IT_IN = re.compile(r"\b(?:turn|make)\s+it\b", re.I)
_ABOUT_WORDS = re.compile(
    rf"(?:{_SPOKEN_LEAD.pattern[1:]})?(?:what|why|how|who|when|where|which|tell\s+me|translate"
    r"|say|type|write|spell|define|explain|search|look\s+up|traduce|escribe|qué|cómo)\b",
    re.I,
)


def it_both_ways(clause: str) -> bool:
    """ "Turn it up and then turn it down." or "Turn the volume up and then
    turn it down." in one clause: the two undo each other (ThinkPad, 18
    Dec: the planner ran +10 then -10). Only where an unnamed "it" is one
    of them; two named ones are the usual clash."""
    # Words that are quoted, asked about or to be written are not requests
    # to act (bot review on #584: 'Translate "turn it up and turn it
    # down" into Spanish.'). A question mark alone proves nothing: "Could
    # you turn it up and then turn it down?" is still the clash (Codex).
    if not _IT_IN.search(clause) or _QUOTE.search(clause) or _ABOUT_WORDS.match(clause):
        return False
    ways = {"up" if next(filter(None, m)).lower() in ("up", "louder") else "down" for m in _IT_WAY.findall(clause)}
    return len(ways) == 2


def it_is_loose(said: str, requests: list[str]) -> bool:
    """Whether one of `requests` is a bare "turn it down" while the user
    also said something else that is not about the sound. Then "it" may be
    that other thing (ThinkPad, 18 Dec: "The screen is too bright. Turn it
    down." lowered the volume through the planner, 20 of 20): nothing may
    run. "That is too loud. Turn it down." stays a request."""
    if not any(bare_it(r) for r in requests):
        return False
    rest = said.casefold()
    for r in requests:
        part = r.strip().strip(" .!?,").casefold()
        at = rest.find(part)
        if at < 0:
            return True
        rest = rest[:at] + " . " + rest[at + len(part) :]
    for piece in re.split(r"[.!?,;]+", rest):
        if _WORD.search(_FILL.sub(" ", piece)) and not _SOUND.search(piece):
            return True
    return False


def _about_sound(said: str, clause: str) -> bool:
    """Whether `clause` is all that was said, give or take filler. Any other
    words may be what "it" points at (Codex on #568: "The music is fine.
    The screen is too bright. Turn it down a bit.")."""
    low, part = said.casefold(), clause.strip().casefold()
    at = low.rfind(part)
    if at < 0:
        return False
    rest = low[:at] + " . " + low[at + len(part) :]
    # "That is too loud. Turn it down." names the sound itself (ThinkPad,
    # 18 Dec: about 2.0 s through the planner). Only that one remark, and
    # only when it asks for the same direction: "That is too loud. Turn it
    # up." keeps the planner.
    m = _SPOKEN_IT.match(_SPOKEN_TRAIL.sub("", _SPOKEN_LEAD.sub("", part)).strip(" .!?,"))
    down = bool(m) and (m.group("w1") or m.group("w2")) in ("down", "quieter", "softer")
    for piece in re.split(r"[.!?,;]+", rest):
        piece = _SPOKEN_LEAD.sub("", piece.strip() + " ").strip()
        too = _TOO.match(piece)
        if too and (too.group(1) == "loud") == down:
            continue
        # Anything else left over, a lone letter or a number included
        # ("A/C.", "50%."), may be another target or a level (Codex on #598).
        if re.search(r"\w", _FILL.sub(" ", piece)):
            return False
    return True


_TOO = re.compile(
    r"^(?:that|this|it)(?:'s|\u2019s|\s+is)\s+(?:(?:way\s+|far\s+|much\s+)?too|a\s+bit|very|really|so)\s+(loud|quiet)$",
    re.I,
)


_SPOKEN_IT = re.compile(
    rf"^(?:turn\s+it\s+(?P<w1>up|down)(?P<a1>{_A_BIT})"
    rf"|make\s+it(?P<a2>{_A_BIT})\s+(?P<w2>louder|quieter|softer))$",
    re.I,
)


def media_op(low: str) -> str | None:
    """play / pause / next / previous for an exact music request, else None.
    Only whole phrases: "play the next level" or "stop the build" never match."""
    low = _POLITE_ES.sub("", low.strip()).strip(" .!,?¿")
    # Spoken requests come wrapped: "okay, could you please play some music
    # for me?" names the same music as "play some music".
    low = _MEDIA_LEAD.sub("", low)
    low = _MEDIA_TRAIL.sub("", low)
    for pattern, op in (*_MEDIA_EN, *_MEDIA_ES):
        if pattern.match(low):
            return op
    return None


# Websites opened by name. A closed list: the address is ours, never the
# speaker's words. Keys are what Whisper writes, lower case.
_SITES = {
    "x": "https://x.com/home",
    "twitter": "https://x.com/home",
    "youtube": "https://www.youtube.com/",
    "you tube": "https://www.youtube.com/",
    "whatsapp": "https://web.whatsapp.com/",
    "whats app": "https://web.whatsapp.com/",
    "what's app": "https://web.whatsapp.com/",
    "gmail": "https://mail.google.com/",
    "google": "https://www.google.com/",
    "google maps": "https://www.google.com/maps",
    "google calendar": "https://calendar.google.com/",
    "google drive": "https://drive.google.com/",
    "github": "https://github.com/",
    "git hub": "https://github.com/",
    "netflix": "https://www.netflix.com/",
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "linkedin": "https://www.linkedin.com/feed/",
    "reddit": "https://www.reddit.com/",
    "amazon": "https://www.amazon.co.uk/",
    "wikipedia": "https://www.wikipedia.org/",
    "chatgpt": "https://chatgpt.com/",
    "claude": "https://claude.ai/",
    "hacker news": "https://news.ycombinator.com/",
}
_SITE = re.compile(
    r"^(?:(?:ok(?:ay)?|now|so|and|please)[, ]+)*"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|let'?s\s+|let\s+us\s+|i\s+want\s+to\s+|i'?d\s+like\s+to\s+)?"
    r"(?P<verb>open(?:\s+up)?|go\s+(?:in)?to|go\s+on(?:\s+to)?|go\s+onto|take\s+me\s+to|look\s+at|show\s+me|pull\s+up|bring\s+up|launch)\s+"
    r"(?:(?P<my>my)\s+|the\s+)?"
    r"(?P<name>[a-z' ]+?)"
    r"(?P<what>[\s-]+(?:feed|home\s*page|page|website|web\s+site|site|app|application))?"
    r"(?:\s+(?:in|on|from|with|using)\s+(?:(?:my|the)\s+)?(?:(?P<brave>brave)(?:\s+(?:web\s+)?browser)?|(?:web\s+)?browser))?"
    r"(?:[, ]+please)?[.?!]*$"
)


_HOST = re.compile(r"^(?=.{4,40}$)(?:[a-z0-9](?:[a-z0-9-]{0,22}[a-z0-9])?\.){1,2}[a-z]{2,12}$")


def listed_site(name: str) -> bool:
    """A name on the brain's own list of sites (never a domain)."""
    return " ".join(str(name or "").lower().split()) in _SITES


def site_address(site: str) -> str | None:
    """The address for a site a model named, as a name from the brain's
    list or as a domain. A known bare name gives the list's page; so does
    that name's own domain when the page lives on it or under it (x.com ->
    the feed, whatsapp.com -> WhatsApp Web; x.org and amazon.com are other
    sites and stay themselves). Any other host is kept exactly, as
    `https://<host>/`. No path, query, port or user part is ever kept."""
    s = " ".join(str(site or "").lower().split())
    if s in _SITES:
        return _SITES[s]
    s = re.sub(r"^https?://", "", s)
    s = re.split(r"[/?#]", s, maxsplit=1)[0].rstrip(".")
    if not _HOST.match(s):
        return None
    bare = s.removeprefix("www.")
    page = _SITES.get(bare.split(".", 1)[0])
    if page is not None and bare.count(".") == 1:
        host = page.split("/")[2]
        if host == bare or host.endswith("." + bare):
            return page
    return f"https://{s}/"


def sites_said(text: str) -> set[str]:
    """The addresses of the listed sites named, as whole words, in `text`.
    Where names overlap the longest wins: "Google Maps" is the map, not
    also the search page (Codex on #792)."""
    # A domain he spoke is not a bare name: "drive.google.com" is not
    # "google", "github.io" is not "github". Domains have their own check.
    low = re.sub(r"(?<![\w@.-])(?:[a-z0-9-]+\.)+[a-z]{2,12}(?![\w-])", " . ", str(text).lower())
    low = " ".join(re.findall(r"[\w']+|\.", low))
    found = []
    for name, page in _SITES.items():
        for m in re.finditer(rf"(?<![\w']){re.escape(name)}(?![\w'])", low):
            found.append((m.start(), m.end(), page))
    kept: list[tuple[int, int, str]] = []
    for start, end, page in sorted(found, key=lambda f: f[0] - f[1]):
        if all(end <= s or start >= e for s, e, _ in kept):
            kept.append((start, end, page))
    return {page for _, _, page in kept}


_AFTER_SITE = frozenset("on up feed page website site homepage".split())


def ends_with_site(text: str, address: str) -> bool:
    """`text` ends with a listed name of `address`, followed at most by a
    particle or two that belong to the site ("put YouTube on", "my X feed")."""
    words = re.findall(r"[\w']+", str(text).lower())
    for _ in range(3):
        for name, page in _SITES.items():
            said = name.split()
            if page == address and words[-len(said) :] == said:
                return True
        if not words or words[-1] not in _AFTER_SITE:
            return False
        words.pop()
    return False


def names_site(text: str, address: str) -> bool:
    """`text` is nothing but a name of the site at `address`: a listed name
    or a spoken domain, with only "the"/"my" before it and a particle or two
    that belong to the site after it ("my X feed", "the YouTube website")."""
    words = re.findall(r"[\w'.-]+", str(text).lower())
    words = [w.strip(".") for w in words if w.strip(".")]
    if words and words[0] in ("the", "my", "el", "la", "mi"):
        words.pop(0)
    for _ in range(3):
        said = " ".join(words)
        if said and (_SITES.get(said) == address or ("." in said and site_address(said) == address)):
            return True
        # Any other site by its own name: "BBC" for https://bbc.co.uk/.
        host = address.split("/")[2].removeprefix("www.") if address.count("/") >= 2 else ""
        if said and " " not in said and not is_site(address) and said == host.split(".")[0]:
            return True
        if not words or words[-1] not in _AFTER_SITE:
            return False
        words.pop()
    return False


def is_site(address: str) -> bool:
    """True for an address on the brain's own list, and nothing else."""
    return address in _SITES.values()


def site_url(low: str, *, brave: bool = False) -> str | None:
    """The address for "open YouTube" / "can you go into my X feed in my
    browser", or None. `low` is the cleaned request in lower case.

    The whole request must be the one site: anything else said beside it
    (a search, a second request, a name off the list) keeps its usual path.
    `brave`: the client's default browser is Brave (`open.url_brave`), so a
    request that names Brave gets the browser it asked for; without it such
    a request keeps its usual path.
    """
    m = _SITE.match(low)
    if not m or (m["brave"] and not brave):
        return None
    name = " ".join(m["name"].split())
    # Whisper writes the letter as a word before "feed" ("my ex-feed").
    if name == "ex" and m["what"] and "feed" in m["what"]:
        name = "x"
    # A lone letter is too easy to mishear, and "the X" can be a mark on
    # screen: "X" needs "my", "feed" or a verb that only fits a place
    # ("open X", "go to X"), never "look at X" or "show me the X".
    if name == "x" and not (m["my"] or m["what"] or m["verb"].startswith(("open", "go"))):
        return None
    return _SITES.get(name)


def _clean(text: str) -> str:
    s = text.strip().replace("’", "'")
    s = _POLITE.sub("", s)
    s = re.sub(r",?\s+please[.!]*$", "", s, flags=re.I)
    return s.rstrip(" .!").strip()


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and s[0] == "“" and s[-1] == "”":
        return s[1:-1]
    return None


def match(
    text: str,
    *,
    supports_music_search: bool = False,
    platform: str | None = None,
    guide: bool = False,
    private_target: str | None = None,
    supports_media: bool = False,
    **kw,
) -> Intent | None:
    """_match, then "play <something>" as a Spotify search: last, so every
    other instant command (volume, apps, music controls) keeps its meaning,
    and only where the music controls themselves are allowed."""
    intent = _match(
        text, platform=platform, guide=guide, private_target=private_target, supports_media=supports_media, **kw
    )
    if (
        intent is None
        and supports_music_search
        and supports_media
        and not guide
        and private_target is None
        and resolve_platform(platform) == "linux"
        and isinstance(text, str)
        and "\n" not in text.strip()
        and len(text) <= 200
        and (q := music_query(_clean(text).lower())) is not None
    ):
        return Intent("music", text=q)
    return intent


def _match(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    guide: bool = False,
    private_target: str | None = None,
    supports_app_only: bool = False,
    supports_desktop_id: bool = False,
    supports_media: bool = False,
    supports_brave_snap: bool = False,
    supports_now_playing: bool = False,
    supports_url: bool = False,
    supports_url_brave: bool = False,
) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    `platform` (session.create; None: the brain's own OS): zoom uses ctrl off macOS.
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    s = _clean(text)
    if not s:
        return None
    low = s.lower()
    verb, _, rest = s.partition(" ")
    verb = verb.lower()
    rest = rest.strip()

    if resolve_platform(platform) == "linux":
        if (
            supports_app_only
            and not guide
            and (app := spanish_app(s, allow_choice=supports_desktop_id and private_target is None))
        ):
            # Private capture checks the target before resolving aliases.
            if private_target is not None and private_target.strip().lower() != app.lower():
                return None
            # Older app-only clients lack the wrapped Brave Snap alias.
            # The capability only vouches for one case-sensitive desktop ID.
            name, _, choice = app.partition(" ")
            brave = name.lower() == "brave"
            if brave and (
                not supports_brave_snap or private_target is not None or choice not in ("", "(brave_brave.desktop)")
            ):
                return None
            return Intent("open", text=app, app_only=True, remember_outcome=brave)

        # A named website: its address goes to the default browser, with no
        # screen driving. Full-screen sessions of clients with `open.url`.
        if supports_url and not guide and private_target is None and (url := site_url(low, brave=supports_url_brave)):
            return Intent("open", text=url)

        # Music: the Spotify app over MPRIS, for clients with `media.mpris`.
        # In Guide the planner explains instead (Guide never acts).
        if supports_media and not guide and private_target is None:
            op = media_op(low)
            if op is not None:
                return Intent("media", text=op)
            if supports_now_playing and now_playing(low):
                return Intent("media", text="now")

        # Volume: Linux clients only (the others have no `volume` line yet).
        # Normalise the unit only for this match. Keep names and typed text literal.
        volume = low if guide else re.sub(r"(?<=\s)per\s+cent$", "percent", low)
        # “Turn” needs both a target and an explicit unit. Reuse the
        # existing number parser without broadening relative requests.
        if not guide and volume.endswith(("%", "percent")):
            volume = re.sub(r"^turn\s+(?:the\s+)?volume\s+to\s+", "volume to ", volume)
        m = _VOLUME_SET.match(volume)
        if m:
            digits, words = m.groups()
            level = int(digits) if digits else _VOLUME_WORDS.get(words.replace("-", " "))
            if level is not None and level <= 100:
                return Intent("volume", text=str(level), remember_outcome=volume != low)
        # Keep polite requests with the Guide planner. Never strip “por favor”
        # from a device name, app name or literal text to type.
        audio_es = low if guide else audio_request_es(low)
        if not guide and audio_es in VOLUME_ACTIONS_ES:
            return Intent("volume", text=VOLUME_ACTIONS_ES[audio_es])
        level = spanish_volume(audio_es)
        if level is not None:
            return Intent("volume", text=str(level))
        if not guide and (level := spanish_volume(audio_es, target=True)) is not None:
            return Intent("volume", text=str(level), remember_outcome=True)
        m = _VOLUME_STEP.match(low)
        if m:
            word = next(g for g in m.groups() if g)
            up = word in {"up", "raise", "louder"}
            return Intent("volume", text=f"+{VOLUME_STEP}" if up else f"-{VOLUME_STEP}")
        m = _MUTE.match(low)
        if m:
            return Intent("volume", text=m.group(1))
        m = _OUTPUT.match(s)
        if m:
            device = m.group(1).strip()
            if (
                len(device) <= MAX_DEVICE_CHARS
                and len(device.split()) <= 4
                and _OPEN_NAME.match(device)
                and not _TASKY.search(device)
                and device.lower() not in _PRONOUNS
                and not re.fullmatch(r"[\d\s%]+(?:percent)?", device, re.I)
            ):
                return Intent("volume", text="output " + quote(device))
        # Wi-Fi before Bluetooth: "connect to the office wi-fi" is a network.
        # In Guide the planner explains the steps instead (Guide never acts).
        if not guide:
            wifi = wifi_request(s, low, text, name_ok=_wifi_name_ok, max_chars=MAX_DEVICE_CHARS)
            if wifi is PLANNER:
                return None
            if wifi:
                return Intent("wifi", text=wifi)
        if not guide and (audio := spanish_bluetooth(audio_es)):
            operation, device = audio
            return Intent("bluetooth", text=device, keys=(operation,))
        m = _BLUETOOTH.match(s)
        if m:
            device = re.sub(r"\s+(?:over|via|with)\s+bluetooth$|\s+bluetooth$", "", m.group(2).strip(), flags=re.I)
            # "connect bluetooth speaker": the kind is "speaker".
            device = re.sub(r"^bluetooth(?:\s+|$)", "", device, flags=re.I).strip()
            if (
                device
                and len(device) <= MAX_DEVICE_CHARS
                and len(device.split()) <= 4
                and _OPEN_NAME.match(device)
                and not _TASKY.search(device)
                and device.lower() not in _PRONOUNS
                and not _NETWORK_WORD.search(device.replace("_", " "))  # underscore is a word character
            ):
                # BlueZ compares literal aliases first. Keep Jo’s distinct from Jo's.
                written = as_written(device, text)
                if written:
                    return Intent("bluetooth", text=written, keys=(m.group(1).lower(),))

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        name = re.sub(r"^(?:up\s+)?(?:(?:the|my)\s+)?", "", rest, flags=re.I).strip()
        name = re.sub(r"\s+(app|application)$", "", name, flags=re.I).strip()
        # "Brave browser" is the app "Brave". Any other browser keeps its
        # full name ("Tor Browser", "the web browser").
        name = re.sub(r"^(brave)\s+(?:web\s+)?browser$", r"\1", name, flags=re.I)
        name = re.sub(r"\s+folder$", "", name, flags=re.I).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _PAGE_SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2):
            return Intent("scroll", pages=sign * 0.5)
        n = _NUM.get(m.group(3)) or int(m.group(3))
        if not 1 <= n <= MAX_PAGES:
            return None
        return Intent("scroll", pages=float(sign * n))

    m = _PAGE_KEY.match(low)
    if m:
        return Intent("scroll", pages=1.0 if m.group(1) == "down" else -1.0)

    if _ANOTHER_PAGE.match(low):
        if last_scroll is not None and now is not None:
            t, dx, dy = last_scroll
            if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
                return Intent("repeat", dx=dx, dy=dy)
        if low.startswith("another") and "page" not in low and "screen" not in low:
            return None  # a bare "another" means nothing without a scroll just before
        return Intent("scroll", pages=1.0)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        shortcut = "cmd" if resolve_platform(platform) == "macos" else "control"  # ctrl on Windows and Linux
        return Intent("press", keys=(shortcut, "=") if m.group(1) == "in" else (shortcut, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s+(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        word = m.group(1).replace("-", "").replace(" ", "")
        if word == "doubleclick":
            return Intent("click", count=2)
        if word == "rightclick":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        dy = intent.dy
        if intent.pages:
            dy = int(math.copysign(max(NOTCH_PX, round(abs(intent.pages) * height * PAGE_FRACTION)), intent.pages))
        return [f"scroll {x} {y} {intent.dx} {dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        return ["open " + quote(intent.text)]
    if k == "quit":
        return ["quit " + quote(intent.text)]
    if k == "minimise":
        return ["minimise " + quote(intent.text)]
    if k == "volume":
        return ["volume " + intent.text]
    if k == "wifi":
        return ["wifi " + intent.text]
    if k == "media":
        return ["media " + intent.text]
    if k == "music":
        # The session swaps it for `media open "spotify:…"` once Spotify's
        # search has found the item (session.run_instant); never planned as is.
        raise InstantError("Spotify search did not run.")
    if k == "bluetooth":
        return [f"bluetooth {intent.keys[0]} " + quote(intent.text)]
    if k == "click":
        if pointer is None:
            raise InstantError(
                "Point at what to click, then hold the talk keys and say “click”: "
                "the pointer is not over the screen Freefall sees."
            )
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)
