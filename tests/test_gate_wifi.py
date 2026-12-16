"""A Wi-Fi change the user's task never asked for is confirmed, not run."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.safety.gate import SafetyGate


def verdict(line: str, task: str, mode: str = "mutating"):
    return asyncio.run(SafetyGate(None, mode=mode).assess(parse_line(line), None, f"Task: {task}\nRecent: "))


@pytest.mark.parametrize("line", ["wifi off", "wifi disconnect", 'wifi connect "Office"'])
def test_an_unrelated_task_cannot_change_wifi_without_asking(line):
    v = verdict(line, "Read the number of unread emails")
    assert v.action == "confirm" and "Wi-Fi" in v.reason


@pytest.mark.parametrize(
    "task",
    [
        "turn off the wifi",
        "connect to the Office wi-fi",
        "disconnect from the wireless network",
        "apaga el wifi",
        "conéctate a la red de la oficina",
    ],
)
def test_a_task_about_the_network_runs(task):
    assert verdict("wifi off", task).action == "allow"


def test_only_the_task_counts_not_recent_actions():
    ctx = "Task: Read the number of unread emails\nRecent: wifi on"
    v = asyncio.run(SafetyGate(None).assess(parse_line("wifi off"), None, ctx))
    assert v.action == "confirm"


def test_gate_off_leaves_it_alone():
    assert verdict("wifi off", "Read the number of unread emails", mode="off").action == "allow"
