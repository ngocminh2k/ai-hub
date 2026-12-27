"""HTTP gateway: the app's POST {d3Url}/v1/systemone -> hub capability d3/systemone (NATS). LAN only, no outbound calls.
Env: AI_GATEWAY_HOST (127.0.0.1) AI_GATEWAY_PORT (8131) AI_GATEWAY_KEY (optional bearer) AI_GATEWAY_TIMEOUT (900 s)
     AI_GATEWAY_INLINE_MAX (12000000 bytes) AI_GATEWAY_CAP (d3; test knob)
     AI_GATEWAY_MAX_INFLIGHT (3; above this -> 429 + Retry-After, no waiting; only while a machine with an old worker
     serves D3: hub/line.py has the limits of the lines, for each program). Never logs/returns the NATS token."""
import asyncio, base64, contextlib, hmac, json, os, re, socket, socketserver, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hub import cli, core, files, line

CAP = os.environ.get("AI_GATEWAY_CAP", "d3")
KEY = os.environ.get("AI_GATEWAY_KEY")
TIMEOUT = float(os.environ.get("AI_GATEWAY_TIMEOUT", "900"))
INLINE_MAX = int(os.environ.get("AI_GATEWAY_INLINE_MAX", "12000000"))
_slots = threading.BoundedSemaphore(int(os.environ.get("AI_GATEWAY_MAX_INFLIGHT", "3")))
STALE = 30  # seconds, same as the registry TTL
MAX_BODY = 150 * 1024 * 1024
CONNECT_TIMEOUT = 5  # core.connect() retries forever; a request must not
LOST = 5             # nor wait longer than this for a hub that went away
MACHINE_ID = re.compile(r"[0-9a-f]{32}")
EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "video/mp4": ".mp4",
       "video/webm": ".webm", "video/quicktime": ".mov", "video/x-matroska": ".mkv"}


def _try_acquire():
    return _slots.acquire(blocking=False)


def _release():
    _slots.release()


class Err(Exception):
    def __init__(self, code, msg):
        self.code, self.msg = code, msg


def _decode(s):
    """data URL or bare base64 -> (bytes, extension)."""
    m = re.match(r"data:([^;,]+)(;base64)?,", s)
    raw = base64.b64decode(s[m.end():] if m else s)
    ext = EXT.get(m.group(1)) if m else None
    if not ext:  # sniff
        ext = (".png" if raw[:4] == b"\x89PNG" else ".jpg" if raw[:3] == b"\xff\xd8\xff" else
               ".webp" if raw[8:12] == b"WEBP" else ".mp4" if raw[4:8] == b"ftyp" else
               ".webm" if raw[:4] == b"\x1aE\xdf\xa3" else None)
    if not ext:
        raise Err(422, "unrecognised image/video format")
    return raw, ext


def _save(s):
    """data URL or bare base64 -> a temp file of its own kind."""
    raw, ext = _decode(s)
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as f:
        f.write(raw)
    return f.name


async def _upload(nc, payload, keys):
    """Move images/videos into the object store (AIFILES); fill images_obj/videos_obj."""
    for kind in ("images", "videos"):
        for s in payload.pop(kind, None) or []:
            name = await asyncio.to_thread(_save, s)  # not on the loop every other request is waiting on
            try:
                keys.append(await files.put(nc, name))
            finally:
                os.unlink(name)
            payload.setdefault(kind + "_obj", []).append(keys[-1])


async def _connect():
    return await asyncio.wait_for(core.connect(), CONNECT_TIMEOUT)


async def _rows(nc):
    return core.dec((await nc.request(f"{core.REG}.list", b"", timeout=3)).data)


class Link:
    """One connection to the hub for every request, on an event loop in a thread of its own (add-model-install design
    section 14). The threads that serve HTTP send their work in with run()."""

    def __init__(self):
        self._lock, self._loop = threading.Lock(), None
        self._nc = self._connecting = self._jetstream = self._desk = None

    def run(self, work):
        """`await work(nc)` on the link's loop -> what it returns. ConnectionError: there is no hub to ask."""
        with self._lock:
            if not self._loop:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever, daemon=True).start()
        return asyncio.run_coroutine_threadsafe(self._run(work), self._loop).result()

    async def _connected(self):
        if self._nc is None or getattr(self._nc, "is_closed", False):
            if self._connecting is None or self._connecting.done():  # one attempt for all who are waiting
                self._connecting = asyncio.ensure_future(_connect())
            self._nc = await self._connecting
        return self._nc

    async def _run(self, work):
        try:
            nc = await self._connected()
        except Exception as e:
            raise ConnectionError("no connection to the hub") from e
        task, heard = None, time.monotonic()
        try:
            while True:
                if getattr(nc, "is_connected", True):
                    heard = time.monotonic()
                    task = task or asyncio.ensure_future(work(nc))  # not before: it would go out when the hub is back
                elif time.monotonic() - heard >= LOST:
                    raise ConnectionError("the hub does not answer")
                if not task:
                    await asyncio.sleep(0.2)
                elif (await asyncio.wait({task}, timeout=0.2))[0]:
                    return task.result()
        finally:
            if task:
                task.cancel()  # nothing happens to a finished one

    async def jetstream(self, nc):
        """core.jetstream(nc), made once per connection: it asks the server twice."""
        mark = nc, getattr(nc, "stats", {}).get("reconnects")  # a hub that restarted may have lost its streams
        if not self._jetstream or self._jetstream[0] != mark:
            self._jetstream = mark, await core.jetstream(nc)
        return self._jetstream[1]

    async def desk(self, nc):
        """The router's side of the lines of jobs, one per connection. It follows a hub that restarts by itself."""
        if self._desk and self._desk[0] is nc and not (self._desk[2].done() and self._desk[2].exception()):
            return await asyncio.shield(self._desk[2])  # one start for all who are waiting
        old, desk = self._desk, line.Desk(nc)

        async def start():
            await self._leave(old)
            await desk.start()
            return desk
        self._desk = nc, desk, asyncio.ensure_future(start())  # before any wait: nobody else starts one too
        return await asyncio.shield(self._desk[2])

    @staticmethod
    async def _leave(desk):
        if desk:
            desk[2].cancel()
            await desk[1].stop()

    async def _close(self):
        desk, self._desk = self._desk, None
        await self._leave(desk)
        with contextlib.suppress(OSError):  # broken already
            await core.close(self._nc)

    def close(self):
        """Drop the connection; the next request makes a new one."""
        if self._nc is not None:
            asyncio.run_coroutine_threadsafe(self._close(), self._loop).result(5)
        self._nc = self._connecting = self._jetstream = None


LINK = Link()


# what a worker says when it did not start a call -> the status
NOT_STARTED = {"caller_full": 429, "line_full": 429, "expired": 504, "stopping": 503}


async def handle(nc, body, caller=None):
    """One /v1/systemone request -> (D3's answer, the id of the machine that gave it or None)."""
    keys, slot = [], False
    try:
        try:
            ok = [r for r in await _rows(nc) if r["capability"] == CAP and r["state"] != "offline" and r["age"] <= STALE]
        except Exception:
            raise Err(503, "ai hub registry unreachable")
        if not ok:
            raise Err(503, f"no worker for capability {CAP}")
        if any(r.get("queue") != 2 for r in ok) and not (slot := _try_acquire()):
            raise Err(429, "d3 busy, retry later")
        payload = dict(body)
        if len(await asyncio.to_thread(json.dumps, payload)) > min(INLINE_MAX, int(nc.max_payload * 0.9)):
            await _upload(nc, payload, keys)
        try:
            out = await cli.run(nc, CAP, "systemone", payload, False, TIMEOUT, caller)
        except asyncio.TimeoutError:
            raise Err(504, "timeout waiting for d3")
        except Exception as e:  # NoRespondersError etc.
            raise Err(503, f"hub request failed: {type(e).__name__}")
        if not out.get("ok"):
            e = str(out.get("error", ""))
            if code := NOT_STARTED.get(out.get("reason")):
                raise Err(code, e)
            # the text now carries D3's answer, so only its start says which status D3 gave
            refused = e.startswith("HTTPError: HTTP Error 422") or ("ValueError" in e and not e.startswith("HTTPError:"))
            raise Err(422 if refused else 502, e[:2000])
        return out["result"], out.get("machine_id")
    finally:
        if slot:
            _release()
        for k in keys:
            await files.delete(nc, k)


class Server(ThreadingHTTPServer):
    # on Windows reuse would let a second copy bind the port and never get a request; elsewhere it only means that the
    # port is free again at once after a restart
    allow_reuse_address = os.name != "nt"
    def server_bind(self):
        if os.name == "nt":  # else another program can bind one address of our port and gets its requests, and the key
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)  # HTTPServer's also looks up a name: tens of seconds on some Macs
        self.server_name, self.server_port = self.server_address[:2]

    request_queue_size = 64  # of 5, the default, a tenth request at the same moment waits half a second to get in


class H(BaseHTTPRequestHandler):
    timeout = 60  # seconds a client may stay silent mid-request; waiting for a model does not count

    def _send(self, code, obj, headers=None):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _caller(self):
        """Who asks, for the turns at a model: the name the program gives itself, else its address."""
        return line.caller(self.headers.get("X-AI-Client"), self.client_address[0])

    def do_GET(self):
        if self.path != "/health":
            return self._send(404, {"error": "not found"})
        try:
            rows = [{**{k: r[k] for k in ("machine", "capability", "state", "age")},  # older workers send no VRAM
                     **{k: r.get(k) for k in ("vram_total_mb", "vram_free_mb", "device")}} for r in LINK.run(_rows)]
            self._send(200, {"gateway": "ok", "registry": rows})
        except Exception:
            self._send(503, {"gateway": "ok", "error": "ai hub unreachable"})

    def do_POST(self):
        try:
            if self.path != "/v1/systemone":
                raise Err(404, "not found")
            if KEY and not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {KEY}"):
                raise Err(401, "bad key")
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n > MAX_BODY:
                    raise Err(413, f"body larger than {MAX_BODY} bytes")
                assert n >= 0  # read(-1) would read forever
                body = json.loads(self.rfile.read(n))
                assert isinstance(body, dict)
            except Err:
                raise
            except Exception:
                raise Err(422, "body must be a JSON object")
            try:
                out, machine = LINK.run(lambda nc: handle(nc, body, self._caller()))
            except ConnectionError:
                raise Err(503, "ai hub unreachable")
            known = MACHINE_ID.fullmatch(str(machine))
            self._send(200, out, {"X-AI-Machine": machine} if known else None)
        except Err as e:
            self._send(e.code, {"error": e.msg}, {"Retry-After": "30"} if e.code == 429 else None)
        except Exception as e:
            self._send(502, {"error": type(e).__name__})

    def log_message(self, *a):  # quiet; no bodies/headers logged
        pass


if __name__ == "__main__":
    host, port = os.environ.get("AI_GATEWAY_HOST", "127.0.0.1"), int(os.environ.get("AI_GATEWAY_PORT", "8131"))
    print(f"d3 gateway on {host}:{port} -> capability {CAP}", flush=True)
    Server((host, port), H).serve_forever()
