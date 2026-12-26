"""Copy to adapters/<name>.py, set capability + actions, fill state() and run(). The class MUST be named Adapter.
Start with: run-worker.ps1 -Adapters <name>. Nothing else to edit.

If the adapter runs its model in a child process: give every wait on it a deadline, and on a timeout or a dead
child, kill the process before raising, so a late answer cannot reach the next job."""


class Adapter:
    capability = "muq"            # the name callers use: python -m hub run muq <action> ...
    actions = ["score"]           # shown in `hub list`
    vram_mb = None                # measured peak VRAM in MB. None: never held back for VRAM, never unloaded
    whole_card = False            # True: loaded only when no other model of this machine runs or is loaded
    late = None                   # when run() raised but the model still computes: a future or task that ends when it
    #                               is done. No other job starts before that, for an hour at most
    device = None                 # "cuda" or "cpu" while the model is loaded, as the model itself reports it; else None

    async def state(self):
        """ready = can answer now | loadable = model not loaded but can be | busy | offline = unreachable."""
        return "offline"          # e.g. ping the local model server / check files exist

    async def unload(self):
        """End the model process and wait for it, so its VRAM is free. Fine when nothing is loaded.
        The worker only calls this while no job of this adapter is running."""

    async def run(self, action, payload):
        """Do the work (use asyncio.to_thread for blocking code). Return a JSON-able dict; raise on error."""
        raise NotImplementedError(action)
