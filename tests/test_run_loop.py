"""Stopping the scheduled task kills only run-loop's PowerShell; nothing it started may outlive it."""
import ctypes, shutil, subprocess, sys, time
from ctypes import wintypes
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHILD = """import os, subprocess, sys, time
name = sys.argv[1] if sys.argv[1:] else "child"
if name == "child":
    subprocess.Popen([sys.executable, __file__, "grandchild"])
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".pid"), "w") as f:
    f.write(str(os.getpid()))
time.sleep(60)
"""


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_killing_the_loop_kills_what_it_started(tmp_path):
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    folder = tmp_path / "with space"
    folder.mkdir()
    (folder / "child.py").write_text(CHILD)
    (folder / "start.ps1").write_text(
        f"& '{ROOT / 'run-loop.ps1'}' -Delay 1 -Run {{ & '{sys.executable}' '{folder / 'child.py'}' }}\n",
        encoding="utf-8-sig")
    p = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(folder / "start.ps1")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    handles = []
    try:
        files = [folder / "child.pid", folder / "grandchild.pid"]
        deadline = time.monotonic() + 30
        while not all(f.exists() and f.read_text() for f in files):
            assert p.poll() is None and time.monotonic() < deadline, "the children did not start"
            time.sleep(0.2)
        # a handle, not the pid alone: a pid can be reused. 0x100001 = SYNCHRONIZE | PROCESS_TERMINATE
        handles = [k32.OpenProcess(0x100001, False, int(f.read_text())) for f in files]
        assert all(handles)
        p.kill()
        p.wait(10)
        assert [k32.WaitForSingleObject(h, 5000) for h in handles] == [0, 0], "a process outlived the loop"
    finally:
        p.kill()
        for h in handles:
            if h:
                k32.TerminateProcess(h, 1)
                k32.CloseHandle(h)
