// "Dịch vụ": what the hub can turn on besides models of its own machines (GET /v1/admin/services and its kin).
// Now only Google Flow, which works in a browser on the host with the Google accounts of the owner.
import { $, button, clock, el, icon, LOOPBACK, paint, reasonOf } from "./lib.js";

const INSTALL_MS = 2000;
const TODO_MS = 10000;
const PATH = "/v1/admin/services";
const LOST = "Không liên lạc được với AI Hub nên chưa đổi gì.";
const GONE = { text: "Đã đăng xuất.", reason: "gone" };
const REFUSED = {
  no_such_service: "Hub này không có dịch vụ đó.",
  needs_app: "Mở AI Hub bằng ứng dụng trên máy chủ rồi bật lại.",
  needs_consent: "Cần cài ego lite trước. Chưa có gì được cài.",
  external: "Dịch vụ này đang chạy bằng bản bạn tự cài nên hub không đụng vào.",
  port_in_use: "Một phần mềm khác trên máy chủ đang giữ cổng của dịch vụ.",
  unsupported: "Hub chưa hỗ trợ dịch vụ này trên hệ máy của máy chủ.",
  busy: "Flow đang bận tạo ảnh hoặc video. Chờ xong rồi kiểm lại.",
  bridge_down: "ego lite chưa được cài trên máy chủ.",
  unknown_profile: "Một tài khoản không còn trong ego lite. Danh sách vừa được đọc lại.",
};

// ---- words, also for the tests in node ----

/** The state of a service in one sentence. */
export function serviceText({ title, state, step, steps, error, todo }) {
  const open = (todo || []).filter((t) => t.done !== true);
  if (state === "off") return "Đang tắt.";
  if (state === "installing") return `Đang cài${step && steps ? `, bước ${step}/${steps}` : ""}…`;
  if (state === "failed") return `Không bật được: ${reasonText(error)}`;
  if (state === "needs_action" && open.length) return `Đang chạy, còn ${open.length} việc: ${open[0].title}.`;
  if (state === "needs_action") return "Đang chạy, còn việc phải làm tay.";
  if (state === "running") return "Đang chạy.";
  if (state === "external") return "Đang dùng bản bạn tự cài.";
  if (state === "unsupported") return `Máy chủ này chưa dùng được ${title}.`;
  return "Hub báo một trạng thái trang này chưa biết.";
}

const FAILED = { // code of a failure -> what it means
  install_failed: "chưa cài được ego lite.", ego_not_opened: "ego lite không mở lên được.",
  ego_no_answer: "ego lite không trả lời. Mở nó trên máy chủ rồi thử lại.",
};
const reasonText = (error) => {
  if (Object.hasOwn(FAILED, error?.code)) return FAILED[error.code];
  const text = String((typeof error === "string" ? error : error?.message) || "hub không nói lý do").trim();
  return /[.!?…]$/.test(text) ? text : `${text}.`;
};

/** What the last look at an account found -> [word, colour, what to do next]. where: the host, for steps done there. */
export function accountText({ name, missing, status }, where) {
  if (missing) return ["Không còn trong ego lite", "bad", "Tài khoản này đã bị xoá khỏi ego lite. Bỏ chọn nó, hoặc tạo lại trong ego lite."];
  return {
    ok: ["Dùng được", "ok", ""],
    not_signed_in: ["Chưa đăng nhập", "warn", `${where}, mở ego lite bằng “${name}”, vào Google Flow và đăng nhập. Xong thì bấm Kiểm tra.`],
    no_access: ["Không vào được Flow", "bad", "Google chưa cho tài khoản này dùng Flow. Đăng nhập bằng tài khoản khác, hoặc chọn tài khoản khác ở đây."],
    no_credits: ["Hết lượt hoặc hết credit", "warn", "Chờ Google cấp lại, hoặc chọn thêm một tài khoản khác."],
    needs_consent: ["Chờ bạn đồng ý điều khoản", "warn",
      `${where}, mở Google Flow bằng “${name}”, thêm một ảnh rồi một video bất kỳ. Google hỏi thì đọc và bấm “I agree, do not show again”.`],
    error: ["Kiểm không thành công", "bad", "Bấm Kiểm tra để thử lại."],
  }[status] || ["Chưa kiểm", "soft", ""];
}

/** The hub may write a time as seconds or as text. -> Date or null */
export function timeOf(value) {
  const date = new Date(typeof value === "number" ? value * 1000 : value || NaN);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** How long until the next look, 0: no more looks. lost: the last one failed. */
export const pause = (services, lost) => (services?.some((s) => s.state === "installing") ? INSTALL_MS
  : lost || services?.some((s) => s.state === "needs_action") ? TODO_MS : 0);

/** Only an address of the web is made a link: it comes from the hub's answer. */
export const webLink = (url) => (/^https:\/\/[^\s]+$/.test(url || "") ? url : null);

// ---- the view ----

export function mountServices(ctx) {
  const { open, fill, shut, closer } = ctx.dialog;
  const box = $("services");
  let services = null;
  let lost = false;
  let visible = false;
  let timer = 0;
  let turn = 0; // of the newest answer or change: an older look must not undo it
  let life = 0; // bumped on logout
  let sending = false;
  let wanted = null; // ids that were ticked, as long as the hub does not have them
  let saving = false;
  let checking = ""; // id of the account that is being looked at
  let heard = "";

  const flow = () => services?.find((s) => s.name === "flow");
  const here = LOOPBACK.test(location.hostname);
  const host = () => ctx.state.hub?.name || ctx.state.name;
  const where = () => (here ? "Trên máy này" : `Trên máy chủ ${host()}`);

  /** One answer about a service, from whatever asked. */
  function take(service) {
    turn++;
    const before = flow();
    services = [...(services || []).filter((s) => s.name !== service.name), service];
    lost = false;
    told(before);
  }

  function told(before) {
    const now = flow();
    if (!now) return;
    const text = serviceText(now);
    if (heard && heard !== text) ctx.say(`${now.title}: ${text}`);
    heard = text;
    // what is on decides who makes flow-image and flow-video
    const usable = (s) => [s.state, s.profiles?.map((p) => [p.id, p.selected, p.status])];
    if (before && JSON.stringify(usable(before)) !== JSON.stringify(usable(now))) ctx.recheck();
  }

  async function look() {
    clearTimeout(timer);
    if (!visible || document.hidden) return;
    const mine = ++turn;
    const born = life;
    let found = null;
    try {
      const res = await ctx.api(PATH, { signal: AbortSignal.timeout(15000) });
      const body = res.ok ? await res.json() : null;
      if (Array.isArray(body?.services)) found = body.services;
    } catch { /* said below */ }
    if (born !== life) return;
    if (mine === turn) {
      const before = flow();
      lost = !found;
      if (found) services = found;
      if (found) told(before);
      render();
    }
    later();
  }

  function later() {
    clearTimeout(timer);
    const ms = visible && !document.hidden ? pause(services, lost) : 0;
    if (ms) timer = setTimeout(look, ms);
  }

  /** One change -> null when the hub took it, else {reason, text}. */
  async function send(method, path, body, ms = 30000) {
    const born = life;
    turn++;
    try {
      const res = await ctx.api(PATH + path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(ms) });
      if (!res.ok) return await reasonOf(res, REFUSED);
      const service = await res.json();
      if (born !== life) return GONE;
      take(service);
      return null;
    } catch {
      return born === life ? { text: LOST, reason: "lost" } : GONE;
    } finally {
      if (born === life) later();
    }
  }

  // ---- on and off ----

  async function turnTo(enabled, accepted) {
    if (sending) return null;
    sending = true;
    render();
    const wrong = await send("POST", "/flow", { enabled, ...(accepted ? { accept_third_party: true } : {}) });
    if (wrong === GONE) return wrong;
    sending = false;
    render();
    return wrong;
  }

  async function turnOn() {
    if (flow().third_party?.installed === false) return consent();
    const wrong = await turnTo(true);
    if (wrong?.reason === "needs_consent") {
      await look(); // this page did not know that it is gone
      consent();
    } else if (wrong) ctx.toast(wrong.text);
  }

  async function turnOff() {
    const wrong = await turnTo(false);
    ctx.toast(wrong ? wrong.text : `Đã tắt ${flow().title}. Các tài khoản đã chọn được giữ lại.`);
  }

  /** What would be installed, and by whom, before anything is. */
  function consent() {
    const { name = "ego lite", maker = "Citro Labs", url, can_install: can } = flow().third_party || {};
    const link = webLink(url) && el("p", null, el("a", { href: webLink(url), target: "_blank", rel: "noopener noreferrer" }, `Trang của ${name}`));
    const wrong = el("p", { class: "bad", role: "alert" });
    const go = async (event) => {
      const control = event.currentTarget;
      control.disabled = true;
      const no = await turnTo(true, can);
      control.disabled = false;
      if (!no) return shut();
      wrong.textContent = no.reason === "needs_consent" ? `Hub chưa thấy ${name} trên máy chủ ${host()}.` : no.text;
    };
    open();
    if (can) fill(`Cài ${name} để dùng Google Flow?`,
      el("p", null, `${name} là trình duyệt của ${maker}, không phải của AI Hub. Hub dùng nó để mở Google Flow bằng tài khoản của bạn.`),
      el("p", null, `Hub cài nó lên máy chủ ${host()} bằng winget. Hub không tự kiểm được mã băm của bản cài này, nên chỉ cài nếu bạn tin ${maker}.`),
      link, wrong, el("div", { class: "row" }, button(`Đồng ý và cài ${name}`, go, { class: "go" }), closer("Không cài")));
    else fill(`Cần cài ${name} trước`,
      el("p", null, `${name} là trình duyệt của ${maker}, không phải của AI Hub. Hub không tự cài được nó trên máy chủ ${host()}.`),
      el("p", null, `${where()}, mở trang của ${name}, tải bản cài về và chạy nó. Xong thì quay lại đây.`),
      link, wrong, el("div", { class: "row" }, button("Đã cài xong, bật Flow", go, { class: "go" }), closer("Để sau")));
  }

  // ---- accounts ----

  /** Ticks are saved one request at a time; the last one always goes out. */
  async function save() {
    if (saving) return;
    saving = true;
    const born = life;
    while (wanted) {
      const ids = [...wanted];
      const wrong = await send("PUT", "/flow/profiles", { ids });
      if (born !== life) return;
      if (wrong) {
        wanted = null;
        ctx.toast(wrong.text);
        look();
      } else if (wanted.size === ids.length && ids.every((id) => wanted.has(id))) wanted = null;
    }
    saving = false;
    render();
  }

  function tick(id, on) {
    wanted ||= new Set((flow().profiles || []).filter((p) => p.selected).map((p) => p.id));
    wanted[on ? "add" : "delete"](id);
    render();
    save();
  }

  async function check(account) {
    if (checking) return;
    const born = life;
    checking = account.id;
    render();
    ctx.say(`Đang kiểm ${account.name}…`);
    const wrong = await send("POST", "/flow/check", { id: account.id }, 120000);
    if (born !== life) return;
    checking = "";
    render();
    if (wrong) return ctx.toast(wrong.reason === "lost" ? "Mất kết nối khi đang kiểm. Bấm Kiểm tra để thử lại." : wrong.text);
    const now = flow().profiles?.find((p) => p.id === account.id);
    if (now) ctx.toast(`${now.name}: ${accountText(now, where())[0]}.`);
  }

  function accounts(service) {
    const list = service.profiles || [];
    const picked = (p) => (wanted ? wanted.has(p.id) : p.selected);
    return el("section", null, el("h2", null, "Tài khoản được dùng"),
      list.length ? [
        el("p", { class: "soft" }, `Hub chỉ dùng tài khoản được chọn. Kiểm tra sẽ mở một cửa sổ trình duyệt ${here ? "trên máy này" : `trên máy chủ ${host()}`}, có khi tới một phút, và không tạo gì.`),
        el("ul", { class: "list accounts" }, list.map((p) => {
          const [word, colour, next] = accountText(p, where());
          const at = timeOf(p.checked_at);
          const busy = checking === p.id;
          return el("li", null,
            el("div", { class: "grow" },
              el("label", { class: "tick" }, el("input", { type: "checkbox", checked: Boolean(picked(p)), dataset: { f: `pick ${p.id}` }, onchange: (e) => tick(p.id, e.target.checked) }), el("b", null, p.name)),
              el("div", { class: "about" },
                busy ? el("p", { class: "soft" }, "Đang kiểm, chờ cửa sổ trình duyệt đóng lại…")
                  : el("p", null, el("span", { class: colour }, word), at && el("span", { class: "soft" }, `, kiểm lúc ${at.toDateString() === new Date().toDateString() ? "" : `${at.toLocaleDateString("vi-VN")} `}${clock(at)}`)),
                !busy && next && el("p", { class: "soft" }, next),
                !busy && p.message && p.status !== "ok" && el("p", { class: "soft" }, el("small", null, `Hub ghi lại: ${p.message}`)))),
            !p.missing && button(busy ? "Đang kiểm…" : "Kiểm tra", () => check(p), { disabled: Boolean(checking), dataset: { f: `check ${p.id}` }, "aria-label": `${busy ? "Đang kiểm" : "Kiểm tra"} ${p.name}` }));
        })),
      ] : el("p", { class: "soft" }, "ego lite chưa có tài khoản nào."));
  }

  // ---- what is left to do by hand ----

  function steps(service) {
    const todo = service.todo || [];
    const first = todo.find((t) => t.done !== true);
    if (!first) return null;
    return el("section", null, el("h2", null, "Việc cần làm"), el("ol", { class: "list" }, todo.map((t, i) => {
      const [word, colour] = t.done === true ? ["Xong", "ok"] : t.done === false ? ["Chưa xong", "warn"] : ["Chưa biết", "soft"];
      const now = t === first;
      return el("li", now ? { "aria-current": "step" } : null, el("span", { class: "turn", "aria-hidden": "true" }, t.done === true ? "✓" : i + 1),
        el("div", { class: "grow" }, el("h3", null, t.title),
          now && t.id !== "selected" && !(t.id === "ego" && service.third_party?.can_install) && el("p", null, `Làm bước này ${here ? "trên máy này" : `trên máy chủ ${host()}`}.`),
          now && t.help && el("p", { class: "soft" }, t.help),
          now && t.id === "selected" && el("p", { class: "soft" }, "Chọn ngay ở danh sách bên dưới."),
          now && t.id === "signed_in" && el("p", { class: "soft" }, "Hub không bao giờ hỏi mật khẩu Google. Chỉ gõ nó trên trang của Google."),
          now && t.id === "ego" && service.third_party?.installed === false && button("Cài ego lite", consent, { dataset: { f: "ego" } })),
        el("small", { class: colour }, word));
    })));
  }

  function card(service) {
    const { state, title } = service;
    const fixed = ["unsupported", "external"].includes(state);
    const on = !fixed && state !== "off";
    return el("article", { class: "service", "aria-label": title },
      el("div", { class: "row" }, el("span", { class: "tag picture" }),
        el("div", { class: "grow" }, el("h2", null, title), el("p", { class: { running: "ok", needs_action: "warn", failed: "bad" }[state] || "soft" }, serviceText(service))),
        !fixed && el("input", { type: "checkbox", role: "switch", class: "switch", checked: on, disabled: sending, "aria-label": `Bật ${title}`, dataset: { f: "switch" },
          onchange: (e) => { e.target.checked = on; if (on) turnOff(); else turnOn(); } })), // it moves when the hub says so
      el("p", { class: "soft" }, "Tạo ảnh và video bằng tài khoản Google của chính bạn. Google có thể hạn chế một tài khoản khi thấy nó được dùng tự động."),
      on && el("p", { class: "soft" }, "Hub mở Flow bằng ego lite, một trình duyệt cài trên máy chủ. Mỗi profile trong ego lite là một ngăn riêng, giữ đăng nhập của một tài khoản Google."),
      state === "off" && el("p", { class: "soft" }, "Khi tắt, flow-image và flow-video được chuyển tới bản Flow bạn tự cài, nếu có."),
      state === "failed" && el("div", { class: "say b" }, icon("warn"), el("div", { class: "grow" }, el("p", null, "Các phần khác của hub vẫn chạy bình thường."),
        Object.hasOwn(FAILED, service.error?.code) && service.error.message && el("p", { class: "soft" }, el("small", null, `Hub ghi lại: ${service.error.message}`))),
        button("Thử lại", turnOn, { class: "go", disabled: sending, dataset: { f: "retry" } })),
      on && state !== "installing" && [steps(service), accounts(service)],
      state === "running" && el("p", { class: "row after" }, button("Thử tạo ảnh", () => ctx.toTry("flow-image"), { dataset: { f: "try" } }), button("Thử tạo video", () => ctx.toTry("flow-video"), { dataset: { f: "try video" } })));
  }

  function render() {
    const service = flow();
    $("services-lead").textContent = !services ? (lost ? "Không đọc được danh sách dịch vụ. Trang tự thử lại." : "Đang đọc danh sách dịch vụ…")
      : lost ? "Không đọc được trạng thái mới. Đang hiện lần đọc trước, trang tự thử lại."
      : service && !["off", "unsupported"].includes(service.state) ? "Dịch vụ giúp hub tạo ảnh và video." : "Chưa bật dịch vụ nào.";
    paint(box, [service, wanted && [...wanted], checking, sending, host()], () => service && card(service));
  }

  document.addEventListener("visibilitychange", () => (document.hidden ? clearTimeout(timer) : look()));

  return {
    /** The view is on screen or not. */
    shown(on) {
      if (on === visible) return;
      visible = on;
      clearTimeout(timer);
      if (on) { render(); look(); }
    },
    stop() {
      life++;
      clearTimeout(timer);
      services = wanted = null;
      visible = lost = sending = saving = false;
      checking = heard = "";
    },
  };
}
