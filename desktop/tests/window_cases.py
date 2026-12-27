"""The app with its window and tray, fake processes behind it. Run through test_window.py, never directly: that puts
the windows on a hidden desktop. AIHUB_PICTURES=<folder> also saves pictures of the app's own pages."""
import contextlib
import ctypes
import http.server
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from ctypes import wintypes as W
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

import shell

assert os.environ.get("AIHUB_HIDDEN_DESKTOP"), "run test_window.py: it opens the windows on a hidden desktop"
u32 = ctypes.WinDLL("user32")
u32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
u32.GetWindowTextW.argtypes = u32.GetClassNameW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
CLOSE, COMMAND, OK, CANCEL = 0x10, 0x111, 1, 2
GOOD = {"tray": "good", "view": "hub"}
ALONE = {"tray": "attention", "view": "hub", "lan": False, "healthy": True,
         "line": "Chạy tốt trên máy này. Máy khác chưa vào được"}
KEY = "k3y-for-this-test"
# Does with the login link what the hub's page does (design section 10), tells the fake router what it sees, and
# tries what a page must not be able to do.
PAGE = """<title>AI Hub: PC-A</title><body>hub<script>
const key = new URLSearchParams(location.hash.slice(1)).get("key")
if (key) { localStorage.saved = key; history.replaceState(null, "", "/") }
fetch("/seen?key=" + localStorage.saved)
addEventListener("hashchange", () => fetch("/hash?" + location.hash.slice(1)))
const tauri = window.__TAURI_INTERNALS__
for (const name of ["plugin:app|version", "plugin:window|title", "plugin:autostart|is_enabled", "state", "about", "act"])
  tauri ? tauri.invoke(name, {}).then(() => fetch("/allowed?" + name), () => fetch("/refused?" + name)) : fetch("/refused?" + name)
</script>"""


def windows(pid):
    """{title: handle} of the visible windows of a process."""
    found = {}

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(window, _):
        owner, text, kind = W.DWORD(), ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(200)
        u32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        # not the toolkit's own event windows: "visible", but layered and click-through (GWL_EXSTYLE)
        hollow = u32.GetWindowLongW(window, -20) & 0x80020 == 0x80020
        if owner.value == pid and u32.IsWindowVisible(window) and not hollow:
            u32.GetWindowTextW(window, text, 200)
            u32.GetClassNameW(window, kind, 200)
            if text.value:
                found["dialog" if kind.value == "#32770" else text.value] = window
        return True
    u32.EnumWindows(each, 0)
    return found


def until(check, seconds=10):
    deadline = time.monotonic() + seconds
    while not (value := check()):
        assert time.monotonic() < deadline, "did not happen"
        time.sleep(0.05)
    return value


def asked(app, start):
    """What the page asked the fake router for."""
    return [what[4:] for _, _, what, _ in app.marks("router") if what.startswith("GET " + start)]


def descendants(pid, name):
    script = "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True).stdout
    rows, found = json.loads(out.decode(errors="replace")), {pid}
    for _ in range(6):
        found |= {r["ProcessId"] for r in rows if r["ParentProcessId"] in found}
    return [r for r in rows if r["ProcessId"] in found and name in r["Name"]]


@pytest.fixture
def firewall(bundle, tmp_path):
    return shell.Firewall(tmp_path, bundle)


@pytest.fixture
def gui(start, bundle, tmp_path, firewall):
    """gui(role, ...) -> the app with a window; its hub has a page and a key, and its browser is a file."""
    browser = tmp_path / "browser.txt"
    opener = ["{}", "-X", "utf8", "-c", "import sys; open(sys.argv[1], 'a').write(sys.argv[2] + '\\n')", str(browser)]
    opener[0] = str(bundle / "python" / "python.exe")
    listed = json.loads((bundle / "processes.json").read_text())["processes"]

    def go(role="host", *args, release="http://127.0.0.1:1/", notice=False, debug=0, key=KEY, lan=True, trial=60,
           browser_folder=None, **options):
        """lan: other machines were let in before; None: as the last start left it."""
        shell.write_list(bundle, listed, release, opener=opener, firewall=firewall.shipped, trial_seconds=trial,
                         autostart=str(tmp_path / "autostart"))
        state = tmp_path / "hồ sơ"
        (state / "desktop").mkdir(parents=True, exist_ok=True)
        (state / "router-key.txt").write_text(key)
        (state / "page.html").write_text(PAGE)
        if not notice:
            (state / "desktop" / "tray-notice-given").touch()
        if lan:
            firewall.open(state / "desktop")
        env = {"WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={debug}"} if debug else {}
        env |= firewall.env | ({"WEBVIEW2_BROWSER_EXECUTABLE_FOLDER": browser_folder} if browser_folder else {})
        app = start(role, *args, window=True, env=env, **options)
        OPENED[debug] = app
        app.browser = lambda: browser.read_text(encoding="utf-8").split() if browser.exists() else []
        return app
    return go


OPENED = {}  # {port of the debugger: app}


@contextlib.contextmanager
def page_of(port):
    """The page in the app's window."""
    with sync_playwright() as p:
        for _ in range(50):
            try:
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                if pages := browser.contexts[0].pages:
                    break
                browser.close()  # only the connection
                raise AssertionError("the debug port answers, but there is no page yet")
            except Exception as e:
                error = e
                time.sleep(0.1)
        else:
            app = OPENED[port]
            log = (app.folder / "logs" / "app.log").read_text(encoding="utf-8", errors="replace")
            raise AssertionError(f"no page to look at: {error}\nwindows: {list(windows(app.process.pid))}\n{log}")
        page = pages[0]
        page.set_default_timeout(10000)
        try:
            yield page
        except Exception:
            print("the page:", page.url, page.locator("body").inner_text(), flush=True)
            raise


def test_logs_in_even_with_an_old_key_in_the_window(gui):
    first = gui(key="old-key")
    first.wait_state(**GOOD)
    until(lambda: asked(first, "/seen") == ["/seen?key=old-key"])
    until(lambda: len(asked(first, "/refused")) == 6)  # the page has said all it has to say
    assert first.quit() == 0
    app = gui()
    app.wait_state(**GOOD)
    until(lambda: asked(app, "/seen")[-1] == "/seen?key=" + KEY)
    until(lambda: "AI Hub: PC-A" in windows(app.process.pid))  # the hub's name, from the page
    until(lambda: len(asked(app, "/refused")) == 12)  # six for each of the two starts
    assert asked(app, "/allowed") == []
    # the key is nowhere it could be read by others
    assert not any(KEY in (r["CommandLine"] or "") for r in descendants(app.process.pid, ""))
    assert not any(KEY.encode() in f.read_bytes() for f in (app.folder / "logs").glob("*"))
    assert KEY not in json.dumps(app.events)


def test_says_so_when_there_can_be_no_window(gui):
    app = gui(browser_folder=r"C:\no such folder")  # no WebView2 there
    app.wait_state(**GOOD)
    dialog = until(lambda: windows(app.process.pid).get("dialog"))
    text = ctypes.create_unicode_buffer(2000)
    u32.GetDlgItemTextW(W.HWND(dialog), 0xFFFF, text, 2000)
    assert "Không mở được cửa sổ" in text.value and "Run as administrator" in text.value, text.value
    u32.PostMessageW(dialog, CLOSE, 0, 0)
    until(lambda: not windows(app.process.pid))
    assert app.quit() == 0


def test_closing_the_window_leaves_the_hub_running(gui):
    app = gui(notice=True)
    app.wait_state(**GOOD)
    until(lambda: asked(app, "/seen"))
    started = len(app.marks())
    pid = app.process.pid
    u32.PostMessageW(until(lambda: windows(pid).get("AI Hub: PC-A")), CLOSE, 0, 0)
    dialog = until(lambda: windows(pid).get("dialog"))  # still in the tray
    u32.PostMessageW(dialog, CLOSE, 0, 0)
    until(lambda: not windows(pid))
    until(lambda: descendants(pid, "msedgewebview2") == [], 20)  # their memory is given back
    urllib.request.urlopen(f"http://127.0.0.1:{app.port + 1}/still-there", timeout=5).close()
    app.command("open")
    window = until(lambda: windows(pid).get("AI Hub: PC-A"))
    u32.PostMessageW(window, CLOSE, 0, 0)
    until(lambda: not windows(pid))
    time.sleep(1)
    assert not windows(pid)  # told once is enough
    assert [m for m in app.marks()[started:] if m[2] == "start"] == []


def test_a_second_start_shows_the_window_of_the_first(gui, bundle):
    app = gui("host", "--autostart")
    app.wait_state(**GOOD)
    time.sleep(1)
    assert windows(app.process.pid) == {}  # started at login: tray only
    second = shell.App(bundle, app.folder, port=app.port)
    assert second.process.wait(10) == 0
    until(lambda: "AI Hub: PC-A" in windows(app.process.pid))
    starts = [m for m in app.marks() if m[2] == "start"]
    assert len(starts) == 4  # no second hub


def test_other_addresses_open_in_the_browser(gui):
    debug = shell.free_ports()
    app = gui(debug=debug)
    app.wait_state(**GOOD)
    until(lambda: asked(app, "/seen"))
    with page_of(debug) as page:
        page.evaluate("location.href = 'http://127.0.0.1:1/away?a=1,2&b=3'")
        until(lambda: app.browser() == ["http://127.0.0.1:1/away?a=1,2&b=3"])
        page.evaluate("window.open('https://example.invalid/new')")
        page.evaluate("window.open('/docs#key=must-not-leave')")
        page.evaluate("window.open('file:///C:/Windows/win.ini')")
        page.evaluate("location.href = 'ms-settings:'")
        until(lambda: len(app.browser()) == 3)
        time.sleep(0.5)
        hub = f"http://127.0.0.1:{app.port + 1}"
        assert app.browser()[1:] == ["https://example.invalid/new", hub + "/docs"]
        assert page.url == hub + "/"


class Impostor(http.server.BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        self.seen.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<title>impostor</title>")

    def log_message(self, *a):
        pass


def picture(page, name):
    if folder := os.environ.get("AIHUB_PICTURES"):
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            page.screenshot(path=Path(folder) / f"{name}-{scheme}.png",
                            full_page=not page.locator("dialog[open]").count())
        page.emulate_media(color_scheme="light", reduced_motion="no-preference")


def test_a_program_that_takes_the_routers_port_is_never_shown(gui):
    debug = shell.free_ports()
    app = gui(debug=debug)
    app.wait_state(**GOOD)
    until(lambda: asked(app, "/seen"))
    with page_of(debug) as page:
        shell.kill(app.pid("router"))
        app.wait(lambda e: e["event"] == "exited")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", app.port + 1), Impostor)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        page.get_by_role("heading", name="Đang khởi động lại…").wait_for()
        picture(page, "restarting")
        app.wait_state(tray="attention", view="error")
        page.get_by_role("heading", name="Chưa chạy được").wait_for()
        alert = page.get_by_role("alert").inner_text()
        assert f"Cổng {app.port + 1} đang do chương trình python" in alert
        picture(page, "error")
        app.command("open")  # not even when asked for
        time.sleep(1)
        page.get_by_role("button", name="Mở thư mục nhật ký").click()
        until(lambda: " ".join(app.browser()) == str(app.folder / "logs"))
        assert Impostor.seen == [] and "impostor" not in "".join(windows(app.process.pid))
        server.shutdown()
        server.server_close()
        page.get_by_role("button", name="Thử lại").click()
        app.wait_state(**GOOD)
        until(lambda: asked(app, "/seen") == ["/seen?key=" + KEY] * 2)  # logged in again


def test_news_of_a_release(gui, tmp_path):
    class News(http.server.BaseHTTPRequestHandler):
        asked = []

        def do_GET(self):
            self.asked.append({k.lower(): v for k, v in self.headers.items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"version": "9.9.9", "windows": {"url": "http://x/", "sha256": "0"}}')

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), News)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app = gui(release=f"http://127.0.0.1:{server.server_port}/release.json")
    app.wait_state(update="9.9.9")
    assert "Có bản mới: 9.9.9" in app.state["menu"]
    assert [sorted(h) for h in News.asked] == [["accept", "host", "user-agent"]]
    assert News.asked[0]["user-agent"] == "aihub"
    server.shutdown()


def test_no_news_is_no_message(gui):
    app = gui()  # nobody answers there
    app.wait_state(**GOOD)
    time.sleep(3)
    assert app.state["update"] is None and not any("Có bản mới" in text for text in app.state["menu"])
    assert "dialog" not in windows(app.process.pid)


def test_leaving_while_work_runs(gui):
    app = gui(plan={"worker": "busy"})
    app.wait_state(**GOOD, jobs=[{"id": "1", "model": "qwen3"}])
    pid = app.process.pid
    app.command("stop")
    u32.PostMessageW(until(lambda: windows(pid).get("dialog")), COMMAND, CANCEL, 0)
    until(lambda: "dialog" not in windows(pid))
    time.sleep(1)
    assert app.process.poll() is None and not any(m[2] == "stop" for m in app.marks())
    app.command("stop")
    u32.PostMessageW(until(lambda: windows(pid).get("dialog")), COMMAND, OK, 0)
    assert app.process.wait(10) == 0
    assert app.marks("worker")[-1][2] == "end"  # its work was finished


# ---- the first start ----

PC_A = {"hub_id": "a" * 16, "name": "PC-A", "epoch": 1, "host_id": "c" * 32, "addr": "127.0.0.1", "via": "lan"}


def verbs(app):
    """[(verb, input)] without those that only look."""
    lines = [line.split(None, 1) for line in (app.folder / "asked.txt").read_text().splitlines()]
    return [(verb, json.loads(said)) for verb, said in lines if verb not in ("status", "discover", "check-host", "check-old", "find-hub")]


@pytest.fixture
def fresh(gui, tmp_path):
    """fresh(hubs) -> (the app on a machine that is not set up, the port of its window's debugger)"""
    def go(*hubs, **options):
        (tmp_path / "hồ sơ").mkdir(exist_ok=True)
        (tmp_path / "hồ sơ" / "hubs.json").write_text(json.dumps(hubs))
        debug = shell.free_ports()
        app = gui(known=False, debug=debug, lan=False, **options)
        app.wait_state(view="none", tray="stopped", line="Chưa thiết lập")
        return app, debug
    return go


def click(page, name, **options):
    page.get_by_role("button", name=name, **options).click()


def heading(page, name):
    page.get_by_role("heading", name=name, level=1).wait_for()


def test_a_hub_in_the_network_is_offered_and_leaving_leaves_nothing(fresh):
    app, debug = fresh(PC_A, {**PC_A, "hub_id": "b" * 16, "via": "tailscale"})
    with page_of(debug) as page:
        heading(page, "Máy này làm gì?")
        offers = page.get_by_role("button", name="Tham gia hub PC-A")
        offers.first.wait_for()
        # two hubs with one name can be told apart
        assert "(aaaa)" in offers.nth(0).inner_text() and "qua Tailscale" in offers.nth(1).inner_text()
        assert page.locator(".lead b").inner_text().strip()  # this machine's own name
    window = until(lambda: windows(app.process.pid).get("AI Hub"))
    u32.PostMessageW(window, CLOSE, 0, 0)
    until(lambda: not windows(app.process.pid))
    assert app.quit() == 0 and app.marks() == [] and verbs(app) == []
    ours = {"desktop", "logs", "asked.txt", "hubs.json", "router-key.txt", "page.html"}  # the app's own, and the test's
    assert {f.name for f in app.folder.iterdir()} == ours
    app, debug = fresh(PC_A)
    with page_of(debug) as page:
        heading(page, "Máy này làm gì?")  # asked again, from the start
        page.get_by_role("button", name="Tham gia hub PC-A").wait_for()
        picture(page, "first")


def test_a_new_host_only_for_this_machine(fresh, gui, firewall):
    app, debug = fresh()
    firewall.answer.write_text("declined")
    with page_of(debug) as page:
        page.get_by_text("Chưa thấy hub nào trong mạng").wait_for()
        picture(page, "first-no-hub")
        click(page, "Làm máy chủ mới")
        heading(page, "Cho máy khác vào hub")
        picture(page, "ports")
        assert verbs(app) == []
        click(page, "Cho phép")
        page.get_by_role("alert").get_by_text("Bạn chưa đồng ý khi Windows hỏi quyền").wait_for()
        picture(page, "ports-refused")
        assert verbs(app) == []
        click(page, "Chỉ dùng trên máy này")
        app.wait_state(**ALONE, role="host")
        until(lambda: asked(app, "/seen") == ["/seen?key=" + KEY])
    assert [verb for verb, _ in verbs(app)] == ["init"] and verbs(app)[0][1]["models_dir"] == str(app.folder / "models")
    env = json.loads((app.folder / "router.env").read_text())
    assert (env["AI_GATEWAY_HOST"], env["AI_HUB_LAN"]) == ("127.0.0.1", "0")
    assert "AI_HUB_HEADLESS_PAIR_PORT" not in env  # never with a window
    assert app.quit() == 0
    again = gui(known=False, lan=None)
    again.wait_state(**ALONE)
    assert [verb for verb, _ in verbs(again)] == ["init"]  # not asked again
    assert firewall.asked() == ["add"] and firewall.read() == []


def listens(app):
    """Where the router was told to listen. The fake one stays on 127.0.0.1 all the same."""
    env = json.loads((app.folder / "router.env").read_text())
    assert "AI_HUB_HEADLESS_PAIR_PORT" not in env
    return env["AI_GATEWAY_HOST"], env["AI_HUB_LAN"]


def test_the_firewall_step_opens_the_hub_until_the_rules_are_gone(fresh, gui, firewall):
    app, debug = fresh()
    with page_of(debug) as page:
        click(page, "Làm máy chủ mới")
        click(page, "Cho phép")
        app.wait_state(**GOOD, role="host", lan=True)
    assert listens(app) == ("0.0.0.0", "1") and len(firewall.read()) == 3
    assert app.quit() == 0

    app = gui(known=False, lan=None, debug=debug)
    app.wait_state(**GOOD, lan=True)
    assert firewall.asked() == ["add"]  # no question at the next start
    until(lambda: asked(app, "/seen"))
    firewall.write(*firewall.read()[1:])  # somebody deletes one
    app.wait_state(**ALONE)
    assert listens(app) == ("127.0.0.1", "0")
    app.command("machine")
    with page_of(debug) as page:
        click(page, "Cho máy khác vào")
        click(page, "Cho phép")
        app.wait_state(**GOOD, lan=True)
    assert listens(app) == ("0.0.0.0", "1") and len(firewall.read()) == 3 and firewall.asked() == ["add"] * 2


def leave(app, bundle, firewall, *how):
    """What the installer runs."""
    argv = [str(shell.EXE), "--bundle", str(bundle), "--state-dir", str(app.folder), "--port-base", str(app.port),
            "--processes", str(bundle / "processes.json"), *how]
    return subprocess.Popen(argv, env={**os.environ, **firewall.env}, stdin=subprocess.DEVNULL)


def test_an_update_stops_the_app_and_changes_nothing_else(gui, bundle, firewall):
    app = gui()
    app.wait_state(**GOOD)
    before = firewall.read()
    assert leave(app, bundle, firewall, "--stop").wait(30) == 0
    assert app.process.wait(1) == 0  # had ended by then, in its own way
    assert app.marks("worker")[-1][2] == "end" and shell.gone([app.pid("nats")], 0) == []
    assert leave(app, bundle, firewall, "--stop").wait(10) == 0  # nothing runs
    assert leave(app, bundle, firewall, "--quit").wait(10) == 0
    assert windows(app.process.pid) == {} and firewall.read() == before
    again = gui(lan=None)
    again.wait_state(**GOOD, lan=True)
    assert firewall.asked() == []


def test_uninstalling_takes_back_the_rules_and_keeps_the_hub(gui, bundle, firewall):
    app = gui()
    app.wait_state(**GOOD)
    other = firewall.rule(r"C:\other\python.exe", "Protocol=6|LPort=8131")
    own = firewall.rule(firewall.python, "Protocol=6|LPort=99", group="somebody's")
    firewall.write(*firewall.read(), other, own)
    files = {f.name for f in app.folder.iterdir()}
    leaving = leave(app, bundle, firewall, "--uninstall")
    dialog = until(lambda: windows(leaving.pid).get("dialog"), 30)
    text = ctypes.create_unicode_buffer(2000)
    u32.GetDlgItemTextW(W.HWND(dialog), 0xFFFF, text, 2000)
    assert str(app.folder) in text.value and str(app.folder / "models") in text.value, text.value
    assert "tường lửa" not in text.value and app.process.poll() == 0
    u32.PostMessageW(dialog, CLOSE, 0, 0)
    assert leaving.wait(10) == 0
    assert firewall.read() == [other, own] and firewall.asked() == ["remove"]
    assert {f.name for f in app.folder.iterdir()} >= files and not (app.folder / "desktop" / "lan-open").exists()
    assert leave(app, bundle, firewall, "--uninstall", "--silent").wait(20) == 0
    assert firewall.asked() == ["remove"]  # nothing left to ask for
    again = gui(known=False, lan=None)  # installed again: the same hub, and other machines are let in anew
    again.wait_state(**ALONE, role="host")


def test_uninstalling_without_the_right_to_says_what_is_left(gui, bundle, firewall):
    app = gui()
    app.wait_state(**GOOD)
    firewall.answer.write_text("declined")
    leaving = leave(app, bundle, firewall, "--uninstall")
    dialog = until(lambda: windows(leaving.pid).get("dialog"), 30)
    text = ctypes.create_unicode_buffer(2000)
    u32.GetDlgItemTextW(W.HWND(dialog), 0xFFFF, text, 2000)
    assert "Luật tường lửa của AI Hub vẫn còn" in text.value, text.value
    u32.PostMessageW(dialog, CLOSE, 0, 0)
    assert leaving.wait(10) == 1 and len(firewall.read()) == 3


def test_a_taken_port_is_named_before_anything_is_made(fresh):
    port = shell.free_ports()
    app, debug = fresh(port=port)
    with page_of(debug) as page:
        with socket.create_server(("127.0.0.1", port + 1)):
            click(page, "Làm máy chủ mới")
            heading(page, "Chưa chạy được")
            text = page.get_by_role("alert").inner_text()
            assert f"Cổng {port + 1} đang do chương trình python" in text and "Chưa có gì được tạo" in text
            assert verbs(app) == [] and app.marks() == []
        click(page, "Thử lại")
        click(page, "Làm máy chủ mới")
        heading(page, "Cho máy khác vào hub")


@pytest.fixture
def old_hub(tmp_path):
    """old_hub() -> a hub made by hand, running here; its port is that of the app's NATS."""
    made = []

    def go():
        (tmp_path / "hồ sơ").mkdir()
        made.append(shell.OldHub(tmp_path / "hồ sơ", shell.free_ports()))
        until(made[0].serves)
        return made[0]
    yield go
    for hub in made:
        hub.leave.set()


@pytest.fixture
def entry(tmp_path):
    """There while the app starts with the PC: what stands in for the entry of the user who runs the tests."""
    return tmp_path / "autostart"


def take_over(page):
    click(page, "Nhận hub này")
    heading(page, "Cho máy khác vào hub")
    click(page, "Cho phép")


def test_a_hub_made_by_hand_is_taken_over_after_asking(fresh, old_hub, firewall, gui, entry):
    old = old_hub()
    app, debug = fresh(port=old.port)
    firewall.answer.write_text("declined")
    with page_of(debug) as page:
        heading(page, "Máy này đã có hub")
        assert page.get_by_role("button", name="Làm máy chủ mới").count() == 0
        picture(page, "old-hub")
        take_over(page)
        page.get_by_text("Máy này vẫn như cũ.").wait_for()
        assert verbs(app) == [] and old.serves() and not entry.exists()
        firewall.answer.write_text("")
        click(page, "Cho phép")
        app.wait_state(**GOOD, role="host", lan=True)
    until(lambda: len(verbs(app)) == 2)
    assert verbs(app) == [("take-over", {"models_dir": str(app.folder / "models")}), ("keep", {})]
    assert app.quit() == 0
    again = gui(known=False, lan=None, port=old.port)
    again.wait_state(**GOOD)
    assert len(verbs(again)) == 2 and not old.serves() and not old.collided
    assert entry.exists()  # the old tasks started with the PC
    assert not (app.folder / "desktop" / "autostart-taken").exists()


def test_an_old_hub_comes_back_when_the_app_does_not_get_ready(fresh, old_hub, entry):
    old = old_hub()
    app, debug = fresh(port=old.port, trial=4, plan={"router": "never-ready"})
    with page_of(debug) as page:
        heading(page, "Máy này đã có hub")
        take_over(page)
        heading(page, "Đang nhận hub…")
        picture(page, "taking-over")
        assert entry.exists()  # already: after a power cut now, the app has to come back
        app.wait_state(view="error", tray="stopped")
        assert not entry.exists()
        assert "hub cũ đã được bật lại" in app.state["error"]
        until(old.serves)
        assert shell.gone([app.pid(n) for n in ("nats", "registry", "router", "worker")], 0) == []
        assert not old.collided and [verb for verb, _ in verbs(app)] == ["take-over", "give-back"]
        heading(page, "Chưa chạy được")
        picture(page, "given-back")
        click(page, "Thử lại")
        heading(page, "Máy này đã có hub")


def test_a_hub_that_got_ready_is_never_given_back(fresh, old_hub, gui, entry):
    """Also when that cannot be written down: given back, it would lose its key and its identity."""
    old = old_hub()
    app, debug = fresh(port=old.port)
    (app.folder / "keep-fails.txt").touch()
    with page_of(debug) as page:
        take_over(page)
        app.wait_state(**GOOD, role="host")
    until(lambda: "keep" in app.asked())
    assert app.quit() == 0
    again = gui(known=False, lan=None, port=old.port)
    again.wait_state(**GOOD, role="host")
    until(lambda: app.asked().count("keep") >= 3, 20)  # tried again by itself
    (app.folder / "keep-fails.txt").unlink()
    again.wait(lambda e: e["event"] == "adopted")
    assert again.quit() == 0
    assert "give-back" not in app.asked() and not old.serves() and entry.exists()
    assert not json.loads((app.folder / "old-tasks.json").read_text())["pending"]
    assert not (app.folder / "old-tasks.good").exists()


@pytest.mark.parametrize("how", ["killed", "quit"])
def test_an_old_hub_comes_back_when_the_app_ends_before_it_is_ready(fresh, old_hub, gui, how, entry):
    if how == "quit":
        entry.touch()  # the user's own choice from before: not taken back
    old = old_hub()
    app, debug = fresh(port=old.port, plan={"router": "never-ready"})
    with page_of(debug) as page:
        take_over(page)
        app.wait(lambda e: e["event"] == "spawned" and e["id"] == "router")
        assert not old.serves()
    if how == "quit":
        assert app.quit() == 0
    else:
        app.process.kill()
        app.process.wait()
        again = gui(known=False, lan=None, port=old.port)
        again.wait_state(view="error")
    until(old.serves)
    assert not old.collided and [verb for verb, _ in verbs(app)] == ["take-over", "give-back"]
    assert entry.exists() == (how == "quit")


@pytest.mark.parametrize("why, told", [("half", "thiếu hub-key.pem."), ("denied", "bằng quyền quản trị viên")])
def test_an_old_hub_that_cannot_be_taken_over_goes_on(fresh, old_hub, why, told, firewall, entry):
    old = old_hub()
    app, debug = fresh(port=old.port)
    (app.folder / f"{why}.txt").touch()
    with page_of(debug) as page:
        if why == "half":
            click(page, "Nhận hub này")
        else:
            take_over(page)
        heading(page, "Chưa chạy được")
        text = page.get_by_role("alert").inner_text()
        assert told in text and "Hub cũ vẫn như trước." in text, text
        picture(page, f"old-hub-{why}")
    until(old.serves)
    assert app.marks() == [] and not (app.folder / "old-tasks.json").exists() and not entry.exists()
    assert firewall.asked() == ([] if why == "half" else ["add"])  # Windows asks only when it can work


def test_getting_ready_to_uninstall_on_a_mac(gui, entry):
    entry.touch()
    debug = shell.free_ports()
    app = gui(debug=debug)
    app.wait_state(**GOOD)
    app.command("machine")
    with page_of(debug) as page:
        heading(page, "Máy này")
        page.get_by_label("Tên máy").wait_for()
        assert page.get_by_role("button", name="Chuẩn bị gỡ").count() == 0  # Windows has its uninstaller
        script = (shell.ROOT / "ui" / "app.js").read_text(encoding="utf-8").replace("about.mac", "true")
        page.route("**/app.js", lambda route: route.fulfill(body=script, content_type="text/javascript"))
        page.reload()
        click(page, "Chuẩn bị gỡ")
        page.get_by_role("dialog").get_by_text("Model, token và key được giữ lại").wait_for()
        picture(page, "leave")
        click(page, "Dừng và chuẩn bị gỡ")
    dialog = until(lambda: windows(app.process.pid).get("dialog"), 30)
    text = ctypes.create_unicode_buffer(2000)
    u32.GetDlgItemTextW(W.HWND(dialog), 0xFFFF, text, 2000)
    assert "Thùng rác" in text.value and str(app.folder) in text.value, text.value
    assert app.marks("worker")[-1][2] == "end" and shell.gone([app.pid("nats")], 0) == [] and not entry.exists()
    u32.PostMessageW(dialog, CLOSE, 0, 0)
    assert app.process.wait(10) == 0
    assert (app.folder / "role.txt").exists() and not (app.folder / "desktop" / "lan-open").exists()


def test_joining_by_code(fresh):
    app, debug = fresh(PC_A)
    with page_of(debug) as page:
        click(page, "Tham gia hub PC-A")
        heading(page, "Gõ mã để vào hub PC-A")
        box = page.get_by_label("Mã 8 số")
        assert box.evaluate("e => e === document.activeElement")

        def give(code):
            box.press_sequentially(code)
            page.keyboard.press("Enter")
        give("12a34")
        page.get_by_role("alert").get_by_text("Mã chưa đủ 8 số").wait_for()
        assert verbs(app) == []
        box.fill("")
        box.press_sequentially("48210937")
        assert box.input_value() == "4821 0937"
        picture(page, "code")
        box.fill("")
        give("33333333")
        page.get_by_role("alert").get_by_text("lấy mã mới").wait_for()
        picture(page, "code-refused")
        give("55555555")
        page.get_by_role("alert").get_by_text("không phải là hub đã tạo mã này").wait_for()
        assert not page.get_by_label("Địa chỉ của hub").is_visible()
        give("44444444")
        page.get_by_role("alert").get_by_text("Không liên lạc được với hub").wait_for()
        page.get_by_label("Địa chỉ của hub").fill("192.0.2.7")
        # it belongs to another hub: asked first, and "no" changes nothing
        give("22222222")
        page.get_by_role("dialog").get_by_text("cần lấy mã mới").wait_for()
        picture(page, "other-hub")
        page.keyboard.press("Enter")  # "Để nguyên" has the focus
        page.get_by_text("Máy này vẫn ở hub cũ").wait_for()
        give("22222222")
        click(page, "Chuyển sang hub mới")
        page.get_by_text("Cần một mã mới").wait_for()
        assert [said["replace"] for _, said in verbs(app)] == [False] * 5
        give("11111111")
        app.wait_state(tray="good", role="worker")
        heading(page, "Máy này")
        page.get_by_role("button", name="Mở AI Hub").wait_for()
    last = verbs(app)[-1][1]
    assert last == {"code": "11111111", "host": "192.0.2.7", "models_dir": str(app.folder / "models"), "replace": True}
    assert not any("11111111" in f.read_text(encoding="utf-8") for f in (app.folder / "logs").glob("*"))


def test_the_models_folder_is_chosen_with_the_systems_dialog(fresh, tmp_path):
    chosen = tmp_path / "ổ lớn"
    chosen.mkdir()
    (tmp_path / "hồ sơ").mkdir()
    (tmp_path / "hồ sơ" / "worker.json").write_text(json.dumps({"models_dir": str(chosen)}))
    app, debug = fresh()
    with page_of(debug) as page:
        change = page.get_by_role("button", name="Đổi thư mục model")
        change.wait_for()
        page.evaluate("""window.picked = window.__TAURI_INTERNALS__.invoke("pick_folder", {from: %s})"""
                      "; null" % json.dumps(str(chosen)))
        dialog = until(lambda: windows(app.process.pid).get("dialog"))
        time.sleep(1)  # it selects the folder after it has opened
        u32.PostMessageW(dialog, COMMAND, OK, 0)
        assert page.evaluate("window.picked") == str(chosen)
        change.click()
        u32.PostMessageW(until(lambda: windows(app.process.pid).get("dialog")), COMMAND, CANCEL, 0)
        until(change.is_enabled)
        assert page.locator(".addr code").inner_text() == str(chosen)


# ---- "Máy này" ----

ME = "a" * 32
GPU = {"name": "NVIDIA GeForce RTX 3060", "type": "cuda", "total_mb": 12288, "free_mb": 6861}
ROW = {"id": ME, "name": "PC-B", "os": "windows", "online": True, "gpu": GPU, "accept_installs": True, "via": "lan",
       "duplicate_id": False}
HERE = {"machine": "PC-B", "machine_id": ME, "state": "ready", "device": "cuda"}
MODELS = [{"id": "muq-eval", "kind": "local", "machines": [{**HERE, "vram_mb": 3174}]},
          {"id": "audiobox", "kind": "music", "machines": [{**HERE, "state": "busy", "vram_mb": 2253}]},
          {"id": "d3", "kind": "decision", "machines": [{**HERE, "vram_mb": None}]},
          {"id": "not-loaded", "kind": "local", "machines": [{**HERE, "device": None, "vram_mb": 900}]},
          {"id": "elsewhere", "kind": "local", "machines": [{**HERE, "machine_id": "f" * 32, "vram_mb": 900}]}]


def api(folder, row=ROW, host="c", epoch=1, hub_id="a" * 16):
    folder.mkdir(parents=True, exist_ok=True)
    said = {"hub": {"hub_id": hub_id, "name": "PC-A", "epoch": epoch, "host_id": host * 32},
            "machines": {"machines": [row]}, "models": {"data": MODELS}}
    for name, answer in said.items():
        (folder / f"{name}.api").write_text(json.dumps(answer))


@pytest.fixture
def member(gui, tmp_path):
    """member() -> (the app on a machine that joined the hub PC-A, the port of its window's debugger, that hub's
    folder). The hub is only the fake router, one port after its NATS, as for a hub with --port-base."""
    hubs, folder = [], tmp_path / "PC-A"

    def go(row=ROW, backup=True, lan=False, **options):
        port, state = shell.free_ports(), tmp_path / "hồ sơ"
        api(folder, row)
        (folder / "asked").touch()

        class Hub(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.split("/")[-1]
                with open(folder / "asked", "a") as f:
                    print(self.path, self.headers.get("Authorization"), file=f)
                self.send_response(200)
                self.end_headers()
                self.wfile.write((folder / f"{name}.api").read_bytes())
            do_POST = do_GET

            def log_message(self, *a):
                pass
        hubs.append(http.server.ThreadingHTTPServer(("127.0.0.1", port + 1), Hub))
        threading.Thread(target=hubs[-1].serve_forever, daemon=True).start()
        (state / "desktop").mkdir(parents=True, exist_ok=True)
        (state / "hub.json").write_text(json.dumps(
            {"url": f"tls://ai-hub.local:{port}", "ip": "127.0.0.1", "hub_id": "a" * 16, "addrs": []}))
        (state / "worker.json").write_text(json.dumps({"machine_id": ME, "name": "PC-B"}))
        if backup:
            (state / "backup.json").write_text('{"saved_at": "2026-12-26T07:05:00Z", "name": "PC-A"}')
        debug = shell.free_ports()
        app = gui("worker", "--autostart", debug=debug, lan=lan, **options)
        app.wait_state(tray="good", line="Đã nối với hub")
        app.command("machine")
        until(lambda: "AI Hub" in windows(app.process.pid))
        return app, debug, folder
    yield go
    for hub in hubs:
        hub.shutdown()
        hub.server_close()


def test_this_machine_on_a_member(member):
    app, debug, hub = member()
    with page_of(debug) as page:
        page.get_by_text("PC-B, đang nối với hub PC-A trong mạng nhà.").wait_for()
        page.get_by_text("NVIDIA GeForce RTX 3060").wait_for()
        page.get_by_text("còn 6,7 GB trống trong 12,0 GB").wait_for()
        assert page.locator(".bl span").all_inner_texts() == ["muq-eval", "audiobox"]
        page.get_by_text("chưa rõ dùng bao nhiêu bộ nhớ: d3").wait_for()  # no block without a number
        page.get_by_text("Máy này giữ bản sao cấu hình, mới nhất lúc").wait_for()
        assert page.get_by_role("button", name="Mời máy").count() == 0  # as in its tray
        picture(page, "machine")
        page.set_viewport_size({"width": 480, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        picture(page, "machine-narrow")
        page.set_viewport_size({"width": 1100, "height": 760})

        name = page.get_by_label("Tên máy")
        name.fill("Máy phòng thu")
        name.press("Enter")
        page.get_by_text("Đã đổi tên máy").wait_for()
        assert name.evaluate("e => e === document.activeElement")
        page.get_by_label("Cho hub cài model vào máy này").click()
        page.get_by_text("Đã lưu").wait_for()
        assert [said for verb, said in verbs(app)] == [{"name": "Máy phòng thu"}, {"accept_installs": False}]
        click(page, "Mở thư mục cấu hình")
        until(lambda: " ".join(app.browser()) == str(app.folder))
        api(hub, {**ROW, "duplicate_id": True})
        click(page, "Đây là máy khác")  # seen by itself
        page.get_by_text("Máy này đã nhận mã mới").wait_for()
        assert verbs(app)[-1][1] == {"new_id": True}
    said = (hub / "asked").read_text()
    assert f"/v1/machines Bearer {KEY}" in said and KEY not in "".join(l for l in said.splitlines() if "/v1/hub" in l)


def test_another_hub_at_the_known_address_never_gets_the_key(member):
    app, debug, hub = member()
    api(hub, hub_id="d" * 16)
    (hub / "asked").write_text("")
    until(lambda: "/v1/hub" in (hub / "asked").read_text(), 20)
    time.sleep(3)
    assert "Bearer" not in (hub / "asked").read_text()


def test_a_member_opens_the_hub_in_the_browser_logged_in(member):
    app, _, hub = member()
    (hub / "login-code.api").write_text('{"code": "one-time_C0de", "expires_in": 60}')
    saved = json.loads((app.folder / "hub.json").read_text())
    page = f"http://127.0.0.1:{int(saved['url'].rsplit(':', 1)[1]) + 1}/"
    app.command("open")
    until(app.browser)
    assert app.browser() == [page + "#code=one-time_C0de"]
    assert f"/v1/admin/login-code Bearer {KEY}" in (hub / "asked").read_text()
    assert not any(KEY in (r["CommandLine"] or "") for r in descendants(app.process.pid, ""))
    assert not any(KEY.encode() in f.read_bytes() for f in (app.folder / "logs").glob("*"))
    (hub / "login-code.api").write_text('{"error": {"code": 404}}')  # a hub from before this: its page asks
    app.command("open")
    until(lambda: len(app.browser()) == 2)
    assert app.browser()[1] == page


def test_a_false_hub_that_copies_the_id_gets_no_key(member):
    """What answers at the saved address says all that the real hub says, but does not have its certificate."""
    app, _, hub = member()
    (hub / "login-code.api").write_text('{"code": "x"}')
    (app.folder / "no-hub.txt").touch()
    time.sleep(2)  # what was asked before that is over
    (hub / "asked").write_text("")
    before = app.asked().count("find-hub")
    app.command("open")
    dialog = until(lambda: windows(app.process.pid).get("dialog") or app.browser())
    assert app.browser() == []
    text = ctypes.create_unicode_buffer(500)
    u32.GetDlgItemTextW(W.HWND(dialog), 0xFFFF, text, 500)
    assert "Không tìm thấy máy chủ của hub" in text.value and "không gửi key" in text.value
    u32.PostMessageW(dialog, CLOSE, 0, 0)
    until(lambda: app.asked().count("find-hub") >= before + 3, 30)  # the page "Máy này" asked too
    assert "Bearer" not in (hub / "asked").read_text()


def test_this_machine_on_a_host(gui, tmp_path):
    state = tmp_path / "hồ sơ"
    api(state, {**ROW, "name": "PC-A", "gpu": None})
    (state / "worker.json").write_text(json.dumps({"machine_id": ME, "name": "PC-A"}))
    debug = shell.free_ports()
    app = gui(debug=debug, lan=False)
    app.wait_state(**ALONE)
    until(lambda: asked(app, "/seen"))
    app.command("machine")
    with page_of(debug) as page:
        page.get_by_text("PC-A, máy chủ của hub này.").wait_for()
        page.get_by_text("Không có GPU dùng được").wait_for()
        page.get_by_text("Máy khác chưa vào được").wait_for()
        assert page.get_by_role("button", name="Biến máy này thành máy chủ").count() == 0
        picture(page, "machine-host")
        shell.kill(app.pid("router"))  # what happens to the hub does not take the page away
        app.wait_state(view="restarting")
        app.wait_state(**ALONE)
        assert "view=machine" in page.url
        click(page, "Model", exact=True)
        until(lambda: asked(app, "/hash") == ["/hash?model"])


def test_becoming_the_host(member):
    app, debug, _ = member(lan=True)
    with page_of(debug) as page:
        click(page, "Biến máy này thành máy chủ")
        dialog = page.get_by_role("dialog")
        dialog.get_by_text("Biến PC-B thành máy chủ?").wait_for()
        text = dialog.inner_text()
        for told in ("ngày 26/12/2026", "Việc đang chờ và kết quả chưa lấy", "Model nằm trên PC-A", "phải đổi địa chỉ"):
            assert told in text, text
        picture(page, "become-host")
        page.keyboard.press("Escape")
        assert "promote" not in app.asked()
        click(page, "Biến máy này thành máy chủ")
        click(page, "Biến thành máy chủ", exact=True)
        page.get_by_role("heading", name="Đang biến máy này thành máy chủ…").wait_for()
        picture(page, "becoming-host")
        app.wait(lambda e: e["event"] == "promoted")
        page.get_by_text("Máy này giờ là máy chủ").wait_for()
        app.wait_state(**GOOD, role="host")
        page.get_by_text("PC-B, máy chủ của hub này.").wait_for()


def test_a_refused_takeover_says_what_to_do(member):
    app, debug, _ = member(lan=True, backup=False, plan={"no-backup": ""})
    with page_of(debug) as page:
        click(page, "Biến máy này thành máy chủ")
        page.get_by_role("dialog").get_by_text("chưa có bản sao cấu hình").wait_for()
        click(page, "Biến thành máy chủ", exact=True)
        page.get_by_role("alert").get_by_text("Bật máy chủ lên rồi thử lại").wait_for()
        picture(page, "become-host-refused")
    assert len(app.marks("worker")) == 1


def test_no_takeover_while_nobody_could_reach_the_new_host(member, firewall):
    app, debug, _ = member()
    firewall.answer.write_text("broken")
    with page_of(debug) as page:
        click(page, "Biến máy này thành máy chủ")
        click(page, "Biến thành máy chủ", exact=True)
        heading(page, "Cho máy khác vào hub")
        click(page, "Cho phép")
        page.get_by_text("Windows không cho thêm luật tường lửa").wait_for()
        page.get_by_text("Máy này vẫn như cũ.").wait_for()
        assert firewall.read() == []  # the first rule was made, and taken back
        app.command("promote")  # nor by another way
        app.wait(lambda e: e["event"] == "state" and e["refused"] and e["refused"]["reason"] == "lan_closed")
    assert "promote" not in app.asked()


def test_the_tray_tells_of_a_new_host(member):
    app, debug, hub = member()
    api(hub, host="d", epoch=2)
    (app.folder / "worker.txt").write_text("changed")  # the worker leaves with 79 once, as after such a change
    app.command("restart")
    app.wait(lambda e: e["event"] == "host changed" and e["name"] == "PC-A", 30)
    app.wait_state(line="Đã nối với hub. PC-A đang là máy chủ")
    assert app.state["menu"][0] == app.state["line"]
    with page_of(debug) as page:
        page.get_by_text("PC-A đang là máy chủ").wait_for()


def test_the_old_host_tells_that_it_was_replaced(gui, tmp_path):
    (tmp_path / "hồ sơ").mkdir()
    app = gui("host", "--autostart", plan={"newer": ""})
    app.wait_state(role="worker", tray="good")
    u32.PostMessageW(until(lambda: windows(app.process.pid).get("dialog")), CLOSE, 0, 0)


def modules(pid):
    """The programs and libraries a process has loaded."""
    script = f"[Console]::OutputEncoding = [Text.Encoding]::UTF8; (Get-Process -Id {pid}).Modules.FileName"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True).stdout
    return [Path(line) for line in out.decode().splitlines()]


def test_no_library_is_loaded_from_the_apps_folder(gui, tmp_path):
    """The user can write there, and the firewall step runs the same program with administrator rights. All libraries
    of a running app, with its window open, lie next to the program: real ones, so that each would work."""
    first = gui()
    first.wait_state(**GOOD)
    until(lambda: asked(first, "/seen"))
    system = Path(os.environ["SystemRoot"], "System32")
    loaded = {m for m in modules(first.process.pid) if m.suffix.lower() == ".dll" and m.parent == system}
    assert first.quit() == 0 and len(loaded) > 40
    folder = tmp_path / "installed"
    folder.mkdir()
    exe = Path(shutil.copy2(shell.EXE, folder / "app.exe"))
    for library in loaded:
        shutil.copy2(library, folder)
    app = gui(exe=exe)
    app.wait_state(**GOOD)
    until(lambda: len(asked(app, "/seen")) == 2)  # the web view works
    ours = [m.name for m in modules(app.process.pid) if m.parent == folder]
    assert ours == ["app.exe"]
