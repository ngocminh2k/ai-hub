"""Registry: remembers heartbeats, offline after TTL seconds of silence, answers <REG>.list.
AI_HUB_LAN=0: nothing is announced and UDP 5353 is not touched (the app, when the firewall was refused)."""
import asyncio, ipaddress, os, select, socket, sys, time
from . import appchannel, core, handover

PORT = 8131
# what a machine says about itself in its heartbeat and GET /v1/machines passes on
MACHINE_FIELDS = ("name", "os", "version", "gpu", "ram_mb", "disk_free_mb", "accept_installs", "via")
# Windows asks A and AAAA and gives up after 2.7 s: an empty or NSEC answer fails the whole lookup and no AAAA
# answer costs the full 2.7 s. So AAAA gets an address nobody has; Windows tries the IPv4 one first.
_NOBODY = socket.inet_pton(socket.AF_INET6, "fd61:6968:7562::1")


def replies(data, src, group, ip):
    """Our answers to one mDNS packet -> [(packet, where to send it)]."""
    if ipaddress.ip_address(src[0]).is_global:  # the hub is for the LAN, and [::] also hears the Internet
        return []
    from zeroconf import DNSAddress, DNSIncoming, DNSOutgoing, const  # here: without the library the registry serves
    msg = DNSIncoming(data)
    if not msg.valid or msg.is_response():
        return []
    addresses = {const._TYPE_A: socket.inet_aton(ip), const._TYPE_AAAA: _NOBODY}
    plain = src[1] != 5353  # an ordinary DNS client, such as core.mdns_query
    found, seen = [], set()
    for q in msg.questions:
        types = [t for t in addresses if q.type in (t, const._TYPE_ANY)]
        if not types or q.name.lower() != core.HUB_NAME + "." or (q.type, q.unicast) in seen:
            continue
        seen.add((q.type, q.unicast))  # one packet can repeat a question a thousand times
        out = DNSOutgoing(const._FLAGS_QR_RESPONSE | const._FLAGS_AA, multicast=not plain, id_=msg.id)
        if plain:
            out.add_question(q)
        for t in types:  # TTL 10: Windows forgets after 10 s anyway
            unique = 0 if plain else const._CLASS_UNIQUE  # the cache-flush bit
            out.add_answer_at_time(DNSAddress(q.name, t, const._CLASS_IN | unique, 10, addresses[t]), 0)
        found += [(packet, src if plain or q.unicast else group) for packet in out.packets()]
    return found


def listen(ip):
    """Sockets in the mDNS groups on the card with `ip` -> {socket: its group's address}."""
    import ifaddr
    socks = {}

    def udp(family, group):
        s = socket.socket(family, socket.SOCK_DGRAM)
        socks[s] = group
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # Windows and browsers use the port too
        if sys.platform == "darwin":  # macOS's own mDNS holds 5353: sharing takes this. Not tried on a Mac
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        return s
    try:
        s, card = udp(socket.AF_INET, ("224.0.0.251", 5353)), socket.inet_aton(ip)
        s.bind(("", 5353))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton("224.0.0.251") + card)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, card)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        index = next((a.index for a in ifaddr.get_adapters()
                      if any(i.ip == ip for i in a.ips) and any(i.is_IPv6 for i in a.ips)), None)
        if index is not None:
            s = None
            try:
                s = udp(socket.AF_INET6, ("ff02::fb", 5353, 0, index))
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                s.bind(("::", 5353))
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP,
                             socket.inet_pton(socket.AF_INET6, "ff02::fb") + index.to_bytes(4, sys.byteorder))
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, index)
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
            except OSError:  # IPv4 alone still answers
                if s:
                    del socks[s]
                    s.close()
    except BaseException:
        for s in socks:
            s.close()
        raise
    return socks


def answer(socks, ip, seconds):
    """Answer what arrives on `socks` for `seconds`, or until they are closed. Blocks: run in a thread."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0 and all(s.fileno() >= 0 for s in socks):
        try:
            # close() in another thread wakes select() on Windows; the 0.5 s cap is for where it does not
            for s in select.select(list(socks), [], [], min(left, 0.5))[0]:
                data, src = s.recvfrom(9000)
                for packet, to in replies(data, src, socks[s], ip):
                    s.sendto(packet, to)
        except OSError:  # such as Windows reporting an earlier receiver as gone; anything else reaches announce
            time.sleep(0.01)


async def announce(interval=30, ip=None, make=None):
    """Answer for ai-hub.local with this machine's LAN address. Never stops the registry. New sockets every
    `interval`, so a new address, a returned card or a broken socket heals; questions asked in that ~50 ms
    are lost, and Windows asks again after 0.4 s."""
    said = None
    while True:
        socks, wait = {}, interval
        try:
            now = await asyncio.to_thread(ip or core.lan_ip)  # runs a program
            if now:
                import zeroconf  # noqa: F401  missing: log it now, not when the first packet arrives
                socks = (make or listen)(now)
                line = f"announcing {core.HUB_NAME} -> {now}"
                if len(socks) == 1:  # Windows PCs are then slow to find the name
                    line += " (IPv4 only)"
            else:
                line = f"not announcing {core.HUB_NAME}: no LAN address"
            if line != said:
                print(line, flush=True)
                said = line
            if now:
                await asyncio.to_thread(answer, socks, now, interval)
                wait = 0
        except Exception as e:
            said = None
            print(f"announcing {core.HUB_NAME} failed: {type(e).__name__}: {e}", flush=True)
        finally:
            for s in socks:  # before the wait: nobody reads them then
                s.close()
        await asyncio.sleep(wait)


class Registry:
    def __init__(self, nc, ttl=30, reg=core.REG):
        self.nc, self.ttl, self.reg, self.t = nc, ttl, reg, {}
        self.machines = {}  # machine id -> its last beat, and the run ids seen for it

    async def start(self):
        async def on_ann(m):
            d = core.dec(m.data)  # by machine id when there is one: two machines may share a name
            key = (d.get("machine_id") or d["machine"], d["capability"])
            if d.get("machine_id") and key not in self.t:  # what this PC said by name before it was updated
                self.t.pop((d["machine"], d["capability"]), None)
            self.t[key] = {**d, "seen": time.time()}  # receive time: no clock skew
        async def on_list(m):
            now = time.time()
            rows = [{"machine": r["machine"], "capability": r["capability"],
                     "state": r["state"] if now - r["seen"] <= self.ttl else "offline",
                     "actions": r["actions"], "age": round(now - r["seen"], 1),
                     "vram_total_mb": r.get("vram_total_mb"), "vram_free_mb": r.get("vram_free_mb"),
                     "device": r.get("device"), "vram_mb": r.get("vram_mb"),  # old workers: None
                     **{k: r[k] for k in ("machine_id", "install_id", "queue", "run_seconds") if r.get(k)}}  # if said
                    for r in self.t.values()]
            await m.respond(core.enc(sorted(rows, key=lambda r: (r["capability"], r["machine"]))))
        async def on_machine(m):
            # A run id is new at every start of a worker. One that comes back after another was seen means two
            # machines run with one id (a copied folder): a restart only ever goes one way.
            d, now = core.dec(m.data), time.time()
            seen = self.machines.get(d["id"], {"beat": d, "past": set(), "returned": float("-inf")})
            if d["run_id"] != seen["beat"]["run_id"]:
                if d["run_id"] in seen["past"]:
                    seen["returned"] = now
                seen["past"].add(seen["beat"]["run_id"])  # ponytail: one entry per restart, gone with the registry
            self.machines[d["id"]] = {**seen, "beat": d, "seen": now}
        async def on_machines(m):
            now, fields = time.time(), MACHINE_FIELDS
            if b"install" in m.data:  # gateway/models_admin.py asks: with what decides about an install
                fields += "features", "pair_again"
            rows = [{"id": mid, **{k: x["beat"].get(k) for k in fields},
                     "online": now - x["seen"] <= self.ttl, "age": round(now - x["seen"], 1),
                     "duplicate_id": now - x["returned"] <= self.ttl}
                    for mid, x in self.machines.items()]
            await m.respond(core.enc(sorted(rows, key=lambda r: (str(r["name"]), r["id"]))))
        self.subs = [await self.nc.subscribe(f"{self.reg}.announce", cb=on_ann),
                     await self.nc.subscribe(f"{self.reg}.list", cb=on_list),
                     await self.nc.subscribe(f"{self.reg}.machine", cb=on_machine),
                     await self.nc.subscribe(f"{self.reg}.machines", cb=on_machines)]


async def main():
    if handover.retired():  # before connecting: it would answer beside the registry of the hub
        sys.exit(handover.CHANGED)
    app = appchannel.Channel() if "--app" in sys.argv[1:] else None  # started by the desktop app
    nc = await app.connect() if app else await core.connect()
    if nc is None:  # told to stop before the hub answered
        return
    over = await handover.serve(nc, app=bool(app))  # done: this machine is not the host any more
    await Registry(nc).start()
    print("registry up", flush=True)
    lan = os.environ.get("AI_HUB_LAN") != "0"
    if not lan:
        print(f"not announcing {core.HUB_NAME}: AI_HUB_LAN=0", flush=True)
    announcing = announce() if lan else asyncio.Event().wait()
    if not app:
        return await handover.until(over, announcing)  # for as long as the registry runs
    await nc.flush()  # ready means it is asked already
    beacon = asyncio.create_task(announcing)
    await handover.until(over, app.serve(nc))
    beacon.cancel()
    await asyncio.gather(beacon, return_exceptions=True)
    await core.close(nc)


if __name__ == "__main__":
    asyncio.run(main())
