"""add-desktop-app tasks 2.9 and 2.10 end to end, in real processes: the host dies, a member takes over with
`hub app promote`, a third one finds it by itself, the old host comes back as a member. Three machines, each with its
own folder and its own 127.0.0.x address; real nats-servers; AI_HUB_LAN=0.

Faked, because one PC cannot be three in a network: what discover sees (a file that the test writes), which address a
machine has, the lookup of ai-hub.local, and the icacls and download steps of a setup. The test does what the desktop
app does: it starts the processes of a role, and starts them again after exit code 79."""
import json, os, shutil, socket, subprocess, sys, time

import pytest

from fakes import call, free_port
from test_appchannel import PREAMBLE, ROOT, Child
from tlshub import need_nats

MACHINE = PREAMBLE + """
import json, os, runpy, shutil
from hub import core, hostinit, pairing
ip = os.environ["HUB_TEST_IP"]
core.addresses = lambda: [ip]
core.mdns_query = lambda *a, **kw: None
core._lookup = lambda host, known=None: ip if host == "127.0.0.1" else host if core._is_ip(host) else known
def discover():
    try:
        with open(os.environ["HUB_TEST_SEEN"]) as f:
            return json.load(f)
    except OSError:
        return []
core.discover = discover
pairing._lock = lambda d: None
hostinit.nats_server = lambda: shutil.which("nats-server")
"""
APP = MACHINE + """
sys.argv = ["hub", "app", sys.argv[1]]
runpy.run_module("hub", run_name="__main__")
"""
REGISTRY = MACHINE + """
from hub import registry
asyncio.run(registry.main())
"""
ROUTER = MACHINE + f"""
runpy.run_path({str(ROOT / "gateway" / "router.py")!r}, run_name="__main__")
"""
# one model, named by HUB_TEST_MODEL
WORKER = MACHINE + """
name = os.environ["HUB_TEST_MODEL"]
class Adapter:
    capability, actions = name, ["go"]
    async def state(self):
        return "ready"
    async def run(self, action, payload):
        return {}
import adapters
sys.modules["adapters." + name] = types.SimpleNamespace(Adapter=Adapter)
sys.argv = ["worker", "--adapters", name, *sys.argv[1:]]
from hub import worker
asyncio.run(worker.main())
"""


class Machine:
    def __init__(self, net, n, name):
        self.net, self.ip, self.name, self.dir = net, f"127.0.0.{n}", name, net.tmp / name
        self.dir.mkdir()
        self.procs, self.nats, self.web = [], None, free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AI_HUB_", "AI_ROUTER_", "AI_GATEWAY_"))}
        self.env = {**env, "AI_HUB_DIR": str(self.dir), "AI_HUB_LAN": "0", "AI_HUB_TAILSCALE": "no-such-tailscale",
                    "AI_ROUTER_MUSE_ENV": str(net.tmp / "no.env"),
                    "AI_ROUTER_MUSE_URL": f"http://127.0.0.1:{free_port()}",
                    "AI_ROUTER_9ROUTER_URL": f"http://127.0.0.1:{free_port()}",
                    "AI_GATEWAY_HOST": self.ip, "AI_GATEWAY_PORT": str(self.web),
                    "HUB_TEST_IP": self.ip, "HUB_TEST_SEEN": str(net.seen), "HUB_TEST_MODEL": "model-of-" + name}
        net.machines.append(self)

    def json(self, name):
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def app(self, verb, **data):
        """`python -m hub app <verb>` -> its one line of JSON."""
        r = subprocess.run([sys.executable, "-B", "-c", APP, verb], input=json.dumps(data).encode() + b"\n",
                           capture_output=True, env=self.env, cwd=ROOT, timeout=60)
        assert r.stdout.strip(), r.stderr.decode("utf-8", "replace")
        return json.loads(r.stdout.decode().strip().splitlines()[-1])

    def join(self, host):
        """What pairing leaves on a machine."""
        for name in ("token.txt", "hub-cert.pem", "router-key.txt"):
            shutil.copy(host.dir / name, self.dir)
        (self.dir / "hub.json").write_text(json.dumps({"url": f"tls://ai-hub.local:{self.net.port}", "ip": host.ip}))

    def start(self, script):
        """A process of this machine, as the desktop app starts it -> ready."""
        named = ["--machine", self.name] if script == WORKER else []  # else: the name of this computer
        self.procs.append(child := Child(["-c", script, "--app", *named], self.env))
        child.ready()
        return child

    def start_host(self):
        self.nats = subprocess.Popen(["nats-server", "-c", str(self.dir / "nats.conf"), "-a", self.ip],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        until(lambda: socket.create_connection((self.ip, self.net.port), 0.2).close() or True)
        self.start(REGISTRY)
        self.start(ROUTER)

    def kill(self):
        for p in [c.p for c in self.procs] + ([self.nats] if self.nats else []):
            if p.poll() is None:
                p.kill()
                p.wait()
        self.procs, self.nats = [], None

    def get(self, path):
        """GET of this machine's router, with the hub's key."""
        key = (self.dir / "router-key.txt").read_text().strip()
        import http.client
        c = http.client.HTTPConnection(self.ip, self.web, timeout=20)
        try:
            c.request("GET", path, headers={"Authorization": f"Bearer {key}"})
            r = c.getresponse()
            assert r.status == 200
            return json.loads(r.read())
        finally:
            c.close()

    def ready_models(self):
        """{model: the machines that have it ready}, as the router of this machine lists them."""
        return {m["id"]: [x["machine"] for x in m["machines"] if x["state"] == "ready"]
                for m in self.get("/v1/models")["data"] if m.get("machines")}


class Net:
    def __init__(self, tmp):
        self.tmp, self.port, self.machines, self.seen = tmp, free_port(), [], tmp / "seen.json"


@pytest.fixture
def net(tmp_path):
    need_nats()
    n = Net(tmp_path)
    yield n
    for m in n.machines:
        m.kill()


def until(check, seconds=30):
    end = time.monotonic() + seconds
    while True:
        try:
            if check():
                return
        except (OSError, AssertionError, KeyError, ValueError):
            pass
        assert time.monotonic() < end, "never happened"
        time.sleep(0.1)


def test_the_host_dies_and_a_member_takes_over(net):
    a, b, c = Machine(net, 2, "PC-A"), Machine(net, 3, "PC-B"), Machine(net, 4, "PC-C")
    assert a.app("init", models_dir=str(net.tmp / "models"), port=net.port) == {"ok": True}
    b.join(a)
    c.join(a)
    a.start_host()
    wb, wc = b.start(WORKER), c.start(WORKER)
    until(lambda: (b.dir / "host-backup.json").exists() and a.ready_models().get("model-of-PC-C"))
    before = a.get("/v1/hub")
    assert before["epoch"] == 1

    a.kill()
    assert b.app("promote") == {"ok": True, "epoch": 2}
    assert wb.code() == 79, wb.log()  # its hub is this machine now: the app starts the processes of a host
    b.start_host()
    mid = b.json("worker.json")["machine_id"]
    net.seen.write_text(json.dumps([{"hub_id": before["hub_id"], "name": "PC-B", "addr": b.ip, "via": "lan",
                                     "epoch": 2, "host_id": mid}]))  # what mDNS would tell from now on
    b.start(WORKER)
    assert wc.code(90) == 79, wc.log()  # it found the new host by itself; its queue there is a new one
    c.start(WORKER)
    until(lambda: b.ready_models().get("model-of-PC-C") == ["PC-C"])
    now = b.get("/v1/hub")
    assert (now["hub_id"], now["epoch"], now["host_id"]) == (before["hub_id"], 2, mid)
    assert c.json("hub.json")["epoch"] == 2 and c.json("hub.json")["addrs"] == [b.ip]

    # the old host is switched on again
    assert a.app("status")["role"] == "host"
    assert a.app("check-host") == {"ok": True, "role": "worker"}
    assert a.app("status")["role"] == "worker"
    a.procs.append(registry := Child(["-c", REGISTRY, "--app"], a.env))
    assert registry.code() == 79, registry.log()  # it never answers beside the registry of the hub
    a.start(WORKER)
    # its model is on the new host, with no pairing (the name is this computer's: app init had made worker.json)
    until(lambda: len(b.ready_models().get("model-of-PC-A", [])) == 1)
    assert a.json("hub.json")["addrs"] == [b.ip]
