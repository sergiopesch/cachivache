"""Check descendants of the fake-service app after Quit, on Linux.

Run this standalone inside an isolated display and session bus:
    xvfb-run -a dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/quit_helpers.py
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def reap(timeout: float) -> tuple[int, float, list[str]]:
    """Collect even an already exited helper. Its status still matters."""
    start = time.monotonic()
    count = 0
    failures = []
    signals = []
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid:
            count += 1
            code = os.waitstatus_to_exitcode(status)
            if code in (-signal.SIGTERM, -signal.SIGKILL):
                signals.append(signal.Signals(-code).name)
            elif code:
                failures.append(code)
        elif time.monotonic() - start >= timeout:
            raise TimeoutError(f"App descendants still present {timeout:g} s after Quit")
        else:
            time.sleep(0.001)
    elapsed = time.monotonic() - start
    if failures:
        raise RuntimeError(f"App descendants exited unsuccessfully: {failures}")
    return count, elapsed, signals


def main():
    # As PID 1 we adopt only the fixture's descendants. On any exit
    # Linux kills and reaps everything still in this private namespace,
    # even helpers in their own process groups. The bus and Xvfb stay outside.
    if sys.argv[1:] != ["--isolated"]:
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
            ],
        )
    if os.getpid() != 1:
        raise RuntimeError("Quit check requires a private PID namespace")
    fixture = Path(__file__).with_name("app_e2e.py")
    subprocess.run([sys.executable, str(fixture), "--check-stage"], check=True, timeout=60)
    count, elapsed, signals = reap(3.0)
    print(f"Quit: collected {count} descendants in {elapsed * 1000:.1f} ms after collecting the app")
    if signals:
        print("Helpers ended by signal:", ", ".join(signals))


if __name__ == "__main__":
    main()
