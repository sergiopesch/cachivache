"""Exercise the Shell placement module without starting a desktop."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_shell_placement():
    script = Path(__file__).resolve().parents[1] / "clients/linux/desktop/tests/placement.mjs"
    if node := shutil.which("node"):
        command = [node]
    elif gjs := shutil.which("gjs"):
        command = [gjs, "-m"]
    else:
        pytest.skip("needs Node or GJS")
    subprocess.run([*command, str(script)], check=True, timeout=15)
