"""setup.bat and setup.command: download what release.json names, check it, only then open it.

Everything runs on copies in a temp folder, against a server on 127.0.0.1 and a harmless fake installer.
"""
import functools
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
WINDOWS = sys.platform == "win32"
ODD = "Thư mục (bản mới) & thử!"


def find_bash():
    if not WINDOWS:
        return "/bin/bash"
    # Git Bash, not the WSL bash that System32 puts on PATH.
    git = shutil.which("git")
    found = [p / "bin" / "bash.exe" for p in Path(git).parents[:3]] if git else []
    return next((str(p) for p in found if p.is_file()), None)


BASH = find_bash()
SCRIPTS = [pytest.param("bat", marks=pytest.mark.skipif(not WINDOWS, reason="needs cmd.exe")),
           pytest.param("command", marks=pytest.mark.skipif(not BASH, reason="needs bash"))]

# Stand-ins for the macOS tools on other systems; on darwin only `open` is faked.
FAKE_OSASCRIPT = """#!/bin/bash
set -o pipefail
exec "$FAKE_PYTHON" -X utf8 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["macos"]
[sys.argv[2]] or "")' "${@: -2:1}" "${@: -1}" | tr -d '\\r'
"""
FAKE_SHASUM = "#!/bin/bash\nexec sha256sum\n"
FAKE_OPEN = '#!/bin/bash\ncp "$1" "$MARK"\n'


@pytest.fixture
def server(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(web))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield web, f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


class Setup:
    def __init__(self, tmp_path, kind, web, base, folder="repo"):
        self.kind, self.base = kind, base
        self.repo = tmp_path / folder
        self.temp = tmp_path / "temp"
        self.mark = tmp_path / "mark"
        self.repo.mkdir()
        self.temp.mkdir()
        shutil.copy(ROOT / f"setup.{kind}", self.repo)
        name = "fake-setup.cmd" if kind == "bat" else "fake.dmg"
        self.installer = b'@echo off\r\n> "%MARK%" echo ran\r\n' if kind == "bat" else b"fake disk image\n"
        (web / name).write_bytes(self.installer)
        self.url = f"{base}/{name}"
        self.sha = hashlib.sha256(self.installer).hexdigest()
        self.env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        self.env.update(TEMP=str(self.temp), TMP=str(self.temp), TMPDIR=self.temp.as_posix(), MARK=str(self.mark))
        if kind == "command":
            fakes = tmp_path / "fakebin"
            fakes.mkdir()
            tools = {"open": FAKE_OPEN}
            if sys.platform != "darwin":
                tools.update(osascript=FAKE_OSASCRIPT, shasum=FAKE_SHASUM)
            for tool, text in tools.items():
                (fakes / tool).write_bytes(text.encode())
                (fakes / tool).chmod(0o755)
            self.env.update(PATH=f"{fakes}{os.pathsep}{self.env['PATH']}", FAKE_PYTHON=Path(sys.executable).as_posix())

    def run(self, url=None, sha=None, release=True):
        if release:
            entry = {"url": url, "sha256": sha}
            text = json.dumps({"version": "1.2.3", "windows": entry, "macos": entry})
            (self.repo / "release.json").write_text(text, encoding="utf-8")
        script = self.repo / f"setup.{self.kind}"
        # The .bat line is the one Explorer uses for a double click.
        command = f'cmd /c ""{script}" "' if self.kind == "bat" else [BASH, script.as_posix()]
        # With no input, `pause` returns at once and `read` is not reached.
        return subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=120)

    def opened(self):
        return self.mark.exists()

    def refused(self, done, message):
        assert done.returncode == 1, done.stdout + done.stderr
        assert message in done.stdout, done.stdout + done.stderr
        assert "Chưa chạy gì" in done.stdout
        time.sleep(0.5)
        assert not self.opened()
        assert not [p for p in self.temp.rglob("*") if p.name.startswith(("fake", "AI-Hub", "ai-hub"))]


@pytest.mark.parametrize("kind", SCRIPTS)
@pytest.mark.parametrize("folder", ["repo", ODD])
def test_good_hash_opens_the_installer(tmp_path, server, kind, folder):
    setup = Setup(tmp_path, kind, *server, folder=folder)
    done = setup.run(setup.url, setup.sha.upper())
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Đã mở bộ cài" in done.stdout
    deadline = time.monotonic() + 30
    while not setup.opened() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert setup.opened()


@pytest.mark.parametrize("kind", SCRIPTS)
def test_wrong_hash_runs_nothing_and_deletes_the_download(tmp_path, server, kind):
    setup = Setup(tmp_path, kind, *server)
    setup.refused(setup.run(setup.url, "0" * 64), "Sai mã SHA-256")


@pytest.mark.parametrize("kind", SCRIPTS)
def test_the_shipped_release_json_has_no_release_yet(tmp_path, server, kind):
    setup = Setup(tmp_path, kind, *server)
    shutil.copy(ROOT / "release.json", setup.repo)
    setup.refused(setup.run(release=False), "Chưa có bản phát hành")


@pytest.mark.parametrize("kind", SCRIPTS)
def test_missing_release_json(tmp_path, server, kind):
    setup = Setup(tmp_path, kind, *server)
    setup.refused(setup.run(release=False), "Không đọc được release.json")


@pytest.mark.parametrize("kind", SCRIPTS)
def test_missing_file_on_the_server(tmp_path, server, kind):
    setup = Setup(tmp_path, kind, *server)
    setup.refused(setup.run(setup.url + ".gone", setup.sha), "Không tải được")


@pytest.mark.parametrize("kind", SCRIPTS)
def test_dead_server(tmp_path, server, kind):
    setup = Setup(tmp_path, kind, *server)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    setup.refused(setup.run(f"http://127.0.0.1:{port}/fake", setup.sha), "Không tải được")


@pytest.mark.parametrize("kind", SCRIPTS)
@pytest.mark.parametrize("url", ["http://example.invalid/x", "http://127.0.0.1:80@example.invalid/x", "file:///x"])
def test_only_https_is_downloaded(tmp_path, server, kind, url):
    setup = Setup(tmp_path, kind, *server)
    setup.refused(setup.run(url, setup.sha), "không phải https")


def test_line_endings_survive_a_zip_download(tmp_path):
    """GitHub's ZIP is `git archive`: do the same in a throwaway repository, from LF-only sources."""
    for name in (".gitattributes", "setup.bat", "setup.command"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))

    def git(*args):
        return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              cwd=tmp_path, capture_output=True, check=True).stdout

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "t")
    git("archive", "-o", "repo.zip", "HEAD")
    with zipfile.ZipFile(tmp_path / "repo.zip") as archive:
        bat, command = archive.read("setup.bat"), archive.read("setup.command")
    assert bat.count(b"\r\n") == bat.count(b"\n") > 0 and not bat.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in command
