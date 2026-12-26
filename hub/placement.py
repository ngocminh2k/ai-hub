"""Which machines can hold a model and which one gets it. Pure: no network, no clock, codes instead of prose.

A machine is the object of GET /v1/machines plus the "features" of its heartbeat.
"""
TTL = 30  # seconds of silence after which a machine is offline
MARGIN = 500  # MB kept free beside the model
DISK_SPARE, RUNNER = 10 * 1024, 2 * 1024  # MB


def place(model, machines, wants, machine=None):
    """-> {"machines": [row], "choice": machine id or None, "why": code or None}.

    model: {"runner", "vram_mb", "download_bytes", "gpu": a recipe's GPU types}. wants: the model orders.
    machine: the id the user asked for. A row is {"id", "name", "eligible", "reason", "need_mb", "have_mb", "cpu"};
    need_mb and have_mb are disk space when the reason is "disk", memory otherwise.
    """
    rows, ranked = [], []
    for m in machines:
        row = _judge(model, m)
        rows.append(row)
        if row["eligible"]:
            held = sum(w.get("vram_mb") or 0 for w in wants if not w.get("deleted") and m["id"] in (
                t["id"] for t in [*(w.get("machines") or []), w.get("next")] if t))
            key = row["cpu"], held / max(row["have_mb"], 1), -(m.get("disk_free_mb") or 0), m["id"]
            ranked.append((key, m["id"]))
    ranked.sort()
    choice = why = None
    if machine:
        if any(i == machine for _, i in ranked):
            choice, why = machine, "requested"
    elif ranked:
        choice = ranked[0][1]
        rivals = [key for key, _ in ranked if key[0] == ranked[0][0][0]]  # a CPU never competes with a GPU
        why = ("only_eligible" if len(rivals) == 1 else "least_assigned" if rivals[0][1] < rivals[1][1]
               else "most_free_disk" if rivals[0][2] < rivals[1][2] else "first_id")
    return {"machines": rows, "choice": choice, "why": why}


def fits(table):
    """"gpu", "cpu" or None: the best kind of machine in a table that can hold the model."""
    kinds = {r["cpu"] for r in table["machines"] if r["eligible"]}
    return "gpu" if False in kinds else "cpu" if kinds else None


def _judge(model, m):
    """One row. The first reason that applies is given."""
    card, features = m.get("gpu") or None, m.get("features") or []
    recipe = model.get("gpu") or [] if model["runner"] == "recipe" else None
    on_gpu = bool(card) and (recipe is None or card.get("type") in recipe)
    on_cpu = not on_gpu and (recipe is None or "cpu" in recipe)
    have = (card.get("total_mb") or 0) if on_gpu else (m.get("ram_mb") or 0) // 2
    need = model["vram_mb"] + MARGIN
    download = -(-model["download_bytes"] // 2**20)
    disk = download + DISK_SPARE + (RUNNER if recipe is None and "llama" not in features else 0)
    free = m.get("disk_free_mb") or 0
    reason = ("offline" if not m.get("online") or (m.get("age") or 0) > TTL
              # before old_worker: a machine that cannot name its hub does not report install-v1 either
              else "pair_again" if m.get("pair_again")
              else "old_worker" if "install-v1" not in features
              else "duplicate_machine" if m.get("duplicate_id")
              else "installs_off" if not m.get("accept_installs")
              else "gpu_type" if not (on_gpu or on_cpu)
              else "vram" if have < need
              else "disk" if free < disk
              else None)
    if reason == "disk":
        need, have = disk, free
    return {"id": m["id"], "name": m.get("name"), "eligible": reason is None, "reason": reason,
            "need_mb": need, "have_mb": have, "cpu": on_cpu}
