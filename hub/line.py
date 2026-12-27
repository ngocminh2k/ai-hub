"""The line of jobs of one model (add-model-install design, section 16): fair turns, a visible place, cancelling, and a
dead machine's job is redone. Bucket AIQUEUE: `t.<line>.<id>` the tickets, `b.<id>` the jobs themselves, `turn.<line>`
the last start of every caller. <line> is an install id, or the name of an old adapter.

`first` is the rule. Desk is the side of the router (all lines), Line that of a worker (one line). Order comes from
revisions of the bucket, never from a clock. A write that timed out may still arrive when the hub is back, so every
write of a ticket names the revision it replaces, and whoever is unsure reads again."""
import asyncio, contextlib, re, time, uuid
from dataclasses import asdict, dataclass, replace
from functools import partial

from nats.errors import ConnectionClosedError, Error as NatsError, MaxPayloadError, TimeoutError as NatsTimeout
from nats.js.api import KeyValueConfig
from nats.js.errors import APIError, BadRequestError, KeyNotFoundError, KeyWrongLastSequenceError, NotFoundError

from . import core

BUCKET = "AIQUEUE"
TICK = 1     # seconds between looks at the tickets, and at a watch that says nothing
RENEW = 30   # a machine writes the tickets it has again this often
DEAD = 120   # one that did not for this long, by the clock of the machine that looks, is dead
STARTS = 3   # a job is started at most this often
SETTLE = 1   # between a deleted ticket and its result, when both are written one after the other
PER_CALLER, PER_MODEL = 10, 100  # tickets that may wait
OLD = "(old queue)"  # the stream ai.job.<name> as a caller; no client can have brackets in its name
NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")  # of a caller


@dataclass
class Ticket:
    line: str
    id: str
    rev: int             # the revision this was read at
    caller: str
    state: str = "waiting"
    machine: str = None  # who runs it
    tries: int = 0       # starts so far
    seq: int = None      # the revision it was made at: its place
    deadline: float = None  # by the clock of the hub's machine
    only: str = None     # a direct call to this machine: there is no job in the bucket and nobody else can run it
    at: float = None     # since when it waits or runs, by the clock of the hub: the bucket says when it was written
    since: float = 0     # when this process saw `rev` first (monotonic)

    @property
    def key(self):
        return f"t.{self.line}.{self.id}"


FIELDS = "caller", "state", "machine", "tries", "seq", "deadline", "only"


def _parse(entry):
    line, jid = entry.key[2:].rsplit(".", 1)
    d = core.dec(entry.value)
    t = Ticket(line, jid, entry.revision, since=time.monotonic(), at=d.get("at"), **{k: d[k] for k in FIELDS})
    t.seq = t.seq or entry.revision
    return _dated(t, entry)


def _dated(t, entry):
    """Only a watch knows when an entry was written; one that is written again carries the time along."""
    t.at = t.at or entry.created and entry.created.timestamp()
    return t


def first(waiting, last, old=0):
    """The rule: the ticket to start next, OLD for a job of the old queue, None when nothing waits. Of every caller the
    oldest ticket; the caller comes after its own last start, or when it arrived if that was later.
    last: {caller: revision of its last start}; old: jobs that wait in the old queue."""
    heads = {OLD: (0, OLD)} if old > 0 else {}
    for t in waiting:
        if t.caller not in heads or t.seq < heads[t.caller][0]:
            heads[t.caller] = t.seq, t
    if not heads:
        return None
    # equal: that start was counted by the newest revision there was, so the other one was already here
    who = min(heads, key=lambda c: (max(last.get(c, 0), heads[c][0]), last.get(c, 0)))
    return heads[who][1]


def turns(tickets, last, old=0):
    """The tickets that wait, and OLD for each job of the old queue, in the order they will start: the rule, played."""
    waiting, last = {t.id: t for t in tickets if t.state == "waiting"}, dict(last)
    clock = max([0, *last.values(), *(t.seq for t in tickets)])
    while t := first(waiting.values(), last, old):
        yield t
        clock += 1
        if t is OLD:
            old -= 1
        else:
            del waiting[t.id]
        last[OLD if t is OLD else t.caller] = clock


def ahead(tickets, last, jid, old=0):
    """How many jobs run or start before the ticket `jid`. 0: it runs."""
    running = sum(t.state != "waiting" for t in tickets)
    return next((running + n for n, t in enumerate(turns(tickets, last, old)) if t is not OLD and t.id == jid), 0)


def caller(said, other):
    """The name a program gave itself, or `other` when that is not a name. It shares out turns and proves nothing."""
    return said if isinstance(said, str) and NAME.fullmatch(said) else other


async def open_queue(js):
    """The bucket, made when it is not there; several processes may do this at once."""
    try:
        return await js.create_key_value(config=KeyValueConfig(bucket=BUCKET, ttl=86400))
    except BadRequestError:  # there with other settings, from another version: use it as it is
        return await js.key_value(BUCKET)


class _Tickets:
    """A live copy of tickets, and what both sides do with them."""
    machine = None

    def __init__(self, nc, pattern):
        self.nc, self.pattern = nc, pattern
        self.tickets = {}   # id -> Ticket
        self.rev = 0        # the watch has told everything up to here
        self.link = None    # which connection, counted by reconnects, `tickets` was read on
        self.changed = asyncio.Event()  # set when a ticket waits; clear it before you look
        self.ready, self.lock, self.tasks = asyncio.Event(), asyncio.Lock(), []

    async def start(self):
        await self._open()
        self.tasks = [asyncio.create_task(self._follow())]
        await self.ready.wait()
        self.tasks.append(asyncio.create_task(self._tend()))

    async def stop(self):
        """Give nothing back: to end cleanly, end the jobs first."""
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def _open(self):
        self.js, self.results = await core.jetstream(self.nc)
        self.kv = await open_queue(self.js)

    # ---- the live copy ----
    @property
    def live(self):
        """False after the hub was away, however short, until all is read again: nobody could renew a ticket then, so
        its silence says nothing."""
        return self.nc.is_connected and self.nc.stats["reconnects"] == self.link

    async def _follow(self):
        away = False
        while True:
            watch = None
            try:
                if away:  # it may have lost its buckets
                    await self._open()
                link = self.nc.stats["reconnects"]
                watch = await self.kv.watch(self.pattern)
                await self._snapshot(watch, away, link)
                away = False
                while not (away := self.nc.stats["reconnects"] != link):
                    try:
                        entry = await watch.updates(TICK)
                    except NatsTimeout:
                        if await self._behind():
                            break
                        continue
                    self._apply(self.tickets, entry)
                    self.rev = entry.revision
            except Exception as e:
                print(f"the line cannot be watched: {type(e).__name__}: {e}", flush=True)
                away, self.link = True, None
                await asyncio.sleep(TICK)
            finally:
                if watch:
                    with contextlib.suppress(Exception):
                        await watch.stop()

    async def _snapshot(self, watch, away, link):
        new, rev = {}, 0
        while entry := await watch.updates():
            self._apply(new, entry)
            rev = max(rev, entry.revision)
        for t in new.values():
            if away:  # others get the time to say they are alive; ours are renewed at once
                if self.machine and self.machine in (t.machine, t.only):
                    t.since = float("-inf")
            elif (old := self.tickets.get(t.id)) and old.rev == t.rev:
                t.since = old.since
        self.tickets, self.rev, self.link = new, rev, link
        self.changed.set()
        self.ready.set()

    async def _behind(self):
        """True when the bucket has something the silent watch did not tell, or has lost what it told: the client
        library goes on after a restart of the hub, but not from a bucket that starts again from 1."""
        try:
            last = (await self.js.get_last_msg(f"KV_{BUCKET}", f"$KV.{BUCKET}.{self.pattern}")).seq
        except NotFoundError as e:
            if e.err_code != 10037:  # not "no message": the bucket itself is gone
                raise
            last = 0
        return last != self.rev

    def _apply(self, tickets, entry):
        jid = entry.key.rsplit(".", 1)[1]
        if (known := tickets.get(jid)) and known.rev >= entry.revision:
            if known.rev == entry.revision:
                _dated(known, entry)
            return
        tickets.pop(jid, None)
        if entry.operation:  # deleted
            return
        try:
            t = tickets[jid] = _parse(entry)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return print(f"ticket {entry.key} ignored: {type(e).__name__}: {e}", flush=True)
        if t.state == "waiting":
            self.changed.set()

    def _keep(self, t):
        """What this process read or wrote itself, before the watch tells. Not when the watch is past that already:
        the ticket may be gone since."""
        if t.rev > self.rev and not ((known := self.tickets.get(t.id)) and known.rev >= t.rev):
            self.tickets[t.id] = t
        return t

    # ---- reading and writing ----
    async def _read(self, line, jid):
        """The ticket as it is now, or None."""
        try:
            return self._keep(_parse(await self.kv.get(f"t.{line}.{jid}")))
        except KeyNotFoundError:
            self.tickets.pop(jid, None)
            return None

    async def _write(self, t):
        """KeyWrongLastSequenceError: somebody changed it after `t` was read."""
        fields = {k: v for k, v in asdict(t).items() if k in (*FIELDS, "at")}
        write = partial(self.kv.update, last=t.rev) if t.rev else self.kv.create
        rev = await write(t.key, core.enc(fields))
        return self._keep(replace(t, rev=rev, seq=t.seq or rev, since=time.monotonic()))

    async def _delete(self, t):
        """-> False when somebody changed it after `t` was read."""
        try:
            await self.kv.delete(t.key, last=t.rev)
        except APIError as e:
            if e.err_code not in (10071, 10164):  # wrong last sequence
                raise
            return await self._read(t.line, t.id) is None
        self.tickets.pop(t.id, None)
        return True

    async def _withdraw(self, t, running=False):
        """Delete a ticket as long as it waits (running: or this machine has it) -> True when it is gone."""
        while t and (t.state == "waiting" or running and self._ours(t)):
            if await self._delete(t):
                return True
            t = await self._read(t.line, t.id)
        return t is None

    def _ours(self, t):
        """True when this process runs it."""
        return False

    async def _result(self, jid):
        """The result, or the router's marker, or None."""
        try:
            return core.dec((await self.results.get(jid)).value)
        except KeyNotFoundError:
            return None

    async def _store(self, jid, out):
        """Store a result, unless there is one -> True when this one was stored."""
        while True:
            try:
                entry = await self.results.get(jid)
            except KeyNotFoundError:
                write = self.results.create
            else:
                if "ok" in core.dec(entry.value):
                    return False
                write = partial(self.results.update, last=entry.revision)
            try:
                await write(jid, core.enc(out))
                return True
            except KeyWrongLastSequenceError:
                pass  # another one was faster: look again
            except MaxPayloadError as e:
                kept = {k: out[k] for k in ("machine", "machine_id", "seconds") if k in out}
                out = {**kept, "ok": False, "error": f"could not store the result: {type(e).__name__}: {e}"}

    async def _fail(self, jid, reason, error):
        """After its ticket is deleted, so that it can no longer start -> False when it has a result."""
        stored = await self._store(jid, {"ok": False, "error": error, "reason": reason})
        await self.kv.delete(f"b.{jid}")
        return stored

    async def _turn(self, line):
        """-> ({caller: its last start}, revision)"""
        try:
            entry = await self.kv.get(f"turn.{line}")
            return core.dec(entry.value), entry.revision
        except KeyNotFoundError:
            return {}, 0

    def _check(self, line, caller):
        waiting = [t.caller for t in self.tickets.values() if t.line == line and t.state == "waiting"]
        if len(waiting) >= PER_MODEL:
            raise core.HubError("line_full", f"{len(waiting)} jobs already wait for this model, retry later")
        if (n := waiting.count(caller)) >= PER_CALLER:
            raise core.HubError("caller_full", f"{n} jobs of this program already wait for this model, retry later")

    # ---- once per TICK ----
    async def _tend(self):
        while True:
            await asyncio.sleep(TICK)
            for t in list(self.tickets.values()):
                try:
                    await self._care(t)
                except Exception as e:  # one broken ticket must not keep the others from being renewed
                    print(f"ticket {t.id}: {type(e).__name__}: {e}", flush=True)
                    if isinstance(e, NatsTimeout):  # the hub is away: from the start at the next look
                        break

    async def _care(self, t):
        if (t.state == "running" or t.only) and self.live and time.monotonic() - t.since >= DEAD:
            await self._take_back(t)

    async def _take_back(self, t, ran=True):
        """A ticket whose machine is dead or gives it up. Of two that do this at once one wins.
        ran=False: it was not started."""
        if t.only:  # whoever asked is gone, or was told
            await self._delete(t)
        elif "ok" in (await self._result(t.id) or {}):  # it ended between the result and the ticket
            if await self._delete(t):
                await self.kv.delete(f"b.{t.id}")
        elif ran and t.tries >= STARTS:
            if await self._delete(t):
                await self._fail(t.id, "machine_lost", f"started {t.tries} times, and its machine was lost every time")
        else:
            try:
                await self._write(replace(t, state="waiting", machine=None, tries=t.tries - (not ran), at=None))
            except KeyWrongLastSequenceError:
                await self._read(t.line, t.id)


class Desk(_Tickets):
    """The router's side: one per connection to the hub."""

    def __init__(self, nc):
        super().__init__(nc, "t.>")

    async def put(self, line, caller, body, seconds=None, **about):
        """Queue a job -> (its id, how many are before it). HubError caller_full, line_full: 429.
        seconds: it must start within them; about: more fields for the marker in AIRESULTS."""
        async with self.lock:  # so that the count is right
            self._check(line, caller)
            jid = uuid.uuid4().hex
            await self.results.create(jid, core.enc({"status": "queued", "line": line, **about}))
            await self.kv.put(f"b.{jid}", core.enc({"id": jid, **body}))
            t = await self._write(Ticket(line, jid, 0, caller, deadline=seconds and time.time() + seconds))
        return jid, await self._ahead(t)

    async def job(self, jid):
        """None: no such job. With `ok`: its result. Else the marker with `state` and `ahead`, both None for a job
        of the old queue."""
        for again in (False, True):
            out = await self._result(jid)
            if out is None or "ok" in out:
                return out
            if "line" not in out:
                return {**out, "state": None, "ahead": None}
            if t := await self._read(out["line"], jid):
                return {**out, "state": t.state, "ahead": await self._ahead(t)}
            if not again:  # its result may be on the way
                await asyncio.sleep(SETTLE)
        return {"ok": False, "error": "the hub lost this job: send it again", "reason": "lost"}

    async def cancel(self, jid):
        """HubError no_such_job (404), already_running, already_done or not_supported (409)."""
        out = await self._result(jid)
        if out is None:
            raise core.HubError("no_such_job", "no such job")
        if "ok" not in out:
            if "line" not in out:
                raise core.HubError("not_supported", "a job in the queue of an older machine cannot be cancelled")
            if not await self._withdraw(await self._read(out["line"], jid)):
                raise core.HubError("already_running", "the job has started")
            if await self._fail(jid, "cancelled", "cancelled before it started"):
                return
        raise core.HubError("already_done", "the job has ended")

    async def remove(self, line, running=True):
        """The model is gone: so are its tickets, and the jobs that waited say why. running=False: what runs may end.
        May be repeated."""
        for t in [t for t in self.tickets.values() if t.line == line]:
            if t.state == "waiting" and not t.only:  # the result first: with one, no machine starts it any more
                await self._store(t.id, {"ok": False, "error": "the model was removed", "reason": "model_removed"})
            elif not running:
                continue
            await self.kv.delete(t.key)
            await self.kv.delete(f"b.{t.id}")
            self.tickets.pop(t.id, None)
        await self.kv.delete(f"turn.{line}")

    async def all(self):
        """[(ticket, how many are before it)] of every line: what runs, then what waits, the next one first."""
        out = []
        for line in {t.line for t in self.tickets.values()}:
            last, old, before = await self._rest(line)
            tickets = [t for t in self.tickets.values() if t.line == line]
            running = [t for t in tickets if t.state != "waiting"]
            out += [(t, 0) for t in running]
            out += [(t, before + len(running) + n) for n, t in enumerate(turns(tickets, last, old)) if t is not OLD]
        return sorted(out, key=lambda x: (x[0].state == "waiting", x[1], x[0].seq))

    async def _rest(self, line):
        """What besides the tickets decides the order -> (last starts, jobs that wait in the old queue, that run)"""
        last, _ = await self._turn(line)
        try:
            info = await self.js.consumer_info(core.STREAM, line)
            return last, info.num_pending, info.num_ack_pending
        except NotFoundError:
            return last, 0, 0

    async def _ahead(self, t):
        last, old, running = await self._rest(t.line)
        tickets = {**{u.id: u for u in self.tickets.values() if u.line == t.line}, t.id: t}
        return ahead(tickets.values(), last, t.id, old) + (running if t.state == "waiting" else 0)

    async def _care(self, t):
        # tries: one that did start in time and is back from a dead machine is not late
        if t.state == "waiting" and t.deadline and not t.tries and time.time() >= t.deadline:
            if await self._delete(t):
                await self._fail(t.id, "expired", "it did not start in time")
        else:
            await super()._care(t)


class Line(_Tickets):
    """A worker's side of one line. machine: its id. No other process that serves this line may have the same one: at
    the start its running tickets count as those of a run that ended."""

    def __init__(self, nc, line, machine):
        super().__init__(nc, f"t.{line}.*")
        self.line, self.machine = line, machine
        self.held = {}   # id -> its `tries`: the tickets this process has started
        self.calls = {}  # id -> (job, future of the answer): the direct calls
        self.closed = False  # refuse() was called: a call that came in now would wait for nobody

    async def start(self):
        await super().start()
        for t in list(self.tickets.values()):
            if self._left_over(t):
                await self._take_back(t)

    def waiting(self):
        """The tickets this machine may start."""
        return [t for t in self.tickets.values()
                if t.state == "waiting" and t.only in (None, self.machine) and t.id not in self.held]

    async def pick(self, old=0):
        """What this machine should start now: a ticket for claim(), OLD (take one from the old queue and call
        old_started) or None. old: jobs that wait in the old queue."""
        waiting = self.waiting()
        if not waiting:
            return OLD if old > 0 else None
        return first(waiting, (await self._turn(self.line))[0], old)

    async def claim(self, t):
        """Start it -> the job, or None when it is not to be run (another machine was faster, it was cancelled, ...):
        pick again. End the job with finish() or give_back()."""
        if t.id in self.held:  # by another loop of this worker, since pick()
            return None
        call = self.calls.get(t.id)
        if t.only and not call:  # nobody waits for the answer
            await self._delete(t)
            return None
        self.held[t.id] = t.tries + 1  # before the write: the watch may tell it before the answer comes
        job = None
        try:
            t = await self._write(replace(t, state="running", machine=self.machine, tries=t.tries + 1, at=None))
            if call:
                job = call[0]
            elif "ok" in (await self._result(t.id) or {}):
                await self._end(t)
            else:
                try:
                    job = core.dec((await self.kv.get(f"b.{t.id}")).value)
                except KeyNotFoundError:
                    await self._delete(t)
                    await self._fail(t.id, "lost", "the hub lost this job: send it again")
            if job is not None:
                await self._started(t.caller, t.rev)
            return job
        except KeyWrongLastSequenceError:
            job = None
            await self._read(t.line, t.id)
            return None
        except BaseException:  # nothing will run: _care gives it back
            job = None
            raise
        finally:
            if job is None:
                self.held.pop(t.id, None)

    async def finish(self, t, out):
        """Its answer: result first, then ticket and job. While the hub is away this waits, and the job stays ours."""
        try:
            if t.only:
                if (call := self.calls.get(t.id)) and not call[1].done():
                    call[1].set_result(out)
                await self._sure(self._end, t)
            else:
                await self._sure(self._finish, t, out)
        finally:
            self.held.pop(t.id, None)

    async def give_back(self, t, ran=True):
        """For another machine or a later start. ran=False: it was not started, so that does not count."""
        try:
            if (call := self.calls.get(t.id)) and not call[1].done():
                call[1].set_exception(core.HubError("stopping", "the machine is stopping"))
            while (now := await self._read(t.line, t.id)) and self._ours(now):
                await self._take_back(now, ran)
        finally:
            self.held.pop(t.id, None)

    async def old_started(self):
        """A job of the old queue was started."""
        await self._started(OLD, (await self.js.stream_info(f"KV_{BUCKET}")).state.last_seq)

    async def direct(self, job, caller, seconds):
        """A call to this very machine: wait for its turn. The loop of the worker gets `job` from claim() -> what it
        gave to finish(). HubError caller_full, line_full, stopping; expired: not started within `seconds`.
        Cancel this when the caller leaves."""
        jid, done = uuid.uuid4().hex, asyncio.get_running_loop().create_future()
        try:
            async with self.lock:
                if self.closed:
                    raise core.HubError("stopping", "the machine is stopping")
                self._check(self.line, caller)
                self.calls[jid] = job, done  # before the write: a ticket without its call is a left over one
                t = await self._write(Ticket(self.line, jid, 0, caller, only=self.machine))
                self.changed.set()  # the watch says nothing of a ticket that is known already
            await asyncio.wait({done}, timeout=seconds)
            if done.done() or not await self._sure(self._withdraw, self.tickets.get(jid, t)):
                return await done
            raise core.HubError("expired", "it did not start in time")
        finally:  # a ticket that is still there is a left over one now
            self.calls.pop(jid, None)

    async def refuse(self):
        """The worker takes no new job, for good: tell the direct calls that wait, and every one that still comes."""
        self.closed = True
        async with self.lock:  # a ticket that is being written is there after this
            calls = list(self.calls.items())
        for jid, (_, done) in calls:
            if jid not in self.held and await self._withdraw(self.tickets.get(jid)) and not done.done():
                done.set_exception(core.HubError("stopping", "the machine is stopping"))

    def _ours(self, t):
        return t.state == "running" and t.machine == self.machine and self.held.get(t.id) == t.tries

    def _left_over(self, t):
        """Of an earlier run of this machine, of a claim that failed half way, or of a caller who left."""
        return (t.machine == self.machine if t.state == "running" else
                t.only == self.machine and t.id not in self.calls)

    async def _care(self, t):
        if self._ours(t) or t.only == self.machine and t.state == "waiting" and t.id in self.calls:
            if time.monotonic() - t.since >= RENEW:
                try:
                    await self._write(t)
                except KeyWrongLastSequenceError:
                    await self._read(t.line, t.id)
        elif self._left_over(t):
            await self._take_back(t, ran=False)  # start() has seen to those of an earlier run
        else:
            await super()._care(t)

    async def _end(self, t):
        if await self._withdraw(await self._read(t.line, t.id), running=True) and not t.only:
            await self.kv.delete(f"b.{t.id}")

    async def _finish(self, t, out):
        now = await self._read(t.line, t.id)
        if now and not self._ours(now) and not out.get("ok"):
            return  # taken back while this machine slept: the second try may do better
        await self._store(t.id, out)
        await self._end(t)

    async def _sure(self, step, *args):
        """Do `step`, again while the hub is away. Every step looks first at what is there, so it may be repeated."""
        while True:
            try:
                return await step(*args)
            except ConnectionClosedError:
                raise
            except (NatsError, OSError) as e:
                print(f"the hub does not answer, trying again: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(TICK)

    async def _started(self, caller, rev):
        """Note a start. Two machines at once: the slower one reads again and adds its own."""
        while True:
            last, at = await self._turn(self.line)
            # without tickets a caller needs no entry: whatever it sends next is newer than its last start
            known = {t.caller for t in self.tickets.values()} | {OLD, caller}
            last = {c: n for c, n in last.items() if c in known}
            last[caller] = max(rev, last.get(caller, 0))
            write = partial(self.kv.update, last=at) if at else self.kv.create
            try:
                await write(f"turn.{self.line}", core.enc(last))
                return
            except KeyWrongLastSequenceError:
                pass
