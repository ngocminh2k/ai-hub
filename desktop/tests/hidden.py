"""Windows: run a program on a desktop of its own, so that the windows it opens are real but on nobody's screen.

    python hidden.py <program> <args>...        same output, same exit code; Ctrl+C or a kill ends all of it

Started by an elevated administrator, as on GitHub, it first gives those rights up, as a user of the app has none. An
elevated app's web view would be started by Explorer, on Explorer's desktop, and then fail with "Invalid window handle";
and it would take no debug port from the environment.
"""
import ctypes
import msvcrt
import os
import shutil
import subprocess
import sys
import tempfile
from ctypes import wintypes as W

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)


class StartupInfo(ctypes.Structure):
    _fields_ = [("cb", W.DWORD), ("reserved", W.LPWSTR), ("desktop", W.LPWSTR), ("title", W.LPWSTR),
                *[(n, W.DWORD) for n in ("x", "y", "w", "h", "cw", "ch", "fill", "flags")],
                ("show", W.WORD), ("reserved2_size", W.WORD), ("reserved2", ctypes.c_void_p),
                ("stdin", W.HANDLE), ("stdout", W.HANDLE), ("stderr", W.HANDLE)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]


u32.CreateDesktopW.restype = W.HANDLE
u32.CreateDesktopW.argtypes = [W.LPCWSTR, W.LPCWSTR, ctypes.c_void_p, W.DWORD, W.DWORD, ctypes.c_void_p]
k32.CreateProcessW.argtypes = [W.LPCWSTR, W.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, W.BOOL, W.DWORD, ctypes.c_void_p,
                               W.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
k32.CreateJobObjectW.restype = W.HANDLE
k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, W.LPCWSTR]
k32.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
k32.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
k32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
k32.GetExitCodeProcess.argtypes = [W.HANDLE, ctypes.c_void_p]
k32.ResumeThread.argtypes = [W.HANDLE]
k32.GetCurrentProcess.restype = W.HANDLE
a32 = ctypes.WinDLL("advapi32", use_last_error=True)
a32.CreateProcessAsUserW.argtypes = [W.HANDLE, *k32.CreateProcessW.argtypes]
a32.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, ctypes.c_void_p]
a32.CreateRestrictedToken.argtypes = [W.HANDLE, W.DWORD, *[W.DWORD, ctypes.c_void_p] * 3, ctypes.c_void_p]
a32.GetTokenInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p]
a32.SetTokenInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
a32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
a32.ConvertStringSidToSidW.argtypes = [W.LPCWSTR, ctypes.c_void_p]
a32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [W.LPCWSTR, W.DWORD, ctypes.c_void_p,
                                                                     ctypes.c_void_p]
a32.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p] * 4
u32.EnumChildWindows.argtypes = [W.HWND, ctypes.c_void_p, W.LPARAM]
u32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]


def web_view(app):
    """Whether a window of this process, on this desktop, has a web view inside: a window of WebView2's own process."""
    found = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(window, inside):
        pid, kind = W.DWORD(), ctypes.create_unicode_buffer(200)
        u32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        u32.GetClassNameW(window, kind, 200)
        if inside and pid.value != app and kind.value.startswith("Chrome_WidgetWin"):
            found.append(window)
        elif not inside and pid.value == app:
            u32.EnumChildWindows(window, each, 1)
        return True
    u32.EnumWindows(each, 0)
    return bool(found)


def elevated():
    token, answer, size = W.HANDLE(), W.DWORD(), W.DWORD()
    done = a32.OpenProcessToken(k32.GetCurrentProcess(), 8, ctypes.byref(token))
    assert done, ctypes.WinError(ctypes.get_last_error())
    done = a32.GetTokenInformation(token, 20, ctypes.byref(answer), 4, ctypes.byref(size))  # TokenElevation
    assert done, ctypes.WinError(ctypes.get_last_error())
    k32.CloseHandle(token)
    return bool(answer.value)


def ordinary():
    """A token of this user without the rights of an administrator, as programs get from the Start menu."""
    def check(done):
        assert done, ctypes.WinError(ctypes.get_last_error())
    own, token = W.HANDLE(), W.HANDLE()
    check(a32.OpenProcessToken(k32.GetCurrentProcess(), 0xF01FF, ctypes.byref(own)))
    check(a32.CreateRestrictedToken(own, 4, 0, None, 0, None, 0, None, ctypes.byref(token)))  # LUA_TOKEN
    user, size, text = (ctypes.c_void_p * 32)(), W.DWORD(), W.LPWSTR()
    check(a32.GetTokenInformation(own, 1, user, ctypes.sizeof(user), ctypes.byref(size)))
    check(a32.ConvertSidToStringSidW(user[0], ctypes.byref(text)))
    # What it makes belongs to the user, not to the administrators, or it could not open its own processes.
    check(a32.SetTokenInformation(token, 4, ctypes.byref(ctypes.c_void_p(user[0])), 8))
    rights, dacl, there = ctypes.c_void_p(), ctypes.c_void_p(), (W.BOOL * 2)()
    check(a32.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"D:(A;;GA;;;{text.value})(A;;GA;;;SY)", 1,
                                                                   ctypes.byref(rights), None))
    check(a32.GetSecurityDescriptorDacl(rights, there, ctypes.byref(dacl), ctypes.byref(there, 4)))
    check(a32.SetTokenInformation(token, 6, ctypes.byref(dacl), 8))
    medium = (ctypes.c_void_p * 2)(None, 0x20)
    check(a32.ConvertStringSidToSidW("S-1-16-8192", medium))
    check(a32.SetTokenInformation(token, 25, medium, 16))
    return token


def run(argv):
    if elevated():
        return give_up_rights(argv)
    name = f"aihub-test-{os.getpid()}"
    desktop = u32.CreateDesktopW(name, None, None, 0, 0x10000000, None)  # GENERIC_ALL
    assert desktop, ctypes.WinError(ctypes.get_last_error())
    os.environ["AIHUB_HIDDEN_DESKTOP"] = "1"
    return start(argv, name)


def give_up_rights(argv):
    """The same again as an ordinary user: the desktop has to be that user's own. So has the folder for temporary files:
    those that tempfile and pytest have made as an administrator are closed to that user."""
    folder = os.path.join(tempfile.gettempdir(), f"user{os.getpid()}")
    os.mkdir(folder)
    os.environ["TEMP"] = os.environ["TMP"] = folder
    try:
        return start([sys.executable, "-X", "utf8", os.path.abspath(__file__), *map(str, argv)], None, ordinary())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def start(argv, desktop, token=None):
    """Runs it to its end, in a job. -> its exit code"""
    job = k32.CreateJobObjectW(None, None)
    limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, x64
    # KILL_ON_JOB_CLOSE: nothing outlives this process. BREAKAWAY_OK is not set: `open_outside` of the app stays in too.
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000
    assert k32.SetInformationJobObject(job, 9, limits, len(limits)), ctypes.WinError(ctypes.get_last_error())
    handles = []
    for stream in (0, 1, 2):
        os.set_inheritable(stream, True)
        handles.append(msvcrt.get_osfhandle(stream))
    info = StartupInfo(cb=ctypes.sizeof(StartupInfo), desktop=desktop, flags=0x100,  # STARTF_USESTDHANDLES
                       stdin=handles[0], stdout=handles[1], stderr=handles[2])
    child = ProcessInfo()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    rest = (None, line, None, None, True, 0x08000004, None, None,  # no console window, suspended
            ctypes.byref(info), ctypes.byref(child))
    done = a32.CreateProcessAsUserW(token, *rest) if token else k32.CreateProcessW(*rest)
    assert done, ctypes.WinError(ctypes.get_last_error())
    assert k32.AssignProcessToJobObject(job, child.process), ctypes.WinError(ctypes.get_last_error())
    k32.ResumeThread(child.thread)
    while k32.WaitForSingleObject(child.process, 200):  # in steps, so that Ctrl+C is seen
        pass
    code = W.DWORD()
    k32.GetExitCodeProcess(child.process, ctypes.byref(code))
    return code.value


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
