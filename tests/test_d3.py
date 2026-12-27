"""hub-resilience: the D3 path keeps its behaviour, fails fast without NATS, and processes are restarted."""
import asyncio, json, os, shutil, socket, subprocess, threading, time, urllib.error
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeNC, call, free_port, serve
import d3_gateway
import router
from hub import core
from adapters import d3

ROOT = Path(__file__).resolve().parent.parent
HANDLERS = [d3_gateway.H, router.H]


@pytest.fixture(params=HANDLERS, ids=lambda h: h.__module__)
def gateway(request, monkeypatch):
    """start(nc) -> port of a gateway whose core.connect() is the fake."""
    servers = []

    def start(nc):
        monkeypatch.setattr(core, "connect", nc.connect)
        servers.append(serve(request.param))
        return servers[-1].__enter__()

    yield start
    for s in servers:
        s.__exit__(None, None, None)


def systemone(port, body=None):
    code, headers, raw = call(port, "POST", "/v1/systemone", body or {"state": "s"})
    return code, headers, json.loads(raw)


def d3_nc(state="ready", **kw):
    return FakeNC(rows=[FakeNC.row("d3", state)], **kw)


def test_start_command_is_repeated_every_10_s_until_ready(monkeypatch):
    """One start sent while the old D3 process is still exiting is lost."""
    now, starts = [0.0], []

    async def ready():
        return now[0] >= 24

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(d3, "_health_ready", ready)
    monkeypatch.setattr(d3.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(d3.asyncio, "sleep", sleep)
    monkeypatch.setattr(d3.subprocess, "run",
                        lambda *a, **kw: starts.append(now[0]) or subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(d3, "_start_lock", asyncio.Lock())
    loop = asyncio.new_event_loop()  # its clock is time.monotonic too, but nothing here waits on a timer
    try:
        loop.run_until_complete(d3._ensure_up())
    finally:
        loop.close()
    assert d3.D3_START_RETRY == 10 and starts == [0, 12]


def test_app_without_key_gets_d3_result(gateway):
    nc = d3_nc(d3={"answers": [1], "usage": 2})
    code, _, body = systemone(gateway(nc), {"state": "s", "questions": ["q"]})
    assert (code, body) == (200, {"answers": [1], "usage": 2})
    assert nc.sent == [{"state": "s", "questions": ["q"]}]


def test_d3_rejection_is_422_string_error(gateway):
    code, _, body = systemone(gateway(d3_nc(d3={"_error": "HTTPError: HTTP Error 422: bad"})))
    assert code == 422 and isinstance(body["error"], str)


@pytest.mark.parametrize("reason,want", [("caller_full", 429), ("line_full", 429), ("expired", 504),
                                         ("stopping", 503)])
def test_a_call_that_did_not_start_has_its_own_status(gateway, reason, want):
    class NC(FakeNC):
        async def request(self, subject, data, timeout=1):
            if subject.endswith(".list"):
                return await super().request(subject, data, timeout)
            asked.append(core.dec(data))
            return SimpleNamespace(data=core.enc({"ok": False, "error": "why", "reason": reason}))
    asked = []
    code, headers, body = systemone(gateway(NC(rows=[FakeNC.row("d3", "ready")])), {"state": "s"})
    assert (code, body) == (want, {"error": "why"}) and ("retry-after" in headers) == (want == 429)
    assert (asked[0]["caller"], asked[0]["seconds"]) == ("127.0.0.1", 900)


@contextmanager
def d3_server(monkeypatch, *replies):
    """A local D3 at d3.BASE, one reply per POST, the last one repeated: (status, bytes), None = hang up
    without an answer, or a number = seconds of silence. Yields the list of request bodies."""
    got = []

    class D3(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(self.rfile.read(int(self.headers["Content-Length"])))
            reply = replies[min(len(got), len(replies)) - 1]
            if isinstance(reply, float):
                time.sleep(reply)
            elif reply:
                self.send_response(reply[0])
                self.send_header("Content-Length", str(len(reply[1])))
                self.end_headers()
                self.wfile.write(reply[1])

        def log_message(self, *a):
            pass

    with serve(D3) as port:
        monkeypatch.setattr(d3, "BASE", f"http://127.0.0.1:{port}")
        yield got


def d3_refusal(monkeypatch, status, answer):
    """What the real adapter raises when D3 answers `status` with the bytes `answer`."""
    with d3_server(monkeypatch, (status, answer)):
        with pytest.raises(urllib.error.HTTPError) as e:
            d3._http("/v1/systemone", {"state": "request-body"}, "secret-key", 5)
    return e.value


def run_systemone(monkeypatch, ensure_up=lambda: None):
    """Adapter.run against d3.BASE -> (run(), calls to _ensure_up, media deletions)."""
    ups, deleted = [], []

    async def up():
        ups.append(1)
        ensure_up()

    async def expand(payload):
        return payload, (FakeNC(), ["k"])

    async def cleanup(nc, keys):
        deleted.append(keys)

    monkeypatch.setattr(d3, "_ensure_up", up)
    monkeypatch.setattr(d3, "_expand", expand)
    monkeypatch.setattr(d3, "_cleanup", cleanup)
    monkeypatch.setattr(d3, "_key", lambda: "secret-key")
    return lambda: asyncio.run(d3.Adapter().run("systemone", {"state": "s"})), ups, deleted


OK = (200, b'{"answers": [1]}')


def test_request_lost_to_the_idle_exit_is_sent_again(monkeypatch):
    run, ups, deleted = run_systemone(monkeypatch)
    with d3_server(monkeypatch, None, OK) as got:
        assert run() == {"answers": [1]}
    assert len(got) == 2 and got[0] == got[1] and len(ups) == 2 and deleted == [["k"]]


def test_refused_connection_is_sent_again(monkeypatch):
    with d3_server(monkeypatch, OK):
        live = d3.BASE

        def start():  # the first call finds nothing listening, the second one has D3 up
            monkeypatch.setattr(d3, "BASE", live if ups[1:] else f"http://127.0.0.1:{free_port()}")

        run, ups, deleted = run_systemone(monkeypatch, start)
        assert run() == {"answers": [1]}
    assert len(ups) == 2 and deleted == [["k"]]


@pytest.mark.parametrize("reply,error,sent", [
    (None, ConnectionError, 2),  # once more, not for ever
    ((422, b'{"detail": "no"}'), urllib.error.HTTPError, 1),  # D3 did answer
    (1.0, TimeoutError, 1),  # D3 may still be working on it
])
def test_d3_request_is_repeated_at_most_once(monkeypatch, reply, error, sent):
    run, ups, deleted = run_systemone(monkeypatch)
    monkeypatch.setattr(d3, "D3_REQ_TIMEOUT", 0.3)
    with d3_server(monkeypatch, reply) as got:
        with pytest.raises(error):
            run()
    assert len(got) == sent and len(ups) == sent and deleted == [["k"]]


def test_d3_reason_is_kept_in_the_error(monkeypatch):
    detail = {"detail": {"invalid_questions": {"q1": "needs 2 options"}}}
    text = str(d3_refusal(monkeypatch, 422, json.dumps(detail).encode()))
    assert text == f"HTTP Error 422: {json.dumps(detail)}"
    assert "secret-key" not in text and "request-body" not in text
    assert len(str(d3_refusal(monkeypatch, 422, b"x" * 5000))) == len("HTTP Error 422: ") + 2000
    assert str(d3_refusal(monkeypatch, 422, b"")) == "HTTP Error 422: Unprocessable Content"


@pytest.mark.parametrize("status,reason,expected", [
    (422, "r" * 1000 + " end", 422),
    (500, "upstream said HTTP Error 422, ValueError", 502),
])
def test_d3_reason_reaches_the_app(gateway, monkeypatch, status, reason, expected):
    e = d3_refusal(monkeypatch, status, json.dumps({"detail": reason}).encode())
    nc = d3_nc(d3={"_error": f"{type(e).__name__}: {e}"})  # the text hub.worker sends
    code, _, body = systemone(gateway(nc))
    assert code == expected and isinstance(body["error"], str) and reason in body["error"]


def test_health_without_key(gateway):
    code, _, raw = call(gateway(d3_nc()), "GET", "/health")
    assert code == 200
    assert json.loads(raw) == {"gateway": "ok",
                               "registry": [{"machine": "m1", "capability": "d3", "state": "ready", "age": 1.0,
                                             "vram_total_mb": None, "vram_free_mb": None, "device": None}]}


def slow_d3(release, **row):
    """D3 that does not answer before `release`. The fake answers synchronously: wait off the event loop."""
    def slow(payload):
        release.wait(10)
        return {"ok": 1}
    nc = FakeNC(rows=[{**FakeNC.row("d3", "ready"), **row}], d3=slow)
    original = nc.request

    async def request(subject, data, timeout=1):
        if subject.endswith(".list"):
            return await original(subject, data, timeout)
        return await asyncio.to_thread(lambda: asyncio.run(original(subject, data, timeout)))
    nc.request = request
    return nc


def calls_at_once(port, nc, count):
    """-> (threads, their statuses) once `count` calls have reached D3."""
    results = []
    threads = [threading.Thread(target=lambda: results.append(systemone(port)[0])) for _ in range(count)]
    for t in threads:
        t.start()
    for _ in range(100):
        if len(nc.sent) == count:
            break
        time.sleep(0.05)
    assert len(nc.sent) == count
    return threads, results


def test_fourth_concurrent_request_is_429(gateway):
    """The queue of an old worker."""
    release = threading.Event()
    port = gateway(nc := slow_d3(release))
    threads, results = calls_at_once(port, nc, 3)
    started = time.monotonic()
    code, headers, _ = systemone(port)
    assert (code, headers["retry-after"]) == (429, "30") and time.monotonic() - started < 2
    release.set()
    for t in threads:
        t.join(10)
    assert results == [200, 200, 200]
    assert systemone(port)[0] == 200  # the places are free again


def test_with_the_new_line_the_gateway_has_no_limit_of_its_own(gateway):
    """hub/line.py limits every program by itself: one that sends much must not shut the others out."""
    release = threading.Event()
    port = gateway(nc := slow_d3(release, queue=2))
    threads, results = calls_at_once(port, nc, 6)
    release.set()
    for t in threads:
        t.join(10)
    assert results == [200] * 6


@pytest.mark.parametrize("rows", [[], [FakeNC.row("d3", "offline")], [FakeNC.row("d3", "ready", age=99)]])
def test_no_d3_worker_is_503(gateway, rows):
    nc = FakeNC(rows=rows)
    code, _, body = systemone(gateway(nc))
    assert code == 503 and isinstance(body["error"], str) and nc.sent == []


def test_d3_timeout_is_504(gateway):
    assert systemone(gateway(d3_nc(d3="timeout")))[0] == 504


@pytest.mark.parametrize("method,path", [("POST", "/v1/systemone"), ("GET", "/health")])
def test_nats_down_is_503_within_6s(gateway, method, path):
    port = gateway(FakeNC(never=True))
    started = time.monotonic()
    code, _, _ = call(port, method, path, b'{"state":"s"}' if method == "POST" else None, timeout=9)
    assert code == 503 and time.monotonic() - started < 6


def test_nats_down_real_client_is_503_within_6s(monkeypatch, tmp_path):
    """Same, with the real nats client against a dead localhost port (it retries forever on its own)."""
    token = tmp_path / "token"
    token.write_text("x")
    monkeypatch.setenv("AI_HUB_URL", f"nats://127.0.0.1:{free_port()}")
    monkeypatch.setenv("AI_HUB_TOKEN_FILE", str(token))
    with serve(d3_gateway.H) as port:
        started = time.monotonic()
        code = call(port, "GET", "/health", timeout=9)[0]
    assert code == 503 and time.monotonic() - started < 6


def raw_systemone(port, length, body=b""):
    """No key, headers and maybe part of the body, then silence. -> everything the gateway sends before closing."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"POST /v1/systemone HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode() + body)
        return s.makefile("rb").read()


@pytest.mark.parametrize("length,code", [(150 * 1024 * 1024 + 1, b" 413 "), (-1, b" 422 ")])
def test_d3_body_size_is_checked_before_reading(gateway, length, code):
    out = raw_systemone(gateway(d3_nc()), length)
    assert code in out.splitlines()[0] and isinstance(json.loads(out.split(b"\r\n\r\n", 1)[1])["error"], str)


def test_client_that_stops_sending_is_dropped(gateway, monkeypatch):
    """Otherwise anyone on the LAN, without a key, can pile up threads that never end."""
    assert 10 <= d3_gateway.H.timeout <= 120
    monkeypatch.setattr(d3_gateway.H, "timeout", 0.3)
    raw_systemone(gateway(d3_nc()), 1000, b'{"sta')  # returns only when the gateway closes; else the socket times out


# PowerShell also runs on a Mac, but these scripts start .venv\Scripts\python and cmd
windows_powershell = pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"),
                                        reason="needs Windows PowerShell")


@windows_powershell
def test_exited_process_is_restarted(tmp_path):
    runs = tmp_path / "runs.txt"
    script = (f"& '{ROOT / 'run-loop.ps1'}' -Delay 1 -Run "
              f"{{ Add-Content -LiteralPath '{runs}' -Value run; cmd /c exit 1 }}")
    p = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and p.poll() is None:
            if runs.exists() and len(runs.read_text().split()) >= 3:
                break
            time.sleep(0.2)
        assert runs.exists() and len(runs.read_text().split()) >= 3
    finally:
        p.kill()
        p.wait(10)


@windows_powershell
@pytest.mark.parametrize("script,args,key,expected", [
    ("run-gateway.ps1", [], "k", r"gateway\router.py host=0.0.0.0"),
    ("run-gateway.ps1", [], None, r"gateway\d3_gateway.py host=0.0.0.0"),  # the router would refuse to start:
    ("run-gateway.ps1", [], " \n", r"gateway\d3_gateway.py host=0.0.0.0"),  # keep /v1/systemone alive
    ("run-registry.ps1", [], None, "-m hub.registry host="),
    ("run-worker.ps1", ["-Machine", "PC1", "-Adapters", "d3,muq_eval"], None,
     '-m hub.worker --machine PC1 --adapters d3,muq_eval host='),
    ("run-worker.ps1", ["-Machine", "PC1"], None, "-m hub.worker --machine PC1 host="),
])
def test_launch_script_runs_under_the_restart_loop(tmp_path, script, args, key, expected, hub_dir=False):
    """Copy of the real scripts with a fake python that records its arguments and fails."""
    for name in (script, "run-loop.ps1"):
        shutil.copy(ROOT / name, tmp_path)
    fake = tmp_path / ".venv" / "Scripts" / "python.cmd"
    fake.parent.mkdir(parents=True)
    fake.write_text('@echo %* host=%AI_GATEWAY_HOST%>>"%~dp0runs.txt"\r\n@exit /b 1\r\n')
    env = {k: v for k, v in os.environ.items() if k != "AI_GATEWAY_HOST"}
    env["AI_ROUTER_KEY_FILE"] = str(tmp_path / "router-key.txt")
    if hub_dir:  # no key file named: the one in the hub folder
        del env["AI_ROUTER_KEY_FILE"]
        env["AI_HUB_DIR"] = str(tmp_path)
    if key is not None:
        (tmp_path / "router-key.txt").write_text(key)
    # shorten the loop's pause by shadowing Start-Sleep
    command = f"function Start-Sleep {{ Microsoft.PowerShell.Utility\\Start-Sleep -Milliseconds 200 }}; & '{tmp_path / script}' " + " ".join(
        f"'{a}'" if not a.startswith("-") else a for a in args)
    p = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    runs = fake.parent / "runs.txt"
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and p.poll() is None:
            if runs.exists() and len(runs.read_text().splitlines()) >= 2:
                break
            time.sleep(0.2)
        lines = runs.read_text().splitlines()
        assert len(lines) >= 2 and {l.replace('"', "").strip() for l in lines} == {expected}
    finally:
        p.kill()
        p.wait(10)


@windows_powershell
def test_the_gateway_takes_the_router_key_from_ai_hub_dir(tmp_path):
    test_launch_script_runs_under_the_restart_loop(tmp_path, "run-gateway.ps1", [], "k",
                                                   r"gateway\router.py host=0.0.0.0", hub_dir=True)


def test_gateway_binds_without_the_reverse_name_lookup(monkeypatch):
    """HTTPServer.server_bind calls socket.getfqdn, which takes tens of seconds on some Macs."""
    def lookup(*a):
        raise AssertionError("reverse name lookup")
    monkeypatch.setattr(socket, "getfqdn", lookup)
    srv = d3_gateway.Server(("127.0.0.1", 0), d3_gateway.H)
    try:
        assert srv.server_port == srv.server_address[1] != 0
    finally:
        srv.server_close()
