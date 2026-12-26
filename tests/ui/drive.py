"""Browser half of tests/test_ui_browser.py: <page url> <chromium> <key>. Not for running by hand."""
import json, sys

from playwright.sync_api import expect, sync_playwright

URL, SHELL, KEY = sys.argv[1:]
EVIL = "<img src=x onerror=alert(1)>"
expect.set_options(timeout=5000)
sent, problems = [], []  # (method, path) of every request of every tab; console errors


def hub(code):
    """Evaluate `code` in the pytest process, where the fakes live."""
    print("?" + code, flush=True)
    return json.loads(sys.stdin.readline())


def upstream(name, method, path):
    return hub(f"sum((r.method, r.path) == ({method!r}, {path!r}) for r in {name}.requests)")


def requests(part):
    return sum(part in path for _, path in sent)


def tick(page, ms=10000):
    """Run the page's timers forward in small steps: a jump would also expire the timeout of a request in flight."""
    for _ in range(ms // 1000):
        page.clock.run_for(1000)
        page.wait_for_timeout(30)


def narrow(page):
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


with sync_playwright() as pw:
    context = pw.chromium.launch(executable_path=SHELL).new_context()
    context.set_default_timeout(5000)
    context.on("request", lambda r: sent.append((r.method, r.url.split("/", 3)[3])))

    def open_page():
        page = context.new_page()
        # the browser's own line for a deliberate 4xx/5xx is not a problem of the page
        page.on("console", lambda m: m.type in ("error", "warning") and "Failed to load resource" not in m.text
                and problems.append(m.text))
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("dialog", lambda d: (problems.append("dialog " + d.message), d.dismiss()))
        page.clock.install()
        page.goto(URL)
        return page

    def sign_in(page, key):
        page.fill("#key", key)
        page.check("#remember")
        page.click("#login-button")

    page = open_page()
    attention = page.locator("#attention")

    # login
    sign_in(page, "wrong-key")
    expect(page.locator("#login-message")).to_contain_text("không đúng")
    expect(page.locator("#app")).to_be_hidden()
    sign_in(page, KEY)
    expect(attention).to_have_text("Mọi thứ đang dùng được.")
    expect(page.locator("#machines h3")).to_have_text(EVIL)
    page.click("#tab-model")
    expect(page.locator("#models")).to_contain_text(EVIL)
    page.click("#tab-tong-quan")

    # an open page: polls the machines only, and nothing at all while hidden
    before = requests("v1/models"), requests("health")
    for _ in range(3):
        tick(page)
    assert requests("v1/models") == before[0], "idle page asked /v1/models"
    assert requests("health") >= before[1] + 2, "visible page does not poll /health"
    page.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});"
                  "document.dispatchEvent(new Event('visibilitychange'))")
    before = len(sent)
    for _ in range(3):
        tick(page)
    assert len(sent) == before, f"hidden page sent {sent[before:]}"
    page.evaluate("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")

    # a capability that stops reporting while its machine stays
    hub(f"nc.rows.append(row('moss-music', 'ready', {EVIL!r}, age=99))")
    tick(page)
    expect(attention).to_contain_text("Model moss-music không dùng được")
    expect(attention).not_to_contain_text("Mọi thứ đang dùng được")

    # Muse switched off by its proxy: said in the overview, send locked
    hub("ok(muse, 'GET', '/readyz', body={'status': 'no_account', 'reason': 'proxy_failed'})")
    page.click("#recheck")
    expect(attention).to_contain_text("Muse không dùng được")
    expect(attention).to_contain_text("Proxy hỏng")
    page.click("#tab-dung-thu")
    tries = page.locator("#dung-thu")
    panel = tries.locator("form.try-panel:visible")
    send = panel.locator("button[type=submit]")
    card = tries.locator(".try-card")
    tries.locator("[data-kind=video]").click()
    panel.locator("select").first.select_option("muse-video")
    expect(send).to_be_disabled()
    expect(panel.locator(".notice:not(.try-confirm)")).to_contain_text("Proxy hỏng")
    hub("ok(muse, 'GET', '/readyz', body={'status': 'ok'})")
    page.click("#recheck")
    expect(send).to_be_enabled()

    # chat streams, keeps HTML as text, and asks 9router to add nothing
    tries.locator("[data-kind=chat]").click()
    panel.locator("textarea").fill("hi")
    send.click()
    answer = panel.locator(".try-msg .try-text").last
    expect(answer).to_have_text("first")  # the rest is still held back
    hub("gate.set()")
    expect(answer).to_have_text("first " + EVIL)
    expect(page.locator("main img")).to_have_count(0)
    assert hub("[r.headers.get('x-9router-token-saver') for r in nine.requests if r.method == 'POST']") == ["off"]

    # one double click, one video
    tries.locator("[data-kind=video]").click()
    prompt = panel.locator("textarea")
    prompt.fill("boat")
    send.dblclick()
    expect(send).to_be_enabled()
    page.wait_for_timeout(500)
    assert upstream("muse", "POST", "/v1/videos") == 1, "double click sent twice"

    # flow-video asks before spending credit
    hub("ok(muse, 'POST', '/v1/videos', body={'id': 'v1'})")
    hub("ok(muse, 'GET', '/v1/videos/v1', body={'status': 'processing'})")
    panel.locator("select").first.select_option("flow-video")
    send.click()
    panel.get_by_role("button", name="Thôi, không tạo").click()
    page.wait_for_timeout(300)
    assert upstream("muse", "POST", "/v1/videos") == 1, "declined, yet sent"
    send.click()
    panel.get_by_role("button", name="Dùng credit và tạo video").dblclick()
    expect(card.filter(has_text="flow-video")).to_contain_text("Đang xếp hàng")
    page.wait_for_timeout(300)
    assert upstream("muse", "POST", "/v1/videos") == 2, "confirm did not send exactly once"

    # a reload picks the pending video up again; once the hub forgot it, asking stops
    page.reload()
    video = card.filter(has_text="flow-video")
    expect(video).to_have_count(1)
    tick(page)
    expect(video).to_contain_text("Đang tạo")
    hub("ok(muse, 'GET', '/v1/videos/v1', status=404, body={'error': 'gone'})")
    tick(page)
    expect(video).to_contain_text("đã hết hạn")
    before = requests("v1/videos/v1")
    for _ in range(3):
        tick(page)
    assert requests("v1/videos/v1") == before, "still asking for an expired task"

    # phone width, every tab
    page.set_viewport_size({"width": 375, "height": 800})
    for tab in ("tong-quan", "model", "dung-thu"):
        page.click(f"#tab-{tab}")
        assert narrow(page), f"{tab} scrolls sideways at 375 px"

    # logout in another tab: this one logs out too, forgets the pending video and goes quiet
    hub("ok(muse, 'POST', '/v1/videos', body={'id': 'v2'})")
    hub("ok(muse, 'GET', '/v1/videos/v2', body={'status': 'processing'})")
    tries.locator("[data-kind=video]").click()
    panel.locator("select").first.select_option("muse-video")
    panel.locator("textarea").fill("boat")
    send.click()
    expect(card.first).to_contain_text("Đang xếp hàng")  # said once the id is saved
    assert "v2" in page.evaluate("localStorage.getItem('aihub.pending')")
    other = open_page()
    expect(other.locator("#app")).to_be_visible()
    other.click("#logout")
    expect(page.locator("#login")).to_be_visible()
    assert page.evaluate("localStorage.getItem('aihub.pending')") is None, "pending tasks left behind"
    page.wait_for_timeout(300)
    before = len(sent)
    for _ in range(3):
        tick(page)
    assert len(sent) == before, f"still sending after logout: {sent[before:]}"

    assert not problems, problems
print("done")
