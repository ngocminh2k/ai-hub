"""The window scenarios are in window_cases.py. They open real windows, so they run on a hidden desktop. With them runs
test_firewall.py, because hidden.py also gives up the rights of an administrator."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import shell


@pytest.mark.skipif(os.name != "nt", reason="needs a hidden desktop, which only Windows has")
@pytest.mark.skipif(not shell.EXE.exists(), reason="build the app first: cargo build --locked")
def test_window_scenarios():
    here = Path(__file__).parent
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    done = subprocess.run([sys.executable, here / "hidden.py", sys.executable, "-X", "utf8", "-m", "pytest", "-q",
                           "--tb=short", "-n", "4", "--dist", "worksteal", "-p", "no:cacheprovider",
                           str(here / "window_cases.py"), str(here / "test_firewall.py")],
                          stdin=subprocess.DEVNULL, capture_output=True, env=env)
    text = done.stdout.decode(errors="replace")
    print(text)
    assert done.returncode == 0 and " passed" in text and "skipped" not in text, text + done.stderr.decode()
