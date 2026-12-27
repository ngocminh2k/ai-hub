"""Google Flow in the router (add-managed-services design, section 4), with a fake ego-browser and a fake winget.
Never the real ones, never Google."""
import base64, json, os, shutil, socket, subprocess, sys, threading, time, tracemalloc
from pathlib import Path

import pytest

from fakes import call, free_port
from test_router import AUTH, KEY, env, ok, post  # noqa: F401 (env is a fixture)
import flow
import router
from hub import core, runner
from services.flow import bridge

ROOT = Path(__file__).resolve().parent.parent
PNG, JPG = b"\x89PNG\r\n\x1a\n" + b"a" * 16, b"\xff\xd8\xff" + b"b" * 16
IMAGE, VIDEO, ADMIN = "/v1/images/generations", "/v1/videos", "/v1/admin/services"
RESULT = b"\x89PNG\r\n\x1a\nresult"
FILM = b"\0\0\0\x18ftypisom" + bytes(range(256))


def box(kind, body):
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def mp4(seconds):
    mvhd = b"\0" * 12 + (1000).to_bytes(4, "big") + int(seconds * 1000).to_bytes(4, "big") + b"\0" * 80
    return box(b"ftyp", b"isom\0\0\2\0isommp41") + box(b"moov", box(b"mvhd", mvhd)) + box(b"mdat", b"x" * 16)


def url(mime, data):
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


class Ego:
    """The fake, as the files it reads and writes."""

    def __init__(self, folder):
        self.folder, self.installed, self.open, self.opened, self.installs = folder, True, True, 0, 0
        self.exe = folder / ("ego-browser.cmd" if os.name == "nt" else "ego-browser")
        python, script = getattr(sys, "_base_executable", sys.executable), ROOT / "tests" / "fake_ego.py"
        self.exe.write_text(f'@"{python}" -I -S "{script}" "{folder}"\n' if os.name == "nt" else
                            f'#!/bin/sh\nexec "{python}" -I -S "{script}" "{folder}"\n')
        self.exe.chmod(0o755)
        self.has("a", "b", "c")
        self.plan()

    def has(self, *names, **ids):
        rows = [{"id": str(i), "name": n} for i, n in enumerate(names, 1)]
        rows += [{"id": i, "name": n} for i, n in ids.items()]
        (self.folder / "profiles.json").write_text(json.dumps(rows), encoding="utf-8")

    def plan(self, *reports):
        (self.folder / "plan.json").write_text(json.dumps(reports), encoding="utf-8")

    def hold(self, on=True):
        (self.folder / "hold").touch() if on else (self.folder / "hold").unlink()

    def calls(self, what):
        try:
            lines = (self.folder / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        return [c for c in map(json.loads, lines) if c["what"] == what]


@pytest.fixture
def ego(monkeypatch, tmp_path):
    """ego lite with the profiles a, b and c, installed and open. Flow is off."""
    folder = tmp_path / "ego"
    folder.mkdir()
    ego = Ego(folder)

    def open_ego():
        ego.opened += not ego.open
        ego.open = True

    def install(tmp):
        ego.installs += 1
        ego.installed = True
    for name, fake in (("find_ego", lambda: str(ego.exe) if ego.installed else None), ("running", lambda: ego.open),
                       ("open_ego", open_ego), ("find_winget", lambda: "winget"), ("install", install)):
        monkeypatch.setattr(bridge, name, fake)
    monkeypatch.setattr(flow, "SUPPORTED", True)
    monkeypatch.setattr(router, "_muse_cache", None)
    yield ego
    if (folder / "hold").exists():
        ego.hold(False)


@pytest.fixture
def on(ego, isolated_hub):
    """Flow is on, with the profiles a and b."""
    (isolated_hub / "flow").mkdir()
    core.save("flow/settings.json", {"v": 1, "enabled": True, "profiles": [
        {"id": "1", "name": "a"}, {"id": "2", "name": "b"}]})
    return ego


def until(true, seconds=15):
    end = time.monotonic() + seconds
    while not (got := true()):
        assert time.monotonic() < end, "waited in vain"
        time.sleep(0.02)
    return got


def ask(env, method, path, body=None, headers=AUTH, code=None):  # noqa: F811
    got, head, raw = call(env.port, method, path, body, headers, 40)
    assert KEY not in raw.decode("utf-8", "replace")
    if code:
        assert got == code, raw
    out = json.loads(raw)
    return (out, head) if code else (got, out.get("error"), head)


def service(env):  # noqa: F811
    return ask(env, "GET", ADMIN, code=200)[0]["services"][0]


def image(env, code=200, **body):  # noqa: F811
    return ask(env, "POST", IMAGE, {"model": "flow-image", "prompt": "p", **body}, code=code)[0]


def film(env, **body):  # noqa: F811
    return ask(env, "POST", VIDEO, {"model": "flow-video", "prompt": "p", **body}, code=200)[0]


def task(env, tid):  # noqa: F811
    return ask(env, "GET", f"{VIDEO}/{tid}", code=200)[0]


def over(env, tid):  # noqa: F811
    return until(lambda: (t := task(env, tid))["status"] in ("completed", "failed") and t)


def left(hub):
    return [p for p in (hub / "flow" / "tmp").rglob("*")]


def behind(env, seconds=None):  # noqa: F811
    """An image request on its own thread -> (thread, [answer])"""
    got = []
    thread = threading.Thread(target=lambda: got.append(ask(env, "POST", IMAGE, {
        "model": "flow-image", "prompt": "p", **({"timeout": seconds} if seconds else {})})), daemon=True)
    thread.start()
    return thread, got


# ---- off, or not supported: as before ----

def test_off_is_exactly_as_before(env, ego):
    for method, path in (("POST", IMAGE), ("POST", VIDEO), ("POST", "/v1/images/edits"), ("GET", f"{VIDEO}/task_1"),
                         ("GET", "/v1/media/abc.png")):
        ok(env.muse, method, path)
    body = json.dumps({"model": "flow-image", "prompt": "ảnh"}, ensure_ascii=False, indent=2).encode()
    for path in (IMAGE, VIDEO, "/v1/images/edits"):
        assert post(env, path, body)[0] == 200 and env.muse.requests[-1].body == body
    assert service(env)["state"] == "off"
    assert not ego.calls("list") and not ego.calls("make") and not ego.opened


def test_a_mac_says_unsupported(env, on, monkeypatch):
    monkeypatch.setattr(flow, "SUPPORTED", False)
    ok(env.muse, "POST", IMAGE)
    assert post(env, IMAGE, {"model": "flow-image"})[0] == 200 and env.muse.requests
    assert service(env)["state"] == "unsupported"
    code, error, _ = ask(env, "POST", f"{ADMIN}/flow", {"enabled": True})
    assert (code, error["reason"]) == (409, "unsupported")


def test_other_models_still_go_to_muse(env, on):
    ok(env.muse, "POST", VIDEO)
    ok(env.muse, "POST", IMAGE)
    for path, model in ((VIDEO, "muse-video"), (IMAGE, "muse-image")):
        assert post(env, path, {"model": model})[0] == 200
    assert post(env, VIDEO, b'{"prompt":"no model"}')[0] == 200 and post(env, VIDEO, b"junk")[0] == 200
    assert len(env.muse.requests) == 4 and not on.calls("make")


# ---- images ----

def test_an_image(env, on, isolated_hub):
    hostile = 'a "b" ${process.exit(1)}\n\\ </script> \u2028 tiếng Việt'
    out, _ = ask(env, "POST", IMAGE, {"model": "Flow-Image", "prompt": hostile, "aspect_ratio": "9:16"},
                 {**AUTH, "Host": "ai-hub.local:8131"}, 200)
    [item] = out["data"]
    assert {**item, "url": 0} == {"revised_prompt": hostile, "url": 0, "size": "auto", "kind": "image",
                                  "bytes": len(RESULT), "profile": "a"}
    assert item["url"].startswith("http://ai-hub.local:8131/v1/media/flow-")
    [made] = on.calls("make")
    assert made["TEXT"] == f"Tạo đúng 1 hình ảnh: {hostile}, tỉ lệ 9:16" and made["clicks"] == 1
    assert (made["PROFILE"], made["RATIO"], made["KIND"], made["FILES"]) == ("1", "9:16", "image", [])
    assert 235 <= made["TIMEOUT"] <= 240 and len(on.calls("clean")) == 1
    code, head, raw = call(env.port, "GET", item["url"][len("http://ai-hub.local:8131"):])  # no key
    assert (code, head["content-type"], raw) == (200, "image/png", RESULT)
    assert not left(isolated_hub) and not env.muse.requests


def test_a_foreign_host_name_gets_no_link(env, on):
    out, _ = ask(env, "POST", IMAGE, {"model": "flow-image", "prompt": "p"}, {**AUTH, "Host": "evil.example"}, 200)
    assert out["data"][0]["url"].startswith(f"http://127.0.0.1:{env.port}/v1/media/flow-")


def test_base64_instead_of_a_link(env, on):
    [item] = image(env, response_format="b64_json")["data"]
    assert base64.b64decode(item["b64_json"]) == RESULT and "url" not in item


def test_references_in_json_form_and_as_own_link(env, on, isolated_hub):
    link = image(env)["data"][0]["url"]
    image(env, images=[url("image/png", PNG), {"image_url": {"url": url("image/jpg", JPG)}},
                       base64.b64encode(PNG).decode(), link, link[link.index("/v1"):]])
    made = on.calls("make")[-1]
    assert [f.encode("latin-1") for f in made["files"]] == [PNG, JPG, PNG, RESULT, RESULT]
    assert [Path(f).name for f in made["FILES"]] == ["0.png", "1.jpg", "2.png", "3.png", "4.png"]
    assert made["TEXT"] == "Create exactly 1 image from the attached files, aspect ratio 16:9: p"
    data = b"\r\n--b" + b"\0\r\n--" + PNG  # binary that looks a bit like the end of a part
    data = PNG + data.replace(b"--b", b"-b")
    form = b"".join([b'--b\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % f for f in (
        (b"model", b"flow-image"), (b"prompt", "ảnh".encode()), (b"profile", b"b"), (b"timeout", b"99"))])
    form += b'--b\r\nContent-Disposition: form-data; name="image"; filename="x.png"\r\n' \
            b"Content-Type: application/octet-stream\r\n\r\n" + data + b"\r\n--b--\r\n"
    out, _ = ask(env, "POST", "/v1/images/edits", form,
                 {**AUTH, "Content-Type": "multipart/form-data; boundary=b"}, 200)
    made = on.calls("make")[-1]
    assert made["files"][0].encode("latin-1") == data and made["PROFILE"] == "2" and made["TIMEOUT"] <= 99
    assert out["data"][0]["revised_prompt"] == "ảnh" and not left(isolated_hub)


@pytest.mark.parametrize("ref", ["http://192.168.1.9/x.png", "https://evil.example/v1/media/flow-" + "0" * 32 + ".png",
                                 "file:///c:/x.png", "ftp://x/y", "/v1/media/abc.png", "/v1/media/flow-1.png"])
def test_no_address_is_ever_fetched(env, on, ref):
    error = image(env, 422, images=[ref])["error"]
    assert error["reason"] == "remote_media_not_allowed" and not on.calls("make")


@pytest.mark.parametrize("path,body,code,text", [
    (IMAGE, {"prompt": " "}, 400, "prompt"), (IMAGE, {"prompt": "x" * 15001}, 400, "15000"),
    (IMAGE, {"prompt": 1}, 422, "prompt"), (IMAGE, {"async": True}, 400, "async"),
    (IMAGE, {"timeout": 9}, 422, "timeout"), (IMAGE, {"timeout": 601}, 422, "timeout"),
    (IMAGE, {"timeout": "x"}, 422, ""),
    (IMAGE, {"profile": "c"}, 400, "a, b"), (IMAGE, {"images": "x"}, 400, "array"),
    (IMAGE, {"images": ["??"]}, 400, "images[0]"),
    (IMAGE, {"images": [url("image/png", PNG)] * 11}, 400, "10"),
    (IMAGE, {"images": ["/v1/media/flow-" + "0" * 32 + ".png"]}, 422, "no such file"),
    (IMAGE, {"images": [url("application/pdf", b"%PDF")]}, 400, "flow-image takes only image"),
    (IMAGE, {"videos": [url("video/mp4", mp4(5))]}, 400, "flow-image takes only image"),
    ("/v1/images/edits", {"mask": "x"}, 400, "mask"), ("/v1/images/tasks", {}, 400, "async"),
    (VIDEO, {}, 422, "wrong_endpoint"), ("/v1/chat/completions", {}, 422, "wrong_endpoint"),
])
def test_bad_image_requests(env, on, path, body, code, text):
    got, error, _ = ask(env, "POST", path, {"model": "flow-image", "prompt": "p", **body})
    assert got == code and text in json.dumps(error) and not on.calls("make") and not env.muse.requests


@pytest.mark.parametrize("body,text", [
    ({"duration": 2}, "3 to 10"), ({"duration": 11}, "3 to 10"), ({"size": "1024x1024"}, "size"),
    ({"aspect_ratio": "1:1"}, "aspect_ratio"), ({"resolution": "1080p"}, "resolution"),
    ({"video_mode": "edit"}, "exactly one video"), ({"video_mode": "remix"}, "unsupported video_mode"),
    ({"videos": [url("video/mp4", b"\0\0\0\x18ftypisom")]}, "how long"),
    ({"videos": [url("video/mp4", mp4(121))]}, "120"),
    ({"videos": [url("video/webm", b"\x1a\x45\xdf\xa3")]}, "flow-video takes only image and video"),
])
def test_bad_video_requests(env, on, isolated_hub, body, text):
    got, error, _ = ask(env, "POST", VIDEO, {"model": "flow-video", "prompt": "p", **body})
    assert got == 400 and text in error["message"] and not (isolated_hub / "flow" / "tasks").exists()


# ---- profiles and failures ----

@pytest.mark.parametrize("code", bridge.SWITCH)
def test_the_next_profile_only_where_nothing_was_generated(env, on, code):
    on.plan({"error": "m", "code": code})
    assert image(env)["data"][0]["profile"] == "b"
    assert [c["PROFILE"] for c in on.calls("make")] == ["1", "2"]


@pytest.mark.parametrize("report,status,reason", [
    ({"error": "m", "code": "failed", "reply": "Something went wrong"}, 502, "failed"),
    ({"error": "m", "code": "declined", "reply": "This may violate our policies"}, 400, "declined"),
    ({"error": "m", "code": "declined", "reply": "not enough credits", "approved": True}, 402, "no_credits"),
    ({"error": "m", "code": "timeout", "pressed": True}, 504, "timeout"),
    ({"error": "m", "code": "error", "pressed": True}, 502, "error"),
    ({"error": "m", "code": "timeout", "pressed": False}, 504, "not_started"),
    ({"error": "m", "code": "error", "pressed": False}, 502, "not_started"),
    ({"error": "Rejected the spend approval: 9 credits", "code": "error", "pressed": True}, 502, "not_started"),
    ("crash", 502, "error"),
])
def test_after_that_generate_is_never_pressed_again(env, on, isolated_hub, report, status, reason):
    on.plan(report)
    error = image(env, status, images=[url("image/png", PNG)])["error"]
    assert (error["reason"], error["details"]) == (reason, {"profile": "a"})
    assert error["message"].startswith("Google Flow account a: ") and "secret" not in error["message"]
    assert ("Nothing was generated" in error["message"]) == (reason == "not_started")
    assert ("may have been generated" in error["message"]) == (reason in ("timeout", "error", "failed"))
    assert len(on.calls("make")) == 1 and not left(isolated_hub)


def test_a_named_profile_is_tried_alone(env, on):
    on.plan({"error": "sign in", "code": "not_signed_in"})
    assert image(env, 503, profile="b")["error"]["reason"] == "not_signed_in"
    assert [c["PROFILE"] for c in on.calls("make")] == ["2"]


def test_profiles_are_followed_by_id_and_none_is_used_unasked(env, on):
    on.has(**{"1": "renamed", "9": "a"})  # another profile has the old name now; "b" is gone
    assert image(env)["data"][0]["profile"] == "renamed" and on.calls("make")[0]["PROFILE"] == "1"
    rows = {p["id"]: (p["name"], p["selected"], p["missing"]) for p in service(env)["profiles"]}
    assert rows == {"1": ("renamed", True, False), "9": ("a", False, False), "2": ("b", True, True)}
    ask(env, "PUT", f"{ADMIN}/flow/profiles", {"ids": []}, code=200)
    assert image(env, 400)["error"]["reason"] == "no_profile" and len(on.calls("make")) == 1


def test_ego_lite_is_opened_for_a_job_and_never_for_a_look(env, on):
    on.open = False
    for _ in range(2):
        ask(env, "GET", "/v1/models", code=200)
        service(env)
    assert not on.opened and not on.calls("list")
    image(env)  # also when no list was ever read
    assert on.opened == 1


# ---- the line ----

def test_requests_wait_their_turn_and_have_their_whole_time_then(env, on):
    on.hold()
    first, got1 = behind(env)
    until(lambda: on.calls("make"))
    second, got2 = behind(env, 60)
    until(lambda: flow.service().line.waiting)
    time.sleep(2.5)
    assert len(on.calls("make")) == 1  # one at a time
    on.hold(False)
    first.join(20), second.join(20)
    assert got1[0][0] == got2[0][0] == 200 and on.calls("make")[1]["TIMEOUT"] >= 59


def test_a_turn_that_never_comes(env, on, monkeypatch):
    real = flow.Line.wait
    monkeypatch.setattr(flow.Line, "wait", lambda self, ticket, timeout, *gone: real(self, ticket, timeout / 20, *gone))
    on.hold()
    first, got = behind(env)
    until(lambda: on.calls("make"))
    tid = film(env, timeout=10, images=[url("image/png", PNG)])["id"]
    code, error, head = ask(env, "POST", IMAGE, {"model": "flow-image", "prompt": "p", "timeout": 10})
    assert (code, error["reason"], head["retry-after"]) == (429, "busy", "30")
    assert "nothing was generated" in error["message"]
    failed = over(env, tid)
    assert (failed["status"], failed["reason"]) == ("failed", "busy") and "nothing was generated" in failed["error"]
    on.hold(False)
    first.join(20)
    assert len(on.calls("make")) == 1 and got[0][0] == 200


def test_ten_wait_and_the_next_is_refused(env, on, isolated_hub):
    on.hold()
    first, _ = behind(env)
    until(lambda: on.calls("make"))
    tids = [film(env)["id"] for _ in range(10)]
    for path, model in ((IMAGE, "flow-image"), (VIDEO, "flow-video")):
        code, error, _ = ask(env, "POST", path, {"model": model, "prompt": "p"})
        assert (code, error["reason"]) == (429, "queue_full")
    assert len(list((isolated_hub / "flow" / "tasks").iterdir())) == 10
    assert {task(env, t)["status"] for t in tids} == {"queued"}
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": False}, code=202)  # those that wait end, the running one goes on
    on.hold(False)
    assert {over(env, t)["reason"] for t in tids} == {"flow_off"}
    first.join(20)
    assert len(on.calls("make")) == 1 and not left(isolated_hub)


def test_who_hangs_up_while_waiting_leaves_the_line(env, on, isolated_hub):
    on.hold()
    first, _ = behind(env)
    until(lambda: on.calls("make"))
    body = json.dumps({"model": "flow-image", "prompt": "gone"}).encode()
    with socket.create_connection(("127.0.0.1", env.port)) as s:
        s.sendall(b"POST %s HTTP/1.0\r\nAuthorization: Bearer %s\r\nContent-Length: %d\r\n\r\n%s"
                  % (IMAGE.encode(), KEY.encode(), len(body), body))
        until(lambda: flow.service().line.waiting)
    until(lambda: not flow.service().line.waiting)
    on.hold(False)
    first.join(20)
    image(env)
    assert len(on.calls("make")) == 2 and "gone" not in json.dumps(on.calls("make")) and not left(isolated_hub)


# ---- videos ----

def test_a_video_and_its_file(env, on, isolated_hub):
    made = film(env, images=[url("image/png", PNG)], videos=[url("video/mp4", mp4(5))], video_mode="continue",
                duration=7, size="360x640")
    assert set(made) == {"id", "task_id", "object", "status", "progress", "created_at"}
    assert made["status"] == "queued" and flow.OWN.fullmatch(f"{VIDEO}/{made['id']}")
    done = over(env, made["id"])
    assert (done["status"], done["progress"], done["profile"]) == ("completed", 100, "a") and "run" not in done
    assert done["url"] == done["video"]["url"] == done["result"]["url"]
    assert done["url"].startswith(f"http://127.0.0.1:{env.port}/v1/media/flow-")
    [said] = on.calls("make")
    assert [Path(f).suffix for f in said["FILES"]] == [".png", ".mp4"] and said["RATIO"] == "9:16"
    assert said["TEXT"].startswith("Extend the attached video by 7 seconds") and said["KIND"] == "video"
    assert not left(isolated_hub) and not env.muse.requests
    content, media = f"{VIDEO}/{made['id']}/content", done["url"][done["url"].index("/v1"):]
    assert call(env.port, "GET", content)[0] == 401
    size = len(FILM)
    for path in (content, media):
        for wanted, code, part, said in (
                (None, 200, FILM, None), ("bytes=0-", 206, FILM, f"bytes 0-{size - 1}/{size}"),
                ("bytes=4-11", 206, FILM[4:12], f"bytes 4-11/{size}"),
                ("bytes=-5", 206, FILM[-5:], f"bytes {size - 5}-{size - 1}/{size}"),
                ("bytes=260-9999", 206, FILM[260:], f"bytes 260-{size - 1}/{size}"),
                (f"bytes={size}-", 416, b"", f"bytes */{size}"), ("bytes=0-1,3-4", 200, FILM, None)):
            got, head, raw = call(env.port, "GET", path, None, {**AUTH, **({"Range": wanted} if wanted else {})})
            assert (got, raw, head.get("content-range")) == (code, part, said), (path, wanted)
            assert code == 416 or (head["content-type"], head["accept-ranges"]) == ("video/mp4", "bytes")
    code, head, raw = call(env.port, "HEAD", content, None, AUTH)
    assert (code, head["content-length"], raw) == (200, str(size), b"")
    assert call(env.port, "HEAD", f"{VIDEO}/{made['id']}", None, AUTH)[::2] == (200, b"")
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": False}, code=202)
    assert call(env.port, "GET", media)[0] == 200 and task(env, made["id"])["status"] == "completed"  # nothing is lost


def test_a_failed_video_says_why(env, on):
    on.plan(*[{"error": "m", "code": "no_credits"}] * 2)
    failed = over(env, film(env)["id"])
    assert (failed["status"], failed["reason"], failed["profile"]) == ("failed", "no_credits", "b")
    assert call(env.port, "GET", f"{VIDEO}/{failed['id']}/content", None, AUTH)[0] == 404


def test_a_failed_video_says_whether_it_may_be_sent_again(env, on):
    on.plan(*[{"error": "Timed out", "code": "timeout", "pressed": pressed} for pressed in (False, True)])
    before, after = (over(env, film(env)["id"]) for _ in range(2))
    assert (before["reason"], after["reason"]) == ("not_started", "timeout")
    assert "Nothing was generated" in before["error"] and "may have been generated" in after["error"]


def test_the_script_knows_whether_it_pressed_generate():
    script = bridge.SCRIPT
    assert script.count("pressed = true;") == 1 and script.count("pressed }") == 1
    assert script.index("Timed out before Start") < script.index("pressed = true;") < script.index("Start generation")


def test_a_restart_interrupts_a_video(env, on, isolated_hub):
    on.hold()
    tid = film(env, images=[url("image/png", PNG)])["id"]
    until(lambda: task(env, tid)["status"] == "processing")
    old, flow._service = flow._service, None
    failed = task(env, tid)
    assert (failed["status"], failed["reason"]) == ("failed", "interrupted")
    on.hold(False)
    until(lambda: not old.line.busy)


def test_a_new_router_deletes_the_reference_files_of_a_killed_one(on, isolated_hub):
    private = isolated_hub / "flow" / "tmp" / "x" / "0.png"
    private.parent.mkdir(parents=True)
    private.write_bytes(PNG)
    flow.service()
    assert not private.exists()


def test_ids_and_names_that_are_not_ours_go_on(env, on, isolated_hub):
    (isolated_hub / "flow" / "media").mkdir()
    names = ["/v1/media/abc.png", "/v1/media/flow-1.png", f"/v1/media/flow-{'0' * 32}.exe",
             f"/v1/media/flow-{'A' * 32}.png",
             "/v1/media/settings.json", f"{VIDEO}/task_1", f"{VIDEO}/flow-1", f"{VIDEO}/flow-1/content"]
    for path in names:
        ok(env.muse, "GET", path)
        assert call(env.port, "GET", path, None, AUTH)[0] == 200
    assert [r.path for r in env.muse.requests] == names
    for path in (f"/v1/media/flow-{'0' * 32}.png", f"{VIDEO}/flow-{'0' * 32}", f"{VIDEO}/flow-{'0' * 32}/content",
                 "/v1/media/../settings.json", "/v1/media/..%2fsettings.json"):
        assert call(env.port, "GET", path, None, AUTH)[0] == 404, path
    assert len(env.muse.requests) == len(names)


# ---- GET /v1/models ----

def flows(env):  # noqa: F811
    return {m["id"]: m for m in ask(env, "GET", "/v1/models", code=200)[0]["data"] if m["id"].startswith("flow-")}


@pytest.mark.parametrize("muse", [True, False])
def test_the_list_names_them_once_with_or_without_muse(env, on, monkeypatch, muse):
    if muse:
        env.muse.on("GET", "/readyz", body={"status": "ready"})
        env.muse.on("GET", "/v1/models", body={"data": [{"id": "muse-image"}, {"id": "flow-image", "profiles": ["z"]}]})
    else:
        monkeypatch.setattr(router, "MUSE_URL", f"http://127.0.0.1:{free_port()}")
    until(lambda: flows(env)["flow-image"]["status"] == "ready")
    data = ask(env, "GET", "/v1/models", code=200)[0]["data"]
    assert [m for m in data if m["id"].startswith("flow-")] == [
        {"id": "flow-image", "object": "model", "kind": "image", "status": "ready", "endpoint": IMAGE,
         "profiles": ["a", "b"]},
        {"id": "flow-video", "object": "model", "kind": "video", "status": "ready", "endpoint": VIDEO,
         "profiles": ["a", "b"]}]
    assert ("muse-image" in [m["id"] for m in data]) == muse


def test_the_list_never_waits_for_ego_lite(env, on, monkeypatch):
    free = threading.Event()
    monkeypatch.setattr(bridge, "ego_profiles", lambda tmp: free.wait(10) and [{"id": "1", "name": "a"}])
    begun = time.monotonic()
    assert flows(env)["flow-image"]["reason"] == "no_profile"  # nothing is known yet
    assert time.monotonic() - begun < 5
    free.set()
    until(lambda: flows(env)["flow-image"]["status"] == "ready")


def test_why_they_cannot_be_used(env, on):
    until(lambda: flows(env)["flow-image"]["status"] == "ready")
    on.plan(*[{"error": "sign in", "code": "not_signed_in"}] * 2)
    image(env, 503)
    assert flows(env)["flow-video"]["reason"] == "not_signed_in"
    on.installed = False
    assert flows(env)["flow-image"]["reason"] == "bridge_down"
    assert image(env, 503)["error"]["reason"] == "bridge_down"


# ---- the administrator's paths ----

def test_from_nothing_to_running(env, ego, isolated_hub):
    ego.installed = ego.open = False
    first = service(env)
    assert first["state"] == "off" and first["third_party"] == {**flow.EGO, "installed": False, "can_install": True}
    assert "Bấm “Cài ego lite”" in first["todo"][0]["help"]
    assert "profile" not in "".join(t["title"] for t in first["todo"])
    code, error, _ = ask(env, "POST", f"{ADMIN}/flow", {"enabled": True})
    assert (code, error["reason"]) == (409, "needs_consent") and "Citro Labs" in error["message"]
    assert not ego.installs and service(env)["state"] == "off"
    out, head = ask(env, "POST", f"{ADMIN}/flow", {"enabled": True, "accept_third_party": True}, code=202)
    assert (out["name"], out["error"], head["cache-control"]) == ("flow", None, "no-store")
    now = until(lambda: (s := service(env))["state"] != "installing" and s)
    assert (ego.installs, ego.opened, now["state"]) == (1, 1, "needs_action")
    assert [(t["id"], t["done"]) for t in now["todo"]] == [("ego", True), ("profile", True), ("selected", False),
                                                           ("signed_in", None)]
    assert flows(env)["flow-image"]["reason"] == "no_profile"
    now, _ = ask(env, "PUT", f"{ADMIN}/flow/profiles", {"ids": ["3", "1"]}, code=200)
    assert [p["name"] for p in now["profiles"] if p["selected"]] == ["a", "c"] and now["state"] == "needs_action"
    ego.plan({"error": "not signed in to Google", "code": "not_signed_in"})
    now, _ = ask(env, "POST", f"{ADMIN}/flow/check", {"id": "1"}, code=200)
    assert now["profiles"][0]["status"] == "not_signed_in" and abs(now["profiles"][0]["checked_at"] - time.time()) < 30
    now, _ = ask(env, "POST", f"{ADMIN}/flow/check", {"id": "1"}, code=200)
    assert now["state"] == "running" and now["todo"][3]["done"] is True and now["profiles"][0]["message"] is None
    assert len(ego.calls("check")) == 2 and not ego.calls("make") and not any(c["clicks"] for c in ego.calls("check"))
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": False}, code=202)
    flow._service = None  # a restart
    assert service(env)["state"] == "off"
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": True}, code=202)
    assert until(lambda: (s := service(env))["state"] != "installing" and s)["state"] == "running" and ego.installs == 1


def test_a_failed_install_keeps_its_reason_and_can_be_tried_again(env, ego, monkeypatch):
    ego.installed, works = False, bridge.install

    def fails(tmp):
        raise RuntimeError("winget ended with 0x1: no network")
    monkeypatch.setattr(bridge, "install", fails)
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": True, "accept_third_party": True}, code=202)
    failed = until(lambda: (s := service(env))["state"] == "failed" and s)
    assert failed["error"] == {"code": "install_failed", "message": "winget ended with 0x1: no network"}
    ok(env.muse, "POST", IMAGE)
    assert post(env, IMAGE, {"model": "flow-image"})[0] == 200 and env.muse.requests  # not switched on
    monkeypatch.setattr(bridge, "install", works)
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": True, "accept_third_party": True}, code=202)
    assert until(lambda: (s := service(env))["state"] != "installing" and s)["state"] == "needs_action"


def test_the_steps_are_shown_and_off_wins(env, ego, monkeypatch):
    ego.installed, go = False, threading.Event()

    def slow(tmp):
        go.wait(20)
        ego.installed = True
    monkeypatch.setattr(bridge, "install", slow)
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": True, "accept_third_party": True}, code=202)
    now = service(env)
    assert (now["state"], now["step"], now["steps"]) == ("installing", 1, 2)
    assert ask(env, "POST", f"{ADMIN}/flow/check", {"id": "1"})[0] == 503
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": False}, code=202)
    go.set()
    until(lambda: flow.service().step is None)
    assert service(env)["state"] == "off" and not flow.on() and not ego.opened


def test_without_winget_the_owner_installs_it(env, ego, monkeypatch):
    ego.installed = False
    monkeypatch.setattr(bridge, "find_winget", lambda: None)
    assert "Tải ego lite" in service(env)["todo"][0]["help"]
    now, _ = ask(env, "POST", f"{ADMIN}/flow", {"enabled": True}, code=202)
    assert (now["state"], now["todo"][0]["done"], now["third_party"]["can_install"]) == ("needs_action", False, False)


def test_a_check_does_not_wait(env, on):
    on.hold()
    first, _ = behind(env)
    until(lambda: on.calls("make"))
    code, error, _ = ask(env, "POST", f"{ADMIN}/flow/check", {"id": "1"})
    assert (code, error["reason"]) == (409, "busy")
    on.hold(False)
    first.join(20)


def test_ego_lite_that_does_not_answer(env, on, monkeypatch):
    monkeypatch.setattr(bridge, "ego_profiles", lambda tmp: 1 / 0)
    now = service(env)
    assert (now["state"], now["error"]["code"]) == ("failed", "ego_no_answer")
    assert flows(env)["flow-image"]["reason"] == "bridge_down"


@pytest.mark.parametrize("method,path,body,code,reason", [
    ("POST", "/9router", {"enabled": True}, 404, "no_such_service"), ("POST", "/flow", {}, 422, "bad_request"),
    ("POST", "/flow", {"enabled": 1}, 422, "bad_request"),
    ("POST", "/flow", {"enabled": True, "url": "x"}, 422, "bad_request"),
    ("POST", "/flow", b"junk", 422, "bad_request"), ("PUT", "/flow/profiles", {"ids": ["9"]}, 422, "unknown_profile"),
    ("PUT", "/flow/profiles", {"ids": "1"}, 422, "bad_request"),
    ("POST", "/flow/check", {"id": "9"}, 422, "unknown_profile"),
    ("POST", "/flow/check", {"id": ["1"]}, 422, "unknown_profile"),
])
def test_refused_orders(env, on, method, path, body, code, reason):
    got, error, _ = ask(env, method, ADMIN + path, body)
    assert (got, error["reason"]) == (code, reason) and not on.installs


@pytest.mark.parametrize("method,path", [("GET", ""), ("POST", "/flow"), ("PUT", "/flow/profiles"),
                                         ("POST", "/flow/check")])
def test_the_paths_need_the_key(env, on, method, path):
    code, head, raw = call(env.port, method, ADMIN + path, {"enabled": False} if method != "GET" else None)
    assert (code, json.loads(raw)["error"]["reason"], head["cache-control"]) == (401, "bad_key", "no-store")
    assert flow.on()


# ---- findings of the security review ----

HALF = {"error": "Timed out | page: \udc4d tail", "code": "timeout", "pressed": True}  # cut in the middle of an emoji


def test_a_client_is_told_not_to_ask_again_by_itself(env, on, monkeypatch):
    for report, status, told in (
            (HALF, 504, "false"), ({"error": "m", "code": "error", "pressed": True}, 502, "false"),
            ({"error": "m", "code": "failed", "reply": "Something went wrong"}, 502, "false"),
            ({"error": "m", "code": "declined", "reply": "It violates"}, 400, "false"),
            ({"error": "m", "code": "error", "pressed": False}, 502, None)):
        on.plan(report)
        code, _, head = ask(env, "POST", IMAGE, {"model": "flow-image", "prompt": "p"})
        assert (code, head.get("x-should-retry")) == (status, told), report
    monkeypatch.setattr(flow.Flow, "_make", lambda *a: 1 / 0)
    code, error, head = ask(env, "POST", IMAGE, {"model": "flow-image", "prompt": "p"})
    assert (code, error["reason"], head.get("x-should-retry")) == (500, "error", "false")
    monkeypatch.setattr(flow, "MAX_WAITING", -1)
    code, error, head = ask(env, "POST", IMAGE, {"model": "flow-image", "prompt": "p"})
    assert (code, head.get("x-should-retry"), head["retry-after"]) == (429, None, "30")


def test_half_an_emoji_does_not_cost_the_next_images(env, on):
    on.plan(HALF)
    assert image(env, 504)["error"]["reason"] == "timeout"
    assert image(env, profile="b")["data"] and image(env)["data"]


def test_an_image_is_given_also_when_the_status_cannot_be_saved(env, on, monkeypatch):
    image(env)  # the list of the accounts is saved by now

    def full(self):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(flow.Flow, "_remember", full)
    assert image(env)["data"]


@pytest.mark.parametrize("fails", ["mkstemp", "replace"])
def test_a_result_that_cannot_be_saved_may_have_been_charged(env, on, isolated_hub, monkeypatch, fails):
    module = flow.tempfile if fails == "mkstemp" else flow.os
    real = getattr(module, fails)

    def full(*a, **k):
        if "media" in str(k.get("dir", "")) or a and "media" in str(a[0]):
            raise OSError(28, "No space left on device")
        return real(*a, **k)
    monkeypatch.setattr(module, fails, full)
    error = image(env, 502)["error"]
    assert error["reason"] == "error" and "may have been generated" in error["message"]
    assert error["details"] == {"profile": "a"} and not list((isolated_hub / "flow" / "media").glob("*"))


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("fresh,reply,code", [
    (0, "Here you are. 0 images left today.", "declined"), (1, "Here you are. 0 images left today.", "timeout"),
    (1, "This may violate our policies", "failed")])
def test_an_image_the_page_script_does_not_know_is_no_refusal(tmp_path, fresh, reply, code):
    """The page script itself, on a page that is only answers and a clock that only jumps."""
    page = """let now = 0; Date.now = () => now;
globalThis.setTimeout = (go, ms) => { now += ms; queueMicrotask(go); };
const answer = (f) => f.name === "flowScan" ? { chips: 0, ids: [], at: null, image: null, player: null, tiles: 0,
    tileText: "", thumbnail: false, fresh: FRESH }
  : String(f).includes("radiogroup") ? { idle: true, reply: REPLY, question: null, vi: false } : [];
const page = { goto() {}, click() {}, waitForSelector() {}, keyboard: { insertText() {} },
  evaluate: async (f) => answer(f) };
const profiles = async () => [{ id: "1" }], createTaskSpace = async () => ({ page: () => page });
"""
    script = bridge.build_script(page + bridge.SCRIPT, FRESH=fresh, REPLY=reply, PROFILE="1", TIMEOUT=240, SPACE="s",
                                 OUT=(tmp_path / "out").as_posix(), TEXT="p", FILES=[], RATIO="1:1", KIND="image")
    done = subprocess.run([shutil.which("node"), "--input-type=module"], input=script.encode(), capture_output=True,
                          timeout=60)
    assert json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["code"] == code, done.stderr


@pytest.mark.parametrize("reply", ["0 images left, generation failed", "This may violate our policies"])
def test_a_failed_image_is_never_called_not_made(env, on, reply):
    on.plan({"error": "m", "code": "failed", "reply": reply, "pressed": True, "approved": False})
    assert image(env, 502)["error"]["reason"] == "failed" and len(on.calls("make")) == 1


@pytest.mark.parametrize("form", [False, True])
def test_a_waiting_job_does_not_keep_its_files_in_memory(env, on, form):
    size = 20 << 20
    if form:
        body = (b'--b\r\nContent-Disposition: form-data; name="model"\r\n\r\nflow-image\r\n'
                b'--b\r\nContent-Disposition: form-data; name="image"; filename="a"\r\n\r\n'
                + PNG + b"x" * size + b"\r\n--b--\r\n")
        path, headers = "/v1/images/edits", {**AUTH, "Content-Type": "multipart/form-data; boundary=b"}
    else:
        body = json.dumps({"model": "flow-image", "prompt": "p",
                           "images": [url("image/png", PNG + b"x" * size)]}).encode()
        path, headers = IMAGE, AUTH
    on.hold()
    got = []
    thread = threading.Thread(target=lambda: got.append(call(env.port, "POST", path, body, headers, 40)[0]), daemon=True)
    tracemalloc.start()
    try:
        thread.start()
        until(lambda: flow.service().line.busy)
        until(lambda: tracemalloc.get_traced_memory()[0] < size // 4, 5)
        assert tracemalloc.get_traced_memory()[1] > size  # it was measured
    finally:
        tracemalloc.stop()
        on.hold(False)
    thread.join(30)
    assert got == [200]


def test_a_video_without_a_thread_leaves_the_line(env, on, isolated_hub, monkeypatch):
    real = threading.Thread.start

    def start(self):
        if getattr(getattr(self, "_target", None), "__name__", "") == "_film":
            raise RuntimeError("can't start new thread")
        real(self)
    monkeypatch.setattr(threading.Thread, "start", start)
    assert ask(env, "POST", VIDEO, {"model": "flow-video", "prompt": "p"})[0] == 500
    assert not flow.service().line.waiting and not left(isolated_hub)


@pytest.mark.skipif(os.name != "nt", reason="tasklist and taskkill are of Windows")
def test_a_tasklist_or_taskkill_that_hangs_holds_nothing_up(monkeypatch, tmp_path):
    limits, procs, popen = [], [], subprocess.Popen

    def hangs(cmd, **options):
        limits.append((cmd[0], options.get("timeout")))
        raise subprocess.TimeoutExpired(cmd, 10)
    monkeypatch.setattr(bridge.subprocess, "Popen", lambda *a, **k: procs.append(popen(*a, **k)) or procs[-1])
    monkeypatch.setattr(bridge.subprocess, "run", hangs)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            bridge.running()
        with pytest.raises(RuntimeError, match="no end after 1 s"):
            bridge._run([sys.executable, "-c", "import time; time.sleep(60)"], subprocess.DEVNULL, tmp_path / "log", 1)
        assert limits == [("tasklist", 10), ("taskkill", 10)] and procs[0].poll() is not None
    finally:
        for proc in procs:
            proc.kill()


def test_switching_on_opens_a_closed_ego_lite_the_first_time(env, ego, monkeypatch):
    real = threading.Thread.start

    def start(self):
        real(self)
        if getattr(getattr(self, "_target", None), "__name__", "") == "_begin":
            time.sleep(0.3)  # the new thread is the faster one
    monkeypatch.setattr(threading.Thread, "start", start)
    ego.open = False
    ask(env, "POST", f"{ADMIN}/flow", {"enabled": True}, code=202)
    until(lambda: not flow.service().step)
    assert ego.opened == 1


def test_a_failed_save_leaves_no_file_behind(isolated_hub):
    with pytest.raises(TypeError):
        core.save("x.json", {"name": object()})
    assert not list(isolated_hub.glob("*.tmp"))
    core.save("x.json", {"name": "ả \udc4d"})
    assert core.read("x.json") == {"name": "ả \udc4d"}


# ---- the driver ----

def test_winget_gets_a_fixed_command(monkeypatch, tmp_path):
    ran, there = [], []
    monkeypatch.setattr(bridge, "find_winget", lambda: "winget.exe")
    monkeypatch.setattr(bridge, "find_ego", lambda: there and "x")
    monkeypatch.setattr(bridge, "_run", lambda cmd, stdin, log, timeout: ran.append((cmd, timeout)) or (
        -1978335212, "\r  -\r  \\\r\nNo package found\r\n\r\n"))
    with pytest.raises(RuntimeError, match="0x8a150014: No package found"):
        bridge.install(tmp_path)
    assert ran[0][0][:8] == ["winget.exe", "install", "-e", "--id", "CitroLabs.EgoLite", "--scope", "user", "--silent"]
    assert ran[0][1] == 900
    there.append(1)
    bridge.install(tmp_path)  # "nothing to do" is no failure when ego lite is there


def test_a_program_that_hangs_is_ended_with_a_reason(tmp_path):
    with pytest.raises(RuntimeError, match="no end after 1 s"):
        bridge._run([sys.executable, "-c", "import time; time.sleep(60)"], subprocess.DEVNULL, tmp_path / "log", 1)


@pytest.mark.parametrize("reply,status", [
    ("You don\u2019t have enough credits to make this.", 402), ("Bạn không đủ tín dụng.", 402), ("0 images left", 402),
    ("10 images left", 502), ("Bạn còn 10 ảnh.", 502), ("You've reached your generation limit.", 402),
    ("Đã hết lượt tạo video.", 402), ("1,0 ảnh còn lại", 502), ("This may violate our policies.", 400),
    ("Xin lỗi, yêu cầu vi phạm chính sách.", 400), ("Đã xảy ra lỗi.", 502), ("I can't send emails.", 400),
    ("This costs 3 credits.", 502)])
def test_what_flow_says_becomes_a_status(reply, status):
    assert bridge.classify("declined", reply, "m") == (status, "m: " + reply)


SOURCE = """using System; using System.IO; using System.Diagnostics; using System.Threading;
class P { static void Main() { var me = Process.GetCurrentProcess();
  File.WriteAllText(me.MainModule.FileName + "." + me.Id + ".pid", ""); Thread.Sleep(60000); } }"""


@pytest.mark.skipif(os.name != "nt", reason="Windows jobs")
def test_ego_lite_does_not_end_with_the_hub(tmp_path):
    """A harmless program in the place of ego lite, started from inside a kill-on-close job as the app's is."""
    csc = Path(os.environ["SystemRoot"], r"Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    shell = subprocess.run(["tasklist", "/FI", "IMAGENAME eq explorer.exe", "/NH"], capture_output=True).stdout
    if not csc.is_file() or b"explorer.exe" not in shell.lower():
        pytest.skip("needs the C# compiler of Windows and a desktop")
    (tmp_path / "p.cs").write_text(SOURCE)
    for name in ("inside", "outside"):
        subprocess.run([str(csc), "/nologo", "/target:winexe", f"/out:{tmp_path / name}.exe", str(tmp_path / "p.cs")],
                       check=True, capture_output=True)

    def pid(name):
        return next((int(p.name.split(".")[-2]) for p in tmp_path.glob(f"{name}.exe.*.pid")), None)

    def alive(name):
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid(name)}", "/NH"], capture_output=True).stdout
        return f"{name}.exe".encode() in out
    code = (f"import sys, subprocess, time; sys.path.insert(0, {str(ROOT)!r}); from pathlib import Path\n"
            f"from services.flow import bridge; subprocess.Popen([{str(tmp_path / 'inside.exe')!r}])\n"
            f"bridge.open_outside(Path({str(tmp_path / 'outside.exe')!r})); time.sleep(60)")
    hub = subprocess.Popen([sys.executable, "-c", code], creationflags=0x4 | bridge.NO_WINDOW)  # suspended
    job = runner._job(hub)
    try:
        until(lambda: pid("inside") and pid("outside"), 30)
        assert alive("inside") and alive("outside")
        runner._kernel32().CloseHandle(job)  # as when the app ends
        job = None
        until(lambda: not alive("inside"))
        assert hub.wait(10) is not None and alive("outside")
    finally:
        if job:
            runner._kernel32().CloseHandle(job)
        if pid("outside"):
            subprocess.run(["taskkill", "/F", "/PID", str(pid("outside"))], capture_output=True)


def test_the_installer_ships_it():
    sys.path.insert(0, str(ROOT / "desktop"))
    import bundle
    assert "services" in bundle.APP and "MIT License" in (ROOT / "services/flow/LICENSE").read_text()
    assert "8eb5696" in bridge.__doc__
