"""Hub setup (host-setup) and machine pairing: a one-time 8-digit code, SPAKE2 over plain HTTP, then the token
and the hub's certificate encrypted with the agreed key. Never prints or logs the token; the code is only shown once."""
import base64, contextlib, datetime, hashlib, http.client, io, json, os, re, secrets, shutil, socket, socketserver, ssl, subprocess
import errno, sys, threading, time, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from spake2 import SPAKE2_A, SPAKE2_B

from . import core

PAIR_PORT, NATS_PORT = 8132, 4222
TTL, TRIES, GRACE = 600, 5, 10  # a code lives TTL seconds and TRIES exchanges; GRACE for the last one to finish
MAX_REQUEST = 4096
MAX_DRAIN, CHUNK = 1 << 16, 1 << 16  # of a rejected request that is read away; of a download sent at once
RESOLVE_TIMEOUT = 10  # with the 5 s connect this stays under the 15 s the user is promised
SIDES = {"idA": b"worker", "idB": b"hub"}  # different names, so a message cannot be reflected
ROOT = Path(__file__).resolve().parent.parent
# what a joining machine gets: fixed list, and in it only the files git tracks or bundle-manifest.json lists, so
# nothing private that lies around gets in
BUNDLE = ("hub", "adapters", "run-worker.ps1", "run-loop.ps1", "pair.ps1", "requirements.txt", "tools.json")
MANIFEST = "bundle-manifest.json"  # written by the build of an installed app: {path: SHA-256}
ZIP_SHA, UV_SHA = "__ZIP_SHA256__", "__UV_SHA256__"  # the placeholders in join.ps1
MAYBE_TAKEN = ' If the invite window says "paired", another machine used this code.'
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _fernet_key(key):
    return base64.urlsafe_b64encode(hashlib.sha256(key).digest())


def _write(path, data):
    """Write through a temp file; the file it replaces stays as <name>.bak. Same bytes: nothing happens, so
    joining twice keeps the first backup."""
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # one left by a cut-short write would keep its own mode
    # private from the first moment: many of these files are secrets. Windows ignores the mode, _lock does it there.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(tmp, flags, 0o600), "wb") as f:
        f.write(data)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    os.replace(tmp, path)


def _lock(directory):
    """Only the current user may read the folder that holds the token."""
    warning = f"warning: could not restrict access to {directory}: other accounts of this machine may read it"
    if os.name != "nt":
        try:
            os.chmod(directory, 0o700)
        except OSError:
            print(warning)
        return
    try:  # by SID: account names are localised and can have accents
        out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, timeout=10,
                             check=True, creationflags=NO_WINDOW).stdout
        sid = re.search(rb"S-1-[0-9-]+", out)[0].decode()
        subprocess.run(["icacls", str(directory), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
                       capture_output=True, timeout=30, check=True, creationflags=NO_WINDOW)
    except (OSError, TypeError, subprocess.SubprocessError):
        print(warning)


def _make_cert():
    """Self-signed EC P-256 certificate for HUB_NAME, 10 years -> (cert PEM, key PEM)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, core.HUB_NAME)])
    now = datetime.datetime.now(datetime.timezone.utc)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    usage = dict.fromkeys(("content_commitment", "key_encipherment", "data_encipherment", "key_agreement",
                           "crl_sign", "encipher_only", "decipher_only"), False)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(core.HUB_NAME)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, **usage), critical=True)
            .add_extension(x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(ski, critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski), critical=False)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


def host_setup(conf=None, directory=None, tls_only=False, nats_port=NATS_PORT, new_token=False):
    """On the hub machine: certificate + key, tls.conf next to nats.conf, an include line in nats.conf and the
    hub's own hub.json. tls_only rewrites tls.conf so that clients without TLS are refused; new_token replaces
    the token in nats.conf and in the token file."""
    directory = Path(directory or core.hub_dir())
    conf = Path(conf or directory / "nats.conf")
    if not conf.is_file():
        sys.exit(f"no NATS config at {conf}")
    if new_token:  # checked before anything is written
        try:
            old = core._token().encode()
        except OSError:
            old = b""
        if not old or old not in conf.read_bytes():
            sys.exit(f"the token in {core.token_path()} is not the one in {conf}: nothing changed")
    directory.mkdir(parents=True, exist_ok=True)
    _lock(directory)  # before the private key or a token goes in
    cert, key = directory / "hub-cert.pem", directory / "hub-key.pem"
    if not (cert.exists() and key.exists()):  # a new certificate would unpair every machine
        cert_pem, key_pem = _make_cert()
        _write(key, key_pem)
        _write(cert, cert_pem)
    tls = conf.parent / "tls.conf"
    if tls_only or not tls.exists():  # a plain run must neither re-open nor close the hub
        _write(tls, (f'tls {{\n  cert_file: "{cert.resolve().as_posix()}"\n  key_file: "{key.resolve().as_posix()}"\n}}\n'
                     + ("" if tls_only else "allow_non_tls: true\n")).encode())
    text = conf.read_bytes()
    if b'include "tls.conf"' not in text:
        _write(conf, text.rstrip() + b'\ninclude "tls.conf"\n')
    saved = directory / "hub.json"
    if not saved.exists():  # the hub's own processes connect over TLS without AI_HUB_URL
        _write(saved, json.dumps({"url": f"tls://127.0.0.1:{nats_port}"}).encode())
    still_open = re.search(rb"^\s*allow_non_tls\s*[:=]?\s*true", tls.read_bytes(), re.M)
    print(f"TLS set up for {core.HUB_NAME}. Machines that are not paired yet are "
          f"{'still accepted' if still_open else 'refused'}. "
          f"Check with `nats-server -t -c {conf}`, then restart NATS.")
    if new_token:
        new = ("t" + secrets.token_hex(24)).encode()  # the letter keeps NATS from reading it as a number
        _write(conf, conf.read_bytes().replace(old, new))
        _write(core.token_path(), new)
        print("Token changed. Now restart NATS and the hub's own tasks; every other machine must join again "
              "(invite.ps1).")


# ---- the hub's side ----

def _listed(root):
    """-> [(path, bytes)] of the files MANIFEST lists, each checked against its SHA-256."""
    try:
        wanted = list(json.loads((root / MANIFEST).read_text(encoding="utf-8")).items())
    except (OSError, ValueError, AttributeError):
        sys.exit(f"cannot read {root / MANIFEST}: the installed code is damaged")
    files = []
    for name, sha in wanted:
        parts = PurePosixPath(name).parts
        if not parts or parts[0] not in BUNDLE or ".." in parts or "\\" in name or ":" in name:
            sys.exit(f"{MANIFEST} lists {name!r}, which is not part of the package")
        try:
            data = (root / name).read_bytes()
        except OSError:
            sys.exit(f"{name} is listed in {MANIFEST} but cannot be read")
        if hashlib.sha256(data).hexdigest() != str(sha).lower():
            sys.exit(f"{name} does not match {MANIFEST}: the installed code was changed")
        files.append((name, data))
    return files


def _zip(root, files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files:
            z.writestr(zipfile.ZipInfo.from_file(root / name, name), data, zipfile.ZIP_DEFLATED)
    return b.getvalue()


def bundle(root=None):
    """-> a zip of the BUNDLE files, from the working tree with their real times (Python needs them to see that an
    old .pyc is stale): those bundle-manifest.json lists, exactly as listed, or without one those git tracks."""
    root = Path(root or ROOT)
    if (root / MANIFEST).is_file():
        return _zip(root, _listed(root))
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", *BUNDLE], capture_output=True,
                             check=True, timeout=30, creationflags=NO_WINDOW).stdout
    except FileNotFoundError:
        sys.exit("git is not installed: invite needs it to pack the code")
    except subprocess.CalledProcessError:
        sys.exit(f"{root} is not a git folder: invite can only pack code that git tracks")
    return _zip(root, [(name, (root / name).read_bytes()) for name in out.decode().split("\0") if name])


def uv_exe():
    """The pinned uv.exe that join.ps1 takes from the hub instead of looking for Python; fetched once."""
    from . import tools
    try:
        return tools.ensure("uv", "windows") / "uv.exe"
    except (tools.ToolError, OSError) as e:
        sys.exit(f"cannot get uv for the new machine: {e}")


def join_files():
    """-> ({path: bytes} offered during an invite, SHA-256 of join.ps1). join.ps1 carries the SHA-256 of the zip
    and of uv.exe."""
    package = bundle()
    try:
        script = (ROOT / "join.ps1").read_text(encoding="utf-8-sig")  # served without a BOM
    except OSError:
        sys.exit(f"no join.ps1 in {ROOT}")
    if script.count(ZIP_SHA) != 1:
        sys.exit(f"join.ps1 must contain {ZIP_SHA} exactly once")
    files = {"/ai-hub.zip": package}
    script = script.replace(ZIP_SHA, hashlib.sha256(package).hexdigest().upper())
    if UV_SHA in script:
        if script.count(UV_SHA) != 1:
            sys.exit(f"join.ps1 must contain {UV_SHA} exactly once")
        files["/uv.exe"] = uv_exe().read_bytes()
        script = script.replace(UV_SHA, hashlib.sha256(files["/uv.exe"]).hexdigest().upper())
    files["/join.ps1"] = script.encode()
    return files, hashlib.sha256(files["/join.ps1"]).hexdigest().upper()


def join_line(host, port, code, sha):
    """The line to paste in cmd or PowerShell: run join.ps1 from memory, only if it is the hub's bytes.
    No `$` and no `%`: the outer shell must not expand anything. PSModulePath: cmd started from PowerShell 7
    would hand its modules to 5.1. The empty proxy: the hub is in the LAN."""
    return ('powershell -NoProfile -ExecutionPolicy Bypass -Command "ri Env:PSModulePath; '
            "[Net.WebRequest]::DefaultWebProxy=New-Object Net.WebProxy; "
            f"try {{ sv b (New-Object Net.WebClient).DownloadData('http://{host}:{port}/join.ps1') }} "
            "catch { 'no answer from the hub: is invite.ps1 still open there?'; exit 1 }; "
            # run only inside the matching branch: a check that errors ends its own statement, not the line
            f"if ((Get-FileHash -InputStream ([IO.MemoryStream][byte[]](gv b -v))).Hash -eq '{sha}') "
            "{ & ([scriptblock]::Create([Text.Encoding]::UTF8.GetString((gv b -v)))) "
            f"-Hub {host} -Code {code}" + ("" if port == PAIR_PORT else f" -Port {port}") + " } "
            "else { 'wrong file from the hub: nothing was run'; exit 1 }\"")


class Refused(Exception):
    pass


class Invite:
    """One code: in memory only, one success, TRIES exchanges from all machines together."""

    def __init__(self, code, token, cert, clock=time.monotonic, ttl=None, grace=GRACE, nats_port=NATS_PORT,
                 files=None, api_key=None, addrs=None, name=None):
        self.code, self.clock, self.grace = code.encode(), clock, grace
        self.files, self.peer = files or {}, None  # downloads; the address of the machine that paired
        self.addrs = addrs or []
        extra = {"api_key": api_key, "addrs": addrs, "name": name}  # only what there is: older hubs send less
        self.answer = json.dumps({"token": token, "cert": cert, "port": nats_port,
                                  **{k: v for k, v in extra.items() if v}}).encode()
        self.deadline = clock() + (TTL if ttl is None else ttl)
        self.started = self.failed = 0
        self.used, self.end, self.sessions, self.last_start = False, None, {}, 0.0
        self.lock = threading.Lock()

    def _live(self):
        if self.used or self.end or self.clock() >= self.deadline:
            raise Refused

    def start(self, message):
        """-> (session id, our SPAKE2 message). Counts as a try whether or not the other side finishes."""
        with self.lock:
            self._live()
            if self.started >= TRIES:
                raise Refused
            self.started += 1
            self.last_start = self.clock()
            side = SPAKE2_B(self.code, **SIDES)
            out = side.start()
            try:
                key = side.finish(message)
            except Exception:
                self.failed += 1
                raise
            sid = secrets.token_hex(8)
            self.sessions[sid] = _fernet_key(key)
            return sid, out

    def finish(self, sid, proof):
        """-> the encrypted token and certificate, only to a side that proves it knows the code."""
        with self.lock:
            self._live()
            key = self.sessions.pop(sid, None)
            if key is None:
                raise Refused
            box = Fernet(key)
            try:
                if box.decrypt(proof) != b"pair":
                    raise Refused
            except Exception:
                self.failed += 1
                raise Refused
            self.used = True
            return box.encrypt(self.answer)

    def cancel(self):
        """Close the port now, unless the reply to the machine that got in is still being written."""
        with self.lock:
            if not self.used:
                self.end = self.end or "cancelled"

    def over(self):
        """-> why the port must close now, or None."""
        if self.end:
            return self.end
        if self.used:
            return None  # the reply is still being written: the handler sets end after it
        if self.clock() >= self.deadline:
            return "expired"
        if self.failed >= TRIES or (self.started >= TRIES and self.clock() - self.last_start >= self.grace):
            return "exhausted"


class _Handler(BaseHTTPRequestHandler):
    timeout = 10  # a silent client is cut off

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):  # not a try: the files hold no secret, and the line carries their hash
        data = self.server.invite.files.get(self.path)
        if data is None:
            return self._send(404, {"error": "not found"})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        view = memoryview(data)  # in pieces: the socket timeout is for one send, and uv.exe is big
        for at in range(0, len(view), CHUNK):
            self.wfile.write(view[at:at + CHUNK])

    def _drain(self, n):
        """Read away a rejected request: Windows resets a connection that is closed with unread data, and the client
        loses the answer. Bounded in size, and in time by the timeout a silent client gets."""
        end, left = time.monotonic() + self.timeout, min(n, MAX_DRAIN)
        with contextlib.suppress(OSError):
            while left > 0 and (wait := end - time.monotonic()) > 0:
                self.connection.settimeout(wait)
                if not (got := self.rfile.read1(left)):
                    return
                left -= len(got)

    def do_POST(self):
        inv, n = self.server.invite, 0
        try:
            n = int(self.headers["Content-Length"])
            if not 0 <= n <= MAX_REQUEST:
                raise ValueError
            body = json.loads(self.rfile.read(n))
            if self.path == "/pair/start":
                sid, msg = inv.start(base64.b64decode(body["msg"], validate=True))
                return self._send(200, {"id": sid, "msg": base64.b64encode(msg).decode()})
            if self.path == "/pair/finish":
                data = inv.finish(body["id"], body["proof"].encode())
                inv.peer = self.client_address[0]
                try:
                    return self._send(200, {"data": data.decode()})
                finally:
                    inv.end = "paired"
            self._send(404, {"error": "not found"})
        except Refused:
            self._send(403, {"error": "refused"})
        except TimeoutError:
            raise
        except Exception:
            self._send(400, {"error": "bad request"})
            if n > MAX_REQUEST:  # the only answer given before the body was read
                self._drain(n)

    def log_message(self, *a):  # nothing about a pairing goes to a log
        pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # on Windows reuse would let a second program share the port; elsewhere, without it, the connection of the machine
    # that just paired keeps the port from the next invite for up to a minute
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":  # else 0.0.0.0 (the router) shares the port with `invite`, which binds one address
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)  # HTTPServer's also looks up a name: tens of seconds on some Macs
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        pass


def open_invite(invite_, host, port):
    if os.name != "nt" and port:  # a Mac lets 0.0.0.0 and one address share a port that is reused: ask for each
        for ip in ("0.0.0.0", "127.0.0.1", *invite_.addrs):
            with socket.socket() as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    s.bind((ip, port))
                except OSError as e:
                    if e.errno == errno.EADDRINUSE:  # else not an address of this machine any more
                        raise
    srv = _Server((host, port), _Handler)
    srv.invite = invite_
    threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
    return srv


def wait_invite(srv):
    """Serve until the code is used, expired or out of tries, then close the port. -> which of those."""
    try:
        while not (why := srv.invite.over()):
            time.sleep(0.05)
        return why
    finally:
        srv.shutdown()
        srv.server_close()


def hub_name():
    """What people call this hub: the name of the hub machine."""
    try:
        return json.loads((core.hub_dir() / "worker.json").read_text(encoding="utf-8-sig"))["name"]
    except (OSError, ValueError, KeyError, TypeError):
        return socket.gethostname()


def new_invite(api_key=None, addrs=None):
    """A fresh code and everything it hands over -> (code, Invite, SHA-256 of join.ps1 for the join line)."""
    files, sha = join_files()
    code = f"{secrets.randbelow(10 ** 8):08d}"
    try:  # not 4222 in an app that was started with --port-base
        nats_port = urlsplit(core.hub_record()["url"]).port or NATS_PORT
    except (OSError, ValueError, KeyError):
        nats_port = NATS_PORT
    return code, Invite(code, core._token(), (core.hub_dir() / "hub-cert.pem").read_text(), files=files,
                        api_key=api_key, addrs=core.addresses() if addrs is None else addrs, name=hub_name(),
                        nats_port=nats_port), sha


def invite(host=None, port=PAIR_PORT, give_api_key=False):
    """The `invite` command, on the hub machine only: make a code and wait for one machine to use it."""
    directory = core.hub_dir()
    if core.read("host.json").get("retired"):
        sys.exit("this machine is not the host of the hub any more: invite from the machine that took over")
    if not (directory / "hub-key.pem").is_file():
        sys.exit(f"this is not the hub machine: no {directory / 'hub-key.pem'} (run host-setup on the hub)")
    host = host or core.lan_ip()
    if not host:
        sys.exit("no LAN address on this machine (or pass --host <ip>)")
    api_key = None
    if give_api_key:  # the file gateway/router.py reads
        key_file = Path(os.environ.get("AI_ROUTER_KEY_FILE") or directory / "router-key.txt")
        try:
            api_key = key_file.read_text(encoding="utf-8-sig").strip()
        except (OSError, ValueError):
            pass
        if not api_key:
            sys.exit(f"router key file missing or empty: {key_file}")
    code, inv, sha = new_invite(api_key)
    try:
        srv = open_invite(inv, host, port)
    except OSError as e:
        sys.exit(f"cannot listen on {host}:{port} (is another invite running?): {e}")
    until = time.strftime("%H:%M", time.localtime(time.time() + TTL))
    print(f"On the new machine, paste this line into Command Prompt or PowerShell (valid until {until}, one machine):"
          f"\n\n{join_line(host, port, code, sha)}\n\n"
          "Until then it is as good as a password: send it only to yourself.\n"
          f"Or the old way: code {code[:4]}-{code[4:]} for .\\pair.ps1 (hub not found: -HubHost {host})"
          + ("\nThis line also hands over the router key." if api_key else ""), flush=True)
    try:
        why = wait_invite(srv)
    except KeyboardInterrupt:
        why = "cancelled"
    print({"paired": f"paired with {inv.peer}. Not your machine? Change the token: "
                     "python -m hub host-setup --new-token",
           "expired": "expired: run invite.ps1 again for a new code",
           "exhausted": "too many tries: the code is dead, run invite.ps1 again"}.get(why, why), flush=True)


# ---- the new machine's side ----

def _resolve(name):
    """core.resolve with a deadline -> IP or None."""
    found = []

    def go():
        try:
            found.append(core.resolve(name))
        except OSError:
            pass
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(RESOLVE_TIMEOUT)
    return found[0] if found else None


def _post(conn, path, obj):
    conn.request("POST", path, json.dumps(obj), {"Content-Type": "application/json"})
    r = conn.getresponse()
    return r.status, json.loads(r.read(65536))


def join(code, host=None, port=PAIR_PORT, replace=lambda: False):
    """The new machine's side of pairing -> {"hub": its name or address, "ip", "router_key": whether one was saved}.
    Raises core.HubError. Writes nothing unless the other side proved that it knows the code, and asks replace()
    before this machine leaves another hub."""
    token_file, saved = core.token_path(), core.hub_dir() / "hub.json"
    code = re.sub(r"[\s-]", "", code)
    if not re.fullmatch(r"[0-9]{8}", code):
        raise core.HubError("refused", "the code is 8 digits: nothing changed")
    name = host or core.HUB_NAME
    hint = (f"cannot reach the hub at {name}:{port}. Is invite.ps1 running on the hub? "
            "Otherwise run: .\\pair.ps1 -HubHost <IP of the hub machine>." + MAYBE_TAKEN)
    ip = _resolve(name)
    if not ip:
        raise core.HubError("not_found", hint)
    conn = http.client.HTTPConnection(ip, port, timeout=5)
    side = SPAKE2_A(code.encode(), **SIDES)
    try:
        conn.connect()
        status, reply = _post(conn, "/pair/start", {"msg": base64.b64encode(side.start()).decode()})
        if status == 200:
            box = Fernet(_fernet_key(side.finish(base64.b64decode(reply["msg"]))))
            status, reply = _post(conn, "/pair/finish", {"id": reply["id"], "proof": box.encrypt(b"pair").decode()})
    except OSError:
        raise core.HubError("not_found", hint)
    except Exception:
        raise core.HubError("bad_answer", "unexpected answer from the hub: nothing changed")
    finally:
        conn.close()
    if status != 200:
        raise core.HubError("refused", "refused: wrong code, or the code is used up or expired: nothing changed."
                            + MAYBE_TAKEN)
    try:  # only a side that knows the code can produce this
        got = json.loads(box.decrypt(reply["data"].encode()))
        token, cert, nats_port = got["token"], got["cert"], int(got["port"])
        ssl.create_default_context(cadata=cert)
        api_key = got.get("api_key")  # hubs that do not send one stay fine
        assert token and isinstance(token, str) and isinstance(api_key or "", str)
    except Exception:
        raise core.HubError("bad_answer", "the machine that answered does not know the code: nothing changed")
    cert_file = core.hub_dir() / "hub-cert.pem"
    # another hub = neither its token nor its certificate; the same hub again is not worth a question
    if (token_file.exists() and token_file.read_text(encoding="utf-8-sig").strip() != token
            and not (cert_file.exists() and cert_file.read_text(encoding="utf-8-sig").split() == cert.split())):
        if not replace():
            raise core.HubError("other_hub", "nothing changed")
    core.hub_dir().mkdir(parents=True, exist_ok=True)
    _lock(core.hub_dir())
    _write(token_file, token.encode())
    _write(cert_file, cert.encode())
    if api_key:
        _write(core.hub_dir() / "router-key.txt", api_key.encode())
    # the hub's name, so a moved hub is found again; the address for networks where the name does not resolve
    record = {"url": f"tls://{core.HUB_NAME}:{nats_port}", "ip": ip}
    if addrs := core._hosts(got.get("addrs")):  # and the hub's other addresses, to reach it from outside
        from . import identity
        record.update(hub_id=identity.hub_id(), addrs=addrs)
    _write(saved, json.dumps(record).encode())  # last: it switches the machine over
    hub = got.get("name") if isinstance(got.get("name"), str) else None
    return {"hub": hub or ip, "ip": ip, "router_key": bool(api_key)}


def pair(host=None, port=PAIR_PORT, code=None, ask=input):
    """The `pair` command."""
    def replace():
        try:
            yes = ask("This machine belongs to another hub. Move it to this one? [y/N] ").strip().lower()
        except EOFError:
            yes = ""
        return yes in ("y", "yes")
    try:
        got = join(code or ask("Pairing code shown by invite.ps1: "), host, port, replace)
    except core.HubError as e:
        sys.exit(str(e))
    if got["router_key"]:
        print(f"the router key was saved in {core.hub_dir() / 'router-key.txt'}")
    print(f"paired with the hub at {got['ip']}")
    if os.environ.get("AI_HUB_URL"):
        print("AI_HUB_URL is set on this machine and still wins over the pairing. To remove it:\n"
              "  [Environment]::SetEnvironmentVariable('AI_HUB_URL', $null, 'User'); Remove-Item Env:AI_HUB_URL")
