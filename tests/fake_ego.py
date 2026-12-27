"""Stands in for ego-browser: reads the script on stdin and does what the files next to it say. Never opens anything.
profiles.json: what it lists. plan.json: the reports of the next generations, [] = success. hold: exists = wait.
calls.jsonl gets one line per round: the constants of the script and the reference files it could read."""
import json, re, sys, time
from pathlib import Path

HERE = Path(sys.argv[1])
script = sys.stdin.buffer.read().decode("utf-8").replace("\r\n", "\n")
said = {m[1]: json.loads(m[2]) for m in re.finditer(r"^const ([A-Z]+) = (.*);$", script, re.M)}
what = "list" if set(said) == {"OUT"} else "clean" if set(said) == {"SPACE"} else "make" if "TEXT" in said else "check"
said["what"], said["files"] = what, [Path(f).read_bytes().decode("latin-1") for f in said.get("FILES", [])]
said["clicks"] = script.count("Start generation\"], button")
with open(HERE / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(said) + "\n")
if what == "list":
    Path(said["OUT"]).write_bytes((HERE / "profiles.json").read_bytes())
if what in ("make", "check"):
    while (HERE / "hold").exists():
        time.sleep(0.02)
    plan = json.loads((HERE / "plan.json").read_text(encoding="utf-8"))
    report = plan.pop(0) if plan else {}
    (HERE / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    if report == "crash":
        sys.exit("ego-browser: C:/secret/path")
    if "error" not in report and what == "make":
        video, own = said["KIND"] == "video", HERE / "result.png"
        picture = own.read_bytes() if own.exists() else b"\x89PNG\r\n\x1a\nresult"
        film = b"\0\0\0\x18ftypisom" + bytes(range(256))
        Path(said["OUT"]).write_bytes(film if video else picture)
        report = {"mime": "video/mp4" if video else "image/png", **report}
    Path(said["OUT"] + ".json").write_text(json.dumps(report or {"ok": True}), encoding="utf-8")
