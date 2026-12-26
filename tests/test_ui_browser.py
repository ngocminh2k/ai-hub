"""hub-web-ui in a real browser, against the real router with faked upstreams and hub.
The browser part is tests/ui/drive.py, run by the base Python: playwright is not a requirement of the hub.
It asks this process to read or change the fakes with "?<expression>" lines on its stdout."""
import glob, json, os, shutil, subprocess, sys, threading
from pathlib import Path

import pytest

from fakes import FakeNC
from test_router import env, ok  # noqa: F401 (env is a fixture)
import router

DRIVE = Path(__file__).parent / "ui" / "drive.py"
EVIL = "<img src=x onerror=alert(1)>"


def browser():
    """-> (python that has playwright, chromium executable), or skip."""
    shells = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium_headless_shell-*\*\*headless*.exe"))
    if not shells:
        pytest.skip("no browser: run `python -m playwright install chromium` outside the .venv")
    for python in (sys._base_executable, shutil.which("python")):
        if python and not subprocess.run([python, "-c", "import playwright"], capture_output=True).returncode:
            return python, max(shells, key=lambda p: int(p.split("chromium_headless_shell-")[1].split(os.sep)[0]))
    pytest.skip("no Python with playwright: `pip install playwright` outside the .venv")


def test_page_in_a_browser(env, monkeypatch):  # noqa: F811
    python, shell = browser()
    monkeypatch.setattr(router, "_muse_cache", None)
    env.nc.rows[:] = [FakeNC.row("d3", "ready", EVIL)]
    ok(env.nine, "GET", "/v1/models", body={"data": [{"id": "cx/a"}, {"id": EVIL}]})
    ok(env.muse, "GET", "/readyz", body={"status": "ok"})
    ok(env.muse, "GET", "/v1/models", body={"data": [{"id": "muse-video"}, {"id": "flow-video", "profiles": ["p"]}]})
    ok(env.muse, "POST", "/v1/videos", body={"id": "v0"}, delay=0.3)
    gate = threading.Event()  # holds the second half of the chat answer back
    event = lambda **choice: b"data: " + json.dumps({"choices": [choice]}).encode() + b"\n\n"
    ok(env.nine, "POST", "/v1/chat/completions", headers={"Content-Type": "text/event-stream"},
       chunks=[event(delta={"content": "first "}), lambda: gate.wait(10),
               event(delta={"content": EVIL}, finish_reason="stop")])
    names = {"nine": env.nine, "muse": env.muse, "nc": env.nc, "gate": gate, "ok": ok, "row": FakeNC.row}

    p = subprocess.Popen([python, str(DRIVE), f"http://127.0.0.1:{env.port}/", shell, router.KEY],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    watchdog = threading.Timer(120, p.kill)
    watchdog.start()
    said = []
    try:
        for line in p.stdout:
            if line.startswith("?"):
                p.stdin.write(json.dumps(eval(line[1:], names)) + "\n")
                p.stdin.flush()
            else:
                said.append(line)
    finally:
        watchdog.cancel()
        p.kill()
        p.wait()
    assert said[-1:] == ["done\n"], "".join(said)[-4000:]
