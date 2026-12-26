"""Chat and embeddings straight to the machine that has the model (add-model-install design, section 11): subject
ai.http.<install id>. The answer comes in frames to the inbox of the request, each with `t` and a `seq` from 1 on:
start, data, end, or error; and ping, a question every PING seconds that the router answers with go or stop.
open() is the side of the worker, Answer that of the router. A call waits in the line of its model (hub/line.py)."""
import asyncio, base64, contextlib, http.client, io, json, queue, re, secrets, select, socket

from nats.errors import Error as NatsError, NoRespondersError

from . import core, files
from .runner import LoadFailed

PATHS = {"chat": "/v1/chat/completions", "embedding": "/v1/embeddings"}
MAX_BODY = 32 * 1024 * 1024
INLINE = PIECE = 512 * 1024  # a larger body goes through AIFILES; data frames are cut to this. NATS carries 1 MiB
WAIT = 60     # seconds a call waits for its turn and for room on the card; loading does not count
PING = 2
SILENT = 10   # the router gives a machine up that said nothing for this long
BEHIND = 8 * 1024 * 1024  # bytes kept for a client that reads slowly
# why a call failed -> (status, seconds for Retry-After)
STATUS = {"bad_request": (422, None), "remote_media_not_allowed": (422, None), "too_large": (413, None),
          "caller_full": (429, 30), "line_full": (429, 30), "busy": (503, 10), "stopping": (503, 10),
          "model_offline": (503, 10), "load_failed": (502, None), "model_failed": (502, None),
          "machine_lost": (502, None)}
IMAGE = re.compile(r"data:image/[\w.+-]{1,40};base64,([A-Za-z0-9+/]{16})", re.ASCII)
# the label is not enough: llama-server hands a video that is called an image to ffprobe
PICTURE = re.compile(rb"\x89PNG\r\n\x1a\n|\xff\xd8\xff|GIF8[79]a|RIFF.{4}WEBP", re.DOTALL)


def _check_image(url):
    if not url.startswith("data:image/"):  # llama-server would fetch it, even with --offline
        raise core.HubError("remote_media_not_allowed", "'image_url' must hold the image itself: data:image/...")
    head = IMAGE.match(url)
    if not head or not PICTURE.match(base64.b64decode(head[1])):
        raise core.HubError("bad_request", "an image must be a PNG, JPEG, GIF or WebP file in base64")


def check(kind, body):
    """HubError when a request is not one that llama-server may see: it must fetch and open nothing for a caller."""
    try:
        if kind == "embedding":
            given = body["input"] if isinstance(body["input"], list) else [body["input"]]
            fine = all(type(x) in (str, int) or type(x) is list and all(type(n) is int for n in x) for x in given)
            if not fine:
                raise TypeError
            return
        for message in body["messages"]:
            content = message.get("content")
            for part in [] if content is None or isinstance(content, str) else content:
                if part["type"] == "image_url":
                    _check_image(part["image_url"]["url"])
                elif part["type"] != "text":
                    raise core.HubError("bad_request", "a message may hold parts of type 'text' and 'image_url' only")
    except (KeyError, TypeError, AttributeError):
        what = "'input': text or a list of texts" if kind == "embedding" else "'messages': a list of messages"
        raise core.HubError("bad_request", f"the body must be a JSON object with {what}") from None


def _read(kind, data):
    """The body as llama-server gets it: written anew from what was checked, so that both read the same."""
    if len(data) > MAX_BODY:
        raise core.HubError("too_large", f"body larger than {MAX_BODY} bytes")
    try:
        body = json.loads(data)
        check(kind, body)
        return json.dumps(body, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise core.HubError("bad_request", "the body must be a JSON object") from None


# ---- the worker ----
async def open(worker, slot):
    """Let calls reach an installed model -> its subscriptions. Its jobs from the queue are checked from now on too."""
    served = slot.adapter
    if served.actions not in (["chat"], ["embedding"]):  # a recipe: jobs only
        return []
    plain = served.run

    async def run(action, payload):
        if isinstance(action, _Call):  # from Line.direct in this process: nothing on the hub can be one
            return await action.run(served)
        check(action, payload)
        return await plain(action, payload)
    served.run = run

    async def called(msg):
        slot.keep(asyncio.create_task(_Call(worker, slot, msg).answer()))
    return [await worker.nc.subscribe(f"ai.http.{slot.install}", queue=slot.install, cb=called)]


class _Call:
    """One request, from the router to llama-server and back."""

    def __init__(self, worker, slot, msg):
        self.worker, self.nc, self.slot, self.msg, self.said = worker, worker.nc, slot, msg, msg.headers or {}
        self.seq, self.why = 0, "model_failed"
        self.left = False  # nobody waits for the answer
        self.turn = self.talk = None  # tasks: waiting in the line, and the exchange with llama-server

    def _frame(self, t, **more):
        self.seq += 1
        return {"t": t, "seq": str(self.seq), **more}

    async def _send(self, t, data=b"", **more):
        await self.nc.publish(self.msg.reply, data, headers=self._frame(t, **more))

    async def answer(self):
        if not self.msg.reply:
            return
        ping = asyncio.create_task(self._ping())
        try:
            await self._answer()
        except core.HubError as e:
            await self._send("error", str(e).encode(), code="busy" if e.reason == "expired" else e.reason)
        except asyncio.CancelledError:
            if not self.left:  # the worker ends
                await self._send("error", b"the machine is stopping", code="stopping")
                raise
        except Exception as e:
            print(f"{self.slot.name}: a call failed: {type(e).__name__}", flush=True)
            await self._send("error", b"the machine could not answer", code="model_failed")
        finally:
            ping.cancel()

    async def _answer(self):
        said, slot = self.said, self.slot
        if self.worker.draining or slot.gone:
            raise core.HubError("stopping", "the machine is stopping")
        kind = slot.adapter.actions[0]
        if said.get("v") != "1" or said.get("install") != slot.install or said.get("path") != PATHS[kind]:
            raise core.HubError("bad_request", f"this model answers {PATHS[kind]}")
        data = self.msg.data
        if key := said.get("obj"):
            data = await files.get(self.nc, key)
            await files.delete(self.nc, key)
        # ponytail: a call that waits keeps its body in memory, 32 MB at most and 10 calls a program
        self.body = await asyncio.to_thread(_read, kind, data)
        if self.left:
            return
        # `action` is what the worker hands to the adapter's run() when it is this call's turn
        self.turn = asyncio.create_task(slot.line.direct({"action": self}, said.get("caller") or "unknown", WAIT))
        out = await self.turn
        if not out["ok"] and not self.left:
            raise core.HubError(self.why, "the model could not be loaded: see the log of its machine"
                                if self.why == "load_failed" else "the model stopped during the answer")

    async def _ping(self):
        silent = 0
        while silent < 2:
            await asyncio.sleep(PING)
            try:
                asked = self.nc.request(self.msg.reply, timeout=5, headers=self._frame("ping"))
                if (await asked).data == b"stop":
                    break
                silent = 0
            except NoRespondersError:  # the router is gone, or done with this call
                break
            except (NatsError, OSError):
                silent += 1
        self.left = True
        for task in (self.turn, self.talk):  # not a load that has begun: the next caller finds the model ready
            if task:
                task.cancel()

    async def run(self, served):
        """It is this call's turn: the worker holds its place until this returns."""
        if self.left:
            return
        try:
            async with served.use():
                if self.left:
                    return
                self.talk = asyncio.create_task(self._talk(served))
                try:
                    await self.talk
                except asyncio.CancelledError:
                    if not self.left:
                        raise
                except Exception:
                    await served.unload()  # hung or dead: the next call starts a new one
                    raise
        except LoadFailed as e:
            self.why = "load_failed"
            print(f"{self.slot.name}: {e}", flush=True)
            raise

    async def _talk(self, served):
        clock = asyncio.get_running_loop().time
        async with asyncio.timeout(served.JOB_TIMEOUT) as limit:  # of silence
            reader, writer = await asyncio.open_connection("127.0.0.1", served.port)
            try:
                writer.write((f"POST {self.said['path']} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
                              f"Authorization: Bearer {served.key}\r\nContent-Type: application/json\r\n"
                              f"Content-Length: {len(self.body)}\r\n\r\n").encode() + self.body)
                await writer.drain()
                status = int((await reader.readline()).split()[1])
                headers = http.client.parse_headers(io.BytesIO(await reader.readuntil(b"\r\n\r\n")))
                ctype = headers.get_content_type()
                # 401: to a client it would mean that its own key is wrong
                if status == 401 or ctype not in ("application/json", "text/event-stream"):
                    raise RuntimeError("not an answer of llama-server")
                await self._send("start", status=str(status), ctype=ctype, machine=self.worker.id or "")
                async for piece in _pieces(reader, headers):
                    limit.reschedule(clock() + served.JOB_TIMEOUT)
                    for at in range(0, len(piece), PIECE):
                        await self._send("data", piece[at:at + PIECE])
                await self._send("end")
            finally:
                writer.transport.abort()  # llama-server stops when its client is gone


async def _pieces(reader, headers):
    """The body of an HTTP answer, as it comes. IncompleteReadError when it ends too early."""
    if headers.get("Transfer-Encoding", "").lower() == "chunked":
        while size := int((await reader.readline()).split(b";")[0], 16):
            yield (await reader.readexactly(size + 2))[:-2]
        return
    left = int(headers["Content-Length"])
    while left:
        if not (piece := await reader.read(min(left, PIECE))):
            raise asyncio.IncompleteReadError(b"", left)
        left -= len(piece)
        yield piece


# ---- the router ----
class Answer:
    """What comes back for one request. ask() and close() run on the event loop of the connection to the hub; the
    thread that serves the client iterates over it: (frame's t, its headers, data), up to and without `end`.
    HubError when the answer failed; the iteration just ends when the client is gone."""

    def __init__(self, client):
        """client: its socket."""
        self.client, self.frames, self.sub, self.obj = client, queue.SimpleQueue(), None, None
        self.seq = self.got = self.passed = 0  # bytes that came, bytes the client has
        self.over = False  # nothing more is wanted

    async def ask(self, nc, install, path, body, caller):
        inbox, headers = nc.new_inbox(), {"v": "1", "path": path, "install": install, "caller": caller}
        self.sub = await nc.subscribe(inbox, cb=self._on_frame)
        if len(body) > INLINE:
            self.obj = headers["obj"] = secrets.token_hex(12) + ".json"
            await (await files._os(nc)).put(self.obj, body)
            body = b""
        await nc.publish(f"ai.http.{install}", body, reply=inbox, headers=headers)

    async def close(self, nc):
        """Also tells the worker, at its next ping, that nobody listens."""
        self.over = True
        if self.sub:
            await self.sub.unsubscribe()
        if self.obj:  # the worker has deleted it, if there was one
            await files.delete(nc, self.obj)

    def _gone(self):
        try:
            return bool(select.select([self.client], [], [], 0)[0]) and not self.client.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):  # broken, or closed here
            return True

    def _stop(self, *last):
        self.over = True
        self.frames.put(last or None)

    async def _on_frame(self, msg):
        """Never waits for the client: a ping is answered while data is still on its way to a slow one."""
        said = msg.headers or {}
        t = said.get("t")
        if not self.over:
            self.seq += 1
            self.got += len(msg.data)
            if said.get("Status") == "503":
                self._stop("error", {"code": "model_offline"}, b"no machine with this model is running now")
            elif said.get("seq") != str(self.seq):
                self._stop("error", {"code": "machine_lost"}, b"a part of the answer was lost")
            elif t == "ping" and self._gone():
                self._stop()
            elif self.got - self.passed > BEHIND:
                self._stop()
                with contextlib.suppress(OSError):  # its thread may be stuck in a write
                    self.client.shutdown(socket.SHUT_RDWR)
            else:
                self.frames.put((t, said, msg.data))
        if t == "ping":
            await msg.respond(b"stop" if self.over else b"go")

    def __iter__(self):
        while True:
            try:
                frame = self.frames.get(timeout=SILENT)
            except queue.Empty:
                raise core.HubError("machine_lost", "the machine with this model stopped answering") from None
            if not frame or frame[0] == "end":
                return
            t, said, data = frame
            if t == "error":
                raise core.HubError(said.get("code"), data.decode("utf-8", "replace")[:500])
            if t != "ping":
                yield frame
                self.passed += len(data)
