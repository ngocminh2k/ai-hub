"""add-model-install tasks 3.3 to 3.6 and 4.2: a link becomes a model on the right machine and stays there. Real router,
registry and nats-server; every machine is a real worker process (tests/install_rig.py) that a test may kill."""
import asyncio, contextlib, json, os, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import nats
import pytest
from nats.js.errors import NotFoundError

from test_router import AUTH, KEY  # first: it puts gateway/ on the path
import d3_gateway
import install_rig
import models_admin
import router
from fakes import call, free_port, serve
from hub import core, hf, identity, models, placement, runner
from hub.registry import Registry
from test_appchannel import Nats
from test_fetch import CDN, COMMIT, TOKEN, hf_server  # noqa: F401 (hf_server is a fixture)
from test_runner import alive
from tlshub import need_nats

CERT = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
REPO, FILE, NAME = "org/tiny-GGUF", "tiny-Q4_K_M.gguf", "tiny-q4-k-m"
DATA = b"x" * 300_000
HEAD = "bytes=0-65535"
ADMIN = "/v1/admin/models"


class Machine:
    def __init__(self, hub, name, **settings):
        self.hub, self.name, self.p = hub, name, None
        self.home = hub.tmp / f"home{len(hub.machines)}"
        self.home.mkdir()
        (self.home / "hub-cert.pem").write_text(CERT)
        self.id = identity.save_worker({"name": name, **settings}, self.home)["machine_id"]
        self.models, self.log = Path(identity.load_worker(self.home)["models_dir"]), self.home / "log.txt"
        hub.machines.append(self)

    def start(self):
        with self.log.open("a") as log:
            self.p = subprocess.Popen([sys.executable, install_rig.__file__, self.hub.nats.url, str(self.hub.hf_port),
                                       str(self.home)], stdout=log, stderr=log)
        self.hub.until(lambda: self.row()["online"], self)
        return self

    def row(self):
        return next(m for m in self.hub.get("/v1/machines")["machines"] if m["id"] == self.id)

    def kill(self):
        """As when the power goes."""
        if self.p:
            self.p.kill()
            self.p.wait()
            self.p = None
        for pids in self.home.glob("tools/llama.cpp/*/pids"):  # on Windows they end with the worker
            for pid in map(int, pids.read_text().split()):
                if os.name != "nt" and alive(pid):
                    os.kill(pid, 9)

    def off(self):
        self.kill()
        self.hub.until(lambda: not self.row()["online"], self)

    def hold(self, what):
        (self.home / f"hold-{what}").touch()

    def held(self, what):
        self.hub.until((self.home / f"at-{what}").exists, self)

    def let_go(self, what):
        (self.home / f"hold-{what}").unlink()

    def folders(self):
        return sorted(p for p in self.models.glob("*") if (p / models.MARK).exists()) if self.models.exists() else []


class Hub:
    def __init__(self, tmp, fake, port):
        self.tmp, self.fake, self.port, self.hf_port = tmp, fake, port, fake.server.server_address[1]
        self.machines, self.nats = [], Nats(tmp / "store")
        self.nats.start()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def do(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(30)

    async def start(self):
        self.nc = await nats.connect(self.nats.url)
        await Registry(self.nc, ttl=1.0).start()
        await self.nc.flush()

    def machine(self, name="PC-A", **settings):
        return Machine(self, name, **settings).start()

    def ask(self, method, path, body=None, headers=AUTH):
        code, _, raw = call(self.port, method, path, body, headers)
        return code, json.loads(raw) if raw else None

    def get(self, path):
        code, out = self.ask("GET", path)
        assert code == 200, out
        return out

    def refused(self, *request):
        code, out = self.ask(*request)
        assert code >= 400, out
        return code, out["error"]["reason"], out["error"].get("details") or {}

    def until(self, check, *machines, seconds=20):
        end, seen = time.monotonic() + seconds, None
        while True:
            try:
                if seen := check():
                    return seen
            except (AssertionError, LookupError, StopIteration, OSError, TypeError, NotFoundError) as e:
                seen = repr(e)
            if time.monotonic() > end:
                logs = "\n".join(f"--- {m.name}\n{m.log.read_text()[-3000:]}" for m in self.machines if m.log.exists())
                pytest.fail(f"never: {seen}\n{self.ask('GET', ADMIN)}\n{logs}")
            time.sleep(0.03)

    def publish(self, repo=REPO, **files):
        """A repository on the fake Hugging Face; files: {name: bytes}"""
        files = files.get("files") or {FILE: DATA}
        entries = [self.fake.entry(path, data) for path, data in files.items()]
        body = {"id": repo, "sha": COMMIT, "author": "org", "cardData": {"license": "mit"}, "siblings": [
            {"rfilename": e["path"], "size": e["bytes"], "lfs": {"sha256": e["sha256"]}} for e in entries]}
        for rev in ("main", COMMIT):
            self.fake.routes["huggingface.co", f"/api/models/{repo}/revision/{rev}?blobs=true"] = (
                200, {}, json.dumps(body).encode())
        return body

    def install(self, repo=REPO, **more):
        code, out = self.ask("POST", ADMIN, {"repo": repo, "commit": COMMIT, **more})
        assert code == 202, out
        return out

    def model(self, name=NAME):
        return next((m for m in self.get(ADMIN)["models"] if m["name"] == name), None)

    def ready(self, name=NAME, on=None):
        """Until the model is ready (on this machine)."""
        def look():
            m = self.model(name)
            return m["state"] == "ready" and not m["move"] and (not on or m["machine"]["id"] == on.id) and m
        return self.until(look)

    def failed(self, code, name=NAME):
        return self.until(lambda: (m := self.model(name))["state"] == "failed" and m["error"]["code"] == code and m)

    def remove(self, name=NAME):
        code, out = self.ask("DELETE", f"{ADMIN}/{name}?rev={self.model(name)['rev']}")
        assert code == 202, out

    def change(self, name=NAME, **what):
        code, out = self.ask("PATCH", f"{ADMIN}/{name}", {"rev": self.model(name)["rev"], **what})
        assert code == 202, out
        return out

    def chat(self, text="hi", name=NAME):
        code, out = self.ask("POST", "/v1/chat/completions", {"model": name, "messages": [
            {"role": "user", "content": text}]})
        return code == 200 and json.loads(out["choices"][0]["message"]["content"])["echo"] == text

    def catalog(self):
        return [m["id"] for m in self.get("/v1/models")["data"]]

    def gone(self, *machines, name=NAME):
        """Until nothing of the model is left: not in a list, on a disk or in what the machines say."""
        self.until(lambda: name not in self.catalog() and not self.model(name))
        for m in machines:
            self.until(lambda: not m.folders() and not self.keys(f"have.{m.id}."))

    def keys(self, prefix):
        async def look():
            return {k: v async for news in models.follow(self.nc, ">", 0) for k, v in news.items()
                    if k.startswith(prefix)}
        return self.do(look())

    def put(self, key, value):
        async def write():
            await (await self.nc.jetstream().key_value(models.BUCKET)).put(key, core.enc(value))
        self.do(write())

    def lose_bucket(self):
        self.do(self.nc.jetstream().delete_key_value(models.BUCKET))

    def router_dies(self):
        d3_gateway.LINK.close()

    def fetched(self):
        """The ranges in which machines asked for weights (the hub asks only for the first bytes)."""
        return [h.get("range") for _, path, h in self.fake.log if "/blob/" in path and h.get("range") != HEAD]

    def stop(self):
        for m in self.machines:
            m.kill()
        with contextlib.suppress(Exception):
            self.do(self.nc.close())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.nats.kill()


@pytest.fixture
def hub(monkeypatch, tmp_path, isolated_hub, hf_server):
    need_nats()
    (isolated_hub / "hub-cert.pem").write_text(CERT)
    hf._cache.clear()
    program = install_rig.runner_zip()
    entry = hf_server.entry("runner", program)
    url = "https://github.com/x/llama.zip"
    hf_server.routes["github.com", "/x/llama.zip"] = 200, {}, program
    file = [{"url": url, "bytes": entry["bytes"], "sha256": entry["sha256"]}]
    (tmp_path / "tools.json").write_text(json.dumps({
        "llama.cpp": {"version": "b1", "files": {"windows-cpu": file}},
        "uv": {"version": "1", "files": {"windows": file, "macos": file}}}))
    monkeypatch.setattr(models, "RECIPES", tmp_path / "recipes")
    monkeypatch.setattr(models_admin, "LOOK", 0.5)
    monkeypatch.setattr(placement, "DISK_SPARE", 1)
    monkeypatch.setattr(placement, "RUNNER", 1)
    monkeypatch.setattr(router, "KEY", KEY)
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(router, "MUSE_URL", f"http://127.0.0.1:{free_port()}")
    with serve(router.H) as port:
        h = Hub(tmp_path, hf_server, port)

        async def connect():
            return await nats.connect(h.nats.url)
        monkeypatch.setattr(core, "connect", connect)
        h.do(h.start())
        h.publish()
        try:
            yield h
        finally:
            h.router_dies()
            h.stop()


# ---- installing (3.4) ----

def test_a_link_becomes_a_model_that_answers(hub):
    a = hub.machine()
    code, seen = hub.ask("POST", f"{ADMIN}/inspect", {"source": f"https://huggingface.co/{REPO}"})
    option, = seen["options"]
    assert (code, seen["commit"], seen["runner"], seen["suggested_name"]) == (200, COMMIT, "llama", NAME)
    assert option["selected"] and option["suggested_machine"] == a.id and option["why"] == "only_eligible"
    assert option["machines"][0]["eligible"] and option["machines"][0]["cpu"]
    assert not any("/blob/" in path and "range" not in h for _, path, h in hub.fake.log)  # no weights yet
    a.hold("verify")
    m = hub.install()
    assert (m["name"], m["state"], m["machine"]["id"], m["move"]) == (NAME, "pending", a.id, None)
    a.held("verify")
    hub.until(lambda: hub.model()["state"] == "preparing")
    now = hub.model()
    assert now["bytes_done"] == now["bytes_total"] == now["runner_bytes"] + len(DATA) > len(DATA)
    assert NAME not in hub.catalog()
    a.hold("test")
    a.let_go("verify")
    hub.until(lambda: hub.model()["state"] == "testing")
    a.let_go("test")
    m = hub.ready()
    assert m["error"] is None and m["bytes_done"] == m["bytes_total"] == len(DATA) and m["runner_bytes"] == 0
    have = json.loads(hub.keys(f"have.{a.id}.")[f"have.{a.id}.{NAME}"])
    assert have["vram_mb"] > 0 and set(have) == {"v", "name", "install_id", "rev", "state", "bytes_done",
                                                 "bytes_total", "runner_bytes", "vram_mb", "error", "ts"}
    hub.until(lambda: NAME in hub.catalog())
    assert hub.until(lambda: hub.chat("xin chào"))
    folder, = a.folders()
    assert folder.name == f"{NAME}-{m['install_id'][:8]}-{a.id[:8]}" and (folder / FILE).read_bytes() == DATA


def test_an_embedding_model(hub):
    hub.publish("org/bert-GGUF", files={"bert-f16.gguf": b"y" * 1000})
    route = "huggingface.co", f"/api/models/org/bert-GGUF/revision/{COMMIT}?blobs=true"
    body = {**json.loads(hub.fake.routes[route][2]), "pipeline_tag": "feature-extraction"}
    hub.fake.routes[route] = 200, {}, json.dumps(body).encode()
    hub.machine()
    assert hub.install("org/bert-GGUF")["kind"] == "embedding"
    hub.ready("bert-f16")


def half_way(hub):
    """The first download breaks at 100 000 bytes; the second one waits until the returned event is set."""
    go, first = threading.Event(), []

    def blob(headers):
        if headers.get("Range") == HEAD:
            pass
        elif not first:
            first.append(1)
            hub.fake.cut = 100_000
        else:
            go.wait(20)
        return hub.fake.ranged(DATA, headers)
    hub.fake.routes["us.aws.cdn.hf.co", f"/blob/{FILE}"] = blob
    return go


def test_killed_while_downloading_it_goes_on_where_it_was(hub):
    a, go = hub.machine(), half_way(hub)
    hub.install()
    hub.until(lambda: (m := hub.model())["state"] == "downloading" and m["error"]["code"] == "network")
    hub.until(lambda: hub.fetched()[-1:] == ["bytes=100000-"])
    a.kill()
    go.set()
    a.start()
    hub.ready()
    assert set(hub.fetched()) == {None, "bytes=100000-"} and hub.fetched().count(None) == 1


def test_killed_while_one_waits_both_get_installed_one_after_the_other(hub):
    hub.publish("org/second-GGUF", files={"second-Q4_0.gguf": b"y" * 1000})
    a, go = hub.machine(), half_way(hub)
    hub.install()
    hub.until(lambda: hub.model()["state"] == "downloading")
    hub.install("org/second-GGUF")
    hub.until(lambda: hub.keys(f"have.{a.id}.second"))
    time.sleep(0.5)
    assert hub.model("second-q4-0")["state"] == "pending"
    a.kill()
    a.start()
    go.set()
    hub.ready()
    hub.ready("second-q4-0")


@pytest.mark.parametrize("what", ["verify", "test"])
def test_killed_while_preparing_or_testing_nothing_is_fetched_again(hub, what):
    a = hub.machine()
    a.hold(what)
    hub.install()
    a.held(what)
    hub.until(lambda: hub.model()["state"] == {"verify": "preparing", "test": "testing"}[what])
    a.kill()
    a.let_go(what)
    hub.router_dies()
    a.start()
    hub.ready()
    assert hub.fetched() == [None] and hub.until(hub.chat)


def test_the_others_go_on_while_one_is_installed_and_that_can_be_called_off(hub):
    hub.publish("org/second-GGUF", files={"second-Q4_0.gguf": b"y" * 1000})
    a, go = hub.machine(), half_way(hub)
    hub.install("org/second-GGUF")
    second = hub.ready("second-q4-0")
    assert second["bytes_total"] == 1000
    assert hub.install()["bytes_total"] == len(DATA)  # what runs it is here already
    hub.until(lambda: hub.fetched()[-1:] == ["bytes=100000-"])
    assert hub.model()["bytes_total"] == len(DATA) and hub.until(lambda: hub.chat(name="second-q4-0"))
    hub.remove()
    go.set()
    hub.gone()
    hub.until(lambda: [f.name[:6] for f in a.folders()] == ["second"])
    assert hub.chat(name="second-q4-0")


def test_a_ready_model_comes_back_without_a_download_or_a_test(hub):
    a = hub.machine()
    hub.install()
    m = hub.ready()
    a.off()
    code, reason, _ = hub.refused("POST", "/v1/chat/completions", {"model": NAME, "messages": [
        {"role": "user", "content": "x"}]})
    assert code == 503 and not hub.model()["machine"]["online"] and NAME in hub.catalog()
    hub.router_dies()  # the hub restarts too: it still knows whose model it is
    assert hub.model()["machine"] == {"id": a.id, "name": "PC-A", "online": False}
    a.hold("test")
    asked = len(hub.fake.log)
    a.start()
    assert hub.until(hub.chat) and hub.ready()["install_id"] == m["install_id"] and len(hub.fake.log) == asked


def test_a_failed_install_stays_failed_until_it_is_tried_again(hub):
    hub.publish(files={FILE: b"exit"})
    a = hub.machine()
    m = hub.install()
    m = hub.failed("load_failed")
    assert "line 29" in m["error"]["message"] and "alice" not in m["error"]["message"]
    tests = len((a.home / "tools/llama.cpp/b1-windows-cpu/pids").read_text().split())
    a.kill()
    a.start()
    time.sleep(2)
    assert hub.failed("load_failed") and NAME not in hub.catalog()
    assert len((a.home / "tools/llama.cpp/b1-windows-cpu/pids").read_text().split()) == tests
    hub.change(retry=True)
    hub.until(lambda: len((a.home / "tools/llama.cpp/b1-windows-cpu/pids").read_text().split()) == tests + 1)
    hub.failed("load_failed")


def test_a_full_disk_says_what_is_missing_and_goes_on_later(hub):
    a, _ = hub.machine(), half_way(hub)
    route = hub.fake.routes["us.aws.cdn.hf.co", f"/blob/{FILE}"]

    def filled(headers):
        if headers.get("Range") != HEAD:
            (a.home / "free").write_text("1000")
        return route(headers)
    hub.fake.routes["us.aws.cdn.hf.co", f"/blob/{FILE}"] = filled
    hub.install()
    assert "MB more free disk space" in hub.failed("disk_full")["error"]["message"]
    del hub.fake.routes["us.aws.cdn.hf.co", f"/blob/{FILE}"]
    (a.home / "free").unlink()
    hub.change(retry=True)
    hub.ready()
    assert hub.fetched() == [None, "bytes=100000-"]


def test_a_damaged_file_is_deleted_and_not_loaded(hub):
    a = hub.machine()
    hub.fake.files[FILE] = b"z" * len(DATA)
    hub.install()
    assert FILE in hub.failed("hash_mismatch")["error"]["message"]
    folder, = a.folders()
    assert [p.name for p in folder.iterdir()] == [models.MARK]
    hub.fake.files[FILE] = DATA
    hub.change(retry=True)
    hub.ready()


def test_a_redirect_out_of_huggingface_is_a_network_error_that_heals(hub):
    hub.machine()
    route = "huggingface.co", f"/{REPO}/resolve/{COMMIT}/{FILE}"
    hub.fake.routes[route] = 302, {"Location": "https://evil.example/login"}, b""
    hub.install()
    m = hub.until(lambda: (m := hub.model())["error"] and m)
    assert m["state"] == "downloading" and m["error"]["code"] == "network"
    del hub.fake.routes[route]
    hub.ready()


def test_the_commit_that_was_looked_at_is_installed(hub):
    hub.machine()
    hub.fake.routes["huggingface.co", f"/api/models/{REPO}/revision/main?blobs=true"] = 500, {}, b""  # a new version
    hub.install()
    hub.ready()
    assert all(COMMIT in path for host, path, _ in hub.fake.log if host == "huggingface.co")


def test_a_recipe_gets_its_own_python_and_is_killed_while_that_is_made(hub):
    weights = hub.fake.entry("w.bin", b"w" * 5000)
    folder = hub.tmp / "recipes" / "scorer"
    folder.mkdir(parents=True)
    (folder / "recipe.json").write_text(json.dumps({
        "v": 1, "name": "scorer", "title": "Scorer", "repo": "org/scorer", "commit": COMMIT, "kind": "local",
        "files": [{"repo": "org/weights", "commit": COMMIT, **weights}], "python": "3.12", "gpu": ["cpu"],
        "vram_mb": 10, "actions": ["score"], "license": "mit", "commercial": True,
        "test": {"action": "score", "input": {"n": 1}}}))
    (folder / "requirements.lock").write_text("")
    (folder / "serve.py").write_text(
        "import json, os, sys\nprint(json.dumps({'ready': True, 'device': 'cpu'}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    size = os.path.getsize(os.path.join(os.environ['AI_HUB_WEIGHTS'], 'org--weights', 'w.bin'))\n"
        "    print(json.dumps({'ok': True, 'n': json.loads(line)['n'], 'size': size}), flush=True)\n")
    a = hub.machine()
    recipe, = hub.get(ADMIN)["recipes"]
    assert recipe == {"name": "scorer", "title": "Scorer", "repo": "org/scorer", "license": "mit", "commercial": True,
                      "vram_mb": 10, "download_bytes": 5000, "installed": False}
    a.hold("env")
    hub.install("org/scorer")
    a.held("env")
    hub.until(lambda: hub.model("scorer")["state"] == "preparing")
    a.kill()
    a.let_go("env")
    a.start()
    hub.ready("scorer")
    job = hub.until(lambda: (j := hub.ask("POST", "/v1/jobs", {"model": "scorer", "action": "score", "input": {
        "n": 7}}))[0] < 300 and j[1])  # from its first heartbeat on
    done = hub.until(lambda: (j := hub.get(f"/v1/jobs/{job['id']}"))["status"] == "completed" and j)
    assert '"n": 7' in json.dumps(done) and '"size": 5000' in json.dumps(done)
    assert hub.get(ADMIN)["recipes"][0]["installed"]


# ---- orders (3.3) ----

def test_nobody_else_gets_the_model(hub):
    a, b = hub.machine("PC"), hub.machine("PC")  # two machines with one name
    m = hub.install(machine=b.id)
    hub.ready(on=b)
    assert not a.folders() and len(b.folders()) == 1 and not hub.keys(f"have.{a.id}.")
    assert m["machine"]["id"] == b.id


def test_an_order_of_another_hub_or_an_old_one_does_nothing(hub):
    a = hub.machine()
    hub.install()
    m = hub.ready()
    order = json.loads(hub.keys("want.")[f"want.{NAME}"])
    for wrong in ({**order, "hub_id": "f" * 16, "deleted": True, "rev": m["rev"] + 5},
                  {**order, "deleted": True, "rev": m["rev"] - 5},
                  {**order, "deleted": "yes", "rev": m["rev"] + 5}):
        hub.put(f"want.{NAME}", wrong)
        hub.until(lambda: json.loads(hub.keys("want.")[f"want.{NAME}"]) == order)  # the hub writes the right one again
        time.sleep(0.3)
        assert len(a.folders()) == 1 and hub.chat()
    hub.put("want.foreign", {**order, "hub_id": "f" * 16, "name": "foreign"})
    time.sleep(2)
    assert len(a.folders()) == 1 and not hub.model("foreign")


def test_two_machines_share_a_folder_for_models(hub):
    shared = str(hub.tmp / "shared")
    a, b = hub.machine("A", models_dir=shared), hub.machine("B", models_dir=shared)
    hub.install(machine=a.id)
    hub.ready(on=a)
    hub.change(machine=b.id)
    hub.ready(on=b)
    hub.until(lambda: [f.name[-8:] for f in b.folders()] == [b.id[:8]])
    assert hub.until(hub.chat)


def test_a_lost_bucket_removes_nothing_and_comes_back(hub):
    a = hub.machine()
    hub.install()
    m = hub.ready()
    hub.lose_bucket()
    assert hub.until(hub.chat)
    hub.until(lambda: hub.keys("want.") and hub.keys("have."))
    assert hub.ready()["install_id"] == m["install_id"] and len(a.folders()) == 1 and hub.chat()


def test_with_no_hub_to_ask_a_model_that_was_ready_serves_and_stays(hub, isolated_hub):
    """Bucket and file are both lost: no machine deletes anything."""
    a = hub.machine()
    hub.install()
    hub.ready()
    file = isolated_hub / "models.json"
    hub.until(lambda: json.loads(file.read_text())["ready"])  # the last write: a later one would bring the file back
    hub.router_dies()
    file.unlink()
    hub.lose_bucket()
    a.kill()
    a.start()
    hub.router_dies()
    time.sleep(3)
    assert len(a.folders()) == 1 and not hub.model()
    m = hub.install()  # the same model again: what the machine has goes, the new one comes
    hub.ready()
    hub.until(lambda: [f.name[-17:-9] for f in a.folders()] == [m["install_id"][:8]])


def test_a_removed_model_does_not_come_back_when_the_bucket_is_lost(hub):
    a = hub.machine()
    hub.install()
    hub.ready()
    a.off()
    hub.remove()
    hub.router_dies()
    hub.lose_bucket()
    a.start()
    time.sleep(0.3)
    hub.get(ADMIN)  # the router is back
    hub.gone(a)
    time.sleep(2)
    hub.gone(a)


def test_a_new_host_with_an_old_copy_of_the_orders_learns_from_the_machines(hub, monkeypatch):
    a = hub.machine()
    hub.publish("org/second-GGUF", files={"second-Q4_0.gguf": b"y" * 1000})
    hub.install()
    hub.ready()
    old = core.read("models.json")  # it waits while the router replaces the file
    second = hub.install("org/second-GGUF")  # after the backup
    hub.ready("second-q4-0")
    hub.remove()                             # that too
    hub.gone()
    hub.until(lambda: len(a.folders()) == 1)
    hub.router_dies()
    hub.lose_bucket()
    core.save("models.json", old)
    heard, deaf = models_admin.Book._heard, [True]  # the machines correct the old copy only after it was seen
    monkeypatch.setattr(models_admin.Book, "_heard", lambda book, *news: not deaf and heard(book, *news))
    assert hub.model() is not None  # what the old copy says
    deaf.clear()
    hub.until(lambda: not hub.model())
    hub.until(lambda: hub.model("second-q4-0")["install_id"] == second["install_id"])
    time.sleep(1)
    assert len(a.folders()) == 1 and not hub.model() and hub.chat(name="second-q4-0")


def test_an_older_host_does_not_replace_a_newer_order_in_the_bucket(hub, isolated_hub):
    hub.machine()
    hub.install()
    hub.ready()
    old = core.read("models.json")  # it waits while the router replaces the file
    hub.remove()
    hub.gone()
    hub.router_dies()
    core.save("models.json", old)
    assert hub.model() is None and json.loads((isolated_hub / "models.json").read_text())["orders"][NAME]["deleted"]


# ---- removing and moving (3.5) ----

def put_job(hub, install):
    """A job that waits for this install -> its id"""
    return d3_gateway.LINK.run(lambda nc: _put(nc, install))[0]


async def _put(nc, install):
    return await (await d3_gateway.LINK.desk(nc)).put(
        install, "test", {"action": "chat", "payload": {"messages": [{"role": "user", "content": "x"}]}},
        model=NAME, install_id=install)


def removed(hub, job):
    out = hub.get(f"/v1/jobs/{job}")
    return out["status"] == "failed" and "model_removed" in json.dumps(out)


def test_a_removed_model_leaves_nothing_and_its_jobs_say_why(hub):
    a = hub.machine()
    m = hub.install()
    hub.ready()
    link = a.folders()[0] / "link"
    keep = hub.tmp / "keep"
    keep.mkdir()
    (keep / "file").touch()
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(keep)], check=True, capture_output=True)
    else:
        link.symlink_to(keep)
    a.off()
    job = put_job(hub, m["install_id"])
    hub.remove()
    hub.until(lambda: removed(hub, job))
    assert NAME not in hub.catalog() and len(a.folders()) == 1  # it is off
    a.start()
    hub.gone(a)
    assert (keep / "file").exists()  # a link is not followed
    assert hub.refused("DELETE", f"{ADMIN}/{NAME}?rev=1")[:2] == (404, "no_such_model")


def test_the_router_dies_in_the_middle_of_a_removal(hub, monkeypatch):
    a = hub.machine()
    m = hub.install()
    hub.ready()
    a.off()
    job, rev = put_job(hub, m["install_id"]), hub.model()["rev"]

    save, sweep = models_admin.Book._save, models_admin.Book._sweep

    async def saved_then_dead(self, orders):
        await save(self, orders)
        raise ConnectionError("the power is gone")
    monkeypatch.setattr(models_admin.Book, "_save", saved_then_dead)
    monkeypatch.setattr(models_admin.Book, "_sweep", lambda self: asyncio.sleep(0))
    assert hub.refused("DELETE", f"{ADMIN}/{NAME}?rev={rev}")[:2] == (503, "hub_unreachable")
    hub.router_dies()
    monkeypatch.setattr(models_admin.Book, "_save", save)
    monkeypatch.setattr(models_admin.Book, "_sweep", sweep)
    assert not hub.model()
    hub.until(lambda: removed(hub, job))
    a.start()
    hub.gone(a)


def test_killed_while_removing_the_rest_goes_at_the_next_start(hub):
    a = hub.machine()
    hub.install()
    hub.ready()
    a.hold("wipe")
    hub.remove()
    a.held("wipe")
    assert json.loads(hub.keys("have.")[f"have.{a.id}.{NAME}"])["state"] == "removing"
    a.kill()
    assert len(a.folders()) == 1  # its mark goes last
    a.let_go("wipe")
    a.start()
    hub.gone(a)


def test_removed_and_installed_again_while_the_machine_was_off(hub):
    a = hub.machine()
    first = hub.install()
    hub.ready()
    a.off()
    job = put_job(hub, first["install_id"])
    hub.remove()
    hub.do(asyncio.sleep(0.05))
    fetched = len(hub.fetched())
    # the machine is off: it can still be chosen when it was seen a moment ago
    monkey = models_admin.placement._judge
    models_admin.placement._judge = lambda model, m: monkey(model, {**m, "online": True, "age": 0})
    try:
        second = hub.install()
    finally:
        models_admin.placement._judge = monkey
    assert second["install_id"] != first["install_id"]
    a.start()
    hub.ready()
    hub.until(lambda: [f.name[-17:-9] for f in a.folders()] == [second["install_id"][:8]])
    assert len(hub.fetched()) == fetched + 1 and hub.until(lambda: removed(hub, job))


def test_the_old_machine_serves_until_the_new_one_is_ready(hub):
    a, b = hub.machine("A"), hub.machine("B")
    m = hub.install(machine=a.id)
    hub.ready(on=a)
    b.hold("test")
    out = hub.change(machine=b.id)
    assert (out["machine"]["id"], out["move"]["machine"]["id"]) == (a.id, b.id)
    b.held("test")
    hub.router_dies()  # in the middle of the move
    hub.until(lambda: hub.model()["move"]["state"] == "testing")
    assert hub.chat() and len(a.folders()) == 1
    b.let_go("test")
    hub.ready(on=b)
    hub.until(lambda: not a.folders() and not hub.keys(f"have.{a.id}."))
    assert hub.until(hub.chat) and hub.model()["install_id"] == m["install_id"]


def test_the_new_machine_fails_and_the_move_is_given_up(hub):
    a, b = hub.machine("A"), hub.machine("B")
    hub.install(machine=a.id)
    hub.ready(on=a)
    (b.home / "free").write_text("1000")
    hub.change(machine=b.id)
    hub.until(lambda: hub.model()["move"]["error"]["code"] == "disk_full")
    assert hub.model()["state"] == "ready" and hub.chat()
    hub.change(retry=True)
    hub.until(lambda: hub.model()["move"]["error"]["code"] == "disk_full")
    out = hub.change(machine=a.id)
    assert out["move"] is None
    hub.until(lambda: not b.folders() and not hub.keys(f"have.{b.id}."))
    assert hub.ready(on=a) and hub.chat()


def test_a_move_away_from_a_machine_that_is_off(hub):
    a, b = hub.machine("A"), hub.machine("B")
    hub.install(machine=a.id)
    hub.ready(on=a)
    a.off()
    job = put_job(hub, hub.model()["install_id"])
    hub.change(machine=b.id)
    hub.ready(on=b)
    assert hub.until(lambda: hub.get(f"/v1/jobs/{job}")["status"] == "completed")  # what waited runs on B
    a.start()
    hub.until(lambda: not a.folders())
    assert hub.until(hub.chat)


def test_moved_away_and_straight_back(hub):
    a, b = hub.machine("A"), hub.machine("B")
    hub.install(machine=b.id)
    hub.ready(on=b)
    b.hold("wipe")
    hub.change(machine=a.id)
    hub.ready(on=a)
    b.held("wipe")
    hub.change(machine=b.id)  # what B said before is about the time before the move
    time.sleep(1.2)
    assert hub.model()["machine"]["id"] == a.id and hub.chat()
    b.let_go("wipe")
    hub.ready(on=b)
    assert hub.until(hub.chat)


def test_removed_in_the_middle_of_a_move_both_machines_delete_it(hub):
    a, b = hub.machine("A"), hub.machine("B")
    hub.install(machine=a.id)
    hub.ready(on=a)
    b.hold("test")
    hub.change(machine=b.id)
    b.held("test")
    hub.remove()
    b.let_go("test")
    hub.gone(a, b)


# ---- the token, and an owner who says no (3.6) ----

def needs_token(hub):
    route = "huggingface.co", f"/{REPO}/resolve/{COMMIT}/{FILE}"
    hub.fake.routes[route] = lambda h: (
        (302, {"Location": f"{CDN}/blob/{FILE}"}, b"") if h.get("Authorization") == f"Bearer {TOKEN}"
        else (401, {}, b""))


def test_one_token_for_every_machine_and_it_stays_a_secret(hub, isolated_hub, capfd):
    needs_token(hub)
    a = hub.machine()
    hub.install()
    hub.failed("gated")
    hub.router_dies()  # nobody to ask for the token now: that is no reason to give up
    order = json.loads((isolated_hub / "models.json").read_text())["orders"][NAME]
    hub.put(f"want.{NAME}", {**order, "rev": order["rev"] + 1})
    hub.until(lambda: b'"network"' in hub.keys(f"have.{a.id}.")[f"have.{a.id}.{NAME}"])
    hub.failed("gated")
    assert hub.get(ADMIN)["hf_token"] is False
    assert hub.ask("PUT", "/v1/admin/hf-token", {"token": TOKEN}) == (204, None)
    listed = hub.get(ADMIN)
    assert listed["hf_token"] is True and TOKEN not in json.dumps(listed)
    hub.change(retry=True)
    hub.ready()
    assert (isolated_hub / "hf-token.txt").read_text() == TOKEN
    hub.machines[0].kill()
    hub.router_dies()
    hub.do(hub.nc.close())
    hub.nats.kill()  # so that all of its store is on the disk
    held = [p for root in (a.home, hub.tmp / "store") for p in root.rglob("*") if p.is_file()]
    assert len(held) > 10 and not [p for p in held if TOKEN.encode() in p.read_bytes()]
    out, err = capfd.readouterr()
    assert TOKEN not in out + err + a.log.read_text()
    hub.nats.start()


def test_the_token_can_be_deleted_and_nonsense_is_refused(hub, isolated_hub):
    for body in (None, {}, {"token": ""}, {"token": "a b"}, {"token": 5}, {"token": "x", "more": 1}):
        assert hub.refused("PUT", "/v1/admin/hf-token", body)[:2] == (422, "bad_request")
    assert hub.ask("PUT", "/v1/admin/hf-token", {"token": TOKEN})[0] == 204
    assert hub.ask("DELETE", "/v1/admin/hf-token")[0] == 204 and not (isolated_hub / "hf-token.txt").exists()
    assert hub.ask("DELETE", "/v1/admin/hf-token")[0] == 204


def test_a_machine_that_takes_no_orders_keeps_the_models_it_has(hub):
    a = hub.machine()
    hub.install()
    hub.ready()
    assert hub.ask("PATCH", f"/v1/admin/machines/{a.id}", {"accept_installs": False})[0] == 200
    hub.publish("org/second-GGUF", files={"second-Q4_0.gguf": b"y" * 1000})
    code, reason, more = hub.refused("POST", ADMIN, {"repo": "org/second-GGUF", "commit": COMMIT})
    assert (code, reason, more["machines"][0]["reason"]) == (409, "no_machine", "installs_off")
    a.kill()
    a.start()
    assert hub.ready() and hub.until(hub.chat) and not hub.model("second-q4-0")


# ---- many pages, one hub (4.2) ----

def test_two_installs_at_once_do_not_aim_at_the_same_machine(hub):
    hub.publish("org/second-GGUF", files={"second-Q4_0.gguf": b"y" * 1000})
    hub.machine("A"), hub.machine("B")
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(hub.install, [REPO, "org/second-GGUF"])
    assert one["machine"]["id"] != two["machine"]["id"]
    with ThreadPoolExecutor(2) as pool:  # and of two with one name only one wins
        both = list(pool.map(lambda _: hub.ask("POST", ADMIN, {"repo": REPO, "commit": COMMIT, "name": "same"}), "ab"))
    assert sorted(code for code, _ in both) == [202, 422]


def test_an_old_page_changes_nothing(hub):
    a, b = hub.machine("A"), hub.machine("B")
    hub.install(machine=a.id)
    old = hub.ready()["rev"]
    hub.change(machine=b.id)
    for request in (("DELETE", f"{ADMIN}/{NAME}?rev={old}"), ("PATCH", f"{ADMIN}/{NAME}", {"rev": old, "retry": True}),
                    ("PATCH", f"{ADMIN}/{NAME}", {"rev": old, "machine": a.id})):
        code, reason, more = hub.refused(*request)
        assert (code, reason) == (409, "changed")
        assert more["model"]["name"] == NAME and more["model"]["rev"] > old
    m = hub.ready(on=b)
    with ThreadPoolExecutor(2) as pool:  # two pages that see the same
        both = list(pool.map(lambda x: hub.ask("PATCH", f"{ADMIN}/{NAME}", {"rev": m["rev"], "machine": a.id}), "ab"))
    assert sorted(code for code, _ in both) == [202, 409]
    hub.remove()
    hub.install(machine=b.id)
    assert hub.refused("DELETE", f"{ADMIN}/{NAME}?rev={m['rev']}")[1] == "changed" and hub.model()


def test_what_is_refused_and_why(hub, monkeypatch):
    a = hub.machine()
    order = {"repo": REPO, "commit": COMMIT}
    assert hub.ask("POST", ADMIN, order, {})[0] == 401

    def no(body, path=ADMIN, method="POST"):
        return hub.refused(method, path, body)[:2]
    for name in ("Bad", "-x", "", "muse-x", "flow-x", "x" * 49, "a b"):
        assert no({**order, "name": name}) == (422, "bad_name")
    for wrong in ({"repo": REPO}, {**order, "commit": "main"}, {**order, "more": 1}, {**order, "file": "no.gguf"},
                  {**order, "name": 5}, {**order, "context": 5}, None):
        assert no(wrong) == (422, "bad_request"), wrong
    code, reason, more = hub.refused("POST", ADMIN, {**order, "machine": "f" * 32})
    assert (code, reason) == (409, "not_eligible")
    monkeypatch.setattr(placement, "MARGIN", 10 ** 9)
    code, reason, more = hub.refused("POST", ADMIN, {**order, "machine": a.id})
    assert (code, reason, more["machine"]["reason"]) == (409, "not_eligible", "vram") and more["machine"]["have_mb"] > 0
    code, reason, more = hub.refused("POST", ADMIN, order)
    assert (code, reason, more["machines"][0]["need_mb"] > 10 ** 9) == (409, "no_machine", True)
    assert not hub.keys("want.") and not a.folders()


@pytest.mark.parametrize("source,status,reason", [
    ("https://evil.example/org/x", 422, "bad_source"), ("org/none", 422, "repo_not_found"),
    ("org/slow", 502, "hf_rate_limited"), ("org/broken", 502, "hf_unreachable"), ("org/unsafe", 422, "unsafe_file")])
def test_a_link_that_leads_nowhere(hub, source, status, reason):
    hub.publish("org/unsafe", files={"../x.gguf": b"y"})
    for repo, code in (("org/none", 401), ("org/slow", 429), ("org/broken", 500)):
        hub.fake.routes["huggingface.co", f"/api/models/{repo}/revision/main?blobs=true"] = code, {}, b""
    assert hub.refused("POST", f"{ADMIN}/inspect", {"source": source})[:2] == (status, reason)


def test_a_model_without_a_way_to_run_is_not_installed(hub):
    hub.publish("org/diffusion", files={"model.safetensors": b"y"})
    hub.machine()
    code, seen = hub.ask("POST", f"{ADMIN}/inspect", {"source": "org/diffusion"})
    assert code == 200 and seen["unsupported"]["reason"] == "unknown_type" and seen["options"] == []
    assert seen["unsupported"]["type"] is None  # nothing there says what it is
    code, reason, more = hub.refused("POST", ADMIN, {"repo": "org/diffusion", "commit": COMMIT})
    assert (code, reason, more["unsupported"]["reason"]) == (422, "unsupported", "unknown_type")


def test_changes_that_make_no_sense(hub):
    a = hub.machine()
    assert hub.refused("PATCH", f"{ADMIN}/nothing", {"rev": 1, "retry": True})[:2] == (404, "no_such_model")
    hub.install()
    m = hub.ready()
    assert hub.refused("POST", ADMIN, {"repo": REPO, "commit": COMMIT})[:2] == (422, "name_taken")
    path, rev = f"{ADMIN}/{NAME}", m["rev"]
    assert hub.refused("PATCH", path, {"rev": rev, "retry": True})[:2] == (409, "not_failed")
    assert hub.refused("PATCH", path, {"rev": rev, "machine": "f" * 32})[:2] == (409, "not_eligible")
    for body in ({"rev": rev}, {"rev": rev, "retry": False}, {"rev": str(rev), "retry": True}, {"retry": True},
                 {"rev": rev, "retry": True, "machine": a.id}):
        assert hub.refused("PATCH", path, body)[:2] == (422, "bad_request")
    for query in ("", "?rev=x", "?rev=-1"):
        assert hub.refused("DELETE", path + query)[:2] == (422, "bad_request")
    code, out = hub.ask("PATCH", path, {"rev": rev, "machine": a.id})  # where it is already
    assert (code, out["rev"]) == (202, rev)


def test_a_machine_that_cannot_name_its_hub_is_told_to_pair_again(hub):
    a = Machine(hub, "PC-A")
    (a.home / "hub-cert.pem").unlink()
    a.start()
    _, reason, more = hub.refused("POST", ADMIN, {"repo": REPO, "commit": COMMIT})
    assert (reason, more["machines"][0]["reason"]) == ("no_machine", "pair_again")


def test_without_a_hub_nothing_is_changed(hub, isolated_hub):
    hub.get(ADMIN)
    hub.nats.kill()
    assert hub.refused("POST", ADMIN, {"repo": REPO, "commit": COMMIT})[:2] == (503, "hub_unreachable")
    assert not (isolated_hub / "models.json").exists()
    hub.nats.start()


def test_taking_over_a_model_that_was_set_up_by_hand(hub):
    assert hub.refused("POST", f"{ADMIN}/adopt", {"name": "scorer"})[:2] == (404, "no_such_model")
    folder = hub.tmp / "recipes" / "scorer"
    folder.mkdir(parents=True)
    (folder / "recipe.json").write_text(json.dumps({
        "v": 1, "name": "scorer", "title": "S", "repo": "org/scorer", "commit": COMMIT, "kind": "local", "files": [
            {"repo": "org/w", "commit": COMMIT, **hub.fake.entry("w.bin", b"w")}], "python": "3.12", "gpu": ["cpu"],
        "vram_mb": 10, "actions": ["score"], "license": "mit", "test": {"action": "score"}}))
    a = hub.machine()

    def beat(mid, name):  # of an adapter
        hub.do(hub.nc.publish(f"{core.REG}.announce", core.enc({
            "machine": name, "machine_id": mid, "capability": "scorer", "state": "ready", "actions": ["score"],
            "queue": 2})))
        hub.do(hub.nc.flush())
    beat(a.id, "PC-A"), beat("e" * 32, "OLD")
    code, reason, more = hub.refused("POST", f"{ADMIN}/adopt", {"name": "scorer"})
    assert (code, reason, more["machines"]) == (409, "old_worker", ["OLD"])
    hub.do(hub.nc.close())
    hub.do(hub.start())  # a registry that never heard of the old one
    hub.until(lambda: a.row()["online"])
    beat(a.id, "PC-A")
    d3_gateway.LINK.run(lambda nc: _put(nc, "scorer"))
    assert hub.refused("POST", f"{ADMIN}/adopt", {"name": "scorer"})[:2] == (409, "jobs_waiting")
    d3_gateway.LINK.run(_empty)
    code, out = hub.ask("POST", f"{ADMIN}/adopt", {"name": "scorer"})
    assert (code, out["machine"]["id"], out["kind"]) == (202, a.id, "local")


async def _empty(nc):
    await (await d3_gateway.LINK.desk(nc)).remove("scorer")


# ---- parts that need a graphics card, with a made up one ----

def try_out(answer, card, room=(True,)):
    """What the test of a model on a card of 8000 MB says. card: MB free at each look; room: what _room says."""
    card, room, said = iter(card), iter(room), []

    class Adapter:
        on = device = "cuda"

        async def run(self, action, payload):
            return answer(payload)

    async def go():
        async def free():
            return 8000, next(card)

        async def has_room(install, need, unload):
            assert need == 900 and w.load.locked()
            return next(room)
        w = SimpleNamespace(home=".", vram=free, _room=has_room, load=asyncio.Lock(), whole=None)
        i = models.Installer(w)
        i.have["m"] = {"error": None}

        async def say(name, **news):
            said.append(news["error"] and news["error"]["code"])
            i.have[name].update(news)
        i._say = say
        order = {"name": "m", "vram_mb": 900, "install_id": "a" * 32, "runner": "llama", "kind": "chat", "files": []}
        return await i._test(models._Job(order), Adapter())
    return asyncio.run(go()), said


def fine(payload):
    assert payload["max_tokens"] == 8
    return {"choices": [{"message": {"content": "", "reasoning_content": "hm"}}]}


def test_the_memory_of_the_card_is_measured():
    assert try_out(fine, [6000, 6000, 4500]) == (1500, [])


def test_a_test_waits_for_room_and_says_so(monkeypatch):
    monkeypatch.setattr(models, "ROOM", 0.01)
    assert try_out(fine, [100, 100, 6000, 6000, 4500], [False, False, True]) == (1500, ["out_of_memory", None])


@pytest.mark.parametrize("error,code", [
    (runner.LoadFailed("load_failed: ggml_cuda: out of memory"), "out_of_memory"),
    (runner.LoadFailed("load_failed: unknown model architecture"), "load_failed"),
    (RuntimeError("llama-server answered 500"), "test_failed"), (None, "test_failed")])
def test_why_a_test_failed(error, code):
    def answer(payload):
        if error:
            raise error
        return {"choices": [{"message": {"content": ""}}]}
    with pytest.raises(models.Failed) as e:
        try_out(answer, [6000, 6000, 6000])
    assert e.value.code == code and (code != "out_of_memory" or "900 MB estimated, 6000 MB" in e.value.message)


ORDER = {"v": 1, "hub_id": "a" * 16, "name": "m", "rev": 5, "install_id": "b" * 32, "created": 5, "deleted": False,
         "kind": "chat", "runner": "llama", "recipe": None, "repo": "org/m", "commit": COMMIT,
         "files": [{"path": "m.gguf", "bytes": 5, "sha256": "c" * 64}], "main": "m.gguf", "mmproj": None,
         "context": 8192, "vram_mb": 600, "license": None, "author": "org",
         "machines": [{"id": "d" * 32, "name": "PC"}], "next": None}


def test_an_order_is_checked_field_by_field():
    assert models.check(ORDER, "a" * 16, "m") and not models.check(ORDER, "a" * 16, "n")
    assert not models.check(ORDER, None, "m") and not models.check(None, "a" * 16, "m")
    for wrong in ({"v": 2}, {"rev": True}, {"rev": -1}, {"rev": "5"}, {"install_id": "x"}, {"deleted": 0},
                  {"kind": "local"}, {"runner": "sh"}, {"recipe": "x"}, {"repo": "../x"}, {"repo": "https://x/y"},
                  {"commit": "main"}, {"files": []}, {"main": "other"}, {"mmproj": "other"}, {"context": 511},
                  {"context": 262145}, {"context": "8192"}, {"vram_mb": 1.5}, {"machines": []},
                  {"machines": [{"id": "PC", "name": "PC"}]}, {"next": {"id": "d" * 32}},
                  {"files": [{"path": "../m.gguf", "bytes": 5, "sha256": "c" * 64}], "main": "../m.gguf"},
                  {"files": [{"path": "m.gguf", "bytes": 5, "sha256": "c"}]}):
        assert not models.check({**ORDER, **wrong}, "a" * 16, "m"), wrong
    for field in ORDER.keys() - {"license", "author"}:
        assert not models.check({k: v for k, v in ORDER.items() if k != field}, "a" * 16, "m"), field
