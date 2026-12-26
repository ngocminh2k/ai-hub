"""LAION CLAP (laion/clap-htsat-unfused, Apache-2.0) zero-shot mood tags. Model lives in its own venv (models/clap-mood);
serve.py is spawned on first job and killed after IDLE seconds without work to free VRAM."""
import asyncio, json, os, time

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "clap-mood")
PY, SERVE = os.path.join(D, ".venv", "Scripts", "python.exe"), os.path.join(D, "serve.py")
WEIGHTS = os.path.join(D, "cache", "hf", "hub", "models--laion--clap-htsat-unfused")
IDLE, LOAD_TIMEOUT, JOB_TIMEOUT = 180, 900, 600  # short IDLE: D3 loads without asking who holds the VRAM


class Adapter:
    capability = "clap-mood"
    vram_mb = 1200  # measured 2026-12-25 with nvidia-smi (peak delta, 3 and 8 minute songs)
    actions = ["tag"]

    def __init__(self):
        self.proc, self.busy, self.last, self.lock, self._device = None, False, 0.0, None, None

    @property
    def device(self):
        """What the loaded model runs on (serve.py says so), None when nothing is loaded."""
        return self._device if self.proc and self.proc.returncode is None else None

    async def state(self):
        if self.busy:
            return "busy"
        if self.proc and self.proc.returncode is None:
            return "ready"
        return "loadable" if os.path.exists(PY) and os.path.exists(WEIGHTS) else "offline"

    async def _spawn(self):
        log = open(os.path.join(D, "serve.log"), "ab")  # stderr -> file (no token or audio in it)
        self.proc = await asyncio.create_subprocess_exec(
            PY, SERVE, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log, cwd=D)
        log.close()
        try:
            line = await asyncio.wait_for(self.proc.stdout.readline(), LOAD_TIMEOUT)
            ready = json.loads(line or b"{}")
            self._device = ready.get("device")
            if not ready.get("ready"):
                raise RuntimeError("serve.py did not report ready (see models/clap-mood/serve.log)")
        except BaseException:
            await self.unload()
            raise
        asyncio.create_task(self._reaper(self.proc))

    async def unload(self):
        """End the model process so its VRAM is free; the next job loads it again."""
        p, self.proc = self.proc, None
        if p and p.returncode is None:
            p.kill()
            await p.wait()

    async def _reaper(self, p):
        while p.returncode is None:
            await asyncio.sleep(30)
            if p is self.proc and not self.busy and time.time() - self.last > IDLE:
                await self.unload()

    async def run(self, action, payload):
        if action != "tag":
            raise ValueError(f"unknown action {action}")
        if "audio_path" not in payload and "audio_b64" not in payload:
            raise ValueError("need audio_path or audio_b64")
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            self.busy = True
            try:
                if not (self.proc and self.proc.returncode is None):
                    await self._spawn()
                req = {k: payload[k] for k in ("audio_path", "audio_b64", "labels", "template") if k in payload}
                try:
                    self.proc.stdin.write(json.dumps(req).encode() + b"\n")
                    await self.proc.stdin.drain()
                    r = json.loads(await asyncio.wait_for(self.proc.stdout.readline(), JOB_TIMEOUT))
                    self._device = r.get("device", self._device)
                except BaseException:
                    await self.unload()  # child is in an unknown state: drop it, next job respawns
                    raise
                if not r.get("ok"):
                    raise RuntimeError(r.get("error"))
                return {k: v for k, v in r.items() if k != "ok"}
            finally:
                self.busy, self.last = False, time.time()
