"""desktop/bundle.py. The last test is the trial of task 1.2: a built package, set AI_HUB_BUNDLE to its folder, runs
from a read-only copy. Temp folders and free ports on 127.0.0.1, never the real hub."""
import contextlib, hashlib, json, os, queue, shutil, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bundle  # noqa: E402
from hub import pairing  # noqa: E402

WINDOWS = os.name == "nt"
PLATFORM = "windows" if WINDOWS else "macos"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    for name in (".gitignore", "hub/a.py", "hub/new.py", "hub/secret.env", "hub/__pycache__/a.pyc", "gateway/r.py",
                 "tools.json", "pair.ps1", "KE-HOACH.md", "tests/t.py", "openspec/s.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("*.env\n" if name == ".gitignore" else name)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    tracked = [".gitignore", "hub/a.py", "gateway/r.py", "tools.json", "pair.ps1", "KE-HOACH.md", "tests/t.py"]
    subprocess.run(["git", "-C", str(root), "add", *tracked], check=True)
    return root


def test_only_tracked_files_of_the_listed_folders(repo):
    """hub/new.py is not tracked: whatever lies around must not get into the installer."""
    assert bundle.app_files(repo) == ["gateway/r.py", "hub/a.py", "pair.ps1", "tools.json"]


def test_manifest_is_what_the_hub_accepts(repo, tmp_path):
    bundle.copy_app(tmp_path / "app", repo)
    names = [name for name, _ in pairing._listed(tmp_path / "app")]  # exits on a wrong hash or a foreign path
    assert sorted(names) == ["hub/a.py", "pair.ps1", "tools.json"]


def test_missing_dlls_are_named_not_taken_from_the_system(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "none"))
    (tmp_path / "vcruntime140.dll").write_bytes(b"x")
    (tmp_path / "bin").mkdir()
    assert bundle.copy_dlls(tmp_path, tmp_path / "bin") == ["msvcp140.dll", "vcruntime140_1.dll"]
    assert [p.name for p in (tmp_path / "bin").iterdir()] == ["vcruntime140.dll"]
    assert "System32" in capsys.readouterr().out


def test_dlls_come_from_the_newest_redistributable_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("ProgramFiles", raising=False)
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    for version in ("14.9.1", "14.44.35112", "v143"):
        folder = tmp_path / "Microsoft Visual Studio/2022/BuildTools/VC/Redist/MSVC" / version / "x64/Microsoft.VC143.CRT"
        folder.mkdir(parents=True)
        for name in bundle.DLLS:
            (folder / name).write_text(version)
    (tmp_path / "bin").mkdir()
    assert bundle.copy_dlls(tmp_path, tmp_path / "bin") == []
    assert {p.name: p.read_text() for p in (tmp_path / "bin").iterdir()} == dict.fromkeys(bundle.DLLS, "14.44.35112")


# ---- the trial ----

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def hashes(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in folder.rglob("*")}


@contextlib.contextmanager
def read_only(folder):
    if WINDOWS:
        sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, check=True).stdout
        who = "*" + sid.decode(errors="replace").strip().rsplit(",", 1)[1].strip('"')
        # write, append, attributes and delete; not the generic W, which would also deny reading
        subprocess.run(["icacls", str(folder), "/deny", f"{who}:(OI)(CI)(WD,AD,WEA,WA,DE,DC)"], check=True,
                       capture_output=True)
    else:
        for p in [folder, *folder.rglob("*")]:
            if not p.is_symlink():
                p.chmod(p.stat().st_mode & ~0o222)
    try:
        with pytest.raises(OSError):
            (folder / "probe").write_bytes(b"x")
        yield
    finally:
        if WINDOWS:
            subprocess.run(["icacls", str(folder), "/remove:d", who], check=True, capture_output=True)
        else:
            for p in [folder, *folder.rglob("*")]:
                if not p.is_symlink():
                    p.chmod(p.stat().st_mode | 0o200)


def environment(tmp_path, bin_dir):
    """Built from the allow-list of design section 2; the user's folders are temp ones."""
    home = tmp_path / "home"
    home.mkdir()
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "TMPDIR", "LANG") if k in os.environ}
    if WINDOWS:
        env["PATH"] = os.pathsep.join([os.path.join(os.environ["SystemRoot"], "System32"), os.environ["SystemRoot"]])
    else:
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    env |= {"HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home),
            "AI_HUB_DIR": str(tmp_path / "state"), "AI_HUB_BIN": str(bin_dir), "AI_HUB_LAN": "0"}
    return env


class Child:
    """A process of the app: ready at its "@aihub" frame, stopped with a line on stdin."""

    def __init__(self, args, env, cwd):
        self.log, self.lines = [], queue.Queue()
        self.p = subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.log.append(line.decode("utf-8", "replace"))
            self.lines.put(self.log[-1])
        self.lines.put(None)

    def ready(self, seconds=30):
        end = time.monotonic() + seconds
        with contextlib.suppress(queue.Empty):
            while line := self.lines.get(timeout=max(0, end - time.monotonic())):
                if line.startswith("@aihub ") and json.loads(line[7:])["state"] == "ready":
                    return
        pytest.fail("not ready:\n" + "".join(self.log))

    def stop(self):
        with contextlib.suppress(OSError):
            self.p.stdin.write(b'{"v":1,"cmd":"stop"}\n')
            self.p.stdin.close()
        try:
            self.p.wait(15)
        finally:
            self.p.kill()


@pytest.mark.skipif(not os.environ.get("AI_HUB_BUNDLE"), reason="AI_HUB_BUNDLE: a folder made by desktop/bundle.py")
def test_runs_from_a_read_only_folder_with_spaces_and_accents(tmp_path):
    copy = tmp_path / "Thử nghiệm AI Hub"
    shutil.copytree(os.environ["AI_HUB_BUNDLE"], copy, symlinks=True)
    bin_dir, python, app = bundle.layout(copy, PLATFORM)
    python = str(python / ("python.exe" if WINDOWS else "bin/python3"))
    before = hashes(copy)
    env = environment(tmp_path, bin_dir)
    state, port, api = tmp_path / "state", free_port(), free_port()
    children, nats = [], None
    with read_only(copy):
        try:
            data = json.dumps({"models_dir": str(tmp_path / "models"), "port": port}).encode() + b"\n"
            init = subprocess.run([python, "-B", "-s", "-m", "hub", "app", "init"], input=data, env=env, cwd=app,
                                  capture_output=True, timeout=60)
            assert init.stdout.strip() == b'{"ok": true}', init.stdout + init.stderr
            # the config says 0.0.0.0: here only this machine
            nats = subprocess.Popen([str(bin_dir / ("nats-server.exe" if WINDOWS else "nats-server")), "-c",
                                     str(state / "nats.conf"), "-a", "127.0.0.1", "-p", str(port)], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(100):
                with contextlib.suppress(OSError):
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    break
                time.sleep(0.05)
            assert nats.poll() is None, "nats-server did not start"
            # nothing of this machine's own services or keys is reached
            router_env = env | {"AI_GATEWAY_HOST": "127.0.0.1", "AI_GATEWAY_PORT": str(api),
                                "AI_ROUTER_KEY_FILE": str(state / "router-key.txt"),
                                "AI_ROUTER_MUSE_ENV": str(tmp_path / "none.env"),
                                "AI_ROUTER_9ROUTER_URL": f"http://127.0.0.1:{free_port()}",
                                "AI_ROUTER_MUSE_URL": f"http://127.0.0.1:{free_port()}"}
            # the registry announces on mDNS 5353: only where that can be switched off, or on a CI machine
            registry = "AI_HUB_LAN" in (app / "hub" / "registry.py").read_text(encoding="utf-8") or "CI" in os.environ
            if not registry:
                print("registry NOT run: this code has no AI_HUB_LAN switch for mDNS")
            starts = [(["-m", "hub.registry"], env)] if registry else []
            starts += [([str(app / "gateway" / "router.py")], router_env), (["-m", "hub.worker"], env)]
            for args, its_env in starts:
                children.append(Child([python, "-B", "-s", *args, "--app"], its_env, app))
                children[-1].ready()
            key = (state / "router-key.txt").read_text(encoding="utf-8").strip()
            request = urllib.request.Request(f"http://127.0.0.1:{api}/v1/models",
                                             headers={"Authorization": f"Bearer {key}"})
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=30) as response:
                body = json.load(response)
            assert response.status == 200 and isinstance(body["data"], list), body
            print("GET /v1/models ->", json.dumps(body)[:600])
            for child in reversed(children):
                child.stop()
                assert child.p.returncode == 0, "".join(child.log)
        finally:
            for child in children:
                child.p.kill()
                child.p.wait()
            if nats:
                nats.kill()
                nats.wait()
        after = hashes(copy)
    assert after == before, sorted(set(after) ^ set(before)) + [n for n in before if after.get(n) != before[n]]
    print(f"{len(before)} files and folders: no new or changed one")
