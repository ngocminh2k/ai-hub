"""machine-pairing: one-time code, SPAKE2 exchange over HTTP, what gets written on the new machine."""
import asyncio, base64, contextlib, json, re, socket, threading, time, uuid

import pytest
from cryptography.fernet import Fernet
from spake2 import SPAKE2_A, SPAKE2_B

from fakes import FakeUpstream, call, free_port
from tlshub import TOKEN, fake_repo, make_hub, nats_server
from hub import core, pairing
from hub.registry import Registry
from hub.worker import Worker

CODE = "48217730"


@pytest.fixture
def new_machine(isolated_hub, monkeypatch):
    """The directory of the machine being paired (core.hub_dir), with no environment overrides."""
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    return isolated_hub


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    d = tmp_path_factory.mktemp("hubcert")
    (d / "nats.conf").write_text("port: 1\n")
    pairing.host_setup(d / "nats.conf", d)
    return (d / "hub-cert.pem").read_text()


def files_in(d):
    return {p.name: p.read_bytes() for p in d.iterdir()}


@contextlib.contextmanager
def invited(cert, code=CODE, **kw):
    """A running invite on a random port -> (port, invite, result list). The port must be closed once it ends."""
    inv = pairing.Invite(code, TOKEN, cert, **kw)
    srv = pairing.open_invite(inv, "127.0.0.1", 0)
    port, result = srv.server_address[1], []
    t = threading.Thread(target=lambda: result.append(pairing.wait_invite(srv)), daemon=True)
    t.start()
    try:
        yield port, inv, result
    finally:
        inv.end = inv.end or "cancelled"
        t.join(5)
        assert not t.is_alive()
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), 1)


def pair(port, code=CODE, ask=lambda prompt: "y"):
    pairing.pair("127.0.0.1", port, code=code, ask=ask)


def refused(port, **kw):
    with pytest.raises(SystemExit) as e:
        pair(port, **kw)
    assert TOKEN not in str(e.value)
    return str(e.value)


def start(port, code=CODE):
    """First step only -> (status, reply, client key or None)."""
    side = SPAKE2_A(code.encode(), idA=b"worker", idB=b"hub")
    msg = base64.b64encode(side.start()).decode()
    status, _, raw = call(port, "POST", "/pair/start", {"msg": msg})
    reply = json.loads(raw)
    key = side.finish(base64.b64decode(reply["msg"])) if status == 200 else None
    return status, reply, key


def ended(result):
    for _ in range(100):
        if result:
            return result[0]
        time.sleep(0.05)


# ---- the exchange ----

class Tap:
    """TCP proxy that keeps every byte of both directions."""

    def __init__(self, to):
        self.to, self.seen = to, bytearray()

    def __enter__(self):
        self.s = socket.create_server(("127.0.0.1", 0))
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.s.close()

    def _accept(self):
        with contextlib.suppress(OSError):
            while True:
                a, _ = self.s.accept()
                b = socket.create_connection(("127.0.0.1", self.to))
                for src, dst in ((a, b), (b, a)):
                    threading.Thread(target=self._pump, args=(src, dst), daemon=True).start()

    def _pump(self, src, dst):
        with contextlib.suppress(OSError):
            while data := src.recv(65536):
                self.seen += data
                dst.sendall(data)
            dst.shutdown(socket.SHUT_WR)


def test_pairing_writes_the_config_and_nothing_readable_crosses_the_wire(new_machine, cert, capsys):
    with invited(cert) as (port, inv, result), Tap(port) as tap:
        pair(tap.port, code="4821-7730")
        assert ended(result) == "paired"
    assert (new_machine / "token.txt").read_text(encoding="utf-8") == TOKEN
    assert (new_machine / "hub-cert.pem").read_text() == cert
    assert json.loads((new_machine / "hub.json").read_text()) == {"url": "tls://ai-hub.local:4222", "ip": "127.0.0.1"}
    wire = bytes(tap.seen)
    assert b"/pair/finish" in wire
    for secret in (TOKEN.encode(), CODE.encode(), b"4821-7730", base64.b64encode(TOKEN.encode())):
        assert secret not in wire
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and CODE not in out.out + out.err
    assert not any(CODE.encode() in v for v in files_in(new_machine).values())


def test_wrong_code_gets_no_token_in_any_form(new_machine, cert):
    with invited(cert) as (port, inv, result):
        status, reply, key = start(port, "00000000")
        proof = Fernet(pairing._fernet_key(key)).encrypt(b"pair").decode()
        status, _, raw = call(port, "POST", "/pair/finish", {"id": reply["id"], "proof": proof})
        assert status == 403 and set(json.loads(raw)) == {"error"}
        assert "nothing changed" in refused(port, code="11111111")
    assert not files_in(new_machine)


def test_fake_hub_that_does_not_know_the_code_changes_nothing(new_machine):
    (new_machine / "token.txt").write_text("old")
    before = files_in(new_machine)

    with FakeUpstream() as fake:
        side = SPAKE2_B(b"99999999", idA=b"worker", idB=b"hub")
        msg = base64.b64encode(side.start()).decode()
        fake.on("POST", "/pair/start", body={"id": "x", "msg": msg})
        for data in (Fernet(Fernet.generate_key()).encrypt(b"{}").decode(), "garbage", None):
            fake.on("POST", "/pair/finish", body={"data": data})
            assert "nothing changed" in refused(fake.port)
    assert files_in(new_machine) == before


def test_malformed_big_or_silent_requests_do_not_stop_the_invite(new_machine, cert, monkeypatch):
    monkeypatch.setattr(pairing._Handler, "timeout", 0.5)
    with invited(cert) as (port, inv, result):
        for path, body in (("/pair/start", b"nonsense"), ("/pair/start", b"[1]"), ("/pair/start", b"{}"),
                           ("/pair/finish", b'{"id": 1}'), ("/nothing", b"{}")):
            assert call(port, "POST", path, body)[0] in (400, 403, 404)
        assert call(port, "POST", "/pair/start", b"x" * 5000)[0] == 400
        assert inv.started == 0
        assert call(port, "POST", "/pair/start", {"msg": "AAAA"})[0] == 400  # not a SPAKE2 message
        silent = socket.create_connection(("127.0.0.1", port))
        silent.settimeout(5)
        silent.sendall(b"POST /pair/start HTTP/1.1\r\nContent-Length: 10\r\n\r\n")
        pair(port)  # served while the silent one is still open
        assert ended(result) == "paired"
        silent.close()


def test_silent_client_is_cut_off(cert, monkeypatch):
    assert pairing._Handler.timeout == 10 and pairing.MAX_REQUEST == 4096
    monkeypatch.setattr(pairing._Handler, "timeout", 0.5)
    with invited(cert) as (port, inv, result):
        with socket.create_connection(("127.0.0.1", port)) as s:
            s.settimeout(5)
            assert s.recv(1) == b""


# ---- lifetime of a code ----

def test_code_expires_after_ten_minutes_and_the_port_closes(new_machine, cert):
    now = [1000.0]
    with invited(cert, clock=lambda: now[0]) as (port, inv, result):
        status, reply, key = start(port)
        now[0] += 601
        proof = Fernet(pairing._fernet_key(key)).encrypt(b"pair").decode()
        with contextlib.suppress(OSError):  # the port may already be closed
            assert call(port, "POST", "/pair/finish", {"id": reply["id"], "proof": proof})[0] == 403
        assert ended(result) == "expired"
    assert not files_in(new_machine)


def test_code_works_once(new_machine, cert):
    inv = pairing.Invite(CODE, TOKEN, cert)
    a = SPAKE2_A(CODE.encode(), idA=b"worker", idB=b"hub")
    b = SPAKE2_A(CODE.encode(), idA=b"worker", idB=b"hub")
    ids = []
    for side in (a, b):
        sid, msg = inv.start(side.start())
        ids.append((sid, Fernet(pairing._fernet_key(side.finish(msg))).encrypt(b"pair")))
    assert inv.finish(*ids[0])
    for attempt in (lambda: inv.finish(*ids[1]), lambda: inv.start(b"x")):
        with pytest.raises(pairing.Refused):
            attempt()


def test_no_invite_no_port(new_machine):
    assert "-HubHost" in refused(free_port())


def test_mistype_then_right_code(new_machine, cert):
    with invited(cert) as (port, inv, result):
        refused(port, code="12345678")
        pair(port)
        assert ended(result) == "paired"


def test_five_wrong_tries_kill_the_code(new_machine, cert):
    with invited(cert) as (port, inv, result):
        for _ in range(5):
            refused(port, code="12345678")
        assert ended(result) == "exhausted"
        refused(port)
    assert not files_in(new_machine)


def test_five_abandoned_tries_kill_the_code(new_machine, cert):
    with invited(cert, grace=0.3) as (port, inv, result):
        for _ in range(5):
            assert start(port)[0] == 200
        assert start(port)[0] == 403
        assert ended(result) == "exhausted"


# ---- the invite command ----

def test_invite_only_on_the_hub_machine(isolated_hub, capsys):
    (isolated_hub / "token.txt").write_text(TOKEN)
    with pytest.raises(SystemExit) as e:
        pairing.invite(host="127.0.0.1", port=free_port())
    assert "hub-key.pem" in str(e.value) and not capsys.readouterr().out


def test_invite_shows_a_random_8_digit_code_and_reports_the_end(isolated_hub, monkeypatch, cert, capsys, tmp_path):
    monkeypatch.setattr(pairing, "ROOT", fake_repo(tmp_path))
    monkeypatch.delenv("AI_HUB_TOKEN_FILE", raising=False)
    (isolated_hub / "token.txt").write_text(TOKEN)
    (isolated_hub / "hub-key.pem").write_text("key")
    (isolated_hub / "hub-cert.pem").write_text(cert)
    monkeypatch.setattr(pairing, "TTL", 0.2)
    codes = []
    for _ in range(2):
        pairing.invite(host="127.0.0.1", port=free_port())
        out = capsys.readouterr().out
        codes.append(re.search(r"\b\d{4}-\d{4}\b", out).group())
        assert "expired" in out and TOKEN not in out
    assert codes[0] != codes[1]
    assert not any(c.replace("-", "").encode() in v for c in codes for v in files_in(isolated_hub).values())


# ---- the new machine ----

def test_asks_before_replacing_and_keeps_a_copy(new_machine, cert):
    (new_machine / "token.txt").write_text("old-token")
    before = files_in(new_machine)
    with invited(cert) as (port, inv, result):
        assert "nothing changed" in refused(port, ask=lambda prompt: "n")
        assert files_in(new_machine) == before
    with invited(cert) as (port, inv, result):  # the question comes after the exchange: that code is used up
        pair(port)
    assert (new_machine / "token.txt").read_text() == TOKEN
    assert (new_machine / "token.txt.bak").read_text() == "old-token"


def test_token_goes_to_ai_hub_token_file(new_machine, cert, monkeypatch, tmp_path):
    monkeypatch.setenv("AI_HUB_TOKEN_FILE", str(tmp_path / "sub" / "t.txt"))
    with invited(cert) as (port, inv, result):
        pair(port)
    assert (tmp_path / "sub" / "t.txt").read_text() == TOKEN


def test_says_ai_hub_url_still_wins(new_machine, cert, monkeypatch, capsys):
    monkeypatch.setenv("AI_HUB_URL", "nats://10.0.0.1:4222")
    with invited(cert) as (port, inv, result):
        pair(port)
    out = capsys.readouterr().out
    assert "AI_HUB_URL" in out and "SetEnvironmentVariable('AI_HUB_URL', $null, 'User')" in out


def test_name_that_does_not_resolve_names_hubhost_in_time(new_machine, monkeypatch):
    monkeypatch.setattr(pairing, "RESOLVE_TIMEOUT", 0.3)
    monkeypatch.setattr(core, "resolve", lambda name: time.sleep(30))
    t = time.monotonic()
    with pytest.raises(SystemExit) as e:
        pairing.pair(code=CODE, ask=lambda p: "y")
    assert "-HubHost" in str(e.value) and time.monotonic() - t < 5 and not files_in(new_machine)


def test_by_name_the_saved_url_keeps_the_name(new_machine, cert, monkeypatch):
    monkeypatch.setattr(core, "resolve", lambda name: "127.0.0.1")
    with invited(cert) as (port, inv, result):
        pairing.pair(None, port, code=CODE, ask=lambda p: "y")
    assert json.loads((new_machine / "hub.json").read_text()) == {"url": "tls://ai-hub.local:4222", "ip": "127.0.0.1"}


def test_after_pairing_a_worker_connects_without_any_setting(new_machine, tmp_path):
    nats_port = free_port()
    conf = make_hub(tmp_path, nats_port)
    js = str(tmp_path / "js").replace("\\", "/")
    conf.write_text(conf.read_text(encoding="utf-8") + f'jetstream {{ store_dir: "{js}" }}\n', encoding="utf-8")
    reg = f"ai.test.paired.{uuid.uuid4().hex[:8]}"

    class Idle:
        capability, actions = "paired", ["x"]

        async def state(self):
            return "ready"

    async def go():
        nc = await asyncio.wait_for(core.connect(), 10)
        await Registry(nc, reg=reg).start()
        w = Worker(await asyncio.wait_for(core.connect(), 10), "new", [Idle()], hb=0.2, reg=reg)
        await w.start()
        await asyncio.sleep(0.5)
        rows = core.dec((await nc.request(f"{reg}.list", b"", timeout=2)).data)
        await w.stop()
        await nc.close()
        return [r["machine"] for r in rows]

    with invited((tmp_path / "hub-cert.pem").read_text(), nats_port=nats_port) as (port, inv, result):
        pair(port)
    with nats_server(conf, "127.0.0.1", nats_port):
        assert asyncio.run(go()) == ["new"]


def test_cli_passes_the_options(monkeypatch):
    from hub import cli
    got = []
    monkeypatch.setattr(pairing, "pair", lambda host=None, code=None: got.append(("pair", host, code)))
    monkeypatch.setattr(pairing, "invite", lambda host=None, give_api_key=False: got.append(("invite", host, give_api_key)))
    monkeypatch.setattr(pairing, "host_setup", lambda tls_only=False, new_token=False: got.append(("host-setup", tls_only, new_token)))
    monkeypatch.setattr(core, "connect", lambda: pytest.fail("connected to the hub"))
    for argv in (["pair"], ["pair", "--host", "10.0.0.2"], ["invite"], ["host-setup"], ["host-setup", "--tls-only"],
                 ["pair", "--code", "1234-5678", "--host", "h"], ["invite", "--give-api-key", "--host", "10.0.0.3"],
                 ["host-setup", "--new-token"]):
        monkeypatch.setattr(cli.sys, "argv", ["hub", *argv])
        cli.cli()
    assert got == [("pair", None, None), ("pair", "10.0.0.2", None), ("invite", None, False),
                   ("host-setup", False, False), ("host-setup", True, False), ("pair", "h", "1234-5678"),
                   ("invite", "10.0.0.3", True), ("host-setup", False, True)]


def test_invite_port_binds_without_the_reverse_name_lookup(monkeypatch):
    """HTTPServer.server_bind calls socket.getfqdn, which takes tens of seconds on some Macs."""
    def lookup(*a):
        raise AssertionError("reverse name lookup")
    monkeypatch.setattr(socket, "getfqdn", lookup)
    srv = pairing._Server(("127.0.0.1", 0), pairing._Handler)
    try:
        assert srv.server_port == srv.server_address[1] != 0
    finally:
        srv.server_close()
