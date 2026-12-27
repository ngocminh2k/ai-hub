"""No test may read the real GPU, the real ~/.nats-lan or send an mDNS query on the real LAN
or look a .local name up: the real hub answers to ai-hub.local."""
import socket
import sys

import pytest

from hub import core, vram

# every http.server asks this for the name of its address: tens of seconds on some Macs. The product's servers do not,
# and tests/test_d3.py and tests/test_pairing.py watch that
socket.getfqdn = lambda name="": name


def pytest_terminal_summary(terminalreporter):
    """Many tests play several machines, each with an address of its own: 127.0.0.1 to 127.0.0.9."""
    if sys.platform == "darwin":
        try:
            socket.create_server(("127.0.0.2", 0)).close()
        except OSError:
            terminalreporter.write_line("127.0.0.2 to 127.0.0.9 are missing here, so tests that play several machines "
                                        "fail. Until the next restart of this Mac: for i in 2 3 4 5 6 7 8 9; do "
                                        "sudo ifconfig lo0 alias 127.0.0.$i; done", red=True)


@pytest.fixture(autouse=True)
def no_real_gpu(monkeypatch):
    monkeypatch.setattr(vram, "CMD", ["no-such-nvidia-smi"])
    monkeypatch.setattr(vram, "apple", lambda: False)


@pytest.fixture(autouse=True)
def fresh_router():
    """The gateway keeps its connection to the hub and 9router's lists: not from one test into the next."""
    yield
    if gateway := sys.modules.get("d3_gateway"):
        gateway.LINK.close()
    if router := sys.modules.get("router"):
        router._nine_cache = None


@pytest.fixture(autouse=True)
def isolated_hub(monkeypatch, tmp_path_factory):
    d = tmp_path_factory.mktemp("nats-lan")
    monkeypatch.setattr(core, "hub_dir", lambda: d, raising=False)
    monkeypatch.setattr(core, "mdns_query", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(core, "_good", {}, raising=False)  # addresses remembered by an earlier test
    monkeypatch.setenv("AI_HUB_TAILSCALE", "no-such-tailscale")  # also reaches the processes a test starts
    return d


@pytest.fixture(autouse=True)
def no_real_local_names(monkeypatch):
    real = socket.getaddrinfo

    def guarded(host, *a, **kw):
        name = host.decode() if isinstance(host, bytes) else host or ""
        if name.rstrip(".").lower().endswith(".local"):
            raise socket.gaierror(socket.EAI_NONAME, "no .local lookups in tests")
        return real(host, *a, **kw)
    monkeypatch.setattr(socket, "getaddrinfo", guarded)
