// "Cài model": from a pasted link to a model on a machine, and moving and removing it (GET /v1/admin/models and its kin).
import { $, about, button, drawRail, el, gb, icon, paint, rail, reasonOf, size, under } from "./lib.js";

const FEW = 6; // up to this many versions are buttons, more are a list
const REFUSED = {
  bad_source: "Đây không phải link model của Hugging Face. Chép lại link trên trang của model, hoặc gõ tên dạng tác-giả/tên-model.",
  repo_not_found: "Không có model công khai nào ở link này: link sai, hoặc model để riêng tư.",
  unsafe_file: "Model này có tên file không an toàn nên hub từ chối.",
  hf_unreachable: "Hugging Face hoặc mạng của máy chủ không trả lời. Hub vẫn chạy, thử lại sau ít phút.",
  hf_rate_limited: "Hugging Face đang giới hạn số lần hỏi. Thử lại sau ít phút.",
  hub_unreachable: "Hub chưa trả lời. Thử lại sau ít giây.",
  unsupported: "Hub không cài được model này.",
  name_taken: "Đã có model mang tên này. Đặt tên khác.",
  bad_name: "Tên chỉ gồm chữ thường a-z, số và dấu gạch ngang, tối đa 48 ký tự, không bắt đầu bằng muse- hay flow-.",
  no_machine: "Không máy nào còn đủ chỗ. Bảng dưới đây vừa được xem lại.",
  not_eligible: ({ machine }) => (machine ? `${machine.name} không nhận được model này. ${lacks(machine)}` : "Máy đó không còn trong hub."),
  changed: "Model vừa được đổi từ nơi khác nên chưa có gì xảy ra.",
  no_such_model: "Model này đã được gỡ từ nơi khác.",
  not_failed: "Model này không còn hỏng nữa.",
  old_worker: ({ machines }) => `Cập nhật ứng dụng AI Hub trên ${(machines || []).join(", ")} trước.`,
  jobs_waiting: "Còn việc đang chờ model này. Chờ chạy xong rồi thử lại.",
  not_saved: "Token không đúng dạng. Chép lại token từ trang của Hugging Face.",
};
const LICENSES = {
  missing: "Tác giả không ghi giấy phép: chưa rõ bạn được dùng model vào việc gì.",
  non_commercial: "Chỉ được dùng phi thương mại, hoặc một phần trọng số chỉ được dùng phi thương mại.",
  custom: "Giấy phép riêng: đọc điều kiện trên trang của model trước khi dùng.",
};
const memory = (row) => (row.cpu ? " RAM" : " bộ nhớ"); // of the card, or what a Mac shares with it
const LACKS = {
  offline: () => "Đang tắt hoặc mất liên lạc.",
  pair_again: () => "Cần ghép lại máy này với hub.",
  old_worker: () => "Cần cập nhật ứng dụng AI Hub trên máy này.",
  duplicate_machine: () => "Trùng mã với một máy khác.",
  installs_off: () => "Máy này đang tắt nhận cài model.",
  gpu_type: () => "Không có loại card đồ hoạ model này cần.",
  vram: (r) => `Thiếu ${gb(r.need_mb - r.have_mb)}${memory(r)}: cần ${gb(r.need_mb)}, có ${gb(r.have_mb)}.`,
  disk: (r) => `Ổ đĩa còn thiếu ${gb(r.need_mb - r.have_mb)}: cần ${gb(r.need_mb)}, còn trống ${gb(r.have_mb)}.`,
};
const lacks = (row) => LACKS[row.reason]?.(row) || "Máy này không đủ điều kiện.";
const WHY = {
  only_eligible: "là máy duy nhất đủ điều kiện", least_assigned: "đang dành ít bộ nhớ cho model khác nhất",
  most_free_disk: "còn trống nhiều ổ đĩa nhất", first_id: "ngang các máy khác",
};
const FAILED = {
  gated: "cần xin quyền trên trang của model, rồi lưu token Hugging Face",
  gone: "file không còn trên Hugging Face",
  hash_mismatch: "file tải về không khớp với bản Hugging Face công bố nên đã bị xoá",
  unsafe_file: "model có tên file không an toàn",
  network: "không tải được vì lỗi mạng",
  tool: "không tải hoặc mở được bộ chạy model",
  env: "không dựng được môi trường chạy",
  load_failed: "model không nạp lên được",
  test_failed: "model đã nạp nhưng không trả lời lần chạy thử",
};

// ---- words, also for the tests in node ----

/** What went wrong with an install, as the end of "Cài hỏng: ". */
export function whyFailed(error, machine) {
  const numbers = [...String(error?.message || "").matchAll(/(\d+) MB/g)].map((m) => Number(m[1]));
  if (error?.code === "disk_full") return `ổ đĩa của ${machine} còn thiếu ${numbers.length ? gb(numbers[0]) : "chỗ"}`;
  if (error?.code === "out_of_memory") return `${machine} không đủ bộ nhớ${numbers.length > 1 ? `: cần ${gb(numbers[0])}, còn ${gb(numbers[1])}` : ""}`;
  return FAILED[error?.code] || "máy không nói rõ lý do";
}

/** One install, or the new half of a move, in one sentence. left: seconds, if known. */
export function progressText({ state, machine, bytes_done: done, bytes_total: total, runner_bytes: runner, error }, { left } = {}) {
  const on = machine.name;
  if (state === "ready") return `Sẵn sàng trên ${on}.`;
  if (state === "failed") return `Cài hỏng: ${whyFailed(error, on)}.`;
  if (!machine.online) return `${on} đang tắt. Bật máy đó lại là cài tiếp.`;
  if (state === "downloading") {
    if (error) return `Mạng đang lỗi, ${on} tự thử lại. Đã tải ${percent(done, total)}%.`;
    const what = done < runner ? "Đang tải bộ chạy model" : "Đang tải";
    return `${what} ${percent(done, total)}% (${size(done)} / ${size(total)}) trên ${on}${left ? `, còn khoảng ${about(left)}` : ""}`;
  }
  if (state === "preparing") return `Đang chuẩn bị trên ${on}…`;
  if (state === "testing") return error ? `Đang chờ ${on} trống bộ nhớ để chạy thử…` : `Đang chạy thử trên ${on}…`;
  return `Đang chờ ${on} bắt đầu…`;
}

const ended = (text) => (/[.…]$/.test(text) ? text : `${text}.`);
export const percent = (done, total) => (total ? Math.min(100, Math.floor((done / total) * 100)) : 0);

/** The name the hub gives a file, as hub/hf.py does. */
export const nameOf = (file) => file.split("/").pop().replace(/(-\d{5}-of-\d{5})?\.gguf$/i, "").toLowerCase()
  .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48).replace(/-+$/, "");

/** How a version fits a machine: {ok, text, beside: goes next to what is loaded now}. */
export function fitOf(row, vram, free) {
  if (!row.eligible) return { ok: false, beside: false, text: lacks(row) };
  if (row.cpu) return { ok: true, beside: true, text: "Vừa, nhưng chạy bằng CPU nên chậm hơn nhiều" };
  if (typeof free !== "number") return { ok: true, beside: true, text: "Vừa" };
  const beside = free >= vram;
  return { ok: true, beside, text: beside ? "Vừa, chạy cùng lúc với model đang có" : "Vừa, nhưng phải thay phiên với model đang có" };
}

export function mountInstall(ctx) {
  const { state, api } = ctx;
  const { node: dialog, open, fill, closer } = ctx.dialog;
  const speed = new Map(); // install id and machine -> [when, bytes] of the first look at this download
  let seen = null; // what inspect said, while the chooser is open
  let source = "";
  let quant = null; // file of the chosen version
  let to = ""; // id of the chosen machine
  let asking = null; // the look that runs: its AbortController
  let sending = false;
  let trouble = ""; // about the box or the chooser
  let token = ""; // typed, not sent yet
  let rename = null; // a name typed because the first one was taken

  const list = () => state.installs?.models || [];
  const find = (name) => list().find((m) => m.name === name);
  const json = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const path = (name) => `/v1/admin/models/${encodeURIComponent(name)}`;
  const label = (id, name) => ctx.machines().find((m) => m.id === id)?.label || name;
  const titled = (half) => ({ ...half, machine: { ...half.machine, name: label(half.machine.id, half.machine.name) } });
  const bytesOf = (m) => m.bytes_total - m.runner_bytes; // of the model alone

  /** Every new list goes through here, before it is shown. */
  function heard(models) {
    for (const m of models) {
      for (const half of [m, m.move]) {
        if (!half) continue;
        const id = `${m.install_id} ${half.machine.id}`;
        if (half.state !== "downloading" || half.error) speed.delete(id);
        else if (!speed.has(id)) speed.set(id, [Date.now(), half.bytes_done]);
      }
    }
  }

  function secondsLeft(m, half) {
    const [when, bytes] = speed.get(`${m.install_id} ${half.machine.id}`) || [];
    const took = (Date.now() - when) / 1000;
    return took > 5 && half.bytes_done > bytes ? ((half.bytes_total - half.bytes_done) * took) / (half.bytes_done - bytes) : 0;
  }

  // ---- the box for a link ----

  $("paste").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("source").value.trim();
    if (text) look(text);
    else $("source").focus();
  });

  async function look(text) {
    asking?.abort();
    const mine = asking = new AbortController();
    source = text;
    say("");
    waiting(true);
    let found = null;
    try {
      const res = await api("/v1/admin/models/inspect", { ...json("POST", { source: text }), signal: AbortSignal.any([mine.signal, AbortSignal.timeout(25000)]) });
      if (asking !== mine) return;
      if (res.ok) found = await res.json();
      else trouble = (await reasonOf(res, REFUSED)).text;
    } catch {
      if (asking !== mine) return;
      trouble = "Không liên lạc được với AI Hub. Thử lại sau ít giây.";
    }
    if (asking !== mine) return;
    asking = null;
    waiting(false);
    if (!found) return say(trouble);
    seen = found;
    rename = null;
    quant = (found.options.find((o) => o.selected) || found.options[0])?.file ?? null;
    to = version()?.suggested_machine || "";
    ctx.render();
    scrollTo(0, 0);
    $("place").querySelector("h1").focus({ preventScroll: true });
  }

  function waiting(on) {
    $("look").disabled = on;
    $("look").textContent = on ? "Đang xem…" : "Xem model";
    $("look-state").textContent = on ? "Đang hỏi Hugging Face, chưa tải gì cả…" : "";
  }

  function say(text) {
    trouble = text;
    $("look-problem").textContent = text;
    if (seen) ctx.render();
  }

  // ---- which version, on which machine ----

  const version = () => seen?.options.find((o) => o.file === quant);

  function leave(focus = true) {
    seen = null;
    say("");
    ctx.render();
    if (focus) $("source").focus();
  }

  const titleOf = () => seen.repo.split("/")[1].replace(/[-_.]?gguf$/i, "");

  function chooser() {
    const title = titleOf();
    const { license } = seen;
    const option = version();
    const lead = [seen.author && `Của ${seen.author}`, license.id ? `giấy phép ${license.id}` : "không ghi giấy phép",
      { chat: "dùng để chat", embedding: "dùng để tạo embedding" }[seen.kind]].filter(Boolean).join(", ");
    const page = el("a", { href: license.url, target: "_blank", rel: "noopener noreferrer" }, "Trang của model");
    const back = button("Bỏ", () => leave(), { dataset: { f: "back" } });
    const problem = el("p", { class: "bad", role: "alert" }, trouble);
    if (seen.unsupported || !option) return [
      el("h1", { tabIndex: -1 }, `${title} chưa cài được`), el("p", { class: "lead" }, `${lead}. `, page),
      el("div", { class: "say" }, icon("warn"), el("div", { class: "grow" }, el("p", null, unsupported()))),
      seen.gguf_repos.length > 0 && el("section", null, el("h2", null, "Bản GGUF của model này"), el("ul", { class: "list" },
        seen.gguf_repos.map((repo) => el("li", null, el("div", { class: "grow" }, el("h3", null, repo)),
          button("Xem", () => look(repo), { dataset: { f: `see ${repo}` }, disabled: Boolean(asking), "aria-label": `Xem ${repo}` }))))),
      problem, el("p", { class: "row after" }, back),
    ];
    const rows = shelfFor(option);
    const chosen = rows.find(({ row }) => row.id === to && row.eligible);
    const best = rows.find(({ row }) => row.id === option.suggested_machine);
    return [
      el("h1", { tabIndex: -1 }, `Đặt ${title} vào máy nào?`),
      el("p", { class: "lead" }, `${lead}. Chưa tải gì cả. `, page),
      !seen.access && access(),
      seen.options.length > 1 && [versions(), el("p", { class: "soft hint" }, el("small", null, "Bản lớn hơn trả lời tốt hơn một chút, nhưng tải lâu và cần nhiều bộ nhớ hơn."))],
      rows.length ? el("div", { class: "shelf places", role: "radiogroup", "aria-label": "Máy", vars: { "--s": scale(rows, option.vram_mb) } }, rows.map((r) => place(r, option)))
        : el("p", { class: "soft after" }, "Hub chưa có máy nào để chạy model. Bấm “Mời máy” để thêm một máy."),
      best && el("p", { class: "soft after" }, el("small", null, `Hub chọn ${best.m.label} vì máy này ${WHY[option.why] || "đủ điều kiện"}.`)),
      rows.length > 0 && !best && el("p", { class: "bad after" }, "Không máy nào đủ chỗ cho bản này."),
      rename !== null && el("div", { class: "after" }, el("label", { class: "label", htmlFor: "new-name" }, "Tên để gọi model"),
        el("input", { class: "field", id: "new-name", value: rename, maxLength: 48, autocomplete: "off", spellcheck: false, dataset: { f: "name" }, oninput: (e) => { rename = e.target.value; } })),
      license.warning && el("div", { class: "say" }, icon("warn"), el("p", { class: "grow" }, LICENSES[license.warning] || `Giấy phép: ${license.warning}.`)),
      problem,
      el("div", { class: "row after" },
        button(sending ? "Đang gửi…" : chosen ? `Cài vào ${chosen.m.label}, tải ${size(option.download_bytes)}` : "Chọn một máy để cài", install,
          { class: "go", disabled: !chosen || sending || !seen.access, dataset: { f: "install" } }),
        back, el("small", { class: "soft" }, "Chỉ cài model từ nguồn bạn tin.")),
    ];
  }

  function unsupported() {
    const { reason, type } = seen.unsupported || {};
    if (reason === "use_gguf") return "Dạng gốc của model này chưa chạy được. Chọn một bản GGUF của nó ở dưới.";
    if (reason === "needs_code") return `Model này${type ? ` (loại ${type})` : ""} cần chạy code của tác giả. Hub không bao giờ chạy code lấy từ một link.`;
    return type ? `Đây là model loại ${type}. Hub chưa hỗ trợ loại này.` : "Hub chưa có cách chạy model này.";
  }

  /** The machines of a version with what /v1/machines says about them. */
  function shelfFor(option) {
    const known = ctx.machines();
    return option.machines.map((row) => {
      const m = known.find((x) => x.id === row.id) || { id: row.id, name: row.name, label: row.name, online: false, gpu: null, models: [] };
      // without a card half of the RAM is what a model may take
      return { row, m: row.cpu ? { ...m, gpu: m.ram_mb ? { name: "", total_mb: Math.floor(m.ram_mb / 2) } : null, models: [] } : m };
    });
  }

  const scale = (rows, vram) => Math.max(vram, ...rows.map(({ m }) => m.gpu?.total_mb || 0)) * 1.04;

  function place({ row, m }, option) {
    const total = m.gpu?.total_mb;
    const free = m.gpu?.free_mb;
    const fit = fitOf(row, option.vram_mb, free);
    const { blocks, other, rest } = rail(m);
    const used = fit.ok && fit.beside ? (blocks.reduce((n, b) => n + b.share, 0) + other) * (total || 0) : 0;
    const block = el("div", { class: `bl new ${row.reason === "vram" ? "over" : ""}`, vars: { "--x": used, "--n": option.vram_mb } },
      el("span", null, el("span", null, titleOf()), el("small", null, // what has no room is left out, the last first
        el("span", null, `cần ${gb(option.vram_mb)}`), el("span", null, memory(row).trim()), option.quant && el("span", null, `(${option.quant})`))));
    const below = el("div", { class: "under" });
    const tight = (cut, rested, needed) => below.replaceChildren(...under([
      [titleOf(), needed && `cần ${gb(option.vram_mb)}${memory(row)}`],
      ...(fit.ok && fit.beside ? [["Đã nạp", cut.map((b) => `${b.name} ${gb(b.vram_mb)}`).join(", ")], [rest, rested && gb(other * total)]] : [])]));
    const colour = !fit.ok ? "bad" : fit.beside && !row.cpu ? "ok" : "warn";
    return el("div", { class: "m place" }, el("label", null,
      el("input", { type: "radio", name: "machine", class: "hush", value: row.id, checked: row.id === to && row.eligible, disabled: !row.eligible || sending, dataset: { f: `to ${row.id}` },
        onchange: () => { to = row.id; trouble = ""; ctx.render(); } }),
      el("b", null, m.label), m.gpu?.name && el("small", { class: "soft" }, m.gpu.name.replace(/^NVIDIA (GeForce )?/, "")),
      el("small", { class: `free ${colour}` }, fit.text)),
    row.eligible || row.reason === "vram" ? [drawRail(m, { dim: fit.ok && !fit.beside, tight }, block), below] : null);
  }

  function versions() {
    const pick = (file) => {
      quant = file;
      const option = version();
      if (!option.machines.some((r) => r.id === to && r.eligible)) to = option.suggested_machine || "";
      if (rename !== null) rename = null;
      trouble = "";
      ctx.render();
    };
    const word = (o) => o.quant || o.file || seen.suggested_name;
    const twice = (o) => seen.options.filter((x) => word(x) === word(o)).length > 1;
    const name = (o) => (twice(o) ? o.file : word(o));
    if (seen.options.length <= FEW) return el("div", { class: "seg after", role: "group", "aria-label": "Bản nén" }, seen.options.map((o) =>
      button([name(o), " ", el("small", null, `tải ${size(o.download_bytes)}`)], () => pick(o.file), { "aria-pressed": String(o.file === quant), disabled: sending, dataset: { f: `quant ${o.file}` } })));
    return el("div", { class: "after" }, el("label", { class: "label", htmlFor: "quant" }, "Bản nén"),
      el("select", { class: "field", id: "quant", disabled: sending, dataset: { f: "quant" }, onchange: (e) => pick(e.target.value) }, seen.options.map((o) =>
        el("option", { value: o.file, selected: o.file === quant }, `${name(o)}, tải ${size(o.download_bytes)}, cần ${gb(o.vram_mb)}${o.suggested_machine ? "" : " (không máy nào vừa)"}`))));
  }

  /** A model whose author must allow it first. */
  function access() {
    const input = el("input", { class: "field", type: "password", id: "hf-token", value: token, oninput: (e) => { token = e.target.value; }, autocomplete: "off", spellcheck: false, dataset: { f: "token" } });
    return el("form", { class: "say token", onsubmit: async (event) => {
      event.preventDefault();
      if (!token.trim()) return input.focus();
      const wrong = await saveToken("PUT", token.trim());
      token = "";
      if (wrong) return say(wrong);
      ctx.toast("Đã lưu token cho mọi máy.");
      look(source);
    } }, icon("warn"), el("div", { class: "grow" }, el("h2", { class: "say-title" }, "Model này phải xin quyền"),
      el("p", { class: "soft" }, state.installs?.hf_token ? "Token đang lưu chưa được cấp quyền. " : "",
        el("a", { href: seen.license.url, target: "_blank", rel: "noopener noreferrer" }, "Mở trang của model"),
        " để xin quyền, rồi dán token Hugging Face của bạn vào đây. Chỉ phải nhập một lần cho mọi máy."),
      el("label", { class: "label", htmlFor: "hf-token" }, "Token Hugging Face"),
      el("div", { class: "row" }, input, el("button", { type: "submit", class: "btn" }, "Lưu và xem lại"))));
  }

  async function saveToken(method, token) {
    try {
      const res = await api("/v1/admin/hf-token", token ? json(method, { token }) : { method });
      if (!res.ok) return (await reasonOf(res, { ...REFUSED, bad_request: REFUSED.not_saved })).text;
      state.installs = { models: [], recipes: [], ...state.installs, hf_token: method === "PUT" };
      ctx.render();
      return "";
    } catch {
      return "Không liên lạc được với AI Hub nên chưa đổi được token.";
    }
  }

  async function install() {
    const option = version();
    const body = { repo: seen.repo, commit: seen.commit, machine: to, ...(option.file ? { file: option.file } : {}), ...(rename !== null ? { name: rename.trim() } : {}) };
    sending = true;
    trouble = "";
    ctx.render();
    try {
      const res = await api("/v1/admin/models", json("POST", body));
      sending = false;
      if (res.ok) {
        const m = await res.json();
        heard([m]);
        put(m);
        $("source").value = "";
        leave(false);
        $("installing").querySelector(".btn")?.focus();
        ctx.say(`${m.name}: ${progressText(titled(m))}`);
        return ctx.poll();
      }
      const { reason, text, details } = await reasonOf(res, REFUSED);
      if (!seen) return;
      if ((reason === "name_taken" || reason === "bad_name") && rename === null) rename = `${option.file ? nameOf(option.file) : seen.suggested_name}`.slice(0, 46) + "-2";
      if (details.machines) option.machines = details.machines;
      if (details.machine) option.machines = option.machines.map((r) => (r.id === details.machine.id ? details.machine : r));
      say(text);
    } catch {
      sending = false;
      if (seen) say("Không liên lạc được với AI Hub. Mở lại mục Model để xem model đã được cài chưa, rồi hãy bấm lại.");
    }
  }

  // ---- what is being installed, moved, or went wrong ----

  // a new object each time: a poll that began before this one must not bring the old list back
  const keep = (models) => { state.installs = { hf_token: false, recipes: [], ...state.installs, models }; };
  const put = (m) => keep([...list().filter((x) => x.name !== m.name), m].sort((a, b) => a.name.localeCompare(b.name)));
  const actions = {
    retry: (m) => button("Thử lại", (e) => change(m, { retry: true }, e.currentTarget), { class: "go", dataset: { f: `retry ${m.name}` }, "aria-label": `Thử lại ${m.name}` }),
    move: (m, word = "Chuyển máy") => (ctx.machines().filter((x) => !x.old && x.id !== m.machine.id).length > 0
      && button(word, () => move(m.name), { dataset: { f: `move ${m.name}` }, "aria-label": `${word}: ${m.name}` })),
    remove: (m, word = "Gỡ") => button(word, () => remove(m.name), { class: "del", dataset: { f: `remove ${m.name}` }, "aria-label": `${word} ${m.name}` }),
    stay: (m) => button("Huỷ chuyển", (e) => change(m, { machine: m.machine.id }, e.currentTarget), { dataset: { f: `stay ${m.name}` }, "aria-label": `Huỷ chuyển ${m.name}` }),
  };

  function busy() {
    const all = list();
    // the first half of a move that goes well says nothing: the model is on its way elsewhere
    const broken = all.filter((m) => (m.move || m).state === "failed");
    const going = all.filter((m) => !broken.includes(m) && (m.move || m.state !== "ready"));
    const now = going.map((m) => {
      const half = titled(m.move || m);
      return { m, half, text: progressText(half, { left: secondsLeft(m, half) }) };
    });
    paint($("installing"), [now.map(({ m, half, text }) => [m.rev, half.state, half.bytes_done, text]), broken, ctx.machines().map((x) => [x.id, x.label])], () => [
      broken.map((m) => {
        const half = titled(m.move || m);
        return el("div", { class: "say b", "aria-label": m.name, role: "group" }, icon("warn"), el("div", { class: "grow" },
          el("h2", { class: "say-title" }, m.move ? `Chưa chuyển được ${m.name} sang ${half.machine.name}` : `${m.name} chưa cài được`),
          el("p", { class: "soft" }, progressText(half), m.move && ` Model vẫn ở ${label(m.machine.id, m.machine.name)}.`),
          half.error?.message && el("details", null, el("summary", { dataset: { f: `why ${m.name}` } }, "Chi tiết"), el("pre", { tabIndex: 0 }, half.error.message))),
        el("div", { class: "row" }, actions.retry(m), m.move ? actions.stay(m) : actions.move(m, "Chọn máy khác"), actions.remove(m)));
      }),
      now.length > 0 && el("section", null, el("h2", null, now.every(({ m }) => m.move) ? "Đang chuyển" : "Đang cài"), now.map(({ m, half, text }) => {
        const loading = half.state === "downloading";
        const part = percent(half.bytes_done, half.bytes_total);
        return el("article", { class: "going", "aria-label": m.name },
          el("div", { class: "row" }, el("div", { class: "grow" }, el("h3", null, m.name),
            el("p", { class: "soft" }, m.move ? ended(text) : text, m.move && ` Trong lúc đó model vẫn ở ${label(m.machine.id, m.machine.name)}.`)),
          loading && el("b", { class: "percent", "aria-hidden": "true" }, `${part}%`),
          m.move ? actions.stay(m) : actions.remove(m, "Dừng và gỡ")),
          el("div", { class: `bar ${loading || !half.machine.online ? "" : "run"}`, role: "progressbar", "aria-label": `Tiến độ cài ${m.name}`, "aria-valuetext": text,
            ...(loading ? { "aria-valuenow": part, "aria-valuemin": 0, "aria-valuemax": 100 } : {}) },
          el("i", { vars: { width: `${loading || half.state === "pending" ? part : 100}%` } })),
          loading && el("p", { class: "soft" }, el("small", null, "Tắt máy giữa chừng thì lần sau tải tiếp.")));
      })),
    ]);
  }

  /** PATCH, for what needs no question. */
  async function change(m, what, control) {
    control.disabled = true;
    const wrong = await send(m, json("PATCH", { rev: m.rev, ...what }));
    control.disabled = false;
    if (wrong) ctx.toast(wrong.text);
    ctx.poll();
  }

  /** One change of a model -> null when it was taken, else {text, details}. A newer version of the model is shown at once. */
  async function send(m, init, query = "") {
    try {
      const res = await api(path(m.name) + query, init);
      if (res.ok) {
        const now = await res.json();
        if (now.state === "removing") {
          keep(list().filter((x) => x.name !== m.name));
          ctx.removed(m.name);
        } else {
          heard([now]);
          put(now);
        }
        ctx.render();
        return null;
      }
      const wrong = await reasonOf(res, REFUSED);
      if (wrong.reason === "changed" && wrong.details.model) {
        put(wrong.details.model);
        const half = titled(wrong.details.model.move || wrong.details.model);
        wrong.text = `${REFUSED.changed} ${m.name} giờ thế này: ${wrong.details.model.move ? `đang chuyển sang ${half.machine.name}. ` : ""}${ended(progressText(half))}`;
      }
      if (wrong.reason === "no_such_model") {
        keep(list().filter((x) => x.name !== m.name));
        ctx.removed(m.name);
      }
      ctx.render();
      return wrong;
    } catch {
      return { text: "Không liên lạc được với AI Hub. Xem lại danh sách trước khi bấm lần nữa.", details: {} };
    }
  }

  /** The end of a dialog whose question is out of date. */
  const outdated = (wrong) => ["changed", "no_such_model", "not_failed"].includes(wrong.reason)
    && (fill("Chưa đổi gì cả", el("p", { role: "alert" }, wrong.text), el("div", { class: "row" }, closer())), true);

  function remove(name) {
    const m = find(name);
    if (!m) return;
    const half = m.move || m;
    const homes = [m.machine, m.move?.machine].filter(Boolean).map((x) => label(x.id, x.name)).join(" và ");
    const bytes = m.state === "ready" ? bytesOf(m) : Math.max(0, m.bytes_done - m.runner_bytes);
    const jobs = (state.queue || []).filter((j) => j.model === name && j.state === "waiting").length;
    const wrong = el("p", { class: "bad", role: "alert" });
    open();
    fill(`Gỡ ${name} khỏi ${homes}?`,
      el("p", null, `${bytes ? `Giải phóng ${size(bytes)}. ` : ""}Muốn dùng lại thì phải tải lại.`),
      jobs > 0 && el("p", { class: "warn" }, `${jobs} việc đang chờ model này sẽ bị bỏ.`),
      !half.machine.online && el("p", { class: "soft" }, `${label(half.machine.id, half.machine.name)} đang tắt nên sẽ xoá file khi bật lại.`),
      wrong, el("div", { class: "row" }, button(`Gỡ ${name}`, async (event) => {
        const control = event.currentTarget;
        control.disabled = true;
        const no = await send(m, { method: "DELETE" }, `?rev=${m.rev}`);
        ctx.poll();
        if (!no) {
          ctx.dialog.shut();
          ctx.toast(`Đã gỡ ${name}.`);
          return ctx.landed();
        }
        control.disabled = false;
        if (!outdated(no)) wrong.textContent = no.text;
      }, { class: "go" }), closer("Để nguyên")));
  }

  function move(name) {
    const m = find(name);
    if (!m) return;
    const from = label(m.machine.id, m.machine.name);
    const refused = {}; // machine id -> what the hub said
    // the hub has the last word: here only what can never work is left out
    const rows = ctx.machines().filter((x) => !x.old && x.id !== m.machine.id).map((x) => ({ m: x, no: () => refused[x.id]
      || (!x.online ? lacks({ reason: "offline" }) : x.accept_installs === false ? lacks({ reason: "installs_off" }) : x.duplicate_id ? lacks({ reason: "duplicate_machine" })
        : x.gpu?.total_mb && x.gpu.total_mb < m.vram_mb ? lacks({ reason: "vram", need_mb: m.vram_mb, have_mb: x.gpu.total_mb }) : "") }));
    let target = rows.find((r) => !r.no());
    let wrong = "";
    let working = false;
    open();
    const draw = () => {
      const name2 = target?.m.label;
      dialog.dataset.at = document.activeElement?.dataset?.f || "";
      fill(target ? `Chuyển ${name} từ ${from} sang ${name2}?` : `Chuyển ${name} từ ${from} sang máy nào?`,
        el("div", { class: "choices", role: "radiogroup", "aria-label": "Máy" }, rows.map((r) => el("label", { class: "tick" },
          el("input", { type: "radio", name: "target", checked: r === target, disabled: Boolean(r.no()) || working, dataset: { f: `target ${r.m.id}` }, onchange: () => { target = r; wrong = ""; draw(); } }),
          el("span", null, r.m.label, " ", el("small", { class: r.no() ? "bad" : "soft" }, r.no() || (typeof r.m.gpu?.free_mb === "number" ? `còn ${gb(r.m.gpu.free_mb)} trống` : "")))))),
        target ? el("p", null, `${name2} tải ${size(bytesOf(m))}. ${m.state !== "ready" ? "" : m.machine.online ? `Trong lúc đó model vẫn chạy trên ${from}; thử xong mới đổi.` : `${from} đang tắt, nên model dùng lại được khi ${name2} chạy thử xong.`}`)
          : el("p", { class: "soft" }, "Chưa có máy nào khác nhận được model này."),
        el("p", { class: "bad", role: "alert" }, wrong),
        el("div", { class: "row" }, button(target ? `Chuyển sang ${name2}` : "Chuyển", go, { class: "go", disabled: !target || working, dataset: { f: "go" } }), closer("Để nguyên")));
      if (dialog.dataset.at) dialog.querySelector(`[data-f="${CSS.escape(dialog.dataset.at)}"]`)?.focus();
    };
    async function go() {
      working = true;
      draw();
      const no = await send(m, json("PATCH", { rev: m.rev, machine: target.m.id }));
      working = false;
      ctx.poll();
      if (!no) {
        ctx.dialog.shut();
        return ctx.landed();
      }
      if (outdated(no)) return;
      if (no.details.machine) {
        refused[target.m.id] = lacks(no.details.machine);
        target = rows.find((r) => !r.no());
      }
      wrong = no.text;
      draw();
    }
    draw();
  }

  // ---- recipes and the token ----

  function extras() {
    const recipes = (state.installs?.recipes || []).filter((r) => !r.installed);
    const here = (name) => ctx.models().some((m) => m.id === name && Array.isArray(m.machines)); // set up by hand
    paint($("recipes"), [recipes, recipes.map((r) => here(r.name)), state.installs?.hf_token], () => [
      recipes.length > 0 && el("section", null, el("h2", null, "Có sẵn công thức"), el("ul", { class: "list" }, recipes.map((r) => el("li", null,
        el("div", { class: "grow" }, el("h3", null, r.title || r.name), el("small", { class: "soft" },
          [`tải ${size(r.download_bytes)}`, `cần ${gb(r.vram_mb)}`, r.license, r.commercial === false && "chỉ dùng phi thương mại"].filter(Boolean).join(", "))),
        here(r.name) ? button("Để hub quản lý", (e) => adopt(r.name, e.currentTarget), { dataset: { f: `adopt ${r.name}` }, "aria-label": `Để hub quản lý ${r.name}` })
          : button("Xem", () => look(r.repo), { dataset: { f: `recipe ${r.name}` }, "aria-label": `Xem ${r.title || r.name}` }))))),
      state.installs?.hf_token && el("p", { class: "row soft after" }, el("small", null, "Đã lưu token Hugging Face cho mọi máy."),
        button("Xoá token", async () => ctx.toast((await saveToken("DELETE")) || "Đã xoá token Hugging Face."), { dataset: { f: "forget" } })),
    ]);
  }

  async function adopt(name, control) {
    control.disabled = true;
    let said = `Hub đang nhận ${name}, không tải lại file đã có.`;
    try {
      const res = await api("/v1/admin/models/adopt", json("POST", { name }));
      if (res.ok) put(await res.json());
      else said = (await reasonOf(res, REFUSED)).text;
    } catch {
      said = "Không liên lạc được với AI Hub nên chưa đổi gì.";
    }
    control.disabled = false;
    ctx.toast(said);
    ctx.poll();
  }

  return {
    heard,
    /** Buttons of an installed model in the list. */
    actionsOf: (name) => { const m = find(name); return m && !m.move ? [actions.move(m), actions.remove(m)] : []; },
    render() {
      $("place").hidden = !seen;
      $("model-list").hidden = Boolean(seen);
      if (seen) paint($("place"), [seen, state.installs?.hf_token, quant, to, sending, trouble, rename !== null, ctx.machines().map((m) => ({ ...m, age: 0 }))], chooser);
      busy();
      extras();
    },
    /** Models whose install went wrong, for the headline. */
    broken: () => list().filter((m) => (m.move || m).state === "failed").map((m) => ({ name: m.name, half: titled(m.move || m), move: Boolean(m.move) })),
    stop() { asking?.abort(); asking = null; waiting(false); $("source").value = ""; seen = null; trouble = token = ""; $("look-problem").textContent = ""; speed.clear(); },
  };
}
