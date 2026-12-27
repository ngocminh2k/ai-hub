"""Task 2.3: every machine is part of the hub, is never confused with another one, and can be changed from anywhere.
Real worker, registry and router on a throwaway nats-server on 127.0.0.1; GPU and sysctl answers are faked."""
import asyncio, json, shutil, sys, threading, time
from types import SimpleNamespace

import nats
import pytest

from fakes import call, free_port, serve
from test_router import AUTH, KEY
from tlshub import nats_server
import router
from hub import core, identity, vram, worker
from hub.registry import Registry
from hub.worker import Worker

TTL, HB = 1.0, 0.1
FIELDS = {"id", "name", "os", "online", "age", "version", "gpu", "ram_mb", "disk_free_mb", "accept_installs", "via",
          "duplicate_id"}


class Echo:
    capability, actions = "echo", ["echo"]

    async def state(self):
        return "ready"

    async def run(self, action, payload):
        return {"echo": payload}


async def numbers():
    return 16376, 4100


async def nothing():
    return None


class Hub:
    """nats-server + registry + router; workers live on a loop in another thread."""

    def __init__(self, url, port, tmp):
        self.url, self.port, self.tmp, self.workers = url, port, tmp, []
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def do(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(30)

    async def connect(self):
        return await nats.connect(self.url)

    def worker(self, home, name=None, adapters=(), measure=numbers):
        home = self.tmp / home
        if name:
            identity.save_worker({"name": name}, home)

        async def go():
            w = Worker(await self.connect(), "unused", list(adapters), hb=HB, vram=measure, home=home)
            await w.start()
            return w
        w = self.do(go())
        w.home = home
        self.workers.append(w)
        return w

    def stop(self, w):
        self.workers.remove(w)
        self.do(w.stop())

    def get(self, path):
        code, _, raw = call(self.port, "GET", path, None, AUTH)
        assert code == 200, raw
        return json.loads(raw)

    def machines(self):
        return self.get("/v1/machines")["machines"]

    def patch(self, mid, body, headers=AUTH):
        code, head, raw = call(self.port, "PATCH", f"/v1/admin/machines/{mid}", body, headers)
        return code, head, json.loads(raw)

    def until(self, check, seconds=10):
        end = time.monotonic() + seconds
        while True:
            try:
                if found := check():
                    return found
            except (AssertionError, ValueError):
                pass
            assert time.monotonic() < end, f"never: {self.machines()}"
            time.sleep(0.05)


@pytest.fixture
def hub(monkeypatch, tmp_path):
    monkeypatch.setattr(vram, "card", lambda: ("NVIDIA GeForce RTX 4080", "cuda"))
    conf, port = tmp_path / "nats.conf", free_port()
    conf.write_text(f"listen: 127.0.0.1:{port}\njetstream {{ store_dir: '{(tmp_path / 'js').as_posix()}' }}\n")
    with nats_server(conf, "127.0.0.1", port), serve(router.H) as http_port:
        h = Hub(f"nats://127.0.0.1:{port}", http_port, tmp_path)
        monkeypatch.setattr(router, "KEY", KEY)
        monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
        monkeypatch.setattr(router, "MUSE_URL", f"http://127.0.0.1:{free_port()}")
        monkeypatch.setattr(core, "connect", h.connect)

        async def registry():
            h.nc = await h.connect()
            await Registry(h.nc, ttl=TTL).start()
            await h.nc.flush()
        h.do(registry())
        try:
            yield h
        finally:
            for w in list(h.workers):
                h.stop(w)
            h.do(h.nc.close())
            h.loop.call_soon_threadsafe(h.loop.stop)
            h.thread.join(5)


# ---- a machine without a model is still part of the hub ----

def test_a_windows_machine_without_a_model_is_listed_with_its_card(hub):
    w = hub.worker("a", name="PC-A")
    m, = hub.until(hub.machines)
    assert set(m) == FIELDS
    assert m["gpu"] == {"name": "NVIDIA GeForce RTX 4080", "type": "cuda", "total_mb": 16376, "free_mb": 4100}
    assert m["id"] == identity.load_worker(w.home)["machine_id"] and len(m["id"]) == 32
    assert (m["name"], m["online"], m["accept_installs"], m["duplicate_id"]) == ("PC-A", True, True, False)
    assert m["os"] == {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    assert m["version"] == identity.VERSION and m["via"] == "lan"
    assert m["ram_mb"] > 0 and abs(m["disk_free_mb"] - shutil.disk_usage(hub.tmp).free // 2 ** 20) < 2048
    assert hub.get("/v1/models")["data"] == []


def test_the_list_says_where_the_hub_is_reached_but_only_with_the_key(hub, monkeypatch):
    monkeypatch.setattr(core, "addresses", lambda: ["192.168.1.20", "100.64.0.7", "hub.example.ts.net"])
    monkeypatch.setattr(router, "_names", None)
    assert hub.get("/v1/machines")["addrs"] == ["192.168.1.20", "100.64.0.7", "hub.example.ts.net"]
    monkeypatch.setattr(core, "addresses", list)  # asking runs tailscale: not for every look at the page
    assert len(hub.get("/v1/machines")["addrs"]) == 3
    for path in ("/v1/machines", "/v1/hub", "/health"):
        assert b"192.168.1.20" not in call(hub.port, "GET", path)[2]


def test_a_machine_without_a_gpu_is_listed_without_one(hub):
    hub.worker("a", measure=nothing)
    m, = hub.until(hub.machines)
    assert m["gpu"] is None and m["online"]


def test_two_machines_with_the_same_name_stay_two(hub):
    name = "MÁY VĂN PHÒNG"
    a = hub.worker("a", name=name, adapters=[Echo()])
    hub.worker("b", name=name, adapters=[Echo()])
    assert [m["name"] for m in hub.until(lambda: len(hub.machines()) == 2 and hub.machines())] == [name, name]

    def rows():
        entry, = hub.get("/v1/models")["data"]
        return len(entry["machines"]) == 2 and entry["machines"]
    assert len({r["machine_id"] for r in hub.until(rows)}) == 2
    hub.stop(a)  # one going away says nothing about the other
    hub.until(lambda: sorted(m["online"] for m in hub.machines()) == [False, True])
    hub.until(lambda: sorted(r["state"] for r in rows()) == ["offline", "ready"])


def test_an_old_worker_is_still_served(hub):
    async def go():
        w = Worker(await hub.connect(), "OLD", [Echo()], hb=HB, vram=nothing)
        await w.start()
        return w
    hub.workers.append(hub.do(go()))

    def listed():
        data = hub.get("/v1/models")["data"]
        return data and data[0]["machines"]
    row, = hub.until(listed)
    assert row["machine"] == "OLD" and "machine_id" not in row and hub.machines() == []


def test_an_updated_worker_replaces_what_it_said_before(hub):
    def announce(**more):
        hub.do(hub.nc.publish(f"{core.REG}.announce", core.enc(
            {"machine": "PC-A", "capability": "echo", "state": "ready", "actions": [], **more})))

    def rows():
        data = hub.get("/v1/models")["data"]
        return sorted(r.get("machine_id", "") for r in data[0]["machines"]) if data else []
    announce()
    hub.until(lambda: rows() == [""])
    announce(machine_id="a" * 32)  # the same PC with the new code: no stale twin under the name
    hub.until(lambda: rows() == ["a" * 32])
    announce()  # another PC with that name and the old code is not hidden by the next beats
    announce(machine_id="a" * 32)
    hub.until(lambda: rows() == ["", "a" * 32])


def run_main(hub, monkeypatch, *argv):
    """hub.worker's main() until it says it is up."""
    started = []
    real = Worker.start

    async def start(self):
        await real(self)
        started.append(self)
    monkeypatch.setattr(Worker, "start", start)
    monkeypatch.setattr(worker.sys, "argv", ["worker", *argv])
    for name in ("CUDA_DEVICE_ORDER", "CUDA_VISIBLE_DEVICES"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    task = asyncio.run_coroutine_threadsafe(worker.main(), hub.loop)
    hub.until(lambda: started or task.done() and task.result())
    return started[0], task


def no_adapters(monkeypatch):
    monkeypatch.setattr(worker, "installed", lambda: {})


def test_the_worker_runs_before_any_model_is_installed(hub, monkeypatch):
    no_adapters(monkeypatch)
    monkeypatch.setattr(vram, "measure", nothing)
    w, task = run_main(hub, monkeypatch)
    try:
        m, = hub.until(hub.machines)
        assert m["id"] == identity.load_worker()["machine_id"] and w.ad == {}
        assert worker.os.environ["CUDA_VISIBLE_DEVICES"] == "0"
        assert worker.os.environ["CUDA_DEVICE_ORDER"] == "PCI_BUS_ID"
    finally:
        task.cancel()
        hub.do(w.stop())


def test_machine_option_names_a_new_machine_and_a_later_rename_wins(hub, monkeypatch):
    no_adapters(monkeypatch)
    for given, renamed, want in (("PC-A", None, "PC-A"), ("PC-A", "PC-B", "PC-B")):
        if renamed:
            identity.save_worker({"name": renamed})
        w, task = run_main(hub, monkeypatch, "--machine", given)
        task.cancel()
        hub.do(w.stop())
        assert w.machine == want == identity.load_worker()["name"]


def test_the_workers_adapter_list_is_in_worker_json(hub, monkeypatch):
    identity.save_worker({"adapters": ["d3"]})
    loaded = []
    monkeypatch.setattr(worker.importlib, "import_module",
                        lambda name: loaded.append(name) or SimpleNamespace(Adapter=Echo))
    w, task = run_main(hub, monkeypatch)
    task.cancel()
    hub.do(w.stop())
    assert loaded == ["adapters.d3"] and list(w.ad) == ["echo"]


# ---- never confusing machines ----

def test_a_copied_folder_is_reported_and_heals_with_a_new_id(hub):
    a = hub.worker("a", name="PC-A")
    (hub.tmp / "b").mkdir()
    shutil.copy(a.home / "worker.json", hub.tmp / "b" / "worker.json")
    b = hub.worker("b")
    m, = hub.until(lambda: [m for m in hub.machines() if m["duplicate_id"]])
    code, _, out = hub.patch(m["id"], {"name": "PC-C"})
    assert (code, out["error"]["reason"]) == (409, "duplicate_machine")
    assert identity.load_worker(a.home)["name"] == identity.load_worker(b.home)["name"] == "PC-A"
    identity.save_worker({"machine_id": "c" * 32}, b.home)  # "this is another machine", done on that machine
    healed = hub.until(lambda: (ms := hub.machines()) and len(ms) == 2 and not any(x["duplicate_id"] for x in ms)
                       and all(x["online"] for x in ms) and ms)
    assert {x["id"] for x in healed} == {m["id"], "c" * 32}
    code, _, out = hub.patch("c" * 32, {"name": "PC-C"})  # the moved machine listens on its new id
    assert code == 200 and identity.load_worker(b.home)["name"] == "PC-C"


def test_five_restarts_are_not_a_second_machine(hub):
    for _ in range(5):
        w = hub.worker("a", name="PC-A")
        hub.until(lambda: hub.machines() and hub.machines()[0]["online"])
        time.sleep(HB * 2)
        hub.stop(w)
        assert not hub.machines()[0]["duplicate_id"]
    assert len(hub.machines()) == 1


def test_two_workers_of_one_pc_are_one_machine(hub):
    class Other(Echo):
        capability = "other"

    first = hub.worker("a", name="PC-A", adapters=[Echo()])
    hub.until(hub.machines)
    hub.worker("a", adapters=[Other()])  # a second worker task: same folder, so the same machine
    hub.until(lambda: len(hub.get("/v1/models")["data"]) == 2)
    end = time.monotonic() + TTL + 0.5
    while time.monotonic() < end:
        m, = hub.machines()
        assert m["online"] and not m["duplicate_id"]
        time.sleep(HB)
    hub.stop(first)  # the other one speaks for the machine from now on
    time.sleep(TTL + 0.5)
    m, = hub.machines()
    assert m["online"] and not m["duplicate_id"]
    assert hub.patch(m["id"], {"name": "PC-B"})[0] == 200


def test_workers_starting_together_make_one_worker_json(tmp_path):
    for round_ in range(20):
        folder, ids = tmp_path / str(round_), []
        threads = [threading.Thread(target=lambda: ids.append(identity.load_worker(folder)["machine_id"]))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert len(ids) == 8 and len(set(ids)) == 1
        assert [p.name for p in folder.iterdir()] == ["worker.json"]


def test_a_finished_job_names_a_listed_machine(hub):
    hub.worker("a", adapters=[Echo()])
    hub.until(lambda: hub.get("/v1/models")["data"])
    code, _, raw = call(hub.port, "POST", "/v1/jobs", {"model": "echo", "input": {"a": 1}}, AUTH)
    assert code == 202, raw
    path = f"/v1/jobs/{json.loads(raw)['id']}"
    out = hub.until(lambda: (o := hub.get(path))["status"] == "completed" and o)
    assert out["machine_id"] == hub.machines()[0]["id"] and out["result"] == {"echo": {"a": 1}}
    assert call(hub.port, "GET", path, None, AUTH)[1]["x-ai-machine"] == out["machine_id"]


# ---- changing a machine from elsewhere ----

def test_rename_is_saved_on_the_machine_and_seen_everywhere(hub):
    w = hub.worker("a", name="PC-A", adapters=[Echo()])
    mid = hub.until(hub.machines)[0]["id"]
    hub.until(lambda: hub.get("/v1/models")["data"])
    code, _, out = hub.patch(mid, {"name": "Máy phòng khách"})
    assert (code, set(out), out["id"], out["name"]) == (200, FIELDS, mid, "Máy phòng khách")
    saved = identity.load_worker(w.home)
    assert (saved["name"], saved["machine_id"]) == ("Máy phòng khách", mid)
    assert [m["name"] for m in hub.machines()] == ["Máy phòng khách"]

    def renamed():
        entry, = hub.get("/v1/models")["data"]
        return [r["machine"] for r in entry["machines"]] == ["Máy phòng khách"]
    hub.until(renamed)  # same machine, same model: no second row under the old name


def test_accept_installs_is_saved_on_the_machine(hub):
    w = hub.worker("a")
    mid = hub.until(hub.machines)[0]["id"]
    code, _, out = hub.patch(mid, {"accept_installs": False})
    assert (code, out["accept_installs"]) == (200, False)
    assert identity.load_worker(w.home)["accept_installs"] is False
    hub.until(lambda: hub.machines()[0]["accept_installs"] is False)


def test_an_offline_machine_is_not_changed(hub):
    w = hub.worker("a", name="PC-A")
    mid = hub.until(hub.machines)[0]["id"]
    hub.stop(w)
    before = (w.home / "worker.json").read_bytes()
    for _ in range(2):  # right away (nobody answers) and after the registry gave up on it
        code, _, out = hub.patch(mid, {"name": "PC-B"})
        assert (code, out["error"]["reason"]) == (503, "machine_offline") and "PC-A" in out["error"]["message"]
        time.sleep(TTL + 0.3)
    assert (w.home / "worker.json").read_bytes() == before


def test_no_such_machine(hub):
    for mid in ("f" * 32, "nobody"):
        code, _, out = hub.patch(mid, {"name": "x"})
        assert (code, out["error"]["reason"], out["error"]["details"]) == (404, "no_such_machine", {})


@pytest.mark.parametrize("name", ["", "   ", "x" * 41, "a\nb", "a\x00b", "a\x7fb", 5, None])
def test_a_bad_name_is_refused(hub, name):
    w = hub.worker("a", name="PC-A")
    mid = hub.until(hub.machines)[0]["id"]
    code, _, out = hub.patch(mid, {"name": name})
    assert (code, out["error"]["reason"]) == (422, "bad_name")
    assert identity.load_worker(w.home)["name"] == "PC-A"


@pytest.mark.parametrize("body", [b"{", b"[1]", b"{}", b'{"accept_installs": "yes"}', b'{"machine_id": "x"}',
                                  b'{"name": "x", "models_dir": "y"}'])
def test_a_bad_change_is_refused(hub, body):
    w = hub.worker("a", name="PC-A")
    mid = hub.until(hub.machines)[0]["id"]
    before = (w.home / "worker.json").read_bytes()
    code, _, out = hub.patch(mid, body)
    assert (code, out["error"]["reason"]) == (422, "bad_request")
    assert (w.home / "worker.json").read_bytes() == before


def test_a_change_without_the_key_changes_nothing(hub):
    w = hub.worker("a", name="PC-A")
    mid = hub.until(hub.machines)[0]["id"]
    assert hub.patch(mid, {"name": "PC-B"}, {})[0] == 401
    assert identity.load_worker(w.home)["name"] == "PC-A"


def test_forty_characters_are_a_name():
    assert identity.valid_name("ă" * 40) and not identity.valid_name("ă" * 41)


def test_worker_json_is_created_once(tmp_path):
    first = identity.load_worker(tmp_path)
    assert first == identity.load_worker(tmp_path) and first["v"] == 1 and first["adapters"] is None
    assert first["models_dir"] == str(tmp_path / "models") and first["accept_installs"] is True
    assert identity.save_worker({"name": "PC-A"}, tmp_path) == {**first, "name": "PC-A"}
    assert [p.name for p in tmp_path.iterdir()] == ["worker.json"]  # no half-written leftovers


# ---- measuring ----

@pytest.mark.parametrize("peer,via", [("100.64.0.1", "tailscale"), ("100.127.255.254", "tailscale"),
                                      ("100.128.0.1", "lan"), ("192.168.1.5", "lan"), ("127.0.0.1", "lan")])
def test_via_is_the_address_connected_to(peer, via):
    writer = SimpleNamespace(get_extra_info=lambda what: (peer, 4222) if what == "peername" else None)
    assert worker.via(SimpleNamespace(_transport=SimpleNamespace(_io_writer=writer))) == via


def test_the_nvidia_card_is_named(monkeypatch):
    asked = []
    monkeypatch.setattr(vram, "CMD", ["nvidia-smi", "x"])
    monkeypatch.setattr(core, "output", lambda cmd, timeout: asked.append(cmd) or b"NVIDIA GeForce RTX 4080\nother\n")
    assert vram.card() == ("NVIDIA GeForce RTX 4080", "cuda")
    assert asked == [["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"]]


VM_STAT = b"""Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                              %d.
Pages active:                            900000.
Pages inactive:                           64000.
Pages speculative:                        64000.
Pages wired down:                        100000.
"""


def fake_mac(monkeypatch, wired, free_pages):
    """A Mac with 36 GB: fake sysctl and vm_stat, no nvidia-smi. Not measured on a real Mac."""
    answers = {"hw.memsize": str(36 * 2 ** 30), "iogpu.wired_limit_mb": wired,
               "machdep.cpu.brand_string": "Apple M3 Max"}

    def output(cmd, timeout):
        if cmd[0] == "vm_stat":
            return VM_STAT % free_pages
        if cmd[0] == "sysctl" and answers.get(cmd[-1]) is not None:
            return (answers[cmd[-1]] + "\n").encode()
        raise OSError(f"no {cmd[0]}")
    monkeypatch.setattr(vram, "apple", lambda: True)
    monkeypatch.setattr(core, "output", output)


@pytest.mark.parametrize("wired,free_pages,want", [
    ("0", 2_000_000, (24576, 24576)),      # no limit set: two thirds of the RAM, not all of it
    ("28000", 2_000_000, (28000, 28000)),
    (None, 2_000_000, (24576, 24576)),     # an older macOS without that setting
    ("0", 64_000, (24576, 3000)),          # less RAM left than the GPU may use
])
def test_an_apple_chip_reports_the_shared_memory_the_gpu_may_use(monkeypatch, wired, free_pages, want):
    fake_mac(monkeypatch, wired, free_pages)
    assert asyncio.run(vram.measure()) == want
    assert vram.card() == ("Apple M3 Max", "metal")


def test_no_card_and_no_apple_chip_is_no_gpu(monkeypatch):
    monkeypatch.setattr(vram, "apple", lambda: False)
    assert vram.card() is None and asyncio.run(vram.measure()) is None
