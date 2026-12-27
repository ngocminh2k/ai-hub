"""Another machine becomes the host of the same hub (design of add-desktop-app, section 18). Every member keeps a
backup of what a host is made of; `promote` makes a host out of it; members and hosts follow the greatest
(epoch, host_id). host.json alone says whether this machine is the host. Never prints a token or a key.

`serve` (registry) and `follow` (worker) return a task that is done when the process has to end with exit code CHANGED;
the desktop app then stops all its processes, asks `hub app status` again and starts those of the role it gets."""
import asyncio, datetime, hashlib, json, os, shutil, sys, time
from types import SimpleNamespace
from urllib.parse import urlsplit

from nats.errors import NoRespondersError

from . import core, identity

CHANGED = 79         # exit code: the role of this machine changed (appchannel has 78, a wrong configuration)
BACKUP = "host-backup.json"
LIMIT = 900_000      # bytes of a backup; NATS takes 1 MiB
WATCH, LOOK = 5, 60  # a host: seconds between looks at its files, and for a host that replaced it
TICK, AGAIN, REFRESH = 1, 5, 600  # a member: between looks at its role, after no answer, after a good one
GRACE = 15           # a member that knows of a replaced host waits this long for the registry to say who it is
ANSWER = 10          # the old host has this long to answer
STOP = 40            # and this long to stop: its processes get 10 s each
_tasks = set()       # asyncio itself keeps only weak references


async def until(over, work):
    """Run `work`, the main loop of a process, until it ends by itself or `over` (from serve or follow) is done: then
    this process ends with CHANGED."""
    work = asyncio.ensure_future(work)
    await asyncio.wait({work, over}, return_when=asyncio.FIRST_COMPLETED)
    if not over.done():
        return await work
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)
    over.result()  # a failure in there is a crash, not a change
    print("the hub has another host now, or this machine changed its role: stopping", flush=True)
    sys.exit(CHANGED)


def _start(coro):
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def retired():
    """True: this machine was a host. Its registry must not even connect: it would answer beside the one of the hub."""
    return bool(core.read("host.json").get("retired"))


def about():
    """The fields `epoch` and `host_id` of GET /v1/hub and ai.registry.hub. A machine that is not the host claims
    nothing, also while its router is still running."""
    host = core.read("host.json")
    epoch, host_id = (0, "") if host.get("retired") else core.host_pair(host)
    return {"epoch": epoch, "host_id": host_id}


# ---- the backup ----

def _text(name):
    path = core.hub_dir() / name
    return identity._patient(lambda: path.read_text(encoding="utf-8-sig")) if path.is_file() else None


def _json(name):
    try:
        return json.loads(_text(name) or "null")
    except ValueError:
        return None


def _make_backup():
    """The values a host is made of: not its files, which name folders of this machine."""
    from . import pairing
    key_file = os.environ.get("AI_ROUTER_KEY_FILE")
    values = {"v": 1, "hub_id": identity.hub_id(), **about(), "name": pairing.hub_name(), "token": core._token(),
              "cert": _text("hub-cert.pem"), "key": _text("hub-key.pem"),
              "api_key": ((_text(key_file or "router-key.txt") or "").strip() or None),
              "hf_token": (_text("hf-token.txt") or "").strip() or None, "models": _json("models.json"),
              "seen_sources": _json("seen-sources.json")}
    rev = hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {**values, "rev": rev, "saved_at": now}


def _valid(b):
    """A complete backup of the hub this machine belongs to, with a certificate and a key that match."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    try:
        cert = x509.load_pem_x509_certificate(b["cert"].encode())
        key = load_pem_private_key(b["key"].encode(), None)
        mine = identity.hub_id()
        return (b["v"] == 1 and b["hub_id"] == mine and cert.fingerprint(_sha256()).hex()[:16] == mine
                and key.public_key() == cert.public_key() and bool(b["token"]) and b["token"].isprintable()
                and isinstance(b["rev"], str) and isinstance(b.get("api_key") or "", str)
                and isinstance(b.get("hf_token") or "", str))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _sha256():
    from cryptography.hazmat.primitives.hashes import SHA256
    return SHA256()


def held():
    """The backup this machine has of its hub, or None."""
    b = core.read(BACKUP)
    return b if b and _valid(b) else None


def _keep(b):
    """Save a backup that arrived, unless it is not one of this hub or comes from a host that was replaced."""
    if not isinstance(b, dict) or not _valid(b):
        return False
    if core.host_pair(b) < max(core.host_pair(held() or {}), core.host_pair(core.read("hub.json"))):
        return False
    core.save(BACKUP, b)
    return True


# ---- the host ----

async def serve(nc, app=False):
    """The registry calls this once, after connecting. Answers ai.registry.hub, ai.hub.backup and ai.hub.retire, tells
    the members when a file changed and looks for a host that replaced this one -> a task, done when this machine is
    not the host any more. app: the desktop app runs this hub and will stop NATS too. Without it (scheduled tasks)
    nothing would, so a request to retire is refused and the hub goes on as it was."""
    # A new token is not given out until NATS and the registry were restarted with it: it is changed to shut a
    # machine out, and that machine is still connected.
    me = SimpleNamespace(token=core._token(), rev=None, backup={}, taker=None, over=asyncio.Event(),
                         addrs=await asyncio.to_thread(core.addresses))

    def look_at_files():
        """-> True when the backup changed."""
        try:
            b = _make_backup()
            if b["token"] != me.token or not _valid(b):
                b = {}
        except (OSError, ValueError):  # a file is being replaced, or there is no certificate
            b = {}
        if b.get("rev") == me.rev:
            return False
        if b and len(core.enc(b)) > LIMIT:
            print(f"warning: the backup of this hub is larger than {LIMIT} bytes and is not sent to the other "
                  "machines", flush=True)
            me.rev, me.backup = b["rev"], {}
            return False
        me.rev, me.backup = b.get("rev"), b
        return bool(b)

    async def on_hub(m):
        await m.respond(core.enc({"hub_id": identity.hub_id(), "addrs": me.addrs, **about()}))

    async def on_backup(m):
        look_at_files()
        await m.respond(core.enc(me.backup))

    async def on_retire(m):
        ok = False
        try:
            d = core.dec(m.data)
            taker = core.host_pair(d)
            if app and me.taker is None and taker > core.host_pair(core.read("host.json")):
                retire(d.get("addrs"))
                me.taker = taker
            # asked again: the answer was lost. Asked by another machine: the first one has it
            ok = me.taker is not None and taker == me.taker
        except Exception as e:
            print(f"handing over failed: {type(e).__name__}", flush=True)
        await m.respond(core.enc({"ok": ok}))
        if ok:
            await nc.flush()
            me.over.set()

    async def look_for_newer():
        while True:
            try:
                me.addrs = await asyncio.to_thread(core.addresses)
                if await _yield_to_newer():
                    return me.over.set()
            except Exception as e:
                print(f"looking for a newer host failed: {type(e).__name__}", flush=True)
            await asyncio.sleep(LOOK)

    async def watch():
        look = _start(look_for_newer())
        try:
            look_at_files()
            changed = True  # members that connected before this process was ready ask now
            while not (me.over.is_set() or retired()):
                try:
                    if changed:
                        await nc.publish("ai.hub.backup.changed", core.enc({"rev": me.rev}))
                    await asyncio.wait_for(me.over.wait(), WATCH)
                except asyncio.TimeoutError:
                    pass
                except Exception as e:
                    print(f"telling the members failed: {type(e).__name__}", flush=True)
                    await asyncio.sleep(WATCH)
                changed = look_at_files()
        finally:
            look.cancel()

    for subject, cb in ((f"{core.REG}.hub", on_hub), ("ai.hub.backup", on_backup), ("ai.hub.retire", on_retire)):
        await nc.subscribe(subject, cb=cb)
    return _start(watch())


def retire(addrs=(), newer=(0, "")):
    """This machine is not the host any more, but a member of the same hub: nothing to pair again. addrs: where the new
    host is. newer: its (epoch, host_id), only when it has been seen running."""
    old = core.read("host.json")
    mine = core.host_pair(old)
    port = urlsplit(core.hub_record()["url"]).port or 4222
    core.save(BACKUP, _make_backup())  # with it this machine can become the host again, even if the other never starts
    core.save("host.json", {"v": 1, "epoch": mine[0], "host_id": mine[1] or identity.load_worker()["machine_id"],
                            "retired": True})  # from here on it is a member
    seen = max(mine, core.host_pair(dict(zip(("epoch", "host_id"), newer))))
    try:
        core.save("hub.json", {"url": f"tls://{core.HUB_NAME}:{port}", "hub_id": identity.hub_id(),
                               "addrs": core._hosts(addrs), "epoch": seen[0], "host_id": seen[1]})
    except OSError:  # core.hub_record copes with the old one
        pass


async def _yield_to_newer():
    """Retire when another host of this hub replaced this one -> True. What discover says is only a claim anybody in
    the network could make: the other one must have the hub's certificate and answer over it."""
    mine, now = identity.hub_id(), core.host_pair(core.read("host.json"))
    if not mine:  # no certificate: nothing another host says could be checked
        return False
    for h in await asyncio.to_thread(core.discover):
        if h["hub_id"] != mine or core.host_pair(h) <= now:
            continue
        nc, _ = await core.open_at(h["addr"])
        if not nc:
            continue
        try:
            got = await _ask(nc, f"{core.REG}.hub", {}, 3)
        finally:
            await nc.close()
        if got and got.get("hub_id") == mine and core.host_pair(got) > now:
            retire([h["addr"], *core._hosts(got.get("addrs"))], core.host_pair(got))
            return True
    return False


def check_host():
    """`hub app check-host`, before the host's processes start: a host that was replaced while it was off becomes a
    member."""
    if core.read("host.json") and not retired():
        asyncio.run(_yield_to_newer())


# ---- a member ----

async def follow(nc):
    """The worker calls this once, after connecting. Keeps the backup, the greatest (epoch, host_id) and the addresses
    of the hub up to date, and leaves a host that was replaced -> a task, done when this machine changed its role, or
    when the hub moved to another host: the job queue is a new one there, and this process must join it again."""
    me = SimpleNamespace(due=0.0)

    async def on_changed(m):
        me.due = 0.0
    if _url():
        await nc.subscribe("ai.hub.backup.changed", cb=on_changed)
    return _start(_follow(nc, me))


def _url():
    try:
        return core.hub_record()["url"]
    except (OSError, ValueError, KeyError):  # AI_HUB_URL on a machine that was never paired
        return None


async def _follow(nc, me):
    url, host, host_on, connection, since, known = _url(), None, None, None, 0.0, False
    member = bool(url) and not core._is_ip(urlsplit(url).hostname)
    while True:
        try:
            if _url() != url:
                return
            now = time.monotonic()
            if member and nc.is_connected:
                if nc.stats["reconnects"] != connection:
                    connection, since, known, me.due = nc.stats["reconnects"], now, False, 0.0
                if now >= me.due:
                    me.due = now + AGAIN  # first: a change that is announced during this must not be lost
                    got = await _ask(nc, f"{core.REG}.hub", {}, 3)
                    seen = core.host_pair(core.read("hub.json"))
                    if got and core.host_pair(got) < seen:
                        if host is None:
                            host, host_on = core.host_pair(got), connection
                        got = None
                        since = float("-inf")  # it has said that it was replaced: do not wait
                    if got:
                        pair = core.host_pair(got)
                        # epoch 1 is a hub that was set up, or an old one that was updated: the same machine
                        if host is not None and pair != host and pair[0] > 1 and connection != host_on:
                            await core.refresh_addresses(nc, got)
                            return
                        host, host_on, known = pair, connection, True
                        await core.refresh_addresses(nc, got)
                        if _keep(await _ask(nc, "ai.hub.backup", {}, ANSWER)) and me.due:
                            me.due = now + REFRESH
                    elif not known and seen > (0, "") and now - since >= GRACE and hasattr(nc, "skip"):
                        await nc.skip()
                    elif host is None:
                        host, host_on = (0, ""), connection
                    if not got and seen == (0, ""):  # an old hub; a registry that starts later says so
                        me.due = me.due and now + REFRESH
        except Exception as e:
            print(f"following the hub failed: {type(e).__name__}", flush=True)
        await asyncio.sleep(TICK)


async def _ask(nc, subject, data, seconds):
    """Request -> the answer as a dict, or None. Nobody listening counts as no answer only after `seconds`: the
    registry may just be starting."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        try:
            got = core.dec((await nc.request(subject, core.enc(data), timeout=left)).data)
            return got if isinstance(got, dict) else None
        except NoRespondersError:
            await asyncio.sleep(min(0.3, left))
        except Exception:  # no answer, a closed connection, not JSON
            return None


# ---- taking over ----

def promote():
    """`hub app promote`: this member becomes the host of its hub -> the new epoch. Until every old host has
    confirmed that it stopped, nothing that is in use here changes. Can be run again after being cut short."""
    from . import hostinit
    if hostinit.status()["role"] != "worker":
        raise core.HubError("not_a_worker", "only a machine that has joined a hub can take it over")
    return asyncio.run(_promote(hostinit))


async def _promote(hostinit):
    hosts = await _hosts()
    try:
        backups = [b for nc in hosts.values() if nc and _valid(b := await _ask(nc, "ai.hub.backup", {}, ANSWER) or {})]
        abouts = [await _ask(nc, f"{core.REG}.hub", {}, ANSWER) for nc in hosts.values() if nc]
        if None in hosts.values() or None in abouts:
            raise _silent("the old host is running but does not answer")
        old = held()
        if not (backups or old):
            raise core.HubError("no_backup", "the host does not answer and this machine has no backup of the hub yet")
        backup = max([*backups, *([old] if old else [])], key=core.host_pair)  # of equal ones the live one
        # the highest ever seen, not the backup's: that one can be old. At least 2: 1 is a hub that was just set up
        # or adopted, also one that is adopted after this
        known = (core.read("hub.json"), core.read("host.json"), backup, *abouts)
        epoch = max(1, *(core.host_pair(d)[0] for d in known)) + 1
        me = identity.load_worker()["machine_id"]
        _stage(hostinit, backup, epoch, me)
        try:
            if not old or old["rev"] != backup["rev"]:
                _keep(backup)
            addrs = await asyncio.to_thread(core.addresses)
            for nc in hosts.values():
                answer = await _ask(nc, "ai.hub.retire", {"epoch": epoch, "host_id": me, "addrs": addrs}, ANSWER)
                if not (answer and answer.get("ok") is True):
                    raise _silent("the old host did not confirm that it stops")
            for ip in hosts:
                await _gone(ip)
        except BaseException:
            shutil.rmtree(core.hub_dir() / hostinit.TAKEOVER, ignore_errors=True)
            raise
    finally:
        for nc in filter(None, hosts.values()):
            await nc.close()
    if not core.read("host.json"):  # a member until the real host.json is in place, wherever this is cut short
        core.save("host.json", {"v": 1, "epoch": 0, "host_id": me, "retired": True})
    hostinit.move_in(hostinit.TAKEOVER, hostinit.TAKEOVER_PARTS)
    return epoch


def _silent(why):
    return core.HubError("old_host_no_answer", f"{why}: switch that machine off, then try again. Nothing changed here")


async def _hosts():
    """The hosts of this hub that are running -> {address: client, or None for one that has the hub's certificate but
    does not let this machine in}."""
    mine, hub = identity.hub_id(), core.hub_record()

    def find():
        return [h["addr"] for h in core.discover() if h["hub_id"] == mine]
    names = [*core._hosts([hub.get("ip")]), *core._hosts(hub.get("addrs")), core.HUB_NAME]
    found = await asyncio.gather(asyncio.to_thread(find), *(asyncio.to_thread(core._lookup, n) for n in names))
    ips = list(dict.fromkeys(ip for ip in (*found[1:], *found[0]) if ip))
    hosts, servers = {}, set()
    for ip, (nc, alive) in zip(ips, await asyncio.gather(*map(core.open_at, ips))):
        server = nc and nc._server_info.get("server_id")  # one host at its LAN and its Tailscale address
        if nc and server in servers:
            await nc.close()
        elif alive:
            hosts[ip] = nc
            servers.add(server)
    return hosts


async def _gone(ip):
    """Wait until the old host has stopped its NATS."""
    end = time.monotonic() + STOP
    while True:
        nc, alive = await core.open_at(ip)
        if nc:
            await nc.close()
        if not alive:
            return
        if time.monotonic() > end:
            raise _silent("the old host confirmed that it stops but is still running")
        await asyncio.sleep(0.5)


def _stage(hostinit, backup, epoch, me):
    """The files of the new host, checked, beside the ones in use, with a .bak of each that will be replaced."""
    directory = core.hub_dir()
    port = urlsplit(core.hub_record()["url"]).port or 4222
    files = {"token.txt": backup["token"], "hub-cert.pem": backup["cert"], "hub-key.pem": backup["key"],
             "router-key.txt": backup.get("api_key"), "hf-token.txt": backup.get("hf_token"),
             **{name: json.dumps(backup[k]) for name, k in (("models.json", "models"),
                                                            ("seen-sources.json", "seen_sources"))
                if backup.get(k) is not None},
             "host.json": json.dumps({"v": 1, "epoch": epoch, "host_id": me, "retired": False}),
             "hub.json": json.dumps({"url": f"tls://127.0.0.1:{port}"})}
    if not files["router-key.txt"] and not (directory / "router-key.txt").exists():
        files["router-key.txt"] = hostinit.secrets.token_hex(32)
    hostinit.stage_hub(hostinit.TAKEOVER, {n: text for n, text in files.items() if text}, port)
    try:
        for staged in list((directory / hostinit.TAKEOVER).iterdir()):
            now = directory / staged.name
            if now.exists() and now.read_bytes() != staged.read_bytes():
                shutil.copy2(now, staged.with_name(staged.name + ".bak"))
    except BaseException:
        shutil.rmtree(directory / hostinit.TAKEOVER, ignore_errors=True)
        raise
