"""A worker as a process of its own, to be killed at any moment: its Hugging Face and its downloads are the fake server
of tests/test_fetch.py, its llama.cpp is tests/fake_llama_server.py. No Internet, no GPU, no real weights.

    python install_rig.py <nats url> <port of the fake server> <hub folder of the machine>

Files in the hub folder steer it: hold-verify, hold-test, hold-wipe, hold-env: wait there as long as the file exists;
free: free bytes on the disk."""
import asyncio, http.client, io, json, os, socket, subprocess, sys, time, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from hub import core, fetch, identity, models, placement, runner, tools, vram, worker  # noqa: E402

PYTHON = getattr(sys, "_base_executable", sys.executable)
SERVER = "llama-server.exe" if os.name == "nt" else "llama-server"
UV = "uv.exe" if os.name == "nt" else "uv"


def runner_zip():
    """What the fake download page has as llama.cpp and as uv."""
    fake = (ROOT / "tests" / "fake_llama_server.py").read_text(encoding="utf-8").replace(
        '"path": self.path,', '"path": self.path, "data": [{"embedding": [0.5]}],')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("fake.py", fake)
        z.writestr(SERVER, "")
        z.writestr(UV, "")
        z.writestr("pad", os.urandom(5000))
    return out.getvalue()


class FakeLlama(runner.Llama):
    def _command(self):
        return [PYTHON, str(self.exe.with_name("fake.py")), *super()._command()[1:]]


def local(port):
    """An HTTPSConnection that goes to the fake; the Host header still says where it was meant to go."""
    class Local(http.client.HTTPConnection):
        def __init__(self, host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kw):
            super().__init__("127.0.0.1", port, timeout=timeout)

        def set_tunnel(self, *a, **kw):
            pass
    return Local


def main(url, port, home):
    import nats
    home = Path(home)

    def held(what):
        while (home / f"hold-{what}").exists():
            (home / f"at-{what}").touch()
            time.sleep(0.02)

    def before(obj, name, what):
        real = getattr(obj, name)

        def wait(*a):
            held(what)
            return real(*a)
        setattr(obj, name, wait)
    core.hub_dir = lambda: home
    http.client.HTTPSConnection = local(int(port))
    vram.CMD, vram.apple = ["no-such-nvidia-smi"], lambda: False
    tools.MANIFEST, models.RECIPES = home.parent / "tools.json", home.parent / "recipes"
    models.llama_build = lambda: ("windows-cpu", "cpu")
    models.CYCLE, models.AGAIN, models.WAITS, models.ROOM = 1.5, 0.2, (0.3,), 0.1
    worker.WAIT, fetch.SPARE = 0.1, 1000
    fetch._free = lambda folder: int((home / "free").read_text()) if (home / "free").exists() else 2 ** 40
    runner.Llama = FakeLlama
    before(fetch, "_verify", "verify")
    ask, wipe = models.Installer._ask, models._wipe

    async def test(self, order, adapter):
        await asyncio.to_thread(held, "test")
        await ask(self, order, adapter)

    def half(folder):
        if (home / "hold-wipe").exists():
            next(folder.glob("*.gguf")).unlink()
        held("wipe")
        wipe(folder)

    def command(self, job, args, cache):  # uv
        if args[1] == "venv":
            subprocess.run([PYTHON, "-m", "venv", "--without-pip", str(args[-1])], check=True)
        else:
            held("env")
    models.Installer._ask, models._wipe, models.Installer._command = test, half, command

    async def go():
        w = worker.Worker(await nats.connect(url), "unused", [], hb=0.2, home=home)
        await w.start()
        await asyncio.Event().wait()
    asyncio.run(go())


if __name__ == "__main__":
    main(*sys.argv[1:])
