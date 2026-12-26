"""This machine's first GPU and its memory. NVIDIA: nvidia-smi, counts what games and others use too. Apple chip: the
part of the shared memory the GPU may use (sysctl, vm_stat); not tried on a real Mac yet."""
import asyncio, ctypes, os, platform, re, subprocess, sys
from . import core

CMD = ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"]
TIMEOUT = 5


def apple():
    return sys.platform == "darwin" and platform.machine() == "arm64"


def _sysctl(name):
    return core.output(["sysctl", "-n", name], TIMEOUT).decode().strip()


def _mac_memory():
    """-> (total_mb, free_mb) for the GPU: its limit (0: none set, about two thirds of the RAM), and of that what the
    system can still give out."""
    ram = int(_sysctl("hw.memsize")) >> 20
    try:
        wired = int(_sysctl("iogpu.wired_limit_mb"))
    except (OSError, subprocess.SubprocessError, ValueError):
        wired = 0
    total = wired or ram * 2 // 3
    stats = core.output(["vm_stat"], TIMEOUT).decode()
    page = int(re.search(r"page size of (\d+) bytes", stats)[1])
    pages = sum(map(int, re.findall(r"^Pages (?:free|inactive|speculative):\s+(\d+)\.", stats, re.M)))
    return total, min(total, pages * page >> 20)


async def measure():
    """-> (total_mb, free_mb), or None when it cannot be measured."""
    try:
        out = await asyncio.to_thread(core.output, CMD, TIMEOUT)
        total, free = out.decode().splitlines()[0].split(",")
        return int(total), int(free)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
    if apple():
        try:
            return await asyncio.to_thread(_mac_memory)
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            pass
    return None


def card():
    """-> (name, "cuda" or "metal") of the first GPU, or None without a usable one."""
    try:
        cmd = [CMD[0], "--query-gpu=name", "--format=csv,noheader"]
        return core.output(cmd, TIMEOUT).decode("utf-8", "replace").splitlines()[0].strip(), "cuda"
    except (OSError, subprocess.SubprocessError, IndexError):
        pass
    if apple():
        try:
            return _sysctl("machdep.cpu.brand_string"), "metal"
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return None


def ram_mb():
    """Physical memory of this machine, or None."""
    try:
        if os.name == "nt":
            class Status(ctypes.Structure):  # MEMORYSTATUSEX
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("rest", ctypes.c_ulonglong * 6)]
            status = Status(length=ctypes.sizeof(Status))
            return status.total >> 20 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
        if sys.platform == "darwin":
            return int(_sysctl("hw.memsize")) >> 20
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 20
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
