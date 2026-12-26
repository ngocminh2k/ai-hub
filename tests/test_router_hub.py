"""Task 2.2: /v1/hub, only LAN and Tailscale sources, X-AI-Hub, errors with a reason, "not installed" sources."""
import base64, hashlib, json
from contextlib import contextmanager

import pytest

from fakes import FakeNC, call, free_port, serve
from test_models import all_up, cold_cache  # noqa: F401 (cold_cache is an autouse fixture)
from test_router import AUTH, KEY, env, ok  # noqa: F401 (env is a fixture)
import router
from hub import core, identity

DER = b"not really a certificate, hub_id only hashes the bytes"
HUB_ID = hashlib.sha256(DER).hexdigest()[:16]
JOB, MACHINE = "0" * 32, "ab" * 16


@pytest.fixture
def cert(isolated_hub):
    pem = f"-----BEGIN CERTIFICATE-----\n{base64.encodebytes(DER).decode()}-----END CERTIFICATE-----\n"
    (isolated_hub / "hub-cert.pem").write_text(pem)


def get(port, path, headers=None):
    code, head, raw = call(port, "GET", path, None, headers)
    return code, head, json.loads(raw)


# ---- /v1/hub and X-AI-Hub ----

def test_hub_needs_no_key_and_says_who_it_is(env, cert):
    code, headers, out = get(env.port, "/v1/hub")
    assert (code, out) == (200, {"hub_id": HUB_ID, "name": router.socket.gethostname(), "version": identity.VERSION,
                                 "epoch": 0, "host_id": ""})
    assert headers["x-ai-hub"] == HUB_ID and not env.nine.requests and not env.muse.requests


@pytest.mark.parametrize("retired,says", [(False, (3, MACHINE)), (True, (0, ""))])
def test_hub_says_which_host_it_is(env, cert, isolated_hub, retired, says):
    (isolated_hub / "host.json").write_text(json.dumps({"v": 1, "epoch": 3, "host_id": MACHINE, "retired": retired}))
    out = get(env.port, "/v1/hub")[2]
    assert (out["epoch"], out["host_id"]) == says


def test_hub_without_a_certificate(env):
    code, headers, out = get(env.port, "/v1/hub")
    assert (code, out["hub_id"]) == (200, None) and "x-ai-hub" not in headers


@pytest.mark.parametrize("method,path,auth", [
    ("GET", "/v1/models", {}), ("GET", "/nope", AUTH), ("GET", "/health", {}), ("GET", "/docs.md", {}),
    ("POST", "/v1/embeddings", AUTH), ("TRACE", "/", {}),
])
def test_every_answer_names_the_hub_once(env, cert, method, path, auth):
    ok(env.nine, "POST", "/v1/embeddings", headers={"X-AI-Hub": "someone else", "X-AI-Machine": "not ours"})
    _, headers, _ = call(env.port, method, path, b"{}" if method == "POST" else None, auth)
    assert headers["x-ai-hub"] == HUB_ID and "x-ai-machine" not in headers


# ---- one key ----

@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/models"), ("GET", "/v1/machines"), ("PATCH", f"/v1/admin/machines/{MACHINE}"),
    ("GET", f"/v1/jobs/{JOB}"), ("POST", "/v1/jobs"), ("POST", "/v1/files"), ("POST", "/v1/chat/completions"),
    ("POST", "/v1/videos"), ("GET", "/v1/videos/v1"), ("POST", "/v1/embeddings"),
])
def test_without_the_key_401_and_nothing_happens(env, method, path):
    body = b'{"model": "cx/a", "name": "x"}' if method != "GET" else None
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Origin": "http://elsewhere.example"}):
        assert call(env.port, method, path, body, headers)[0] == 401
    assert not env.nine.requests and not env.muse.requests and not env.nc.queues and not env.nc.objects


@pytest.mark.parametrize("method,path", [("GET", "/v1/machines"), ("PATCH", f"/v1/admin/machines/{MACHINE}")])
def test_errors_of_the_new_paths_carry_a_reason(env, method, path):
    code, _, raw = call(env.port, method, path, b"{}" if method == "PATCH" else None)
    assert code == 401 and json.loads(raw)["error"] == {
        "message": "bad or missing router key: see GET /docs", "type": "router_error", "code": 401,
        "reason": "bad_key", "details": {}}


# ---- only the LAN and the tailnet ----

@contextmanager
def from_address(ip):
    class From(router.H):
        def setup(self):
            super().setup()
            self.client_address = (ip, 50000)
    with serve(From) as port:
        yield port


@pytest.mark.parametrize("ip", ["8.8.8.8", "203.0.113.9", "100.128.0.1", "172.32.0.1", "169.254.1.1", "2001:db8::1",
                                "::ffff:8.8.8.8"])
@pytest.mark.parametrize("method,path", [("GET", "/v1/models"), ("GET", "/v1/hub"), ("GET", "/health"), ("GET", "/"),
                                         ("GET", "/docs"), ("GET", "/v1/media/a.png"), ("POST", "/v1/systemone"),
                                         ("POST", "/v1/chat/completions")])
def test_a_public_source_is_refused_even_with_the_key(env, ip, method, path):
    with from_address(ip) as port:
        code, _, raw = call(port, method, path, b'{"model": "cx/a"}' if method == "POST" else None, AUTH)
    error = json.loads(raw)["error"]
    assert (code, error["code"], error["reason"], error["type"]) == (403, 403, "not_local_network", "router_error")
    assert not env.nine.requests and not env.muse.requests and not env.nc.sent and KEY not in raw.decode()


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "172.16.0.1", "172.31.255.254", "192.168.1.9", "100.64.0.1",
                                "100.127.255.254", "::1", "::ffff:192.168.1.9"])
def test_lan_and_tailscale_sources_are_served(env, ip):
    with from_address(ip) as port:
        assert call(port, "GET", "/v1/hub")[0] == 200


# ---- a job says which machine ran it ----

@pytest.mark.parametrize("stored,header", [({"machine_id": MACHINE}, MACHINE), ({}, None),
                                           ({"machine_id": "x\r\nSet-Cookie: a"}, None)])
def test_job_result_names_the_machine(env, monkeypatch, stored, header):
    env.nc.install(monkeypatch)
    env.nc.results[JOB] = core.enc({"ok": True, "result": 1, "machine": "PC-A", **stored})
    code, headers, out = get(env.port, f"/v1/jobs/{JOB}", AUTH)
    assert (code, out["machine"], out.get("machine_id")) == (200, "PC-A", stored.get("machine_id"))
    assert headers.get("x-ai-machine") == header and "set-cookie" not in headers


# ---- services that were never installed ----

def listing(env):
    code, _, out = get(env.port, "/v1/models", AUTH)
    assert code == 200
    return out


def test_a_service_that_never_answered_is_not_installed(env, monkeypatch, isolated_hub):
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(router, "MUSE_URL", f"http://127.0.0.1:{free_port()}")
    env.nc.rows[:] = []  # no model anywhere: nothing about D3 either
    out = listing(env)
    assert out["not_installed"] == ["9router", "muse-studio"] and out["data"] == []
    assert out["sources"] == {"9router": "offline", "muse-studio": "offline", "hub": "ready"}


def test_a_service_that_answered_once_stays_installed(env, monkeypatch, isolated_hub):
    all_up(env)
    assert listing(env)["not_installed"] == []
    assert json.loads((isolated_hub / "seen-sources.json").read_text()) == ["9router", "muse-studio"]
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    out = listing(env)
    assert out["sources"]["9router"] == "offline" and out["not_installed"] == []


def test_what_an_adopted_hub_had_is_already_seen(env, monkeypatch, isolated_hub):
    (isolated_hub / "seen-sources.json").write_text('["9router"]')
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(router, "MUSE_URL", f"http://127.0.0.1:{free_port()}")
    assert listing(env)["not_installed"] == ["muse-studio"]


@pytest.mark.parametrize("content", ["{broken", "5", "[[1]]"])
def test_a_broken_memory_does_not_break_the_list(env, isolated_hub, content):
    (isolated_hub / "seen-sources.json").write_text(content)
    all_up(env)
    assert listing(env)["not_installed"] == []


def test_hub_model_entries_name_the_machine_id_when_it_is_known(env):
    env.nc.rows[:] = [{**FakeNC.row("muq-eval", "ready", "a"), "machine_id": MACHINE}]
    entry, = [m for m in listing(env)["data"] if m["id"] == "muq-eval"]
    assert entry["machines"][0]["machine_id"] == MACHINE
