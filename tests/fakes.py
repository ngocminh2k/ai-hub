"""Test doubles: FakeUpstream (9router / muse-studio over real HTTP) and FakeNC (the hub's NATS client)."""
import asyncio, http.client, json, socket, sys, threading, time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway"))
from nats.errors import MaxPayloadError, TimeoutError as NatsTimeout
from nats.js.errors import KeyNotFoundError, NotFoundError, ObjectNotFoundError
from hub import core, files


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _serve(self):
        up = self.server.up
        n = int(self.headers.get("Content-Length") or 0)
        up.requests.append(SimpleNamespace(
            method=self.command, path=self.path, body=self.rfile.read(n),
            headers={k.lower(): v for k, v in self.headers.items()}))
        r = up.routes.get((self.command, self.path.split("?")[0]))
        r = r if r is not None else {"status": 404, "body": {"error": "fake: no route"}}
        time.sleep(r.get("delay", 0))
        self.close_connection = True
        try:
            self.send_response(r.get("status", 200))
            for k, v in r.get("headers", {}).items():
                self.send_header(k, v)
            self.send_header("Connection", "close")
            if "chunks" in r:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for c in r["chunks"]:
                    if callable(c):  # pause / hook between chunks
                        c()
                        continue
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(c), c))
                    self.wfile.flush()
                if not r.get("drop"):  # drop=True: die without the terminating chunk
                    self.wfile.write(b"0\r\n\r\n")
                return
            body = r.get("body", b"")
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
                if "Content-Type" not in r.get("headers", {}):
                    self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            up.disconnected.set()

    do_GET = do_POST = do_HEAD = _serve

    def log_message(self, *a):
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads, block_on_close = True, False

    def handle_error(self, request, client_address):
        pass


class FakeUpstream:
    def __init__(self):
        self.requests, self.routes, self.disconnected = [], {}, threading.Event()

    def on(self, method, path, **response):
        """response: status, headers, body (bytes or JSON), chunks, drop, delay."""
        self.routes[(method, path)] = response

    def __enter__(self):
        self.srv = _Server(("127.0.0.1", 0), _Handler)
        self.srv.up = self
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()


async def _nothing(*a, **kw):
    pass


class FakeNC:
    """Stands in for core.connect(): answers registry.list and d3 run requests, and keeps the job
    queue (AIJOBS), the result KV (AIRESULTS) and the object store (AIFILES) in memory.
    fail: {"fetch" | "kv.put" | "object.put": [exceptions]}, one is raised per call.
    d3: result dict, {"_error": str}, "timeout", or a callable(payload) returning one of those."""
    max_payload = 1_000_000

    def __init__(self, rows=(), d3=None, never=False):
        self.rows, self.d3, self.never, self.sent = list(rows), d3 or {}, never, []
        self.queues, self.consumers, self.results, self.objects = {}, set(), {}, {}
        self.acked, self.fail = [], {}
        self.redelivery, self.hold_fetch = {}, {}  # capability -> count, subject -> Event
        self.delivered, self.unacked, self.fetches = {}, {}, []  # capability -> count; (capability, timeout)

    @staticmethod
    def row(capability, state, machine="m1", age=1.0, actions=()):
        return {"machine": machine, "capability": capability, "state": state, "actions": list(actions), "age": age}

    def install(self, monkeypatch):
        monkeypatch.setattr(core, "connect", self.connect)
        monkeypatch.setattr(core, "jetstream", self.jetstream_and_kv)
        monkeypatch.setattr(files, "_os", self.object_store)

    def jobs(self, capability):
        return [core.dec(d) for d in self.queues.get(core.job_subject(capability), [])]

    def add_job(self, capability, jid, action="score", **payload):
        self.queues.setdefault(core.job_subject(capability), []).append(
            core.enc({"id": jid, "action": action, "payload": payload}))

    def result(self, jid):
        return core.dec(self.results[jid]) if jid in self.results else None

    def _maybe_fail(self, what):
        if self.fail.get(what):
            raise self.fail[what].pop(0)

    def _fits(self, data):
        if len(data) > self.max_payload:
            raise MaxPayloadError

    async def subscribe(self, *a, **kw):
        return SimpleNamespace(unsubscribe=_nothing)

    flush = staticmethod(_nothing)

    async def publish(self, subject, data):  # core NATS (heartbeat) and JetStream (job) share this name
        if subject.startswith("ai.job."):
            self._fits(data)
            self.queues.setdefault(subject, []).append(data)

    # ---- JetStream ----
    async def jetstream_and_kv(self, nc):
        return self, SimpleNamespace(put=self._kv_put, get=self._kv_get)

    async def _kv_put(self, key, value):
        self._maybe_fail("kv.put")
        self._fits(value)
        self.results[key] = value

    async def _kv_get(self, key):
        if key not in self.results:
            raise KeyNotFoundError
        return SimpleNamespace(value=self.results[key])

    async def pull_subscribe(self, subject, durable, config=None):
        self.consumers.add(durable)

        async def fetch(n, timeout):
            self.fetches.append((durable, timeout))
            self._maybe_fail("fetch")
            if subject in self.hold_fetch:
                await self.hold_fetch[subject].wait()
            end = time.monotonic() + timeout
            while not self.queues.get(subject):  # an open pull request gets a job published meanwhile
                if time.monotonic() >= end:
                    raise NatsTimeout
                await asyncio.sleep(0.005)
            data = self.queues[subject].pop(0)
            if self.redelivery.get(durable):
                self.redelivery[durable] -= 1
            self.delivered[durable] = self.delivered.get(durable, 0) + 1
            self.unacked[durable] = self.unacked.get(durable, 0) + 1

            async def ack():
                self.unacked[durable] -= 1
                self.acked.append(core.dec(data)["id"])
            return [SimpleNamespace(data=data, ack=ack)]
        return SimpleNamespace(fetch=fetch)

    async def consumer_info(self, stream, durable):
        if durable not in self.consumers:
            raise NotFoundError
        queued = len(self.queues.get(core.job_subject(durable), []))
        again = self.redelivery.get(durable, 0)  # queued jobs that were delivered once and never acked
        return SimpleNamespace(num_pending=queued - min(again, queued),
                               num_ack_pending=again + self.unacked.get(durable, 0),
                               delivered=SimpleNamespace(consumer_seq=self.delivered.get(durable, 0)))

    # ---- object store ----
    async def object_store(self, nc):
        async def put(key, f):
            self._maybe_fail("object.put")
            self.objects[key] = f.read()

        async def get(key):
            await get_info(key)
            return SimpleNamespace(data=self.objects[key])

        async def get_info(key):
            if key not in self.objects:
                raise ObjectNotFoundError

        async def delete(key):
            self.objects.pop(key, None)

        async def status():
            return SimpleNamespace(size=sum(map(len, self.objects.values())))
        return SimpleNamespace(put=put, get=get, get_info=get_info, delete=delete, status=status)

    async def connect(self):
        if self.never:
            await asyncio.Event().wait()
        return self

    async def request(self, subject, data, timeout=1):
        if subject.endswith(".list"):
            return SimpleNamespace(data=core.enc(self.rows))
        payload = core.dec(data)["payload"]
        self.sent.append(payload)
        out = self.d3(payload) if callable(self.d3) else self.d3
        if out == "timeout":
            raise asyncio.TimeoutError
        ok = "_error" not in out
        return SimpleNamespace(data=core.enc({"ok": ok, **({"result": out} if ok else {"error": out["_error"]})}))

    async def close(self):
        pass


@contextmanager
def serve(handler):
    """Run a handler class on a random localhost port; yields the port."""
    srv = _Server(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def call(port, method, path, body=None, headers=None, timeout=20):
    """-> (status, lower-cased headers, body bytes). A dict body is sent as JSON."""
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        c.close()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
