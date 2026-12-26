"""Meta Audiobox Aesthetics: serve.py child (own venv), spawned lazily, killed after IDLE seconds without work."""
import asyncio, glob, json, os, subprocess, time

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "audiobox")
PY = os.path.join(D, ".venv", "Scripts", "python.exe")
WEIGHTS = os.path.join(D, "cache", "hub", "models--facebook--audiobox-aesthetics", "snapshots", "*", "model.safetensors")
IDLE = 180  # short: D3, in another worker, loads without asking who holds the VRAM
TIMEOUT = 1500  # load + one job: serve.py sends no ready line


class Adapter:
    capability = "audiobox"
    vram_mb = 900  # measured 2026-12-25 with nvidia-smi (peak delta, 3 and 8 minute songs)
    actions = ["score"]

    def __init__(self):
        self.p, self.last, self.busy, self.lock, self._device = None, 0.0, False, None, None

    @property
    def device(self):
        """What the loaded model runs on (serve.py says so), None when nothing is loaded."""
        return self._device if self._alive() else None

    def _alive(self):
        return self.p is not None and self.p.poll() is None

    async def state(self):
        if self._alive():
            await self._reap()
            if self._alive():
                return "busy" if self.busy else "ready"
        return "loadable" if os.path.exists(PY) and glob.glob(WEIGHTS) else "offline"

    async def _reap(self):
        if self._alive() and not self.busy and time.time() - self.last > IDLE:
            self.p.terminate()
            await asyncio.to_thread(self.p.wait)

    def _spawn(self):
        self._device = None
        env = {**os.environ, "HF_HOME": os.path.join(D, "cache"), "TORCH_HOME": os.path.join(D, "cache", "torch")}
        self.p = subprocess.Popen([PY, os.path.join(D, "serve.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  env=env, text=True, encoding="utf-8")

    async def unload(self):
        """End the model process so its VRAM is free; the next job loads it again."""
        p, self.p = self.p, None
        if p:
            p.kill()
            await asyncio.to_thread(p.wait)

    def _ask(self, p, payload):
        p.stdin.write(json.dumps(payload) + "\n"); p.stdin.flush()
        line = p.stdout.readline()
        if not line:
            raise RuntimeError("audiobox child died")
        return json.loads(line)

    async def run(self, action, payload):
        if action != "score":
            raise ValueError(f"unknown action {action}")
        if not os.path.exists(PY):
            raise RuntimeError("models/audiobox/.venv missing")
        self.lock = self.lock or asyncio.Lock()
        async with self.lock:
            self.busy = True
            try:
                if not self._alive():
                    self._spawn()
                req = {k: payload[k] for k in ("audio_path", "audio_b64") if k in payload}
                try:
                    r = await asyncio.wait_for(asyncio.to_thread(self._ask, self.p, req), TIMEOUT)
                    self._device = r.get("device", self._device)
                except BaseException:
                    await self.unload()  # hung or dead: a late answer must not reach the next job
                    raise
            finally:
                self.busy, self.last = False, time.time()
        if not r.get("ok"):
            raise RuntimeError(r.get("error"))
        return {"scores": r["scores"], "seconds": r["seconds"]}
