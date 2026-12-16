"""Linux-only phrases for instant system commands."""

import json
import re

# “Abre” also introduces requests like “abre una pestaña”. Only match
# complete app names. The client still resolves the original name locally.
OPEN_APPS_ES = {"spotify", "firefox", "google chrome", "chromium", "thunderbird", "vlc"}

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


def volume_request_es(text: str) -> str:
    """Allow one “por favor” only at the edge of a Spanish volume request."""
    if text.startswith(("por favor ", "por favor, ")):
        return text.split(" ", 2)[2]
    if text.endswith(" por favor"):
        return text.removesuffix(" por favor").removesuffix(",")
    return text


# Only absolute percentages. "Sube el volumen un 30%" is relative, and
# "volumen uno" could refer to a book. Leave both to the planner.
_VOLUME_SET_ES = re.compile(
    r"(?:(?:pon|ajusta) el )?volumen al (?:([0-9]{1,3})(?: *%| por ciento)|([a-záéíóú]+(?: y [a-z]+)?) por ciento)"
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


def spanish_volume(text: str) -> int | None:
    """Match a lowercased Spanish request to set an absolute volume."""
    match = _VOLUME_SET_ES.fullmatch(text)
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
