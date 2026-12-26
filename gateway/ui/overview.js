// "Tổng quan" and the two dialogs that belong to it: inviting a machine and changing one.
import { $, about, button, clock, copyButton, el, gb, icon, loginLink, paint, rail, since, svg, tone, via } from "./lib.js";
import { qr } from "./qr.js";

const NARROW = 0.12; // a block with less of the memory than this has no room for its name: it is written under the rail
const MACHINE_ERRORS = {
  no_such_machine: "Hub không còn máy này.",
  machine_offline: "Máy không trả lời nên chưa chắc đã đổi được. Bật máy đó rồi thử lại.",
  duplicate_machine: "Hai máy đang dùng chung mã này. Trên một trong hai máy, mở “Máy này” rồi bấm “Đây là máy khác”.",
  bad_name: "Tên phải có từ 1 tới 40 ký tự.",
  not_writable: "Máy đó không ghi được cài đặt của nó. Xem nhật ký trên máy đó.",
  hub_unreachable: "Hub chưa trả lời. Thử lại sau ít giây.",
};
const INVITE_ERRORS = {
  pair_port_in_use: "Cổng 8132 đang bận, thường là vì một cửa sổ mời máy khác còn mở. Đóng cửa sổ đó rồi thử lại.",
  not_host: "Máy này không còn là máy chủ của hub. Mở trang trên máy chủ rồi mời từ đó.",
  lan_disabled: "Máy khác chưa vào được hub này. Mở ứng dụng AI Hub trên máy chủ và cho phép dùng mạng nhà trước.",
  no_lan_address: "Máy chủ chưa nối mạng nào, nên máy khác không tìm thấy nó.",
};
const INVITE_ENDS = {
  expired: ["Mã đã hết hạn", "Mỗi mã dùng được trong 10 phút."],
  exhausted: ["Mã đã bị khoá", "Có máy gõ sai mã quá năm lần."],
  cancelled: ["Đã huỷ mã", "Không máy nào vào được bằng mã cũ nữa."],
};
const LOOPBACK = /^(localhost|127\..*|\[?::1\]?)$/;

export async function reasonOf(res, words) {
  const error = (await res.json().catch(() => null))?.error;
  return { reason: error?.reason, text: words[error?.reason] || error?.message || `Hub báo lỗi ${res.status}.` };
}

export function mountOverview(ctx) {
  const { state } = ctx;
  let picked = ""; // the address of the QR code
  let shownKey = false;

  // ---- machines ----

  function machine(m, stale) {
    const { blocks, other, beside } = rail(m);
    const off = stale || !m.online;
    const total = m.gpu?.total_mb;
    const what = [
      m.id && m.id === state.hub?.host_id ? "Máy chủ" : "",
      (m.gpu?.name || "").replace(/^NVIDIA (GeForce )?/, ""),
      m.via === "tailscale" ? "qua Tailscale" : m.via === "lan" && m.id !== state.hub?.host_id ? "qua LAN" : "",
      m.accept_installs === false ? "không nhận cài model" : "",
    ].filter(Boolean).join(", ");
    const free = stale ? (state.healthAt ? `lúc ${clock(state.healthAt)}` : "") : !m.online ? `Mất liên lạc${Number.isFinite(m.age) ? ` ${since(m.age)}` : ""}`
      : typeof m.gpu?.free_mb === "number" ? `còn ${gb(m.gpu.free_mb)} trống` : m.gpu ? "chưa đo được bộ nhớ trống" : m.old ? "" : "không có card đồ hoạ dùng được";
    const inMemory = [...beside.map((x) => x.name), ...blocks.filter((b) => b.share < NARROW).map((b) => `${b.name} ${gb(b.vram_mb)}`)];
    const names = (test) => m.models.filter(test).map((x) => x.name).join(", ");
    const notes = off
      ? [["Chưa dùng được", names((x) => !blocks.some((b) => b.name === x.name))]]
      : [["Đã nạp", inMemory.join(", ")], ["Nạp khi gọi", names((x) => x.state === "loadable")], ["Đang tắt", names((x) => x.state === "offline")],
        ["Phần khác", other > 0.005 && other < NARROW ? gb(other * total) : ""]];
    return el("article", { class: `m ${off ? "off" : ""}`, "aria-label": m.label },
      el("header", null, el("h2", null, m.label), what && el("small", { class: "soft" }, what),
        free && el("small", { class: `free ${off && !stale ? "bad" : "soft"}` }, free),
        m.id && !m.old && el("button", { type: "button", class: "edit", dataset: { f: `edit ${m.id}` }, "aria-label": `Sửa máy ${m.label}`, title: "Sửa máy", onclick: () => edit(m) }, icon("edit"))),
      total && el("div", { class: "rail" }, el("ul", { class: "case", vars: { "--t": total }, "aria-label": `Bộ nhớ ${gb(total)}` },
        blocks.map((b) => el("li", {
          class: `bl ${tone(b.kind)} ${b.state === "busy" && !off ? "run" : ""}`, vars: { "--share": b.share }, title: `${b.name}, ${gb(b.vram_mb)}`,
        }, el("span", null, el("span", null, b.name), el("small", null, gb(b.vram_mb))))),
        other > 0.005 && el("li", { class: "bl other", vars: { "--share": other }, title: `Phần khác đang dùng, ${gb(other * total)}` },
          el("span", null, el("span", null, "Khác"), el("small", null, gb(other * total)))))),
      notes.some(([, list]) => list) && el("div", { class: "under" }, notes.filter(([, list]) => list).map(([word, list]) => el("span", null, `${word}: ${list}`))));
  }

  function machines() {
    const box = $("machines");
    const list = ctx.machines();
    const stale = Boolean(state.problem);
    box.style.setProperty("--s", (Math.max(...list.map((m) => m.gpu?.total_mb || 0), 0) || 24) * 1.04);
    if (!list.length && !state.healthAt && !state.problem)
      return paint(box, "wait", () => [16, 24].map((t) => el("div", { class: "rail", "aria-hidden": "true" }, el("div", { class: "case run", vars: { "--t": t } }))));
    paint(box, [list.map((m) => ({ ...m, age: m.online || stale ? 0 : since(m.age) })), stale && clock(state.healthAt || new Date()), state.hub?.host_id],
      () => list.map((m) => machine(m, stale)));
  }

  // ---- the state in one sentence ----

  function headline() {
    const { title, lead, more, invite } = ctx.condition();
    paint($("headline"), [title, lead, more, invite], () => [
      el("h1", { tabIndex: -1 }, title),
      lead && el("p", { class: "lead" }, lead),
      invite && el("p", { class: "row", vars: { "margin-top": "24px" } }, button([icon("plus"), "Mời máy"], openInvite, { class: "go", dataset: { f: "first" } })),
      more.map((m) => el("div", { class: `say ${m.bad ? "b" : ""}` }, icon("warn"),
        el("div", { class: "grow" }, el("h2", { class: "say-title" }, m.title), el("p", { class: "soft" }, [m.why, m.todo].filter(Boolean).join(" "))))),
    ]);
    const spoken = [title, ...more.map((m) => m.title)].join(". ").replace(/ \d+ (giây|phút|giờ|ngày)/g, "");
    if ($("announce").dataset.said !== spoken) {
      $("announce").dataset.said = spoken;
      ctx.say(spoken);
    }
  }

  // ---- what runs and waits ----

  const who = (caller) => (!caller ? "Không rõ phần mềm nào" : LOOPBACK.test(caller) ? "Phần mềm trên máy chủ" : caller);
  const waitText = (job) => {
    if (typeof job.wait_seconds === "number" && job.wait_seconds > 0) return `chờ ${job.model}, khoảng ${about(job.wait_seconds)} nữa`;
    return typeof job.ahead === "number" && job.ahead > 0 ? `chờ ${job.model}, còn ${job.ahead} việc đứng trước` : `chờ ${job.model}, sắp tới lượt`;
  };

  function queue() {
    const jobs = state.queue;
    $("queue").hidden = !jobs || state.problem || !ctx.models().length; // null: an older hub has no such list
    if ($("queue").hidden) return;
    const turn = {};
    paint($("queue"), [jobs, ctx.models().map((m) => m.kind + m.id)], () => [
      el("h2", { tabIndex: -1 }, "Đang chạy và đang chờ"),
      jobs.length ? el("ol", { class: "list queue" }, jobs.map((job) => {
        if (job.state === "running")
          return el("li", null, el("span", { class: `tag ${tone(ctx.kindOf(job.model))}` }),
            el("div", { class: "grow" }, el("h3", null, job.model), el("small", { class: "soft" },
              [who(job.caller), job.machine && `trên ${job.machine}`, typeof job.seconds === "number" && `chạy được ${since(job.seconds)}`].filter(Boolean).join(", "))),
            el("b", { class: "ok" }, "Đang chạy"));
        turn[job.model] = (turn[job.model] || 0) + 1;
        return el("li", null, el("span", { class: "turn" }, turn[job.model]),
          el("div", { class: "grow" }, el("h3", null, who(job.caller)), el("small", { class: "soft" }, waitText(job))),
          job.cancellable && button("Huỷ", (event) => cancel(job, event.currentTarget), { dataset: { f: `cancel ${job.id}` }, "aria-label": `Huỷ việc chờ ${job.model} của ${who(job.caller)}` }));
      })) : el("p", { class: "soft" }, "Không có việc nào."),
    ]);
  }

  async function cancel(job, control) {
    control.disabled = true;
    let said;
    try {
      const res = await ctx.api(`/v1/jobs/${encodeURIComponent(job.id)}`, { method: "DELETE" });
      said = res.ok ? `Đã huỷ việc chờ ${job.model}.` : (await reasonOf(res, {
        already_running: "Việc này vừa bắt đầu chạy nên không huỷ được nữa.", already_done: "Việc này đã xong.",
        not_supported: "Máy giữ việc này chưa cập nhật nên không huỷ được.", no_such_job: "Việc này không còn trong hàng.",
      })).text;
    } catch {
      said = "Không liên lạc được với hub nên chưa huỷ.";
    }
    control.disabled = false;
    ctx.toast(said);
    await ctx.poll();
    if (!document.activeElement || document.activeElement === document.body) $("queue").querySelector("h2")?.focus();
  }

  // ---- reaching the hub from elsewhere ----

  /** [{base, where}] of this hub for other machines, the name that works in any LAN last. */
  function addresses() {
    const port = location.port ? `:${location.port}` : "";
    const here = LOOPBACK.test(location.hostname) ? [] : [location.hostname];
    const hosts = [...new Set([...state.addrs, ...here, "ai-hub.local"].map((h) => h.toLowerCase()))];
    return hosts.map((host) => ({ base: `http://${host}${port}`, where: via(host) }));
  }

  function reach() {
    const all = addresses();
    const now = all.find((a) => a.base === picked) || all[0];
    paint($("reach"), [all, now.base, ctx.key()], () => {
      const link = loginLink(now.base, ctx.key());
      const twice = (a) => all.filter((x) => x.where === a.where).length > 1;
      return [
        el("h2", null, "Mở từ điện thoại, máy khác"),
        el("div", { class: "scan" }, code(link), el("div", null,
          el("p", null, "Quét một lần, lần sau vào thẳng."),
          el("p", { class: "row", vars: { "margin-top": "12px" } }, copyButton("Chép link", () => link, { dataset: { f: "link" } })))),
        all.length > 1 && el("div", { class: "seg", role: "group", "aria-label": "Địa chỉ trong mã QR", vars: { "margin-top": "14px" } }, all.map((a) =>
          el("button", { type: "button", "aria-pressed": String(a === now), dataset: { f: a.base }, onclick: () => { picked = a.base; reach(); } },
            twice(a) ? new URL(a.base).hostname : a.where))),
      ];
    });
  }

  function code(link) {
    let rows;
    try { rows = qr(link); } catch { return null; } // longer than any real address: the button still copies it
    const dark = rows.flatMap((row, y) => row.map((on, x) => (on ? `M${x} ${y}h1v1h-1z` : ""))).join("");
    return svg("svg", { class: "qr", viewBox: `-4 -4 ${rows.length + 8} ${rows.length + 8}`, role: "img", "aria-label": "Mã QR để mở trang này trên máy khác" }, svg("path", { d: dark }));
  }

  function use() {
    const all = addresses();
    const list = LOOPBACK.test(location.hostname) ? [...all, { base: location.origin, where: "Chỉ máy này" }] : all;
    const line = (text, note, ...buttons) => el("div", { class: "addr" }, el("div", null, el("code", null, text), note && el("small", null, note)), buttons);
    paint($("use"), [list, shownKey, ctx.key()], () => [
      el("h2", null, "Dùng trong phần mềm khác"),
      el("div", { class: "addrs" },
        list.map(({ base, where }) => line(`${base}/v1`, where, copyButton("Chép", () => `${base}/v1`, { dataset: { f: `use ${base}` }, "aria-label": `Chép địa chỉ ${where}` }))),
        line(`Key ${shownKey ? ctx.key() : "••••••••••••"}`, null,
          button(shownKey ? "Che" : "Hiện", () => { shownKey = !shownKey; use(); }, { dataset: { f: "show" }, "aria-label": shownKey ? "Che key" : "Hiện key" }),
          copyButton("Chép", ctx.key, { dataset: { f: "key" }, "aria-label": "Chép key" }))),
    ]);
  }

  // ---- dialogs ----

  const dialog = $("dialog");
  let stop = () => {}; // what the open dialog left running
  let opener = "";

  function fill(title, ...content) {
    dialog.replaceChildren(el("h2", { id: "dialog-title", tabIndex: -1 }, title), ...content.flat(Infinity).filter(Boolean));
    dialog.querySelector("h2").focus();
  }
  function open() {
    stop();
    stop = () => {};
    if (dialog.open) return;
    opener = document.activeElement?.dataset.f || "";
    dialog.showModal();
  }
  dialog.addEventListener("close", () => {
    stop();
    stop = () => {};
    dialog.replaceChildren();
    // polling may have rebuilt the button that opened the dialog
    if (opener && document.activeElement === document.body) document.querySelector(`[data-f="${CSS.escape(opener)}"]`)?.focus();
  });
  const close = (word = "Đóng") => button(word, () => dialog.close());

  function edit(m) {
    const usable = m.online && !m.duplicate_id && !state.problem;
    const name = el("input", { class: "field", id: "machine-name", value: m.name, maxLength: 40, autocomplete: "off", spellcheck: false, disabled: !usable });
    const accept = el("input", { type: "checkbox", checked: m.accept_installs !== false, disabled: !usable });
    const wrong = el("p", { class: "bad", role: "alert" });
    const save = el("button", { type: "submit", class: "btn go", disabled: !usable }, "Lưu");
    const facts = [
      ["Card đồ hoạ", m.gpu ? [m.gpu.name, m.gpu.total_mb && gb(m.gpu.total_mb)].filter(Boolean).join(", ") : "không có card dùng được"],
      ["RAM", m.ram_mb && gb(m.ram_mb)], ["Ổ đĩa còn trống", m.disk_free_mb && gb(m.disk_free_mb)],
      ["Hệ máy", { windows: "Windows", macos: "Mac", darwin: "Mac", linux: "Linux" }[m.os] || m.os], ["Phiên bản", m.version], ["Mã máy", m.id.slice(-4)],
    ].filter(([, value]) => value);
    open();
    fill(`Máy ${m.label}`,
      el("form", { onsubmit: async (event) => {
        event.preventDefault();
        wrong.textContent = "";
        const changes = {};
        if (name.value.trim() !== m.name) changes.name = name.value.trim();
        if (accept.checked !== (m.accept_installs !== false)) changes.accept_installs = accept.checked;
        if (changes.name === "") { wrong.textContent = MACHINE_ERRORS.bad_name; return name.focus(); }
        if (!Object.keys(changes).length) return dialog.close();
        save.disabled = true;
        try {
          const res = await ctx.api(`/v1/admin/machines/${m.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes) });
          if (res.ok) {
            ctx.changed(await res.json());
            dialog.close();
            return ctx.toast(`Đã lưu máy ${changes.name || m.name}.`);
          }
          wrong.textContent = (await reasonOf(res, MACHINE_ERRORS)).text;
        } catch {
          wrong.textContent = "Không liên lạc được với hub. Đóng hộp này để xem máy đang có gì.";
        }
        save.disabled = false;
      } },
      !usable && el("p", { class: "warn" }, m.duplicate_id ? MACHINE_ERRORS.duplicate_machine : "Máy đang mất liên lạc nên chưa đổi được gì."),
      el("label", { class: "label", htmlFor: "machine-name" }, "Tên máy"), name,
      el("label", { class: "tick" }, accept, "Cho hub cài model vào máy này"),
      el("dl", { class: "facts" }, facts.map(([word, value]) => [el("dt", null, word), el("dd", null, value)])),
      wrong, el("div", { class: "row" }, save, close())));
  }

  async function openInvite() {
    open();
    const known = new Set((state.machines || []).map((m) => m.id));
    let over = false;
    let timer;
    stop = () => { over = true; clearInterval(timer); };
    const again = (word) => button(word, openInvite, { class: "go" });
    const failed = (text) => { stop(); fill("Chưa mời được máy", el("p", { role: "alert" }, text), el("div", { class: "row" }, again("Thử lại"), close())); dialog.querySelector(".go").focus(); };
    fill("Mời thêm máy", el("p", { role: "status" }, "Đang tạo mã…"), el("div", { class: "code run", "aria-hidden": "true" }, "\u00a0"), el("div", { class: "row" }, close()));
    let invite;
    let ahead = 0; // how far the clock of the hub is before the one here
    try {
      const res = await ctx.api("/v1/admin/invite", { method: "POST" });
      if (over) return;
      if (!res.ok) return failed((await reasonOf(res, INVITE_ERRORS)).text);
      ahead = (Date.parse(res.headers.get("Date")) || Date.now()) - Date.now();
      invite = await res.json();
    } catch {
      return over || failed("Không liên lạc được với AI Hub. Kiểm tra máy chủ đang bật rồi thử lại.");
    }
    if (over) return;
    state.addrs = invite.addrs || [];
    reach();
    use();
    if (!invite.code) return failed("Hub chưa đưa ra mã. Thử lại sau ít giây.");

    const left = el("p", { class: "soft" });
    const tick = () => {
      const s = Math.max(0, Math.round((Date.parse(invite.expires_at) - Date.now() - ahead) / 1000));
      left.textContent = `Đang chờ máy mới. Mã còn dùng được ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}.`;
    };
    tick();
    fill("Mời thêm máy",
      el("p", null, `Mở AI Hub trên máy mới, chọn “Tham gia hub ${state.name}” rồi gõ mã này.`),
      el("p", { class: "code", id: "invite-code" }, invite.code.replace(/^(\d{4})(\d{4})$/, "$1 $2")), left,
      el("details", null, el("summary", null, "Máy mới không thấy hub, hoặc chưa có ứng dụng"),
        invite.addrs?.length > 0 && el("p", null, "Gõ địa chỉ này trong ứng dụng: ", el("b", null, invite.addrs.join(" hoặc ")), "."),
        invite.command && [el("p", null, "Máy Windows chưa có ứng dụng thì dán lệnh này vào PowerShell:"),
          el("pre", { tabIndex: 0, "aria-label": "Lệnh mời", vars: { "margin-top": "8px" } }, invite.command), copyButton("Chép lệnh", () => invite.command)]),
      el("div", { class: "row" }, copyButton("Chép mã", () => invite.code, { class: "go" }), close(),
        button("Huỷ mã", async (event) => {
          event.currentTarget.disabled = true;
          try { await ctx.api("/v1/admin/invite", { method: "DELETE" }); } catch { /* the next look says what is true */ }
          look();
        }, { class: "del" })));
    dialog.querySelector(".go").focus();

    const ended = (title, ...rest) => { stop(); fill(title, ...rest); };
    async function look() {
      let now;
      try {
        const res = await ctx.api("/v1/admin/invite");
        now = res.ok ? await res.json() : null;
      } catch { /* asked again in a moment */ }
      if (over || !now || now.status === "waiting") return;
      if (now.status === "paired") {
        const joined = el("p", { role: "status" }, `Máy ở địa chỉ ${now.peer || "chưa rõ"} vừa vào hub. Nó hiện ở Tổng quan sau ít giây.`);
        ended("Đã thêm máy", joined, el("div", { class: "row" }, close("Xong"), again("Mời máy nữa")));
        await ctx.poll();
        const fresh = (state.machines || []).filter((m) => !known.has(m.id)).map((m) => m.name);
        if (fresh.length) joined.textContent = `${fresh.join(", ")} đã vào hub.`;
        return;
      }
      const [title, why] = INVITE_ENDS[now.status] || ["Mã không còn dùng được", ""];
      ended(title, el("p", { role: "status" }, why), el("div", { class: "row" }, again("Tạo mã mới"), close()));
    }
    let beats = 0;
    timer = setInterval(() => { tick(); if (++beats % 2 === 0 && !document.hidden) look(); }, 1000);
  }

  return {
    render() {
      headline();
      machines();
      $("elsewhere").hidden = $("use").hidden = !state.healthAt || state.problem === "page"; // no use while the hub is away
      queue();
      reach();
      use();
    },
    openInvite,
    stop() { shownKey = false; picked = ""; if (dialog.open) dialog.close(); },
  };
}
