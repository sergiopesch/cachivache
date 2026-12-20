"""Exercise the Shell placement module without starting a desktop."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("module", ["placement.mjs", "snapshot.mjs", "target.mjs", "notice_commit.mjs"])
def test_shell_placement(module):
    script = Path(__file__).resolve().parents[1] / "clients/linux/desktop/tests" / module
    if node := shutil.which("node"):
        command = [node]
    elif gjs := shutil.which("gjs"):
        command = [gjs, "-m"]
    else:
        pytest.skip("needs Node or GJS")
    subprocess.run([*command, str(script)], check=True, timeout=15)
