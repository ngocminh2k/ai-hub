"""Shared by the tests of the desktop shell: a bundle whose hub is fake, and the app running on it.

The bundle has the layout of the installed one: python (this one), app/hub (answers `python -m hub app <verb>`),
app/part.py (any process of the hub) and processes.json. What a part does is in <state>/<id>.txt, read at each start.
"""
import itertools
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

WINDOWS = os.name == "nt"
ROOT = Path(__file__).resolve().parents[1]
# AI_HUB_EXE: another build of it, such as the one in target/release
EXE = Path(os.environ.get("AI_HUB_EXE") or
           ROOT / "src-tauri" / "target" / "debug" / ("aihub-desktop.exe" if WINDOWS else "aihub-desktop"))

HUB = r'''
import json, os, sys, time, pathlib
state = pathlib.Path(os.environ["AI_HUB_DIR"])
said = json.loads(sys.stdin.readline())
verb, role = sys.argv[2], state / "role.txt"
with open(state / "asked.txt", "a") as f:
    print(verb, json.dumps(said), file=f)
print("a warning on stderr", file=sys.stderr)
def file(name, default):
    return json.loads((state / name).read_text(encoding="utf-8")) if (state / name).exists() else default
def refuse_with(reason, message):
    print(json.dumps({"ok": False, "reason": reason, "message": message}))
    sys.exit()
def refuse(reason):
    refuse_with(reason, "English for the log")
record = state / "old-tasks.json"
worker = file("worker.json", {})
# what a code typed in the window leads to; the rest are for --headless
codes = {"22222222": "other_hub", "33333333": "refused", "44444444": "not_found", "55555555": "bad_answer"}
if verb == "status":
    answer = {"role": role.read_text() if role.exists() else None, "adoptable": (state / "tasks.txt").exists(),
              "models_dir": worker.get("models_dir") or str(state / "models"),
              "accept_installs": worker.get("accept_installs", True), "backup": file("backup.json", None)}
elif verb == "discover":
    answer = {"hubs": file("hubs.json", [])}
elif verb == "set":
    if "\t" in said.get("name", ""):
        refuse("bad_name")
    if said.pop("new_id", None):
        said["machine_id"] = "b" * 32
    (state / "worker.json").write_text(json.dumps({**worker, **said}), encoding="utf-8")
    answer = {}
elif verb == "pair" and said["code"] in codes and not said["replace"]:
    refuse(codes[said["code"]])
elif verb == "check-host":
    if (state / "check.txt").exists():
        print(json.dumps({"ok": False, "reason": "error", "message": "no network"}))
        sys.exit()
    if (state / "newer.txt").exists():
        role.write_text("worker")
    answer = {"role": role.read_text()}
elif verb == "check-old":
    if (state / "half.txt").exists():
        refuse_with("config_incompatible", "hub-key.pem is missing")
    answer = {}
elif verb == "take-over":
    record.write_text('{"v": 1, "pending": true}')
    if (state / "denied.txt").exists():
        refuse("tasks_denied")
    (state / "tasks.txt").write_text("off")
    role.write_text("host")
    answer = {"tasks": ["AIHub-Old"]}
elif verb == "give-back":
    if file("old-tasks.json", {}).get("pending"):
        role.unlink(missing_ok=True)
        (state / "tasks.txt").write_text("on")
        record.unlink()
    answer = {}
elif verb == "find-hub":
    if (state / "no-hub.txt").exists():
        refuse("not_found")
    answer = {"address": "127.0.0.1"}
elif verb == "keep":
    if (state / "keep-fails.txt").exists():
        refuse("not_writable")
    record.write_text('{"v": 1, "pending": false}')
    answer = {}
elif verb == "promote":
    time.sleep(3)
    if (state / "no-backup.txt").exists():
        print(json.dumps({"ok": False, "reason": "no_backup", "message": "no backup here"}))
        sys.exit()
    role.write_text("host")
    time.sleep(1)
    answer = {"epoch": 2}
elif verb == "init" or said.get("code") in ("GOOD", "11111111"):
    role.write_text("host" if verb == "init" else "worker")
    answer = {}
else:
    print(json.dumps({"ok": False, "reason": "refused", "message": "wrong code"}))
    sys.exit()
print(json.dumps({"ok": True, **answer}))
'''

PART = r'''
import http.server, json, os, pathlib, socket, socketserver, subprocess, sys, threading, time
name, port = sys.argv[1], int(sys.argv[2])
state = pathlib.Path(os.environ["AI_HUB_DIR"])
plan = state / (name + ".txt")
todo = plan.read_text().split() if plan.exists() else []
lock = threading.Lock()
def mark(what):
    with lock, open(state / (name + ".marks"), "a") as f:
        f.write(f"{time.time():.3f} {name} {what} {os.getpid()}\n")
def say(status, reason=None, jobs=()):
    os.write(1, b"\n@aihub " + json.dumps(dict(v=1, state=status, reason=reason, jobs=list(jobs))).encode() + b"\n")
mark("start")
(state / f"{name}.env").write_text(json.dumps(dict(os.environ)))
print("hello from", name, "tiếng Việt", flush=True)
if "crash" in todo:
    sys.exit(1)
if "misconfigured" in todo:
    say("degraded", "bad_config"); sys.exit(78)
if "child" in todo:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    (state / f"{name}.child").write_text(str(child.pid))
if name == "nats":
    if "mute" in todo:
        time.sleep(600)
    server = socket.create_server(("127.0.0.1", port))
    while True:
        server.accept()[0].close()
if port:
    html = (state / "page.html").read_bytes() if (state / "page.html").exists() else b"hub"
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            mark("GET " + self.path.replace(" ", "_"))
            api = state / (self.path.split("/")[-1].split("?")[0] + ".api")  # what a path of the API answers
            page = api.read_bytes() if api.exists() else html
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(page)
        def log_message(self, *a): pass
    class S(http.server.ThreadingHTTPServer):
        allow_reuse_address = os.name != "nt"  # as the real router
        server_bind = socketserver.TCPServer.server_bind  # http.server's also looks up a name: very slow on some Macs
    try:
        server = S(("127.0.0.1", port), H)
    except OSError:
        say("degraded", "port_in_use"); sys.exit(78)
    threading.Thread(target=server.serve_forever, daemon=True).start()
print("router on: ready", flush=True)  # a log line, not the channel
if "never-ready" in todo:
    time.sleep(600)
say("ready", jobs=[{"id": "1", "model": "qwen3"}] if "busy" in todo else [])
if "changed" in todo:
    plan.write_text(""); (state / "role.txt").write_text("worker"); time.sleep(0.5); sys.exit(79)
if "same-role" in todo:
    sys.exit(79)
for line in sys.stdin:
    if json.loads(line) == {"v": 1, "cmd": "stop"}:
        mark("stop")
        if "deaf" in todo:
            time.sleep(600)
        time.sleep(0.3)  # work that is finished first
        mark("end")
        sys.exit(0)
'''


def link(target, at):
    if WINDOWS:
        import _winapi
        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at)


def make_bundle(folder, processes=None, **extra):
    """-> the bundle's folder. Remove `python` in it (a link) before deleting it."""
    bundle = Path(folder) / "gói cài"
    (bundle / "app" / "hub").mkdir(parents=True)
    (bundle / "bin").mkdir()
    link(sys.base_prefix, bundle / "python")
    (bundle / "app" / "hub" / "__init__.py").write_text("")
    (bundle / "app" / "hub" / "__main__.py").write_text(HUB, encoding="utf-8")
    (bundle / "app" / "part.py").write_text(PART, encoding="utf-8")

    def part(name, port="0", ready="line", stop="line", roles=("host",), after=("nats",)):
        return {"id": name, "roles": roles, "exe": "{python}", "args": ["-B", "-s", "{app}/part.py", name, port],
                "cwd": "{app}", "after": after, "ready": ready, "stop": stop, "stop_seconds": 1}
    listed = processes or [part("nats", "{nats_port}", "tcp:{nats_port}", "end", after=()), part("registry"),
                           {**part("router", "{router_port}"), "env": {"AI_GATEWAY_HOST": "{bind}"}},
                           part("worker", roles=("host", "worker"))]
    write_list(bundle, processes=listed, **extra)
    return bundle


def write_list(bundle, processes, release="http://127.0.0.1:1/", **extra):
    (bundle / "processes.json").write_text(json.dumps(
        {"release": {"url": release, "page": "http://127.0.0.1:1/download"}, "processes": processes, **extra}))


_next = itertools.count(20000 + 600 * int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:]), 3)


def free_ports():
    """The first of three free ports in a row. Below those Windows gives out by itself, and no two tests get the same."""
    for first in _next:
        try:
            for port in range(first, first + 3):
                socket.create_server(("127.0.0.1", port)).close()
            return first
        except OSError:
            pass


class App:
    """The app, its events in `events`, and `state`, the last one of kind "state"."""

    def __init__(self, bundle, state, *args, port=None, env=None, list_file=True, exe=None):
        self.folder, self.port = Path(state), port or free_ports()
        self.folder.mkdir(parents=True, exist_ok=True)
        argv = [str(exe or EXE), *(["--bundle", str(bundle)] if bundle else []), "--state-dir", str(state),
                "--port-base", str(self.port)]
        argv += ["--processes", str(bundle / "processes.json")] if list_file else []
        self.t0 = time.monotonic()
        self.process = subprocess.Popen([*argv, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, env={**os.environ, **(env or {})})
        self.events, self.state, self._new = [], {}, queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                event = {"event": "text", "text": line.decode(errors="replace").strip()}
            self._new.put({**event, "at": time.monotonic() - self.t0})
        self._new.put({"event": "end", "at": time.monotonic() - self.t0})

    def wait(self, wanted, seconds=20):
        """The next event for which `wanted` is true. Those before it are passed over."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                event = self._new.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"not seen in {seconds} s; last events: {self.events[-6:]}") from None
            self.events.append(event)
            if event["event"] == "state":
                self.state = event
            if wanted(event):
                return event
            assert event["event"] != "end", f"the app ended: {self.process.wait()}; {self.events[-6:]}"

    def wait_state(self, seconds=20, **fields):
        return self.wait(lambda e: e["event"] == "state" and all(e[k] == v for k, v in fields.items()), seconds)

    def command(self, name):
        self.process.stdin.write(json.dumps({"cmd": name}).encode() + b"\n")
        self.process.stdin.flush()

    def pid(self, name):
        return [e["pid"] for e in self.events if e["event"] == "spawned" and e["id"] == name][-1]

    def asked(self):
        """The verbs `python -m hub app` was called with."""
        return [line.split()[0] for line in (self.folder / "asked.txt").read_text().splitlines()]

    def marks(self, name=""):
        """[(time, part, what, pid)]"""
        files = self.folder.glob(f"{name or '*'}.marks")  # one each: appends of two processes can get lost
        rows = [line.split() for file in files for line in file.read_text().splitlines()]
        return sorted((float(r[0]), r[1], " ".join(r[2:-1]), int(r[-1])) for r in rows)

    def quit(self, seconds=20):
        self.command("stop")
        return self.process.wait(seconds)

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)


class Firewall:
    """What stands in for the firewall of this machine: firewall.ps1 over fake cmdlets (fakefirewall.ps1)."""

    def __init__(self, folder, bundle):
        self.rules, self.answer, self.log = (Path(folder) / n for n in ("rules.txt", "answer.txt", "firewall.log"))
        self.nats, self.python = str(bundle / "bin" / "nats-server.exe"), str(bundle / "python" / "python.exe")
        self.env = {"SIM_RULES": str(self.rules), "SIM_ANSWER": str(self.answer), "SIM_LOG": str(self.log)}
        self.run = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                    str(Path(__file__).with_name("fakefirewall.ps1")), str(ROOT / "src-tauri" / "src" / "firewall.ps1")]
        self.shipped = {"run": self.run, "rules": str(self.rules)}

    def rule(self, program, more, action="Allow", group="AI Hub"):
        return f"v2.33|Action={action}|Active=TRUE|Dir=In|{more}|App={program}|Name=x|EmbedCtxt={group}|"

    def open(self, data):
        """As after "Cho phép": the rules, and the app's mark in its folder."""
        self.write(self.rule(self.nats, "Protocol=6|LPort=4222"), self.rule(self.python, "Protocol=17|LPort=5353"),
                   self.rule(self.python, "Protocol=6|LPort=8131|LPort=8132"))
        (data / "lan-open").write_text(self.python, encoding="utf-8")

    def write(self, *rules):
        self.rules.write_text("".join(r + "\n" for r in rules), encoding="utf-8")

    def read(self):
        return self.rules.read_text(encoding="utf-8").splitlines() if self.rules.exists() else []

    def asked(self):
        """What Windows would have asked the user for."""
        return self.log.read_text().split() if self.log.exists() else []

    def change(self, action):
        env = {**os.environ, **self.env, "AIHUB_FIREWALL": action, "AIHUB_NATS": self.nats, "AIHUB_PYTHON": self.python}
        return subprocess.run(self.run, env=env, stdin=subprocess.DEVNULL, capture_output=True)


class OldHub(threading.Thread):
    """A hub that Windows tasks run: it has NATS's port while <state>/tasks.txt says "on"."""

    def __init__(self, state, port):
        super().__init__(daemon=True)
        self.tasks, self.port, self.server, self.collided = state / "tasks.txt", port, None, False
        self.tasks.write_text("on")
        self.leave = threading.Event()
        self.start()

    def run(self):
        while not self.leave.wait(0.05):
            on = self.tasks.read_text() != "off"
            if on and not self.server:
                try:
                    self.server = socket.create_server(("127.0.0.1", self.port))
                except OSError:
                    self.collided = True  # the app's own NATS still runs
            elif not on and self.server:
                self.server.close()
                self.server = None

    def serves(self):
        return self.server is not None


def kill(pid):
    """That process only."""
    if WINDOWS:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=True, capture_output=True)
    else:
        os.kill(pid, 9)


def alive(pid):
    if WINDOWS:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True).stdout
        return f'"{pid}"'.encode() in out
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def gone(pids, seconds=5):
    """-> those still running after `seconds`"""
    deadline = time.monotonic() + seconds
    while left := [p for p in pids if alive(p)]:
        if time.monotonic() > deadline:
            return left
        time.sleep(0.1)
    return []
