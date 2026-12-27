"""lan-discovery: which address the hub is, host-setup, TLS pinning, announcing and reconnecting."""
import asyncio, contextlib, json, os, shutil, socket, ssl, subprocess, sys, threading, time, uuid, warnings

import pytest

from fakes import free_port
from tlshub import TOKEN, Impostor, make_hub, nats_server, need_nats
from hub import core, pairing, registry
from hub.registry import Registry
from hub.worker import Worker

mdns_query = core.mdns_query  # the real one: conftest replaces it in every test


def paired(directory, port, host="ai-hub.local"):
    """What pairing leaves on a machine: token, pinned certificate (already there) and hub.json."""
    (directory / "token.txt").write_text(TOKEN, encoding="utf-8")
    (directory / "hub.json").write_text(json.dumps({"url": f"tls://{host}:{port}"}), encoding="utf-8")


@pytest.fixture
def unpaired_env(monkeypatch):
    monkeypatch.delenv("AI_HUB_URL", raising=False)
    monkeypatch.delenv("AI_HUB_TOKEN_FILE", raising=False)


@pytest.fixture
def calls(monkeypatch):
    seen = []

    async def fake(url, **kw):
        seen.append((url, kw))
        return "nc"
    monkeypatch.setattr(core.nats, "connect", fake)
    return seen


# ---- which address ----

def test_ai_hub_url_wins_over_pairing_and_is_used_as_before(isolated_hub, monkeypatch, calls, tmp_path):
    paired(isolated_hub, 4222)
    token = tmp_path / "t.txt"
    token.write_text("envtoken")
    monkeypatch.setenv("AI_HUB_URL", "nats://10.0.0.5:4222")
    monkeypatch.setenv("AI_HUB_TOKEN_FILE", str(token))
    assert asyncio.run(core.connect()) == "nc"
    assert calls == [("nats://10.0.0.5:4222",
                      {"token": "envtoken", "connect_timeout": 3, "max_reconnect_attempts": -1})]


@pytest.mark.parametrize("missing", ["hub.json", "hub-cert.pem", "both"])
def test_not_paired_and_no_url_sends_nothing(isolated_hub, unpaired_env, calls, missing):
    (isolated_hub / "token.txt").write_text(TOKEN)
    if missing == "hub-cert.pem":
        (isolated_hub / "hub.json").write_text('{"url": "tls://ai-hub.local:4222"}')
    if missing == "hub.json":
        (isolated_hub / "hub-cert.pem").write_text("x")
    with pytest.raises(RuntimeError) as e:
        asyncio.run(core.connect())
    assert "pair.ps1" in str(e.value) and "AI_HUB_URL" in str(e.value) and TOKEN not in str(e.value)
    assert not calls


def test_no_hardcoded_hub_address():
    root = core.Path(core.__file__).parent.parent
    for f in [*root.glob("hub/*.py"), *root.glob("gateway/*.py")]:
        assert "192.168.1.30" not in f.read_text(encoding="utf-8-sig"), f


def test_worker_exits_non_zero_when_not_paired(tmp_path):
    import os, sys
    env = {k: v for k, v in os.environ.items() if k != "AI_HUB_URL"} | {"USERPROFILE": str(tmp_path), "HOME": str(tmp_path)}
    r = subprocess.run([sys.executable, "-m", "hub.worker", "--adapters", "d3"], env=env, timeout=30,
                       cwd=core.Path(core.__file__).parent.parent, capture_output=True, text=True)
    assert r.returncode != 0 and "pair.ps1" in r.stderr and "AI_HUB_URL" in r.stderr


# ---- name resolution ----

def test_resolve_keeps_an_ip_and_asks_mdns_for_local_names(monkeypatch):
    asked = []
    monkeypatch.setattr(core, "mdns_query", lambda name, **kw: asked.append(name) or ("10.0.0.9" if len(asked) > 2 else None))
    monkeypatch.setattr(core.socket, "getaddrinfo", lambda *a, **kw: pytest.fail("asked the OS"))
    assert core.resolve("10.1.2.3") == "10.1.2.3" and not asked
    assert core.resolve("ai-hub.local") == "10.0.0.9" and asked == ["ai-hub.local"] * 3


def test_resolve_falls_back_to_the_os_when_mdns_fails(monkeypatch):
    def boom(name, **kw):
        raise OSError("no multicast")
    monkeypatch.setattr(core, "mdns_query", boom)
    monkeypatch.setattr(core.socket, "getaddrinfo",
                        lambda *a, **kw: [(socket.AF_INET, 1, 6, "", ("10.0.0.7", 0))])
    assert core.resolve("ai-hub.local") == "10.0.0.7"
    assert core.resolve("hub.example") == "10.0.0.7"


@contextlib.contextmanager
def responder(*answers):
    """A stand-in for the mDNS group on loopback: per query, replies with each (name, ip) or raw bytes.
    -> (address, source ports of the queries, question names)."""
    from zeroconf import DNSAddress, DNSIncoming, DNSOutgoing, const
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    ports, names = [], []

    def serve():
        with contextlib.suppress(OSError):
            while True:
                data, peer = s.recvfrom(9000)
                query = DNSIncoming(data)
                ports.append(peer[1])
                names.extend(q.name for q in query.questions)
                for a in answers:
                    if isinstance(a, tuple):
                        out = DNSOutgoing(const._FLAGS_QR_RESPONSE | const._FLAGS_AA, multicast=False, id_=query.id)
                        out.add_answer_at_time(DNSAddress(a[0], const._TYPE_A, const._CLASS_IN, 120,
                                                          socket.inet_aton(a[1])), 0)
                        a = out.packets()[0]
                    s.sendto(a, peer)
    threading.Thread(target=serve, daemon=True).start()
    try:
        yield s.getsockname(), ports, names
    finally:
        s.close()


def test_mdns_query_asks_once_from_an_ephemeral_port(monkeypatch):
    with responder(b"junk", ("other.local.", "10.0.0.1"), ("AI-Hub.local.", "10.0.0.3")) as (to, ports, names):
        assert mdns_query("ai-hub.local", ip="127.0.0.1", to=to) == "10.0.0.3"
        monkeypatch.setattr(core, "lan_ip", lambda: "127.0.0.1")
        assert mdns_query("Ai-Hub.local.", to=to) == "10.0.0.3"
    assert names == ["ai-hub.local."] * 2 and 5353 not in ports


def test_mdns_query_gives_up_on_silence_and_without_a_lan_card(monkeypatch):
    with responder(("other.local.", "10.0.0.1")) as (to, ports, names):
        assert mdns_query("ai-hub.local", ip="127.0.0.1", timeout=0.3, to=to) is None
        monkeypatch.setattr(core, "lan_ip", lambda: None)
        assert mdns_query("ai-hub.local", to=to) is None
    assert len(ports) == 1


# ---- host-setup ----

def test_host_setup_writes_tls_once_and_prints_no_token(tmp_path, capsys):
    need_nats()
    conf = make_hub(tmp_path, free_port())
    cert, key = (tmp_path / "hub-cert.pem").read_bytes(), (tmp_path / "hub-key.pem").read_bytes()
    text = conf.read_text(encoding="utf-8")
    pairing.host_setup(conf, tmp_path)
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err
    assert (tmp_path / "hub-cert.pem").read_bytes() == cert and (tmp_path / "hub-key.pem").read_bytes() == key
    assert conf.read_text(encoding="utf-8") == text and text.count("include") == 1
    assert (tmp_path / "nats.conf.bak").read_text(encoding="utf-8").count("include") == 0
    r = subprocess.run(["nats-server", "-t", "-c", str(conf)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_host_setup_needs_an_existing_conf(tmp_path):
    with pytest.raises(SystemExit):
        pairing.host_setup(tmp_path / "nats.conf", tmp_path)
    assert not (tmp_path / "hub-key.pem").exists()


# ---- only the real hub gets the token ----

def resolves_to(monkeypatch, *ips):
    """core.resolve stand-in; change box[0] to move the hub."""
    box = [ips[0]]
    monkeypatch.setattr(core, "resolve", lambda name, known=None: box[0])
    return box


def test_paired_machine_connects_over_tls_and_old_client_still_gets_in(isolated_hub, unpaired_env, monkeypatch):
    port = free_port()
    conf = make_hub(isolated_hub, port)
    paired(isolated_hub, port)
    resolves_to(monkeypatch, "127.0.0.1")

    async def go():
        nc = await asyncio.wait_for(core.connect(), 10)
        assert nc._transport_encrypted
        old = await core.nats.connect(f"nats://127.0.0.1:{port}", token=TOKEN, connect_timeout=3)
        async def answer(m):
            await m.respond(b"job")
        await old.subscribe("x", cb=answer)
        await old.flush()
        assert (await nc.request("x", b"", timeout=3)).data == b"job"
        await nc.close()
        await old.close()
    with nats_server(conf, "127.0.0.1", port):
        asyncio.run(go())


def server_context(directory):
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(directory / "hub-cert.pem", directory / "hub-key.pem")
    return ctx


@pytest.mark.parametrize("kind", ["other certificate", "no TLS"])
def test_impostor_never_receives_the_token(isolated_hub, unpaired_env, monkeypatch, tmp_path, kind):
    make_hub(isolated_hub, 1)  # the certificate pinned on this machine
    make_hub(tmp_path, 1)      # the impostor's own
    resolves_to(monkeypatch, "127.0.0.1")

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(core.connect(), 4)
    with Impostor(server_context(tmp_path) if kind == "other certificate" else None) as fake:
        paired(isolated_hub, fake.port)
        asyncio.run(go())
    assert fake.clients and TOKEN.encode() not in fake.got


def test_impostor_with_the_pinned_key_would_receive_it(isolated_hub, unpaired_env, monkeypatch):
    """Guards the two tests above: the fake does record the token when TLS verification passes."""
    make_hub(isolated_hub, 1)
    resolves_to(monkeypatch, "127.0.0.1")

    async def go():
        await (await asyncio.wait_for(core.connect(), 4)).close()
    with Impostor(server_context(isolated_hub)) as fake:
        paired(isolated_hub, fake.port)
        asyncio.run(go())
    assert TOKEN.encode() in fake.got


# ---- reconnect after the hub moved ----

class Idle:
    capability, actions = "moved", ["x"]

    async def state(self):
        return "ready"


def test_worker_reconnects_when_the_name_points_elsewhere(isolated_hub, unpaired_env, monkeypatch, tmp_path):
    port = free_port()
    old = make_hub(isolated_hub, port)
    for f in ("hub-cert.pem", "hub-key.pem"):
        shutil.copy(isolated_hub / f, tmp_path / f)  # same hub, new address
    new = make_hub(tmp_path, port, listen="127.0.0.2")
    for conf in (old, new):  # the worker needs JetStream
        js = str(conf.parent / "js").replace("\\", "/")
        conf.write_text(conf.read_text(encoding="utf-8") + f'jetstream {{ store_dir: "{js}" }}\n', encoding="utf-8")
    paired(isolated_hub, port)
    address = resolves_to(monkeypatch, "127.0.0.1")
    reg = f"ai.test.moved.{uuid.uuid4().hex[:8]}"

    async def listed(nc):
        await Registry(nc, reg=reg).start()
        for _ in range(100):
            rows = core.dec((await nc.request(f"{reg}.list", b"", timeout=2)).data)
            if rows:
                return [r["machine"] for r in rows]
            await asyncio.sleep(0.1)

    async def go():
        with nats_server(old, "127.0.0.1", port):
            w = Worker(await asyncio.wait_for(core.connect(), 10), "m1", [Idle()], hb=0.2, reg=reg)
            await w.start()
        with nats_server(new, "127.0.0.2", port):
            address[0] = "127.0.0.2"
            hub = await asyncio.wait_for(core.connect(), 10)
            try:
                assert await listed(hub) == ["m1"]
            finally:
                await w.stop()
                await hub.close()
    asyncio.run(go())


# ---- announcing ----

A, AAAA, TXT, HTTPS, ANY = 1, 28, 16, 65, 255
NOBODY = socket.inet_pton(socket.AF_INET6, "fd61:6968:7562::1")
GROUP, LAN_IP = ("224.0.0.251", 5353), "192.168.1.10"


def question(*asked, port=5353, unicast=False, id_=0, name="ai-hub.local.", response=False):
    """A packet asking for the types `asked` -> what replies() makes of it: [(parsed, raw, destination)]."""
    from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, const
    out = DNSOutgoing(const._FLAGS_QR_RESPONSE if response else const._FLAGS_QR_QUERY, multicast=not id_, id_=id_)
    for t in asked:
        out.add_question(DNSQuestion(name, t, const._CLASS_IN | (const._CLASS_UNIQUE if unicast else 0)))
    got = registry.replies(out.packets()[0], ("192.168.1.50", port), GROUP, LAN_IP)
    return [(DNSIncoming(packet), packet, to) for packet, to in got]


def records(msg):
    return sorted((r.type, r.address) for r in msg.answers())


def test_a_multicast_question_gets_name_and_address_to_the_group():
    (msg, raw, to), = question(A)
    assert to == GROUP and (msg.id, msg.flags, msg.num_questions) == (0, 0x8400, 0)
    assert (msg.num_authorities, msg.num_additionals) == (0, 0)  # nothing but the address goes out
    record, = msg.answers()
    assert (record.name, record.ttl, records(msg)) == ("ai-hub.local.", 10, [(A, socket.inet_aton(LAN_IP))])
    assert raw[28:30] == b"\x80\x01"  # class IN with the cache-flush bit (header 12 + name 14 + type 2)


def test_aaaa_is_an_address_nobody_has_and_unicast_is_answered_to_the_source():
    (msg, _, to), = question(AAAA, unicast=True)
    assert to == ("192.168.1.50", 5353) and records(msg) == [(AAAA, NOBODY)]


def test_every_question_in_a_packet_is_answered_any_case():
    both = [(A, socket.inet_aton(LAN_IP)), (AAAA, NOBODY)]
    assert [records(m) for m, _, _ in question(A, AAAA)] == [both[:1], both[1:]]
    assert [records(m) for m, _, _ in question(ANY)] == [both]
    assert [records(m) for m, _, _ in question(A, name="AI-Hub.LOCAL.")] == [both[:1]]


def test_other_questions_and_junk_get_nothing():
    assert question(A, name="other.local.") == question(TXT, HTTPS) == question(A, response=True) == []
    for junk in (b"", b"junk", bytes(range(40))):
        assert registry.replies(junk, ("192.168.1.50", 5353), GROUP, LAN_IP) == []


def test_a_plain_dns_client_gets_its_id_and_question_back():
    (msg, _, to), = question(A, port=50000, id_=77)
    assert to == ("192.168.1.50", 50000) and (msg.id, msg.flags, msg.num_questions) == (77, 0x8400, 1)
    assert (msg.questions[0].name, msg.questions[0].type) == ("ai-hub.local.", A)
    assert records(msg) == [(A, socket.inet_aton(LAN_IP))] and not any(r.unique for r in msg.answers())


def test_only_the_lan_is_answered():
    packet = bytes.fromhex("000000000001000000000000" "0661692d687562056c6f63616c00" "00010001")

    def answered(source):
        return len(registry.replies(packet, (source, 5353), GROUP, LAN_IP))
    assert [answered(s) for s in ("8.8.8.8", "2001:4860:4860::8888")] == [0, 0]
    assert [answered(s) for s in ("192.168.1.50", "10.2.3.4", "fe80::1%4", "127.0.0.1")] == [1] * 4


def test_a_repeated_question_is_answered_once():
    assert len(question(*[A] * 200)) == 1
    assert len(question(*[A, AAAA] * 100)) == 2


def udp(family=socket.AF_INET, address=("127.0.0.1", 0)):
    s = socket.socket(family, socket.SOCK_DGRAM)
    s.bind(address)
    return s


def test_announce_answers_on_loopback_follows_the_address_and_stops_fast(capsys):
    with udp() as free:
        to = free.getsockname()
    seq, made = [None, LAN_IP], []

    def make(ip):
        made.append(udp(address=to))
        return {made[-1]: ("127.0.0.1", 9)}

    async def answered(want):
        for _ in range(30):
            if await asyncio.to_thread(mdns_query, "ai-hub.local", "127.0.0.1", 0.3, to) == want:
                return True
            await asyncio.sleep(0.02)
        return False

    async def go(interval):
        t = asyncio.create_task(registry.announce(interval, ip=lambda: seq.pop(0) if len(seq) > 1 else seq[0], make=make))
        assert await answered(seq[-1])
        if interval < 1:
            with udp() as gone:  # asks and leaves: on Windows the answer comes back as ConnectionResetError
                gone.sendto(bytes.fromhex("000100000001000000000000" "0661692d687562056c6f63616c00" "00010001"), to)
            assert await answered(LAN_IP)
            seq[:] = ["192.168.1.20"]
            assert await answered("192.168.1.20")
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
        assert all(s.fileno() == -1 for s in made)
        return time.monotonic()
    asyncio.run(go(0.1))
    assert capsys.readouterr().out.splitlines() == [
        "not announcing ai-hub.local: no LAN address",
        f"announcing ai-hub.local -> {LAN_IP} (IPv4 only)", "announcing ai-hub.local -> 192.168.1.20 (IPv4 only)"]
    cancelled = asyncio.run(go(30))
    assert time.monotonic() - cancelled < 2  # asyncio.run waited for the answering thread


def test_announce_failure_is_logged_and_retried(capsys):
    rounds = []

    def make(ip):
        rounds.append(ip)
        if len(rounds) == 1:
            raise OSError("mDNS blocked")
        return {udp(): GROUP, udp(): GROUP}  # two, as with IPv6: no "IPv4 only"

    async def go():
        t = asyncio.create_task(registry.announce(0.01, ip=lambda: LAN_IP, make=make))
        for _ in range(200):
            if len(rounds) >= 3:
                break
            await asyncio.sleep(0.01)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert capsys.readouterr().out.splitlines() == [
        "announcing ai-hub.local failed: OSError: mDNS blocked", f"announcing ai-hub.local -> {LAN_IP}"]


def test_an_unexpected_error_is_logged_and_the_sockets_closed_while_waiting(monkeypatch, capsys):
    def broken(*a):
        raise ValueError("bug")
    monkeypatch.setattr(registry, "replies", broken)
    made = []

    def make(ip):
        made.append(udp())
        return {made[-1]: GROUP}

    async def go():
        t = asyncio.create_task(registry.announce(30, ip=lambda: LAN_IP, make=make))
        with udp() as asker:
            for _ in range(200):
                if made and made[0].fileno() == -1:
                    break
                if made:
                    asker.sendto(b"x", made[0].getsockname())
                await asyncio.sleep(0.01)
        assert made[0].fileno() == -1 and len(made) == 1 and not t.done()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert "announcing ai-hub.local failed: ValueError: bug" in capsys.readouterr().out


@pytest.mark.parametrize("cancelled", [False, True])
def test_closing_while_the_hub_ends_is_no_cancellation(monkeypatch, isolated_hub, cancelled):
    """nats-py cancels its own wait for the old socket then, and its close() raised that as if the caller had been
    cancelled. A caller that really is cancelled still is."""
    (isolated_hub / "token.txt").write_text(TOKEN)

    async def hub(reader, writer):
        writer.write(b'INFO {"server_id":"x","version":"2.15.4","max_payload":1048576,"proto":1}\r\n')
        while not (await reader.readline()).startswith(b"PING"):
            pass
        writer.write(b"PONG\r\n")
        await writer.drain()
        writer.close()  # EOF, as from a hub that ends on a Mac; on Windows a killed one resets the connection

    async def go():
        server = await asyncio.start_server(hub, "127.0.0.1", 0)
        monkeypatch.setenv("AI_HUB_URL", f"nats://127.0.0.1:{server.sockets[0].getsockname()[1]}")
        nc = await core.connect()
        while not (nc._reconnection_task and nc._transport._io_writer.is_closing()):  # it waits for the old socket
            await asyncio.sleep(0)
        if cancelled:
            asyncio.current_task().cancel()
        try:
            await core.close(nc)
        finally:
            server.close()
            assert nc.is_closed
    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(asyncio.wait_for(go(), 10))
    else:
        asyncio.run(asyncio.wait_for(go(), 10))


def test_real_sockets_answer_on_the_loopback_card(monkeypatch):
    import ifaddr
    from zeroconf import DNSIncoming, DNSOutgoing, DNSQuestion, const
    # a name of its own: the live hub on this PC cannot answer it, and nobody on the LAN gets an answer from us
    name = f"t-{uuid.uuid4().hex[:8]}.local"
    monkeypatch.setattr(core, "HUB_NAME", name)
    card = next(a for a in ifaddr.get_adapters() if any(i.ip == "127.0.0.1" for i in a.ips))
    socks = registry.listen("127.0.0.1")
    thread = threading.Thread(target=registry.answer, args=(socks, "127.0.0.1", 30), daemon=True)
    thread.start()
    try:
        out4, *out6 = socks  # answers must leave by this card, not by the default multicast route
        assert out4.getsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, 4) == socket.inet_aton("127.0.0.1")
        assert [s.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF) for s in out6] == [card.index] * len(out6)
        assert any(mdns_query(name, ip="127.0.0.1") == "127.0.0.1" for _ in range(5))
        if any(i.is_IPv6 for i in card.ips):
            assert len(socks) == 2
            out = DNSOutgoing(const._FLAGS_QR_QUERY, multicast=False, id_=5)
            out.add_question(DNSQuestion(name + ".", AAAA, const._CLASS_IN))
            with udp(socket.AF_INET6, ("::", 0)) as s:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, card.index)
                s.settimeout(1)
                for _ in range(5):
                    try:
                        s.sendto(out.packets()[0], ("ff02::fb", 5353, 0, card.index))
                    except OSError as e:  # our own question: nothing was sent that the hub could answer
                        assert os.name != "nt"
                        warnings.warn(f"IPv6 not tested, ff02::fb cannot be reached over {card.nice_name} here: {e}")
                        break
                    with contextlib.suppress(TimeoutError):
                        assert records(DNSIncoming(s.recvfrom(9000)[0])) == [(AAAA, NOBODY)]
                        break
                else:
                    pytest.fail("no answer over ff02::fb")
    finally:
        for s in socks:
            s.close()
        thread.join(5)
    assert not thread.is_alive()


def routes(monkeypatch, out, name="nt"):
    """`route print` stand-in (bytes, or an exception to raise) and the OS -> the calls made."""
    calls = []

    def output(cmd, timeout):
        calls.append((cmd, timeout))
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(core, "output", output, raising=False)
    monkeypatch.setattr(core.os, "name", name)
    return calls


def default_route_leaves_by(monkeypatch, ip):
    class S:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def connect(self, addr):
            pass

        def getsockname(self):
            return (ip, 1)
    monkeypatch.setattr(core.socket, "socket", S)


HEAD = b"Active Routes:\r\nNetwork Destination        Netmask          Gateway       Interface  Metric\r\n"
LAN_ROW = b"          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.30     35\r\n"
TAIL = b"===\r\nPersistent Routes:\r\n"
NONE = TAIL + b"  None\r\n"


def row(dest, mask, gateway, interface, metric):
    return f"  {dest:>15}  {mask:>15}  {gateway:>15}  {interface:>15}  {metric}\r\n".encode()


@pytest.mark.parametrize("out,want", [
    pytest.param(HEAD + LAN_ROW + NONE, "192.168.1.30", id="plain"),
    pytest.param(HEAD + row("0.0.0.0", "0.0.0.0", "On-link", "10.2.0.2", 5) + LAN_ROW + NONE,
                 "192.168.1.30", id="WireGuard on-link /0"),
    pytest.param(HEAD + LAN_ROW + row("0.0.0.0", "128.0.0.0", "10.8.0.1", "10.8.0.6", 3)
                 + row("128.0.0.0", "128.0.0.0", "10.8.0.1", "10.8.0.6", 3) + NONE, "192.168.1.30", id="OpenVPN /1"),
    pytest.param(HEAD + row("0.0.0.0", "248.0.0.0", "On-link", "172.16.0.2", 5) + LAN_ROW + NONE,
                 "192.168.1.30", id="WARP"),
    pytest.param(HEAD + LAN_ROW + row("0.0.0.0", "0.0.0.0", "192.168.1.1", "192.168.1.80", 25) + NONE,
                 "192.168.1.80", id="two cards, lowest metric"),
    pytest.param(HEAD + LAN_ROW + TAIL + b"  Network Address          Netmask  Gateway Address  Metric\r\n"
                 b"          0.0.0.0          0.0.0.0      192.168.1.1       1\r\n", "192.168.1.30",
                 id="persistent route"),
    pytest.param(HEAD + row("0.0.0.0", "0.0.0.0", "Auf Verbindung", "10.2.0.2", 5) + LAN_ROW + TAIL,
                 "192.168.1.30", id="German on-link"),
    pytest.param(b" 18...c8 5e a9 ......Bluetooth-Ger\x84t\r\n" + HEAD + LAN_ROW + TAIL, "192.168.1.30",
                 id="non-ASCII adapter name"),
])
def test_lan_ip_takes_the_lan_card_from_the_routes_while_a_vpn_is_up(monkeypatch, out, want):
    calls = routes(monkeypatch, out)
    default_route_leaves_by(monkeypatch, "10.2.0.2")  # the VPN
    assert core.lan_ip() == want
    assert calls == [(["route", "print", "-4", "0.0.0.0"], 5)]


@pytest.mark.parametrize("out,name", [
    pytest.param(b"", "nt", id="nothing"),
    pytest.param(HEAD + row("0.0.0.0", "0.0.0.0", "100.64.0.1", "100.80.1.2", 1) + NONE, "nt", id="no LAN card"),
    pytest.param(OSError("no route.exe"), "nt", id="cannot run"),
    pytest.param(subprocess.TimeoutExpired("route", 5), "nt", id="hangs"),
    pytest.param(HEAD + LAN_ROW + NONE, "posix", id="other OS"),
])
def test_lan_ip_falls_back_to_the_default_route(monkeypatch, out, name):
    calls = routes(monkeypatch, out, name)
    default_route_leaves_by(monkeypatch, "192.168.1.5")
    got = core.lan_ip()
    monkeypatch.undo()  # os.name back before anything else runs
    assert got == "192.168.1.5" and bool(calls) == (name == "nt")


@pytest.mark.parametrize("ip,want", [("192.168.1.5", "192.168.1.5"), ("10.2.3.4", "10.2.3.4"),
                                     ("172.16.0.2", "172.16.0.2"), ("172.32.0.2", None), ("100.80.1.2", None),
                                     ("127.0.0.1", None), ("169.254.3.3", None), ("8.8.8.8", None)])
def test_lan_ip_takes_only_private_lan_ranges(monkeypatch, ip, want):
    class S:
        def __init__(self, *a):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def connect(self, addr):
            pass

        def getsockname(self):
            return (ip, 1)
    routes(monkeypatch, b"")
    monkeypatch.setattr(core.socket, "socket", S)
    assert core.lan_ip() == want


@pytest.mark.skipif(core.os.name != "nt", reason="route print is Windows")
def test_lan_ip_is_back_in_time_when_route_holds_its_pipe_open(monkeypatch):
    held = ("import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'], stdout=sys.stdout); time.sleep(12)")
    real = subprocess.Popen
    monkeypatch.setattr(core.subprocess, "Popen", lambda cmd, **kw: real([sys.executable, "-c", held], **kw))
    default_route_leaves_by(monkeypatch, "192.168.1.5")
    started = time.monotonic()
    assert core.lan_ip() == "192.168.1.5" and time.monotonic() - started < 8  # its limit is 5 s


def test_registry_keeps_serving_when_announcing_fails(monkeypatch, isolated_hub):
    from fakes import FakeNC
    (isolated_hub / "token.txt").write_text("t")  # every registry has the hub's token

    async def go():
        nc, got = FakeNC(), {}

        async def subscribe(subject, cb=None, **kw):
            got[subject] = cb
        nc.subscribe = subscribe
        monkeypatch.setattr(core, "connect", nc.connect)
        monkeypatch.setattr(core, "lan_ip", lambda: (_ for _ in ()).throw(OSError("no network")))
        t = asyncio.create_task(registry.main())
        await asyncio.sleep(0.1)
        assert not t.done() and f"{core.REG}.list" in got
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())


def test_registry_survives_a_missing_zeroconf(monkeypatch, capsys):
    import sys
    monkeypatch.setitem(sys.modules, "zeroconf", None)  # import raises ImportError

    async def go():
        t = asyncio.create_task(registry.announce(interval=0.01, ip=lambda: "192.168.1.10", make=lambda a: None))
        await asyncio.sleep(0.05)
        assert not t.done()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert "failed" in capsys.readouterr().out


def test_token_never_leaves_in_clear_even_if_the_library_would_send_it(isolated_hub, unpaired_env, monkeypatch):
    """Older nats-py does not refuse a plain INFO. Switch off 2.17.0's own refusal: only our guard is left."""
    make_hub(isolated_hub, 1)
    resolves_to(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(core._PinnedClient, "_tls_required", property(lambda s: False, lambda s, v: None), raising=False)

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(core.connect(), 4)
    with Impostor(None) as fake:
        paired(isolated_hub, fake.port)
        asyncio.run(go())
    assert fake.clients and TOKEN.encode() not in fake.got


# ---- host-setup: the hub's own processes, and closing the door ----

def test_host_setup_writes_the_hubs_own_hub_json_once(isolated_hub, unpaired_env):
    port = free_port()
    conf = make_hub(isolated_hub, port)
    saved = isolated_hub / "hub.json"
    assert json.loads(saved.read_text()) == {"url": f"tls://127.0.0.1:{port}"}
    (isolated_hub / "token.txt").write_text(TOKEN)

    async def go():
        nc = await asyncio.wait_for(core.connect(), 10)
        assert nc._transport_encrypted
        await nc.close()
    with nats_server(conf, "127.0.0.1", port):
        asyncio.run(go())
    saved.write_text('{"url": "tls://mine:1"}')
    pairing.host_setup(conf, isolated_hub, nats_port=port)
    assert saved.read_text() == '{"url": "tls://mine:1"}'


def test_tls_only_refuses_clients_without_tls_and_stays_that_way(tmp_path, capsys):
    port = free_port()
    conf = make_hub(tmp_path, port)
    tls = tmp_path / "tls.conf"
    assert "allow_non_tls: true" in tls.read_text() and "still accepted" in capsys.readouterr().out
    pairing.host_setup(conf, tmp_path, tls_only=True, nats_port=port)
    closed = tls.read_text()
    out = capsys.readouterr().out
    assert "allow_non_tls" not in closed and "cert_file" in closed
    assert "refused" in out and "still accepted" not in out and TOKEN not in out

    async def go():
        with pytest.raises(Exception):
            nc = await core.nats.connect(f"nats://127.0.0.1:{port}", token=TOKEN, connect_timeout=2,
                                         allow_reconnect=False)
            await nc.close()
    with nats_server(conf, "127.0.0.1", port):
        asyncio.run(go())
    pairing.host_setup(conf, tmp_path, nats_port=port)
    assert tls.read_text() == closed and "refused" in capsys.readouterr().out


def test_plain_host_setup_does_not_close_an_open_hub(tmp_path, capsys):
    conf = make_hub(tmp_path, 1)
    (tmp_path / "tls.conf").write_text("tls {}\nallow_non_tls: true\n")
    pairing.host_setup(conf, tmp_path, nats_port=1)
    assert (tmp_path / "tls.conf").read_text() == "tls {}\nallow_non_tls: true\n"
    assert "still accepted" in capsys.readouterr().out


# ---- the remembered address ----

def lookups(monkeypatch):
    """Record what core.resolve is asked; the real one runs (mDNS and the OS both fail for .local here)."""
    real, asked = core.resolve, []
    monkeypatch.setattr(core, "resolve", lambda host, known=None: asked.append((host, known)) or real(host, known))
    return asked


def test_resolve_uses_the_known_address_only_when_everything_else_failed(monkeypatch):
    assert core.resolve("ai-hub.local", "10.0.0.8") == "10.0.0.8"
    with pytest.raises(OSError):
        core.resolve("ai-hub.local")
    monkeypatch.setattr(core.socket, "getaddrinfo",
                        lambda *a, **kw: [(socket.AF_INET, 1, 6, "", ("10.0.0.7", 0))])
    assert core.resolve("ai-hub.local", "10.0.0.8") == "10.0.0.7"
    monkeypatch.setattr(core, "mdns_query", lambda name, **kw: "10.0.0.9")
    assert core.resolve("ai-hub.local", "10.0.0.8") == "10.0.0.9"


def connect_twice(conf, port, host="127.0.0.1"):
    async def go():
        for _ in range(2):
            await (await asyncio.wait_for(core.connect(), 15)).close()
    with nats_server(conf, host, port):
        asyncio.run(go())


def saved_hub(directory, port, ip):
    (directory / "hub.json").write_text(json.dumps({"url": f"tls://ai-hub.local:{port}", "ip": ip}))


@pytest.mark.parametrize("with_ip", [True, False])
def test_the_saved_address_is_tried_before_any_lookup(isolated_hub, unpaired_env, monkeypatch, with_ip):
    port = free_port()
    conf = make_hub(isolated_hub, port)
    paired(isolated_hub, port)
    if with_ip:
        saved_hub(isolated_hub, port, "127.0.0.1")
    else:  # hub.json from before the address was saved: one lookup, then the address is remembered
        monkeypatch.setattr(core, "mdns_query", lambda name, **kw: "127.0.0.1")
    asked = lookups(monkeypatch)
    connect_twice(conf, port)
    assert asked == ([] if with_ip else [("ai-hub.local", None)])


def test_dead_saved_address_means_a_lookup(isolated_hub, unpaired_env, monkeypatch):
    port = free_port()
    conf = make_hub(isolated_hub, port)
    paired(isolated_hub, port)
    saved_hub(isolated_hub, port, "127.0.0.2")  # nothing listens there
    monkeypatch.setattr(core, "mdns_query", lambda name, **kw: "127.0.0.1")
    asked = lookups(monkeypatch)
    connect_twice(conf, port)
    assert asked == [("ai-hub.local", "127.0.0.2")]


def test_saved_address_is_not_given_up_while_the_hub_restarts(isolated_hub, unpaired_env, monkeypatch):
    port = free_port()
    conf = make_hub(isolated_hub, port)
    paired(isolated_hub, port)
    saved_hub(isolated_hub, port, "127.0.0.1")
    asked = lookups(monkeypatch)

    async def go():
        task = asyncio.create_task(core.connect())
        await asyncio.sleep(3)  # the first tries find nothing; the name never resolves
        assert not task.done()
        with nats_server(conf, "127.0.0.1", port):
            nc = await asyncio.wait_for(task, 15)
            assert nc._transport_encrypted
            await nc.close()
    asyncio.run(go())
    assert asked and set(asked) == {("ai-hub.local", "127.0.0.1")}


@pytest.mark.parametrize("remembered", [False, True])
def test_impostor_on_the_remembered_address_gets_no_token(isolated_hub, unpaired_env, tmp_path, remembered):
    make_hub(isolated_hub, 1)
    make_hub(tmp_path, 1)
    if remembered:
        core._good["ai-hub.local"] = "127.0.0.1"

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(core.connect(), 4)
    with Impostor(server_context(tmp_path)) as fake:
        paired(isolated_hub, fake.port)
        saved = {"url": f"tls://ai-hub.local:{fake.port}", "ip": "127.0.0.1"}
        (isolated_hub / "hub.json").write_text(json.dumps(saved))
        asyncio.run(go())
    assert fake.clients and TOKEN.encode() not in fake.got and not core._good
