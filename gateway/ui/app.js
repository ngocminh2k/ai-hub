// Shell of the AI Hub page: login, what the hub says, and the list of models. The overview is in overview.js,
// "Dùng thử" in try.js.
import { $, button, clock, el, keyOf, icon, labels, paint, shelf, since, svg, tone, wipe } from "./lib.js";
import { mountDialog } from "./dialog.js";
import { mountInstall, progressText } from "./install.js";
import { mountOverview } from "./overview.js";
import { mountServices } from "./services.js";
import { mountTry } from "./try.js";

const STORE = "aihub.key";
const POLL_MS = 10000;
const BUSY_MS = 3000; // while something runs or waits
const INSTALL_MS = 2000; // while a model is on its way to a machine
const MANY = 8; // from this many models on they can be searched
const SILENT_S = 30;
const VIEWS = ["tong-quan", "model", "dich-vu", "dung-thu"];
const KINDS = {
  chat: "Chat", image: "Tạo ảnh", video: "Tạo video", stt: "Chép lời", tts: "Đọc thành tiếng",
  embedding: "Embedding", decision: "Quyết định", local: "Nhạc",
};
const WHAT = { // of the music models this repo has adapters for
  "moss-music": "Mô tả nhạc", "muq-eval": "Chấm điểm nhạc", audiobox: "Chấm điểm nhạc",
  music2emotion: "Cảm xúc của nhạc", "clap-mood": "Tâm trạng của nhạc",
};
const TRYABLE = ["chat", "image", "video", "stt", "decision", "local"];
const SOURCES = {
  "9router": ["9router", "Model chat, ảnh và chép lời của nhiều nhà cung cấp", "Mở lại 9router trên máy chủ."],
  "muse-studio": ["Muse và Flow", "Tạo ảnh và video", "Mở lại Muse trên máy chủ."],
};
const FLOW = "Mở mục Dịch vụ, mỗi tài khoản có ghi việc cần làm.";
const REASONS = {
  proxy_failed: ["Proxy hỏng, các tài khoản đã bị tắt.", "Mở trang Muse và Flow trên máy chủ, sửa proxy rồi bật lại tài khoản."],
  no_account: ["Không có tài khoản nào đang bật.", "Mở trang Muse và Flow trên máy chủ, thêm hoặc bật một tài khoản."],
  no_profile: ["Chưa chọn tài khoản Flow.", "Mở mục Dịch vụ để chọn. Dùng bản Flow tự cài thì chọn trên trang của nó, có thể mất 5 phút mới hiện ở đây."],
  bridge_down: ["Flow trên máy chủ không trả lời.", "Mở mục Dịch vụ để xem. Dùng bản Flow tự cài thì khởi động lại bộ trợ của nó, có thể mất 5 phút mới hiện ở đây."],
  not_signed_in: ["Tài khoản Flow chưa đăng nhập Google.", FLOW],
  no_access: ["Google chưa cho tài khoản này dùng Flow.", FLOW],
  no_credits: ["Tài khoản Flow hết lượt hoặc hết credit.", FLOW],
  needs_consent: ["Google đang chờ bạn đồng ý điều khoản của Flow.", FLOW],
  no_heartbeat: ["Máy không còn báo về hub.", "Kiểm tra máy đó đã bật, có mạng và đang mở AI Hub."],
  stopped: ["Model đang tắt trên máy.", "Bật lại model trên máy đó."],
};
const STATUS = { ready: ["Sẵn sàng", "ok"], busy: ["Đang bận", "warn"], loadable: ["Nạp khi gọi", "soft"], offline: ["Không dùng được", "bad"] };

let key = "";
let epoch = 0; // bumped on logout so late answers are dropped
let models = [];
let sources = {};
let notInstalled = [];
let modelsAt = null; // when the full list was last read
let modelsFailed = false;
let tryUi = null;
let overview = null;
let install = null;
let services = null;
let timer = 0;
let polling = null;
let checking = null;
let again = false;
let wantInvite = false;
let wantSource = false; // go to the box for a link
let dialog = null;
const asked = new Set(); // models that made the page read the full list again
const openKinds = new Set();
const tabs = new BroadcastChannel("aihub");
const fresh = () => ({ machines: null, queue: null, hub: null, healthAt: null, problem: "", addrs: [], installs: null, installsLost: false });
// What the overview shows. problem: "page" when the router does not answer, "nats" when only the hub behind it does not.
const state = { ...fresh(), name: $("hub").textContent };

// ---- data ----

async function api(path, options = {}) {
  const mine = epoch;
  const headers = new Headers(options.headers);
  headers.set("Authorization", `Bearer ${key}`);
  const res = await fetch(path, { ...options, headers });
  if (mine !== epoch) throw new Error("Đã đăng xuất");
  if (res.status === 401) {
    logout("Key không đúng hoặc đã đổi. Mở link đăng nhập mới, hoặc nhập lại key.");
    throw new Error("Key không đúng");
  }
  return res;
}

const lan = (m) => Array.isArray(m.machines);

// A machine that went silent says nothing about its models: what was in its memory when it left is remembered.
function remember(next, before) {
  const was = new Map(before.filter(lan).flatMap((m) => m.machines.map((on) => [`${m.id} ${on.machine_id || on.machine}`, on])));
  for (const m of next.filter(lan))
    for (const on of m.machines) {
      const old = was.get(`${m.id} ${on.machine_id || on.machine}`);
      on.loaded = on.state === "ready" || on.state === "busy" || (on.reason === "no_heartbeat" && Boolean(old?.loaded));
    }
}

async function fetchModels() {
  const res = await api("/v1/models", { signal: AbortSignal.timeout(60000) });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = await res.json();
  remember(body.data, models);
  models = body.data;
  sources = body.sources || {};
  notInstalled = body.not_installed || [];
  modelsAt = new Date();
}

// Full check. Only on login, on the button, for a new model and after a failed try: it can open a browser on the hub.
function recheck() {
  if (checking) {
    again = true;
    return checking;
  }
  const mine = epoch;
  again = false;
  $("recheck").disabled = true;
  checking = (async () => {
    try {
      do {
        again = false;
        await fetchModels();
        modelsFailed = false;
      } while (again && mine === epoch);
    } catch {
      if (mine === epoch) modelsFailed = true;
    } finally {
      checking = null;
      $("recheck").disabled = false;
      if (mine !== epoch) {
        if (key) recheck(); // logged in again meanwhile
      } else if (key) {
        $("checked").textContent = modelsAt ? `Danh sách model lúc ${clock(modelsAt)}` : "";
        render();
        tryUi?.update();
      }
    }
  })();
  return checking;
}

const read = async (path, wanted) => {
  try {
    const res = await api(path, { signal: AbortSignal.timeout(8000) });
    const body = res.ok ? await res.json() : null;
    return wanted(body) ?? null;
  } catch { return null; }
};

function poll() {
  clearTimeout(timer);
  if (!key || document.hidden) return Promise.resolve();
  const mine = epoch;
  polling ||= look().finally(() => {
    polling = null;
    clearTimeout(timer);
    if (mine !== epoch) return poll(); // logged in again meanwhile
    if (key && !document.hidden) timer = setTimeout(poll, moving() ? INSTALL_MS : state.queue?.length ? BUSY_MS : POLL_MS);
  });
  return polling;
}

// One that waits for the user, or for a machine that is off, needs no hurry.
const moving = () => (state.installs?.models || []).map((m) => m.move || m)
  .some((half) => !["ready", "failed"].includes(half.state) && half.machine.online);

async function look() {
  const mine = epoch;
  const health = async () => {
    try {
      const res = await fetch("/health", { signal: AbortSignal.timeout(8000) });
      const body = await res.json();
      return res.ok && Array.isArray(body.registry) ? body.registry : res.status === 503 ? "nats" : "page";
    } catch { return "page"; }
  };
  const before = state.installs;
  const installed = read("/v1/admin/models", (b) => (Array.isArray(b?.models) ? b : null));
  const [rows, machines, queue, hub] = await Promise.all([
    health(),
    read("/v1/machines", (b) => (Array.isArray(b?.machines) ? b : null)),
    read("/v1/queue", (b) => (Array.isArray(b?.data) ? b.data : null)),
    state.hub || read("/v1/hub", (b) => b),
  ]);
  if (mine !== epoch) return;
  state.hub = hub;
  state.problem = typeof rows === "string" ? rows : "";
  if (!state.problem) {
    state.healthAt = new Date();
    state.queue = queue;
    if (machines) state.machines = machines.machines;
    if (machines?.addrs?.length) state.addrs = machines.addrs;
    sources.hub = "ready";
    if (syncHub(rows)) tryUi?.update();
  }
  render();
  if (!modelsAt && !checking && !state.problem) recheck();
  const installs = await installed; // the hub may take seconds to say it cannot read this: nothing else waits for it
  if (mine !== epoch) return;
  state.installsLost = !installs;
  // what a click changed while this was under way is newer than this answer
  if (installs && state.installs === before) takeInstalls(installs);
  render();
}

/** A new list of the installed models: says what became of them, and keeps the list of all models in step. */
function takeInstalls(next) {
  const were = state.installs?.models || [];
  const before = new Map(were.map((m) => [m.name, m]));
  state.installs = next;
  install.heard(next.models);
  for (const m of next.models) {
    const old = before.get(m.name);
    before.delete(m.name);
    const news = `${m.install_id} ${m.machine.id}`;
    if (m.state === "ready" && !m.move && !asked.has(news)) {
      asked.add(news);
      if (old) toast(`${m.name}: Sẵn sàng trên ${m.machine.name}.`);
      if (old || !models.some((x) => x.id === m.name)) recheck();
    }
    const half = m.move || m;
    if (old && half.state === "failed" && (old.move || old).state !== "failed") toast(`${m.name}: cài hỏng trên ${half.machine.name}.`);
  }
  for (const name of before.keys()) removed(name);
  const off = (models) => models.filter((m) => !m.machine.online).map((m) => m.name).join();
  if (off(next.models) !== off(were)) tryUi?.update();
}

function removed(name) {
  models = models.filter((m) => !(lan(m) && m.id === name));
  tryUi?.update();
}

// Brings the LAN models up to date from /health, with the router's rules (_hub_models in router.py). What /health does
// not say (memory of the model, id of the machine) stays as the full list gave it. True when the state of one changed.
function syncHub(rows) {
  if (!modelsAt) return false;
  const shown = () => JSON.stringify(models.filter(lan).map((m) => [m.id, m.status, m.reason]));
  const before = shown();
  const caps = new Map(models.filter(lan).map((m) => [m.id, []]));
  for (const r of [...rows].sort((a, b) => a.machine.localeCompare(b.machine))) {
    if (caps.has(r.capability)) caps.get(r.capability).push(r);
    else if (!asked.has(`${r.capability} ${r.machine}`)) { // one being installed or removed is here too: the full list knows
      asked.add(`${r.capability} ${r.machine}`);
      recheck();
    }
  }
  const next = [];
  for (const [id, found] of caps) {
    const model = models.find((m) => lan(m) && m.id === id);
    const left = [...(model?.machines || [])];
    const machines = found.map((r) => {
      const at = left.findIndex((on) => on.machine === r.machine); // two of one name keep their order
      const known = at < 0 ? {} : left.splice(at, 1)[0];
      if (at < 0 && !asked.has(`${id} ${r.machine}`)) {
        asked.add(`${id} ${r.machine}`);
        recheck();
      }
      const silent = r.age > SILENT_S;
      const now = silent ? "offline" : r.state;
      return { ...known, machine: r.machine, state: now, reason: now === "offline" ? (silent ? "no_heartbeat" : "stopped") : undefined,
        age: r.age, vram_total_mb: r.vram_total_mb, vram_free_mb: r.vram_free_mb, device: r.device };
    });
    // A capability that left the registry stays listed, as silent.
    if (!machines.length) machines.push(...left.map((on) => ({ ...on, state: "offline", reason: "no_heartbeat" })));
    const status = ["ready", "busy", "loadable"].find((s) => machines.some((m) => m.state === s)) || "offline";
    const kind = model?.kind || (id === "d3" ? "decision" : "local");
    next.push({ endpoint: kind === "decision" ? "/v1/systemone" : "/v1/jobs", object: "model", ...model, id, kind, status, machines,
      reason: status === "offline" ? (machines.some((m) => m.reason === "stopped") ? "stopped" : "no_heartbeat") : undefined });
  }
  remember(next, models);
  models = [...models.filter((m) => !lan(m)), ...next];
  return shown() !== before;
}

const machines = () => shelf(state.machines, models);

function labelOf(id, name) {
  const list = state.machines || [];
  const at = list.findIndex((m) => m.id === id);
  return at < 0 ? name || "" : labels(list)[at];
}

/** The Flow of the hub itself needs no muse-studio: that one then stands for Muse alone. */
const sourceList = () => Object.entries(SOURCES).map(([id, [name, ...rest]]) =>
  [id, [id === "muse-studio" && sources[id] === "offline" && models.some((m) => m.id.startsWith("flow-")) ? "Muse" : name, ...rest]]);

// ---- the state in one sentence ----

const reasonCodes = (model) => [...new Set(model.reason ? [model.reason] : (model.machines || []).map((m) => m.reason).filter(Boolean))];
const reasonText = (model) => reasonCodes(model).map((c) => (Object.hasOwn(REASONS, c) ? REASONS[c][0] : c)).join(" ") || "Không rõ lý do.";
const nextStep = (codes) => codes.filter((c) => Object.hasOwn(REASONS, c)).map((c) => REASONS[c][1]).join(" ")
  || "Xem mã lý do này trong tài liệu API hoặc nhật ký trên máy chủ.";

function attention(list) {
  const items = [];
  const add = (title, why, todo, bad = true) => items.push({ title, why, todo, bad });
  if (state.problem === "nats" || sources.hub === "offline")
    add("Các máy chưa trả lời hub", "Model chạy trên máy trong mạng tạm thời chưa dùng được.", "Khởi động lại AI Hub trên máy chủ.");
  if (!state.problem) {
    for (const m of list.filter((x) => x.duplicate_id))
      add(`Hai máy dùng chung một mã: ${m.label}`, "Thường là do chép thư mục của AI Hub từ máy này sang máy kia. Hub không cài thêm model vào mã đó.",
        "Trên một trong hai máy, mở “Máy này” trong ứng dụng rồi bấm “Đây là máy khác”.");
    const lost = list.filter((m) => !m.online);
    for (const m of lost) {
      const gone = m.models.filter((x) => models.find((y) => y.id === x.name)?.status === "offline").map((x) => x.name);
      add(`${m.label} mất liên lạc${Number.isFinite(m.age) ? ` ${since(m.age)}` : ""}`,
        gone.length ? `${gone.join(", ")} chưa dùng được cho tới khi máy đó bật lại.` : "Không model nào khác bị ảnh hưởng.",
        gone.length && models.some((x) => x.status !== "offline") ? "Các model khác vẫn chạy." : "");
    }
    for (const m of models.filter((x) => lan(x) && x.status === "offline")) {
      const homes = list.filter((h) => h.models.some((x) => x.name === m.id));
      if (homes.length && homes.every((h) => !h.online)) continue; // said once, for the machine
      const stopped = homes.filter((h) => h.models.some((x) => x.name === m.id && x.reason === "stopped")).map((h) => h.label);
      if (stopped.length) add(`${m.id} không chạy trên ${stopped.join(", ")}`, ...REASONS.stopped);
      else add(`${m.id} không dùng được`, reasonText(m), nextStep(reasonCodes(m)));
    }
  }
  for (const [id, [name, what, todo]] of sourceList())
    if (sources[id] === "offline" && !notInstalled.includes(id)) add(`${name} không trả lời`, `${what} tạm thời chưa dùng được.`, todo);
  const groups = new Map();
  for (const m of models) {
    if (m.status !== "offline" || lan(m)) continue;
    const name = m.id.startsWith("muse-") ? "Muse" : m.id.startsWith("flow-") ? "Flow" : m.id;
    groups.set(`${name} ${reasonCodes(m)}`, [name, m]);
  }
  for (const [name, m] of groups.values()) add(`${name} không dùng được`, reasonText(m), nextStep(reasonCodes(m)));
  for (const { name, half, move } of install.broken())
    add(move ? `Chưa chuyển được ${name} sang ${half.machine.name}` : `${name} chưa cài được`, progressText(half), "Mở mục Model để thử lại hoặc chọn máy khác.");
  if (modelsFailed) add("Chưa đọc được danh sách model", modelsAt ? `Đang hiện danh sách lúc ${clock(modelsAt)}.` : "", "Bấm “Kiểm tra lại” ở cuối trang.", false);
  return items;
}

function condition() {
  const list = machines();
  if (state.problem === "page")
    return { title: "Không liên lạc được với AI Hub", lead: `Trang tự thử lại.${state.healthAt ? ` Đang hiện số lúc ${clock(state.healthAt)}.` : " Kiểm tra máy chủ đang bật và bạn đang ở cùng mạng."}`, more: [] };
  if (!state.problem && (!state.healthAt || (!modelsAt && !modelsFailed)))
    return { title: "Đang xem trạng thái máy…", lead: "Thường mất vài giây.", more: [] };
  const [first, ...more] = attention(list);
  if (first) return { title: first.title, lead: [first.why, first.todo].filter(Boolean).join(" "), more };
  if (!models.length) {
    const coming = (state.installs?.models || []).map((m) => m.name);
    return { title: "Hub đã chạy", more, lead: coming.length ? `Đang cài ${coming.join(", ")}.` : "Bước tiếp theo: cài model đầu tiên.", go: coming.length ? "Xem tiến độ" : "Cài model" };
  }
  const local = models.filter(lan).length;
  const cloud = models.length - local;
  const free = list.filter((m) => m.online && typeof m.gpu?.free_mb === "number");
  const parts = [list.length && `${list.length} máy`, local && `${local} model`, cloud && `${cloud} model đám mây`].filter(Boolean).join(", ");
  const sum = free.reduce((n, m) => n + m.gpu.free_mb, 0);
  return { title: "Mọi thứ đang dùng được", more, lead: `${parts}.${free.length ? ` Còn ${(sum / 1024).toFixed(1).replace(".", ",")} GB bộ nhớ GPU trống.` : ""}` };
}

// ---- model list ----

/** The installed models that are where they belong, also those the full list does not have yet. */
function settled() {
  return (state.installs?.models || []).filter((m) => m.state === "ready" && !m.move)
    .map((m) => models.find((x) => lan(x) && x.id === m.name) || { id: m.name, kind: m.kind, status: "ready", machines: [{ machine: m.machine.name, machine_id: m.machine.id }] });
}

function modelRow(m) {
  const mine = state.installs?.models.find((x) => x.name === m.id);
  const homes = mine ? [machines().find((h) => h.id === mine.machine.id)?.label || mine.machine.name] : lan(m) ? machines().filter((h) => h.models.some((x) => x.name === m.id)).map((h) => h.label) : [];
  const listed = m.status === "ready" && !lan(m) && !/^(muse-|flow-)/.test(m.id); // nobody has tried it
  const [word, colour] = listed ? [] : mine && !mine.machine.online ? [`${homes[0]} đang tắt`, "bad"] : STATUS[m.status] || [m.status, "warn"];
  const about = [lan(m) && (WHAT[m.id] || KINDS[m.kind] || m.kind), ...homes, listed && "Có trong danh sách"].filter(Boolean).join(", ");
  const first = TRYABLE.includes(m.kind)
    ? button("Dùng thử", () => { tryUi.select(m.id); location.hash = "dung-thu"; }, { dataset: { f: `try ${m.id}` }, "aria-label": `Dùng thử ${m.id}` })
    : el("a", { class: "btn", href: "/docs", "aria-label": `Tài liệu cho ${m.id}` }, "Tài liệu");
  return el("li", null, el("span", { class: `tag ${tone(m.kind)}` }),
    el("div", { class: "grow" }, el("h3", null, m.id), about && el("small", { class: "soft" }, about),
      m.status === "offline" && !(mine && !mine.machine.online) && el("p", { class: "soft" }, el("small", null, reasonText(m)))),
    word && el("small", { class: colour }, word),
    mine ? el("div", { class: "row" }, first, install.actionsOf(m.id)) : first);
}

function renderModels() {
  const q = $("filter").value.trim().toLowerCase();
  const found = models.filter((m) => m.id.toLowerCase().includes(q));
  const all = state.installs?.models || [];
  const own = settled();
  const here = [...found.filter((m) => lan(m) && !all.some((x) => x.name === m.id)), ...own.filter((m) => m.id.toLowerCase().includes(q))].sort((a, b) => a.id.localeCompare(b.id));
  const cloud = found.filter((m) => !lan(m));
  const kinds = [...new Set([...Object.keys(KINDS), ...cloud.map((m) => m.kind)])].filter((k) => cloud.some((m) => m.kind === k));
  const down = sourceList().filter(([id]) => notInstalled.includes(id) || sources[id] === "offline");
  const none = Boolean(modelsAt) && !models.length && !all.length;
  const lost = modelsFailed || state.installsLost;
  $("find").hidden = models.length < MANY && !q;
  $("model-title").textContent = none ? "Dán link để cài model đầu tiên" : "Model";
  $("model-lead").textContent = none ? "Hub đọc link, cho biết máy nào chạy được và cần bao nhiêu chỗ. Chưa tải gì cho tới khi bạn đồng ý."
    : "Dán một link, hub cho biết máy nào chạy được trước khi tải.";
  const shown = [modelsAt, state.healthAt].filter(Boolean).sort((a, b) => a - b)[0];
  $("model-note").textContent = lost ? `Không đọc được danh sách. ${modelsAt ? `Đang hiện số lúc ${clock(shown)}.` : "Trang tự thử lại."}`
    : !modelsAt ? "Đang đọc danh sách…" : none ? "Chưa có model nào. Dán link Hugging Face vào ô trên." : "";
  $("model-note").className = `after ${lost ? "bad" : "soft"}`;
  paint($("models"), [q, found, own, all.map((m) => [m.rev, m.state, m.machine, Boolean(m.move)]), sources, notInstalled, machines().map((m) => [m.id, m.label]), Boolean(modelsAt)], () => [
    here.length > 0 && el("section", null, el("h2", null, "Đã cài"), el("ul", { class: "list" }, here.map(modelRow))),
    modelsAt && (kinds.length > 0 || (!q && down.length > 0)) && el("section", null, el("h2", null, "Model đám mây"),
      kinds.map((kind) => {
        const list = cloud.filter((m) => m.kind === kind);
        return el("details", {
          class: "fold", open: Boolean(q) || openKinds.has(kind),
          ontoggle: (e) => { if (!q) openKinds[e.currentTarget.open ? "add" : "delete"](kind); },
        }, el("summary", { dataset: { f: `kind ${kind}` } }, el("span", { class: `tag ${tone(kind)}` }), KINDS[kind] || kind, el("small", null, `${list.length} model`)),
        el("ul", { class: "list" }, list.map(modelRow)));
      }),
      !q && down.length > 0 && el("ul", { class: "list" }, down.map(([id, [name, what, todo]]) => {
        const never = notInstalled.includes(id);
        return el("li", null, el("div", { class: "grow" }, el("h3", null, name), el("small", { class: "soft" }, never ? what : `${what}. ${todo}`)),
          el("small", { class: never ? "soft" : "bad" }, never ? "Chưa cài" : "Không trả lời"));
      }))),
    q && !found.length && el("p", { class: "soft", vars: { "margin-top": "26px" } }, "Không có model nào khớp."),
  ]);
}

function render() {
  if (!key) return;
  overview.render();
  install.render();
  renderModels();
  $("muse").hidden = !("muse-studio" in sources) || notInstalled.includes("muse-studio");
}

// ---- views, login ----

function show(moved) {
  if (location.hash === "#moi") wantInvite = true;
  const view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : VIEWS[0];
  if (location.hash !== `#${view}`) history.replaceState(null, "", `#${view}`);
  for (const id of VIEWS) $(`view-${id}`).hidden = id !== view;
  for (const a of $("nav").children) {
    if (a.hash === `#${view}`) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  if (moved) {
    scrollTo(0, 0);
    [...$(`view-${view}`).querySelectorAll("h1")].find((h) => h.checkVisibility())?.focus({ preventScroll: true });
  }
  services?.shown(view === "dich-vu");
  if (wantSource) {
    wantSource = false;
    if (view === "model") $("source").focus();
  }
  if (wantInvite) {
    wantInvite = false;
    overview.openInvite();
  }
}

// With `only`, keeps a stored key that differs from it (another tab may have saved a newer one).
function forget(only) {
  for (const store of [localStorage, sessionStorage]) {
    if (only === undefined || store.getItem(STORE) === only) store.removeItem(STORE);
  }
}

function askKey(message = "") {
  $("app").hidden = true;
  $("login").hidden = false;
  $("login-message").textContent = message;
  $("key").focus();
}

// byUser: the logout button, here or in another tab. Otherwise the key was refused.
function logout(message = "", byUser = false) {
  epoch++;
  forget(byUser ? undefined : key);
  key = "";
  clearTimeout(timer);
  tryUi?.stop(byUser);
  tryUi = null;
  overview?.stop();
  install?.stop();
  services?.stop();
  models = [];
  sources = {};
  notInstalled = [];
  modelsAt = null;
  modelsFailed = false;
  asked.clear();
  Object.assign(state, fresh());
  for (const id of ["headline", "machines", "queue", "reach", "use", "models", "place", "installing", "recipes", "services", "services-lead", "dung-thu", "checked", "announce"]) {
    wipe($(id));
    delete $(id).dataset.said;
  }
  $("filter").value = "";
  $("key").value = "";
  askKey(message);
}

function enter(candidate) {
  key = candidate;
  $("key").value = "";
  $("login").hidden = true;
  $("app").hidden = false;
  const common = { state, api, poll, machines, toast, say, render, removed, dialog: dialog ||= mountDialog(), models: () => models };
  install ||= mountInstall({ ...common, landed: () => {
    // the row with the button is gone
    if (document.activeElement === document.body) $("model-title").focus({ preventScroll: true });
  } });
  overview ||= mountOverview({
    ...common, condition,
    toInstall: () => { location.hash = "model"; if (!(state.installs?.models || []).length) wantSource = true; },
    key: () => key,
    kindOf: (id) => models.find((m) => m.id === id)?.kind || "chat",
    changed: (row) => {
      state.machines = (state.machines || []).map((m) => (m.id === row.id ? { ...m, ...row } : m));
      render();
    },
  });
  services ||= mountServices({ ...common, recheck, toTry: (id) => { tryUi.select(id); location.hash = "dung-thu"; } });
  const root = el("div");
  $("dung-thu").replaceChildren(root);
  tryUi = mountTry(root, {
    api, el,
    reasonText: (m) => [reasonText(m), m.id.startsWith("flow-") && nextStep(reasonCodes(m))].filter(Boolean).join(" "),
    asleep: (m, sure) => { // the machines of a model that is out of reach; sure: the hub said so just now
      const home = state.installs?.models.find((x) => x.name === m.id)?.machine;
      const homes = home && !home.online ? [labelOf(home.id, home.name)]
        : (m.machines || []).filter((on) => sure || on.reason === "no_heartbeat").map((on) => labelOf(on.machine_id, on.machine));
      return homes.length ? `${[...new Set(homes)].join(", ")} đang tắt nên model này chưa dùng được.` : "";
    },
    models: () => models, install: () => { wantSource = true; location.hash = "model"; },
    ready: () => Boolean(modelsAt),
    machine: labelOf,
    failed: () => { if (key) recheck(); },
  });
  render();
  show();
  recheck();
  poll();
}

async function login(candidate, remember) {
  const message = $("login-message");
  message.textContent = "";
  // A header cannot carry these characters, so such a key is simply wrong.
  if (/[^\x21-\x7e]/.test(candidate)) return askKey("Key không đúng. Nhập lại key.");
  $("login-button").disabled = true;
  $("login-button").textContent = "Đang kiểm tra key…";
  try {
    const res = await fetch("/v1/machines", { headers: { Authorization: `Bearer ${candidate}` }, signal: AbortSignal.timeout(10000) });
    if (res.status === 401) return askKey("Key không đúng. Nhập lại key.");
    if (res.status === 403) return askKey("Hub chỉ nhận máy trong mạng nhà hoặc Tailscale.");
  } catch {
    return askKey("Không liên lạc được với AI Hub. Kiểm tra máy chủ đang bật và bạn ở cùng mạng, rồi bấm Đăng nhập lại.");
  } finally {
    $("login-button").disabled = false;
    $("login-button").textContent = "Đăng nhập";
  }
  forget();
  (remember ? localStorage : sessionStorage).setItem(STORE, candidate);
  enter(candidate);
}

function useKey(linked) {
  if (linked === key) { show(); return; }
  if (key) logout("", false);
  forget();
  localStorage.setItem(STORE, linked);
  enter(linked);
}

/** The app's "Mở AI Hub": a code that gives the key once, so that the key is in no address and no history. */
async function codeLogin(code) {
  let message = "Không liên lạc được với AI Hub. Bấm Mở AI Hub lần nữa, hoặc nhập key.";
  try {
    const res = await fetch("/v1/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }), signal: AbortSignal.timeout(10000) });
    if (res.ok) return useKey((await res.json()).key);
    message = "Link này đã dùng rồi hoặc đã quá 60 giây. Bấm Mở AI Hub lần nữa, hoặc nhập key.";
  } catch { /* the message says it */ }
  const known = key || stored();
  if (!known) askKey(message);
  else if (!key) enter(known);
}

/** Takes the code or the key of a login link out of the address bar and uses it instead of any other key. */
function linkLogin() {
  if (location.hash.startsWith("#code=")) {
    const code = location.hash.slice(6);
    history.replaceState(null, "", location.pathname + location.search);
    codeLogin(code);
    return true;
  }
  const linked = keyOf(location.hash);
  if (linked === null) return false;
  history.replaceState(null, "", location.pathname + location.search);
  if (!linked || /[^\x21-\x7e]/.test(linked)) {
    if (!key) askKey("Link đăng nhập này không đúng. Chép lại link, hoặc nhập key.");
    return true;
  }
  useKey(linked);
  return true;
}

const say = (text) => { $("announce").textContent = text; };
let toastTimer;
function toast(text) {
  say(text);
  document.querySelector(".toast")?.remove();
  const note = el("div", { class: "toast", "aria-hidden": "true" }, text);
  document.body.append(note);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => note.remove(), 5000);
}

const logo = () => svg("svg", { viewBox: "0 0 30 30", "aria-hidden": "true" },
  ...[["0", "0", "30", "30", "8", "var(--ink)"], ["6", "8", "11", "5", "1.5", "#6f86ff"], ["18.5", "8", "5.5", "5", "1.5", "#ff6a3d"],
    ["6", "17", "6", "5", "1.5", "#ffd43b"], ["13.5", "17", "10.5", "5", "1.5", "var(--soft)"]]
    .map(([x, y, width, height, rx, fill]) => svg("rect", { x, y, width, height, rx, fill })));
for (const box of document.querySelectorAll(".logo")) box.append(logo());
for (const a of $("nav").children) a.prepend(icon(a.dataset.icon));
$("invite").prepend(icon("plus"));
$("invite").dataset.f = "invite";

$("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const value = $("key").value.trim();
  if (value) login(value, $("remember").checked);
});
$("logout").addEventListener("click", () => {
  tabs.postMessage("logout");
  logout("", true);
});
tabs.addEventListener("message", () => logout("", true));
$("invite").addEventListener("click", () => overview.openInvite());
$("recheck").addEventListener("click", () => { asked.clear(); recheck(); poll(); });
$("filter").addEventListener("input", renderModels);
window.addEventListener("hashchange", () => { if (!linkLogin() && key) show(true); });
document.addEventListener("visibilitychange", () => (document.hidden ? clearTimeout(timer) : poll()));

const stored = () => localStorage.getItem(STORE) || sessionStorage.getItem(STORE);
if (!linkLogin()) {
  const saved = stored();
  if (saved) enter(saved);
  else askKey();
}
