"""add-model-install tasks 4.3 and 4.4 (specs/hub-llm): chat and embeddings with a model the hub installed. Real router,
registry, worker and hub/runner.py on a throwaway nats-server; llama-server is fake_llama_server.py."""
import asyncio, base64, json, os, re, socket, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeUpstream, call
from test_machines import hub, nothing  # noqa: F401 (hub is a fixture)
from test_queue import Model
from test_router import AUTH, KEY
from test_runner import llama
import router
from hub import core, files, serve

ROOT = Path(__file__).resolve().parent.parent
INSTALL, CHAT = "a" * 32, "/v1/chat/completions"
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(3000)).decode()


def want(name="tiny", install=INSTALL, kind="chat", machine="0" * 32, **more):
    return {"name": name, "install_id": install, "kind": kind, "ever_ready": True,
            "machines": [{"id": machine, "name": "PC-A", "state": "ready"}], **more}


@pytest.fixture
def wanted(monkeypatch):
    """What gateway/models_admin.py says is installed."""
    models = [want()]

    async def answer(nc):
        return models
    monkeypatch.setattr(router, "models_admin", SimpleNamespace(wanted=answer))
    monkeypatch.setattr(router, "_wanted", [])
    return models


@pytest.fixture
def pc(hub, wanted, tmp_path):
    """start(how the model loads, ...) -> the worker of a machine with the model `tiny`, and its folder."""
    made = []

    def start(how="ok", also=(), measure=nothing, install=INSTALL, **about):
        folder = tmp_path / f"llama{len(made)}"
        folder.mkdir()
        served = llama(folder, how, **about)
        served.install_id, served.sole = install, True
        w = hub.worker(f"pc{len(made)}", adapters=[served, *also], measure=measure)
        made.append(served)
        hub.until(lambda: any(r["capability"] == "tiny" for r in rows(hub)))
        return SimpleNamespace(w=w, slot=w.slots[install], served=served, folder=folder)
    yield start
    for served in made:
        hub.do(served.unload())


def rows(hub):
    async def ask():
        return core.dec((await hub.nc.request(f"{core.REG}.list", b"", timeout=1)).data)
    return hub.do(ask())


def ask(text, **more):
    return {"model": "tiny", "messages": [{"role": "user", "content": text}], **more}


def picture(url):
    return ask([{"type": "text", "text": "what is this"}, {"type": "image_url", "image_url": {"url": url}}])


def chat(hub, text="hello", path=CHAT, headers=AUTH, **more):
    """-> (status, headers, the answer, or what the fake model echoed)"""
    body = text if isinstance(text, dict) else ask(text, **more)
    code, head, raw = call(hub.port, "POST", path, body, headers)
    out = json.loads(raw)
    return code, head, json.loads(out["choices"][0]["message"]["content"])["echo"] if "choices" in out else out


class Client:
    """A program that asks for a stream and can leave with one close()."""

    def __init__(self, port, text, small=False):
        body = json.dumps(ask(text, stream=True)).encode()
        self.s, self.got = socket.socket(), b""
        if small:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self.s.settimeout(30)
        self.s.connect(("127.0.0.1", port))
        self.s.sendall(f"POST {CHAT} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {KEY}\r\n"
                       f"Content-Length: {len(body)}\r\n\r\n".encode() + body)

    def until(self, token):
        while token not in self.got:
            chunk = self.s.recv(65536)
            assert chunk, self.got[-500:]
            self.got += chunk

    def rest(self):
        try:
            while chunk := self.s.recv(65536):
                self.got += chunk
        except ConnectionError:
            pass
        return self.got

    def close(self):
        self.s.close()


def tickets(pc):
    return [t for t in pc.slot.line.tickets.values()]


def clean(hub, pc):
    """Nothing of an earlier call is left: no place, no ticket, no task but the loop of the line, no inbox."""
    hub.until(lambda: not pc.slot.running and not tickets(pc) and len(pc.slot.tasks) == 1
              and not pc.slot.line.calls and not pc.slot.line.held)
    nc = router.d3_gateway.LINK._nc
    hub.until(lambda: not [s for s in list(nc._subs.values()) if s._cb and "Answer" in s._cb.__qualname__])


# ---- like OpenAI ----

def test_a_stream_arrives_word_by_word_and_ends_with_done(hub, pc):
    a = pc()
    code, head, raw = call(hub.port, "POST", CHAT, ask("one two three", stream=True), AUTH)
    events = [e.removeprefix("data: ") for e in raw.decode().strip().split("\n\n")]
    assert code == 200 and head["content-type"] == "text/event-stream" and head["x-ai-machine"] == a.w.id
    assert events.pop() == "[DONE]"
    assert [json.loads(e)["choices"][0]["delta"]["content"] for e in events] == ["one", "two", "three"]
    c = Client(hub.port, "long")
    c.until(b"word3")  # while the model is still writing
    c.close()
    clean(hub, a)


def test_a_plain_answer_and_a_name_in_capitals(hub, pc):
    a = pc()
    code, head, echo = chat(hub, {**ask("xin chào"), "model": "TINY"})
    assert (code, echo, head["x-ai-machine"]) == (200, "xin chào", a.w.id)
    assert head["content-type"] == "application/json"


def test_an_embedding(hub, pc, wanted):
    wanted[:] = [want(kind="embedding")]
    pc(kind="embedding")
    code, _, raw = call(hub.port, "POST", "/v1/embeddings", {"model": "tiny", "input": "text"}, AUTH)
    assert code == 200 and json.loads(raw)["path"] == "/v1/embeddings"
    code, _, raw = call(hub.port, "POST", "/v1/embeddings", {"model": "tiny", "input": {"a": 1}}, AUTH)
    assert code == 422 and json.loads(raw)["error"]["reason"] == "bad_request"


def test_an_error_of_the_model_is_passed_on(hub, pc):
    pc()
    code, _, out = chat(hub, "refuse")
    assert code == 400 and out == {"error": {"message": "request exceeds the context size"}}


def test_a_picture_of_5_mb(hub, pc):
    a = pc()
    big = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff" + os.urandom(5 * 1024 * 1024)).decode()
    with ThreadPoolExecutor(2) as pool:
        answer = pool.submit(chat, hub, picture(big))
        others = [hub.get("/v1/models") for _ in range(10)]
        assert answer.result()[::2] == (200, f"what is this image:{len(big)}")
    assert all(o["sources"]["hub"] == "ready" for o in others)

    async def kept():
        return [f.name for f in await (await files._os(hub.nc)).list(ignore_deletes=True)]
    with pytest.raises(Exception, match="(?i)not ?found"):
        print(hub.do(kept()))
    clean(hub, a)


def test_a_body_of_more_than_32_mb_is_413(hub, pc):
    pc()
    code, _, raw = call(hub.port, "POST", CHAT, ask("x" * (32 * 1024 * 1024)), AUTH)
    assert code == 413 and json.loads(raw)["error"]["reason"] == "too_large"


@pytest.mark.parametrize("kind,path,right", [
    ("embedding", CHAT, "/v1/embeddings"), ("local", CHAT, "/v1/jobs"), ("chat", "/v1/embeddings", CHAT),
    ("chat", "/v1/responses", CHAT), ("chat", "/v1/audio/speech", CHAT)])
def test_the_wrong_path_names_the_right_one(hub, wanted, kind, path, right):
    wanted[:] = [want(kind=kind)]
    code, _, raw = call(hub.port, "POST", path, ask("x"), AUTH)
    error = json.loads(raw)["error"]
    assert (code, error["reason"], error["details"]) == (422, "wrong_endpoint", {"endpoint": right})
    assert right in error["message"]


# ---- other models are not touched ----

@pytest.mark.parametrize("path", [CHAT, "/v1/embeddings"])
def test_a_model_of_9router_goes_there(hub, wanted, monkeypatch, path):
    with FakeUpstream() as nine:
        nine.on("POST", path, body={"from": "9router"})
        monkeypatch.setattr(router, "NINE_URL", nine.url)
        for model in ("cx/a", "free", "tiny-2"):
            code, _, raw = call(hub.port, "POST", path, {"model": model}, AUTH)
            assert (code, json.loads(raw)) == (200, {"from": "9router"})


def test_without_a_hub_9router_works_and_an_installed_model_says_so(hub, wanted, monkeypatch):
    assert hub.get("/v1/models")["data"]

    def gone(work):
        raise ConnectionError("no hub")
    with FakeUpstream() as nine:
        nine.on("POST", CHAT, body={"from": "9router"})
        monkeypatch.setattr(router, "NINE_URL", nine.url)
        monkeypatch.setattr(router.d3_gateway.LINK, "run", gone)
        assert call(hub.port, "POST", CHAT, {"model": "free"}, AUTH)[0] == 200
        code, _, out = chat(hub)
        assert code == 503 and out["error"]["reason"] == "hub_unreachable" and len(nine.requests) == 1


def test_models_lists_what_was_ready_once_with_its_machines(hub, pc, wanted):
    a = pc()
    other = {"id": "9" * 32, "name": "PC-B"}
    wanted[:] = [want(machine=a.w.id), want("silent", "b" * 32, "embedding", machines=[other]),
                 want("new", "c" * 32, ever_ready=False)]
    tiny, silent = sorted(hub.get("/v1/models")["data"], key=lambda m: m["id"], reverse=True)
    assert (tiny["id"], tiny["kind"], tiny["endpoint"], tiny["status"]) == ("tiny", "chat", CHAT, "loadable")
    assert len(tiny["machines"]) == 1
    assert (silent["id"], silent["kind"], silent["status"], silent["reason"]) == (
        "silent", "embedding", "offline", "no_heartbeat")
    assert silent["machines"][0]["machine"] == "PC-B"
    wanted.clear()  # removed: gone at once, although its machine still says it is there
    assert hub.get("/v1/models")["data"] == []


def test_the_router_follows_its_models_before_anyone_asks(hub, wanted):
    over = threading.Event()
    keeper = threading.Thread(target=router._keep_desk, args=(over,))
    keeper.start()
    try:
        hub.until(lambda: router._wanted == wanted)
    finally:
        over.set()
        keeper.join(5)


# ---- the paths of gateway/models_admin.py ----

def admin(hub, method="POST", path="/v1/admin/models?rev=1", body=None, headers=AUTH):
    code, head, raw = call(hub.port, method, path, body, headers)
    return code, head, json.loads(raw) if raw else None


@pytest.fixture
def handled(hub, monkeypatch):
    """The answer that models_admin.handle gives, and how it was called."""
    seen = SimpleNamespace(calls=[], answer=(202, {"name": "tiny"}))

    async def handle(nc, method, path, body, source):
        seen.calls.append((method, path, body, source))
        if isinstance(seen.answer, Exception):
            raise seen.answer
        return seen.answer
    monkeypatch.setattr(router, "models_admin", SimpleNamespace(handle=handle))
    monkeypatch.setattr(router, "ROUTES", [(["POST", "DELETE"], re.compile("/v1/admin/models"), "models_admin")])
    return seen


def test_the_admin_paths_are_passed_on_with_the_key_only(hub, handled):
    code, head, out = admin(hub, body={"repo": "a/b"})
    assert (code, out, head["cache-control"]) == (202, {"name": "tiny"}, "no-store")
    assert handled.calls == [("POST", "/v1/admin/models?rev=1", {"repo": "a/b"}, "127.0.0.1")]
    handled.answer = 204, None
    assert admin(hub, "DELETE")[::2] == (204, None) and handled.calls.pop()[2] is None
    code, _, out = admin(hub, headers={})
    assert (code, out["error"]["reason"]) == (401, "bad_key")
    for body in (b"[1]", b"{", b"{" + b" " * 70000 + b"}"):
        code, _, out = admin(hub, body=body)
        assert (code, out["error"]["reason"]) == (422, "bad_request")
    assert len(handled.calls) == 1


def test_an_error_of_the_admin_paths_has_the_shape_of_the_router(hub, handled):
    handled.answer = 409, {"reason": "changed", "message": "look again", "model": {"rev": 2}}
    wanted_error = {"message": "look again", "type": "router_error", "code": 409, "reason": "changed",
                    "details": {"model": {"rev": 2}}}
    code, _, out = admin(hub)
    assert (code, out) == (409, {"error": wanted_error})
    handled.answer = router.HubError(409, "look again", "changed")
    handled.answer.details = {"model": {"rev": 2}}
    assert admin(hub)[2] == out
    handled.answer = RuntimeError("C:/secret/folder")
    code, _, out = admin(hub)
    assert (code, out["error"]["reason"]) == (503, "hub_unreachable") and "secret" not in str(out)


# ---- nothing is fetched, nothing is opened ----

BAD_IMAGES = [("http://192.168.1.1/", "remote_media_not_allowed"), ("file:///C:/a.png", "remote_media_not_allowed"),
              ("https://example.com/a.png", "remote_media_not_allowed"),
              ("data:image/png;base64," + base64.b64encode(b"\0\0\0\x20ftypisom" + bytes(99)).decode(), "bad_request"),
              ("data:image/png,plain", "bad_request")]


@pytest.mark.parametrize("url,reason", BAD_IMAGES)
def test_an_image_that_is_not_in_the_request_is_422(hub, pc, url, reason):
    a = pc()
    code, _, out = chat(hub, picture(url))
    assert (code, out["error"]["reason"]) == (422, reason)
    code, _, raw = call(hub.port, "POST", "/v1/jobs", {"model": "tiny", "input": picture(url)}, AUTH)
    assert (code, json.loads(raw)["error"]["reason"]) == (422, reason)
    out = hub.do(a.w._do(INSTALL, {"action": "chat", "payload": picture(url)}))  # past the router
    assert not out["ok"] and not (a.folder / "pids").exists()  # the model was not even started


def test_checked_twice_reads_the_same():
    """Of a key that is there twice the last one counts, and only that one reaches llama-server."""
    raw = b'{"messages": [{"role": "user", "content": "a", "content": "b"}], "messages": [], "x": 1}'
    assert json.loads(serve._read("chat", raw)) == {"messages": [], "x": 1} and b'"a"' not in serve._read("chat", raw)
    for bad in (b"[1]", b"no", b'{"messages": 5}', b'{"messages": [], "t": NaN}', b"[" * 100000,
                b'{"messages": [{"content": [{"type": "video_url", "video_url": {"url": "http://x"}}]}]}'):
        with pytest.raises(core.HubError) as e:
            serve._read("chat", bad)
        assert e.value.reason == "bad_request"
    assert serve._read("chat", json.dumps(picture(PNG)).encode())


def test_the_machine_checks_what_the_router_should_have(hub, pc):
    pc()

    async def go(**wrong):
        inbox = hub.nc.new_inbox()
        sub = await hub.nc.subscribe(inbox)
        await hub.nc.publish(f"ai.http.{INSTALL}", json.dumps(ask("x")).encode(), reply=inbox,
                             headers={"v": "1", "path": CHAT, "install": INSTALL, **wrong})
        first = await sub.next_msg(5)
        await sub.unsubscribe()
        return first.headers["t"], first.headers.get("code")
    for wrong in ({"v": "2"}, {"path": "/v1/embeddings"}, {"path": "/slots"}, {"install": "b" * 32}):
        assert hub.do(go(**wrong)) == ("error", "bad_request")


def test_no_word_of_a_chat_is_printed_and_no_folder_in_an_error(hub, pc, capfd):
    a = pc()
    chat(hub, "SECRET-QUESTION")
    call(hub.port, "POST", CHAT, ask("SECRET-STREAM die", stream=True), AUTH)
    hub.do(a.served.unload())
    (a.folder / "m.gguf").write_text("exit")
    code, _, out = chat(hub, "SECRET-QUESTION")
    assert (code, out["error"]["reason"]) == (502, "load_failed")
    assert str(a.folder) not in json.dumps(out) and "line" not in out["error"]["message"]
    printed = "".join(capfd.readouterr())
    assert "load_failed" in printed and "SECRET" not in printed


# ---- the card and the line ----

def test_an_idle_model_makes_room_and_a_busy_one_is_left_alone(hub, pc, monkeypatch):
    monkeypatch.setattr(serve, "WAIT", 1.5)
    song = Model("song", vram_mb=1000, hold=True)

    async def card():  # room for one of the two
        return 2000, 1900 if not song.loaded else 900
    a = pc(also=[song], measure=card)
    _, _, raw = call(hub.port, "POST", "/v1/jobs", {"model": "song", "input": {"n": 1}}, AUTH)
    hub.until(lambda: song.ran == [1])
    started = time.monotonic()
    code, head, out = chat(hub)
    assert (code, out["error"]["reason"], head["retry-after"]) == (503, "busy", "10")
    assert 1.4 < time.monotonic() - started < 6 and song.loaded and not song.ended
    song.hold = False
    hub.until(lambda: hub.get("/v1/jobs/" + json.loads(raw)["id"])["status"] == "completed")
    assert chat(hub)[::2] == (200, "hello") and song.log[-1] == "unload song"
    clean(hub, a)


def test_the_second_chat_waits_for_the_first(hub, pc):
    a = pc()
    first = Client(hub.port, "long")
    first.until(b"word1")
    with ThreadPoolExecutor(1) as pool:
        second = pool.submit(chat, hub, "me too")
        hub.until(lambda: len(tickets(a)) == 2)
        assert not second.done()
        first.close()
        assert second.result(10)[::2] == (200, "me too")
    clean(hub, a)


# ---- a model that is taken out (moved, removed) at the very moment a call comes ----

def test_a_chat_that_comes_while_the_model_goes_away_is_told(hub, pc, monkeypatch):
    """It was accepted before the model went, and reaches the line when nobody takes from it any more."""
    a, read, reading, go = pc(), serve._read, threading.Event(), threading.Event()
    chat(hub)

    def slow(*args):
        reading.set()
        assert go.wait(20)
        return read(*args)
    monkeypatch.setattr(serve, "_read", slow)
    with ThreadPoolExecutor(1) as pool:
        call = pool.submit(chat, hub)
        assert reading.wait(5)
        gone = asyncio.run_coroutine_threadsafe(a.w.remove(INSTALL), hub.loop)
        time.sleep(0.5)  # it has told the calls it knows of
        assert a.slot.gone and not gone.done()
        go.set()
        code, _, out = call.result(3)
        assert (code, out["error"]["reason"]) == (503, "stopping")
        gone.result(3)
    assert not a.slot.line.calls and not a.slot.tasks


def test_a_chat_the_hub_had_sent_when_the_model_went_away_is_told(hub, pc):
    a = pc()
    chat(hub)

    async def go():
        time.sleep(1)  # nothing is read meanwhile: the chat is on this machine and nobody has seen it
        await a.w.remove(INSTALL)
    with ThreadPoolExecutor(1) as pool:
        gone = asyncio.run_coroutine_threadsafe(go(), hub.loop)
        time.sleep(0.2)
        call = pool.submit(chat, hub)
        code, _, out = call.result(4)
        assert (code, out["error"]["reason"]) == (503, "stopping")
        gone.result(3)
    assert chat(hub)[0] == 503 and INSTALL not in a.w.slots


def test_a_loaded_model_answers_without_a_pause(hub, pc):
    """The line must tell its own machine at once that a call waits, not at the next look a second later."""
    pc()
    chat(hub)
    took = []
    for _ in range(15):
        started = time.monotonic()
        assert chat(hub)[0] == 200
        took.append(time.monotonic() - started)
    assert sorted(took)[7] < 0.25 and sorted(took)[13] < 0.8, took


def test_a_program_with_ten_waiting_calls_is_429(hub, pc):
    a = pc()
    first = Client(hub.port, "long")
    first.until(b"word1")
    ten = [Client(hub.port, "x") for _ in range(10)]
    hub.until(lambda: len(tickets(a)) == 11)
    code, head, out = chat(hub)
    assert (code, out["error"]["reason"], head["retry-after"]) == (429, "caller_full", "30")
    for c in (*ten, first):
        c.close()
    clean(hub, a)


# ---- somebody goes away ----

def left(a):
    f = a.folder / "left"
    return len(f.read_text().split()) if f.exists() else 0


@pytest.mark.parametrize("when", ["thinking", "writing"])
def test_the_model_stops_when_the_client_leaves(hub, pc, when):
    a = pc()
    c = Client(hub.port, "think" if when == "thinking" else "long")
    c.until(b"word2") if when == "writing" else hub.until(lambda: a.slot.running and a.served.port)
    c.close()
    started = time.monotonic()
    assert chat(hub, "next")[::2] == (200, "next") and time.monotonic() - started < 5
    assert left(a) == 1 and len((a.folder / "pids").read_text().split()) == 1  # the same process
    clean(hub, a)


def test_a_load_goes_on_when_the_client_leaves(hub, pc):
    a = pc("slow")
    c = Client(hub.port, "hello")
    hub.until(lambda: (a.folder / "pids").exists())
    c.close()
    hub.until(lambda: a.served.port and not a.slot.running)
    assert hub.do(a.served.state()) == "ready"
    clean(hub, a)
    assert chat(hub)[0] == 200 and len((a.folder / "pids").read_text().split()) == 1


def test_a_client_that_leaves_the_line_leaves_nothing(hub, pc):
    a = pc()
    first = Client(hub.port, "long")
    first.until(b"word1")
    second = Client(hub.port, "never")
    hub.until(lambda: len(tickets(a)) == 2)
    second.close()
    hub.until(lambda: len(tickets(a)) == 1)
    first.close()
    clean(hub, a)


def test_a_slow_reader_is_dropped_and_stops_nobody(hub, pc):
    a = pc()
    slow = Client(hub.port, "big", small=True)
    slow.until(b"data: ")
    assert chat(hub, "next")[::2] == (200, "next")  # long before the 60 seconds a client may be silent
    assert b"[DONE]" not in slow.rest()
    clean(hub, a)


def test_a_model_that_dies_in_mid_sentence(hub, pc):
    a = pc()
    c = Client(hub.port, "die")
    started = time.monotonic()
    out = c.rest()
    assert b"word2" in out and b"[DONE]" not in out and time.monotonic() - started < 5
    assert chat(hub, "again")[::2] == (200, "again")  # a new process
    code, _, out = chat(hub, "exit")
    assert (code, out["error"]["reason"]) == (502, "model_failed")
    clean(hub, a)


def test_a_worker_that_is_stopped_says_so(hub, pc):
    a = pc()
    c = Client(hub.port, "long")
    c.until(b"word1")
    hub.stop(a.w)
    started = time.monotonic()
    assert b"[DONE]" not in c.rest() and time.monotonic() - started < 3
    code, _, out = chat(hub)
    assert (code, out["error"]["reason"]) == (503, "model_offline")


WORKER = """
import asyncio, sys
sys.path[:0] = [r"{root}", r"{root}/tests"]
import nats
from pathlib import Path
from test_runner import llama
from hub import vram
from hub.worker import Worker
vram.CMD, vram.apple = ["no-such-nvidia-smi"], lambda: False
async def main():
    folder = Path(sys.argv[2])
    served = llama(folder)
    served.install_id = "a" * 32
    w = Worker(await nats.connect(sys.argv[1]), "unused", [served], hb=0.1, home=folder / "home")
    await w.start()
    print("up", flush=True)
    await asyncio.Event().wait()
asyncio.run(main())
"""
ROUTER = """
import sys
sys.path[:0] = [r"{root}", r"{root}/gateway"]
import nats
from types import SimpleNamespace
import router
async def wanted(nc):
    return [{{"name": "tiny", "install_id": "a" * 32, "kind": "chat", "ever_ready": True, "machines": []}}]
router.models_admin = SimpleNamespace(wanted=wanted)
router.core.connect = lambda: nats.connect(sys.argv[1])
router.KEY = "{key}"
server = router.d3_gateway.Server(("127.0.0.1", 0), router.H)
print(server.server_port, flush=True)
server.serve_forever()
"""


@pytest.fixture
def process():
    started = []

    def start(script, *args):
        p = subprocess.Popen([sys.executable, "-c", script.format(root=ROOT, key=KEY), *map(str, args)],
                             stdout=subprocess.PIPE, text=True)
        started.append(p)
        return p, p.stdout.readline().strip()
    yield start
    for p in started:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)] if os.name == "nt" else ["kill", "-9", str(p.pid)],
                       capture_output=True)
        p.wait()
        p.stdout.close()


def test_a_worker_killed_in_mid_sentence(hub, wanted, process, tmp_path):
    p, up = process(WORKER, hub.url, tmp_path)
    assert up == "up"
    c = Client(hub.port, "long")
    c.until(b"word3")
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)] if os.name == "nt" else ["kill", "-9", str(p.pid)],
                   capture_output=True)
    started = time.monotonic()
    assert b"[DONE]" not in c.rest() and time.monotonic() - started < 15


def test_a_router_killed_in_mid_sentence(hub, pc, process):
    a = pc()
    p, port = process(ROUTER, hub.url)
    c = Client(int(port), "long")
    c.until(b"word3")
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)] if os.name == "nt" else ["kill", "-9", str(p.pid)],
                   capture_output=True)
    started = time.monotonic()
    assert chat(hub, "next")[::2] == (200, "next") and time.monotonic() - started < 5
    assert left(a) == 1
    clean(hub, a)
