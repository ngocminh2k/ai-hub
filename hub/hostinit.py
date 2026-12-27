"""What the desktop app asks of this machine (`python -m hub app <verb>`): make a new hub (init), take over one set
up by hand (adopt), pair, and change worker.json. The two hub verbs are separate on purpose: host-setup may edit
nats.conf and replace the certificate, which unpairs every machine. adopt never writes a file that exists."""
import asyncio, errno, json, os, re, secrets, shutil, ssl, subprocess, tempfile, uuid
from pathlib import Path
from urllib.parse import urlsplit

from . import core, identity, pairing, tools

STAGE = "init.tmp"  # a new hub is written here first
PARTS = ("token.txt", "hub-cert.pem", "hub-key.pem", "tls.conf", "router-key.txt", "host.json", "hub.json",
         "nats.conf")  # moved into place in this order: nats.conf last, it is what says "there is a hub here"
TAKEOVER = "promote.tmp"  # the same for a hub taken over from another machine (handover.promote)
TAKEOVER_PARTS = ("token.txt", "hub-cert.pem", "hub-key.pem", "tls.conf", "router-key.txt", "seen-sources.json",
                  "hf-token.txt", "models.json", "nats.conf", "host.json", "hub.json")  # host.json switches the role
OLD_TASK = re.compile(r"(run-gateway|run-registry|run-worker)\.ps1|nats-server", re.I)
# one row per action of every scheduled task; no double quotes, so it passes through a command line unchanged
TASKS_SCRIPT = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$rows = @(Get-ScheduledTask | ForEach-Object { $t = $_; $t.Actions | ForEach-Object {
  New-Object psobject -Property @{ name = [string]$t.TaskName; path = [string]$t.TaskPath; state = [string]$t.State
    run = [string]$_.Execute + ' ' + [string]$_.Arguments } } })
ConvertTo-Json -Compress -InputObject $rows
"""
OLD_TASKS = "old-tasks.json"  # what take_over changed, for the way back
# Both print the names of the tasks that Windows did not let us change. AI_HUB_OLD_TASKS: the path of OLD_TASKS.
# Stopping a task ends only its own process, so what that started is ended too: found as its descendants, never by name.
OFF_SCRIPT = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$bad = @(); $mine = @(); $all = @(Get-CimInstance Win32_Process)
foreach ($t in (Get-Content -LiteralPath $env:AI_HUB_OLD_TASKS -Raw -Encoding UTF8 | ConvertFrom-Json).tasks) {
  if ($t.state -eq 'Disabled') { continue }
  try {
    $found = @()
    foreach ($a in (Get-ScheduledTask -TaskName $t.name -TaskPath $t.path).Actions) {
      $exe = [Environment]::ExpandEnvironmentVariables(([string]$a.Execute).Trim([char]34)); $leaf = Split-Path $exe -Leaf
      $found += @($all | Where-Object { if ($a.Arguments) { $_.Name -like ($leaf + '*') -and $_.CommandLine -and
        $_.CommandLine.Contains($a.Arguments) } else { $_.ExecutablePath -eq $exe } }) }
    [void](Disable-ScheduledTask -TaskName $t.name -TaskPath $t.path -ErrorAction Stop)
    Stop-ScheduledTask -TaskName $t.name -TaskPath $t.path -ErrorAction Stop
    $mine += $found
  } catch { $bad += [string]$t.name }
}
for ($i = 0; $i -lt $mine.Count; $i++) {
  $p = $mine[$i]
  $mine += @($all | Where-Object { $_.ParentProcessId -eq $p.ProcessId -and $_.CreationDate -ge $p.CreationDate -and
    $mine.ProcessId -notcontains $_.ProcessId }) }
foreach ($p in $mine) {
  $now = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p.ProcessId)
  if ($now -and $now.CreationDate -eq $p.CreationDate) {
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue } }
ConvertTo-Json -Compress -InputObject @($bad)
"""
ON_SCRIPT = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$bad = @()
foreach ($t in (Get-Content -LiteralPath $env:AI_HUB_OLD_TASKS -Raw -Encoding UTF8 | ConvertFrom-Json).tasks) {
  if ($t.state -eq 'Disabled') { continue }
  try {
    $now = (Get-ScheduledTask -TaskName $t.name -TaskPath $t.path).State
    if ($now -eq 'Disabled') { [void](Enable-ScheduledTask -TaskName $t.name -TaskPath $t.path -ErrorAction Stop) }
    if ($t.state -eq 'Running' -and $now -ne 'Running') {
      Start-ScheduledTask -TaskName $t.name -TaskPath $t.path -ErrorAction Stop }
  } catch { $bad += [string]$t.name }
}
ConvertTo-Json -Compress -InputObject @($bad)
"""
TASKS_CMD, OFF_CMD, ON_CMD = ([["powershell", "-NoProfile", "-NonInteractive", "-Command", script] for script in
                               (TASKS_SCRIPT, OFF_SCRIPT, ON_SCRIPT)] if os.name == "nt" else [None] * 3)


def nats_server():
    """The pinned nats-server."""
    windows = os.name == "nt"
    try:
        folder = tools.ensure("nats-server", "windows" if windows else "macos")
    except tools.ToolError as e:
        raise core.HubError("disk_full" if e.reason == "disk_full" else "no_nats_server", f"cannot get {e}")
    return folder / ("nats-server.exe" if windows else "nats-server")


def _nats_check(conf):
    """`nats-server -t` -> None when it accepts the config, else what it says."""
    r = subprocess.run([str(nats_server()), "-t", "-c", str(conf)], capture_output=True, timeout=30,
                       creationflags=pairing.NO_WINDOW)
    return None if r.returncode == 0 else (r.stderr + r.stdout).decode("utf-8", "replace").strip()[-2000:]


def _write(path, text):
    pairing._write(path, text.encode())


def _json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None


def _host_record():
    """host.json of a new hub: this machine, not replaced yet."""
    host_id = identity.load_worker()["machine_id"]
    return json.dumps({"v": 1, "epoch": 1, "host_id": host_id, "retired": False})


def _models_dir(value):
    """The folder for models, made now -> the path as it was given."""
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise core.HubError("not_writable", "models_dir must be the full path of a folder")
    try:
        Path(value).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=value):
            pass
    except (OSError, ValueError) as e:
        raise core.HubError("not_writable", f"cannot write in {value}: {e}")
    return value


def _unfinished(directory):
    """An init that was cut short: its staging folder is there, nats.conf is not, and nothing has paired since."""
    if not (directory / STAGE).is_dir() or (directory / "nats.conf").exists():
        return False
    try:
        saved = _json(directory / "hub.json")
        return saved is None or urlsplit(saved["url"]).hostname == "127.0.0.1"
    except (ValueError, KeyError, TypeError):
        return False


def status():
    directory = core.hub_dir()
    host, worker = _json(directory / "host.json"), _json(directory / "worker.json") or {}
    role, adoptable = None, False
    if not _unfinished(directory):
        if (directory / "nats.conf").is_file():
            if host is None:
                adoptable = True
            else:
                role = "worker" if host.get("retired") else "host"
        elif (directory / "hub.json").is_file() and (directory / "hub-cert.pem").is_file():
            role = "worker"
    held = _handover().held() if role == "worker" else None
    return {"role": role, "adoptable": adoptable, "models_dir": worker.get("models_dir") or str(directory / "models"),
            "accept_installs": worker.get("accept_installs", True),
            "backup": held and {"saved_at": held.get("saved_at"), "name": held.get("name")}}


# ---- a new hub ----

def stage_hub(name, files, port):
    """Write `files` ({name: text}, with token.txt) and the configuration that goes with them into the staging folder
    `name`; nats-server checks it. When that fails nothing stays."""
    directory = core.hub_dir()
    stage, token = directory / name, files["token.txt"]

    def config(folder):  # nats.conf and tls.conf name files by their full path
        at = folder.resolve().as_posix()
        for conf in ("tls.conf", "nats.conf"):
            (stage / conf).unlink(missing_ok=True)
        _write(stage / "tls.conf", f'tls {{\n  cert_file: "{at}/hub-cert.pem"\n  key_file: "{at}/hub-key.pem"\n}}\n')
        _write(stage / "nats.conf", f'listen: "0.0.0.0:{port}"\n'
                                    f'authorization {{ token: {json.dumps(token, ensure_ascii=False)} }}\n'
                                    f'jetstream {{ store_dir: "{directory.resolve().as_posix()}/jetstream" }}\n'
                                    'include "tls.conf"\n')

    pairing._lock(directory)  # before the private key or a token goes in
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    try:
        for n, text in files.items():
            _write(stage / n, text)
        config(stage)  # first with the files that can be checked now
        if error := _nats_check(stage / "nats.conf"):
            raise core.HubError("config_incompatible", "nats-server -t: " + error.replace(token, "***"))
        config(directory)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def move_in(name, parts):
    """The staged files into place, in the order of `parts`; a <file>.bak staged beside one goes first."""
    directory = core.hub_dir()
    for part in parts:
        for n in (part + ".bak", part):
            if (directory / name / n).exists():
                identity._patient(lambda: os.replace(directory / name / n, directory / n))
    shutil.rmtree(directory / name, ignore_errors=True)


def init(models_dir, port=pairing.NATS_PORT):
    """Make a hub where there is none: everything into a staging folder, checked by nats-server, then moved into
    place. TLS is required from the start."""
    directory = core.hub_dir()
    if (directory / "nats.conf").exists():
        raise core.HubError("already_paired", f"there is a hub here already: {directory / 'nats.conf'}")
    present = [n for n in ("hub.json", "token.txt", "hub-cert.pem", "hub-key.pem") if (directory / n).exists()]
    if present and not _unfinished(directory):
        raise core.HubError("already_paired", f"this machine already belongs to a hub ({', '.join(present)})")
    models_dir = _models_dir(models_dir)
    directory.mkdir(parents=True, exist_ok=True)
    identity.save_worker({"models_dir": models_dir})
    cert, key = pairing._make_cert()
    files = {"token.txt": "t" + secrets.token_hex(32),  # the letter keeps NATS from reading it as a number
             "hub-cert.pem": cert.decode(), "hub-key.pem": key.decode(), "host.json": _host_record(),
             "hub.json": json.dumps({"url": f"tls://127.0.0.1:{port}"})}
    if not (directory / "router-key.txt").exists():
        files["router-key.txt"] = secrets.token_hex(32)
    stage_hub(STAGE, files, port)
    move_in(STAGE, PARTS)


# ---- an old hub ----

def _config(path, depth=0):
    """The text of a NATS config without comments, the files it includes put in place."""
    text = re.sub(r"(?m)(^|\s)(#|//).*$", r"\1", path.read_text(encoding="utf-8-sig", errors="replace"))

    def include(m):
        try:
            return _config(path.parent / m[1].strip("\"'"), depth + 1) if depth < 5 else ""
        except OSError:
            return ""  # nats-server -t names it
    return re.sub(r"(?<![^\s{;,])include\s+(\"[^\"]*\"|'[^']*'|[^\s;,}]+)", include, text)


def _top_level(text):
    """`text` without the inside of its blocks: the port of `cluster { }` is not the port."""
    # ponytail: a brace inside a quoted string miscounts; a tokenizer when a real config has one
    out, depth = [], 0
    for c in text:
        depth -= c == "}"
        if depth <= 0:
            out.append(c)
        depth += c == "{"
    return "".join(out)


def _problems(directory):
    """Why the hub that is here cannot be taken over as it is -> [what is missing or wrong]."""
    have = {n: (directory / n).is_file() for n in ("nats.conf", "hub-cert.pem", "hub-key.pem", "token.txt")}
    problems = [f"{n} is missing" for n, there in have.items() if not there]
    if not have["nats.conf"]:
        return problems
    if have["hub-cert.pem"] and have["hub-key.pem"]:
        try:
            ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(
                directory / "hub-cert.pem", directory / "hub-key.pem", password="")
        except (ssl.SSLError, OSError):
            problems.append("hub-cert.pem and hub-key.pem do not match")
    text = _config(directory / "nats.conf")
    token = (directory / "token.txt").read_text(encoding="utf-8-sig").strip() if have["token.txt"] else ""
    if have["token.txt"] and (not token or token not in text):
        problems.append("the token in token.txt is not in nats.conf")
    top = _top_level(text)
    jetstream = re.search(r"(?<![^\s,;}])jetstream\s*[:=]?\s*([^\s,;]+)", top, re.I)
    if not jetstream or jetstream[1].strip("\"'").lower() not in ("{}", "{", "enabled", "enable", "true", "yes", "on"):
        problems.append("JetStream is not enabled in nats.conf")
    port = str(pairing.NATS_PORT)
    for key, value in re.findall(r"(?<![^\s,;}])(port|listen)\s*[:=]?\s*([^\s,;{}]+)", top, re.I):
        value = value.strip("\"'")
        if key.lower() == "port" or value.isdigit() or re.search(r":[^:\]]+$", value):
            port = value.rsplit(":", 1)[-1]
    if port != str(pairing.NATS_PORT):
        problems.append(f"NATS listens on port {port}, not {pairing.NATS_PORT}")
    if error := _nats_check(directory / "nats.conf"):
        for secret in [token, *re.findall(r"token\s*[:=]?\s*[\"']?([^\s\"'}]+)", text)]:
            error = error.replace(secret, "***") if secret else error
        problems.append("nats-server -t: " + error)
    return problems


def _task_rows():
    """One row per action of the scheduled tasks that run a hub set up by hand."""
    if not TASKS_CMD:
        return []
    try:
        rows = json.loads(core.output(TASKS_CMD, 60).decode("utf-8-sig"))
        rows = [rows] if isinstance(rows, dict) else list(rows)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):  # without them the old hub keeps its ports
        raise core.HubError("config_incompatible", "cannot read the scheduled tasks of this machine")
    return [row for row in rows if OLD_TASK.search(str(row.get("run")))]


def old_tasks():
    """-> (names of the scheduled tasks that run a hub set up by hand, the adapters its workers were started with,
    None for auto, their machine name or None)."""
    names, adapters, machine = [], [], None
    for row in _task_rows():
        run = str(row.get("run"))
        folder = row.get("path") or "\\"
        name = row["name"] if folder == "\\" else folder + row["name"]
        if name not in names:
            names.append(name)
        if "run-worker.ps1" not in run.lower() or row.get("state") == "Disabled":  # switched off serves nothing
            continue
        if listed := re.search(r"-Adapters[\s:]+[\"']?(\w+(?:[\"']?\s*,\s*[\"']?\w+)*)", run, re.I):
            adapters += [a for a in re.findall(r"\w+", listed[1]) if a not in adapters]
        if named := re.search(r"-Machine[\s:]+(\"[^\"]+\"|'[^']+'|[^\s\"']+)", run, re.I):
            machine = named[1].strip("\"'")
    return names, None if "auto" in adapters else adapters or None, machine


def adopt(models_dir):
    """Take over the hub that is here. No existing file is written; only missing ones are made. -> the names of the
    old scheduled tasks, which the app switches off after asking."""
    directory = core.hub_dir()
    if problems := _problems(directory):
        raise core.HubError("config_incompatible", "; ".join(problems))
    tasks, adapters, machine = old_tasks()
    missing = [n for n in ("router-key.txt", "worker.json", "host.json") if not (directory / n).exists()]
    if "worker.json" in missing:
        models_dir = _models_dir(models_dir)
    if missing:
        pairing._lock(directory)
    if "router-key.txt" in missing:
        _write(directory / "router-key.txt", secrets.token_hex(32))
    if "worker.json" in missing:
        name = {"name": machine} if identity.valid_name(machine) else {}
        identity.save_worker({"models_dir": models_dir, "adapters": adapters, **name})
    if "host.json" in missing:
        _write(directory / "host.json", _host_record())
    return tasks


# ---- pairing and worker.json ----

def pair(code, models_dir, host=None, port=pairing.PAIR_PORT, replace=False):
    """-> the name of the hub joined."""
    directory = core.hub_dir()
    retired = (_json(directory / "host.json") or {}).get("retired")
    if (directory / "nats.conf").exists() and (directory / "hub-key.pem").exists() and not retired:
        raise core.HubError("already_paired", "this machine is itself a hub: pairing would replace its certificate")
    if not isinstance(code, str) or not (host is None or isinstance(host, str) and core.HOST.fullmatch(host)):
        raise core.HubError("bad_request", "code must be text, host a name or an IPv4 address")
    models_dir = _models_dir(models_dir)  # before the code is used up
    hub = pairing.join(code, host, int(port), lambda: replace is True)["hub"]
    identity.save_worker({"models_dir": models_dir})
    return hub


async def _find_hub():
    hub = core.hub_record()

    async def shown(ip):
        nc, alive = await core.open_at(ip)
        if nc:
            await nc.close()
        return ip if alive else None
    # the name only when no address is left: looking it up can take seconds
    for names in ([hub.get("ip"), *core._hosts(hub.get("addrs"))], [urlsplit(hub["url"]).hostname]):
        ips = await asyncio.gather(*(asyncio.to_thread(core._lookup, n) for n in core._hosts(names)))
        for done in asyncio.as_completed([shown(ip) for ip in dict.fromkeys(ips) if ip]):
            if ip := await done:
                return ip
    raise core.HubError("not_found", "no saved address shows the certificate of this machine's hub")


def change(data):
    """The fields of worker.json a person may change; new_id: this is another machine than the one it was copied from."""
    changes = {}
    if "name" in data:
        if not identity.valid_name(data["name"]):
            raise core.HubError("bad_name", "a name has 1 to 40 characters and no control characters")
        changes["name"] = data["name"]
    if "accept_installs" in data:
        if not isinstance(data["accept_installs"], bool):
            raise core.HubError("bad_request", "accept_installs must be true or false")
        changes["accept_installs"] = data["accept_installs"]
    if data.get("new_id") is True:
        changes["machine_id"] = uuid.uuid4().hex
    if "models_dir" in data:
        changes["models_dir"] = _models_dir(data["models_dir"])
    try:
        identity.save_worker(changes)
    except PermissionError as e:
        raise core.HubError("not_writable", f"cannot write worker.json: {e}")


def _switch(command):
    """Runs OFF_CMD or ON_CMD -> the names of the tasks that could not be changed."""
    os.environ["AI_HUB_OLD_TASKS"] = str(core.hub_dir() / OLD_TASKS)
    try:
        return [str(name) for name in json.loads(core.output(command, 60).decode("utf-8-sig"))]
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return ["?"]


def check_old():
    """Whether take_over can work, as far as looking tells. Changes nothing, so it comes before any question."""
    if problems := _problems(core.hub_dir()):
        raise core.HubError("config_incompatible", "; ".join(problems))
    _task_rows()


def take_over(models_dir):
    """adopt, and switch the old tasks off -> their names. What was there is written down first: until `keep`, give_back
    can undo all of it, also after a crash."""
    directory = core.hub_dir()
    give_back()  # what an earlier try left
    if problems := _problems(directory):
        raise core.HubError("config_incompatible", "; ".join(problems))
    tasks = {(row.get("path") or "\\", row["name"]): row.get("state") for row in _task_rows()}
    made = [n for n in ("router-key.txt", "worker.json", "host.json") if not (directory / n).exists()]
    _write(directory / OLD_TASKS, json.dumps({"v": 1, "pending": True, "made": made, "tasks": [
        {"path": path, "name": name, "state": state} for (path, name), state in tasks.items()]}))
    try:
        names = adopt(models_dir)
    except BaseException:
        give_back()
        raise
    if tasks and (bad := _switch(OFF_CMD)):
        give_back()
        raise core.HubError("tasks_denied", "Windows did not let this account switch off: " + ", ".join(bad))
    return names


def give_back():
    """Undo a take_over that was not kept: the files it made go, and the tasks are again as they were."""
    record = core.hub_dir() / OLD_TASKS
    old = _json(record) or {}
    if not old.get("pending"):
        return
    for name in old["made"]:  # first: the old gateway reads router-key.txt when it starts
        (record.parent / name).unlink(missing_ok=True)
    if old["tasks"] and (bad := _switch(ON_CMD)):
        raise core.HubError("tasks_denied", "Windows did not let this account switch on again: " + ", ".join(bad))
    record.unlink()


def keep():
    """The hub runs without the old tasks. The record stays, for whoever wants them back."""
    record = core.hub_dir() / OLD_TASKS
    old = _json(record)
    if old and old["pending"]:
        _write(record, json.dumps({**old, "pending": False}))


# ---- the command ----

def _handover():
    from . import handover  # it imports this module
    return handover


VERBS = {
    "status": lambda d: status(),
    "discover": lambda d: {"hubs": core.discover()},
    "init": lambda d: init(d.get("models_dir"), int(d.get("port", pairing.NATS_PORT))) or {},
    "adopt": lambda d: {"tasks": adopt(d.get("models_dir"))},
    "check-old": lambda d: check_old() or {},
    "take-over": lambda d: {"tasks": take_over(d.get("models_dir"))},
    "give-back": lambda d: give_back() or {},
    "keep": lambda d: keep() or {},
    "pair": lambda d: {"hub": pair(d.get("code"), d.get("models_dir"), d.get("host"),
                                   d.get("port", pairing.PAIR_PORT), d.get("replace", False))},
    # where the app may send the API key: /v1/hub can be copied, the certificate cannot
    "find-hub": lambda d: {"address": asyncio.run(_find_hub())},
    "promote": lambda d: {"epoch": _handover().promote()},
    "check-host": lambda d: _handover().check_host() or {"role": status()["role"]},
    "set": lambda d: change(d) or {},
}


def app(verb, line):
    """One verb with its JSON line -> {"ok": true, ...} or {"ok": false, "reason", "message"}."""
    try:
        try:
            data = json.loads(line.decode("utf-8-sig"))
            run = VERBS[verb]
            assert isinstance(data, dict)
        except (ValueError, KeyError, AssertionError):
            raise core.HubError("bad_request", f"give one of {', '.join(VERBS)} and one line with a JSON object")
        return {"ok": True, **run(data)}
    except core.HubError as e:
        return {"ok": False, "reason": e.reason, "message": str(e)}
    except OSError as e:
        return {"ok": False, "reason": "disk_full" if e.errno == errno.ENOSPC else "error", "message": str(e)}
    except Exception as e:  # its text could hold anything that was read: only the type goes out
        return {"ok": False, "reason": "error", "message": type(e).__name__}
