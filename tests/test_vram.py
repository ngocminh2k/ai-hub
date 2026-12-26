"""worker-vram "report VRAM": nvidia-smi -> heartbeat -> registry -> GET /v1/models. Fake nvidia-smi only."""
import asyncio, json, subprocess, sys, time, uuid
from pathlib import Path

import pytest

from fakes import FakeNC, call
from test_models import all_up, cold_cache  # noqa: F401 (cold_cache is an autouse fixture)
from test_router import AUTH, env  # noqa: F401 (env is a fixture)
from hub import core, vram
from hub.registry import Registry
from hub.worker import Worker

SMI = str(Path(__file__).with_name("fake_nvidia_smi.py"))
REG = f"ai.test.vram.{uuid.uuid4().hex[:8]}"  # own per run, and clear of a live registry


def smi(monkeypatch, mode):
    monkeypatch.setattr(vram, "CMD", [sys.executable, SMI, mode])
    return asyncio.run(vram.measure())


def test_measure_reads_total_and_free(monkeypatch):
    assert smi(monkeypatch, "12288, 10045") == (12288, 10045)


def test_measure_reads_the_first_gpu(monkeypatch):
    assert smi(monkeypatch, "12288, 10045\\n24576, 24000") == (12288, 10045)


@pytest.mark.parametrize("mode", ["error", "[N/A], [N/A]", ""])
def test_failed_or_unreadable_measurement_is_none(monkeypatch, mode):
    assert smi(monkeypatch, mode) is None


def test_missing_command_is_none(monkeypatch):
    monkeypatch.setattr(vram, "CMD", ["no-such-nvidia-smi"])
    assert asyncio.run(vram.measure()) is None


def test_hanging_command_is_cut_off(monkeypatch):
    assert vram.TIMEOUT == 5
    monkeypatch.setattr(vram, "TIMEOUT", 0.5)
    started = time.monotonic()
    assert smi(monkeypatch, "hang") is None and time.monotonic() - started < 10


# hangs, and a grandchild holds its stdout: killing the child does not close the pipe
HELD = [sys.executable, "-c", "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'], stdout=sys.stdout); time.sleep(10)"]


def test_pipe_held_open_after_the_kill_does_not_block(monkeypatch):
    """Windows: subprocess.run waits for the pipe after it killed the child, so a hung nvidia-smi blocked it."""
    monkeypatch.setattr(vram, "TIMEOUT", 0.5)
    monkeypatch.setattr(vram, "CMD", HELD)
    started = time.monotonic()
    assert asyncio.run(vram.measure()) is None and time.monotonic() - started < 2.5


def test_measurements_at_the_same_time_all_get_numbers(monkeypatch):
    """The heartbeat and the room check overlap; None would read as "go ahead" and fill a full GPU."""
    monkeypatch.setattr(vram, "TIMEOUT", 2)
    monkeypatch.setattr(vram, "CMD", [sys.executable, "-c", "import time; time.sleep(1.2); print('12288, 10045')"])

    async def go():
        return await asyncio.gather(vram.measure(), vram.measure(), vram.measure())
    assert asyncio.run(go()) == [(12288, 10045)] * 3


def test_the_next_measurement_works_at_once_after_a_hung_one(monkeypatch):
    async def go():
        monkeypatch.setattr(vram, "TIMEOUT", 0.5)
        monkeypatch.setattr(vram, "CMD", HELD)
        assert await vram.measure() is None
        monkeypatch.setattr(vram, "TIMEOUT", 5)
        monkeypatch.setattr(vram, "CMD", [sys.executable, SMI, "12288, 10045"])
        started = time.monotonic()  # the old pipe is still held
        assert await vram.measure() == (12288, 10045) and time.monotonic() - started < 2
    asyncio.run(go())


def test_output_opens_no_window_and_raises_on_a_failed_command(monkeypatch):
    real, seen = subprocess.Popen, []
    monkeypatch.setattr(core.subprocess, "Popen", lambda cmd, **kw: seen.append(kw) or real(cmd, **kw))
    assert core.output([sys.executable, "-c", "print(1)"], 5).strip() == b"1"
    assert seen[0]["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with pytest.raises(subprocess.CalledProcessError):
        core.output([sys.executable, SMI, "error"], 5)


class Idle:
    capability = "moss-music"
    actions = ["ask"]

    async def state(self):
        return "loadable"


def beats(monkeypatch, measure):
    """Heartbeats a real Worker publishes within 0.3 s."""
    nc, sent = FakeNC(), []
    nc.install(monkeypatch)

    async def publish(subject, data):
        sent.append(core.dec(data))
    nc.publish = publish

    async def go():
        w = Worker(nc, "MAIN_PC", [Idle()], hb=0.05, **({"vram": measure} if measure else {}))
        await w.start()
        await asyncio.sleep(0.3)
        await w.stop()
    asyncio.run(go())
    return sent


def test_heartbeat_carries_vram(monkeypatch):
    async def measure():
        return 12288, 10045
    sent = beats(monkeypatch, measure)
    assert sent and (sent[0]["vram_total_mb"], sent[0]["vram_free_mb"]) == (12288, 10045)


@pytest.mark.parametrize("cmd", [["no-such-nvidia-smi"], [sys.executable, SMI, "error"],
                                 [sys.executable, SMI, "hang"]])
def test_heartbeat_is_sent_when_vram_cannot_be_measured(monkeypatch, cmd):
    monkeypatch.setattr(vram, "CMD", cmd)  # the worker's default measurement
    monkeypatch.setattr(vram, "TIMEOUT", 0.1)
    sent = beats(monkeypatch, None)
    assert sent and sent[0]["vram_total_mb"] is None and sent[0]["vram_free_mb"] is None


def test_failed_beat_of_one_capability_does_not_end_the_heartbeat(monkeypatch, capsys):
    class Broken(Idle):
        capability = "broken"

        async def state(self):
            raise OSError("boom")

    nc, sent = FakeNC(), []
    nc.install(monkeypatch)

    async def publish(subject, data):
        sent.append(core.dec(data)["capability"])
    nc.publish = publish

    async def measure():
        return None

    async def go():
        w = Worker(nc, "MAIN_PC", [Broken(), Idle()], hb=0.05, vram=measure)
        await w.start()
        await asyncio.sleep(0.3)
        await w.stop()
    asyncio.run(go())
    assert sent.count("moss-music") >= 2
    assert "heartbeat broken failed: OSError: boom" in capsys.readouterr().out


def registry_rows(publish):
    """A real Registry on the test NATS server: -> its list after `publish(nc)`."""
    async def go():
        try:
            nc = await asyncio.wait_for(core.connect(), 5)
        except Exception:
            pytest.skip("NATS server unreachable")
        try:
            await Registry(nc, reg=REG).start()
            await publish(nc)
            await asyncio.sleep(0.3)
            return core.dec((await nc.request(f"{REG}.list", b"", timeout=5)).data)
        finally:
            await nc.close()
    return asyncio.run(go())


def test_registry_lists_the_workers_vram():
    async def publish(nc):
        async def measure():
            return 12288, 10045
        w = Worker(await core.connect(), "MAIN_PC", [Idle()], hb=0.1, reg=REG, vram=measure)
        await w.start()
        await asyncio.sleep(0.3)
        await w.stop()
    row, = registry_rows(publish)
    assert (row["machine"], row["vram_total_mb"], row["vram_free_mb"]) == ("MAIN_PC", 12288, 10045)


def test_registry_keeps_a_worker_that_sends_no_vram():
    async def publish(nc):
        await nc.publish(f"{REG}.announce", core.enc(
            {"machine": "old", "capability": "muq-eval", "state": "ready", "actions": [], "ts": 0}))
    row, = registry_rows(publish)
    assert row["machine"] == "old" and row["vram_total_mb"] is None and row["vram_free_mb"] is None


def machines(env, model):
    code, _, raw = call(env.port, "GET", "/v1/models", None, AUTH)
    assert code == 200
    return next(m for m in json.loads(raw)["data"] if m["id"] == model)["machines"]


def test_models_show_vram_per_machine(env, monkeypatch):
    all_up(env)
    env.nc.rows[:] = [{**FakeNC.row("moss-music", "loadable", "MAIN_PC"), "vram_total_mb": 12288, "vram_free_mb": 10045}]
    assert machines(env, "moss-music") == [
        {"machine": "MAIN_PC", "state": "loadable", "vram_total_mb": 12288, "vram_free_mb": 10045, "device": None,
         "vram_mb": None}]


def test_every_machine_is_shown_and_old_or_stale_ones_too(env):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("muq-eval", "ready", "b", age=99),  # old registry: no VRAM fields
                      {**FakeNC.row("muq-eval", "ready", "a"), "vram_total_mb": 8192, "vram_free_mb": 100}]
    assert machines(env, "muq-eval") == [
        {"machine": "a", "state": "ready", "vram_total_mb": 8192, "vram_free_mb": 100, "device": None, "vram_mb": None},
        {"machine": "b", "state": "offline", "vram_total_mb": None, "vram_free_mb": None, "device": None,
         "vram_mb": None, "reason": "no_heartbeat"}]
