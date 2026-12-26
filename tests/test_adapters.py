"""adapter-lifecycle: every music adapter gives its model back and survives a hung or dead model."""
import asyncio, ctypes, importlib, json, os, shutil, signal, sys, time
from pathlib import Path

import pytest

FAKE = Path(__file__).with_name("fake_serve.py")
NAMES = ["moss_music", "music2emotion", "audiobox", "muq_eval", "clap_mood"]
READY_LINE = ["music2emotion", "muq_eval", "clap_mood"]  # their serve.py says {"ready": true} first
DEADLINE = 3  # shortened load / job timeout


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def ended(pid):
    for _ in range(200):
        if not alive(pid):
            return True
        time.sleep(0.02)
    return False


class Child:
    """A real adapter whose python, script and weights point at the fake model."""

    def __init__(self, name, tmp_path, monkeypatch):
        self.dir = tmp_path
        shutil.copy(FAKE, tmp_path / "serve.py")
        (tmp_path / "weights").write_text("x")
        mod = importlib.import_module(f"adapters.{name}")
        patch = lambda attr, value: monkeypatch.setattr(mod, attr, value)
        if name == "muq_eval":
            patch("D", tmp_path)
            patch("PY", Path(sys.executable))
            patch("_weights_ok", lambda: True)
        else:
            patch("PY", sys.executable)
            patch("WEIGHTS", str(tmp_path / "weights"))
            patch("DIR" if name == "moss_music" else "D", str(tmp_path))
            if name in ("clap_mood", "music2emotion"):
                patch("SERVE", str(tmp_path / "serve.py"))
        for attr in ("TIMEOUT", "LOAD_TIMEOUT", "JOB_TIMEOUT"):
            monkeypatch.setattr(mod, attr, DEADLINE, raising=False)
        monkeypatch.setenv("FAKE_SERVE_READY", "1" if name in READY_LINE else "0")
        self.a = mod.Adapter()

    def pids(self):
        f = self.dir / "pids"
        return [int(x) for x in f.read_text().split()] if f.exists() else []

    async def job(self, cmd, limit=15):
        """-> (echo, pid). Fails the test instead of hanging when the adapter has no deadline."""
        task = asyncio.ensure_future(self.a.run(self.a.actions[0], {"audio_path": cmd, "prompt": "p"}))
        done, _ = await asyncio.wait({task}, timeout=limit)
        if not done:
            self.kill()
            await asyncio.gather(task, return_exceptions=True)
            pytest.fail(f"the adapter still waits for the model after {limit} s")
        r = task.result()
        e = json.loads(r["text"]) if "text" in r else r.get("scores") or r["emotion"]
        return e["echo"], e["pid"]

    def kill(self):
        for pid in self.pids():
            if alive(pid):
                os.kill(pid, signal.SIGTERM)

    def go(self, coro_fn):
        async def main():
            try:
                await coro_fn()
            finally:
                self.kill()
        asyncio.run(main())


@pytest.fixture
def child(request, tmp_path, monkeypatch):
    return Child(request.param, tmp_path, monkeypatch)


def every(names=NAMES):
    return pytest.mark.parametrize("child", names, indirect=True)


@every()
def test_adapter_runs_a_job_on_the_fake_model(child):
    async def t():
        assert await child.a.state() == "loadable"
        echo, pid = await child.job("one")
        assert echo == "one" and pid in child.pids() and await child.a.state() == "ready"
    child.go(t)


@every()
def test_unload_ends_the_model_process(child):
    async def t():
        _, pid = await child.job("one")
        assert await child.a.state() == "ready" and alive(pid)
        await child.a.unload()
        assert ended(pid) and await child.a.state() == "loadable"
    child.go(t)


@every()
def test_unload_without_a_loaded_model_is_fine(child):
    async def t():
        await child.a.unload()
        await child.a.unload()
        assert await child.a.state() == "loadable" and not child.pids()
    child.go(t)


@every()
def test_job_after_unload_loads_the_model_again(child):
    async def t():
        _, first = await child.job("one")
        await child.a.unload()
        echo, second = await child.job("two")
        assert echo == "two" and second != first
    child.go(t)


@every()
def test_model_that_does_not_answer_is_an_error_and_is_ended(child):
    async def t():
        _, pid = await child.job("one")
        with pytest.raises(Exception):
            await child.job("hang")
        assert ended(pid) and await child.a.state() == "loadable"
    child.go(t)


@every()
def test_job_after_a_hang_runs_on_a_new_process_and_gets_its_own_result(child):
    async def t():
        _, first = await child.job("one")
        with pytest.raises(Exception):
            await child.job("hang")
        echo, second = await child.job("three")
        assert echo == "three" and second != first
    child.go(t)


@every()
def test_model_that_dies_during_a_job_is_an_error_and_is_loaded_again(child):
    async def t():
        _, first = await child.job("one")
        with pytest.raises(Exception):
            await child.job("exit")
        echo, second = await child.job("two")
        assert echo == "two" and second != first and ended(first)
    child.go(t)


@every(READY_LINE)
def test_model_that_never_finishes_loading_is_an_error_and_is_ended(child, monkeypatch):
    monkeypatch.setenv("FAKE_SERVE_LOAD", "hang")

    async def t():
        with pytest.raises(Exception):
            await child.job("one")
        assert child.pids() and all(ended(p) for p in child.pids())
        assert await child.a.state() == "loadable"
    child.go(t)


@pytest.mark.parametrize("name, load, job", [("moss_music", None, 1500), ("audiobox", None, 1500),
                                             ("muq_eval", 900, 600), ("clap_mood", 900, 600),
                                             ("music2emotion", 900, 600)])
def test_deadlines_of_the_design(name, load, job):
    mod = importlib.import_module(f"adapters.{name}")
    if load is None:  # no ready line: one deadline covers loading and the job
        assert mod.TIMEOUT == job
    else:
        assert (mod.LOAD_TIMEOUT, mod.JOB_TIMEOUT) == (load, job)
