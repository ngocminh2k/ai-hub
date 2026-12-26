"""Qwen2.5-Omni-7B Thinker (4-bit, text out) via a long-lived serve.py child in its own venv. Loaded lazily, killed after 10 min idle."""
import asyncio, json, os, subprocess, time

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "qwen-omni")
PY = os.path.join(DIR, ".venv", "Scripts", "python.exe")
WEIGHTS = os.path.join(DIR, "cache", "weights", "Qwen2.5-Omni-7B", "config.json")
IDLE = 600


class Adapter:
    capability = "qwen-omni"
    actions = ["ask"]

    def __init__(self):
        self.p, self.last, self.busy = None, 0.0, False
        self.lock = asyncio.Lock()

    def _alive(self):
        return self.p is not None and self.p.poll() is None

    async def state(self):
        if not (os.path.exists(PY) and os.path.exists(WEIGHTS)):
            return "offline"
        if self._alive() and time.time() - self.last > IDLE and not self.busy:
            self.p.terminate()
        if not self._alive():
            return "loadable"
        return "busy" if self.busy else "ready"

    def _spawn(self):
        self.p = subprocess.Popen([PY, os.path.join(DIR, "serve.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True, encoding="utf-8", cwd=DIR)  # stderr inherited (logs)

    def _ask(self, payload):
        if not self._alive():
            self._spawn()
        self.p.stdin.write(json.dumps(payload) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError("serve.py exited (OOM or crash); see worker stderr")
        r = json.loads(line)
        if not r["ok"]:
            raise RuntimeError(r["error"])
        return {"text": r["text"], "seconds": r["seconds"]}

    async def run(self, action, payload):
        if action != "ask":
            raise ValueError(f"unknown action {action}")
        async with self.lock:
            self.busy = True
            try:
                return await asyncio.to_thread(self._ask, payload)
            finally:
                self.busy, self.last = False, time.time()
