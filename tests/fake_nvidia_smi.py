"""Stand-in for nvidia-smi --query-gpu=memory.total,memory.free. argv[1]: what it prints or how it fails."""
import sys, time

mode = sys.argv[1]
if mode == "error":
    print("NVIDIA-SMI has failed", file=sys.stderr)
    sys.exit(9)
if mode == "hang":
    time.sleep(60)
print(mode.replace("\\n", "\n"))
