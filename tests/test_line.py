"""The line of jobs of one model: whose turn it is, two machines at one ticket, cancelling, dead machines, a hub that
goes away. The rule is tested alone; the rest against a throwaway nats-server on 127.0.0.1."""
import asyncio, contextlib, itertools, shutil, socket, subprocess, time, uuid

import nats
import pytest

from fakes import free_port
from tlshub import need_nats
from hub import core, line
from hub.core import HubError
from hub.line import OLD, Desk, Line, Ticket, ahead, first


# ---- the rule ----
def ticket(seq, caller, **kw):
    return Ticket("m", f"j{seq}", seq, caller, seq=seq, **kw)


def order(waiting, last=(), old=0, arrive=lambda n: []):
    """Run the line empty, one start at a time -> the callers in the order they ran. arrive(n): who comes then."""
    waiting, last, clock, ran = list(waiting), dict(last), itertools.count(1000), []
    while (t := first(waiting, last, old)) and len(ran) < 50:
        if t is OLD:
            old -= 1
        else:
            waiting.remove(t)
        who = OLD if t is OLD else t.caller
        last[who] = next(clock)
        ran.append(who)
        waiting += [ticket(next(clock), c) for c in arrive(len(ran))]
    return ran


def test_a_caller_with_many_jobs_lets_another_in_after_one_more():
    nine = [ticket(n, "A") for n in range(2, 11)]  # the first of ten is running: it started at 11
    assert order([*nine, ticket(12, "B")], {"A": 11})[:2] == ["A", "B"]
    assert order([*nine, ticket(12, "B")])[:3] == ["A", "B", "A"]  # nobody has started yet


def test_newcomers_do_not_push_a_waiting_caller_back():
    """One more program after every start, for ever: whoever came after A's last start runs after A's next one."""
    ran = order([ticket(n, "A") for n in range(1, 5)], arrive=lambda n: [n - 1])  # its name: the start it came after
    at = [n for n, who in enumerate(ran) if who == "A"]
    assert len(at) == 4 and all(who < a for a, b in zip(at, at[1:]) for who in ran[a + 1:b])


def test_jobs_of_one_caller_run_in_the_order_they_came():
    waiting = [ticket(5, "A"), ticket(3, "A"), ticket(4, "A")]
    assert first(waiting, {"A": 90}).seq == 3


def test_the_old_queue_is_one_more_caller():
    waiting = [ticket(n, "A") for n in range(1, 4)]
    assert order(waiting, old=3) == [OLD, "A", OLD, "A", OLD, "A"]
    assert first([], {}, 0) is None and first([], {}, 2) is OLD
    assert first([ticket(7, "B")], {OLD: 7}, 1).caller == "B"  # it came before the old queue's last start


def test_ahead_plays_the_rule_and_counts_what_runs():
    running = ticket(1, "A", state="running", machine="x")
    second, third = ticket(2, "A"), ticket(3, "B")
    assert ahead([running, second, third], {"A": 4}, "j3") == 1  # B is before the next one of A
    assert ahead([running, second, third], {"A": 4}, "j2") == 2
    assert ahead([running, second], {}, "j1") == 0
    assert ahead([running, second], {}, "j2", old=2) == 2  # one job of the old queue, then this one


# ---- on a hub ----
class Hub:
    def __init__(self, tmp):
        self.dir, self.port, self.proc, self.open = tmp, free_port(), None, []

    def start(self):
        self.proc = subprocess.Popen(["nats-server", "-js", "-a", "127.0.0.1", "-p", str(self.port),
                                      "-sd", str(self.dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(200):
            with contextlib.suppress(OSError):
                return socket.create_connection(("127.0.0.1", self.port), 0.2).close()
            time.sleep(0.05)
        raise AssertionError("nats-server did not start")

    def kill(self):
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc = None

    def forget(self):
        """Killed, and what it had stored is gone."""
        self.kill()
        shutil.rmtree(self.dir)

    async def nc(self):
        async def quiet(e):
            pass
        nc = await nats.connect(f"nats://127.0.0.1:{self.port}", max_reconnect_attempts=-1, reconnect_time_wait=0.1,
                                connect_timeout=3, error_cb=quiet)
        self.open.append(nc.close)
        return nc

    async def desk(self):
        return await self._started(Desk(await self.nc()))

    async def line(self, key, machine="pc1"):
        return await self._started(Line(await self.nc(), key, machine))

    async def _started(self, one):
        await one.start()
        self.open.append(one.stop)
        return one

    def play(self, test):
        """Run `test(self, key)`, with a model of its own."""
        async def go():
            try:
                await asyncio.wait_for(test(self, f"m-{uuid.uuid4().hex[:8]}"), 60)
            finally:
                for close in reversed(self.open):
                    with contextlib.suppress(Exception):
                        await close()
                self.open = []
        asyncio.run(go())


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    need_nats()
    h = Hub(tmp_path_factory.mktemp("js"))
    h.start()
    yield h
    h.kill()


@pytest.fixture
def own(tmp_path):
    """A hub that the test may switch off."""
    need_nats()
    h = Hub(tmp_path / "js")
    h.start()
    yield h
    h.kill()


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for name, seconds in {"TICK": 0.05, "RENEW": 0.2, "DEAD": 1.0, "SETTLE": 0.1}.items():
        monkeypatch.setattr(line, name, seconds)


async def until(what, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        out = what()
        if out := await out if asyncio.iscoroutine(out) else out:
            return out
        await asyncio.sleep(0.02)
    raise AssertionError("it never happened")


async def take(w, old=0):
    """What a worker does until it has a job -> (ticket, job)."""
    async def one():
        t = await w.pick(old)
        if t and t is not OLD and (job := await w.claim(t)):
            return t, job
    return await until(one)


def answer(text):
    return {"ok": True, "result": text}


async def fields(desk, key, jid):
    """The ticket as it is stored, or None."""
    return await desk._read(key, jid)


def test_several_processes_create_the_stores_at_once(own):
    async def t(hub, key):
        ncs = [await hub.nc() for _ in range(10)]
        await asyncio.gather(*(line.open_queue(nc.jetstream()) for nc in ncs))
        info = await ncs[0].jetstream().stream_info("KV_AIQUEUE")
        assert info.config.max_age == 86400
    own.play(t)


def test_a_job_from_put_to_result(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, n = await desk.put(key, "A", {"action": "run", "payload": {"text": "x"}}, model="name")
        assert n == 0
        assert await desk.job(jid) == {"status": "queued", "line": key, "model": "name", "state": "waiting", "ahead": 0}
        got, job = await take(w)
        assert job == {"id": jid, "action": "run", "payload": {"text": "x"}}
        out = await desk.job(jid)
        assert (out["state"], out["ahead"]) == ("running", 0)
        await w.finish(got, answer("y"))
        assert await desk.job(jid) == answer("y")
        assert await fields(desk, key, jid) is None and await w.pick() is None
        with pytest.raises(Exception):
            await desk.kv.get(f"b.{jid}")
        assert await desk.job("0" * 32) is None
    shared.play(t)


def test_the_third_job_has_two_ahead(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        await desk.put(key, "A", {})
        await take(w)
        assert (await desk.put(key, "A", {}))[1] == 1
        assert (await desk.put(key, "A", {}))[1] == 2
    shared.play(t)


def test_a_full_line_of_one_caller_leaves_room_for_others(shared, monkeypatch):
    async def t(hub, key):
        desk = await hub.desk()
        got = await asyncio.gather(*(desk.put(key, "A", {}) for _ in range(13)), return_exceptions=True)
        assert [e.reason for e in got if isinstance(e, Exception)] == ["caller_full"] * 3
        await desk.put(key, "B", {})
        monkeypatch.setattr(line, "PER_MODEL", 11)
        with pytest.raises(HubError) as e:
            await desk.put(key, "C", {})
        assert e.value.reason == "line_full"
        await desk.put(key + "x", "A", {})  # another model
    shared.play(t)


@pytest.mark.parametrize("caller", ["fe80::1%3", "a b/*.>", "Đ", "", "."])
def test_any_text_can_be_a_caller(shared, caller):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        await desk.put(key, caller, {})
        got, _ = await take(w)
        assert got.caller == caller and caller in (await w._turn(key))[0]
    shared.play(t)


def test_two_machines_never_run_the_same_job(shared):
    async def t(hub, key):
        desk = await hub.desk()
        machines = [await hub.line(key, f"pc{n}") for n in range(3)]
        ids = [(await desk.put(key, f"c{n % 4}", {}))[0] for n in range(32)]
        ran = []

        async def work(w):
            while len(ran) < len(ids):
                w.changed.clear()
                if (got := await w.pick()) and (job := await w.claim(got)):
                    ran.append(job["id"])
                    await w.finish(got, answer(w.machine))
                elif not got:
                    await asyncio.sleep(0.01)
        await asyncio.gather(*map(work, machines))
        assert sorted(ran) == sorted(ids)
    shared.play(t)


def test_cancel_and_claim_at_the_same_moment_one_of_them_wins(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        won = {"cancel": 0, "claim": 0}
        for n in range(40):
            jid, _ = await desk.put(key, "A", {})
            got = await until(w.pick)

            async def claim():
                if n % 5 == 4:  # one that is surely late, as every fifth cancel is
                    await cancelling
                for _ in range(n % 5):  # a cancel looks twice before it deletes: some round trips later
                    await w.nc.flush()
                return await w.claim(got)

            async def cancel():
                if n % 5 == 0:
                    await claiming
                return await desk.cancel(jid)
            claiming, cancelling = asyncio.ensure_future(claim()), asyncio.ensure_future(cancel())
            cancelled, job = await asyncio.gather(cancelling, claiming, return_exceptions=True)
            if job:
                assert cancelled.reason == "already_running"
                await w.finish(got, answer("ran"))
                assert await desk.job(jid) == answer("ran")
            else:
                assert cancelled is None and (await desk.job(jid))["reason"] == "cancelled"
            won["claim" if job else "cancel"] += 1
        assert all(won.values()), won
    shared.play(t)


def test_what_cannot_be_cancelled(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(w)

        async def why(jid):
            with pytest.raises(HubError) as e:
                await desk.cancel(jid)
            return e.value.reason
        assert await why(jid) == "already_running"
        await w.finish(got, answer("y"))
        assert await why(jid) == "already_done" and await why("0" * 32) == "no_such_job"
        old = uuid.uuid4().hex
        await desk.results.put(old, core.enc({"status": "queued"}))  # as the router marks a job of the old queue
        assert await why(old) == "not_supported"
        assert await desk.job(old) == {"status": "queued", "state": None, "ahead": None}
    shared.play(t)


def test_a_job_that_waited_too_long_is_dropped_but_not_one_that_had_started(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        started, _ = await desk.put(key, "A", {}, seconds=0.5)
        got, _ = await take(w)
        late, _ = await desk.put(key, "A", {}, seconds=0.3)
        out = await until(lambda: _ok(desk, late))
        assert out["ok"] is False and out["reason"] == "expired"
        await asyncio.sleep(0.4)
        await w.give_back(got)  # its machine stops: it did start in time
        await asyncio.sleep(0.3)
        again, job = await take(w)
        assert job["id"] == started
    shared.play(t)


async def _ok(desk, jid):
    out = await desk.job(jid)
    return out if out and "ok" in out else None


class Crash(Exception):
    """The process ended here."""


@pytest.mark.parametrize("before", ["b.", "t."])
def test_a_router_that_ends_while_it_makes_a_job(shared, monkeypatch, before):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        made = []
        put, create = desk.kv.put, desk.kv.create

        def crash(write):
            async def go(name, value):
                made.append(name)
                if name.startswith(before):
                    raise Crash
                return await write(name, value)
            return go
        desk.kv.put, desk.kv.create = crash(put), crash(create)
        with pytest.raises(Crash):
            await desk.put(key, "A", {})
        desk.kv.put, desk.kv.create = put, create
        assert (await desk.job(made[0][2:]))["reason"] == "lost"  # its marker was written first
        assert await w.pick() is None
        assert (await desk.put(key, "A", {}))[1] == 0
    shared.play(t)


def test_a_cancel_that_ends_half_way_never_runs(shared, monkeypatch):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})

        async def crash(*a):
            raise Crash
        with monkeypatch.context() as m:
            m.setattr(desk, "_store", crash)
            with pytest.raises(Crash):
                await desk.cancel(jid)
        assert (await desk.job(jid))["reason"] == "lost" and await w.pick() is None
    shared.play(t)


def test_a_result_that_is_stored_while_the_ticket_is_asked_for_is_not_lost(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(w)
        read = desk._read

        async def slow(*a):
            await w.finish(got, answer("y"))  # after the first look at the result
            desk._read = read
            return await read(*a)
        desk._read = slow
        assert await desk.job(jid) == answer("y")
    shared.play(t)


def test_a_job_asked_for_while_it_is_being_cancelled_is_not_lost(shared):
    async def t(hub, key):
        desk = await hub.desk()
        jid, _ = await desk.put(key, "A", {})
        store = desk._store

        async def slow(*a):
            await asyncio.sleep(0.05)  # its ticket is deleted, its result not yet there
            return await store(*a)
        desk._store = slow
        cancel = asyncio.create_task(desk.cancel(jid))
        await until(lambda: jid not in desk.tickets)
        assert (await desk.job(jid))["reason"] == "cancelled"
        await cancel
    shared.play(t)


def test_a_dead_machines_job_is_redone_in_its_old_place(shared):
    async def t(hub, key):
        desk = await hub.desk()
        dead, w = await hub.line(key, "pc1"), await hub.line(key, "pc2")
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(dead)
        later, _ = await desk.put(key, "A", {})
        await dead.stop()
        t0 = time.monotonic()
        back = await until(lambda: _state(desk, key, jid, "waiting"))
        assert 0.5 < time.monotonic() - t0 < 5
        assert (back.seq, back.tries, back.machine) == (got.seq, 1, None)
        assert [(await take(w))[1]["id"] for _ in range(2)] == [jid, later]
        assert (await fields(desk, key, jid)).tries == 2
    shared.play(t)


async def _state(desk, key, jid, state):
    t = await fields(desk, key, jid)
    return t if t and t.state == state else None


def test_a_job_that_kills_its_machine_three_times_fails_and_the_next_one_runs(shared):
    async def t(hub, key):
        desk = await hub.desk()
        jid, _ = await desk.put(key, "A", {})
        after, _ = await desk.put(key, "A", {})
        for n in range(3):
            w = await hub.line(key, "pc1")
            got, job = await take(w)
            assert job["id"] == jid
            await w.stop()  # as a crash: nothing is given back
        w = await hub.line(key, "pc1")
        out = await desk.job(jid)  # at once, not after DEAD: it knows its own
        assert out["ok"] is False and out["reason"] == "machine_lost"
        assert (await take(w))[1]["id"] == after
    shared.play(t)


def test_two_machines_take_back_one_dead_ticket(shared, monkeypatch):
    async def t(hub, key):
        monkeypatch.setattr(line, "DEAD", 1000)
        desk = await hub.desk()
        dead, a, b = [await hub.line(key, f"pc{n}") for n in range(3)]
        for tries in (1, 2):
            jid = (await desk.put(key, "A", {}))[0] if tries == 1 else jid
            got, _ = await take(dead)
            now = await fields(desk, key, jid)
            await asyncio.gather(*(w._take_back(now) for w in (a, b)))
            back = await fields(desk, key, jid)
            assert (back.state, back.tries, back.seq) == ("waiting", tries, got.seq)
            dead.held.clear()
        await take(dead)
        now = await fields(desk, key, jid)
        await asyncio.gather(*(w._take_back(now) for w in (a, b)))
        assert (await desk.job(jid))["reason"] == "machine_lost"
    shared.play(t)


def test_a_long_job_is_left_alone(shared):
    async def t(hub, key):
        desk, w, other = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(w)
        await asyncio.sleep(2.5)  # DEAD is 1
        assert (await fields(desk, key, jid)).machine == "pc1" and await other.pick() is None
        await w.finish(got, answer("y"))
        assert await desk.job(jid) == answer("y")
    shared.play(t)


@pytest.mark.parametrize("out, stays", [(answer("late"), "late"), ({"ok": False, "error": "x"}, "good")])
def test_a_machine_that_lost_its_job(shared, monkeypatch, out, stays):
    """It slept, say. Its good result is as good as the other one; its failure must not spoil the second try."""
    async def t(hub, key):
        desk, slept, w = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(slept)
        for task in slept.tasks:
            task.cancel()
        again, _ = await take(w)
        await slept.finish(got, out)
        assert (await fields(desk, key, jid)).machine == "pc2"  # not the ticket of the other one
        await w.finish(again, answer("good"))
        assert (await desk.job(jid))["result"] == stays and await fields(desk, key, jid) is None
    shared.play(t)


def test_a_result_is_never_replaced(shared):
    async def t(hub, key):
        desk, slept, w = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(slept)
        for task in slept.tasks:
            task.cancel()
        again, _ = await take(w)
        await w.finish(again, answer("first"))
        await slept.finish(got, answer("second"))
        assert await desk.job(jid) == answer("first")
    shared.play(t)


def test_a_machine_that_ends_between_the_result_and_the_ticket(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(w)
        await w._store(jid, answer("y"))
        await w.stop()
        w = await hub.line(key)
        assert await fields(desk, key, jid) is None and await w.pick() is None
        assert await desk.job(jid) == answer("y")
    shared.play(t)


def test_a_claim_that_fails_half_way_does_not_count_as_a_start(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        turn, w._started = w._started, None  # it is running in the store, but nothing runs
        with pytest.raises(TypeError):
            await w.claim(await until(w.pick))
        w._started = turn
        got, job = await take(w)
        assert job["id"] == jid and (await fields(desk, key, jid)).tries == 1
    shared.play(t)


def test_given_back_without_running_does_not_count_and_running_does(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        first_, _ = await take(w)
        await w.give_back(first_, ran=False)
        t = await fields(desk, key, jid)
        assert (t.state, t.tries, t.machine, t.seq) == ("waiting", 0, None, first_.seq)
        for _ in range(3):
            await w.give_back((await take(w))[0])
        assert (await desk.job(jid))["reason"] == "machine_lost"
    shared.play(t)


def test_starts_of_two_machines_are_both_remembered(shared):
    async def t(hub, key):
        desk, a, b = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        for n in range(20):
            await desk.put(key, f"c{n}", {})
        await until(lambda: len(a.tickets) == len(b.tickets) == 20)
        await asyncio.gather(*(w._started(f"c{n}", 1000 + n) for n in range(20) for w in (a, b)[n % 2:n % 2 + 1]))
        assert (await a._turn(key))[0] == {f"c{n}": 1000 + n for n in range(20)}
        await a._started("c5", 7)  # an older start that is written late
        assert (await a._turn(key))[0]["c5"] == 1005
    shared.play(t)


def test_callers_without_jobs_are_forgotten(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        for n in range(5):
            await desk.put(key, f"c{n}", {})
            await w.finish((await take(w))[0], answer("y"))
        assert len((await w._turn(key))[0]) == 1
    shared.play(t)


def test_the_old_queue_gets_its_turn_among_the_others(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        for _ in range(2):
            await desk.put(key, "A", {})
        ran = []
        for old in (2, 1, 1, 0):
            if (got := await until(lambda: w.pick(old))) is OLD:
                await w.old_started()
            else:
                await w.claim(got)
                await w.finish(got, answer("y"))
            ran.append(got if got is OLD else got.caller)
        assert ran == [OLD, "A", OLD, "A"]
    shared.play(t)


def test_the_old_queue_counts_in_ahead(shared):
    async def t(hub, key):
        desk = await hub.desk()
        js, _ = await core.jetstream(desk.nc)
        sub = await js.pull_subscribe(core.job_subject(key), durable=key)
        for _ in range(3):
            await js.publish(core.job_subject(key), b"{}")
        await sub.fetch(1)  # one is running
        assert (await desk.put(key, "A", {}))[1] == 2  # that one, and one more of the old queue
    shared.play(t)


# ---- calls that go straight to a machine ----
async def serve(w, seconds=0.0):
    """The loop of a worker."""
    while True:
        w.changed.clear()
        if (got := await w.pick()) and (job := await w.claim(got)):
            await asyncio.sleep(seconds)
            await w.finish(got, answer(job.get("name") or job["payload"]))
        elif not got:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(w.changed.wait(), line.TICK)


def test_a_direct_call_waits_behind_what_was_there(shared):
    async def t(hub, key):
        desk, w, other = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        await desk.put(key, "D3 busy", {"payload": "1"})
        busy, _ = await take(w)
        jid, _ = await desk.put(key, "A", {"payload": "2"})
        call = asyncio.create_task(w.direct({"name": "3"}, "B", 10))
        await until(lambda: len(desk.tickets) >= 3 and len(w.tickets) == 3)
        await w.finish(busy, answer("1"))
        got, job = await take(w)
        assert job["id"] == jid
        await w.finish(got, answer("2"))
        assert await other.pick() is None  # it was asked of pc1
        got, job = await take(w)
        assert job == {"name": "3"}
        await w.finish(got, answer("3"))
        assert await call == answer("3")
        await until(lambda: not w.tickets and not other.tickets)
    shared.play(t)


def test_a_direct_call_that_waited_too_long(shared):
    async def t(hub, key):
        w = await hub.line(key)
        with pytest.raises(HubError) as e:
            await w.direct({}, "A", 0.6)  # longer than RENEW: its ticket has another revision by then
        assert e.value.reason == "expired" and await w.pick() is None and not w.calls
        assert await w._read(key, next(iter(w.tickets), "none")) is None
    shared.play(t)


def test_a_direct_call_whose_caller_left(shared):
    async def t(hub, key):
        w = await hub.line(key)
        call = asyncio.create_task(w.direct({"name": "x"}, "A", 30))
        await until(lambda: w.tickets)
        call.cancel()
        await until(lambda: not w.tickets, 2)
        got = Ticket(key, "x", 1, "A", only="pc1")
        assert await w.claim(got) is None
    shared.play(t)


def test_a_direct_call_that_started_is_answered_after_its_time(shared):
    async def t(hub, key):
        w = await hub.line(key)
        loop = asyncio.create_task(serve(w, 0.5))
        assert await w.direct({"name": "slow"}, "A", 0.2) == answer("slow")
        loop.cancel()
    shared.play(t)


def test_direct_calls_of_a_dead_machine_go_away(shared):
    async def t(hub, key):
        desk, dead, w = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        calls = [asyncio.create_task(dead.direct({"name": "x"}, "A", 30)) for _ in range(2)]
        await until(lambda: len(w.tickets) == 2)
        await take(dead)
        await asyncio.sleep(1.5)
        assert len(w.tickets) == 2  # alive: the waiting one is renewed too
        await dead.stop()
        await until(lambda: not w.tickets and not any(t.line == key for t in desk.tickets.values()))
        for c in calls:
            c.cancel()
    shared.play(t)


def test_a_worker_told_to_stop_refuses_the_calls_that_wait(shared):
    async def t(hub, key):
        w = await hub.line(key)
        runs = asyncio.create_task(w.direct({"name": "x"}, "A", 30))
        got, _ = await take(w)
        waits = asyncio.create_task(w.direct({"name": "x"}, "A", 30))
        await until(lambda: len(w.tickets) == 2)
        await w.refuse()
        with pytest.raises(HubError) as e:
            await waits
        assert e.value.reason == "stopping"
        await w.finish(got, answer("y"))
        assert await runs == answer("y")
    shared.play(t)


def test_an_answer_that_is_too_large_becomes_an_error(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        await w.finish((await take(w))[0], {**answer("x" * 2_000_000), "machine": "pc1"})
        out = await desk.job(jid)
        assert out["ok"] is False and "could not store the result" in out["error"] and out["machine"] == "pc1"
    shared.play(t)


def test_removing_a_model_removes_its_line_only(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        for _ in range(3):
            await desk.put(key, "A", {})
        other, _ = await desk.put(key + "-2", "A", {})
        await take(w)
        await desk.remove(key)
        await until(lambda: not w.tickets)
        names = await desk.kv.keys()
        assert not [n for n in names if key in n and key + "-2" not in n]
        assert (await desk.job(other))["state"] == "waiting"
        await desk.put(key, "A", {})  # the same name again: a deleted turn record must not be in the way
        w.held.clear()
        await take(w)
    shared.play(t)


def test_the_jobs_of_a_removed_model_say_why_and_the_running_one_ends(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        first, _ = await desk.put(key, "A", {})
        second, _ = await desk.put(key, "A", {})
        running = (await take(w))[0]
        for _ in range(2):
            await desk.remove(key, running=False)
        assert (await desk.job(second))["reason"] == "model_removed"
        assert (await desk.job(first))["state"] == "running"
        await w.finish(running, answer("x"))
        assert (await desk.job(first))["ok"] and (await desk.job(second))["reason"] == "model_removed"
    shared.play(t)


def test_direct_calls_of_a_removed_model_are_told(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        call = asyncio.create_task(w.direct({"name": "x"}, "A", 30))
        await until(lambda: any(t.line == key for t in desk.tickets.values()) and w.tickets)
        await desk.remove(key)
        await until(lambda: not w.tickets)
        await w.refuse()
        with pytest.raises(HubError) as e:
            await asyncio.wait_for(call, 5)
        assert e.value.reason == "stopping"
    shared.play(t)


def test_a_direct_call_that_comes_when_the_line_is_closing_is_told(shared):
    """Nobody takes from the line any more: one that got in would wait there for its whole time."""
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        write = w._write

        async def slow(ticket):
            await asyncio.sleep(0.3)
            return await write(ticket)
        w._write = slow
        calls = [asyncio.create_task(w.direct({"name": n}, "A", 30)) for n in "12"]
        await asyncio.sleep(0.1)  # the ticket of the first is on its way, the second waits to write its own
        await w.refuse()
        calls.append(asyncio.create_task(w.direct({"name": "3"}, "A", 30)))
        for end in await asyncio.wait_for(asyncio.gather(*calls, return_exceptions=True), 2):
            assert isinstance(end, HubError) and end.reason == "stopping"
        assert not w.calls and await w._read(key, next(iter(w.tickets), "none")) is None
        await until(lambda: not any(t.line == key for t in desk.tickets.values()))
    shared.play(t)


def test_one_broken_ticket_does_not_keep_the_others_from_being_renewed(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        await desk.kv.put(f"t.{key}.0", b"not json")  # the watch must survive this one as well
        broken, _ = await desk.put(key, "A", {})
        await desk.results.put(broken, b"not json")
        mine, _ = await desk.put(key, "B", {})
        t = await fields(desk, key, broken)
        await desk._write(line.replace(t, state="running", machine="pc1"))  # left over, before the one we hold
        got = await until(lambda: w.tickets.get(mine))
        await w.claim(got)
        for _ in range(3):  # the first time it may be the older one of the two
            before = (await fields(desk, key, mine)).rev
            await asyncio.sleep(0.5)
            assert (await fields(desk, key, mine)).rev > before
    shared.play(t)


# ---- a hub that goes away ----
def test_after_an_outage_ours_is_renewed_at_once_and_others_get_time(shared, monkeypatch):
    async def t(hub, key):
        monkeypatch.setattr(line, "RENEW", 30)
        monkeypatch.setattr(line, "DEAD", 120)
        desk, a, b = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        await desk.put(key, "A", {})
        got, _ = await take(a)
        rev = (await until(lambda: b.tickets.get(got.id) if b.tickets.get(got.id).machine else None)).rev
        b.tickets[got.id].since -= 1000
        b.link = None  # as while the hub does not answer: 1000 s of silence say nothing
        await asyncio.sleep(0.3)
        for w in (b, a):
            await w._snapshot(await w.kv.watch(w.pattern), True, w.nc.stats["reconnects"])
        await asyncio.sleep(0.5)
        t = await fields(desk, key, got.id)
        assert t.machine == "pc1" and t.rev > rev
    shared.play(t)


def test_a_watch_that_goes_silent_is_noticed(shared):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        ours = [s for s in w.nc._subs.values() if s._cb and "JetStream" in repr(s._cb)] or list(w.nc._subs.values())
        for s in ours:
            if s._jsi:
                w.nc._remove_sub(s._id)  # what it is sent from now on is dropped
        jid, _ = await desk.put(key, "A", {})
        assert (await take(w))[1]["id"] == jid
    shared.play(t)


@pytest.mark.parametrize("seconds", [1.5, 7])  # DEAD is 1; the client gives a request 5
def test_a_hub_away_for_longer_than_a_dead_machine(own, seconds):
    async def t(hub, key):
        desk, w, other = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(w)
        hub.kill()
        await asyncio.sleep(seconds)
        hub.start()
        await until(lambda: other.live and w.live and desk.live)
        await asyncio.sleep(2)
        t = await fields(desk, key, jid)
        assert (t.state, t.machine, t.tries) == ("running", "pc1", 1)  # nobody could say it was alive: not dead
        later, _ = await desk.put(key, "B", {})
        assert (await take(other))[1]["id"] == later  # and the line goes on
        await w.finish(got, answer("y"))
        assert await desk.job(jid) == answer("y")
    own.play(t)


def test_silence_during_a_short_outage_does_not_count(own):
    async def t(hub, key):
        desk, w, other = await hub.desk(), await hub.line(key, "pc1"), await hub.line(key, "pc2")
        jid, _ = await desk.put(key, "A", {})
        await take(w)
        await until(lambda: jid in other.tickets and other.tickets[jid].machine)
        for one in (desk, w, other):
            await one.stop()  # the moment after the hub is back, before anything was read again
        assert other.live
        hub.kill()
        hub.start()
        await until(lambda: other.nc.is_connected and other.nc.stats["reconnects"])
        silent = other.tickets[jid]
        silent.since -= 1000
        await other._care(silent)
        assert not other.live and (await until(lambda: fields(desk, key, jid))).machine == "pc1"
    own.play(t)


def test_a_result_waits_for_the_hub_to_come_back(own):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        jid, _ = await desk.put(key, "A", {})
        got, _ = await take(w)
        hub.kill()
        ending = asyncio.create_task(w.finish(got, answer("y")))
        await asyncio.sleep(0.5)
        hub.start()
        await asyncio.wait_for(ending, 30)
        assert await desk.job(jid) == answer("y") and await fields(desk, key, jid) is None
    own.play(t)


def test_a_hub_that_lost_everything(own):
    async def t(hub, key):
        desk, w = await hub.desk(), await hub.line(key)
        got = [(await desk.put(key, "A", {}))[0] for _ in range(4)]
        running, _ = await take(w)
        hub.forget()
        hub.start()
        await until(lambda: w.live and desk.live and not w.tickets and not desk.tickets, 30)
        jid, n = await desk.put(key, "A", {})  # its numbers start again from 1
        assert n == 0
        await w.finish(running, answer("y"))
        assert await desk.job(got[0]) == answer("y")
        assert (await take(w))[1]["id"] == jid
    own.play(t)
