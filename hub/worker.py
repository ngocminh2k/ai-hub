"""Worker: serves adapters over request/reply (queue group) and JetStream pull, heartbeats to the registry."""
import argparse, asyncio, base64, importlib, os, pkgutil, re, socket, sys, tempfile, time, uuid
from pathlib import PurePath
from nats.js.api import ConsumerConfig
from nats.errors import TimeoutError as NatsTimeout
from . import core, files, vram as gpu

MARGIN = 500  # MB that must stay free on top of what a model declares (adapter.vram_mb)
WAIT = 1      # seconds between looks at a queue this worker cannot or need not serve now
HOLD = 3      # before loading for a job: wait that many WAITs more on a full GPU than on an empty one
# How audio/video files start (after any zero padding): RIFF/AIFF/FLAC/Ogg/ID3/WavPack/APE/CAF/AU/Matroska/ASF, MP4, MP3/AAC.
MEDIA = re.compile(rb"\0*(RIFF|RF64|FORM|fLaC|OggS|ID3|wvpk|MAC |caff|\.snd|\x1aE\xdf\xa3|0&\xb2u|\xff[\xe0-\xfd])"
                   rb"|\0.{3}(ftyp|moov|mdat|wide|free)", re.DOTALL)
# Folders in an error message: from a drive letter on, or the tail of a path that was cut short. {0,255}: a client can
# get a long text in here, and an unbounded match takes quadratic time.
FOLDER = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]+(?:[^\\/:*?\"<>|\r\n]+[\\/]+)*|(?:[^\s'\"\\]{0,255}\\+){2,}")


def check_media(data):
    """ffmpeg opens a playlist by its content, whatever its name, and with it other files of this machine."""
    if not MEDIA.match(data):
        raise ValueError("not an audio or video file")


class Worker:
    def __init__(self, nc, machine, adapters, concurrency=1, hb=10, reg=core.REG, vram=gpu.measure):
        self.nc, self.machine, self.reg, self.hb, self.vram = nc, machine, reg, hb, vram
        self.ad = {a.capability: a for a in adapters}
        self.sem = {c: asyncio.Semaphore(concurrency) for c in self.ad}  # 1 = single GPU
        self.tasks, self.slots = [], concurrency
        self.running = dict.fromkeys(self.ad, 0)  # jobs holding a slot
        self.used = dict.fromkeys(self.ad, 0.0)   # end of the last job: the longest idle is unloaded first
        self.pulling = set()                      # loaded models about to take a job: not to be unloaded
        self.load = asyncio.Lock()                # one model loads at a time on this GPU
        self.cpu_warned = set()                   # loads on CPU already reported

    async def _fetch(self, key):
        """Job file from the hub -> local temp file (same extension)."""
        try:
            data = await files.get(self.nc, key)
        except Exception as e:
            raise RuntimeError(f"could not fetch file {key}: {type(e).__name__}") from e
        check_media(data)
        fd, path = tempfile.mkstemp(suffix=PurePath(key).suffix)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return path

    async def _do(self, cap, req):
        t, tmp = time.time(), None
        try:
            async with self.sem[cap]:
                self.running[cap] += 1
                try:
                    payload = dict(req.get("payload") or {})
                    if key := payload.pop("audio_obj", None):
                        tmp = payload["audio_path"] = await self._fetch(key)
                    if payload.get("audio_b64") is not None:
                        check_media(base64.b64decode(payload["audio_b64"]))
                    res = await self.ad[cap].run(req["action"], payload)
                finally:
                    self.running[cap] -= 1
                    self.used[cap] = time.monotonic()
            out = {"ok": True, "result": res}
        except Exception as e:  # report, never crash the worker
            out = {"ok": False, "error": FOLDER.sub("", f"{type(e).__name__}: {e}")}  # folders hold the Windows user name
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError as e:
                    print(f"temp file not removed: {tmp}: {e}", flush=True)
        await self._check_device(cap)
        return {**out, "machine": self.machine, "seconds": round(time.time() - t, 3)}

    async def _check_device(self, cap):
        """One warning per load when a model sits on the CPU of a machine that has an NVIDIA GPU."""
        if getattr(self.ad[cap], "device", None) != "cpu":
            self.cpu_warned.discard(cap)
        elif cap not in self.cpu_warned:
            self.cpu_warned.add(cap)
            if await self.vram():
                print(f"warning: {cap} loaded on cpu although this machine has an NVIDIA GPU", flush=True)

    async def _on_run(self, cap, msg):
        await msg.respond(core.enc(await self._do(cap, core.dec(msg.data))))

    async def _heartbeat(self):
        give = None
        while True:
            total, free = await self.vram() or (None, None)
            for cap, a in self.ad.items():
                try:  # one failed beat must not end the loop: the worker would look offline while it still serves
                    st = await a.state()
                    if st != "offline" and self.sem[cap].locked():  # loading for a job counts too
                        st = "busy"
                    device = getattr(a, "device", None)
                    if device is None:
                        self.cpu_warned.discard(cap)  # unloaded: the next load is a new one
                    await self.nc.publish(f"{self.reg}.announce", core.enc(
                        {"machine": self.machine, "capability": cap, "state": st,
                         "actions": getattr(a, "actions", []), "ts": time.time(),
                         "vram_total_mb": total, "vram_free_mb": free, "device": device}))
                except Exception as e:
                    print(f"heartbeat {cap} failed: {type(e).__name__}: {e}", flush=True)
            if free is not None and free < MARGIN:  # whoever took the memory: idle models give way
                if give is None or give.done():  # its own task: an unload that hangs must not stop the beats
                    if give:
                        self.tasks.remove(give)
                    give = asyncio.create_task(self._give_way())
                    self.tasks.append(give)
            await asyncio.sleep(self.hb)

    async def _give_way(self):
        try:
            for c in await self._idle():
                if not self._in_use(c):  # again: a job may have come during an earlier unload
                    await self._unload(c)
        except Exception as e:
            print(f"giving way failed: {type(e).__name__}: {e}", flush=True)

    async def _pull(self, cap, js, kv):
        sub = await js.pull_subscribe(core.job_subject(cap), durable=cap, config=ConsumerConfig(ack_wait=3600))
        while True:
            try:
                if self.sem[cap].locked() or await self.ad[cap].state() == "offline":
                    await asyncio.sleep(WAIT)
                elif (need := getattr(self.ad[cap], "vram_mb", None)) is None:
                    await self._take(cap, sub, kv, 2)
                elif not await self._take_if_room(cap, need, js, sub, kv):
                    await asyncio.sleep(WAIT)
            except Exception as e:  # one bad job or a hub hiccup must not end the loop
                print(f"{cap}: queue error: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(WAIT)

    async def _take(self, cap, sub, kv, timeout):
        """Fetch one job and run it. -> False when there was none."""
        try:
            (m,) = await sub.fetch(1, timeout=timeout)
        except NatsTimeout:
            return False
        job = core.dec(m.data)
        out = await self._do(cap, job)  # takes the adapter slot; result BEFORE ack
        await self._store(kv, job["id"], out)
        await m.ack()
        return True

    async def _waiting(self, js, cap):
        """-> (jobs never delivered, jobs delivered and not yet acked: running elsewhere or to be redelivered,
        deliveries so far)."""
        info = await js.consumer_info(core.STREAM, cap)
        return info.num_pending, info.num_ack_pending, info.delivered.consumer_seq

    async def _take_if_room(self, cap, need, js, sub, kv):
        """A model that declares VRAM: a loaded one just runs; loading one needs room and the load lock."""
        new, unacked, seq = await self._waiting(js, cap)
        if not (new or unacked):
            return False
        self.pulling.add(cap)  # before asking the state: nobody may unload it between the answer and the fetch
        try:
            if await self.ad[cap].state() == "ready":
                return await self._take(cap, sub, kv, 1)
        finally:
            self.pulling.discard(cap)
        if new:  # the emptier machine asks first; 1 WAIT at least, so that a loaded one wins
            # ponytail: also waits when no other machine has this model; loading takes far longer than this
            total, free = await self.vram() or (1, 0)  # cannot measure: as if full
            await asyncio.sleep(WAIT * (1 + HOLD * (1 - free / total)))
        async with self.load:  # held to the end of the job: adapters do not say when loading is over
            seen, (new, unacked, now) = new, await self._waiting(js, cap)  # again: the waits can be long
            if seen and now - seq >= seen:  # all jobs seen then are taken: a later one gets its own wait
                return False
            if (not (new or unacked) or self.sem[cap].locked() or await self.ad[cap].state() == "ready"  # by a request
                    or not await self._room(cap, need, unload=new > 0)):
                return False
            return await self._take(cap, sub, kv, 1 if new else 0.1)  # a long open pull would get the next new job

    def _in_use(self, cap):
        return self.running[cap] > 0 or self.sem[cap].locked() or cap in self.pulling

    async def _idle(self, skip=None):
        """Idle models that declare VRAM and can be unloaded, the longest idle first."""
        idle = []
        for c, a in self.ad.items():
            if c != skip and getattr(a, "vram_mb", None) is not None and hasattr(a, "unload"):
                try:  # one broken model must not keep the others loaded
                    if await a.state() == "ready":
                        idle.append(c)
                except Exception as e:
                    print(f"{c}: state failed: {type(e).__name__}: {e}", flush=True)
        return sorted((c for c in idle if not self._in_use(c)), key=self.used.get)

    async def _room(self, cap, need, unload):
        """True when `need` MB plus the margin are free, after unloading idle models if that can get there."""
        want = need + MARGIN
        v = await self.vram()
        if v is None or v[1] >= want:  # cannot measure: do not block
            return True
        if not unload:
            return False
        idle = await self._idle(skip=cap)
        if v[1] + sum(self.ad[c].vram_mb for c in idle) < want:
            return False
        for c in idle:
            if self._in_use(c):
                continue
            await self._unload(c)
            v = await self.vram()
            if v is None or v[1] >= want:
                return True
        return False

    async def _unload(self, cap):
        for _ in range(self.slots):
            await self.sem[cap].acquire()  # all free (checked by the caller), so this does not wait
        try:
            await self.ad[cap].unload()
            self.cpu_warned.discard(cap)
        except Exception as e:
            print(f"{cap}: unload failed: {type(e).__name__}: {e}", flush=True)
        finally:
            for _ in range(self.slots):
                self.sem[cap].release()

    async def _store(self, kv, jid, out):
        try:
            await kv.put(jid, core.enc(out))
        except Exception as e:  # e.g. result over the NATS message limit: say so instead
            await kv.put(jid, core.enc({**{k: out[k] for k in ("machine", "seconds")}, "ok": False,
                                        "error": f"could not store the result: {type(e).__name__}: {e}"}))

    async def start(self):
        js, kv = await core.jetstream(self.nc)
        self.subs = []
        for cap in self.ad:
            async def cb(msg, cap=cap):
                self.tasks.append(asyncio.create_task(self._on_run(cap, msg)))
            self.subs.append(await self.nc.subscribe(core.run_subject(cap), queue=cap, cb=cb))
            self.tasks.append(asyncio.create_task(self._pull(cap, js, kv)))
        self.tasks.append(asyncio.create_task(self._heartbeat()))
        await self.nc.flush()

    async def stop(self):
        for s in self.subs:
            await s.unsubscribe()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.nc.close()  # also drops any pending pull request server-side


def installed():
    """{module name: adapter} for every adapter in adapters/ whose model is on this machine (state() is not
    "offline"). Behind --adapters auto; join.ps1 asks it too, so it is synchronous."""
    import adapters
    found = {}
    for name in sorted(m.name for m in pkgutil.iter_modules(adapters.__path__) if not m.name.startswith("_")):
        try:
            a = importlib.import_module(f"adapters.{name}").Adapter()
            if asyncio.run(a.state()) != "offline":
                found[name] = a
        except Exception as e:  # e.g. a library of that model is missing: the others still run
            print(f"adapter {name} skipped: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    return found


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--machine", default=socket.gethostname())
    ap.add_argument("--adapters", required=True, help="comma list: module names in adapters/, or auto")
    ap.add_argument("--concurrency", type=int, default=1)
    a = ap.parse_args()
    if a.adapters == "auto":
        ads = list((await asyncio.to_thread(installed)).values())  # a thread: it runs its own event loops
        if not ads:
            sys.exit("no model installed on this machine: nothing to run")
    else:
        ads = [importlib.import_module(f"adapters.{n}").Adapter() for n in a.adapters.split(",")]
    nc = await core.connect()
    w = Worker(nc, a.machine, ads, a.concurrency)
    await w.start()
    print(f"worker {a.machine} up: {[x.capability for x in ads]}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())




