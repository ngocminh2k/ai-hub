"""The shell with the real nats-server, registry, router and worker, and the built-in processes.json. The hub's code is
a copy that sees no network but this machine: the real hub of whoever runs this must not notice."""
import json
import shutil
import socket
import time
import urllib.request
from pathlib import Path

import pytest

import shell

REPO = Path(__file__).resolve().parents[2]
NATS = shutil.which("nats-server")
pytestmark = [pytest.mark.skipif(not shell.EXE.exists(), reason="build the app first: cargo build --locked"),
              pytest.mark.skipif(not NATS, reason="no nats-server")]
ALONE = """
lan_ip = lambda: None
tailscale_status = lambda: {}
discover = lambda *a, **k: []
resolve = lambda host, known=None: known or "127.0.0.1"
"""


@pytest.fixture
def real(bundle, tmp_path):
    app = bundle / "app"
    shutil.rmtree(app)
    for name in {"hub", "gateway", "docs", "services"} & {f.name for f in REPO.iterdir()}:
        shutil.copytree(REPO / name, app / name, ignore=shutil.ignore_patterns("__pycache__"))
    (app / "adapters").mkdir()  # no model: none of this machine's may be started
    for name in ("tools.json", "join.ps1"):
        shutil.copy2(REPO / name, app)
    (app / "bundle-manifest.json").write_text("{}")  # what an invite offers besides: machines without the app take it
    with open(app / "hub" / "pairing.py", "a", encoding="utf-8") as f:
        f.write("\nuv_exe = lambda: Path(__file__)\n")  # not from the internet
    with open(app / "hub" / "core.py", "a", encoding="utf-8") as f:
        f.write(ALONE)
    for path in map(Path, __import__("site").getsitepackages()):  # the libraries, next to the code
        if path.name == "site-packages":
            shutil.copytree(path, app, dirs_exist_ok=True, ignore=shutil.ignore_patterns(
                "__pycache__", "playwright*", "pytest*", "_pytest", "pip*"))
    real_nats = Path(NATS).resolve()
    shutil.copy2(real_nats, bundle / "bin" / real_nats.name)
    before = {f: f.stat().st_mtime_ns for f in app.rglob("*")}
    started, ports = [], {}

    def go(state, *args):
        """An app with this profile; a profile keeps its ports. The default is a new host."""
        ports.setdefault(state, shell.free_ports())
        started.append(shell.App(bundle, tmp_path / state, "--headless", *(args or ("--role", "host")), list_file=False,
                                 port=ports[state]))
        return started[-1]
    yield go
    for a in started:
        a.close()
    after = {f: f.stat().st_mtime_ns for f in app.rglob("*")}
    assert after == before  # the package is not written to


def get(app, path, key=None, method="GET"):
    request = urllib.request.Request(f"http://127.0.0.1:{app.port + 1}{path}", method=method)
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read())


def test_a_new_hub_lives_and_comes_back(real):
    app = real("hồ sơ")
    app.wait_state(60, tray="good", view="hub", role="host")
    print("ready after", app.state["at"])
    key = (app.folder / "router-key.txt").read_text()
    hub = get(app, "/v1/hub")["hub_id"]

    def machines():
        return get(app, "/v1/machines", key)["machines"]
    deadline = time.monotonic() + 20
    while not machines():
        assert time.monotonic() < deadline
        time.sleep(0.2)
    assert machines()[0]["online"]
    # only this machine can reach it
    for port in (app.port, app.port + 1):
        with pytest.raises(OSError):
            socket.create_connection((socket.gethostbyname(socket.gethostname()), port), 1).close()

    t0 = time.monotonic()
    shell.kill(app.pid("router"))
    app.wait(lambda e: e["event"] == "exited")
    app.wait_state(tray="good", view="hub")
    assert get(app, "/v1/hub")["hub_id"] == hub
    print("router back after", time.monotonic() - t0)
    assert time.monotonic() - t0 < 10

    pids = [app.pid(n) for n in ("nats", "registry", "router", "worker")]
    app.process.kill()
    assert shell.gone(pids, 5) == []

    app = real("hồ sơ")
    app.wait_state(60, tray="good", view="hub")
    assert get(app, "/v1/hub")["hub_id"] == hub
    assert not any(key.encode() in f.read_bytes() for f in (app.folder / "logs").glob("*"))
    assert app.quit(30) == 0
    app.wait(lambda e: e["event"] == "end")
    ended = [(e["id"], e["code"]) for e in app.events if e["event"] == "exited"]
    assert ended[-1][0] == "nats" and dict(ended[:3]) == {"registry": 0, "router": 0, "worker": 0}


def key_of(app):
    return (app.folder / "router-key.txt").read_text()


def online(app):
    return [m for m in get(app, "/v1/machines", key_of(app))["machines"] if m["online"]]


def until(wanted, seconds):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if got := wanted():
                return got
            why = "not yet"
        except OSError as e:
            why = e
        assert time.monotonic() < deadline, why
        time.sleep(0.3)


def join(real, host, state):
    """A second profile with nothing but a code of the hub."""
    invite = get(host, "/v1/admin/invite", key_of(host), "POST")
    member = real(state, "--role", "worker")
    line = {"code": invite["code"], "host": "127.0.0.1", "port": host.port + 2}
    member.process.stdin.write(json.dumps(line).encode() + b"\n")
    member.process.stdin.flush()
    member.wait_state(60, tray="good", role="worker")
    return member


def test_two_machines_pair_with_a_code(real):
    host = real("máy A")
    host.wait_state(60, tray="good", view="hub", role="host")
    until(lambda: len(online(host)) == 1, 20)
    member = join(real, host, "máy B")
    until(lambda: len(online(host)) == 2, 20)
    assert not (member.folder / "hub-key.pem").exists()  # a member never holds the hub's own key
    assert member.quit(30) == 0
    until(lambda: len(online(host)) == 1, 60)


def test_a_member_takes_over_from_a_dead_host_and_the_third_follows(real):
    first = real("máy A")
    first.wait_state(60, tray="good", view="hub", role="host")
    hub = get(first, "/v1/hub")["hub_id"]
    second, third = join(real, first, "máy B"), join(real, first, "máy C")
    until(lambda: len(online(first)) == 3, 30)
    until((second.folder / "host-backup.json").exists, 60)

    pids = [first.pid(n) for n in ("nats", "registry", "router", "worker")]
    first.process.kill()
    assert shell.gone(pids, 5) == []
    t0 = time.monotonic()
    second.command("promote")
    second.wait_state(180, tray="good", role="host", view="hub")
    print("the new host after", time.monotonic() - t0)
    assert get(second, "/v1/hub")["hub_id"] == hub
    until(lambda: len(online(second)) == 2, 90)
    print("the third machine after", time.monotonic() - t0)
    assert third.process.poll() is None
