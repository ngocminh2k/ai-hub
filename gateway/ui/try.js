// "Dùng thử": gọi từng loại AI qua API công khai của hub (docs/API.md).
// Không chạm DOM hay bộ nhớ trình duyệt khi nạp: tests/ui chạy bằng node.
import { queueText, tone } from "./lib.js";

export const KINDS = { chat: "Chat", image: "Ảnh", video: "Video", stt: "Chép lời", local: "Nhạc", decision: "D3" };
export const AUDIO_SUFFIXES = ".wav .mp3 .flac .ogg .oga .opus .m4a .aac .aif .aiff .wma .mp4 .mov .mkv .webm".split(" ");
const MB = 1024 * 1024;
const IMAGE_RATIOS = ["16:9", "9:16", "1:1", "4:3", "3:4"];
const CHAT_SYSTEM = "Trả lời ngắn gọn, bằng ngôn ngữ của người hỏi.";
const POLL = {
  image: { path: "/v1/images/tasks/", every: 4000 },
  video: { path: "/v1/videos/", every: 10000 },
  music: { path: "/v1/jobs/", every: 3000 },
};
const LEADS = {
  chat: "Hỏi thử một câu để biết model chạy thế nào.", image: "Tả một bức ảnh rồi chờ model vẽ.",
  video: "Tả một cảnh ngắn rồi chờ model dựng.", stt: "Gửi một file âm thanh để lấy lời.",
  local: "Gửi một bài nhạc để model nghe và nhận xét.", decision: "Đưa nội dung và một câu hỏi, model chọn câu trả lời.",
};
const SEND = { chat: "Gửi", image: "Tạo ảnh", video: "Tạo video", stt: "Chép lời", local: "Phân tích", decision: "Hỏi" };
const FEW = 4; // up to this many models are buttons, more are a list
const ENDS = { // reason của một job hỏng không phải do model
  cancelled: "Việc này đã được huỷ.", expired: "Việc này quá hạn chờ nên không chạy.",
  machine_lost: "Máy chạy việc này mất liên lạc ba lần. Gửi lại nếu vẫn cần.", lost: "Hub để mất việc này. Hãy gửi lại.",
  interrupted: "Hub khởi động lại giữa chừng. Video có thể vẫn đã được tạo và đã mất credit: xem trong Google Flow trước khi gửi lại.",
};
const TITLE = { image: "Ảnh", video: "Video", music: "Phân tích nhạc", stt: "Chép lời", decision: "D3" };

// ---------- hàm thuần ----------

/** Trả về push(chunk) và flush(); gọi onData cho từng dòng data: dù chunk bị cắt ở đâu. */
export function sseParser(onData) {
  let buffer = "";
  const line = (raw) => {
    const text = raw.replace(/\r$/, "");
    if (text.startsWith("data:")) onData(text.slice(5).trim());
    else if (text.startsWith("{")) onData(text); // lỗi gửi thẳng, không có "data:"
  };
  return {
    push(chunk) {
      const lines = (buffer + chunk).split("\n");
      buffer = lines.pop();
      lines.forEach(line);
    },
    flush() {
      if (buffer) line(buffer);
      buffer = "";
    },
  };
}

export function chatEvent(data) {
  if (data === "[DONE]") return { done: true };
  let json;
  try { json = JSON.parse(data); } catch { return {}; }
  if (json?.error) return { error: errorMessage(json) };
  const choice = json?.choices?.[0];
  const reason = choice?.finish_reason;
  return { text: choice?.delta?.content || "", done: Boolean(reason), cut: reason === "length" };
}

/** Câu báo khi dòng trả lời đóng lại bình thường; ok chỉ khi có chữ và không bị cắt. */
export function chatOutcome(text, cut) {
  if (!text.trim())
    return { ok: false, message: cut ? "Model không trả chữ nào: đã hết giới hạn độ dài. Câu hỏi vẫn còn để bạn gửi lại."
      : "Model không trả chữ nào. Câu hỏi vẫn còn để bạn gửi lại." };
  if (cut) return { ok: false, message: "Câu trả lời bị cắt vì hết giới hạn độ dài. Câu hỏi vẫn còn để bạn gửi lại." };
  return { ok: true, message: "Đã trả lời xong." };
}

export function chatBody(model, history) {
  return { model, stream: true, messages: [{ role: "system", content: CHAT_SYSTEM }, ...history.slice(-20)] };
}

export function errorMessage(body) {
  const e = body?.error;
  return (typeof e === "string" ? e : e?.message || "") || "";
}

const CALLS = { // reason của một lần gọi model của hub không thành
  busy: "Model đang bận", line_full: "Quá nhiều việc đang chờ model này", caller_full: "Bạn đang có quá nhiều việc chờ model này",
  stopping: "Máy giữ model đang dừng", load_failed: "Model không nạp lên được. Xem nhật ký trên máy giữ nó.",
  model_failed: "Model hỏng giữa chừng. Thử gửi lại.", machine_lost: "Máy giữ model ngừng trả lời giữa chừng.",
  hub_unreachable: "Hub đang mất kết nối. Thử lại sau ít giây.",
};

const FLOW = { // reason của Google Flow trong hub -> [câu, lời của Flow có giúp thêm gì không]
  busy: ["Flow bận suốt thời gian chờ nên chưa tạo gì. Gửi lại sau ít phút."],
  queue_full: ["Đã có quá nhiều việc chờ Flow nên chưa tạo gì. Gửi lại sau ít phút."],
  no_profile: ["Chưa chọn tài khoản Flow nên chưa tạo gì. Mở mục Dịch vụ để chọn."],
  not_signed_in: ["Tài khoản Flow chưa đăng nhập Google nên chưa tạo gì. Mở mục Dịch vụ để xem việc cần làm."],
  no_access: ["Google chưa cho tài khoản này dùng Flow nên chưa tạo gì. Mở mục Dịch vụ để chọn tài khoản khác."],
  needs_consent: ["Google đang chờ bạn đồng ý điều khoản của Flow nên chưa tạo gì. Mở mục Dịch vụ để xem việc cần làm."],
  no_credits: ["Tài khoản Flow hết lượt hoặc hết credit. Mở mục Dịch vụ để chọn thêm tài khoản."],
  bridge_down: ["ego lite trên máy chủ không mở được nên chưa tạo gì. Mở mục Dịch vụ để xem."],
  flow_off: ["Google Flow đã bị tắt nên chưa tạo gì. Bật lại ở mục Dịch vụ."],
  declined: ["Flow không nhận yêu cầu này. Sửa mô tả rồi gửi lại.", true],
  failed: ["Flow báo tạo không thành công. Xem credit trong Google Flow trước khi gửi lại.", true],
  not_started: ["Flow dừng trước khi bấm tạo nên chưa tạo gì, gửi lại được.", true],
  timeout: ["Hết giờ chờ Flow. Có thể vẫn đã tạo và đã mất credit: xem trong Google Flow trước khi gửi lại.", true],
  error: ["Flow hỏng giữa chừng. Có thể vẫn đã tạo và đã mất credit: xem trong Google Flow trước khi gửi lại.", true],
};

/** Câu cho một lần Flow của hub không thành; "" khi hub không nêu lý do đã biết (bản Flow tự cài). */
export function flowText(reason, message) {
  if (!Object.hasOwn(FLOW, reason)) return "";
  const [text, tell] = FLOW[reason];
  return tell && message ? `${text} Hub ghi lại: ${message}` : text;
}

/** asleep: câu nêu máy giữ model, dùng khi máy đó không trả lời. */
export function errorText(status, raw, retryAfter, asleep, flow) {
  let message = "";
  try {
    const body = JSON.parse(raw);
    const reason = body?.error?.reason;
    if (flow && flowText(reason)) return flowText(reason, errorMessage(body));
    if (reason === "model_offline" && asleep) return asleep;
    if (Object.hasOwn(CALLS, reason)) return CALLS[reason] + (/[.]$/.test(CALLS[reason]) ? "" : `, thử lại sau ${retryAfter || 10} giây.`);
    message = errorMessage(body);
  } catch { /* không phải JSON */ }
  message ||= String(raw || "").slice(0, 300) || "không có thông báo";
  const wait = retryAfter ? ` Hub bảo thử lại sau ${retryAfter} giây.` : "";
  return `Lỗi ${status}: ${message}${wait}`;
}

export const takesRatio = (model) => /^(muse|flow)-/.test(model);

export function imageRequest(model, prompt, ratio) {
  const body = { model, prompt };
  if (ratio && takesRatio(model)) body.aspect_ratio = ratio;
  return { path: model.startsWith("muse-") ? "/v1/images/tasks" : "/v1/images/generations", body };
}

export function videoLimits(model) {
  if (model.startsWith("muse-"))
    return { min: 4, max: 30, duration: 6, ratios: ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"], resolutions: [] };
  if (model.startsWith("flow-"))
    return { min: 3, max: 10, duration: 5, ratios: ["16:9", "9:16"], resolutions: ["720p", "360p"] };
  return null;
}

export function videoRequest(model, prompt, duration, ratio, resolution) {
  const body = { model, prompt };
  const limits = videoLimits(model);
  if (!limits) return body;
  const seconds = Number(duration);
  if (!Number.isInteger(seconds) || seconds < limits.min || seconds > limits.max)
    throw new Error(`Thời lượng phải là số nguyên từ ${limits.min} tới ${limits.max} giây.`);
  Object.assign(body, { duration: seconds, aspect_ratio: ratio });
  if (limits.resolutions.length) body.resolution = resolution;
  return body;
}

export const lines = (text) => [...new Set(String(text).split("\n").map((s) => s.trim()).filter(Boolean))];

export function decisionRequest(content, question, choicesText) {
  const choices = lines(choicesText);
  if (!question.trim()) throw new Error("Hãy nhập câu hỏi.");
  if (choices.length === 1) throw new Error("Cần ít nhất hai lựa chọn, mỗi dòng một lựa chọn. Hoặc để trống để hỏi có hay không.");
  if (choices.length > 255) throw new Error("Tối đa 255 lựa chọn.");
  const q = { type: choices.length ? "choice" : "noul", instructions: question.trim() };
  if (choices.length) q.criteria = Object.fromEntries(choices.map((c) => [c, c]));
  const body = { questions: { q } };
  if (content.trim()) body.state = content;
  return body;
}

export function decisionRows(answer) {
  if (!answer || answer.error) return [];
  if (answer.type === "noul") return [{ name: "Có", value: answer.noul }, { name: "Không", value: 1 - answer.noul }];
  return Object.entries(answer.probabilities || {}).map(([name, value]) => ({ name, value }))
    .sort((a, b) => b.value - a.value);
}

export const percent = (p) => `${(p * 100).toFixed(1).replace(".", ",")}%`;
export const decimal = (n) => n.toLocaleString("vi-VN", { maximumFractionDigits: 2 });

export function audioFileProblem(model, name, size) {
  const suffix = (name.match(/\.[^.]+$/)?.[0] || "").toLowerCase();
  if (!AUDIO_SUFFIXES.includes(suffix)) return `Hub không nhận loại file này. Dùng: ${AUDIO_SUFFIXES.join(" ")}`;
  if (size > 200 * MB) return "File lớn hơn 200 MB. Hãy cắt hoặc nén nhỏ lại.";
  if (["audiobox", "music2emotion"].includes(model) && [".m4a", ".mp4", ".mov", ".mkv", ".webm"].includes(suffix))
    return `${model} không đọc được ${suffix}. Hãy đổi sang WAV, MP3 hoặc FLAC.`;
  return "";
}

export function musicInput(model, text) {
  if (model === "clap-mood") {
    const labels = lines(text);
    return labels.length ? { labels } : {};
  }
  if (model === "moss-music") {
    if (!text.trim()) throw new Error("moss-music cần một câu hỏi bằng tiếng Anh.");
    return { prompt: text.trim(), max_new_tokens: 1024 };
  }
  return {};
}

const SCORE_NOTES = {
  production_quality: "chất lượng kỹ thuật, thang khoảng 1 tới 10",
  content_enjoyment: "độ dễ nghe, thang khoảng 1 tới 10",
  content_usefulness: "mức dùng được làm chất liệu, thang khoảng 1 tới 10",
  production_complexity: "cao nghĩa là nhiều lớp âm thanh, không phải hay hơn",
};

/** Các con số chính của một job nhạc, kèm một dòng giải thích (docs mục 8). */
export function musicSummary(model, result) {
  const rows = [];
  const add = (name, value, note) => {
    if (typeof value === "number") rows.push({ name, value: decimal(value), note });
  };
  let text = "";
  if (model === "audiobox")
    for (const [key, note] of Object.entries(SCORE_NOTES)) add(key, result?.scores?.[key], note);
  if (model === "muq-eval") add("MI", result?.scores?.MI, "ấn tượng chung, thang 1 tới 5");
  if (model === "music2emotion") {
    add("valence", result?.emotion?.valence, "1 là buồn, 9 là vui");
    add("arousal", result?.emotion?.arousal, "1 là êm, 9 là mạnh");
    const moods = result?.emotion?.predicted_moods;
    if (moods?.length) rows.push({ name: "tâm trạng", value: moods.join(", "), note: "xếp theo bảng chữ cái, không theo mức độ" });
  }
  if (model === "clap-mood")
    for (const tag of result?.tags || [])
      rows.push({ name: tag.label, value: percent(tag.score), bar: tag.score, note: tag.label === result.top ? "hợp nhất trong các nhãn đã đưa" : "" });
  if (model === "moss-music") text = String(result?.text || "");
  return { rows, text };
}

/**
 * Đường dẫn /v1/media/<tên> của link hub trả, luôn tải từ chính địa chỉ của trang (bỏ máy chủ trong link,
 * vì trang có thể được mở bằng tên mà router không biết). Link khác trả null.
 */
export function mediaPath(url, origin) {
  if (typeof url !== "string" || !url) return null;
  try {
    const u = new URL(url, origin);
    return /^https?:$/.test(u.protocol) && /^\/v1\/media\/[A-Za-z0-9._-]+$/.test(u.pathname) ? u.pathname : null;
  } catch { return null; }
}

export function imageData(b64) {
  if (typeof b64 !== "string" || !/^[A-Za-z0-9+/=\s]+$/.test(b64)) return null;
  const [type, ext] = b64.startsWith("/9j/") ? ["jpeg", "jpg"] : b64.startsWith("UklGR") ? ["webp", "webp"] : ["png", "png"];
  return { src: `data:image/${type};base64,${b64}`, ext };
}

export const PENDING = "aihub.pending";

export function readPending(raw) {
  try {
    return JSON.parse(raw || "[]").filter((e) => e && typeof e.id === "string" && Object.hasOwn(POLL, e.kind));
  } catch { return []; }
}

export function duration(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s} giây` : `${Math.floor(s / 60)} phút ${s % 60} giây`;
}

// ---------- giao diện ----------

export function mountTry(root, ctx) {
  const { el } = ctx;
  let life, panels, watching, sending, kind, picked, tabs, bar, lead, empty, host, results;

  function start() {
    if (life && !life.signal.aborted) return;
    life = new AbortController();
    panels = new Map();
    watching = new Set();
    sending = new Set();
    kind = "chat";
    picked = false;
    tabs = Object.entries(KINDS).map(([key, name]) =>
      el("button", { type: "button", dataset: { kind: key }, onclick: () => { picked = true; show(key); } }, name));
    bar = el("div", { class: "seg", role: "group", "aria-label": "Loại AI" }, tabs);
    lead = el("p", { class: "lead" });
    empty = el("p", { class: "try-empty" }, el("button", { type: "button", class: "btn go", onclick: () => ctx.install() }, "Cài model"));
    host = el("div", null);
    results = el("div", { class: "try-results" });
    root.classList.add("try-root");
    root.replaceChildren(lead, bar, empty, host, results);
    show(kind);
  }

  const models = (k) => ctx.models().filter((m) => m.kind === k);
  const modelOf = (panel) => models(panel.kind).find((m) => m.id === panel.select.value);

  function show(key) {
    kind = key;
    for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab.dataset.kind === key));
    if (!panels.has(key)) {
      panels.set(key, buildPanel(key));
      host.append(panels.get(key).node);
    }
    for (const [k, panel] of panels) panel.node.hidden = k !== key;
    refresh(panels.get(key));
    frame();
  }

  // Chỉ hiện loại có model, và loại đang mở.
  function frame() {
    const none = !ctx.models().length;
    const has = (k) => models(k).length > 0;
    for (const tab of tabs) tab.hidden = !has(tab.dataset.kind) && !(picked && tab.dataset.kind === kind);
    bar.hidden = none || tabs.filter((tab) => !tab.hidden).length < 2;
    const noChat = kind === "chat" && !has("chat") && !panels.get("chat")?.select.value;
    host.hidden = none || noChat;
    empty.hidden = !(none || noChat) || !ctx.ready();
    lead.textContent = !none && !noChat ? LEADS[kind] : ctx.ready() ? "Chưa có model chat." : "Đang đọc danh sách model…";
  }

  function refresh(panel, wanted) {
    const list = models(panel.kind);
    const current = wanted || panel.select.value;
    const gone = current && !list.some((m) => m.id === current);
    const usable = list.filter((m) => m.status !== "offline");
    // Chỉ tự chọn khi chưa có gì được chọn: model đã chọn mà biến mất thì giữ nguyên, khoá gửi.
    const pick = current || (usable.find((m) => !m.id.startsWith("flow-")) || usable[0] || list[0])?.id;
    const words = { busy: " (đang bận)", loadable: " (lần đầu chậm)", offline: " (đang tắt)" };
    const items = list.map((m) => [m.id, m.id + (words[m.status] || "")]);
    if (gone) items.push([current, `${current} (không còn)`, true]);
    // Danh sách không đổi thì không đụng vào ô chọn (update() chạy đều đặn).
    const shown = JSON.stringify(items);
    if (panel.shown !== shown) {
      panel.shown = shown;
      panel.select.replaceChildren(...items.map(([value, text, disabled]) =>
        el("option", { value, disabled: Boolean(disabled) }, text)));
    }
    if (pick) panel.select.value = pick;
    // Ít model thì mỗi model một nút, như trong bản mẫu; ô chọn vẫn giữ giá trị.
    const few = items.length <= FEW;
    panel.pick.hidden = few;
    panel.few.hidden = !few || !items.length;
    if (panel.fewShown !== shown) {
      panel.fewShown = shown;
      const held = panel.few.contains(document.activeElement) && document.activeElement.dataset.model;
      panel.few.replaceChildren(...items.map(([value, text, disabled]) => el("button", {
        type: "button", disabled: Boolean(disabled), dataset: { model: value },
        onclick: () => { panel.select.value = value; sync(panel); },
      }, text.replace(" (đang bận)", ""))));
      if (held) [...panel.few.children].find((b) => b.dataset.model === held)?.focus();
    }
    sync(panel);
  }

  function sync(panel) {
    const model = modelOf(panel);
    const off = !model || model.status === "offline";
    const chosen = panel.select.value;
    for (const b of panel.few.children) b.setAttribute("aria-pressed", String(b.dataset.model === chosen));
    const note = !model ? (chosen ? `Model ${chosen} không còn trong danh sách, hãy chọn model khác.`
      : "Hiện không có model loại này. Bấm “Kiểm tra lại” ở cuối trang.")
      : model.status === "offline" ? (ctx.asleep(model) || `Model đang tắt: ${ctx.reasonText(model)}`)
      : model.status === "busy" ? "Model đang bận: yêu cầu có thể phải chờ." : "";
    if (panel.note.textContent !== note) panel.note.textContent = note;
    panel.note.hidden = !panel.note.textContent;
    // Câu hỏi credit chỉ còn đúng với model đã hỏi.
    if (panel.confirm && (off || model.id !== panel.asked)) panel.confirm.hidden = true;
    panel.send.disabled = off || sending.has(panel.kind) || Boolean(panel.confirm && !panel.confirm.hidden);
    if (model) panel.onModel?.(model.id);
  }

  const field = (label, control, hint) =>
    el("label", { class: "try-field" }, el("span", { class: "label" }, label), control, hint && el("small", { class: "soft" }, hint));
  const area = (rows, props) => el("textarea", { rows, class: "field", ...props });
  const options = (values, first) =>
    [first && el("option", { value: "" }, first), ...values.map((v) => el("option", { value: v }, v))];
  const pickFile = (accept) => el("input", { type: "file", accept, class: "field" });

  function buildPanel(key) {
    const panel = { kind: key };
    panel.select = el("select", { class: "field", onchange: () => sync(panel) });
    panel.pick = field("Model", panel.select);
    panel.few = el("div", { class: "seg", role: "group", "aria-label": "Model" });
    panel.note = el("p", { class: "try-note warn", role: "status" });
    panel.problem = el("p", { class: "bad", role: "alert", hidden: true });
    panel.send = el("button", { type: "submit", class: "btn go" }, SEND[key]);
    panel.actions = el("div", { class: "row" }, panel.send);
    const body = FORMS[key](panel);
    panel.node = el("form", {
      class: "try-panel", noValidate: true, dataset: { kind: key },
      onsubmit: (event) => { event.preventDefault(); submit(panel); },
    }, panel.few, panel.pick, panel.note, key === "chat" ? body : [body, panel.problem, panel.actions], panel.confirm);
    return panel;
  }

  function submit(panel) {
    if (panel.send.disabled) return;
    panel.problem.hidden = true;
    try {
      panel.run(modelOf(panel).id);
    } catch (error) {
      panel.problem.textContent = error.message;
      panel.problem.hidden = false;
    }
  }

  // Khoá nút từ lúc bấm tới khi có trả lời: một lần bấm, một yêu cầu.
  async function locked(panel, work) {
    sending.add(panel.kind);
    sync(panel);
    try {
      await work();
    } finally {
      sending.delete(panel.kind);
      sync(panel);
    }
  }

  const required = (control, message) => {
    const value = control.value.trim();
    if (!value) throw new Error(message);
    return value;
  };

  const FORMS = {
    chat(panel) {
      let history = [];
      let stopper;
      const log = el("div", { class: "talk", role: "log", "aria-label": "Cuộc trò chuyện" });
      const state = el("p", { class: "soft", role: "status" });
      const input = el("textarea", {
        rows: 1, "aria-label": "Tin nhắn", placeholder: "Nhập tin nhắn", title: "Enter để gửi, Shift + Enter để xuống dòng",
        onkeydown: (e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(panel); }
        },
      });
      const stopButton = el("button", { type: "button", class: "btn del", hidden: true, onclick: () => stopper.abort() }, "Dừng");
      const fresh = el("button", {
        type: "button", class: "btn", hidden: true,
        onclick: () => { stopper?.abort(); history = []; log.replaceChildren(); state.textContent = ""; panel.problem.hidden = true; fresh.hidden = true; input.focus(); },
      }, "Cuộc trò chuyện mới");

      panel.run = (model) => {
        const question = required(input, "Hãy nhập câu hỏi.");
        const turn = [...history, { role: "user", content: question }];
        const answer = el("p", { class: "it try-text" });
        const mine = [el("p", { class: "me try-text" }, el("span", { class: "hush" }, "Bạn: "), question), answer];
        log.append(...mine);
        const loading = modelOf(panel)?.status === "loadable";
        const started = Date.now();
        let where = "";
        input.value = "";
        fresh.hidden = false;
        state.textContent = loading ? "Đang nạp model, lần đầu có thể lâu…" : "Đang trả lời…";
        state.scrollIntoView({ block: "nearest" });
        stopper = new AbortController();
        const { signal } = stopper;
        const here = history;
        stopButton.hidden = false;
        locked(panel, async () => {
          let finished = false;
          let cut = false;
          let failure = "";
          try {
            const res = await ctx.api("/v1/chat/completions", {
              method: "POST", signal: AbortSignal.any([signal, life.signal]),
              headers: { "Content-Type": "application/json", "X-9Router-Token-Saver": "off" },
              body: JSON.stringify(chatBody(model, turn)),
            });
            if (!res.ok) failure = await httpError(res, ctx.models().find((m) => m.id === model));
            else {
              where = ctx.machine(res.headers.get("X-AI-Machine"));
              const reader = res.body.getReader();
              const decoder = new TextDecoder();
              const parser = sseParser((data) => {
                if (finished || failure) return;
                const event = chatEvent(data);
                if (event.error !== undefined) failure = `Lỗi giữa chừng: ${event.error || "không có thông báo"}`;
                if (event.text) {
                  // Chỉ cuộn theo khi người đọc đang ở cuối.
                  const atEnd = panel.node.getBoundingClientRect().bottom < innerHeight + 40;
                  if (loading && !answer.firstChild) state.textContent = "Đang trả lời…";
                  answer.append(event.text);
                  if (atEnd) panel.node.scrollIntoView({ block: "end" });
                }
                if (event.done) finished = true;
                if (event.cut) cut = true;
              });
              while (!finished && !failure) {
                const { value, done } = await reader.read();
                if (done) { parser.flush(); break; }
                parser.push(decoder.decode(value, { stream: true }));
              }
              reader.cancel().catch(() => {});
              if (!finished && !failure) failure = "Kết nối đóng trước khi trả lời xong: câu trả lời bị cắt.";
            }
          } catch (error) {
            if (!signal.aborted) failure = `Mất kết nối: ${error.message}. Trang không tự gửi lại.`;
          }
          stopButton.hidden = true;
          if (life.signal.aborted || history !== here) return; // đã đăng xuất hoặc đã mở cuộc mới
          const text = answer.textContent;
          if (text && !failure) history = [...turn, { role: "assistant", content: text }];
          const outcome = chatOutcome(text, cut);
          // Không trọn vẹn: để câu hỏi trong ô nhập cho người dùng tự gửi lại. Không có chữ thì bỏ lượt khỏi khung.
          if (!input.value && (!text || (!failure && !signal.aborted && !outcome.ok))) {
            input.value = question;
            if (!text) mine.forEach((node) => node.remove());
          }
          fresh.hidden = !log.firstChild;
          state.textContent = failure ? "" : signal.aborted ? "Đã dừng." : !outcome.ok ? outcome.message
            : `${model}${where ? ` trên ${where}` : ""}, trả lời trong ${decimal(Math.round((Date.now() - started) / 100) / 10)} giây`;
          if (failure) fail(panel.problem, failure);
        });
      };
      return [log, state, panel.problem, el("div", { class: "paste ask" }, input, panel.send), el("div", { class: "row try-more" }, stopButton, fresh)];
    },

    image(panel) {
      const prompt = area(3);
      const ratio = el("select", { class: "field" }, options(IMAGE_RATIOS, "Mặc định"));
      const ratioField = field("Tỉ lệ khung hình", ratio);
      const warn = el("p", { class: "soft" }, "Giữ trang này mở tới khi có ảnh: tải lại trang là mất kết quả.");
      panel.onModel = (id) => {
        ratioField.hidden = !takesRatio(id);
        warn.hidden = id.startsWith("muse-");
        prompt.maxLength = id.startsWith("flow-") ? 15000 : 100000;
      };
      panel.run = (model) => {
        const text = required(prompt, "Hãy mô tả ảnh cần tạo.");
        const { path, body } = imageRequest(model, text, ratio.value);
        const card = newCard("image", model, text);
        if (model.startsWith("flow-")) card.say("Đang chờ tới lượt hoặc đang tạo trên Google Flow…");
        locked(panel, () => path === "/v1/images/tasks"
          ? createTask(card, "image", model, text, path, body)
          : direct(card, path, json(body), (out) => showImage(card, out)));
      };
      return [field("Mô tả ảnh", prompt), ratioField, warn];
    },

    video(panel) {
      const prompt = area(3);
      const seconds = el("input", { type: "number", class: "field", inputMode: "numeric" });
      const ratio = el("select", { class: "field" });
      const resolution = el("select", { class: "field" });
      const secondsHint = el("span", { class: "soft" });
      const secondsField = field("Thời lượng (giây)", seconds);
      secondsField.append(secondsHint);
      const ratioField = field("Tỉ lệ khung hình", ratio);
      const resolutionField = field("Độ phân giải", resolution);
      let shown = "";
      panel.onModel = (id) => {
        if (id === shown) return;
        shown = id;
        const limits = videoLimits(id);
        secondsField.hidden = ratioField.hidden = !limits;
        resolutionField.hidden = !limits?.resolutions.length;
        prompt.maxLength = id.startsWith("flow-") ? 15000 : 100000;
        if (!limits) return;
        Object.assign(seconds, { min: limits.min, max: limits.max, value: limits.duration });
        secondsHint.textContent = `Từ ${limits.min} tới ${limits.max} giây.`;
        ratio.replaceChildren(...options(limits.ratios).filter(Boolean));
        resolution.replaceChildren(...options(limits.resolutions).filter(Boolean));
      };
      const build = (model) =>
        videoRequest(model, required(prompt, "Hãy mô tả video cần tạo."), seconds.value, ratio.value, resolution.value);
      const send = (model) => {
        const body = build(model);
        const card = newCard("video", model, body.prompt);
        locked(panel, () => createTask(card, "video", model, body.prompt, "/v1/videos", body));
      };
      const close = () => { panel.confirm.hidden = true; sync(panel); };
      const cancel = el("button", { type: "button", class: "btn", onclick: () => { close(); panel.send.focus(); } }, "Thôi, không tạo");
      panel.confirm = el("div", { class: "say try-confirm", hidden: true, role: "group", "aria-label": "Xác nhận dùng credit" },
        el("p", null, "Video này dùng credit Google Flow của chủ hub. Mỗi lần gửi là một video mới và mất credit lần nữa, không huỷ được."),
        el("div", { class: "row" },
          el("button", {
            type: "button", class: "btn go",
            onclick: () => {
              if (panel.confirm.hidden) return;
              panel.confirm.hidden = true;
              try { send(panel.select.value); } catch (error) { sync(panel); panel.problem.textContent = error.message; panel.problem.hidden = false; }
            },
          }, "Dùng credit và tạo video"),
          cancel));
      panel.run = (model) => {
        if (!model.startsWith("flow-")) return send(model);
        build(model); // báo lỗi nhập trước khi hỏi
        panel.asked = model;
        panel.confirm.hidden = false;
        sync(panel);
        cancel.focus();
      };
      return [field("Mô tả video", prompt), el("div", { class: "try-few" }, secondsField, ratioField, resolutionField)];
    },

    stt(panel) {
      const file = pickFile("audio/*,video/*");
      panel.run = (model) => {
        const picked = file.files[0];
        if (!picked) throw new Error("Hãy chọn file âm thanh.");
        if (picked.size > 150 * MB) throw new Error("File lớn hơn 150 MB. Hãy cắt hoặc nén nhỏ lại.");
        const form = new FormData();
        form.append("file", picked);
        form.append("model", model);
        const card = newCard("stt", model, picked.name);
        locked(panel, () => direct(card, "/v1/audio/transcriptions", { method: "POST", body: form }, (out) => {
          card.body.append(el("div", { class: "try-text" }, String(out.text || "(không nghe được lời nào)")));
        }));
      };
      return field("File âm thanh", file, "Trả về toàn bộ lời, không có mốc thời gian.");
    },

    local(panel) {
      const file = pickFile(AUDIO_SUFFIXES.join(","));
      const labels = area(4);
      const question = area(2, { value: "Describe this music: genre, mood, tempo in BPM, key and instruments." });
      const labelsField = field("Nhãn, mỗi dòng một nhãn", labels, "Nên viết tiếng Anh. Để trống thì dùng 24 từ chỉ tâm trạng có sẵn.");
      const questionField = field("Câu hỏi bằng tiếng Anh", question, "Hỏi tiếng Việt thì câu trả lời lẫn tiếng Trung.");
      panel.onModel = (id) => {
        labelsField.hidden = id !== "clap-mood";
        questionField.hidden = id !== "moss-music";
      };
      panel.run = (model) => {
        const picked = file.files[0];
        if (!picked) throw new Error("Hãy chọn file nhạc.");
        const problem = audioFileProblem(model, picked.name, picked.size);
        if (problem) throw new Error(problem);
        const input = musicInput(model, model === "moss-music" ? question.value : labels.value);
        const card = newCard("music", model, picked.name);
        locked(panel, async () => {
          card.say("Đang gửi file…");
          const sent = await create(card, `/v1/files?name=${encodeURIComponent(picked.name)}`, { method: "POST", body: picked });
          if (!sent) return;
          const short = String(input.prompt || input.labels?.join(", ") || "").slice(0, 80);
          await createTask(card, "music", model, short, "/v1/jobs", { model, file: sent.id, input });
        });
      };
      return [field("File nhạc", file, "Tối đa 200 MB. WAV, MP3 và FLAC dùng được với mọi model."), labelsField, questionField];
    },

    decision(panel) {
      const content = area(4);
      const question = area(2);
      const choices = area(3);
      panel.run = (model) => {
        const body = decisionRequest(content.value, question.value, choices.value);
        const card = newCard("decision", model, body.questions.q.instructions);
        card.say("Đang hỏi. Nếu D3 đang tắt, lần đầu chờ tới 2 phút.");
        locked(panel, () => direct(card, "/v1/systemone", json(body), (out) => {
          const answer = out.answers?.q;
          if (!answer || answer.error) return card.body.append(el("p", { class: "bad" }, answer?.error || "Hub không trả câu trả lời."));
          card.body.append(rowList(decisionRows(answer).map((r) => ({ name: r.name, value: percent(r.value), bar: r.value }))), details(out));
        }));
      };
      return [
        field("Nội dung cần đọc", content, "Có thể để trống."),
        field("Câu hỏi", question),
        field("Lựa chọn, mỗi dòng một lựa chọn", choices, "Để trống để hỏi có hay không."),
      ];
    },
  };

  // ---------- thẻ kết quả ----------

  function newCard(type, model, prompt, started = Date.now()) {
    const status = el("p", { role: "status", class: "try-status" });
    const clock = el("p", { class: "soft" });
    const body = el("div", { class: "try-body" });
    const node = el("article", { class: "try-card", dataset: { type } },
      el("div", { class: "row" }, el("span", { class: `tag ${tone({ music: "local" }[type] || type)}` }), el("h2", null, `${TITLE[type]}: ${model}`)),
      prompt && el("p", { class: "soft try-text" }, prompt.length > 160 ? prompt.slice(0, 160) + "…" : prompt),
      status, clock, body);
    results.prepend(node);
    const tick = () => { clock.textContent = `Đã ${duration(Date.now() - started)}`; };
    const timer = setInterval(tick, 1000);
    const signal = life.signal;
    signal.addEventListener("abort", () => clearInterval(timer));
    tick();
    const say = (text, bad) => {
      if (status.textContent !== text) status.textContent = text;
      status.className = bad ? "try-status bad" : "try-status";
    };
    say("Đang chờ hub trả lời…");
    return {
      node, body, say, model,
      end(text, bad) { clearInterval(timer); clock.textContent = `Mất ${duration(Date.now() - started)}`; say(text, bad); },
      done(more) {
        clearInterval(timer);
        clock.remove();
        say(["Xong", `mất ${duration(Date.now() - started)}`, more].filter(Boolean).join(", ") + ".");
      },
    };
  }

  function fail(target, message) {
    if (target.say) target.end(message, true);
    else { target.textContent = message; target.hidden = false; }
    ctx.failed();
  }

  const httpError = async (res, model, flow) =>
    errorText(res.status, await res.text().catch(() => ""), res.headers.get("Retry-After"), model && ctx.asleep(model, true), flow);

  const json = (body) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  // Yêu cầu tạo nội dung: gửi đúng một lần, không bao giờ tự gửi lại.
  async function create(card, path, init) {
    const signal = life.signal;
    try {
      const res = await ctx.api(path, { ...init, signal });
      if (!res.ok) return void fail(card, await httpError(res, null, card.model.startsWith("flow-")));
      return await res.json();
    } catch (error) {
      if (!signal.aborted)
        fail(card, `Mất kết nối: ${error.message}. Yêu cầu có thể đã tới hub; trang không tự gửi lại.`);
    }
  }

  async function direct(card, path, init, render) {
    const out = await create(card, path, init);
    if (!out) return;
    card.done();
    render(out);
  }

  async function createTask(card, type, model, prompt, path, body) {
    const signal = life.signal;
    const out = await create(card, path, json(body));
    if (!out || signal.aborted) return;
    if (!out.id) return fail(card, "Hub không trả mã tác vụ.");
    const entry = { id: String(out.id), kind: type, model, start: Date.now(), prompt: prompt.slice(0, 80) };
    save([...saved().filter((e) => e.id !== entry.id), entry]);
    watch(entry, card, out);
  }

  const saved = () => {
    try { return readPending(localStorage.getItem(PENDING)); } catch { return []; }
  };
  const save = (list) => {
    try { localStorage.setItem(PENDING, JSON.stringify(list)); } catch { /* bộ nhớ bị chặn hoặc đầy */ }
  };
  const forget = (id) => save(saved().filter((e) => e.id !== id));

  // Chờ tới lượt hỏi. Thẻ đang ẩn thì chờ tới khi được xem lại, rồi hỏi ngay.
  const nextTurn = (ms, signal) => new Promise((resolve) => {
    let timer;
    const done = () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", changed);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const changed = () => (document.hidden ? clearTimeout(timer) : done());
    document.addEventListener("visibilitychange", changed);
    signal.addEventListener("abort", done);
    if (!document.hidden) timer = setTimeout(done, ms);
  });

  async function watch(entry, card, first) {
    const { path, every } = POLL[entry.kind];
    const signal = life.signal;
    const busy = (job) => card.say(entry.kind === "music" ? queueText(job) || "Đang chờ hoặc đang chạy trên máy…"
      : job.status === "queued" ? "Đang xếp hàng…" : "Đang tạo…");
    watching.add(entry.id);
    busy({ ...first, status: "queued" });
    while (!signal.aborted) {
      await nextTurn(every, signal);
      if (signal.aborted) return;
      let res, out, message;
      try {
        res = await ctx.api(path + encodeURIComponent(entry.id), { signal });
        if (res.ok) out = await res.json();
        else message = await httpError(res);
      } catch {
        if (!signal.aborted) card.say("Mất kết nối tới hub, đang thử lại…");
        continue;
      }
      if (res.status === 404) {
        forget(entry.id);
        return card.end("Kết quả đã hết hạn: hub không còn tác vụ này.", true);
      }
      if (!res.ok && (res.status >= 500 || res.status === 429)) card.say(`${message} Đang hỏi lại…`, true);
      else if (!res.ok || out.status === "failed") {
        forget(entry.id);
        return fail(card, message || (entry.model.startsWith("flow-") && flowText(out.reason, errorMessage(out))) || ENDS[out.reason] || `Không thành công: ${errorMessage(out) || "hub không nói lý do"}`);
      } else if (out.status === "completed") {
        card.done(entry.kind === "music" &&
          `máy ${ctx.machine(out.machine_id, out.machine) || "không rõ"}${typeof out.seconds === "number" ? ` xử lý ${duration(out.seconds * 1000)}` : ""}`);
        ({ image: showImage, video: showVideo, music: showMusic })[entry.kind](card, out);
        return forgetWhenSeen(entry.id, card.node);
      } else busy(out);
    }
  }

  // Chỉ quên khi kết quả đã thật sự hiện trước mắt, để tải lại trang không mất.
  function forgetWhenSeen(id, node) {
    const seen = new IntersectionObserver(([item]) => {
      if (!item.isIntersecting || document.hidden) return;
      seen.disconnect();
      forget(id);
    });
    seen.observe(node);
    life.signal.addEventListener("abort", () => seen.disconnect());
  }

  function resume() {
    for (const entry of saved()) {
      if (watching.has(entry.id)) continue;
      watch(entry, newCard(entry.kind, String(entry.model), String(entry.prompt || ""), Number(entry.start) || Date.now()));
    }
  }

  const link = (url) => el("p", { class: "try-text" }, "Hub trả một link không thuộc hub nên trang không mở: ", String(url));
  const download = (src, name) => el("a", { class: "btn", href: src, download: name }, "Tải về");

  function showImage(card, out) {
    const item = out.data?.[0] || {};
    const url = item.url || out.url;
    const path = mediaPath(url, location.origin);
    const image = path ? { src: path, ext: path.split(".").pop() } : imageData(item.b64_json);
    if (!image) return card.body.append(url ? link(url) : el("p", { class: "bad" }, "Hub không trả ảnh."));
    card.body.append(el("img", { class: "try-media", src: image.src, alt: "Ảnh vừa tạo" }), download(image.src, `ai-hub-anh.${image.ext}`));
  }

  function showVideo(card, out) {
    const url = out.url || out.data?.[0]?.url;
    const path = mediaPath(url, location.origin);
    if (!path) return card.body.append(url ? link(url) : el("p", { class: "bad" }, "Hub không trả video."));
    card.body.append(el("video", { class: "try-media", src: path, controls: true, preload: "metadata" }), download(path, "ai-hub-video.mp4"));
  }

  const details = (value) => el("details", null, el("summary", null, "Toàn bộ kết quả (JSON)"),
    el("pre", { class: "mono try-json" }, JSON.stringify(value, null, 2)));

  const rowList = (rows) => el("ul", { class: "try-rows" }, rows.map((r) => el("li", null,
    el("span", { class: "try-name" }, r.name), el("strong", null, r.value),
    r.bar !== undefined && el("progress", { max: 1, value: r.bar, "aria-label": r.name }),
    r.note && el("span", { class: "soft" }, r.note))));

  function showMusic(card, out) {
    const { rows, text } = musicSummary(card.model, out.result);
    card.body.append(...[
      text && el("div", { class: "try-text" }, text),
      text && el("p", { class: "soft" }, "Model có thể nói sai rất chắc chắn (nhịp, hợp âm). Đừng dùng số của nó như số đo."),
      rows.length && rowList(rows),
      rows.length && el("p", { class: "soft" }, "Điểm dùng để so các bài với nhau, không phải điểm tuyệt đối."),
      details(out.result),
    ].filter(Boolean));
  }

  const update = () => {
    start();
    const first = Object.keys(KINDS).find((k) => models(k).length);
    if (!picked && first && !models(kind).length) show(first);
    for (const panel of panels.values()) refresh(panel);
    frame();
    resume();
  };
  update();

  return {
    select(modelId) {
      start();
      const model = ctx.models().find((m) => m.id === modelId);
      if (model && Object.hasOwn(KINDS, model.kind)) {
        picked = true;
        show(model.kind);
        refresh(panels.get(model.kind), modelId);
      }
      resume();
    },
    update,
    stop(forgetPending) {
      life?.abort();
      root.replaceChildren();
      if (forgetPending) try { localStorage.removeItem(PENDING); } catch { /* bộ nhớ bị chặn */ }
    },
  };
}
