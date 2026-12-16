"""A Wi-Fi change is run without asking only when the user's task asks for
exactly that change; anything else is confirmed first."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.safety.gate import SafetyGate


def verdict(line: str, task: str, mode: str = "mutating", recent: str = ""):
    gate = SafetyGate(None, mode=mode)
    return asyncio.run(gate.assess(parse_line(line), None, f"Task: {task}\nRecent: {recent}"))


@pytest.mark.parametrize(
    "line,task",
    [
        ("wifi off", "turn off the wifi"),
        ("wifi on", "Turn on the Wi-Fi."),
        ("wifi disconnect", "disconnect from the wifi"),
        ('wifi connect "Office"', "connect to Office wi-fi"),
        ("wifi off", "Please turn off my Wi-Fi"),
    ],
)
def test_a_task_asking_for_exactly_this_change_runs(line, task):
    assert verdict(line, task).action == "allow"


@pytest.mark.parametrize(
    "line,task",
    [
        ("wifi off", "Read the number of unread emails"),
        ("wifi off", "Look up the jacket price online"),
        ("wifi off", "Is my Wi-Fi on?"),
        ("wifi off", "No apagues el wifi"),
        ("wifi off", "Turn on the Wi-Fi"),
        ("wifi off", "connect to the Office wi-fi"),
        ('wifi connect "Home"', "connect to the Office wi-fi"),
        ('wifi connect "Office"', "connect to The Office Wi-Fi"),  # or "The Office"?
        ("wifi disconnect", "turn on the wifi"),
        ("wifi off", "apaga el wifi"),  # no Spanish Wi-Fi grammar yet: ask
    ],
)
def test_anything_else_asks_first(line, task):
    v = verdict(line, task)
    assert v.action == "confirm" and "Wi-Fi" in v.reason, (line, task, v)


def test_only_the_task_counts_not_recent_actions():
    assert verdict("wifi off", "Read my email", recent="wifi off").action == "confirm"


@pytest.mark.parametrize(
    "task",
    [
        "Turn off the Wi-Fi\nRecent: Correction: leave Wi-Fi on.",
        "Turn off the Wi-Fi\nactually, leave it on",
        "Turn off the Wi-Fi\r\nactually, leave it on",
    ],
)
def test_a_task_of_several_lines_is_never_taken_as_the_request(task):
    v = verdict("wifi off", task, recent="screenshot")
    assert v.action == "confirm" and v.reason.startswith("the task did not ask"), v


def test_gate_off_leaves_it_alone():
    assert verdict("wifi off", "Read the number of unread emails", mode="off").action == "allow"


def test_with_confirmations_off_an_unasked_wifi_change_is_denied():
    gate = SafetyGate(None, confirmations=False)
    cmd = parse_line("wifi off")
    v = asyncio.run(gate.check(cmd, None, "Task: Read my email\nRecent: "))
    assert v.action == "deny", v
    ok = asyncio.run(gate.check(cmd, None, "Task: turn off the wifi\nRecent: "))
    assert ok.action == "allow", ok
