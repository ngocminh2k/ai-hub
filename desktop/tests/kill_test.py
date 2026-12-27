"""Kill only the app, at any moment: within 5 seconds nothing it started is left. The app is the real one, with its
window; what it starts is in a processes.json made here.

    cargo build --locked            (in desktop/src-tauri)
    python desktop/tests/kill_test.py [--exe PATH] [--seed N] [--random N]     (more rounds: a longer soak)

The rounds are shared out to 4 copies of this script that run at the same time.
Windows: each copy runs on a hidden desktop and in a job of its own, so every process the app creates, orphaned or
not, stays listed there. Elsewhere: processes are found by the round's temp folder on their command line.
"""
import argparse
import ctypes
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import shell

WINDOWS = os.name == "nt"
ME = str(Path(__file__).resolve())
PYTHON = getattr(sys, "_base_executable", sys.executable)  # not the venv launcher, which is two processes
LIMIT = 5.0
CHURN = 30
PARTS = 4


def sleeper(folder, name, grandchild=""):
    Path(folder, name + ".pid").write_text(str(os.getpid()))
    if grandchild:
        subprocess.Popen([PYTHON, ME, "--sleeper", folder, "grandchild"])
    time.sleep(600)


if WINDOWS:
    from ctypes import wintypes as W

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32 = ctypes.WinDLL("user32")
    for name, res, args in [
        ("CreateJobObjectW", W.HANDLE, [ctypes.c_void_p, W.LPCWSTR]),
        ("SetInformationJobObject", W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]),
        ("QueryInformationJobObject", W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p]),
        ("AssignProcessToJobObject", W.BOOL, [W.HANDLE, W.HANDLE]),
        ("GetCurrentProcess", W.HANDLE, []),
        ("OpenProcess", W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]),
        ("WaitForSingleObject", W.DWORD, [W.HANDLE, W.DWORD]),
        ("TerminateProcess", W.BOOL, [W.HANDLE, W.UINT]),
        ("QueryFullProcessImageNameW", W.BOOL, [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.c_void_p]),
        ("CloseHandle", W.BOOL, [W.HANDLE]),
    ]:
        getattr(k32, name).restype, getattr(k32, name).argtypes = res, args

    class PidList(ctypes.Structure):
        _fields_ = [("assigned", W.DWORD), ("listed", W.DWORD), ("pids", ctypes.c_size_t * 1024)]

    def enter_job():
        job = k32.CreateJobObjectW(None, None)
        limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, x64
        ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000  # KILL_ON_JOB_CLOSE: a dying test leaves nothing
        assert k32.SetInformationJobObject(job, 9, limits, len(limits)), ctypes.get_last_error()
        assert k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()), ctypes.get_last_error()
        return job

    def members(job, folder):
        info = PidList()
        assert k32.QueryInformationJobObject(job, 3, ctypes.byref(info), ctypes.sizeof(info), None)
        found = set()
        for pid in info.pids[:info.listed]:
            handle = k32.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
            if handle:
                if k32.WaitForSingleObject(handle, 0) != 0:  # still running
                    found.add(pid)
                k32.CloseHandle(handle)
        return found - {os.getpid()}

    def image(pid):
        handle = k32.OpenProcess(0x1000, False, pid)
        if not handle:
            return "?"
        buffer, size = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
        k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        k32.CloseHandle(handle)
        return Path(buffer.value).name

    def destroy(pid):
        handle = k32.OpenProcess(0x0001, False, pid)
        if handle:
            k32.TerminateProcess(handle, 1)
            k32.CloseHandle(handle)

    def visible_windows(pids):
        found = []

        @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
        def each(window, _):
            pid = W.DWORD()
            u32.GetWindowThreadProcessId(window, ctypes.byref(pid))
            # Not the toolkit's own event window: "visible", but layered and click-through (GWL_EXSTYLE).
            hollow = u32.GetWindowLongW(window, -20) & 0x80020 == 0x80020
            if pid.value in pids and u32.IsWindowVisible(window) and not hollow:
                found.append(pid.value)
            return True

        u32.EnumWindows(each, 0)
        return found

    def kill_app(app, use_taskkill):
        if use_taskkill:  # that process only: no /T
            subprocess.run(["taskkill", "/F", "/PID", str(app.pid)], check=True, capture_output=True)
        else:
            app.kill()  # TerminateProcess, the same without taskkill's start-up delay

    def no_web_view(r):
        """Why there is none, as far as it can be seen from outside; then fails."""
        def said(*command):
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace")
            return (done.stdout + done.stderr).strip()
        r.watchdog.cancel()
        print(f"no web view after {time.monotonic() - r.started:.0f}s; the app's exit code: {r.app.poll()}")
        print("running:", sorted(image(pid) for pid in r.alive()))
        key = r"\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"  # the WebView2 runtime's
        for root in (r"HKLM\SOFTWARE\WOW6432Node", r"HKCU\Software"):
            print("WebView2 in", root, "->", said("reg", "query", root + key, "/v", "pv"))
        print("who has its client loaded:", said("tasklist", "/M", "EmbeddedBrowserWebView.dll"))
        print("the app's libraries:", said("tasklist", "/M", "/FI", f"PID eq {r.app.pid}"))
        while not (came := any(image(pid) == "msedgewebview2.exe" for pid in r.alive())):
            if time.monotonic() - r.started > 90 or r.app.poll() is not None:
                break
            time.sleep(0.2)
        print(f"{'it came' if came else 'still none'} after {time.monotonic() - r.started:.0f}s")
        r.app.kill()
        print("the app said:", *r.lines, r.app.stdout.read().decode(errors="replace"), sep="\n  ")
        for log in Path(r.folder, "logs").glob("app*"):
            print(log.name, log.read_text(encoding="utf-8", errors="replace"), sep="\n", flush=True)
        raise AssertionError("no web view within 20 s")

    LIGHT = [os.path.join(os.environ["SystemRoot"], "System32", "PING.EXE"), "-n", "600", "127.0.0.1"]
else:
    def enter_job():
        return None

    def members(job, folder):
        ps = subprocess.run(["ps", "-Aww", "-o", "pid=,command="], capture_output=True, check=True)
        mark = os.path.basename(folder).encode()  # the ASCII part: ps may mangle the accents above it
        return {int(line.split()[0]) for line in ps.stdout.splitlines() if mark in line} - {os.getpid()}

    def image(pid):
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
        return out.strip()[:80] or "?"

    def destroy(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def visible_windows(pids):
        return []

    def kill_app(app, use_taskkill):
        app.kill()


class Round:
    """One app: start, kill it, count what is left."""

    def __init__(self, exe, job, base, kind):
        self.job, self.kind = job, kind
        self.folder = tempfile.mkdtemp(prefix="r ", dir=base)
        if kind == "churn":
            tree = [LIGHT if WINDOWS else [PYTHON, ME, "--sleeper", self.folder, f"c{i}"] for i in range(CHURN)]
        else:
            tree = [[PYTHON, ME, "--sleeper", self.folder, "a", "1"], [PYTHON, ME, "--sleeper", self.folder, "b"]]
        self.total = len(tree)
        self.before = members(job, self.folder)
        Path(self.folder, "role.txt").write_text("host")
        processes = os.path.join(self.folder, "processes.json")
        Path(processes).write_text(json.dumps({"release": {"url": "http://127.0.0.1:1/", "page": ""}, "processes": [
            {"id": f"p{i}", "roles": ["host"], "exe": argv[0], "args": argv[1:], "cwd": "{app}", "ready": "line",
             "stop": "line"} for i, argv in enumerate(tree)]}))
        env = dict(os.environ, WEBVIEW2_USER_DATA_FOLDER=os.path.join(base, "webview"))
        args = [exe, "--bundle", os.path.join(base, "gói cài"), "--processes", processes, "--state-dir", self.folder,
                "--port-base", str(shell.free_ports())]
        self.app = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, env=env)
        self.lines = []
        self.started = time.monotonic()
        self.watchdog = threading.Timer(30, self.app.kill)  # an app that hangs must not hang the test
        self.watchdog.start()

    def read_until(self, wanted, count=1):
        while sum(line.startswith(wanted) for line in self.lines) < count:
            line = self.app.stdout.readline()
            assert line, f"app ended before '{wanted}' (exit {self.app.poll()}): {self.lines}"
            self.lines.append(line.decode(errors="replace").strip())

    def alive(self):
        return members(self.job, self.folder) - self.before

    def kill(self, use_taskkill=True):
        assert self.app.poll() is None, f"app exited by itself: {self.app.returncode} {self.lines}"
        kill_app(self.app, use_taskkill)
        killed = time.monotonic()
        self.lived = killed - self.started
        self.app.wait(10)
        while (left := self.alive()) and time.monotonic() - killed < LIMIT:
            time.sleep(0.05)
        self.seconds = time.monotonic() - killed
        self.survivors = [(pid, image(pid)) for pid in left]
        for pid in left:
            destroy(pid)
        self.watchdog.cancel()
        self.lines += self.app.stdout.read().decode(errors="replace").split("\n")
        self.spawned = sum(line.startswith('{"event":"spawned"') for line in self.lines)
        return self


def share_out(options):
    def share(n, part):
        return str(n // PARTS + (part < n % PARTS))
    started, t0 = [], time.monotonic()
    for part in range(PARTS):
        argv = [sys.executable, "-X", "utf8", ME, "--part", str(part), "--exe", options.exe, "--seed", str(options.seed),
                "--up", str(max(1, int(share(options.up, part)))), "--random", share(options.random, part),
                "--churn", share(options.churn, part)]
        argv = [sys.executable, str(Path(ME).with_name("hidden.py")), *argv] if WINDOWS else argv
        env = {**os.environ, "PYTEST_XDIST_WORKER": f"gw{20 + part}"}  # its own ports (shell.free_ports)
        started.append(subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, env=env))
    texts = [p.communicate()[0].decode(errors="replace") for p in started]
    print("\n".join(texts))
    codes = [p.returncode for p in started]
    print(f"{'PASS' if not any(codes) else 'FAILED'}: {PARTS} parts in {time.monotonic() - t0:.0f}s, exit codes {codes}")
    return int(any(codes))


def main():
    parser = argparse.ArgumentParser()
    name = "aihub-desktop" + (".exe" if WINDOWS else "")
    parser.add_argument("--exe", default=str(Path(ME).parents[1] / "src-tauri" / "target" / "debug" / name))
    parser.add_argument("--seed", type=int, default=random.randrange(10**6))
    parser.add_argument("--random", type=int, default=50, help="rounds killed at a random moment")
    parser.add_argument("--up", type=int, default=4, help="rounds killed when everything runs")
    parser.add_argument("--churn", type=int, default=12, help="rounds killed while many processes are being started")
    parser.add_argument("--part", type=int, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.part is None:
        return share_out(options)
    random.seed(options.seed + options.part)
    job = enter_job()
    rounds, failures, t0 = [], [], time.monotonic()

    def done(round_, note):
        rounds.append(round_)
        print(f"{len(rounds):3} {round_.kind:6} {note:34} spawned {round_.spawned:2}/{round_.total:<2} "
              f"survivors {len(round_.survivors)} after {round_.seconds:.2f}s", flush=True)
        if round_.survivors:
            failures.append(f"round {len(rounds)}: {round_.survivors}")

    # A space and accents in the folder: the arguments must arrive whole.
    with tempfile.TemporaryDirectory(prefix="aihub thử ", ignore_cleanup_errors=True) as base:
        shell.make_bundle(base)
        for _ in range(options.up):  # fully up
            r = Round(options.exe, job, base, "up")
            r.read_until('{"event":"spawned"', 2)
            up_after = time.monotonic() - r.started
            files = [Path(r.folder, n + ".pid") for n in ("a", "b", "grandchild")]
            while not all(f.exists() and f.read_text() for f in files):
                assert time.monotonic() - r.started < 20, f"tree never came up: {r.lines}"
                time.sleep(0.02)
            if WINDOWS:
                while not any(image(pid) == "msedgewebview2.exe" for pid in r.alive()):
                    if time.monotonic() - r.started > 20:
                        no_web_view(r)
                    time.sleep(0.05)
            time.sleep(0.5)
            tree = {int(f.read_text()) for f in files}
            running = r.alive()
            assert tree <= running and r.app.pid in running, f"tree {tree} not all running: {running}"
            shown = set(visible_windows(running)) - {r.app.pid}  # the app's window is; a console would be wrong
            if shown:
                failures.append(f"visible windows: {[(pid, image(pid)) for pid in shown]}")
            names = sorted(image(pid) for pid in running)
            done(r.kill(), f"{len(running)} processes before kill")
            print("    before the kill:", ", ".join(f"{names.count(n)}x {n}" for n in sorted(set(names))))

        for i in range(options.random):  # the tree, killed at a random moment
            r = Round(options.exe, job, base, "random")
            # taskkill takes tens of ms to start, so most rounds call TerminateProcess to hit the exact moment.
            taskkill = i % 8 < 2
            if i % 2:  # any moment from launch
                time.sleep(random.uniform(0, up_after * 1.2))
                r.kill(taskkill)
                done(r, f"{r.lived * 1000:4.0f} ms after launch{' (taskkill)' if taskkill else ''}")
            else:  # while the two children are being started
                r.read_until('{"event":"starting"')
                delay = random.uniform(0, 0.02)
                time.sleep(delay)
                done(r.kill(taskkill), f"{delay * 1000:4.0f} ms after 'starting'{' (taskkill)' if taskkill else ''}")

        for _ in range(options.churn):  # many children back to back, killed between two of them
            r = Round(options.exe, job, base, "churn")
            after = random.randrange(1, CHURN - 2)
            r.read_until('{"event":"spawned"', after)
            time.sleep(random.uniform(0, 0.004))
            done(r.kill(use_taskkill=False), f"after child {after}")
        Path(base, "gói cài", "python").unlink()  # a link: not what it points to

    mid = sum(0 < r.spawned < r.total for r in rounds)
    if not mid:
        failures.append("no kill landed while children were being started: the test proved nothing about that")
    print(f"\nseed {options.seed}: {len(rounds)} rounds in {time.monotonic() - t0:.0f}s, "
          f"{mid} killed between the first and the last child, "
          f"{sum(r.spawned == 0 for r in rounds)} before the first, "
          f"survivors {sum(len(r.survivors) for r in rounds)}, "
          f"slowest clean-up {max(r.seconds for r in rounds):.2f}s (limit {LIMIT:.0f}s)")
    for failure in failures:
        print("FAIL", failure)
    print("PASS" if not failures else "FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--sleeper"]:
        sleeper(*sys.argv[2:])
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
