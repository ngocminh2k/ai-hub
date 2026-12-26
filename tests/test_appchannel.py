"""add-desktop-app task 2.7: registry, router and worker started with --app talk `@aihub` lines with the app.
Real processes on a throwaway nats-server on 127.0.0.1; no mDNS, no GPU, no real upstream."""
import asyncio, json, os, socket, subprocess, sys, threading, time
from pathlib import Path

import nats
import pytest

from fakes import FakeNC, FakeUpstream, call, free_port
from tlshub import need_nats
from hub import core, registry
from hub.worker import Worker

ROOT = Path(__file__).resolve().parent.parent

PREAMBLE = f"""
import asyncio, sys, types
sys.path.insert(0, {str(ROOT)!r})
from hub import vram
vram.CMD = ["no-such-nvidia-smi"]
"""

# the real hub.worker, with one adapter that takes payload["seconds"] and prints half a line while it runs
WORKER = PREAMBLE + """
class Adapter:
    capability, actions = "slow", ["go"]
    async def state(self):
        return "ready"
    async def run(self, action, payload):
        sys.stdout.write("half a line, no newline")
        sys.stdout.flush()
        await asyncio.sleep(payload.get("seconds", 0.1))
        return {"done": True}
import adapters
sys.modules["adapters.slow"] = types.SimpleNamespace(Adapter=Adapter)
sys.argv = ["worker", "--adapters", "slow", *sys.argv[1:]]
from hub import worker
asyncio.run(worker.main())
"""

# the real hub.registry, but nothing is announced on the LAN
REGISTRY = PREAMBLE + """
from hub import registry
async def quiet(*a, **kw):
    await asyncio.Event().wait()
registry.announce = quiet
asyncio.run(registry.main())
"""


class Child:
    def __init__(self, args, env):
        self.p = subprocess.Popen([sys.executable, "-B", *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, env=env, cwd=ROOT)
        self.lines = []
        self.reader = threading.Thread(target=lambda: self.lines.extend(iter(self.p.stdout.readline, b"")), daemon=True)
        self.reader.start()

    def frames(self):
        return [json.loads(line[7:]) for line in list(self.lines) if line.startswith(b"@aihub ")]

    def frame(self, want, seconds=20):
        """The first frame `want` accepts."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if found := next((f for f in self.frames() if want(f)), None):
                return found
            if self.p.poll() is not None and not self.reader.is_alive():
                break
            time.sleep(0.02)
        raise AssertionError("no such frame:\n" + self.log())

    def ready(self):
        return self.frame(lambda f: f["state"] == "ready")

    def stop(self):
        self.p.stdin.write(b'{"v":1,"cmd":"stop"}\n')
        self.p.stdin.flush()

    def code(self, seconds=20):
        code = self.p.wait(seconds)
        self.reader.join(5)
        return code

    def log(self):
        return b"".join(self.lines).decode("utf-8", "replace")


@pytest.fixture
def env(isolated_hub, tmp_path):
    token = tmp_path / "token.txt"
    token.write_text("appchannel-test-token")
    (tmp_path / "router-key.txt").write_text("k" * 32)
    return {**os.environ, "AI_HUB_DIR": str(isolated_hub), "AI_HUB_TOKEN_FILE": str(token),
            "AI_ROUTER_KEY_FILE": str(tmp_path / "router-key.txt"), "AI_ROUTER_MUSE_ENV": str(tmp_path / "no.env"),
            "AI_ROUTER_MUSE_URL": f"http://127.0.0.1:{free_port()}",
            "AI_ROUTER_9ROUTER_URL": f"http://127.0.0.1:{free_port()}",
            "AI_GATEWAY_HOST": "127.0.0.1", "AI_GATEWAY_PORT": str(free_port())}


class Nats:
    def __init__(self, store):
        self.port, self.store, self.p = free_port(), store, None
        self.url = f"nats://127.0.0.1:{self.port}"

    def start(self):
        self.p = subprocess.Popen(["nats-server", "-a", "127.0.0.1", "-p", str(self.port), "-js", "-sd",
                                   str(self.store)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                return socket.create_connection(("127.0.0.1", self.port), 0.2).close()
            except OSError:
                time.sleep(0.05)
        raise AssertionError("nats-server did not start")

    def kill(self):
        self.p.kill()
        self.p.wait()


@pytest.fixture
def hub(tmp_path, env):
    need_nats()
    server = Nats(tmp_path / "js")
    server.start()
    env["AI_HUB_URL"] = server.url
    yield server
    server.kill()


@pytest.fixture
def child(env):
    started = []

    def start(what, *args):
        script = {"worker": ["-c", WORKER], "registry": ["-c", REGISTRY],
                  "router": [str(ROOT / "gateway" / "router.py")]}[what]
        started.append(Child([*script, *args], env))
        return started[-1]
    yield start
    for c in started:
        if c.p.poll() is None:
            c.p.kill()
            c.p.wait()


async def publish(url, jid, **payload):
    nc = await nats.connect(url)
    await (await core.jetstream(nc))[0].publish(core.job_subject("slow"),
                                                core.enc({"id": jid, "action": "go", "payload": payload}))
    await nc.close()


async def stored(url, jid):
    """(the result of `jid`, jobs of the queue never delivered)."""
    nc = await nats.connect(url)
    js, kv = await core.jetstream(nc)
    value = core.dec((await kv.get(jid)).value)
    pending = (await js.consumer_info(core.STREAM, "slow")).num_pending
    await nc.close()
    return value, pending


# ---- stop ----

def test_stop_during_a_job_finishes_it_and_takes_no_new_one(hub, child):
    w = child("worker", "--app")
    assert w.ready() == {"v": 1, "state": "ready", "reason": None, "jobs": []}
    asyncio.run(publish(hub.url, "j1", seconds=2))
    w.frame(lambda f: f["jobs"] == [{"id": "j1", "model": "slow"}])
    w.stop()
    time.sleep(0.3)
    asyncio.run(publish(hub.url, "j2"))
    assert w.code() == 0, w.log()
    result, pending = asyncio.run(stored(hub.url, "j1"))
    assert result["ok"] and result["result"] == {"done": True} and pending == 1
    assert w.frames()[-1]["jobs"] == []
    # the half line the model printed did not end up in front of a frame
    assert all(line.startswith(b"@aihub ") for line in w.lines if b"@aihub" in line)


@pytest.mark.parametrize("what", ["worker", "registry", "router"])
@pytest.mark.parametrize("how", ["stop", "closed stdin"])
def test_told_to_stop_or_left_alone_it_ends_with_0(hub, child, what, how):
    c = child(what, "--app")
    c.ready()
    c.stop() if how == "stop" else c.p.stdin.close()
    assert c.code() == 0, c.log()


def test_registry_is_ready_when_it_answers(hub, child):
    child("registry", "--app").ready()

    async def ask():
        nc = await nats.connect(hub.url)
        got = core.dec((await nc.request(f"{core.REG}.list", b"", timeout=1)).data)
        await nc.close()
        return got
    assert asyncio.run(ask()) == []


def test_router_answers_what_it_has_begun_and_takes_nothing_more(hub, env, child):
    with FakeUpstream() as nine:
        nine.on("POST", "/v1/embeddings", body={"ok": 1}, delay=2)
        env["AI_ROUTER_9ROUTER_URL"] = nine.url
        r = child("router", "--app")
        r.ready()
        port = int(env["AI_GATEWAY_PORT"])
        got = []
        client = threading.Thread(target=lambda: got.append(call(port, "POST", "/v1/embeddings", b"{}",
                                                                {"Authorization": "Bearer " + "k" * 32})))
        client.start()
        for _ in range(500):
            if nine.requests:
                break
            time.sleep(0.01)
        r.stop()
        time.sleep(0.8)
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), 0.3).close()
        client.join(10)
        assert got and got[0][0] == 200, r.log()
        assert r.code() == 0, r.log()


def test_stop_before_the_hub_answered(env, child):
    env["AI_HUB_URL"] = f"nats://127.0.0.1:{free_port()}"
    w = child("worker", "--app")
    time.sleep(1)
    w.stop()
    assert w.code() == 0, w.log()
    assert not [f for f in w.frames() if f["state"] == "ready"]


def test_a_job_longer_than_the_time_to_stop_is_given_back(hub):
    class Forever:
        capability, actions = "slow", ["go"]
        taken = False

        async def state(self):
            return "ready"

        async def run(self, action, payload):
            self.taken = True
            await asyncio.sleep(60)

    async def nothing():
        return None

    async def go():
        model = Forever()
        w = Worker(await nats.connect(hub.url), "m", [model], hb=60, vram=nothing)
        await w.start()
        await publish(hub.url, "j1")
        for _ in range(500):
            if model.taken:
                break
            await asyncio.sleep(0.02)
        assert model.taken
        started = time.monotonic()
        assert await w.drain(0.5) is False and time.monotonic() - started < 3
        await w.stop()
        nc = await nats.connect(hub.url)
        js = (await core.jetstream(nc))[0]
        sub = await js.pull_subscribe(core.job_subject("slow"), durable="slow")
        (m,) = await sub.fetch(1, timeout=5)  # not held back for the hour an unacked job waits
        await m.ack()
        await nc.close()
        return core.dec(m.data)["id"]
    assert asyncio.run(go()) == "j1"


# ---- state ----

def test_losing_the_hub_is_said_and_so_is_finding_it_again(hub, child):
    w = child("worker", "--app")
    w.ready()
    hub.kill()
    w.frame(lambda f: (f["state"], f["reason"]) == ("degraded", "hub_disconnected"))
    hub.start()
    for _ in range(500):
        if w.frames()[-1]["state"] == "ready":
            break
        time.sleep(0.02)
    assert w.frames()[-1]["state"] == "ready", w.log()


# ---- a wrong setup: 78, so that the app does not try again ----

def bad(c, reason):
    assert c.code() == 78, c.log()
    assert (c.frames()[-1]["state"], c.frames()[-1]["reason"]) == ("degraded", reason)
    assert not [f for f in c.frames() if f["state"] == "ready"]


def test_router_says_the_port_is_taken(env, child):
    with socket.socket() as other:
        other.bind(("127.0.0.1", int(env["AI_GATEWAY_PORT"])))
        other.listen()
        bad(child("router", "--app"), "port_in_use")


def test_router_without_a_key(env, child):
    env["AI_ROUTER_KEY_FILE"] += ".missing"
    bad(child("router", "--app"), "bad_config")


@pytest.mark.parametrize("what", ["worker", "registry"])
def test_a_machine_that_knows_no_hub(env, child, what):
    env.pop("AI_HUB_URL", None)
    bad(child(what, "--app"), "bad_config")


# ---- without --app nothing changes ----

@pytest.mark.parametrize("what,up", [("worker", b"worker "), ("registry", b"registry up"), ("router", b"router on ")])
def test_without_app_there_is_no_channel(hub, child, what, up):
    c = child(what)
    for _ in range(1000):
        if any(line.startswith(up) for line in c.lines):
            break
        time.sleep(0.02)
    c.p.stdin.write(b'{"v":1,"cmd":"stop"}\n')
    c.p.stdin.close()
    time.sleep(1.5)
    assert c.p.poll() is None and not c.frames(), c.log()


# ---- where the app puts things, and a machine whose firewall said no ----

def test_router_takes_its_key_from_the_hub_folder(hub, env, child, isolated_hub):
    del env["AI_ROUTER_KEY_FILE"]
    (isolated_hub / "router-key.txt").write_text("a" * 32)
    r = child("router", "--app")
    r.ready()
    code = call(int(env["AI_GATEWAY_PORT"]), "GET", "/v1/machines", None, {"Authorization": "Bearer " + "a" * 32})[0]
    assert code != 401, r.log()


@pytest.mark.parametrize("value,announces", [("0", False), ("1", True), ("", True), (None, True)])
def test_ai_hub_lan_0_keeps_the_registry_off_udp_5353(monkeypatch, isolated_hub, value, announces):
    (isolated_hub / "token.txt").write_text("t")  # every registry has the hub's token
    called = []

    async def announce():
        called.append(True)
        await asyncio.Event().wait()
    if value is None:
        monkeypatch.delenv("AI_HUB_LAN", raising=False)
    else:
        monkeypatch.setenv("AI_HUB_LAN", value)
    nc = FakeNC()
    monkeypatch.setattr(core, "connect", nc.connect)
    monkeypatch.setattr(registry, "announce", announce)

    async def go():
        main = asyncio.create_task(registry.main())
        await asyncio.sleep(0.1)
        assert not main.done()  # it serves either way
        main.cancel()
        await asyncio.gather(main, return_exceptions=True)
    asyncio.run(go())
    assert bool(called) is announces


@pytest.mark.parametrize("platform,shared", [("darwin", True), ("win32", False)])
def test_port_5353_is_shared_with_macos_and_left_as_it_was_on_windows(monkeypatch, platform, shared):
    options = []

    class Socket:  # nothing is bound
        def __init__(self, *a):
            pass

        def setsockopt(self, level, option, value):
            if level == socket.SOL_SOCKET:
                options.append(option)

        def bind(self, address):
            pass

        def close(self):
            pass
    import ifaddr
    monkeypatch.setattr(ifaddr, "get_adapters", lambda: [])
    monkeypatch.setattr(socket, "socket", Socket)
    monkeypatch.setattr(socket, "SO_REUSEPORT", 515, raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    registry.listen("192.0.2.1")
    assert options == [socket.SO_REUSEADDR] + ([515] if shared else [])
