"""The router serves whatever scripts, styles and fonts are in gateway/ui/, keyless, and nothing beside them."""
import pytest

from fakes import call
from test_router import env, error_of  # noqa: F401 (env is a fixture)
import router


@pytest.fixture
def ui(monkeypatch, tmp_path):
    folder = tmp_path / "ui"
    (folder / "fonts").mkdir(parents=True)
    for name in ("index.html", "new-part.js", "new-part.css", "Upper.js", "notes.txt", "a.min.js", "fonts/fonts.css",
                 "fonts/OFL.txt", "fonts/some-font-400.woff2", "fonts/other.css", "fonts/x.js"):
        (folder / name).write_bytes(b"\xff" + name.encode())
    (tmp_path / "out.js").write_text("no")
    monkeypatch.setattr(router, "UI", folder)


@pytest.mark.parametrize("name,kind,cache", [
    ("new-part.js", "text/javascript; charset=utf-8", "no-cache"),
    ("new-part.css", "text/css; charset=utf-8", "no-cache"),
    ("fonts/fonts.css", "text/css; charset=utf-8", "no-cache"),
    ("fonts/OFL.txt", "text/plain; charset=utf-8", "no-cache"),
    ("fonts/some-font-400.woff2", "font/woff2", "public, max-age=2592000")])
def test_a_file_of_the_page_is_served_as_it_is(env, ui, name, kind, cache):
    code, got, raw = call(env.port, "GET", f"/ui/{name}")
    assert (code, raw) == (200, b"\xff" + name.encode())
    assert (got["content-type"], got["cache-control"], got["x-content-type-options"]) == (kind, cache, "nosniff")
    assert "default-src 'self'" in got["content-security-policy"]  # fonts too: there is no font-src


@pytest.mark.parametrize("path", [
    "Upper.js", "notes.txt", "a.min.js", "missing.js", "con.js", "nul.css", "NEW-PART.js", "../out.js", "..%2fout.js",
    "fonts/", "fonts", "fonts/other.css", "fonts/x.js", "fonts/missing.woff2", "fonts/../new-part.js", "new-part.js/",
    "fonts/some-font-400.woff2.txt", "new-part.js%0a", "fonts\\OFL.txt"])
def test_nothing_else_is(env, ui, path):
    code, _, raw = call(env.port, "GET", f"/ui/{path}")
    assert code == 404 and error_of(raw)["message"] == "not found: see GET /docs"


def test_the_fonts_of_the_page_are_there(env):
    names = [f.name for f in (router.ROOT / "gateway" / "ui" / "fonts").iterdir()]
    assert any(n.endswith(".woff2") for n in names)
    assert all(call(env.port, "GET", f"/ui/fonts/{n}")[0] == 200 for n in names)
