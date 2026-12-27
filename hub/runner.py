"""One model process of the hub: llama-server (GGUF) or a recipe's serve.py. Loaded on first use, ended on unload()
or after IDLE seconds without work (add-model-install, design.md section 8). On Windows each process is in a Job
Object of its own, held by this process: it and all it starts end with unload(), and with this process however it
ends. On a Mac the worker's --guard does the second part."""
import asyncio, collections, contextlib, ctypes, http.client, json, os, re, secrets, socket, subprocess, threading, time
from pathlib import Path

IDLE, REAP_EVERY = 600, 30
# What a model process gets of this machine's environment. Never all of it: a LLAMA_* variable can switch on tools,
# and a recipe must not see a token. CUDA_*: the card that is measured is the card the models use.
CUDA = ("CUDA_DEVICE_ORDER", "CUDA_VISIBLE_DEVICES")
LLAMA_ENV = (("SystemRoot",) if os.name == "nt" else ("HOME", "TMPDIR")) + CUDA
RECIPE_ENV = ("SystemRoot", "SystemDrive", "windir", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR", "HOME",
              "USERPROFILE", "APPDATA", "LOCALAPPDATA", "ProgramData", "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL", *CUDA)
# Folders in a log line, Windows then Mac and Linux (spaces included), so that no user name leaves this machine.
FOLDERS = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]+(?:[^\\/:*?\"<>|\r\n]+[\\/]+)*|(?:[^\s'\"\\]{0,255}\\+){2,}"
                     r"|(?<![\w./])/(?=[^\s/])(?:[^/'\"\r\n:]+/)+")
# Terminal colours, control characters and every line break that str.splitlines knows.
CONTROL = re.compile(r"(?:\x1b\[[\d;]*m|[\x00-\x1f\x7f-\x9f\u2028\u2029])+")


def _plain(text):
    """One line of what a model process says. A model file can write in it, and the desktop app reads our lines."""
    return CONTROL.sub(" ", text).rstrip()


def _free_port(port=0):
    """A free port of 127.0.0.1, or `port` itself. OSError when that is taken."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", port))
        return s.getsockname()[1]


class LoadFailed(RuntimeError):
    """The process could not start, ended, or stayed silent before it was ready. The message ends with its last
    lines, without folders."""


class _Child:
    """A model process and all it starts, with its stderr read for as long as it lives."""

    def __init__(self, args, env, cwd, stdout, port=None):
        """port: where a llama-server was told to listen."""
        # Windows: suspended and without a window. It runs no instruction before it is in its job.
        self.p = subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.PIPE,
                                  creationflags=0x4 | 0x08000000 if os.name == "nt" else 0)
        self.job = self.key = None
        self.port, self.ready = port, False  # ready: llama-server said that it listens there
        self.stopped = False  # by us, not by itself
        self.tail = collections.deque(maxlen=20)
        self.listening = threading.Event()  # the ready line of llama-server was read, or stderr is closed
        if os.name == "nt":
            try:
                self.job = _job(self.p)
            except BaseException:
                self.p.kill()
                raise
        self.drain = threading.Thread(target=self._drain, daemon=True)
        self.drain.start()

    def _drain(self):
        try:
            while raw := self.p.stderr.readline(4096):
                line = _plain(raw.decode("utf-8", "replace"))
                self.tail.append(f"| {line}")  # so that no line of a message starts with text of a model file
                # llama-server prints this once the model is loaded. Never read a port here: a model file can write too
                if self.port and line.endswith(f"listening on http://127.0.0.1:{self.port}"):
                    self.ready = True
                    self.listening.set()
        finally:
            self.listening.set()
            self.p.stderr.close()

    def alive(self):
        return not self.stopped and self.p.poll() is None

    def stop(self):
        """End the process and all it started. Safe to call again."""
        self.stopped = True
        job, self.job = self.job, None
        if job:
            _kernel32().CloseHandle(job)  # KILL_ON_JOB_CLOSE ends every member
        # ponytail: on a Mac only the process itself ends here; what it started ends with the worker (--guard)
        self.p.kill()

    def memory_mb(self):
        """Most memory it had so far, with all it started; on a Mac what the process has now. None: unknown."""
        if os.name != "nt":
            try:
                return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(self.p.pid)], timeout=5)) >> 10
            except (OSError, subprocess.SubprocessError, ValueError):
                return None
        k = _kernel32()
        own, job = (ctypes.c_uint64 * 9)(), (ctypes.c_uint64 * 18)()  # PROCESS_MEMORY_COUNTERS, _job's limits
        k.K32GetProcessMemoryInfo(int(self.p._handle), own, ctypes.sizeof(own))
        k.QueryInformationJobObject(self.job, 9, job, ctypes.sizeof(job), None)
        # the weights of llama.cpp are mapped files: they are in the working set and not in what the job counts
        return max(own[1], job[17]) >> 20 or None

    def wait(self):
        """After stop(): until the process is gone and its last lines are read."""
        self.p.wait()
        self.drain.join(2)


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    k.QueryInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
                                            ctypes.c_void_p]
    return k


def _job(process):
    """Put a suspended process into a new kill-on-close job, then let it run. -> the job's only handle."""
    k, handle = _kernel32(), int(process._handle)
    job = k.CreateJobObjectW(None, None)  # not inherited by any child, so it closes when this process ends
    limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 64 bit
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    resume = ctypes.WinDLL("ntdll").NtResumeProcess  # Popen keeps no thread handle to resume
    resume.argtypes = [ctypes.c_void_p]
    if not (job and k.SetInformationJobObject(job, 9, limits, len(limits))
            and k.AssignProcessToJobObject(job, handle) and resume(handle) == 0):
        error = ctypes.WinError(ctypes.get_last_error())
        if job:
            k.CloseHandle(job)
        raise error
    return job


class Served:
    """What the worker asks of an adapter: capability, vram_mb, actions, device, state(), run(), unload()."""
    LOAD_TIMEOUT, JOB_TIMEOUT = 600, 600
    FULL = False  # True: once loaded it takes no more memory, so the next model may load
    on_loaded = None  # called when a load is over; the worker sets it

    def __init__(self, name, vram_mb, actions):
        self.capability, self.vram_mb, self.actions = name, vram_mb, actions
        self.lock = asyncio.Lock()  # one load or job at a time
        self.child, self.last, self._device, self._reaping = None, 0.0, None, None

    def _alive(self):
        return self.child is not None and self.child.alive()

    @property
    def device(self):
        """What the loaded model runs on, None when nothing is loaded."""
        return self._device if self._alive() else None

    async def state(self):
        if self.lock.locked():
            return "busy"
        if self._alive():
            return "ready"
        self._drop()  # it died by itself: what it started must not stay
        return "loadable" if all(Path(p).is_file() for p in self._files()) else "offline"

    @contextlib.asynccontextmanager
    async def use(self):
        """The model, loaded and busy until the block ends: not reaped, one user at a time."""
        async with self.lock:
            try:
                if not self._alive():
                    await self._start()
                    if self.on_loaded:
                        self.on_loaded()
                yield self
            finally:
                self.last = time.time()

    async def load(self):
        async with self.use():
            pass

    async def run(self, action, payload):
        if action not in self.actions:
            raise ValueError(f"unknown action {action}")
        async with self.use():
            child = self.child
            try:
                reply = await asyncio.wait_for(asyncio.to_thread(self._exchange, child, action, payload),
                                               self.JOB_TIMEOUT)
            except BaseException as error:
                await self.unload()  # hung or dead: a late answer must not reach the next job
                if isinstance(error, (OSError, http.client.HTTPException)) and not isinstance(error, TimeoutError):
                    raise RuntimeError("model process exited") from None
                raise
        return self._result(reply)

    def memory_mb(self):
        """MB of memory the loaded model takes, or None."""
        return self.child.memory_mb() if self._alive() else None

    async def unload(self):
        """End the model process so its VRAM is free. Also during a load or a job, which then fails."""
        if child := self.child:
            child.stop()
            await asyncio.to_thread(child.wait)
            if self.child is child:
                self.child = None

    def _drop(self):
        child, self.child = self.child, None
        if child:
            child.stop()

    async def _start(self):
        self._drop()
        try:
            child = self.child = self._spawn()
        except OSError as error:
            raise LoadFailed(FOLDERS.sub("", f"load_failed: {type(error).__name__}: {error}")) from None
        try:
            await asyncio.wait_for(self._ready(child), self.LOAD_TIMEOUT)
            if child.stopped:
                raise RuntimeError("unloaded while loading")
        except BaseException as error:
            unloaded = child.stopped
            self._drop()  # a no-op after unload(), which has stopped it already
            await asyncio.to_thread(child.wait)
            if not isinstance(error, Exception):
                raise
            if unloaded:
                raise RuntimeError("unloaded while loading") from None
            why = f"not ready after {self.LOAD_TIMEOUT} s" if isinstance(error, TimeoutError) else str(error)
            lines = [line.replace(child.key, "***") if child.key else line for line in child.tail]
            raise LoadFailed("\n".join([f"load_failed: {why}", *(FOLDERS.sub("", line) for line in lines)])) from None
        self._reaping = asyncio.create_task(self._reaper(child))  # kept: a task nobody holds may vanish

    async def _reaper(self, child):
        while child is self.child and child.alive():
            await asyncio.sleep(REAP_EVERY)
            if child is self.child and not self.lock.locked() and time.time() - self.last > IDLE:
                await self.unload()


class Llama(Served):
    """llama-server from `folder` (hub.tools.ensure), on 127.0.0.1 with a key of its own for every start."""
    FULL = True

    def __init__(self, name, folder, model, *, context, vram_mb, device, kind="chat", mmproj=None):
        """kind: "chat" or "embedding"; device: "cuda", "metal" or "cpu" (no layer on a graphics card)."""
        super().__init__(name, vram_mb, [kind])
        self.exe = Path(folder) / ("llama-server.exe" if os.name == "nt" else "llama-server")
        self.model, self.mmproj, self.context, self.on = model, mmproj, context, device
        self._port = 0  # of the newest start

    @property
    def port(self):
        return self.child.port if self._alive() else None

    @property
    def key(self):
        return self.child.key if self._alive() else None

    def _files(self):
        return [self.exe, self.model, *([self.mmproj] if self.mmproj else [])]

    def _command(self):
        return [str(self.exe), "--model", str(self.model),
                *(["--mmproj", str(self.mmproj)] if self.mmproj else []),
                "--alias", self.capability, "--host", "127.0.0.1", "--port", str(self._port),
                "--ctx-size", str(self.context), "--parallel", "1",
                "--n-gpu-layers", "0" if self.on == "cpu" else "all", "--fit", "off", "--offline",
                "--no-ui", "--no-slots", *(["--embeddings"] if self.actions == ["embedding"] else [])]

    async def _start(self):
        for more in (True, True, False):
            try:
                return await super()._start()
            except LoadFailed:
                try:
                    _free_port(self._port)
                except OSError:  # another program took it before llama-server did, which then ends at once
                    if more:
                        continue
                raise

    def _spawn(self):
        self._port = _free_port()
        key = secrets.token_hex(32)
        env = {name: os.environ[name] for name in LLAMA_ENV if name in os.environ}
        child = _Child(self._command(), {**env, "LLAMA_API_KEY": key}, self.exe.parent, subprocess.DEVNULL,
                       self._port)
        child.key = key
        return child

    async def _ready(self, child):
        await asyncio.to_thread(child.listening.wait)  # stop() closes stderr, so this thread always ends
        if not child.ready:
            raise RuntimeError("llama-server exited")
        self._device = self.on

    def _exchange(self, child, action, payload):
        path = "/v1/embeddings" if action == "embedding" else "/v1/chat/completions"
        body = {**payload, "stream": False} if action == "chat" else payload
        connection = http.client.HTTPConnection("127.0.0.1", child.port, timeout=self.JOB_TIMEOUT)  # never a proxy
        try:
            connection.request("POST", path, json.dumps(body),
                               {"Content-Type": "application/json", "Authorization": f"Bearer {child.key}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def _result(self, reply):
        status, data = reply
        if status != 200:
            message = (data.get("error") or {}).get("message", "")
            raise RuntimeError(f"llama-server answered {status}: {_plain(str(message))[:500]}")
        return data


class Recipe(Served):
    """A recipe's serve.py on its own Python: one JSON line in, one out, {"ready": true, "device": ...} first."""
    LOAD_TIMEOUT = 900

    def __init__(self, recipe, python, serve, env=None):
        """recipe: the parsed recipe.json; env: what this install adds (where the weights are, PATH with its tools)."""
        super().__init__(recipe["name"], recipe["vram_mb"], recipe["actions"])
        self.python, self.serve, self.env = Path(python), Path(serve), env or {}

    def _files(self):
        return [self.python, self.serve]

    def _spawn(self):
        env = {name: os.environ[name] for name in RECIPE_ENV if name in os.environ}
        return _Child([str(self.python), "-u", str(self.serve)], {**env, **self.env, "HF_HUB_OFFLINE": "1"},
                      self.serve.parent, subprocess.PIPE)

    async def _ready(self, child):
        reply = json.loads(await asyncio.to_thread(child.p.stdout.readline) or b"{}")
        if not reply.get("ready"):
            raise RuntimeError("serve.py did not report ready")
        self._device = reply.get("device")

    def _exchange(self, child, action, payload):
        child.p.stdin.write(json.dumps(payload).encode() + b"\n")
        child.p.stdin.flush()
        line = child.p.stdout.readline()
        if not line:
            raise ConnectionError  # it exited
        return json.loads(line)

    def _result(self, reply):
        self._device = reply.pop("device", self._device)
        if not reply.pop("ok", False):
            raise RuntimeError(_plain(str(reply.get("error"))))
        return reply
