"""Runs the offline checks for scripts/linux (keys.sh, with-keys.sh) in the
Linux CI gate. They use a stand-in keyring and never touch a real one."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RUN = Path(__file__).parent / "linux_scripts" / "run.sh"


@pytest.mark.skipif(sys.platform != "linux" or shutil.which("bash") is None, reason="Linux scripts")
def test_linux_key_scripts_offline_checks():
    proc = subprocess.run(["bash", str(RUN)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
