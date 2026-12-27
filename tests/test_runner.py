"""hub/runner.py: one model process, llama-server or a recipe (add-model-install, design.md section 8)."""
import asyncio, ctypes, json, os, signal, socket, subprocess, sys, time
from pathlib import Path

import pytest

from hub import runner

ROOT = Path(__file__).parents[1]
FAKE_LLAMA = Path(__file__).with_name("fake_llama_server.py")
FAKE_SERVE = Path(__file__).with_name("fake_serve.py")
# not the venv launcher: it is a second process, with an environment variable and a job of its own
PYTHON = getattr(sys, "_base_executable", sys.executable)
KINDS = ["llama", "recipe"]
DEADLINE = 5  # shortened load / job timeout
RECIPE = {"name": "demo", "vram_mb": 700, "actions": ["score"]}
windows_only = pytest.mark.skipif(os.name != "nt", reason="Job Object")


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


def ended(pid, seconds=5):
    end = time.monotonic() + seconds
    while alive(pid):
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


class FakeLlama(runner.Llama):
    def _command(self):
        return [PYTHON, str(Path(self.exe).with_name("fake.py")), *super()._command()[1:]]


def llama(folder, how="ok", cls=FakeLlama, **kwargs):
    (folder / "fake.py").write_bytes(FAKE_LLAMA.read_bytes())
    (folder / ("llama-server.exe" if os.name == "nt" else "llama-server")).touch()
    (folder / "m.gguf").write_text(how)
    options = {"context": 4096, "vram_mb": 900, "device": "cpu", **kwargs}
    return cls("tiny", folder, folder / "m.gguf", **options)


def recipe(folder, script=None, env=None):
    (folder / "serve.py").write_text(script or FAKE_SERVE.read_text(encoding="utf-8"), encoding="utf-8")
    return runner.Recipe(RECIPE, PYTHON, folder / "serve.py", env={"FAKE_SERVE_READY": "1", **(env or {})})


class Model:
    """A Served of either kind on a fake process, driven the same way."""

    def __init__(self, kind, folder, load="ok"):
        self.kind, self.dir = kind, folder
        if kind == "llama":
            self.a = llama(folder, load)
        else:
            self.a = recipe(folder, env={"FAKE_SERVE_LOAD": load})

    def pids(self):
        f = self.dir / "pids"
        return [int(x) for x in f.read_text().split()] if f.exists() else []

    async def job(self, cmd, limit=20):
        """-> (echo, pid). Fails the test instead of hanging when the class has no deadline."""
        if self.kind == "llama":
            task = asyncio.ensure_future(self.a.run("chat", {"messages": [{"role": "user", "content": cmd}]}))
        else:
            task = asyncio.ensure_future(self.a.run("score", {"audio_path": cmd}))
        done, _ = await asyncio.wait({task}, timeout=limit)
        if not done:
            self.kill()
            await asyncio.gather(task, return_exceptions=True)
            pytest.fail(f"still waiting for the model after {limit} s")
        r = task.result()
        e = json.loads(r["choices"][0]["message"]["content"]) if self.kind == "llama" else r["scores"]
        return e["echo"], e["pid"]

    async def started(self):
        """Until the fake process says it runs."""
        for _ in range(500):
            if self.pids():
                return
            await asyncio.sleep(0.01)
        pytest.fail("the model process never started")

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


@pytest.fixture(autouse=True)
def deadlines(monkeypatch):
    for cls in (runner.Llama, runner.Recipe):
        monkeypatch.setattr(cls, "JOB_TIMEOUT", DEADLINE)


def shorten_load(monkeypatch):
    for cls in (runner.Llama, runner.Recipe):
        monkeypatch.setattr(cls, "LOAD_TIMEOUT", DEADLINE)


@pytest.fixture(params=KINDS)
def model(request, tmp_path):
    return Model(request.param, tmp_path)


# The lifecycle cases of the five old adapters (tests/test_adapters.py), on the class that replaces them.

def test_runs_a_job_on_the_fake_model(model):
    async def t():
        assert await model.a.state() == "loadable" and model.a.device is None
        echo, pid = await model.job("one")
        assert echo == "one" and pid in model.pids() and await model.a.state() == "ready"
    model.go(t)


def test_unload_ends_the_model_process(model):
    async def t():
        _, pid = await model.job("one")
        assert await model.a.state() == "ready" and alive(pid)
        await model.a.unload()
        assert ended(pid) and await model.a.state() == "loadable"
    model.go(t)


def test_unload_without_a_loaded_model_is_fine(model):
    async def t():
        await model.a.unload()
        await model.a.unload()
        assert await model.a.state() == "loadable" and not model.pids()
    model.go(t)


def test_job_after_unload_loads_the_model_again(model):
    async def t():
        _, first = await model.job("one")
        await model.a.unload()
        echo, second = await model.job("two")
        assert echo == "two" and second != first
    model.go(t)


def test_model_that_does_not_answer_is_an_error_and_is_ended(model):
    async def t():
        _, pid = await model.job("one")
        with pytest.raises(TimeoutError):
            await model.job("hang")
        assert ended(pid) and await model.a.state() == "loadable"
    model.go(t)


def test_job_after_a_hang_runs_on_a_new_process_and_gets_its_own_result(model):
    async def t():
        _, first = await model.job("one")
        with pytest.raises(TimeoutError):
            await model.job("hang")
        echo, second = await model.job("three")
        assert echo == "three" and second != first
    model.go(t)


def test_model_that_dies_during_a_job_is_an_error_and_is_loaded_again(model):
    async def t():
        _, first = await model.job("one")
        with pytest.raises(RuntimeError, match="model process exited"):
            await model.job("exit")
        echo, second = await model.job("two")
        assert echo == "two" and second != first and ended(first)
    model.go(t)


@pytest.mark.parametrize("kind", KINDS)
def test_model_that_never_finishes_loading_is_an_error_and_is_ended(kind, tmp_path, monkeypatch):
    shorten_load(monkeypatch)
    model = Model(kind, tmp_path, load="hang")

    async def t():
        with pytest.raises(runner.LoadFailed, match="not ready after"):
            await model.job("one")
        assert model.pids() and all(ended(p) for p in model.pids())
        assert await model.a.state() == "loadable"
    model.go(t)


def test_deadlines_of_the_design():
    assert (runner.Llama.LOAD_TIMEOUT, runner.Recipe.LOAD_TIMEOUT, runner.IDLE) == (600, 900, 600)
    assert runner.Served.JOB_TIMEOUT == 600


# Unload at any moment.

@pytest.mark.parametrize("kind", KINDS)
def test_unload_during_a_load_ends_it_and_is_not_a_failed_load(kind, tmp_path):
    model = Model(kind, tmp_path, load="hang")

    async def t():
        loading = asyncio.ensure_future(model.a.load())
        await model.started()
        assert await model.a.state() == "busy"
        await asyncio.wait_for(model.a.unload(), 5)
        with pytest.raises(RuntimeError, match="unloaded while loading") as error:
            await asyncio.wait_for(loading, 5)
        assert not isinstance(error.value, runner.LoadFailed)
        assert all(ended(p) for p in model.pids()) and await model.a.state() == "loadable"
    model.go(t)


def test_unload_during_a_job_ends_it(model):
    async def t():
        _, pid = await model.job("one")
        job = asyncio.ensure_future(model.job("hang"))
        await asyncio.sleep(0.3)
        assert await model.a.state() == "busy"
        await asyncio.wait_for(model.a.unload(), 5)
        with pytest.raises(RuntimeError, match="model process exited"):
            await asyncio.wait_for(job, 4)  # not the job timeout: at once
        assert ended(pid) and await model.a.state() == "loadable"
        assert (await model.job("two"))[0] == "two"
    model.go(t)


def test_two_unloads_at_once_both_return_with_the_process_gone(model):
    async def t():
        _, pid = await model.job("one")

        async def unload():
            await model.a.unload()
            return alive(pid)
        assert await asyncio.gather(unload(), unload()) == [False, False]
    model.go(t)


def test_a_cancelled_load_ends_the_process(tmp_path):
    model = Model("llama", tmp_path, load="hang")

    async def t():
        loading = asyncio.ensure_future(model.a.load())
        await model.started()
        loading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loading
        assert all(ended(p) for p in model.pids()) and await model.a.state() == "loadable"
    model.go(t)


def test_idle_model_is_unloaded_and_a_busy_one_is_not(model, monkeypatch):
    monkeypatch.setattr(runner, "IDLE", 0.5)
    monkeypatch.setattr(runner, "REAP_EVERY", 0.05)

    async def t():
        async with model.a.use():
            await asyncio.sleep(1)
            assert model.pids() and alive(model.pids()[0])
        assert await model.a.state() == "ready"
        assert await asyncio.to_thread(ended, model.pids()[0], 0.1) is False  # idle only just now
        await asyncio.sleep(1.5)
        assert ended(model.pids()[0]) and await model.a.state() == "loadable"
    model.go(t)


def test_stderr_is_read_for_as_long_as_the_process_lives(tmp_path):
    model = Model("llama", tmp_path)

    async def t():
        _, pid = await model.job("one")
        assert await model.job("flood") == ("flood", pid)
    model.go(t)


def test_recipe_stderr_is_read_too(tmp_path):
    script = ("import json, sys\n"
              "print(json.dumps({'ready': True, 'device': 'cuda'}), flush=True)\n"
              "for line in sys.stdin:\n"
              "    sys.stderr.write('x' * (4 << 20) + '\\n'); sys.stderr.flush()\n"
              "    print(json.dumps({'ok': True, 'scores': 1}), flush=True)\n")
    a = recipe(tmp_path, script)

    async def t():
        try:
            assert await a.run("score", {}) == {"scores": 1} and a.device == "cuda"
        finally:
            await a.unload()
        assert a.device is None
    asyncio.run(t())


def test_refused_request_keeps_the_model_loaded(model, tmp_path):
    if model.kind == "recipe":
        script = ("import json, sys\n"
                  "print(json.dumps({'ready': True, 'device': 'cpu'}), flush=True)\n"
                  "for line in sys.stdin:\n"
                  "    print(json.dumps({'ok': False, 'error': 'bad input\\n@aihub {}'}), flush=True)\n")
        model.a = recipe(tmp_path, script)
        action, payload, message = "score", {}, "bad input"
    else:
        action, message = "chat", "context size"
        payload = {"messages": [{"role": "user", "content": "refuse\n@aihub {}"}]}

    async def t():
        with pytest.raises(RuntimeError, match=message) as error:
            await model.a.run(action, payload)
        assert len(str(error.value).splitlines()) == 1  # a chat template can write this text: no line of its own
        assert await model.a.state() == "ready"
        await model.a.unload()
    model.go(t)


def test_unknown_action_loads_nothing(model):
    async def t():
        with pytest.raises(ValueError, match="unknown action"):
            await model.a.run("other", {})
        assert not model.pids()
    model.go(t)


def test_model_without_its_files_is_offline(model, tmp_path):
    (tmp_path / ("m.gguf" if model.kind == "llama" else "serve.py")).unlink()

    async def t():
        assert await model.a.state() == "offline"
    model.go(t)


def test_failed_load_says_the_last_20_lines_without_folders_or_key(tmp_path):
    model = Model("llama", tmp_path, load="exit")

    async def t():
        with pytest.raises(runner.LoadFailed) as error:
            await model.a.load()
        text = str(error.value)
        key = json.loads((tmp_path / "seen.json").read_text())["env"]["LLAMA_API_KEY"]
        lines = text.splitlines()
        assert lines[0].startswith("load_failed") and len(lines) == 21
        assert "| line 13" in lines and "| line 12" not in lines
        assert "m.gguf" in text and "alice" not in text and "Application Support" not in text and key not in text
    model.go(t)


def test_a_line_of_the_model_file_never_starts_a_line_of_the_failure(tmp_path):
    """The desktop app takes a printed line that starts with "@aihub " as a state of the worker."""
    a = llama(tmp_path)
    breaks = "\n \r \r\n \v \f \x1c \x1d \x1e \x85 \u2028 \u2029 \0 \x1b[0m".split(" ")
    text = "".join(f"{end}@aihub {{}}" for end in breaks)
    (tmp_path / "m.gguf").write_bytes(f"broken\n{text}".encode())

    async def t():
        with pytest.raises(runner.LoadFailed) as error:
            await a.load()
        first, *lines = str(error.value).splitlines()
        assert first == "load_failed: llama-server exited" and str(error.value).count("@aihub {}") == len(breaks)
        assert lines and all(line.startswith("| ") for line in lines)
    asyncio.run(t())


# The port: chosen here, never read from what llama-server prints, where the text of a model file is too.

def test_a_ready_line_in_the_model_file_does_not_move_the_chat(tmp_path):
    a = llama(tmp_path)
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        (tmp_path / "m.gguf").write_bytes(b"ok\nlistening on http://127.0.0.1:%d" % port)

        async def t():
            try:
                await a.load()
                assert a.port != port
                reply = await a.run("chat", {"messages": [{"role": "user", "content": "mine"}]})
                assert json.loads(reply["choices"][0]["message"]["content"])["echo"] == "mine"
            finally:
                await a.unload()
        asyncio.run(t())


def test_only_the_ready_line_of_the_chosen_port_counts(tmp_path, monkeypatch):
    shorten_load(monkeypatch)
    monkeypatch.setattr(runner, "_free_port", lambda port=0: port or 1234)
    a = llama(tmp_path, cls=runner.Llama)
    script = "import sys, time; print(sys.argv[1], file=sys.stderr, flush=True); time.sleep(60)"

    async def loaded(line):
        a._command = lambda: [PYTHON, "-c", script, line]
        try:
            await a.load()
            return a.port
        except runner.LoadFailed:
            return None
        finally:
            await a.unload()
    assert asyncio.run(loaded("srv: listening on http://127.0.0.1:1234")) == 1234
    monkeypatch.setattr(runner.Llama, "LOAD_TIMEOUT", 1)
    assert asyncio.run(loaded("srv: listening on http://127.0.0.1:12345")) is None


def taken_first(monkeypatch, times, taken):
    """The first `times` picks of a port are `taken`, as if another program took it in between."""
    real, picks = runner._free_port, []

    def pick(port=0):
        if port:
            return real(port)
        picks.append(taken if len(picks) < times else real())
        return picks[-1]
    monkeypatch.setattr(runner, "_free_port", pick)
    return picks


def test_a_port_taken_in_between_is_tried_again_with_another(tmp_path, monkeypatch):
    model = Model("llama", tmp_path)
    with socket.create_server(("127.0.0.1", 0)) as other:
        picks = taken_first(monkeypatch, 1, other.getsockname()[1])

        async def t():
            assert (await model.job("one"))[0] == "one"
            assert len(picks) == len(model.pids()) == 2 and model.a.port == picks[1] != picks[0]
        model.go(t)


def test_a_port_that_is_always_taken_is_a_failed_load(tmp_path, monkeypatch):
    model = Model("llama", tmp_path)
    with socket.create_server(("127.0.0.1", 0)) as other:
        picks = taken_first(monkeypatch, 99, other.getsockname()[1])

        async def t():
            with pytest.raises(runner.LoadFailed, match="couldn't bind"):
                await model.a.load()
            assert len(picks) == len(model.pids()) == 3 and await model.a.state() == "loadable"
        model.go(t)


def test_a_load_that_fails_for_another_reason_is_not_repeated(tmp_path):
    model = Model("llama", tmp_path, load="exit")

    async def t():
        with pytest.raises(runner.LoadFailed):
            await model.a.load()
        assert len(model.pids()) == 1
    model.go(t)


def test_a_program_that_cannot_start_is_a_failed_load_without_folders(tmp_path):
    a = llama(tmp_path, cls=runner.Llama)  # the empty llama-server file: not a program

    async def t():
        with pytest.raises(runner.LoadFailed) as error:
            await a.load()
        assert str(tmp_path) not in str(error.value) and await a.state() == "loadable"
    asyncio.run(t())


# Section 8: the command line and the environment.

def seen(tmp_path, kwargs):
    a = llama(tmp_path, **kwargs)

    async def t():
        try:
            await a.load()
            data = json.loads((tmp_path / "seen.json").read_text())
            return data, a.key, a.port
        finally:
            await a.unload()
    return asyncio.run(t())


@pytest.mark.parametrize("kwargs, layers, extra", [
    ({"device": "cuda"}, "all", []),
    ({"device": "metal"}, "all", []),
    ({"device": "cpu"}, "0", []),
    ({"kind": "embedding"}, "0", ["--embeddings"]),
    ({"mmproj": "mm.gguf"}, "0", []),
])
def test_llama_server_flags(tmp_path, kwargs, layers, extra):
    data, key, port = seen(tmp_path, kwargs)
    mmproj = ["--mmproj", "mm.gguf"] if "mmproj" in kwargs else []
    assert data["argv"] == [
        "--model", str(tmp_path / "m.gguf"), *mmproj, "--alias", "tiny", "--host", "127.0.0.1", "--port",
        str(port),
        "--ctx-size", "4096", "--parallel", "1", "--n-gpu-layers", layers, "--fit", "off", "--offline", "--no-ui",
        "--no-slots", *extra]
    assert key not in " ".join(data["argv"]) and port > 0


def test_llama_server_environment_is_only_the_allowed_names(tmp_path, monkeypatch):
    for name in ("LLAMA_ARG_TOOLS", "LLAMA_API_KEY", "LLAMA_CACHE", "HF_TOKEN", "HTTP_PROXY", "AI_HUB_TOKEN"):
        monkeypatch.setenv(name, "from-this-machine")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setenv("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
    data, key, _ = seen(tmp_path, {})
    env = {name.upper(): value for name, value in data["env"].items()}
    base = {"SYSTEMROOT"} if os.name == "nt" else {n for n in ("HOME", "TMPDIR") if n in os.environ}
    allowed = base | {"LLAMA_API_KEY", "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"}
    if os.name != "nt":
        env.pop("LC_CTYPE", None)  # Python itself sets it in a C locale
        env.pop("__CF_USER_TEXT_ENCODING", None)  # and macOS this one, in every process
    assert set(env) == allowed and env["LLAMA_API_KEY"] == key != "from-this-machine" and len(key) >= 32


def test_every_start_has_its_own_key(tmp_path):
    a = llama(tmp_path)

    async def t():
        keys = []
        for _ in range(2):
            await a.load()
            keys.append(a.key)
            await a.unload()
            assert a.key is None and a.port is None
        assert keys[0] != keys[1]
    asyncio.run(t())


@pytest.mark.parametrize("kind, path", [("chat", "/v1/chat/completions"), ("embedding", "/v1/embeddings")])
def test_run_asks_the_path_of_its_kind(tmp_path, kind, path):
    a = llama(tmp_path, kind=kind)
    payload = {"messages": [{"role": "user", "content": "hi"}], "stream": True} if kind == "chat" else {"input": "hi"}

    async def t():
        try:
            assert a.actions == [kind] and a.vram_mb == 900 and a.capability == "tiny"
            r = await a.run(kind, payload)
            assert r["path"] == path and not r["stream"]  # one answer, never a stream
        finally:
            await a.unload()
    asyncio.run(t())


def test_recipe_runs_offline_and_sees_no_token(tmp_path, monkeypatch):
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "AI_HUB_TOKEN", "GH_TOKEN", "LLAMA_API_KEY", "PYTHONPATH"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    script = ("import json, os, sys\n"
              "print(json.dumps({'ready': True, 'device': 'cuda'}), flush=True)\n"
              "for line in sys.stdin:\n"
              "    print(json.dumps({'ok': True, 'env': dict(os.environ), 'argv': sys.argv[1:]}), flush=True)\n")
    a = recipe(tmp_path, script, env={"HF_HOME": "weights", "HF_HUB_OFFLINE": "0"})

    async def t():
        try:
            return await a.run("score", {})
        finally:
            await a.unload()
    r = asyncio.run(t())
    assert r["env"]["HF_HUB_OFFLINE"] == "1" and r["env"]["HF_HOME"] == "weights"
    assert "secret" not in r["env"].values()
    assert (a.capability, a.vram_mb, a.actions) == ("demo", 700, ["score"])


# Windows: nothing a model started may outlive it, or the worker.

SPAWNER = """import json, os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open("pids", "w") as f:
    f.write(f"{os.getpid()} {child.pid}")
print(json.dumps({"ready": True, "device": "cpu"}), flush=True)
time.sleep(60)
"""


@windows_only
def test_unload_ends_what_the_model_started(tmp_path):
    a = recipe(tmp_path, SPAWNER)

    async def t():
        await a.load()
        pids = [int(x) for x in (tmp_path / "pids").read_text().split()]
        assert all(alive(p) for p in pids)
        await a.unload()
        assert all(ended(p) for p in pids)
    asyncio.run(t())


@windows_only
def test_what_a_dead_model_started_is_ended_at_the_next_look(tmp_path):
    a = recipe(tmp_path, SPAWNER)

    async def t():
        await a.load()
        parent, child = (int(x) for x in (tmp_path / "pids").read_text().split())
        os.kill(parent, signal.SIGTERM)
        a.child.p.wait(5)
        assert alive(child)
        assert await a.state() == "loadable" and ended(child)
    asyncio.run(t())


@windows_only
def test_killing_the_owner_ends_the_model_and_what_it_started(tmp_path):
    (tmp_path / "serve.py").write_text(SPAWNER, encoding="utf-8")
    code = ("import asyncio, os, sys\n"
            "from hub import runner\n"
            "async def main():\n"
            "    a = runner.Recipe({'name': 'demo', 'vram_mb': 1, 'actions': []}, sys.argv[1], sys.argv[2])\n"
            "    await a.load()\n"
            "    print(os.getpid(), flush=True)\n"
            "    await asyncio.sleep(60)\n"
            "asyncio.run(main())\n")
    owner = subprocess.Popen([sys.executable, "-c", code, PYTHON, str(tmp_path / "serve.py")], cwd=ROOT,
                             stdout=subprocess.PIPE)
    pids = []
    try:
        me = int(owner.stdout.readline())
        pids = [int(x) for x in (tmp_path / "pids").read_text().split()]
        assert all(alive(p) for p in pids)
        os.kill(me, signal.SIGTERM)  # TerminateProcess: no handler, no clean-up of its own
        assert all(ended(p, 5) for p in pids)
    finally:
        owner.kill()
        owner.wait(10)
        owner.stdout.close()
        for pid in pids:
            if alive(pid):
                os.kill(pid, signal.SIGTERM)


@pytest.mark.parametrize("kind", KINDS)
def test_it_says_when_it_is_loaded_and_how_much_memory_it_takes(tmp_path, kind):
    m, said = Model(kind, tmp_path), []
    m.a.on_loaded = lambda: said.append("loaded")

    async def body():
        assert m.a.memory_mb() is None
        await m.job("one")
        await m.job("two")
        assert said == ["loaded"] and 1 < m.a.memory_mb() < 1000
        await m.a.unload()
        assert m.a.memory_mb() is None
    m.go(body)
