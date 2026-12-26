"""add-desktop-app tasks 2.9 and 2.10 in the real processes: the registry and the worker end with 79 when the role of
the machine changes or the hub moved. A throwaway nats-server on 127.0.0.1; nothing is asked on the network."""
import asyncio, json, time

import nats
import pytest

from test_appchannel import PREAMBLE, Child, Nats, env, hub, publish, stored  # noqa: F401 (env, hub are fixtures)
from fakes import free_port
from hub import core, pairing

HOST = "ab" * 16
QUIET = PREAMBLE + """
from hub import appchannel, core
core.addresses = lambda: ["127.0.0.1"]
core.discover = lambda: []
core.mdns_query = lambda *a, **kw: None
"""
REGISTRY = QUIET + """
from hub import registry
async def quiet(*a, **kw):
    await asyncio.Event().wait()
registry.announce = quiet
asyncio.run(registry.main())
"""
# one adapter that takes payload["seconds"]; TEST_STOP_SECONDS: the time a running job gets
WORKER = QUIET + """
import os
appchannel.STOP_SECONDS = float(os.environ.get("TEST_STOP_SECONDS", 10))
class Adapter:
    capability, actions = "slow", ["go"]
    async def state(self):
        return "ready"
    async def run(self, action, payload):
        print("running", flush=True)
        await asyncio.sleep(payload.get("seconds", 0.1))
        return {"done": True}
import adapters
sys.modules["adapters.slow"] = types.SimpleNamespace(Adapter=Adapter)
sys.argv = ["worker", "--adapters", "slow", *sys.argv[1:]]
from hub import worker
asyncio.run(worker.main())
"""


@pytest.fixture
def start(env):
    started = []

    def run(script, *args):
        started.append(Child(["-c", script, *args], env))
        return started[-1]
    yield run
    for c in started:
        if c.p.poll() is None:
            c.p.kill()
            c.p.wait()


def says(child, word, seconds=20):
    end = time.monotonic() + seconds
    while word not in child.log():
        assert time.monotonic() < end and child.p.poll() is None, child.log()
        time.sleep(0.02)


def host_files(d, retired=False, port=4222):
    """What the hub machine has in its folder."""
    cert, key = pairing._make_cert()
    (d / "hub-cert.pem").write_bytes(cert)
    (d / "hub-key.pem").write_bytes(key)
    (d / "hub.json").write_text(json.dumps({"url": f"tls://127.0.0.1:{port}"}))
    (d / "host.json").write_text(json.dumps({"v": 1, "epoch": 3, "host_id": HOST, "retired": retired}))


@pytest.mark.parametrize("args", [[], ["--app"]])
def test_the_registry_of_a_replaced_host_does_not_connect(env, start, isolated_hub, args):
    host_files(isolated_hub, retired=True)
    env["AI_HUB_URL"] = f"nats://127.0.0.1:{free_port()}"  # nobody there: it would wait for ever
    r = start(REGISTRY, *args)
    assert r.code() == 79, r.log()


async def replies(url, subject, data):
    nc = await nats.connect(url)
    got, inbox = [], nc.new_inbox()

    async def keep(m):
        got.append(core.dec(m.data))
    await nc.subscribe(inbox, cb=keep)
    await nc.publish(subject, core.enc(data), reply=inbox)
    await asyncio.sleep(1)
    await nc.close()
    return got


@pytest.mark.parametrize("args", [[], ["--app"]])
def test_one_answer_says_who_the_host_is(hub, start, isolated_hub, args):
    host_files(isolated_hub)
    r = start(REGISTRY, *args)
    r.ready() if args else says(r, "registry up")  # with the app, ready means the subscriptions are in place
    (got,) = asyncio.run(replies(hub.url, f"{core.REG}.hub", {}))
    assert (got["epoch"], got["host_id"], got["addrs"]) == (3, HOST, ["127.0.0.1"]) and got["hub_id"]


def test_the_registry_of_a_host_that_hands_over_ends_with_79(hub, start, isolated_hub):
    host_files(isolated_hub)
    r = start(REGISTRY, "--app")
    r.ready()
    (got,) = asyncio.run(replies(hub.url, "ai.hub.retire", {"epoch": 4, "host_id": "cd" * 16, "addrs": []}))
    assert got == {"ok": True} and r.code() == 79, r.log()
    assert json.loads((isolated_hub / "host.json").read_text())["retired"] is True


def test_a_hub_run_by_scheduled_tasks_does_not_hand_over(hub, start, isolated_hub):
    host_files(isolated_hub)
    r = start(REGISTRY)
    says(r, "registry up")
    (got,) = asyncio.run(replies(hub.url, "ai.hub.retire", {"epoch": 4, "host_id": "cd" * 16, "addrs": []}))
    time.sleep(0.5)
    assert got == {"ok": False} and r.p.poll() is None


def moved(d):
    """What promote, or a host that retired, does to hub.json: the hub is somewhere else."""
    (d / "hub.json").write_text(json.dumps({"url": "tls://127.0.0.1:1"}))


def busy(start, hub, args, seconds):
    w = start(WORKER, *args)
    says(w, "worker ")
    asyncio.run(publish(hub.url, "j1", seconds=seconds))
    says(w, "running")
    return w


@pytest.mark.parametrize("args", [[], ["--app"]])
def test_a_worker_finishes_its_job_and_ends_with_79(hub, start, isolated_hub, args):
    w = busy(start, hub, args, seconds=7)
    moved(isolated_hub)
    time.sleep(4)  # it has seen it, and takes nothing new
    asyncio.run(publish(hub.url, "j2"))
    assert w.code() == 79, w.log()
    result, pending = asyncio.run(stored(hub.url, "j1"))
    assert result["ok"] and pending == 1


async def take_again(url):
    """The id of the job that waits in the queue of `slow`."""
    nc = await nats.connect(url)
    js = (await core.jetstream(nc))[0]
    sub = await js.pull_subscribe(core.job_subject("slow"), durable="slow", stream=core.STREAM)
    (m,) = await sub.fetch(1, timeout=5)
    await m.ack()
    await nc.close()
    return core.dec(m.data)["id"]


@pytest.mark.parametrize("args", [[], ["--app"]])
def test_a_job_that_outlasts_the_time_to_stop_goes_back_to_the_queue(env, hub, start, isolated_hub, args):
    env["TEST_STOP_SECONDS"] = "1"
    w = busy(start, hub, args, seconds=60)
    moved(isolated_hub)
    assert w.code() == 79, w.log()
    assert asyncio.run(take_again(hub.url)) == "j1"
