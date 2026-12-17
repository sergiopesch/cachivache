"""An `open` line runs without a decider call only when the user's own task
asks to open exactly that app or folder (#175); anything else is checked."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.safety.gate import SafetyGate


def verdict(line, task, *, user=True, recent=""):
    gate = SafetyGate(None, mode="mutating")
    gate.user_request = lambda: user
    return asyncio.run(gate.assess(parse_line(line), None, f"Task: {task}\nRecent: {recent}"))


@pytest.mark.parametrize(
    "line,task",
    [
        ('open "calculator"', "open the calculator"),
        ('open "Firefox"', "Open Firefox."),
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
    ],
)
def test_anything_else_is_risk_checked(line, task):
    v = verdict(line, task)
    assert not v.fast, (line, task, v)


def test_a_task_that_is_not_the_users_own_is_risk_checked():
    assert not verdict('open "calculator"', "open the calculator", user=False).fast


def test_only_the_task_counts_not_recent_actions():
    assert not verdict('open "calculator"', "Read my email", recent='open "calculator"').fast
