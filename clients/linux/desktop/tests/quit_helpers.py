"""Check Linux helpers after the fake-service tray or stage window fixture exits.

Run this standalone inside an isolated display and session bus:
    xvfb-run -a dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/quit_helpers.py
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def helper_name(pid: int) -> str:
    """Read only the short kernel name, never the command line."""
    try:
        name = Path(f"/proc/{pid}/comm").read_bytes().removesuffix(b"\n")
    except OSError:
        return "unknown"
    return ascii(name.decode(errors="replace"))


def reap(timeout: float) -> tuple[int, float, list[str]]:
    """Collect even an already exited helper. Its status still matters."""
    start = time.monotonic()
    count = 0
    failures = []
    signals = []
    while True:
        try:
            # Keep the exited child in /proc until we know whether to read its name.
            child = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            break
        if child is not None:
            pid = child.si_pid
            status = child.si_status
            if child.si_code == os.CLD_EXITED:
                if status:
                    failures.append(f"pid {pid} {helper_name(pid)} exit {status}")
            elif status in (signal.SIGTERM, signal.SIGKILL):
                signals.append(signal.Signals(status).name)
            else:
                failures.append(f"pid {pid} {helper_name(pid)} signal {status}")
            os.waitpid(pid, 0)
            count += 1
        elif time.monotonic() - start >= timeout:
            detail = f". Earlier failures: {', '.join(failures)}" if failures else ""
            raise TimeoutError(f"App descendants still present {timeout:g} s after Quit{detail}")
        else:
            time.sleep(0.001)
    elapsed = time.monotonic() - start
    if failures:
        raise RuntimeError(f"App descendants exited unsuccessfully: {', '.join(failures)}")
    return count, elapsed, signals


def run_fixture(command: list[str], timeout: float) -> tuple[int, float, list[str]]:
    # A helper can print a glibc error after Python has exited, even when
    # its sandbox wrapper exits successfully. A pipe here could fill or
    # hold the launcher open past the reap deadline. Keep stderr in RAM.
    with os.fdopen(os.memfd_create("stage-stderr"), "w+b") as log:
        try:
            subprocess.run(command, check=True, timeout=timeout, stderr=log)
            result = reap(3.0)
        finally:
            # On timeout a helper may still be writing. Snapshot the current
            # bytes without moving its file offset or waiting for EOF.
            fd = log.fileno()
            diagnostics = os.pread(fd, os.fstat(fd).st_size, 0)
            sys.stderr.buffer.write(diagnostics)
    if b"corrupted size vs. prev_size" in diagnostics or b"corrupted double-linked list" in diagnostics:
        raise RuntimeError("Allocator corruption reported during the stage check")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--window", choices=("wide", "narrow"), help="Run the stage contrast fixture instead of the tray"
    )
    parser.add_argument("--isolated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    # As PID 1 we adopt only the fixture's descendants. On any exit
    # Linux kills and reaps everything still in this private namespace,
    # even helpers in their own process groups. The bus and Xvfb stay outside.
    if not args.isolated:
        os.execvp(
            "unshare",
            [
                "unshare",
                "--user",
                "--map-current-user",
                "--pid",
                "--fork",
                "--mount-proc",
                "--kill-child",
                sys.executable,
                __file__,
                "--isolated",
                *sys.argv[1:],
            ],
        )
    if os.getpid() != 1:
        raise RuntimeError("Quit check requires a private PID namespace")
    here = Path(__file__).resolve()
    if args.window:
        fixture = here.parents[4] / "assets/linux/stage/check_window.py"
        os.environ["PYTHONPATH"] = str(here.parents[1])
        flags = ["--contrast"]
        if args.window == "narrow":
            flags.append("--narrow")
        count, elapsed, signals = run_fixture([sys.executable, str(fixture), *flags], 300)
    else:
        fixture = here.with_name("app_e2e.py")
        count, elapsed, signals = run_fixture([sys.executable, str(fixture), "--check-stage"], 60)
    print(f"Quit: collected {count} descendants in {elapsed * 1000:.1f} ms after collecting the fixture")
    if signals:
        print("Helpers ended by signal:", ", ".join(signals))


if __name__ == "__main__":
    main()
