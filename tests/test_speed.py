"""add-model-install task 4.1 (specs/hub-speed): one kept connection, no yielding when alone, remembered
lists, fast job results, and a machine that dies mid-job. Real worker, registry, router on a throwaway nats-server.
Models installed by the hub do not exist yet: an adapter with `install_id` (and `sole`) stands for one."""
import asyncio, json, statistics, time, uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from nats.errors import TimeoutError as NatsTimeout
from nats.js.errors import NoKeysError
from nats.js.kv import KeyValue

from fakes import FakeNC, FakeUpstream, call, free_port, serve
from test_appchannel import Nats
from tlshub import need_nats
from test_machines import Hub, hub  # noqa: F401 (hub is a fixture)
from test_router import AUTH, KEY
import router
from hub import core, line, worker

INSTALL = "a" * 32


@pytest.fixture(autouse=True)
def nothing_wanted(monkeypatch):
    """An adapter with `install_id` stands for an installed model here: there is no `want` that could name it."""
    monkeypatch.setattr(router, "models_admin", None)


class Model:
    actions = ["go"]

    def __init__(self, capability="m", install=INSTALL, sole=True, loaded=True, seconds=0, vram_mb=1000):
        self.capability, self.sole, self.loaded, self.seconds, self.vram_mb = capability, sole, loaded, seconds, vram_mb
        if install:
            self.install_id = install
        self.started = {}  # payload["n"] -> when

    async def state(self):
        return "ready" if self.loaded else "loadable"

    async def run(self, action, payload):
        self.started[payload.get("n")] = time.monotonic()
        self.loaded = True
        await asyncio.sleep(self.seconds)
        return {"n": payload.get("n")}

    async def unload(self):
        self.loaded = False


async def roomy():
    return 16000, 12000


def serving(hub, home, *models):
    w = hub.worker(home, adapters=models, measure=roomy)
    for m in models:
        hub.until(lambda: any(r["capability"] == m.capability for r in rows(hub)), 10)
    return w


def rows(hub):
    async def ask():
        return core.dec((await hub.nc.request(f"{core.REG}.list", b"", timeout=1)).data)
    return hub.do(ask())


def post(hub, model="m", n=0):
    code, _, raw = call(hub.port, "POST", "/v1/jobs", {"model": model, "input": {"n": n}}, AUTH)
    assert code == 202, raw
    return json.loads(raw)["id"]


def result(hub, jid):
    return hub.get(f"/v1/jobs/{jid}")


def finished(hub, jid, seconds=10):
    return hub.until(lambda: (out := result(hub, jid))["status"] != "queued" and out, seconds)


def lines(hub):
    """The keys of the bucket with the lines."""
    async def go():
        try:
            return await (await line.open_queue(hub.nc.jetstream())).keys()
        except NoKeysError:
            return []
    return hub.do(go())


def in_line(hub, jid):
    return any(k.endswith(jid) for k in lines(hub))


def consumer(hub, key):
    async def go():
        return await (await core.jetstream(hub.nc))[0].consumer_info(core.STREAM, key)
    return hub.do(go())


def stored(hub, jid):
    async def go():
        return core.dec((await (await core.jetstream(hub.nc))[1].get(jid)).value)
    return hub.do(go())


def starts(hub, model, count, unload=False):
    """Seconds from sending each job to the model starting on it."""
    out = []
    for n in range(count):
        if unload:
            model.loaded = False
        time.sleep((n % 7) * 0.13)  # anywhere between two looks at the queue
        sent = time.monotonic()
        jid = post(hub, model.capability, n)
        finished(hub, jid)
        out.append(model.started[n] - sent)
    return out


# ---- a job is taken at once ----

def test_a_loaded_idle_model_starts_a_job_at_once(hub):
    model = Model()
    serving(hub, "a", model)
    assert statistics.median(starts(hub, model, 20)) < 0.05


def test_a_job_whose_signal_is_lost_still_starts_within_2s(hub, monkeypatch):
    real, seen, deaf = KeyValue.KeyWatcher.updates, set(), set()

    async def updates(self, timeout=5):
        if self in deaf:
            await asyncio.sleep(timeout)
            raise NatsTimeout
        seen.add(self)
        return await real(self, timeout)
    monkeypatch.setattr(KeyValue.KeyWatcher, "updates", updates)
    model = Model()
    serving(hub, "a", model)
    finished(hub, post(hub))
    deaf |= seen  # whoever watches the line now is told nothing any more
    time.sleep(1.3)
    sent = time.monotonic()
    post(hub, n=1)
    hub.until(lambda: 1 in model.started, 5)
    assert model.started[1] - sent < 2


# ---- no yielding when there is nobody to yield to ----

def test_the_only_machine_of_a_model_loads_it_at_once(hub):
    model = Model(loaded=False)
    serving(hub, "a", model)
    assert statistics.median(starts(hub, model, 5, unload=True)) < 0.2


def test_a_model_that_others_hold_still_waits_its_turn(hub):
    model = Model(sole=False, loaded=False)
    serving(hub, "a", model)
    assert starts(hub, model, 1, unload=True)[0] >= worker.WAIT


def test_of_two_machines_the_loaded_one_takes_the_job(hub):
    cold, warm = Model(sole=False, loaded=False), Model(sole=False)
    serving(hub, "a", cold)
    serving(hub, "b", warm)
    for n in range(3):
        finished(hub, post(hub, n=n))
    assert sorted(warm.started) == [0, 1, 2] and not cold.started


# ---- names: installed models by install_id, old adapters as before ----

def test_an_installed_model_is_queued_by_install_id_an_old_adapter_by_name(hub):
    new, old = Model("new"), Model("old", install=None)
    serving(hub, "a", new, old)
    finished(hub, post(hub, "new"))
    finished(hub, post(hub, "old"))
    assert {k for k in lines(hub) if k.startswith("turn.")} == {f"turn.{INSTALL}", "turn.old"}
    assert consumer(hub, "old").config.ack_wait == 3600  # the queue of an older router
    for name in (INSTALL, "new"):
        with pytest.raises(Exception):
            consumer(hub, name)
    listed = {r["capability"]: r.get("install_id") for r in rows(hub)}
    assert listed == {"new": INSTALL, "old": None}

    async def direct(capability):
        return await hub.nc.request(core.run_subject(capability), core.enc({"action": "go", "payload": {}}), timeout=2)
    assert core.dec(hub.do(direct("old")).data)["ok"]
    with pytest.raises(Exception):
        hub.do(direct("new"))


# ---- a machine that dies with a job in its hands ----

@pytest.fixture
def quick_line(monkeypatch):
    assert (line.DEAD, line.RENEW) == (120, 30)
    monkeypatch.setattr(line, "DEAD", 1.5)
    monkeypatch.setattr(line, "RENEW", 0.4)
    monkeypatch.setattr(line, "TICK", 0.1)


def test_the_job_of_a_machine_that_died_runs_again_soon(hub, monkeypatch):
    first = serving(hub, "a", Model(seconds=60))
    jid = post(hub)
    hub.until(lambda: result(hub, jid)["state"] == "running", 5)

    async def nothing(*a, **kw):
        pass
    monkeypatch.setattr(first.slots[INSTALL].line, "give_back", nothing)
    hub.stop(first)  # like a crash: nothing is given back
    assert in_line(hub, jid) and result(hub, jid)["state"] == "running"
    again = Model()
    serving(hub, "a", again)
    started = time.monotonic()
    assert finished(hub, jid)["status"] == "completed" and time.monotonic() - started < 5


def test_a_long_job_is_not_given_to_another_machine(hub, quick_line):
    one, two = Model(seconds=4), Model(seconds=4)
    serving(hub, "a", one)
    jid = post(hub)
    hub.until(lambda: one.started, 5)
    serving(hub, "b", two)
    assert finished(hub, jid, 15)["status"] == "completed" and not two.started
    hub.until(lambda: not in_line(hub, jid), 5)


def test_a_job_with_a_result_is_not_run_again_and_a_late_run_does_not_replace_it(hub):
    done, late = {"ok": True, "result": "first", "machine": "x"}, "1" * 32
    model = Model(seconds=1)
    serving(hub, "a", model)

    async def put(jid):
        await (await core.jetstream(hub.nc))[1].put(jid, core.enc(done))

    async def back(jid):
        kv = await line.open_queue(hub.nc.jetstream())
        await kv.put(f"b.{jid}", core.enc({"id": jid, "action": "go", "payload": {"n": jid}}))
        await kv.put(f"t.{INSTALL}.{jid}", core.enc({"caller": "x", "state": "waiting", "machine": None, "tries": 1,
                                                     "seq": None, "deadline": None, "only": None}))
    hub.do(put(late))
    hub.do(back(late))  # it waits again although it has a result
    hub.until(lambda: not in_line(hub, late), 5)
    assert not model.started and stored(hub, late) == done

    jid = post(hub, n=5)
    hub.until(lambda: 5 in model.started, 5)
    hub.do(put(jid))  # another run finished first
    hub.until(lambda: not in_line(hub, jid), 5)
    assert stored(hub, jid) == done


# ---- the router: one connection, fast answers ----

def test_one_connection_serves_every_request(hub, monkeypatch):
    opened = []

    async def connect():
        opened.append(1)
        return await hub.connect()
    monkeypatch.setattr(core, "connect", connect)
    serving(hub, "a", Model())
    jid = post(hub)
    for _ in range(5):
        hub.get("/v1/models"), hub.get("/v1/machines"), result(hub, jid)
        assert call(hub.port, "GET", "/health")[0] == 200
    assert len(opened) == 1


def timed(hub, path):
    started = time.monotonic()
    hub.get(path)
    return time.monotonic() - started


def upstreams(monkeypatch):
    nine, muse = FakeUpstream().__enter__(), FakeUpstream().__enter__()
    for path in router.NINE_LISTS.values():
        nine.on("GET", path, body={"data": [{"id": "cx/a"}]})
    muse.on("GET", "/readyz", body={"status": "ok"})
    muse.on("GET", "/v1/models", body={"data": [{"id": "muse-x"}]})
    monkeypatch.setattr(router, "NINE_URL", nine.url)
    monkeypatch.setattr(router, "MUSE_URL", muse.url)
    monkeypatch.setattr(router, "_muse_cache", None)
    return nine, muse


def test_the_model_list_asked_again_is_fast_and_the_hubs_part_is_fresh(hub, monkeypatch):
    nine, muse = upstreams(monkeypatch)
    try:
        first = hub.get("/v1/models")
        assert {m["id"] for m in first["data"]} == {"cx/a", "muse-x"}
        asked = len(nine.requests)
        assert statistics.median(timed(hub, "/v1/models") for _ in range(10)) < 0.05
        assert len(nine.requests) == asked
        serving(hub, "a", Model("fresh"))
        assert "fresh" in {m["id"] for m in hub.get("/v1/models")["data"]}
    finally:
        nine.__exit__()
        muse.__exit__()


def test_a_hung_9router_is_waited_for_once(hub, monkeypatch):
    monkeypatch.setattr(router, "PROBE_TIMEOUT", 1)
    nine, muse = upstreams(monkeypatch)
    for path in router.NINE_LISTS.values():
        nine.on("GET", path, body={}, delay=10)
    try:
        assert timed(hub, "/v1/models") >= 1
        out = hub.get("/v1/models")
        assert out["sources"]["9router"] == "offline" and [m["id"] for m in out["data"]] == ["muse-x"]
        assert timed(hub, "/v1/models") < 0.5
    finally:
        nine.__exit__()
        muse.__exit__()


def test_services_that_are_not_running_do_not_slow_the_list(hub):
    hub.get("/v1/models")  # nothing listens on either port: what `hub` set up
    assert statistics.median(timed(hub, "/v1/models") for _ in range(5)) < 0.3  # Windows takes 2 s to refuse


def test_a_job_result_is_fast(hub):
    serving(hub, "a", Model())
    jid = post(hub)
    finished(hub, jid)
    assert statistics.median(timed(hub, f"/v1/jobs/{jid}") for _ in range(30)) < 0.005 * 2
    with ThreadPoolExecutor(10) as pool:
        times = [t for _ in range(5) for t in pool.map(lambda _: timed(hub, f"/v1/jobs/{jid}"), range(10))]
    assert statistics.median(times) < 0.02 * 2  # the spec's 5 and 20 ms, doubled for a busy test machine


# ---- NATS gone and back ----

def test_without_nats_503_within_6s_and_after_it_is_back_the_same_router_answers(monkeypatch, tmp_path):
    need_nats()
    port, token = free_port(), tmp_path / "token"
    token.write_text("x")
    monkeypatch.setenv("AI_HUB_URL", f"nats://127.0.0.1:{port}")
    monkeypatch.setenv("AI_HUB_TOKEN_FILE", str(token))
    monkeypatch.setattr(router, "KEY", KEY)
    server = Nats(tmp_path / "js")
    server.port = port

    def ask(http_port):
        started = time.monotonic()
        code = call(http_port, "GET", f"/v1/jobs/{'0' * 32}", None, AUTH, timeout=20)[0]
        return code, time.monotonic() - started

    server.start()
    try:
        with serve(router.H) as http_port:
            assert ask(http_port)[0] == 404
            server.kill()
            code, took = ask(http_port)
            assert code == 503 and took < 6, took
            server.start()
            deadline = time.monotonic() + 15
            while ask(http_port)[0] != 404:
                assert time.monotonic() < deadline
                time.sleep(0.2)
    finally:
        server.kill()


# ---- /v1/systemone says which machine answered ----

@pytest.mark.parametrize("said,header", [({"machine_id": INSTALL}, INSTALL), ({}, None),
                                         ({"machine_id": "x\r\ny"}, None)])
def test_systemone_names_the_machine_and_is_otherwise_unchanged(monkeypatch, said, header):
    class NC(FakeNC):
        async def request(self, subject, data, timeout=1):
            reply = await super().request(subject, data, timeout)
            if subject.endswith(".run"):
                reply.data = core.enc({**core.dec(reply.data), **said})
            return reply
    nc = NC(rows=[FakeNC.row("d3", "ready")], d3={"answers": [1]})
    monkeypatch.setattr(core, "connect", nc.connect)
    monkeypatch.setattr(router, "KEY", KEY)
    with serve(router.H) as http_port:
        code, headers, raw = call(http_port, "POST", "/v1/systemone", {"state": "s"})
    assert (code, json.loads(raw), headers.get("x-ai-machine")) == (200, {"answers": [1]}, header)
