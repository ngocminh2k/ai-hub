"""hub-jobs: upload a file, create a job, ask for the result over HTTP (hub faked)."""
import asyncio, json, os, re, socket, threading, time

import pytest

from fakes import FakeNC, call, serve
from test_router import AUTH, KEY, env  # noqa: F401 (env is a fixture)
import d3_gateway
import router
from hub import core
from hub.worker import Worker
from test_worker_jobs import Reader

FILE_ID = r"[0-9a-f]{24}\.wav"


@pytest.fixture
def hub(env, monkeypatch):
    env.nc.rows[:] = [FakeNC.row("muq-eval", "loadable", actions=["score"]),
                      FakeNC.row("moss-music", "ready", actions=["ask"]),
                      FakeNC.row("audiobox", "ready", actions=["score"]),
                      FakeNC.row("d3", "ready", actions=["health", "systemone"])]
    env.nc.install(monkeypatch)
    return env


def post(env, path, body, headers=AUTH):
    code, headers, raw = call(env.port, "POST", path, body, headers)
    return code, headers, json.loads(raw)


def get(env, path, headers=AUTH):
    code, _, raw = call(env.port, "GET", path, None, headers)
    return code, json.loads(raw)


def upload(env, data=b"RIFFxxxx", name="bai.wav", headers=AUTH):
    return post(env, f"/v1/files?name={name}", data, headers)


def head_only(env, path, length, headers=AUTH, body=b""):
    """Send headers (and maybe part of the body), then stop. -> first response line, b'' if none."""
    with socket.create_connection(("127.0.0.1", env.port), timeout=5) as s:
        lines = [f"POST {path} HTTP/1.1", "Host: x", f"Content-Length: {length}",
                 *(f"{k}: {v}" for k, v in headers.items())]
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        if body:
            s.shutdown(socket.SHUT_WR)
        return s.makefile("rb").readline()


# ---- POST /v1/files ----

def test_upload_larger_than_one_nats_message(hub):
    data = os.urandom(20 * 1024 * 1024)
    code, _, out = upload(hub, data)
    assert code == 201 and re.fullmatch(FILE_ID, out["id"])
    assert hub.nc.objects == {out["id"]: data}


def test_upload_ids_differ_and_the_name_is_only_used_for_its_extension(hub):
    a = upload(hub, name="..%2F..%2Fb%C3%A0i.WAV")[2]["id"]
    b = upload(hub, name="..%5C..%5Cbai.wav")[2]["id"]
    assert re.fullmatch(FILE_ID, a) and re.fullmatch(FILE_ID, b) and a != b


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
def test_upload_with_a_wrong_key_stores_nothing(hub, headers):
    assert upload(hub, headers=headers)[0] == 401 and not hub.nc.objects


def test_upload_over_200_mb_is_refused_without_the_body(hub):
    started = time.monotonic()
    assert b" 413 " in head_only(hub, "/v1/files?name=a.wav", 200 * 1024 * 1024 + 1)
    assert time.monotonic() - started < 3 and not hub.nc.objects


@pytest.mark.parametrize("query,data", [("", b"x"), ("?name=", b"x"), ("?name=bai", b"x"), ("?name=.wav", b"x"),
                                        ("?name=a.w%20v", b"x"), ("?name=a." + "w" * 40, b"x"),
                                        ("?name=bai.wav", b"")])
def test_upload_with_a_bad_name_or_empty_body_is_422(hub, query, data):
    assert post(hub, "/v1/files" + query, data)[0] == 422 and not hub.nc.objects


def test_upload_needs_a_content_length(hub):
    for line, code in (("Transfer-Encoding: chunked", b" 411 "), ("Content-Length: ten", b" 400 ")):
        with socket.create_connection(("127.0.0.1", hub.port), timeout=5) as s:
            s.sendall(f"POST /v1/files?name=a.wav HTTP/1.1\r\nHost: x\r\n{line}\r\n"
                      f"x-api-key: {KEY}\r\n\r\n".encode())
            assert code in s.makefile("rb").readline()


def test_upload_abandoned_midway_stores_nothing(hub):
    assert head_only(hub, "/v1/files?name=a.wav", 1000, body=b"short") == b""
    assert not hub.nc.objects


def test_upload_when_the_store_fails_is_503(hub):
    hub.nc.fail["object.put"] = [OSError("disk full")]
    assert upload(hub)[0] == 503


@pytest.mark.parametrize("name", ["a.m3u8", "a.avs", "a.mpd", "a.sdp", "a.txt", "a.exe"])
def test_upload_that_is_not_audio_or_video_is_422(hub, name):
    assert upload(hub, name=name)[0] == 422 and not hub.nc.objects


def test_upload_that_would_overfill_the_store_is_507(hub, monkeypatch):
    monkeypatch.setattr(router, "MAX_STORE", 100)
    assert upload(hub, b"x" * 60)[0] == 201
    code, _, out = upload(hub, b"x" * 60)
    assert code == 507 and "24 hours" in out["error"]["message"] and len(hub.nc.objects) == 1
    assert upload(hub, b"x" * 40)[0] == 201


def test_only_a_few_uploads_run_at_once(hub, monkeypatch):
    monkeypatch.setattr(router, "_uploads", threading.BoundedSemaphore(1))
    with socket.create_connection(("127.0.0.1", hub.port), timeout=5) as s:
        s.sendall(f"POST /v1/files?name=a.wav HTTP/1.1\r\nHost: x\r\nContent-Length: 9\r\n"
                  f"x-api-key: {KEY}\r\n\r\nabc".encode())
        time.sleep(0.5)
        code, headers, _ = upload(hub)
        assert code == 429 and headers["retry-after"] == "30"
    for _ in range(50):  # the abandoned upload gives its place back
        if upload(hub)[0] == 201:
            return
        time.sleep(0.1)
    raise AssertionError("place never given back")


# ---- POST /v1/jobs ----

def create(env, body, headers=AUTH):
    return post(env, "/v1/jobs", body, headers)


def queued(env):
    return [j for cap in ("muq-eval", "moss-music", "audiobox", "d3") for j in env.nc.jobs(cap)]


def rejected(env, body, code):
    got, headers, out = create(env, body)
    assert got == code, out
    assert set(out["error"]) == {"message", "type", "code"}
    assert not queued(env) and not env.nc.results
    return headers, out["error"]["message"]


def test_create_job_with_a_file(hub):
    fid = upload(hub)[2]["id"]
    code, _, out = create(hub, {"model": "muq-eval", "file": fid})
    assert code == 202 and out["status"] == "queued" and re.fullmatch(r"[0-9a-f]{32}", out["id"])
    assert hub.nc.jobs("muq-eval") == [{"id": out["id"], "action": "score", "payload": {"audio_obj": fid}}]
    assert hub.nc.result(out["id"]) == {"status": "queued"}


def test_input_reaches_the_worker_verbatim(hub):
    prompt = "Mô tả bài này"
    assert create(hub, {"model": "moss-music", "input": {"prompt": prompt}})[0] == 202
    assert hub.nc.jobs("moss-music")[0]["payload"] == {"prompt": prompt}


def test_the_only_action_is_the_default(hub):
    assert create(hub, {"model": "audiobox"})[0] == 202
    assert hub.nc.jobs("audiobox")[0]["action"] == "score"


def test_a_named_action_is_used(hub):
    assert create(hub, {"model": "d3", "action": "health"})[0] == 202
    assert hub.nc.jobs("d3")[0]["action"] == "health"


@pytest.mark.parametrize("body", [{"model": "d3"}, {"model": "d3", "action": "delete"},
                                  {"model": "muq-eval", "action": "ask"}])
def test_missing_or_unknown_action_lists_the_actions(hub, body):
    message = rejected(hub, body, 422)[1]
    assert ("health" in message and "systemone" in message) if body["model"] == "d3" else "score" in message


@pytest.mark.parametrize("key", ["audio_path", "audio_obj", "images_obj", "videos_obj"])
def test_client_cannot_name_a_file_on_the_worker(hub, key):
    assert key in rejected(hub, {"model": "muq-eval", "input": {key: "C:/x"}}, 422)[1]


@pytest.mark.parametrize("fid", ["x.wav", "../../token.txt", "0123456789abcdef01234567", 5,
                                 "0123456789abcdef01234567.wav"])  # the last one has the form but is gone
def test_unknown_or_expired_file_is_422(hub, fid):
    rejected(hub, {"model": "muq-eval", "file": fid}, 422)


@pytest.mark.parametrize("body", [{}, {"model": ""}, {"model": 5}, {"model": "muq-eval", "input": "x"},
                                  {"model": "muq-eval", "input": []}, {"model": "muq-eval", "action": 5},
                                  b"[]", b"{nope", b"[" * 100000])
def test_malformed_job_is_422(hub, body):
    rejected(hub, body, 422)


def test_job_body_over_12_mb_points_to_the_upload(hub):
    message = rejected(hub, b" " * (12 * 1024 * 1024 + 1), 413)[1]
    assert "/v1/files" in message


def test_job_that_nats_cannot_carry_is_413(hub):
    message = rejected(hub, {"model": "moss-music", "input": {"prompt": "x" * hub.nc.max_payload}}, 413)[1]
    assert "/v1/files" in message


def test_job_needs_the_key_and_a_length(hub):
    assert create(hub, {"model": "muq-eval"}, {})[0] == 401
    assert b" 411 " in head_only_chunked(hub, "/v1/jobs")
    assert not queued(hub)


def head_only_chunked(env, path):
    with socket.create_connection(("127.0.0.1", env.port), timeout=5) as s:
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\nx-api-key: {KEY}\r\n\r\n".encode())
        return s.makefile("rb").readline()


def test_job_abandoned_midway_is_not_queued(hub):
    assert head_only(hub, "/v1/jobs", 1000, body=b'{"model":') == b"" and not queued(hub)


def fill_queue(env, n):
    env.nc.consumers.add("muq-eval")
    for i in range(n):
        env.nc.add_job("muq-eval", f"w{i}")


def test_full_queue_is_429(hub):
    fill_queue(hub, 10)
    code, headers, _ = create(hub, {"model": "muq-eval"})
    assert code == 429 and headers["retry-after"] == "30" and len(hub.nc.jobs("muq-eval")) == 10
    assert not hub.nc.results


def test_busy_model_with_room_in_the_queue_is_accepted(hub):
    hub.nc.rows[:] = [FakeNC.row("muq-eval", "busy", actions=["score"])]
    fill_queue(hub, 9)
    assert create(hub, {"model": "muq-eval"})[0] == 202


@pytest.mark.parametrize("rows", [[], [FakeNC.row("muq-eval", "offline", actions=["score"])],
                                  [FakeNC.row("muq-eval", "ready", "a", age=99, actions=["score"]),
                                   FakeNC.row("muq-eval", "offline", "b", actions=["score"])]])
def test_no_worker_is_503(hub, rows):
    hub.nc.rows[:] = rows
    rejected(hub, {"model": "muq-eval"}, 503)


def test_nats_down_is_503_within_6_seconds(hub, monkeypatch):
    monkeypatch.setattr(core, "connect", FakeNC(never=True).connect)
    for call_ in (lambda: upload(hub), lambda: create(hub, {"model": "muq-eval"})):
        started = time.monotonic()
        assert call_()[0] == 503 and time.monotonic() - started < 6


# ---- GET /v1/jobs/{id} ----

def finish(env, jid, ok=True):
    out = {"ok": ok, **({"result": {"score": 4}} if ok else {"error": "ValueError: need prompt"}),
           "machine": "WORKER-PC", "seconds": 1.5}
    env.nc.results[jid] = core.enc(out)


def test_unfinished_job_is_queued(hub):
    jid = create(hub, {"model": "muq-eval"})[2]["id"]
    assert get(hub, f"/v1/jobs/{jid}") == (200, {"id": jid, "status": "queued", "state": None, "ahead": None,
                                                "wait_seconds": None})  # a worker without `queue: 2`


def test_finished_job_is_completed(hub):
    jid = create(hub, {"model": "muq-eval"})[2]["id"]
    finish(hub, jid)
    assert get(hub, f"/v1/jobs/{jid}") == (200, {"id": jid, "status": "completed", "result": {"score": 4},
                                                "machine": "WORKER-PC", "seconds": 1.5})


def test_model_error_is_200_failed(hub):
    jid = create(hub, {"model": "moss-music"})[2]["id"]
    finish(hub, jid, ok=False)
    code, out = get(hub, f"/v1/jobs/{jid}")
    assert (code, out["status"], out["error"]) == (200, "failed", "ValueError: need prompt")


@pytest.mark.parametrize("jid", ["0" * 32, "nope", "A" * 32, "0" * 33])
def test_unknown_or_expired_job_is_404(hub, jid):
    assert get(hub, f"/v1/jobs/{jid}")[0] == 404


def test_result_needs_the_key(hub):
    assert get(hub, "/v1/jobs/" + "0" * 32, {})[0] == 401


def test_result_when_nats_is_down_is_503_within_6_seconds(hub, monkeypatch):
    monkeypatch.setattr(core, "connect", FakeNC(never=True).connect)
    started = time.monotonic()
    assert get(hub, "/v1/jobs/" + "0" * 32)[0] == 503 and time.monotonic() - started < 6


def test_restarted_router_still_knows_the_job(hub):
    jid = create(hub, {"model": "muq-eval"})[2]["id"]
    with serve(router.H) as port:  # a second router on the same hub
        second = type(hub)(**{**vars(hub), "port": port})
        assert get(second, f"/v1/jobs/{jid}")[1]["status"] == "queued"
        finish(hub, jid)
        assert get(second, f"/v1/jobs/{jid}")[1]["status"] == "completed"


def test_upload_job_worker_result_and_reusing_the_file(hub):
    """Router and the real Worker on one fake hub; the second model reads the same file."""
    data = b"RIFF" + os.urandom(2000)
    fid = upload(hub, data)[2]["id"]
    for model in ("muq-eval", "audiobox"):
        jid = create(hub, {"model": model, "file": fid})[2]["id"]
        reader = Reader()
        reader.capability = model

        async def work():
            w = Worker(hub.nc, "m1", [reader], hb=60)
            await w.start()
            try:
                for _ in range(300):
                    if "ok" in hub.nc.result(jid):
                        break
                    await asyncio.sleep(0.02)
            finally:
                await w.stop()
        asyncio.run(work())
        assert reader.seen[0][1] == data
        assert get(hub, f"/v1/jobs/{jid}")[1]["status"] == "completed"
