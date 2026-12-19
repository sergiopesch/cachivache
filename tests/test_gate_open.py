"""An `open` line runs without a decider call only when the user's own task
asks to open exactly that app or folder (#175); anything else is checked."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.decide.base import Answer
from freefall.safety.gate import SafetyGate


class Recording:
    """A decider that records each call and scores everything safe."""

    name = "recording"

    def __init__(self):
        self.calls = 0

    async def decide(self, questions, text="", images=()):
        self.calls += 1
        return [Answer(q.name, q.kind, score=0.0) for q in questions]


def verdict(line, task, *, user=True, recent="", platform="linux", fast_path=True, decider=None):
    gate = SafetyGate(decider, mode="mutating", platform=platform, fast_path=fast_path)
    gate.user_request = lambda: user
    return asyncio.run(gate.assess(parse_line(line), None, f"Task: {task}\nRecent: {recent}"))


@pytest.mark.parametrize(
    "line,task",
    [
        ('open "calculator"', "open the calculator"),
        ('open "Firefox"', "Open Firefox."),
        # A named site from the brain's own list (#690 bot review).
        ('open "https://www.youtube.com/"', "Go to YouTube"),
        ('open "https://mail.google.com/"', "Open Gmail"),
    ],
)
def test_the_users_own_open_needs_no_decider(line, task):
    v = verdict(line, task)
    assert v.action == "allow" and v.fast and "open exactly this" in v.reason, v


@pytest.mark.parametrize(
    "line,task",
    [
        ('open "Terminal"', "open the calculator"),  # another name
        ('open "calculator"', "what is the calculator for?"),
        ('open "calculator"', "don't open the calculator"),
        ('open "calculator"', "open the calculator\nthen delete my files"),
        ('open "calculator"', "Read my email"),
        ('open "https://example.com/"', "Go to YouTube"),  # not the listed address
    ],
)
def test_anything_else_is_risk_checked(line, task):
    v = verdict(line, task)
    assert not v.fast, (line, task, v)


def test_a_task_that_is_not_the_users_own_is_risk_checked():
    assert not verdict('open "calculator"', "open the calculator", user=False).fast


def test_only_the_task_counts_not_recent_actions():
    assert not verdict('open "calculator"', "Read my email", recent='open "calculator"').fast


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_only_on_linux(platform):
    assert not verdict('open "calculator"', "open the calculator", platform=platform).fast


def test_turning_the_fast_path_off_calls_the_decider():
    decider = Recording()
    v = verdict('open "calculator"', "open the calculator", fast_path=False, decider=decider)
    assert not v.fast and decider.calls == 1
    assert v.action == "allow" and v.backend == "recording" and v.risk == 0.0


def test_with_the_fast_path_on_the_decider_is_not_called():
    decider = Recording()
    v = verdict('open "calculator"', "open the calculator", decider=decider)
    assert v.fast and decider.calls == 0


def _brain_line(line, mine, *, user=True):
    d = Recording()
    gate = SafetyGate(d, mode="mutating", platform="linux")
    gate.user_request = lambda: user
    gate.brain_line = mine
    v = asyncio.run(gate.assess(parse_line(line), None, "Task: take me to that page I like\nRecent: "))
    return v, d.calls


def test_the_decision_steps_own_site_needs_no_third_opinion():
    # Round 35: every decided open waited 170 to 620 ms on a hosted risk call
    # after both readers had already chosen it.
    v, calls = _brain_line('open "https://example.org/"', 'open "https://example.org/"')
    assert v.action == "allow" and v.fast and calls == 0


@pytest.mark.parametrize(
    "line, mine, user",
    [
        ('open "https://example.org/"', None, True),  # nothing vouched for
        ('open "https://other.example/"', 'open "https://example.org/"', True),  # another address
        ('open "https://example.org/login"', 'open "https://example.org/"', True),
        ('open "https://example.org/"', 'open "https://example.org/"', False),  # not his own request
    ],
)
def test_any_other_address_is_still_risk_checked(line, mine, user):
    v, calls = _brain_line(line, mine, user=user)
    assert calls == 1


def test_a_minimise_takes_no_risk_score():
    # Like quit, minimise is not risk-checked: it closes nothing.
    _, calls = _brain_line('minimise "Spotify"', None)
    assert calls == 0
