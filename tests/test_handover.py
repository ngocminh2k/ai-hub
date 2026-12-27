"""Another machine becomes the host. Several machines in one process, each with its own folder and its own 127.0.0.x
address; real nats-servers on one free port. What the machines see of each other (discover) is faked."""
import asyncio, contextvars, json, shutil, socket, subprocess, time, traceback
from pathlib import Path

import pytest

from fakes import free_port
from tlshub import need_nats
from hub import core, handover, hostinit, identity, pairing

HERE = contextvars.ContextVar("machine")


class PerMachine(dict):
    """core._good: in real life every process has its own."""
    def get(self, k, d=None): return super().get((HERE.get(), k), d)
    def pop(self, k, d=None): return super().pop((HERE.get(), k), d)
    def setdefault(self, k, d=None): return super().setdefault((HERE.get(), k), d)
    def __getitem__(self, k): return super().__getitem__((HERE.get(), k))
    def __setitem__(self, k, v): super().__setitem__((HERE.get(), k), v)
    def __contains__(self, k): return super().__contains__((HERE.get(), k))


class Machine:
    def __init__(self, net, n):
        self.net, self.ip, self.dir = net, f"127.0.0.{n}", net.tmp / f"pc{n}"
        self.dir.mkdir()
        self.nc = self.nats = self.task = None
        self.blind = self.stuck = False  # sees nobody; its NATS does not stop
        self.app, self.starts = True, []  # starts: the address each start of the processes connected to

    def do(self, fn, *a, **kw):
        """Call `fn` on this machine."""
        def go():
            HERE.set(self)
            return fn(*a, **kw)
        return contextvars.copy_context().run(go)

    def ask(self, verb, **data):
        """`python -m hub app <verb>` in a thread, as another process would."""
        return asyncio.to_thread(self.do, hostinit.app, verb, json.dumps(data).encode())

    def json(self, name):
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def files(self):
        return {str(p.relative_to(self.dir)): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}

    def join(self, host):
        """What pairing leaves on a machine."""
        for name in ("token.txt", "hub-cert.pem", "router-key.txt"):
            shutil.copy(host.dir / name, self.dir)
        (self.dir / "hub.json").write_text(json.dumps({"url": f"tls://ai-hub.local:{self.net.port}", "ip": host.ip}))
        self.do(identity.load_worker)
        return self

    # ---- what the desktop app does ----
    def on(self):
        def go():
            HERE.set(self)
            core._good.pop("ai-hub.local")  # a new process
            return asyncio.create_task(self._app())
        self.task = contextvars.copy_context().run(go)

    async def off(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.stop_nats()

    def start_nats(self):
        self.nats = subprocess.Popen(["nats-server", "-c", str(self.dir / "nats.conf"), "-a", self.ip],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop_nats(self):
        if self.nats:
            self.nats.kill()
            self.nats.wait()
            self.nats = None

    async def _app(self):
        try:
            await self._roles()
        except Exception:
            traceback.print_exc()  # else a test only says that something never happened
            raise

    async def _roles(self):
        while True:
            host = hostinit.status()["role"] == "host"
            if host and (await self.ask("check-host"))["role"] == "host":
                self.start_nats()
            else:
                host = False
            self.nc = await core.connect()
            self.starts.append(self.nc._trying[1])
            try:
                over = {await handover.follow(self.nc)}
                if host:
                    over.add(await handover.serve(self.nc, app=self.app))
                await asyncio.wait(over, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in over:
                    t.cancel()
                await self.nc.close()
                self.nc = None
            if not self.stuck:
                self.stop_nats()

    def at(self, host):
        """Connected to the NATS of `host`."""
        if not (self.nc and self.nc.is_connected and host.nats):
            return False
        return self.nc._transport._io_writer.get_extra_info("peername")[0] == (host.ip)


class PowerCut(BaseException):
    pass


class Net:
    def __init__(self, tmp):
        self.tmp, self.port, self.machines, self.claims = tmp, free_port(), [], []

    def add(self, n):
        self.machines.append(m := Machine(self, n))
        return m

    def discover(self):
        me = HERE.get()
        if me.blind:
            return []
        found = [*self.claims, *({"hub_id": m.do(identity.hub_id), "name": "x", "addr": m.ip, "via": "lan",
                                  **m.do(handover.about)} for m in self.machines if m.nats and not m.blind)]
        return sorted(found, key=core.host_pair)[-1:]


@pytest.fixture
def net(monkeypatch, tmp_path):
    need_nats()
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE", "AI_ROUTER_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    n = Net(tmp_path)
    monkeypatch.setattr(core, "hub_dir", lambda: HERE.get().dir)
    monkeypatch.setattr(core, "_good", PerMachine())
    monkeypatch.setattr(core, "addresses", lambda: [HERE.get().ip])
    monkeypatch.setattr(core, "discover", n.discover)
    look = core._lookup  # each machine's loopback is its own address here
    monkeypatch.setattr(core, "_lookup",
                        lambda host, known=None: HERE.get().ip if host == "127.0.0.1" else look(host, known))
    monkeypatch.setattr(hostinit, "nats_server", lambda: shutil.which("nats-server"))
    monkeypatch.setattr(pairing, "_lock", lambda d: None)  # icacls; test_app has the test of it
    for name, seconds in dict(TICK=.1, WATCH=.2, LOOK=1, AGAIN=.3, GRACE=1.5, ANSWER=2, STOP=8).items():
        monkeypatch.setattr(handover, name, seconds)
    yield n
    for m in n.machines:
        m.stop_nats()


async def until(check, seconds=25):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "never happened"
        await asyncio.sleep(0.05)


def play(net, scene, members=1):
    """Run `scene(host, member, ...)` with a new hub and its members, all switched on and with a backup."""
    async def go():
        a = net.add(2)
        assert (await a.ask("init", models_dir=str(net.tmp / "models"), port=net.port))["ok"]
        rest = [net.add(3 + i).join(a) for i in range(members)]
        try:
            for m in (a, *rest):
                m.on()
            await until(lambda: all((m.dir / "host-backup.json").exists() for m in rest))
            await scene(a, *rest)
        finally:
            for m in net.machines:
                if m.task:
                    await m.off()
    asyncio.run(go())


def epoch(m):
    return m.json("host.json")["epoch"]


def test_a_file_that_is_being_replaced_is_waited_for(monkeypatch, isolated_hub):
    """Windows refuses to read models.json for the moment in which the router replaces it. A host asked to hand over
    just then refused."""
    core.save("models.json", {"orders": {}})
    real, refusals = Path.read_text, [PermissionError(13, "Permission denied")] * 3

    def read_text(path, *a, **kw):
        if refusals:
            raise refusals.pop()
        return real(path, *a, **kw)
    monkeypatch.setattr(Path, "read_text", read_text)
    assert handover._json("models.json") == {"orders": {}} and not refusals


# ---- Máy đã ghép giữ bản sao cấu hình ----

def test_a_change_reaches_a_running_member_and_one_that_was_off(net, capfd):
    async def scene(a, b, c):
        got = b.json("host-backup.json")
        assert (got["epoch"], got["host_id"]) == (1, a.do(identity.load_worker)["machine_id"])
        assert got["key"] == (a.dir / "hub-key.pem").read_text() and got["hf_token"] is None and got["models"] is None
        assert (await b.ask("status"))["backup"] == {"saved_at": got["saved_at"], "name": got["name"]}
        assert not (a.dir / "host-backup.json").exists() and (await a.ask("status"))["backup"] is None
        assert b.json("hub.json")["epoch"] == 1 and b.json("hub.json")["addrs"] == [a.ip]
        await c.off()
        (a.dir / "router-key.txt").write_text("a-new-key")
        await until(lambda: b.json("host-backup.json")["api_key"] == "a-new-key", 5)
        (a.dir / "seen-sources.json").write_text('["9router"]')
        await until(lambda: b.json("host-backup.json")["seen_sources"] == ["9router"], 5)
        assert c.json("host-backup.json")["api_key"] != "a-new-key"  # it missed both messages
        c.on()
        await until(lambda: c.json("host-backup.json")["rev"] == b.json("host-backup.json")["rev"], 10)
        out = "".join(capfd.readouterr())
        assert not any(s in out for s in (got["token"], got["api_key"], "a-new-key", got["key"].splitlines()[1]))
    play(net, scene, members=2)


def test_a_backup_that_is_wrong_or_older_is_not_kept(net):
    async def scene(a, b):
        await b.off()
        good, before = b.json("host-backup.json"), (b.dir / "host-backup.json").read_bytes()
        cert, key = (x.decode() for x in pairing._make_cert())
        for bad in ({**good, "cert": cert, "key": key}, {**good, "hub_id": "0" * 16}, {**good, "key": key},
                    {**good, "epoch": 0}, {**good, "host_id": ""}, {**good, "token": ""}, {**good, "key": None}, {}, None,
                    {"hub_id": good["hub_id"]}):
            assert b.do(handover._keep, bad) is False
        assert (b.dir / "host-backup.json").read_bytes() == before
        assert b.do(handover._keep, {**good, "epoch": 2}) is True
    play(net, scene)


def test_a_new_token_and_a_huge_backup_are_not_sent(net, capfd):
    """The token is changed to shut a machine out: it must not get the new one while it is still connected."""
    async def scene(a, b):
        before = b.json("host-backup.json")
        (a.dir / "token.txt").write_text("the-new-token")
        assert await handover._ask(b.nc, "ai.hub.backup", {}, 2) == {}
        (a.dir / "token.txt").write_text(before["token"])
        (a.dir / "models.json").write_text(json.dumps(["x" * 950_000]))
        assert await handover._ask(b.nc, "ai.hub.backup", {}, 2) == {}
        assert "is larger than" in capfd.readouterr().out
        await asyncio.sleep(1)
        assert b.json("host-backup.json")["token"] == before["token"]
    play(net, scene)


# ---- Thay máy chủ ----

def test_the_host_is_gone_and_the_others_follow(net):
    async def scene(a, b, c):
        await a.off()
        worker = b.json("worker.json")
        got = await b.ask("promote")
        assert got == {"ok": True, "epoch": 2}
        assert b.json("host.json") == {"v": 1, "epoch": 2, "host_id": worker["machine_id"], "retired": False}
        for name in ("token.txt", "hub-cert.pem", "hub-key.pem", "router-key.txt"):
            assert (b.dir / name).read_text() == (a.dir / name).read_text()
        assert b.json("worker.json") == worker and "ai-hub.local" in b.json("hub.json.bak")["url"]
        assert not (b.dir / "promote.tmp").exists()
        await until(lambda: b.at(b) and c.at(b))  # b's processes started again by themselves
        await until(lambda: c.json("hub.json").get("epoch") == 2 and c.json("host-backup.json")["epoch"] == 2)
        assert c.json("hub.json")["ip"] == b.ip and c.json("hub.json")["addrs"] == [b.ip]
        assert (await b.ask("promote"))["reason"] == "not_a_worker"
    play(net, scene, members=2)


def test_a_live_host_hands_over_and_can_take_it_back(net):
    async def scene(a, b):
        before = a.json("worker.json")
        stale = {**b.json("host-backup.json"), "rev": "old", "api_key": "old"}
        (b.dir / "host-backup.json").write_text(json.dumps(stale))
        (a.dir / "router-key.txt").write_text("changed-just-now")
        promoting = asyncio.create_task(b.ask("promote"))
        await until(lambda: (b.dir / "nats.conf").exists() or promoting.done())
        assert a.nats is None  # stopped before anything was put in place here
        assert await promoting == {"ok": True, "epoch": 2}
        assert (b.dir / "router-key.txt").read_text() == "changed-just-now"
        assert a.json("host.json")["retired"] and (await a.ask("status"))["role"] == "worker"
        await until(lambda: a.at(b) and b.at(b))
        assert a.json("worker.json") == before
        with pytest.raises(SystemExit, match="not the host"):
            a.do(pairing.invite, "127.0.0.1")
        await until(lambda: a.json("host-backup.json")["epoch"] == 2)
        assert await a.ask("promote") == {"ok": True, "epoch": 3}
        await until(lambda: a.at(a) and b.at(a) and b.json("hub.json")["epoch"] == 3)
        assert b.json("host.json")["retired"]
    play(net, scene)


def test_the_old_host_can_go_on_when_the_new_one_never_starts(net):
    async def scene(a, b):
        await b.off()
        assert (await b.ask("promote"))["ok"]
        assert await a.ask("promote") == {"ok": True, "epoch": 2}  # from its own backup
        await a.off()  # the app starts everything again after this
        a.on()
        await until(lambda: a.at(a))
    play(net, scene)


@pytest.mark.parametrize("why", ["no registry", "no token", "scheduled tasks", "does not stop"])
def test_an_old_host_that_does_not_give_way_stops_the_takeover(net, why):
    async def scene(a, b):
        await a.off()
        if why == "scheduled tasks":
            a.app = False
        if why == "does not stop":
            a.stuck = True
        if why == "no token":
            conf = (a.dir / "nats.conf").read_text()
            (a.dir / "nats.conf").write_text(conf.replace((a.dir / "token.txt").read_text(), "another"))
        if why in ("no registry", "no token"):
            a.start_nats()
        else:
            a.on()
        await b.off()
        await until(lambda: a.nats)
        await asyncio.sleep(1)
        before = b.files()
        got = await b.ask("promote")
        assert (got["ok"], got["reason"]) == (False, "old_host_no_answer") and "switch that machine off" in got["message"]
        assert b.files() == before
        if why == "scheduled tasks":  # nothing would stop its NATS: it goes on as it was
            assert a.json("host.json")["retired"] is False and a.at(a)
        if why == "does not stop":
            a.stuck = False
            await a.off()
            assert (await b.ask("promote"))["ok"]
    play(net, scene)


def test_an_old_host_that_comes_back_becomes_a_member(net):
    async def scene(a, b, c):
        await a.off()
        assert (await b.ask("promote"))["ok"]
        await until(lambda: b.at(b) and c.at(b))
        before = a.json("worker.json")
        a.on()
        await until(lambda: a.at(b))
        assert a.json("host.json")["retired"] and a.json("worker.json") == before and a.json("hub.json")["epoch"] == 2
        assert (await a.ask("status"))["role"] == "worker"
    play(net, scene, members=2)


def test_a_member_leaves_the_replaced_host_and_that_one_stops_when_it_sees_the_new_one(net):
    async def scene(a, b, c):
        await a.off()
        assert (await b.ask("promote"))["ok"]
        await until(lambda: c.at(b) and c.json("hub.json").get("epoch") == 2)
        await c.off()
        a.blind = True
        a.on()
        await until(lambda: a.at(a))
        hub = c.json("hub.json")
        (c.dir / "hub.json").write_text(json.dumps({**hub, "ip": a.ip, "addrs": [a.ip]}))  # finds the old one first
        c.on()
        # it left that one, and started again: its queue on the new host is another one
        await until(lambda: c.starts[-2:] == [a.ip, b.ip] and c.at(b))
        await until(lambda: c.json("host-backup.json")["epoch"] == 2)
        assert a.json("host.json")["retired"] is False
        a.blind = False
        await until(lambda: a.at(b))
        assert a.json("host.json")["retired"]
    play(net, scene, members=2)


def test_two_machines_taken_over_at_once_end_up_with_one_host(net):
    async def scene(a, b, c, d):
        await a.off()
        await d.off()
        b.blind = c.blind = True
        assert [x["epoch"] for x in await asyncio.gather(b.ask("promote"), c.ask("promote"))] == [2, 2]
        await until(lambda: b.at(b) and c.at(c))
        b.blind = c.blind = False
        d.on()
        winner, loser = sorted((b, c), key=lambda m: core.host_pair(m.json("host.json")), reverse=True)
        await until(lambda: all(m.at(winner) for m in (b, c, d)))
        assert loser.json("host.json")["retired"] and not winner.json("host.json")["retired"]
    play(net, scene, members=3)


def test_without_a_backup_nothing_is_made(net):
    async def scene(a, b):
        await a.off()
        await b.off()
        (b.dir / "host-backup.json").unlink()
        before = b.files()
        got = await b.ask("promote")
        assert got["reason"] == "no_backup" and b.files() == before
        other = net.add(9)
        assert (await other.ask("promote"))["reason"] == "not_a_worker" and other.files() == {}
    play(net, scene)


def test_a_claim_without_the_certificate_does_not_stop_a_host(net):
    async def scene(a, b):
        with socket.create_server(("127.0.0.8", net.port)):
            net.claims = [{"hub_id": a.do(identity.hub_id), "name": "x", "addr": "127.0.0.8", "via": "lan",
                           "epoch": 99, "host_id": "f" * 32}]
            assert await asyncio.to_thread(a.do, asyncio.run, handover_check()) is False
        assert a.json("host.json")["retired"] is False and a.at(a)

    async def handover_check():
        return await handover._yield_to_newer()
    play(net, scene)


def test_a_hub_from_before_this_keeps_its_members(net):
    async def scene(a, b):
        await b.off()
        await a.off()
        (b.dir / "hub.json").write_text(json.dumps({"url": f"tls://ai-hub.local:{net.port}", "ip": a.ip}))
        before = (b.dir / "hub.json").read_bytes()
        a.start_nats()  # nobody answers ai.registry.hub there
        b.on()
        await until(lambda: b.at(a))
        await asyncio.sleep(3)
        assert b.at(a) and b.nc.stats["reconnects"] == 0 and (b.dir / "hub.json").read_bytes() == before
    play(net, scene)


@pytest.mark.parametrize("was_host", [False, True])
def test_a_takeover_cut_short_at_any_step_can_be_run_again(net, monkeypatch, was_host):
    async def nobody():
        return {}

    async def scene(a, b):
        await a.off()
        await b.off()
        m = a if was_host else b
        if was_host:
            a.do(handover.retire)
        monkeypatch.setattr(handover, "_hosts", nobody)
        start, real, cuts = m.files(), hostinit.os.replace, 0
        while True:
            for p in [p for p in m.dir.rglob("*") if p.is_file()]:
                p.unlink()
            for name, data in start.items():
                (m.dir / name).write_bytes(data)
            left = [cuts]

            def cut(src, dst):
                if "promote.tmp" in str(src) and "promote.tmp" not in str(dst):
                    if not left[0]:
                        raise PowerCut
                    left[0] -= 1
                return real(src, dst)
            monkeypatch.setattr(hostinit.os, "replace", cut)
            try:
                done = (await m.ask("promote"))["ok"]
            except PowerCut:
                done = None
            monkeypatch.setattr(hostinit.os, "replace", real)
            status = m.do(hostinit.status)
            url = m.do(core.hub_record)["url"]
            assert status["adoptable"] is False
            assert ("127.0.0.1" if status["role"] == "host" else "ai-hub.local") in url  # looks in the right place
            if done:
                break
            if status["role"] == "worker":
                assert await m.ask("promote") == {"ok": True, "epoch": 2}
            assert m.json("host.json")["epoch"] == 2 and m.do(hostinit.status)["role"] == "host"
            cuts += 1
        assert cuts > 6
        assert m.do(hostinit._nats_check, m.dir / "nats.conf") is None
        m.on()
        await until(lambda: m.at(m))
    play(net, scene)


def test_a_process_whose_part_is_over_ends_with_79(capsys):
    async def go(ends):
        async def work():
            await asyncio.sleep(0 if ends else 60)
            return "work"
        return await handover.until(asyncio.ensure_future(asyncio.sleep(60 if ends else 0)), work())
    assert asyncio.run(go(True)) == "work"
    with pytest.raises(SystemExit) as e:
        asyncio.run(go(False))
    assert e.value.code == 79
