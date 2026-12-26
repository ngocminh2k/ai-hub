// Shell of the AI Hub page: login, overview, model list. "Dùng thử" lives in try.js.
import { mountTry } from "/ui/try.js";

const STORE = "aihub.key";
const POLL_MS = 10000;
const SILENT_S = 30;
const TABS = ["tong-quan", "model", "dung-thu"];
const KINDS = {
  chat: "Chat", image: "Tạo ảnh", video: "Tạo video", stt: "Chép lời", tts: "Đọc thành tiếng",
  embedding: "Embedding", decision: "Quyết định (D3)", local: "Chạy trên máy trong LAN",
};
const TRYABLE = ["chat", "image", "video", "stt", "decision", "local"];
const SOURCES = {
  "9router": ["9router", "Chat, ảnh và chép lời qua 9router đang thiếu.", "Mở lại 9router trên máy chủ."],
  "muse-studio": ["muse-studio", "Model Muse và Flow đang thiếu.", "Kiểm tra Docker và container muse2api trên máy chủ."],
  hub: ["Hub trong LAN", "Model chạy trên các máy đang thiếu.", "Kiểm tra dịch vụ NATS trên máy chủ."],
};
// The router remembers the Flow list.
const DELAY = "Thay đổi có thể mất tới 5 phút mới hiện ở đây.";
const REASONS = {
  proxy_failed: ["Proxy hỏng, các tài khoản đã bị tắt.", "Mở trang Muse và Flow trên máy chủ, sửa proxy rồi bật lại tài khoản."],
  no_account: ["Không có tài khoản nào đang bật.", "Mở trang Muse và Flow trên máy chủ, thêm hoặc bật một tài khoản."],
  no_profile: ["Chưa chọn tài khoản Flow.", `Mở trang Muse và Flow trên máy chủ và chọn tài khoản Flow. ${DELAY}`],
  bridge_down: ["Bộ trợ Flow trên máy chủ không trả lời.", `Trên máy chủ, bấm "Khởi động lại bridge" trong menu của biểu tượng AI Hub cạnh đồng hồ. ${DELAY}`],
  no_heartbeat: ["Máy không còn báo về hub.", "Kiểm tra máy đã bật, cùng mạng LAN và chương trình worker đang chạy."],
  stopped: ["Model đang tắt trên máy.", "Bật lại dịch vụ của model trên máy đó."],
};
const STATES = { ready: ["sẵn sàng", "ok"], busy: ["đang bận", "warn"], loadable: ["nạp khi gọi"], offline: ["không dùng được", "off"] };

const $ = (id) => document.getElementById(id);

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key in node && key !== "list" && key !== "form") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

// Replace only when the text differs, so polling neither moves focus nor repeats announcements.
function paint(box, ...nodes) {
  const next = el("div", null, nodes);
  if (box.dataset.seen === next.textContent) return;
  box.dataset.seen = next.textContent;
  box.replaceChildren(...next.childNodes);
}

const clock = (date) => date.toLocaleTimeString("vi-VN");

let key = "";
let epoch = 0; // bumped on logout so late answers are dropped
let models = [];
let sources = {};
let health = null; // last good registry
let healthAt = null;
let healthProblem = ""; // "page" | "nats"
let tryUi = null;
let timer = 0;
let polling = false;
let checking = null;
let again = false;
const tabs = new BroadcastChannel("aihub");

// ---- data ----

async function api(path, options = {}) {
  const mine = epoch;
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${key}`);
  const res = await fetch(path, { ...options, headers });
  if (mine !== epoch) throw new Error("Đã đăng xuất");
  if (res.status === 401) {
    logout("Key không đúng hoặc đã đổi. Nhập lại key.");
    throw new Error("Key không đúng");
  }
  return res;
}

async function fetchModels() {
  const res = await api("/v1/models", { signal: AbortSignal.timeout(60000) });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = await res.json();
  models = body.data;
  sources = body.sources || {};
  $("checked").textContent = `Kiểm tra đầy đủ lúc ${clock(new Date())}`;
}

// Full check. Only on login, on the button and after a failed try: it can open a browser on the hub.
function recheck() {
  if (checking) {
    again = true;
    return checking;
  }
  const mine = epoch;
  $("recheck").disabled = true;
  checking = (async () => {
    try {
      do {
        again = false;
        await fetchModels();
        $("problem").textContent = "";
        renderModels();
        renderOverview();
        tryUi?.update();
      } while (again && mine === epoch);
    } catch {
      if (mine === epoch) $("problem").textContent = `Không kiểm tra lại được lúc ${clock(new Date())}. Danh sách đang hiện là của lần trước.`;
    } finally {
      checking = null;
      $("recheck").disabled = false;
    }
  })();
  return checking;
}

async function poll() {
  clearTimeout(timer);
  if (polling || !key || document.hidden) return;
  polling = true;
  const mine = epoch;
  let problem = "";
  let registry = null;
  try {
    const res = await fetch("/health", { signal: AbortSignal.timeout(8000) });
    const body = await res.json();
    if (res.ok && Array.isArray(body.registry)) registry = body.registry;
    else problem = res.status === 503 ? "nats" : "page";
  } catch {
    problem = "page";
  }
  polling = false;
  if (mine !== epoch) return poll();
  if (registry) {
    health = registry;
    healthAt = new Date();
    sources.hub = "ready";
    if (syncHub(registry)) {
      renderModels();
      tryUi?.update();
    }
  }
  healthProblem = problem;
  renderOverview();
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(poll, POLL_MS);
}

// ---- overview ----

const silent = (row) => row.age > SILENT_S;
const stateOf = (row) => (silent(row) ? "offline" : row.state);
const since = (s) => (s < 60 ? `${Math.round(s)} giây` : s < 3600 ? `${Math.floor(s / 60)} phút` : s < 86400 ? `${Math.floor(s / 3600)} giờ` : `${Math.floor(s / 86400)} ngày`);
const gb = (mb) => (mb / 1024).toLocaleString("vi-VN", { maximumFractionDigits: 1 });

const lan = (m) => m.kind === "local" || m.kind === "decision";

// Brings the LAN models up to date from /health, with the router's rules (_hub_models in router.py).
// True when something the Model tab or "Dùng thử" shows has changed.
function syncHub(rows) {
  const caps = new Map(models.filter(lan).map((m) => [m.id, []]));
  for (const r of [...rows].sort((a, b) => a.machine.localeCompare(b.machine))) {
    const state = stateOf(r);
    const entry = { machine: r.machine, state, vram_total_mb: r.vram_total_mb, vram_free_mb: r.vram_free_mb, device: r.device };
    if (state === "offline") entry.reason = silent(r) ? "no_heartbeat" : "stopped";
    caps.set(r.capability, [...(caps.get(r.capability) || []), entry]);
  }
  const shown = () => JSON.stringify(models.filter(lan).map((m) => [m.id, m.status, m.reason]));
  const before = shown();
  for (const [id, found] of caps) {
    const at = models.findIndex((m) => lan(m) && m.id === id);
    // A capability that left the registry stays listed, as silent.
    const machines = found.length ? found : (models[at].machines || []).map((m) => ({ ...m, state: "offline", reason: "no_heartbeat" }));
    const status = ["ready", "busy", "loadable"].find((s) => machines.some((m) => m.state === s)) || "offline";
    const kind = id === "d3" ? "decision" : "local";
    const model = { id, object: "model", kind, status, endpoint: kind === "decision" ? "/v1/systemone" : "/v1/jobs", machines };
    if (status === "offline") model.reason = machines.some((m) => m.reason === "stopped") ? "stopped" : "no_heartbeat";
    if (at < 0) models.push(model);
    else models[at] = model;
  }
  return shown() !== before;
}

function machinesOf(rows) {
  const map = new Map();
  for (const row of rows) map.set(row.machine, [...(map.get(row.machine) || []), row]);
  return [...map].map(([name, list]) => ({ name, list, lost: list.every(silent), age: Math.min(...list.map((r) => r.age)) }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

function reasonCodes(model) {
  const codes = model.reason ? [model.reason] : (model.machines || []).map((m) => m.reason).filter(Boolean);
  return [...new Set(codes)];
}
const reasonText = (model) => reasonCodes(model).map((c) => (Object.hasOwn(REASONS, c) ? REASONS[c][0] : c)).join(" ") || "Không rõ lý do.";
const nextStep = (codes) => codes.filter((c) => Object.hasOwn(REASONS, c)).map((c) => REASONS[c][1]).join(" ")
  || "Xem mã lý do này trong tài liệu API hoặc nhật ký trên máy chủ.";

function attentionItems() {
  const items = [];
  const add = (title, why, todo) => items.push({ title, why, todo });
  const old = health ? "Số liệu máy đang hiện là số cũ." : "";
  if (healthProblem === "page") add("Không liên lạc được với AI Hub", old, "Kiểm tra máy chủ đang bật và bạn đang ở cùng mạng LAN. Trang tự thử lại.");
  const natsDown = healthProblem === "nats" || (!healthProblem && sources.hub === "offline");
  for (const [id, state] of Object.entries(sources)) {
    if (state !== "offline" || id === "hub") continue;
    const [name, why, todo] = SOURCES[id] || [id, "", ""];
    add(`${name} không trả lời`, why, todo);
  }
  if (natsDown) add(`${SOURCES.hub[0]} không trả lời`, `${SOURCES.hub[1]} ${old}`.trim(), SOURCES.hub[2]);

  const groups = new Map();
  for (const m of models) {
    if (m.status !== "offline" || lan(m)) continue;
    const name = m.id.startsWith("muse-") ? "Muse" : m.id.startsWith("flow-") ? "Flow" : m.id;
    const codes = reasonCodes(m);
    groups.set(`${name} ${codes}`, { name, codes, model: m });
  }
  for (const { name, codes, model } of groups.values()) add(`${name} không dùng được`, reasonText(model), nextStep(codes));
  if (healthProblem) return items; // what is known about the machines is old

  // LAN models, kept fresh by syncHub. A machine that is wholly lost gets one line for all of them.
  const lost = new Set(machinesOf(health || []).filter((m) => m.lost).map((m) => m.name));
  for (const name of lost) add(`Máy ${name} mất liên lạc`, "", REASONS.no_heartbeat[1]);
  for (const m of models) {
    if (!lan(m) || m.status !== "offline") continue;
    const on = m.machines || [];
    const stopped = on.filter((x) => x.reason === "stopped").map((x) => x.machine);
    if (stopped.length) add(`Model ${m.id} không chạy trên ${stopped.join(", ")}`, ...REASONS.stopped);
    else if (!on.length || !on.every((x) => lost.has(x.machine))) add(`Model ${m.id} không dùng được`, reasonText(m), nextStep(reasonCodes(m)));
  }
  return items;
}

function badge(state, words) {
  const [text, tone] = STATES[state] || [state, "warn"];
  return el("span", { class: tone ? `badge badge-${tone}` : "badge" }, words || text);
}

function machineCard({ name, list, lost, age }) {
  const vram = [...list].sort((a, b) => a.age - b.age).find((r) => r.vram_total_mb != null && r.vram_free_mb != null);
  return el("div", { class: "card" },
    el("h3", null, name),
    el("div", null, lost ? badge("offline", `mất liên lạc ${since(age)}`) : badge("ready", "còn liên lạc")),
    el("div", { class: "muted" }, lost || !vram ? "VRAM: không đo được" : `VRAM trống ${gb(vram.vram_free_mb)} / ${gb(vram.vram_total_mb)} GB`),
    el("ul", { class: "list" }, list.map((r) => el("li", null, el("span", null, r.capability), badge(stateOf(r))))));
}

function renderOverview() {
  if (!key) return;
  const items = attentionItems();
  paint($("attention"), ...(items.length
    ? items.map((i) => el("div", { class: "notice" },
      el("p", null, el("strong", null, i.title)),
      i.why && el("p", null, i.why),
      i.todo && el("p", { class: "muted" }, `Nên làm: ${i.todo}`)))
    : [el("p", null, health ? "Mọi thứ đang dùng được." : "Đang xem trạng thái máy…")]));
  const machines = machinesOf(health || []);
  paint($("machines"), healthProblem && health ? el("p", { class: "muted" }, `Số cũ, lấy lúc ${clock(healthAt)}.`) : null, machines.length
    ? el("div", { class: "machines" }, machines.map(machineCard))
    : el("p", { class: "muted" }, health ? "Chưa có máy nào báo về hub." : "Chưa có số liệu."));
}

// ---- model list ----

function modelRow(m) {
  const listed = m.status === "ready" && !/^(muse-|flow-)/.test(m.id) && m.kind !== "local" && m.kind !== "decision";
  return el("li", null,
    el("div", null,
      el("span", { class: "mono" }, m.id),
      m.status === "offline" && el("div", { class: "muted" }, reasonText(m))),
    el("div", { class: "row" },
      badge(m.status, listed ? "có trong danh sách" : null),
      TRYABLE.includes(m.kind)
        ? el("button", { type: "button", class: "btn", "aria-label": `Dùng thử ${m.id}`, onclick: () => { showTab("dung-thu"); tryUi.select(m.id); } }, "Dùng thử")
        : el("a", { href: "/docs", "aria-label": `Xem tài liệu ${m.id}` }, "Xem tài liệu")));
}

function renderModels() {
  const q = $("filter").value.trim().toLowerCase();
  const found = models.filter((m) => m.id.toLowerCase().includes(q));
  const kinds = [...new Set([...Object.keys(KINDS), ...found.map((m) => m.kind)])];
  const groups = kinds.map((kind) => {
    const list = found.filter((m) => m.kind === kind);
    return list.length > 0 && el("div", { class: "card" }, el("h3", null, `${KINDS[kind] || kind} (${list.length})`), el("ul", { class: "list" }, list.map(modelRow)));
  }).filter(Boolean);
  const held = $("models").contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
  $("models").replaceChildren(...(groups.length ? groups : [el("p", { class: "muted" }, "Không có model nào khớp.")]));
  if (held) $("models").querySelector(`[aria-label="${CSS.escape(held)}"]`)?.focus({ preventScroll: true });
}

// ---- tabs, login ----

function showTab(name) {
  if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  for (const id of TABS) {
    const on = id === name;
    $(id).hidden = !on;
    $(`tab-${id}`).setAttribute("aria-selected", String(on));
    $(`tab-${id}`).tabIndex = on ? 0 : -1;
  }
}
const tabFromHash = () => (TABS.includes(location.hash.slice(1)) ? location.hash.slice(1) : TABS[0]);

// With `only`, keeps a stored key that differs from it (another tab may have saved a newer one).
function forget(only) {
  for (const store of [localStorage, sessionStorage]) {
    if (only === undefined || store.getItem(STORE) === only) store.removeItem(STORE);
  }
}

// byUser: the logout button, here or in another tab. Otherwise the key was refused.
function logout(message = "", byUser = false) {
  epoch++;
  forget(byUser ? undefined : key);
  key = "";
  clearTimeout(timer);
  tryUi?.stop(byUser);
  tryUi = null;
  models = [];
  sources = {};
  health = null;
  healthProblem = "";
  for (const id of ["attention", "machines", "models", "dung-thu", "checked", "problem"]) {
    $(id).replaceChildren();
    delete $(id).dataset.seen;
  }
  $("key").value = "";
  $("login-message").textContent = message;
  $("app").hidden = $("tabs").hidden = $("logout").hidden = true;
  $("login").hidden = false;
  $("key").focus();
}

async function login(candidate, remember) {
  const message = $("login-message");
  key = candidate;
  $("login-button").disabled = true;
  message.textContent = "";
  $("login-button").textContent = "Đang kiểm tra key…";
  try {
    // A header cannot carry these characters, so such a key is simply wrong.
    if (/[^\x21-\x7e]/.test(candidate)) return logout("Key không đúng. Nhập lại key.");
    await fetchModels();
  } catch (error) {
    if (!key) return; // 401: api() has already logged out
    key = "";
    $("login").hidden = false;
    $("key").value = candidate;
    message.textContent = error.message.startsWith("HTTP")
      ? `AI Hub đang lỗi (${error.message}). Thử lại sau.`
      : "Không liên lạc được với AI Hub. Kiểm tra máy chủ đang bật và bạn ở cùng mạng LAN, rồi bấm Đăng nhập lại.";
    return;
  } finally {
    $("login-button").disabled = false;
    $("login-button").textContent = "Đăng nhập";
  }
  forget();
  (remember ? localStorage : sessionStorage).setItem(STORE, candidate);
  $("key").value = "";
  $("login").hidden = true;
  $("app").hidden = $("tabs").hidden = $("logout").hidden = false;
  const root = el("div");
  $("dung-thu").replaceChildren(root);
  renderModels();
  renderOverview();
  showTab(tabFromHash());
  tryUi = mountTry(root, {
    api, el, reasonText,
    models: () => models,
    failed: () => { if (key) recheck(); },
  });
  tryUi.update();
  poll();
}

$("login").addEventListener("submit", (event) => {
  event.preventDefault();
  const value = $("key").value.trim();
  if (value) login(value, $("remember").checked);
});
$("logout").addEventListener("click", () => {
  tabs.postMessage("logout");
  logout("", true);
});
tabs.addEventListener("message", () => logout("", true));
$("recheck").addEventListener("click", () => { recheck(); poll(); });
$("filter").addEventListener("input", renderModels);
for (const id of TABS) $(`tab-${id}`).addEventListener("click", () => showTab(id));
$("tabs").addEventListener("keydown", (event) => {
  const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (!step) return;
  const next = TABS[(TABS.indexOf(tabFromHash()) + step + TABS.length) % TABS.length];
  showTab(next);
  $(`tab-${next}`).focus();
});
window.addEventListener("hashchange", () => showTab(tabFromHash()));
document.addEventListener("visibilitychange", () => (document.hidden ? clearTimeout(timer) : poll()));
$("copy").addEventListener("click", () => {
  // navigator.clipboard does not exist on plain HTTP
  getSelection().selectAllChildren($("invite"));
  $("copied").textContent = document.execCommand("copy") ? "Đã chép." : "Không chép được. Lệnh đã được bôi đen, bấm Ctrl+C.";
});

const remembered = localStorage.getItem(STORE);
const saved = remembered || sessionStorage.getItem(STORE);
if (saved) {
  $("remember").checked = Boolean(remembered);
  $("login").hidden = false;
  $("key").value = saved;
  login(saved, Boolean(remembered));
} else {
  $("login").hidden = false;
}
