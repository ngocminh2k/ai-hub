"""One LAN address and one key in front of 9router, muse-studio and the D3 gateway.
/v1/systemone and /health are d3_gateway's, unchanged. Everything else is matched against ROUTES and passed
through as is (no format conversion, no retry, no fallback to another service).
A chat or an embedding for a model that the hub installed goes to its machine (hub/serve.py).
flow-image and flow-video are made here (flow.py) once the owner switched Google Flow on, with /v1/admin/services.
/v1/files and /v1/jobs are the router's own: files and queued jobs for the models on the hub.
/docs, /docs.md, /llms.txt and /openapi.json serve the two files in docs/, keyless.
/, /ui/<name>.{js,css} and /ui/fonts/ serve the management page in ui/, keyless.
/v1/queue shows what runs and waits, without what is in it.
/v1/hub says which hub this is, keyless. /v1/machines and /v1/admin/machines/{id} list and change the machines.
/v1/admin/invite opens, shows and cancels the invite of a new machine (port 8132, on every network card).
/v1/admin/login-code gives a one-time code, for which /v1/login gives the page the key: the only answer with a key.
Only loopback, LAN and Tailscale sources are served. Every answer names the hub in X-AI-Hub.
The one exception to "as is": muse-studio's /v1/media links in image and video answers get the address the client
called, when that is a known name of this machine (or listed in AI_ROUTER_HOSTS), else the connection's address.
Env: AI_GATEWAY_HOST/PORT (as d3_gateway) AI_ROUTER_HOSTS AI_ROUTER_KEY_FILE AI_ROUTER_MUSE_ENV AI_ROUTER_9ROUTER_URL
     AI_ROUTER_MUSE_URL AI_ROUTER_TIMEOUT (900 s). AI_HUB_LAN=0: no invites, except with
     AI_HUB_HEADLESS_PAIR_PORT, then on loopback at that port. Never logs a key."""
import asyncio, contextlib, errno, hmac, html, http.client, ipaddress, json, os, re, secrets, socket, statistics, sys, tempfile, threading
import time, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePath
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
sys.path.insert(0, str(Path(__file__).resolve().parent))
import d3_gateway
import flow
from hub import appchannel, core, files, handover, identity, pairing, serve
try:
    import models_admin
except ModuleNotFoundError as e:  # not there yet: no installed models
    if e.name != "models_admin":
        raise
    models_admin = None
from nats.errors import NoRespondersError
from nats.js.errors import NotFoundError

KEY = None  # loaded by main(); the router does not start without it
KEY_FILE = os.environ.get("AI_ROUTER_KEY_FILE")  # without it: router-key.txt in the hub folder
MUSE_ENV = Path(os.environ.get("AI_ROUTER_MUSE_ENV") or Path.home() / "muse-studio" / ".env")
NINE_URL = os.environ.get("AI_ROUTER_9ROUTER_URL", "http://127.0.0.1:20128")
MUSE_URL = os.environ.get("AI_ROUTER_MUSE_URL", "http://127.0.0.1:18610")
TIMEOUT = float(os.environ.get("AI_ROUTER_TIMEOUT", "900"))
MAX_BODY = d3_gateway.MAX_BODY
ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
UI = ROOT / "gateway" / "ui"
UI_HEADERS = {"Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; "
                                         "media-src 'self' data: blob:; object-src 'none'; base-uri 'none'; "
                                         "form-action 'none'; frame-ancestors 'none'",
              "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"}
DOCS_ADDRESS = f"http://{core.HUB_NAME}:8131"  # as written in docs/; replaced by the address the reader called
MAX_FILE = 200 * 1024 * 1024
MAX_STORE = 10 * 1024 ** 3  # all files in the hub. Checked here, not set on the bucket: old workers could not open it then
MAX_JOB_BODY = 12 * 1024 * 1024
MAX_WAITING = 10  # jobs per model in the queue of older workers; hub/line.py has the limits of the lines
SUFFIXES = {".wav", ".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".aif", ".aiff", ".wma",
            ".mp4", ".mov", ".mkv", ".webm"}  # all that is kept of an uploaded file's name
_uploads = threading.BoundedSemaphore(4)  # each one spools up to MAX_FILE to disk; together they can pass MAX_STORE by 3 files
FILE_ID = re.compile(r"[0-9a-f]{24}\.[a-z0-9]{1,10}")  # what files.put returns
WORKER_PATHS = {"audio_path", "audio_obj", "images_obj", "videos_obj"}  # never taken from a client
PROBE_TIMEOUT = 5  # /v1/models: 9router lists, muse /readyz
NINE_TTL, NINE_ERROR_TTL = 5, 30  # 9router's lists are kept this long: a dead one is waited for once, not every time
_nine_cache, _nine_lock = None, threading.Lock()  # (address, when, entries or None: it did not answer)
# Windows takes 2 s to refuse a port of this machine that nothing listens on, and muse-studio is asked every time. A
# listening one accepts at once, whatever it is busy with.
MUSE_CONNECT = 0.025
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MUSE_LIST_TIMEOUT = 25  # muse-studio asks the Flow bridge, which may open a browser (~20 s)
MUSE_CACHE_TTL = 300
MUSE_ERROR_TTL = 30  # a list with profiles_error: ask again soon, but asking may open a browser, so not every call
_muse_cache, _muse_lock = None, threading.Lock()  # (time, list) of the last successful muse list
ENDPOINTS = {"chat": "/v1/chat/completions", "image": "/v1/images/generations", "video": "/v1/videos",
             "stt": "/v1/audio/transcriptions", "tts": "/v1/audio/speech", "embedding": "/v1/embeddings",
             "decision": "/v1/systemone", "local": "/v1/jobs"}
NINE_LISTS = {"chat": "/v1/models", "image": "/v1/models/image", "stt": "/v1/models/stt",
              "tts": "/v1/models/tts", "embedding": "/v1/models/embedding"}

ID = r"[A-Za-z0-9._-]+"
NO_RETRY = {"x-should-retry": "false"}  # OpenAI's SDK sends a 5xx again by itself: that would be paid for again
# (methods, whole path, destination). "model": muse-studio for muse-*/flow-* models, else 9router.
ROUTES = [(m.split(), re.compile(p), to) for m, p, to in (
    ("POST", r"/v1/(chat/completions|responses|messages|images/generations)", "model"),
    ("POST", r"/v1/(videos|images/edits|images/tasks)", "muse-studio"),
    ("GET HEAD", rf"/v1/(videos|images/tasks)/{ID}(/content)?", "muse-studio"),
    ("GET", rf"/v1/media/{ID}", "muse-studio"),
    ("GET", r"/v1/hub", "hub"),
    ("GET", r"/v1/machines", "machines"),
    ("PATCH", rf"/v1/admin/machines/{ID}", "machine"),
    ("POST GET DELETE", r"/v1/admin/invite", "invite"),
    ("POST", r"/v1/admin/login-code", "login_code"),
    ("POST", r"/v1/login", "login"),
    ("GET", r"/v1/models", "catalog"),
    ("POST", r"/v1/files", "files"),
    ("POST", r"/v1/jobs", "jobs"),
    ("GET DELETE", r"/v1/jobs/[0-9a-f]{32}", "job"),
    ("POST", r"/v1/(audio/transcriptions|audio/speech|embeddings)", "9router"),
    ("GET", r"/(docs(\.md)?|llms\.txt|openapi\.json)", "docs"),
    ("GET", r"/v1/queue", "queue"),
    ("GET", r"/(ui/([a-z0-9-]+\.(js|css)|fonts/(fonts\.css|OFL\.txt|[a-z0-9-]+\.woff2)))?", "ui"),
    *((m, p, "models_admin") for m, p in getattr(models_admin, "ROUTES", ())),
    *((m, p, "services") for m, p in flow.ROUTES),
)]
INSTALLED = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")  # a name an installed model can have: `cx/...` never asks the hub
_wanted = []  # the installed models, as last heard
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection",
       "te", "trailer", "transfer-encoding", "upgrade"}
DROP_REQUEST = HOP | {"host", "authorization", "x-api-key", "cookie", "content-length", "expect",
                      "forwarded", "x-real-ip", "origin"}
DROP_RESPONSE = HOP | {"set-cookie", "server", "date", "x-ai-hub", "x-ai-machine"}  # the last two are ours
# who may call: this machine, the LAN, the tailnet. Not a port opened on the modem by mistake.
NEAR = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10")] + core.LAN_RANGES
MACHINE_ID = d3_gateway.MACHINE_ID  # 32 hex digits, as every id in the hub
SERVICES = ("9router", "muse-studio")  # sources that are installed separately, or not at all
_seen_lock = threading.Lock()
_invite, _invite_lock = None, threading.Lock()  # the last invite asked for here
CODE_TTL, MAX_CODES = 60, 8
_codes, _codes_lock, _clock = {}, threading.Lock(), time.monotonic  # one-time login codes: {code: when it ends}
NAMES_TTL = 60  # core.addresses() runs tailscale
_names = None  # (when, the addresses and names of this machine for other machines)

# muse-studio answers whose media links are rewritten; everything else is passed on untouched
LINKED = re.compile(rf"POST /v1/images/(generations|edits)|GET /v1/(images/tasks|videos)/{ID}")
MEDIA_LINK = re.compile(r"(?:https?://[^/\s?#]+)?(/v1/media/[A-Za-z0-9._-]+)")
HOST = re.compile(r"([A-Za-z0-9._-]+)(?::([0-9]{1,5}))?")


class HubError(d3_gateway.Err):
    """An error of the newer paths: it says why in `reason`."""

    def __init__(self, code, msg, reason):
        super().__init__(code, msg)
        self.reason = reason


def is_near(ip):
    address = ipaddress.ip_address(ip)
    address = getattr(address, "ipv4_mapped", None) or address
    return any(address in net for net in NEAR)


def _own_addresses():
    global _names
    if not _names or time.monotonic() - _names[0] > NAMES_TTL:
        _names = (time.monotonic(), [a.lower() for a in core.addresses()])
    return _names[1]


def base_url(hosts, sockname):
    """http://<the Host the client sent> if it names this machine, else the address the connection really went to."""
    ip, port = sockname[:2]
    if len(hosts) == 1 and (m := HOST.fullmatch(hosts[0])) and (m[2] is None or 0 < int(m[2]) <= 65535):
        me = socket.gethostname().lower()
        extra = (h.strip().lower() for h in os.environ.get("AI_ROUTER_HOSTS", "").split(","))
        if (m[1].lower() in {core.HUB_NAME, me, me + ".local", "localhost", "host.docker.internal", ip, *extra}
                or m[1].lower() in _own_addresses()):  # the MagicDNS name is in there
            return f"http://{hosts[0]}"
    return f"http://{ip}:{port}"


def _relink(node, base):
    """Point every "url" that is a media link at `base`, in place. -> True when something changed."""
    changed = False
    for key, value in (node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()):
        if key == "url" and isinstance(value, str) and (m := MEDIA_LINK.fullmatch(value)):
            node[key], changed = base + m[1], True  # same keys: safe while iterating
        else:
            changed = _relink(value, base) or changed
    return changed


def muse_key():
    """Read on every request, so rotating it needs no restart."""
    try:
        for line in MUSE_ENV.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.strip().partition("=")
            if name == "MUSE2API_KEY":
                return value.strip().strip("\"'")
    except (OSError, ValueError):
        pass
    return ""  # muse-studio then answers 401, which the client sees as a 502 naming it


def _end_to_end(headers, drop):
    named = {h.strip().lower() for h in (headers.get("Connection") or "").split(",")}
    return [(k, v) for k, v in headers.items() if k.lower() not in drop | named
            and not k.lower().startswith(("x-forwarded-", "x-9r-"))]


def _get(base, path, timeout, key="", connect=None):
    """connect: how long to wait for the connection itself, when it is to this machine."""
    url = urlsplit(base)
    first = connect if connect and url.hostname in LOOPBACK else timeout
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=first)
    try:
        conn.connect()
        conn.sock.settimeout(timeout)
        conn.request("GET", path, headers={"Authorization": f"Bearer {key}"} if key else {})
        resp = conn.getresponse()
        if resp.status != 200:
            raise OSError(f"HTTP {resp.status}")
        return json.loads(resp.read())
    finally:
        conn.close()


def _entry(mid, kind, status):
    return {"id": mid, "object": "model", "kind": kind, "status": status, "endpoint": ENDPOINTS[kind]}


def _result(future):
    """The future's value, or None when that source failed in any way."""
    try:
        return future.result()
    except Exception:
        return None


def _nine_models(pool):
    global _nine_cache
    with _nine_lock:
        ttl = NINE_ERROR_TTL if _nine_cache and _nine_cache[2] is None else NINE_TTL
        if not _nine_cache or _nine_cache[0] != NINE_URL or time.monotonic() - _nine_cache[1] >= ttl:
            futures = {kind: pool.submit(lambda p=path: [m["id"] for m in _get(NINE_URL, p, PROBE_TIMEOUT)["data"]])
                       for kind, path in NINE_LISTS.items()}
            lists = {kind: _result(f) for kind, f in futures.items()}
            found = None if lists["chat"] is None else [_entry(mid, kind, "ready")
                                                        for kind, ids in lists.items() for mid in ids or []]
            _nine_cache = (NINE_URL, time.monotonic(), found)
        return _nine_cache[2]


def _muse_list():
    global _muse_cache
    with _muse_lock:  # ponytail: callers queue here rather than opening the browser twice; a hanging muse stacks them
        failed = _muse_cache and any(m.get("profiles_error") for m in _muse_cache[1])
        if not _muse_cache or time.monotonic() - _muse_cache[0] >= (MUSE_ERROR_TTL if failed else MUSE_CACHE_TTL):
            data = _get(MUSE_URL, "/v1/models", MUSE_LIST_TIMEOUT, muse_key(), MUSE_CONNECT)["data"]
            _muse_cache = (time.monotonic(), data)
        return _muse_cache[1]


def _muse_models(pool):
    ready = pool.submit(_get, MUSE_URL, "/readyz", PROBE_TIMEOUT, connect=MUSE_CONNECT)
    listed = pool.submit(_muse_list)
    ready = _result(ready)
    if ready is None:
        return None  # down: show none of its models, cached or not
    listed = _result(listed)
    if listed is None:
        return None
    out = []
    for m in listed:
        mid = m["id"]
        kind = "video" if "video" in mid else "image" if "image" in mid else "chat"
        if mid.startswith("flow-"):
            status = "ready" if m.get("profiles") else "offline"
        elif ready.get("status") == "no_account":
            status = "offline"
        else:
            status = "busy" if kind != "chat" and ready.get(f"idle_{kind}_accounts") == 0 else "ready"
        entry = _entry(mid, kind, status)
        if status == "offline":
            if mid.startswith("flow-"):
                why = "bridge_down" if m.get("profiles_error") else "no_profile"
            else:
                why = ready.get("reason")
            # only a short code is passed on: muse-studio's other text could name a proxy or an account
            entry["reason"] = why if isinstance(why, str) and re.fullmatch(r"[a-z_]{1,40}", why) else "no_account"
        out.append(entry)
    return out


async def _installed(nc):
    """What models_admin.wanted says -> {name: model}; None as long as there is no models_admin."""
    global _wanted
    if not models_admin:
        return None
    _wanted = await models_admin.wanted(nc)
    return {m["name"]: m for m in _wanted}


def _find(name):
    """The installed model with this name, or None."""
    if not models_admin or not INSTALLED.fullmatch(name):
        return None
    try:
        return d3_gateway.LINK.run(_installed).get(name)
    except Exception:  # no hub: a model of 9router must still work
        return next((m for m in _wanted if m["name"] == name), None)


def _current(rows, models):
    """Without the rows of a removed install, and of an old adapter that has the name of an installed model."""
    if models is None:
        return rows
    return [r for r in rows if r.get("install_id") == models.get(r["capability"], {}).get("install_id")]


async def _rows_and_models(nc):
    rows, models = await asyncio.gather(d3_gateway._rows(nc), _installed(nc))
    return _current(rows, models), models


def _hub_models():
    rows, models = d3_gateway.LINK.run(_rows_and_models)
    machines = {}  # capability -> one entry per machine
    for name, model in (models or {}).items():
        said = {r.get("machine_id") for r in rows if r["capability"] == name}
        # a machine that said nothing since the hub started: only `want` knows it
        rows += [{"capability": name, "machine": m["name"], "machine_id": m["id"], "state": "offline",
                  "age": float("inf")} for m in model["machines"] if m["id"] not in said]
    for r in sorted(rows, key=lambda r: r["machine"]):
        silent = r["age"] > d3_gateway.STALE
        m = {"machine": r["machine"], "state": "offline" if silent else r["state"],
             "vram_total_mb": r.get("vram_total_mb"), "vram_free_mb": r.get("vram_free_mb"), "device": r.get("device"),
             "vram_mb": r.get("vram_mb")}
        if m["state"] == "offline":
            m["reason"] = "no_heartbeat" if silent else "stopped"
        if r.get("machine_id"):  # tells two machines with one name apart
            m["machine_id"] = r["machine_id"]
        machines.setdefault(r["capability"], []).append(m)
    best = ["ready", "busy", "loadable", "offline"].index
    out = []
    for cap, found in machines.items():
        model = (models or {}).get(cap)
        if model and not model["ever_ready"]:  # being installed: only the pages of the administrator show it
            continue
        kind = model["kind"] if model else "decision" if cap == d3_gateway.CAP else "local"
        status = min((m["state"] for m in found), key=best)
        entry = {**_entry(cap, kind, status), "machines": found}
        if status == "offline":  # one machine still talking to the hub is the more useful thing to say
            entry["reason"] = "stopped" if any(m["reason"] == "stopped" for m in found) else "no_heartbeat"
        out.append(entry)
    return out


def _not_installed(found):
    """The services that never answered this router. Who did is remembered in seen-sources.json (adopting an old hub
    writes it too), so a service that stops working is an error and not "not installed"."""
    path = core.hub_dir() / "seen-sources.json"
    with _seen_lock:
        try:
            seen = {n for n in json.loads(path.read_text(encoding="utf-8-sig")) if n in SERVICES}
        except (OSError, ValueError, TypeError):
            seen = set()
        if new := {n for n in SERVICES if found[n] is not None} - seen:
            seen |= new
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                part = path.with_suffix(".tmp")
                part.write_text(json.dumps(sorted(seen)), encoding="utf-8")
                os.replace(part, path)
            except OSError as e:
                print(f"seen-sources.json not written: {type(e).__name__}: {e}", flush=True)
    return [n for n in SERVICES if n not in seen]


def catalog():
    with ThreadPoolExecutor(max_workers=16) as pool:
        jobs = {"9router": pool.submit(_nine_models, pool), "muse-studio": pool.submit(_muse_models, pool),
                "hub": pool.submit(_hub_models)}
        found = {name: _result(job) for name, job in jobs.items()}
    data = [m for models in found.values() for m in models or []]
    if flow.on():  # then they are the hub's own, not muse-studio's
        data = [m for m in data if m["id"] not in flow.MODELS]
        for mid, kind, status, why, profiles in flow.service().models():
            data.append({**_entry(mid, kind, status), "profiles": profiles, **({"reason": why} if why else {})})
    return {"object": "list", "data": data,
            "sources": {name: "offline" if models is None else "ready" for name, models in found.items()},
            "not_installed": _not_installed(found)}


async def _machine_rows(nc):
    return core.dec((await nc.request(f"{core.REG}.machines", b"", timeout=3)).data)


async def _list_machines(nc):
    rows, addrs = await asyncio.gather(_machine_rows(nc), asyncio.to_thread(_own_addresses))
    return 200, {"machines": rows, "addrs": addrs}


async def _change_machine(nc, mid, changes):
    """Ask the machine itself: what it saved is what counts. -> (200, the machine)"""
    row = next((r for r in await _machine_rows(nc) if r["id"] == mid), None)
    if not row:
        raise HubError(404, "no such machine", "no_such_machine")
    if row["duplicate_id"]:
        raise HubError(409, f"two machines use the id of {row['name']}: on one of them, say it is another machine",
                       "duplicate_machine")
    offline = HubError(503, f"{row['name']} is offline: nothing was changed", "machine_offline")
    if not row["online"]:
        raise offline
    try:
        reply = core.dec((await nc.request(f"ai.machine.{mid}.set", core.enc(changes), timeout=5)).data)
    except NoRespondersError:
        raise offline
    except asyncio.TimeoutError:
        raise HubError(503, f"{row['name']} did not answer: check what it shows now", "machine_offline")
    if not reply.pop("ok", False):
        raise HubError(500, f"{row['name']} could not save the change: see its log", "not_writable")
    return 200, {**row, **reply}


def _serving(rows, model):
    """The registry's rows of the machines that serve `model` now."""
    return [r for r in rows if r["capability"] == model and r["state"] != "offline" and r["age"] <= d3_gateway.STALE]


def _wait(ahead, live):
    """Seconds until a job's turn: a guess from the last runs, None when there were none."""
    took = [r["run_seconds"] for r in live if r.get("run_seconds")]
    return round(ahead * statistics.median(took) / len(live), 1) if took and ahead is not None else None


def _place(jid, state, ahead, live):
    """A job without a result."""
    return {"id": jid, "status": "queued", "state": state, "ahead": ahead, "wait_seconds": _wait(ahead, live)}


async def _queue_job(nc, model, action, payload, file, caller, deadline):
    """Checks in order: worker, action, file, queue. -> (202, the job)"""
    Err = d3_gateway.Err
    try:
        live = _serving((await _rows_and_models(nc))[0], model)
    except Exception:
        raise Err(503, "ai hub registry unreachable")
    if not live:
        raise Err(503, f"no worker for model {model[:100]}")
    actions = sorted({a for r in live for a in r["actions"]})
    if action is None and len(actions) == 1:
        action = actions[0]
    if action not in actions:
        raise Err(422, f"'action' must be one of {actions}")
    # a model installed by the hub has a line of its own install. An older worker does not know the lines: as long as
    # one serves the model, its jobs go where both kinds look
    install = next((r["install_id"] for r in live if MACHINE_ID.fullmatch(str(r.get("install_id")))), None)
    if install and action in serve.PATHS:
        try:
            serve.check(action, payload)  # the machine does it too: this one says it at once
        except core.HubError as e:
            raise HubError(422, str(e), e.reason)
    if file:
        try:
            await (await files._os(nc)).get_info(file)
        except NotFoundError:
            raise Err(422, "no such file: upload it again with POST /v1/files")
        payload = {**payload, "audio_obj": file}
    too_large = Err(413, "job too large for the hub: send big content as a file with POST /v1/files")
    if install or all(r.get("queue") == 2 for r in live):
        job = {"action": action, "payload": payload}
        if len(core.enc(job)) > nc.max_payload * 0.9:
            raise too_large
        desk = await d3_gateway.LINK.desk(nc)
        try:
            jid, ahead = await desk.put(install or model, caller, job, deadline, model=model)
        except core.HubError as e:
            raise HubError(429, str(e), e.reason)
        return 202, _place(jid, "waiting", ahead, live)
    if deadline:
        raise HubError(409, f"a machine with {model} is not updated yet: 'deadline_seconds' does not work with it",
                       "not_supported")
    js, kv = await d3_gateway.LINK.jetstream(nc)
    try:
        waiting = (await js.consumer_info(core.STREAM, model)).num_pending
    except NotFoundError:
        waiting = 0  # no worker has pulled this model yet
    if waiting >= MAX_WAITING:  # ponytail: two requests at once can pass 10 by one; a lock if that ever matters
        raise Err(429, f"{waiting} jobs already waiting for {model}, retry later")
    jid = uuid.uuid4().hex
    job = core.enc({"id": jid, "action": action, "payload": payload})
    if len(job) > nc.max_payload * 0.9:
        raise too_large
    await kv.put(jid, core.enc({"status": "queued"}))  # before publishing: must not overwrite a result
    await js.publish(core.job_subject(model), job)
    return 202, _place(jid, None, None, live)


NO_JOB = "no such job (results are kept for 24 hours)"


async def _job_result(nc, jid):
    out = await (await d3_gateway.LINK.desk(nc)).job(jid)
    if out is None:
        raise d3_gateway.Err(404, NO_JOB)
    if "ok" not in out:  # waiting or running
        try:
            live = _serving(await d3_gateway._rows(nc), out["model"]) if out["state"] else []
        except Exception:  # only the guess needs the registry
            live = []
        return 200, _place(jid, out["state"], out["ahead"], live)
    ok = out.pop("ok")
    return 200, {"id": jid, "status": "completed" if ok else "failed", **out}


async def _list_queue(nc):
    """What runs and waits in the lines. A job in the queue of an older worker has no ticket: it is only counted."""
    rows, now = await d3_gateway._rows(nc), time.time()
    models = {r["install_id"]: r["capability"] for r in rows if r.get("install_id")}
    machines = {r["machine_id"]: r["machine"] for r in rows if r.get("machine_id")}
    out = []
    for t, ahead in await (await d3_gateway.LINK.desk(nc)).all():
        model = models.get(t.line, t.line)
        out.append({"id": t.id, "model": model, "machine": machines.get(t.machine or t.only), "caller": t.caller,
                    "state": t.state, "ahead": ahead, "wait_seconds": _wait(ahead, _serving(rows, model)),
                    "seconds": round(max(0, now - (t.at or now)), 1),
                    "cancellable": t.state == "waiting" and not t.only})
    return 200, {"data": out}


async def _cancel_job(nc, jid):
    try:
        await (await d3_gateway.LINK.desk(nc)).cancel(jid)
    except core.HubError as e:
        if e.reason == "no_such_job":
            raise HubError(404, NO_JOB, e.reason)
        raise HubError(409, str(e), e.reason)
    return await _job_result(nc, jid)


def _keep_desk(over):
    """What a job may wait is counted here, and orders for models are followed up (models_admin), also after a restart
    of the router and before the first request."""
    while not over.wait(2):
        try:
            d3_gateway.LINK.run(d3_gateway.LINK.desk)
            d3_gateway.LINK.run(_installed)
        except Exception:  # no hub yet: every request says so
            pass


def _wait_invite(i):
    i.why = pairing.wait_invite(i.srv)  # closes the port first


def _open_invite():
    """The invite that is open, else a new one (design of add-desktop-app, section 11)."""
    global _invite
    headless = os.environ.get("AI_HUB_HEADLESS_PAIR_PORT")  # an app started with --headless: CI pairs on loopback
    if os.environ.get("AI_HUB_LAN") == "0" and not headless:
        raise HubError(503, "other machines cannot reach this hub: allow it on the network first", "lan_disabled")
    if handover.retired() or not (core.hub_dir() / "hub-key.pem").is_file():
        raise HubError(409, "this machine is not the host of the hub: invite from the one that is", "not_host")
    with _invite_lock:
        if _invite and _invite.why is None:
            return _invite
        addrs = core.addresses()
        if headless:
            bind, port, reach = "127.0.0.1", int(headless), "127.0.0.1"
        elif addrs:
            bind, port, reach = "0.0.0.0", pairing.PAIR_PORT, addrs[0]
        else:
            raise HubError(503, "no LAN or Tailscale address on this machine", "no_lan_address")
        try:
            code, inv, sha = pairing.new_invite(KEY, addrs)
        except SystemExit as e:  # the `invite` command's way to say that it cannot pack the code
            raise HubError(500, str(e), "error")
        try:
            srv = pairing.open_invite(inv, bind, port)
        except OSError:
            raise HubError(409, f"port {port} is taken: is an `invite` window still open?", "pair_port_in_use")
        expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + pairing.TTL))
        _invite = SimpleNamespace(srv=srv, why=None, code=code, expires_at=expires, addrs=addrs,
                                  command=pairing.join_line(reach, port, code, sha))
        _invite.thread = threading.Thread(target=_wait_invite, args=(_invite,), daemon=True)
        _invite.thread.start()
        return _invite


def _cancel_invite():
    with _invite_lock:
        if _invite and _invite.why is None:
            _invite.srv.invite.cancel()
            _invite.thread.join(15)  # the port is closed when this is answered


def _invite_state(i):
    out = {"expires_at": i.expires_at, "addrs": i.addrs, "status": i.why or "waiting"}
    if not i.why:
        out.update(code=i.code, command=i.command)  # the line holds the code too
    elif i.why == "paired":
        out["peer"] = i.srv.invite.peer
    return out


def _new_code():
    with _codes_lock:
        while len(_codes) >= MAX_CODES:
            del _codes[next(iter(_codes))]  # the oldest
        code = secrets.token_urlsafe(16)
        _codes[code] = _clock() + CODE_TTL
        return code


def _use_code(code):
    with _codes_lock:
        return _clock() < _codes.pop(code, 0)


PAGE = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>API của AI Hub</title>
<style>
body { max-width: 50rem; margin: 0 auto; padding: 1rem; font: 16px/1.6 system-ui, sans-serif; overflow-wrap: break-word }
table { display: block; overflow-x: auto; border-collapse: collapse }
th, td { border: 1px solid #ccc; padding: .3rem .6rem; text-align: left }
pre { background: #f2f2f2; padding: .8rem; overflow-x: auto }
code { background: #f2f2f2 }
@media (prefers-color-scheme: dark) {
  body { background: #161616; color: #ddd }
  a { color: #8ab4f8 }
  th, td { border-color: #444 }
  pre, code { background: #262626 }
}
</style>
</head>
<body>
%s
</body>
</html>
"""


class H(d3_gateway.H):
    def do_GET(self):
        self._route()

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    def end_headers(self):
        # an answer can hold a code or the key; what is installed changes any moment
        if getattr(self, "path", "").startswith(("/v1/admin/invite", "/v1/admin/models", "/v1/admin/hf-token",
                                                 "/v1/admin/login-code", "/v1/admin/services", "/v1/login")):
            self.send_header("Cache-Control", "no-store")
        if hub := identity.hub_id():
            self.send_header("X-AI-Hub", hub)
        super().end_headers()

    def _fail(self, code, message, headers=None, reason=None, details=None):
        why = {"reason": reason, "details": details or {}} if reason else {}
        self._send(code, {"error": {"message": message, "type": "router_error", "code": code, **why}}, headers)

    def _length(self):
        n = self.headers.get("Content-Length")
        return int(n) if n is not None and n.isascii() and n.isdigit() else None

    def _refuse(self, code, message, headers=None, reason=None):
        """Fail before the body was read. Drain it first: closing on unread data resets the connection."""
        n = self._length() or 0
        while 0 < n <= MAX_FILE and (chunk := self.rfile.read(min(n, 65536))):
            n -= len(chunk)
        self._fail(code, message, headers, reason)

    def _length_or_fail(self):
        n = self._length()
        if n is None:
            missing = self.headers.get("Content-Length") is None
            self._fail(411 if missing else 400, "a valid Content-Length is required")
        return n

    def _docs(self, path):
        """Read on every request, so editing the docs needs no restart. Contacts no upstream and no hub."""
        try:
            text = (DOCS / ("openapi.json" if path == "/openapi.json" else "API.md")).read_text(encoding="utf-8-sig")
        except (OSError, ValueError):
            return self._refuse(404, "not found: see GET /docs")
        text = text.replace(DOCS_ADDRESS, base_url(self.headers.get_all("Host") or [], self.connection.getsockname()))
        kind = {"/openapi.json": "application/json", "/docs.md": "text/markdown; charset=utf-8"}.get(
            path, "text/plain; charset=utf-8")
        if path == "/docs":
            try:  # a missing or broken doc library must never stop the router
                import markdown
                text = PAGE % markdown.markdown(text, extensions=["tables", "fenced_code", "toc"])
                kind = "text/html; charset=utf-8"
            except Exception:
                pass
        data = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ui(self, path):
        """The management page, read on every request. Contacts no upstream and no hub."""
        name = path[1:].removeprefix("ui/") or "index.html"  # ROUTES lets no other folder in than fonts/
        try:
            file = UI / name
            if file.name not in os.listdir(file.parent):  # Windows opens names such as con.js everywhere
                raise FileNotFoundError(name)
            data = file.read_bytes()
            if name == "index.html":
                text = data.decode("utf-8-sig")
                for mark, value in (("__HUB_DIR__", str(ROOT)), ("__HUB_MACHINE__", socket.gethostname())):
                    text = text.replace(mark, html.escape(value))
                data = text.encode()
        except (OSError, ValueError):
            return self._refuse(404, "not found: see GET /docs")
        end = file.suffix
        kind = {".js": "text/javascript", ".css": "text/css", ".txt": "text/plain"}.get(end, "text/html")
        headers = {"Content-Type": kind + "; charset=utf-8", **UI_HEADERS, "Content-Length": str(len(data))}
        if end == ".woff2":
            headers.update({"Content-Type": "font/woff2", "Cache-Control": "public, max-age=2592000"})  # 30 days
        self.send_response(200)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _hub(self, work, reason=None):
        """Run `await work(nc)` -> (status, object) against the hub and answer with it. reason: of a hub that does not
        answer, on the paths whose errors carry one."""
        try:
            code, out = d3_gateway.LINK.run(work)
        except d3_gateway.Err as e:
            return self._fail(e.code, e.msg, {"Retry-After": "30"} if e.code == 429 else None,
                              getattr(e, "reason", None))
        except Exception as e:
            return self._fail(503, f"ai hub unreachable: {type(e.__cause__ or e).__name__}", reason=reason)
        mid = str(out.get("machine_id", ""))  # the machine that did the work
        self._send(code, out, {"X-AI-Machine": mid} if MACHINE_ID.fullmatch(mid) else None)

    def _login_code(self):
        n = self._length() or 0
        if 0 < n <= MAX_BODY:
            self.rfile.read(n)  # nothing is asked for in a body
        self._send(201, {"code": _new_code(), "expires_in": CODE_TTL})

    def _login(self):
        n = self._length()
        if n is None or n > 4096:
            return self._refuse(422, "send a small JSON body with its Content-Length", reason="bad_request")
        try:
            code = json.loads(self.rfile.read(n))["code"]
            assert isinstance(code, str)
        except (ValueError, KeyError, TypeError, AssertionError, RecursionError):
            return self._fail(422, "body must be a JSON object with a string 'code'", reason="bad_request")
        if not _use_code(code):
            return self._fail(403, "the code was used before or is too old", reason="bad_code")
        self._send(200, {"key": KEY})

    def _invite(self):
        n = self._length() or 0
        if 0 < n <= MAX_BODY:
            self.rfile.read(n)  # nothing is asked for in a body
        try:
            if self.command == "DELETE":
                _cancel_invite()
                self.send_response(204)
                return self.end_headers()
            if self.command == "POST":
                return self._send(201, _invite_state(_open_invite()))
            if not _invite:
                raise HubError(404, "nobody was invited", "no_invite")
            self._send(200, _invite_state(_invite))
        except HubError as e:
            self._fail(e.code, e.msg, reason=e.reason)

    def _change(self, mid):
        n = self._length()
        if n is None or n > 65536:
            return self._refuse(422, "send a small JSON body with its Content-Length", reason="bad_request")
        try:
            changes = json.loads(self.rfile.read(n))
            assert isinstance(changes, dict) and changes and set(changes) <= {"name", "accept_installs"}
            assert isinstance(changes.get("accept_installs", True), bool)
        except (ValueError, AssertionError, RecursionError):
            return self._fail(422, "body must be a JSON object: 'name' (string) and/or 'accept_installs' "
                                   "(true or false)", reason="bad_request")
        if "name" in changes and not identity.valid_name(changes["name"]):
            return self._fail(422, "'name' must be 1 to 40 characters without control characters", reason="bad_name")
        self._hub(lambda nc: _change_machine(nc, mid, changes), "hub_unreachable")

    def _models_admin(self):
        n = self._length() or 0
        if n > 65536:
            return self._refuse(422, "send a small JSON body with its Content-Length", reason="bad_request")
        try:
            body = json.loads(self.rfile.read(n)) if n else None
            assert body is None or isinstance(body, dict)
        except (ValueError, AssertionError, RecursionError):
            return self._fail(422, "body must be a JSON object", reason="bad_request")
        try:
            code, out = d3_gateway.LINK.run(lambda nc: models_admin.handle(nc, self.command, self.path, body,
                                                                           self.client_address[0]))
        except d3_gateway.Err as e:
            return self._fail(e.code, e.msg, None, getattr(e, "reason", "error"), getattr(e, "details", None))
        except Exception as e:
            return self._fail(503, f"ai hub unreachable: {type(e.__cause__ or e).__name__}", reason="hub_unreachable")
        if code >= 400:
            more = {k: v for k, v in out.items() if k not in ("reason", "message")}
            return self._fail(code, out.get("message", ""), None, out.get("reason", "error"), more)
        if code == 204:
            self.send_response(204)
            return self.end_headers()
        self._send(code, out)

    def _services(self, path):
        n = self._length() or 0
        if n > 65536:
            return self._refuse(422, "send a small JSON body with its Content-Length", reason="bad_request")
        try:
            body = json.loads(self.rfile.read(n)) if n else None
        except (ValueError, RecursionError):
            return self._fail(422, "body must be a JSON object", reason="bad_request")
        self._flow(lambda: flow.service().admin(self.command, path, body))

    def _flow(self, work):
        """Answer with what flow.py says: work() -> (status, object)"""
        try:
            code, out = work()
        except flow.Gone:
            return
        except flow.Refused as e:
            headers = {"Retry-After": "30"} if e.code == 429 else NO_RETRY if e.reason in flow.MAYBE_MADE else None
            return self._fail(e.code, e.msg, headers, e.reason, e.details)
        except Exception as e:
            print(f"flow: {type(e).__name__}: {e}", flush=True)
            return self._fail(500, f"the hub failed: {type(e).__name__}", NO_RETRY, "error")
        _relink(out, base_url(self.headers.get_all("Host") or [], self.connection.getsockname()))
        self._send(code, out)

    def _flow_make(self, path, fields):
        sock = self.connection.getsockname()

        def work():
            job, refs = flow.job(path, fields, lambda host: base_url([host], sock) == f"http://{host}")
            fields.clear()  # a job that waits keeps no files in memory; `refs` is emptied once they are on disk
            if job.kind == "video":
                return 200, flow.service().video(job, refs)
            return 200, flow.service().image(job, refs, serve.Answer(self.connection)._gone)
        self._flow(work)

    def _flow_get(self, tid, content, name):
        """A video's task, or a file that Flow made here; also when it is switched off by now."""
        task = flow.service().task(tid) if tid else None
        if tid and not (task and (task["status"] == "completed" or not content)):
            return self._fail(404, "the video is not there yet" if task else "no such task", reason="no_such_task")
        if tid and not content:
            if self.command == "HEAD":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                return self.end_headers()
            return self._flow(lambda: (200, task))
        file = flow.service().media(task["result"]["filename"] if tid else name)
        if not file:
            return self._fail(404, "no such file", reason="no_such_media")
        self._file(file)

    def _file(self, path):
        """A file, or the part of it that Range asks for: a browser needs that to play a video."""
        kind = {ext: mime for mime, ext in flow.RESULTS.items()}[path.suffix]
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            first, last, code = 0, size - 1, 200
            m = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", self.headers.get("Range", ""))
            if m and (m[1] or m[2]):  # any other Range may be ignored
                code = 206
                first = int(m[1]) if m[1] else max(0, size - int(m[2]))
                last = min(last, int(m[2])) if m[1] and m[2] else last
                if m[1] and m[2] and int(m[2]) < first:
                    first, last, code = 0, size - 1, 200  # not a range at all
                elif first >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
            left = last - first + 1
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(left))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            if code == 206:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(first)
            with contextlib.suppress(OSError):  # the client left
                while left and (chunk := f.read(min(left, 65536))):
                    self.wfile.write(chunk)
                    left -= len(chunk)

    def _upload(self):
        n = self._length_or_fail()
        if n is None:
            return
        if n > MAX_FILE:
            return self._fail(413, f"file larger than {MAX_FILE} bytes")  # without waiting for the body
        name = parse_qs(urlsplit(self.path).query).get("name", [""])[0]
        suffix = PurePath(name).suffix.lower()
        if not n or suffix not in SUFFIXES:
            return self._refuse(422, f"send a non-empty body and ?name=<file name ending in one of {sorted(SUFFIXES)}>")
        if not _uploads.acquire(blocking=False):
            return self._refuse(429, "too many uploads at once, retry later", {"Retry-After": "30"})
        try:
            self._store(n, suffix)
        finally:
            _uploads.release()

    def _store(self, n, suffix):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ("upload" + suffix)  # never the client's name
            with open(path, "wb") as f:
                while n and (chunk := self.rfile.read(min(n, 1 << 20))):
                    f.write(chunk)
                    n -= len(chunk)
            if n:
                return  # client gave up mid-upload: store nothing

            async def put(nc):
                if (await (await files._os(nc)).status()).size + path.stat().st_size > MAX_STORE:
                    raise d3_gateway.Err(507, "the hub's file store is full; files are removed after 24 hours")
                return 201, {"id": await files.put(nc, path)}
            self._hub(put)

    def _create_job(self):
        n = self._length_or_fail()
        if n is None:
            return
        if n > MAX_JOB_BODY:
            return self._refuse(413, f"body larger than {MAX_JOB_BODY} bytes: send files with POST /v1/files")
        body = self.rfile.read(n)
        if len(body) < n:
            return
        try:
            req = json.loads(body)
            model, action, file = req["model"], req.get("action"), req.get("file")
            payload = {} if req.get("input") is None else req["input"]
            deadline = req.get("deadline_seconds")
            assert model and isinstance(model, str) and isinstance(payload, dict)
            assert action is None or isinstance(action, str)
        except (ValueError, KeyError, TypeError, AttributeError, AssertionError, RecursionError):
            return self._fail(422, "body must be a JSON object: string 'model', optional object 'input', "
                                   "optional string 'file' and 'action'")
        if deadline is not None and not (type(deadline) is int and 1 <= deadline <= 86400):
            return self._fail(422, "'deadline_seconds' must be a whole number from 1 to 86400")
        if bad := sorted(WORKER_PATHS & payload.keys()):
            return self._fail(422, f"'input' may not set {bad}: upload with POST /v1/files and send 'file'")
        if file is not None and not (isinstance(file, str) and FILE_ID.fullmatch(file)):
            return self._fail(422, "'file' must be an id returned by POST /v1/files")
        self._hub(lambda nc: _queue_job(nc, model, action, payload, file, self._caller(), deadline))

    def _has_key(self):
        auth = self.headers.get("Authorization", "")
        given = (auth[7:] if auth.startswith("Bearer ") else "", self.headers.get("x-api-key", ""))
        return any([hmac.compare_digest(g.encode(), KEY.encode()) for g in given])

    def _is_foreign(self):
        """Sent by a page that is not the hub's own. Programs send no Origin. Not compared with Host alone: that is
        the attacker's name too when it was made to point here."""
        origin = self.headers.get("Origin")
        own = base_url(self.headers.get_all("Host") or [], self.connection.getsockname()) if origin is not None else ""
        # the part after //: a proxy in front may speak https
        return origin is not None and origin.partition("//")[2].lower() != own.partition("//")[2].lower()

    def _route(self):
        if not is_near(self.client_address[0]):
            return self._refuse(403, "the hub serves this machine, the LAN and Tailscale only",
                                reason="not_local_network")
        if self.command == "POST" and self.path in ("/v1/systemone", "/v1/login") and self._is_foreign():
            return self._refuse(403, "a web page of another address may not ask this", reason="foreign_origin")
        if self.command == "POST" and self.path == "/v1/systemone":
            return super().do_POST()
        if self.command == "GET" and self.path == "/health":
            return super().do_GET()
        path = self.path.split("?", 1)[0]
        to = None
        if not any(bad in path for bad in ("..", "%", "\\")):
            to = next((t for m, p, t in ROUTES if self.command in m and p.fullmatch(path)), None)
        if not to:
            return self._refuse(404, "not found: see GET /docs")
        if to == "docs":
            return self._docs(path)
        if to == "ui":
            return self._ui(path)
        if to == "hub":
            return self._send(200, {"hub_id": identity.hub_id(), "name": socket.gethostname(),
                                    "version": identity.VERSION, **handover.about()})
        if to == "login":
            return self._login()
        if not path.startswith("/v1/media/") and not self._has_key():
            return self._refuse(401, "bad or missing router key: see GET /docs",
                                reason="bad_key" if to in ("machines", "machine", "invite", "login_code",
                                                              "models_admin", "services") else None)
        if to == "invite":
            return self._invite()
        if to == "login_code":
            return self._login_code()
        if to == "models_admin":
            return self._models_admin()
        if to == "services":
            return self._services(path)
        if self.command != "POST" and (own := flow.OWN.fullmatch(path)):
            return self._flow_get(*own.groups())
        if to == "machines":
            return self._hub(_list_machines, "hub_unreachable")
        if to == "machine":
            return self._change(path.rsplit("/", 1)[1])
        if to == "catalog":
            return self._send(200, catalog())
        if to == "files":
            return self._upload()
        if to == "jobs":
            return self._create_job()
        if to == "queue":
            return self._hub(_list_queue)
        if to == "job":
            jid, work = path.rsplit("/", 1)[1], _cancel_job if self.command == "DELETE" else _job_result
            return self._hub(lambda nc: work(nc, jid))
        body = None
        if self.command == "POST":
            n = self._length_or_fail()
            if n is None:
                return
            if n > MAX_BODY:
                return self._fail(413, f"body larger than {MAX_BODY} bytes")
            body = self.rfile.read(n)
            if len(body) < n:
                return  # client gave up mid-upload: forward nothing
        model = None
        if body is not None and to in ("model", "9router") and path != "/v1/audio/transcriptions":  # that is a form
            try:
                model = json.loads(body)["model"].lower()
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                if to == "model":
                    return self._fail(400, "body must be a JSON object with a string 'model'")
            if model and (found := _find(model)):
                return self._ask(found, path, body)
        if (body is not None and (to == "muse-studio" or model in flow.MODELS) and flow.on()
                and flow.model_of(fields := flow.parse(self.headers.get("Content-Type"), body))):
            body = None  # see _flow_make
            return self._flow_make(path, fields)
        if to == "model":
            to = "muse-studio" if model.startswith(("muse-", "flow-")) else "9router"
        self._forward(to, body)

    def _ask(self, model, path, body):
        """A chat or an embedding for an installed model: pass its answer on as it comes."""
        right = ENDPOINTS[model["kind"]]
        if path != right:
            return self._fail(422, f"{model['name']} is called with POST {right}", reason="wrong_endpoint",
                              details={"endpoint": right})
        if len(body) > serve.MAX_BODY:
            return self._fail(413, f"body larger than {serve.MAX_BODY} bytes", reason="too_large")
        # small pieces go out at once: without this each could wait for the client's acknowledgement of the last one
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        answer, started = serve.Answer(self.connection), False
        try:
            try:
                d3_gateway.LINK.run(lambda nc: answer.ask(nc, model["install_id"], path, body, self._caller()))
            except Exception as e:
                return self._fail(503, f"ai hub unreachable: {type(e.__cause__ or e).__name__}",
                                  reason="hub_unreachable")
            for t, said, data in answer:
                if t == "start":
                    self.send_response(int(said["status"]))
                    self.send_header("Content-Type", said["ctype"])
                    self.send_header("Cache-Control", "no-store")
                    if MACHINE_ID.fullmatch(said.get("machine", "")):
                        self.send_header("X-AI-Machine", said["machine"])
                    started = True
                    self.end_headers()
                elif t == "data":
                    self.wfile.write(data)
        except core.HubError as e:
            if not started:  # else the connection just closes, without [DONE]
                code, retry = serve.STATUS.get(e.reason, (502, None))
                self._fail(code, str(e), {"Retry-After": str(retry)} if retry else None, e.reason)
        except OSError:
            pass  # the client left
        finally:
            with contextlib.suppress(Exception):  # without a hub there is nothing to close
                d3_gateway.LINK.run(answer.close)

    def _forward(self, name, body):
        url = urlsplit(MUSE_URL if name == "muse-studio" else NINE_URL)
        base = None
        if name == "muse-studio" and LINKED.fullmatch(f"{self.command} {self.path.split('?', 1)[0]}"):
            base = base_url(self.headers.get_all("Host") or [], self.connection.getsockname())
        drop = DROP_REQUEST | ({"accept-encoding"} if base else set())  # a compressed answer cannot be rewritten
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=min(5, TIMEOUT))
        key = muse_key() if name == "muse-studio" else ""
        try:
            try:
                conn.connect()
            except OSError:
                return self._fail(503, f"{name} is not reachable")
            conn.sock.settimeout(TIMEOUT)
            try:
                conn.putrequest(self.command, self.path, skip_accept_encoding=True)
                for k, v in _end_to_end(self.headers, drop):
                    conn.putheader(k, v)
                if key:
                    conn.putheader("Authorization", f"Bearer {key}")
                if body is not None:
                    conn.putheader("Content-Length", str(len(body)))
                conn.endheaders(body)
                resp = conn.getresponse()
            except TimeoutError:
                return self._fail(504, f"{name} did not answer within {TIMEOUT:g} s")
            except (OSError, http.client.HTTPException, ValueError) as e:
                return self._fail(502, f"{name} request failed: {type(e).__name__}")
            with resp:
                self._relay(name, resp, key, base)
        finally:
            conn.close()

    def _relay_linked(self, name, resp, base):
        """A whole JSON answer with its media links pointed at `base`; unreadable JSON is passed on as it came."""
        try:
            data = resp.read()
        except TimeoutError:
            return self._fail(504, f"{name} did not answer within {TIMEOUT:g} s")
        except (OSError, http.client.HTTPException) as e:
            return self._fail(502, f"{name} request failed: {type(e).__name__}")
        try:
            out = json.loads(data)
            if _relink(out, base):
                data = json.dumps(out).encode()
        except (ValueError, RecursionError):
            pass
        self.send_response(resp.status)
        for k, v in _end_to_end(resp.headers, DROP_RESPONSE | {"content-length"}):
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _relay(self, name, resp, key, base=None):
        try:
            if base and resp.status == 200 and resp.headers.get_content_type() == "application/json":
                return self._relay_linked(name, resp, base)
            if resp.status == 401:  # 401 must only ever mean "your router key is wrong"
                text = resp.read(4000).decode("utf-8", "replace")
                for secret in filter(None, (KEY, key)):
                    text = text.replace(secret, "***")
                return self._fail(502, f"{name} rejected the request (401): {text}")
            self.send_response(resp.status)
            for k, v in _end_to_end(resp.headers, DROP_RESPONSE):
                self.send_header(k, v)
            self.end_headers()
            while chunk := resp.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            pass  # either side went away mid-stream: close, add nothing


PORT_TAKEN = {errno.EADDRINUSE, errno.EACCES,  # by either name: Windows has its own numbers
              getattr(errno, "WSAEADDRINUSE", None), getattr(errno, "WSAEACCES", None)}


def serve_app(app, address):
    """Serve until the desktop app says stop, then finish what was begun."""
    active = set()  # the threads that are answering: one per request

    class Counted(H):
        def do_GET(self):
            active.add(threading.current_thread())
            try:
                super().do_GET()
            finally:
                active.discard(threading.current_thread())

        do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    try:
        server = d3_gateway.Server(address, Counted)
    except OSError as e:
        if e.errno not in PORT_TAKEN:
            raise
        print(f"port {address[1]} is taken: {e}", flush=True)
        app.fail("port_in_use")
    threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True).start()
    app.state("ready")  # only now: the port is ours
    app.stopping.wait()
    server.shutdown()
    server.server_close()  # nothing new gets in
    end = time.monotonic() + appchannel.STOP_SECONDS
    for thread in list(active):
        thread.join(max(0, end - time.monotonic()))
    if active:
        app.leave()


def main():
    global KEY
    app = appchannel.Channel() if "--app" in sys.argv[1:] else None  # started by the desktop app
    key_file = Path(KEY_FILE or core.hub_dir() / "router-key.txt")
    try:
        KEY = key_file.read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError):
        KEY = ""
    if not KEY:
        if app:
            print(f"router key file missing or empty: {key_file}", flush=True)
            app.fail("bad_config")
        sys.exit(f"router key file missing or empty: {key_file}")
    host, port = os.environ.get("AI_GATEWAY_HOST", "127.0.0.1"), int(os.environ.get("AI_GATEWAY_PORT", "8131"))
    print(f"router on {host}:{port} -> 9router, muse-studio, capability {d3_gateway.CAP}", flush=True)
    over = threading.Event()
    threading.Thread(target=_keep_desk, args=(over,), daemon=True).start()
    try:
        if app:
            return serve_app(app, (host, port))
        d3_gateway.Server((host, port), H).serve_forever()
    finally:
        over.set()


if __name__ == "__main__":
    main()
