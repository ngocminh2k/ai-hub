"""hub/fetch.py against a fake Hugging Face on 127.0.0.1: resume, redirects, token, hash, disk, file names."""
import hashlib, http.client, socket, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from hub import fetch

REPO, COMMIT, TOKEN = "org/model", "a" * 40, "hf_test_token"
CDN = "https://us.aws.cdn.hf.co"
BIG = bytes(range(256)) * 1200  # 300 KiB


class FakeHF:
    """huggingface.co and its CDN in one server, told apart by the Host header.

    files: path -> bytes. routes: (host, path) -> (status, headers, body) or a callable(headers) returning one.
    """

    def __init__(self):
        self.files, self.routes, self.log = {}, {}, []
        self.ignore_range, self.cut = False, None  # cut: close after this many bytes of one body
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                host = self.headers["Host"]
                fake.log.append((host, self.path, {k.lower(): v for k, v in self.headers.items()}))
                status, headers, body = fake.answer(host, self.path, self.headers)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if fake.cut is not None and status in (200, 206):
                    body, fake.cut = body[:fake.cut], None
                try:
                    self.wfile.write(body)
                except OSError:  # the client stopped reading: that is a test of its own
                    pass

            def log_message(self, *a):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def answer(self, host, path, headers):
        route = self.routes.get((host, path))
        if route:
            return route(headers) if callable(route) else route
        name = path.split(f"/resolve/{COMMIT}/", 1)[-1]
        if host == "huggingface.co" and f"/resolve/{COMMIT}/" in path and name in self.files:
            return 302, {"Location": f"{CDN}/blob/{name}"}, b""
        if host == "us.aws.cdn.hf.co" and path.startswith("/blob/"):
            return self.ranged(self.files[path[6:]], headers)
        return 404, {}, b"not found"

    def ranged(self, data, headers):
        wanted = headers.get("Range")
        if not wanted or self.ignore_range:
            return 200, {}, data
        start, end = wanted.removeprefix("bytes=").split("-")
        start, end = int(start), int(end) if end else len(data) - 1
        if start >= len(data):
            return 416, {}, b""
        body = data[start:end + 1]
        return 206, {"Content-Range": f"bytes {start}-{start + len(body) - 1}/{len(data)}"}, body

    def entry(self, path, data):
        """Publish one file and return what an order says about it."""
        self.files[path] = data
        return {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


@pytest.fixture
def hf_server(monkeypatch):
    """Every HTTPS connection of this test goes to the fake; the Host header still says where it was meant to go."""
    fake = FakeHF()
    port = fake.server.server_address[1]

    class Local(http.client.HTTPConnection):
        def __init__(self, host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kw):
            super().__init__("127.0.0.1", port, timeout=timeout)

        def set_tunnel(self, *a, **kw):  # a proxy of this PC must not matter
            pass
    monkeypatch.setattr(http.client, "HTTPSConnection", Local)
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def get(folder, files, **kw):
    fetch.download(REPO, COMMIT, files, folder, **kw)


def code_of(folder, files, **kw):
    with pytest.raises(fetch.FetchError) as e:
        get(folder, files, **kw)
    return e.value


def test_downloads_every_file_and_marks_it_checked(hf_server, tmp_path):
    files = [hf_server.entry("sub/a.gguf", BIG), hf_server.entry("b.gguf", b"second")]
    seen = []
    get(tmp_path, files, progress=lambda done, total: seen.append((done, total)))
    assert (tmp_path / "sub" / "a.gguf").read_bytes() == BIG
    assert (tmp_path / "b.gguf").read_bytes() == b"second"
    assert (tmp_path / "sub" / "a.gguf.verified").is_file() and (tmp_path / "b.gguf.verified").is_file()
    assert not list(tmp_path.rglob("*.part"))
    assert seen[-1] == (len(BIG) + 6, len(BIG) + 6)
    assert hf_server.log[0][:2] == ("huggingface.co", f"/{REPO}/resolve/{COMMIT}/sub/a.gguf")  # the pinned commit


def test_the_token_does_not_follow_a_redirect_to_the_cdn(hf_server, tmp_path):
    get(tmp_path, [hf_server.entry("a.gguf", BIG)], token=TOKEN)
    sent = {host: headers.get("authorization") for host, _, headers in hf_server.log}
    assert sent == {"huggingface.co": f"Bearer {TOKEN}", "us.aws.cdn.hf.co": None}


def test_a_relative_redirect_stays_on_huggingface(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", b"small file")
    hf_server.routes["huggingface.co", f"/{REPO}/resolve/{COMMIT}/a.gguf"] = 307, {"Location": "/cached/a"}, b""
    hf_server.routes["huggingface.co", "/cached/a"] = 200, {}, b"small file"
    get(tmp_path, [f], token=TOKEN)
    assert hf_server.log[-1][2]["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize("target", [
    "https://evil.example/x", "http://us.aws.cdn.hf.co/x", "https://huggingface.co.evil.example/x",
    "https://evilhf.co/x", "https://huggingface.co@evil.example/x", "https://evil.example\\@huggingface.co/x",
    "https://us.aws.cdn.hf.co:8443/x", "//evil.example/x", "file:///etc/passwd", ""])
def test_a_redirect_out_of_huggingface_stops_the_download(hf_server, tmp_path, target):
    f = hf_server.entry("a.gguf", BIG)
    hf_server.routes["huggingface.co", f"/{REPO}/resolve/{COMMIT}/a.gguf"] = 302, {"Location": target}, b""
    e = code_of(tmp_path, [f], token=TOKEN)
    assert e.code == "network"
    assert [host for host, _, _ in hf_server.log] == ["huggingface.co"]
    assert not (tmp_path / "a.gguf").exists() and TOKEN not in str(e)


def test_a_redirect_loop_ends(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    path = f"/{REPO}/resolve/{COMMIT}/a.gguf"
    hf_server.routes["huggingface.co", path] = 302, {"Location": path}, b""
    assert code_of(tmp_path, [f]).code == "network"
    assert len(hf_server.log) == 6  # the request and 5 redirects


def test_a_cut_connection_keeps_the_part_and_the_next_try_continues(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    hf_server.cut = 100_000
    assert code_of(tmp_path, [f]).code == "network"
    assert (tmp_path / "a.gguf.part").stat().st_size == 100_000
    del hf_server.log[:]
    get(tmp_path, [f])
    assert hf_server.log[-1][2]["range"] == "bytes=100000-"
    assert (tmp_path / "a.gguf").read_bytes() == BIG


def test_a_server_that_ignores_the_range_starts_the_file_again(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    (tmp_path / "a.gguf.part").write_bytes(b"x" * 1000)
    hf_server.ignore_range = True
    get(tmp_path, [f])
    assert (tmp_path / "a.gguf").read_bytes() == BIG


def test_files_already_checked_are_not_fetched_again(hf_server, tmp_path):
    files = [hf_server.entry("a.gguf", BIG), hf_server.entry("b.gguf", b"second")]
    get(tmp_path, files[:1])
    del hf_server.log[:]
    get(tmp_path, files)
    assert [path for host, path, _ in hf_server.log if host == "huggingface.co"] == [
        f"/{REPO}/resolve/{COMMIT}/b.gguf"]


def test_a_whole_file_without_the_mark_is_hashed_again_not_fetched(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    (tmp_path / "a.gguf").write_bytes(BIG)
    get(tmp_path, [f])
    assert not hf_server.log and (tmp_path / "a.gguf.verified").is_file()


@pytest.mark.parametrize("name", ["a.gguf", "a.gguf.part"])
def test_a_wrong_hash_deletes_the_file_and_names_it(hf_server, tmp_path, name):
    f = hf_server.entry("a.gguf", BIG)
    (tmp_path / name).write_bytes(b"\0" * len(BIG))
    e = code_of(tmp_path, [f])
    assert e.code == "hash_mismatch" and "a.gguf" in str(e)
    assert not list(tmp_path.iterdir())


def test_a_damaged_download_is_not_kept(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    hf_server.files["a.gguf"] = b"\0" * len(BIG)
    assert code_of(tmp_path, [f]).code == "hash_mismatch"
    assert not list(tmp_path.iterdir())


def test_more_bytes_than_announced_stops_the_download(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    hf_server.files["a.gguf"] = BIG * 2
    assert code_of(tmp_path, [f]).code == "hash_mismatch"
    assert not list(tmp_path.iterdir())


def test_a_part_longer_than_the_file_is_thrown_away(hf_server, tmp_path):
    f = hf_server.entry("a.gguf", BIG)
    (tmp_path / "a.gguf.part").write_bytes(b"x" * (len(BIG) + 1))
    get(tmp_path, [f])
    assert (tmp_path / "a.gguf").read_bytes() == BIG


def test_a_disk_without_10_gb_left_is_said_before_anything_is_fetched(hf_server, tmp_path, monkeypatch):
    f = hf_server.entry("a.gguf", BIG)
    monkeypatch.setattr(fetch, "_free", lambda folder: fetch.SPARE + len(BIG) - 3 * 2**20)
    e = code_of(tmp_path, [f])
    assert e.code == "disk_full" and "3 MB" in str(e)
    assert not hf_server.log


def test_a_disk_that_fills_during_the_download_keeps_what_is_there(hf_server, tmp_path, monkeypatch):
    f = hf_server.entry("a.gguf", BIG)
    free = [fetch.SPARE + len(BIG), 0]
    monkeypatch.setattr(fetch, "CHECK_EVERY", 100_000)
    monkeypatch.setattr(fetch, "BLOCK", 64 * 1024)
    monkeypatch.setattr(fetch, "_free", lambda folder: free.pop(0) if len(free) > 1 else free[0])
    assert code_of(tmp_path, [f]).code == "disk_full"
    part = (tmp_path / "a.gguf.part").stat().st_size
    assert 100_000 <= part < len(BIG)
    free[:] = [fetch.SPARE * 2]
    get(tmp_path, [f])
    assert hf_server.log[-1][2]["range"] == f"bytes={part}-"
    assert (tmp_path / "a.gguf").read_bytes() == BIG


@pytest.mark.parametrize("status,code", [(401, "gated"), (403, "gated"), (404, "gone"), (500, "network"),
                                         (429, "network")])
def test_what_hugging_face_refuses(hf_server, tmp_path, status, code):
    f = hf_server.entry("a.gguf", BIG)
    hf_server.routes["huggingface.co", f"/{REPO}/resolve/{COMMIT}/a.gguf"] = status, {}, b"no"
    assert code_of(tmp_path, [f]).code == code


def test_a_broken_token_never_shows_up_in_the_error(hf_server, tmp_path):
    e = code_of(tmp_path, [hf_server.entry("a.gguf", BIG)], token="hf_secret\r\nX-Evil: 1")
    assert "hf_secret" not in str(e) and e.__cause__ is None and e.__suppress_context__


@pytest.mark.parametrize("path", [
    "../a.gguf", "a/../../b.gguf", "/etc/a.gguf", "C:/a.gguf", "a\\b.gguf", "a:stream", "a\nb.gguf", "a\x00.gguf",
    "a//b.gguf", "a./b.gguf", "a.gguf ", "a.gguf.", "CON", "nul.gguf", "COM1.gguf", "Lpt9 .txt", "dir/aux/b.gguf",
    "a*.gguf", "a?.gguf", 'a".gguf', "a<b>.gguf", "a|b", ".aihub.json", "x.gguf.part", "x.gguf.verified",
    "x" * 201, "", None, 5])
def test_a_name_that_escapes_or_windows_cannot_hold_is_refused(hf_server, tmp_path, path):
    folder = tmp_path / "model"
    good = hf_server.entry("good.gguf", b"good")
    bad = {"path": path, "bytes": 1, "sha256": "0" * 64}
    assert code_of(folder, [good, bad]).code == "unsafe_file"
    assert not hf_server.log and not list(tmp_path.iterdir())  # nothing was written at all


@pytest.mark.parametrize("paths", [["A.gguf", "a.gguf"], ["Dir/a.gguf", "dir/b.gguf"], ["a", "a/b.gguf"]])
def test_names_that_differ_only_in_case_or_clash_with_a_folder_are_refused(paths):
    with pytest.raises(fetch.FetchError):
        fetch.check_paths(paths)


def test_ordinary_names_pass():
    fetch.check_paths(["Qwen3-8B-Q4_K_M.gguf", "BF16/x-00001-of-00002.gguf", "BF16/x-00002-of-00002.gguf",
                       "console.gguf", "com10.gguf", "a b/mô hình.gguf"])


@pytest.mark.parametrize("repo,commit", [("org/model/../x", COMMIT), ("org", COMMIT), ("org/..", COMMIT),
                                         (REPO, "main"), (REPO, "a" * 39 + "/")])
def test_a_repo_or_commit_that_is_not_one_is_refused(hf_server, tmp_path, repo, commit):
    with pytest.raises(fetch.FetchError):
        fetch.download(repo, commit, [hf_server.entry("a.gguf", b"x")], tmp_path)
    assert not hf_server.log
