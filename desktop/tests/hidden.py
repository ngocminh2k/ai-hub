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


def run(argv):
    import msvcrt
    name = f"aihub-test-{os.getpid()}"
    desktop = u32.CreateDesktopW(name, None, None, 0, 0x10000000, None)  # GENERIC_ALL
    assert desktop, ctypes.WinError(ctypes.get_last_error())
    job = k32.CreateJobObjectW(None, None)
    limits = (ctypes.c_byte * 144)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, x64
    # KILL_ON_JOB_CLOSE: nothing outlives this process. BREAKAWAY_OK is not set: `open_outside` of the app stays in too.
    ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000
    assert k32.SetInformationJobObject(job, 9, limits, len(limits)), ctypes.WinError(ctypes.get_last_error())
    os.environ["AIHUB_HIDDEN_DESKTOP"] = "1"
    handles = []
    for stream in (0, 1, 2):
        os.set_inheritable(stream, True)
        handles.append(msvcrt.get_osfhandle(stream))
    start = StartupInfo(cb=ctypes.sizeof(StartupInfo), desktop=name, flags=0x100,  # STARTF_USESTDHANDLES
                        stdin=handles[0], stdout=handles[1], stderr=handles[2])
    child = ProcessInfo()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    done = k32.CreateProcessW(None, line, None, None, True, 0x08000004, None, None,  # no console window, suspended
                              ctypes.byref(start), ctypes.byref(child))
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
