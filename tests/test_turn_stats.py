import json
import os

import pytest

from freefall.cli import main


def test_turn_stats_separate_routes_and_report_coverage(tmp_path, capsys):
    path = tmp_path / "private.jsonl"
    rows = [{"type": "turn_done", "text": "private", "input_tokens": 600}]
    rows.extend(
        dict(type="turn_timing", instant=False, turn_ms=i, task_id="private", context="private")
        for i in range(20, 0, -1)
    )
    rows[1].update(input_tokens=0, output_tokens=6, model_ms=2.5)
    rows[2].update(input_tokens=12, output_tokens=None)
    rows[3].update(input_tokens=True, output_tokens=-1, model_ms="private")
    rows[4].update(input_tokens=2.5, output_tokens="private", model_ms=float("nan"))
    rows[5].update(input_tokens=2**100, model_ms=float("inf"))
    rows.append(dict(type="turn_timing", instant=True, turn_ms=1, ack_ms=0))
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert main(["replay", "--turn-stats", str(path)]) == 0
    captured = capsys.readouterr()
    assert "private" not in captured.out and not captured.err
    result = json.loads(captured.out)
    planner = result["planner"]
    assert planner["turns"] == 20
    assert planner["turn_ms"] == {"n": 20, "median": 10.5, "p95": 19}
    assert planner["input_tokens"] == {"n": 2, "median": 6, "p95": 12, "sum": 12}
    assert planner["output_tokens"] == {"n": 1, "median": 6, "p95": 6, "sum": 6}
    assert planner["model_ms"] == {"n": 1, "median": 2.5, "p95": 2.5}
    assert result["instant"]["turns"] == 1
    assert result["instant"]["ack_ms"] == {"n": 1, "median": 0, "p95": 0}
    assert "model_ms" not in result["instant"]


def test_turn_stats_read_latest_file_and_accept_missing_measurements(tmp_path, capsys):
    old = tmp_path / "z.jsonl"
    old.write_text("broken\n", encoding="utf-8")
    os.utime(old, (1, 1))
    (tmp_path / "a.jsonl").write_text('{"type":"turn_timing","instant":false,"turn_ms":0}', encoding="utf-8")
    assert main(["replay", str(tmp_path), "--turn-stats"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["planner"]["input_tokens"] == {"n": 0, "median": None, "p95": None, "sum": None}
    assert stats["instant"]["turns"] == 0


@pytest.mark.parametrize(
    "bad", [None, "", '{"type":"turn_done","text":"private"}', '{"type":"turn_timing","instant":1}']
)
def test_turn_stats_reject_missing_or_unusable_logs(tmp_path, capsys, bad):
    path = tmp_path / "private.jsonl"
    if bad is not None:
        path.write_text(bad, encoding="utf-8")
    assert main(["replay", "--turn-stats", str(path)]) == 1
    captured = capsys.readouterr()
    assert not captured.out and captured.err and "private" not in captured.err


def test_turn_stats_never_echo_or_silently_summarize_an_interrupted_log(tmp_path, capsys):
    path = tmp_path / "private.jsonl"
    path.write_text('{"type":"turn_timing","instant":true,"turn_ms":2}\n{"private"', encoding="utf-8")
    assert main(["replay", "--turn-stats", str(path)]) == 1
    captured = capsys.readouterr()
    assert not captured.out and captured.err and "private" not in captured.err


@pytest.mark.parametrize("fields", [{}, {"instant": 0}, {"instant": "private"}, {"instant": None}])
def test_turn_stats_reject_a_malformed_route_even_after_valid_turns(tmp_path, capsys, fields):
    path = tmp_path / "private.jsonl"
    rows = [
        {"type": "turn_timing", "instant": False, "turn_ms": 1, "input_tokens": 80},
        {"type": "turn_timing", "turn_ms": 10, "input_tokens": 90, **fields},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    assert main(["replay", "--turn-stats", str(path)]) == 1
    captured = capsys.readouterr()
    assert not captured.out and captured.err and "private" not in captured.err
