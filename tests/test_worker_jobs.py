"""worker-jobs: the worker fetches a job's file from the hub and keeps pulling after a failure."""
import asyncio, base64, os, time
from pathlib import Path

import pytest

from fakes import FakeNC
from hub.worker import FOLDER, Worker


class Reader:
    """Adapter that reads payload["audio_path"] and remembers what it saw."""
    capability = "muq-eval"
    actions = ["score"]

    def __init__(self, fail=False, result=None):
        self.seen, self.fail, self.result = [], fail, result

    async def state(self):
        return "ready"

    async def run(self, action, payload):
        path = payload.get("audio_path")
        data = Path(path).read_bytes() if path and os.path.exists(path) else None
        self.seen.append((dict(payload), data))
        if self.fail:
            raise RuntimeError("model blew up")
        return self.result.pop(0) if self.result else {"ok": 1}


def run_jobs(monkeypatch, nc, adapter, *ids):
    """Run the real Worker on the fake hub until every id has a result."""
    nc.install(monkeypatch)

    async def go():
        w = Worker(nc, "m1", [adapter], hb=60)
        await w.start()
        try:
            for _ in range(300):
                if all(nc.result(i) for i in ids):
                    break
                await asyncio.sleep(0.02)
        finally:
            await w.stop()
    asyncio.run(go())
    return [nc.result(i) for i in ids]


def test_worker_runs_a_queued_job_on_the_fake_hub(monkeypatch):
    nc = FakeNC()
    nc.add_job("muq-eval", "j1", audio_b64="UklGRg==")
    out, = run_jobs(monkeypatch, nc, Reader(), "j1")
    assert out["ok"] and out["machine"] == "m1" and nc.acked == ["j1"]


@pytest.mark.parametrize("payload", [{"audio_path": "C:/x/a.wav"}, {"audio_b64": "UklGRg==", "prompt": "p"}])
def test_job_without_a_file_is_passed_unchanged(monkeypatch, payload):
    nc, reader = FakeNC(), Reader()
    nc.add_job("muq-eval", "j1", **payload)
    run_jobs(monkeypatch, nc, reader, "j1")
    assert reader.seen[0][0] == payload


def file_job(nc, jid="j1", key="0123456789abcdef01234567.wav", data=b"RIFF" * 1000):
    nc.objects[key] = data
    nc.add_job("muq-eval", jid, audio_obj=key, prompt="p")
    return data


def test_job_file_is_given_to_the_adapter_and_removed(monkeypatch):
    nc, reader = FakeNC(), Reader()
    data = file_job(nc)
    out, = run_jobs(monkeypatch, nc, reader, "j1")
    payload, got = reader.seen[0]
    assert out["ok"] and got == data and payload["prompt"] == "p" and "audio_obj" not in payload
    assert payload["audio_path"].endswith(".wav") and not os.path.exists(payload["audio_path"])
    assert len(nc.objects) == 1  # the hub copy stays: its own 24 h TTL removes it


def test_adapter_error_still_removes_the_temp_file(monkeypatch):
    nc, reader = FakeNC(), Reader(fail=True)
    file_job(nc)
    out, = run_jobs(monkeypatch, nc, reader, "j1")
    assert out["ok"] is False and "model blew up" in out["error"]
    assert reader.seen[0][1] and not os.path.exists(reader.seen[0][0]["audio_path"])


def test_expired_file_is_an_error_and_the_adapter_is_not_called(monkeypatch):
    nc, reader = FakeNC(), Reader()
    nc.add_job("muq-eval", "j1", audio_obj="0123456789abcdef01234567.wav")
    out, = run_jobs(monkeypatch, nc, reader, "j1")
    assert out["ok"] is False and "could not fetch file" in out["error"] and not reader.seen


def test_temp_file_that_cannot_be_removed_does_not_fail_the_job(monkeypatch):
    nc, reader, real = FakeNC(), Reader(), os.unlink
    locked = []

    def unlink(path):
        locked.append(path)
        raise PermissionError("in use")  # Windows: a model child may still hold it
    monkeypatch.setattr(os, "unlink", unlink)
    file_job(nc)
    out, = run_jobs(monkeypatch, nc, reader, "j1")
    assert out["ok"] and locked
    for path in locked:
        real(path)


def test_result_too_large_to_store_does_not_stop_the_worker(monkeypatch):
    nc = FakeNC()
    nc.add_job("muq-eval", "big")
    nc.add_job("muq-eval", "next")
    big, nxt = run_jobs(monkeypatch, nc, Reader(result=["x" * (nc.max_payload + 1), {"ok": 1}]), "big", "next")
    assert big["ok"] is False and "MaxPayloadError" in big["error"] and big["machine"] == "m1"
    assert nxt["ok"] and nc.acked == ["big", "next"]


def test_fetch_error_does_not_stop_the_worker(monkeypatch):
    nc = FakeNC()
    nc.fail["fetch"] = [ConnectionError("hub went away")]
    nc.add_job("muq-eval", "j1")
    assert run_jobs(monkeypatch, nc, Reader(), "j1")[0]["ok"]


def test_job_is_not_acked_when_even_the_error_cannot_be_stored(monkeypatch):
    nc = FakeNC()
    nc.fail["kv.put"] = [OSError("down"), OSError("down")]
    nc.add_job("muq-eval", "lost")
    nc.add_job("muq-eval", "next")
    out, = run_jobs(monkeypatch, nc, Reader(), "next")
    assert out["ok"] and nc.result("lost") is None and nc.acked == ["next"]  # hub redelivers "lost"


def test_the_adapter_template_works_with_the_worker(monkeypatch):
    """Copy it, fill in state() and run(), and the worker serves it; VRAM figure and unload() are in place."""
    import asyncio
    from adapters import _template

    class Filled(_template.Adapter):
        async def state(self):
            return "ready"

        async def run(self, action, payload):
            return {"action": action}

    assert Filled.vram_mb is None and asyncio.run(Filled().unload()) is None
    nc = FakeNC()
    nc.add_job("muq", "j1")
    out, = run_jobs(monkeypatch, nc, Filled(), "j1")
    assert out["ok"] and out["result"] == {"action": "score"}


# ---- what a client may make the worker's decoder open ----

PLAYLISTS = [b"ffconcat version 1.0\nfile secret.wav\n", b"#EXTM3U\n#EXTINF:2,\nC:/x/secret.ts\n",
             b"\0\0#EXTM3U\n", b'<?xml version="1.0"?><MPD></MPD>', b"<!--free--><MPD></MPD>", b"\xff\xfe<\0M\0", b"v=0\nc=IN IP4 10.0.0.1\n", b""]


@pytest.mark.parametrize("data", PLAYLISTS)
@pytest.mark.parametrize("inline", [False, True])
def test_a_playlist_never_reaches_the_adapter(monkeypatch, data, inline):
    """ffmpeg goes by content, not by name: a playlist called .wav would make it open other files."""
    nc, reader = FakeNC(), Reader()
    if inline:
        nc.add_job("muq-eval", "j1", audio_b64=base64.b64encode(data).decode())
    else:
        file_job(nc, data=data)
    out, = run_jobs(monkeypatch, nc, reader, "j1")
    assert out["ok"] is False and "not an audio or video file" in out["error"] and not reader.seen


@pytest.mark.parametrize("head", [b"RIFF", b"RF64", b"FORM", b"fLaC", b"OggS", b"ID3\x03", b"\xff\xfb\x90", b"\xff\xf1",
                                  b"\0\0\0\xff\xfb\x90", b"\0\0\0\x20ftypM4A ", b"\x1aE\xdf\xa3", b"0&\xb2u"])
def test_audio_formats_are_accepted(monkeypatch, head):
    nc, reader = FakeNC(), Reader()
    file_job(nc, data=head + bytes(100))
    assert run_jobs(monkeypatch, nc, reader, "j1")[0]["ok"] and reader.seen[0][1] == head + bytes(100)


@pytest.mark.parametrize("error,kept", [
    (r"CalledProcessError: Command '['ffmpeg', '-i', 'C:\\Users\\ALEX\\AppData\\Local\\Temp\\tmpab.wav', '-f', 'f32le']' returned 1",
     ["ffmpeg", "tmpab.wav", "f32le", "returned 1"]),
    (r"ffmpeg: Error opening input file C:\Users\ALEX Lee\AppData\tmpab.wav.", ["Error opening input file tmpab.wav"]),
    (r"ffmpeg: rs\ALEX\AppData\Local\Temp\tmpab.wav: Invalid data", ["tmpab.wav: Invalid data"]),  # cut to its last 300 characters
    ("LibsndfileError: Error opening 'C:/Users/ALEX/AppData/tmpab.wav'", ["LibsndfileError", "tmpab.wav"]),
])
def test_error_names_the_file_but_not_its_folder(monkeypatch, error, kept):
    nc, reader = FakeNC(), Reader()

    async def run(action, payload):
        raise RuntimeError(error)
    reader.run = run
    nc.add_job("muq-eval", "j1")
    out, = run_jobs(monkeypatch, nc, reader, "j1")
    assert all(k in out["error"] for k in kept), out["error"]
    assert "ALEX" not in out["error"] and "AppData" not in out["error"]


def test_a_huge_error_does_not_stall_the_worker():
    started = time.thread_time()  # not the clock: other tests run beside it
    for text in ("x" * 1_000_000, "a\\ " * 300_000, "C:/" * 300_000, "\\" * 1_000_000):
        FOLDER.sub("", text)
    assert time.thread_time() - started < 5


def test_error_text_without_a_path_is_unchanged(monkeypatch):
    text = "HTTP Error 422: see https://example.com/a/b, ratio 1/2, need 'audio_path' or 'audio_b64'"
    nc, reader = FakeNC(), Reader()

    async def run(action, payload):
        raise ValueError(text)
    reader.run = run
    nc.add_job("muq-eval", "j1")
    assert run_jobs(monkeypatch, nc, reader, "j1")[0]["error"] == "ValueError: " + text
