"""Linux Quit diagnostics without GTK, a real desktop or namespace privileges."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clients/linux/desktop/tests"))

import quit_helpers  # noqa: E402

pytestmark = pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="Linux Quit fixture")


def test_late_allocator_warning_fails_even_if_all_exit_codes_are_zero(monkeypatch, capsysbinary):
    # Simulate a helper writing to the inherited descriptor after the fixture exits.
    def launch(command, *, stderr, **options):
        def collect(timeout):
            os.write(stderr.fileno(), b"corrupted size vs. prev_size in fastbins\n")
            return 1, 0.01, []

        monkeypatch.setattr(quit_helpers, "reap", collect)

    monkeypatch.setattr(subprocess, "run", launch)
    with pytest.raises(RuntimeError, match="Allocator corruption"):
        quit_helpers.run_fixture(["fixture"], 60)
    assert capsysbinary.readouterr().err == b"corrupted size vs. prev_size in fastbins\n"


def test_ordinary_stderr_keeps_helper_results(monkeypatch, capsysbinary):
    result = (2, 0.1, ["SIGTERM"])
    monkeypatch.setattr(quit_helpers, "reap", lambda timeout: result)
    command = [sys.executable, "-c", "import os; os.write(2, b'x' * 200000)"]
    assert quit_helpers.run_fixture(command, 5) == result
    assert capsysbinary.readouterr().err == b"x" * 200000


def test_fixture_failure_keeps_stderr_and_exit_code(capsysbinary):
    command = [sys.executable, "-c", "import sys; print('failed', file=sys.stderr); sys.exit(9)"]
    with pytest.raises(subprocess.CalledProcessError) as error:
        quit_helpers.run_fixture(command, 5)
    assert error.value.returncode == 9
    assert capsysbinary.readouterr().err == b"failed\n"


def test_reap_timeout_keeps_diagnostics(monkeypatch, capsysbinary):
    def stalled(timeout):
        raise TimeoutError("still running")

    monkeypatch.setattr(quit_helpers, "reap", stalled)
    command = [sys.executable, "-c", "import sys; print('corrupted size vs. prev_size', file=sys.stderr)"]
    with pytest.raises(TimeoutError, match="still running"):
        quit_helpers.run_fixture(command, 5)
    assert capsysbinary.readouterr().err == b"corrupted size vs. prev_size\n"
