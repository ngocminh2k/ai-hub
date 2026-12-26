"""hub/placement.py: which machine can hold a model, and which one gets it. No network."""
import pytest

from hub import placement

QWEN = {"runner": "llama", "vram_mb": 9200, "download_bytes": 5 * 2**30}


def machine(id="a", name="PC-A", gpu=("cuda", 16376), ram=32600, disk=200_000, **kw):
    """What GET /v1/machines says about one machine."""
    return {"id": id * 32, "name": name, "online": True, "age": 3.0, "ram_mb": ram, "disk_free_mb": disk,
            "gpu": gpu and {"name": "x", "type": gpu[0], "total_mb": gpu[1], "free_mb": 100},
            "accept_installs": True, "duplicate_id": False, "features": ["install-v1"], **kw}


def want(*ids, vram=4000, nxt=None, deleted=False):
    return {"vram_mb": vram, "deleted": deleted, "machines": [{"id": i * 32} for i in ids],
            "next": nxt and {"id": nxt * 32}}


def rows(model, *machines, wants=()):
    return {r["id"][0]: r for r in placement.place(model, machines, wants)["machines"]}


def chosen(model, *machines, wants=()):
    out = placement.place(model, machines, list(wants))
    return out["choice"] and out["choice"][0], out["why"]


# Nói rõ từng máy đủ hay thiếu gì

def test_not_enough_vram_says_how_much_is_needed_and_there():
    r = rows(QWEN, machine(gpu=("cuda", 8192)))["a"]
    assert (r["eligible"], r["reason"], r["need_mb"], r["have_mb"]) == (False, "vram", 9700, 8192)


def test_not_enough_disk_says_what_is_missing():
    r = rows(QWEN, machine(disk=5120 + 10240 + 2048 - 1))["a"]
    assert (r["eligible"], r["reason"], r["need_mb"], r["have_mb"]) == (False, "disk", 17408, 17407)


def test_a_machine_that_has_the_runner_needs_no_room_for_it():
    have = machine(disk=5120 + 10240, features=["install-v1", "llama"])
    assert rows(QWEN, have)["a"]["eligible"]
    assert not rows(QWEN, machine(disk=5120 + 10240))["a"]["eligible"]


def test_a_cuda_only_recipe_is_not_for_a_mac():
    recipe = {"runner": "recipe", "vram_mb": 2000, "download_bytes": 1, "gpu": ["cuda"]}
    r = rows(recipe, machine(gpu=("metal", 36000)), machine("b", gpu=None), machine("c"))
    assert [r[k]["reason"] for k in "abc"] == ["gpu_type", "gpu_type", None]


def test_a_busy_machine_with_enough_total_vram_still_qualifies():
    assert rows(QWEN, machine())["a"]["eligible"]  # free_mb is 100


def test_an_old_worker_is_told_to_update():
    assert rows(QWEN, machine(features=[]))["a"]["reason"] == "old_worker"


@pytest.mark.parametrize("change,reason", [
    (dict(online=False), "offline"), (dict(age=31), "offline"), (dict(features=[], online=False), "offline"),
    (dict(features=[], pair_again=True), "pair_again"), (dict(duplicate_id=True), "duplicate_machine"),
    (dict(accept_installs=False), "installs_off"),
    (dict(duplicate_id=True, accept_installs=False, disk_free_mb=0), "duplicate_machine")])
def test_the_first_reason_that_applies_is_given(change, reason):
    r = rows(QWEN, machine(**change))["a"]
    assert (r["eligible"], r["reason"]) == (False, reason)


def test_a_machine_without_a_gpu_needs_the_model_in_half_its_ram():
    small = {"runner": "llama", "vram_mb": 1000, "download_bytes": 2**20}
    r = rows(small, machine(gpu=None, ram=3000), machine("b", gpu=None, ram=2999))
    assert (r["a"]["eligible"], r["a"]["cpu"]) == (True, True)
    assert (r["b"]["reason"], r["b"]["need_mb"], r["b"]["have_mb"]) == ("vram", 1500, 1499)


def test_a_recipe_that_says_cpu_runs_without_a_gpu():
    recipe = {"runner": "recipe", "vram_mb": 1000, "download_bytes": 1, "gpu": ["cuda", "cpu"]}
    r = rows(recipe, machine(gpu=None), machine("b", gpu=("metal", 36000), ram=36000), machine("c"))
    assert [(r[k]["eligible"], r[k]["cpu"]) for k in "abc"] == [(True, True), (True, True), (True, False)]


def test_a_machine_that_measured_nothing_is_not_eligible_and_does_not_crash():
    r = rows(QWEN, machine(gpu=None, ram=None, disk=None))["a"]
    assert (r["reason"], r["have_mb"]) == ("vram", 0)


# Tự chọn máy

def test_the_machine_holding_fewer_models_is_chosen():
    both = (machine(), machine("b", "PC-B"))
    assert chosen(QWEN, *both, wants=[want("a"), want("a")]) == ("b", "least_assigned")


def test_the_share_of_memory_counts_not_the_sum():
    assert chosen(QWEN, machine(gpu=("cuda", 32000)), machine("b", gpu=("cuda", 16000)),
                  wants=[want("a", vram=6000), want("b", vram=4000)])[0] == "a"


def test_a_model_on_its_way_to_a_machine_counts_there_and_a_deleted_one_does_not():
    both = (machine(), machine("b"))
    assert chosen(QWEN, *both, wants=[want("b", vram=100), want(nxt="a")])[0] == "b"
    assert chosen(QWEN, *both, wants=[want("a", deleted=True), want("b")])[0] == "a"


def test_a_gpu_machine_wins_over_a_cpu_machine_however_full():
    model = {"runner": "llama", "vram_mb": 2000, "download_bytes": 1}
    assert chosen(model, machine(gpu=None), machine("b"), wants=[want("b"), want("b"), want("b")])[0] == "b"
    assert chosen(model, machine(gpu=None), machine("b", gpu=("cuda", 1000))) == ("a", "only_eligible")


def test_ties_go_to_the_freer_disk_then_the_smaller_id():
    assert chosen(QWEN, machine(), machine("b", disk=300_000)) == ("b", "most_free_disk")
    assert chosen(QWEN, machine("c"), machine("b")) == ("b", "first_id")
    assert chosen(QWEN, machine("b"), machine("c")) == ("b", "first_id")


def test_the_second_of_two_installs_sees_the_first():
    both, wants = (machine(), machine("b")), []
    first = chosen(QWEN, *both, wants=wants)[0]
    wants.append(want(first, vram=9200))
    assert chosen(QWEN, *both, wants=wants)[0] != first


def test_no_eligible_machine_means_no_choice_and_every_reason():
    out = placement.place(QWEN, [machine(gpu=("cuda", 8192)), machine("b", online=False)], [])
    assert out["choice"] is None and [r["reason"] for r in out["machines"]] == ["vram", "offline"]
    assert placement.fits(out) is None


# Người dùng chỉ định được máy

def test_a_named_machine_is_used_when_it_qualifies():
    out = placement.place(QWEN, [machine(), machine("b")], [want("b")], machine="b" * 32)
    assert (out["choice"], out["why"]) == ("b" * 32, "requested")


@pytest.mark.parametrize("name", ["b", "z"])
def test_a_named_machine_that_does_not_qualify_is_refused(name):
    out = placement.place(QWEN, [machine(), machine("b", gpu=("cuda", 8192))], [], machine=name * 32)
    assert out["choice"] is None
    assert [(r["need_mb"], r["have_mb"]) for r in out["machines"] if r["id"] == name * 32] == (
        [(9700, 8192)] if name == "b" else [])


def test_fits_says_whether_a_gpu_or_only_a_cpu_can_hold_it():
    small = {"runner": "llama", "vram_mb": 1000, "download_bytes": 1}
    assert placement.fits(placement.place(small, [machine(gpu=None), machine("b")], [])) == "gpu"
    assert placement.fits(placement.place(small, [machine(gpu=None)], [])) == "cpu"
