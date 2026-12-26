"""A throwaway nats-server set up by host-setup, and a fake server that records what a client sends it."""
import contextlib, shutil, socket, subprocess, threading, time

import pytest

from hub import pairing

TOKEN = "tls-test-token-do-not-leak"


def need_nats():
    if not shutil.which("nats-server"):
        pytest.skip("no nats-server")


def make_hub(directory, port, listen="127.0.0.1"):
    """nats.conf in `directory` + host-setup -> the conf path."""
    conf = directory / "nats.conf"
    conf.write_text(f'listen: {listen}:{port}\nauthorization {{ token: "{TOKEN}" }}\n', encoding="utf-8")
    pairing.host_setup(conf, directory, nats_port=port)
    return conf


@contextlib.contextmanager
def nats_server(conf, host, port):
    need_nats()
    p = subprocess.Popen(["nats-server", "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                socket.create_connection((host, port), 0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        assert p.poll() is None, "nats-server did not start"
        yield p
    finally:
        p.kill()
        p.wait()


class Impostor:
    """Speaks the NATS greeting. tls_context None: a server without TLS; else offers TLS with that certificate."""

    def __init__(self, tls_context=None):
        self.ctx, self.got, self.clients = tls_context, bytearray(), 0

    def __enter__(self):
        self.s = socket.create_server(("127.0.0.1", 0))
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def _accept(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        self.clients += 1
        extra = b',"tls_available":true' if self.ctx else b""
        with c, contextlib.suppress(OSError):
            c.settimeout(3)
            c.sendall(b'INFO {"server_id":"x","version":"2.10.0","max_payload":1048576,"auth_required":true'
                      + extra + b"}\r\n")
            if self.ctx:
                c = self.ctx.wrap_socket(c, server_side=True)
            while data := c.recv(4096):
                self.got += data
                if b"PING" in data:
                    c.sendall(b"PONG\r\n")

    def __exit__(self, *exc):
        self.s.close()


JOIN_TEMPLATE = ('param([string]$Hub, [string]$Code, [int]$Port = 8132)\n'
                 '"$Hub|$Code|$Port|__ZIP_SHA256__" | Set-Content -Path $env:JOIN_OUT -Encoding ascii\n')


def fake_repo(root, join=JOIN_TEMPLATE):
    """A small git checkout for `invite` to pack: tracked code, an untracked stranger, docs, a join.ps1."""
    for name, text in {"hub/a.py": "a = 1\n", "adapters/x.py": "x = 1\n", "pair.ps1": "pair\n",
                       "requirements.txt": "r\n", "README.md": "secret path\n", "docs/api.md": "d\n",
                       "join.ps1": join}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8-sig" if name == "join.ps1" else "utf-8")
    for args in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    (root / "hub" / "stranger.py").write_text("TOKEN = 'untracked'\n")
    return root
