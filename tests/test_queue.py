"""add-model-install tasks 4.6 and 4.7 (specs/hub-queue): one fair line for every call, in the real worker, registry and
router on a throwaway nats-server. The rules of the line itself are tested in test_line.py."""
import asyncio, contextlib, json, statistics, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest
from nats.js.errors import KeyNotFoundError, NoKeysError

from fakes import FakeNC, call, serve
from test_appchannel import PREAMBLE
from test_machines import Hub, hub, nothing  # noqa: F401 (hub is a fixture)
from test_router import AUTH
import router
from adapters import d3
from hub import cli, core, line, worker

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def nothing_wanted(monkeypatch):
    """An adapter with `install_id` stands for an installed model here: there is no `want` that could name it."""
    monkeypatch.setattr(router, "models_admin", None)


class Model:
    """Runs one job after the other. hold: a job does not end while this is True."""
    actions = ["go"]

    def __init__(self, capability="m", loaded=True, **about):
        self.capability, self.loaded, self.hold, self.fails = capability, loaded, False, False
        self.ran, self.ended, self.log, self.offline = [], [], [], False
        self.__dict__.update(about)

    async def state(self):
        return "offline" if self.offline else "ready" if self.loaded else "loadable"

    async def run(self, action, payload):
        if action == "health":
            return {"status": "ready"}
        self.ran.append(payload.get("n"))
        self.log.append(f"{self.capability} {payload.get('n')}")
        if self.fails:
            raise RuntimeError("does not start")
        self.loaded = True
        while self.hold:
            await asyncio.sleep(0.005)
        self.ended.append(payload.get("n"))
        return {"n": payload.get("n"), "text": payload.get("text")}

    async def unload(self):
        self.log.append(f"unload {self.capability}")
        self.loaded = False


async def roomy():
    return 16000, 12000


def rows(hub):
    async def ask():
        return core.dec((await hub.nc.request(f"{core.REG}.list", b"", timeout=1)).data)
    return hub.do(ask())


def serving(hub, *models, home="a", measure=nothing):
    w = hub.worker(home, adapters=models, measure=measure)
    hub.until(lambda: {m.capability for m in models} <= {r["capability"] for r in rows(hub)})
    return w


def send(hub, n=0, client=None, model="m", **more):
    """POST /v1/jobs -> (status, headers, answer)"""
    headers = {**AUTH, **({"X-AI-Client": client} if client else {})}
    code, head, raw = call(hub.port, "POST", "/v1/jobs", {"model": model, "input": {"n": n}, **more}, headers)
    return code, head, json.loads(raw)


def post(hub, *a, **kw):
    code, _, out = send(hub, *a, **kw)
    assert code == 202, out
    return out


def delete(hub, jid):
    code, _, raw = call(hub.port, "DELETE", f"/v1/jobs/{jid}", None, AUTH)
    return code, json.loads(raw)


def ended(hub, jid, seconds=15):
    return hub.until(lambda: (out := hub.get(f"/v1/jobs/{jid}"))["status"] != "queued" and out, seconds)


def running(hub, jid):
    hub.until(lambda: hub.get(f"/v1/jobs/{jid}").get("state") == "running")


def direct(hub, capability="m", action="go", timeout=5, **req):
    async def go():
        return core.dec((await hub.nc.request(core.run_subject(capability), core.enc(
            {"action": action, "payload": {"n": "direct"}, **req}), timeout=timeout)).data)
    return hub.do(go())


def tickets(hub):
    async def go():
        kv = await line.open_queue(hub.nc.jetstream())
        out = []
        with contextlib.suppress(NoKeysError):
            for key in await kv.keys():
                with contextlib.suppress(KeyNotFoundError):  # gone since
                    out += [core.dec((await kv.get(key)).value)] if key.startswith("t.") else []
        return out
    return hub.do(go())


# ---- one line for jobs and direct calls ----

def test_a_direct_call_waits_behind_a_job_that_was_there_first(hub):
    """Two programs, one through /v1/jobs and one through /v1/systemone."""
    model = Model("d3", actions=["health", "systemone"], hold=True)
    serving(hub, model)
    running(hub, post(hub, 1, "A", "d3", action="systemone")["id"])
    post(hub, 2, "A", "d3", action="systemone")
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(call, hub.port, "POST", "/v1/systemone", {"n": 3}, {"X-AI-Client": "B"})
        hub.until(lambda: len(tickets(hub)) == 3)
        assert sorted((t["caller"], t["state"]) for t in tickets(hub)) == [
            ("A", "running"), ("A", "waiting"), ("B", "waiting")]
        model.hold = False
        code, _, raw = answer.result(10)
    assert code == 200 and json.loads(raw)["n"] == 3
    assert model.ran == [1, 2, 3]


def test_a_direct_call_to_an_idle_model_starts_at_once(hub):
    """Its ticket is written by the worker itself: the loop must be told, not find it at the next look."""
    serving(hub, Model())
    took = []
    for _ in range(7):
        started = time.monotonic()
        assert direct(hub)["ok"]
        took.append(time.monotonic() - started)
    assert statistics.median(took) < worker.WAIT / 4, took


def test_health_does_not_wait_for_the_running_job(hub):
    model = Model(hold=True)
    serving(hub, model)
    running(hub, post(hub, 1)["id"])
    assert direct(hub, action="health", timeout=1)["result"] == {"status": "ready"}
    model.hold = False


def test_a_program_that_sends_one_job_does_not_wait_for_the_ten_of_another(hub):
    model = Model(hold=True)
    serving(hub, model)
    running(hub, post(hub, 0, "A")["id"])
    for n in range(1, 10):
        post(hub, n, "A")
    b = post(hub, "b", "B")
    model.hold = False
    ended(hub, b["id"])
    assert b["ahead"] <= 2 and model.ran.index("b") <= 2 and model.ran[0] == 0


def test_a_full_line_refuses_its_own_program_only(hub):
    model = Model(hold=True)
    serving(hub, model)
    running(hub, post(hub, 0, "A")["id"])
    for n in range(10):
        post(hub, n, "A")
    code, headers, out = send(hub, 11, "A")
    assert code == 429 and int(headers["retry-after"]) > 0 and out["error"]["reason"] == "caller_full"
    assert send(hub, 1, "B")[0] == 202
    model.hold = False


def test_direct_calls_count_and_are_refused_with_429(hub, monkeypatch):
    monkeypatch.setattr(line, "PER_CALLER", 1)
    model = Model("d3", actions=["systemone"], hold=True)
    serving(hub, model)
    running(hub, post(hub, 0, "A", "d3")["id"])
    post(hub, 1, "A", "d3")
    code, headers, raw = call(hub.port, "POST", "/v1/systemone", {"n": 2}, {"X-AI-Client": "A"})
    assert code == 429 and int(headers["retry-after"]) > 0 and isinstance(json.loads(raw)["error"], str)
    model.hold = False


@pytest.mark.parametrize("name", ["a b", "(old-queue)", "x" * 65, "ä"])
def test_a_client_name_that_is_not_one_is_not_used(hub, name):
    serving(hub, model := Model(hold=True))
    jid = post(hub, 0, name.encode().decode("latin-1"))["id"]
    running(hub, jid)
    assert [t["caller"] for t in tickets(hub)] == ["127.0.0.1"]
    model.hold = False


@pytest.mark.parametrize("said", [None, 5, "(old queue)", {"a": 1}])
def test_the_worker_does_not_trust_the_callers_name_either(hub, said):
    serving(hub, model := Model(hold=True))
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(direct, hub, caller=said, seconds="soon")
        assert hub.until(lambda: tickets(hub))[0]["caller"] == "unknown"
        model.hold = False
        assert answer.result(10)["ok"]


# ---- how long it takes ----

def test_the_third_job_says_what_is_before_it(hub):
    model = Model(hold=True)
    serving(hub, model)
    running(hub, (first := post(hub, 1))["id"])
    second, third = post(hub, 2), post(hub, 3)
    assert (first["ahead"], second["ahead"]) == (0, 1)
    want = {"id": third["id"], "status": "queued", "state": "waiting", "ahead": 2, "wait_seconds": None}
    assert third == want and hub.get(f"/v1/jobs/{third['id']}") == want
    now = hub.get(f"/v1/jobs/{first['id']}")
    assert (now["status"], now["state"], now["ahead"]) == ("queued", "running", 0)
    model.hold = False


def test_wait_seconds_is_the_middle_of_the_last_runs(hub):
    model = Model()
    w = serving(hub, model)
    ended(hub, post(hub, 0)["id"])
    slot, = w.slots.values()
    hub.until(lambda: slot.runs)  # the run is noted just after its result is out
    slot.runs.clear()
    slot.runs.extend([1, 4, 100])
    hub.until(lambda: rows(hub)[0].get("run_seconds") == 4)
    assert rows(hub)[0]["queue"] == 2 and slot.runs.maxlen == 20
    model.hold = True
    running(hub, post(hub, 1)["id"])
    post(hub, 2)
    third = post(hub, 3)
    assert third["wait_seconds"] == 8 and hub.get(f"/v1/jobs/{third['id']}")["wait_seconds"] == 8
    model.hold = False


def test_nothing_before_it_is_no_wait_also_when_asked_again(hub):
    serving(hub, model := Model())
    ended(hub, post(hub, 0)["id"])
    hub.until(lambda: "run_seconds" in rows(hub)[0])
    model.hold = True
    out = post(hub, 1)
    running(hub, out["id"])
    assert out["wait_seconds"] == 0 and hub.get(f"/v1/jobs/{out['id']}")["wait_seconds"] == 0
    model.hold = False


# ---- a worker takes only what it can run ----

def test_a_job_there_is_no_room_for_stays_in_the_line(hub, monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.1)
    free = [600]

    async def measure():
        return 16000, free[0]
    serving(hub, model := Model(loaded=False, vram_mb=1000), measure=measure)
    jid = post(hub, 1)["id"]
    time.sleep(1.2)
    ticket, = tickets(hub)
    assert (ticket["state"], ticket["tries"]) == ("waiting", 0) and not model.ran
    free[0] = 5000
    assert ended(hub, jid)["status"] == "completed"


def test_a_worker_with_two_places_runs_two_jobs_at_once(hub):
    model = Model(hold=True)

    async def go():
        w = worker.Worker(await hub.connect(), "two", [model], concurrency=2, hb=0.1, vram=nothing)
        await w.start()
        return w
    hub.workers.append(hub.do(go()))
    hub.until(lambda: rows(hub))
    jobs = [post(hub, n)["id"] for n in range(3)]
    hub.until(lambda: len(model.ran) == 2)
    time.sleep(0.3)
    assert sorted(model.ran) == [0, 1] and hub.get(f"/v1/jobs/{jobs[2]}")["ahead"] == 2
    model.hold = False
    assert all(ended(hub, j)["status"] == "completed" for j in jobs) and sorted(model.ran) == [0, 1, 2]


# ---- the router keeps one desk per connection ----

def test_a_new_connection_gets_one_new_desk_however_many_ask(monkeypatch):
    made, stopped = [], []

    class Desk:
        def __init__(self, nc):
            made.append(self)

        async def start(self):
            await asyncio.sleep(0.01)

        async def stop(self):
            await asyncio.sleep(0.01)
            stopped.append(self)
    monkeypatch.setattr(line, "Desk", Desk)

    async def go():
        link = router.d3_gateway.Link()
        for nc in ("one", "two"):
            assert len(set(await asyncio.gather(*(link.desk(nc) for _ in range(5))))) == 1
        return await link.desk("two")
    assert asyncio.run(go()) is made[1] and len(made) == 2 and stopped == made[:1]


def test_a_desk_that_could_not_start_is_tried_again(monkeypatch):
    class Desk:
        fails = [OSError("no hub")]

        def __init__(self, nc):
            pass

        async def start(self):
            if self.fails:
                raise self.fails.pop()

        async def stop(self):
            pass
    monkeypatch.setattr(line, "Desk", Desk)

    async def go():
        link = router.d3_gateway.Link()
        with pytest.raises(OSError):
            await link.desk("nc")
        assert await link.desk("nc")
    asyncio.run(go())


# ---- GET /v1/queue ----

def test_the_queue_shows_every_job_and_call_in_the_order_they_will_run(hub, monkeypatch):
    monkeypatch.setattr(line, "TICK", 0.1)
    monkeypatch.setattr(line, "RENEW", 0.3)
    one, two = Model(hold=True), Model("other", hold=True, install_id="a" * 32)
    w = serving(hub, one, two)
    assert hub.get("/v1/queue") == {"data": []}
    first = post(hub, "secret-1", "A")["id"]
    running(hub, first)
    second, third = post(hub, "secret-2", "A")["id"], post(hub, "secret-3", "A")["id"]
    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(direct, hub, caller="B", timeout=30)
        hub.until(lambda: len(tickets(hub)) == 4)
        installed = post(hub, "secret-4", "C", "other")["id"]
        running(hub, installed)
        began = time.monotonic()
        time.sleep(1.5)  # long enough to be renewed: that is no new start
        code, _, raw = call(hub.port, "GET", "/v1/queue", None, AUTH)
        data = json.loads(raw)["data"]
        assert code == 200 and b"secret" not in raw and b"payload" not in raw
        assert all(set(d) == {"id", "model", "machine", "caller", "state", "ahead", "wait_seconds", "seconds",
                              "cancellable"} for d in data)
        call_id, = {d["id"] for d in data} - {first, second, third, installed}
        assert [(d["id"], d["model"], d["caller"], d["state"], d["ahead"], d["cancellable"]) for d in data] == [
            (first, "m", "A", "running", 0, False), (installed, "other", "C", "running", 0, False),
            (second, "m", "A", "waiting", 1, True), (call_id, "m", "B", "waiting", 2, False),
            (third, "m", "A", "waiting", 3, True)]
        assert [d["machine"] for d in data] == [w.machine, w.machine, None, w.machine, None]
        assert all(1.4 <= d["seconds"] < time.monotonic() - began + 5 for d in data)
        assert {d["wait_seconds"] for d in data} == {None}
        assert [d["ahead"] for d in data if d["id"] == third] == [hub.get(f"/v1/jobs/{third}")["ahead"]]
        one.hold = two.hold = False
        answer.result(20)
    hub.until(lambda: hub.get("/v1/queue") == {"data": []})


def test_the_queue_needs_the_key(hub):
    assert call(hub.port, "GET", "/v1/queue")[0] == 401


def test_the_memory_a_model_declares_reaches_the_model_list(hub):
    serving(hub, Model(vram_mb=1234), Model("plain"))
    said = {m["id"]: m["machines"][0]["vram_mb"] for m in hub.get("/v1/models")["data"]}
    assert said == {"m": 1234, "plain": None}


# ---- cancel and deadline ----

def test_cancel(hub):
    model = Model(hold=True)
    serving(hub, model)
    first, second = post(hub, 1)["id"], post(hub, 2)["id"]
    running(hub, first)
    code, out = delete(hub, second)
    assert code == 200 and (out["id"], out["status"], out["reason"]) == (second, "failed", "cancelled")
    assert hub.get(f"/v1/jobs/{second}")["reason"] == "cancelled"
    code, out = delete(hub, first)
    assert code == 409 and out["error"]["reason"] == "already_running"
    model.hold = False
    assert ended(hub, first)["status"] == "completed"
    ended(hub, post(hub, 3)["id"])
    assert model.ran == [1, 3]
    for jid in (first, second):
        code, out = delete(hub, jid)
        assert code == 409 and out["error"]["reason"] == "already_done"
    assert delete(hub, "0" * 32)[0] == 404


def test_a_job_that_did_not_start_in_time_never_runs(hub):
    model = Model(hold=True)
    serving(hub, model)
    first = post(hub, 1)["id"]
    running(hub, first)
    late = post(hub, 2, deadline_seconds=1)["id"]
    out = ended(hub, late)
    assert out["status"] == "failed" and out["reason"] == "expired"
    model.hold = False
    ended(hub, first)
    time.sleep(0.3)
    assert model.ran == [1]


@pytest.mark.parametrize("seconds", [0, 86401, -1, "60", True, 1.5, [1]])
def test_a_deadline_that_is_not_one_is_refused(hub, seconds):
    serving(hub, model := Model())
    code, _, out = send(hub, deadline_seconds=seconds)
    assert code == 422 and "deadline_seconds" in out["error"]["message"] and not model.ran


def test_a_direct_call_nobody_waits_for_any_more_never_runs(hub):
    model = Model(hold=True)
    serving(hub, model)
    first = post(hub, 1)["id"]
    running(hub, first)
    assert direct(hub, seconds=0.5)["reason"] == "expired"
    assert len(tickets(hub)) == 1
    model.hold = False
    ended(hub, first)
    time.sleep(0.3)
    assert model.ran == [1]


def test_nothing_of_a_long_text_is_cut(hub):
    serving(hub, Model())
    text = "đoạn văn " * 15_000
    code, _, out = send(hub, input={"text": text})
    assert code == 202 and ended(hub, out["id"])["result"]["text"] == text


# ---- D3 that does not answer in time ----

def test_the_next_job_starts_only_when_d3_is_done_with_the_late_one(hub, monkeypatch):
    begun, over = [], []

    class Late(BaseHTTPRequestHandler):
        def _answer(self, out):
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._answer({"status": "ready"})

        def do_POST(self):
            n = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["n"]
            begun.append((n, time.monotonic()))
            time.sleep(2 if n == 1 else 0)
            over.append((n, time.monotonic()))
            self._answer({"n": n})

        def log_message(self, *a):
            pass
    monkeypatch.setattr(d3, "D3_REQ_TIMEOUT", 0.5)
    monkeypatch.setattr(d3, "_key", lambda: "k")
    with serve(Late) as port:
        monkeypatch.setattr(d3, "BASE", f"http://127.0.0.1:{port}")
        serving(hub, d3.Adapter())
        sent = time.monotonic()
        first = post(hub, 1, model="d3", action="systemone")["id"]
        second = post(hub, 2, model="d3", action="systemone")["id"]
        out = ended(hub, first)
        assert out["status"] == "failed" and "TimeoutError" in out["error"] and time.monotonic() - sent < 1.8
        assert rows(hub)[0]["state"] == "busy" and hub.get(f"/v1/jobs/{second}")["state"] == "waiting"
        assert ended(hub, second)["status"] == "completed"
    assert [n for n, _ in begun] == [1, 2] and begun[1][1] >= over[0][1]


def test_a_place_is_held_for_a_late_answer_an_hour_at_most(hub, monkeypatch):
    assert worker.HOUR == 3600
    monkeypatch.setattr(worker, "HOUR", 0.3)

    class Never(Model):
        async def run(self, action, payload):
            self.late = asyncio.get_running_loop().create_future() if payload["n"] == 1 else None
            return await super().run(action, payload)
    serving(hub, model := Never())
    post(hub, 1)
    ended(hub, post(hub, 2)["id"])
    assert model.ran == [1, 2]


# ---- a model that needs the whole card ----

def card(**about):
    """One log for both, so that the order between them shows."""
    music = Model("music", vram_mb=1000, hold=True)
    big = Model("big", loaded=False, whole_card=True, log=music.log, **about)
    return music, big


def test_a_whole_card_model_loads_after_the_running_job_and_before_the_waiting_ones(hub, monkeypatch):
    monkeypatch.setattr(worker, "WAIT", 0.2)
    music, big = card()
    serving(hub, music, big, measure=roomy)
    jobs = [post(hub, n, model="music")["id"] for n in range(6)]
    running(hub, jobs[0])
    wanted = post(hub, "x", model="big")["id"]
    time.sleep(1.5)  # it asks for the card
    assert not big.ran and music.ran == [0]
    music.hold = False
    assert ended(hub, wanted)["status"] == "completed"
    assert music.log[:3] == ["music 0", "unload music", "big x"]
    assert all(ended(hub, j)["status"] == "completed" for j in jobs) and music.ran == list(range(6))


def test_a_loaded_whole_card_model_runs_at_once(hub):
    music, big = card()
    big.loaded = True
    serving(hub, music, big, measure=roomy)
    running(hub, post(hub, 0, model="music")["id"])
    assert ended(hub, post(hub, "x", model="big")["id"])["status"] == "completed" and music.ended == []
    music.hold = False


@pytest.mark.parametrize("why", ["it does not start", "it is offline", "its job is cancelled"])
def test_a_whole_card_model_that_does_not_get_in_lets_the_others_go_on(hub, monkeypatch, why):
    monkeypatch.setattr(worker, "WAIT", 0.1)
    music, big = card(fails=why == "it does not start")
    serving(hub, music, big, measure=roomy)
    running(hub, post(hub, 0, model="music")["id"])
    wanted = [post(hub, n, model="big")["id"] for n in range(5 if big.fails else 1)]
    big.offline = why == "it is offline"
    second = post(hub, 1, model="music")["id"]
    time.sleep(0.8)
    if why == "its job is cancelled":
        assert delete(hub, wanted[0])[0] == 200
        time.sleep(0.8)
        other = Model("other", vram_mb=1000)
        hub.do(hub.workers[0].add("other", other))
        hub.until(lambda: any(r["capability"] == "other" for r in rows(hub)))
        assert ended(hub, post(hub, 1, model="other")["id"])["status"] == "completed"  # music still runs its job
    music.hold = False
    assert ended(hub, second)["status"] == "completed"
    if big.fails:  # between two tries, not after all of them
        assert len(big.ran) < 5


# ---- a machine that dies, and one that stops ----

CHILD = PREAMBLE + """
from hub import core, line
from hub.worker import Worker
import nats
line.TICK, line.RENEW = 0.1, 0.3

class Adapter:
    capability, actions = "m", ["go"]
    async def state(self):
        return "ready"
    async def run(self, action, payload):
        await asyncio.sleep(3600)

async def main():
    w = Worker(await nats.connect(sys.argv[1]), "child", [Adapter()], hb=0.1)
    await w.start()
    await asyncio.Event().wait()
asyncio.run(main())
"""


def test_the_job_of_a_killed_worker_is_done_by_another_machine(hub, monkeypatch):
    for name, value in (("TICK", 0.1), ("RENEW", 0.3), ("DEAD", 1.5)):
        monkeypatch.setattr(line, name, value)
    child = subprocess.Popen([sys.executable, "-B", "-c", CHILD, hub.url], cwd=ROOT)
    try:
        hub.until(lambda: rows(hub), 20)
        jid = post(hub, 7)["id"]
        running(hub, jid)
        model = Model()
        serving(hub, model)
        time.sleep(2.5)  # longer than DEAD: the one that runs it says so
        assert not model.ran
        child.kill()
        killed = time.monotonic()
        out = ended(hub, jid)
        assert out["status"] == "completed" and out["result"]["n"] == 7 and model.ran == [7]
        assert time.monotonic() - killed < 5
    finally:
        child.kill()
        child.wait()


def test_a_worker_that_stops_ends_its_job_and_leaves_the_rest(hub):
    first, second = Model(hold=True), Model()
    w = serving(hub, first)
    one, two = post(hub, 1)["id"], post(hub, 2)["id"]
    running(hub, one)
    with ThreadPoolExecutor(2) as pool:
        told = pool.submit(direct, hub, seconds=60)
        hub.until(lambda: len(tickets(hub)) == 3)
        drained = asyncio.run_coroutine_threadsafe(w.drain(10), hub.loop)
        assert told.result(5)["reason"] == "stopping"
        first.hold = False
        assert drained.result(10)
    hub.stop(w)
    assert ended(hub, one)["status"] == "completed" and first.ran == [1]
    serving(hub, second, home="b")
    assert ended(hub, two)["status"] == "completed" and second.ran == [2]


def test_a_job_cut_off_by_a_stop_is_done_by_another_machine_at_once(hub):
    w = serving(hub, Model(hold=True))
    jid = post(hub, 1)["id"]
    running(hub, jid)
    hub.stop(w)
    assert hub.get(f"/v1/jobs/{jid}")["state"] == "waiting"
    serving(hub, model := Model(), home="b")
    assert ended(hub, jid)["status"] == "completed" and model.ran == [1]


def test_a_removed_model_leaves_its_jobs_in_the_line(hub):
    model = Model(hold=True)
    w = serving(hub, model)
    one, two = post(hub, 1)["id"], post(hub, 2)["id"]
    running(hub, one)
    gone = asyncio.run_coroutine_threadsafe(w.remove("m"), hub.loop)
    time.sleep(0.2)
    assert not gone.done()
    model.hold = False
    gone.result(10)
    assert hub.get(f"/v1/jobs/{one}")["status"] == "completed" and model.ran == [1] and not model.loaded
    assert hub.get(f"/v1/jobs/{two}")["state"] == "waiting"


# ---- machines with the old code ----

def old_worker(hub, name="m"):
    """What a worker did before there was a line: its own words in the heartbeat, and ai.job.<name>. -> jobs it ran"""
    ran = []

    async def go():
        js, kv = await core.jetstream(hub.nc)
        sub = await js.pull_subscribe(core.job_subject(name), durable=name)

        async def beat():
            while True:
                await hub.nc.publish(f"{core.REG}.announce", core.enc(
                    {"machine": "OLD", "capability": name, "state": "ready", "actions": ["go"], "ts": time.time()}))
                await asyncio.sleep(0.1)

        async def pull():
            while True:
                try:
                    m, = await sub.fetch(1, timeout=1)
                except Exception:
                    continue
                job = core.dec(m.data)
                ran.append(job["payload"]["n"])
                await asyncio.sleep(0.05)
                await kv.put(job["id"], core.enc({"ok": True, "result": {}, "machine": "OLD"}))
                await m.ack()
        return [asyncio.ensure_future(beat()), asyncio.ensure_future(pull())]
    return ran, hub.do(go())


def test_an_old_and_a_new_machine_share_the_old_queue(hub):
    ran, tasks = old_worker(hub)
    model = Model()
    serving(hub, model)
    hub.until(lambda: len(rows(hub)) == 2)
    try:
        jobs = [post(hub, n) for n in range(8)]
        assert all((j["state"], j["ahead"], j["wait_seconds"]) == (None, None, None) for j in jobs)
        assert not tickets(hub)
        assert all(ended(hub, j["id"])["status"] == "completed" for j in jobs)
        assert sorted(ran + model.ran) == list(range(8)) and ran  # none lost, none twice
        hub.loop.call_soon_threadsafe(tasks[1].cancel)  # it only talks now
        time.sleep(1.2)
        took = []
        for n in range(8, 28):  # the new one serves that queue alone, and as fast as its own
            time.sleep((n % 7) * 0.05)
            sent = time.monotonic()
            ended(hub, post(hub, n)["id"])
            took.append(time.monotonic() - sent)
        assert model.ran[-20:] == list(range(8, 28)) and statistics.median(took) < 0.2, took
        code, _, out = send(hub, deadline_seconds=60)
        assert code == 409 and out["error"]["reason"] == "not_supported"
    finally:
        for t in tasks:
            hub.loop.call_soon_threadsafe(t.cancel)


def test_a_job_of_the_old_queue_cannot_be_cancelled(hub):
    ran, tasks = old_worker(hub)
    hub.until(lambda: rows(hub))
    hub.loop.call_soon_threadsafe(tasks[1].cancel)  # it only talks now
    time.sleep(1.2)
    try:
        jid = post(hub, 1)["id"]
        assert hub.get(f"/v1/jobs/{jid}") == {"id": jid, "status": "queued", "state": None, "ahead": None,
                                              "wait_seconds": None}
        code, out = delete(hub, jid)
        assert code == 409 and out["error"]["reason"] == "not_supported"
    finally:
        hub.loop.call_soon_threadsafe(tasks[0].cancel)


# ---- who asks: python -m hub run ----

@pytest.mark.parametrize("env,host,want", [("tool-1", "PC", "tool-1"), (None, "PC-A", "PC-A"),
                                           ("not a name", "PC", "not-a-name"), (None, "MÁY 1", "M-Y-1")])
def test_the_command_line_says_who_asks_and_how_long_it_waits(monkeypatch, env, host, want):
    monkeypatch.delenv("AI_HUB_CLIENT", raising=False)
    if env:
        monkeypatch.setenv("AI_HUB_CLIENT", env)
    monkeypatch.setattr(cli.socket, "gethostname", lambda: host)
    sent = []

    class NC(FakeNC):
        async def request(self, subject, data, timeout=1):
            sent.append(core.dec(data))
            return await super().request(subject, data, timeout)
    asyncio.run(cli.run(NC(d3={"a": 1}), "m", "go", {"x": 1}, False, 7))
    assert sent == [{"action": "go", "payload": {"x": 1}, "caller": want, "seconds": 7}]


# ---- specs/hub-speed ----

def test_a_loaded_idle_model_starts_a_job_in_under_50_ms(hub):
    class Timed(Model):
        async def run(self, action, payload):
            started[payload["n"]] = time.monotonic()
            return {}
    started, took = {}, []
    serving(hub, Timed())
    for n in range(50):
        time.sleep((n % 7) * 0.05)  # anywhere between two looks at the line
        sent = time.monotonic()
        jid = post(hub, n)["id"]
        ended(hub, jid)
        took.append(started[n] - sent)
    print(f"put to start: median {statistics.median(took) * 1000:.1f} ms, max {max(took) * 1000:.1f} ms")
    assert statistics.median(took) < 0.05
