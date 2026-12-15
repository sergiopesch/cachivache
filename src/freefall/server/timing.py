"""Aggregate durations for one app-session turn. Never record request content."""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass

from ..providers.base import StreamTiming


@dataclass
class TurnTiming:
    decisions: int = 0
    decision_s: float = 0.0
    acks: int = 0
    ack_s: float = 0.0


def ms(seconds: float) -> float:
    return round(seconds * 1000, 3)


@contextmanager
def timed_turn(brain, turn, *, instant=False):
    """Measure the session planner and instant commands only when logging is on.

    Assessments can overlap each other and the model. Their sum isn't a
    partition of wall time. User confirmation isn't part of assessment.
    """
    if not brain.telemetry:
        yield
        return

    metrics = TurnTiming()
    brain.gate.turn_timing = brain.executor.turn_timing = metrics
    task_id = brain.executor.s.current
    started = time.monotonic()
    try:
        yield
    finally:
        brain.gate.turn_timing = brain.executor.turn_timing = None
        stream = getattr(brain.provider, "timing", None)
        # An interrupted turn may end before the provider starts a new request.
        if instant or not isinstance(stream, StreamTiming) or stream.request_start < started:
            stream = None
        brain.telemetry.event(
            "turn_timing",
            task_id=task_id,
            turn=turn,
            instant=instant,
            stt_ms=brain.stt_ms if turn == 1 else None,
            turn_ms=ms(time.monotonic() - started),
            planner_ms=ms(stream.request_start - started) if stream else None,
            model_ms=ms(stream.done_at - stream.request_start) if stream and stream.done_at is not None else None,
            input_tokens=stream.input_tokens if stream and type(stream.input_tokens) is int else None,
            output_tokens=stream.output_tokens if stream and type(stream.output_tokens) is int else None,
            decisions=metrics.decisions,
            decision_ms=ms(metrics.decision_s),
            acks=metrics.acks,
            ack_ms=ms(metrics.ack_s),
        )
