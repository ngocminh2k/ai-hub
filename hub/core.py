"""Connect helper + conventions. See README for the subject table."""
import asyncio, contextlib, http.client, ipaddress, json, os, re, secrets, shutil, socket, ssl, subprocess, time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit
import nats
from nats.aio.client import Client
from nats.errors import Error as NatsError, SecureConnWantedError
from nats.js.api import KeyValueConfig, StreamConfig, RetentionPolicy

STREAM, BUCKET = "AIJOBS", "AIRESULTS"
REG = "ai.registry"          # <REG>.announce (heartbeat), <REG>.list (request)
HUB_NAME = "ai-hub.local"    # what the hub announces, and the name in its certificate
API_PORT = 8131              # where a hub answers GET /v1/hub
HOST = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,251}[A-Za-z0-9_])?")  # an IPv4 address or a host name
TAILSCALE = None             # the tailscale command as a list; None: AI_HUB_TAILSCALE, else where it installs itself
TAILSCALE_PATHS = (r"C:\Program Files\Tailscale\tailscale.exe", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
LAN_RANGES = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
# a /0 line of `route print`: gateway, interface, metric, all as bytes (the rest of the output is localised)
_ROUTE = re.compile(rb"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s*$", re.M)
_good = {}  # host -> the address that last passed the certificate check in this process
run_subject = lambda cap: f"ai.{cap}.run"
job_subject = lambda cap: f"ai.job.{cap}"


class HubError(Exception):
    """Why setting up, pairing or changing a machine failed: `reason` is read by programs, the message by people."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def hub_dir():
    return Path(os.environ.get("AI_HUB_DIR") or Path.home() / ".nats-lan")


def token_path():
    return Path(os.environ.get("AI_HUB_TOKEN_FILE") or hub_dir() / "token.txt")


def _token():
    return token_path().read_text(encoding="utf-8-sig").strip()


def read(name):
    """A JSON object from the hub folder; {} when the file is missing or broken."""
    from . import identity  # identity imports this module
    path = hub_dir() / name
    try:
        return _dict(json.loads(identity._patient(lambda: path.read_text(encoding="utf-8-sig"))))
    except (OSError, ValueError):
        return {}


def save(name, data):
    """Write a JSON file of the hub folder in one step, private from the first moment."""
    from . import identity
    part = identity._part(hub_dir(), data)
    try:
        identity._patient(lambda: os.replace(part, hub_dir() / name))
    except BaseException:
        os.unlink(part)
        raise


def host_pair(d):
    """(epoch, host_id) of a host: of two hosts of one hub the greater one counts. (0, "") without usable ones, as
    from a hub of before there were any."""
    epoch, host_id = d.get("epoch"), d.get("host_id")
    if type(epoch) is int and 0 <= epoch < 2 ** 53 and re.fullmatch("[0-9a-f]{32}", str(host_id)):
        return epoch, host_id
    return 0, ""


def hub_record():
    """hub.json as the role of this machine has it. host.json alone says whether this machine is the host: hub.json is
    written after it, so a machine switched off between the two still looks in the right place."""
    hub, host = json.loads((hub_dir() / "hub.json").read_text(encoding="utf-8-sig")), read("host.json")
    url = urlsplit(hub["url"])
    if host.get("retired") and _is_ip(url.hostname):
        return {**hub, "url": f"tls://{HUB_NAME}:{url.port or 4222}"}
    if host and not host.get("retired") and url.hostname == HUB_NAME:
        return {"url": f"tls://127.0.0.1:{url.port or 4222}"}
    return hub


def _is_lan(ip):
    return any(ipaddress.ip_address(ip) in n for n in LAN_RANGES)


def output(cmd, timeout):
    """stdout of `cmd` as bytes. Not subprocess.run: on Windows, after it killed the child it waits without a limit
    for the pipe, which a grandchild or a stuck driver can still hold."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        out = p.communicate(timeout=timeout)[0]
    except BaseException:
        p.kill()
        raise
    if p.returncode:
        raise subprocess.CalledProcessError(p.returncode, cmd)
    return out


def lan_ip():
    """This machine's LAN IPv4 or None. Sends nothing. On Windows the routes are read first: with a VPN
    connected the default route is the VPN's."""
    if os.name == "nt":
        # ponytail: a VPN that adds its own /0 via a LAN-range gateway with a lower metric still wins;
        # telling it apart needs the adapter type
        try:
            out = output(["route", "print", "-4", "0.0.0.0"], 5)
            if found := [(int(m[3]), m[2].decode()) for m in _ROUTE.finditer(out) if _is_lan(m[2].decode())]:
                return min(found)[1]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # UDP connect only picks the route
        ip = s.getsockname()[0]
    return ip if _is_lan(ip) else None


def mdns_query(name, ip=None, timeout=1.0, to=("224.0.0.251", 5353), every=False):
    """IPv4 of a .local name -> str or None. One question from an ephemeral port of the LAN card (the default
    multicast route can be a virtual card), so answers come back by unicast: binding UDP 5353 makes Windows show
    its firewall prompt, and Cancel there blocks this python.exe for good.
    every: listen for the whole timeout -> the list of all addresses (two hubs can answer to one name)."""
    from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, const
    ip, found = ip or lan_ip(), []
    if not ip:
        return found if every else None
    name = name.rstrip(".").lower() + "."
    out = DNSOutgoing(const._FLAGS_QR_QUERY, multicast=False, id_=secrets.randbelow(65535) + 1)  # id 0 is refused
    out.add_question(DNSQuestion(name, const._TYPE_A, const._CLASS_IN))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
        s.bind((ip, 0))
        s.sendto(out.packets()[0], to)
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                data = s.recvfrom(9000)[0]
            except OSError:
                break
            for r in DNSIncoming(data).answers():
                if r.type == const._TYPE_A and r.name.lower() == name:
                    address = socket.inet_ntoa(r.address)
                    if not every:
                        return address
                    if address not in found:
                        found.append(address)
    return found if every else None


def resolve(host, known=None):
    """Hub host -> IPv4. .local: our own mDNS query first (the Windows resolver failed in 2 of 3 runs once),
    a few times; then the OS resolver; then `known`, the address saved at pairing. Raises OSError."""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if host.rstrip(".").lower().endswith(".local"):
        for _ in range(3):
            try:
                if ip := mdns_query(host):
                    return ip
            except Exception as e:  # zeroconf missing or blocked: the OS resolver is left
                print(f"mDNS query failed: {type(e).__name__}: {e}", flush=True)
                break
    try:
        return socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        if known:
            return known
        raise


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _hosts(value):
    """The usable addresses of a list that came from a file or from the network."""
    return [a for a in value if isinstance(a, str) and HOST.fullmatch(a)][:16] if isinstance(value, list) else []


def _dict(value):
    return value if isinstance(value, dict) else {}


def tailscale_status():
    """`tailscale status --json` -> dict; {} without Tailscale or when it cannot be read."""
    cmd = TAILSCALE
    if cmd is None:
        exe = (os.environ.get("AI_HUB_TAILSCALE") or shutil.which("tailscale")
               or next((p for p in TAILSCALE_PATHS if os.path.isfile(p)), None))
        cmd = exe and [exe]
    try:
        return _dict(json.loads(output([*cmd, "status", "--json"], 3))) if cmd else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _ipv4(addresses):
    for a in addresses if isinstance(addresses, list) else []:
        if isinstance(a, str) and _is_ip(a) and ":" not in a:
            return a


def addresses():
    """Where other machines reach this one: the LAN address, then the Tailscale address and MagicDNS name."""
    try:
        lan = lan_ip()
    except OSError:  # no network at all
        lan = None
    me = _dict(tailscale_status().get("Self"))
    name = str(me.get("DNSName") or "").rstrip(".")
    return [a for a in (lan, _ipv4(me.get("TailscaleIPs")), name if HOST.fullmatch(name) else None) if a]


def _ask_hub(ip):
    """GET /v1/hub at `ip` -> {"hub_id", "name", "epoch", "host_id"}, or None when no hub answers there."""
    conn = http.client.HTTPConnection(ip, API_PORT, timeout=2)  # not urllib: a system proxy must not get in between
    try:
        conn.request("GET", "/v1/hub")
        r = conn.getresponse()
        got = json.loads(r.read(4096))
        if r.status == 200 and re.fullmatch(r"[0-9a-f]{16}", got["hub_id"]):
            name = str(got.get("name") or "")
            epoch, host_id = host_pair(got)
            return {"hub_id": got["hub_id"], "name": "".join(c for c in name if c.isprintable())[:40],
                    "epoch": epoch, "host_id": host_id}
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        pass
    finally:
        conn.close()


def _mdns_hubs():
    try:
        return mdns_query(HUB_NAME, every=True) or []
    except Exception as e:  # zeroconf missing or blocked: the tailnet is left
        print(f"mDNS query failed: {type(e).__name__}: {e}", flush=True)
        return []


def discover():
    """The hubs this machine can see, asked at the same time: mDNS in the LAN and every online machine of the
    tailnet (.local names do not cross Tailscale) -> [{"hub_id", "name", "epoch", "host_id", "addr", "via"}], one per
    hub: of two hosts of one hub the one that took over last. What it returns is only a claim: a paired machine still
    checks the certificate."""
    with ThreadPoolExecutor(16) as pool:
        lan, status = pool.submit(_mdns_hubs), pool.submit(tailscale_status)
        peers = [_ipv4(p.get("TailscaleIPs")) for p in map(_dict, _dict(status.result().get("Peer")).values())
                 if p.get("Online")]
        targets = [(a, "lan") for a in lan.result()] + [(a, "tailscale") for a in peers if a]
        found = {}
        for (addr, via), hub in zip(targets, pool.map(_ask_hub, [a for a, _ in targets])):
            if hub and (hub["hub_id"] not in found or host_pair(hub) > host_pair(found[hub["hub_id"]])):
                found[hub["hub_id"]] = {**hub, "addr": addr, "via": via}  # the LAN ones come first
    return list(found.values())


def _lookup(host, known=None):
    try:
        return resolve(host, known)
    except OSError:
        return None


def _rediscover():
    """The address of the hub this machine is paired with, by the certificate it has, or None."""
    from . import identity  # identity imports this module
    mine = identity.hub_id()
    return next((h["addr"] for h in discover() if h["hub_id"] == mine), None)


class _PinnedClient(Client):
    """nats client that looks the hub's name up itself, so a moved hub is found again. The address that last
    worked is tried first, once: a lookup takes seconds where mDNS is blocked, and d3 connects per job. Then, one
    per attempt: the other addresses from hub.json, a lookup of the name, discover; then from the start.
    TLS still checks the certificate for HUB_NAME. Overrides a private method: nats-py is pinned."""

    known = None  # the address saved at pairing
    addrs = ()    # the other addresses of the hub
    _todo = ()    # what this round has not tried yet
    _skipped = frozenset()  # addresses of a host that was replaced: not tried again in this round
    proved = False  # a server with the hub's certificate has answered

    async def _address(self, host):
        if ip := _good.pop(host, None):
            return ip
        for _ in range(2):  # the rest of this round, or else a new one
            while self._todo:
                if (ip := await asyncio.to_thread(self._todo.pop(0))) and ip not in self._skipped:
                    return ip
            self._todo = [partial(_lookup, a) for a in self.addrs] + [partial(_lookup, host, self.known)]
            if not _is_ip(host):  # the hub's own processes use 127.0.0.1: nothing to search for
                self._todo.append(_rediscover)
        self._skipped = frozenset()  # all tried: that machine may have become the host again
        raise OSError(f"no address for {host}")

    async def skip(self):
        """Leave the host this client is connected to and try the other addresses."""
        host, ip = self._trying
        self._skipped |= {ip}
        _good.pop(host, None)
        await self.force_reconnect()

    async def _connect_to_server(self, s):
        uri = s.uri
        ip = await self._address(uri.hostname)
        self._trying = uri.hostname, ip
        s.uri = uri._replace(netloc=f"{ip}:{uri.port}")
        try:
            await super()._connect_to_server(s)
        finally:
            s.uri = uri

    def _connect_command(self):
        """The last step before the token leaves: never over plain TCP, whatever this nats-py version would do."""
        writer = getattr(self._transport, "_io_writer", None)
        if writer is None or writer.get_extra_info("ssl_object") is None:
            raise SecureConnWantedError
        host, ip = self._trying
        self.proved = True
        _good[host] = ip  # only now: this address has shown the hub's certificate
        self._todo = []
        return super()._connect_command()


async def connect():
    opts = {"connect_timeout": 3, "max_reconnect_attempts": -1}
    if url := os.environ.get("AI_HUB_URL"):
        return await nats.connect(url, token=_token(), **opts)
    saved, cert = hub_dir() / "hub.json", hub_dir() / "hub-cert.pem"
    if not (saved.is_file() and cert.is_file()):  # never guess an address and send it the token
        raise RuntimeError("this machine does not know the hub: run pair.ps1, or set AI_HUB_URL")
    hub = hub_record()
    nc = _PinnedClient()  # trusts that one certificate only, and never falls back to plain TCP
    nc.known = hub.get("ip")  # files from older pairings have none
    nc.addrs = _hosts(hub.get("addrs"))
    if nc.known:  # tried once before any lookup, like an address that worked
        _good.setdefault(urlsplit(hub["url"]).hostname, nc.known)
    await nc.connect(hub["url"], token=_token(), tls=ssl.create_default_context(cafile=cert), tls_hostname=HUB_NAME, **opts)
    return nc


async def close(nc):
    """nc.close(), also at the moment the hub ends: nats-py then cancels its own wait for the old socket, and its
    close() raises that CancelledError although nobody cancelled the caller."""
    try:
        await nc.close()
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise


async def open_at(ip):
    """One try at one address, for this hub only -> (client or None, True when the hub's certificate answered there:
    alive, even if it then refused the token)."""
    async def quiet(e):
        pass
    nc, port = _PinnedClient(), urlsplit(hub_record()["url"]).port or 4222
    try:
        await asyncio.wait_for(nc.connect(
            f"tls://{ip}:{port}", token=_token(), tls=ssl.create_default_context(cafile=hub_dir() / "hub-cert.pem"),
            tls_hostname=HUB_NAME, connect_timeout=3, allow_reconnect=False, max_reconnect_attempts=1,
            reconnect_time_wait=0, error_cb=quiet), 8)
        return nc, True
    except (OSError, NatsError, asyncio.TimeoutError):
        with contextlib.suppress(Exception):
            await nc.close()
        return None, nc.proved


async def refresh_addresses(nc, got=None):
    """Ask the hub where else it can be reached and which host it has (or take `got`, its answer), and keep that in
    hub.json -> True when the answer was usable. handover.follow calls this after connecting and every 10 minutes. A
    hub from before this does not answer: the addresses already known stay."""
    try:
        hub = hub_record()
        host = urlsplit(hub["url"]).hostname
        if _is_ip(host):  # the hub's own machine
            return False
        from . import identity  # identity imports this module
        mine = identity.hub_id()
        got = got or dec((await nc.request(f"{REG}.hub", b"", timeout=3)).data)
        addrs, now, seen = _hosts(got.get("addrs")), host_pair(got), host_pair(hub)
        if not (addrs or now[0]) or got.get("hub_id") not in (None, mine) or now < seen:
            return False
        addrs = addrs or _hosts(hub.get("addrs"))
        new = {**hub, "hub_id": mine, "addrs": addrs}
        if now > seen:
            new.update(epoch=now[0], host_id=now[1])
            if host in _good:  # not the address of the machine that was the host before
                new["ip"] = _good[host]
        if new != hub:
            save("hub.json", new)
    except Exception:  # no responder, a bad answer, a file that cannot be written: connecting works as before
        return False
    if isinstance(nc, _PinnedClient):
        nc.addrs = addrs
    return True


async def jetstream(nc):
    """Idempotently ensure the job stream (work queue) + result KV exist."""
    js = nc.jetstream()
    await js.add_stream(StreamConfig(name=STREAM, subjects=["ai.job.>"], retention=RetentionPolicy.WORK_QUEUE))
    kv = await js.create_key_value(config=KeyValueConfig(bucket=BUCKET, ttl=86400))
    return js, kv


def enc(d):
    return json.dumps(d).encode()


def dec(b):
    return json.loads(b.decode())
