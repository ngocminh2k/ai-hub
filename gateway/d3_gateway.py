"""HTTP gateway: the app's POST {d3Url}/v1/systemone -> hub capability d3/systemone (NATS). LAN only, no outbound calls.
Env: AI_GATEWAY_HOST (127.0.0.1) AI_GATEWAY_PORT (8131) AI_GATEWAY_KEY (optional bearer) AI_GATEWAY_TIMEOUT (900 s)
     AI_GATEWAY_INLINE_MAX (12000000 bytes) AI_GATEWAY_CAP (d3; test knob)
     AI_GATEWAY_MAX_INFLIGHT (3; above this -> 429 + Retry-After, no waiting). Never logs/returns the NATS token."""
import asyncio, base64, hmac, json, os, re, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hub import cli, core, files

CAP = os.environ.get("AI_GATEWAY_CAP", "d3")
KEY = os.environ.get("AI_GATEWAY_KEY")
TIMEOUT = float(os.environ.get("AI_GATEWAY_TIMEOUT", "900"))
INLINE_MAX = int(os.environ.get("AI_GATEWAY_INLINE_MAX", "12000000"))
_slots = threading.BoundedSemaphore(int(os.environ.get("AI_GATEWAY_MAX_INFLIGHT", "3")))
STALE = 30  # seconds, same as the registry TTL
MAX_BODY = 150 * 1024 * 1024
CONNECT_TIMEOUT = 5  # core.connect() retries forever; a request must not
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


async def _upload(nc, payload, keys):
    """Move images/videos into the object store (AIFILES); fill images_obj/videos_obj."""
    for kind in ("images", "videos"):
        for s in payload.pop(kind, None) or []:
            raw, ext = _decode(s)
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as f:
                f.write(raw)
            try:
                keys.append(await files.put(nc, f.name))
            finally:
                os.unlink(f.name)
            payload.setdefault(kind + "_obj", []).append(keys[-1])


async def _connect():
    return await asyncio.wait_for(core.connect(), CONNECT_TIMEOUT)


async def _rows(nc):
    return core.dec((await nc.request(f"{core.REG}.list", b"", timeout=3)).data)


async def handle(body):
    try:
        nc = await _connect()
    except Exception:
        raise Err(503, "ai hub unreachable")
    keys = []
    try:
        try:
            ok = [r for r in await _rows(nc) if r["capability"] == CAP and r["state"] != "offline" and r["age"] <= STALE]
        except Exception:
            raise Err(503, "ai hub registry unreachable")
        if not ok:
            raise Err(503, f"no worker for capability {CAP}")
        payload = dict(body)
        if len(json.dumps(payload)) > min(INLINE_MAX, int(nc.max_payload * 0.9)):
            await _upload(nc, payload, keys)
        try:
            out = await cli.run(nc, CAP, "systemone", payload, False, TIMEOUT)
        except asyncio.TimeoutError:
            raise Err(504, "timeout waiting for d3")
        except Exception as e:  # NoRespondersError etc.
            raise Err(503, f"hub request failed: {type(e).__name__}")
        if not out.get("ok"):
            e = str(out.get("error", ""))
            # the text now carries D3's answer, so only its start says which status D3 gave
            refused = e.startswith("HTTPError: HTTP Error 422") or ("ValueError" in e and not e.startswith("HTTPError:"))
            raise Err(422 if refused else 502, e[:2000])
        return out["result"]
    finally:
        for k in keys:
            await files.delete(nc, k)
        await nc.close()


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows reuse would let a second copy bind the port and never get a request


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

    def do_GET(self):
        if self.path != "/health":
            return self._send(404, {"error": "not found"})
        try:
            async def f():
                nc = await _connect()
                try:
                    return await _rows(nc)
                finally:
                    await nc.close()
            rows = [{**{k: r[k] for k in ("machine", "capability", "state", "age")},  # older workers send no VRAM
                     **{k: r.get(k) for k in ("vram_total_mb", "vram_free_mb", "device")}} for r in asyncio.run(f())]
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
            if not _try_acquire():
                return self._send(429, {"error": "d3 busy, retry later"}, {"Retry-After": "30"})
            try:
                self._send(200, asyncio.run(handle(body)))
            finally:
                _release()
        except Err as e:
            self._send(e.code, {"error": e.msg})
        except Exception as e:
            self._send(502, {"error": type(e).__name__})

    def log_message(self, *a):  # quiet; no bodies/headers logged
        pass


if __name__ == "__main__":
    host, port = os.environ.get("AI_GATEWAY_HOST", "127.0.0.1"), int(os.environ.get("AI_GATEWAY_PORT", "8131"))
    print(f"d3 gateway on {host}:{port} -> capability {CAP}", flush=True)
    Server((host, port), H).serve_forever()
