"""Linux Quit diagnostics without GTK, a real desktop or namespace privileges."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clients/linux/desktop/tests"))

import quit_helpers  # noqa: E402

pytestmark = pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="Linux Quit fixture")


@pytest.mark.parametrize(
    "warning",
    [b"corrupted size vs. prev_size in fastbins\n", b"corrupted double-linked list\n"],
)
def test_late_allocator_warning_fails_even_if_all_exit_codes_are_zero(monkeypatch, capsysbinary, warning):
    # Simulate a helper writing to the inherited descriptor after the fixture exits.
    def launch(command, *, stderr, **options):
        def collect(timeout):
            os.write(stderr.fileno(), warning)
            return 1, 0.01, []

        monkeypatch.setattr(quit_helpers, "reap", collect)

    monkeypatch.setattr(subprocess, "run", launch)
    with pytest.raises(RuntimeError, match="Allocator corruption"):
        quit_helpers.run_fixture(["fixture"], 60)
    assert capsysbinary.readouterr().err == warning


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


def test_failed_helpers_keep_their_own_name_and_status():
    # Give reap its own children so it cannot collect a pytest plugin's child.
    probe = """
import os
import quit_helpers

first = os.posix_spawn("/bin/sh", ["sh", "-c", "exit 139", "private-argument"], os.environ)
second = os.posix_spawn("/bin/sh", ["sh", "-c", "kill -USR1 $$"], os.environ)
third = os.posix_spawn("/bin/false", ["false"], os.environ)
try:
    quit_helpers.reap(5)
except RuntimeError as error:
    print(first, second, third)
    print(error)
else:
    raise AssertionError("Failed helpers passed")
assert quit_helpers.reap(0)[0] == 0
"""
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=Path(quit_helpers.__file__).parent,
        capture_output=True,
        text=True,
        check=True,
    )
    pids, message = result.stdout.splitlines()
    first, second, third = pids.split()
    assert f"pid {first} 'sh' exit 139" in message
    assert f"pid {second} 'sh' signal {signal.SIGUSR1.value}" in message
    assert f"pid {third} 'false' exit 1" in message
    assert "private-argument" not in message


def test_helper_name_escapes_controls_and_tolerates_missing_proc(monkeypatch):
    monkeypatch.setattr(Path, "read_bytes", lambda path: b"fake\n\x1b\xff\n")
    assert quit_helpers.helper_name(42) == r"'fake\n\x1b\ufffd'"

    def denied(path):
        raise PermissionError

    monkeypatch.setattr(Path, "read_bytes", denied)
    assert quit_helpers.helper_name(42) == "unknown"


def test_stalled_helper_does_not_hide_an_earlier_failed_exit(monkeypatch):
    # Exit 15 must fail even though termination by signal 15 is allowed.
    events = iter([SimpleNamespace(si_pid=42, si_code=os.CLD_EXITED, si_status=15), None])
    collected = []
    monkeypatch.setattr(os, "waitid", lambda *args: next(events))
    monkeypatch.setattr(os, "waitpid", lambda pid, options: collected.append(pid))
    monkeypatch.setattr(quit_helpers, "helper_name", lambda pid: "unknown")
    with pytest.raises(TimeoutError, match="pid 42 unknown exit 15"):
        quit_helpers.reap(0)
    assert collected == [42]
