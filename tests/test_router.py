"""router-gateway: one address and one key in front of 9router, muse-studio and D3 (all faked)."""
import json, os, socket, subprocess, sys, threading, time, http.client
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import FakeNC, FakeUpstream, call, free_port, serve
import d3_gateway
import router
from hub import core

ROOT = Path(__file__).resolve().parent.parent
KEY, MUSE_KEY = "router-secret", "muse-secret"
AUTH = {"Authorization": f"Bearer {KEY}"}
MULTIPART = {**AUTH, "Content-Type": "multipart/form-data; boundary=b"}
FORM = b'--b\r\nContent-Disposition: form-data; name="model"\r\n\r\nx\r\n--b--\r\n'


@pytest.fixture
def env(monkeypatch, tmp_path):
    with FakeUpstream() as nine, FakeUpstream() as muse:
        muse_env = tmp_path / ".env"
        muse_env.write_text(f"# c\nMUSE2API_PORT=18610\nMUSE2API_KEY={MUSE_KEY}\n", encoding="utf-8-sig")
        nc = FakeNC(rows=[FakeNC.row("d3", "ready")], d3={"from": "d3"})
        for name, value in (("KEY", KEY), ("NINE_URL", nine.url), ("MUSE_URL", muse.url),
                            ("MUSE_ENV", muse_env), ("TIMEOUT", 5)):
            monkeypatch.setattr(router, name, value)
        monkeypatch.setattr(core, "connect", nc.connect)
        with serve(router.H) as port:
            yield SimpleNamespace(port=port, nine=nine, muse=muse, nc=nc, muse_env=muse_env)


def post(env, path, body, headers=AUTH):
    return call(env.port, "POST", path, body, headers)


def ok(up, method, path, **kw):
    up.on(method, path, **({"body": {"ok": 1}} | kw))


def error_of(raw):
    e = json.loads(raw)["error"]
    assert set(e) == {"message", "type", "code"}
    return e


# ---- key ----

@pytest.mark.parametrize("path,headers", [("/v1/chat/completions", AUTH), ("/v1/messages", {"x-api-key": KEY})])
def test_right_key_reaches_upstream(env, path, headers):
    ok(env.nine, "POST", path, body={"reply": "hi"})
    code, _, raw = post(env, path, {"model": "cx/a"}, headers)
    assert (code, json.loads(raw)) == (200, {"reply": "hi"})


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"x-api-key": "nope"},
                                     {"Authorization": KEY}, {"x-api-key": "kh\xf4ng"}])
def test_wrong_or_missing_key_is_401(env, headers):
    code, _, raw = post(env, "/v1/chat/completions", {"model": "cx/a"}, headers)
    assert code == 401 and error_of(raw) and not env.nine.requests and not env.muse.requests


def test_media_needs_no_key(env):
    ok(env.muse, "GET", "/v1/media/abc.png", body=b"\x89PNG..", headers={"Content-Type": "image/png"})
    code, headers, raw = call(env.port, "GET", "/v1/media/abc.png")
    assert (code, headers["content-type"], raw) == (200, "image/png", b"\x89PNG..")


# ---- startup ----

def run_router(key_file, port):
    env = {**os.environ, "AI_ROUTER_KEY_FILE": str(key_file), "AI_GATEWAY_PORT": str(port),
           "AI_GATEWAY_HOST": "127.0.0.1"}
    return subprocess.Popen([sys.executable, str(ROOT / "gateway" / "router.py")], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


@pytest.mark.parametrize("content", [None, "  \n\t"])
def test_does_not_start_without_key(tmp_path, content):
    key_file = tmp_path / "router-key.txt"
    if content is not None:
        key_file.write_text(content)
    p = run_router(key_file, free_port())
    out, _ = p.communicate(timeout=20)  # exiting means it never listened
    assert p.returncode != 0 and str(key_file) in out


def test_main_refuses_missing_key(monkeypatch, tmp_path):
    monkeypatch.setattr(router, "KEY_FILE", tmp_path / "none.txt")
    monkeypatch.setattr(router.d3_gateway, "Server", lambda *a: pytest.fail("opened a port"))
    with pytest.raises(SystemExit) as e:
        router.main()
    assert "none.txt" in str(e.value)


def test_main_serves_with_key_and_does_not_print_it(monkeypatch, tmp_path, capsys):
    key_file = tmp_path / "k.txt"
    key_file.write_text(f" {KEY}\r\n", encoding="utf-8-sig")
    served = []
    monkeypatch.setattr(router, "KEY_FILE", key_file)
    monkeypatch.setattr(router, "KEY", None)
    monkeypatch.setattr(router.d3_gateway, "Server",
                        lambda addr, h: SimpleNamespace(serve_forever=lambda: served.append(h)))
    router.main()
    assert served == [router.H] and router.KEY == KEY and KEY not in capsys.readouterr().out


# ---- routing ----

@pytest.mark.parametrize("path,model,to", [
    ("/v1/chat/completions", "muse-spark", "muse"),
    ("/v1/chat/completions", "Muse-Spark", "muse"),
    ("/v1/chat/completions", "cx/gpt-6-sol", "nine"),
    ("/v1/responses", "cx/gpt-6-sol", "nine"),
    ("/v1/messages", "cx/gpt-6-sol", "nine"),
    ("/v1/images/generations", "flow-image", "muse"),
    ("/v1/images/generations", "muse-image", "muse"),
    ("/v1/images/generations", "cx/gpt-image-2", "nine"),
])
def test_routing_by_model_prefix_keeps_body(env, path, model, to):
    body = json.dumps({"model": model, "prompt": "ảnh", "extra": [1]}, ensure_ascii=False, indent=1).encode()
    hit, other = (env.muse, env.nine) if to == "muse" else (env.nine, env.muse)
    ok(hit, "POST", path)
    assert post(env, path, body)[0] == 200
    assert [(r.path, r.body) for r in hit.requests] == [(path, body)] and not other.requests


@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/videos"), ("GET", "/v1/videos/abc-1"), ("GET", "/v1/videos/abc-1/content"),
    ("HEAD", "/v1/videos/abc-1/content"), ("POST", "/v1/images/edits"), ("POST", "/v1/images/tasks"),
    ("GET", "/v1/images/tasks/abc_1"), ("GET", "/v1/images/tasks/abc_1/content"),
])
def test_video_and_edit_paths_go_to_muse(env, method, path):
    ok(env.muse, method, path)
    body = FORM if method == "POST" else None
    assert call(env.port, method, path + "?x=%20y", body, MULTIPART)[0] == 200
    r = env.muse.requests[0]
    assert (r.path, r.body, r.headers["content-type"]) == (path + "?x=%20y", body or b"", MULTIPART["Content-Type"])
    assert not env.nine.requests


@pytest.mark.parametrize("path", ["/v1/audio/transcriptions", "/v1/audio/speech", "/v1/embeddings"])
def test_audio_and_embeddings_go_to_9router(env, path):
    ok(env.nine, "POST", path)
    assert post(env, path, FORM, MULTIPART)[0] == 200
    assert env.nine.requests[0].body == FORM and not env.muse.requests


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/images/generations"])
@pytest.mark.parametrize("body", [b"{not json", b"[1]", b"{}", b'{"model": 5}', b"\xff"])
def test_missing_model_or_bad_json_is_400(env, path, body):
    code, _, raw = post(env, path, body)
    assert code == 400 and error_of(raw) and not env.nine.requests and not env.muse.requests


def test_systemone_with_a_9router_model_still_goes_to_d3(env):
    code, _, raw = post(env, "/v1/systemone", {"model": "cx/gpt-6-sol"}, {})
    assert (code, json.loads(raw)) == (200, {"from": "d3"})
    assert env.nc.sent == [{"model": "cx/gpt-6-sol"}] and not env.nine.requests and not env.muse.requests


# ---- only the listed paths ----

@pytest.mark.parametrize("path", [
    "/admin/status", "/api/keys", "/mcp", "/v1/chat/completions/", "/v1/videos/a/b",
    "/v1/media/abc.png/thumbnail", "/v1/media/../../admin/status", "/v1/media/%2e%2e/%2e%2e/admin/status",
    "/v1/media/..", "/v1/media/a\\b", "/v1/videos/..%2fadmin",
])
@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_unlisted_paths_are_404(env, method, path):
    code, _, raw = call(env.port, method, path, b"{}" if method in ("POST", "PUT", "PATCH") else None, AUTH)
    assert code == 404 and error_of(raw) and not env.nine.requests and not env.muse.requests


def test_wrong_method_on_listed_path_is_404(env):
    assert call(env.port, "GET", "/v1/chat/completions", None, AUTH)[0] == 404


# ---- size ----

def raw_post(env, path, extra):
    with socket.create_connection(("127.0.0.1", env.port), timeout=5) as s:
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {KEY}\r\n{extra}\r\n".encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return int(data.split()[1]), data.split(b"\r\n\r\n", 1)[1]


@pytest.mark.parametrize("extra,expected", [
    (f"Content-Length: {150 * 1024 * 1024 + 1}\r\n", 413), ("", 411),
    ("Transfer-Encoding: chunked\r\n", 411), ("Content-Length: -1\r\n", 400), ("Content-Length: x\r\n", 400),
])
def test_body_size_checked_before_reading(env, extra, expected):
    path = "/v1/images/edits" if expected == 413 else "/v1/chat/completions"
    code, body = raw_post(env, path, extra)  # no body is ever sent
    assert code == expected and error_of(body) and not env.muse.requests and not env.nine.requests


# ---- headers ----

CLIENT_HEADERS = {**AUTH, "x-api-key": KEY, "Cookie": "s=1", "X-Forwarded-For": "1.2.3.4",
                  "X-Forwarded-Proto": "https", "Forwarded": "for=1.2.3.4", "X-Real-IP": "1.2.3.4",
                  "x-9r-cli-token": "t", "Proxy-Authorization": "Basic x", "Connection": "keep-alive, X-Hop",
                  "X-Hop": "1", "X-Keep": "yes", "Content-Type": "application/json", "Origin": "http://example.com"}
FORBIDDEN = {"cookie", "x-forwarded-for", "x-forwarded-proto", "forwarded", "x-real-ip", "x-9r-cli-token",
             "proxy-authorization", "x-hop", "x-api-key", "origin"}


@pytest.mark.parametrize("model", ["muse-spark", "cx/a"])
def test_client_credentials_never_reach_upstream(env, model):
    up = env.muse if model.startswith("muse") else env.nine
    ok(up, "POST", "/v1/chat/completions")
    assert post(env, "/v1/chat/completions", {"model": model}, CLIENT_HEADERS)[0] == 200
    sent = up.requests[0].headers
    assert not FORBIDDEN & set(sent) and sent["x-keep"] == "yes" and KEY not in str(sent)
    assert sent.get("authorization") == (f"Bearer {MUSE_KEY}" if up is env.muse else None)
    assert sent["host"] == up.url.removeprefix("http://")


def test_muse_key_is_read_on_every_request(env):
    ok(env.muse, "POST", "/v1/videos")
    post(env, "/v1/videos", {})
    env.muse_env.write_text('MUSE2API_KEY="rotated"\n')
    post(env, "/v1/videos", {})
    env.muse_env.unlink()
    post(env, "/v1/videos", {})
    assert [r.headers.get("authorization") for r in env.muse.requests] == [f"Bearer {MUSE_KEY}", "Bearer rotated", None]


def test_upstream_cookie_and_hop_headers_are_dropped(env):
    ok(env.nine, "POST", "/v1/embeddings", headers={"Set-Cookie": "a=1", "Keep-Alive": "x", "X-Up": "1"})
    _, headers, _ = post(env, "/v1/embeddings", {})
    assert headers["x-up"] == "1" and not {"set-cookie", "keep-alive"} & set(headers)


# ---- streaming ----

def open_stream(env, path="/v1/chat/completions", model="cx/a"):
    c = http.client.HTTPConnection("127.0.0.1", env.port, timeout=10)
    c.request("POST", path, json.dumps({"model": model}).encode(), AUTH)
    return c, c.getresponse()


def test_sse_arrives_piece_by_piece(env):
    second = threading.Event()
    env.nine.on("POST", "/v1/chat/completions", headers={"Content-Type": "text/event-stream"},
                chunks=[b"data: 1\n\n", lambda: second.wait(5), b"data: 2\n\n"])
    c, r = open_stream(env)
    started = time.monotonic()
    assert (r.status, r.getheader("Content-Type")) == (200, "text/event-stream")
    assert r.read1(1000) == b"data: 1\n\n" and time.monotonic() - started < 2
    second.set()
    assert r.read() == b"data: 2\n\n"
    c.close()


def test_video_range_is_passed_through(env):
    ok(env.muse, "GET", "/v1/videos/v1/content", status=206, body=b"2345",
       headers={"Content-Type": "video/mp4", "Content-Range": "bytes 2-5/10"})
    code, headers, raw = call(env.port, "GET", "/v1/videos/v1/content", None, {**AUTH, "Range": "bytes=2-5"})
    assert (code, raw, headers["content-range"], headers["content-length"]) == (206, b"2345", "bytes 2-5/10", "4")
    assert env.muse.requests[0].headers["range"] == "bytes=2-5"


def test_upstream_dying_midway_closes_without_extra_data(env):
    env.nine.on("POST", "/v1/chat/completions", chunks=[b"data: 1\n\n"], drop=True)
    c, r = open_stream(env)
    assert r.status == 200 and r.read() == b"data: 1\n\n"
    c.close()


def test_client_leaving_closes_upstream(env):
    tick = lambda: time.sleep(0.02)
    env.nine.on("POST", "/v1/chat/completions", chunks=[b"data: x\n\n" * 100, tick] * 500)
    c, r = open_stream(env)
    r.read1(100)
    r.close()
    c.close()
    assert env.nine.disconnected.wait(5)


# ---- errors ----

@pytest.mark.parametrize("status,model", [(429, "flow-image"), (402, "flow-image")])
def test_upstream_errors_are_kept(env, status, model):
    body = {"error": {"message": "Flow says no"}}
    env.muse.on("POST", "/v1/images/generations", status=status, body=body)
    code, _, raw = post(env, "/v1/images/generations", {"model": model})
    assert (code, json.loads(raw)) == (status, body) and not env.nine.requests


def test_failed_video_task_is_passed_through(env):
    body = {"status": "failed", "error": "boom"}
    ok(env.muse, "GET", "/v1/videos/v1", body=body)
    code, _, raw = call(env.port, "GET", "/v1/videos/v1", None, AUTH)
    assert (code, json.loads(raw)) == (200, body)


def test_retry_after_is_kept(env):
    env.nine.on("POST", "/v1/chat/completions", status=429, headers={"Retry-After": "12"}, body={"e": 1})
    code, headers, _ = post(env, "/v1/chat/completions", {"model": "cx/a"})
    assert (code, headers["retry-after"]) == (429, "12")


@pytest.mark.parametrize("body", [{"detail": f"cookie expired {MUSE_KEY}"},
                                  {"error": {"message": f"cookie expired {KEY}"}}])
def test_upstream_401_becomes_502_without_keys(env, body):
    env.muse.on("POST", "/v1/images/generations", status=401, body=body)
    code, _, raw = post(env, "/v1/images/generations", {"model": "muse-image"})
    message = error_of(raw)["message"]
    assert code == 502 and "muse-studio" in message and "cookie expired" in message
    assert KEY not in message and MUSE_KEY not in message


def test_upstream_not_running_is_503(env, monkeypatch):
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    code, _, raw = post(env, "/v1/chat/completions", {"model": "cx/a"})
    assert code == 503 and "9router" in error_of(raw)["message"]


def test_upstream_timeout_is_504(env, monkeypatch):
    monkeypatch.setattr(router, "TIMEOUT", 0.3)
    ok(env.nine, "POST", "/v1/chat/completions", delay=2)
    code, _, raw = post(env, "/v1/chat/completions", {"model": "cx/a"})
    assert code == 504 and "9router" in error_of(raw)["message"]


def test_upstream_closing_without_a_response_is_502(env, monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()

        def slam():
            conn = s.accept()[0]
            conn.recv(65536)
            conn.close()

        threading.Thread(target=slam, daemon=True).start()
        monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{s.getsockname()[1]}")
        code, _, raw = post(env, "/v1/embeddings", {})
    assert code == 502 and "9router" in error_of(raw)["message"]


def test_second_server_cannot_take_the_port():
    """On Windows it could, without an error, and then got none of the requests."""
    port = free_port()
    first = d3_gateway.Server(("127.0.0.1", port), d3_gateway.H)
    threading.Thread(target=first.serve_forever, args=(0.05,), daemon=True).start()
    try:
        with pytest.raises(OSError):
            d3_gateway.Server(("127.0.0.1", port), router.H).server_close()
        assert call(port, "GET", "/nope")[0] == 404
    finally:
        first.shutdown()
        first.server_close()
    d3_gateway.Server(("127.0.0.1", port), d3_gateway.H).server_close()  # a restart must not have to wait


@pytest.mark.skipif(os.name != "nt", reason="Windows: elsewhere the other program must be of the same user, who can read the key")
def test_no_other_program_can_share_the_port():
    """Windows lets a second program bind one address of a port that is open on all, and gives it the requests. Bound,
    never listening: the firewall of this PC is not asked."""
    port = free_port()
    ours = d3_gateway.Server(("0.0.0.0", port), router.H, bind_and_activate=False)
    with ours.socket, socket.socket() as other:
        ours.server_bind()
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            other.bind(("127.0.0.1", port))


# ---- web pages of others ----

FOREIGN = ["http://evil.example", "https://127.0.0.1", "http://127.0.0.1:1", "null", ""]


@pytest.mark.parametrize("origin", FOREIGN)
def test_a_foreign_page_cannot_ask_d3(env, origin):
    """As text/plain a browser sends it without asking first. The page of a rebound name has that name as its Host."""
    for more in ({}, {"Host": "evil.example"}):
        code, _, raw = post(env, "/v1/systemone", {}, {"Origin": origin, "Content-Type": "text/plain", **more})
        assert code == 403 and json.loads(raw)["error"]["reason"] == "foreign_origin"
    assert env.nc.sent == []


def test_the_hubs_own_page_and_programs_can_ask_d3(env):
    for headers in ({}, {"Origin": f"http://127.0.0.1:{env.port}"},
                    {"Origin": f"http://{core.HUB_NAME}:8131", "Host": f"{core.HUB_NAME}:8131"}):
        assert post(env, "/v1/systemone", {}, headers)[0] == 200


# ---- the one-time login code ----

def new_code(env):
    code, headers, raw = post(env, "/v1/admin/login-code", None)
    assert (code, headers["cache-control"]) == (201, "no-store")
    return json.loads(raw)


def exchange(env, code, **headers):
    status, got, raw = post(env, "/v1/login", {"code": code}, headers)
    assert got["cache-control"] == "no-store"
    out = json.loads(raw)
    return (status, out["key"] if status == 200 else out["error"]["reason"])


def test_a_login_code_gives_the_key_once(env):
    made = new_code(env)
    assert made["expires_in"] == 60 and len(made["code"]) >= 22 and KEY not in made["code"]  # 128 bits in base64
    assert exchange(env, made["code"], Origin=f"http://127.0.0.1:{env.port}") == (200, KEY)
    assert exchange(env, made["code"]) == (403, "bad_code")


def test_a_login_code_needs_the_key_and_a_page_of_the_hub(env):
    assert post(env, "/v1/admin/login-code", None, {})[0] == 401
    code = new_code(env)["code"]
    for origin in FOREIGN:
        assert exchange(env, code, Origin=origin) == (403, "foreign_origin")
    assert exchange(env, code, Origin="http://evil.example", Host="evil.example") == (403, "foreign_origin")
    assert exchange(env, code) == (200, KEY)  # not used up by them


def test_login_codes_end_and_are_few(env, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(router, "_clock", lambda: now)
    codes = [new_code(env)["code"] for _ in range(router.MAX_CODES + 1)]
    assert exchange(env, codes[0]) == (403, "bad_code")  # the newest ones count
    now += 59
    assert exchange(env, codes[1]) == (200, KEY)
    now += 1
    assert exchange(env, codes[2]) == (403, "bad_code")


@pytest.mark.parametrize("body", [b"", b"[]", b"{", b'{"code": 5}', b'{"code": ["a"]}', b"x" * 5000])
def test_a_bad_login_is_refused(env, body):
    assert call(env.port, "POST", "/v1/login", body)[0] in (403, 422)
