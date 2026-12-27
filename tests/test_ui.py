"""hub-web-ui: the router serves gateway/ui/ keyless with guard headers; the page's files hold to the rules."""
import html, re, shutil, socket, subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from fakes import call, free_port
from test_router import env, error_of  # noqa: F401 (env is a fixture)
import router
from hub import core

ROOT = Path(__file__).resolve().parent.parent
KINDS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8"}
TYPES = {name: KINDS[Path(name).suffix] for name in (
    "index.html", "app.js", "app.css", "dialog.js", "install.js", "lib.js", "overview.js", "qr.js", "services.js",
    "try.js", "try.css")}
PATHS = {("/" if name == "index.html" else f"/ui/{name}"): name for name in TYPES}
GUARDS = {"content-security-policy": "default-src 'self'; img-src 'self' data: blob:; media-src 'self' data: blob:; "
                                     "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
          "x-content-type-options": "nosniff", "referrer-policy": "no-referrer", "cache-control": "no-cache"}


@pytest.fixture
def ui(monkeypatch, tmp_path):
    d = tmp_path / "ui"
    d.mkdir()
    for name in TYPES:
        (d / name).write_text(f"/* {name} Tiếng Việt __HUB_DIR__ __HUB_MACHINE__ */", encoding="utf-8")
    monkeypatch.setattr(router, "UI", d)
    return d


@pytest.mark.parametrize("path,name", PATHS.items())
def test_served_without_a_key_with_guard_headers(env, ui, monkeypatch, path, name):
    monkeypatch.setattr(router, "NINE_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setattr(core, "connect", None)  # any hub contact would raise
    code, got, raw = call(env.port, "GET", path)
    assert (code, got["content-type"], int(got["content-length"])) == (200, TYPES[name], len(raw))
    assert {k: got[k] for k in GUARDS} == GUARDS
    assert "Tiếng Việt" in raw.decode() and not env.nine.requests and not env.muse.requests
    if name != "index.html":
        assert raw == (ui / name).read_bytes()


def test_placeholders_are_filled_and_escaped_on_every_read(env, ui, monkeypatch):
    monkeypatch.setattr(router, "ROOT", Path('a<b&"c'))
    monkeypatch.setattr(socket, "gethostname", lambda: "PC'<1>")
    (ui / "index.html").write_text('<p data-d="__HUB_DIR__">__HUB_MACHINE__</p>', encoding="utf-8")
    assert call(env.port, "GET", "/")[2].decode() == '<p data-d="a&lt;b&amp;&quot;c">PC&#x27;&lt;1&gt;</p>'
    (ui / "index.html").write_text("new", encoding="utf-8")
    assert call(env.port, "GET", "/?x=1")[2] == b"new"


def test_hub_dir_is_the_repo_root():
    assert router.ROOT == ROOT and router.UI == ROOT / "gateway" / "ui"


@pytest.mark.parametrize("path", PATHS)
def test_missing_file_is_404(env, ui, path):
    (ui / PATHS[path]).unlink()
    code, _, raw = call(env.port, "GET", path)
    assert code == 404 and error_of(raw)["message"] == "not found: see GET /docs"


@pytest.mark.parametrize("method,path", [
    ("GET", "/ui/"), ("GET", "/ui"), ("GET", "/ui/index.html"), ("GET", "/ui/secret.txt"), ("GET", "/ui/app.js/"),
    ("GET", "/ui/../router.py"), ("GET", "/ui/%2e%2e/router.py"), ("POST", "/ui/app.js"), ("POST", "/")])
def test_nothing_else_is_served(env, ui, method, path):
    (ui / "secret.txt").write_text("no", encoding="utf-8")
    code, _, raw = call(env.port, method, path, b"" if method == "POST" else None)
    assert code == 404 and error_of(raw)["message"] == "not found: see GET /docs"


def test_docs_carry_no_guard_headers(env):
    assert not GUARDS.keys() & call(env.port, "GET", "/docs")[1].keys()


# ---- the page's own files ----

BANNED = r"innerHTML|outerHTML|insertAdjacentHTML|document\s*\.\s*write|\beval\s*\("
ADDRESS = r"""(?:\b(?:https?|wss?):|(?<=["'(=]))//(?:\[|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)[^\s"'`<>)]*"""
ALLOWED = ("http://localhost:18610", f"http://{core.HUB_NAME}:8131",
           "http://www.w3.org/2000/svg")  # the last one is a namespace name, never fetched


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.bad, self.links, self.script = [], set(), False

    def handle_starttag(self, tag, attrs):
        names = [k for k, _ in attrs]
        self.bad += [f"attribute {k}" for k in names if k == "style" or k.startswith("on")]
        self.bad += [f"javascript: in {k}" for k, v in attrs if (v or "").strip().lower().startswith("javascript:")]
        if tag == "style" or (tag == "script" and "src" not in names):
            self.bad.append(f"inline {tag}")
        self.script = tag == "script"
        if tag == "a":
            self.links.add(dict(attrs).get("href"))

    def handle_data(self, data):
        if self.script and data.strip():
            self.bad.append("inline script")

    def handle_endtag(self, tag):
        self.script = False


def violations(files):
    """{name: text} of the page's files -> what breaks the rules."""
    out = []
    for name, text in files.items():
        out += [f"{name}: {m[0]}" for m in re.finditer(BANNED, text)]
        out += [f"{name}: Bearer token" for _ in re.finditer(r"Bearer\s+[A-Za-z0-9._-]{8,}", text)]
        out += [f"{name}: address {m[0]}" for m in re.finditer(ADDRESS, text)
                if not any(re.match(re.escape(a) + r"(?![\w.-])", m[0]) for a in ALLOWED)
                and (not m[0].startswith("//") or re.match(r"//[\w-]+(\.[\w-]+)*\.[A-Za-z]{2,}", m[0]))]
    if "index.html" in files:
        page = Markup()
        page.feed(files["index.html"])
        out += [f"index.html: {b}" for b in page.bad]
        out += [f"index.html: no link to {p}" for p in ("/docs", "/llms.txt", "/openapi.json") if p not in page.links]
    return out


LINKS = '<a href="/docs">1</a><a href="/llms.txt">2</a><a href="/openapi.json">3</a>'
GOOD = {"index.html": '<link href="/ui/app.css"><script type="module" src="/ui/app.js"></script>'
                      '<a href="http://localhost:18610/admin">Muse</a>' + LINKS,
        "app.js": '// comment\nel.textContent = s; fetch("/health"); const u = `http://${location.host}`; evaluate(1)',
        "app.css": "/* x */ .a { color: red }"}


def test_the_rules_accept_a_clean_page():
    assert violations(GOOD) == []


@pytest.mark.parametrize("name,add", [
    ("app.js", "a.innerHTML = s"), ("try.js", "a.outerHTML = s"), ("app.js", "a.insertAdjacentHTML('beforeend', s)"),
    ("try.js", "document.write(s)"), ("app.js", "eval(s)"), ("app.js", 'fetch("https://example.com/x")'),
    ("app.js", 'fetch("//cdn.example.com/x")'), ("app.css", "@import url(//fonts.example.com/a.css);"),
    ("app.css", "a{background:url(http://example.com/a.png)}"), ("app.js", 'x = "http://localhost:186100/"'),
    ("app.js", 'x = "http://localhost:18610.example.com/"'), ("try.js", 'h = "Bearer abcdef0123456789"'),
    ("index.html", "<script>alert(1)</script>"), ("index.html", '<script src="/ui/app.js">alert(1)</script>'),
    ("index.html", "<style>a{}</style>"), ("index.html", '<p style="color:red">'),
    ("index.html", '<button onclick="x()">'), ("index.html", '<a href="javascript:x()">'),
    ("index.html", '<script src="https://cdn.example.com/a.js"></script>')])
def test_each_rule_catches_its_violation(tmp_path, name, add):
    path = tmp_path / name
    path.write_text(GOOD.get(name, "") + "\n" + add, encoding="utf-8")
    assert violations({**GOOD, name: path.read_text(encoding="utf-8")})


@pytest.mark.parametrize("gone", ["/docs", "/llms.txt", "/openapi.json"])
def test_a_missing_docs_link_is_caught(gone):
    assert violations({"index.html": LINKS.replace(f'href="{gone}"', 'href="/x"')}) == [f"index.html: no link to {gone}"]


def test_the_real_page_follows_the_rules():
    files = {f.relative_to(router.UI).as_posix(): f for f in router.UI.rglob("*") if f.is_file()}
    assert {n for n in files if "/" not in n} == TYPES.keys()  # a new file is checked too
    assert violations({n: f.read_text(encoding="utf-8-sig") for n, f in files.items() if f.suffix in KINDS}) == []


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_scripts_pass_their_node_tests():
    files = sorted(str(f) for f in (ROOT / "tests" / "ui").glob("*.test.mjs"))
    assert files, "no .test.mjs files in tests/ui"
    done = subprocess.run([shutil.which("node"), "--test", *files], cwd=ROOT, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
