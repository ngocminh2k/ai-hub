// Shared by the scripts of the page. Nothing here touches the DOM while loading: tests/ui runs it in node.

const SVG = "http://www.w3.org/2000/svg";
const ICONS = {
  home: "M3 5h18v5H3zM3 14h18v5H3zM6.5 7.5h5M6.5 16.5h8",
  model: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9",
  talk: "M4 5h16v11H11l-5 4v-4H4z",
  more: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM16.5 13v7M13 16.5h7",
  warn: "M12 4l9 16H3zM12 10v4M12 17v.5",
  plus: "M12 5v14M5 12h14",
  edit: "M4 20h4L19.5 8.5l-4-4L4 16zM13 7l4 4",
};

export const $ = (id) => document.getElementById(id);

export function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key === "vars") for (const [name, v] of Object.entries(value)) node.style.setProperty(name, v);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key in node && key !== "list" && key !== "form") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
  return node;
}

export function svg(tag, attrs, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

export const icon = (name) => svg("svg", { class: "icon", viewBox: "0 0 24 24", "aria-hidden": "true" }, svg("path", { d: ICONS[name] }));

export const button = (text, onclick, props) => el("button", { type: "button", onclick, ...props, class: `btn ${props?.class || ""}` }, text);

const signs = new WeakMap(); // not in the page: a sign can hold the key

/** Rebuilds a box only when `sign` changed, so that polling keeps the scroll place and repeats no announcement.
 *  Focus goes back to the control with the same data-f. */
export function paint(box, sign, make) {
  const text = JSON.stringify(sign);
  if (signs.get(box) === text) return;
  signs.set(box, text);
  const held = box.contains(document.activeElement) && document.activeElement.dataset.f;
  box.replaceChildren(...[make()].flat(Infinity).filter(Boolean));
  if (held) box.querySelector(`[data-f="${CSS.escape(held)}"]`)?.focus({ preventScroll: true });
}

export function wipe(box) {
  signs.delete(box);
  box.replaceChildren();
}

/** Text to the clipboard, also on plain http, where navigator.clipboard does not exist. -> true when it is there */
export async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch { /* plain http, or not allowed */ }
  const back = document.activeElement;
  const box = el("textarea", { class: "hush", value: text, readOnly: true });
  (document.querySelector("dialog[open]") || document.body).append(box); // outside an open dialog nothing can be selected
  box.select();
  const done = document.execCommand("copy");
  box.remove();
  back?.focus({ preventScroll: true });
  return done;
}

/** A button that copies what text() gives, and says so itself. */
export function copyButton(label, text, props) {
  const said = el("span", { "aria-live": "polite" }, label);
  let timer;
  return button(said, async () => {
    said.textContent = (await copy(text())) ? "Đã chép" : "Không chép được";
    clearTimeout(timer);
    timer = setTimeout(() => { said.textContent = label; }, 2000);
  }, props);
}

// ---- words and numbers ----

export const LOOPBACK = /^(localhost|127\..*|\[?::1\]?)$/;
export const clock = (date) => date.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
export const since = (s) => (s < 60 ? `${Math.round(s)} giây` : s < 3600 ? `${Math.floor(s / 60)} phút` : s < 86400 ? `${Math.floor(s / 3600)} giờ` : `${Math.floor(s / 86400)} ngày`);
export const about = (s) => (s < 60 ? `${Math.max(1, Math.round(s))} giây` : s < 3600 ? `${Math.round(s / 60)} phút` : `${Math.round(s / 3600)} giờ`);
export const gb = (mb) => `${(mb / 1024).toFixed(1).replace(".", ",")} GB`;
/** Of a file or a download: in powers of ten, as Hugging Face writes it. */
export const size = (bytes) => (bytes < 1e8 ? `${(bytes / 1e6).toFixed(1).replace(".", ",")} MB` : `${(bytes / 1e9).toFixed(1).replace(".", ",")} GB`);

/** Which colour a model has: only models and states have one. */
export const tone = (kind) => ({ image: "picture", video: "picture", local: "music", stt: "music", tts: "music" })[kind] || "chat";

export const via = (host) => {
  const [a, b] = host.split(".").map(Number);
  return /\.ts\.net$/i.test(host) || (a === 100 && b >= 64 && b < 128) ? "Tailscale" : "LAN";
};

/** Place of a job in its line; "" when the hub does not say (an older machine serves the model). */
export function queueText({ state, ahead, wait_seconds: wait } = {}) {
  if (state === "running") return "Đang chạy trên máy…";
  if (state !== "waiting" || typeof ahead !== "number") return "";
  return `${ahead ? `Còn ${ahead} việc đứng trước` : "Sắp tới lượt"}${ahead && wait ? `, khoảng ${about(wait)} nữa` : ""}.`;
}

/** Names for reading: machines with one name get the last 4 characters of their id. */
export function labels(machines) {
  const count = {};
  for (const m of machines) count[m.name] = (count[m.name] || 0) + 1;
  return machines.map((m) => (count[m.name] > 1 && m.id ? `${m.name} (${m.id.slice(-4)})` : m.name));
}

/** The machines to draw: those of /v1/machines (null: not known), and older ones that only show in the models. */
export function shelf(machines, models) {
  const known = (machines || []).map((m) => ({ ...m, models: [] }));
  const old = new Map();
  for (const model of models) {
    for (const on of model.machines || []) {
      let home = known.find((m) => m.id === on.machine_id);
      if (!home && !on.machine_id) { // an older worker says its name only
        const same = known.filter((m) => m.name === on.machine);
        if (same.length === 1) home = same[0];
      }
      if (!home) {
        const key = on.machine_id || on.machine;
        if (!old.has(key)) old.set(key, { id: on.machine_id || null, name: on.machine, old: true, online: false, age: Infinity, gpu: null, models: [] });
        home = old.get(key);
        home.online ||= on.reason !== "no_heartbeat";
        home.age = Math.min(home.age, on.age ?? Infinity);
        if (on.vram_total_mb) home.gpu = { name: "", total_mb: on.vram_total_mb, free_mb: on.vram_free_mb };
      }
      home.models.push({ name: model.id, kind: model.kind, ...on });
    }
  }
  const all = [...known, ...old.values()];
  const names = labels(all);
  return all.map((m, i) => ({ ...m, label: names[i] }));
}

/** What the memory rail of a machine shows, as shares of its memory. What is not known is not drawn: such models are
 *  in `beside`. `other` is the rest of the memory in use, so that the empty part is what is really free; `rest` names
 *  it: a loaded model that does not say how much it takes is in there too. */
export function rail({ gpu, models }) {
  const loaded = models.filter((m) => m.state === "ready" || m.state === "busy" || m.loaded);
  const total = gpu?.total_mb;
  const fits = (m) => total && m.vram_mb && m.device !== "cpu";
  const blocks = loaded.filter(fits);
  const sum = blocks.reduce((n, m) => n + m.vram_mb, 0);
  const used = typeof gpu?.free_mb === "number" ? Math.max(0, total - gpu.free_mb) : null;
  const scale = sum ? Math.min(1, (used ?? total) / sum) : 1; // a model can use less than it declares
  return {
    blocks: blocks.map((m) => ({ ...m, share: (m.vram_mb * scale) / total })),
    other: total && used !== null ? Math.max(0, used - sum) / total : 0,
    beside: loaded.filter((m) => !fits(m)),
    rest: loaded.some((m) => !fits(m) && m.device !== "cpu") ? "Phần mềm khác và model chưa rõ cỡ" : "Phần mềm khác",
  };
}

/** The text of a block that would be cut is not shown -> true. The name of a new model (.new) may be cut. */
function cut(block) {
  const tight = [...block.firstChild.children].some((t) => t.scrollWidth > t.clientWidth && !(block.matches(".new") && t.tagName !== "SMALL"));
  block.classList.toggle("cut", tight);
  return tight;
}

/** [[word, text]] as the line under a rail. */
export const under = (notes) => notes.filter(([, text]) => text).map(([word, text]) => el("span", null, `${word}: ${text}`));

/** The rail of a machine, or null when its memory is not known. The box around it says in --s how much memory is as
 *  long as the page is wide. more: what else to lay on the rail. tight(models, other, more): told at every width which
 *  of them have no room for their text, for the line under the rail. */
export function drawRail(m, { off = false, dim = false, tight } = {}, more = null) {
  const { blocks, other, rest } = rail(m);
  const total = m.gpu?.total_mb;
  if (!total) return null;
  const node = el("div", { class: `rail ${dim ? "dim" : ""}`, vars: { "--t": total } }, el("ul", { class: "case", "aria-label": `Bộ nhớ ${gb(total)}` },
    blocks.map((b) => el("li", {
      class: `bl ${tone(b.kind)} ${b.state === "busy" && !off ? "run" : ""}`, vars: { "--share": b.share }, title: `${b.name}, ${gb(b.vram_mb)}`,
    }, el("span", null, el("span", null, b.name), el("small", null, gb(b.vram_mb))))),
    other > 0.005 && el("li", { class: "bl other", vars: { "--share": other }, title: `${rest}, ${gb(other * total)}` },
      el("span", null, el("span", null, rest), el("small", null, gb(other * total))))), more);
  const measure = () => {
    if (!node.clientWidth) return; // not on screen
    const texts = [...node.querySelectorAll(".case > .bl")].map(cut);
    tight?.(blocks.filter((_, i) => texts[i]), Boolean(texts[blocks.length]), Boolean(more && cut(more)));
  };
  new ResizeObserver(measure).observe(node);
  document.fonts.ready.then(measure);
  return node;
}

/** Error answer of the hub -> its reason, details and what to tell the reader. words: {reason: text or (details) => text} */
export async function reasonOf(res, words) {
  const error = (await res.json().catch(() => null))?.error;
  const word = Object.hasOwn(words, error?.reason) ? words[error.reason] : "";
  return { reason: error?.reason, details: error?.details || {},
    text: (typeof word === "function" ? word(error.details || {}) : word) || error?.message || `Hub báo lỗi ${res.status}.` };
}

/** `#key=...` of a login link -> the key, or null. */
export function keyOf(hash) {
  if (!hash.startsWith("#key=")) return null;
  const raw = hash.slice(5);
  try { return decodeURIComponent(raw).trim(); } catch { return raw.trim(); }
}

export const loginLink = (base, key) => `${base}/#key=${encodeURIComponent(key)}`;
