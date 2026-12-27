"""join.ps1, run by the very line that invite prints, on a throwaway hub. The ScheduledTasks commands are a test
double (faketasks.ps1) inside the packed script: no test here can create, stop or start a real task."""
import asyncio, contextlib, json, os, re, shutil, subprocess, threading, time
from pathlib import Path

import pytest

from fakes import FakeUpstream, free_port
from tlshub import TOKEN, make_hub, nats_server
from hub import core, pairing
from hub.registry import Registry

CODE, KEY, MACHINE = "48217730", "router-key-do-not-leak", "SIM-PC"
WORKTREE = pairing.ROOT
windows = pytest.mark.skipif(os.name != "nt", reason="join.ps1 is for Windows")


UV = shutil.which("uv")  # stands in for the pinned one: the tests download nothing


def test_join_script_is_ascii_with_one_placeholder():
    text = (WORKTREE / "join.ps1").read_bytes().decode("ascii")
    assert text.count("__ZIP_SHA256__") == 1 and text.count("__UV_SHA256__") == 1


def test_join_script_needs_no_python_and_no_winget():
    text = (WORKTREE / "join.ps1").read_text(encoding="ascii")
    assert "winget" not in text and "Find-Python" not in text and "pip install" not in text.replace("uv pip install", "")
    assert "PythonCore" not in text


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    """A git checkout with this worktree's code. No d3 adapter: with a D3 server running on this PC it would count as
    installed. `hub check` waits shorter here, so that the tests are not 15 s and 40 s slower each."""
    root = tmp_path_factory.mktemp("package")
    files = ["run-worker.ps1", "run-loop.ps1", "pair.ps1", "requirements.txt", "tools.json", "join.ps1",
             "adapters/__init__.py", "adapters/_template.py", *(f"hub/{p.name}" for p in WORKTREE.glob("hub/*.py"))]
    for name in files:
        (root / name).parent.mkdir(exist_ok=True)
        shutil.copy2(WORKTREE / name, root / name)

    def patch(name, old, new):
        text = (root / name).read_bytes().decode("utf-8-sig")
        assert text.count(old) == 1, old
        (root / name).write_bytes(text.replace(old, new).encode("utf-8"))
    stubs = (WORKTREE / "tests" / "faketasks.ps1").read_text(encoding="ascii")
    patch("join.ps1", "$ZipHash = ", stubs + "$ZipHash = ")
    patch("hub/cli.py", "SETTLE = 15", "SETTLE = 6")
    patch("hub/cli.py", "machine=None, wait=40", "machine=None, wait=12")
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    return root


def processes(mark):
    """[pid] of every process (not this query) whose command line contains `mark`."""
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and "
          f"$_.CommandLine.Contains('{mark}') }} | ForEach-Object ProcessId")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
    return [int(p) for p in out.split()]


@pytest.fixture
def pc(tmp_path):
    """An empty user profile whose .venv is a junction to the worktree's, so nothing is downloaded. Windows reports
    processes started through it with the junction's path, which is what join.ps1 compares."""
    import _winapi
    profile = tmp_path / "Nguy\u1ec5n V\u0103n \u0110\u1ed3ng"
    (profile / "ai-hub").mkdir(parents=True)
    (profile / "tasks.json").write_text("[]")
    link = profile / "ai-hub" / ".venv"
    _winapi.CreateJunction(str(WORKTREE / ".venv"), str(link))
    try:
        assert (link / "Scripts" / "python.exe").is_file()
        yield profile
    finally:
        for pid in processes(str(tmp_path)):  # every worker a test or join.ps1 started
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        os.rmdir(link)  # the junction only; nothing may delete through it


@pytest.fixture
def lan(isolated_hub, monkeypatch, package):
    """A throwaway hub: TLS NATS with JetStream, registry and /health -> (start an invite, hub cert, announce)."""
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE", "AI_ROUTER_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    if not UV:
        pytest.skip("no uv")
    monkeypatch.setattr(pairing, "ROOT", package)
    monkeypatch.setattr(pairing, "uv_exe", lambda: Path(UV))
    port = free_port()
    conf = make_hub(isolated_hub, port)
    store = str(isolated_hub / "js").replace("\\", "/")
    conf.write_text(conf.read_text(encoding="utf-8") + f'jetstream {{ store_dir: "{store}" }}\n', encoding="utf-8")
    cert_text = (isolated_hub / "hub-cert.pem").read_text()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(10)

    async def registry():
        nc = await core.nats.connect(f"nats://127.0.0.1:{port}", token=TOKEN)
        await Registry(nc).start()
        await nc.flush()
        return nc

    @contextlib.contextmanager
    def invite(api_key=None):
        files, sha = pairing.join_files()
        inv = pairing.Invite(CODE, TOKEN, cert_text, files=files, nats_port=port, api_key=api_key)
        srv = pairing.open_invite(inv, "127.0.0.1", 0)
        waiting = threading.Thread(target=pairing.wait_invite, args=(srv,), daemon=True)
        waiting.start()
        try:
            yield inv, pairing.join_line("127.0.0.1", srv.server_address[1], CODE, sha)
        finally:
            inv.end = inv.end or "cancelled"
            waiting.join(5)
    with nats_server(conf, "127.0.0.1", port), FakeUpstream() as api:
        api.on("GET", "/health", body={"gateway": "ok"})
        monkeypatch.setenv("AI_GATEWAY_PORT", str(api.port))
        thread.start()
        nc = run(registry())

        def announce(*capabilities):  # what a worker that was running before the join had sent
            async def send():
                for c in capabilities:
                    await nc.publish(f"{core.REG}.announce", core.enc(
                        {"machine": MACHINE, "capability": c, "state": "ready", "actions": []}))
                await nc.flush()
            run(send())

        def rows():
            async def ask():
                return core.dec((await nc.request(f"{core.REG}.list", b"", timeout=3)).data)
            return run(ask())
        announce.rows = rows
        try:
            yield invite, cert_text, announce
        finally:
            run(nc.close())
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            loop.close()


def user_env(profile, **extra):
    env = {**os.environ, "USERPROFILE": str(profile), "HOME": str(profile), "PIP_NO_INDEX": "1", "UV_OFFLINE": "1",
           "UV_CACHE_DIR": str(profile.parent / "uv-cache"), "UV_PYTHON_DOWNLOADS": "never",
           "PYTHONIOENCODING": "utf-8", "SIM_TASKS": str(profile / "tasks.json"), "SIM_LOG": str(profile / "log.txt"),
           "SIM_MODE": "elevated", **extra}
    for name in ("D3_ENV_FILE", "D3_START_CMD"):
        env.pop(name, None)
    return env


def paste(line, profile, **extra):
    """The line in a .cmd file, run for the user whose profile is `profile` -> (exit code, everything printed)."""
    script = profile.parent / "line.cmd"
    script.write_text(line + "\n", encoding="ascii")
    r = subprocess.run(["cmd", "/c", str(script)], env=user_env(profile, **extra), capture_output=True, timeout=120,
                       cwd=profile.parent)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def calls(profile):
    log = profile / "log.txt"
    return log.read_text() if log.exists() else ""


def tree(folder):
    """Every file below `folder` with its bytes; the junction is not entered, and a running worker holds its lock."""
    found = {}
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not os.path.isjunction(os.path.join(root, d))]
        for n in set(names) - {"worker.lock"}:
            p = os.path.join(root, n)
            found[os.path.relpath(p, folder).replace("\\", "/")] = open(p, "rb").read()
    return found


def old_install(profile):
    for name, text in {"ai-hub/hub/core.py": "# old\n", "ai-hub/hub/stale.py": "# gone since\n",
                       "ai-hub/adapters/mine.py": "# mine\n", "ai-hub/adapters/mine.json": "{}",
                       "ai-hub/models/x/keep.txt": "model", "ai-hub/.env": "K=1\n",
                       ".nats-lan/token.txt": TOKEN}.items():
        (profile / name).parent.mkdir(parents=True, exist_ok=True)
        (profile / name).write_text(text)


# ---- one PC, one window ----
@windows
def test_join_updates_an_old_install_twice_then_refuses_a_dead_code(lan, pc, package):
    invite, cert_text, _ = lan
    old_install(pc)
    home = pc / "ai-hub"
    for round_ in (1, 2):
        with invite() as (inv, line):
            rc, out = paste(line, pc)
        assert rc == 0, out
        assert inv.used and "This PC has joined the hub." in out
        assert re.search(r"hub  127\.0\.0\.1:\d+  ok", out) and re.search(r"API  http://\S+  ok", out)
        assert "is in the hub, with no model yet" in out and ("restarting the workers" in out) == (round_ == 2), out
        assert "API key: not handed over" in out and "-GiveApiKey" in out and TOKEN not in out
        assert (home / "hub" / "core.py").read_bytes() == (package / "hub" / "core.py").read_bytes()
        assert not (home / "hub" / "stale.py").exists() and not (home / "_new").exists()
        for kept in ("adapters/mine.py", "adapters/mine.json", "models/x/keep.txt", ".env", ".venv/Scripts/python.exe"):
            assert (home / kept).is_file(), kept
        assert (pc / ".nats-lan" / "hub-cert.pem").read_text() == cert_text
        assert json.loads((pc / ".nats-lan" / "hub.json").read_text())["ip"] == "127.0.0.1"
        backups = sorted(home.glob("_backup-*"))
        assert len(backups) == round_ and (backups[0] / "hub" / "stale.py").is_file()
        time.sleep(1)  # backup folders are named to the second

    (home / "hub" / "core.py").write_text("# old again\n")
    before = tree(home / "hub"), tree(pc / ".nats-lan")
    with invite() as (inv, line):  # the code of the line is not (any more) the hub's
        rc, out = paste(line.replace(f"-Code {CODE}", "-Code 11111111"), pc)
    assert rc == 1 and "invite.ps1" in out and not inv.used, out
    assert (tree(home / "hub"), tree(pc / ".nats-lan")) == before

    rc, out = paste(line, pc)  # the invite is closed: nothing answers
    assert rc == 1 and "no answer from the hub: is invite.ps1 still open there?" in out, out


@windows
def test_join_from_nothing_with_the_router_key(lan, pc, package):
    invite, _, _ = lan
    # what a swap that was cut short leaves: a backup and the PC's own files, no hub/core.py
    for name in ("ai-hub/_backup-20000101-000000/hub/core.py", "ai-hub/models/x/keep.txt"):
        (pc / name).parent.mkdir(parents=True)
        (pc / name).write_text("x")
    with invite(api_key=KEY) as (inv, line):
        rc, out = paste(line, pc)
    assert rc == 0, out
    assert (pc / "ai-hub" / "hub" / "core.py").is_file() and (pc / "ai-hub" / "join.ps1").exists() is False
    assert (pc / ".nats-lan" / "router-key.txt").read_text() == KEY and KEY not in out and TOKEN not in out
    assert "API key: in " in out and not (pc / "ai-hub" / "_new").exists()
    # no model here, and still a worker: the hub knows this PC
    assert "is in the hub, with no model yet" in out and "Register AIHub-Worker" in calls(pc)
    assert "-Adapters" not in calls(pc)


@windows
def test_the_router_key_is_named_where_ai_hub_dir_put_it(lan, pc):
    invite, _, _ = lan
    there = pc / "elsewhere"
    with invite(api_key=KEY) as (inv, line):
        rc, out = paste(line, pc, AI_HUB_DIR=str(there))
    assert rc == 0, out
    assert (there / "router-key.txt").read_text() == KEY and "API key: in " in out, out
    assert "\\elsewhere\\router-key.txt" in out.split("API key: in ")[1], out  # the folder of this profile is mangled


@windows
def test_join_changes_nothing_with_a_wrong_package_or_in_the_wrong_place(lan, pc):
    invite, _, _ = lan

    def refused_(why, **env):
        before = tree(pc)
        rc, out = paste(line, pc, **env)
        assert rc == 1 and why in out, out
        assert tree(pc) == before and inv.started == 0 and not (pc / "ai-hub" / "_new").exists()

    def place(name):
        (pc / name).parent.mkdir(parents=True, exist_ok=True)
        (pc / name).write_text("x")
        return pc / name

    with invite() as (inv, line):
        package_ = inv.files["/ai-hub.zip"]
        inv.files["/ai-hub.zip"] = package_ + b"x"
        refused_("wrong file from the hub: nothing was changed")
        inv.files["/ai-hub.zip"] = package_
        key = place(".nats-lan/hub-key.pem")
        refused_("this PC is the hub itself")
        key.unlink()
        key = place("elsewhere/hub-key.pem")
        refused_("this PC is the hub itself", AI_HUB_DIR=str(pc / "elsewhere"))
        key.unlink()
        git = place("ai-hub/.git")
        refused_("is a git folder")
        git.unlink()
        other = place("ai-hub/holiday.jpg")
        refused_("is not an ai-hub folder")
        other.unlink()
        refused_("AI_HUB_URL is set (Process)", AI_HUB_URL="nats://10.0.0.1:4222")


@windows
def test_a_pc_without_an_environment_gets_one_from_uv(lan, tmp_path):
    """No .venv, no pip, no winget: uv makes it. Offline here, so it stops at the libraries with nothing installed."""
    invite, _, _ = lan
    profile = tmp_path / "new"
    profile.mkdir()
    with invite() as (inv, line):
        rc, out = paste(line, profile)
    assert rc == 1 and "the libraries could not be installed" in out, out
    assert re.search(r"(?m)^uv = ", (profile / "ai-hub" / ".venv" / "pyvenv.cfg").read_text())
    assert not inv.used and not (profile / ".nats-lan").exists()


@windows
def test_join_changes_nothing_with_a_wrong_uv(lan, pc):
    invite, _, _ = lan
    with invite() as (inv, line):
        inv.files["/uv.exe"] += b"x"
        rc, out = paste(line, pc)
    assert rc == 1 and "wrong file from the hub: nothing was changed" in out, out
    assert not (pc / "ai-hub" / "_new" / "uv.exe").exists() and inv.started == 0


# ---- workers ----

def adapter(capability):
    return (f"class Adapter:\n    capability, actions = '{capability}', []\n\n"
            "    async def state(self):\n        return 'loadable'\n")


# an old worker with a model process that leaves when the worker's pipe closes, as serve.py does
OLD_WORKER = """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", os.getcwd()], stdin=subprocess.PIPE)
time.sleep(600)
"""


def start_old_worker(profile, command):
    subprocess.Popen(command, cwd=profile / "ai-hub", env=user_env(profile), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def two_workers(profile):
    """An old install with two worker tasks (and one switched off), running -> the old processes."""
    old_install(profile)
    home = profile / "ai-hub"
    for name, text in {"hub/__init__.py": "", "hub/worker.py": OLD_WORKER, "adapters/__init__.py": "",
                       **{f"adapters/fake_{c}.py": adapter(f"fake-{c}") for c in "abc"}}.items():
        (home / name).write_text(text)
    py = home / ".venv" / "Scripts" / "python.exe"
    tasks = [{"Name": f"AIHub-Worker-{n}", "Exe": "cmd.exe", "Dir": str(home), "Mark": f"--adapters {a}",
              "Disabled": n == "off", "Args": f'/c "{py}" -m hub.worker --machine {MACHINE} --adapters {a}'}
             for n, a in (("1", "fake_a"), ("2", "fake_b,fake_c"), ("off", "fake_off"))]
    (profile / "tasks.json").write_text(json.dumps(tasks))
    for t in tasks[:2]:
        start_old_worker(profile, f'cmd.exe {t["Args"]}')
    for _ in range(20):
        old = processes(str(profile.parent))
        if len(old) >= 6:  # cmd and python of both workers, and their model processes
            return old
        time.sleep(0.5)
    pytest.fail(f"the old workers did not start: {old}")


def back(announce, since, capabilities):
    """Which of `capabilities` the registry has heard from after `since` (time.monotonic)."""
    return {r["capability"] for r in announce.rows()
            if r["capability"] in capabilities and r["age"] < time.monotonic() - since}


ALL = {"fake-a", "fake-b", "fake-c"}


@windows
def test_join_brings_both_workers_back_in_a_normal_window(lan, pc):
    """Windows refuses to stop and start a task an administrator made, with an error that does not end the script."""
    invite, _, announce = lan
    old = two_workers(pc)
    announce(*ALL)
    since = time.monotonic()
    with invite() as (inv, line):
        rc, out = paste(line, pc, SIM_MODE="normal")
    assert rc == 0, out
    assert back(announce, since, ALL) == ALL, out
    assert not set(old) & set(processes(str(pc.parent))), out
    assert "Start AIHub-Worker-1" in calls(pc) and "Start AIHub-Worker-off" not in calls(pc)  # switched off stays off
    assert all((pc / "ai-hub" / "adapters" / f"fake_{c}.py").is_file() for c in "abc")


@windows
def test_join_names_the_model_that_did_not_come_back_then_succeeds(lan, pc):
    invite, _, announce = lan
    old = two_workers(pc)
    announce(*ALL)
    with invite() as (inv, line):
        rc, out = paste(line, pc, SIM_NOSTART="AIHub-Worker-1")
    assert rc == 1 and re.search(r"no heartbeat in 12 s from: fake-a \(last seen", out), out
    assert "fake-b " in out and not set(old) & set(processes(str(pc.parent))), out
    # advice that Command Prompt takes too: two lines, no `;`
    assert re.search(r'\n  cd "[^"\n]+ai-hub"\r?\n  \.\\\.venv\\Scripts\\python -m hub check', out), out
    since = time.monotonic()
    with invite() as (inv, line):
        rc, out = paste(line, pc)
    assert rc == 0 and back(announce, since, ALL) == ALL, out


@windows
def test_cut_short_swap_keeps_own_adapters_and_a_hand_started_worker_gets_no_twin(lan, pc):
    invite, _, _ = lan
    old_install(pc)
    home = pc / "ai-hub"
    (home / "adapters" / "own.py").write_text(adapter("own"))
    (home / "hub" / "__init__.py").write_text("")
    (home / "hub" / "worker.py").write_text("import time\ntime.sleep(600)\n")
    with open(home / "hub" / "core.py"):  # held open: hub\ cannot be moved away
        with invite() as (inv, line):
            rc, out = paste(line, pc)
    assert rc == 1 and re.search(r"the code from before goes to \S.*_backup-", out), out
    assert (home / "hub" / "core.py").is_file() and (home / "adapters" / "own.py").is_file(), out
    start_old_worker(pc, f'"{home / ".venv" / "Scripts" / "python.exe"}" -m hub.worker --adapters own')
    time.sleep(1)
    with invite() as (inv, line):
        rc, out = paste(line, pc)
    assert rc == 0, out
    assert (home / "adapters" / "own.py").is_file() and (home / "adapters" / "mine.py").is_file()
    assert "a worker started by hand is still running the old code" in out and calls(pc) == "", out
