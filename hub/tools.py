"""Third-party programs pinned in tools.json: fetched once, checked against their SHA-256, unpacked safely."""
import contextlib, errno, hashlib, http.client, json, os, re, shutil, tarfile, time, zipfile
from pathlib import Path
from urllib.request import urlopen

from hub import core

MANIFEST = Path(__file__).resolve().parents[1] / "tools.json"


class ToolError(Exception):
    """reason: "hash", "network", "disk_full" or "unpack"; name: the tool."""

    def __init__(self, reason, name):
        super().__init__(f"{name}: {reason}")
        self.reason, self.name = reason, name


def ensure(name, platform, progress=None) -> Path:
    """The folder that holds the tool: the packaged one (AI_HUB_BIN) or <hub dir>/tools/<name>/<version>-<platform>,
    installed now if needed. progress(bytes_done, bytes_total) is called while downloading."""
    bundle = os.environ.get("AI_HUB_BIN")
    if bundle and (Path(bundle) / (name + (".exe" if platform.startswith("windows") else ""))).is_file():
        return Path(bundle)
    tool = json.loads(MANIFEST.read_text(encoding="utf-8"))[name]
    files = tool["files"][platform]
    final = core.hub_dir() / "tools" / name / f"{tool['version']}-{platform}"
    if (final / ".ok").is_file():
        return final
    work = final.parent / (final.name + ".tmp")  # same drive as final, so the rename below is one step
    try:
        final.parent.mkdir(parents=True, exist_ok=True)
        with _locked(final.parent / "lock"):
            if not (final / ".ok").is_file():
                try:
                    _install(name, platform, files, work, final, progress)
                finally:
                    shutil.rmtree(work, ignore_errors=True)
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise ToolError("disk_full", name) from error
        raise
    return final


def llama_platform(driver, compute_cap):
    """The llama.cpp build for Windows, from the two nvidia-smi values (None or "[N/A]" without a card)."""
    def number(text):
        return tuple(int(n) for n in re.findall(r"\d+", text or ""))
    if number(driver) >= (580,) and number(compute_cap) >= (7, 5):
        return "windows-cuda13"
    return "windows-cuda12" if number(driver) >= (551, 61) else "windows-cpu"


def _install(name, platform, files, work, final, progress):
    shutil.rmtree(work, ignore_errors=True)  # left by a process that was killed here
    (work / "out").mkdir(parents=True)
    total, done, archives = sum(f["bytes"] for f in files), 0, []
    for entry in files:  # every file is checked before any of them is unpacked
        archive = work / entry["url"].rsplit("/", 1)[1]
        part = archive.with_name(archive.name + ".part")
        digest, size = hashlib.sha256(), 0
        with part.open("wb") as out:
            for chunk in _download(entry["url"], name):
                size += len(chunk)
                if size > entry["bytes"]:
                    raise ToolError("hash", name)
                digest.update(chunk)
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if size < entry["bytes"]:
            raise ToolError("network", name)
        if digest.hexdigest() != entry["sha256"]:
            raise ToolError("hash", name)
        part.rename(archive)
        archives.append(archive)
    for archive in archives:
        _unpack(archive, work / "out", name)
    # uv, nats-server, Python and llama.cpp for Mac wrap everything in one folder: the programs go on top
    top = list((work / "out").iterdir())
    source = top[0] if len(top) == 1 and top[0].is_dir() else work / "out"
    shutil.rmtree(final, ignore_errors=True)  # without .ok it is not an install
    for attempt in range(10):
        try:
            source.rename(final)
            break
        except PermissionError:  # Windows: a virus scanner still holds a file that was just written
            if attempt == 9:
                raise
            time.sleep(0.5)
    # the llama.cpp zips lack the VC++ runtime: the package brings it. Without AI_HUB_BIN (a developer PC) the system's.
    bundle = os.environ.get("AI_HUB_BIN")
    if bundle and name == "llama.cpp" and platform.startswith("windows"):
        for dll in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            if (Path(bundle) / dll).is_file():
                shutil.copy2(Path(bundle) / dll, final / dll)
    (final / ".ok").touch()


def _download(url, name):
    try:
        with urlopen(url, timeout=60) as response:
            while chunk := response.read(1 << 20):
                yield chunk
    except (OSError, http.client.HTTPException) as error:
        raise ToolError("network", name) from error


def _unpack(archive, out, name):
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:  # zipfile never creates links
                _check_names(z.namelist(), name)
                z.extractall(out)
        else:
            with tarfile.open(archive) as t:
                _check_names(t.getnames(), name)
                t.extractall(out, filter="data")  # refuses links that leave the folder, and special files
    except ToolError:
        raise
    except Exception as error:  # a damaged or hostile archive can raise many unrelated types
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            raise
        raise ToolError("unpack", name) from error


def _check_names(entries, name):
    """Reject the whole archive for one absolute path, drive letter or ".." instead of silently renaming it."""
    for entry in entries:
        path = entry.replace("\\", "/")
        if (path.startswith("/") or re.match(r"[A-Za-z]:", path) or (os.name == "nt" and ":" in path)
                # Windows drops trailing dots and spaces, so ".. " is ".." there
                or any(part not in ("", ".") and not part.rstrip(" .") for part in path.split("/"))):
            raise ToolError("unpack", name)


@contextlib.contextmanager
def _locked(path):
    """One installer at a time. An operating system lock: it goes away with a process that crashed."""
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.2)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)  # released when the file is closed
            yield
