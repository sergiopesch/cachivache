"""Aggregate opt-in app turn measurements without replaying session content."""

from collections.abc import Iterable
from statistics import median

_COMMON = ("stt_ms", "turn_ms", "decision_ms", "ack_ms")
_TOKENS = ("input_tokens", "output_tokens")
_FIELDS = {"planner": _COMMON + ("planner_ms", "model_ms") + _TOKENS, "instant": _COMMON}


def summarize(events: Iterable[dict]) -> dict:
    """Keep only numeric samples. A missing count is distinct from zero."""
    samples: dict[str, dict[str, list[int | float]]] = {
        route: {key: [] for key in fields} for route, fields in _FIELDS.items()
    }
    turns = dict.fromkeys(_FIELDS, 0)
    for event in events:
        if event["type"] != "turn_timing":
            continue
        if type(event.get("instant")) is not bool:
            raise ValueError("invalid turn route")
        route = "instant" if event["instant"] else "planner"
        turns[route] += 1
        for key, values in samples[route].items():
            value = event.get(key)
            if type(value) is int or (key not in _TOKENS and type(value) is float):
                # Exclude nonfinite values and numbers outside JSON's safe integer range.
                if 0 <= value < 2**53:
                    values.append(value)

    if not any(turns.values()):
        raise ValueError("no turn measurements")
    result: dict[str, dict[str, object]] = {}
    for route, fields in samples.items():
        result[route] = {"turns": turns[route]}
        for key, values in fields.items():
            values.sort()
            n = len(values)
            # Nearest rank, one-based ceil(0.95 * n).
            stats = {"n": n, "median": median(values) if n else None, "p95": values[(95 * n - 1) // 100] if n else None}
            if key in _TOKENS:
                stats["sum"] = sum(values) if n else None
            result[route][key] = stats
    return result
