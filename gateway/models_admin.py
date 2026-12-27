"""/v1/admin/models and /v1/admin/hf-token (add-model-install design, sections 2, 7, 10 and 13): which models the hub
has and on which machine. models.json in the hub folder is the original of every order, also of those that remove a
model. The bucket AIMODELS only carries them to the machines and is written again from the file whenever it differs.
Everything here runs on the event loop of d3_gateway.LINK, one change at a time."""
import asyncio, contextlib, json, os, re, tempfile, time, uuid
from urllib.parse import parse_qs, urlsplit

from nats.js.api import KeyValueConfig
from nats.js.errors import APIError, BadRequestError

import d3_gateway
from hub import core, fetch, hf, identity, models, placement

LOOK = 10     # seconds between full comparisons of the file and the bucket
PATIENCE = 5  # seconds a request waits for the first look
TOKEN_FILE, FILE = "hf-token.txt", "models.json"
MODEL = f"/v1/admin/models/{models.NAME.pattern}"
ROUTES = [("POST", r"/v1/admin/models/inspect"), ("GET", r"/v1/admin/models"), ("POST", r"/v1/admin/models"),
          ("POST", r"/v1/admin/models/adopt"), ("PATCH", MODEL), ("DELETE", MODEL),
          ("PUT", r"/v1/admin/hf-token"), ("DELETE", r"/v1/admin/hf-token")]
SHOWN = "repo", "commit", "author", "runner", "recipe", "kind", "unsupported", "gated", "access", "license", \
        "suggested_name", "context", "context_max", "gguf_repos"
_book = None


class Refused(d3_gateway.Err):
    def __init__(self, code, reason, msg, **details):
        super().__init__(code, msg)
        self.reason, self.details = reason, details


def bad(msg):
    return Refused(422, "bad_request", msg)


async def wanted(nc):
    """The models the hub has, from memory: [{"name", "install_id", "kind", "ever_ready", "machines": [{"id", "name",
    "state"}]}]."""
    book = _of(nc)
    return [{"name": o["name"], "install_id": o["install_id"], "kind": o["kind"],
             "ever_ready": o["install_id"] in book.ready,
             "machines": [{**m, "state": book.about(o, m["id"])["state"]} for m in o["machines"]]}
            for o in book.live()] if book else []


async def handle(nc, method, path, body, source):
    """One request -> (status, answer). Refused says why not."""
    url = urlsplit(path)
    what = url.path.removeprefix("/v1/admin/")
    book = _of(nc)
    if not book:
        raise Refused(503, "hub_unreachable", "this machine does not know the certificate of its hub")
    if what == "hf-token":
        await asyncio.to_thread(_save_token, _token_of(body) if method == "PUT" else None)
        _log("hf-token", "saved" if method == "PUT" else "deleted", source)
        return 204, {}
    if what == "models/inspect":
        return 200, await _inspect(book, _fields(body, {"source"}, {"context"}))
    try:
        await asyncio.wait_for(book.seen.wait(), PATIENCE)
    except asyncio.TimeoutError:
        raise Refused(503, "hub_unreachable", "the list of models cannot be read now") from None
    if method == "GET":
        return 200, await book.list()
    if what == "models":
        return 202, await _install(book, body, source)
    if what == "models/adopt":
        return 202, await _adopt(book, body, source)
    name = what.split("/")[1]
    if method == "DELETE":
        rev = parse_qs(url.query).get("rev", [""])[0]
        if not re.fullmatch(r"[0-9]{1,16}", rev):
            raise bad("say which version you see: ?rev=<rev>")
        return 202, await _remove(book, name, int(rev), source)
    return 202, await _change(book, name, body, source)


def _of(nc):
    """The Book of this connection. None: no hub certificate, so there is no hub to give orders for."""
    global _book
    if not _book or _book.nc is not nc:
        hub = identity.hub_id()
        if _book:
            _book.task.cancel()
        _book = Book(nc, hub) if hub else None
    return _book


def _log(name, action, source):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} models: {name}: {action}, asked by {source}", flush=True)


def _fields(body, needed, more=frozenset()):
    if not isinstance(body, dict) or not needed <= body.keys() <= needed | more:
        raise bad(f"the body must be a JSON object with {sorted(needed)}"
                  + (f" and maybe {sorted(more)}" if more else ""))
    return body


# ---- the token of Hugging Face ----

def _token():
    try:
        return (core.hub_dir() / TOKEN_FILE).read_text(encoding="utf-8-sig").strip() or None
    except (OSError, ValueError):
        return None


def _token_of(body):
    token = _fields(body, {"token"})["token"]
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,500}", token.strip()):
        raise bad("token: the text that Hugging Face gave you, such as hf_...")
    return token.strip()


def _save_token(token):
    path = core.hub_dir() / TOKEN_FILE
    if not token:
        return path.unlink(missing_ok=True)
    fd, part = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # private from the first moment
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token)
        identity._patient(lambda: os.replace(part, path))
    except BaseException:
        os.unlink(part)
        raise


# ---- the orders ----

class Book:
    """The orders of this hub and what the machines say about them, for one connection."""

    def __init__(self, nc, hub):
        self.nc, self.hub = nc, hub
        saved = core.read(FILE)
        orders = saved.get("orders")
        self.orders = {n: o for n, o in (orders if isinstance(orders, dict) else {}).items()
                       if models.check(o, hub, n)}  # name -> order, also those that remove
        # A machine may have a model this file does not know. Newer than the file: it was installed after the backup
        # this host was made from. Older: the file was lost, and nobody can tell whether the model was removed since.
        self.begun = saved["begun"] if type(saved.get("begun")) is int else 0 if orders else _now()
        self.ready = set(saved.get("ready") or [])  # install ids that were ready once
        self.have = {}  # (machine id, name) -> what that machine says
        self.lock, self.seen = asyncio.Lock(), asyncio.Event()  # seen: the bucket was read
        self.kv = None
        self.task = asyncio.ensure_future(self._run())

    def live(self):
        return [o for _, o in sorted(self.orders.items()) if not o["deleted"]]

    def about(self, order, mid):
        """What a machine says about this install."""
        said = self.have.get((mid, order["name"])) or {}
        if said.get("install_id") != order["install_id"] or (
                said["state"] == "failed" and said["rev"] != order["rev"]):  # it was asked to try again
            said = {}
        return {"state": said.get("state", "pending"), "bytes_done": said.get("bytes_done", 0),
                "bytes_total": said.get("bytes_total", models.size(order)),
                "runner_bytes": said.get("runner_bytes", 0), "error": said.get("error")}

    def memory(self, order):
        """MB the model takes: the estimate, or what was measured if that is more."""
        said = [self.have.get((mid, order["name"])) or {} for mid in models.places(order)]
        return max([order["vram_mb"], *(h.get("vram_mb") or 0 for h in said
                                        if h.get("install_id") == order["install_id"])])

    async def write(self, order):
        """The file first, then the bucket. Call this with the lock."""
        orders = {**self.orders, order["name"]: order}
        await self._save(orders)
        self.orders = orders
        await self.kv.put(f"want.{order['name']}", core.enc(order))

    async def _save(self, orders):
        self.ready &= {o["install_id"] for o in orders.values() if not o["deleted"]}
        await asyncio.to_thread(core.save, FILE, {"v": 1, "begun": self.begun, "orders": orders,
                                                  "ready": sorted(self.ready)})

    # ---- the machines ----
    async def machines(self):
        """The rows of GET /v1/machines, with `features`."""
        return core.dec((await self.nc.request(f"{core.REG}.machines", core.enc({"install": True}), timeout=3)).data)

    def table(self, model, rows, machine=None, but=None):
        """Which machine can hold the model; `but`: the name of an order that does not count."""
        return placement.place(model, rows, [{**o, "vram_mb": self.memory(o)} for o in self.live()
                                             if o["name"] != but], machine)

    def view(self, order, rows):
        """A model as the API shows it."""
        known = {r["id"]: r for r in rows}

        def machine(m):
            row = known.get(m["id"], {})
            return {"id": m["id"], "name": row.get("name") or m["name"], "online": bool(row.get("online"))}
        now, to = order["machines"][0], order["next"]  # ponytail: of an adopted model on several machines the first
        return {**{k: order[k] for k in ("name", "rev", "repo", "commit", "kind", "runner")},
                "license": order.get("license"), "context": order["context"], "vram_mb": self.memory(order),
                "install_id": order["install_id"], "machine": machine(now), **self.about(order, now["id"]),
                "move": to and {"machine": machine(to), **self.about(order, to["id"])}}

    async def list(self):
        rows = await self.machines()
        return {"hf_token": bool(_token()), "models": [self.view(o, rows) for o in self.live()],
                "recipes": [{"name": n, "title": r.get("title"), "repo": r["repo"], "license": r.get("license"),
                             "commercial": r.get("commercial"), "vram_mb": r["vram_mb"],
                             "download_bytes": models.size(r),
                             "installed": any(o["recipe"] == n for o in self.live())}
                            for n, r in models.recipes().items()]}

    # ---- keeping the bucket, the file and the machines together ----
    async def _run(self):
        async def token(msg):
            await msg.respond(core.enc({"token": _token()}))
        told = None
        while not self.nc.is_closed:
            try:
                told = told or await self.nc.subscribe("ai.hub.hf-token", cb=token)
                await self._open()
                async for news in models.follow(self.nc, ">", LOOK):
                    if isinstance(news, dict):
                        self.have = {}
                        for key, value in news.items():
                            self._heard(key, value)
                        await self._heal(news)
                        self.seen.set()
                    elif not self._heard(*news):
                        continue
                    await self._moves()
                    if isinstance(news, dict):
                        await self._sweep()
            except Exception as e:
                if self.nc.is_closed:
                    return
                print(f"models: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(1)

    async def _open(self):
        js = self.nc.jetstream()
        try:
            self.kv = await js.create_key_value(config=KeyValueConfig(bucket=models.BUCKET, history=1))
        except (BadRequestError, APIError):  # there with other settings, from another version
            self.kv = await js.key_value(models.BUCKET)

    def _heard(self, key, value):
        """What a machine says -> True when it is news of a machine."""
        try:
            kind, mid, name = key.split(".")
        except ValueError:
            return False
        said = value and models.parse(value)
        if kind != "have" or said and not (type(said.get("rev")) is int and isinstance(said.get("state"), str)):
            return False
        if said:
            self.have[mid, name] = said
        else:
            self.have.pop((mid, name), None)
        return True

    async def _heal(self, news):
        """Make the bucket match the file, but learn from newer orders: this host may have an old copy of the file."""
        async with self.lock:
            orders, seen = dict(self.orders), {}
            for key, value in news.items():
                if key.startswith("want."):
                    self._learn(orders, key[5:], models.parse(value))
                    seen[key[5:]] = models.parse(value)
            for (mid, name), said in list(self.have.items()):
                if said["rev"] > orders.get(name, {"rev": -1})["rev"]:
                    with contextlib.suppress(Exception):  # that machine is off: at the next look
                        asked = await self.nc.request(f"ai.machine.{mid}.order", core.enc({"name": name}), timeout=1)
                        order = models.parse(asked.data)
                        if name in orders or models.check(order, self.hub, name) and order["created"] >= self.begun:
                            self._learn(orders, name, order)
            new = {o["install_id"] for o in orders.values() if self._was_ready(o)} - self.ready
            if new or orders != self.orders:
                self.ready |= new
                await self._save(orders)
                self.orders = orders
            for name, order in self.orders.items():
                if seen.get(name) != order:
                    await self.kv.put(f"want.{name}", core.enc(order))

    def _learn(self, orders, name, order):
        if models.check(order, self.hub, name) and order["rev"] > orders.get(name, {"rev": -1})["rev"]:
            orders[name] = order

    def _was_ready(self, order):
        return not order["deleted"] and any(self.about(order, m["id"])["state"] == "ready" for m in order["machines"])

    async def _moves(self):
        """The new machine has it: it takes over. Also notes what is ready for the first time."""
        for name, order in list(self.orders.items()):
            to = order["next"]
            if order["install_id"] not in self.ready and self._was_ready(order):
                async with self.lock:
                    self.ready.add(order["install_id"])
                    await self._save(self.orders)
            if not self._moved(order) or not any(
                    r["id"] == to["id"] and r["online"] for r in await self.machines()):
                continue
            async with self.lock:
                if self.orders.get(name) is order:  # nobody changed it meanwhile
                    self.ready.add(order["install_id"])
                    await self.write({**order, "rev": _now(order), "machines": [to], "next": None})
                    print(f"models: {name}: moved", flush=True)

    def _moved(self, order):
        if order["deleted"] or not order["next"]:
            return False
        said = self.have.get((order["next"]["id"], order["name"])) or {}
        # the rev of this very move: an older `ready` is from before that machine gave the model away
        return (said.get("state"), said.get("install_id"), said.get("rev")) == (
            "ready", order["install_id"], order["rev"])

    async def _sweep(self):
        """The jobs that wait for a model that was removed will never run: say so."""
        desk = await d3_gateway.LINK.desk(self.nc)
        mine = {o["install_id"]: o["deleted"] for o in self.orders.values()}
        lines = {t.line for t in desk.tickets.values() if models.HEX.fullmatch(t.line)}
        gone = {line for line in lines if mine.get(line, True)}
        if gone - mine.keys():  # also of an install that was replaced; not of one this host has not heard of yet
            gone -= {r.get("install_id") for r in await d3_gateway._rows(self.nc)
                     if r["age"] <= d3_gateway.STALE} - mine.keys()
        for line in gone:
            await desk.remove(line, running=False)


def _now(order=None):
    """A `rev`: milliseconds, and always more than the one before."""
    return max(int(time.time() * 1000), order["rev"] + 1 if order else 0)


# ---- the requests ----

async def _read_hf(source, context=None):
    try:
        return await asyncio.to_thread(hf.inspect, source, context, _token(), list(models.recipes().values()))
    except hf.HfError as e:
        raise Refused(502 if e.reason in ("hf_unreachable", "hf_rate_limited") else 422, e.reason,
                      e.message) from None


def _tables(book, found, rows):
    """{main file: which machine can hold that option}, and the option to suggest is marked."""
    tables = {o["main"]: book.table({**o, "runner": found["runner"], "gpu": found.get("gpu")}, rows)
              for o in found["options"]}
    if tables:
        hf.select(found, lambda o: placement.fits(tables[o["main"]]))
    return tables


async def _inspect(book, body):
    found, rows = await asyncio.gather(_read_hf(body["source"], body.get("context")), book.machines())
    tables = _tables(book, found, rows)
    options = [{**{k: o[k] for k in ("file", "quant", "download_bytes", "vram_mb", "selected")},
                "suggested_machine": tables[o["main"]]["choice"], "why": tables[o["main"]]["why"],
                "machines": tables[o["main"]]["machines"]} for o in found["options"]]
    return {**{k: found.get(k) for k in SHOWN}, "options": options}


def _check_name(book, name, rows):
    if not models.NAME.fullmatch(name) or name.startswith(("muse-", "flow-")):
        raise Refused(422, "bad_name", "a name has 1 to 48 of a-z, 0-9 and -, does not begin with - and is not one of "
                                       "Muse Studio (muse-, flow-)")
    if not book.orders.get(name, {"deleted": True})["deleted"] or any(
            r["capability"] == name and not r.get("install_id") for r in rows):
        raise Refused(422, "name_taken", f"there is a model named {name} already")


def _place(book, model, rows, machine, but=None):
    """-> {"id", "name"} of the machine that gets the model."""
    table = book.table(model, rows, machine, but)
    if table["choice"]:
        return next({"id": r["id"], "name": str(r["name"] or "")} for r in table["machines"]
                    if r["id"] == table["choice"])
    if machine:
        row = next((r for r in table["machines"] if r["id"] == machine), None)
        raise Refused(409, "not_eligible", "this machine cannot hold the model", **({"machine": row} if row else {}))
    raise Refused(409, "no_machine", "no machine can hold the model", machines=table["machines"])


def _order(book, found, option, name, machines):
    old = book.orders.get(name)
    rev = _now(old)
    return {"v": 1, "hub_id": book.hub, "name": name, "rev": rev, "install_id": uuid.uuid4().hex, "created": rev,
            "deleted": False, "kind": found["kind"], "runner": found["runner"], "recipe": found["recipe"],
            "repo": found["repo"], "commit": found["commit"],
            "files": [{k: f[k] for k in ("path", "bytes", "sha256")} for f in option["files"]],
            "main": option["main"], "mmproj": option["mmproj"], "context": found["context"],
            "vram_mb": option["vram_mb"], "license": found["license"]["id"], "author": found["author"],
            "machines": machines, "next": None}


async def _install(book, body, source):
    _fields(body, {"repo", "commit"}, {"file", "name", "machine", "context"})
    if not all(isinstance(body.get(k, ""), str) for k in ("repo", "commit", "file", "name", "machine")) or not (
            fetch.REPO.fullmatch(body["repo"]) and fetch.COMMIT.fullmatch(body["commit"])):
        raise bad("repo, commit (40 hex digits, from inspect), file, name and machine must be text")
    # read again, that very commit: nothing the caller says about the files counts
    found, rows, models_now = await asyncio.gather(
        _read_hf(f"{fetch.HOST}/{body['repo']}/tree/{body['commit']}", body.get("context")), book.machines(),
        d3_gateway._rows(book.nc))
    if found["commit"] != body["commit"]:
        raise bad("this is not the version the hub would install: look at the model again")
    if found["unsupported"]:
        raise Refused(422, "unsupported", found["unsupported"]["message"], unsupported=found["unsupported"])
    async with book.lock:  # from here on the choice counts what the one before has taken
        _tables(book, found, rows)
        options = found["options"]
        if "file" in body:
            option = next((o for o in options if o["file"] == body["file"]), None)
            if not option:
                raise bad("there is no such file to install in this version")
            suggested = hf._name(option["main"]) if option["main"] else found["suggested_name"]
        else:
            option = next((o for o in options if o["selected"]), options[0])
            suggested = found["suggested_name"]
        name = body.get("name", suggested)
        _check_name(book, name, models_now)
        machine = _place(book, {**option, "runner": found["runner"], "gpu": found.get("gpu")}, rows,
                         body.get("machine"))
        order = _order(book, found, option, name, [machine])
        if not models.check(order, book.hub, name):  # no machine would take it
            raise Refused(422, "unsupported", "the hub cannot install this model")
        await book.write(order)
    _log(name, f"install on {machine['id']}", source)
    return book.view(order, rows)


def _current(book, name, rev, rows):
    """The order as the caller sees it, or Refused."""
    order = book.orders.get(name)
    if not order or order["deleted"]:
        raise Refused(404, "no_such_model", f"there is no model named {name}")
    if rev != order["rev"]:
        raise Refused(409, "changed", "the model was changed meanwhile", model=book.view(order, rows))
    return order


async def _remove(book, name, rev, source):
    rows = await book.machines()
    async with book.lock:
        order = {**_current(book, name, rev, rows), "deleted": True}
        order["rev"] = _now(order)
        await book.write(order)
    _log(name, "remove", source)
    with contextlib.suppress(Exception):  # else at the next look
        await book._sweep()
    return {**book.view(order, rows), "state": "removing"}


async def _change(book, name, body, source):
    move = isinstance(body, dict) and "machine" in body
    _fields(body, {"rev", "machine" if move else "retry"})
    if type(body["rev"]) is not int or not (isinstance(body["machine"], str) if move else body["retry"] is True):
        raise bad('send {"rev", "machine": "<id>"} or {"rev", "retry": true}')
    rows = await book.machines()
    async with book.lock:
        order = _current(book, name, body["rev"], rows)
        new = {**order, "rev": _now(order)}
        if not move:
            if not any(book.about(order, mid)["state"] == "failed" for mid in models.places(order)):
                raise Refused(409, "not_failed", "nothing failed: there is nothing to try again")
        elif body["machine"] in [m["id"] for m in order["machines"]]:  # it stays where it is
            new["next"] = None
        elif body["machine"] != (order["next"] or {}).get("id"):
            recipe = models.recipes().get(order["recipe"], {})
            model = {"runner": order["runner"], "vram_mb": book.memory(order), "download_bytes": models.size(order),
                     "gpu": recipe.get("gpu")}
            new["next"] = _place(book, model, rows, body["machine"], but=name)
        if move and new["next"] == order["next"]:  # nothing to change
            return book.view(order, rows)
        await book.write(new)
    _log(name, f"move to {body['machine']}" if move else "try again", source)
    return book.view(new, rows)


async def _adopt(book, body, source):
    """An adapter that was set up by hand becomes a model of the hub, on the machines that have it."""
    name = _fields(body, {"name"})["name"]
    recipe = models.recipes().get(name) if isinstance(name, str) else None
    rows, all_rows = await asyncio.gather(d3_gateway._rows(book.nc), book.machines())
    rows = [r for r in rows if r["capability"] == name and not r.get("install_id")]
    if not recipe or not rows:
        raise Refused(404, "no_such_model", "no machine has a model of this name that the hub could manage")
    able = {m["id"]: m for m in all_rows if models.FEATURE in (m.get("features") or [])}
    if old := sorted({r["machine"] for r in rows if r.get("machine_id") not in able}):
        raise Refused(409, "old_worker", "update AI Hub on these machines first", machines=old)
    found = await _read_hf(recipe["repo"])
    async with book.lock:
        _check_name(book, name, [])
        # ponytail: a job sent between this look and the order waits in the old line; the router would have to hold it
        if await _waits(book, name):
            raise Refused(409, "jobs_waiting", "jobs still wait for this model")
        ids = sorted({r["machine_id"] for r in rows})
        order = _order(book, found, found["options"][0], name,
                       [{"id": i, "name": str(able[i].get("name") or "")} for i in ids])
        await book.write(order)
    _log(name, "manage", source)
    return book.view(order, all_rows)


async def _waits(book, name):
    desk = await d3_gateway.LINK.desk(book.nc)
    _, old, running = await desk._rest(name)
    return old or running or any(t.line == name for t in desk.tickets.values())
