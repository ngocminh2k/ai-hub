"""add-model-install task 3.2 (design section 9): models are added to and removed from a running worker."""
import asyncio

import nats
import pytest

from fakes import FakeNC
from test_appchannel import Nats
from test_vram_pull import Gpu, Model, done, run, settle, until, waiting
from tlshub import need_nats
from hub import core, line, worker

INSTALL = "c" * 32


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.02)


def test_a_model_added_while_another_is_busy_serves_at_once(monkeypatch):
    nc, gpu = FakeNC(), Gpu(12000)

    async def body(ws):
        hold = asyncio.Event()
        old = Model("old", gpu, hold=hold)
        await ws[0].add("old", old)
        nc.add_job("old", "j1")
        assert await until(lambda: "start old" in gpu.log)
        await ws[0].add("new", Model("new", gpu))
        nc.add_job("new", "j2")
        assert await until(done(nc, "j2")) and not nc.result("j1")
        hold.set()
        assert await until(done(nc, "j1")) and nc.result("j1")["ok"]
    run(monkeypatch, nc, body, ("m1", gpu, []))


def test_removing_a_busy_model_lets_its_job_end_then_unloads_it(monkeypatch):
    nc, gpu = FakeNC(), Gpu(12000)

    async def body(ws):
        hold = asyncio.Event()
        leaving, staying = Model("a", gpu, 1000, hold=hold), Model("b", gpu, 1000, loaded=True)
        await ws[0].add("a", leaving)
        await ws[0].add("b", staying)
        nc.add_job("a", "j1")
        assert await until(lambda: "start a" in gpu.log)
        removal = asyncio.create_task(ws[0].remove("a"))
        await asyncio.sleep(0.05)
        nc.add_job("a", "j2")
        nc.add_job("b", "j3")
        assert await until(done(nc, "j3")) and not removal.done() and leaving.loaded  # the other one goes on
        hold.set()
        await asyncio.wait_for(removal, 5)
        assert nc.result("j1")["ok"] and leaving.unloads == 1 and list(ws[0].ad) == ["b"]
        await settle()
        assert waiting(nc, "a") == ["j2"] and leaving.ran == 1 and "j1" in nc.acked
    run(monkeypatch, nc, body, ("m1", gpu, []))


def test_removing_a_model_does_not_wait_for_the_job_of_another(monkeypatch):
    nc, gpu = FakeNC(), Gpu(12000)

    async def body(ws):
        hold = asyncio.Event()
        await ws[0].add("a", Model("a", gpu, 1000, hold=hold))  # loading: holds the load lock while its job runs
        nc.add_job("a", "j1")
        assert await until(lambda: "start a" in gpu.log)
        await ws[0].add("b", Model("b", gpu, 1000))  # its job waits for that lock
        nc.add_job("b", "j2")
        await settle()
        await asyncio.wait_for(ws[0].remove("b"), 2)
        hold.set()
        assert await until(done(nc, "j1")) and waiting(nc, "b") == ["j2"]
    run(monkeypatch, nc, body, ("m1", gpu, []))


def test_a_removed_model_says_no_more_heartbeat_and_can_come_back(monkeypatch):
    nc, gpu, said = FakeNC(), Gpu(12000), []

    async def publish(subject, data):
        if subject.endswith(".announce"):
            said.append(core.dec(data)["capability"])
    nc.publish = publish

    async def body(ws):
        await ws[0].remove("a")
        await ws[0].remove("a")  # not there: nothing to do
        said.clear()
        await settle()
        assert set(said) == {"b"}
        await ws[0].add("a", Model("a", gpu))
        with pytest.raises(ValueError):
            await ws[0].add("a", Model("a", gpu))
        assert await until(lambda: "a" in said)
    run(monkeypatch, nc, body, ("m1", gpu, [Model("a", gpu), Model("b", gpu)]), hb=0.02)


@pytest.mark.parametrize("walk", ["_announce", "_idle"])
def test_the_table_may_change_while_it_is_walked(monkeypatch, walk):
    nc, gpu, ws_ = FakeNC(), Gpu(12000), []

    class Slow(Model):
        async def state(self):
            if ws_ and "b" in ws_[0].ad:
                await ws_[0].remove("b")
                await ws_[0].add("d", Model("d", gpu, 100, loaded=True))
            return "ready"

    async def body(ws):
        ws_.extend(ws)
        await (ws[0]._announce((12288, 12000)) if walk == "_announce" else ws[0]._idle())
        assert sorted(ws[0].ad) == ["a", "c", "d"]
    run(monkeypatch, nc, body,
        ("m1", gpu, [Slow("a", gpu, 100, loaded=True), Model("b", gpu, 100), Model("c", gpu, 100)]))


# ---- models installed by the hub, on a real nats-server ----

class Installed:
    capability, actions, install_id = "tune", ["go"], INSTALL

    def __init__(self):
        self.ran = []

    async def state(self):
        return "ready"

    async def run(self, action, payload):
        self.ran.append(payload)
        return {}


class OldTune:
    capability, actions = "tune", ["go"]

    async def state(self):
        return "ready"

    async def run(self, action, payload):
        return {"old": True}


def real(tmp_path, body):
    need_nats()
    server = Nats(tmp_path / "js")
    server.start()

    async def nothing():
        return None

    async def go():
        nc = await nats.connect(server.url)
        w = worker.Worker(await nats.connect(server.url), "m1", [], hb=0.1, vram=nothing)
        await w.start()
        desk = line.Desk(nc)
        await desk.start()

        async def queued(key, **payload):
            jid, _ = await desk.put(key, "test", {"action": "go", "payload": payload})
            for _ in range(200):
                if "ok" in (out := await desk.job(jid)):
                    return out
                await asyncio.sleep(0.02)

        async def direct(name):
            try:
                return core.dec((await nc.request(core.run_subject(name), core.enc({"action": "go"}), timeout=1)).data)
            except nats.errors.NoRespondersError:
                return None
        try:
            await body(w, queued, direct)
        finally:
            await w.stop()
            await desk.stop()
            await nc.close()
    try:
        asyncio.run(go())
    finally:
        server.kill()


def test_an_installed_model_takes_the_place_of_the_old_adapter_of_its_name(tmp_path, capsys):
    async def body(w, queued, direct):
        await w.add("tune", OldTune())
        assert (await direct("tune"))["result"] == {"old": True}
        model = Installed()
        await w.add(INSTALL, model)
        assert list(w.ad) == [INSTALL] and await direct("tune") is None
        out = await queued(INSTALL, prompt="p")
        assert out["ok"] and model.ran == [{"prompt": "p"}]
        await w.remove(INSTALL)
        assert await queued(INSTALL) is None and len(model.ran) == 1
    real(tmp_path, body)
    assert "tune" in capsys.readouterr().out  # said once that the old one stopped


@pytest.mark.parametrize("field", ["audio_path", "images_obj", "videos_obj"])
def test_an_installed_model_takes_no_file_names_from_the_sender(tmp_path, field):
    async def body(w, queued, direct):
        model = Installed()
        await w.add(INSTALL, model)
        out = await queued(INSTALL, **{field: "C:/x"})
        assert not out["ok"] and field in out["error"] and not model.ran
    real(tmp_path, body)


@pytest.mark.parametrize("full", [True, False])
def test_the_next_model_may_load_once_one_has_all_its_memory(monkeypatch, full):
    """llama.cpp takes its memory while it loads: its long answers do not keep other models out."""
    nc, gpu = FakeNC(), Gpu(12000)

    class Says(Model):
        FULL = full

        async def run(self, action, payload):
            if full:
                self.on_loaded()
            return await super().run(action, payload)

    async def body(ws):
        hold = asyncio.Event()
        await ws[0].add("a", Says("a", gpu, 1000, hold=hold))
        await ws[0].add("b", Model("b", gpu, 1000))
        nc.add_job("a", "j1")
        assert await until(lambda: "start a" in gpu.log)
        nc.add_job("b", "j2")
        await settle()
        assert await until(done(nc, "j2"), 1) == full and not nc.result("j1")
        hold.set()
        assert await until(done(nc, "j1")) and await until(done(nc, "j2"))
        await settle()
        assert not ws[0].load.locked()
    run(monkeypatch, nc, body, ("m1", gpu, []))
