"""hub/hf.py: what a Hugging Face link turns into. The answers in tests/data/hf are real public ones (each file says
which repo and commit); the fake of test_fetch serves them on 127.0.0.1."""
import json, math, struct, time
from pathlib import Path

import pytest

from hub import hf, placement
from test_fetch import CDN, TOKEN, hf_server  # noqa: F401 (hf_server is a fixture)
from test_placement import machine

DATA = Path(__file__).parent / "data" / "hf"
MB = 2**20


def fixture(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def no_memory():
    hf._cache.clear()


@pytest.fixture
def serve(hf_server):
    """serve(name) publishes one saved repo: its info (by branch and by commit), search and header."""
    def add(name, body=None, head=None):
        saved = fixture(name)
        body, repo = body or saved["body"], saved["repo"]
        answer = 200, {}, json.dumps(body).encode()
        for rev in ("main", saved["commit"]):
            hf_server.routes["huggingface.co", f"/api/models/{repo}/revision/{rev}?blobs=true"] = answer
        search = DATA / f"{name}.search.json"
        if search.is_file():
            found = json.loads(search.read_text(encoding="utf-8"))
            hf_server.routes["huggingface.co", found["url"]] = 200, {}, json.dumps(found["body"]).encode()
        if head is None and (DATA / f"{name}.gguf-head").is_file():
            head = (DATA / f"{name}.gguf-head").read_bytes()
        if head is not None:
            for s in body["siblings"]:
                if isinstance(s, dict) and str(s.get("rfilename")).endswith(".gguf"):
                    path = f"/{repo}/resolve/{saved['commit']}/{s['rfilename']}"
                    hf_server.routes["huggingface.co", path] = 302, {"Location": f"{CDN}/head/{name}"}, b""
            hf_server.routes["us.aws.cdn.hf.co", f"/head/{name}"] = lambda h: hf_server.ranged(head, h)
        return repo
    add.server = hf_server
    return add


def link(repo, more=""):
    return f"https://huggingface.co/{repo}{more}"


def look(serve, name, **kw):
    return hf.inspect(link(serve(name)), **kw)


def by_quant(result):
    return {o["quant"]: o for o in result["options"]}


def chosen(result, *machines):
    def fits(option):
        model = {**option, "runner": result["runner"], "gpu": result.get("gpu")}
        return placement.fits(placement.place(model, machines, []))
    picked = [o["quant"] for o in hf.select(result, fits)["options"] if o["selected"]]
    assert len(picked) <= 1
    return picked[0] if picked else None


def refused(source, **kw):
    with pytest.raises(hf.HfError) as e:
        hf.inspect(source, **kw)
    return e.value


# The link

@pytest.mark.parametrize("source,expected", [
    ("Qwen/Qwen3-8B-GGUF", ("Qwen/Qwen3-8B-GGUF", "main", None)),
    (" https://huggingface.co/Qwen/Qwen3-8B-GGUF/ ", ("Qwen/Qwen3-8B-GGUF", "main", None)),
    ("https://huggingface.co/o/n/tree/v1.0", ("o/n", "v1.0", None)),
    ("https://huggingface.co/o/n/tree/refs%2Fpr%2F1", ("o/n", "refs/pr/1", None)),
    ("https://huggingface.co/o/n/blob/main/sub/x%20y.gguf?download=true", ("o/n", "main", "sub/x y.gguf")),
    ("https://huggingface.co/o/n/resolve/main/x.gguf", ("o/n", "main", "x.gguf"))])
def test_what_a_link_says(source, expected):
    assert hf.parse(source) == expected


@pytest.mark.parametrize("source", [
    "http://huggingface.co/o/n", "https://evil.example/o/n", "https://huggingface.co.evil.example/o/n",
    "https://huggingface.co@evil.example/o/n", "https://evil.example@huggingface.co/o/n",
    "https://huggingface.co:444/o/n", "ftp://huggingface.co/o/n", "file://huggingface.co/o/n",
    "https://huggingface.co/o", "https://huggingface.co/datasets/o/n", "https://huggingface.co/o/n/tree",
    "https://huggingface.co/o/n/discussions/1", "o", "o/n/x", "../n", "o/..", "o/n?x=1", "o n/x", "o/n#a",
    "https://huggingface.co/o/n/tree/..", "https://huggingface.co/o%2F../n", "https://[bad/o/n", "", None, 5,
    "o/" + "n" * 200])
def test_anything_else_is_not_a_source_and_is_never_opened(hf_server, source):
    assert refused(source).reason == "bad_source"
    assert not hf_server.log


def test_only_a_url_the_hub_built_itself_is_opened(serve):
    hf.inspect(link(serve("plain"), "?evil=https://evil.example/"))
    assert all(path.startswith(("/api/models/Qwen/", "/Qwen/", "/head/")) and "evil" not in path
               for _, path, _ in serve.server.log)


# Cho biết kết quả trước khi tải

def test_a_gguf_repo_lists_every_quantisation_with_size_and_vram(serve):
    r = look(serve, "plain")
    assert (r["repo"], r["commit"], r["author"]) == ("Qwen/Qwen3-8B-GGUF", fixture("plain")["commit"], "Qwen")
    assert (r["runner"], r["kind"], r["unsupported"], r["gated"], r["access"]) == ("llama", "chat", None, False, True)
    assert r["license"] == {"id": "apache-2.0", "warning": None, "url": link("Qwen/Qwen3-8B-GGUF")}
    assert (r["context"], r["context_max"]) == (8192, 40960)
    assert [o["quant"] for o in r["options"]] == ["Q4_K_M", "Q5_0", "Q5_K_M", "Q6_K", "Q8_0"]
    q4 = by_quant(r)["Q4_K_M"]
    assert (q4["download_bytes"], q4["vram_mb"]) == (5027783488, 6447)  # the example of design.md section 13
    assert q4["main"] == q4["file"] == "Qwen3-8B-Q4_K_M.gguf" and q4["mmproj"] is None
    sha = next(s for s in fixture("plain")["body"]["siblings"] if s["rfilename"] == q4["main"])["lfs"]["sha256"]
    assert q4["files"] == [{"path": "Qwen3-8B-Q4_K_M.gguf", "bytes": 5027783488, "sha256": sha}]
    assert r["suggested_name"] == "qwen3-8b-q4-k-m"


def test_only_the_start_of_a_header_is_read_never_the_weights(serve):
    look(serve, "plain")
    asked = [headers.get("range") for host, _, headers in serve.server.log if host == "us.aws.cdn.hf.co"]
    assert asked == ["bytes=0-65535"]


@pytest.mark.parametrize("machines,quant", [
    ((machine(),), "Q8_0"),                                              # 16 GB: the biggest
    ((machine(gpu=("cuda", 8192)),), "Q5_K_M"),                          # 8 GB: the biggest that fits
    ((machine(gpu=("cuda", 8192)), machine("b")), "Q8_0"),
    ((machine(gpu=None, ram=64000),), "Q4_K_M"),                         # only a CPU: not the biggest
    ((machine(gpu=("cuda", 1000)),), None)])
def test_the_preselected_one_is_the_biggest_that_fits_a_gpu(serve, machines, quant):
    assert chosen(look(serve, "plain"), *machines) == quant


def test_without_q4_k_m_a_cpu_gets_the_smallest_and_sixteen_bit_is_skipped(serve):
    r = look(serve, "embedding")
    assert chosen(r, machine()) == "Q8_0"  # f16 and f32 are bigger
    r["options"] = [o for o in r["options"] if o["quant"] != "Q4_K_M"]
    assert chosen(r, machine(gpu=None)) == "Q2_K"


def test_the_suggested_name_follows_the_preselection(serve):
    r = look(serve, "plain")
    chosen(r, machine())
    assert r["suggested_name"] == "qwen3-8b-q8-0"


def test_parts_of_one_model_are_one_choice(serve):
    r = look(serve, "split")
    q8 = by_quant(r)["Q8_0"]
    assert [f["path"] for f in q8["files"]] == [f"qwen2.5-7b-instruct-q8_0-0000{i}-of-00003.gguf" for i in (1, 2, 3)]
    assert q8["download_bytes"] == 3980069248 + 3942935680 + 175520480
    assert q8["main"] == "qwen2.5-7b-instruct-q8_0-00001-of-00003.gguf"
    assert len(r["options"]) == 9 and by_quant(r)["F16"]["main"].startswith("qwen2.5-7b-instruct-fp16-00001")
    chosen(r, machine())
    assert r["suggested_name"] == "qwen2-5-7b-instruct-q8-0"


def test_a_missing_part_hides_the_choice(serve):
    body = fixture("split")["body"]
    body["siblings"] = [s for s in body["siblings"] if "q8_0-00002" not in s["rfilename"]]
    assert "Q8_0" not in by_quant(hf.inspect(link(serve("split", body))))


def test_a_file_without_a_hash_cannot_be_installed(serve):
    body = fixture("plain")["body"]
    del next(s for s in body["siblings"] if s["rfilename"].endswith("Q8_0.gguf"))["lfs"]
    assert "Q8_0" not in by_quant(hf.inspect(link(serve("plain", body))))


def test_a_vision_model_takes_its_projector_along(serve):
    r = look(serve, "vision")
    assert [o["quant"] for o in r["options"]] == ["Q8_0", "F16"]
    q8 = by_quant(r)["Q8_0"]
    assert q8["mmproj"] == "mmproj-SmolVLM-500M-Instruct-f16.gguf"
    assert [f["path"] for f in q8["files"]] == ["SmolVLM-500M-Instruct-Q8_0.gguf", q8["mmproj"]]
    assert q8["download_bytes"] == 436806912 + 199468800


def test_without_a_16_bit_projector_the_smallest_is_taken_and_imatrix_is_no_choice(serve):
    body = fixture("vision")["body"]
    body["siblings"] = [s for s in body["siblings"] if s["rfilename"] != "mmproj-SmolVLM-500M-Instruct-f16.gguf"]
    body["siblings"].append({"rfilename": "imatrix.gguf", "size": 5, "lfs": {"sha256": "0" * 64}})
    r = hf.inspect(link(serve("vision", body)))
    assert by_quant(r)["Q8_0"]["mmproj"] == "mmproj-SmolVLM-500M-Instruct-Q8_0.gguf"
    assert [o["quant"] for o in r["options"]] == ["Q8_0", "F16"]


def test_an_embedding_model_is_one_and_a_header_without_a_key_gives_15_percent(serve):
    r = look(serve, "embedding")
    assert (r["kind"], r["context"], r["context_max"]) == ("embedding", 2048, 2048)
    q4 = by_quant(r)["Q4_K_M"]  # nomic-bert has no head_count_kv
    assert q4["vram_mb"] == math.ceil(q4["download_bytes"] * 1.15 / MB) + 500


@pytest.mark.parametrize("more", ["/blob/main/Qwen3-8B-Q5_0.gguf", "/resolve/main/Qwen3-8B-Q5_0.gguf?download=true"])
def test_a_link_to_one_file_preselects_that_file(serve, more):
    r = hf.inspect(link(serve("plain"), more))
    assert r["file"] == "Qwen3-8B-Q5_0.gguf" and chosen(r, machine()) == "Q5_0"


def test_a_link_to_a_part_preselects_the_whole(serve):
    r = hf.inspect(link(serve("split"), "/blob/main/qwen2.5-7b-instruct-q4_0-00002-of-00002.gguf"))
    assert chosen(r, machine()) == "Q4_0"


def test_the_context_can_be_changed_and_changes_the_vram(serve):
    repo = serve("plain")
    r = hf.inspect(link(repo), context=16384)
    assert (r["context"], by_quant(r)["Q4_K_M"]["vram_mb"]) == (16384, 6447 + 1152)
    for bad in (511, 262145, "8192", 1.5, True):
        assert refused(link(repo), context=bad).reason == "bad_request"


def test_a_native_language_model_offers_its_gguf_repos_only(serve):
    r = look(serve, "native")
    assert (r["runner"], r["options"], r["unsupported"]["reason"]) == (None, [], "use_gguf")
    assert r["gguf_repos"][0] == "Qwen/Qwen3-8B-GGUF" and len(r["gguf_repos"]) == 10
    assert any("filter=gguf" in path for _, path, _ in serve.server.log)


def test_a_type_the_hub_cannot_run_is_named(serve):
    r = look(serve, "unknown-type")
    assert (r["runner"], r["options"], r["unsupported"]["reason"]) == (None, [], "unknown_type")
    assert "automatic-speech-recognition" in r["unsupported"]["message"]
    assert r["unsupported"]["type"] == "automatic-speech-recognition"


def test_a_recipe_is_recognised_without_asking_hugging_face(hf_server):
    files = [{"repo": "OpenMuQ/MuQ-large", "commit": "c" * 40, "path": "model.pt", "bytes": 1000,
              "sha256": "1" * 64}]
    recipe = {"v": 1, "name": "muq-eval", "title": "MuQ-Eval", "repo": "OpenMuQ/MuQ-Eval", "commit": "b" * 40,
              "kind": "local", "files": files, "vram_mb": 3000, "gpu": ["cuda"], "license": "cc-by-4.0",
              "commercial": False}
    r = hf.inspect("https://huggingface.co/openmuq/muq-eval", recipes=[recipe])
    assert (r["runner"], r["recipe"], r["kind"], r["commit"]) == ("recipe", "muq-eval", "local", "b" * 40)
    assert [(o["vram_mb"], o["download_bytes"], o["files"]) for o in r["options"]] == [(3000, 1000, files)]
    assert r["license"]["warning"] == "non_commercial" and r["gpu"] == ["cuda"]
    assert r["suggested_name"] == "muq-eval" and not hf_server.log
    hf.select(r, lambda option: None)
    assert r["options"][0]["selected"] and r["suggested_name"] == "muq-eval"


@pytest.mark.parametrize("status,reason", [(401, "repo_not_found"), (404, "repo_not_found"),
                                           (429, "hf_rate_limited"), (500, "hf_unreachable")])
def test_what_hugging_face_refuses(hf_server, status, reason):
    hf_server.routes["huggingface.co", "/api/models/o/n/revision/main?blobs=true"] = status, {}, b"{}"
    e = refused("o/n")
    assert e.reason == reason
    if status == 401:
        assert "private" in e.message and "exist" in e.message


def test_a_private_repo_of_the_token_owner_is_refused_too(serve):
    body = {**fixture("plain")["body"], "private": True}
    assert refused(link(serve("plain", body)), token=TOKEN).reason == "repo_not_found"


def test_a_token_hugging_face_no_longer_accepts_does_not_hide_public_repos(serve):
    repo = serve("plain")
    path = f"/api/models/{repo}/revision/main?blobs=true"
    public = serve.server.routes["huggingface.co", path]
    serve.server.routes["huggingface.co", path] = lambda h: (401, {}, b"{}") if h.get("Authorization") else public
    assert hf.inspect(repo, token=TOKEN)["runner"] == "llama"


def test_a_silent_hugging_face_is_given_up_in_time(hf_server, monkeypatch):
    monkeypatch.setattr(hf, "LIMIT", 0.3)
    hf_server.routes["huggingface.co", "/api/models/o/n/revision/main?blobs=true"] = (
        lambda h: time.sleep(1) or (200, {}, b"{}"))
    start = time.monotonic()
    assert refused("o/n").reason == "hf_unreachable"
    assert time.monotonic() - start < 0.9


@pytest.mark.parametrize("body", [b"<html>", b"[]", b"{}", b"[" * 100_000, b'{"sha": "x", "siblings": []}',
                                  b'{"sha": "' + b"a" * 40 + b'", "siblings": 7}'])
def test_an_answer_that_is_not_model_info_does_not_crash(hf_server, body):
    hf_server.routes["huggingface.co", "/api/models/o/n/revision/main?blobs=true"] = 200, {}, body
    assert refused("o/n").reason == "hf_unreachable"


def test_an_answer_too_big_is_not_read(hf_server, monkeypatch):
    monkeypatch.setattr(hf, "ANSWER_MAX", 100)
    hf_server.routes["huggingface.co", "/api/models/o/n/revision/main?blobs=true"] = 200, {}, b" " * 101
    assert refused("o/n").reason == "hf_unreachable"


def test_wrong_types_inside_an_answer_are_left_out(serve):
    body = fixture("plain")["body"]
    body.update(gguf=[1], cardData="x", config=None, pipeline_tag=7, tags=3, author={})
    body["siblings"] += [None, {"rfilename": 4}, {"rfilename": "a.gguf", "size": -1},
                         {"rfilename": "b.gguf", "size": "9"}, {"rfilename": "c.gguf", "size": 10**30}]
    r = hf.inspect(link(serve("plain", body)))
    assert [o["quant"] for o in r["options"]] == ["Q4_K_M", "Q5_0", "Q5_K_M", "Q6_K", "Q8_0"]
    assert (r["author"], r["context_max"]) == ("Qwen", 40960)  # from the header


def gguf(*pairs, count=None, magic=b"GGUF"):
    def string(s):
        return struct.pack("<Q", len(s)) + s.encode()
    out = magic + struct.pack("<IQQ", 3, 0, len(pairs) if count is None else count)
    for key, kind, value in pairs:
        out += string(key) + struct.pack("<I", kind) + (string(value) if kind == 8 else value)
    return out


def u32(key, n):
    return key, 4, struct.pack("<I", n)


ARCH = ("general.architecture", 8, "x")
BASE = (ARCH, u32("x.block_count", 10), u32("x.attention.head_count", 8), u32("x.embedding_length", 800))


def test_key_length_comes_from_the_embedding_and_heads_can_differ_per_layer(serve):
    per_layer = ("x.attention.head_count_kv", 9, struct.pack("<IQ10i", 5, 10, *[2, 4] * 5))
    q4 = by_quant(hf.inspect(link(serve("plain", head=gguf(*BASE, per_layer)))))["Q4_K_M"]
    assert q4["vram_mb"] == math.ceil((q4["download_bytes"] + 8192 * 30 * (100 + 100) * 2) / MB) + 500


@pytest.mark.parametrize("head", [
    b"", b"nope", gguf(magic=b"GGML"), gguf(*BASE, count=2**63),
    gguf(*BASE, ("k", 8, "x"))[:-1],
    gguf()[:16] + struct.pack("<QQ", 1, 2**62),                                        # a key of 4 EiB
    gguf(("a", 9, struct.pack("<IQ", 4, 2**62)), *BASE),                               # a huge number array
    gguf(("a", 9, struct.pack("<IQ", 8, 2**62)), *BASE),                               # a huge string array
    gguf(("a", 9, struct.pack("<IQ", 9, 1) * 50), *BASE),                              # arrays in arrays
    gguf(("a", 99, b""), *BASE),
    gguf(ARCH, u32("x.block_count", 2**32 - 1), u32("x.attention.head_count", 8),
         u32("x.attention.head_count_kv", 8), u32("x.embedding_length", 800))])
def test_a_hostile_header_gives_the_15_percent_estimate(serve, head):
    body = fixture("plain")["body"]
    del body["gguf"]
    q4 = by_quant(hf.inspect(link(serve("plain", body, head=head))))["Q4_K_M"]
    assert q4["vram_mb"] == math.ceil(q4["download_bytes"] * 1.15 / MB) + 500


def test_a_long_header_is_read_in_pieces_up_to_a_limit(serve, monkeypatch):
    monkeypatch.setattr(hf, "HEADER_MAX", 4 * 65536)
    filler = [(f"general.{i}", 8, "y" * 60_000) for i in range(8)]
    hf.inspect(link(serve("plain", head=gguf(*filler, *BASE))))
    asked = [h["range"] for host, _, h in serve.server.log if host == "us.aws.cdn.hf.co"]
    assert asked == [f"bytes={i * 65536}-{(i + 1) * 65536 - 1}" for i in range(4)]


def test_the_answer_is_remembered_for_the_branch_and_the_commit(serve):
    repo = serve("plain")
    commit = hf.inspect(repo)["commit"]
    del serve.server.log[:]
    hf.inspect(repo, context=4096)
    hf.inspect(link(repo, f"/tree/{commit}"))
    assert not serve.server.log
    hf._cache.clear()
    assert hf.inspect(link(repo, f"/tree/{commit}"))["commit"] == commit


def test_a_renamed_repo_is_followed_to_its_new_name(serve):
    repo = serve("plain")
    serve.server.routes["huggingface.co", "/api/models/Old/Name/revision/main?blobs=true"] = (
        307, {"Location": f"/api/models/{repo}/revision/main?blobs=true"}, b"")
    assert hf.inspect("Old/Name")["repo"] == repo


# Không chạy code lạ

def test_a_model_that_needs_its_own_code_is_refused(serve):
    r = look(serve, "needs-code")
    assert (r["runner"], r["options"], r["unsupported"]["reason"]) == (None, [], "needs_code")
    assert "image-text-to-text" in r["unsupported"]["message"] and r["unsupported"]["type"] == "image-text-to-text"


def test_a_loader_script_alone_means_code_too(serve):
    body = fixture("needs-code")["body"]
    body["config"] = {}
    assert hf.inspect(link(serve("needs-code", body)))["unsupported"]["reason"] == "needs_code"


@pytest.mark.parametrize("name", ["../x-Q4_K_M.gguf", "/x.gguf", "a\\x.gguf", "C:x.gguf", "CON.gguf", "a./x.gguf"])
def test_an_unsafe_file_name_refuses_the_whole_repo(serve, name):
    body = fixture("plain")["body"]
    body["siblings"].append({"rfilename": name, "size": 10, "lfs": {"sha256": "0" * 64}})
    assert refused(link(serve("plain", body))).reason == "unsafe_file"


# Giấy phép được nêu trước khi cài

@pytest.mark.parametrize("name,license,warning", [
    ("nolicense", None, "missing"), ("noncommercial", "cc-by-nc-4.0", "non_commercial")])
def test_a_missing_or_non_commercial_license_is_warned_about(serve, name, license, warning):
    r = look(serve, name)
    assert (r["license"]["id"], r["license"]["warning"]) == (license, warning)
    assert r["license"]["url"] == link(fixture(name)["repo"]) and r["author"] == fixture(name)["repo"].split("/")[0]


@pytest.mark.parametrize("license,warning", [
    ("apache-2.0", None), ("mit", None), ("cc-by-nc-sa-4.0", "non_commercial"), ("other", "custom"),
    ("llama3.1", "custom"), ("gemma", "custom"), ("openrail", "custom"), (["mit"], None), ([], "missing")])
def test_how_a_license_is_read(serve, license, warning):
    body = fixture("plain")["body"]
    body.update(cardData={"license": license}, tags=[])
    assert hf.inspect(link(serve("plain", body)))["license"]["warning"] == warning


# Model cần xin quyền

def test_a_gated_model_without_a_token_says_so_and_estimates_from_the_size(serve):
    r = look(serve, "gated-gguf")
    assert (r["gated"], r["access"], r["license"]["warning"]) == (True, False, "custom")
    q4 = r["options"][0]
    assert q4["vram_mb"] == math.ceil((q4["download_bytes"] + 0.15 * 3155051328) / MB) + 500
    assert [host for host, _, _ in serve.server.log] == ["huggingface.co"]


@pytest.mark.parametrize("granted", [True, False])
def test_with_a_token_the_hub_knows_whether_access_was_granted(serve, granted):
    repo = serve("gated-gguf", head=(DATA / "plain.gguf-head").read_bytes())
    if not granted:
        for key in [k for k in serve.server.routes if "/resolve/" in k[1]]:
            serve.server.routes[key] = 403, {}, b"no"
    assert hf.inspect(repo, token=TOKEN)["access"] is granted
    assert all(("authorization" in h) == (host == "huggingface.co") for host, _, h in serve.server.log)


def test_access_granted_to_one_token_says_nothing_about_the_next(serve):
    repo = serve("gated-gguf", head=(DATA / "plain.gguf-head").read_bytes())
    assert hf.inspect(repo, token=TOKEN)["access"] is True
    for key in [k for k in serve.server.routes if "/resolve/" in k[1]]:
        serve.server.routes[key] = 403, {}, b"no"
    assert hf.inspect(repo, token="hf_another")["access"] is False


def test_a_gated_native_model_still_lists_its_gguf_repos(serve):
    r = look(serve, "gated")
    assert (r["gated"], r["access"], r["unsupported"]["reason"]) == (True, False, "use_gguf")
    assert r["gguf_repos"]
