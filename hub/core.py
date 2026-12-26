"""Connect helper + conventions. See README for the subject table."""
import asyncio, ipaddress, json, os, re, secrets, socket, ssl, subprocess, time
from pathlib import Path
from urllib.parse import urlsplit
import nats
from nats.aio.client import Client
from nats.errors import SecureConnWantedError
from nats.js.api import KeyValueConfig, StreamConfig, RetentionPolicy

STREAM, BUCKET = "AIJOBS", "AIRESULTS"
REG = "ai.registry"          # <REG>.announce (heartbeat), <REG>.list (request)
HUB_NAME = "ai-hub.local"    # what the hub announces, and the name in its certificate
LAN_RANGES = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
# a /0 line of `route print`: gateway, interface, metric, all as bytes (the rest of the output is localised)
_ROUTE = re.compile(rb"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+)\s*$", re.M)
_good = {}  # host -> the address that last passed the certificate check in this process
run_subject = lambda cap: f"ai.{cap}.run"
job_subject = lambda cap: f"ai.job.{cap}"


def hub_dir():
    return Path.home() / ".nats-lan"


def token_path():
    return Path(os.environ.get("AI_HUB_TOKEN_FILE") or hub_dir() / "token.txt")


def _token():
    return token_path().read_text(encoding="utf-8-sig").strip()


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


def mdns_query(name, ip=None, timeout=1.0, to=("224.0.0.251", 5353)):
    """IPv4 of a .local name -> str or None. One question from an ephemeral port of the LAN card (the default
    multicast route can be a virtual card), so answers come back by unicast: binding UDP 5353 makes Windows show
    its firewall prompt, and Cancel there blocks this python.exe for good."""
    from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, const
    ip = ip or lan_ip()
    if not ip:
        return None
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
                    return socket.inet_ntoa(r.address)
    return None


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


class _PinnedClient(Client):
    """nats client that looks the hub's name up itself, so a moved hub is found again. The address that last
    worked is tried first, once: a lookup takes seconds where mDNS is blocked, and d3 connects per job.
    TLS still checks the certificate for HUB_NAME. Overrides a private method: nats-py is pinned."""

    known = None  # the address saved at pairing

    async def _connect_to_server(self, s):
        uri = s.uri
        ip = _good.pop(uri.hostname, None) or await asyncio.to_thread(resolve, uri.hostname, self.known)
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
        _good[host] = ip  # only now: this address has shown the hub's certificate
        return super()._connect_command()


async def connect():
    opts = {"connect_timeout": 3, "max_reconnect_attempts": -1}
    if url := os.environ.get("AI_HUB_URL"):
        return await nats.connect(url, token=_token(), **opts)
    saved, cert = hub_dir() / "hub.json", hub_dir() / "hub-cert.pem"
    if not (saved.is_file() and cert.is_file()):  # never guess an address and send it the token
        raise RuntimeError("this machine does not know the hub: run pair.ps1, or set AI_HUB_URL")
    hub = json.loads(saved.read_text(encoding="utf-8-sig"))
    nc = _PinnedClient()  # trusts that one certificate only, and never falls back to plain TCP
    nc.known = hub.get("ip")  # files from older pairings have none
    if nc.known:  # tried once before any lookup, like an address that worked
        _good.setdefault(urlsplit(hub["url"]).hostname, nc.known)
    await nc.connect(hub["url"], token=_token(), tls=ssl.create_default_context(cafile=cert), tls_hostname=HUB_NAME, **opts)
    return nc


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
