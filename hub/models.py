"""Models the hub installs, on the machine that runs them (add-model-install design, sections 1 to 10). The router
says in the bucket AIMODELS what it wants (`want.<name>`, gateway/models_admin.py); every machine makes its own disk
match and says how far it is (`have.<machine id>.<name>`). An order names the hub, the machine and the install, so
that one that is old, or meant for somebody else, does nothing. A key that is missing never deletes a file."""
import asyncio, contextlib, errno, hashlib, json, os, re, shutil, subprocess, sys, threading, time
from collections import defaultdict
from functools import partial
from pathlib import Path

from nats.errors import Error as NatsError, TimeoutError as NatsTimeout
from nats.js.errors import NotFoundError

from . import core, fetch, identity, runner, tools, vram

BUCKET, FEATURE = "AIMODELS", "install-v1"
NAME, HEX = re.compile(r"[a-z0-9][a-z0-9-]{0,47}"), re.compile(r"[0-9a-f]{32}")
CONTEXT = range(512, 262145)
RECIPES = Path(__file__).resolve().parents[1] / "recipes"
MARK, SAVED = ".aihub.json", "installs.json"  # in the folder of a model; in the hub folder: the last order of each name
CYCLE, AGAIN = 60, 5  # seconds between full looks at the orders; before another try to read them
WAITS, GIVE_UP = (10, 30, 60, 300), 3600  # after a network error; without any progress
ROOM = 5  # seconds between looks for room on the card for a test
OUT_OF_MEMORY = re.compile(r"(?i)out of memory|outofdevicememory|failed to allocate|insufficient memory|bad_alloc")


class Failed(Exception):
    """An install that waits for the user. code: `error.code` of design section 3."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class _Stopped(Exception):
    """The order changed, or the worker ends."""


# ---- what both sides use ----

def _whole(value, most=2 ** 53):
    return type(value) is int and 0 <= value < most


def places(order):
    """The ids of the machines of an order, the one it moves to included."""
    return [m["id"] for m in (*order["machines"], *([order["next"]] if order["next"] else []))]


def size(order):
    return sum(f["bytes"] for f in order["files"])


def check(order, hub, name):
    """True: an order of the hub `hub` for the model `name`, every field of the right kind."""
    try:
        paths = [f["path"] for f in order["files"]]
        fetch.check_paths(paths)
        if order["runner"] == "llama":
            runs = (order["kind"] in ("chat", "embedding") and order["recipe"] is None and order["main"] in paths
                    and order["mmproj"] in (None, *paths) and type(order["context"]) is int
                    and order["context"] in CONTEXT)
        else:
            runs = order["runner"] == "recipe" and order["kind"] == "local" and NAME.fullmatch(order["recipe"])
        machines = [*order["machines"], *([order["next"]] if order["next"] else [])]
        return bool(
            runs and hub and order["v"] == 1 and order["hub_id"] == hub and order["name"] == name
            and NAME.fullmatch(name) and _whole(order["rev"]) and _whole(order["created"])
            and _whole(order["vram_mb"], 2 ** 31) and HEX.fullmatch(order["install_id"])
            and type(order["deleted"]) is bool and fetch.REPO.fullmatch(order["repo"]) and ".." not in order["repo"]
            and fetch.COMMIT.fullmatch(order["commit"]) and 0 < len(paths) <= 500
            and all(_whole(f["bytes"]) and re.fullmatch("[0-9a-f]{64}", f["sha256"]) for f in order["files"])
            and order["machines"] and all(HEX.fullmatch(m["id"]) and isinstance(m["name"], str) for m in machines))
    except (KeyError, TypeError, AttributeError, fetch.FetchError):
        return False


def parse(value):
    """A value of the bucket, or None when it is not a JSON object."""
    try:
        d = core.dec(value)
        return d if isinstance(d, dict) else None
    except (ValueError, AttributeError, RecursionError):
        return None


def recipes():
    """{name: recipe.json} of recipes/ on this machine."""
    found = {}
    for path in sorted(RECIPES.glob("*/recipe.json")):
        try:
            found[path.parent.name] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"recipe {path.parent.name} skipped: {type(e).__name__}", flush=True)
    return found


async def follow(nc, pattern, seconds):
    """What the bucket holds, {key: value}, then every change, (key, value or None), for `seconds` or until the
    connection was lost. NotFoundError: the bucket is not there."""
    link, end = nc.stats["reconnects"], time.monotonic() + seconds
    watch = await (await nc.jetstream().key_value(BUCKET)).watch(pattern)
    try:
        now = {}
        while entry := await watch.updates():
            if not entry.operation:
                now[entry.key] = entry.value
        yield now
        while nc.stats["reconnects"] == link and (left := end - time.monotonic()) > 0:
            try:
                entry = await watch.updates(min(left, 1))
            except NatsTimeout:
                continue
            yield entry.key, None if entry.operation else entry.value
    finally:
        with contextlib.suppress(Exception):
            await watch.stop()


# ---- this machine ----

def llama_build():
    """-> (the build of llama.cpp for this machine, what its models run on)"""
    if sys.platform == "darwin":
        return "macos", "metal" if vram.apple() else "cpu"
    if os.name != "nt":
        raise Failed("tool", "there is no llama.cpp for this system")
    try:
        cmd = [vram.CMD[0], "--query-gpu=driver_version,compute_cap", "--format=csv,noheader"]
        out = core.output(cmd, vram.TIMEOUT)
        driver, compute = out.decode("utf-8", "replace").splitlines()[0].split(",")
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        driver = compute = None
    build = tools.llama_platform(driver, compute)
    return build, "cpu" if build == "windows-cpu" else "cuda"


def runner_bytes(build):
    """What is left to download of llama.cpp: 0 when it is here."""
    tool = json.loads(tools.MANIFEST.read_text(encoding="utf-8"))["llama.cpp"]
    here = core.hub_dir() / "tools" / "llama.cpp" / f"{tool['version']}-{build}" / ".ok"  # as tools.ensure has it
    return 0 if here.is_file() else sum(f["bytes"] for f in tool["files"][build])


def _write(path, data):
    part = identity._part(path.parent, data)
    try:
        identity._patient(lambda: os.replace(part, path))
    except BaseException:
        os.unlink(part)
        raise


def _read(path):
    try:
        return parse(identity._patient(path.read_bytes)) or {}
    except OSError:
        return {}


def _link(path):
    return path.is_symlink() or path.is_junction()


def _wipe(folder):
    """Delete the folder of a model, its mark last: cut short, the rest is still known as ours."""
    for path in list(folder.iterdir()):
        if path.name == MARK:
            continue
        if path.is_dir() and not _link(path):
            identity._patient(partial(shutil.rmtree, path))  # does not go through links
        else:
            identity._patient(path.unlink)
    identity._patient((folder / MARK).unlink)
    identity._patient(folder.rmdir)


def _python(folder):
    return folder / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


async def in_thread(work):
    """As asyncio.to_thread, but the process may end meanwhile: every step goes on from what is on the disk."""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def tell(result, error):
        if not done.done():
            done.set_exception(error) if error else done.set_result(result)

    def go():
        try:
            out = work(), None
        except Exception as e:
            out = None, e
        with contextlib.suppress(RuntimeError):  # the loop is closed
            loop.call_soon_threadsafe(tell, *out)
    threading.Thread(target=go, daemon=True).start()
    return await done


class _Job:
    """The install that is under way."""

    def __init__(self, order):
        self.order, self.name = order, order["name"]
        self.stopped, self.wake, self.ended = False, asyncio.Event(), asyncio.Event()
        self.state, self.done, self.total = "downloading", 0, size(order)
        self.runner = 0  # bytes of `total` that are llama.cpp: they come first
        self.told = self.now  # what the hub knows of it
        self.adapter = None  # while it is tested

    @property
    def now(self):
        return self.state, self.done, self.total

    def step(self, done):
        """Called from the thread that downloads."""
        if self.stopped:
            raise _Stopped
        self.done = done
        self.state = "preparing" if done >= self.total else "downloading"  # all there: the last file is hashed now

    async def sleep(self, seconds):
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.wake.wait(), seconds)
        if self.stopped:
            raise _Stopped

    async def stop(self):
        self.stopped = True
        self.wake.set()
        if self.adapter:
            await self.adapter.unload()
        await self.ended.wait()


class Installer:
    """Makes the disk and the slots of a Worker match the orders of its hub."""

    def __init__(self, worker):
        self.w, self.home, self.tasks = worker, Path(worker.home), set()
        # name -> {"order", "folder", "failed": {"rev", "next", "error"} or None}
        self.saved = {n: s for n, s in _read(self.home / SAVED).items() if isinstance(s, dict)}
        self.wanted = {}    # name -> the newest order seen
        self.have = {}      # name -> what the hub is told
        self.serving = {}   # name -> install id of its slot
        self.tested = {}    # install id -> the adapter of its test, still loaded
        self.stale = set()  # names for which the hub has an order that is older than ours
        self.queue, self.more, self.now = {}, asyncio.Event(), None  # name -> order, waiting; the _Job
        self.locks, self.due, self.telling = defaultdict(asyncio.Lock), set(), asyncio.Lock()
        self.kv = self.built = None

    # ---- what the worker asks ----
    def start(self):
        self._keep(self._follow())
        self._keep(self._installs())

    async def stop(self):
        """Leave everything as it is: the next start goes on from there."""
        if self.now:
            self.now.stopped = True
        for t in list(self.tasks):
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        while self.tested:
            await self.tested.popitem()[1].unload()

    async def features(self):
        """For the heartbeat of the machine."""
        if not identity.hub_id(self.home):  # connected by AI_HUB_URL: it cannot tell whose orders it gets
            return {"features": [], "pair_again": True}
        try:
            ready = not runner_bytes((await self._build())[0])
        except Failed:  # a system without llama.cpp
            return {"features": []}
        return {"features": [FEATURE, *(["llama"] if ready else [])]}

    async def _build(self):
        built = self.built or await asyncio.to_thread(llama_build)
        if built[1] != "cpu":  # else asked again: a driver can be late, or updated
            self.built = built
        return built

    def _keep(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---- orders ----
    async def _follow(self):
        begun, first, asked = time.monotonic(), True, None
        while True:
            hub = await asyncio.to_thread(identity.hub_id, self.home)
            if hub and self.w.lock:  # a second worker on this PC leaves it to the first
                try:
                    if asked != self.w.id:  # an older id: it answers for that no more, _on_asked sees to it
                        asked = self.w.id
                        await self.w.nc.subscribe(f"ai.machine.{asked}.order", cb=self._on_asked)
                    self.kv = await self.w.nc.jetstream().key_value(BUCKET)
                    async for news in follow(self.w.nc, "want.*", CYCLE):
                        if isinstance(news, tuple):
                            self._order(hub, *news)
                            continue
                        names = {key[5:] for key, value in news.items() if self._order(hub, key, value)}
                        self._without_order(hub, names, time.monotonic() - begun > CYCLE)
                        if first:
                            await self._forget_old(hub)
                            first = False
                    continue
                except NotFoundError:  # the hub lost it, and will make it again
                    self._without_order(hub, set(), time.monotonic() - begun > CYCLE)
                except Exception as e:
                    print(f"the orders of the hub cannot be read: {type(e).__name__}: {e}", flush=True)
            await asyncio.sleep(AGAIN)

    async def _forget_old(self, hub):
        """What an earlier run said about models that are not for this machine any more."""
        async for news in follow(self.w.nc, f"have.{self.w.id}.*", 0):
            for key in news:
                name = key.rsplit(".", 1)[1]
                order = self.wanted.get(name) or self._last(hub, name)
                if name not in self.stale and not (order and self._here(order)):
                    await self.kv.delete(key)

    def _here(self, order):
        return not order["deleted"] and self.w.id in places(order)

    def _last(self, hub, name):
        """The newest order of this hub that is on the disk, or None."""
        order = self.saved.get(name, {}).get("order")
        return order if check(order, hub, name) else None

    def _order(self, hub, key, value):
        """-> True when it is an order of this hub"""
        name = key[5:]
        order = value and parse(value)
        if not check(order, hub, name):
            return False
        last = self._last(hub, name)
        self.stale.discard(name)
        if last and order["rev"] < last["rev"]:
            order = last
            self.stale.add(name)  # `have` tells the hub that there is a newer one, and it asks for it
        self.wanted[name] = order
        self._settle(name)
        return True

    def _without_order(self, hub, names, late):
        """Models of this hub it says nothing about: it lost its orders. They go on; after a start they get going only
        when the hub had the time to say that they are removed."""
        for name in self.saved.keys() - names:
            if (order := self._last(hub, name)) and (late or name in self.serving):
                self.wanted[name] = order
                self._settle(name)

    async def _on_asked(self, msg):
        """The hub has an older order than this machine, as after its host was replaced."""
        with contextlib.suppress(Exception):
            if msg.subject.split(".")[2] == self.w.id and self.w.lock:
                await msg.respond(core.enc(self._last(identity.hub_id(self.home), core.dec(msg.data)["name"])))

    def _settle(self, name):
        if name not in self.due:  # else one is waiting for its turn, and takes the newest order
            self.due.add(name)
            self._keep(self._settled(name))

    async def _settled(self, name):
        try:
            async with self.locks[name]:
                self.due.discard(name)
                await self._match(name, self.wanted[name])
        except Exception as e:  # the next look tries again
            print(f"{name}: {type(e).__name__}: {runner.FOLDERS.sub('', str(e))}", flush=True)

    def _remember(self, name, **news):
        self.saved[name] = {**self.saved.get(name, {}), **news}
        try:
            _write(self.home / SAVED, self.saved)
        except OSError as e:  # a full disk must not keep a model from being removed
            print(f"{SAVED} not written: {type(e).__name__}", flush=True)

    # ---- one model: from what is to what should be ----
    async def _match(self, name, order):
        install, me = order["install_id"], self.w.id
        here = self._here(order)
        serves = here and me in [m["id"] for m in order["machines"]]
        if self.now and self.now.name == name and not (here and self.now.order["install_id"] == install):
            await self.now.stop()
        self.queue.pop(name, None)
        found, kept = await asyncio.to_thread(self._folders, name), None
        if (here or found or name in self.saved) and self.saved.get(name, {}).get("order") != order:
            self._remember(name, order=order)
        for folder, mark in found:
            old = mark["order"]
            if here and old["install_id"] == install:
                kept = folder, mark
            elif old["rev"] <= order["rev"]:
                if not here:
                    await self._say(name, state="removing", error=None)
                if self.serving.get(name) == old["install_id"]:
                    await self._unserve(name)
                await self._drop(old["install_id"])
                await in_thread(partial(_wipe, folder))
        if not serves or self.serving.get(name) != install:
            await self._unserve(name)
        if not here:
            if name in self.stale:
                await self._say(name, rev=order["rev"], state="removing")
            elif self.have.pop(name, None):
                await self.kv.delete(f"have.{me}.{name}")
            return
        failed = self.saved[name].get("failed")
        if failed and failed["rev"] != order["rev"]:
            if serves and failed["next"] != order["next"]:  # a move to another machine began or was given up
                failed = {**failed, "rev": order["rev"], "next": order["next"]}
            else:  # the user asked for another try
                failed = None
            self._remember(name, failed=failed)
        if self.now and self.now.name == name:  # it goes on
            await self._say(name, rev=order["rev"])
        elif kept and kept[1].get("ready") and await in_thread(partial(self._intact, order, kept[0])):
            if serves:
                await self._serve(name, order, *kept)
            else:  # it only gets ready to take over
                await self._drop(install)
            await self._say(name, new=True, rev=order["rev"], state="ready", vram_mb=kept[1]["vram_mb"],
                            bytes_done=size(order))
        elif failed:
            await self._say(name, rev=order["rev"], state="failed", error=failed["error"])
        else:
            await self._unserve(name)  # a file of it is gone
            await self._say(name, new=True, rev=order["rev"], state="pending")
            if kept or self.w.me["accept_installs"]:  # what it has begun it ends
                self.queue[name] = order
                self.more.set()

    async def _say(self, name, new=False, **news):
        """Tell the hub how far a model is."""
        order = self.wanted[name]
        fresh = {"v": 1, "name": name, "rev": order["rev"], "state": "pending", "bytes_done": 0,
                 "bytes_total": size(order), "runner_bytes": 0, "vram_mb": None, "error": None}
        async with self.telling:
            self.have[name] = {**fresh, **({} if new else self.have.get(name, {})), "install_id": order["install_id"],
                               **news, "ts": time.time()}
            try:
                await self.kv.put(f"have.{self.w.id}.{name}", core.enc(self.have[name]))
            except Exception as e:  # said again at the next look
                print(f"{name}: the hub was not told: {type(e).__name__}", flush=True)

    # ---- the disk ----
    def _folder(self, order):
        return f"{order['name']}-{order['install_id'][:8]}-{self.w.id[:8]}"

    def _folders(self, name):
        """[(folder, its mark)] of this model that this machine made for this hub. Others are left alone."""
        roots = {Path(self.w.me["models_dir"]), *(Path(s["folder"]).parent for s in self.saved.values()
                                                  if s.get("folder"))}  # models_dir may have been changed since
        hub, found = identity.hub_id(self.home), []
        for folder in (f for root in roots for f in root.glob(f"{name}-*-{self.w.id[:8]}")):
            if _link(folder) or _link(folder / MARK):
                continue
            mark = _read(folder / MARK)
            order = mark.get("order")
            if mark.get("machine_id") == self.w.id and check(order, hub, name) and folder.name == self._folder(order):
                found.append((folder, mark))
        return found

    def _intact(self, order, folder):
        """All that a model needs to run is still here."""
        if order["runner"] == "recipe":
            recipe = recipes().get(order["recipe"], {})
            return recipe.get("commit") == order["commit"] and (folder / "env" / ".ok").is_file()
        return not runner_bytes((self.built or llama_build())[0]) and all(
            (folder / f["path"]).is_file() and (folder / f["path"]).stat().st_size == f["bytes"]
            for f in order["files"])

    # ---- serving ----
    async def _serve(self, name, order, folder, mark):
        install = order["install_id"]
        if install not in self.w.slots:
            adapter = self.tested.pop(install, None) or await in_thread(
                partial(self._adapter, order, folder, await self._build()))
            adapter.install_id = install
            adapter.vram_mb = self._need(adapter, max(order["vram_mb"], mark["vram_mb"] or 0), await self.w.vram())
            try:
                await self.w.add(install, adapter)
            except BaseException:
                await self.w.remove(install)
                raise
        self.serving[name] = install
        self.w.slots[install].adapter.sole = len(order["machines"]) == 1 and not order["next"]

    @staticmethod
    def _need(adapter, mb, card):
        """MB it takes of the card. None: there is one, but it runs without: the rules of the card are not for it."""
        return None if card and getattr(adapter, "on", None) == "cpu" else mb

    async def _unserve(self, name):
        """Take no new job, let the running ones end, free the memory."""
        if install := self.serving.pop(name, None):
            await self.w.remove(install)

    async def _drop(self, install):
        """The model that is still loaded from its test is not needed."""
        if adapter := self.tested.pop(install, None):
            await adapter.unload()

    def _adapter(self, order, folder, build):
        """What runs the model. In a thread: it looks at the disk."""
        if order["runner"] == "llama":
            return runner.Llama(order["name"], tools.ensure("llama.cpp", build[0]), folder / order["main"],
                                context=order["context"], vram_mb=order["vram_mb"], device=build[1], kind=order["kind"],
                                mmproj=order["mmproj"] and folder / order["mmproj"])
        recipe = recipes()[order["recipe"]]
        platform = "windows" if os.name == "nt" else "macos"
        path = [str(tools.ensure(t, platform)) for t in recipe.get("tools") or []]
        env = {"AI_HUB_WEIGHTS": str(folder / "weights"), "AI_HUB_CODE": str(folder / "code"),
               "PATH": os.pathsep.join([*path, os.environ.get("PATH", "")])}
        return runner.Recipe({**recipe, "name": order["name"]}, _python(folder), RECIPES / order["recipe"] / "serve.py",
                             env)

    # ---- installing, one after the other ----
    async def _installs(self):
        while True:
            self.more.clear()
            if not self.queue:
                await self.more.wait()
                continue
            name = min(self.queue, key=lambda n: (self.queue[n]["created"], n))
            self.now = job = _Job(self.queue.pop(name))
            error = None
            try:
                await self._install(job)
            except _Stopped:
                pass
            except Exception as e:
                code = getattr(e, "code", None) if isinstance(e, Failed) else (
                    "disk_full" if getattr(e, "errno", None) == errno.ENOSPC else "env")
                text = str(e) if isinstance(e, Failed) else f"{type(e).__name__}: {e}"
                error = {"code": code, "message": runner.FOLDERS.sub("", text)[:2000]}
            self.now = None
            if not job.stopped:
                if error:
                    print(f"{name}: not installed: {error['code']}: {error['message']}", flush=True)
                    order = self.wanted[name]  # it may have changed since, for this same install
                    self._remember(name, failed={"rev": order["rev"], "next": order["next"], "error": error})
                self._settle(name)
            job.ended.set()

    async def _install(self, job):
        order, name = job.order, job.name
        folder, mark = next((f for f in await asyncio.to_thread(self._folders, name)
                             if f[1]["order"]["install_id"] == order["install_id"]), (None, {}))
        if not folder:
            folder = Path(self.w.me["models_dir"]) / self._folder(order)
            folder.mkdir(parents=True, exist_ok=True)
            mark = {"v": 1, "machine_id": self.w.id, "ready": False, "vram_mb": None}
        mark = {**mark, "order": order}
        _write(folder / MARK, mark)
        self._remember(name, folder=str(folder))
        await self._say(name, state="downloading", error=None)
        build = await self._build() if order["runner"] == "llama" else None
        await self._get(job, folder, build)
        job.done = job.total
        await self._progress(job, "preparing")
        if order["runner"] == "recipe":
            await self._watched(job, partial(self._environment, job, folder))
        adapter = await in_thread(partial(self._adapter, order, folder, build))
        if job.stopped:
            raise _Stopped
        job.adapter = adapter
        try:
            await self._say(name, state="testing")
            measured = await self._test(job, adapter)
            if job.stopped:
                raise _Stopped
            _write(folder / MARK, {**mark, "ready": True, "vram_mb": measured})
        except BaseException:
            await adapter.unload()
            raise
        finally:
            job.adapter = None
        self.tested[order["install_id"]] = adapter

    async def _progress(self, job, state, error=None):
        await self._say(job.name, state=state, bytes_done=job.done, bytes_total=job.total, runner_bytes=job.runner,
                        error=error)

    async def _watched(self, job, work):
        """Do `work` in a thread and tell the hub every second how far it is."""
        task = asyncio.ensure_future(in_thread(work))
        try:
            while not (await asyncio.wait({task}, timeout=1))[0]:
                if job.told != job.now:
                    job.told = job.now
                    await self._progress(job, job.state)
            return task.result()
        finally:
            task.cancel()

    async def _get(self, job, folder, build):
        """Download what is missing. Network errors are tried again by themselves, the others wait for the user."""
        token, tries, best, moved = None, 0, 0, time.monotonic()
        while True:
            try:
                return await self._watched(job, partial(self._download, job, folder, build, token))
            except fetch.FetchError as e:
                error = Failed(e.code, e.message)
            except tools.ToolError as e:
                error = Failed(e.reason if e.reason in ("network", "disk_full") else "tool", str(e))
            if job.stopped:
                raise _Stopped
            if error.code == "gated" and not token:  # not before: a public model must not fail on a withdrawn token
                try:
                    asked = await self.w.nc.request("ai.hub.hf-token", b"", timeout=5)
                    if token := core.dec(asked.data).get("token"):  # it stays in memory
                        continue
                except (NatsError, OSError):
                    error = Failed("network", "the hub did not answer when it was asked for the Hugging Face token")
            if error.code != "network":
                raise error
            if job.done > best:
                best, tries, moved = job.done, 0, time.monotonic()
            if time.monotonic() - moved >= GIVE_UP:
                raise error
            job.told = job.now
            # why it stands still
            await self._progress(job, "downloading", {"code": error.code, "message": error.message})
            await job.sleep(WAITS[min(tries, len(WAITS) - 1)])
            tries += 1

    def _download(self, job, folder, build, token):
        order = job.order
        if order["runner"] == "llama":
            before = job.runner = runner_bytes(build[0])
            job.total = before + size(order)
            tools.ensure("llama.cpp", build[0], lambda done, _: job.step(done))
            return fetch.download(order["repo"], order["commit"], order["files"], folder, token,
                                  lambda done, _: job.step(before + done))
        recipe = recipes().get(order["recipe"], {})  # never from the order: it comes with the hub's own code
        if recipe.get("commit") != order["commit"]:
            raise Failed("env", f"this machine does not have this version of the recipe {order['recipe']}: update it")
        sources, before = defaultdict(list), 0
        for f in recipe["files"]:
            sources[f["repo"], f["commit"]].append(f)
        job.total = size(recipe)
        for (repo, commit), files in sources.items():
            fetch.download(repo, commit, files, folder / "weights" / repo.replace("/", "--"), token,
                           lambda done, _, before=before: job.step(before + done))
            before += sum(f["bytes"] for f in files)

    def _environment(self, job, folder):
        """The Python of a recipe, and its code: made again unless it was finished."""
        recipe, env = recipes()[job.order["recipe"]], folder / "env"
        if (env / ".ok").is_file():
            return
        for old in (env, folder / "code"):
            shutil.rmtree(old, ignore_errors=True)
        try:
            if code := recipe.get("code"):
                data = b"".join(tools._download(code["url"], job.name))
                if hashlib.sha256(data).hexdigest() != code["sha256"]:
                    raise Failed("hash_mismatch", "the code of the recipe does not match its SHA-256")
                (folder / "code.zip").write_bytes(data)
                tools._unpack(folder / "code.zip", folder / "code", job.name)
            uv = tools.ensure("uv", "windows" if os.name == "nt" else "macos") / ("uv.exe" if os.name == "nt" else "uv")
        except tools.ToolError as e:
            raise Failed(e.reason if e.reason in ("network", "disk_full") else "tool", str(e)) from None
        cache = str(folder.parent / ".uv-cache")  # the environments share what they have in common
        self._command(job, [uv, "venv", "--python", recipe["python"], env], cache)
        self._command(job, [uv, "pip", "install", "--python", _python(folder), "--require-hashes", "--no-build", "-r",
                            RECIPES / job.order["recipe"] / "requirements.lock"], cache)
        (env / ".ok").touch()

    def _command(self, job, args, cache):
        env = {k: os.environ[k] for k in runner.RECIPE_ENV if k in os.environ}
        env.update(UV_CACHE_DIR=cache, UV_NO_CONFIG="1", UV_PYTHON_PREFERENCE="only-managed")
        child = runner._Child([str(a) for a in args], env, None, subprocess.DEVNULL)  # it ends with this process
        try:
            while child.alive():
                if job.stopped:
                    raise _Stopped
                time.sleep(0.1)
        finally:
            child.stop()
            child.wait()
        if child.p.returncode:
            raise Failed("env", "\n".join([f"uv ended with {child.p.returncode}", *child.tail]))

    # ---- the first run ----
    async def _test(self, job, adapter):
        """Load the model by the rules of the card and ask it something -> MB it takes."""
        end = time.monotonic() + GIVE_UP
        while True:
            free = await self.w.vram()
            need = self._need(adapter, job.order["vram_mb"], free)
            async with self.w.load:  # nothing else loads meanwhile
                if not self.w.whole and (need is None or await self.w._room(job.order["install_id"], need, True)):
                    if job.stopped:
                        raise _Stopped
                    if self.have[job.name]["error"]:
                        await self._say(job.name, error=None)
                    return await self._try(job, adapter)
            error = {"code": "out_of_memory", "message": f"waiting for memory: {need} MB needed, "
                                                         f"{free[1] if free else 0} MB free"}
            if time.monotonic() > end:
                raise Failed(**error)
            if self.have[job.name]["error"] != error:
                await self._say(job.name, error=error)
            await job.sleep(ROOM)

    async def _try(self, job, adapter):
        before = await self.w.vram()
        try:
            await self._ask(job.order, adapter)
        except Exception as e:
            if job.stopped:
                raise _Stopped from None
            why = str(e) or type(e).__name__
            if OUT_OF_MEMORY.search(why):
                raise Failed("out_of_memory", f"{job.order['vram_mb']} MB estimated, "
                                              f"{before[1] if before else 0} MB were free\n{why}") from None
            raise Failed("load_failed" if isinstance(e, runner.LoadFailed) else "test_failed", why) from None
        after = await self.w.vram()
        used = before[1] - after[1] if before and after and adapter.device == "cuda" else 0
        return used if used > 0 else await asyncio.to_thread(adapter.memory_mb) or 0

    async def _ask(self, order, adapter):
        if order["runner"] == "recipe":
            test = recipes()[order["recipe"]]["test"]
            file = {"audio_path": str(RECIPES / order["recipe"] / test["file"])} if test.get("file") else {}
            await adapter.run(test["action"], {**(test.get("input") or {}), **file})
        elif order["kind"] == "embedding":
            answer = await adapter.run("embedding", {"input": "Hello"})
            if not answer["data"][0]["embedding"]:
                raise ValueError("the model gave no embedding")
        else:
            answer = await adapter.run("chat", {"messages": [{"role": "user", "content": "Hello"}], "max_tokens": 8})
            said = answer["choices"][0]["message"]
            if not (said.get("content") or said.get("reasoning_content")):  # a model that thinks first
                raise ValueError("the model gave no answer")
