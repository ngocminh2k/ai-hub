"""The app as it is installed, from its own installer (task 5.1): with the hub, Python and libraries it brings along.

    python installed.py --unpacked <folder>            Windows: only runs a copy of it, in a read-only folder with accents
                                                       and spaces; it looks for no other hub in the network
    python installed.py --installer <.exe or .dmg>     installs, runs, installs again, uninstalls: on a CI machine only
"""
import argparse
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import shell
from test_bundle import read_only
from test_real_hub import ALONE

WINDOWS = os.name == "nt"
PARTS = ("nats", "registry", "router", "worker")
HOME = Path(os.environ["LOCALAPPDATA"], "AI Hub") if WINDOWS else Path("/Applications/AI Hub.app")
SECRETS = ("nats.conf", "token.txt", "hub-cert.pem", "hub-key.pem", "hub.json", "router-key.txt", "host.json")


def hashes(folder):
    return {f.relative_to(folder).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in folder.rglob("*") if f.is_file()}


def config(app):
    return {name: (app.folder / name).read_bytes() for name in SECRETS}


def until(check, seconds, what):
    end = time.monotonic() + seconds
    while not (value := check()):
        assert time.monotonic() < end, f"not in {seconds} s: {what}"
        time.sleep(0.3)
    return value


def get(app, path, method="GET"):
    key = (app.folder / "router-key.txt").read_text().strip()
    request = urllib.request.Request(f"http://127.0.0.1:{app.port + 1}{path}", method=method,
                                     headers={"Authorization": f"Bearer {key}"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=15) as answer:
        return json.loads(answer.read())


def online(app):
    try:
        return sum(m["online"] for m in get(app, "/v1/machines")["machines"])
    except OSError:
        return 0


class Trial:
    def __init__(self, exe, folder):
        self.exe, self.folder, self.ports, self.apps = exe, folder, {}, []

    def start(self, state, role):
        port = self.ports.setdefault(state, shell.free_ports())
        app = shell.App(None, self.folder / state, "--headless", "--role", role, port=port, list_file=False, exe=self.exe)
        self.apps.append(app)
        return app

    def host(self):
        app = self.start("máy chủ", "host")
        app.wait_state(90, tray="good", view="hub", role="host")
        until(lambda: online(app) >= 1, 40, "the host's own worker is online")
        assert isinstance(get(app, "/v1/models")["data"], list)
        print("the hub answers after", round(app.state["at"], 1), "s", flush=True)
        return app

    def member(self, host):
        app = self.start("máy thêm", "worker")
        line = {"code": get(host, "/v1/admin/invite", "POST")["code"], "host": "127.0.0.1", "port": host.port + 2}
        app.process.stdin.write(json.dumps(line).encode() + b"\n")
        app.process.stdin.flush()
        app.wait_state(90, tray="good", role="worker")
        until(lambda: online(host) == 2, 40, "the member is online")
        print("a member was paired", flush=True)
        return app

    def window(self):
        """Windows: a first start with its window, on this desktop. A page is in it."""
        from hidden import web_view
        app = shell.App(None, self.folder / "cửa sổ", port=shell.free_ports(), list_file=False, exe=self.exe)
        self.apps.append(app)
        pid, log = app.process.pid, app.folder / "logs" / "app.log"
        until(lambda: web_view(pid) or log.exists() and "Open: " in log.read_text(encoding="utf-8"), 60, "a web view")
        assert web_view(pid), log.read_text(encoding="utf-8")
        assert app.quit(40) == 0
        print("the window opened", flush=True)

    def run(self):
        """A hub and a member; then the app is killed. -> the hub's files as they were"""
        host = self.host()
        self.member(host)
        before, pids = config(host), [host.pid(name) for name in PARTS]
        host.process.kill()
        assert shell.gone(pids, 5) == []
        self.close()
        return before

    def again(self, before):
        """The same hub, and the member comes back without a new code."""
        host = self.host()
        member = self.start("máy thêm", "worker")
        member.wait_state(90, tray="good", role="worker")
        until(lambda: online(host) == 2, 40, "the member is online again")
        assert config(host) == before
        assert member.quit(40) == 0 and host.quit(40) == 0

    def close(self):
        for app in self.apps:
            app.close()
        self.apps.clear()


def alone(unpacked, folder):
    """-> the program of a copy that sees no network but this machine: the real hub of whoever runs this must not notice"""
    copy = folder / "Thử nghiệm AI Hub"
    shutil.copytree(unpacked, copy)
    core, manifest = copy / "app" / "hub" / "core.py", copy / "app" / "bundle-manifest.json"
    core.write_text(core.read_text(encoding="utf-8") + ALONE, encoding="utf-8")
    listed = json.loads(manifest.read_text(encoding="utf-8"))
    listed["hub/core.py"] = hashlib.sha256(core.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(listed), encoding="utf-8")
    return copy / "aihub-desktop.exe"


def verify():
    if not WINDOWS:
        subprocess.run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", HOME], check=True)


def install(file, folder):
    """-> the program"""
    if WINDOWS:
        subprocess.run([file, "/S"], check=True, timeout=600)
        return HOME / "aihub-desktop.exe"
    disk = folder / "disk"
    subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", disk, file], check=True)
    try:
        shutil.rmtree(HOME, ignore_errors=True)
        subprocess.run(["ditto", disk / HOME.name, HOME], check=True)
    finally:
        subprocess.run(["hdiutil", "detach", disk], check=True)
    verify()
    return HOME / "Contents" / "MacOS" / "aihub-desktop"


def uninstall():
    if WINDOWS:
        subprocess.run([HOME / "uninstall.exe", "/S"], check=True, timeout=120)  # goes on in a copy of itself
        until(lambda: not HOME.exists(), 120, "the app's folder is gone")
        entry = subprocess.run(["reg", "query", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run", "/v", "AI Hub"],
                               capture_output=True)
        assert entry.returncode != 0, entry.stdout
    else:
        shutil.rmtree(HOME)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--unpacked", type=Path)
    ap.add_argument("--installer", type=Path)
    a = ap.parse_args()
    if a.installer and not os.environ.get("GITHUB_ACTIONS"):
        sys.exit("--installer changes the machine it runs on: only on GitHub Actions")
    with tempfile.TemporaryDirectory(prefix="aihub ", ignore_cleanup_errors=True) as temp:
        folder = Path(temp).resolve()
        trial = Trial(install(a.installer, folder) if a.installer else alone(a.unpacked, folder), folder)
        files = HOME if a.installer else trial.exe.parent
        with contextlib.nullcontext() if a.installer else read_only(files), contextlib.closing(trial):
            shipped = hashes(files)
            if WINDOWS and a.installer:
                trial.window()
            before = trial.run()
            if a.installer:
                install(a.installer, folder)  # over the one that is there
            trial.again(before)
            assert hashes(files) == shipped, "the app's own files changed"
            if a.installer:
                verify()
                uninstall()
            assert {n: (folder / "máy chủ" / n).read_bytes() for n in SECRETS} == before
    print("PASS")


if __name__ == "__main__":
    main()
