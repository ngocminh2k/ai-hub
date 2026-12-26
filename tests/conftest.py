"""No test may read the real GPU, the real ~/.nats-lan or send an mDNS query on the real LAN
or look a .local name up: the real hub answers to ai-hub.local."""
import socket
import sys

import pytest

from hub import core, vram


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
