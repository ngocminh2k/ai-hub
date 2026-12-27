"""The app as it is installed, from its own installer (task 5.1): with the hub, Python and libraries it brings along.
Its hub installs a small model from Hugging Face and answers a chat with it (add-model-install, task 6.2): 130 MB.

    python installed.py --unpacked <folder>            Windows: only runs a copy of it, in a read-only folder with accents
                                                       and spaces; it looks for no other hub in the network and uses
                                                       no GPU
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
import urllib.error
import urllib.request
from pathlib import Path

import shell
from test_bundle import read_only
from test_real_hub import ALONE

WINDOWS = os.name == "nt"
PARTS = ("nats", "registry", "router", "worker")
HOME = Path(os.environ["LOCALAPPDATA"], "AI Hub") if WINDOWS else Path("/Applications/AI Hub.app")
SECRETS = ("nats.conf", "token.txt", "hub-cert.pem", "hub-key.pem", "hub.json", "router-key.txt", "host.json")
# 105 MB, Apache-2.0, no token needed; this very version, as the page installs what it was shown
MODEL = ("https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/blob/09816acd5d99df7be770d85ea30822623dab342c/"
         "SmolLM2-135M-Instruct-Q4_K_M.gguf")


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


def ask(app, path, method="GET", body=None, timeout=15):
    """-> the answer, still open"""
    key = (app.folder / "router-key.txt").read_text().strip()
    request = urllib.request.Request(f"http://127.0.0.1:{app.port + 1}{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)


def get(app, path, *args, **kw):
    with ask(app, path, *args, **kw) as answer:
        return json.loads(answer.read())


def whose_fault(said):
    """The hub could not download: the same places, asked by the system's own curl, tell who is to blame."""
    tools = json.loads((shell.ROOT.parent / "tools.json").read_text(encoding="utf-8"))["llama.cpp"]["files"]
    failed, repo = [], MODEL.split("/blob/")[0]
    for url in (repo.replace(".co/", ".co/api/models/"), MODEL.replace("/blob/", "/resolve/"),
                tools["windows-cpu" if WINDOWS else "macos"][0]["url"]):
        curl = subprocess.run(["curl", "-sSL", "--max-time", "30", "-r", "0-99", "-o", os.devnull, "-w", "%{http_code}",
                               url], capture_output=True, text=True)
        if curl.stdout not in ("200", "206"):
            failed.append(f"{url}: HTTP {curl.stdout} {curl.stderr.strip()}")
    return (f"NOT THE HUB: Hugging Face or GitHub does not answer curl either: {failed}; the hub said: {said}" if failed
            else f"THE HUB: curl reaches Hugging Face and GitHub from here, the hub does not: {said}")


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

    def model(self, host, member):
        """As the page does it: read the link, install on the member, chat, remove."""
        began = time.monotonic()

        def say(what):
            print(f"model: {time.monotonic() - began:5.1f} s: {what}", flush=True)

        def read():
            try:
                return get(host, "/v1/admin/models/inspect", "POST", {"source": MODEL}, 25)
            except urllib.error.HTTPError as e:
                refused.append(e.read().decode())
                assert e.code == 502, refused[-1]  # else Hugging Face did not answer
        refused = []
        try:
            seen = until(read, 60, "Hugging Face is read")
        except AssertionError:
            raise AssertionError(whose_fault(refused[-1])) from None
        option = next(o for o in seen["options"] if o["selected"])
        me = json.loads((member.folder / "worker.json").read_text(encoding="utf-8"))["machine_id"]
        row = next(m for m in option["machines"] if m["id"] == me)
        say(f"read: {option['file']}, {option['download_bytes'] / 1e6:.0f} MB, {seen['license']['id']}; {row}")
        assert row["eligible"], row
        name = get(host, "/v1/admin/models", "POST", {"repo": seen["repo"], "commit": seen["commit"], "machine": me,
                                                      "file": option["file"]}, 25)["name"]
        now = {}

        def ready():
            m = next(m for m in get(host, "/v1/admin/models")["models"] if m["name"] == name)
            if (m["state"], m["error"]) != (now.get("state"), now.get("error")):
                say(f"{m['state']}, {m['bytes_done'] / 1e6:.0f} of {m['bytes_total'] / 1e6:.0f} MB {m['error'] or ''}")
            now.update(m)
            return m["state"] in ("ready", "failed")
        with contextlib.suppress(AssertionError):
            until(ready, 600, "the model is ready")
        if now["state"] != "ready":
            said = f"{now['state']} after {time.monotonic() - began:.0f} s: {now['error']}"
            network = now["state"] == "downloading" or (now["error"] or {}).get("code") in ("network", "gone", "gated")
            raise AssertionError(whose_fault(said) if network else f"THE HUB: {said}")

        question = {"model": name, "max_tokens": 24, "temperature": 0,
                    "messages": [{"role": "user", "content": "What is the capital of France?"}]}
        text = get(host, "/v1/chat/completions", "POST", question, 120)["choices"][0]["message"]["content"]
        say(f"answered: {text!r}")
        assert "Paris" in text
        with ask(host, "/v1/chat/completions", "POST", {**question, "stream": True}, 120) as answer:
            lines = [line[6:].strip() for line in answer if line.startswith(b"data: ")]
        assert lines.pop() == b"[DONE]"
        words = [w for line in lines for c in json.loads(line)["choices"] if (w := c["delta"].get("content"))]
        assert len(words) > 3 and "Paris" in "".join(words), lines
        say(f"answered as a stream of {len(words)} pieces")
        shown = until(lambda: next((m["machines"][0] for m in get(host, "/v1/models")["data"] if m["id"] == name
                                    and m["machines"][0]["device"]), None), 30, "the device is known")
        say(f"it runs on {shown['device']} and takes {now['vram_mb']} MB")
        assert shown["device"] == "cpu" or not WINDOWS, shown  # GitHub's Windows has no GPU

        get(host, f"/v1/admin/models/{name}?rev={now['rev']}", "DELETE")
        until(lambda: not [*(member.folder / "models").glob(f"{name}-*")], 60, "the model's folder is gone")
        until(lambda: name not in [m["id"] for m in get(host, "/v1/models")["data"]], 30, "the model is off the list")
        say("removed")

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
        self.model(host, self.member(host))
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
    """-> the program of a copy that sees no network but this machine, and no GPU: the real hub of whoever runs this
    must not notice"""
    copy = folder / "Thử nghiệm AI Hub"
    shutil.copytree(unpacked, copy)
    manifest = copy / "app" / "bundle-manifest.json"
    listed = json.loads(manifest.read_text(encoding="utf-8"))
    no_gpu = '\nCMD, apple = ["no-such-nvidia-smi"], lambda: False\n'
    for name, more in (("hub/core.py", ALONE), ("hub/vram.py", no_gpu)):
        file = copy / "app" / name
        file.write_text(file.read_text(encoding="utf-8") + more, encoding="utf-8")
        listed[name] = hashlib.sha256(file.read_bytes()).hexdigest()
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
