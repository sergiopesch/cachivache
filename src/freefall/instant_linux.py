"""Linux-only phrases for instant system commands."""

import json
import re
from collections.abc import Callable

from .commands import quote

# “Abre” also introduces requests like “abre una pestaña”. Only match
# complete app names. The client still resolves the original name locally.
OPEN_APPS_ES = {"brave", "spotify", "firefox", "google chrome", "chromium", "thunderbird", "vlc"}

_OPEN_ES = re.compile(r"(?:por favor,? )?abre (.+)", re.I)
_DESKTOP_ID = r"[A-Za-z0-9_-][A-Za-z0-9_.-]*"
_APP_CHOICE = re.compile(rf"(.+) \({_DESKTOP_ID}\.desktop\)")


def spanish_app(text: str, *, allow_choice: bool) -> str | None:
    """Keep the requested app's spelling and never strip words from its name."""
    match = _OPEN_ES.fullmatch(text)
    name = match[1].lstrip() if match else ""
    if name.lower() in OPEN_APPS_ES:
        return name
    if allow_choice and len(name) <= 200 and (choice := _APP_CHOICE.fullmatch(name)):
        if choice[1].lower() in OPEN_APPS_ES:
            return name
    return None


def app_choice_es(name: str, error: str, *, exact: bool) -> str:
    """Ask for a fresh request. Only display plain desktop IDs from the client."""
    fallback = f"Hay varias instalaciones de {name}. Elige la instalación en el menú de aplicaciones del sistema."
    if not exact or len(error) > 8192:
        return fallback
    try:
        ids = json.loads(error.removeprefix("ambiguous_app: "))
    except (ValueError, RecursionError):
        return fallback
    if not isinstance(ids, list) or len(ids) < 2:
        return fallback
    usable = [item for item in ids if isinstance(item, str) and len(item) <= 160 and re.fullmatch(_DESKTOP_ID, item)][
        :6
    ]
    if not usable:
        return fallback
    choices = " o ".join(f"«abre {name} ({item}.desktop)»" for item in usable)
    question = f"¿Qué instalación de {name} quieres abrir? Escribe {choices}."
    if len(usable) < len(ids):
        question += " Para otras opciones, usa el menú de aplicaciones del sistema."
    return question


VOLUME_STEP = 10

# Whole phrases only. A named app, microphone or amount changes the request.
VOLUME_ACTIONS_ES = {
    "sube el volumen": f"+{VOLUME_STEP}",
    "baja el volumen": f"-{VOLUME_STEP}",
    "silencia el sonido": "mute",
    "activa el sonido": "unmute",
}


def audio_request_es(text: str) -> str:
    """Allow one “por favor” only at the edge of a Spanish audio request."""
    if text.startswith(("por favor ", "por favor, ")):
        return text.split(" ", 2)[2]
    if text.endswith(" por favor"):
        return text.removesuffix(" por favor").removesuffix(",")
    return text


# Only absolute percentages. "Sube el volumen un 30%" is relative, and
# "volumen uno" could refer to a book. Leave both to the planner.
_PERCENT_ES = r"(?:([0-9]{1,3})(?: *%| por ciento)|([a-záéíóú]+(?: y [a-z]+)?) por ciento)"
_VOLUME_SET_ES = re.compile(r"(?:(?:pon|ajusta) el )?volumen al " + _PERCENT_ES)
# “A 30%” and “a un 30%” need a verb. In “a un por ciento”, un is
# the number itself. Reject doubled articles and relative “en un 30%”.
_VOLUME_TARGET_ES = re.compile(
    r"(?:(?:establece|cambia) el volumen al |(?:pon|ajusta|establece|cambia) el volumen a (?:un (?!uno? ))?)"
    + _PERCENT_ES
)


def _volume_words_es() -> dict[str, int]:
    small = (
        "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince "
        "dieciséis diecisiete dieciocho diecinueve veinte veintiuno veintidós veintitrés veinticuatro "
        "veinticinco veintiséis veintisiete veintiocho veintinueve"
    ).split()
    levels = {word: n for n, word in enumerate(small)}
    levels.update({"un": 1, "veintiún": 21, "cien": 100})
    tens = "treinta cuarenta cincuenta sesenta setenta ochenta noventa".split()
    for n, ten in enumerate(tens, start=3):
        levels[ten] = n * 10
        levels[f"{ten} y un"] = n * 10 + 1
        for i, unit in enumerate(small[1:10], start=1):
            levels[f"{ten} y {unit}"] = n * 10 + i
    return levels


_VOLUME_WORDS_ES = _volume_words_es()


def spanish_volume(text: str, *, target: bool = False) -> int | None:
    """Match a lowercased Spanish request to set an absolute volume."""
    match = (_VOLUME_TARGET_ES if target else _VOLUME_SET_ES).fullmatch(text)
    if not match:
        return None
    digits, words = match.groups()
    if digits:
        level = int(digits)
        return level if level <= 100 else None
    return _VOLUME_WORDS_ES.get(words)


# Require an explicit Bluetooth request and a device kind. Keep the Spanish
# word so the client checks exact paired aliases before matching by kind.
_BLUETOOTH_ES = re.compile(r"(conecta|desconecta) (?:(?:mis|los) (auriculares)|(?:mi|el) (altavoz)) (?:por )?bluetooth")


def spanish_bluetooth(text: str) -> tuple[str, str] | None:
    """Return the operation and device for a lowercased Spanish audio request."""
    match = _BLUETOOTH_ES.fullmatch(text)
    if not match:
        return None
    verb, headphones, speaker = match.groups()
    return ("connect" if verb == "conecta" else "disconnect", headphones or speaker)


# Wi-Fi (NetworkManager, saved networks only). Matching returns the
# `wifi` line's argument, None when this is not a Wi-Fi request, or
# PLANNER when it is one but unclear, so the planner (and the gate) ask.
PLANNER = object()
_WIFI_WORD = r"wi[\s-]?fi"
_WIFI_RADIO = re.compile(
    rf"^(?:(?:turn|switch)\s+(on|off)\s+(?:the\s+|my\s+)?{_WIFI_WORD}"
    rf"|(?:turn|switch)\s+(?:the\s+|my\s+)?{_WIFI_WORD}\s+(on|off)"
    rf"|{_WIFI_WORD}\s+(on|off)|(enable|disable)\s+(?:the\s+|my\s+)?{_WIFI_WORD})$",
    re.I,
)
_WIFI_LEAVE = re.compile(rf"^disconnect\s+(?:from\s+)?(?:the\s+|my\s+)?{_WIFI_WORD}$", re.I)
_WIFI_JOIN = re.compile(
    # The article is kept apart: before a trailing "Wi-Fi" it may be part
    # of the name ("The Office"), so such a join goes to the planner.
    rf"^connect\s+to\s+(?:(?P<art>the|my)\s+)?(?:(.+?)\s+(?:{_WIFI_WORD}(?:\s+network)?|wireless\s+network)"
    # "Wi-Fi Network 42" could be "Network 42" or "42": no optional
    # "network" after a leading Wi-Fi, so the name keeps it and the
    # network-word check sends it to the planner.
    rf"|{_WIFI_WORD}\s+(.+))$",
    re.I,
)


# Timing and repetition words after "connect to Wi-Fi" ask to reconnect,
# they do not name a network (even if a saved one is called that).
_WIFI_WHEN = re.compile(
    r"(?:right\s+)?(?:now|away)|again|back(?:\s+again|\s+on)?|once\s+more|immediately|asap|quickly|soon",
    re.I,
)


def as_written(name: str, text: str) -> str | None:
    """`name` (found in the cleaned text) with its apostrophes as `text` has
    them, since a saved network is matched exactly: O’Brien is not O'Brien.
    None when that is unclear."""
    if "’" not in text:
        return name
    found = set(re.findall(re.escape(name).replace("'", "['’]"), text))
    return found.pop() if len(found) == 1 else None


def wifi_request(s: str, low: str, text: str, *, name_ok: Callable[[str], bool], max_chars: int):
    """`s` is the cleaned request, `low` its lower case, `text` as said."""
    m = _WIFI_RADIO.match(low)
    if m:
        word = next(g for g in m.groups() if g)
        return "on" if word in {"on", "enable"} else "off"
    if _WIFI_LEAVE.match(low):
        return "disconnect"
    m = _WIFI_JOIN.match(s)
    if not m:
        return None
    if m.group("art") and m.group(2):
        return PLANNER  # "The Office Wi-Fi": "The Office" or "Office"?
    network = (m.group(2) or m.group(3) or "").strip()
    if _WIFI_WHEN.fullmatch(network):
        return PLANNER  # "connect to Wi-Fi again": reconnect, but to which?
    if not name_ok(network):
        return None
    plain = network
    network = as_written(network, text)
    if network and s.endswith(plain) and re.search(r"[^\s,.!]\s+please[.!]*$", text.strip(), re.I):
        return PLANNER  # "Office Please": a name, or politeness?
    if network and s.endswith(plain):
        # Cleaning dropped the sentence's end: "Acme Inc." may be the saved
        # name. The client tries it as said first.
        said = re.sub(r",?\s+please[.!]*$", "", text.strip(), flags=re.I).rstrip()
        stop = re.search(r"[.!]+$", said)
        if stop:
            if not said[: stop.start()].endswith(network):
                return PLANNER  # "Studio !": unclear
            network += stop.group(0)
            if len(network) > max_chars:
                return PLANNER
    return "connect " + quote(network) if network else PLANNER
