"""Browser half of tests/test_ui_browser.py: <scenario> <page url> <chromium, or "" for Edge> <key>. Not for running
by hand. A scenario is a function below; problems of the page (console, sideways scroll) fail each of them."""
import json, re, sys

from playwright.sync_api import expect, sync_playwright

SCENARIO, URL, SHELL, KEY = sys.argv[1:]
EVIL = "<img src=x onerror=alert(1)>"
expect.set_options(timeout=5000)
sent, problems = [], []  # (method, path) of every request of every tab; console errors
# What the page copies, as on plain http, where there is no navigator.clipboard. The clipboard of this PC
# stays as it is.
COPIED = """Object.defineProperty(navigator, "clipboard", { value: undefined });
document.addEventListener("copy", (e) => { window.copied = document.activeElement.value; e.preventDefault(); });"""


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


def go(page, view):
    page.click(f'#nav a[href="#{view}"]')
    expect(page.locator(f"#view-{view}")).to_be_visible()


def open_page(path="", **options):
    page = (browser.new_context(**options) if options else shared).new_page()
    page.set_default_timeout(5000)
    page.on("request", lambda r: sent.append((r.method, r.url.split("/", 3)[3])))
    # the browser's own line for a deliberate 4xx/5xx is not a problem of the page
    page.on("console", lambda m: m.type in ("error", "warning") and "Failed to load resource" not in m.text
            and problems.append(m.text))
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("dialog", lambda d: (problems.append("dialog " + d.message), d.dismiss()))
    page.add_init_script(COPIED)
    page.clock.install()
    page.goto(URL + path)
    return page


def sign_in(page, key):
    page.fill("#key", key)
    page.check("#remember")
    page.click("#login-button")


def copied(page, name):
    page.get_by_role("button", name=name, exact=True).click()
    return page.evaluate("copied")


def whole_page():
    page = open_page()
    attention = page.locator("#headline")

    # login
    sign_in(page, "wrong-key")
    expect(page.locator("#login-message")).to_contain_text("không đúng")
    expect(page.locator("#app")).to_be_hidden()
    sign_in(page, KEY)
    expect(attention).to_contain_text("Mọi thứ đang dùng được")
    expect(page.locator("#machines h2")).to_have_text(EVIL)
    go(page, "model")
    expect(page.locator("#models")).to_contain_text(EVIL)
    go(page, "tong-quan")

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
    expect(attention).to_contain_text("moss-music không dùng được")
    expect(attention).not_to_contain_text("Mọi thứ đang dùng được")

    # Muse switched off by its proxy: said in the overview, send locked
    hub("ok(muse, 'GET', '/readyz', body={'status': 'no_account', 'reason': 'proxy_failed'})")
    page.click("#recheck")
    expect(attention).to_contain_text("Muse không dùng được")
    expect(attention).to_contain_text("Proxy hỏng")
    go(page, "dung-thu")
    tries = page.locator("#dung-thu")
    panel = tries.locator("form.try-panel:visible")
    send = panel.locator("button[type=submit]")
    card = tries.locator(".try-card")
    tries.locator(".seg [data-kind=video]").click()
    panel.locator("[data-model=muse-video]").click()
    expect(send).to_be_disabled()
    expect(panel.locator(".try-note")).to_contain_text("Proxy hỏng")
    hub("ok(muse, 'GET', '/readyz', body={'status': 'ok'})")
    page.click("#recheck")
    expect(send).to_be_enabled()

    # chat streams, keeps HTML as text, and asks 9router to add nothing
    tries.locator(".seg [data-kind=chat]").click()
    panel.locator("textarea").fill("hi")
    send.click()
    answer = panel.locator(".talk .it").last
    expect(answer).to_have_text("first")  # the rest is still held back
    hub("gate.set()")
    expect(answer).to_have_text("first " + EVIL)
    expect(page.locator("main img")).to_have_count(0)
    assert hub("[r.headers.get('x-9router-token-saver') for r in nine.requests if r.method == 'POST']") == ["off"]

    # one double click, one video
    tries.locator(".seg [data-kind=video]").click()
    prompt = panel.locator("textarea")
    prompt.fill("boat")
    send.dblclick()
    expect(send).to_be_enabled()
    page.wait_for_timeout(500)
    assert upstream("muse", "POST", "/v1/videos") == 1, "double click sent twice"

    # flow-video asks before spending credit
    hub("ok(muse, 'POST', '/v1/videos', body={'id': 'v1'})")
    hub("ok(muse, 'GET', '/v1/videos/v1', body={'status': 'processing'})")
    panel.locator("[data-model=flow-video]").click()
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
        go(page, tab)
        assert narrow(page), f"{tab} scrolls sideways at 375 px"

    # logout in another tab: this one logs out too, forgets the pending video and goes quiet
    hub("ok(muse, 'POST', '/v1/videos', body={'id': 'v2'})")
    hub("ok(muse, 'GET', '/v1/videos/v2', body={'status': 'processing'})")
    tries.locator(".seg [data-kind=video]").click()
    panel.locator("[data-model=muse-video]").click()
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


def fresh_hub():
    """Hub trống vẫn dễ hiểu, then: Dịch vụ từng chạy nay hỏng"""
    page = open_page(f"#key={KEY}")
    head = page.locator("#headline")
    expect(head.locator("h1")).to_have_text("Hub đã chạy")
    expect(head).to_contain_text("mời thêm máy")
    expect(head.locator(".say")).to_have_count(0)
    expect(head.get_by_role("button", name="Mời máy")).to_be_visible()
    for word in ("9router", "Muse", "Flow", "D3", "d3", "Docker"):
        expect(page.locator("#view-tong-quan")).not_to_contain_text(word)
    expect(page.locator("#muse")).to_be_hidden()
    assert page.locator("#announce").text_content() == "Hub đã chạy"
    go(page, "model")
    expect(page.locator("#models li").filter(has_text="9router")).to_contain_text("Chưa cài")
    expect(page.locator("#models li").filter(has_text="Muse và Flow")).to_contain_text("Chưa cài")
    expect(page.locator("#models .bad")).to_have_count(0)
    go(page, "dung-thu")
    expect(page.locator("#dung-thu")).to_contain_text("Khi có model")
    expect(page.locator("#dung-thu button:visible")).to_have_count(0)

    hub("ok(nine, 'GET', '/v1/models', body={'data': [{'id': 'cx/a'}]})")
    page.click("#recheck")
    go(page, "tong-quan")
    expect(head.locator("h1")).to_have_text("Mọi thứ đang dùng được")
    hub("ok(nine, 'GET', '/v1/models', status=500, body={'error': 'x'})")
    page.click("#recheck")
    expect(head.locator("h1")).to_have_text("9router không trả lời")
    go(page, "model")
    row = page.locator("#models li").filter(has_text="9router")
    expect(row).to_contain_text("Không trả lời")
    expect(row).not_to_contain_text("Chưa cài")


def call_the_hub():
    """Lấy key để gọi API"""
    page = open_page(f"#key={KEY}")
    use = page.locator("#use")
    expect(use).to_contain_text("ai-hub.local")
    text = "document.body.innerText + [...document.querySelectorAll('*')].flatMap(" \
           "(n) => [...n.attributes].map((a) => a.value)).join()"
    assert KEY not in page.evaluate(text), "the key shows before anybody asked"
    key = copied(page, "Chép key")
    expect(use.get_by_role("button", name="Chép key")).to_contain_text("Đã chép")
    assert KEY not in page.evaluate(text), "copying showed the key"
    base = copied(page, "Chép địa chỉ Chỉ máy này")
    assert hub(f"status({base + '/models'!r}, {key!r})") == 200
    assert hub(f"status({base + '/models'!r}, 'x')") == 401
    use.get_by_role("button", name="Hiện key").click()
    expect(use).to_contain_text(KEY)
    use.get_by_role("button", name="Che key").click()
    expect(use).not_to_contain_text(KEY)
    assert copied(page, "Chép link") == f"http://ai-hub.local:{URL.split(':')[2].strip('/')}/#key={KEY}"
    expect(page.locator("#reach svg.qr path")).to_have_attribute("d", re.compile("^M0 0h1v1h-1z"))


def login_link():
    """Mở trang trên điện thoại"""
    phone = {"viewport": {"width": 390, "height": 800}, "has_touch": True}
    page = open_page(f"#key={KEY}", **phone)
    expect(page.locator("#headline h1")).to_have_text("Mọi thứ đang dùng được")
    assert "key" not in page.url and KEY not in page.url
    page.reload()
    expect(page.locator("#app")).to_be_visible()
    assert KEY not in page.url and narrow(page)
    # a new link beats the key that is stored, also in a page that is open
    page.evaluate("localStorage.setItem('aihub.key', 'old-key')")
    page.goto("about:blank")
    page.goto(f"{URL}#key={KEY}")
    expect(page.locator("#headline h1")).to_have_text("Mọi thứ đang dùng được")
    assert page.evaluate("localStorage.getItem('aihub.key')") == KEY
    page.evaluate("location.hash = 'key=wrong'")
    expect(page.locator("#login-message")).to_contain_text("Key không đúng")
    page.evaluate(f"location.hash = 'key={KEY}'")
    expect(page.locator("#app")).to_be_visible()
    assert KEY not in page.url
    # not remembered: only this tab has it
    other = open_page(viewport={"width": 390, "height": 800})
    other.fill("#key", KEY)
    other.uncheck("#remember")
    other.keyboard.press("Enter")
    expect(other.locator("#app")).to_be_visible()
    assert other.evaluate("[localStorage.length, sessionStorage.length]") == [0, 1]


def machines():
    """Two machines of one name, one offline, one with a copied id; rename, installs, queue and cancel."""
    page = open_page(f"#key={KEY}")
    head, shelf = page.locator("#headline"), page.locator("#machines")
    names = shelf.locator("h2")
    expect(names).to_have_text(["PC (0001)", "PC (0002)", "Mac"])
    first, second, mac = (shelf.locator("article").nth(i) for i in range(3))
    expect(head).to_contain_text("Mac mất liên lạc 3 phút")
    expect(mac).to_contain_text("Mất liên lạc 3 phút")
    expect(head).to_contain_text("gemma chưa dùng được")
    expect(first).to_contain_text("còn 4,0 GB trống")
    expect(first.locator(".bl")).to_have_text(["qwen6,0 GB", "Khác6,0 GB"])  # 16 - 4 free - 6 of the model
    share = first.locator(".bl").first.evaluate("(n) => n.offsetWidth / n.parentElement.clientWidth")
    assert abs(share - 6 / 16) < .03, share
    expect(second).to_contain_text("qua Tailscale")
    expect(first.locator(".bl.run")).to_have_count(1)  # it works

    # another name, and no installs: only what changed is sent, the machine's own answer is shown
    second.get_by_role("button", name="Sửa máy PC (0002)").click()
    dialog = page.get_by_role("dialog", name="Máy PC (0002)")
    dialog.get_by_label("Tên máy").fill("  ")
    dialog.get_by_role("button", name="Lưu").click()
    expect(dialog.get_by_role("alert")).to_contain_text("1 tới 40")
    dialog.get_by_label("Tên máy").fill(EVIL)
    dialog.get_by_role("button", name="Lưu").click()
    expect(dialog).to_be_hidden()
    expect(names).to_have_text(["PC", EVIL, "Mac"])
    assert hub("changes") == [{"name": EVIL}]
    second.locator(".edit").click()
    page.get_by_label("Cho hub cài model vào máy này").uncheck()
    page.get_by_role("button", name="Lưu").click()
    expect(second).to_contain_text("không nhận cài model")
    assert hub("changes")[1:] == [{"accept_installs": False}]
    hub("state.update(refuse=True)")
    first.locator(".edit").click()
    page.get_by_label("Tên máy").fill("New")
    page.get_by_role("button", name="Lưu").click()
    expect(page.locator("dialog [role=alert]")).to_contain_text("không ghi được")
    page.keyboard.press("Escape")
    mac.locator(".edit").click()
    expect(page.get_by_role("button", name="Lưu")).to_be_disabled()
    page.keyboard.press("Escape")

    # what runs and waits
    lines = page.locator("#queue li")
    expect(lines).to_have_count(3)
    expect(lines.nth(0)).to_contain_text("Đang chạy")
    expect(lines.nth(1)).to_contain_text("khoảng 20 giây nữa")
    expect(lines.nth(2)).to_contain_text("còn 2 việc đứng trước")
    expect(lines.nth(0).get_by_role("button")).to_have_count(0)
    lines.nth(1).get_by_role("button").click()
    expect(page.locator(".toast")).to_contain_text("Đã huỷ")
    expect(lines).to_have_count(2)
    lines.nth(1).get_by_role("button").click()
    expect(page.locator(".toast")).to_contain_text("vừa bắt đầu chạy")

    # a copied folder
    hub("machines[1].update(duplicate_id=True)")
    tick(page)
    expect(head).to_contain_text("Hai máy dùng chung một mã")
    page.set_viewport_size({"width": 375, "height": 800})
    assert narrow(page)

    # the hub is gone: the last numbers stay, marked as old, and nothing offers to use it
    page.route("**/*", lambda route: route.abort())
    tick(page)
    expect(head.locator("h1")).to_have_text("Không liên lạc được với AI Hub")
    expect(head).to_contain_text("Đang hiện số lúc")
    expect(names).to_have_count(3)
    expect(page.locator("#use")).to_be_hidden()


def invite():
    """Lấy mã từ điện thoại; with the real pairing server of the hub on 127.0.0.1."""
    page = open_page(f"#key={KEY}", viewport={"width": 390, "height": 800})
    expect(page.locator("#app")).to_be_visible()
    page.goto(URL + "#moi")  # as the app for the desktop does
    dialog = page.locator("dialog")
    expect(page.locator("#invite-code")).to_have_text(re.compile(r"^\d{4} \d{4}$"))
    assert page.url.endswith("#tong-quan")
    code = copied(page, "Chép mã")
    assert code == page.locator("#invite-code").text_content().replace(" ", "")
    expect(dialog).to_contain_text(re.compile(r"Mã còn dùng được (10:00|9:\d\d)"))
    tick(page, 3000)
    expect(dialog).to_contain_text(re.compile(r"9:5\d"))
    assert narrow(page)
    expect(page.locator("#use")).to_contain_text("http://192.168.1.30:")
    expect(page.locator("#use")).to_contain_text("http://100.64.0.1:")
    expect(page.locator("#reach .seg button")).to_have_text(["192.168.1.30", "Tailscale", "ai-hub.local"])

    # closing keeps the code, and asking again shows the same one
    page.keyboard.press("Escape")
    page.click("#invite")
    expect(page.locator("#invite-code")).to_have_text(f"{code[:4]} {code[4:]}")
    hub(f"join({code!r})")
    tick(page, 3000)
    expect(dialog).to_contain_text("Máy mới đã vào hub")
    expect(page.locator("#machines")).to_contain_text("Máy mới")
    dialog.get_by_role("button", name="Mời máy nữa").click()
    expect(page.locator("#invite-code")).not_to_have_text(f"{code[:4]} {code[4:]}")
    dialog.get_by_role("button", name="Huỷ mã").click()
    expect(dialog).to_contain_text("Đã huỷ mã")
    dialog.get_by_role("button", name="Đóng").click()

    # each way to fail says what to do
    for reason, words in (("not_host", "không còn là máy chủ"), ("lan_disabled", "cho phép dùng mạng nhà"),
                          ("pair_port_in_use", "Cổng 8132 đang bận"), ("no_lan_address", "chưa nối mạng")):
        hub(f"state.update(invite={reason!r})")
        page.click("#invite")
        expect(dialog.get_by_role("alert")).to_contain_text(words)
        dialog.get_by_role("button", name="Đóng").click()


def keyboard():
    """Everything with the keyboard, what is focused can be seen, and nothing is too small to touch or to read."""
    focus = """() => { const n = document.activeElement, s = getComputedStyle(n), p = n.closest(".paste");
      return [n.getAttribute("aria-label") || n.innerText.trim() || n.id,
        (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 2)
          || (p && getComputedStyle(p).boxShadow !== "none")]; }"""

    def walk(page, until, key="Tab"):
        """Tab until the control named `until` -> every name on the way."""
        names = []
        for _ in range(60):
            page.keyboard.press(key)
            name, visible = page.evaluate(focus)
            assert visible, f"no focus to see on {name!r}"
            names.append(name)
            if name == until:
                return names
        raise AssertionError(f"{until!r} not reached: {names}")

    page = open_page()
    expect(page.locator("#key")).to_be_focused()
    page.keyboard.type(KEY)
    page.keyboard.press("Enter")
    expect(page.locator("#headline h1")).to_be_visible()
    expect(page.locator("#machines h2")).to_have_count(3)
    seen = walk(page, "Đăng xuất")
    for name in ("Model", "Dùng thử", "Mời máy", "Sửa máy PC (0001)", "Chép link", "Chép key", "Kiểm tra lại"):
        assert name in seen, f"{name!r} is not in {seen}"
    walk(page, "Sửa máy PC (0002)", "Shift+Tab")
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog")).to_be_visible()
    tick(page)  # polling rebuilds the page behind the dialog
    page.keyboard.press("Escape")
    expect(page.get_by_role("button", name="Sửa máy PC (0002)")).to_be_focused()
    walk(page, "Dùng thử", "Shift+Tab")
    page.keyboard.press("Enter")
    expect(page.locator("#view-dung-thu h1")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    walk(page, "Tin nhắn")
    page.keyboard.type("hi")
    page.keyboard.press("Enter")
    expect(page.locator(".talk .it")).to_have_text("hello")

    small = """() => [...document.querySelectorAll("button, a, select, textarea, input, summary")]
      .filter((n) => n.checkVisibility() && !n.closest("small, p"))
      .map((n) => [n.closest(".tick, .paste") || n, n]).map(([box, n]) => [box.getBoundingClientRect(), n])
      .filter(([r]) => r.height < 43.5 || r.width < 24)
      .map(([r, n]) => `${n.outerHTML.slice(0, 80)} ${r.width}x${r.height}`)"""
    # contrast of every text with the nearest background colour that is not see-through (WCAG 2, 1.4.3)
    faint = """() => {
      const canvas = Object.assign(document.createElement("canvas"), { width: 1, height: 1 })
        .getContext("2d", { willReadFrequently: true });
      const rgb = (c) => {
        canvas.clearRect(0, 0, 1, 1);
        canvas.fillStyle = c;
        canvas.fillRect(0, 0, 1, 1);
        return [...canvas.getImageData(0, 0, 1, 1).data];
      };
      const light = (c) => rgb(c).slice(0, 3).map((v) => v / 255)
        .map((v) => (v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4))
        .reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
      const behind = (n) => {
        while (rgb(getComputedStyle(n).backgroundColor)[3] < 255) n = n.parentElement;
        return getComputedStyle(n).backgroundColor;
      };
      const out = [];
      for (const n of document.querySelectorAll("body *")) {
        const texts = [...n.childNodes].filter((t) => t.nodeType === 3 && t.data.trim());
        const hint = n.placeholder && getComputedStyle(n, "::placeholder").color;
        if (!n.checkVisibility() || (!texts.length && !hint)) continue;
        if (n.closest(".hush, :disabled, .off .case, svg")) continue;
        const s = getComputedStyle(n), px = parseFloat(s.fontSize);
        const big = px >= 24 || (px >= 18.66 && s.fontWeight >= 700);
        const [a, b] = [light(hint || s.color), light(behind(n))].sort((x, y) => y - x);
        const ratio = (a + .05) / (b + .05);
        if (ratio < (big ? 3 : 4.5))
          out.push(`${(texts[0]?.data || n.placeholder).trim().slice(0, 40)}: ${ratio.toFixed(2)}`);
      }
      return out; }"""
    def none(page, find, what):
        found = page.evaluate(find)
        assert not found, f"{what}: {found}"

    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme, reduced_motion="reduce")
        for width in (1180, 390):
            page.set_viewport_size({"width": width, "height": 900})
            for view in ("tong-quan", "model", "dung-thu"):
                go(page, view)
                none(page, small, f"{view} at {width}: too small to touch")
                none(page, faint, f"{view} {theme}: too little contrast")
                assert narrow(page), f"{view} scrolls sideways at {width}"
        go(page, "tong-quan")
        page.locator(".edit").first.click()
        none(page, small, "dialog"), none(page, faint, "dialog")
        page.keyboard.press("Escape")
        assert page.locator(".run").first.evaluate("(n) => getComputedStyle(n).animationName") == "none"
        out = open_page(color_scheme=theme)
        expect(out.locator("#login")).to_be_visible()
        none(out, small, "login"), none(out, faint, "login")


with sync_playwright() as pw:
    browser = pw.chromium.launch(**({"executable_path": SHELL} if SHELL else {"channel": "msedge"}))
    shared = browser.new_context()
    globals()[SCENARIO]()
    assert not problems, problems
print("done")
