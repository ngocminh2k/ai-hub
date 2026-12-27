"""api-docs: the router serves docs/API.md and docs/openapi.json, keyless, with the address the reader called."""
import json, re, sys
from pathlib import Path

import pytest

from fakes import call, free_port
from test_router import env, error_of  # noqa: F401 (env is a fixture)
import router
from hub import core

PATHS = {"/docs": "text/html; charset=utf-8",
         "/docs.md": "text/markdown; charset=utf-8", "/llms.txt": "text/plain; charset=utf-8",
         "/openapi.json": "application/json"}
MD = """# API của AI Hub

Địa chỉ: http://ai-hub.local:8131 (tên `ai-hub.local`)

| Đường dẫn | Việc |
|---|---|
| `/v1/models` | liệt kê |

```sh
curl http://ai-hub.local:8131/v1/models
```
"""
SPEC = {"openapi": "3.1.0", "info": {"title": "Tiếng Việt", "version": "1"},
        "servers": [{"url": "http://ai-hub.local:8131"}], "paths": {}}


@pytest.fixture
def docs(monkeypatch, tmp_path):
    d = tmp_path / "docs"
    d.mkdir()
    (d / "API.md").write_text(MD, encoding="utf-8-sig")
    (d / "openapi.json").write_text(json.dumps(SPEC, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(router, "DOCS", d)
    return d


def get(env, path, **headers):
    code, got, raw = call(env.port, "GET", path, headers=headers)
    assert int(got["content-length"]) == len(raw)
    return code, got["content-type"], raw.decode("utf-8")


@pytest.mark.parametrize("path,kind", PATHS.items())
def test_docs_need_no_key(env, docs, path, kind):
    code, got, text = get(env, path)
    assert (code, got) == (200, kind)
    assert "Tiếng Việt" in text if path == "/openapi.json" else "Địa chỉ" in text


@pytest.mark.parametrize("path", ["/docs", "/docs?x=1"])
def test_html_page_is_self_contained(env, docs, path):
    _, _, text = get(env, path)
    for part in ('<html lang="vi">', 'charset="utf-8"', 'name="viewport"', "<title>API của AI Hub</title>",
                 "<table>", "<pre>", "prefers-color-scheme: dark"):
        assert part in text
    assert "<script" not in text and "<link" not in text


@pytest.mark.parametrize("path", PATHS)
def test_upstreams_and_hub_down(env, docs, monkeypatch, path):
    async def down():
        raise OSError("no hub")
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(router, "MUSE_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(core, "connect", down)
    assert get(env, path)[0] == 200


@pytest.mark.parametrize("host,base", [(None, "http://127.0.0.1:{port}"),
                                       ("ai-hub.local:8131", "http://ai-hub.local:8131"),
                                       ("evil.example", "http://127.0.0.1:{port}")])
@pytest.mark.parametrize("path", PATHS)
def test_examples_use_the_address_called(env, docs, path, host, base):
    base = base.format(port=env.port)
    text = get(env, path, **({"Host": host} if host else {}))[2]
    assert base in text and "evil.example" not in text
    assert "(tên" in text or path == "/openapi.json"  # the bare name stays
    if path == "/openapi.json":
        assert json.loads(text)["servers"][0]["url"] == base


@pytest.mark.parametrize("name,gone,left", [("API.md", "/docs", "/openapi.json"),
                                            ("openapi.json", "/openapi.json", "/llms.txt")])
def test_missing_file_is_404_for_it_only(env, docs, name, gone, left):
    (docs / name).unlink()
    code, _, text = get(env, gone)
    assert code == 404 and error_of(text)["message"] == "not found: see GET /docs"
    assert get(env, left)[0] == 200
    assert call(env.port, "GET", "/health")[0] == 200


@pytest.mark.parametrize("path", ["/docs"])
def test_without_the_markdown_library_the_text_is_served(env, docs, monkeypatch, path):
    monkeypatch.setitem(sys.modules, "markdown", None)
    code, kind, text = get(env, path)
    assert (code, kind) == (200, "text/plain; charset=utf-8") and "| Đường dẫn | Việc |" in text


@pytest.mark.parametrize("method,path", [("POST", "/"), ("POST", "/docs"), ("GET", "/docs/"), ("GET", "/docs/../x")])
def test_nothing_else_is_served(env, docs, method, path):
    code, _, raw = call(env.port, method, path, b"" if method == "POST" else None)
    assert code == 404 and error_of(raw)["message"] == "not found: see GET /docs"


def test_401_points_at_the_docs(env):
    code, _, raw = call(env.port, "GET", "/v1/models")
    assert code == 401 and error_of(raw)["message"] == "bad or missing router key: see GET /docs"


# ---- the real docs/ stay in step with the router ----

JOB = "0" * 32
D3 = {("POST", "/v1/systemone"), ("GET", "/health")}  # d3_gateway's, not in ROUTES
UI_PATHS = {"/", "/ui/app.js", "/ui/app.css", "/ui/fonts/fonts.css", "/ui/fonts/OFL.txt", "/ui/fonts/a-400.woff2"}
DOC_PATHS = set(PATHS) | UI_PATHS  # served pages and documents, not API: openapi.json need not list them
SERVED = {(m, p) for methods, paths in (
    ("POST", ["/v1/chat/completions", "/v1/responses", "/v1/messages", "/v1/images/generations", "/v1/videos",
              "/v1/images/edits", "/v1/images/tasks", "/v1/files", "/v1/jobs", "/v1/audio/transcriptions",
              "/v1/audio/speech", "/v1/embeddings"]),
    ("GET HEAD", [f"/v1/videos/{JOB}", f"/v1/videos/{JOB}/content", f"/v1/images/tasks/{JOB}",
                  f"/v1/images/tasks/{JOB}/content"]),
    ("GET", ["/v1/media/abc.png", "/v1/models", f"/v1/jobs/{JOB}", "/v1/hub", "/v1/machines", "/v1/queue",
             *DOC_PATHS]),
    ("DELETE", [f"/v1/jobs/{JOB}"]),
    ("PATCH", [f"/v1/admin/machines/{JOB}"]),
    ("POST GET DELETE", ["/v1/admin/invite"]),
    ("POST", ["/v1/admin/login-code", "/v1/login"]),
    ("GET POST", ["/v1/admin/models"]),
    ("POST", ["/v1/admin/models/inspect", "/v1/admin/models/adopt"]),
    ("PATCH DELETE", [f"/v1/admin/models/{JOB}"]),
    ("PUT DELETE", ["/v1/admin/hf-token"]),
    ("GET", ["/v1/admin/services"]),
    ("POST", [f"/v1/admin/services/{JOB}", "/v1/admin/services/flow/check"]),
    ("PUT", ["/v1/admin/services/flow/profiles"]),
) for m in methods.split() for p in paths} | D3


def variants(pattern):
    """One regex per alternative of every (a|b) group."""
    if not (m := re.search(r"\(([^()]*)\)(\?)?", pattern)):
        return [pattern]
    alts = m[1].split("|") + ([""] if m[2] else [])
    return [v for a in alts for v in variants(pattern[:m.start()] + a + pattern[m.end():])]


def test_served_list_matches_routes():
    for methods, pattern, _ in router.ROUTES:
        for v in variants(pattern.pattern):
            for method in methods:
                assert any(m == method and re.fullmatch(v, p) for m, p in SERVED), f"add to SERVED: {method} {v}"
    for method, path in SERVED - D3:
        assert any(method in m and p.fullmatch(path) for m, p, _ in router.ROUTES), f"not served: {method} {path}"


def test_docs_in_sync_with_routes():
    root = Path(__file__).resolve().parent.parent / "docs"
    paths = json.loads((root / "openapi.json").read_text(encoding="utf-8-sig"))["paths"]
    text = (root / "API.md").read_text(encoding="utf-8-sig")

    def sample(template):
        return re.sub(r"\{[^}]*\}", "abc.png" if template.startswith("/v1/media/") else JOB, template)

    documented = {(method.upper(), sample(t)) for t, item in paths.items() for method in item
                  if method in ("get", "head", "post", "put", "patch", "delete", "options")}
    missing = {(m, p) for m, p in SERVED - documented if m != "HEAD" and p not in DOC_PATHS}
    assert not missing, f"not in openapi.json: {sorted(missing)}"
    assert not documented - SERVED, f"in openapi.json but not served: {sorted(documented - SERVED)}"
    unnamed = [t for t in paths if t not in DOC_PATHS and not re.search(re.escape(t) + r"(?![\w/{])", text)]
    assert not unnamed, f"not in API.md: {unnamed}"
