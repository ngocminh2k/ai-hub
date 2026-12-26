"""hub/tools.py: only the pinned third-party programs run (spec host-setup, "Chỉ chạy công cụ đúng như đã ghim")."""
import errno, hashlib, io, json, subprocess, sys, tarfile, threading, time, urllib.error, zipfile
from pathlib import Path

import pytest

from hub import tools

ROOT = Path(__file__).parents[1]


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def tarred(files, links=()):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        for name, target, kind in links:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, target
            t.addfile(info)
    return out.getvalue()


@pytest.fixture
def pin(monkeypatch, tmp_path):
    """Pin a fake tool and serve its files from memory; returns the list of URLs that were fetched."""
    served, fetched = {}, []

    def fake_urlopen(url, timeout=None):
        fetched.append(url)
        if isinstance(served[url], Exception):
            raise served[url]
        return io.BytesIO(served[url])

    def make(files, name="demo", platform="windows", serve=None):
        entries = []
        for file, data in files.items():
            url = f"https://example.invalid/{file}"
            served[url] = data
            entries.append({"url": url, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
        for file, data in (serve or {}).items():  # what the server really returns, if not what was pinned
            served[f"https://example.invalid/{file}"] = data
        manifest = tmp_path / "tools.json"
        manifest.write_text(json.dumps({name: {"version": "1", "license": "MIT", "files": {platform: entries}}}))
        monkeypatch.setattr(tools, "MANIFEST", manifest)
        return fetched

    monkeypatch.setattr(tools, "urlopen", fake_urlopen)
    monkeypatch.delenv("AI_HUB_BIN", raising=False)
    return make


def test_installs_once_and_reports_progress(pin, isolated_hub):
    fetched = pin({"a.zip": zipped({"demo.exe": b"x", "lib/b": b"y"}), "b.tar.gz": tarred({"c.dll": b"z"})})
    seen = []
    path = tools.ensure("demo", "windows", progress=lambda done, total: seen.append((done, total)))
    assert path == isolated_hub / "tools" / "demo" / "1-windows"
    assert sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()) == [
        ".ok", "c.dll", "demo.exe", "lib/b"]
    assert seen[-1][0] == seen[-1][1] > 0
    assert tools.ensure("demo", "windows") == path and len(fetched) == 2
    assert list(path.parent.glob("*.tmp")) == []


def test_single_top_folder_is_removed(pin):
    pin({"a.tar.gz": tarred({"demo-v1/demo": b"x"})}, platform="macos")
    assert (tools.ensure("demo", "macos") / "demo").read_bytes() == b"x"


@pytest.mark.parametrize("change, reason", [
    (lambda data: bytes(len(data)), "hash"), (lambda data: data + b"more", "hash"), (lambda data: data[:-1], "network")])
def test_replaced_download_stops_and_nothing_is_unpacked(pin, isolated_hub, change, reason):
    good = zipped({"demo.exe": b"x"})
    pin({"ok.zip": zipped({"first.exe": b"1"}), "a.zip": good}, serve={"a.zip": change(good)})
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert (error.value.reason, error.value.name) == (reason, "demo") and "demo" in str(error.value)
    assert [p.name for p in (isolated_hub / "tools").rglob("*") if p.is_file()] == ["lock"]


@pytest.mark.parametrize("name", ["../out", "a/../../out", "/abs/out", "\\abs\\out", "C:/out", "C:out", ".. /out"])
@pytest.mark.parametrize("pack", [zipped, tarred])
def test_archive_that_writes_outside_is_rejected(pin, isolated_hub, pack, name):
    pin({"a.zip" if pack is zipped else "a.tar.gz": pack({"demo.exe": b"x", name: b"bad"})})
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert error.value.reason == "unpack"
    assert not list(isolated_hub.rglob("out")) and not list(isolated_hub.rglob("demo.exe"))


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
@pytest.mark.parametrize("target", ["../../out", "/etc/passwd"])
def test_link_that_leaves_the_folder_is_rejected(pin, isolated_hub, kind, target):
    pin({"a.tar.gz": tarred({"demo": b"x"}, links=[("link", target, kind)])})
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert error.value.reason == "unpack"
    assert not (isolated_hub / "tools" / "demo" / "1-windows").exists()


def test_broken_archive_is_an_unpack_error(pin):
    pin({"a.zip": b"not a zip"})
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert error.value.reason == "unpack"


def test_cut_off_download_is_fetched_again(pin, isolated_hub):
    data = zipped({"demo.exe": b"x"})
    pin({"a.zip": data}, serve={"a.zip": data[:10]})
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert error.value.reason == "network"
    # what a killed process leaves behind: a half file, a half unpacked folder, a folder without .ok
    left = isolated_hub / "tools" / "demo" / "1-windows.tmp"
    (left / "out").mkdir(parents=True)
    (left / "a.zip.part").write_bytes(data[:10])
    (left / "out" / "stale").write_bytes(b"old")
    (isolated_hub / "tools" / "demo" / "1-windows").mkdir()
    pin({"a.zip": data})
    path = tools.ensure("demo", "windows")
    assert (path / "demo.exe").read_bytes() == b"x" and not (path / "stale").exists()


def test_network_and_full_disk_are_told_apart(pin, monkeypatch):
    pin({"a.zip": zipped({"demo.exe": b"x"})}, serve={"a.zip": urllib.error.URLError("down")})
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert error.value.reason == "network"

    pin({"a.zip": zipped({"demo.exe": b"x"})})

    def full(*a, **kw):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(tools, "_unpack", full)
    with pytest.raises(tools.ToolError) as error:
        tools.ensure("demo", "windows")
    assert error.value.reason == "disk_full"


def test_bundled_tool_comes_from_the_package(pin, monkeypatch, tmp_path):
    fetched = pin({"a.zip": zipped({"demo.exe": b"x"})})
    bundle = tmp_path / "bin"
    bundle.mkdir()
    (bundle / "demo.exe").write_bytes(b"bundled")
    monkeypatch.setenv("AI_HUB_BIN", str(bundle))
    assert tools.ensure("demo", "windows") == bundle and fetched == []
    (bundle / "demo.exe").unlink()
    assert tools.ensure("demo", "windows") != bundle and len(fetched) == 1


DLLS = ["msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"]  # not in the llama.cpp zips


@pytest.mark.parametrize("name, platform, bundled, copied", [
    ("llama.cpp", "windows-cpu", DLLS, DLLS), ("llama.cpp", "windows-cuda13", DLLS[:1], DLLS[:1]),
    ("llama.cpp", "windows-cpu", None, []), ("llama.cpp", "macos", DLLS, []), ("demo", "windows", DLLS, []),
])
def test_llama_build_gets_the_vc_runtime_of_the_package(pin, monkeypatch, tmp_path, name, platform, bundled, copied):
    pin({"a.zip": zipped({"llama-server.exe": b"x"})}, name=name, platform=platform)
    if bundled is not None:  # no AI_HUB_BIN at all: a developer PC, which has the system copy
        bundle = tmp_path / "bin"
        bundle.mkdir()
        for dll in bundled:
            (bundle / dll).write_bytes(b"dll")
        monkeypatch.setenv("AI_HUB_BIN", str(bundle))
    path = tools.ensure(name, platform)
    assert sorted(p.name for p in path.glob("*.dll")) == copied and (path / ".ok").is_file()


def test_two_callers_install_once(pin, monkeypatch):
    fetched = pin({"a.zip": zipped({"demo.exe": b"x"})})
    fast = tools.urlopen

    def slow(*a, **kw):
        time.sleep(0.5)
        return fast(*a, **kw)
    monkeypatch.setattr(tools, "urlopen", slow)
    got = []
    threads = [threading.Thread(target=lambda: got.append(tools.ensure("demo", "windows"))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert len(got) == 2 and got[0] == got[1] and len(fetched) == 1


def test_lock_waits_for_another_process_and_a_crashed_holder_frees_it(tmp_path):
    code = ("import pathlib, sys, time; from hub import tools\n"
            "with tools._locked(pathlib.Path(sys.argv[1])):\n"
            "    print('held', flush=True); time.sleep(60)\n")
    holder = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "lock")], cwd=ROOT, stdout=subprocess.PIPE)
    got = threading.Event()

    def take():
        with tools._locked(tmp_path / "lock"):
            got.set()
    try:
        assert holder.stdout.readline().strip() == b"held"
        threading.Thread(target=take, daemon=True).start()
        assert not got.wait(0.7)
    finally:
        holder.kill()
        holder.wait(10)
        holder.stdout.close()
    assert got.wait(10)


@pytest.mark.parametrize("driver, cap, want", [
    ("580.00", "7.5", "windows-cuda13"), ("591.86", "8.9", "windows-cuda13"), ("591.86", "7.4", "windows-cuda12"),
    ("579.99", "8.9", "windows-cuda12"), ("551.61", "6.1", "windows-cuda12"), ("551.60", "8.9", "windows-cpu"),
    (None, None, "windows-cpu"), ("[N/A]", "[N/A]", "windows-cpu"), ("591.86", None, "windows-cuda12"),
])
def test_llama_build_follows_driver_and_compute_capability(driver, cap, want):
    assert tools.llama_platform(driver, cap) == want


def test_manifest_matches_the_design_table():
    pinned = json.loads((ROOT / "tools.json").read_text(encoding="utf-8"))
    design = (ROOT / "openspec/changes/add-desktop-app/design.md").read_text(encoding="utf-8")
    section = design.split("### 3.")[1].split("### 4.")[0]
    rows = [line.split("|") for line in section.splitlines() if line.startswith("|") and line.count("`") >= 4]
    table = {r[3].split("`")[1]: r[4].strip(" `") for r in rows}
    files = [f for tool in pinned.values() for group in tool["files"].values() for f in group]
    assert {f["url"].rsplit("/", 1)[1].replace("%2B", "+"): f["sha256"] for f in files} == table
    assert all(f["url"].startswith("https://github.com/") and f["bytes"] > 1_000_000 for f in files)
    assert all(tool["version"] and tool["license"] for tool in pinned.values())
