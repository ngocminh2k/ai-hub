"""model-catalog: GET /v1/models merges 9router, muse-studio and the hub."""
import json, time

import pytest

from fakes import FakeNC, call
from test_router import AUTH, KEY, MUSE_KEY, env  # noqa: F401 (env is a fixture)
import d3_gateway
import router
from hub import core

NINE_LISTS = {"/v1/models": "cx/gpt-6-sol", "/v1/models/image": "cx/gpt-image-2", "/v1/models/stt": "cx/transcribe",
              "/v1/models/tts": "x/tts-1", "/v1/models/embedding": "x/embed-1"}
MUSE_IDS = ["muse-spark", "muse-image", "muse-video", "muse-image-2.0", "muse-video-2.0", "flow-image", "flow-video"]
READY = {"status": "ready", "idle_image_accounts": 2, "idle_video_accounts": 2}


@pytest.fixture(autouse=True)
def cold_cache(monkeypatch):
    monkeypatch.setattr(router, "_muse_cache", None, raising=False)


def nine_up(env):
    for path, mid in NINE_LISTS.items():
        env.nine.on("GET", path, body={"object": "list", "data": [{"id": mid, "object": "model"}]})


def muse_up(env, ready=READY, profiles=("p1",)):
    env.muse.on("GET", "/readyz", body=ready)
    env.muse.on("GET", "/v1/models", body={"data": [
        {"id": i, "object": "model", **({"profiles": list(profiles)} if i.startswith("flow-") else {})}
        for i in MUSE_IDS]})


def all_up(env, **kw):
    nine_up(env)
    muse_up(env, **kw)


def catalog(env):
    code, _, raw = call(env.port, "GET", "/v1/models", None, AUTH)
    assert code == 200
    out = json.loads(raw)
    assert out["object"] == "list" and KEY not in raw.decode() and MUSE_KEY not in raw.decode()
    for m in out["data"]:
        assert set(m) - {"machines", "reason"} == {"id", "object", "kind", "status", "endpoint"} and m["object"] == "model"
        assert ("reason" in m) == (m["status"] == "offline")
        assert all(("reason" in x) == (x["state"] == "offline") for x in m.get("machines", []))
        assert m["status"] in {"ready", "loadable", "busy", "offline"}
    return {m["id"]: m for m in out["data"]}, out["sources"]


def statuses(env):
    return {i: m["status"] for i, m in catalog(env)[0].items()}


def test_models_needs_the_key(env):
    all_up(env)
    assert call(env.port, "GET", "/v1/models")[0] == 401
    assert not env.nine.requests and not env.muse.requests


def test_merges_three_sources(env):
    all_up(env)
    models, sources = catalog(env)
    got = {i: (m["kind"], m["endpoint"], m["status"]) for i, m in models.items()}
    assert got["cx/gpt-6-sol"] == ("chat", "/v1/chat/completions", "ready")
    assert got["cx/gpt-image-2"] == ("image", "/v1/images/generations", "ready")
    assert got["cx/transcribe"] == ("stt", "/v1/audio/transcriptions", "ready")
    assert got["x/tts-1"] == ("tts", "/v1/audio/speech", "ready")
    assert got["x/embed-1"] == ("embedding", "/v1/embeddings", "ready")
    assert got["muse-spark"] == ("chat", "/v1/chat/completions", "ready")
    assert got["muse-video"] == ("video", "/v1/videos", "ready")
    assert got["flow-image"] == ("image", "/v1/images/generations", "ready")
    assert got["d3"] == ("decision", "/v1/systemone", "ready")
    assert sources == {"9router": "ready", "muse-studio": "ready", "hub": "ready"}
    listed = next(r for r in env.muse.requests if r.path == "/v1/models")
    assert listed.headers["authorization"] == f"Bearer {MUSE_KEY}"
    assert all("authorization" not in r.headers for r in env.nine.requests)


def test_every_endpoint_is_served(env, monkeypatch):
    all_up(env)
    env.nc.rows.append(FakeNC.row("muq-eval", "ready", actions=["score"]))
    env.nc.install(monkeypatch)
    models = catalog(env)[0]
    assert models["muq-eval"]["endpoint"] == "/v1/jobs"
    for up in (env.nine, env.muse):
        for endpoint in router.ENDPOINTS.values():
            up.on("POST", endpoint, body={"ok": 1})
    for m in models.values():
        ok = 202 if m["endpoint"] == "/v1/jobs" else 200
        assert call(env.port, "POST", m["endpoint"], {"model": m["id"]}, AUTH)[0] == ok, m
    assert env.nc.sent  # d3's endpoint reached d3


@pytest.mark.parametrize("state", ["loadable", "busy", "offline"])
def test_d3_status_comes_from_registry(env, state):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("d3", state)]
    assert statuses(env)["d3"] == state


def test_d3_best_of_several_machines_and_stale_is_offline(env):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("d3", "loadable", "a"), FakeNC.row("d3", "ready", "b", age=99),
                      FakeNC.row("d3", "busy", "c")]
    assert statuses(env)["d3"] == "busy"


def test_hub_models_are_listed_with_the_job_endpoint(env):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("muq-eval", "loadable"), FakeNC.row("d3", "ready")]
    models, sources = catalog(env)
    assert models["muq-eval"] == {"id": "muq-eval", "object": "model", "kind": "local", "status": "loadable",
                                  "endpoint": "/v1/jobs",
                                  "machines": [{"machine": "m1", "state": "loadable", "vram_total_mb": None, "vram_free_mb": None, "device": None,
                                                "vram_mb": None}]}
    assert models["d3"]["endpoint"] == "/v1/systemone" and sources["hub"] == "ready"


def test_one_hub_model_on_two_machines_shows_the_best_state_once(env):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("muq-eval", "offline", "a"), FakeNC.row("muq-eval", "ready", "b")]
    code, _, raw = call(env.port, "GET", "/v1/models", None, AUTH)
    assert [(m["id"], m["status"]) for m in json.loads(raw)["data"] if m["id"] == "muq-eval"] == [("muq-eval", "ready")]


def test_no_idle_image_account_is_busy(env):
    all_up(env, ready={**READY, "idle_image_accounts": 0})
    s = statuses(env)
    assert (s["muse-image"], s["muse-image-2.0"], s["muse-video"], s["muse-spark"]) == ("busy", "busy", "ready", "ready")
    assert s["flow-image"] == "ready"


def test_no_idle_video_account_is_busy(env):
    all_up(env, ready={**READY, "idle_video_accounts": 0})
    s = statuses(env)
    assert (s["muse-video"], s["muse-video-2.0"], s["muse-image"]) == ("busy", "busy", "ready")


def test_no_account_makes_muse_offline(env):
    all_up(env, ready={"status": "no_account", "idle_image_accounts": 0, "idle_video_accounts": 0})
    s = statuses(env)
    assert {s[i] for i in MUSE_IDS if i.startswith("muse-")} == {"offline"} and s["flow-image"] == "ready"


def test_flow_without_profiles_is_offline(env):
    all_up(env, profiles=())
    s = statuses(env)
    assert (s["flow-image"], s["flow-video"], s["muse-spark"]) == ("offline", "offline", "ready")


def test_9router_down(env, monkeypatch):
    all_up(env)
    monkeypatch.setattr(router, "NINE_URL", "http://127.0.0.1:1")
    models, sources = catalog(env)
    assert "muse-spark" in models and "d3" in models and not any(i.startswith("cx/") for i in models)
    assert sources == {"9router": "offline", "muse-studio": "ready", "hub": "ready"}


def test_one_failing_9router_list_keeps_the_others(env):
    all_up(env)
    env.nine.on("GET", "/v1/models/tts", status=500)
    models, sources = catalog(env)
    assert "x/tts-1" not in models and "cx/gpt-6-sol" in models and sources["9router"] == "ready"


def test_nats_down(env, monkeypatch):
    all_up(env)
    monkeypatch.setattr(core, "connect", FakeNC(never=True).connect)
    monkeypatch.setattr(d3_gateway, "CONNECT_TIMEOUT", 0.3)
    models, sources = catalog(env)
    assert "muse-spark" in models and "cx/gpt-6-sol" in models and "d3" not in models
    assert sources == {"9router": "ready", "muse-studio": "ready", "hub": "offline"}


def test_everything_down(env, monkeypatch):
    monkeypatch.setattr(router, "NINE_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(router, "MUSE_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(core, "connect", FakeNC(never=True).connect)
    monkeypatch.setattr(d3_gateway, "CONNECT_TIMEOUT", 0.3)
    models, sources = catalog(env)
    assert models == {} and sources == {"9router": "offline", "muse-studio": "offline", "hub": "offline"}


@pytest.mark.parametrize("bad", [{"status": 200, "body": b"<html>"}, {"status": 401, "body": {}},
                                 {"status": 200, "body": {"nope": 1}}])
def test_unusable_muse_answer_is_offline(env, bad):
    all_up(env)
    env.muse.on("GET", "/v1/models", **bad)
    models, sources = catalog(env)
    assert sources["muse-studio"] == "offline" and "muse-spark" not in models


def test_sources_are_asked_in_parallel_with_a_deadline(env, monkeypatch):
    all_up(env)
    monkeypatch.setattr(router, "PROBE_TIMEOUT", 1.5)
    for path in NINE_LISTS:
        env.nine.on("GET", path, delay=4, body={"data": []})
    env.muse.on("GET", "/readyz", delay=1, body=READY)
    started = time.monotonic()
    sources = catalog(env)[1]
    assert time.monotonic() - started < 3 and sources["9router"] == "offline" and sources["muse-studio"] == "ready"


def muse_lists(env):
    return sum(r.path == "/v1/models" for r in env.muse.requests)


def test_muse_list_is_asked_once_in_5_minutes(env):
    all_up(env)
    first, second = catalog(env)[0], catalog(env)[0]
    assert muse_lists(env) == 1 and first == second
    assert router.MUSE_CACHE_TTL == 300


def test_muse_list_is_asked_again_after_ttl(env, monkeypatch):
    all_up(env)
    monkeypatch.setattr(router, "MUSE_CACHE_TTL", 0)
    catalog(env)
    catalog(env)
    assert muse_lists(env) == 2


def test_muse_failure_is_not_cached(env):
    all_up(env)
    env.muse.on("GET", "/v1/models", status=500)
    assert "muse-spark" not in catalog(env)[0]
    muse_up(env)
    assert "muse-spark" in catalog(env)[0] and muse_lists(env) == 2


def test_cached_muse_models_are_hidden_while_muse_is_down(env, monkeypatch):
    all_up(env)
    catalog(env)
    monkeypatch.setattr(router, "MUSE_URL", "http://127.0.0.1:1")
    models, sources = catalog(env)
    assert "muse-spark" not in models and sources["muse-studio"] == "offline"


# ---- why a model is offline ----

NO_ACCOUNT = {"status": "no_account", "idle_image_accounts": 0, "idle_video_accounts": 0}


def reasons(env):
    return {i: m.get("reason") for i, m in catalog(env)[0].items()}


@pytest.mark.parametrize("sent,shown", [
    ({"reason": "proxy_failed"}, "proxy_failed"), ({"reason": "no_account"}, "no_account"),
    ({"reason": "new_code"}, "new_code"), ({}, "no_account"),  # {}: an older muse-studio
    ({"reason": "http://user:pw@10.0.0.1:8080"}, "no_account"), ({"reason": "x" * 41}, "no_account"),
    ({"reason": "bad\n"}, "no_account"), ({"reason": ["proxy_failed"]}, "no_account"), ({"reason": None}, "no_account")])
def test_muse_offline_reason_is_only_a_short_code(env, sent, shown):
    all_up(env, ready={**NO_ACCOUNT, **sent})
    r = reasons(env)
    assert {r[i] for i in MUSE_IDS if i.startswith("muse-")} == {shown}
    assert r["flow-image"] is None and r["cx/gpt-6-sol"] is None and r["d3"] is None


def test_flow_without_profiles_says_no_profile(env):
    all_up(env, profiles=())
    r = reasons(env)
    assert (r["flow-image"], r["flow-video"], r["muse-spark"]) == ("no_profile", "no_profile", None)


ERROR_TEXT = "http://127.0.0.1:18611 refused, key abc"


def bridge_down(env):
    all_up(env)
    env.muse.on("GET", "/v1/models", body={"data": [
        {"id": i, "object": "model", **({"profiles": [], "profiles_error": ERROR_TEXT} if i.startswith("flow-") else {})}
        for i in MUSE_IDS]})


def test_flow_with_unreachable_bridge_says_bridge_down(env):
    bridge_down(env)
    models = catalog(env)[0]
    assert (models["flow-image"]["reason"], models["flow-video"]["reason"]) == ("bridge_down", "bridge_down")
    assert ERROR_TEXT not in json.dumps(models)


def test_muse_list_with_profiles_error_is_kept_30_seconds(env):
    bridge_down(env)
    catalog(env)
    catalog(env)
    assert muse_lists(env) == 1
    router._muse_cache = (router._muse_cache[0] - 31, router._muse_cache[1])
    muse_up(env)
    assert catalog(env)[0]["flow-image"]["status"] == "ready" and muse_lists(env) == 2
    router._muse_cache = (router._muse_cache[0] - 31, router._muse_cache[1])
    catalog(env)
    assert muse_lists(env) == 2  # a good list is still kept 5 minutes


def test_each_offline_machine_says_why(env):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("muq-eval", "ready", "a", age=99), FakeNC.row("muq-eval", "offline", "b"),
                      FakeNC.row("muq-eval", "ready", "c")]
    m = catalog(env)[0]["muq-eval"]
    assert [x.get("reason") for x in m["machines"]] == ["no_heartbeat", "stopped", None] and "reason" not in m


@pytest.mark.parametrize("rows,why", [([("offline", 1)], "stopped"), ([("ready", 99)], "no_heartbeat"),
                                      ([("offline", 99)], "no_heartbeat"), ([("ready", 99), ("offline", 1)], "stopped")])
def test_reason_of_a_model_with_no_live_machine(env, rows, why):
    all_up(env)
    env.nc.rows[:] = [FakeNC.row("muq-eval", state, f"m{i}", age=age) for i, (state, age) in enumerate(rows)]
    assert catalog(env)[0]["muq-eval"]["reason"] == why


# ---- /health ----

def test_health_adds_vram_and_device_and_keeps_the_old_fields(env):
    env.nc.rows[:] = [FakeNC.row("d3", "ready", "old"),
                      {**FakeNC.row("muq-eval", "busy", "new"), "vram_total_mb": 16380, "vram_free_mb": 4100,
                       "device": "cuda"}]
    code, _, raw = call(env.port, "GET", "/health")
    old, new = json.loads(raw)["registry"]
    assert code == 200
    assert old == {"machine": "old", "capability": "d3", "state": "ready", "age": env.nc.rows[0]["age"],
                   "vram_total_mb": None, "vram_free_mb": None, "device": None}
    assert (new["state"], new["vram_total_mb"], new["vram_free_mb"], new["device"]) == ("busy", 16380, 4100, "cuda")
    assert set(new) == set(old)
