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
