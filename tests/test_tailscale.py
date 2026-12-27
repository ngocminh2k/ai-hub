"""Addresses of the hub, finding it over the tailnet, and reconnecting wherever it is. The `tailscale` command is a
fake; every address is on 127.0.0.0/8."""
import asyncio, contextlib, json, ssl, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from fakes import free_port
from tlshub import TOKEN, Impostor, make_hub, nats_server
from hub import core, hostinit, identity

REAL_HUB_DIR = core.hub_dir  # conftest replaces it in every test
SELF = {"DNSName": "hubpc.tail0000.ts.net.", "TailscaleIPs": ["100.64.0.1", "fd7a:115c:a1e0::1"]}


def fake_tailscale(monkeypatch, tmp_path, status):
    """`tailscale status --json` answers `status` (a str is printed as it is)."""
    out = tmp_path / "tailscale.json"
    out.write_text(status if isinstance(status, str) else json.dumps(status), encoding="utf-8")
    code = ("import pathlib, sys; assert sys.argv[1:] == ['status', '--json']; "
            f"print(pathlib.Path({str(out)!r}).read_text(encoding='utf-8'))")
    monkeypatch.setattr(core, "TAILSCALE", [sys.executable, "-c", code])


def peer(ip, online=True):
    return {"TailscaleIPs": [ip, "fd7a:115c:a1e0::2"], "Online": online}


@contextlib.contextmanager
def hub_api(ip, port, body, asked):
    """GET /v1/hub on ip:port."""
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(ip)
            data = json.dumps(body).encode()
            self.send_response(200 if self.path == "/v1/hub" else 404)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer((ip, port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield
    finally:
        srv.shutdown()
        srv.server_close()


# ---- the folder ----

def test_hub_dir_honours_ai_hub_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_HUB_DIR", str(tmp_path))
    assert REAL_HUB_DIR() == tmp_path
    monkeypatch.delenv("AI_HUB_DIR")
    assert REAL_HUB_DIR() == Path.home() / ".nats-lan"


# ---- addresses ----

def test_addresses_are_the_lan_card_then_tailscale(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "lan_ip", lambda: "192.168.1.5")
    fake_tailscale(monkeypatch, tmp_path, {"Self": SELF})
    assert core.addresses() == ["192.168.1.5", "100.64.0.1", "hubpc.tail0000.ts.net"]


@pytest.mark.parametrize("status", ["not json", "[]", {"Self": []}, {"Self": {"TailscaleIPs": "100.64.0.1"}},
                                    {"Self": {"TailscaleIPs": [7], "DNSName": "bad name/../."}}, {}])
def test_addresses_without_a_usable_tailscale_are_lan_only(monkeypatch, tmp_path, status):
    monkeypatch.setattr(core, "lan_ip", lambda: "192.168.1.5")
    fake_tailscale(monkeypatch, tmp_path, status)
    assert core.addresses() == ["192.168.1.5"]


@pytest.mark.parametrize("cmd", [["no-such-tailscale"], [sys.executable, "-c", "raise SystemExit(1)"],
                                 [sys.executable, "-c", "import time; time.sleep(30)"]])
def test_a_tailscale_that_fails_or_hangs_is_no_tailscale(monkeypatch, cmd):
    monkeypatch.setattr(core, "lan_ip", lambda: "192.168.1.5")
    monkeypatch.setattr(core, "TAILSCALE", cmd)
    t = time.monotonic()
    assert core.addresses() == ["192.168.1.5"]
    assert time.monotonic() - t < 10  # 3 s limit


def test_addresses_without_a_network(monkeypatch, tmp_path):
    def gone():
        raise OSError("unreachable")
    monkeypatch.setattr(core, "lan_ip", gone)
    fake_tailscale(monkeypatch, tmp_path, {"Self": SELF})
    assert core.addresses() == ["100.64.0.1", "hubpc.tail0000.ts.net"]


# ---- discover ----

def test_discover_asks_the_lan_and_every_online_machine_of_the_tailnet(monkeypatch, tmp_path):
    port, asked = free_port(), []
    monkeypatch.setattr(core, "API_PORT", port)
    monkeypatch.setattr(core, "mdns_query", lambda name, every=False, **kw: ["127.0.0.1"] if every else None)
    fake_tailscale(monkeypatch, tmp_path, {"Self": SELF, "Peer": {
        "a": peer("127.0.0.1"), "b": peer("127.0.0.2"), "c": peer("127.0.0.3", online=False), "d": peer("127.0.0.4"),
        "e": peer("127.0.0.5")}})
    home = {"hub_id": "a" * 16, "name": "home", "version": "1", "epoch": 3, "host_id": "e" * 32}
    with hub_api("127.0.0.1", port, home, asked), \
            hub_api("127.0.0.2", port, {"hub_id": "b" * 16, "name": "away"}, asked), \
            hub_api("127.0.0.3", port, {"hub_id": "c" * 16, "name": "off"}, asked), \
            hub_api("127.0.0.5", port, {"hub_id": "not a hub id", "name": "junk"}, asked):
        hubs = core.discover()
    assert sorted(hubs, key=lambda h: h["hub_id"]) == [
        {"hub_id": "a" * 16, "name": "home", "epoch": 3, "host_id": "e" * 32, "addr": "127.0.0.1",
         "via": "lan"},  # found twice: listed once, as LAN
        {"hub_id": "b" * 16, "name": "away", "epoch": 0, "host_id": "", "addr": "127.0.0.2", "via": "tailscale"}]
    assert "127.0.0.3" not in asked


def test_discover_names_the_host_that_took_over_last(monkeypatch, tmp_path):
    """Also on the old host, which hears itself first."""
    port = free_port()
    monkeypatch.setattr(core, "API_PORT", port)
    monkeypatch.setattr(core, "mdns_query", lambda name, every=False, **kw: ["127.0.0.1", "127.0.0.2"] if every else None)
    with hub_api("127.0.0.1", port, {"hub_id": "a" * 16, "epoch": 1, "host_id": "f" * 32}, []), \
            hub_api("127.0.0.2", port, {"hub_id": "a" * 16, "epoch": 2, "host_id": "0" * 32}, []):
        assert [h["addr"] for h in core.discover()] == ["127.0.0.2"]


def test_discover_with_nothing_around_is_empty(monkeypatch):
    def blocked(*a, **kw):
        raise OSError("blocked")
    monkeypatch.setattr(core, "mdns_query", blocked)
    assert core.discover() == []


# ---- reconnecting ----

def js_hub(directory, port, listen):
    conf = make_hub(directory, port, listen=listen)
    store = str(directory / f"js-{listen}").replace("\\", "/")
    conf.write_text(conf.read_text(encoding="utf-8") + f'jetstream {{ store_dir: "{store}" }}\n', encoding="utf-8")
    return conf


@pytest.fixture
def paired(isolated_hub, monkeypatch):
    """This machine is paired: certificate, token and hub.json {url, ip, ...}."""
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    (isolated_hub / "token.txt").write_text(TOKEN)

    def save(port, ip, **more):
        saved = {"url": f"tls://ai-hub.local:{port}", "ip": ip, **more}
        (isolated_hub / "hub.json").write_text(json.dumps(saved))
        return saved
    return save


def second_address(hub_dir, directory, port, listen):
    """The same hub (same certificate) answering on another address -> its conf."""
    directory.mkdir()
    for f in ("hub-cert.pem", "hub-key.pem"):
        (directory / f).write_bytes((hub_dir / f).read_bytes())
    return js_hub(directory, port, listen)


def connect_once(seconds=20):
    async def go():
        nc = await asyncio.wait_for(core.connect(), seconds)
        assert nc._transport_encrypted
        await nc.close()
    asyncio.run(go())


def test_an_address_that_now_belongs_to_another_hub_never_gets_the_token(isolated_hub, paired, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    make_hub(other, 1)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(other / "hub-cert.pem", other / "hub-key.pem")
    with Impostor(ctx) as fake:
        make_hub(isolated_hub, fake.port)
        conf = second_address(isolated_hub, tmp_path / "moved", fake.port, "127.0.0.2")
        paired(fake.port, "127.0.0.1", addrs=["127.0.0.2"])  # 127.0.0.1: the address the hub had
        with nats_server(conf, "127.0.0.2", fake.port):
            connect_once()
    assert fake.clients and TOKEN.encode() not in fake.got


def test_the_app_gets_the_address_that_shows_the_hubs_certificate(isolated_hub, paired, tmp_path):
    """`hub app find-hub`, which the app asks before it sends the API key anywhere."""
    other = tmp_path / "other"
    other.mkdir()
    make_hub(other, 1)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(other / "hub-cert.pem", other / "hub-key.pem")
    with Impostor(ctx) as fake:
        make_hub(isolated_hub, fake.port)
        conf = second_address(isolated_hub, tmp_path / "moved", fake.port, "127.0.0.2")
        paired(fake.port, "127.0.0.1", addrs=["127.0.0.2"])
        with nats_server(conf, "127.0.0.2", fake.port):
            assert hostinit.app("find-hub", b"{}") == {"ok": True, "address": "127.0.0.2"}
        none = hostinit.app("find-hub", b"{}")
    assert (none["ok"], none["reason"]) == (False, "not_found")
    assert fake.clients and TOKEN.encode() not in fake.got


def test_a_hub_at_an_unknown_address_is_found_by_its_certificate(isolated_hub, paired, tmp_path, monkeypatch):
    port, api, asked = free_port(), free_port(), []
    make_hub(isolated_hub, port)
    conf = second_address(isolated_hub, tmp_path / "moved", port, "127.0.0.2")
    paired(port, "127.0.0.9")  # nothing there, and hub.json from before there were addrs
    monkeypatch.setattr(core, "API_PORT", api)
    fake_tailscale(monkeypatch, tmp_path, {"Peer": {"a": peer("127.0.0.3"), "b": peer("127.0.0.2")}})
    with hub_api("127.0.0.3", api, {"hub_id": "f" * 16, "name": "other"}, asked), \
            hub_api("127.0.0.2", api, {"hub_id": identity.hub_id(isolated_hub), "name": "mine"}, asked), \
            nats_server(conf, "127.0.0.2", port):
        connect_once()
    assert core._good == {"ai-hub.local": "127.0.0.2"}


def test_a_running_client_moves_to_a_new_address_it_was_told_about(isolated_hub, paired, tmp_path):
    """A laptop taken out of the house: the hub says where else it is, and the same connection goes there."""
    port = free_port()
    home = js_hub(isolated_hub, port, "127.0.0.1")
    away = second_address(isolated_hub, tmp_path / "away", port, "127.0.0.2")
    saved = paired(port, "127.0.0.1")

    async def go():
        with nats_server(home, "127.0.0.1", port):
            nc = await asyncio.wait_for(core.connect(), 10)

            async def answer(msg):
                await msg.respond(core.enc({"hub_id": identity.hub_id(isolated_hub), "addrs": ["127.0.0.2"]}))
            await nc.subscribe(f"{core.REG}.hub", cb=answer)
            assert await core.refresh_addresses(nc) is True
        with nats_server(away, "127.0.0.2", port):
            for _ in range(300):
                if nc.is_connected and core._good.get("ai-hub.local") == "127.0.0.2":
                    break
                await asyncio.sleep(0.1)
            assert core._good.get("ai-hub.local") == "127.0.0.2"
            await nc.close()
    asyncio.run(go())
    assert json.loads((isolated_hub / "hub.json").read_text()) == {
        **saved, "hub_id": identity.hub_id(isolated_hub), "addrs": ["127.0.0.2"]}


class Answers:
    def __init__(self, reply):
        self.reply, self.asked = reply, []

    async def request(self, subject, data, timeout=None):
        self.asked.append(subject)
        if isinstance(self.reply, Exception):
            raise self.reply
        return type("M", (), {"data": self.reply})


@pytest.mark.parametrize("reply", [TimeoutError(), b"not json", b"[]", b'{"addrs": "x"}', b'{"addrs": []}',
                                   b'{"addrs": ["a b", 7, "x/y"]}', b'{"hub_id": "0000000000000000", "addrs": ["h"]}'])
def test_a_hub_that_does_not_answer_well_leaves_the_known_addresses(isolated_hub, paired, reply):
    make_hub(isolated_hub, 1)
    paired(1, "10.0.0.8", addrs=["10.0.0.8"])
    before = (isolated_hub / "hub.json").read_bytes()
    nc = Answers(reply)
    assert asyncio.run(core.refresh_addresses(nc)) is False
    assert nc.asked == ["ai.registry.hub"] and (isolated_hub / "hub.json").read_bytes() == before


def test_the_hub_machine_keeps_its_loopback_hub_json(isolated_hub):
    make_hub(isolated_hub, 1)
    before = (isolated_hub / "hub.json").read_bytes()
    assert asyncio.run(core.refresh_addresses(Answers(b'{"addrs": ["10.0.0.8"]}'))) is False
    assert (isolated_hub / "hub.json").read_bytes() == before
