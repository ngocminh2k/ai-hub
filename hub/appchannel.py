"""The line channel between registry, router or worker and the desktop app, used only with --app (add-desktop-app
design section 4). In, on stdin: {"v":1,"cmd":"stop"}; a closed stdin means the same. Out, on stdout: lines that start
with "@aihub ", one at every change; every other line is log."""
import asyncio, contextlib, json, os, sys, threading
from . import core

BAD_CONFIG = 78    # the app does not start again what ends with this
STOP_SECONDS = 10  # how long running work may take to finish after "stop": stop_seconds of processes.json


class Channel:
    def __init__(self):
        self.stopping = threading.Event()
        self._lock = threading.Lock()
        self._state, self._reason, self._jobs = None, None, {}
        sys.stdout.reconfigure(line_buffering=True)  # logs arrive when they are printed
        # commands are read from a private copy: whatever this process starts or imports sees an empty stdin, and on
        # Windows a pending read on the real one can hang an import or a new process
        self._in = os.dup(0)
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        rest = b""
        try:
            while chunk := os.read(self._in, 4096):
                *lines, rest = (rest + chunk).split(b"\n")
                for line in lines:
                    try:
                        if json.loads(line)["cmd"] == "stop":
                            return
                    except (ValueError, KeyError, TypeError):
                        print("not a command on stdin: ignored", flush=True)
        except OSError:
            pass
        finally:
            self.stopping.set()

    def _say(self):
        if not self._state:
            return
        frame = {"v": 1, "state": self._state, "reason": self._reason, "jobs": list(self._jobs.values())}
        with contextlib.suppress(OSError, ValueError):  # the app is gone: stdin says so too
            sys.stdout.flush()
            # one write, and on a line of its own: someone may be in the middle of printing a log line
            os.write(1, b"\n@aihub " + json.dumps(frame).encode() + b"\n")

    def state(self, state, reason=None):
        with self._lock:
            if (state, reason) != (self._state, self._reason):
                self._state, self._reason = state, reason
                self._say()

    @contextlib.contextmanager
    def job(self, jid, model):
        """Shown as running for as long as the block lasts."""
        key = object()
        with self._lock:
            self._jobs[key] = {"id": jid, "model": model}
            self._say()
        try:
            yield
        finally:
            with self._lock:
                del self._jobs[key]
                self._say()

    def fail(self, reason):
        """The setup is wrong: say why and end with 78."""
        self.state("degraded", reason)
        sys.exit(BAD_CONFIG)

    @contextlib.contextmanager
    def setup(self):
        try:
            yield
        except (RuntimeError, OSError, ValueError, ImportError) as e:
            print(f"{type(e).__name__}: {e}", flush=True)
            self.fail("bad_config")

    async def connect(self):
        """core.connect() -> the connection, or None when told to stop before the hub answered."""
        task = asyncio.ensure_future(core.connect())
        while not task.done():
            if self.stopping.is_set():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return None
            await asyncio.wait({task}, timeout=0.1)
        with self.setup():  # it retries for ever: what it raises is about this machine's files
            return task.result()

    async def serve(self, nc):
        """Say "ready", then whether the hub is there, until "stop"."""
        while not self.stopping.is_set():
            self.state("ready") if nc.is_connected else self.state("degraded", "hub_disconnected")
            await asyncio.sleep(0.2)

    def leave(self):
        """End now, with 0: work that outlived the time to stop would keep the process."""
        sys.stdout.flush()
        os._exit(0)
