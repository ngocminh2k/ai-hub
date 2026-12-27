"""Windows: run a program on a desktop of its own, so that the windows it opens are real but on nobody's screen.

    python hidden.py <program> <args>...        same output, same exit code; Ctrl+C or a kill ends all of it
"""
import ctypes
import os
import subprocess
import sys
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


def run(argv, desktop=True, job=True, token=None):
    """The rest is for webview_probe.py: without a desktop or a job of its own, or as another user."""
    import msvcrt
    name = f"aihub-test-{os.getpid()}" if desktop else None
    if desktop:
        made = u32.CreateDesktopW(name, None, None, 0, 0x10000000, None)  # GENERIC_ALL
        assert made, ctypes.WinError(ctypes.get_last_error())
        os.environ["AIHUB_HIDDEN_DESKTOP"] = "1"
    held = job
    job = k32.CreateJobObjectW(None, None)
    limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, x64
    # KILL_ON_JOB_CLOSE: nothing outlives this process. BREAKAWAY_OK is not set: `open_outside` of the app stays in too.
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000
    assert k32.SetInformationJobObject(job, 9, limits, len(limits)), ctypes.WinError(ctypes.get_last_error())
    handles = []
    for stream in (0, 1, 2):
        os.set_inheritable(stream, True)
        handles.append(msvcrt.get_osfhandle(stream))
    start = StartupInfo(cb=ctypes.sizeof(StartupInfo), desktop=name, flags=0x100,  # STARTF_USESTDHANDLES
                        stdin=handles[0], stdout=handles[1], stderr=handles[2])
    child = ProcessInfo()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    rest = (None, line, None, None, True, 0x08000004, None, None,  # no console window, suspended
            ctypes.byref(start), ctypes.byref(child))
    done = a32.CreateProcessAsUserW(token, *rest) if token else k32.CreateProcessW(*rest)
    assert done, ctypes.WinError(ctypes.get_last_error())
    assert not held or k32.AssignProcessToJobObject(job, child.process), ctypes.WinError(ctypes.get_last_error())
    k32.ResumeThread(child.thread)
    while k32.WaitForSingleObject(child.process, 200):  # in steps, so that Ctrl+C is seen
        pass
    code = W.DWORD()
    k32.GetExitCodeProcess(child.process, ctypes.byref(code))
    return code.value


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
