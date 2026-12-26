"""Total and free VRAM of this machine's first GPU, from nvidia-smi. Counts what games and others use too."""
import asyncio, subprocess
from . import core

CMD = ["nvidia-smi", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"]
TIMEOUT = 5


async def measure():
    """-> (total_mb, free_mb), or None when it cannot be measured."""
    try:
        out = await asyncio.to_thread(core.output, CMD, TIMEOUT)
        total, free = out.decode().splitlines()[0].split(",")
        return int(total), int(free)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
