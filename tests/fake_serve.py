"""Stand-in for a model's serve.py: one JSON line in, one JSON line out. No model, no GPU.
The request's audio_path is the command: "hang" never answers, "exit" dies, anything else is echoed back.
FAKE_SERVE_READY=1 prints the ready line first; FAKE_SERVE_LOAD=hang never gets that far.
FAKE_SERVE_DEVICE is reported in the ready line, or in each answer when there is no ready line."""
import json, os, sys, time

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pids"), "a") as f:
    f.write(f"{os.getpid()}\n")  # the real interpreter: a venv python.exe is only a launcher

if os.environ.get("FAKE_SERVE_LOAD") == "hang":
    time.sleep(60)
device = {"device": d} if (d := os.environ.get("FAKE_SERVE_DEVICE")) else {}
if os.environ.get("FAKE_SERVE_READY") == "1":
    print(json.dumps({"ready": True, **device}), flush=True)
    device = {}

for line in sys.stdin:
    cmd = json.loads(line).get("audio_path")
    if cmd == "hang":
        time.sleep(60)
    if cmd == "exit":
        os._exit(1)
    echo = {"echo": cmd, "pid": os.getpid()}
    print(json.dumps({"ok": True, "scores": echo, "emotion": echo, "text": json.dumps(echo), "seconds": 0, **device}), flush=True)
