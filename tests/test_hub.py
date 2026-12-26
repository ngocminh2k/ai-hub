import asyncio, pytest, uuid
from hub import core, cli
from hub.registry import Registry
from hub.worker import Worker

# Own names per run: two runs on one hub otherwise answer each other's requests and take each other's jobs.
RUN = uuid.uuid4().hex[:8]
REG = f"ai.test.registry.{RUN}"  # and keep clear of a live registry
CAP, FILE_CAP = f"fake-{RUN}", f"fakefile-{RUN}"


class Fake:
    capability = CAP
    actions = ["echo"]

    def __init__(self, delay=0):
        self.delay = delay

    async def state(self):
        return "ready"

    async def run(self, action, payload):
        await asyncio.sleep(self.delay)
        return {"echo": payload}


def hub(coro):
    async def go():
        try:
            nc = await asyncio.wait_for(core.connect(), 5)
        except Exception:
            pytest.skip("NATS server unreachable")
        try:
            await coro(nc)
        finally:
            await nc.close()
    asyncio.run(go())


async def worker(name, hb=0.2):
    w = Worker(await core.connect(), name, [Fake(0.05)], hb=hb, reg=REG)
    await w.start()
    return w


async def rows(nc):
    return core.dec((await nc.request(f"{REG}.list", b"", timeout=2)).data)


def test_heartbeat_in_registry():
    async def t(nc):
        r = Registry(nc, reg=REG); await r.start()
        w = await worker("m1"); await asyncio.sleep(0.5)
        assert [(x["machine"], x["capability"], x["state"]) for x in await rows(nc)] == [("m1", CAP, "ready")]
        await w.stop()
    hub(t)


def test_request_reply():
    async def t(nc):
        w = await worker("m1")
        out = await cli.run(nc, CAP, "echo", {"a": 1}, queue=False, timeout=3)
        assert out["ok"] and out["result"] == {"echo": {"a": 1}} and out["machine"] == "m1"
        await w.stop()
    hub(t)


def test_two_workers_share_load():
    async def t(nc):
        ws = [await worker("m1"), await worker("m2")]
        got = {(await cli.run(nc, CAP, "echo", {}, False, 3))["machine"] for _ in range(10)}
        assert got == {"m1", "m2"}
        for w in ws: await w.stop()
    hub(t)


def test_queued_job_done_after_worker_starts():
    async def t(nc):
        js, kv = await core.jetstream(nc)
        task = asyncio.create_task(cli.run(nc, CAP, "echo", {"q": 1}, queue=True, timeout=15))
        await asyncio.sleep(1)  # job waits in the stream, no worker yet
        w = await worker("m1")
        out = await task
        assert out["ok"] and out["result"] == {"echo": {"q": 1}}
        await w.stop()
        await js.delete_consumer(core.STREAM, CAP)  # test cleanup
    hub(t)


def test_silent_worker_goes_offline():
    async def t(nc):
        r = Registry(nc, ttl=1, reg=REG); await r.start()
        w = await worker("m1"); await asyncio.sleep(0.5)
        await w.stop(); await asyncio.sleep(1.5)
        assert [x["state"] for x in await rows(nc)] == ["offline"]
    hub(t)


def test_file_roundtrip_object_store(tmp_path):
    import os
    from hub import files
    data = os.urandom(300_000)  # > one chunk
    f = tmp_path / "x.mp4"
    f.write_bytes(data)

    async def go(nc):
        k = await files.put(nc, f)
        try:
            assert k.endswith(".mp4") and await files.get(nc, k) == data
        finally:
            await files.delete(nc, k)
    hub(go)


class FileReader(Fake):
    capability = FILE_CAP
    actions = ["read"]

    async def run(self, action, payload):
        import hashlib
        data = open(payload["audio_path"], "rb").read()
        return {"sha": hashlib.sha256(data).hexdigest(), "ext": payload["audio_path"][-4:]}


def test_queued_job_reads_the_uploaded_file(tmp_path):
    import hashlib, os
    from hub import files
    data = b"RIFF" + os.urandom(3_000_000)  # many chunks
    f = tmp_path / "x.wav"
    f.write_bytes(data)

    async def t(nc):
        js, kv = await core.jetstream(nc)
        key = await files.put(nc, f)
        w = Worker(await core.connect(), "m1", [FileReader()], reg=REG)
        await w.start()
        try:
            out = await cli.run(nc, FILE_CAP, "read", {"audio_obj": key}, queue=True, timeout=15)
            assert out["ok"] and out["result"] == {"sha": hashlib.sha256(data).hexdigest(), "ext": ".wav"}
        finally:
            await w.stop()
            await files.delete(nc, key)
            await js.delete_consumer(core.STREAM, FILE_CAP)
    hub(t)
