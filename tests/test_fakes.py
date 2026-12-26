"""Self-check of the test doubles in fakes.py."""
import asyncio, http.client, json

from fakes import FakeNC, FakeUpstream
from hub import cli, core


def test_fake_upstream_records_and_streams():
    with FakeUpstream() as up:
        up.on("POST", "/x", status=201, chunks=[b"data: 1\n\n", b"data: 2\n\n"], headers={"X-Y": "z"})
        c = http.client.HTTPConnection("127.0.0.1", up.port, timeout=5)
        c.request("POST", "/x?q=1", b"abc", {"Authorization": "Bearer k"})
        r = c.getresponse()
        assert (r.status, r.getheader("X-Y"), r.read()) == (201, "z", b"data: 1\n\ndata: 2\n\n")
        req = up.requests[0]
        assert (req.method, req.path, req.headers["authorization"], req.body) == ("POST", "/x?q=1", "Bearer k", b"abc")


def test_fake_nc_answers_registry_and_d3():
    nc = FakeNC(rows=[FakeNC.row("d3", "ready")], d3={"a": 1})

    async def go():
        rows = core.dec((await nc.request(f"{core.REG}.list", b"", timeout=1)).data)
        out = await cli.run(nc, "d3", "systemone", {"q": 1}, False, 1)
        return rows, out

    rows, out = asyncio.run(go())
    assert rows[0]["capability"] == "d3" and out["result"] == {"a": 1} and nc.sent == [{"q": 1}]


def test_fake_nc_never_connects():
    async def go():
        await asyncio.wait_for(FakeNC(never=True).connect(), 0.1)

    try:
        asyncio.run(go())
    except TimeoutError:
        return
    raise AssertionError("connected")
