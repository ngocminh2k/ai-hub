"""Stand-in for llama-server: the ready line on stderr, chat and embeddings on 127.0.0.1. No model, no GPU.
The --model file says how loading goes: "hang" is never ready, "exit" prints what a failed load prints and dies.
The first message (or "input") is the command: "hang" never answers, "exit" dies, "flood" writes 4 MB to stderr
first, anything else is echoed back with the process id."""
import http.server, json, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))


def say(line):
    print(line, file=sys.stderr, flush=True)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != "Bearer " + os.environ["LLAMA_API_KEY"]:
            return self.answer(401, {"error": {"message": "Invalid API Key"}})
        cmd = body["messages"][0]["content"] if "messages" in body else body["input"]
        if cmd == "hang":
            time.sleep(60)
        if cmd == "exit":
            os._exit(1)
        if cmd == "refuse":
            return self.answer(400, {"error": {"message": "request exceeds the context size"}})
        if cmd == "flood":
            for _ in range(4096):
                say("x" * 1023)
        echo = json.dumps({"echo": cmd, "pid": os.getpid()})
        self.answer(200, {"choices": [{"message": {"content": echo}}], "path": self.path, "stream": body.get("stream")})

    def answer(self, status, data):
        data = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


with open(os.path.join(HERE, "pids"), "a") as f:
    f.write(f"{os.getpid()}\n")
with open(os.path.join(HERE, "seen.json"), "w") as f:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, f)
with open(sys.argv[sys.argv.index("--model") + 1]) as f:
    how = f.read()
if how == "hang":
    time.sleep(60)
if how == "exit":
    for n in range(30):
        say(f"line {n}")
    say(r"E srv load_model: loading model 'C:\Users\alice\AI Hub\models\m.gguf'")
    say("E srv load_model: failed to open '/Users/alice/Library/Application Support/AI Hub/models/m.gguf'")
    say("E api key " + os.environ["LLAMA_API_KEY"])
    sys.exit(1)
server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
say(f"0.00.427.084 I srv  server_on_li: listening on http://127.0.0.1:{server.server_port}")
server.serve_forever()
