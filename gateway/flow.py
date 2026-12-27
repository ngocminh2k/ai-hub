"""Google Flow in the router (add-managed-services design, section 4): the owner's own ego lite makes the images and
videos of flow-image and flow-video. services/flow/bridge.py drives it; here are the switch, the chosen profiles, the
line, the files and the answers. Off, which is the default, flow-* goes on to muse-studio as before.
In the folder flow of the hub folder: settings.json, seen.json (the profiles ego lite had last, and what was last
known of each), tasks/ (videos), media/ (results, never deleted) and tmp/ (reference files, for as long as a job)."""
import base64, binascii, collections, email, json, os, re, shutil, tempfile, threading, time, uuid
from pathlib import Path
from types import SimpleNamespace

import d3_gateway
from hub import core, identity
from services.flow import bridge

SUPPORTED = os.name == "nt"  # a Mac waits for task 1.3
MODELS = {"flow-image": "/v1/images/generations", "flow-video": "/v1/videos"}
ROUTES = [("GET", r"/v1/admin/services"), ("PUT", r"/v1/admin/services/flow/profiles"),
          ("POST", r"/v1/admin/services/flow/check"), ("POST", r"/v1/admin/services/[A-Za-z0-9._-]+")]
OWN = re.compile(r"/v1/(?:videos/(flow-[0-9a-f]{32})(/content)?|media/(flow-[0-9a-f]{32}\.(?:png|jpg|webp|mp4)))")
LINK = re.compile(r"(?:https?://([^/\s?#@]+))?/v1/media/([^/\s]+)")
SETTINGS, SEEN = "flow/settings.json", "flow/seen.json"
MAX_WAITING = 10
LOOK = 30  # seconds a list of the profiles is good for in GET /v1/models, which never waits for a new one
SIGNED_OUT = ("not_signed_in", "no_access")
SIGNED_IN = ("ok", "no_credits", "needs_consent")
EGO = {"name": "ego lite", "maker": "Citro Labs", "url": "https://lite.ego.app/"}
MIB = 1024 * 1024
MAX_FILES, MAX_FILE, MAX_FILES_TOTAL, MAX_SECONDS = 10, 40 * MIB, 100 * MIB, 120
# what Flow's file chooser takes, and the other names of these types
INPUTS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
          "image/heic": ".heic", "image/heif": ".heif",
          "video/mp4": ".mp4", "video/quicktime": ".mov", "video/3gpp": ".3gp"}
ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "video/x-m4v": "video/mp4",
           "video/mov": "video/quicktime"}
GENERIC = {"", "application/octet-stream", "binary/octet-stream", "application/binary", "application/unknown"}
RESULTS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "video/mp4": ".mp4"}
NO_PROFILE = "no Google Flow account is chosen: choose one on the hub's page, under Dịch vụ"
# what a caller must know before it asks again; the other codes say it themselves
ASK_AGAIN = {"not_started": " Nothing was generated: it can be sent again.",
             **dict.fromkeys(("timeout", "error", "failed"), " It may have been generated or charged: look in Google "
                             "Flow before you send it again.")}
MAYBE_MADE = ("timeout", "error", "failed", "declined")  # after these no program may ask again by itself
_service, _service_lock = None, threading.Lock()


class Refused(d3_gateway.Err):
    def __init__(self, code, reason, msg, **details):
        super().__init__(code, msg)
        self.reason, self.details = reason, details


class Gone(Exception):
    """The caller hung up before its turn."""


def bad(msg, reason="bad_request", code=400):
    return Refused(code, reason, msg)


def service():
    """The Flow of this hub folder."""
    global _service
    with _service_lock:
        if not _service or _service.dir != core.hub_dir() / "flow":
            _service = Flow(core.hub_dir() / "flow")
        return _service


def on():
    return SUPPORTED and core.read(SETTINGS).get("enabled") is True


class Line:
    """One job at a time over all callers, first come first served."""

    def __init__(self):
        self.changed, self.waiting, self.busy = threading.Condition(), collections.deque(), False

    def join(self):
        with self.changed:
            if len(self.waiting) >= MAX_WAITING + (not self.busy):  # idle: the first in line runs at once
                raise bad(f"{MAX_WAITING} Flow jobs are waiting already: nothing was generated", "queue_full", 429)
            ticket = object()
            self.waiting.append(ticket)
            return ticket

    def wait(self, ticket, timeout, gone=lambda: False):
        """Until it is this ticket's turn; then end() must follow."""
        end = time.monotonic() + timeout
        with self.changed:
            try:
                while self.busy or self.waiting[0] is not ticket:
                    left = end - time.monotonic()
                    if left <= 0:
                        raise bad(f"Flow was busy with other jobs for {timeout} s: nothing was generated", "busy", 429)
                    if gone():
                        raise Gone
                    self.changed.wait(min(left, 1))
                if gone():
                    raise Gone
                self.busy = True
            finally:
                self.waiting.remove(ticket)
                self.changed.notify_all()

    def try_now(self):
        with self.changed:
            if self.busy or self.waiting:
                return False
            self.busy = True
            return True

    def end(self):
        with self.changed:
            self.busy = False
            self.changed.notify_all()


class Flow:
    def __init__(self, directory):
        self.dir, self.run = directory, uuid.uuid4().hex  # run: a task of another one was interrupted
        self.line, self.lock, self.look_lock = Line(), threading.Lock(), threading.Lock()
        self.step = self.error = self.trouble = None  # trouble: why ego lite did not list its profiles
        self.wanted, self.sure, self.looked = False, False, float("-inf")  # sure: the list was read, not remembered
        seen = core.read(SEEN)
        self.live, self.status = seen.get("profiles") or [], seen.get("status") or {}
        shutil.rmtree(directory / "tmp", ignore_errors=True)  # what a killed router left

    def _folder(self, name):
        path = self.dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _save(self, name, data):
        self._folder(Path(name).parent.relative_to("flow"))
        core.save(name, {"v": 1, **data})

    # ---- profiles ----

    def look(self, max_age=0):
        """The profiles ego lite has now. While it is closed, or does not answer: those it had last. Never opens it."""
        with self.look_lock:
            if time.monotonic() - self.looked >= max_age:
                try:
                    if bridge.find_ego() and bridge.running():
                        live = bridge.ego_profiles(self._folder("tmp"))
                        self.sure, changed = True, live != self.live
                        self.live = live
                        if changed:
                            self._remember()
                    self.trouble = None
                except Exception as e:
                    self.trouble = f"ego lite did not list its accounts: {e}"
                    print(f"flow: {self.trouble}", flush=True)
                self.looked = time.monotonic()
            return self.live

    def _remember(self):
        self._save(SEEN, {"profiles": self.live, "status": self.status})

    def _said(self, pid, code, message):
        if code == "no_profile":
            return  # gone, which the list shows
        # declined, failed: Flow answered, so it is signed in
        code = {"declined": "ok", "failed": "ok", "timeout": "error", "not_started": "error"}.get(code, code)
        with self.look_lock:
            self.status = {**self.status, pid: {"status": code, "message": message[:600] if code != "ok" else None,
                                                "checked_at": int(time.time())}}
            try:
                self._remember()
            except Exception as e:  # never at the cost of what was made
                print(f"flow: the status was not saved: {type(e).__name__}", flush=True)

    def profiles(self):
        """As the API shows them, by id: a new name changes nothing. Chosen ones that are gone come last."""
        chosen = {p["id"]: p["name"] for p in core.read(SETTINGS).get("profiles") or []}
        live = self.live
        rows = [{**p, "selected": p["id"] in chosen, "missing": False} for p in live]
        rows += [{"id": i, "name": name, "selected": True, "missing": True} for i, name in chosen.items()
                 if i not in {p["id"] for p in live}]
        unknown = {"status": None, "message": None, "checked_at": None}
        return [{**r, **self.status.get(r["id"], unknown)} for r in rows]

    def usable(self):
        return [p for p in self.profiles() if p["selected"] and not p["missing"]]

    def models(self):
        """flow-image and flow-video for GET /v1/models: [(id, kind, status, reason, names of the profiles)]. From
        memory: a list that is too old is read again for the next caller."""
        if time.monotonic() - self.looked >= LOOK and not self.look_lock.locked():
            threading.Thread(target=self.look, args=(LOOK,), daemon=True).start()
        usable = self.usable()
        if self.trouble or not bridge.find_ego():
            why = "bridge_down"
        elif not usable:
            why = "no_profile"
        else:
            why = usable[0]["status"] if all(p["status"] in SIGNED_OUT for p in usable) else None
        status = "offline" if why else "busy" if self.line.busy else "ready"
        return [(name, name[5:], status, why, [p["name"] for p in usable]) for name in MODELS]

    # ---- the administrator's paths ----

    def admin(self, method, path, body):
        """-> (status, answer)"""
        what = path.removeprefix("/v1/admin/services").strip("/")
        if method == "GET":
            return 200, {"services": [self.view()]}
        if what == "flow":
            return 202, self._switch(body)
        if what == "flow/profiles":
            return 200, self._choose(body)
        if what == "flow/check":
            return 200, self._check(body)
        raise Refused(404, "no_such_service", "the hub has no such service")

    def view(self, max_age=2):
        settings = core.read(SETTINGS)
        enabled, installed = settings.get("enabled") is True, bool(bridge.find_ego())
        if SUPPORTED and enabled and not self.step:
            self.look(max_age)
        profiles, usable = self.profiles(), self.usable()
        states = [p["status"] for p in usable]
        signed = True if set(states) & set(SIGNED_IN) else \
            False if states and all(s in SIGNED_OUT for s in states) else None
        can = SUPPORTED and bool(bridge.find_winget())
        done = [("ego", "Cài ego lite", "Bấm “Cài ego lite”, hub cài giúp bạn." if can else
                 f"Tải ego lite ở {EGO['url']} rồi chạy bản cài.", installed),
                ("profile", "Tạo tài khoản trong ego lite",
                 "Mở ego lite và tạo một profile. Mỗi profile là một tài khoản.",
                 bool(self.live) or (False if self.sure else None)),
                ("selected", "Chọn tài khoản cho hub dùng", "Hub chỉ dùng những tài khoản bạn chọn.", bool(usable)),
                ("signed_in", "Đăng nhập Google Flow",
                 "Mở https://flow.google.com trong ego lite bằng tài khoản đã chọn, "
                 "đăng nhập, rồi bấm Kiểm tra.", signed)]
        error = self.error
        if not SUPPORTED:
            state = "unsupported"
        elif self.step and self.wanted:
            state = "installing"
        elif error:
            state = "failed"
        elif not enabled:
            state = "off"
        elif self.trouble:
            state, error = "failed", {"code": "ego_no_answer", "message": self.trouble}
        else:
            state = "running" if all(d is True for *_, d in done) else "needs_action"
        busy = state == "installing"
        return {"name": "flow", "title": "Google Flow", "state": state, "step": self.step if busy else None,
                "steps": 2 if busy else None, "error": error if state == "failed" else None,
                "version": identity.VERSION, "update": None, "admin_url": None,
                "todo": [{"id": i, "title": title, "help": text, "done": d} for i, title, text, d in done]
                if SUPPORTED else [],
                "profiles": profiles,
                "third_party": {**EGO, "installed": installed, "can_install": can}}

    def _enable(self, enabled):
        self._save(SETTINGS, {"profiles": [], **core.read(SETTINGS), "enabled": enabled})

    def _switch(self, body):
        body = _fields(body, {"enabled"}, {"accept_third_party"})
        if not all(isinstance(v, bool) for v in body.values()):
            raise bad("'enabled' and 'accept_third_party' must be true or false", code=422)
        with self.lock:
            if body["enabled"]:
                _supported()
                installed, winget = bridge.find_ego(), bridge.find_winget()
                if not installed and winget and not body.get("accept_third_party"):
                    raise Refused(409, "needs_consent", "Google Flow needs ego lite, a browser made by Citro Labs: "
                                  "send accept_third_party true to install it with winget")
                if installed or not winget:  # without winget the owner installs it: `todo` says so
                    self._enable(True)
                self.wanted, self.error = True, None  # before _begin, which looks at it
                if (installed or winget) and not self.step:
                    self.step = 2 if installed else 1
                    threading.Thread(target=self._begin, daemon=True).start()
            else:
                self._enable(False)
                self.wanted, self.error = False, None
        return self.view()

    def _begin(self):
        """Install ego lite when it is missing, then open it once and read its profiles."""
        try:
            if self.step == 1:
                bridge.install(self._folder("tmp"))
                with self.lock:
                    if self.wanted:  # nobody switched it off meanwhile
                        self._enable(True)
                    self.step = 2
            if self.wanted:
                bridge.open_ego()
                self.look()
        except Exception as e:
            print(f"flow: step {self.step} failed: {type(e).__name__}: {e}", flush=True)
            self.error = {"code": "install_failed" if self.step == 1 else "ego_not_opened", "message": str(e)}
        finally:
            self.step = None

    def _choose(self, body):
        ids = _fields(body, {"ids"})["ids"]
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise bad("'ids' must be a list of strings", code=422)
        _supported()
        self.look()
        with self.lock:
            known = {p["id"]: p["name"] for p in self.profiles()}
            if not set(ids) <= known.keys():
                raise bad("ego lite has no Google Flow account with this id", "unknown_profile", 422)
            self._save(SETTINGS, {"enabled": False, **core.read(SETTINGS),
                                  "profiles": [{"id": i, "name": name} for i, name in known.items() if i in ids]})
        return self.view()

    def _check(self, body):
        pid = _fields(body, {"id"})["id"]
        _supported()
        if not bridge.find_ego():
            raise Refused(503, "bridge_down", "ego lite is not installed")
        if self.step or not self.line.try_now():
            raise Refused(409, "busy", "Flow is busy: check again when it is done")
        try:
            bridge.open_ego()
            if pid not in [p["id"] for p in self.look()]:
                raise bad("ego lite has no Google Flow account with this id", "unknown_profile", 422)
            try:
                code, message = bridge.check(self._folder("tmp"), pid)
            except (OSError, ValueError, RuntimeError) as e:
                code, message = "error", str(e)
            self._said(pid, code, message)
        finally:
            self.line.end()
        return self.view()

    # ---- images and videos ----

    def _admit(self, job, refs):
        """What can be refused at once is refused here. -> (ticket, the folder of the reference files, their paths)"""
        if not bridge.find_ego():
            raise Refused(503, "bridge_down", "ego lite is not installed on the hub's machine")
        self.look(5)
        if self.sure or not any(p["selected"] for p in self.profiles()):  # else only the open ego lite can tell
            _pick(self.usable(), job.profile)
        ticket, folder = self.line.join(), None
        try:
            folder = tempfile.TemporaryDirectory(dir=self._folder("tmp"), ignore_cleanup_errors=True)
            paths = []
            for i, (ext, data) in enumerate(refs):
                paths.append(Path(folder.name, f"{i}{ext}"))
                paths[-1].write_bytes(data)
            refs.clear()  # they may wait for long: not in memory
            return ticket, folder, [p.resolve().as_posix() for p in paths]
        except BaseException:
            self._leave(ticket)
            if folder:
                folder.cleanup()
            raise

    def _leave(self, ticket):
        with self.line.changed:
            self.line.waiting.remove(ticket)
            self.line.changed.notify_all()

    def _make(self, job, paths):
        """It is this job's turn: one attempt, or the next profile where nothing was generated or charged."""
        if not on():
            raise Refused(503, "flow_off", "Google Flow was switched off: nothing was generated")
        try:
            bridge.open_ego()
        except Exception as e:
            raise Refused(503, "bridge_down", f"ego lite could not be opened: {e}. Nothing was generated")
        self.look()
        if self.trouble:
            raise Refused(503, "bridge_down", self.trouble + ". Nothing was generated")
        end = time.monotonic() + job.timeout
        for p in _pick(self.usable(), job.profile):
            try:
                status, code, out = bridge.generate(self._folder("tmp"), p["id"], job.prompt, job.ratio,
                                                    max(30, int(end - time.monotonic())), job.kind, paths, **job.video)
            except Exception as e:  # it may have been generated: never again on its own
                status, code, out = 502, "error", {"message": str(e)}
            print(f"flow {job.kind}: {code} {status}", flush=True)
            self._said(p["id"], code, out.get("message", ""))
            if code not in bridge.SWITCH:
                break
        if status != 200:
            status = status if status in (400, 402, 429, 503, 504) else 502
            raise Refused(status, {400: "declined", 402: "no_credits"}.get(status, code),
                          f"Google Flow account {p['name']}: {out['message']}".rstrip(". ") + "."
                          + ASK_AGAIN.get(code, ""), profile=p["name"])
        if (out["mime"] == "video/mp4") != (job.kind == "video") or out["mime"] not in RESULTS:
            raise Refused(502, "error", f"Flow gave a file of an unknown type: {out['mime'][:100]}."
                          + ASK_AGAIN["error"], profile=p["name"])
        name = f"flow-{uuid.uuid4().hex}{RESULTS[out['mime']]}"
        part = None
        try:
            fd, part = tempfile.mkstemp(dir=self._folder("media"), suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(out["data"])
            os.replace(part, self.dir / "media" / name)
        except OSError as e:
            if part:
                Path(part).unlink(missing_ok=True)
            raise Refused(502, "error", f"the hub could not save the result: {e.strerror}." + ASK_AGAIN["error"],
                          profile=p["name"])
        return {"filename": name, "bytes": len(out["data"]), "kind": job.kind, "profile": p["name"]}

    def image(self, job, refs, gone):
        """-> the answer, without the address in its link"""
        ticket, folder, paths = self._admit(job, refs)
        with folder:
            self.line.wait(ticket, job.timeout, gone)
            try:
                made = self._make(job, paths)
            finally:
                self.line.end()
        item = {"revised_prompt": job.prompt, "url": f"/v1/media/{made['filename']}", "size": job.size or "auto",
                "kind": "image", "bytes": made["bytes"], "profile": made["profile"]}
        if job.b64:
            item["b64_json"] = base64.b64encode((self.dir / "media" / item.pop("url")[10:]).read_bytes()).decode()
        return {"created": int(time.time()), "data": [item]}

    def video(self, job, refs):
        """Queue it -> the task as it is now."""
        ticket, folder, paths = self._admit(job, refs)
        tid, now = f"flow-{uuid.uuid4().hex}", int(time.time())
        task = {"id": tid, "task_id": tid, "object": "video.task", "kind": "video", "prompt": job.prompt,
                "status": "queued", "progress": 10, "created_at": now, "updated_at": now, "run": self.run}
        try:
            self._save(f"flow/tasks/{tid}.json", task)
            answer = {k: task[k] for k in ("id", "task_id", "object", "status", "progress", "created_at")}
            threading.Thread(target=self._film, args=(task, job, ticket, folder, paths), daemon=True).start()
        except BaseException:
            self._leave(ticket)
            folder.cleanup()
            raise
        return answer

    def _film(self, task, job, ticket, folder, paths):
        def update(**changes):
            task.update(changes, updated_at=int(time.time()))
            self._save(f"flow/tasks/{task['id']}.json", task)

        joined = begun = time.monotonic()
        try:
            with folder:
                try:
                    self.line.wait(ticket, job.timeout)
                    begun = time.monotonic()
                    try:
                        update(status="processing", progress=15)
                        made = self._make(job, paths)
                    finally:
                        self.line.end()
                    profile = made.pop("profile")
                    end = dict(status="completed", progress=100, profile=profile, result=made)
                except Refused as e:
                    end = dict(status="failed", error=e.msg, reason=e.reason, **e.details)
        except Exception as e:
            print(f"flow video: {type(e).__name__}: {e}", flush=True)
            end = dict(status="failed", error=f"the hub failed: {type(e).__name__}", reason="error")
        now = time.monotonic()
        update(**end, queue_elapsed=round(begun - joined, 1), elapsed=round(now - begun, 1),
               total_elapsed=round(now - joined, 1))

    def task(self, tid):
        """A video's task, or None."""
        task = core.read(f"flow/tasks/{tid}.json")
        if not task:
            return None
        if task.pop("run", None) != self.run and task["status"] in ("queued", "processing"):
            task.update(status="failed", reason="interrupted",
                        error="the hub was restarted meanwhile. The video may have been generated and charged: "
                              "look in Google Flow before you ask again")
        if task["status"] == "completed":
            url = f"/v1/media/{task['result']['filename']}"
            task.update(url=url, video={"url": url}, result={"url": url, **task["result"]})
        task.pop("v", None)
        return task

    def media(self, name):
        """The path of a result, or None. `name` must have matched OWN."""
        path = self.dir / "media" / name
        return path if path.is_file() else None


def _supported():
    if not SUPPORTED:
        raise Refused(409, "unsupported", "Google Flow in the hub works on Windows only for now")


def _fields(body, needed, more=frozenset()):
    if not isinstance(body, dict) or not needed <= body.keys() <= needed | more:
        raise bad(f"the body must be a JSON object with {sorted(needed)}"
                  + (f" and maybe {sorted(more)}" if more else ""), code=422)
    return body


def _pick(usable, wanted):
    """The profiles to try, in order: the one asked for, else all that are chosen."""
    if not usable:
        raise bad(NO_PROFILE, "no_profile")
    found = [p for p in usable if wanted in (None, p["name"])]
    if not found:
        raise bad("'profile' must be auto or a chosen Google Flow account: "
                  + ", ".join(p["name"] for p in usable), "unknown_profile")
    return found


# ---- requests ----

def parse(ctype, body):
    """The fields of a JSON or form request; None: not readable as either. A file of a form is (type, bytes)."""
    if not (ctype or "").lower().startswith("multipart/form-data"):
        try:
            fields = json.loads(body)
        except (ValueError, RecursionError):
            return None
        return fields if isinstance(fields, dict) else None
    boundary = email.message_from_string(f"Content-Type: {ctype}\n\n").get_boundary()
    if not boundary:
        return None
    parts = (b"\r\n" + body).split(b"\r\n--" + boundary.encode("utf-8", "replace"))
    if len(parts) < 2 or not parts[-1].startswith(b"--"):
        return None
    fields, files = {}, []
    for part in parts[1:-1]:
        head, _, data = part.partition(b"\r\n\r\n")
        head = email.message_from_bytes(head.lstrip())
        name = head.get_param("name", header="content-disposition")
        if head.get_filename() is not None:
            value = (head.get("Content-Type", ""), data)
        else:
            value = data.decode("utf-8", "replace")
        if name in ("image", "image[]", "video", "audio", "file"):
            files.append((("image", "image[]", "video", "audio", "file").index(name), value))
        elif isinstance(name, str) and isinstance(value, str):
            fields.setdefault(name, value)
        elif name == "mask":
            fields["mask"] = value
    fields["images"] = [value for _, value in sorted(files, key=lambda f: f[0])]
    if str(fields.get("timeout", "")).isdecimal():
        fields["timeout"] = int(fields["timeout"])
    else:
        fields.pop("timeout", None)
    fields["async"] = str(fields.get("async", "")).lower() in ("1", "true", "yes", "on")
    return fields


def model_of(fields):
    """flow-image, flow-video or None."""
    name = (fields or {}).get("model")
    name = name.strip().lower() if isinstance(name, str) else None
    return name if name in MODELS else None


def job(path, fields, own):
    """Check a request -> (the job, its reference files [(extension, bytes)]). own(host): is that this hub?"""
    model = model_of(fields)
    if model == "flow-image" and path == "/v1/images/tasks" or fields.get("async") is True:
        raise bad(f"{model} does not support async tasks")
    if path not in (MODELS[model], "/v1/images/edits" if model == "flow-image" else None):
        raise Refused(422, "wrong_endpoint", f"{model} is called with POST {MODELS[model]}", endpoint=MODELS[model])
    text = {}
    for name in ("prompt", "size", "aspect_ratio", "resolution", "response_format", "profile", "video_mode"):
        text[name] = fields.get(name) or ""
        if not isinstance(text[name], str):
            raise bad(f"'{name}' must be a string", code=422)
    prompt = text["prompt"]
    if path == "/v1/images/edits":
        prompt = prompt or "Create a new image using this picture as the reference"
        if fields.get("mask") is not None:
            raise bad("flow-image does not take a mask: describe the area in the prompt")
    if not prompt.strip() or len(prompt) > bridge.MAX_PROMPT:
        raise bad(f"prompt must be a non-empty string of at most {bridge.MAX_PROMPT} characters for Flow")
    video = model == "flow-video"
    timeout = _whole(fields, "timeout", 600 if video else 240)
    if not 10 <= timeout <= 600:
        raise bad("'timeout' must be from 10 to 600", code=422)
    options = _video_options(fields, text) if video else {}
    refs, kinds = _references(fields, model, own)
    if options and (mode := text["video_mode"].strip().lower()) not in ("", "auto"):
        options["mode"] = "edit" if mode in ("edit", "restyle", "\u7f16\u8f91") else \
            "extend" if mode in ("extend", "continue", "\u7eed\u62cd", "\u5ef6\u957f") else None
        if not options["mode"]:
            raise bad(f"unsupported video_mode for flow-video: {mode[:100]}")
        if kinds.count("video") != 1:
            raise bad(f"video_mode {options['mode']} needs exactly one video in videos")
    ratio = options.pop("ratio") if video else _ratio(text["aspect_ratio"], text["size"])
    return SimpleNamespace(kind=model[5:], prompt=prompt, ratio=ratio, timeout=timeout, video=options,
                           profile=None if text["profile"] in ("", "auto") else text["profile"],
                           size=text["size"], b64=text["response_format"] == "b64_json"), refs


def _whole(fields, name, default):
    value = fields.get(name)
    if value is None:
        return default
    if type(value) is not int:
        raise bad(f"'{name}' must be a whole number", code=422)
    return value


def _ratio(*given):
    given = [g.strip().lower() for g in given]
    for ratio, keys in (("9:16", ("9:16", "9/16", "portrait", "\u7ad6\u5c4f", "720x1280", "1080x1920")),
                        ("16:9", ("16:9", "16/9", "landscape", "\u6a2a\u5c4f", "1280x720", "1920x1080")),
                        ("1:1", ("1:1", "square", "\u6b63\u65b9\u5f62", "1024x1024")),
                        ("4:3", ("4:3", "4/3")), ("3:4", ("3:4", "3/4"))):
        if any(k in g for k in keys for g in given):
            return ratio
    return "16:9"


def _video_options(fields, text):
    duration = _whole(fields, "duration", 5)
    if not 3 <= duration <= 10:
        raise bad("duration must be an integer from 3 to 10")
    size, ratio, resolution = ("" if (v := text[n].strip().lower()) == "auto" else v
                               for n in ("size", "aspect_ratio", "resolution"))
    sizes = {"": (None, None), "16:9": ("16:9", None), "9:16": ("9:16", None),
             "360p": (None, "360p"), "720p": (None, "720p"),
             "1280x720": ("16:9", "720p"), "720x1280": ("9:16", "720p"),
             "640x360": ("16:9", "360p"), "360x640": ("9:16", "360p")}
    if size not in sizes:
        raise bad(f"unsupported size for flow-video: {size[:100]}")
    if ratio not in ("", "16:9", "9:16"):
        raise bad("aspect_ratio must be 16:9 or 9:16")
    if resolution not in ("", "360p", "720p"):
        raise bad("resolution must be 360p or 720p")
    return {"duration": duration, "ratio": ratio or sizes[size][0] or "16:9",
            "resolution": resolution or sizes[size][1] or "720p"}


def _value(value):
    """One reference as a string or (type, bytes); None: neither."""
    if isinstance(value, dict):
        value = next((v for k in ("image_url", "video_url", "audio_url", "file_url", "url", "b64_json", "data")
                      if (v := value.get(k))), None)
        value = value.get("url") if isinstance(value, dict) else value
    return value.strip() or None if isinstance(value, str) else value if isinstance(value, tuple) else None


def _references(fields, model, own):
    """-> ([(extension, bytes)], [kind])"""
    lists = {}
    for name in ("images", "reference_images", "image_urls", "character_images", "videos", "audios", "files"):
        lists[name] = fields.get(name) or []
        if not isinstance(lists[name], list):
            raise bad(f"{name} must be an array")
    single = next((r for n in ("reference_image", "image_url", "image") if (r := _value(fields.get(n)))), None)
    images = [r for n in ("images", "reference_images", "image_urls", "character_images") for r in lists[n]]
    if single and images:
        raise bad("images cannot be used together with legacy single-image fields")
    given = [("images", i, r) for i, r in enumerate([single] if single else images)]
    given += [(n, i, r) for n in ("videos", "audios", "files") for i, r in enumerate(lists[n])]
    if len(given) > MAX_FILES:
        raise bad(f"Maximum {MAX_FILES} reference files allowed (got {len(given)})")
    refs, kinds, total = [], [], 0
    allowed = ("image", "video") if model == "flow-video" else ("image",)
    for name, i, ref in given:
        where, ref = f"{name}[{i}]", _value(ref)
        if not ref:
            raise bad(f"{where} is not a valid media reference")
        mime, data = _load(where, ref, own)
        if len(data) > MAX_FILE:
            raise bad(f"{where} exceeds {MAX_FILE // MIB} MiB limit")
        total += len(data)
        if total > MAX_FILES_TOTAL:
            raise bad(f"Total reference size exceeds {MAX_FILES_TOTAL // MIB} MiB limit")
        mime = mime.split(";", 1)[0].strip().lower()
        mime = ALIASES.get(mime, mime)
        if mime in GENERIC:
            mime = _sniff(data)
        kind = mime.split("/", 1)[0]
        if mime not in INPUTS or kind not in allowed:
            raise bad(f"{model} takes only {' and '.join(allowed)} references Flow can open, got {mime[:100]}")
        if kind == "video" and not 0 < (seconds := _seconds(data)) <= MAX_SECONDS:
            raise bad(f"{where}: " + (f"the video is longer than {MAX_SECONDS} s" if seconds else
                                      "cannot tell how long the video is: send a valid MP4, MOV or 3GP file"))
        refs.append((INPUTS[mime], data))
        kinds.append(kind)
    return refs, kinds


def _load(where, ref, own):
    """-> (type, bytes). Nothing is ever fetched."""
    if isinstance(ref, tuple):
        return ref
    if link := LINK.fullmatch(ref):
        if (not link[1] or own(link[1])) and (name := OWN.fullmatch(f"/v1/media/{link[2]}")):
            if not (path := service().media(name[3])):
                raise bad(f"{where}: the hub has no such file", "no_such_media", 422)
            return "", path.read_bytes()
    if re.match(r"[a-z][a-z0-9+.-]*://|/v1/", ref, re.I):
        raise bad(f"{where}: send the file itself, as a data URL or base64, or a link /v1/media/flow-... of this hub",
                  "remote_media_not_allowed", 422)
    mime = ""
    if ref.startswith("data:"):
        head, comma, ref = ref[5:].partition(",")
        if not comma or ";base64" not in head.lower():
            raise bad(f"{where}: a data URL must hold base64")
        mime = head
    try:
        return mime, base64.b64decode(ref.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise bad(f"{where} is not valid base64")


def _sniff(data):
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        return ("video/quicktime" if brand == b"qt  " else "video/3gpp" if brand.startswith(b"3g") else
                "image/heic" if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis") else
                "image/heif" if brand in (b"mif1", b"msf1", b"heif") else
                "image/avif" if brand in (b"avif", b"avis") else
                "audio/mp4" if brand in (b"M4A ", b"M4B ") else "video/mp4")
    return ("image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg" if data.startswith(b"\xff\xd8\xff")
            else "image/gif" if data.startswith((b"GIF87a", b"GIF89a"))
            else "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else "unknown")


def _seconds(data):
    """The length an MP4 file names in moov/mvhd; 0: none."""
    def boxes(at, end):
        while at + 8 <= end:
            size, kind, head = int.from_bytes(data[at:at + 4]), data[at + 4:at + 8], 8
            if size == 1:
                size, head = int.from_bytes(data[at + 8:at + 16]), 16
            size = size or end - at
            if size < head or at + size > end:
                return
            yield kind, at + head, at + size
            at += size

    for kind, at, end in boxes(0, len(data)):
        for sub, at, end in boxes(at, end) if kind == b"moov" else ():
            if sub == b"mvhd" and end - at >= 32:
                wide = data[at] == 1
                at += 20 if wide else 12
                scale = int.from_bytes(data[at:at + 4])
                return int.from_bytes(data[at + 4:at + (12 if wide else 8)]) / scale if scale else 0
    return 0
