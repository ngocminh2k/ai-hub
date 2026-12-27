"""Model files from Hugging Face: resumed after any stop, checked against the announced SHA-256, redirects followed
only inside Hugging Face, and the token never sent anywhere but huggingface.co. Standard library only."""
import errno, hashlib, http.client, os, re, shutil, urllib.error, urllib.request
from pathlib import Path
from urllib.parse import quote, urljoin

HOST = "https://huggingface.co"
BLOCK, CHECK_EVERY = 1 << 20, 2**30
SPARE = 10 * 2**30  # must stay free on the disk after the download
REDIRECTS = 5
REPO = re.compile(r"[A-Za-z0-9_][\w.-]{0,95}/[A-Za-z0-9_][\w.-]{0,95}", re.A)
COMMIT = re.compile(r"[0-9a-f]{40}")
# huggingface.co or a CDN under hf.co, HTTPS, default port; printable ASCII, no backslash (parsers disagree on it)
_ALLOWED = re.compile(r"https://(huggingface\.co|(?:[a-z0-9-]+\.)+hf\.co)(?::443)?/[!-\[\]-~]*")
_DEVICE = re.compile(r"(?i)con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$")


class FetchError(Exception):
    """code: "network", "gated", "gone", "disk_full", "hash_mismatch" or "unsafe_file"."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):  # urllib would send Authorization on to wherever it is told
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def open_url(url, token=None, headers=None, timeout=60):
    """GET `url` -> the response, whatever its status. Every hop is checked before it is opened."""
    for _ in range(REDIRECTS + 1):
        allowed = _ALLOWED.fullmatch(url)
        if not allowed:
            raise FetchError("network", "redirected outside Hugging Face")
        send = dict(headers or {})
        if token and allowed[1] == "huggingface.co":
            send["Authorization"] = f"Bearer {token}"
        try:
            response = _opener.open(urllib.request.Request(url, headers=send), timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        except (OSError, http.client.HTTPException, ValueError) as error:  # ValueError's text can hold the token
            raise FetchError("network", f"Hugging Face did not answer ({type(error).__name__})") from None
        if response.status not in (301, 302, 303, 307, 308):
            return response
        response.close()
        location = response.headers.get("Location")
        url = urljoin(url, location) if location else ""
    raise FetchError("network", "too many redirects")


def check_paths(paths):
    """Refuse the whole set for one name that leaves the folder or that Windows cannot hold as written."""
    seen = {}
    for path in paths:
        def bad():
            return FetchError("unsafe_file", f"unsafe file name: {str(path)[:200]!r}")
        if not isinstance(path, str) or not 0 < len(path) <= 200 or not path.isprintable() or set(path) & set(
                '\\:<>"|?*'):
            raise bad()
        parts = path.split("/")
        for i, part in enumerate(parts):
            # an empty part is "/x" or "a//b"; a trailing dot covers "." and ".."
            if not part or part[-1] in ". " or _DEVICE.fullmatch(part.split(".")[0].rstrip(" ")):
                raise bad()
            prefix, entry = "/".join(parts[:i + 1]), i == len(parts) - 1
            if seen.setdefault(prefix.casefold(), (prefix, entry)) != (prefix, entry):
                raise bad()  # two names that differ only in case, or a file that is also a folder
        last = parts[-1].lower()
        if last == ".aihub.json" or last.endswith((".part", ".verified")):  # ours
            raise bad()


def download(repo, commit, files, folder, token=None, progress=None):
    """Fetch [{"path", "bytes", "sha256"}] of one commit into `folder`, going on from what is already there.
    progress(bytes_done, bytes_total) is called while downloading; an exception from it stops the download and
    keeps the part."""
    check_paths([f["path"] for f in files])
    if not REPO.fullmatch(repo) or ".." in repo or not COMMIT.fullmatch(commit):
        raise FetchError("unsafe_file", "not a repository and commit")
    folder = Path(folder)
    total = sum(f["bytes"] for f in files)
    done = sum(_on_disk(folder / f["path"], f["bytes"]) for f in files)

    def step(n):
        nonlocal done
        done += n
        if progress:
            progress(done, total)
    step(0)  # what is here already

    def room():
        folder.mkdir(parents=True, exist_ok=True)
        missing = total - done + SPARE - _free(folder)
        if missing > 0:
            raise FetchError("disk_full", f"{-(-missing // 2**20)} MB more free disk space is needed")

    for f in files:
        final = folder / f["path"]
        mark, part = final.with_name(final.name + ".verified"), final.with_name(final.name + ".part")
        if final.is_file():
            if not (mark.is_file() and final.stat().st_size == f["bytes"]):
                _verify(final, f)
                mark.touch()
            continue
        have = part.stat().st_size if part.is_file() else 0
        if have > f["bytes"]:
            part.unlink()
            have = 0
        if have < f["bytes"]:
            room()
            final.parent.mkdir(parents=True, exist_ok=True)
            url = f"{HOST}/{repo}/resolve/{commit}/{quote(f['path'])}"
            _get(url, token, part, have, f, step, room)
        _verify(part, f)
        os.replace(part, final)
        mark.touch()


def _on_disk(final, size):
    for path in (final, final.with_name(final.name + ".part")):
        if path.is_file():
            return path.stat().st_size if path.stat().st_size <= size else 0
    return 0


def _free(folder):
    return shutil.disk_usage(folder).free


def _get(url, token, part, have, f, step, room):
    """Append the rest of one file to `part`."""
    with open_url(url, token, {"Range": f"bytes={have}-"} if have else None) as response:
        status = response.status
        if status in (401, 403):
            raise FetchError("gated", f"{f['path']}: Hugging Face asks for access to this model")
        if status == 404:
            raise FetchError("gone", f"{f['path']} is no longer on Hugging Face")
        resumed = status == 206 and have and (response.headers.get("Content-Range") or "").startswith(
            f"bytes {have}-")
        if not resumed and status != 200:
            if status in (206, 416):  # not the range we asked for: the next try starts this file again
                part.unlink(missing_ok=True)
            raise FetchError("network", f"{f['path']}: Hugging Face answered {status}")
        if have and not resumed:  # the server sends the whole file
            step(-have)
            have = 0
        unchecked = 0
        with part.open("ab" if resumed else "wb") as out:
            while True:
                try:
                    block = response.read(BLOCK)
                except (OSError, http.client.HTTPException) as error:
                    raise FetchError("network", f"{f['path']}: {type(error).__name__}") from None
                if not block:
                    break
                have += len(block)
                if have > f["bytes"]:
                    break
                try:
                    out.write(block)
                    out.flush()
                except OSError as error:
                    if error.errno != errno.ENOSPC:
                        raise
                    raise FetchError("disk_full", "the disk is full") from error
                step(len(block))
                unchecked += len(block)
                if unchecked >= CHECK_EVERY:
                    unchecked = 0
                    room()
    if have > f["bytes"]:
        part.unlink()
        raise FetchError("hash_mismatch", f"{f['path']} is bigger than Hugging Face announced")
    if have < f["bytes"]:
        raise FetchError("network", f"{f['path']}: the connection ended early")


def _verify(path, f):
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if path.stat().st_size != f["bytes"] or digest != f["sha256"]:
        path.unlink()
        raise FetchError("hash_mismatch", f"{f['path']} does not match the SHA-256 Hugging Face announced")
