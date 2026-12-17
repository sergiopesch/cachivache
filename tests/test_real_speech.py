"""The fixed set of real-style utterances (tests/data/real_speech.json).

Sergio's 10x accuracy bar (17 Dec): the same lines are checked here as text
on every change and spoken through the silent test microphone on the laptop
after every install. Here: which requests are found in what was said, in
order, and that each one that needs no model is handled without one.
"""

import json
from pathlib import Path

import pytest

from freefall import instant
from freefall.tools import answer as answers

CASES = json.loads((Path(__file__).parent / "data" / "real_speech.json").read_text())["cases"]


def handled(clause: str) -> str:
    """How the brain handles one request before any model is asked."""
    for words in (clause, instant.spoken_form(clause)):
        intent = instant.match(words, supports_music_search=True, platform="linux", supports_media=True)
        if intent is not None:
            return f"instant:{intent.kind}"
    if answers.weather_place(clause):
        return "forecast"
    if answers.early_shop(clause):
        return "shop"
    if answers.follow_up(clause):
        return "follow-up"
    return "router"


@pytest.mark.parametrize("case", CASES, ids=[c["said"][:40] for c in CASES])
def test_what_was_said_gives_these_requests_handled_this_way(case):
    found = answers.spoken_requests(instant.heard_play(case["said"])) or []
    assert [[clause, handled(clause)] for clause in found] == case["want"]


def test_the_set_covers_every_kind_of_handling_and_silence():
    kinds = {how.split(":")[0] for c in CASES for _, how in c["want"]}
    assert kinds == {"instant", "forecast", "shop", "follow-up", "router"}
    assert sum(not c["want"] for c in CASES) >= 4  # chatter that must run nothing
