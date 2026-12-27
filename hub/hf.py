"""What a Hugging Face link turns into: how the hub could run it, which files, how much memory, under which license.

Only repository, branch and file name are taken from what the user pasted; every URL is built here. Everything that
comes back is untrusted: sizes, names and counts are checked before they are used.
"""
import http.client, json, math, re, struct, time
from urllib.parse import quote, unquote, urlsplit

from hub import fetch

LIMIT = 14.0  # seconds for one inspect: the page is promised an answer within 15
REMEMBER = 300  # seconds an answer of Hugging Face is kept
ANSWER_MAX = 8 * 2**20
CHUNK, HEADER_MAX = 65536, 8 * 2**20  # a GGUF header is read in ranges, never further than this
CONTEXT, CONTEXT_RANGE = 8192, range(512, 262145)
OVERHEAD = 500  # MB for computing
LOADERS = re.compile(r"(^|/)(modeling|configuration|tokenization|processing|image_processing)_[^/]*\.py$")
SPLIT = re.compile(r"(?i)(.*)-(\d{5})-of-(\d{5})\.gguf")
QUANT = re.compile(r"(?i)(?<![a-z0-9])(i?q\d+(?:_[a-z0-9]+)*|bf16|fp16|f16|f32)(?![a-z0-9])")
OPEN_LICENSES = {"apache-2.0", "mit", "bsd", "bsd-2-clause", "bsd-3-clause", "isc", "unlicense", "cc0-1.0",
                 "cc-by-4.0", "cc-by-sa-4.0", "mpl-2.0", "gpl-3.0", "lgpl-3.0", "agpl-3.0", "artistic-2.0", "zlib"}
LANGUAGE_TASKS = {"text-generation", "image-text-to-text", "feature-extraction", "sentence-similarity"}
# GGUF value types with a fixed size -> struct format
FIXED = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
_cache = {}  # key -> (until, value)


class HfError(Exception):
    """reason: "bad_source", "bad_request", "repo_not_found", "unsafe_file", "hf_unreachable"
    or "hf_rate_limited"."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason, self.message = reason, message


def parse(source):
    """owner/name or a huggingface.co link -> (repo, branch or commit, file or None). Nothing else is accepted."""
    bad = HfError("bad_source", "give owner/name or a link to a model on https://huggingface.co")
    if not isinstance(source, str) or not 0 < len(source) <= 1000:
        raise bad
    text = source.strip()
    parts = text.split("/")
    branch, file = "main", None
    if "://" in text:
        try:
            url = urlsplit(text)
        except ValueError:
            raise bad from None
        if url.scheme != "https" or url.netloc.lower() != "huggingface.co":
            raise bad
        parts = [unquote(p) for p in url.path.strip("/").split("/")]
        if len(parts) == 4 and parts[2] == "tree":
            branch = parts[3]
        elif len(parts) >= 5 and parts[2] in ("blob", "resolve"):
            branch, file = parts[3], "/".join(parts[4:])
        elif len(parts) != 2:
            raise bad
        parts = parts[:2]
    repo = "/".join(parts)
    if (len(parts) != 2 or ".." in repo + branch or not fetch.REPO.fullmatch(repo)
            or not re.fullmatch(r"[\w][\w./-]{0,199}", branch, re.A)):
        raise bad
    return repo, branch, file


def inspect(source, context=None, token=None, recipes=()):
    """-> everything POST /v1/admin/models/inspect says, but the per-machine tables. No weights are downloaded.

    recipes: the recipe.json contents. Each option is {"file", "quant", "files": [{"path", "bytes", "sha256"}],
    "main", "mmproj", "download_bytes", "vram_mb", "selected"}; "selected" is set by select().
    """
    if context is not None and (type(context) is not int or context not in CONTEXT_RANGE):
        raise HfError("bad_request", f"context must be {CONTEXT_RANGE.start} to {CONTEXT_RANGE.stop - 1}")
    repo, branch, file = parse(source)
    recipe = _recipe_of(repo, recipes)
    if recipe:
        return _from_recipe(recipe, file)
    deadline = time.monotonic() + LIMIT
    info = _info(repo, branch, token, deadline)
    repo = info["id"] or repo  # the new name of a renamed repo
    recipe = _recipe_of(repo, recipes)
    if recipe:
        return _from_recipe(recipe, file)
    if info["private"]:
        raise _not_found()
    result = {"repo": repo, "commit": info["sha"], "author": info["author"] or repo.split("/")[0], "file": file,
              "runner": None, "recipe": None, "kind": _kind(info), "unsupported": None, "gated": info["gated"],
              "access": not info["gated"] or bool(token), "license": _license(info["license"], repo),
              "suggested_name": None, "context": None, "context_max": None, "options": [], "gguf_repos": []}
    options = _options(info["files"])
    if not options:
        _unsupported(result, info, token, deadline)
        return result
    header = {}
    if result["access"]:
        header, refused = _header(repo, info["sha"], options[0]["main"], token, deadline)
        result["access"] = not refused
    context_max = info["context_length"] or _number(header, "context_length", 10**9)
    context = context or max(CONTEXT_RANGE.start, min(CONTEXT, context_max or CONTEXT))
    # ponytail: one header stands for every quantisation; a repo mixing architectures would need one each
    cache_bytes = _context_bytes(header, context)
    for option in options:
        extra = cache_bytes
        if extra is None:  # a header that does not say: 15 % of the model file
            extra = 0.15 * sum(f["bytes"] for f in option["files"] if f["path"] != option["mmproj"])
        option["vram_mb"] = math.ceil((option["download_bytes"] + extra) / 2**20) + OVERHEAD
    result.update(runner="llama", context=context, context_max=context_max, options=options,
                  suggested_name=_name(options[0]["main"]))
    return result


def select(result, fits):
    """Mark the preselected option and name the model after it. fits(option) -> "gpu", "cpu" or None."""
    options = result["options"]
    for option in options:
        option["selected"] = False
    if result["recipe"]:
        options[0]["selected"] = True
        return result
    chosen = next((o for o in options if any(
        f["path"] == result["file"] != o["mmproj"] for f in o["files"])), None)
    if not chosen:
        sixteen_bit = ("F16", "FP16", "BF16", "F32")
        pool = [o for o in options if o["quant"] not in sixteen_bit] or options
        kinds = {o["main"]: fits(o) for o in pool}
        gpu = [o for o in pool if kinds[o["main"]] == "gpu"]
        cpu = sorted((o for o in pool if kinds[o["main"]] == "cpu"), key=lambda o: o["download_bytes"])
        if gpu:
            chosen = max(gpu, key=lambda o: o["download_bytes"])
        elif cpu:
            chosen = next((o for o in cpu if o["quant"] == "Q4_K_M"), cpu[0])
    if chosen:
        chosen["selected"] = True
        result["suggested_name"] = _name(chosen["main"])
    return result


# Hugging Face

def _get(path, token, deadline, headers=None, limit=None):
    """GET https://huggingface.co<path> -> (status, at most limit + 1 bytes), within the deadline."""
    limit = ANSWER_MAX if limit is None else limit
    silent = HfError("hf_unreachable", "Hugging Face or the network did not answer in time")
    left = deadline - time.monotonic()
    if left <= 0:
        raise silent
    try:
        with fetch.open_url(fetch.HOST + path, token, headers, timeout=left) as response:
            body = bytearray()
            while response.status in (200, 206) and len(body) <= limit:
                block = response.read1(min(CHUNK, limit + 1 - len(body)))
                if not block:
                    break
                body += block
                if time.monotonic() > deadline:
                    raise silent
            return response.status, bytes(body)
    except fetch.FetchError as error:
        raise HfError("hf_unreachable", error.message) from None
    except (OSError, http.client.HTTPException, ValueError):
        raise silent from None


def _not_found():
    return HfError("repo_not_found", "there is no such public repository: it does not exist, or it is private")


def _api(path, token, deadline):
    status, body = _get(path, token, deadline)
    if status == 401 and token:  # a token that was revoked must not hide public repositories
        status, body = _get(path, None, deadline)
    if status in (401, 403, 404):
        raise _not_found()
    if status == 429:
        raise HfError("hf_rate_limited", "Hugging Face refuses more requests for now; try again in a few minutes")
    odd = HfError("hf_unreachable", f"Hugging Face gave an answer the hub cannot read ({status})")
    if status != 200 or len(body) > ANSWER_MAX:
        raise odd
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise odd from None


def _remembered(key):
    until, value = _cache.get(key, (0, None))
    return value if until > time.monotonic() else None


def _remember(key, value):
    if len(_cache) >= 128:
        _cache.clear()
    _cache[key] = time.monotonic() + REMEMBER, value


def _text(value):
    return value[:200] if isinstance(value, str) and value else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _size(value):
    return value if type(value) is int and 0 < value < 2**50 else None


def _info(repo, branch, token, deadline):
    """The model info, reduced to typed fields."""
    key = ("info", repo.lower(), branch, token)
    info = _remembered(key)
    if info:
        return info
    data = _api(f"/api/models/{repo}/revision/{quote(branch, safe='')}?blobs=true", token, deadline)
    data = _dict(data)
    sha, siblings = data.get("sha"), data.get("siblings")
    if not isinstance(sha, str) or not fetch.COMMIT.fullmatch(sha) or not isinstance(siblings, list):
        raise HfError("hf_unreachable", "Hugging Face gave an answer the hub cannot read")
    files = {}  # path -> (bytes, sha256 or None)
    for s in siblings[:20000]:
        s = _dict(s)
        name, size, digest = s.get("rfilename"), _size(s.get("size")), _dict(s.get("lfs")).get("sha256")
        if isinstance(name, str) and size:
            ok = isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)
            files[name] = size, digest if ok else None
    card, config, gguf = _dict(data.get("cardData")), _dict(data.get("config")), _dict(data.get("gguf"))
    licenses = card.get("license")
    licenses = licenses if isinstance(licenses, list) else [licenses]
    licenses += [t[8:] for t in _list(data.get("tags")) if isinstance(t, str) and t.startswith("license:")]
    name = data.get("id")
    info = {
        "id": name if isinstance(name, str) and fetch.REPO.fullmatch(name) and ".." not in name else None,
        "sha": sha, "files": files, "author": _text(data.get("author")), "private": data.get("private") is True,
        "gated": data.get("gated") not in (False, None), "pipeline": _text(data.get("pipeline_tag")),
        "license": next((_text(x) for x in licenses if _text(x)), None),
        "architecture": _text(gguf.get("architecture")),
        "context_length": _size(gguf.get("context_length")), "model_type": _text(config.get("model_type")),
        "architectures": [a for a in _list(config.get("architectures")) if isinstance(a, str)],
        "auto_map": _dict(config.get("auto_map"))}
    _remember(key, info)
    _remember(("info", repo.lower(), sha, token), info)  # the install reads the commit that was looked at
    return info


def _kind(info):
    arch = info["architecture"] or ""
    embeds = info["pipeline"] in ("feature-extraction", "sentence-similarity")
    return "embedding" if embeds or "bert" in arch else "chat"


def _license(license, repo, commercial=None):
    if commercial is False or (license and "nc" in re.split(r"[-_.]", license.lower())):
        warning = "non_commercial"
    elif not license:
        warning = "missing"
    else:
        warning = None if license.lower() in OPEN_LICENSES else "custom"
    return {"id": license, "warning": warning, "url": f"{fetch.HOST}/{repo}"}


def _unsupported(result, info, token, deadline):
    """A repository without a GGUF the hub can install: point to its GGUF conversions, or say why not."""
    repo = result["repo"]
    language = (info["pipeline"] in LANGUAGE_TASKS
                or any(a.endswith("ForCausalLM") for a in info["architectures"])
                or "AutoModelForCausalLM" in info["auto_map"])
    if language:
        found = _api(f"/api/models?filter=base_model:quantized:{repo}&filter=gguf&sort=downloads&limit=10",
                     token, deadline)
        result["gguf_repos"] = [
            m["id"] for m in _list(found)[:10] if isinstance(m, dict) and not m.get("private")
            and isinstance(m.get("id"), str) and fetch.REPO.fullmatch(m["id"]) and m["id"] != repo]
    kind = info["pipeline"] or info["model_type"] or None
    what = kind or "unknown"
    if result["gguf_repos"]:
        reason, message = "use_gguf", "this format cannot run yet; choose one of its GGUF versions"
    elif info["auto_map"] or any(LOADERS.search(name) for name in info["files"]):
        reason = "needs_code"
        message = f"this {what} model needs code from its author, and the hub never runs code from a repository"
    else:
        reason, message = "unknown_type", f"{what} models are not supported yet"
    result["unsupported"] = {"reason": reason, "type": kind, "message": message}


# Files

def _options(files):
    """The installable GGUF choices, smallest first: split files are one choice, a projector goes with each."""
    models, projectors, groups = {}, [], {}
    for path, (size, sha) in files.items():
        base = path.rsplit("/", 1)[-1].lower()
        if not base.endswith(".gguf"):
            continue
        if "mmproj" in base:
            if sha:
                projectors.append((path, size, sha))
        elif not (base.startswith("imatrix") or base.endswith(".imatrix.gguf")):
            split = SPLIT.fullmatch(path)
            key, number, count = (split[1], int(split[2]), int(split[3])) if split else (path, 1, 1)
            groups.setdefault((key, count), {})[number] = path, size, sha
    sixteen = [p for p in projectors if re.search(r"(?i)(?<![a-z0-9])fp?16", p[0].rsplit("/", 1)[-1])]
    projector = min(sixteen or projectors, key=lambda p: p[1], default=None)
    for (_, count), parts in groups.items():
        if len(parts) != count or set(parts) != set(range(1, count + 1)) or not all(p[2] for p in parts.values()):
            continue  # a part or a hash is missing
        chosen = [parts[i] for i in range(1, count + 1)] + ([projector] if projector else [])
        main = chosen[0][0]
        try:
            fetch.check_paths([path for path, _, _ in chosen])
        except fetch.FetchError as error:
            raise HfError("unsafe_file", error.message) from None
        quant = QUANT.findall(main.rsplit("/", 1)[-1][:-5])
        models[main] = {
            "file": main, "quant": quant[-1].upper().replace("FP16", "F16") if quant else None,
            "files": [{"path": p, "bytes": b, "sha256": s} for p, b, s in chosen], "main": main,
            "mmproj": projector[0] if projector else None, "download_bytes": sum(b for _, b, _ in chosen),
            "vram_mb": 0, "selected": False}
    return sorted(models.values(), key=lambda o: (o["download_bytes"], o["main"]))


def _name(path):
    """The suggested model name: the file name without .gguf and the part number."""
    stem = re.sub(r"(?i)(-\d{5}-of-\d{5})?\.gguf$", "", path.rsplit("/", 1)[-1])
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:48].rstrip("-")


def _recipe_of(repo, recipes):
    return next((r for r in recipes if r["repo"].lower() == repo.lower()), None)


def _from_recipe(recipe, file):
    """A recipe was written by us: its own numbers count, and Hugging Face is not asked."""
    try:
        for source in {f["repo"] for f in recipe["files"]}:
            fetch.check_paths([f["path"] for f in recipe["files"] if f["repo"] == source])
    except fetch.FetchError as error:
        raise HfError("unsafe_file", error.message) from None
    repo = recipe["repo"]
    option = {"file": None, "quant": None, "files": recipe["files"], "main": None, "mmproj": None,
              "download_bytes": sum(f["bytes"] for f in recipe["files"]), "vram_mb": recipe["vram_mb"],
              "selected": True}
    return {"repo": repo, "commit": recipe["commit"], "author": repo.split("/")[0], "file": file,
            "runner": "recipe", "recipe": recipe["name"], "gpu": recipe["gpu"], "kind": recipe["kind"],
            "unsupported": None, "gated": False, "access": True,
            "license": _license(recipe.get("license"), repo, recipe.get("commercial")),
            "suggested_name": recipe["name"], "context": None, "context_max": None, "options": [option],
            "gguf_repos": []}


# GGUF header

def _header(repo, commit, path, token, deadline):
    """The key/value metadata up to the tokenizer -> (dict, access was refused). A header that cannot be read,
    for whatever reason, gives what was understood until then."""
    key = ("header", repo, commit, path, token)  # what one token may read says nothing about another
    header = _remembered(key)
    if header is not None:
        return header, False
    url = f"/{repo}/resolve/{commit}/{quote(path)}"
    refused = []

    def more(offset):
        headers = {"Range": f"bytes={offset}-{offset + CHUNK - 1}"}
        try:
            status, body = _get(url, token, deadline, headers, CHUNK)
        except HfError:
            return b""
        if status in (401, 403):
            refused.append(status)
        return body[:CHUNK] if status == 206 or (status == 200 and not offset) else b""

    header = _parse_gguf(more)
    if header:  # a failed read is tried again next time
        _remember(key, header)
    return header, bool(refused)


def _parse_gguf(more):
    """Read GGUF metadata; more(offset) returns the bytes that start there, b"" when there are none."""
    data, pos, found = bytearray(), 0, {}

    def take(n):
        nonlocal pos
        if n > HEADER_MAX - pos:  # before anything is fetched or allocated
            raise ValueError("header too long")
        while len(data) < pos + n:
            block = more(len(data))
            if not block:
                raise ValueError("header ends early")
            data.extend(block)
        pos += n
        return bytes(data[pos - n:pos])

    def number(fmt):
        return struct.unpack(fmt, take(struct.calcsize(fmt)))[0]

    def string():
        return take(number("<Q")).decode("utf-8", "replace")

    def value(kind):
        if kind in FIXED:
            return number(FIXED[kind])
        if kind == 8:
            return string()
        if kind != 9:
            raise ValueError("unknown value type")
        item, count = number("<I"), number("<Q")
        if item == 8 and count <= HEADER_MAX // 8:
            for _ in range(count):
                take(number("<Q"))
            return None
        if item not in FIXED:  # an array of arrays, or more strings than could fit
            raise ValueError("unusable array")
        size = struct.calcsize(FIXED[item])
        block = take(count * size)
        return list(struct.unpack(f"<{count}{FIXED[item][1]}", block)) if count <= 4096 else None

    try:
        if take(4) != b"GGUF" or number("<I") not in (2, 3):
            return found
        number("<Q")  # tensors
        for _ in range(min(number("<Q"), 100_000)):
            key = string()
            if key.startswith("tokenizer."):  # megabytes of words follow
                break
            found[key] = value(number("<I"))
    except ValueError:
        pass
    return found


def _number(header, name, most):
    """header["<architecture>.<name>"] as a whole number from 1 to `most`, or None."""
    value = header.get(f"{header.get('general.architecture')}.{name}")
    return value if type(value) is int and 0 < value <= most else None


def _context_bytes(header, context):
    """context x layers x head_count_kv x (key_length + value_length) x 2, or None when the header does not say."""
    layers = _number(header, "block_count", 4096)
    kv = header.get(f"{header.get('general.architecture')}.attention.head_count_kv")
    if isinstance(kv, list):  # per layer
        if not all(type(n) is int and 0 <= n <= 4096 for n in kv):
            return None
        heads_kv = sum(kv)
    else:
        kv = _number(header, "attention.head_count_kv", 4096)
        heads_kv = kv * layers if kv and layers else None
    heads = _number(header, "attention.head_count", 4096)
    embedding = _number(header, "embedding_length", 10**6)
    each = embedding // heads if embedding and heads else None
    key = _number(header, "attention.key_length", 10**6) or each
    val = _number(header, "attention.value_length", 10**6) or each
    return context * heads_kv * (key + val) * 2 if heads_kv and key and val else None
