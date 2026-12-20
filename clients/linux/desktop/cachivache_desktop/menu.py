"""The tray menu as plain data, so its wording and logic are testable."""

from __future__ import annotations

from dataclasses import dataclass

from .state import Phase, Status, describe_turn


@dataclass(frozen=True)
class Item:
    id: int
    label: str = ""
    action: str = ""  # empty: an inert line
    enabled: bool = True
    separator: bool = False
    toggle: bool | None = None  # None: not a checkbox


SEPARATOR = "-"

# Stable ids per action (DBusMenu clients cache them).
IDS = {
    "status": 1,
    "last": 2,
    "show_status": 10,
    "show_results": 15,
    "pause": 11,
    "resume": 12,
    "start": 13,
    "restart": 14,
    "keys": 20,
    "logs": 21,
    "autostart": 22,
    "quit": 30,
}


def build(status: Status, autostart: bool, has_keys: bool, *, has_results: bool = False, unread: int = 0) -> list[Item]:
    items: list[Item] = []
    line = status.headline
    if status.hint:
        line = f"{line}: {status.hint}"
    items.append(Item(IDS["status"], line, enabled=False))
    last = status.last_turn()
    if last is not None:
        items.append(Item(IDS["last"], describe_turn(last), enabled=False))
    items.append(Item(100, separator=True))
    label = f"Show results ({unread})" if unread else "Show results"
    items.append(Item(IDS["show_results"], label, "show_results", enabled=has_results))
    items.append(Item(IDS["show_status"], "Show status", "show_status"))
    if status.phase == Phase.OFF or status.phase == Phase.ERROR and not status.services_running:
        items.append(Item(IDS["start"], "Start", "start", enabled=status.controls_available))
    elif status.phase == Phase.PAUSED:
        items.append(Item(IDS["resume"], "Resume listening", "resume"))
    else:
        items.append(Item(IDS["pause"], "Pause listening", "pause", enabled=status.phase != Phase.STARTING))
    items.append(
        Item(IDS["restart"], "Restart", "restart", enabled=status.controls_available and status.phase != Phase.STARTING)
    )
    items.append(Item(101, separator=True))
    if has_keys:
        items.append(Item(IDS["keys"], "API keys…", "keys"))
    items.append(Item(IDS["logs"], "Open logs folder", "logs", enabled=status.controls_available))
    items.append(Item(IDS["autostart"], "Start at login", "autostart", toggle=autostart))
    items.append(Item(102, separator=True))
    items.append(Item(IDS["quit"], "Quit Cachivache", "quit"))
    return items
