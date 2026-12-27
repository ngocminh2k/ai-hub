"""add-desktop-app task 2.6: /v1/admin/invite, the invite asked for from the page or the tray. Loopback only: nothing
here listens on a network card of this PC."""
import json, os, re, socket, time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from fakes import call, free_port, serve
from test_router import AUTH, KEY
import router
from hub import core, pairing

LAN, TAILNET = "192.168.1.30", "100.64.0.1"


@pytest.fixture
def hub(monkeypatch, isolated_hub):
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    cert, key = pairing._make_cert()
    for name, data in (("hub-cert.pem", cert), ("hub-key.pem", key), ("token.txt", b"token-of-the-invite-test"),
                       ("hub.json", b'{"url": "tls://127.0.0.1:5555"}')):
        (isolated_hub / name).write_bytes(data)
    port = free_port()
    monkeypatch.setenv("AI_HUB_LAN", "0")  # as the app started with --headless
    monkeypatch.setenv("AI_HUB_HEADLESS_PAIR_PORT", str(port))
    monkeypatch.setattr(core, "addresses", lambda: [LAN, TAILNET])
    monkeypatch.setattr(pairing, "join_files", lambda: ({"/join.ps1": b"script"}, "AB" * 32))
    monkeypatch.setattr(router, "KEY", KEY)
    monkeypatch.setattr(router, "_invite", None)  # as a router that was just started
    with serve(router.H) as web:
        env = SimpleNamespace(web=web, pair=port, dir=isolated_hub)
        yield env
        invite(env, "DELETE")  # no open port is left behind


def invite(env, method="GET", headers=AUTH):
    code, head, raw = call(env.web, method, "/v1/admin/invite", b"" if method == "POST" else None, headers)
    assert head["cache-control"] == "no-store"
    return code, json.loads(raw) if raw else None


def reason(env, method="POST", **kw):
    code, out = invite(env, method, **kw)
    return code, out["error"]["reason"]


def listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), 1).close()
        return True
    except OSError:
        return False


def join(monkeypatch, tmp_path, env, code):
    """Another machine uses `code` -> its hub folder."""
    there = tmp_path / "new-machine"
    there.mkdir(exist_ok=True)
    with monkeypatch.context() as other:
        other.setattr(core, "hub_dir", lambda: there)
        other.setattr(pairing, "_lock", lambda d: None)
        pairing.join(code, "127.0.0.1", env.pair)
    return there


def test_two_requests_at_once_show_the_same_code(hub):
    with ThreadPoolExecutor(2) as pool:
        (a, first), (b, second) = pool.map(lambda _: invite(hub, "POST"), range(2))
    assert (a, b) == (201, 201) and first == second
    code = first["code"]
    assert re.fullmatch(r"[0-9]{8}", code) and first["status"] == "waiting" and first["addrs"] == [LAN, TAILNET]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", first["expires_at"])
    assert f"-Hub 127.0.0.1 -Code {code} -Port {hub.pair} " in first["command"]
    assert invite(hub) == (200, first) and listening(hub.pair)


def test_the_code_pairs_a_machine_and_hands_over_the_key(hub, monkeypatch, tmp_path):
    code = invite(hub, "POST")[1]["code"]
    there = join(monkeypatch, tmp_path, hub, code)
    assert (there / "router-key.txt").read_text() == KEY
    record = json.loads((there / "hub.json").read_text())
    assert record["url"] == "tls://ai-hub.local:5555" and record["addrs"] == [LAN, TAILNET]
    end = time.monotonic() + 5
    while (got := invite(hub)[1])["status"] == "waiting" and time.monotonic() < end:
        time.sleep(0.05)
    assert got["status"] == "paired" and got["peer"] == "127.0.0.1" and "code" not in got and not listening(hub.pair)
    # the next machine, at once: outside Windows the connection of the first one still holds the port for a while
    status, again = invite(hub, "POST")
    assert status == 201 and again["status"] == "waiting" and again["code"] != code


def test_cancelling_closes_the_port(hub):
    first = invite(hub, "POST")[1]["code"]
    assert invite(hub, "DELETE") == (204, None) and not listening(hub.pair)
    got = invite(hub)[1]
    assert got["status"] == "cancelled" and "code" not in got
    assert invite(hub, "POST")[1]["code"] != first


def test_never_invited(hub):
    assert reason(hub, "GET") == (404, "no_invite") and invite(hub, "DELETE") == (204, None)


def test_a_code_that_expires(hub, monkeypatch):
    monkeypatch.setattr(pairing, "TTL", 0.2)
    invite(hub, "POST")
    time.sleep(0.6)
    got = invite(hub)[1]
    assert got["status"] == "expired" and "code" not in got and not listening(hub.pair)


def test_five_wrong_codes_end_it(hub, monkeypatch, tmp_path):
    code = invite(hub, "POST")[1]["code"]
    wrong = f"{(int(code) + 1) % 10 ** 8:08d}"
    for _ in range(pairing.TRIES):
        with pytest.raises(core.HubError):
            join(monkeypatch, tmp_path, hub, wrong)
    time.sleep(0.3)
    assert invite(hub)[1]["status"] == "exhausted" and not (tmp_path / "new-machine" / "token.txt").exists()


def test_the_key_is_needed(hub):
    assert reason(hub, headers={}) == (401, "bad_key") and not listening(hub.pair)


def test_no_invite_while_the_hub_listens_on_this_machine_only(hub, monkeypatch):
    monkeypatch.delenv("AI_HUB_HEADLESS_PAIR_PORT")
    monkeypatch.setattr(pairing, "open_invite", lambda *a: pytest.fail("a port was opened"))
    assert reason(hub) == (503, "lan_disabled") and reason(hub, "GET") == (404, "no_invite")


@pytest.mark.parametrize("how", ["retired", "no private key"])
def test_no_invite_from_a_machine_that_is_not_the_host(hub, how):
    if how == "retired":
        (hub.dir / "host.json").write_text('{"v": 1, "epoch": 1, "host_id": "%s", "retired": true}' % ("ab" * 16))
    else:
        (hub.dir / "hub-key.pem").unlink()
    assert reason(hub) == (409, "not_host") and not listening(hub.pair)


def test_a_hub_on_the_network_listens_on_every_card_at_8132(hub, monkeypatch):
    monkeypatch.delenv("AI_HUB_LAN")
    monkeypatch.delenv("AI_HUB_HEADLESS_PAIR_PORT")
    asked, real = [], pairing.open_invite

    def on_loopback(inv, host, port):
        asked.append((host, port))
        return real(inv, "127.0.0.1", 0)
    monkeypatch.setattr(pairing, "open_invite", on_loopback)
    got = invite(hub, "POST")[1]
    assert asked == [("0.0.0.0", 8132)]
    assert f"-Hub {LAN} -Code {got['code']} " in got["command"] and "-Port" not in got["command"]


def test_no_address_no_code(hub, monkeypatch):
    monkeypatch.delenv("AI_HUB_LAN")
    monkeypatch.delenv("AI_HUB_HEADLESS_PAIR_PORT")
    monkeypatch.setattr(core, "addresses", lambda: [])
    monkeypatch.setattr(pairing, "open_invite", lambda *a: pytest.fail("a port was opened"))
    assert reason(hub) == (503, "no_lan_address")


def test_the_old_invite_command_holds_the_port(hub):
    old = pairing.open_invite(pairing.Invite("12345678", "t", "c"), "127.0.0.1", hub.pair)
    try:
        assert reason(hub) == (409, "pair_port_in_use")
    finally:
        old.shutdown()
        old.server_close()
    assert invite(hub, "POST")[0] == 201


def test_the_port_on_every_card_is_not_shared_with_one_address():
    """Windows lets a plain 0.0.0.0 bind share a port with `invite`, which binds the LAN address. Bound, never
    listening: the firewall of this PC is not asked."""
    old = pairing.open_invite(pairing.Invite("12345678", "t", "c"), "127.0.0.1", 0)
    if os.name != "nt":  # there a Mac shares it, unless open_invite looks first
        try:
            with pytest.raises(OSError):
                pairing.open_invite(pairing.Invite("12345678", "t", "c"), "0.0.0.0", old.server_address[1])
        finally:
            old.shutdown()
            old.server_close()
        return
    wide = pairing._Server(("0.0.0.0", old.server_address[1]), pairing._Handler, bind_and_activate=False)
    try:
        with pytest.raises(OSError):
            wide.server_bind()
    finally:
        wide.server_close()
        old.shutdown()
        old.server_close()
