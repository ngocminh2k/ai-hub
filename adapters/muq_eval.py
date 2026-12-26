"""MuQ-Eval-A1 music quality scorer. Runs models/muq-eval/serve.py (own venv) as a child, loaded on first job,
terminated after IDLE seconds without jobs to free VRAM."""
import asyncio, json, time
from pathlib import Path

D = Path(__file__).resolve().parent.parent / "models" / "muq-eval"
PY, IDLE = D / ".venv" / "Scripts" / "python.exe", 600
LOAD_TIMEOUT, JOB_TIMEOUT = 900, 600


def _weights_ok():
    hub = D / "cache" / "hf" / "hub"
    return any(hub.glob("models--zhudi2825--MuQ-Eval-A1/snapshots/*/model_state_dict.pt")) and \
        any(hub.glob("models--OpenMuQ--MuQ-large-msd-iter/snapshots/*/*.safetensors"))


class Adapter:
    capability = "muq-eval"
    vram_mb = 2200  # measured 2026-12-25 with nvidia-smi (peak delta, 12 chunks in batches of 3)
    actions = ["score"]

    def __init__(self):
        self.p, self.busy, self.last, self.lock = None, False, 0.0, None

    async def state(self):
        if self.busy:
            return "busy"
        if self.p and self.p.returncode is None:
            return "ready"
        return "loadable" if PY.exists() and _weights_ok() else "offline"

    async def _start(self):
        log = open(D / "serve.log", "ab")
        self.p = await asyncio.create_subprocess_exec(
            str(PY), "-u", str(D / "serve.py"), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=log, limit=1 << 20)
        try:
            line = await asyncio.wait_for(self.p.stdout.readline(), LOAD_TIMEOUT)
            if not json.loads(line or b"{}").get("ready"):
                raise RuntimeError("serve.py did not report ready (see models/muq-eval/serve.log)")
        except BaseException:
            await self.unload()
            raise
        asyncio.create_task(self._reaper(self.p))

    async def unload(self):
        """End the model process so its VRAM is free; the next job loads it again."""
        p, self.p = self.p, None
        if p and p.returncode is None:
            p.kill()
            await p.wait()

    async def _reaper(self, p):
        while p.returncode is None:
            await asyncio.sleep(30)
            if not self.busy and time.time() - self.last > IDLE:
                p.terminate()
                await p.wait()

    async def run(self, action, payload):
        if action != "score":
            raise ValueError(f"unknown action {action}")
        self.lock = self.lock or asyncio.Lock()
        async with self.lock:
            self.busy = True
            try:
                if not (self.p and self.p.returncode is None):
                    await self._start()
                try:
                    self.p.stdin.write(json.dumps(payload).encode() + b"\n")
                    await self.p.stdin.drain()
                    line = await asyncio.wait_for(self.p.stdout.readline(), JOB_TIMEOUT)
                    if not line:
                        raise RuntimeError("serve.py exited; see models/muq-eval/serve.log")
                    res = json.loads(line)
                except BaseException:
                    await self.unload()  # hung or dead: a late answer must not reach the next job
                    raise
                if not res["ok"]:
                    raise RuntimeError(res["error"])
                return {"scores": res["scores"], "seconds": res["seconds"]}
            finally:
                self.last, self.busy = time.time(), False
