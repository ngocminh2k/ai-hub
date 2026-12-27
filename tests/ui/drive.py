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
    expect(head).to_contain_text("cài model đầu tiên")
    expect(head.locator(".say")).to_have_count(0)
    expect(page.get_by_role("button", name="Mời máy")).to_be_visible()
    for word in ("9router", "Muse", "Flow", "D3", "d3", "Docker"):
        expect(page.locator("#view-tong-quan")).not_to_contain_text(word)
    expect(page.locator("#muse")).to_be_hidden()
    assert page.locator("#announce").text_content() == "Hub đã chạy"
    head.get_by_role("button", name="Cài model").click()
    expect(page.locator("#source")).to_be_focused()
    expect(page.locator("#view-model h1:visible")).to_have_text("Dán link để cài model đầu tiên")
    expect(page.locator("#view-model")).to_contain_text("Chưa có model nào")
    expect(page.locator("#view-model")).not_to_contain_text("công thức")
    expect(page.locator("#models li").filter(has_text="9router")).to_contain_text("Chưa cài")
    expect(page.locator("#models li").filter(has_text="Muse và Flow")).to_contain_text("Chưa cài")
    expect(page.locator("#models .bad")).to_have_count(0)
    go(page, "dung-thu")
    expect(page.locator("#dung-thu")).to_contain_text("Chưa có model chat")
    expect(page.locator("#dung-thu button:visible")).to_have_text(["Cài model"])
    page.locator("#dung-thu button:visible").click()
    expect(page.locator("#source")).to_be_focused()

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


def login_code():
    """Mở AI Hub ở một máy tham gia"""
    code, own = hub("new_code()"), {"viewport": {"width": 1100, "height": 760}}
    page = open_page(f"#code={code}", **own)
    expect(page.locator("#headline h1")).to_have_text("Mọi thứ đang dùng được")
    assert "code" not in page.url and page.evaluate("localStorage.getItem('aihub.key')") == KEY
    page.evaluate(f"location.hash = 'code={code}'")  # used: whoever is logged in stays so
    page.wait_for_timeout(300)
    expect(page.locator("#app")).to_be_visible()
    assert "code" not in page.url
    page.goto("about:blank")
    page.goto(f"{URL}#code={code}")
    expect(page.locator("#app")).to_be_visible()
    other = open_page(f"#code={code}", **own)
    expect(other.locator("#login-message")).to_contain_text("Link này đã dùng rồi hoặc đã quá 60 giây")
    assert "code" not in other.url and sent.count(("POST", "v1/login")) == 4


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


FOCUS = """() => { const n = document.activeElement, s = getComputedStyle(n), p = n.closest(".paste");
  return [n.getAttribute("aria-label") || n.innerText.trim() || n.id,
    (s.outlineStyle !== "none" && parseFloat(s.outlineWidth) >= 2)
      || (p && getComputedStyle(p).boxShadow !== "none")]; }"""
SMALL = """() => [...document.querySelectorAll("button, a, select, textarea, input, summary")]
  .filter((n) => n.checkVisibility() && !n.closest("small, p"))
  .map((n) => [n.closest(".tick, .paste, .place") || n, n]).map(([box, n]) => [box.getBoundingClientRect(), n])
  .filter(([r]) => r.height < 43.5 || r.width < 24)
  .map(([r, n]) => `${n.outerHTML.slice(0, 80)} ${r.width}x${r.height}`)"""
# contrast of every text with the nearest background colour that is not see-through (WCAG 2, 1.4.3)
FAINT = """() => {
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


def walk(page, until, key="Tab"):
    """Tab until the control named `until` -> every name on the way."""
    names = []
    for _ in range(60):
        page.keyboard.press(key)
        name, visible = page.evaluate(FOCUS)
        assert visible, f"no focus to see on {name!r}"
        names.append(name)
        if name == until:
            return names
    raise AssertionError(f"{until!r} not reached: {names}")


def none(page, find, what):
    found = page.evaluate(find)
    assert not found, f"{what}: {found}"


def usable(page, what):
    """Every control can be touched, every text can be read, nothing is cut off."""
    none(page, SMALL, f"{what}: too small to touch")
    none(page, FAINT, f"{what}: too little contrast")
    assert narrow(page), f"{what} scrolls sideways"


def keyboard():
    """Everything with the keyboard, what is focused can be seen, and nothing is too small to touch or to read."""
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

    for theme in ("light", "dark"):
        page.emulate_media(color_scheme=theme, reduced_motion="reduce")
        for width in (1180, 390):
            page.set_viewport_size({"width": width, "height": 900})
            for view in ("tong-quan", "model", "dung-thu"):
                go(page, view)
                usable(page, f"{view} at {width}, {theme}")
        go(page, "tong-quan")
        page.locator(".edit").first.click()
        usable(page, "dialog")
        page.keyboard.press("Escape")
        assert page.locator(".run").first.evaluate("(n) => getComputedStyle(n).animationName") == "none"
        out = open_page(color_scheme=theme)
        expect(out.locator("#login")).to_be_visible()
        usable(out, "login")


def paste(page, link, answer=""):
    """Paste a link and press Enter; `answer`: the title of what comes, else the box says why nothing does."""
    page.fill("#source", link)
    page.press("#source", "Enter")
    if answer:
        expect(page.locator("#place h1")).to_have_text(answer)
        expect(page.locator("#place h1")).to_be_focused()
    return page.locator("#place") if answer else page.locator("#look-problem")


def install_a_link():
    """Cài xong; Máy không có GPU; Lần cài đầu trên một máy; then a chat with it, and no line twice anywhere."""
    page = open_page(f"#key={KEY}")
    head, going, rows = page.locator("#headline"), page.locator("#installing"), page.locator("#models li")
    expect(head).to_contain_text("Bước tiếp theo: cài model đầu tiên.")
    head.get_by_role("button", name="Cài model").click()
    expect(page.locator("#model-title")).to_have_text("Dán link để cài model đầu tiên")
    expect(page.locator("#recipes")).to_be_empty()

    place = paste(page, "https://huggingface.co/org/tiny-GGUF", "Đặt tiny vào máy nào?")
    expect(place).to_contain_text("Của org, giấy phép mit, dùng để chat. Chưa tải gì cả.")
    expect(place).to_contain_text("Chỉ cài model từ nguồn bạn tin.")
    expect(place.get_by_role("link", name="Trang của model")).to_have_attribute("href", re.compile("org/tiny-GGUF"))
    versions = place.get_by_role("group", name="Bản nén").get_by_role("button")
    expect(versions).to_have_text(["Q4_K_M 0,3 MB", "Q8_0 0,4 MB"])
    machines = place.get_by_role("radio")
    expect(machines).to_have_count(2)
    expect(place).to_contain_text("chạy bằng CPU nên chậm hơn nhiều")
    expect(place).to_contain_text("Hub chọn PC-A vì")
    versions.nth(1).click()
    expect(versions.nth(1)).to_have_attribute("aria-pressed", "true")
    expect(place.get_by_role("button", name="Cài vào PC-A, tải 0,4 MB")).to_be_enabled()
    versions.nth(0).click()
    place.locator("label").filter(has_text="PC-B").click()
    assert hub("rig.fetched()") == [], "weights were fetched before anybody agreed"

    # one double click, one model
    page.evaluate("() => { document.querySelector('.toast')?.remove(); }")
    place.get_by_role("button", name="Cài vào PC-B, tải 0,3 MB").dblclick()
    expect(place).to_be_hidden()
    expect(page.locator("#source")).to_have_value("")
    going_on = going.get_by_role("article", name="tiny-q4-k-m")
    expect(going_on.get_by_role("button", name="Dừng và gỡ tiny-q4-k-m")).to_be_focused()
    hub("b.held('verify')")
    assert hub("len(rig.get(ADMIN)['models'])") == 1
    expect(going_on).to_contain_text("Đang chuẩn bị trên PC-B…")
    expect(rows.filter(has_text="tiny")).to_have_count(0)  # it is above, once
    go(page, "tong-quan")
    expect(head).to_contain_text("Đang cài tiny-q4-k-m.")
    head.get_by_role("button", name="Xem tiến độ").click()
    hub("b.let_go('verify')")
    hub("b.held('test')")
    expect(going_on).to_contain_text("Đang chạy thử trên PC-B…")
    page.reload()  # nothing of this lives in the page
    expect(going_on).to_contain_text("Đang chạy thử trên PC-B…")
    hub("b.let_go('test')")
    expect(page.locator(".toast")).to_contain_text("tiny-q4-k-m: Sẵn sàng trên PC-B.")
    expect(going).to_be_empty()
    row = rows.filter(has_text="tiny-q4-k-m")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("PC-B")

    # chat
    row.get_by_role("button", name="Dùng thử tiny-q4-k-m").click()
    expect(page.locator("#view-dung-thu")).to_be_visible()
    tries = page.locator("#dung-thu")
    assert hub("rig.catalog()") == ["tiny-q4-k-m"]
    for each in ("select option", "[data-model]"):
        listed = page.evaluate(f"[...document.querySelectorAll('#dung-thu {each}')].map((n) => n.value || n.dataset.model)")
        assert listed.count("tiny-q4-k-m") <= 1, f"a model twice in {each}: {listed}"
    assert "tiny-q4-k-m" in listed
    page.get_by_role("textbox", name="Tin nhắn").fill("xin chào bạn")
    page.keyboard.press("Enter")
    expect(tries.locator(".talk .it").last).to_contain_text("Trảlờingắngọn")  # the fake sends the first message back
    expect(tries).to_contain_text("trên PC-B, trả lời trong")
    go(page, "tong-quan")
    expect(page.locator("#machines article").filter(has_text="PC-B")).to_contain_text("tiny-q4-k-m")

    # its machine goes off: the name of the machine is said, here and where one would chat
    hub("b.off()")
    tick(page)
    expect(head).to_contain_text("PC-B mất liên lạc")
    go(page, "model")
    expect(row).to_contain_text("PC-B đang tắt")
    go(page, "dung-thu")
    expect(tries).to_contain_text("PC-B đang tắt nên model này chưa dùng được.")


def goes_wrong():
    """Ổ đĩa đầy khi đang tải; Chạy thử hỏng; Máy hoặc mạng ngắt giữa chừng"""
    page = open_page(f"#key={KEY}")
    go(page, "model")
    going = page.locator("#installing")
    paste(page, "org/tiny-GGUF", "Đặt tiny vào máy nào?").get_by_role("button", name=re.compile("^Cài vào")).click()
    said = going.get_by_role("group", name="tiny-q4-k-m")
    expect(said).to_contain_text(re.compile(r"Cài hỏng: ổ đĩa của PC-A còn thiếu [\d,]+ (GB|MB)\."))
    expect(page.locator("#announce")).to_contain_text("tiny-q4-k-m")
    go(page, "tong-quan")
    expect(page.locator("#headline h1")).to_have_text("tiny-q4-k-m chưa cài được")
    go(page, "model")
    before = hub("rig.model()['rev']")
    said.get_by_role("button", name="Thử lại tiny-q4-k-m").click()  # nothing has changed: the same again
    hub(f"rig.until(lambda: rig.model()['rev'] > {before} and rig.failed('disk_full'))")
    tick(page, 3000)
    expect(said).to_contain_text("còn thiếu")

    # room again; the network breaks half way
    hub("(a.home / 'free').unlink()")
    said.get_by_role("button", name="Thử lại tiny-q4-k-m").click()
    now = going.get_by_role("article", name="tiny-q4-k-m")
    expect(now).to_contain_text(re.compile(r"Đang tải \d+% \(0,\d MB / 0,3 MB\) trên PC-A|Mạng đang lỗi, PC-A tự thử lại"))
    expect(now.get_by_role("progressbar")).to_have_attribute("aria-valuenow", re.compile(r"^\d+$"))
    hub("a.off()")
    expect(now).to_contain_text("PC-A đang tắt. Bật máy đó lại là cài tiếp.")
    hub("half.set()")
    hub("a.start() and None")
    tick(page)
    expect(page.locator("#models li").filter(has_text="tiny-q4-k-m")).to_have_count(1, timeout=15000)

    # a file no llama.cpp loads
    paste(page, "org/broken-GGUF", "Đặt broken vào máy nào?").get_by_role("button", name=re.compile("^Cài vào")).click()
    broken = going.get_by_role("group", name="broken-q4-0")
    expect(broken).to_contain_text("Cài hỏng: model không nạp lên được.", timeout=15000)
    broken.get_by_text("Chi tiết").click()
    expect(broken.locator("pre")).to_be_visible()
    tick(page)  # polling keeps what was opened
    expect(broken.locator("pre")).to_be_visible()
    expect(page.locator("#models li").filter(has_text="broken")).to_have_count(0)
    broken.get_by_role("button", name="Gỡ broken-q4-0").click()
    page.get_by_role("dialog").get_by_role("button", name="Gỡ broken-q4-0").click()
    expect(broken).to_have_count(0)
    expect(page.locator("#model-title")).to_be_focused()


def move_and_remove():
    """Chuyển máy; Máy mới hỏng khi đang chuyển; Trang cũ trên một máy khác; Gỡ model"""
    page = open_page(f"#key={KEY}")
    go(page, "model")
    row, going = page.locator("#models li").filter(has_text="tiny-q4-k-m"), page.locator("#installing")
    dialog = page.get_by_role("dialog")
    expect(row).to_contain_text("PC-A")

    # the new machine has no room: the old one keeps the model
    row.get_by_role("button", name="Chuyển máy: tiny-q4-k-m").click()
    expect(dialog.locator("h2")).to_have_text("Chuyển tiny-q4-k-m từ PC-A sang PC-B?")
    expect(dialog).to_contain_text("PC-B tải 0,3 MB.")
    expect(dialog).to_contain_text("Trong lúc đó model vẫn chạy trên PC-A")
    page.keyboard.press("Escape")
    expect(row.get_by_role("button", name="Chuyển máy: tiny-q4-k-m")).to_be_focused()
    assert hub("rig.model()['move']") is None, "closing the dialog moved the model"
    page.keyboard.press("Enter")
    dialog.get_by_role("button", name="Chuyển sang PC-B").click()
    said = going.get_by_role("group", name="tiny-q4-k-m")
    expect(said).to_contain_text("Chưa chuyển được tiny-q4-k-m sang PC-B")
    expect(said).to_contain_text("Cài hỏng: ổ đĩa của PC-B còn thiếu")
    expect(said).to_contain_text("Model vẫn ở PC-A.")
    said.get_by_role("button", name="Huỷ chuyển tiny-q4-k-m").click()
    expect(said).to_have_count(0)
    expect(row).to_contain_text("PC-A")

    # room again
    hub("(b.home / 'free').unlink()")
    hub("b.hold('test')")
    row.get_by_role("button", name="Chuyển máy: tiny-q4-k-m").click()
    dialog.get_by_role("button", name="Chuyển sang PC-B").click()
    now = going.get_by_role("article", name="tiny-q4-k-m")
    expect(now).to_contain_text("Đang chạy thử trên PC-B… Trong lúc đó model vẫn ở PC-A.", timeout=10000)
    assert hub("rig.chat()"), "the old machine stopped serving"
    hub("b.let_go('test')")
    expect(page.locator(".toast")).to_contain_text("tiny-q4-k-m: Sẵn sàng trên PC-B.")
    expect(row).to_contain_text("PC-B")

    # moved back from elsewhere while the question is open here
    row.get_by_role("button", name="Gỡ tiny-q4-k-m").click()
    expect(dialog.locator("h2")).to_have_text("Gỡ tiny-q4-k-m khỏi PC-B?")
    expect(dialog).to_contain_text("Giải phóng 0,3 MB.")
    hub("a.hold('test')")
    hub("rig.change(machine=a.id)")
    dialog.get_by_role("button", name="Gỡ tiny-q4-k-m").click()
    expect(dialog.get_by_role("alert")).to_contain_text("chưa có gì xảy ra")
    expect(dialog.get_by_role("alert")).to_contain_text("đang chuyển sang PC-A")
    dialog.get_by_role("button", name="Đóng").click()
    assert hub("rig.model()['machine']['id'] == b.id"), "an old page removed the model"
    expect(now).to_contain_text("model vẫn ở PC-B")
    now.get_by_role("button", name="Huỷ chuyển tiny-q4-k-m").click()
    hub("a.let_go('test')")
    expect(going).to_be_empty()

    row.get_by_role("button", name="Gỡ tiny-q4-k-m").click()
    dialog.get_by_role("button", name="Để nguyên").click()
    expect(row).to_have_count(1)
    row.get_by_role("button", name="Gỡ tiny-q4-k-m").click()
    dialog.get_by_role("button", name="Gỡ tiny-q4-k-m").dblclick()
    expect(page.locator(".toast")).to_contain_text("Đã gỡ tiny-q4-k-m.")
    expect(row).to_have_count(0)
    hub("rig.gone(a, b)")
    tick(page)
    expect(row).to_have_count(0)
    expect(page.locator("#model-title")).to_have_text("Dán link để cài model đầu tiên")
    assert sum(m == "DELETE" for m, _ in sent) == 2, "removed more often than asked"


def refusals():
    """Link sai; Hugging Face không trả lời; Loại chưa hỗ trợ; Model đòi chạy code riêng; Model ngôn ngữ dạng gốc;
    Chưa có token; Giấy phép được nêu trước khi cài; Thiếu ổ đĩa; Đặt tên trùng"""
    page = open_page(f"#key={KEY}")
    go(page, "model")
    page.click("#look")
    expect(page.locator("#source")).to_be_focused()
    expect(paste(page, "https://example.com/a/b")).to_contain_text("Đây không phải link model của Hugging Face")
    expect(paste(page, "org/nothing")).to_contain_text("Không có model công khai nào ở link này")
    expect(paste(page, "org/limited")).to_contain_text("đang giới hạn số lần hỏi")
    expect(paste(page, "org/down")).to_contain_text("không trả lời")
    expect(page.locator("#look")).to_be_enabled()

    install = page.locator("#place").get_by_role("button", name=re.compile("^(Cài vào|Chọn một máy)"))
    place = paste(page, "org/painter", "painter chưa cài được")
    expect(place).to_contain_text("Hub chưa hỗ trợ loại này")
    expect(install).to_have_count(0)
    expect(page.locator("#look-problem")).to_be_hidden()
    place.get_by_role("button", name="Bỏ").click()
    expect(page.locator("#source")).to_be_focused()
    place = paste(page, "org/coder", "coder chưa cài được")
    expect(place).to_contain_text("cần chạy code của tác giả. Hub không bao giờ chạy code lấy từ một link.")
    expect(install).to_have_count(0)
    place.get_by_role("button", name="Bỏ").click()
    place = paste(page, "org/native", "native chưa cài được")
    expect(place).to_contain_text("Chọn một bản GGUF của nó ở dưới.")
    place.get_by_role("button", name="Xem org/tiny-GGUF").click()
    expect(place.locator("h1")).to_have_text("Đặt tiny vào máy nào?")
    expect(place.locator(".say")).to_have_count(0)  # mit: nothing to warn of
    place.get_by_role("button", name="Bỏ").click()

    # licenses
    place = paste(page, "org/nc-GGUF", "Đặt nc vào máy nào?")
    expect(place.locator(".say")).to_contain_text("thương mại")
    place.get_by_role("button", name="Bỏ").click()
    place = paste(page, "org/unsaid-GGUF", "Đặt unsaid vào máy nào?")
    expect(place).to_contain_text("không ghi giấy phép")
    expect(place.locator(".say")).to_have_count(1)
    place.get_by_role("button", name="Bỏ").click()

    # one that must be asked for: the token goes in here, once, and is never shown again
    place = paste(page, "org/gated-GGUF", "Đặt gated vào máy nào?")
    expect(install).to_be_disabled()
    expect(place).to_contain_text("Model này phải xin quyền")
    place.get_by_label("Token Hugging Face").fill("not a token")
    place.get_by_role("button", name="Lưu và xem lại").click()
    expect(place.get_by_role("alert")).to_contain_text("Token không đúng dạng")
    place.get_by_label("Token Hugging Face").fill("hf_test_token")
    tick(page)  # polling does not eat what was typed
    expect(place.get_by_label("Token Hugging Face")).to_have_value("hf_test_token")
    page.keyboard.press("Enter")
    expect(install).to_be_enabled()
    expect(place).not_to_contain_text("phải xin quyền")
    text = "document.documentElement.outerHTML + [...document.querySelectorAll('input')].map((n) => n.value)"
    assert "hf_test_token" not in page.evaluate(text), "the token is still in the page"
    place.get_by_role("button", name="Bỏ").click()
    page.get_by_role("button", name="Xoá token").click()
    expect(page.get_by_role("button", name="Xoá token")).to_have_count(0)

    # a name that is taken: another one is proposed
    place = paste(page, "org/tiny-GGUF", "Đặt tiny vào máy nào?")
    install.click()
    expect(place.get_by_role("alert")).to_contain_text("Đã có model mang tên này")
    expect(place.get_by_label("Tên để gọi model")).to_have_value("tiny-q4-k-m-2")
    place.get_by_label("Tên để gọi model").fill("Sai Tên")
    install.click()
    expect(place.get_by_role("alert")).to_contain_text("Tên chỉ gồm chữ thường")
    expect(place.get_by_label("Tên để gọi model")).to_have_value("Sai Tên")
    place.get_by_label("Tên để gọi model").fill("mot-ten-khac")
    install.click()
    expect(page.locator("#models li").filter(has_text="mot-ten-khac")).to_have_count(1, timeout=15000)

    # no machine takes it: each says why
    hub("settle('no-installs')")
    place = paste(page, "org/nc-GGUF", "Đặt nc vào máy nào?")
    expect(place).to_contain_text("Máy này đang tắt nhận cài model.")
    expect(place).to_contain_text("Không máy nào đủ chỗ cho bản này.")
    expect(install).to_be_disabled()


def choosing():
    """Thiếu VRAM; Thiếu ổ đĩa; Máy đang bận; Máy dùng worker cũ; and every new state readable and reachable by keyboard.
    The hub's answers are written out here: no test machine has these cards."""
    a, b, c, d = "a" * 28 + "0001", "b" * 28 + "0002", "c" * 28 + "0003", "d" * 32
    ok = {"eligible": True, "reason": None, "cpu": False}

    def row(mid, name, need, have, **more):
        return {"id": mid, "name": name, "need_mb": need, "have_mb": have, **ok, **more}

    def option(quant, gb, need, mac, **more):
        rows = [row(a, "PC", need, 16384, eligible=need < 16384, reason=None if need < 16384 else "vram"),
                row(b, "PC", need, 12288, eligible=need < 12288, reason=None if need < 12288 else "vram"),
                row(c, "Mac", need, 24576, eligible=False, reason="offline"),
                row(d, "Cu", 20480, 3072, eligible=False, reason="disk")]
        return {"file": f"m-{quant}.gguf", "quant": quant, "download_bytes": int(gb * 1e9), "vram_mb": need,
                "selected": quant == "Q8_0", "suggested_machine": mac, "why": "least_assigned", "machines": rows}
    found = {"repo": "org/m-GGUF", "commit": "a" * 40, "author": "org", "runner": "llama", "kind": "chat",
             "unsupported": None, "gated": False, "access": True, "suggested_name": "m-q8-0", "context": 8192,
             "license": {"id": "cc-by-nc-4.0", "warning": "non_commercial", "url": "https://example.com/org/m-GGUF"},
             "options": [option("Q4_K_M", 9, 9728, b), option("Q8_0", 13, 13312, a), option("F16", 24, 25600, None)],
             "gguf_repos": []}
    model = {"rev": 1, "repo": "org/m", "commit": "a" * 40, "kind": "chat", "runner": "llama", "license": "mit",
             "context": 8192, "vram_mb": 6144, "bytes_done": 21 * 10**8, "bytes_total": 5 * 10**9, "runner_bytes": 0,
             "error": None, "move": None}
    on_a, on_b = {"id": a, "name": "PC", "online": True}, {"id": b, "name": "PC", "online": True}
    full = {"code": "disk_full", "message": "3072 MB more free disk space is needed"}
    listed = {"hf_token": True, "recipes": [
        {"name": "moss", "title": "Moss", "repo": "org/moss", "license": "mit", "commercial": True, "vram_mb": 6000,
         "download_bytes": 4 * 10**9, "installed": False}],
        "models": [{**model, "name": "one", "install_id": "1", "machine": on_a, "state": "downloading"},
                   {**model, "name": "three", "install_id": "3", "machine": on_a, "state": "testing"},
                   {**model, "name": "two", "install_id": "2", "machine": on_b, "state": "failed", "error": full},
                   {**model, "name": "qwen", "install_id": "4", "machine": on_a, "state": "ready"}]}
    page = open_page(f"#key={KEY}")
    page.route("**/v1/admin/models", lambda r: r.fulfill(json=listed))
    page.route("**/v1/admin/models/inspect", lambda r: r.fulfill(json=found))
    page.emulate_media(reduced_motion="reduce")
    page.keyboard.press("Tab")
    go(page, "model")
    tick(page)
    going, place = page.locator("#installing"), page.locator("#place")
    expect(going).to_contain_text("Đang tải 42% (2,1 GB / 5,0 GB) trên PC (0001)")
    expect(going).to_contain_text("Cài hỏng: ổ đĩa của PC (0002) còn thiếu 3,0 GB.")
    expect(page.locator("#recipes")).to_contain_text("Có sẵn công thức")
    expect(page.get_by_role("button", name="Xem Moss", exact=True)).to_be_visible()
    expect(page.locator("#models li").filter(has_text="qwen")).to_have_count(1)
    for theme in ("light", "dark"):
        for width in (1180, 728, 390):
            page.emulate_media(color_scheme=theme, reduced_motion="reduce")
            page.set_viewport_size({"width": width, "height": 900})
            usable(page, f"the list at {width}, {theme}")
            for name in ("Chuyển máy: qwen", "Gỡ qwen"):
                page.get_by_role("button", name=name, exact=True).click()
                usable(page, f"{name} at {width}, {theme}")
                page.keyboard.press("Escape")
    page.set_viewport_size({"width": 390, "height": 900})

    # from the link to the button with the keyboard only
    page.evaluate("document.querySelector('#model-title').focus()")
    page.keyboard.press("Tab")
    expect(page.locator("#source")).to_be_focused()
    page.keyboard.type("org/m-GGUF")
    page.keyboard.press("Enter")
    expect(place.locator("h1")).to_be_focused()
    expect(place).to_contain_text("Vừa, nhưng phải thay phiên với model đang có")
    expect(place).to_contain_text("Thiếu 1,0 GB: cần 13,0 GB, có 12,0 GB.")
    expect(place).to_contain_text("Ổ đĩa còn thiếu 17,0 GB: cần 20,0 GB, còn trống 3,0 GB.")
    expect(place).to_contain_text("Hub chọn PC (0001) vì")
    for theme in ("light", "dark"):
        for width in (1180, 728, 390):
            page.emulate_media(color_scheme=theme, reduced_motion="reduce")
            page.set_viewport_size({"width": width, "height": 900})
            usable(page, f"the machines at {width}, {theme}")
    page.evaluate("document.querySelector('#place h1').focus()")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")  # the first version
    expect(place.get_by_role("button", name="Q4_K_M")).to_be_focused()
    expect(place.get_by_role("button", name="Cài vào PC (0001), tải 9,0 GB")).to_be_visible()
    expect(place).to_contain_text("Vừa, chạy cùng lúc với model đang có")  # on the other one
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    expect(place.get_by_role("radio", name="PC (0001)")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(place.get_by_role("radio", name="PC (0002)")).to_be_checked()
    expect(place.get_by_role("radio", name="PC (0002)")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")  # its answer is the list here: only that it was asked for counts
    page.wait_for_timeout(200)
    assert ("POST", "v1/admin/models") in sent
    page.unroute("**/v1/admin/models")

    # no version for any machine
    page.route("**/v1/admin/models", lambda r: r.fulfill(json=listed))
    page.reload()
    found["options"] = [option("F16", 24, 25600, None)]
    paste(page, "org/m-GGUF", "Đặt m vào máy nào?")
    expect(place).to_contain_text("Không máy nào đủ chỗ cho bản này.")
    expect(place.get_by_role("button", name="Chọn một máy để cài")).to_be_disabled()
    usable(page, "no machine")

    # the list cannot be read: the last one stays, and its time is said
    place.get_by_role("button", name="Bỏ").click()
    expect(going).to_contain_text("Đang tải 42%")
    page.unroute("**/v1/admin/models")
    page.route("**/v1/admin/models", lambda r: r.fulfill(status=503, json={"error": {"reason": "hub_unreachable"}}))
    tick(page)
    expect(page.locator("#model-note")).to_contain_text(re.compile(r"Không đọc được danh sách\. Đang hiện số lúc \d\d:\d\d\."))
    expect(going).to_contain_text("Đang tải 42%")


with sync_playwright() as pw:
    browser = pw.chromium.launch(**({"executable_path": SHELL} if SHELL else {"channel": "msedge"}))
    shared = browser.new_context()
    globals()[SCENARIO]()
    assert not problems, problems
print("done")
