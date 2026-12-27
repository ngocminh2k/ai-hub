"""`python -m hub app <verb>`: what the desktop app calls to set up a hub, take over an old one and pair.
One JSON line in, one JSON line out. Temp folders, a fake task list, never the real hub."""
import asyncio, contextlib, io, json, os, re, shutil, socket, ssl, subprocess, sys, time
from pathlib import Path

import pytest

from fakes import FakeUpstream, free_port
from tlshub import TOKEN, need_nats
from test_pairing import CODE, cert, invited, new_machine  # noqa: F401
from hub import cli, core, hostinit, identity, pairing

ROOT = Path(__file__).resolve().parent.parent


def fake_tasks(monkeypatch, tasks):
    monkeypatch.setattr(hostinit, "TASKS_CMD", [sys.executable, "-c", f"print({json.dumps(tasks)!r})"])


@pytest.fixture(autouse=True)
def no_real_system(monkeypatch):
    """The pinned nats-server is not downloaded here, and the scheduled tasks of this PC are never read."""
    monkeypatch.setattr(hostinit, "nats_server", lambda: shutil.which("nats-server"))
    fake_tasks(monkeypatch, [])
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def app(monkeypatch, capsys):
    def call(verb, data=None):
        raw = data if isinstance(data, bytes) else (json.dumps({} if data is None else data) + "\n").encode()
        monkeypatch.setattr(sys, "stdin", type("In", (), {"buffer": io.BytesIO(raw)})())
        monkeypatch.setattr(cli.sys, "argv", ["hub", "app", verb])
        capsys.readouterr()
        cli.cli()
        call.out, call.err = capsys.readouterr()
        assert call.out.count("\n") == 1, call.out
        return json.loads(call.out)
    return call


def snapshot(folder):
    """Every file and folder below `folder`, files with their bytes."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}


def posix(path):
    return str(path).replace("\\", "/")


@contextlib.contextmanager
def serving(conf, port):
    """nats-server with `conf`, on 127.0.0.1 and a free port whatever the file says."""
    need_nats()
    p = subprocess.Popen(["nats-server", "-c", str(conf), "-a", "127.0.0.1", "-p", str(port)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        assert p.poll() is None, "nats-server did not start"
        yield
    finally:
        p.kill()
        p.wait()


def check_conf(conf):
    need_nats()
    r = subprocess.run(["nats-server", "-t", "-c", str(conf)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr


# ---- status ----

def test_status_of_an_empty_machine_writes_nothing(isolated_hub, app):
    assert app("status") == {"ok": True, "role": None, "adoptable": False,
                             "models_dir": str(isolated_hub / "models"), "accept_installs": True, "backup": None}
    assert snapshot(isolated_hub) == {}


def test_status_of_a_paired_machine_and_of_a_retired_hub(isolated_hub, app):
    (isolated_hub / "hub.json").write_text('{"url": "tls://ai-hub.local:4222", "ip": "10.0.0.8"}')
    (isolated_hub / "hub-cert.pem").write_text("cert")
    assert app("status")["role"] == "worker"
    (isolated_hub / "nats.conf").write_text("port: 4222\n")
    (isolated_hub / "host.json").write_text('{"v": 1, "epoch": 1, "host_id": "x", "retired": true}')
    got = app("status")
    assert got["role"] == "worker" and got["adoptable"] is False


# ---- init ----

def test_init_makes_a_hub_that_refuses_plain_connections(isolated_hub, app, tmp_path):
    need_nats()
    port = free_port()
    assert app("init", {"models_dir": str(tmp_path / "Mô hình"), "port": port}) == {"ok": True}
    token = (isolated_hub / "token.txt").read_text()
    key = (isolated_hub / "router-key.txt").read_text()
    assert re.fullmatch(r"t[0-9a-f]{64}", token) and re.fullmatch(r"[0-9a-f]{64}", key)
    worker = identity.load_worker(isolated_hub)
    assert worker["models_dir"] == str(tmp_path / "Mô hình") and (tmp_path / "Mô hình").is_dir()
    assert json.loads((isolated_hub / "host.json").read_text()) == {
        "v": 1, "epoch": 1, "host_id": worker["machine_id"], "retired": False}
    assert json.loads((isolated_hub / "hub.json").read_text()) == {"url": f"tls://127.0.0.1:{port}"}
    assert not (isolated_hub / "init.tmp").exists()
    check_conf(isolated_hub / "nats.conf")
    assert app("status")["role"] == "host"

    async def go():
        with pytest.raises(Exception):
            nc = await core.nats.connect(f"nats://127.0.0.1:{port}", token=token, connect_timeout=2,
                                         allow_reconnect=False)
            await nc.close()
        nc = await asyncio.wait_for(core.connect(), 10)
        assert nc._transport_encrypted
        await core.jetstream(nc)
        await nc.close()
    with serving(isolated_hub / "nats.conf", port):
        asyncio.run(go())


def test_secrets_are_never_printed_or_put_on_a_command_line(isolated_hub, app, tmp_path, monkeypatch):
    need_nats()
    ran, real = [], subprocess.Popen

    class Recorded(real):
        def __init__(self, args, *a, **kw):
            ran.append(str(args))
            super().__init__(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", Recorded)
    assert app("init", {"models_dir": str(tmp_path / "m")})["ok"]
    printed = [app.out, app.err]
    assert app("status")["ok"]
    hidden = [(isolated_hub / n).read_text() for n in ("token.txt", "router-key.txt")]
    hidden.append((isolated_hub / "hub-key.pem").read_text().splitlines()[1])
    assert ran and not any(s in text for s in hidden for text in (*printed, app.out, app.err, *ran))


@pytest.mark.parametrize("name", ["nats.conf", "hub.json", "token.txt", "hub-cert.pem", "hub-key.pem"])
def test_init_never_replaces_what_is_there(isolated_hub, app, tmp_path, name):
    (isolated_hub / name).write_text('{"url": "tls://ai-hub.local:4222"}')
    before = snapshot(isolated_hub)
    got = app("init", {"models_dir": str(tmp_path / "m")})
    assert (got["ok"], got["reason"]) == (False, "already_paired") and name in got["message"]
    assert snapshot(isolated_hub) == before


@pytest.mark.parametrize("moves", [0, 2, 6, 7])
def test_an_init_that_was_cut_short_can_be_run_again(isolated_hub, app, tmp_path, monkeypatch, moves):
    """The machine switched off in the middle: the next run makes the hub from the start."""
    need_nats()
    real, done = hostinit.os.replace, []

    def cut(src, dst):
        if Path(src).parent.name == "init.tmp" and Path(dst).parent.name != "init.tmp":  # a move into place
            if len(done) == moves:
                raise KeyboardInterrupt  # nothing after this line runs, as with a power cut
            done.append(dst)
        return real(src, dst)
    monkeypatch.setattr(hostinit.os, "replace", cut)
    with pytest.raises(KeyboardInterrupt):
        app("init", {"models_dir": str(tmp_path / "m")})
    assert len(done) == moves and not (isolated_hub / "nats.conf").exists()
    monkeypatch.setattr(hostinit.os, "replace", real)
    assert app("status")["role"] is None
    assert app("init", {"models_dir": str(tmp_path / "m")}) == {"ok": True}
    check_conf(isolated_hub / "nats.conf")
    assert not (isolated_hub / "init.tmp").exists()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(isolated_hub / "hub-cert.pem", isolated_hub / "hub-key.pem")  # a matching pair


def test_init_that_nats_server_rejects_leaves_no_configuration(isolated_hub, app, tmp_path, monkeypatch):
    monkeypatch.setattr(hostinit, "_nats_check", lambda conf: "boom")
    got = app("init", {"models_dir": str(tmp_path / "m")})
    assert got["ok"] is False and "boom" in got["message"]
    assert not any((isolated_hub / n).exists() for n in ("nats.conf", "token.txt", "hub-key.pem", "hub.json"))


def test_a_full_disk_is_named(isolated_hub, app, tmp_path, monkeypatch):
    def full(*a, **kw):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(hostinit, "_write", full)
    assert app("init", {"models_dir": str(tmp_path / "m")})["reason"] == "disk_full"


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_the_folder_of_a_new_hub_is_private(isolated_hub, app, tmp_path):
    need_nats()
    # as in a real profile: inherited rights only (pytest's temp folders carry their own)
    subprocess.run(["icacls", str(isolated_hub), "/reset"], capture_output=True, check=True)
    assert app("init", {"models_dir": str(tmp_path / "m")})["ok"]
    for name in ("token.txt", "router-key.txt", "hub-key.pem"):
        lines = subprocess.run(["icacls", str(isolated_hub / name)], capture_output=True, check=True).stdout
        assert len([x for x in lines.splitlines() if b":(" in x]) == 1, lines


def test_secret_files_are_created_private_before_they_are_filled(tmp_path, monkeypatch):
    """Mac: 0600 from the first moment (Windows ignores the mode; the folder is locked there)."""
    real, opened = os.open, []

    def spy(path, flags, mode=0o777, **kw):
        opened.append((Path(path).name, mode))
        return real(path, flags, mode, **kw)
    monkeypatch.setattr(pairing.os, "open", spy)
    pairing._write(tmp_path / "token.txt", b"secret")
    assert opened == [("token.txt.tmp", 0o600)] and (tmp_path / "token.txt").read_bytes() == b"secret"


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_folder_and_secrets_are_private_on_posix(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o755)
    pairing._lock(d)
    pairing._write(d / "token.txt", b"secret")
    assert d.stat().st_mode & 0o777 == 0o700 and (d / "token.txt").stat().st_mode & 0o777 == 0o600


# ---- adopt ----

GOOD = f'listen: 4222\nauthorization {{ token: "{TOKEN}" }}\njetstream {{}}\ninclude "tls.conf"\n'


def old_hub(directory, conf=None):
    """A hub set up by hand: its own nats.conf, certificate, token file and some other files."""
    cert_pem, key_pem = pairing._make_cert()
    directory.mkdir(exist_ok=True)
    (directory / "hub-cert.pem").write_bytes(cert_pem)
    (directory / "hub-key.pem").write_bytes(key_pem)
    (directory / "tls.conf").write_text(
        f'tls {{\n  cert_file: "{posix(directory / "hub-cert.pem")}"\n'
        f'  key_file: "{posix(directory / "hub-key.pem")}"\n}}\nallow_non_tls: true\n')
    (directory / "token.txt").write_text(TOKEN + "\n")
    (directory / "hub.json").write_text('{"url": "tls://127.0.0.1:4222"}')
    (directory / "nats.conf").write_text(conf or (
        f'# written by hand\nlisten: 0.0.0.0:4222\nauthorization {{ token: "{TOKEN}" }}\n'
        f'jetstream {{ store_dir: "{posix(directory / "jetstream")}" }}\ninclude "tls.conf"\n'))
    (directory / "jetstream").mkdir(exist_ok=True)
    (directory / "jetstream" / "data.blk").write_bytes(b"\x00\x01jobs")
    (directory / "notes.txt").write_text("mine")


def test_adopt_changes_no_existing_byte_and_only_adds_what_is_missing(isolated_hub, app, tmp_path):
    need_nats()
    old_hub(isolated_hub)
    assert app("status") == {"ok": True, "role": None, "adoptable": True,
                             "models_dir": str(isolated_hub / "models"), "accept_installs": True, "backup": None}
    before = snapshot(isolated_hub)
    assert app("adopt", {"models_dir": str(tmp_path / "m")}) == {"ok": True, "tasks": []}
    after = snapshot(isolated_hub)
    assert {name: after[name] for name in before} == before
    assert set(after) - set(before) == {"router-key.txt", "worker.json", "host.json"}
    worker = identity.load_worker(isolated_hub)
    assert worker["models_dir"] == str(tmp_path / "m") and worker["adapters"] is None
    assert json.loads(after["host.json"]) == {"v": 1, "epoch": 1, "host_id": worker["machine_id"], "retired": False}
    assert re.fullmatch(rb"[0-9a-f]{64}", after["router-key.txt"])
    got = app("status")
    assert got["role"] == "host" and got["adoptable"] is False
    assert app("adopt", {"models_dir": str(tmp_path / "other")})["ok"]  # again: nothing changes at all
    assert snapshot(isolated_hub) == after


def test_adopt_keeps_the_key_and_the_worker_that_are_there(isolated_hub, app, tmp_path):
    need_nats()
    old_hub(isolated_hub)
    (isolated_hub / "router-key.txt").write_text("the key other software uses")
    identity.save_worker({"name": "kept", "adapters": ["d3"]}, isolated_hub)
    before = snapshot(isolated_hub)
    assert app("adopt", {"models_dir": str(tmp_path / "m")})["ok"]
    after = snapshot(isolated_hub)
    assert set(after) - set(before) == {"host.json"} and {n: after[n] for n in before} == before


@pytest.mark.parametrize("conf", [
    'authorization {{ token: "{token}" }}\njetstream: enabled\ninclude "tls.conf"\n',  # no port: 4222
    'port = 4222\nauthorization {{ token: {token} }}\njetstream {{}}\nwebsocket {{ port: 8443, no_tls: true }}\n'
    '# port: 5000\ninclude ./tls.conf\n',
    'listen: "127.0.0.1:4222"\nauthorization {{\n  token: \'{token}\'\n}}\ninclude "js.conf"\ninclude "tls.conf"\n'])
def test_adopt_reads_the_ways_a_config_can_be_written(isolated_hub, app, tmp_path, conf):
    need_nats()
    old_hub(isolated_hub, conf.format(token=TOKEN))
    (isolated_hub / "js.conf").write_text(f'jetstream {{ store_dir: "{posix(isolated_hub / "jetstream")}" }}\n')
    got = app("adopt", {"models_dir": str(tmp_path / "m")})
    assert got["ok"], got


def rewrite(old, new):
    return lambda d: (d / "nats.conf").write_text(GOOD.replace(old, new))


@pytest.mark.parametrize("damage,named", [  # what is done to a good old hub -> what the message must name
    (lambda d: (d / "hub-key.pem").unlink(), "hub-key.pem"),
    (lambda d: (d / "hub-cert.pem").unlink(), "hub-cert.pem"),
    (lambda d: (d / "token.txt").unlink(), "token.txt"),
    (lambda d: (d / "hub-key.pem").write_bytes(pairing._make_cert()[1]), "do not match"),
    (lambda d: (d / "token.txt").write_text("another-token"), "token.txt is not in"),
    (rewrite("jetstream {}\n", ""), "JetStream"),
    (rewrite("jetstream {}", "jetstream: false"), "JetStream"),
    (rewrite("4222", "4223"), "4223"),
    (rewrite("jetstream {}", "jetstream {}\nnonsense {{{"), "nats-server -t"),
], ids=["no-key", "no-cert", "no-token", "mismatch", "other-token", "no-jetstream", "jetstream-off", "port", "syntax"])
def test_adopt_stops_and_names_what_is_wrong(isolated_hub, app, tmp_path, damage, named):
    need_nats()
    old_hub(isolated_hub, GOOD)
    damage(isolated_hub)
    before = snapshot(isolated_hub)
    got = app("adopt", {"models_dir": str(tmp_path / "m")})
    assert (got["ok"], got["reason"]) == (False, "config_incompatible") and named in got["message"], got
    assert TOKEN not in app.out + app.err and snapshot(isolated_hub) == before  # no new certificate either


def test_adopt_without_a_nats_conf(isolated_hub, app, tmp_path):
    got = app("adopt", {"models_dir": str(tmp_path / "m")})
    assert got["reason"] == "config_incompatible" and "nats.conf" in got["message"] and not snapshot(isolated_hub)


def test_adopt_stops_when_the_tasks_cannot_be_read(isolated_hub, app, tmp_path, monkeypatch):
    need_nats()
    old_hub(isolated_hub)
    monkeypatch.setattr(hostinit, "TASKS_CMD", [sys.executable, "-c", "raise SystemExit(1)"])
    before = snapshot(isolated_hub)
    got = app("adopt", {"models_dir": str(tmp_path / "m")})
    assert got["ok"] is False and "scheduled tasks" in got["message"] and snapshot(isolated_hub) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows scheduled tasks")
def test_adopt_lists_the_old_tasks_and_keeps_their_adapters(isolated_hub, app, tmp_path, monkeypatch):
    """The real query, over the fake ScheduledTasks module of tests/faketasks.ps1."""
    need_nats()
    old_hub(isolated_hub)
    ps = r"-NoProfile -ExecutionPolicy Bypass -File C:\hub\{}"
    tasks = [{"Name": n, "Exe": exe, "Args": args, "Dir": r"C:\hub", "Mark": n, "Disabled": n == "off"} for n, exe, args in (
        ("AI-Gateway", "powershell.exe", ps.format("run-gateway.ps1")),
        ("AI-Registry", "powershell.exe", ps.format("run-registry.ps1")),
        ("Máy chạy model", "powershell.exe", ps.format("run-worker.ps1") + " -Machine PC1 -Adapters d3, audiobox"),
        ("AI-Worker-2", "powershell.exe", ps.format("run-worker.ps1") + " -Adapters 'musicgen'"),
        ("NATS", r"C:\nats\nats-server.exe", r"-c C:\nats\nats.conf"),
        ("off", "powershell.exe", ps.format("run-worker.ps1") + " -Adapters switched_off"),
        ("Backup", "robocopy.exe", r"C:\a C:\b"))]
    (tmp_path / "tasks.json").write_text(json.dumps(tasks), encoding="utf-8-sig")
    script = tmp_path / "query.ps1"
    script.write_text((ROOT / "tests" / "faketasks.ps1").read_text(encoding="ascii") + hostinit.TASKS_SCRIPT,
                      encoding="ascii")
    monkeypatch.setenv("SIM_TASKS", str(tmp_path / "tasks.json"))
    monkeypatch.setattr(hostinit, "TASKS_CMD",
                        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)])
    got = app("adopt", {"models_dir": str(tmp_path / "m")})
    assert got == {"ok": True, "tasks": ["AI-Gateway", "AI-Registry", "Máy chạy model", "AI-Worker-2", "NATS", "off"]}
    worker = identity.load_worker(isolated_hub)
    assert worker["adapters"] == ["d3", "audiobox", "musicgen"] and worker["name"] == "PC1"


@pytest.fixture
def old_tasks(isolated_hub, tmp_path, monkeypatch):
    """The three real scripts over faketasks.ps1; the tasks are real processes that wait, each with a child."""
    if os.name != "nt":
        pytest.skip("Windows scheduled tasks")
    need_nats()
    old_hub(isolated_hub)
    folder = tmp_path / "old hub"
    folder.mkdir()
    (folder / "child.ps1").write_text("Start-Sleep 120")
    tasks = []
    for name, script, state in (("AI-Gateway", "run-gateway.ps1", "Running"), ("Máy chạy model", "run-worker.ps1", "Running"),
                                ("AI-Registry", "run-registry.ps1", "Ready"), ("off", "run-worker.ps1", "Disabled")):
        path = folder / name.encode("ascii", "replace").decode().replace("?", "_") / script
        path.parent.mkdir()
        path.write_text(f"Start-Process powershell -NoNewWindow '-NoProfile -File \"{folder}\\child.ps1\" {name[:5]}'\n"
                        "Start-Sleep 120")
        tasks.append({"Name": name, "Exe": "powershell.exe", "Dir": str(folder), "Mark": str(path.parent.name) + "\\" + script,
                      "Args": f'-NoProfile -ExecutionPolicy Bypass -File "{path}"', "Disabled": state == "Disabled"})
    listed = tmp_path / "tasks.json"
    listed.write_text(json.dumps(tasks), encoding="utf-8-sig")
    fake = (ROOT / "tests" / "faketasks.ps1").read_text(encoding="ascii")
    for name in ("TASKS", "OFF", "ON"):
        script = tmp_path / f"{name}.ps1"
        script.write_text(fake + getattr(hostinit, name + "_SCRIPT"), encoding="ascii")
        monkeypatch.setattr(hostinit, name + "_CMD",
                            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)])
    monkeypatch.setenv("SIM_TASKS", str(listed))
    monkeypatch.setenv("SIM_LOG", str(tmp_path / "log.txt"))

    def running():
        """{pid: command line} of the processes of these tasks and their children."""
        script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; ConvertTo-Json -Compress @(Get-CimInstance Win32_Process "
                  "-Filter \"Name='powershell.exe'\" | ? { $_.CommandLine -and $_.CommandLine.Contains($env:SIM_FOLDER) } | "
                  "Select-Object ProcessId,CommandLine)")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=60,
                             env={**os.environ, "SIM_FOLDER": str(folder)}).stdout
        return {r["ProcessId"]: r["CommandLine"] for r in json.loads(out)}

    def wait(count):
        for _ in range(40):
            if len(now := running()) == count:
                return now
            time.sleep(0.2)
        pytest.fail(f"{count} processes expected: {now}")
    for task in tasks[:2]:
        subprocess.Popen(f'powershell.exe {task["Args"]}', cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    wait(4)
    calls = lambda: (tmp_path / "log.txt").read_text(encoding="utf-8-sig").splitlines()  # noqa: E731
    state = lambda: {t["Name"]: bool(t["Disabled"]) for t in json.loads(listed.read_text(encoding="utf-8-sig"))}  # noqa: E731
    yield type("Old", (), {"wait": staticmethod(wait), "calls": staticmethod(calls), "off": staticmethod(state)})
    for pid in running():
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)


def test_looking_at_an_old_hub_changes_nothing(isolated_hub, app, tmp_path, old_tasks):
    before, off = snapshot(isolated_hub), old_tasks.off()
    assert app("check-old") == {"ok": True}
    assert snapshot(isolated_hub) == before and old_tasks.off() == off and not (tmp_path / "log.txt").exists()


def test_taking_over_switches_the_old_tasks_off_and_giving_back_restores_them(isolated_hub, app, tmp_path, old_tasks):
    before, was = snapshot(isolated_hub), old_tasks.off()
    got = app("take-over", {"models_dir": str(tmp_path / "m")})
    assert got == {"ok": True, "tasks": ["AI-Gateway", "Máy chạy model", "AI-Registry", "off"]}
    old_tasks.wait(0)  # their children too
    assert all(old_tasks.off().values()) and not any(c.startswith("Register") for c in old_tasks.calls())
    after = snapshot(isolated_hub)
    assert {n: after[n] for n in before} == before and app("status")["role"] == "host"
    assert app("give-back") == {"ok": True}
    assert snapshot(isolated_hub) == before and old_tasks.off() == was and app("status")["adoptable"]
    old_tasks.wait(4)  # only the two that ran run again
    assert [c for c in old_tasks.calls() if c.startswith("Start")] == ["Start AI-Gateway", "Start Máy chạy model"]
    assert app("give-back") == {"ok": True} and snapshot(isolated_hub) == before  # nothing left to undo


def test_a_hub_that_was_kept_is_not_given_back(isolated_hub, app, tmp_path, old_tasks):
    app("take-over", {"models_dir": str(tmp_path / "m")})
    assert app("keep") == {"ok": True}
    after = snapshot(isolated_hub)
    assert app("give-back") == {"ok": True} and snapshot(isolated_hub) == after and all(old_tasks.off().values())
    kept = json.loads(after["old-tasks.json"])
    assert [(t["name"], t["state"]) for t in kept["tasks"]] == [
        ("AI-Gateway", "Running"), ("Máy chạy model", "Running"), ("AI-Registry", "Ready"), ("off", "Disabled")]


def test_a_task_that_windows_does_not_let_go_stops_the_takeover(isolated_hub, app, tmp_path, old_tasks, monkeypatch):
    before, was = snapshot(isolated_hub), old_tasks.off()
    monkeypatch.setenv("SIM_DENY", "AI-Registry")  # the third: two are off by then
    got = app("take-over", {"models_dir": str(tmp_path / "m")})
    # switching it on is refused too, but it was never off
    assert got["reason"] == "tasks_denied" and "AI-Registry" in got["message"]
    assert old_tasks.off() == was and app("status")["adoptable"]
    old_tasks.wait(4)
    assert snapshot(isolated_hub) == before


def test_a_bad_config_leaves_the_tasks_alone(isolated_hub, app, tmp_path, old_tasks):
    (isolated_hub / "hub-key.pem").unlink()
    before = snapshot(isolated_hub)
    seen = app("check-old")  # before the user is asked for anything
    assert seen["reason"] == "config_incompatible" and "hub-key.pem is missing" in seen["message"]
    assert app("take-over", {"models_dir": str(tmp_path / "m")})["reason"] == "config_incompatible"
    old_tasks.wait(4)
    assert snapshot(isolated_hub) == before and not (tmp_path / "log.txt").exists()


# ---- set ----

def test_set_changes_worker_json(isolated_hub, app, tmp_path):
    old = identity.load_worker(isolated_hub)
    assert app("set", {"name": "Máy phòng khách", "accept_installs": False,
                       "models_dir": str(tmp_path / "m")}) == {"ok": True}
    assert identity.load_worker(isolated_hub) == {**old, "name": "Máy phòng khách", "accept_installs": False,
                                                  "models_dir": str(tmp_path / "m")}
    assert app("set", {"new_id": True})["ok"]
    assert identity.load_worker(isolated_hub)["machine_id"] != old["machine_id"]


@pytest.mark.parametrize("data,reason", [({"name": "  "}, "bad_name"), ({"name": "x" * 41}, "bad_name"),
                                         ({"accept_installs": "yes"}, "bad_request"),
                                         ({"models_dir": "relative/folder"}, "not_writable")])
def test_set_refuses_bad_values_and_writes_nothing(isolated_hub, app, data, reason):
    identity.load_worker(isolated_hub)
    before = snapshot(isolated_hub)
    assert app("set", {"accept_installs": False, **data})["reason"] == reason
    assert snapshot(isolated_hub) == before


def test_set_models_dir_that_cannot_be_written(isolated_hub, app, tmp_path):
    (tmp_path / "file").write_text("x")
    identity.load_worker(isolated_hub)
    assert app("set", {"models_dir": str(tmp_path / "file" / "m")})["reason"] == "not_writable"


@pytest.mark.parametrize("raw", [b"", b"nonsense\n", b"[1]\n"])
def test_bad_input_is_one_json_line_too(app, raw):
    assert app("status", raw)["reason"] == "bad_request"


def test_unknown_verb(app):
    assert app("format-disk")["reason"] == "bad_request"


# ---- discover ----

def test_discover_lists_the_hubs(app, monkeypatch):
    hubs = [{"hub_id": "a" * 16, "name": "home", "addr": "10.0.0.8", "via": "lan"}]
    monkeypatch.setattr(core, "discover", lambda: hubs)
    assert app("discover") == {"ok": True, "hubs": hubs}


# ---- pair ----

def ask(app, port, tmp_path, code=CODE, **more):
    return app("pair", {"code": code, "host": "127.0.0.1", "port": port, "models_dir": str(tmp_path / "m"), **more})


def test_pair_joins_and_remembers_the_hubs_addresses(new_machine, app, cert, tmp_path):
    with invited(cert, addrs=["10.0.0.8", "100.64.0.1"], name="MAIN") as (port, inv, result):
        assert ask(app, port, tmp_path) == {"ok": True, "hub": "MAIN"}
    assert TOKEN not in app.out + app.err and CODE not in app.out + app.err
    assert json.loads((new_machine / "hub.json").read_text()) == {
        "url": "tls://ai-hub.local:4222", "ip": "127.0.0.1", "hub_id": identity.hub_id(new_machine),
        "addrs": ["10.0.0.8", "100.64.0.1"]}
    assert identity.load_worker(new_machine)["models_dir"] == str(tmp_path / "m")
    assert app("status")["role"] == "worker"


def test_pair_with_a_hub_that_sends_no_name(new_machine, app, cert, tmp_path):
    with invited(cert) as (port, inv, result):
        assert ask(app, port, tmp_path) == {"ok": True, "hub": "127.0.0.1"}


def test_pair_says_why_it_failed_and_writes_nothing(new_machine, app, cert, tmp_path):
    assert ask(app, free_port(), tmp_path)["reason"] == "not_found"
    with invited(cert) as (port, inv, result):
        assert ask(app, port, tmp_path, code="11111111")["reason"] == "refused"
        assert ask(app, port, tmp_path, code="123")["reason"] == "refused"
    with FakeUpstream() as fake:
        fake.on("POST", "/pair/start", body=b"not json")
        assert ask(app, fake.port, tmp_path)["reason"] == "bad_answer"
    assert app("pair", {"code": CODE, "host": "a b", "models_dir": str(tmp_path / "m")})["reason"] == "bad_request"
    assert snapshot(new_machine) == {}


def test_pair_does_not_leave_another_hub_without_being_told(new_machine, app, cert, tmp_path):
    (new_machine / "token.txt").write_text("another-token")
    (new_machine / "hub.json").write_text('{"url": "tls://ai-hub.local:4222"}')
    before = snapshot(new_machine)
    with invited(cert) as (port, inv, result):
        assert ask(app, port, tmp_path)["reason"] == "other_hub"
    assert snapshot(new_machine) == before
    with invited(cert) as (port, inv, result):
        assert ask(app, port, tmp_path, replace=True)["ok"]
    assert (new_machine / "token.txt").read_text() == TOKEN


def test_the_hub_machine_itself_cannot_pair(isolated_hub, app, cert, tmp_path):
    old_hub(isolated_hub)
    before = snapshot(isolated_hub)
    with invited(cert) as (port, inv, result):
        assert ask(app, port, tmp_path, replace=True)["reason"] == "already_paired"
        assert inv.started == 0  # the code is not used up
    assert snapshot(isolated_hub) == before
