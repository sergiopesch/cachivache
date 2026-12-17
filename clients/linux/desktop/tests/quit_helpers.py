"""Check descendants of the fake-service app after Quit, on Linux.

Run this standalone inside an isolated display and session bus:
    xvfb-run -a dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/quit_helpers.py
"""

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

PR_SET_CHILD_SUBREAPER = 36


def reap(timeout: float) -> tuple[int, float]:
    """Collect even an already exited helper. Its status still matters."""
    start = time.monotonic()
    count = 0
    failures = []
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid:
            count += 1
            code = os.waitstatus_to_exitcode(status)
            if code:
                failures.append(code)
        elif time.monotonic() - start >= timeout:
            raise TimeoutError(f"App descendants still present {timeout:g} s after Quit")
        else:
            time.sleep(0.001)
    elapsed = time.monotonic() - start
    if failures:
        raise RuntimeError(f"App descendants exited unsuccessfully: {failures}")
    return count, elapsed


def main():
    # Only this launcher adopts orphaned descendants. The display and
    # session bus are outside its process tree. No global process scan.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    fixture = Path(__file__).with_name("app_e2e.py")
    subprocess.run([sys.executable, str(fixture), "--check-stage"], check=True, timeout=60)
    count, elapsed = reap(3.0)
    print(f"Quit: collected {count} descendants in {elapsed * 1000:.1f} ms after app exit")


if __name__ == "__main__":
    main()
