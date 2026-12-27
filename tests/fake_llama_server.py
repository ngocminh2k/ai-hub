"""Stand-in for llama-server: the ready line on stderr, chat and embeddings on 127.0.0.1. No model, no GPU.
The --model file says how loading goes: "hang" is never ready, "exit" prints what a failed load prints and dies,
"broken" dies too. After "ok" or "broken" and a line end: text that is printed as it is, like that of a real model file.
The first message (or "input") is the command: "hang" never answers, "exit" dies, "flood" writes 4 MB to stderr
first, "think" is silent until the client leaves, "refuse" is a 400 with the text after it, anything else is echoed
back with the process id.
With "stream" the words of the message come one by one: "long" never stops, "die" exits after three words, "big" is
40 MB. The file "left" gets a line for every client that left before the end."""
import http.server, json, os, select, socketserver, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))


def say(line):
    print(line, file=sys.stderr, flush=True)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != "Bearer " + os.environ["LLAMA_API_KEY"]:
            return self.answer(401, {"error": {"message": "Invalid API Key"}})
        cmd = body["messages"][0]["content"] if "messages" in body else body["input"]
        if isinstance(cmd, list) and isinstance(cmd[0], dict):  # parts: do not send a picture back
            cmd = " ".join(p.get("text") or f"image:{len(p['image_url']['url'])}" for p in cmd)
        if cmd == "hang":
            time.sleep(60)
        while cmd == "think":
            if select.select([self.connection], [], [], 0.02)[0]:
                return self.left()
        if cmd == "exit":
            os._exit(1)
        if cmd.startswith("refuse"):
            return self.answer(400, {"error": {"message": "request exceeds the context size" + cmd[6:]}})
        if cmd == "flood":
            for _ in range(4096):
                say("x" * 1023)
        if body.get("stream"):
            return self.stream(cmd)
        echo = json.dumps({"echo": cmd, "pid": os.getpid()})
        self.answer(200, {"choices": [{"message": {"content": echo}}], "path": self.path, "stream": body.get("stream")})

    def left(self):
        with open(os.path.join(HERE, "left"), "a") as f:
            f.write("left\n")

    def stream(self, cmd):
        self.protocol_version = "HTTP/1.1"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.close_connection = True

        def words():
            if cmd == "big":
                yield from ["x" * 65536] * 640
            elif cmd in ("long", "die"):
                n = 0
                while cmd == "long" or n < 3:
                    yield f"word{n}"
                    n += 1
                    time.sleep(0.02)
                os._exit(1)
            else:
                yield from cmd.split()
        try:
            for word in words():
                self.event(json.dumps({"choices": [{"delta": {"content": word}}]}))
            self.event("[DONE]")
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.left()

    def event(self, text):
        data = f"data: {text}\n\n".encode()
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))

    def answer(self, status, data):
        data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Server(http.server.HTTPServer):
    allow_reuse_address = False  # on Windows it would share a port that is taken

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # HTTPServer's also looks up a name: tens of seconds on some Macs
        self.server_name, self.server_port = self.server_address[:2]


with open(os.path.join(HERE, "pids"), "a") as f:
    f.write(f"{os.getpid()}\n")
with open(os.path.join(HERE, "seen.json"), "w") as f:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, f)
port = int(sys.argv[sys.argv.index("--port") + 1])
try:
    server = Server(("127.0.0.1", port), Handler)  # like the real one: before it reads the model
except OSError:
    say(f"E srv start: couldn't bind HTTP server socket, hostname: 127.0.0.1, port: {port}")
    sys.exit(1)
with open(sys.argv[sys.argv.index("--model") + 1], "rb") as f:
    how, _, text = f.read().partition(b"\n")
how = how.decode("utf-8", "replace")
if how in ("ok", "broken"):
    sys.stderr.buffer.write(text + b"\n")
    sys.stderr.flush()
if how == "broken":
    sys.exit(1)
if how == "hang":
    time.sleep(60)
if how == "slow":
    time.sleep(3)
if how == "exit":
    for n in range(30):
        say(f"line {n}")
    say(r"E srv load_model: loading model 'C:\Users\alice\AI Hub\models\m.gguf'")
    say("E srv load_model: failed to open '/Users/alice/Library/Application Support/AI Hub/models/m.gguf'")
    say("E api key " + os.environ["LLAMA_API_KEY"])
    sys.exit(1)
say(f"0.00.427.084 I srv  server_on_li: listening on http://127.0.0.1:{server.server_port}")
server.serve_forever()
