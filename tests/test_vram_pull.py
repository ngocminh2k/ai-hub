"""worker-vram: a worker takes a job only when its GPU has room. Fake adapters on a fake GPU."""
import asyncio, socket, uuid

import nats
import pytest

from fakes import FakeNC
from tlshub import nats_server, need_nats
from hub import core, worker
from hub.worker import Worker


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.02, raising=False)


class Gpu:
    def __init__(self, free, total=12288, log=None):
        self.free, self.total, self.log = free, total, [] if log is None else log

    async def measure(self):
        self.log.append("measure")
        return None if self.free is None else (self.total, self.free)


class Model:
    """Adapter whose model takes `need` MB of the fake GPU while loaded. hold: the job waits for this event."""
    actions = ["go"]

    def __init__(self, cap, gpu, need=None, loaded=False, hold=None):
        self.capability, self.gpu, self.need, self.loaded, self.hold = cap, gpu, need, loaded, hold
        self.unloads, self.ran, self.seconds = 0, 0, 0.02
        if need is not None:
            self.vram_mb = need

    async def state(self):
        return "ready" if self.loaded else "loadable"

    async def run(self, action, payload):
        if not self.loaded:
            self.loaded = True
            if self.gpu.free is not None:
                self.gpu.free -= self.need or 0
        self.gpu.log.append(f"start {self.capability}")
        if self.hold:
            await self.hold.wait()
        await asyncio.sleep(self.seconds)
        self.gpu.log.append(f"end {self.capability}")
        self.ran += 1
        return {}

    async def unload(self):
        self.gpu.log.append(f"unload {self.capability}")
        self.unloads, self.loaded = self.unloads + 1, False
        self.gpu.free += self.need


async def until(cond, seconds=5):
    for _ in range(int(seconds / 0.01)):
        if cond():
            return True
        await asyncio.sleep(0.01)
    return False


def run(monkeypatch, nc, body, *machines, hb=60):
    """machines: (name, gpu, [adapters]); body(workers) runs while they pull."""
    nc.install(monkeypatch)

    async def go():
        ws = [Worker(nc, name, ads, hb=hb, vram=gpu.measure) for name, gpu, ads in machines]
        for w in ws:
            await w.start()
        try:
            await body(ws)
        finally:
            for w in ws:
                await w.stop()
    asyncio.run(go())


def done(nc, *ids):
    return lambda: all(nc.result(i) for i in ids)


def waiting(nc, cap):
    return [j["id"] for j in nc.jobs(cap)]


async def settle():
    await asyncio.sleep(0.3)  # many polls at WAIT=0.02


# ---- take a job only with enough VRAM ----

@pytest.mark.parametrize("free", [10045, 9100])  # 9100 = 8600 + the 500 MB margin
def test_job_is_taken_when_there_is_room(monkeypatch, free):
    nc, gpu = FakeNC(), Gpu(free)
    nc.add_job("moss", "j1")

    async def body(ws):
        assert await until(done(nc, "j1")) and nc.result("j1")["ok"]
    run(monkeypatch, nc, body, ("m1", gpu, [Model("moss", gpu, 8600)]))


@pytest.mark.parametrize("free", [6000, 9099])
def test_job_stays_queued_without_room(monkeypatch, free):
    nc, gpu = FakeNC(), Gpu(free)
    moss = Model("moss", gpu, 8600)
    nc.add_job("moss", "j1")

    async def body(ws):
        await settle()
        assert waiting(nc, "moss") == ["j1"] and not moss.ran and not nc.acked
    run(monkeypatch, nc, body, ("m1", gpu, [moss]))


def test_waiting_job_runs_once_vram_is_free(monkeypatch):
    nc, gpu = FakeNC(), Gpu(6000)
    nc.add_job("moss", "j1")

    async def body(ws):
        await settle()
        assert not nc.result("j1")
        gpu.free = 10045
        assert await until(done(nc, "j1")) and nc.acked == ["j1"]
    run(monkeypatch, nc, body, ("m1", gpu, [Model("moss", gpu, 8600)]))


def test_the_machine_with_room_takes_all_the_jobs(monkeypatch):
    nc, full, free = FakeNC(), Gpu(6000), Gpu(10045)
    ids = [f"j{i}" for i in range(10)]
    for i in ids:
        nc.add_job("moss", i)

    async def body(ws):
        assert await until(done(nc, *ids))
        assert {nc.result(i)["machine"] for i in ids} == {"m2"}
    run(monkeypatch, nc, body, ("m1", full, [Model("moss", full, 8600)]), ("m2", free, [Model("moss", free, 8600)]))


def test_loaded_model_runs_whatever_is_free(monkeypatch):
    nc, gpu = FakeNC(), Gpu(100)
    nc.add_job("moss", "j1")

    async def body(ws):
        assert await until(done(nc, "j1"))
    run(monkeypatch, nc, body, ("m1", gpu, [Model("moss", gpu, 8600, loaded=True)]))


@pytest.mark.parametrize("need, free", [(None, 100), (8600, None)], ids=["no figure", "cannot measure"])
def test_no_figure_or_no_measurement_does_not_block(monkeypatch, need, free):
    nc, gpu = FakeNC(), Gpu(free)
    nc.add_job("moss", "j1")

    async def body(ws):
        assert await until(done(nc, "j1"))
    run(monkeypatch, nc, body, ("m1", gpu, [Model("moss", gpu, need)]))


def test_vram_figure_of_none_means_no_figure(monkeypatch):
    nc, gpu = FakeNC(), Gpu(100)
    moss = Model("moss", gpu)
    moss.vram_mb = None  # what an adapter without a measured figure declares (_template.py)
    nc.add_job("moss", "j1")

    async def body(ws):
        assert await until(done(nc, "j1"))
    run(monkeypatch, nc, body, ("m1", gpu, [moss]))


@pytest.mark.parametrize("free, runs", [(10045, True), (6000, False)])
def test_redelivered_job_is_taken_when_there_is_room_and_unloads_nothing(monkeypatch, free, runs):
    """A job whose worker died is no longer num_pending, only num_ack_pending."""
    nc, gpu = FakeNC(), Gpu(free)
    other = Model("other", gpu, 3000, loaded=True)
    nc.redelivery["moss"] = 1
    nc.add_job("moss", "j1")

    async def body(ws):
        assert await until(done(nc, "j1"), 0.5 if not runs else 5) == runs
        assert not other.unloads
    run(monkeypatch, nc, body, ("m1", gpu, [Model("moss", gpu, 8600), other]))


def test_nvidia_smi_is_not_asked_without_a_waiting_job(monkeypatch):
    nc, gpu = FakeNC(), Gpu(100)

    async def body(ws):
        await settle()
        assert gpu.log.count("measure") <= 1  # the one heartbeat
    run(monkeypatch, nc, body, ("m1", gpu, [Model("moss", gpu, 8600)]))


# ---- unload an idle model to make room ----

@pytest.mark.parametrize("first, second", [("a", "b"), ("b", "a")])
def test_only_the_model_idle_longest_is_unloaded(monkeypatch, first, second):
    nc, gpu = FakeNC(), Gpu(12288)
    models = {c: Model(c, gpu, 3000) for c in "ab"}
    big = Model("moss", gpu, 8000)

    async def body(ws):
        for c in (first, second):
            nc.add_job(c, c)
            assert await until(done(nc, c))
        nc.add_job("moss", "j1")  # 6288 free, 8500 wanted: one unload of 3000 is enough
        assert await until(done(nc, "j1")) and nc.result("j1")["ok"]
        assert (models[first].unloads, models[second].unloads) == (1, 0) and models[second].loaded
    run(monkeypatch, nc, body, ("m1", gpu, [models["a"], models["b"], big]))


def test_as_many_idle_models_as_needed_are_unloaded(monkeypatch):
    nc, gpu = FakeNC(), Gpu(1000)
    a, b = Model("a", gpu, 4000, loaded=True), Model("b", gpu, 4000, loaded=True)
    nc.add_job("moss", "j1")

    async def body(ws):
        assert await until(done(nc, "j1"))
        assert (a.unloads, b.unloads) == (1, 1) and gpu.log.count("measure") >= 3  # measured after each
    run(monkeypatch, nc, body, ("m1", gpu, [a, b, Model("moss", gpu, 8000)]))


def test_model_that_is_loading_for_its_job_is_not_unloaded(monkeypatch):
    nc, gpu, hold = FakeNC(), Gpu(10000), asyncio.Event()
    loading, moss = Model("a", gpu, 6000, hold=hold), Model("moss", gpu, 8000)
    nc.add_job("a", "ja")

    async def body(ws):
        assert await until(lambda: "start a" in gpu.log)
        nc.add_job("moss", "j1")
        await settle()
        assert not loading.unloads and waiting(nc, "moss") == ["j1"]
        hold.set()
        assert await until(done(nc, "ja", "j1")) and loading.unloads == 1
    run(monkeypatch, nc, body, ("m1", gpu, [loading, moss]))


def test_loaded_model_that_is_running_a_job_is_not_unloaded(monkeypatch):
    nc, gpu, hold = FakeNC(), Gpu(4000), asyncio.Event()
    busy, moss = Model("a", gpu, 6000, loaded=True, hold=hold), Model("moss", gpu, 8000)
    nc.add_job("a", "ja")

    async def body(ws):
        assert await until(lambda: "start a" in gpu.log)
        nc.add_job("moss", "j1")
        await settle()
        assert not busy.unloads and waiting(nc, "moss") == ["j1"]
        hold.set()
        assert await until(done(nc, "ja", "j1")) and busy.unloads == 1
    run(monkeypatch, nc, body, ("m1", gpu, [busy, moss]))


def test_model_about_to_take_its_job_is_not_unloaded(monkeypatch):
    """Unloading between "it is loaded" and the fetch would load it again unchecked."""
    nc, gpu, fetched = FakeNC(), Gpu(4000), asyncio.Event()
    a, moss = Model("a", gpu, 6000, loaded=True), Model("moss", gpu, 8000)
    nc.hold_fetch[core.job_subject("a")] = fetched
    nc.add_job("a", "ja")

    async def body(ws):
        await settle()
        nc.add_job("moss", "j1")
        await settle()
        assert not a.unloads
        fetched.set()
        assert await until(done(nc, "ja", "j1"))
        assert gpu.log.index("end a") < gpu.log.index("unload a")
    run(monkeypatch, nc, body, ("m1", gpu, [a, moss]))


def test_nothing_is_unloaded_when_no_job_is_waiting(monkeypatch):
    nc, gpu = FakeNC(), Gpu(4000)
    a = Model("a", gpu, 6000, loaded=True)

    async def body(ws):
        await settle()
        assert not a.unloads
    run(monkeypatch, nc, body, ("m1", gpu, [a, Model("moss", gpu, 8000)]))


def test_nothing_is_unloaded_when_even_all_of_it_is_not_enough(monkeypatch):
    nc, gpu = FakeNC(), Gpu(1000)
    a, unknown = Model("a", gpu, 2000, loaded=True), Model("u", gpu, loaded=True)  # u: frees an unknown amount
    nc.add_job("moss", "j1")

    async def body(ws):
        await settle()
        assert not a.unloads and not unknown.unloads and waiting(nc, "moss") == ["j1"]
    run(monkeypatch, nc, body, ("m1", gpu, [a, unknown, Model("moss", gpu, 8600)]))


def test_a_failing_unload_does_not_stop_the_queue(monkeypatch):
    nc, gpu = FakeNC(), Gpu(4000)

    class Stuck(Model):
        async def unload(self):
            self.unloads += 1
            raise OSError("cannot kill")
    a = Stuck("a", gpu, 6000, loaded=True)
    nc.add_job("moss", "j1")

    async def body(ws):
        await settle()
        assert a.unloads and waiting(nc, "moss") == ["j1"]
        gpu.free = 9000
        assert await until(done(nc, "j1"))
    run(monkeypatch, nc, body, ("m1", gpu, [a, Model("moss", gpu, 8000)]))


# ---- load one model at a time ----

def test_second_model_loads_only_after_the_first_job_and_a_new_measurement(monkeypatch):
    nc, gpu = FakeNC(), Gpu(20000)
    nc.add_job("a", "ja")
    nc.add_job("b", "jb")

    async def body(ws):
        assert await until(done(nc, "ja", "jb"))
        jobs = [e for e in gpu.log if e != "measure"]
        first, second = jobs[0].split()[1], jobs[2].split()[1]
        assert jobs == [f"start {first}", f"end {first}", f"start {second}", f"end {second}"] and first != second
        assert "measure" in gpu.log[gpu.log.index(f"end {first}"):gpu.log.index(f"start {second}")]
    run(monkeypatch, nc, body, ("m1", gpu, [Model("a", gpu, 3000), Model("b", gpu, 3000)]))


@pytest.mark.parametrize("need, loaded", [(3000, True), (None, False)], ids=["loaded", "no figure"])
def test_loaded_or_undeclared_model_does_not_wait(monkeypatch, need, loaded):
    nc, gpu, hold = FakeNC(), Gpu(20000), asyncio.Event()
    nc.add_job("slow", "js")

    async def body(ws):
        assert await until(lambda: "start slow" in gpu.log)
        nc.add_job("b", "jb")
        assert await until(done(nc, "jb")) and not nc.result("js")
        hold.set()
        assert await until(done(nc, "js"))
    run(monkeypatch, nc, body, ("m1", gpu, [Model("slow", gpu, 3000, hold=hold), Model("b", gpu, need, loaded)]))


# ---- the emptier machine gets the job ----

@pytest.mark.parametrize("emptier_first", [False, True])
def test_the_emptier_machine_takes_the_job(monkeypatch, emptier_first):
    monkeypatch.setattr(worker, "WAIT", 0.1)  # well above the 15 ms timer steps of Windows
    nc, full, free = FakeNC(), Gpu(3000, 10000), Gpu(8500, 10000)  # 70 % and 15 % in use
    other, a1, a2 = Model("other", full, 2000, loaded=True), Model("a", full, 1000), Model("a", free, 1000)
    machines = [("m1", full, [a1, other]), ("m2", free, [a2])]
    nc.add_job("a", "j1")

    async def body(ws):
        assert await until(done(nc, "j1")) and nc.result("j1")["machine"] == "m2"
        await asyncio.sleep(0.6)  # past the fuller machine's wait
        assert not a1.loaded and not a1.ran and not other.unloads
    run(monkeypatch, nc, body, *(machines[::-1] if emptier_first else machines))


def test_the_loaded_machine_keeps_jobs_sent_back_to_back(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.2)
    # "empty" is 15 % in use, as a desktop is: at 0 % only timer jitter separates its 1 WAIT from a loaded one's poll
    nc, full, empty = FakeNC(), Gpu(600, 10000), Gpu(8500, 10000)
    a1, a2 = Model("a", full, 1000, loaded=True), Model("a", empty, 1000)
    a1.seconds = 0  # so short that no poll falls into the job: only the wait itself is tested

    async def body(ws):
        await asyncio.sleep(0.5)  # both are polling
        for j in range(8):
            nc.add_job("a", f"j{j}")
            assert await until(done(nc, f"j{j}")) and nc.result(f"j{j}")["machine"] == "m1"
        assert not a2.loaded
    run(monkeypatch, nc, body, ("m2", empty, [a2]), ("m1", full, [a1]))


def test_a_backlog_is_worked_off_by_both_machines(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.1)
    nc, full, empty = FakeNC(), Gpu(600, 10000), Gpu(8500, 10000)
    a1, a2 = Model("a", full, 1000, loaded=True), Model("a", empty, 1000)
    a1.seconds = a2.seconds = 0.1
    ids = [f"j{i}" for i in range(30)]
    for i in ids:
        nc.add_job("a", i)

    async def body(ws):
        assert await until(done(nc, *ids))
        assert {nc.result(i)["machine"] for i in ids} == {"m1", "m2"}
    run(monkeypatch, nc, body, ("m1", full, [a1]), ("m2", empty, [a2]))


def test_even_an_empty_gpu_waits_one_WAIT_before_loading(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.3)
    nc, gpu = FakeNC(), Gpu(10000, 10000)
    nc.add_job("a", "j1")

    async def body(ws):
        loop = asyncio.get_running_loop()
        t = loop.time()
        assert await until(lambda: "start a" in gpu.log)
        assert loop.time() - t >= 0.27  # a loaded machine polls every WAIT and must be first
    run(monkeypatch, nc, body, ("m1", gpu, [Model("a", gpu, 1000)]))


def test_a_job_running_elsewhere_gets_a_short_fetch(monkeypatch):
    """A long open pull would take the next new job without the wait."""
    nc, gpu = FakeNC(), Gpu(8500, 10000)
    nc.unacked["a"] = 1

    async def body(ws):
        await settle()
        assert nc.fetches and all(t <= 0.1 for _, t in nc.fetches)
    run(monkeypatch, nc, body, ("m1", gpu, [Model("a", gpu, 1000)]))


def test_nothing_is_unloaded_for_a_model_loaded_during_the_wait(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.2)
    nc, gpu = FakeNC(), Gpu(600)
    a, other = Model("a", gpu, 1000), Model("other", gpu, 3000, loaded=True)
    nc.add_job("a", "j1")

    async def body(ws):
        await asyncio.sleep(0.05)
        a.loaded = True  # by a direct request
        assert await until(done(nc, "j1")) and not other.unloads
    run(monkeypatch, nc, body, ("m1", gpu, [a, other]))


def test_the_other_machine_takes_the_job_the_emptier_one_cannot(monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.1)
    nc, full, free, hold = FakeNC(), Gpu(3000, 10000), Gpu(8500, 10000), asyncio.Event()
    nc.add_job("slow", "js")  # holds the load lock of the emptier machine

    async def body(ws):
        assert await until(lambda: "start slow" in free.log)
        loop = asyncio.get_running_loop()
        t = loop.time()
        nc.add_job("a", "j1")
        assert await until(done(nc, "j1")) and nc.result("j1")["machine"] == "m1"
        assert loop.time() - t < 5 * 0.1 + 0.3
        hold.set()
        assert await until(done(nc, "js"))
    run(monkeypatch, nc, body, ("m2", free, [Model("slow", free, 1000, hold=hold), Model("a", free, 1000)]),
        ("m1", full, [Model("a", full, 1000)]))


# ---- idle models give way when the GPU is nearly full ----

def test_idle_models_give_way_when_the_gpu_is_nearly_full(monkeypatch):
    nc, gpu, hold, fetched = FakeNC(), Gpu(20000), asyncio.Event(), asyncio.Event()
    a, b = Model("a", gpu, 1000, loaded=True), Model("b", gpu, 1000, loaded=True)
    busy, soon = Model("busy", gpu, 1000, loaded=True, hold=hold), Model("soon", gpu, 1000, loaded=True)
    plain = Model("plain", gpu, loaded=True)  # declares nothing
    nc.hold_fetch[core.job_subject("soon")] = fetched  # about to take its job
    nc.add_job("busy", "jbusy")
    nc.add_job("soon", "jsoon")

    async def body(ws):
        assert await until(lambda: "start busy" in gpu.log)
        ws[0].used.update(a=2.0, b=1.0)
        gpu.free = 400 - 2000  # still under the margin after both unloads
        assert await until(lambda: a.unloads and b.unloads, 2 * 0.2 + 0.1)
        assert gpu.log.index("unload b") < gpu.log.index("unload a")  # longest idle first
        await asyncio.sleep(0.5)  # more beats
        assert not (busy.unloads or soon.unloads or plain.unloads)
        hold.set()
        fetched.set()
        assert await until(done(nc, "jbusy", "jsoon")) and nc.result("jbusy")["ok"] and nc.result("jsoon")["ok"]
    run(monkeypatch, nc, body, ("m1", gpu, [a, b, busy, soon, plain]), hb=0.2)


@pytest.mark.parametrize("free", [500, None], ids=["at the margin", "cannot measure"])
def test_idle_models_stay(monkeypatch, free):
    nc, gpu = FakeNC(), Gpu(free)
    a = Model("a", gpu, 1000, loaded=True)

    async def body(ws):
        await settle()
        assert gpu.log.count("measure") > 2 and not a.unloads
    run(monkeypatch, nc, body, ("m1", gpu, [a]), hb=0.05)


def test_a_broken_model_does_not_stop_giving_way_or_the_heartbeats(monkeypatch):
    nc, gpu, beats = FakeNC(), Gpu(100), []

    class NoState(Model):
        async def state(self):
            raise OSError("no state")

    class Stuck(Model):
        async def unload(self):
            self.unloads += 1
            raise OSError("cannot kill")

    async def publish(subject, data):
        beats.append(core.dec(data)["capability"])
    nc.publish = publish
    bad, stuck = NoState("bad", gpu, 1000, loaded=True), Stuck("stuck", gpu, 1000, loaded=True)
    good = Model("good", gpu, 100, loaded=True)

    async def body(ws):
        assert await until(lambda: stuck.unloads >= 2 and beats.count("good") >= 3 and beats.count("stuck") >= 3)
        assert good.unloads == 1
    run(monkeypatch, nc, body, ("m1", gpu, [bad, stuck, good]), hb=0.05)


def test_a_hanging_unload_does_not_stop_the_heartbeats(monkeypatch):
    nc, gpu, beats = FakeNC(), Gpu(100), []

    class Hangs(Model):
        async def unload(self):
            self.unloads += 1
            await asyncio.Event().wait()

    async def publish(subject, data):
        beats.append(core.dec(data)["capability"])
    nc.publish = publish
    hangs, good = Hangs("hangs", gpu, 1000, loaded=True), Model("good", gpu, loaded=True)

    async def body(ws):
        assert await until(lambda: beats.count("hangs") >= 5 and beats.count("good") >= 5, 2)
        assert hangs.unloads == 1  # one give-way at a time
    run(monkeypatch, nc, body, ("m1", gpu, [hangs, good]), hb=0.05)


# ---- against a real JetStream (num_pending, redelivery and two consumers of one queue) ----

def test_two_workers_on_a_real_hub():
    cap = f"vram-{uuid.uuid4().hex[:8]}"
    full, free = Gpu(6000), Gpu(10045)

    async def go():
        try:
            nc = await asyncio.wait_for(core.connect(), 5)
        except Exception:
            pytest.skip("NATS server unreachable")
        js, kv = await core.jetstream(nc)
        ws = [Worker(await core.connect(), name, [Model(cap, gpu, 8600)], hb=60, reg=f"ai.test.{cap}", vram=gpu.measure)
              for name, gpu in (("m1", full), ("m2", free))]
        try:
            for w in ws:
                await w.start()
            ids = [uuid.uuid4().hex for _ in range(10)]
            for i in ids:
                await js.publish(core.job_subject(cap), core.enc({"id": i, "action": "go", "payload": {}}))
            got = {}
            for _ in range(600):
                for i in ids:
                    if i not in got:
                        try:
                            got[i] = core.dec((await kv.get(i)).value)["machine"]
                        except Exception:
                            pass
                if len(got) == 10:
                    break
                await asyncio.sleep(0.05)
            assert len(got) == 10 and set(got.values()) == {"m2"}
        finally:
            for w in ws:
                await w.stop()
            await js.delete_consumer(core.STREAM, cap)
            await nc.close()
    asyncio.run(go())


def test_back_to_back_jobs_on_a_private_nats_server(monkeypatch, tmp_path):
    need_nats()
    monkeypatch.setattr(worker, "WAIT", 1.5)  # the head start of the loaded machine: a shared CI runner is slow
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    conf = tmp_path / "nats.conf"
    conf.write_text(f'listen: 127.0.0.1:{port}\njetstream {{ store_dir: "{tmp_path.as_posix()}/js" }}\n')
    full, empty = Gpu(600, 10000), Gpu(8500, 10000)
    a1, a2 = Model("a", full, 1000, loaded=True), Model("a", empty, 1000)
    a1.seconds = 0

    async def go():
        nc = await nats.connect(f"nats://127.0.0.1:{port}")
        js, kv = await core.jetstream(nc)
        ws = [Worker(await nats.connect(f"nats://127.0.0.1:{port}"), name, [a], hb=60, vram=gpu.measure)
              for name, gpu, a in (("m2", empty, a2), ("m1", full, a1))]
        try:
            for w in ws:
                await w.start()
            await asyncio.sleep(0.5)
            got = []
            for i in range(8):
                await js.publish(core.job_subject("a"), core.enc({"id": f"j{i}", "action": "go", "payload": {}}))
                for _ in range(500):
                    try:
                        got.append(core.dec((await kv.get(f"j{i}")).value)["machine"])
                        break
                    except Exception:
                        await asyncio.sleep(0.01)
            assert got == ["m1"] * 8
        finally:
            for w in ws:
                await w.stop()
            await nc.close()
    with nats_server(conf, "127.0.0.1", port):
        asyncio.run(go())
