"""MOSS-Music-8B-Instruct (4-bit) via a long-lived serve.py child in its own venv. Loaded lazily, killed after 10 min idle."""
import asyncio, json, os, subprocess, time

DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "moss-music")
PY = os.path.join(DIR, ".venv", "Scripts", "python.exe")
WEIGHTS = os.path.join(DIR, "cache", "weights", "MOSS-Music-8B-Instruct", "config.json")
IDLE = 600
TIMEOUT = 1500  # load + one job: serve.py sends no ready line


class Adapter:
    capability = "moss-music"
    vram_mb = 9200  # measured 2026-12-25 with nvidia-smi (peak delta 9082, 8 minute song; 8144 with 3 minutes)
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

    async def unload(self):
        """End the model process so its VRAM is free; the next job loads it again."""
        p, self.p = self.p, None
        if p:
            p.kill()
            await asyncio.to_thread(p.wait)

    def _ask(self, p, payload):
        p.stdin.write(json.dumps(payload) + "\n")
        p.stdin.flush()
        line = p.stdout.readline()
        if not line:
            raise RuntimeError("serve.py exited (OOM or crash); see worker stderr")
        return json.loads(line)

    async def run(self, action, payload):
        if action != "ask":
            raise ValueError(f"unknown action {action}")
        async with self.lock:
            self.busy = True
            try:
                if not self._alive():
                    self._spawn()
                try:
                    r = await asyncio.wait_for(asyncio.to_thread(self._ask, self.p, payload), TIMEOUT)
                except BaseException:
                    await self.unload()  # hung or dead: a late answer must not reach the next job
                    raise
            finally:
                self.busy, self.last = False, time.time()
        if not r["ok"]:
            raise RuntimeError(r["error"])
        return {"text": r["text"], "seconds": r["seconds"]}
