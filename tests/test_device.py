"""compute-device: what each model runs on, from serve.py to GET /v1/models; music models let go after 180 s."""
import asyncio, importlib, json, time, uuid

import pytest

from fakes import FakeNC
from test_adapters import Child
from test_models import cold_cache  # noqa: F401 (autouse)
from hub import core, vram
from hub.registry import Registry
from hub.worker import Worker


@pytest.mark.parametrize("name", ["audiobox", "clap_mood", "music2emotion"])
def test_adapter_keeps_the_device_until_it_unloads(name, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SERVE_DEVICE", "cpu")
    c = Child(name, tmp_path, monkeypatch)

    async def go():
        assert c.a.device is None
        await c.job("a")
        assert c.a.device == "cpu"
        await c.a.unload()
        assert c.a.device is None
        await c.job("b")
        for pid in c.pids():  # a child that died holds no device
            c.kill()
        await asyncio.sleep(0.3)
        await c.a.state()
        assert c.a.device is None
    asyncio.run(go())


@pytest.mark.parametrize("name", ["audiobox", "clap_mood", "music2emotion"])
def test_adapter_without_a_reported_device_leaves_it_empty(name, tmp_path, monkeypatch):
    c = Child(name, tmp_path, monkeypatch)

    async def go():
        await c.job("a")
        assert c.a.device is None
        await c.a.unload()
    asyncio.run(go())


class Model:
    """Loads on the first job, like the real adapters."""
    actions = ["x"]

    def __init__(self, capability, loads_on="cpu"):
        self.capability, self.loads_on, self.device = capability, loads_on, None

    async def state(self):
        return "ready" if self.device else "loadable"

    async def run(self, action, payload):
        self.device = self.loads_on
        return {}

    async def unload(self):
        self.device = None


def run_jobs(ads, gpu, steps):
    async def measure():
        return (16000, 9000) if gpu else None

    async def go():
        w = Worker(FakeNC(), "m1", ads, vram=measure)
        out = []
        for cap, unload in steps:
            out.append(await w._do(cap, {"action": "x"}))
            if unload:
                await w._unload(cap)
        return out
    return asyncio.run(go())


def test_one_warning_per_load_on_cpu_and_the_job_still_runs(capsys):
    out = run_jobs([Model("clap-mood")], True,
                   [("clap-mood", False), ("clap-mood", True), ("clap-mood", False), ("clap-mood", False)])
    warnings = [l for l in capsys.readouterr().out.splitlines() if "cpu" in l]
    assert all(o["ok"] for o in out) and len(warnings) == 2 and all("clap-mood" in l for l in warnings)


@pytest.mark.parametrize("gpu,device", [(False, "cpu"), (True, "cuda"), (True, None)])
def test_no_warning_without_a_gpu_or_on_cuda(capsys, gpu, device):
    m = Model("audiobox", device)
    run_jobs([m], gpu, [("audiobox", False)])
    assert "audiobox" not in capsys.readouterr().out and m.device == device


def test_device_reaches_the_model_list(monkeypatch):
    import router
    reg = f"ai.test.device.{uuid.uuid4().hex[:8]}"
    nc, subs, sent = FakeNC(), {}, []

    async def subscribe(subject, cb=None, **kw):
        subs[subject] = cb

    async def publish(subject, data):
        sent.append(data)
    nc.subscribe, nc.publish = subscribe, publish
    loaded, idle = Model("loaded"), Model("idle")
    loaded.device = "cuda"

    async def go():
        await Registry(nc, reg=reg).start()
        w = Worker(nc, "m1", [loaded, idle], hb=60)
        beat = asyncio.create_task(w._heartbeat())
        await asyncio.sleep(0.1)
        beat.cancel()
        old = {"machine": "old", "capability": "loaded", "state": "ready", "actions": []}  # an old worker
        for data in [*sent, core.enc(old)]:
            await subs[f"{reg}.announce"](type("M", (), {"data": data}))
        reply = []

        async def respond(data):
            reply.extend(core.dec(data))
        await subs[f"{reg}.list"](type("M", (), {"respond": staticmethod(respond)}))
        return reply
    rows = asyncio.run(go())
    assert {(r["machine"], r["capability"]): r["device"] for r in rows} == \
        {("m1", "loaded"): "cuda", ("m1", "idle"): None, ("old", "loaded"): None}

    async def fake_rows(nc):
        return rows

    async def connect():
        return FakeNC()
    monkeypatch.setattr(router.d3_gateway, "_rows", fake_rows)
    monkeypatch.setattr(router.d3_gateway, "_connect", connect)
    by_cap = {m["id"]: {x["machine"]: x["device"] for x in m["machines"]} for m in router._hub_models()}
    assert by_cap == {"loaded": {"m1": "cuda", "old": None}, "idle": {"m1": None}}


@pytest.mark.parametrize("name", ["audiobox", "clap_mood"])
def test_gives_the_gpu_back_after_180_seconds(name, tmp_path, monkeypatch):
    c = Child(name, tmp_path, monkeypatch)
    mod = importlib.import_module(f"adapters.{name}")
    real_sleep = asyncio.sleep
    monkeypatch.setattr(mod.asyncio, "sleep", lambda s, *a: real_sleep(0.02 if s == 30 else s, *a))

    async def go():
        await c.job("a")
        for idle, state in ((170, "ready"), (181, "loadable")):
            c.a.last = time.time() - idle
            await real_sleep(0.3)
            assert await c.a.state() == state, idle
    assert mod.IDLE == 180
    asyncio.run(go())
