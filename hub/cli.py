import asyncio, contextlib, json, logging, os, re, socket, sys, time, uuid
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit
from nats.errors import Error as NatsError
from . import core, registry


async def list_(nc, reg=core.REG):
    rows = core.dec((await nc.request(f"{reg}.list", b"", timeout=3)).data)
    print(f"{'MACHINE':<16} {'CAPABILITY':<14} {'STATE':<10} LAST SEEN")  # spaces: join.ps1 reads these columns
    for r in rows:
        print(f"{r['machine']:<16} {r['capability']:<14} {r['state']:<10} {r['age']}s ago")


def _client():
    """Who asks, for the turns at a model: AI_HUB_CLIENT, else the name of this machine."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", os.environ.get("AI_HUB_CLIENT") or socket.gethostname())[:64]


async def run(nc, cap, action, payload, queue, timeout=300, caller=None):
    req = {"action": action, "payload": payload}
    if not queue:
        req.update(caller=caller or _client(), seconds=timeout)  # after that nobody waits: it need not start
        r = await nc.request(core.run_subject(cap), core.enc(req), timeout=timeout)
        return core.dec(r.data)
    js, kv = await core.jetstream(nc)
    jid = uuid.uuid4().hex
    await js.publish(core.job_subject(cap), core.enc({"id": jid, **req}))
    print(f"queued job {jid}", file=sys.stderr)
    end = time.time() + timeout
    while time.time() < end:
        try:
            return core.dec((await kv.get(jid)).value)
        except Exception:  # key not there yet
            await asyncio.sleep(0.5)
    raise TimeoutError(f"no result for job {jid} yet (still queued)")


def _closed(port):
    print(f"port {port} does not answer. In an administrator PowerShell on the hub run:\n"
          f"  New-NetFirewallRule -DisplayName 'AI hub {port}' -Direction Inbound -Protocol TCP -LocalPort {port} "
          "-RemoteAddress LocalSubnet -Action Allow")


def _hub_url():
    """-> (host, port, address saved at pairing) of the hub's NATS, from what core.connect uses."""
    url, known = os.environ.get("AI_HUB_URL"), None
    if not url:
        if not (core.hub_dir() / "hub.json").is_file():
            raise RuntimeError("this machine does not know the hub: run pair.ps1, or set AI_HUB_URL")
        hub = core.hub_record()
        url, known = hub["url"], hub.get("ip")
    u = urlsplit(url if "://" in url else "nats://" + url)
    return u.hostname, u.port or 4222, known


CONNECT_WAIT = 10  # core.connect retries for ever; a few tries are enough to say the hub is not there


async def _connect():
    return await asyncio.wait_for(core.connect(), CONNECT_WAIT)


def _health(host, port):
    """GET /health -> the status code; OSError when the port does not answer."""
    c = HTTPConnection(host, port, timeout=10)  # not urllib: a system proxy must not get in between
    try:
        c.request("GET", "/health")
        return c.getresponse().status
    finally:
        c.close()


SETTLE = 15  # one full heartbeat (10 s) plus a worker's start, so a PC's second worker is listed too


RECENT = 600  # a model heard this many seconds before the check was running until the restart: it must come back


async def _models(nc, machine, since, wait, reg):
    """Wait for heartbeats of `machine` received after `since`: what a stopped worker left behind never counts.
    -> (those rows, rows of models that were running just before and have not come back, whether the machine itself
    was heard: it says so even with no model)."""
    end, seen = time.monotonic() + wait, False
    while True:
        rows = core.dec((await nc.request(f"{reg}.list", b"", timeout=3)).data)
        elapsed = time.monotonic() - since
        rows = [r for r in rows if r["machine"].casefold() == machine.casefold()]
        new = [r for r in rows if r["age"] < elapsed - 0.1]  # `age` is rounded to 0.1 s
        gone = [r for r in rows if r not in new and r["age"] < elapsed + RECENT]
        here = bool(new) or await _heard(nc, machine, since, reg)
        if seen and not gone and time.monotonic() >= since + SETTLE:  # seen: one more look, a beat comes row by row
            return new, gone, here
        seen = here
        if time.monotonic() >= end and (gone or not here):
            return new, gone, here
        await asyncio.sleep(0.5)


async def _heard(nc, machine, since, reg):
    """A heartbeat of the machine itself after `since`."""
    try:
        rows = core.dec((await nc.request(f"{reg}.machines", b"", timeout=3)).data)
    except NatsError:  # a registry from before there were any
        return False
    elapsed = time.monotonic() - since
    return any(r["name"].casefold() == machine.casefold() and r["age"] < elapsed - 0.1 for r in rows)


async def check(machine=None, wait=40, reg=core.REG):
    """Can this machine use the hub: both ports, and the models of `machine` (else all). -> exit code."""
    since, nc = time.monotonic(), None
    try:
        host, port, known = _hub_url()
        try:
            nc, why = await _connect(), None
        except (OSError, asyncio.TimeoutError, NatsError) as e:
            why = e
        # the address NATS connected to; without a connection, the one a lookup gives
        ip = nc and core._good.get(host) or await asyncio.to_thread(core.resolve, host, known)
    except (OSError, RuntimeError, ValueError, KeyError) as e:
        print(f"cannot find the hub: {e}")
        return 1
    ok = why is None
    if ok:
        print(f"hub  {ip}:{port}  ok")
    else:
        try:
            socket.create_connection((ip, port), 3).close()
            print(f"hub  {ip}:{port}  open, but no connection ({type(why).__name__}): pair this machine again")
        except OSError:
            print(f"hub  {ip}:{port}  no answer")
            _closed(port)

    api_port = int(os.environ.get("AI_GATEWAY_PORT") or registry.PORT)
    try:  # print the name only when other software on this machine gets the same address for it
        found = socket.getaddrinfo(core.HUB_NAME, None, socket.AF_INET)
    except OSError:
        found = []
    name = core.HUB_NAME if any(f[4][0] == ip for f in found) else ip
    api = f"http://{name}:{api_port}"
    try:
        status = await asyncio.to_thread(_health, ip, api_port)
        ok = ok and status == 200
        print(f"API  {api}  {'ok' if status == 200 else f'HTTP {status}'}")
    except (OSError, HTTPException):
        ok = False
        print(f"API  {api}  no answer")
        _closed(api_port)

    if nc:
        try:
            if machine:
                rows, gone, here = await _models(nc, machine, since, wait, reg)
                if rows:
                    print(f"models of {machine}: " + ", ".join(f"{r['capability']} {r['state']}" for r in rows))
                if gone:
                    ok = False
                    print(f"models of {machine}: no heartbeat in {wait} s from: "
                          + ", ".join(f"{r['capability']} (last seen {r['age']} s ago)" for r in gone))
                elif not rows and here:
                    print(f"{machine} is in the hub, with no model yet")
                elif not rows:
                    ok = False
                    print(f"models of {machine}: no heartbeat in {wait} s: is its worker running?")
            else:
                await list_(nc, reg)
        except Exception as e:
            ok = False
            print(f"the hub's registry does not answer ({type(e).__name__})")
        finally:
            await core.close(nc)
    print(f"docs {api}/docs")
    return 0 if ok else 1


async def main():
    a = sys.argv[1:]
    if not a or a[0] not in ("list", "run"):
        sys.exit("usage: python -m hub list | run <capability> <action> '<json>' [--queue]\n"
                 "       python -m hub host-setup [--tls-only] [--new-token] | invite [--host <ip>] [--give-api-key]\n"
                 "       python -m hub pair [--host <ip or name>] [--port <n>] [--code <code>] | check [--machine <name>]\n"
                 "       python -m hub app status | discover | init | adopt | pair | promote | check-host | set\n"
                 "                                                        (one JSON line on stdin)")
    try:
        nc = await _connect()
    except asyncio.TimeoutError:  # join.ps1 runs `list`: it must not hang behind a closed port
        sys.exit("cannot reach the hub: run python -m hub check")
    try:
        if a[0] == "list":
            await list_(nc)
        else:
            q = "--queue" in a
            a = [x for x in a if x != "--queue"]
            out = await run(nc, a[1], a[2], json.loads(a[3]) if len(a) > 3 else {}, q)
            print(json.dumps(out, indent=2, ensure_ascii=False))
    finally:
        await core.close(nc)


def cli():
    a = sys.argv[1:]

    def option(name):
        return a[a.index(name) + 1] if name in a[:-1] else None
    # asyncio warns about eof_received() on every TLS close, in the middle of our output.
    logging.getLogger("asyncio").setLevel(logging.ERROR)
    if a and a[0] == "app":  # for the desktop app: a JSON line in, a JSON line out
        from . import hostinit
        line = sys.stdin.buffer.readline()  # the pairing code is in here, never on the command line
        with contextlib.redirect_stdout(sys.stderr):  # warnings must not break the one line of the answer
            answer = hostinit.app(a[1] if len(a) > 1 else "", line)
        return print(json.dumps(answer))
    if a and a[0] == "check":
        sys.exit(asyncio.run(check(machine=option("--machine"))))
    if a and a[0] in ("invite", "pair", "host-setup"):
        from . import pairing  # none of these talks to NATS; outside asyncio so Ctrl+C ends invite at once
        if a[0] == "host-setup":
            return pairing.host_setup(tls_only="--tls-only" in a, new_token="--new-token" in a)
        if a[0] == "invite":
            return pairing.invite(host=option("--host"), give_api_key="--give-api-key" in a)
        port = option("--port")  # join.ps1 passes it on; other than the default only in tests
        return pairing.pair(host=option("--host"), code=option("--code"), **({"port": int(port)} if port else {}))
    asyncio.run(main())
