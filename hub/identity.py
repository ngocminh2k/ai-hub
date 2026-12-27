"""Which hub and which machine this is: the hub's certificate and worker.json."""
import hashlib, json, os, socket, ssl, tempfile, time, unicodedata, uuid
from pathlib import Path
from . import core

VERSION = "1.0.0"  # of the hub's code: in /v1/hub and in every machine's heartbeat


def hub_id(directory=None):
    """First 16 hex digits of the SHA-256 of the hub's certificate (DER), or None without one."""
    try:
        pem = (Path(directory or core.hub_dir()) / "hub-cert.pem").read_text(encoding="utf-8-sig")
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip())).hexdigest()[:16]
    except (OSError, ValueError):
        return None


def load_worker(directory=None):
    """worker.json of this machine, created on the first call. A broken file raises: a new id would look like a
    new machine."""
    directory = Path(directory or core.hub_dir())
    path = directory / "worker.json"
    try:
        return json.loads(_patient(lambda: path.read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        data = {"v": 1, "machine_id": uuid.uuid4().hex, "name": socket.gethostname(),
                "models_dir": str(directory / "models"), "accept_installs": True, "adapters": None}
        part = _part(directory, data)
        try:
            os.link(part, path)  # unlike a replace it never takes the place of one made meanwhile
        except FileExistsError:
            return load_worker(directory)
        finally:
            os.unlink(part)
        return data


def save_worker(changes, directory=None):
    """Change some fields of worker.json -> the new content. Replaced in one step: a reader, or a machine switched
    off mid-write, never sees half a file."""
    directory = Path(directory or core.hub_dir())
    data = {**load_worker(directory), **changes}
    part = _part(directory, data)
    try:
        _patient(lambda: os.replace(part, directory / "worker.json"))
    except BaseException:
        os.unlink(part)
        raise
    return data


def hold(directory):
    """One worker of a machine speaks for it, also with two worker tasks on it: the one that locks worker.lock.
    -> the open lock file (close it to let go), or None while another process has it. It ends with its process."""
    f = open(Path(directory) / "worker.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _part(directory, data):
    """`data` written in full to a new file in `directory` -> its path."""
    directory.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)  # ASCII: half an emoji can be written too
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        os.unlink(path)
        raise
    return path


def _patient(do):
    """Windows refuses to read or replace a file for the moment in which another process does the other."""
    for _ in range(100):
        try:
            return do()
        except PermissionError:
            time.sleep(0.01)
    return do()


def valid_name(name):
    """A machine's name: 1 to 40 characters, not only blanks, no control characters."""
    return (isinstance(name, str) and len(name) <= 40 and bool(name.strip())
            and not any(unicodedata.category(c) in ("Cc", "Cs") for c in name))
