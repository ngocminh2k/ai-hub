"""media-links: muse-studio's /v1/media links carry the address this client called."""
import json, socket

import pytest

from fakes import call
from test_router import AUTH, env, post  # noqa: F401 (env is a fixture)
import router

SOCK = ("192.168.1.50", 8131)


@pytest.fixture(autouse=True)
def host_names(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "MAIN_PC")
    monkeypatch.delenv("AI_ROUTER_HOSTS", raising=False)


@pytest.mark.parametrize("host", ["ai-hub.local:8131", "AI-Hub.local:8131", "MAIN_PC:8131", "main_pc.local:8131",
                                  "localhost:8131", "host.docker.internal:8131", "192.168.1.50:8131",
                                  "ai-hub.local"])
def test_known_hosts_are_used(host):
    assert router.base_url([host], SOCK) == f"http://{host}"


@pytest.mark.parametrize("hosts", [[], ["evil.example"], ["evil.example:8131"], ["ai-hub.local:8131", "x"],
                                   ["ai hub.local:8131"], ["ai-hub.local/x"], ["a@ai-hub.local"], ["ai-hub.local\x01"],
                                   ["ai-hub.local:0"], ["ai-hub.local:70000"], ["ai-hub.local:81a"],
                                   ["ai-hub.local:"], ["ai-hub.local\n"], ["192.168.1.99:8131"], [""]])
def test_anything_else_is_the_address_of_the_connection(hosts):
    assert router.base_url(hosts, SOCK) == "http://192.168.1.50:8131"


def test_extra_hosts_from_the_environment(monkeypatch):
    monkeypatch.setenv("AI_ROUTER_HOSTS", " hub.lan , other")
    assert router.base_url(["hub.lan:8131"], SOCK) == "http://hub.lan:8131"


def test_the_magicdns_name_of_this_machine_is_a_known_name(monkeypatch):
    asked = []
    monkeypatch.setattr(router, "_names", None)
    monkeypatch.setattr(router.core, "addresses",
                        lambda: asked.append(1) or ["192.168.1.50", "100.64.0.1", "PC-A.tail0000.ts.net"])
    for _ in range(2):
        assert router.base_url(["pc-a.tail0000.ts.net:8131"], SOCK) == "http://pc-a.tail0000.ts.net:8131"
    assert router.base_url(["pc-b.tail0000.ts.net:8131"], SOCK) == "http://192.168.1.50:8131" and len(asked) == 1
    router._names = None  # not left for the next test


OLD = "http://192.168.1.30:8131/v1/media/a.png"


def muse_says(env, method, path, body, **kw):
    env.muse.on(method, path, body=body, **kw)


def ask(env, method, path, host=None, extra=None):
    headers = {**AUTH, **({"Host": host} if host else {}), **(extra or {})}
    body = {"model": "muse-image", "prompt": "p"} if method == "POST" else None
    return call(env.port, method, path, body, headers)


@pytest.mark.parametrize("method,path", [("POST", "/v1/images/generations"), ("POST", "/v1/images/edits"),
                                         ("GET", "/v1/images/tasks/t1"), ("GET", "/v1/videos/v1")])
def test_links_use_the_address_the_client_called(env, method, path):
    result = {"url": OLD, "video": {"url": "/v1/media/v.mp4"}, "result": {"url": OLD},
              "data": [{"url": "https://10.0.0.1/v1/media/b.png"}], "prompt": "see /v1/media/a.png",
              "other": {"url": "https://example.com/v1/media/x/y.png"}, "path": {"url": "/v1/files/a.png"},
              "q": {"url": OLD + "?x=1"}, "name": "ảnh", "n": [1, 2.5, None, True]}
    muse_says(env, method, path, result)
    code, headers, raw = ask(env, method, path, "ai-hub.local:8131",
                             {"X-Forwarded-Host": "evil.example", "Forwarded": "host=evil.example",
                              "Accept-Encoding": "gzip"})
    base = "http://ai-hub.local:8131/v1/media/"
    assert code == 200 and int(headers["content-length"]) == len(raw)
    assert json.loads(raw) == {**result, "url": base + "a.png", "video": {"url": base + "v.mp4"},
                               "result": {"url": base + "a.png"}, "data": [{"url": base + "b.png"}]}
    assert "accept-encoding" not in env.muse.requests[0].headers


def test_two_clients_get_their_own_address_and_a_bad_host_gets_the_socket(env):
    muse_says(env, "GET", "/v1/videos/v1", {"url": OLD})
    assert json.loads(ask(env, "GET", "/v1/videos/v1", "localhost:9")[2])["url"] == "http://localhost:9/v1/media/a.png"
    for host in ("evil.example", "bad host"):
        code, _, raw = ask(env, "GET", "/v1/videos/v1", host)
        assert code == 200 and json.loads(raw)["url"] == f"http://127.0.0.1:{env.port}/v1/media/a.png"
        assert b"evil" not in raw


@pytest.mark.parametrize("status,ctype,body", [
    (200, "application/json", b'{"url": "/v1/media/a.png",  broken'),
    (200, "application/json", b'{"url":   "nothing to change"}'),
    (202, "application/json", b'{"url": "/v1/media/a.png"}'),
    (200, "text/plain", b'{"url": "/v1/media/a.png"}'),
])
def test_everything_else_is_byte_for_byte(env, status, ctype, body):
    muse_says(env, "GET", "/v1/videos/v1", body, status=status, headers={"Content-Type": ctype})
    assert ask(env, "GET", "/v1/videos/v1", "ai-hub.local:8131")[::2] == (status, body)


@pytest.mark.parametrize("path", ["/v1/videos/v1/content", "/v1/images/tasks/t1/content", "/v1/media/a.json"])
def test_file_downloads_are_not_touched(env, path):
    body = b'{"url": "/v1/media/a.png"}'
    muse_says(env, "GET", path, body, headers={"Content-Type": "application/json"})
    assert ask(env, "GET", path, "ai-hub.local:8131")[2] == body


def test_9router_answers_are_not_touched(env):
    env.nine.on("POST", "/v1/images/generations", body={"url": "/v1/media/a.png"})
    _, _, raw = post(env, "/v1/images/generations", {"model": "cx/x"})
    assert json.loads(raw) == {"url": "/v1/media/a.png"}


def test_upstream_that_dies_mid_body_is_a_502(env):
    muse_says(env, "GET", "/v1/videos/v1", b"", chunks=[b'{"url": '], drop=True,
              headers={"Content-Type": "application/json"})
    assert ask(env, "GET", "/v1/videos/v1")[0] == 502
