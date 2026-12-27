"""Worker: serves adapters, one line of jobs and direct calls per model (hub/line.py), heartbeats to the registry."""
import argparse, asyncio, base64, contextlib, importlib, ipaddress, os, pkgutil, re, shutil, statistics, sys, tempfile
import time, uuid
from collections import deque
from functools import partial
from pathlib import Path, PurePath
from nats.js.api import ConsumerConfig
from nats.errors import TimeoutError as NatsTimeout
from . import appchannel, core, files, handover, identity, models, serve, vram as gpu
from .line import OLD, Line, caller

MARGIN = 500  # MB that must stay free on top of what a model declares (adapter.vram_mb)
WAIT = 1      # seconds between looks at a line this worker cannot or need not serve now
HOLD = 3      # before loading for a job: wait that many WAITs more on a full GPU than on an empty one
HOUR = 3600   # a model that is still busy with an answer nobody waits for keeps its place this long at most
CALL = 900    # a direct call that does not say how long its caller waits: as long as the gateway does
# How audio/video files start (after any zero padding): RIFF/AIFF/FLAC/Ogg/ID3/WavPack/APE/CAF/AU/Matroska/ASF, MP4, MP3/AAC.
MEDIA = re.compile(rb"\0*(RIFF|RF64|FORM|fLaC|OggS|ID3|wvpk|MAC |caff|\.snd|\x1aE\xdf\xa3|0&\xb2u|\xff[\xe0-\xfd])"
                   rb"|\0.{3}(ftyp|moov|mdat|wide|free)", re.DOTALL)
# Folders in an error message: from a drive letter on, or the tail of a path that was cut short. {0,255}: a client can
# get a long text in here, and an unbounded match takes quadratic time.
FOLDER = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]+(?:[^\\/:*?\"<>|\r\n]+[\\/]+)*|(?:[^\s'\"\\]{0,255}\\+){2,}")


TAILNET = ipaddress.ip_network("100.64.0.0/10")  # the addresses Tailscale gives out
OS = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def via(nc):
    """"tailscale" or "lan": by the address this connection really goes to."""
    writer = getattr(getattr(nc, "_transport", None), "_io_writer", None)  # private, as core._connect_command
    peer = writer.get_extra_info("peername") if writer else None
    return "tailscale" if peer and ipaddress.ip_address(peer[0]) in TAILNET else "lan"


def disk_free_mb(folder):
    """Free space where `folder` is or will be, or None."""
    folder = Path(folder)
    try:
        return shutil.disk_usage(next(p for p in (folder, *folder.parents) if p.exists())).free >> 20
    except (OSError, StopIteration):
        return None


def check_media(data):
    """ffmpeg opens a playlist by its content, whatever its name, and with it other files of this machine."""
    if not MEDIA.match(data):
        raise ValueError("not an audio or video file")


class Slot:
    """One model of a worker: what runs it, and everything that goes when it is taken out."""

    def __init__(self, key, adapter, concurrency):
        self.key, self.adapter, self.name = key, adapter, adapter.capability
        self.install = key if key != self.name else None  # None: an old adapter, known by its name
        self.sem = asyncio.Semaphore(concurrency)  # 1 = single GPU
        self.running = 0         # jobs holding a slot of the semaphore
        self.pulling = 0         # loops about to take a job: a loaded model is not to be unloaded
        self.runs = deque(maxlen=20)       # seconds each of the last jobs took
        self.line = self.old = None        # once open: its Line; the queue of older routers, only for an old adapter
        self.subs, self.tasks = [], set()  # subscriptions; the tasks that take and run its jobs
        self.gone = False        # being removed: takes no new job
        self.waiting = set()     # its loops that wait for a turn to load, holding no job
        self.rest = 0            # it needs the whole card and did not get in: the others go first until then

    def sole(self):
        """True when no other machine has this installed model: there is nobody to leave a job to."""
        return bool(self.install and getattr(self.adapter, "sole", False))

    def keep(self, task):
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)


class Worker:
    def __init__(self, nc, machine, adapters, concurrency=1, hb=10, reg=core.REG, vram=gpu.measure, home=None,
                 report=None):
        """home: the folder of this machine's worker.json, whose id and name are used; `machine` is not. Without it
        the worker is like an old one: known by `machine`, no machine heartbeat, nothing to change from elsewhere.
        report(job id, model): a context manager held while that job runs."""
        self.nc, self.machine, self.reg, self.hb, self.vram = nc, machine, reg, hb, vram
        self.report = report or (lambda jid, model: contextlib.nullcontext())
        self.draining, self.js, self.kv = False, None, None  # told to stop; the hub's streams, once started
        self.home, self.me, self.id, self.changes, self.card, self.lock = home, None, None, None, None, None
        self.run_id, self.ram, self.subs = uuid.uuid4().hex, gpu.ram_mb() if home else None, []
        self.tasks, self.concurrency = [], concurrency
        self.load = asyncio.Lock()                # one model loads at a time on this GPU
        self.whole = None                         # the Slot that waits for the whole card: no other one starts a job
        self.cpu_warned = set()                   # loads on CPU already reported
        self.installer = None                     # of a machine with a worker.json, once started
        # key -> Slot. The key is the install id of a model installed by the hub, else the adapter's name; its line is
        # named by it
        self.slots, self.used = {}, {}            # used: end of the last job, the longest idle is unloaded first
        for a in adapters:
            self._slot(getattr(a, "install_id", None) or a.capability, a)

    @property
    def ad(self):
        return {k: s.adapter for k, s in self.slots.items()}

    @property
    def sem(self):
        return {k: s.sem for k, s in self.slots.items()}

    def _slot(self, key, adapter):
        if key in self.slots:
            raise ValueError(f"{key} is served already")
        self.slots[key], self.used[key] = Slot(key, adapter, self.concurrency), 0.0
        return self.slots[key]

    async def add(self, key, adapter):
        """Serve one more model, without a restart."""
        if key != adapter.capability and adapter.capability in self.slots:  # the installed one is the model now
            print(f"{adapter.capability}: the installed model takes the place of the old adapter", flush=True)
            await self.remove(adapter.capability)
        slot = self._slot(key, adapter)  # complete before anything can reach it
        if self.js:
            await self._open(slot)
            await self.nc.flush()

    async def remove(self, key):
        """Take one model out while the others go on: no new job, the running ones end, then it is unloaded."""
        slot = self.slots.get(key)
        if not slot or slot.gone:
            return
        slot.gone = True
        await self._deaf([slot])
        for t in slot.waiting:  # that turn comes after other models' jobs
            t.cancel()
        if slot.line:
            await asyncio.wait(self._closing(slot))
            await slot.line.stop()  # what waits in it is for another machine, or for later
        if slot.old:
            await slot.old.unsubscribe()
        if hasattr(slot.adapter, "unload"):
            try:
                if await slot.adapter.state() != "loadable":
                    await self._unload(key)
            except Exception as e:
                print(f"{slot.name}: state failed: {type(e).__name__}: {e}", flush=True)
        del self.slots[key], self.used[key]
        self.cpu_warned.discard(key)

    async def _deaf(self, slots):
        """No more calls to these models. unsubscribe() would drop those the hub has sent already, without a word to
        whoever waits for the answer: drain() lets them in first, to be told."""
        async def end(s):
            try:
                await asyncio.wait_for(s.drain(), 2)
            except Exception:  # the hub is away. Without this the client would ask for calls again when it is back
                self.nc._remove_sub(s._id)
        await asyncio.gather(*(end(s) for slot in slots for s in slot.subs))
        for slot in slots:
            slot.subs = []

    async def _open(self, slot):
        """Let jobs reach this model."""
        async def run(msg):
            slot.keep(asyncio.create_task(self._on_run(slot, msg)))

        async def queued(msg):  # a job of the old queue, seen on its way there
            slot.line.changed.set()
        # the machine's id belongs to the worker with the lock: a second one on this PC is another machine to the line
        slot.line = Line(self.nc, slot.key, self.id if self.lock else self.run_id)
        await slot.line.start()
        if not slot.install:  # an installed one is reached by its install id only, never by its name
            slot.old = await self.js.pull_subscribe(core.job_subject(slot.key), durable=slot.key,
                                                    config=ConsumerConfig(ack_wait=HOUR))
            slot.subs.append(await self.nc.subscribe(core.job_subject(slot.key), cb=queued))
            slot.subs.append(await self.nc.subscribe(core.run_subject(slot.name), queue=slot.name, cb=run))
        else:
            slot.subs += await serve.open(self, slot)
        for _ in range(self.concurrency):
            slot.keep(asyncio.create_task(self._serve(slot)))

    def _closing(self, slot):
        """The model takes no new job (`gone` or `draining` is set) -> the tasks to wait for."""
        slot.line.changed.set()
        return {*slot.tasks, asyncio.create_task(slot.line.refuse())}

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
        """cap: the key of the model."""
        t, tmp, slot = time.time(), None, self.slots[cap]
        try:
            with self.report(req.get("id") or uuid.uuid4().hex, slot.name):  # a direct request has no id
                payload = dict(req.get("payload") or {})
                # the router refuses these from a client; anyone on the hub can put a job on the queue
                if slot.install and (bad := {"audio_path", "images_obj", "videos_obj"} & payload.keys()):
                    raise ValueError(f"a job may not set {sorted(bad)}")
                if key := payload.pop("audio_obj", None):
                    tmp = payload["audio_path"] = await self._fetch(key)
                if payload.get("audio_b64") is not None:
                    check_media(base64.b64decode(payload["audio_b64"]))
                res = await slot.adapter.run(req["action"], payload)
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
        return {**out, "machine": self.machine, **self._whoami(), "seconds": round(time.time() - t, 3)}

    def _whoami(self):
        return {"machine_id": self.id} if self.id else {}

    async def _check_device(self, cap):
        """One warning per load when a model sits on the CPU of a machine that has a GPU."""
        slot = self.slots.get(cap)
        if getattr(slot and slot.adapter, "device", None) != "cpu":
            self.cpu_warned.discard(cap)
        elif cap not in self.cpu_warned:
            self.cpu_warned.add(cap)
            if await self.vram():
                print(f"warning: {slot.name} loaded on cpu although this machine has a GPU", flush=True)

    async def _run(self, slot, job, answer):
        """Run a job and `await answer(its result)`. Its place is free again when the model is done, not before."""
        started = time.monotonic()
        async with slot.sem:
            slot.running += 1
            try:
                await answer(await self._do(slot.key, job))
                late = getattr(slot.adapter, "late", None)
                if late and not late.done():
                    print(f"{slot.name}: still busy with a job it was too slow for", flush=True)
                    if (await asyncio.wait({late}, timeout=HOUR))[0] and not late.cancelled():
                        late.exception()  # nobody waits for it: only so that asyncio does not complain
                slot.runs.append(time.monotonic() - started)
            finally:
                slot.running -= 1
                self.used[slot.key] = time.monotonic()

    async def _on_run(self, slot, msg):
        """A direct call: it waits in the line like a job, for this very machine."""
        req = core.dec(msg.data)
        if req.get("action") == "health":  # about now
            return await msg.respond(core.enc(await self._do(slot.key, req)))
        seconds = req.get("seconds")
        if not (isinstance(seconds, (int, float)) and 0 < seconds <= 86400):
            seconds = CALL
        try:
            if self.draining or slot.gone:
                raise core.HubError("stopping", "the machine is stopping")
            out = await slot.line.direct(req, caller(req.get("caller"), "unknown"), seconds)
        except core.HubError as e:
            out = {"ok": False, "error": str(e), "reason": e.reason}
        await msg.respond(core.enc(out))

    async def _identify(self):
        """Read worker.json again: it may have been changed on this machine, including a new id."""
        self.me = identity.load_worker(self.home)
        self.machine, self.id = self.me["name"], self.me["machine_id"]
        self.lock = self.lock or identity.hold(self.home)
        subject = f"ai.machine.{self.id}.set"
        if not self.lock or (self.changes and self.changes.subject == subject):
            return
        sub = await self.nc.subscribe(subject, cb=self._on_set)
        if self.changes:
            self.subs.remove(self.changes)
            await self.changes.unsubscribe()
        self.changes = sub
        self.subs.append(sub)

    async def _machine_beat(self, measured):
        """Said even with no model at all: this machine is part of the hub."""
        card = None
        if measured:
            self.card = self.card or await asyncio.to_thread(gpu.card)
            name, kind = self.card or ("GPU", "cuda")
            card = {"name": name, "type": kind, "total_mb": measured[0], "free_mb": measured[1]}
        await self.nc.publish(f"{self.reg}.machine", core.enc(
            {"v": 1, "id": self.id, "run_id": self.run_id, "name": self.machine, "os": OS,
             "version": identity.VERSION, "gpu": card, "ram_mb": self.ram,
             "disk_free_mb": disk_free_mb(self.me["models_dir"]), "accept_installs": self.me["accept_installs"],
             "via": via(self.nc), **(await self.installer.features() if self.installer else {"features": []})}))

    async def _on_set(self, msg):
        """A change from the management page: saved here first, then answered."""
        try:
            d = core.dec(msg.data)
            changes = {k: d[k] for k in ("name", "accept_installs") if k in d}
            if not (identity.valid_name(changes.get("name", "x"))
                    and isinstance(changes.get("accept_installs", True), bool)):
                raise ValueError("bad name or accept_installs")
            identity.save_worker(changes, self.home)
            await self._identify()
            await self._machine_beat(await self.vram())  # before the answer: the list is right when it arrives
        except Exception as e:
            print(f"change from the hub failed: {type(e).__name__}: {e}", flush=True)
            return await msg.respond(core.enc({"ok": False}))
        await msg.respond(core.enc({"ok": True, **changes}))
        await self._announce(await self.vram())  # the models under the new name

    async def _announce(self, measured):
        total, free = measured or (None, None)
        for key, slot in list(self.slots.items()):  # a copy: models come and go during the awaits
            a = slot.adapter
            try:  # one failed beat must not end the loop: the worker would look offline while it still serves
                st = await a.state()
                if st != "offline" and slot.sem.locked():  # loading for a job counts too
                    st = "busy"
                device = getattr(a, "device", None)
                if device is None:
                    self.cpu_warned.discard(key)  # unloaded: the next load is a new one
                if slot.gone:
                    continue
                await self.nc.publish(f"{self.reg}.announce", core.enc(
                    {"machine": self.machine, **self._whoami(), "capability": slot.name, "state": st,
                     "actions": getattr(a, "actions", []), "ts": time.time(),
                     "vram_total_mb": total, "vram_free_mb": free, "device": device,
                     "vram_mb": getattr(a, "vram_mb", None), "queue": 2,  # it has a Line
                     **({"run_seconds": round(statistics.median(slot.runs), 3)} if slot.runs else {}),
                     **({"install_id": slot.install} if slot.install else {})}))
            except Exception as e:
                print(f"heartbeat {slot.name} failed: {type(e).__name__}: {e}", flush=True)

    async def _heartbeat(self):
        give = None
        while True:
            measured = await self.vram()
            if self.home:
                try:
                    await self._identify()
                    if self.lock:
                        await self._machine_beat(measured)
                except Exception as e:
                    print(f"machine heartbeat failed: {type(e).__name__}: {e}", flush=True)
            await self._announce(measured)
            free = measured[1] if measured else None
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

    async def _nap(self, slot):
        """Until the next look at the line, or until it has something new."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(slot.line.changed.wait(), WAIT)

    async def _serve(self, slot):
        while not (self.draining or slot.gone):
            slot.line.changed.clear()  # before the look: a job that comes during it sets it again
            try:
                if not await self._next(slot):
                    await self._nap(slot)
            except Exception as e:  # one bad job or a hub hiccup must not end the loop
                print(f"{slot.name}: queue error: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(WAIT)

    def _held_up(self, slot):
        """True while this model must not start a job, whatever waits."""
        return self.draining or slot.gone or slot.sem.locked() or self.whole not in (None, slot)

    async def _look(self, slot):
        """What waits -> (tickets this machine may start, jobs of the old queue never delivered, jobs of it delivered
        and not yet acked: running elsewhere or to be redelivered, deliveries of it so far)."""
        tickets = slot.line.waiting()
        if not slot.old:
            return tickets, 0, 0, 0
        info = await self.js.consumer_info(core.STREAM, slot.key)
        return tickets, info.num_pending, info.num_ack_pending, info.delivered.consumer_seq

    async def _next(self, slot):
        """Run the job whose turn it is, if there is one and the card has room -> False when none was started.
        A loaded model just runs; loading one that declares VRAM, or needs the whole card, takes a turn."""
        if self._held_up(slot):
            return False
        tickets, new, unacked, seq = await self._look(slot)
        if not (tickets or new or unacked) or self._held_up(slot):
            return False
        whole, need = getattr(slot.adapter, "whole_card", False), getattr(slot.adapter, "vram_mb", None)
        slot.pulling += 1  # before asking the state: nobody may unload it between the answer and the start
        try:
            state = await slot.adapter.state()
            if state == "offline":
                return False
            if state == "ready" or need is None and not whole:
                return await self._take(slot, new, unacked)
        finally:
            slot.pulling -= 1
        if not whole:
            return await self._load(slot, need, tickets, new, seq)
        if self.whole or time.monotonic() < slot.rest:
            return False
        self.whole = slot
        try:
            return await self._load(slot, None, tickets, new, seq)
        finally:
            self.whole = None
            # if it is not loaded even so: the others get the time to start what waits, also one that has to load
            slot.rest = time.monotonic() + WAIT * (2 + HOLD)
            for s in self.slots.values():
                if s.line:
                    s.line.changed.set()

    async def _load(self, slot, need, tickets, new, seq):
        """Run a job of a model that has to be loaded for it. need: MB, None: whole card. The rest: what was seen."""
        task = asyncio.current_task()
        slot.waiting.add(task)
        try:
            # the emptier machine asks first; 1 WAIT at least, so that a loaded one wins. A call to this machine waits
            # for nobody
            if (new or any(not t.only for t in tickets)) and not slot.sole():
                # ponytail: old adapters also wait when no other machine has them; loading takes far longer than this
                total, free = await self.vram() or (1, 0)  # cannot measure: as if full
                await asyncio.sleep(WAIT * (1 + HOLD * (1 - free / total)))
            if need is None and not await self._quiet(slot):
                return False
            await self.load.acquire()
        finally:
            slot.waiting.discard(task)
        held = True

        def release():
            nonlocal held
            if held:
                held = False
                self.load.release()
        try:  # held to the end of the job, but by a model that says when it has all its memory
            if full := getattr(slot.adapter, "FULL", False):
                slot.adapter.on_loaded = release
            seen = {t.id for t in tickets}
            tickets, later, unacked, now = await self._look(slot)  # again: the waits can be long
            if (seen or new) and not seen & {t.id for t in tickets} and now - seq >= new:
                return False  # all jobs seen then are taken: a later one gets its own wait
            if (not (tickets or later or unacked) or self._held_up(slot)
                    or await slot.adapter.state() in ("ready", "offline")):
                return False
            if need is None:
                room = await self._empty(slot)
            else:  # a job that is only "unacked" is one of a run that died: nobody else makes room for it
                room = await self._room(slot.key, need, unload=bool(tickets or later))
            return room and await self._take(slot, later, unacked)
        finally:
            if full:
                slot.adapter.on_loaded = None
            release()

    async def _quiet(self, slot):
        """Until no other model runs a job or loads -> False when nothing waits for this one any more."""
        while self.load.locked() or any(self._in_use(c) for c in list(self.slots) if c != slot.key):
            if self.draining or slot.gone or not any((await self._look(slot))[:3]):
                return False
            await asyncio.sleep(WAIT)
        return True

    async def _take(self, slot, new, unacked):
        """Start the job whose turn it is and run it to its end -> False when there was none."""
        if self._held_up(slot):
            return False
        t = await slot.line.pick(new)
        if t is OLD or not t and unacked:
            return await self._take_old(slot, 1 if new else 0.1)  # a long open pull would get the next new job
        if not t:
            return False
        job = await slot.line.claim(t)
        if job is None:  # another machine has it, or it is gone: look again at once
            return True
        if self.draining or slot.gone:  # told while asking
            await slot.line.give_back(t, ran=False)
            return False
        try:
            await self._run(slot, job, partial(slot.line.finish, t))
        except asyncio.CancelledError:  # it outlived the time to stop
            await slot.line.give_back(t)
            raise
        return True

    async def _take_old(self, slot, timeout):
        """The same with the queue that a router uses while an older worker serves the model too."""
        try:
            (m,) = await slot.old.fetch(1, timeout=timeout)
        except NatsTimeout:
            return False
        if self.draining or slot.gone:  # told while asking: the job goes back, for another machine or a later start
            await m.nak()
            return False
        job = core.dec(m.data)

        async def answer(out):
            await self._store(job["id"], out)  # result BEFORE ack
            await m.ack()
        try:
            await slot.line.old_started()
        except Exception:  # without this it waits out ack_wait, an hour
            await m.nak()
            raise
        try:
            await self._run(slot, job, answer)
        except asyncio.CancelledError:
            if self.draining:  # the same
                await m.nak()
            raise
        return True

    def _in_use(self, cap):
        """Also True for a model that is gone: there is nothing left to unload."""
        slot = self.slots.get(cap)
        return not slot or slot.running > 0 or slot.sem.locked() or slot.pulling

    async def _idle(self, skip=None):
        """Idle models that declare VRAM and can be unloaded, the longest idle first."""
        idle = []
        for c, slot in list(self.slots.items()):  # a copy: models come and go during the awaits
            a = slot.adapter
            if c != skip and getattr(a, "vram_mb", None) is not None and hasattr(a, "unload"):
                try:  # one broken model must not keep the others loaded
                    if await a.state() == "ready":
                        idle.append(c)
                except Exception as e:
                    print(f"{slot.name}: state failed: {type(e).__name__}: {e}", flush=True)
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
        if v[1] + sum(self.slots[c].adapter.vram_mb for c in idle) < want:
            return False
        for c in idle:
            if self._in_use(c):
                continue
            await self._unload(c)
            v = await self.vram()
            if v is None or v[1] >= want:
                return True
        return False

    async def _empty(self, slot):
        """Take every idle model but this one out of the memory -> True when that worked."""
        for c in await self._idle(skip=slot.key):
            await self._unload(c)
        return not await self._idle(skip=slot.key)

    async def _unload(self, cap):
        slot = self.slots.get(cap)
        if not slot:
            return
        for _ in range(self.concurrency):
            await slot.sem.acquire()  # all free (checked by the caller), so this does not wait; remove() waits here
        try:
            await slot.adapter.unload()
            self.cpu_warned.discard(cap)
        except Exception as e:
            print(f"{slot.name}: unload failed: {type(e).__name__}: {e}", flush=True)
        finally:
            for _ in range(self.concurrency):
                slot.sem.release()

    async def _store(self, jid, out):
        """The result of a job of the old queue."""
        try:
            await self.kv.put(jid, core.enc(out))
        except Exception as e:  # e.g. result over the NATS message limit: say so instead
            kept = {k: out[k] for k in ("machine", "machine_id", "seconds") if k in out}
            await self.kv.put(jid, core.enc({**kept, "ok": False,
                                             "error": f"could not store the result: {type(e).__name__}: {e}"}))

    async def start(self):
        self.js, self.kv = await core.jetstream(self.nc)
        self.subs, self.id, self.changes, self.draining = [], None, None, False
        if self.home:
            await self._identify()
        for slot in list(self.slots.values()):
            await self._open(slot)
        if self.home:
            self.installer = models.Installer(self)
            self.installer.start()
        self.tasks.append(asyncio.create_task(self._heartbeat()))
        await self.nc.flush()

    async def drain(self, seconds):
        """Take no new job and wait up to `seconds` for those running -> True when all of them ended. The direct calls
        that wait are told."""
        self.draining = True
        if self.installer:
            await self.installer.stop()
        for s in self.subs:
            await s.unsubscribe()
        self.subs = []
        await self._deaf(self.slots.values())
        work = {t for slot in self.slots.values() if slot.line for t in self._closing(slot)}
        return not work or not (await asyncio.wait(work, timeout=seconds))[1]

    async def stop(self):
        if self.installer:
            await self.installer.stop()
        for s in [*self.subs, *(s for slot in self.slots.values() for s in slot.subs)]:
            await s.unsubscribe()
        tasks = [*self.tasks, *(t for slot in self.slots.values() for t in slot.tasks)]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks = []
        for slot in self.slots.values():
            slot.subs = []
            if slot.line:
                await slot.line.stop()
        await core.close(self.nc)  # also drops any pending pull request server-side
        if self.lock:
            self.lock.close()
            self.lock = None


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
    ap.add_argument("--machine", help="name of a machine that has no worker.json yet (default: the computer's)")
    ap.add_argument("--adapters", help="comma list: module names in adapters/, or auto. Without it: the list in "
                                       "worker.json, else every installed model, and the worker runs even with none")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--app", action="store_true", help="started by the desktop app: talk to it on stdin and stdout")
    a = ap.parse_args()
    app = appchannel.Channel() if a.app else None
    home = core.hub_dir()
    with app.setup() if app else contextlib.nullcontext():
        if a.machine and not (home / "worker.json").exists():
            identity.save_worker({"name": a.machine}, home)
        saved = [] if a.adapters else identity.load_worker(home).get("adapters")
        wanted = a.adapters or (",".join(saved) if isinstance(saved, list) else saved) or "auto"
        if wanted == "auto":
            ads = list((await asyncio.to_thread(installed)).values())  # a thread: it runs its own event loops
            if not ads and a.adapters:  # asked for on the command line, as run-worker.ps1 does: nothing to run
                sys.exit("no model installed on this machine: nothing to run")
        else:
            ads = [importlib.import_module(f"adapters.{n}").Adapter() for n in wanted.split(",")]
    os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")  # the card that is measured is the one models use
    os.environ.setdefault("CUDA_VISIBLE_DEVICES", "0")
    nc = await app.connect() if app else await core.connect()
    if nc is None:  # told to stop before the hub answered
        return
    w = Worker(nc, a.machine, ads, a.concurrency, home=home, report=app.job if app else None)
    await w.start()
    over = await handover.follow(nc)  # done: the hub moved to another host, or this machine changed its role
    print(f"worker {w.machine} up: {[x.capability for x in ads]}", flush=True)
    code = 0
    try:
        await handover.until(over, app.serve(nc) if app else asyncio.Event().wait())
    except SystemExit as e:  # as when told to stop: running jobs get their time, or go back to the queue
        code = e.code
    done = await w.drain(appchannel.STOP_SECONDS)
    await w.stop()
    if not done:  # the thread of a job would keep the process
        sys.stdout.flush()
        os._exit(code)
    if code:
        sys.exit(code)


if __name__ == "__main__":
    asyncio.run(main())




