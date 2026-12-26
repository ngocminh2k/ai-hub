"""The job API against a real NATS server, so the in-memory fake cannot drift from it.
Only runs when AI_HUB_URL names a throwaway server on localhost: it queues jobs and uses the live registry subjects."""
import asyncio, json, os, threading, time
from urllib.parse import urlsplit

import pytest

from fakes import call, serve
from test_router import AUTH, KEY
import router
from hub import core
from hub.registry import Registry
from hub.worker import Worker

URL = urlsplit(os.environ.get("AI_HUB_URL", ""))
pytestmark = pytest.mark.skipif(URL.hostname != "127.0.0.1" or URL.port == 4222,
                                reason="needs AI_HUB_URL = a throwaway nats-server on 127.0.0.1")
CAP = "httptest"


class Echo:
    capability = CAP
    actions = ["read"]

    async def state(self):
        return "ready"

    async def run(self, action, payload):
        if "size" in payload:
            return {"blob": "x" * payload["size"]}
        with open(payload["audio_path"], "rb") as f:
            return {"bytes": len(f.read())}


def test_job_api_end_to_end(monkeypatch):
    monkeypatch.setattr(router, "KEY", KEY)
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    do = lambda coro: asyncio.run_coroutine_threadsafe(coro, loop).result(20)

    async def start():
        try:
            nc = await asyncio.wait_for(core.connect(), 5)
        except Exception:
            return None
        await Registry(nc).start()
        worker = Worker(await core.connect(), "m1", [Echo()], hb=0.2)
        await worker.start()
        await asyncio.sleep(0.5)
        return nc, worker

    started = do(start())
    if not started:
        loop.call_soon_threadsafe(loop.stop)
        pytest.skip("NATS server unreachable")
    nc, worker = started
    try:
        with serve(router.H) as port:
            def req(method, path, body=None):
                code, _, raw = call(port, method, path, body, AUTH)
                return code, json.loads(raw)

            def result(jid):
                for _ in range(100):
                    out = req("GET", f"/v1/jobs/{jid}")[1]
                    if out["status"] != "queued":
                        return out
                    time.sleep(0.1)
                raise AssertionError("job stayed queued")

            code, out = req("POST", "/v1/files?name=a.wav", b"RIFF" + os.urandom(2_999_996))
            assert code == 201
            code, job = req("POST", "/v1/jobs", {"model": CAP, "file": out["id"]})
            assert code == 202 and result(job["id"])["result"] == {"bytes": 3_000_000}

            assert req("POST", "/v1/jobs", {"model": CAP, "file": "0" * 24 + ".wav"})[0] == 422
            assert req("GET", "/v1/jobs/" + "0" * 32)[0] == 404

            job = req("POST", "/v1/jobs", {"model": CAP, "input": {"size": nc.max_payload}})[1]
            out = result(job["id"])
            assert out["status"] == "failed" and "MaxPayloadError" in out["error"]

            do(worker.stop())  # the registry still lists it for 30 s; jobs now wait
            codes = [req("POST", "/v1/jobs", {"model": CAP})[0] for _ in range(11)]
            assert codes == [202] * 10 + [429]
    finally:
        async def cleanup():
            js = nc.jetstream()
            await js.delete_consumer(core.STREAM, CAP)
            await js.purge_stream(core.STREAM, subject=core.job_subject(CAP))
            await nc.close()
        do(cleanup())
        loop.call_soon_threadsafe(loop.stop)
