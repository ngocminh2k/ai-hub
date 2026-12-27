"""hub-web-ui in a real browser, against the real router with faked upstreams and hub.
The browser part is tests/ui/drive.py, run by the base Python: playwright is not a requirement of the hub.
It asks this process to read or change the fakes with "?<expression>" lines on its stdout."""
import base64, glob, json, os, shutil, subprocess, sys, threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeNC, call, free_port
from test_flow import ego  # noqa: F401 (a fixture)
from test_router import env, ok  # noqa: F401 (env is a fixture)
import models_admin
import router
from hub import core, pairing

DRIVE = Path(__file__).parent / "ui" / "drive.py"
EVIL = "<img src=x onerror=alert(1)>"


A, B, C, NEW = "a" * 28 + "0001", "b" * 28 + "0002", "c" * 28 + "0003", "d" * 28 + "0004"
GB = 1024


def browser():
    """-> (python that has playwright, chromium executable or "" for Edge), or skip."""
    shells = glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium_headless_shell-*\*\*headless*.exe"))
    edge = any(Path(os.environ.get(f, ""), r"Microsoft\Edge\Application\msedge.exe").is_file()
               for f in ("ProgramFiles", "ProgramFiles(x86)"))
    if not shells and not edge:
        pytest.skip("no browser: run `python -m playwright install chromium`")
    for python in (sys.executable, sys._base_executable, shutil.which("python")):
        if python and not subprocess.run([python, "-c", "import playwright"], capture_output=True).returncode:
            return python, max(shells, default="",
                               key=lambda p: int(p.split("chromium_headless_shell-")[1].split(os.sep)[0]))
    pytest.skip("no Python with playwright: `pip install playwright`")


def drive(scenario, env, **names):  # noqa: F811
    """Run a scenario of drive.py; it may use `names` in its "?" lines."""
    python, shell = browser()
    names = {**{k: getattr(env, k, None) for k in ("nine", "muse", "nc")}, "ok": ok, "row": FakeNC.row, **names}
    p = subprocess.Popen([python, str(DRIVE), scenario, f"http://127.0.0.1:{env.port}/", shell, router.KEY],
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


async def nothing_installed(*a):
    return 200, {"hf_token": False, "models": [], "recipes": []}


@pytest.fixture
def fleet(env, monkeypatch):  # noqa: F811
    """Three machines, as the registry of a new hub lists them; what a change asked of them is in `changes`."""
    monkeypatch.setattr(router, "_muse_cache", None)
    monkeypatch.setattr(models_admin, "handle", nothing_installed)

    def machine(mid, name, gpu, total, free, **more):
        return {"id": mid, "name": name, "os": "windows", "online": True, "age": 1, "version": "1.0.0",
                "gpu": {"name": gpu, "type": "cuda", "total_mb": total * GB, "free_mb": free * GB}, "ram_mb": 32 * GB,
                "disk_free_mb": 200 * GB, "accept_installs": True, "via": "lan", "duplicate_id": False, **more}

    def serves(capability, mid, name, state, gb, age=1.0):
        return {**FakeNC.row(capability, state, name, age), "machine_id": mid, "vram_mb": gb * GB, "device": "cuda"}
    machines = [machine(A, "PC", "NVIDIA GeForce RTX 4080", 16, 4), machine(B, "PC", "NVIDIA GeForce RTX 3060", 12, 12,
                via="tailscale"), machine(C, "Mac", "Apple M4", 24, 24, online=False, age=190)]
    env.nc.rows[:] = [serves("qwen", A, "PC", "busy", 6), serves("gemma", C, "Mac", "ready", 9, age=190)]
    changes, state, plain = [], {}, env.nc.request

    async def request(subject, data, timeout=1):
        if subject == "ai.registry.machines":
            return SimpleNamespace(data=core.enc(machines))
        if subject.startswith("ai.machine."):
            asked = core.dec(data)
            changes.append(asked)
            if state.get("refuse"):
                return SimpleNamespace(data=core.enc({"ok": False}))
            row = next(m for m in machines if m["id"] == subject.split(".")[2])
            row.update(asked)
            return SimpleNamespace(data=core.enc({"ok": True, **{k: row[k] for k in ("name", "accept_installs")}}))
        return await plain(subject, data, timeout)
    monkeypatch.setattr(env.nc, "request", request)
    return SimpleNamespace(machines=machines, changes=changes, state=state, new=lambda: machines.append(
        machine(NEW, "Máy mới", "NVIDIA GeForce RTX 3060", 12, 12)))


def test_page_in_a_browser(env, monkeypatch):  # noqa: F811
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
    drive("whole_page", env, gate=gate)


def test_a_hub_that_was_just_installed(env, monkeypatch):  # noqa: F811
    """Hub trống vẫn dễ hiểu; Dịch vụ từng chạy nay hỏng"""
    monkeypatch.setattr(router, "_muse_cache", None)
    monkeypatch.setattr(router, "NINE_TTL", 0)
    monkeypatch.setattr(router, "NINE_ERROR_TTL", 0)
    env.nc.rows.clear()
    monkeypatch.setattr(models_admin, "handle", nothing_installed)
    drive("fresh_hub", env)


def test_the_address_and_the_key_for_another_program(env):  # noqa: F811
    """Chỉ cho người dùng cách gọi hub: Lấy key để gọi API"""
    drive("call_the_hub", env, status=lambda url, key: call(
        env.port, "GET", url.split(str(env.port), 1)[1], None, {"Authorization": f"Bearer {key}"})[0])


def test_a_login_link(env):  # noqa: F811
    """Mở trang trên điện thoại"""
    drive("login_link", env)


def test_a_login_code(env):  # noqa: F811
    """Mở AI Hub ở một máy tham gia: ứng dụng mở trang bằng mã dùng một lần"""
    drive("login_code", env, new_code=lambda: json.loads(call(
        env.port, "POST", "/v1/admin/login-code", None, {"Authorization": f"Bearer {router.KEY}"})[2])["code"])


def test_machines_and_the_queue(env, fleet, monkeypatch):  # noqa: F811
    job = {"model": "qwen", "machine": None, "caller": "viet-truyen", "state": "waiting", "wait_seconds": 20,
           "seconds": 3, "cancellable": True}
    jobs = [{**job, "id": "1" * 32, "state": "running", "machine": "PC", "ahead": 0, "cancellable": False},
            {**job, "id": "2" * 32, "ahead": 1}, {**job, "id": "3" * 32, "ahead": 2, "wait_seconds": None}]

    async def listed(nc):
        return 200, {"data": jobs}

    async def cancelled(nc, jid):
        if jid == "3" * 32:
            raise router.HubError(409, "it runs", "already_running")
        jobs[:] = [j for j in jobs if j["id"] != jid]
        return 200, {"id": jid, "status": "error", "reason": "cancelled"}
    monkeypatch.setattr(router, "_list_queue", listed)
    monkeypatch.setattr(router, "_cancel_job", cancelled)
    drive("machines", env, machines=fleet.machines, changes=fleet.changes, state=fleet.state)


def test_a_name_that_does_not_fit_its_block(env, fleet):  # noqa: F811
    fleet.machines[1]["gpu"]["free_mb"] = 7 * GB
    env.nc.rows += [{**FakeNC.row(name, "ready", "PC"), "machine_id": B, "vram_mb": mb, "device": "cuda"}
                    for name, mb in (("gemma-3-4b", 4096), ("nomic-embed", 600))]
    drive("narrow_blocks", env)


def test_inviting_a_machine(env, fleet, monkeypatch, isolated_hub, tmp_path):  # noqa: F811
    """Lấy mã từ điện thoại. The pairing server is the real one, on 127.0.0.1 and a free port."""
    cert, key = pairing._make_cert()
    for name, data in (("hub-cert.pem", cert), ("hub-key.pem", key), ("token.txt", b"token-of-the-page-test"),
                       ("hub.json", b'{"url": "tls://127.0.0.1:5555"}')):
        (isolated_hub / name).write_bytes(data)
    port = free_port()
    monkeypatch.setenv("AI_HUB_LAN", "0")
    monkeypatch.setenv("AI_HUB_HEADLESS_PAIR_PORT", str(port))
    monkeypatch.setattr(core, "addresses", lambda: ["192.168.1.30", "100.64.0.1"])
    monkeypatch.setattr(pairing, "join_files", lambda: ({"/join.ps1": b"script"}, "AB" * 32))
    monkeypatch.setattr(router, "_invite", None)
    there = tmp_path / "new-machine"
    there.mkdir()
    real = router._open_invite

    def opened():
        if why := fleet.state.get("invite"):
            raise router.HubError(409, why, why)
        return real()
    monkeypatch.setattr(router, "_open_invite", opened)

    def join(code):
        with monkeypatch.context() as other:
            other.setattr(core, "hub_dir", lambda: there)
            other.setattr(pairing, "_lock", lambda d: None)
            pairing.join(code, "127.0.0.1", port)
        fleet.new()
    try:
        drive("invite", env, join=join, state=fleet.state)
    finally:
        router._cancel_invite()


def test_with_the_keyboard_only_and_readable(env, fleet):  # noqa: F811
    ok(env.nine, "GET", "/v1/models", body={"data": [{"id": "cx/a"}]})
    answer = json.dumps({"choices": [{"delta": {"content": "hello"}, "finish_reason": "stop"}]}).encode()
    ok(env.nine, "POST", "/v1/chat/completions", headers={"Content-Type": "text/event-stream"},
       chunks=[b"data: " + answer + b"\n\n"])
    drive("keyboard", env)


def test_choosing_a_machine_for_a_model(env, fleet):  # noqa: F811
    """Thiếu VRAM; Thiếu ổ đĩa; Máy đang bận, and all of it with the keyboard and on a phone"""
    drive("choosing", env)


def test_google_flow_in_the_services_part(env, fleet):  # noqa: F811
    """Bật Flow có hỏi trước, việc phải làm tay, chọn và kiểm tài khoản"""
    drive("services", env)


def test_google_flow_from_another_machine(env, fleet):  # noqa: F811
    drive("services_elsewhere", env)


def test_trying_google_flow(env, monkeypatch):  # noqa: F811
    """Ảnh và video của Flow: không gửi hai lần, hỏi trước khi mất credit"""
    monkeypatch.setattr(router, "_muse_cache", None)
    monkeypatch.setattr(models_admin, "handle", nothing_installed)
    ok(env.nine, "GET", "/v1/models", body={"data": [{"id": "cx/a"}]})
    ok(env.muse, "GET", "/readyz", body={"status": "ok"})
    ok(env.muse, "GET", "/v1/models", body={"data": [{"id": "flow-image", "profiles": ["p"]},
                                                    {"id": "flow-video", "profiles": ["p"]}]})
    drive("flow_tries", env)


def test_google_flow_from_the_switch_to_an_image(env, ego, monkeypatch):  # noqa: F811
    """The page and the real router together; only ego-browser and winget are fakes."""
    monkeypatch.setattr(models_admin, "handle", nothing_installed)
    ego.installed = ego.open = False
    (ego.folder / "result.png").write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="))
    drive("flow_whole", env, ego=ego)
    assert (ego.installs, len(ego.calls("check"))) == (1, 1)
    assert [(c["PROFILE"], c["KIND"]) for c in ego.calls("make")] == [("2", "image")]
