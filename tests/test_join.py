"""one-command-join, Python side: the invite line and what it serves, pair's new rules, new-token, check, auto."""
import asyncio, hashlib, io, json, os, re, socket, subprocess, sys, time, uuid
import zipfile

import pytest

from fakes import FakeUpstream, call, free_port
from tlshub import TOKEN, fake_repo, make_hub, nats_server
from test_pairing import CODE, Tap, cert, files_in, invited, new_machine, pair, refused  # noqa: F401
from hub import cli, core, pairing, worker
from hub.registry import Registry

KEY = "router-key-do-not-leak"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = fake_repo(tmp_path / "repo")
    monkeypatch.setattr(pairing, "ROOT", root)
    return root


@pytest.fixture
def hub_machine(isolated_hub, monkeypatch, cert):
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE", "AI_ROUTER_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    (isolated_hub / "token.txt").write_text(TOKEN)
    (isolated_hub / "hub-key.pem").write_text("key")
    (isolated_hub / "hub-cert.pem").write_text(cert)
    return isolated_hub


def during_invite(monkeypatch, act):
    """Run act(port) while the real `invite` command has its port open, then let it end."""
    real = pairing.wait_invite

    def wait(srv):
        try:
            act(srv.server_address[1], srv.invite)
        finally:
            srv.invite.end = srv.invite.end or "cancelled"
        return real(srv)
    monkeypatch.setattr(pairing, "wait_invite", wait)


# ---- the package ----

def test_bundle_holds_only_tracked_code_with_the_real_times(repo):
    os.utime(repo / "hub" / "a.py", (1_600_000_000, 1_600_000_000))
    z = zipfile.ZipFile(io.BytesIO(pairing.bundle()))
    assert sorted(z.namelist()) == ["adapters/x.py", "hub/a.py", "pair.ps1", "requirements.txt"]
    info = z.getinfo("hub/a.py")
    assert info.compress_type == zipfile.ZIP_DEFLATED
    assert info.date_time[:5] == time.localtime(1_600_000_000)[:5]
    (repo / "hub" / "a.py").write_text("changed, not committed\n")
    assert zipfile.ZipFile(io.BytesIO(pairing.bundle())).read("hub/a.py").startswith(b"changed")


def test_bundle_says_why_it_cannot_pack(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="not a git folder"):
        pairing.bundle(tmp_path)

    def gone(*a, **kw):
        raise FileNotFoundError
    monkeypatch.setattr(pairing.subprocess, "run", gone)
    with pytest.raises(SystemExit, match="git is not installed"):
        pairing.bundle(tmp_path)


def test_bundle_has_the_pinned_tools_list(tmp_path):
    root = fake_repo(tmp_path / "repo")
    (root / "tools.json").write_text("{}")
    subprocess.run(["git", "-C", str(root), "add", "tools.json"], check=True, capture_output=True)
    assert "tools.json" in zipfile.ZipFile(io.BytesIO(pairing.bundle(root))).namelist()


def installed(tmp_path, listed=("hub/a.py", "adapters/x.py")):
    """An installed copy: no git, a bundle-manifest.json, and files that are not the package's lying around."""
    root = tmp_path / "app"
    for name in ("hub/a.py", "adapters/x.py", "adapters/rieng.py", "hub/ghi-chu.env", "hub/khoa.pem", "secret.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(f"{name}\n".encode())
    manifest = {name: hashlib.sha256(f"{name}\n".encode()).hexdigest() for name in listed}
    (root / "bundle-manifest.json").write_text(json.dumps(manifest))
    return root


def test_without_git_the_bundle_holds_exactly_what_the_manifest_lists(tmp_path, monkeypatch):
    monkeypatch.setattr(pairing.subprocess, "run", lambda *a, **kw: pytest.fail("ran git"))
    os.utime(installed(tmp_path) / "hub" / "a.py", (1_600_000_000, 1_600_000_000))
    z = zipfile.ZipFile(io.BytesIO(pairing.bundle(tmp_path / "app")))
    assert sorted(z.namelist()) == ["adapters/x.py", "hub/a.py"]
    assert z.read("hub/a.py") == b"hub/a.py\n"
    info = z.getinfo("hub/a.py")
    assert info.compress_type == zipfile.ZIP_DEFLATED and info.date_time[:5] == time.localtime(1_600_000_000)[:5]


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_a_file_that_is_not_as_listed_stops_the_bundle_and_is_named(tmp_path, damage):
    root = installed(tmp_path)
    if damage == "changed":
        (root / "hub" / "a.py").write_text("changed\n")
    else:
        (root / "hub" / "a.py").unlink()
    with pytest.raises(SystemExit, match="hub/a.py"):
        pairing.bundle(root)


@pytest.mark.parametrize("name", ["secret.txt", "hub/../secret.txt", "../secret.txt", "hub\\a.py", "C:/x", ""])
def test_the_manifest_cannot_add_files_from_elsewhere(tmp_path, name):
    root = installed(tmp_path)
    (root / "bundle-manifest.json").write_text(json.dumps({name: "0" * 64}))
    with pytest.raises(SystemExit, match="not part of the package"):
        pairing.bundle(root)


def test_a_broken_manifest_stops_the_bundle(tmp_path):
    root = installed(tmp_path)
    (root / "bundle-manifest.json").write_text("[1]")
    with pytest.raises(SystemExit, match="bundle-manifest.json"):
        pairing.bundle(root)


# ---- uv for the new machine ----

def test_the_hub_serves_uv_and_the_script_carries_its_hash(tmp_path, monkeypatch):
    root = fake_repo(tmp_path / "repo", join="__ZIP_SHA256__ __UV_SHA256__")
    monkeypatch.setattr(pairing, "ROOT", root)
    (tmp_path / "uv.exe").write_bytes(b"uv program")
    monkeypatch.setattr(pairing, "uv_exe", lambda: tmp_path / "uv.exe")
    files, sha = pairing.join_files()
    assert files["/uv.exe"] == b"uv program"
    assert files["/join.ps1"].decode().split()[1] == hashlib.sha256(b"uv program").hexdigest().upper()
    assert hashlib.sha256(files["/join.ps1"]).hexdigest().upper() == sha


def test_uv_comes_from_the_pinned_tools(monkeypatch, tmp_path):
    from hub import tools
    asked = []
    monkeypatch.setattr(tools, "ensure", lambda name, platform: asked.append((name, platform)) or tmp_path)
    assert pairing.uv_exe() == tmp_path / "uv.exe" and asked == [("uv", "windows")]

    def broken(name, platform):
        raise tools.ToolError("network", name)
    monkeypatch.setattr(tools, "ensure", broken)
    with pytest.raises(SystemExit, match="uv: network"):
        pairing.uv_exe()


# ---- a rejected request ----

def raw_post(port, length, body):
    """A POST whose body is still on its way when the headers arrive -> everything received."""
    with socket.create_connection(("127.0.0.1", port)) as s:
        s.settimeout(10)
        s.sendall(f"POST /pair/start HTTP/1.1\r\nContent-Length: {length}\r\n\r\n".encode())
        time.sleep(0.2)
        s.sendall(body)
        time.sleep(0.2)
        got = b""
        while data := s.recv(65536):
            got += data
    return got


def test_a_rejected_request_with_a_body_still_gets_its_answer(cert):
    """Closing with unread data resets the connection on Windows, and the answer is lost."""
    with invited(cert) as (port, inv, result):
        for _ in range(3):
            got = raw_post(port, 60000, b"x" * 60000)
            assert got.startswith(b"HTTP/1.0 400") and got.endswith(b'{"error": "bad request"}'), got
        assert inv.started == 0


@pytest.mark.parametrize("sends", ["nothing", "a byte at a time"])
def test_a_rejected_client_cannot_hold_a_thread(cert, monkeypatch, sends):
    monkeypatch.setattr(pairing._Handler, "timeout", 0.5)
    with invited(cert) as (port, inv, result):
        t = time.monotonic()
        with socket.create_connection(("127.0.0.1", port)) as s:
            s.settimeout(0.1)
            s.sendall(b"POST /pair/start HTTP/1.1\r\nContent-Length: 1000000000\r\n\r\n")
            while time.monotonic() - t < 5:
                try:
                    if sends != "nothing":
                        s.send(b"x")
                    if not s.recv(65536):
                        break
                except TimeoutError:
                    pass
                except OSError:
                    break
        assert time.monotonic() - t < 3


def test_a_big_download_is_sent_in_pieces(cert, monkeypatch):
    """One send of 40 MB would have to finish within the socket timeout."""
    data = os.urandom(300_000)
    sizes, real = [], pairing._Handler.setup

    def setup(self):
        real(self)
        write = self.wfile.write
        self.wfile.write = lambda b: sizes.append(len(b)) or write(b)
    monkeypatch.setattr(pairing._Handler, "setup", setup)
    with invited(cert, files={"/uv.exe": data}) as (port, inv, result):
        assert call(port, "GET", "/uv.exe")[2] == data
    assert max(sizes) <= 1 << 16


# ---- served only while the code is alive ----

def test_downloads_are_not_tries_and_everything_else_is_404(cert):
    with invited(cert, files={"/join.ps1": b"abc"}) as (port, inv, result):
        for _ in range(3):
            status, headers, body = call(port, "GET", "/join.ps1")
            assert (status, body) == (200, b"abc")
        assert headers["content-type"] == "application/octet-stream" and headers["content-length"] == "3"
        for path in ("/", "/join.ps1/", "/..%2fjoin.ps1", "/ai-hub.zip", "/pair/start"):
            assert call(port, "GET", path)[0] == 404
        assert inv.started == 0
    # invited() has checked that the port is closed once the code is over


def test_join_line_is_exactly_what_the_reviewer_tested():
    line = pairing.join_line("192.168.1.30", 8132, "01234567", "AB12")
    assert line == (
        'powershell -NoProfile -ExecutionPolicy Bypass -Command "ri Env:PSModulePath; '
        "[Net.WebRequest]::DefaultWebProxy=New-Object Net.WebProxy; try { sv b (New-Object Net.WebClient)"
        ".DownloadData('http://192.168.1.30:8132/join.ps1') } catch { 'no answer from the hub: is invite.ps1 "
        "still open there?'; exit 1 }; if ((Get-FileHash -InputStream ([IO.MemoryStream][byte[]](gv b -v))).Hash "
        "-eq 'AB12') { & ([scriptblock]::Create([Text.Encoding]::UTF8.GetString((gv b -v)))) "
        "-Hub 192.168.1.30 -Code 01234567 } else { 'wrong file from the hub: nothing was run'; exit 1 }\"")
    assert "$" not in line and "%" not in line
    assert pairing.join_line("h", 9000, "01234567", "AB").count(' -Hub h -Code 01234567 -Port 9000 } else {') == 1


def printed_line(out):
    return next(s for s in out.splitlines() if s.startswith("powershell "))


@pytest.mark.skipif(os.name != "nt", reason="the line is for Windows")
def test_invite_prints_a_line_that_runs_in_cmd_and_powershell(hub_machine, repo, monkeypatch, capsys, tmp_path):
    got, port = {}, free_port()
    monkeypatch.setattr(pairing.secrets, "randbelow", lambda n: 1234567)  # a leading zero must survive

    def act(_, inv):
        out = capsys.readouterr().out
        got["out"], line = out, printed_line(out)
        served = call(port, "GET", "/join.ps1")[2]
        package = call(port, "GET", "/ai-hub.zip")[2]
        got["served"], got["package"] = served, package
        for name, args in (("cmd", line), ("ps", ["powershell", "-NoProfile", "-Command", line])):
            env = {**os.environ, "JOIN_OUT": str(tmp_path / name)}
            r = subprocess.run(args, shell=name == "cmd", env=env, capture_output=True, text=True, timeout=60)
            assert (tmp_path / name).is_file(), r.stdout + r.stderr
            got[name] = (tmp_path / name).read_text().strip()
        inv.files["/join.ps1"] = served + b"\n# swapped on the way"
        env = {**os.environ, "JOIN_OUT": str(tmp_path / "swapped")}
        got["swapped"] = subprocess.run(line, shell=True, env=env, capture_output=True, text=True, timeout=60).stdout

    during_invite(monkeypatch, act)
    pairing.invite(host="127.0.0.1", port=port)
    zip_sha = hashlib.sha256(got["package"]).hexdigest().upper()
    assert got["cmd"] == got["ps"] == f"127.0.0.1|01234567|{port}|{zip_sha}"
    assert not got["served"].startswith(b"\xef\xbb\xbf") and b"__ZIP_SHA256__" not in got["served"]
    assert hashlib.sha256(got["served"]).hexdigest().upper() in printed_line(got["out"])
    assert "wrong file from the hub: nothing was run" in got["swapped"] and not (tmp_path / "swapped").exists()
    lines = got["out"].splitlines()
    at = lines.index(printed_line(got["out"]))
    assert lines[at - 2].startswith("On the new machine, paste this line into Command Prompt or PowerShell (valid until ")
    assert lines[at - 1] == lines[at + 1] == ""
    assert lines[at + 2] == "Until then it is as good as a password: send it only to yourself."
    assert "0123-4567" in lines[at + 3] and ".\\pair.ps1" in lines[at + 3]
    assert "router key" not in got["out"] and TOKEN not in got["out"]


@pytest.mark.skipif(os.name != "nt", reason="the line is for Windows")
@pytest.mark.parametrize("hash_cmdlet", ["Get-FileHash", "Get-NoSuchHash"])  # the second: the check cannot run
def test_line_runs_nothing_it_could_not_check(cert, tmp_path, hash_cmdlet):
    payload = b"param($Hub, [string]$Code, [int]$Port)\nSet-Content -Path $env:JOIN_OUT -Value ran\nexit 7\n"
    with invited(cert, files={"/join.ps1": payload}) as (port, inv, result):
        line = pairing.join_line("127.0.0.1", port, CODE, hashlib.sha256(payload).hexdigest().upper())
        r = subprocess.run(line.replace("Get-FileHash", hash_cmdlet), shell=True, capture_output=True, timeout=60,
                           env={**os.environ, "JOIN_OUT": str(tmp_path / "ran")})
    if hash_cmdlet == "Get-FileHash":
        assert r.returncode == 7 and (tmp_path / "ran").is_file(), r.stderr  # the script's exit code arrives
    else:
        assert r.returncode != 0 and not (tmp_path / "ran").exists(), r.stdout


@pytest.mark.parametrize("template", ["no placeholder", "__ZIP_SHA256__ __ZIP_SHA256__", None])
def test_invite_needs_exactly_one_placeholder(hub_machine, repo, capsys, template):
    if template is None:
        (repo / "join.ps1").unlink()
    else:
        (repo / "join.ps1").write_text(template)
    with pytest.raises(SystemExit, match="join.ps1"):
        pairing.invite(host="127.0.0.1", port=free_port())
    assert "powershell" not in capsys.readouterr().out


# ---- the router key and who paired ----

@pytest.mark.parametrize("content", [None, "  \n"])
def test_give_api_key_without_a_key_makes_no_code(hub_machine, repo, capsys, content):
    if content is not None:
        (hub_machine / "router-key.txt").write_text(content)
    with pytest.raises(SystemExit, match="router key"):
        pairing.invite(host="127.0.0.1", port=free_port(), give_api_key=True)
    assert not capsys.readouterr().out


@pytest.mark.parametrize("give", [False, True])
def test_router_key_is_handed_over_only_when_asked_and_the_peer_is_named(hub_machine, repo, monkeypatch, capsys,
                                                                         tmp_path, give):
    key_file = tmp_path / "rk.txt"
    key_file.write_text(KEY + "\n", encoding="utf-8-sig")
    monkeypatch.setenv("AI_ROUTER_KEY_FILE", str(key_file))
    new = tmp_path / "new-machine"
    seen = bytearray()

    def act(port, inv):
        with Tap(port) as tap:
            monkeypatch.setattr(core, "hub_dir", lambda: new)
            code = re.search(r"-Code (\d{8}) ", capsys.readouterr().out)[1]
            pairing.pair("127.0.0.1", tap.port, code=code, ask=lambda p: pytest.fail("asked"))
            monkeypatch.setattr(core, "hub_dir", lambda: hub_machine)
        seen.extend(tap.seen)
    during_invite(monkeypatch, act)
    pairing.invite(host="127.0.0.1", port=free_port(), give_api_key=give)
    out = capsys.readouterr().out
    assert KEY.encode() not in seen and KEY not in out and TOKEN not in out
    assert ((new / "router-key.txt").read_text() == KEY) if give else not (new / "router-key.txt").exists()
    assert ("router key was saved" in out) == give
    assert "paired with the hub at 127.0.0.1" in out and "run-worker" not in out
    assert ("paired with 127.0.0.1. Not your machine? Change the token: "
            "python -m hub host-setup --new-token") in out


def test_invite_says_when_the_line_hands_over_the_key(hub_machine, repo, monkeypatch, capsys):
    (hub_machine / "router-key.txt").write_text(KEY)
    during_invite(monkeypatch, lambda port, inv: None)
    pairing.invite(host="127.0.0.1", port=free_port(), give_api_key=True)
    out = capsys.readouterr().out
    assert "This line also hands over the router key." in out and KEY not in out


# ---- pair ----

def other_cert(directory):
    directory.mkdir()
    (directory / "nats.conf").write_text("port: 1\n")
    pairing.host_setup(directory / "nats.conf", directory, nats_port=1)
    return (directory / "hub-cert.pem").read_bytes()


def no_one(prompt):
    raise EOFError


@pytest.mark.parametrize("answer", [lambda p: "n", lambda p: "", no_one])
def test_machine_of_another_hub_is_asked_and_the_default_is_no(new_machine, cert, tmp_path, answer):
    (new_machine / "token.txt").write_text("another-token")
    (new_machine / "hub-cert.pem").write_bytes(other_cert(tmp_path / "other"))
    before, asked = files_in(new_machine), []
    with invited(cert) as (port, inv, result):
        assert "nothing changed" in refused(port, ask=lambda p: asked.append(p) or answer(p))
    assert asked == ["This machine belongs to another hub. Move it to this one? [y/N] "]
    assert files_in(new_machine) == before


@pytest.mark.parametrize("same", ["token, no certificate", "token, other certificate", "certificate, other token"])
def test_same_hub_is_not_asked(new_machine, cert, tmp_path, same):
    (new_machine / "token.txt").write_text(TOKEN if same.startswith("token") else "old-token")
    if same == "token, other certificate":
        (new_machine / "hub-cert.pem").write_bytes(other_cert(tmp_path / "other"))
    if same == "certificate, other token":
        (new_machine / "hub-cert.pem").write_bytes(cert.replace("\n", "\r\n").encode())  # copied by hand
    with invited(cert) as (port, inv, result):
        pair(port, ask=lambda p: pytest.fail("asked"))
    assert (new_machine / "token.txt").read_text() == TOKEN


def test_joining_twice_keeps_the_first_backup(new_machine, cert):
    (new_machine / "token.txt").write_text("before-everything")
    for _ in range(2):
        with invited(cert) as (port, inv, result):
            pair(port)
    assert (new_machine / "token.txt.bak").read_text() == "before-everything"


def test_refusals_name_the_machine_that_may_have_used_the_code(new_machine, cert):
    sentence = 'If the invite window says "paired", another machine used this code.'
    assert sentence in refused(free_port())
    with invited(cert) as (port, inv, result):
        assert sentence in refused(port, code="11111111")


def test_folder_is_locked_before_the_token_is_written(new_machine, cert, monkeypatch):
    seen = []
    monkeypatch.setattr(pairing, "_lock", lambda d: seen.append((d, d.is_dir(), (d / "token.txt").exists())))
    with invited(cert) as (port, inv, result):
        pair(port)
    assert seen == [(new_machine, True, False)]


def icacls(*args):
    return subprocess.run(["icacls", *map(str, args)], capture_output=True, check=True).stdout


def grants(path):
    return [line for line in icacls(path).splitlines() if b":(" in line]


def open_folder(tmp_path):
    """A .nats-lan as a profile everyone may read would give it: inherited rights only."""
    profile, d = tmp_path / "profile", tmp_path / "profile" / ".nats-lan"
    d.mkdir(parents=True)
    icacls(profile, "/grant", "*S-1-1-0:(OI)(CI)R")
    icacls(d, "/reset")
    assert len(grants(d)) > 1 and all(b"(I)" in line for line in grants(d))
    return d


def only_me(d):
    after = grants(d)
    return len(after) == 1 and b"(I)" not in after[0] and b"(OI)(CI)(F)" in after[0]


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_lock_leaves_only_the_current_user(tmp_path):
    d = open_folder(tmp_path)
    pairing._lock(d)
    (d / "token.txt").write_text("x")  # the owner can still write and read
    assert (d / "token.txt").read_text() == "x"
    assert only_me(d) and len(grants(d / "token.txt")) == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_host_setup_locks_the_folder_before_the_key_is_written(tmp_path, monkeypatch):
    d, real, had_key = open_folder(tmp_path), pairing._lock, []
    (d / "nats.conf").write_text("port: 1\n")
    monkeypatch.setattr(pairing, "_lock", lambda p: had_key.append((p / "hub-key.pem").exists()) or real(p))
    for _ in range(2):  # repeating it on a locked folder is harmless
        pairing.host_setup(d / "nats.conf", d, nats_port=1)
        assert only_me(d) and len(grants(d / "hub-key.pem")) == 1
    assert had_key == [False, True]


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_lock_that_fails_only_warns(tmp_path, monkeypatch, capsys):
    def boom(*a, **kw):
        raise OSError("no whoami")
    monkeypatch.setattr(pairing.subprocess, "run", boom)
    pairing._lock(tmp_path)
    assert capsys.readouterr().out.count("warning:") == 1


# ---- new token ----

def test_new_token_replaces_the_old_one_everywhere(isolated_hub, monkeypatch, capsys):
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    port = free_port()
    conf = make_hub(isolated_hub, port)
    (isolated_hub / "token.txt").write_text(TOKEN)
    capsys.readouterr()
    pairing.host_setup(conf, isolated_hub, nats_port=port, new_token=True)
    out = capsys.readouterr().out
    new = (isolated_hub / "token.txt").read_text()
    assert re.fullmatch(r"t[0-9a-f]{48}", new)
    assert f'token: "{new}"' in conf.read_text() and TOKEN not in conf.read_text()
    assert new not in out and TOKEN not in out
    last = out.strip().splitlines()[-1]
    assert "restart NATS" in last and "invite.ps1" in last

    async def go():
        with pytest.raises(Exception):
            await (await core.nats.connect(f"nats://127.0.0.1:{port}", token=TOKEN, connect_timeout=2,
                                           allow_reconnect=False)).close()
        await (await asyncio.wait_for(core.connect(), 10)).close()
    with nats_server(conf, "127.0.0.1", port):
        asyncio.run(go())


@pytest.mark.parametrize("token", ["not-the-one-in-nats-conf", "", None])
def test_new_token_changes_nothing_when_nats_conf_has_another(isolated_hub, monkeypatch, token):
    monkeypatch.delenv("AI_HUB_TOKEN_FILE", raising=False)
    (isolated_hub / "nats.conf").write_text(f'authorization {{ token: "{TOKEN}" }}\n')
    if token is not None:
        (isolated_hub / "token.txt").write_text(token)
    before = files_in(isolated_hub)
    with pytest.raises(SystemExit):
        pairing.host_setup(new_token=True)
    assert files_in(isolated_hub) == before


# ---- check ----

@pytest.fixture
def hub(isolated_hub, monkeypatch):
    """A paired machine, a running hub NATS and something answering GET /health -> (conf, nats port, API)."""
    for name in ("AI_HUB_URL", "AI_HUB_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    port = free_port()
    conf = make_hub(isolated_hub, port)
    (isolated_hub / "token.txt").write_text(TOKEN)
    with nats_server(conf, "127.0.0.1", port), FakeUpstream() as api:
        api.on("GET", "/health", body={"gateway": "ok"})
        monkeypatch.setenv("AI_GATEWAY_PORT", str(api.port))
        monkeypatch.setattr(cli, "SETTLE", 2.5, raising=False)  # seconds; the real one waits a full heartbeat
        yield port, api


def run_check(machine=None, beats=(), stale=(), wait=3, late=()):
    """A registry, heartbeats before (stale) and during (beats) the check -> exit code."""
    reg = f"ai.test.check.{uuid.uuid4().hex[:8]}"

    async def go():
        nc = await asyncio.wait_for(core.connect(), 10)
        await Registry(nc, reg=reg).start()

        async def beat(machine_, cap, state):
            await nc.publish(f"{reg}.announce", core.enc(
                {"machine": machine_, "capability": cap, "state": state, "actions": []}))
            await nc.flush()
        for row in stale:
            await beat(*row)
        await asyncio.sleep(0.3)

        async def later():
            await asyncio.sleep(0.5)
            start = time.monotonic()
            while True:
                for row in (*beats, *(late if time.monotonic() - start > 1 else ())):
                    await beat(*row)
                await asyncio.sleep(0.3)
        task = asyncio.create_task(later())
        try:
            return await cli.check(machine, wait=wait, reg=reg)
        finally:
            task.cancel()
            await nc.close()
    return asyncio.run(go())


def test_check_shows_ports_models_and_docs(hub, monkeypatch, capsys):
    port, api = hub
    monkeypatch.setattr(cli, "RECENT", 0, raising=False)  # the killed model: silent for longer than that
    rc = run_check("pc1", beats=[("PC1", "d3", "ready"), ("PC1", "audiobox", "loadable"), ("PC2", "x", "ready")],
                   stale=[("PC1", "killed-model", "ready")])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert f"hub  127.0.0.1:{port}  ok" in out
    assert f"API  http://127.0.0.1:{api.port}  ok" in out  # this resolver refuses .local
    assert "models of pc1: audiobox loadable, d3 ready" in out and "killed-model" not in out
    assert f"docs http://127.0.0.1:{api.port}/docs" in out and TOKEN not in out


def test_check_waits_for_the_second_worker_of_the_machine(hub, capsys):
    assert run_check("PC1", beats=[("PC1", "d3", "ready")], late=[("PC1", "audiobox", "loadable")]) == 0
    assert "models of PC1: audiobox loadable, d3 ready" in capsys.readouterr().out


def test_check_fails_when_a_model_does_not_come_back(hub, capsys):
    assert run_check("PC1", beats=[("PC1", "d3", "ready")], stale=[("PC1", "audiobox", "ready")]) == 1
    out = capsys.readouterr().out
    assert "models of PC1: d3 ready\n" in out and re.search(r"no heartbeat in 3 s from: audiobox \(last seen \d", out)


def test_check_never_shows_the_state_of_a_stopped_worker(hub, capsys):
    assert run_check("PC1", stale=[("PC1", "d3", "ready")], wait=1.5) == 1
    out = capsys.readouterr().out
    assert "no heartbeat" in out and "d3 ready" not in out


def test_check_without_a_machine_lists_all(hub, capsys):
    assert run_check(stale=[("PC9", "d3", "ready")]) == 0
    assert re.search(r"PC9\s+d3\s+ready", capsys.readouterr().out)


def test_check_uses_the_name_when_this_machine_resolves_it(hub, monkeypatch, capsys):
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda host, *a, **kw: real("127.0.0.1" if host == core.HUB_NAME else host, *a, **kw))
    assert run_check() == 0
    assert f"API  http://ai-hub.local:{hub[1].port}  ok" in capsys.readouterr().out


def test_check_keeps_the_address_when_the_name_points_elsewhere(hub, monkeypatch, capsys):
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda host, *a, **kw: real("10.9.9.9" if host == core.HUB_NAME else host, *a, **kw))
    monkeypatch.setattr(core, "mdns_query", lambda name, **kw: "127.0.0.1")
    assert run_check() == 0
    assert f"API  http://127.0.0.1:{hub[1].port}  ok" in capsys.readouterr().out


def firewall(port):
    return (f"New-NetFirewallRule -DisplayName 'AI hub {port}' -Direction Inbound -Protocol TCP -LocalPort {port} "
            "-RemoteAddress LocalSubnet -Action Allow")


def test_check_names_a_closed_api_port(hub, monkeypatch, capsys):
    closed = free_port()
    monkeypatch.setenv("AI_GATEWAY_PORT", str(closed))
    assert run_check() == 1
    out = capsys.readouterr().out
    assert firewall(closed) in out and firewall(hub[0]) not in out and "ok" in out


def test_check_fails_when_the_api_answers_with_an_error(hub, capsys):
    hub[1].on("GET", "/health", status=503, body={})
    assert run_check() == 1
    assert "503" in capsys.readouterr().out


def test_check_names_a_closed_hub_port(isolated_hub, monkeypatch, capsys):
    monkeypatch.delenv("AI_HUB_URL", raising=False)
    closed = free_port()
    make_hub(isolated_hub, closed)
    (isolated_hub / "token.txt").write_text(TOKEN)
    (isolated_hub / "hub.json").write_text(json.dumps({"url": f"tls://ai-hub.local:{closed}", "ip": "127.0.0.1"}))
    monkeypatch.setattr(cli, "CONNECT_WAIT", 1)
    monkeypatch.setenv("AI_GATEWAY_PORT", str(free_port()))
    assert asyncio.run(cli.check()) == 1
    assert firewall(closed) in capsys.readouterr().out


def test_check_on_an_unpaired_machine_says_so(isolated_hub, monkeypatch, capsys):
    monkeypatch.delenv("AI_HUB_URL", raising=False)
    assert asyncio.run(cli.check()) == 1
    assert "pair" in capsys.readouterr().out


def test_cli_check_passes_the_machine_and_exits_with_its_code(monkeypatch):
    got = []

    async def fake(machine=None):
        got.append(machine)
        return 1
    monkeypatch.setattr(cli, "check", fake)
    for argv in (["check"], ["check", "--machine", "PC1"]):
        monkeypatch.setattr(cli.sys, "argv", ["hub", *argv])
        with pytest.raises(SystemExit) as e:
            cli.cli()
        assert e.value.code == 1
    assert got == [None, "PC1"]


def test_list_keeps_long_names_apart(capsys):
    class NC:
        async def request(self, *a, **kw):
            return type("R", (), {"data": core.enc([{"machine": "a-machine-name-20", "capability": "a-capability-15",
                                                     "state": "busy", "age": 1.0}])})
    asyncio.run(cli.list_(NC()))
    head, row = capsys.readouterr().out.splitlines()
    assert re.search(r"^a-machine-name-20\s+a-capability-15\s+busy\s", row) and head.split()[0] == "MACHINE"


@pytest.mark.parametrize("state,want", [("loadable", "busy"), ("ready", "busy"), ("offline", "offline")])
def test_a_model_holding_a_job_is_announced_busy_while_it_loads(state, want):
    said = []

    class NC:
        async def publish(self, subject, data):
            said.append(core.dec(data)["state"])

    class A:
        capability, actions = "c", []

        async def state(self):
            return state

    async def nothing():
        return None

    async def go():
        w = worker.Worker(NC(), "m", [A()], hb=60, vram=nothing)
        async with w.sem["c"]:
            beat = asyncio.create_task(w._heartbeat())
            await asyncio.sleep(0.05)
            beat.cancel()
    asyncio.run(go())
    assert said == [want]


# ---- run-worker.ps1 ----

@pytest.mark.skipif(os.name != "nt", reason="PowerShell")
@pytest.mark.parametrize("how", ["-Command", "-File"])
def test_run_worker_passes_a_list_of_adapters(tmp_path, how):
    (tmp_path / "run-worker.ps1").write_bytes((pairing.ROOT / "run-worker.ps1").read_bytes())
    (tmp_path / "run-loop.ps1").write_text("param([scriptblock]$Run)\n& $Run\n")  # once
    (tmp_path / ".venv" / "Scripts").mkdir(parents=True)
    (tmp_path / ".venv" / "Scripts" / "python.cmd").write_text('@echo %*> "%~dp0out.txt"\n')
    call_ = [".\\run-worker.ps1 -Machine M -Adapters a,b"] if how == "-Command" else \
        ["run-worker.ps1", "-Machine", "M", "-Adapters", "a,b"]
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", how, *call_], cwd=tmp_path,
                       capture_output=True, text=True, timeout=60)
    out = (tmp_path / ".venv" / "Scripts" / "out.txt").read_text().replace('"', "")
    assert out.strip() == "-m hub.worker --machine M --adapters a,b", r.stderr


@pytest.mark.skipif(os.name != "nt", reason="PowerShell")
def test_pair_without_python_says_so_and_never_claims_success(tmp_path):
    (tmp_path / "pair.ps1").write_bytes((pairing.ROOT / "pair.ps1").read_bytes())
    system = os.environ["SystemRoot"]
    path = os.pathsep.join([rf"{system}\System32", rf"{system}\System32\WindowsPowerShell\v1.0"])
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "pair.ps1"], cwd=tmp_path,
                       env={**os.environ, "PATH": path}, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "could not create .venv: is Python installed?" in r.stdout, r.stdout + r.stderr
    assert "Now run" not in r.stdout and not (tmp_path / ".venv").exists()


# ---- --adapters auto ----

def adapters_dir(tmp_path, monkeypatch, **modules):
    import adapters
    d = tmp_path / "adapters"
    d.mkdir()
    for name, source in modules.items():
        (d / f"{name}.py").write_text(source)
    monkeypatch.setattr(adapters, "__path__", [str(d)])
    for name in modules:
        monkeypatch.delitem(sys.modules, f"adapters.{name}", raising=False)


def fake_adapter(state):
    return (f"class Adapter:\n    capability, actions = '{state}', []\n"
            f"    async def state(self):\n        return '{state}'\n")


def test_installed_takes_what_is_not_offline(tmp_path, monkeypatch, capsys):
    tag = uuid.uuid4().hex[:6]
    adapters_dir(tmp_path, monkeypatch, **{
        f"a{tag}": fake_adapter("loadable"), f"b{tag}": fake_adapter("offline"), f"c{tag}": fake_adapter("ready"),
        f"_t{tag}": fake_adapter("ready"), f"d{tag}": "import no_such_library\n",
        f"e{tag}": "class Adapter:\n    def __init__(self):\n        raise KeyError('D3_ENV_FILE')\n"})
    assert list(worker.installed()) == [f"a{tag}", f"c{tag}"]
    err = capsys.readouterr()
    lines = (err.out + err.err).strip().splitlines()
    assert len(lines) == 2 and f"d{tag}" in lines[0] and f"e{tag}" in lines[1]


def test_auto_with_no_model_exits_before_connecting(tmp_path, monkeypatch):
    adapters_dir(tmp_path, monkeypatch, **{f"a{uuid.uuid4().hex[:6]}": fake_adapter("offline")})
    monkeypatch.setattr(core, "connect", lambda: pytest.fail("connected"))
    monkeypatch.setattr(sys, "argv", ["worker", "--adapters", "auto"])
    with pytest.raises(SystemExit, match="no model installed on this machine: nothing to run"):
        asyncio.run(worker.main())


def test_only_binary_and_every_library_pinned():
    lines = (pairing.ROOT / "requirements.txt").read_text(encoding="utf-8-sig").split("\n")
    assert lines[0] == "--only-binary :all:"
    assert {"cffi==2.1.1", "pycparser==3.12", "ifaddr==0.2.0"} <= set(lines)
