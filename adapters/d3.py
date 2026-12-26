"""D3-mini local HTTP model server. Key from the file in env D3_ENV_FILE (DECISION_API_KEY=...), never logged."""
import asyncio, base64, json, os, subprocess, time, urllib.error, urllib.request
from pathlib import PurePath
from hub import core, files

BASE = "http://127.0.0.1:8123"
D3_START_CMD = os.environ.get("D3_START_CMD", "schtasks /run /tn D3-Server")
D3_START_WAIT = int(os.environ.get("D3_START_WAIT", "180"))
D3_START_RETRY = 10  # seconds between start attempts
D3_REQ_TIMEOUT = int(os.environ.get("D3_REQ_TIMEOUT", "600"))  # keep below AI_GATEWAY_TIMEOUT (900)
HOUR = 3600  # D3 may go on that long with an answer that came too late for its caller
_start_lock = asyncio.Lock()  # one D3 start at a time: concurrent jobs queue here


def _key():
    for line in open(os.environ["D3_ENV_FILE"], encoding="utf-8-sig"):
        k, _, v = line.strip().partition("=")
        if k == "DECISION_API_KEY":
            return v.strip().strip('"\'')
    raise RuntimeError("DECISION_API_KEY not found in D3_ENV_FILE")


def _http(path, body=None, key=None, timeout=300):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:  # D3 says why in the body; without it the caller cannot tell what to fix
        try:
            e.msg = e.read().decode(errors="replace")[:2000] or e.msg
        except Exception:
            pass
        raise


# extension -> (mime, max decoded bytes): the limits of d3_runtime (MAX_IMAGE_BYTES / MAX_VIDEO_BYTES)
IMAGE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
VIDEO = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}
MAX = {"images": 8_000_000, "videos": 32_000_000}


async def _expand(payload):
    """Replace payload images_obj / videos_obj (object-store keys) with base64 data URLs. Returns (payload, keys)."""
    payload = dict(payload)
    keys = {"images": payload.pop("images_obj", None) or [], "videos": payload.pop("videos_obj", None) or []}
    allkeys = keys["images"] + keys["videos"]
    if not allkeys:
        return payload, []
    nc = await core.connect()
    try:
        for kind, mimes in (("images", IMAGE), ("videos", VIDEO)):
            urls = list(payload.get(kind) or [])
            for k in keys[kind]:
                ext = PurePath(k).suffix.lower()
                if ext not in mimes:
                    raise ValueError(f"{kind[:-1]} {k}: unsupported extension {ext!r}, use {sorted(mimes)}")
                data = await files.get(nc, k)
                if len(data) > MAX[kind]:
                    raise ValueError(f"{kind[:-1]} {k}: {len(data)} bytes > D3 limit {MAX[kind]}")
                urls.append(f"data:{mimes[ext]};base64," + base64.b64encode(data).decode())
            if urls:
                payload[kind] = urls
    except BaseException:
        await _cleanup(nc, allkeys)
        await nc.close()
        raise
    return payload, (nc, allkeys)


async def _cleanup(nc, keys):
    for k in keys:
        await files.delete(nc, k)


async def _health_ready():
    try:
        return (await asyncio.to_thread(_http, "/health", None, None, 3)).get("status") == "ready"
    except Exception:
        return False


async def _ensure_up():
    """Start D3 via D3_START_CMD if it is not ready, then wait until /health reports ready."""
    if await _health_ready():
        return
    async with _start_lock:
        if await _health_ready():
            return
        deadline, retry_at = time.monotonic() + D3_START_WAIT, 0.0
        while not await _health_ready():
            # Repeat the start: one sent while the old process is still exiting dies on its locked server.log.
            # That same lock makes repeats harmless: a second copy cannot start while one runs or loads.
            if time.monotonic() >= retry_at:
                p = await asyncio.to_thread(subprocess.run, D3_START_CMD, shell=True, capture_output=True, text=True)
                out = f"exit {p.returncode}: {(p.stdout + p.stderr).strip()}"
                retry_at = time.monotonic() + D3_START_RETRY
            if time.monotonic() >= deadline:
                raise RuntimeError(f"D3 did not become ready within {D3_START_WAIT} s (start cmd output: {out})")
            await asyncio.sleep(3)


class Adapter:
    capability = "d3"
    actions = ["health", "systemone"]
    whole_card = True
    late = None  # the last request to D3

    async def state(self):
        try:
            h = await asyncio.to_thread(_http, "/health", None, None, 3)
        except Exception:
            env = os.environ.get("D3_ENV_FILE")
            return "loadable" if env and os.path.exists(env) else "offline"
        return "ready" if h.get("status") == "ready" else "loadable"

    async def _ask(self, payload, key):
        """D3's answer. After D3_REQ_TIMEOUT the caller is told, but D3 goes on: `late` ends when it does."""
        self.late = asyncio.ensure_future(asyncio.to_thread(_http, "/v1/systemone", payload, key, HOUR))
        if not (await asyncio.wait({self.late}, timeout=D3_REQ_TIMEOUT))[0]:
            raise TimeoutError(f"D3 did not answer within {D3_REQ_TIMEOUT} s")
        return self.late.result()

    async def run(self, action, payload):
        if action == "health":
            return await asyncio.to_thread(_http, "/health")
        if action == "systemone":
            key = await asyncio.to_thread(_key)  # before the health check: nothing slow between it and the request
            await _ensure_up()
            payload, held = await _expand(payload)
            try:
                try:
                    return await self._ask(payload, key)
                except (ConnectionError, urllib.error.URLError) as e:
                    if not isinstance(getattr(e, "reason", e), ConnectionError):
                        raise  # HTTPError: D3 did answer. A timeout: it may still be working
                    # D3 exits when idle and can take a request down with it. It keeps no state: ask once more
                    await _ensure_up()
                    return await self._ask(payload, key)
            finally:
                if held:
                    await _cleanup(*held)
                    await held[0].close()
        raise ValueError(f"unknown action {action}")
