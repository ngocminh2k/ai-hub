"""Windows, on GitHub only for now: why does the app's window not open there? Tries it on this desktop and on a hidden
one, in a job and not, with and without WebView2's --do-not-de-elevate, and without an administrator's rights. Prints
what happened and every WebView2 process seen. About a minute; it reports and never fails.

    python desktop/tests/webview_probe.py            elsewhere than on GitHub: only the ways that show no window

An elevated app's flags come from HKLM only (WebView2 150 and later), one set for each program name: hence the copy.
"""
import contextlib
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import winreg
from ctypes import wintypes as W
from pathlib import Path

import hidden
import kill_test
import shell
from hidden import a32, k32, u32

SWITCH, POLICY = "--do-not-de-elevate", r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
SWITCHED = "aihub-switched.exe"
WAYS = {  # name: (hidden desktop, in a job, with the switch, as an ordinary user)
    "1-shown": (0, 0, 0, 0), "2-shown-job": (0, 1, 0, 0), "3-hidden": (1, 0, 0, 0), "4-hidden-job": (1, 1, 0, 0),
    "5-hidden-switch": (1, 0, 1, 0), "6-hidden-job-switch": (1, 1, 1, 0), "7-hidden-job-ordinary": (1, 1, 0, 1),
    "8-shown-switch": (0, 0, 1, 0)}
AT_ONCE, SECONDS = 4, 25
nt = ctypes.WinDLL("ntdll")
nt.NtQueryInformationProcess.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p]
k32.CreateToolhelp32Snapshot.restype, k32.CreateToolhelp32Snapshot.argtypes = W.HANDLE, [W.DWORD, W.DWORD]
k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [W.HANDLE, ctypes.c_void_p]
a32.GetSidSubAuthority.restype = ctypes.POINTER(W.DWORD)
a32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, W.DWORD]
u32.EnumChildWindows.argtypes = [W.HWND, ctypes.c_void_p, W.LPARAM]
u32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]


class Entry(ctypes.Structure):
    _fields_ = [("size", W.DWORD), ("_1", W.DWORD), ("pid", W.DWORD), ("_2", ctypes.c_size_t), ("_3", W.DWORD),
                ("_4", W.DWORD), ("parent", W.DWORD), ("_5", W.LONG), ("_6", W.DWORD), ("name", W.WCHAR * 260)]


def processes():
    """{pid: (name, parent's pid)}"""
    all_, found, entry = k32.CreateToolhelp32Snapshot(2, 0), {}, Entry(size=ctypes.sizeof(Entry))
    more = k32.Process32FirstW(all_, ctypes.byref(entry))
    while more:
        found[entry.pid] = entry.name, entry.parent
        more = k32.Process32NextW(all_, ctypes.byref(entry))
    k32.CloseHandle(all_)
    return found


def rights(process):
    """Integrity level, and whether it is elevated."""
    token, level, up, size = W.HANDLE(), (ctypes.c_void_p * 16)(), (W.DWORD * 1)(), W.DWORD()
    if not a32.OpenProcessToken(process, 8, ctypes.byref(token)):
        return "rights not readable"
    a32.GetTokenInformation(token, 25, level, ctypes.sizeof(level), ctypes.byref(size))
    a32.GetTokenInformation(token, 20, up, 4, ctypes.byref(size))
    k32.CloseHandle(token)
    number = a32.GetSidSubAuthority(level[0], 0)[0] if level[0] else 0
    names = {0: "untrusted", 0x1000: "low", 0x2000: "medium", 0x3000: "high", 0x4000: "system"}
    return f"{names.get(number, hex(number))}{', elevated' if up[0] else ''}"


def describe(pid, name, parent, running):
    process, session, size = k32.OpenProcess(0x1000, False, pid), W.DWORD(), W.DWORD()
    if not process:
        return f"{name} {pid}: gone or not readable"
    k32.ProcessIdToSessionId(pid, ctypes.byref(session))
    text = ctypes.create_string_buffer(1 << 16)
    line = ""
    if nt.NtQueryInformationProcess(process, 60, text, len(text), ctypes.byref(size)) == 0:  # its command line
        line = ctypes.wstring_at(ctypes.c_void_p.from_buffer(text, 8).value, W.WORD.from_buffer(text).value // 2)
    said = rights(process)
    k32.CloseHandle(process)
    line = line if "--type=" not in line else " ".join(re.findall(r"--(?:type|utility-sub-type)=\S+", line))
    return f"{name} {pid}, parent {parent} {running.get(parent, ('gone',))[0]}, {said}, session {session.value}: {line}"


def windows(of=None):
    """[(process id, class)] of the windows on this desktop, or of those inside a window."""
    found = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(window, _):
        pid, kind = W.DWORD(), ctypes.create_unicode_buffer(200)
        u32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        u32.GetClassNameW(window, kind, 200)
        found.append((pid.value, kind.value, window))
        return True
    u32.EnumChildWindows(of, each, 0) if of else u32.EnumWindows(each, 0)
    return found


def web_windows(seen):
    for pid, kind, _ in windows():
        if kill_test.image(pid) == "msedgewebview2.exe":
            seen.add(f"{kind} of {pid}")


def try_it(way, folder, port):
    """Starts the app the way this process was started, and says what came of it."""
    folder = Path(folder)
    state = folder / way
    state.mkdir()
    (state / "role.txt").write_text("host")
    part = {"id": "p", "roles": ["host"], "exe": kill_test.LIGHT[0], "args": kill_test.LIGHT[1:], "cwd": "{app}",
            "ready": "line", "stop": "line"}
    (state / "processes.json").write_text(json.dumps({"release": {"url": "http://127.0.0.1:1/", "page": ""},
                                                      "processes": [part]}))
    exe = folder / SWITCHED if WAYS[way][2] else shell.EXE
    env = {**os.environ, "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={port}"}
    with open(state / "said.txt", "wb") as said:
        app = subprocess.Popen([exe, "--bundle", folder / "gói cài", "--processes", state / "processes.json",
                                "--state-dir", state, "--port-base", str(port - 3)],
                               env=env, stdin=subprocess.DEVNULL, stdout=said, stderr=said)
    started, outcome, seen, log = time.monotonic(), "neither a web view nor an error", set(), ""
    while time.monotonic() - started < SECONDS and app.poll() is None:
        time.sleep(0.2)
        web_windows(seen)
        with contextlib.suppress(OSError):
            log = (state / "logs" / "app.log").read_text(encoding="utf-8", errors="replace")
        inside = [(pid, kind) for own, _, window in windows() if own == app.pid for pid, kind, _ in windows(window)]
        if any(pid != app.pid for pid, _ in inside):
            outcome = f"WEB VIEW in the window: {inside}"
            break
        if "Open: " in log:
            outcome = "ERROR " + log.split("Open: ")[1].splitlines()[0]
            break
    print(f"{outcome}\n  after {time.monotonic() - started:.1f}s; exit code {app.poll()}; the app: "
          f"{rights(int(app._handle))}")
    time.sleep(2)
    web_windows(seen)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as answer:
            print("  debug port answers:", json.load(answer)["Browser"])
    except Exception as e:
        print("  debug port:", e)
    print("  WebView2's own windows on the app's desktop:", sorted(seen) or "none", flush=True)
    app.kill()


def set_switch(value):
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, POLICY, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
        winreg.SetValueEx(key, SWITCHED, 0, winreg.REG_SZ, value) if value else winreg.DeleteValue(key, SWITCHED)


def read(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def main():
    ours = bool(os.environ.get("GITHUB_ACTIONS"))
    me = k32.GetCurrentProcess()
    explorer = [pid for pid, (name, _) in processes().items() if name.lower() == "explorer.exe"]
    print("this process:", rights(me), "| UAC (EnableLUA):",
          read(r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", "EnableLUA"), "| Explorer:", explorer)
    for pid in explorer:
        print(" ", describe(pid, *processes()[pid], processes()))
    ways = [way for way, how in WAYS.items() if ours or how[0]]
    folder = str(Path(tempfile.gettempdir(), f"probe {os.getpid()}"))
    os.mkdir(folder)  # tempfile's own are closed to this user without an administrator's rights
    with contextlib.ExitStack() as after:
        after.callback(shutil.rmtree, folder, ignore_errors=True)
        shell.make_bundle(folder)
        shutil.copy2(shell.EXE, Path(folder, SWITCHED))
        before, lines, seen, over = set(processes()), {}, set(), threading.Event()

        def watch():
            while not over.wait(0.1):
                running = processes()
                for pid, (name, parent) in running.items():
                    if name == "msedgewebview2.exe" and pid not in before and pid not in lines:
                        lines[pid] = describe(pid, name, parent, running)
                web_windows(seen)
        threading.Thread(target=watch, daemon=True).start()
        try:
            if ours:
                set_switch(SWITCH)
            for i in range(0, len(ways), AT_ONCE):
                wave = []
                for way in ways[i:i + AT_ONCE]:
                    out = open(Path(folder, way + ".out"), "wb")
                    ports = 28000 + 10 * list(WAYS).index(way)
                    argv = [sys.executable, "-X", "utf8", __file__, "--go", way, folder, str(ports + 3), "first"]
                    wave.append((way, out, subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out)))
                for way, out, process in wave:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(SECONDS + 20)
                    process.kill()
                    out.close()
                    text = Path(folder, way + ".out").read_text(encoding="utf-8", errors="replace")
                    print(f"\n{way}: {text.strip()}", flush=True)
        finally:
            over.set()
            with contextlib.suppress(OSError):
                if ours:
                    set_switch(None)
            Path(folder, "gói cài", "python").unlink()  # a link: not what it points to
        print("\nWebView2's windows on this desktop:", sorted(seen) or "none")
        print("WebView2's processes, as first seen:", *lines.values(), sep="\n  ")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if sys.argv[1:2] == ["--try"]:
            try_it(*sys.argv[2:4], int(sys.argv[4]))
        elif sys.argv[1:2] == ["--go"]:  # on its desktop, in its job, as its user
            way, folder, port = sys.argv[2:5]
            desktop, job, _, ordinary = WAYS[way]
            argv = [sys.executable, "-X", "utf8", __file__]
            if ordinary and len(sys.argv) == 6:  # first the user: the desktop has to be this user's own
                code = hidden.run([*argv, "--go", way, folder, port], False, False, hidden.ordinary())
            else:
                code = hidden.run([*argv, "--try", way, folder, port], desktop, job)
            if code:
                print(f"ended with code {code:#x}")
        else:
            main()
    except Exception:
        traceback.print_exc(file=sys.stdout)
