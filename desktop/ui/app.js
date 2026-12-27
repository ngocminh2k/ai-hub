// The app's own pages: the first start, "Máy này", and what is shown while the hub is not there. The app says in the
// address where to begin and calls a new address when its state changes; within the first start this script goes on by
// itself. Everything that comes from outside is put in as text, never as HTML.
const { invoke } = window.__TAURI_INTERNALS__;
const $ = (id) => document.getElementById(id);
const query = new URLSearchParams(location.search);

const ICONS = {
  home: ["M3 5h18v5H3zM3 14h18v5H3z", "M6.5 7.5h5M6.5 16.5h8"],
  model: ["M12 3l8 4.5v9L12 21l-8-4.5v-9z", "M4 7.5l8 4.5 8-4.5M12 12v9"],
  talk: ["M4 5h16v11H11l-5 4v-4H4z"],
  pc: ["M3 4h18v12H3zM8 20h8M12 16v4"],
  warn: ["M12 4l9 16H3zM12 10v4M12 17v.5"],
  done: ["M4 12.5l5.5 5.5L20 7"],
  plus: ["M12 5v14M5 12h14"],
};
const LOGO = [["30", "30", "0", "0", "8", "var(--ink)"], ["11", "5", "6", "8", "1.5", "#6f86ff"], ["5.5", "5", "18.5", "8", "1.5", "#ff6a3d"],
  ["6", "5", "6", "17", "1.5", "#ffd43b"], ["10.5", "5", "13.5", "17", "1.5", "var(--soft)"]];
const KINDS = { image: "picture", video: "picture", music: "music", audio: "music", stt: "music", tts: "music" };

// ---- small parts ----

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "class") node.className = value;
    else if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.flat(3).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

function svg(size, box, ...shapes) {
  const make = (tag, props) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(props)) node.setAttribute(name, value);
    return node;
  };
  const root = make("svg", { width: size, height: size, viewBox: `0 0 ${box} ${box}`, "aria-hidden": "true" });
  root.append(...shapes.map(([tag, props]) => make(tag, props)));
  return root;
}

const icon = (name) => {
  const node = svg(21, 24, ...ICONS[name].map((d) => ["path", { d }]));
  for (const [k, v] of Object.entries({ fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linejoin": "round", "stroke-linecap": "round" })) node.setAttribute(k, v);
  return node;
};
const logo = () => svg(30, 30, ...LOGO.map(([width, height, x, y, rx, fill]) => ["rect", { width, height, x, y, rx, fill }]));
const button = (text, onclick, kind = "", props = {}) => el("button", { type: "button", class: `btn ${kind}`, onclick, ...props }, text);
const act = (name) => invoke("act", { name });
const gb = (mb) => `${(mb / 1024).toLocaleString("vi", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} GB`;
const head = (title, ...lead) => [el("h1", { tabIndex: -1 }, title), lead.length > 0 && el("p", { class: "lead" }, ...lead)];
const pic = (...parts) => el("span", { class: "pic" }, parts.map((part) => el("i", { class: part })));
const running = () => el("div", { class: "rail gap" }, el("div", { class: "case run" }));

function say(title, text, { kind = "", icon: name = "warn", buttons = [] } = {}) {
  return el("div", { class: `say ${kind}`, role: kind === "b" ? "alert" : "status" }, icon(name),
    el("div", { class: "grow" }, el("h3", null, title), text && el("p", { class: "soft" }, text)),
    buttons.length > 0 && el("div", { class: "row" }, buttons));
}

/** Shows a page with one question, and puts the reader and the keyboard at its start. */
function solo(...nodes) {
  $("page").replaceChildren(el("main", { class: "solo" }, nodes));
  scrollTo(0, 0);
  ($("page").querySelector("[data-first]") || $("page").querySelector("h1")).focus();
}

/** Yes or no, with the consequences. */
function ask(title, body, yes) {
  const dialog = $("ask");
  $("ask-title").textContent = title;
  $("ask-body").replaceChildren(...body);
  $("ask-yes").textContent = yes;
  dialog.returnValue = "";
  $("ask-yes").onclick = () => dialog.close("yes");
  $("ask-no").onclick = () => dialog.close("");
  dialog.showModal();
  $("ask-no").focus();
  return new Promise((done) => { dialog.onclose = () => done(dialog.returnValue === "yes"); });
}

function when(iso) {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "chưa rõ lúc nào";
  const time = at.toLocaleTimeString("vi", { hour: "2-digit", minute: "2-digit" });
  if (at.toDateString() === new Date().toDateString()) return `lúc ${time} hôm nay`;
  return `lúc ${time} ngày ${at.toLocaleDateString("vi", { day: "numeric", month: "numeric", year: "numeric" })}`;
}

// ---- why something was not done, and what to do now ----

const LOGS = "Mở thư mục nhật ký để xem chi tiết.";
const REASONS = {
  disk_full: "Ổ đĩa đã đầy. Dọn bớt ổ đĩa rồi thử lại.",
  not_writable: "Không ghi được vào thư mục model hoặc thư mục của AI Hub. Chọn thư mục model khác rồi thử lại.",
  no_nats_server: "Bộ cài thiếu chương trình nats-server. Cài lại AI Hub rồi thử lại.",
  no_python: "Không chạy được phần lõi của AI Hub. Cài lại AI Hub rồi thử lại.",
  no_answer: `Phần lõi của AI Hub không trả lời. Thử lại; vẫn vậy thì ${LOGS.toLowerCase()}`,
  busy: "Đang có một thay đổi khác. Chờ vài giây rồi thử lại.",
  bad_request: "AI Hub không hiểu yêu cầu này. Kiểm tra lại những gì đã gõ rồi thử lại.",
  bad_name: "Tên cần từ 1 đến 40 ký tự. Sửa tên rồi lưu lại.",
  config_incompatible: `Cấu hình của hub không chạy được trên máy này. ${LOGS}`,
  error: `Có lỗi ngoài dự tính. Thử lại; vẫn vậy thì ${LOGS.toLowerCase()}`,
};
const JOIN = {
  not_found: "Không liên lạc được với hub. Kiểm tra máy chủ đang bật và đang hiện mã, rồi gõ địa chỉ ghi cạnh mã vào ô bên dưới.",
  refused: "Mã chưa đúng, đã dùng rồi hoặc đã quá 10 phút. Bấm “Mời máy” trên trang của hub để lấy mã mới rồi gõ lại.",
  bad_answer: "Máy trả lời không phải là hub đã tạo mã này. Kiểm tra lại địa chỉ, lấy mã mới rồi thử lại.",
  already_paired: "Máy này đang là máy chủ của một hub nên không tham gia hub khác được. Muốn vào hub kia thì dùng một máy khác.",
  bad_request: "Mã có 8 số; địa chỉ là IP hoặc tên máy, không có http:// và số cổng. Sửa lại rồi thử lại.",
};
const PORTS = {
  declined: "Bạn chưa đồng ý khi Windows hỏi quyền.",
  no_firewall_step: "Hub này dùng cổng riêng nên không mở cho máy khác được.",
  error: "Windows không cho thêm luật tường lửa. Nếu máy do công ty quản lý, hãy hỏi người quản trị.",
};
const SAME = "Hub cũ vẫn như trước.";
const ADOPT = {
  no_autostart: `Hệ thống không cho AI Hub chạy cùng máy tính, nên hub sẽ mất sau khi khởi động lại máy. Cho phép AI Hub trong Cài đặt, Ứng dụng, Khởi động rồi thử lại. ${SAME}`,
  tasks_denied: `Windows không cho tài khoản này tắt các tác vụ của hub cũ. Thoát AI Hub, mở lại một lần bằng quyền quản trị viên rồi nhận hub lại. ${SAME}`,
  not_given_back: "Chưa nhận được hub, và Windows không cho bật lại hết các tác vụ của hub cũ. Mở Task Scheduler rồi bật các tác vụ ghi trong old-tasks.json ở thư mục cấu hình.",
};
const HALFWAY = " Nếu máy chủ cũ đã dừng thì mở AI Hub trên máy đó, vào Máy này và bấm “Biến máy này thành máy chủ”.";
const PROMOTE = {
  no_backup: "Máy chủ không trả lời và máy này chưa có bản sao cấu hình. Bật máy chủ lên rồi thử lại, hoặc bấm nút này trên một máy khác của hub.",
  old_host_no_answer: "Máy chủ cũ đang chạy nhưng không xác nhận đã dừng. Tắt hẳn máy đó rồi thử lại. Chưa có gì thay đổi trên máy này.",
  not_a_worker: "Chỉ máy đang tham gia hub mới thành máy chủ được. Khởi động lại AI Hub để xem máy này đang làm gì.",
  lan_closed: "Các máy khác chưa vào được máy này, nên nó chưa làm máy chủ được. Mở cổng trước rồi thử lại. Chưa có gì thay đổi.",
  disk_full: REASONS.disk_full + HALFWAY,
  error: REASONS.error + HALFWAY,
  no_answer: REASONS.no_answer + HALFWAY,
};

/** The sentence for a refusal. The app's own checks bring one along: it names the port, the program or the disk. */
function explain(why, special = {}) {
  const { reason, text } = why || {};
  if (["port_taken", "disk_low", "no_disk"].includes(reason)) return text;
  return special[reason] || REASONS[reason] || special.error || REASONS.error;
}

// ---- the first start ----

let about; // this machine: name, models_dir, role, mac, ...

async function choose() {
  solo(head("Máy này làm gì?", "Đang xem máy này…"), running());
  try {
    about ??= await invoke("about");
  } catch (why) {
    return failed(explain(why), choose);
  }
  if (about.adoptable) {
    return solo(head("Máy này đã có hub", "Hub đó được dựng tay từ trước, chạy bằng tác vụ Windows. AI Hub chạy thay được, và các máy đã ghép không phải ghép lại."),
      el("ul", { class: "soft gap" }, el("li", null, "Cấu hình và model đang có được giữ nguyên."), el("li", null, "Các tác vụ cũ chỉ bị tắt, không bị xoá."),
        el("li", null, "Hub ngừng khoảng một phút. Nếu AI Hub không chạy được, hub cũ tự bật lại."),
        el("li", null, "AI Hub sẽ tự chạy cùng máy tính, như các tác vụ cũ. Tắt được trong Máy này.")),
      el("div", { class: "row gap" }, button("Nhận hub này", inspect, "go"), button("Mở thư mục của hub", () => act("files"))),
      el("p", { class: "soft gap" }, "Chưa muốn nhận thì đóng cửa sổ này. Hub cũ vẫn chạy như trước."));
  }
  const found = el("div", { class: "first", "aria-live": "polite" });
  const host = el("button", { type: "button", class: "choice" }, pic("w100 c-ink"),
    el("span", null, el("b", null, "Làm máy chủ mới"), el("span", { class: "soft" }, "Chọn máy bật thường xuyên nhất. Các máy khác nối vào đây.")));
  host.onclick = () => checked(host, true, () => ports(begin, choose));
  const other = el("button", { type: "button", class: "choice", onclick: () => code(null, choose) }, pic("w46 c-soft"),
    el("span", null, el("b", null, "Tham gia hub khác"), el("span", { class: "soft" }, "Gõ địa chỉ nếu hub không tự hiện ra.")));
  solo(head("Máy này làm gì?", "Đây là ", el("b", null, about.name), ". Đổi được sau này."), found, host, other,
    el("div", { class: "where" }, el("h3", { id: "where" }, "Nơi để model"), el("p", { class: "soft" }, el("small", null, "Model có thể nặng hàng chục GB. Chọn ổ đĩa còn rộng.")), folder()));
  look(found);
}

/** The models folder, and the button that changes it. `save`: what else to do with the new one. */
function folder(save) {
  const path = el("code", null, about.models_dir);
  const change = button("Đổi", async () => {
    change.disabled = true;
    try {
      const chosen = await invoke("pick_folder", { from: about.models_dir });
      if (chosen && chosen !== about.models_dir && (!save || await save(chosen))) path.textContent = about.models_dir = chosen;
    } finally {
      change.disabled = false;
      change.focus();
    }
  }, "", { "aria-label": "Đổi thư mục model" });
  return el("div", { class: "addr under" }, path, change);
}

/** Fills `box` with the hubs in reach. */
async function look(box) {
  const waiting = el("div", { class: "choice" }, el("span", { class: "pic run" }),
    el("span", null, el("b", null, "Đang tìm hub trong mạng…"), el("span", { class: "soft" }, "Thường mất vài giây.")));
  box.replaceChildren(waiting);
  let hubs = [];
  // macOS may refuse the first tries, before the user has answered its question about the local network
  for (const pause of about.mac ? [0, 1, 3, 10] : [0]) {
    await new Promise((done) => setTimeout(done, pause * 1000));
    if (!box.isConnected) return;
    hubs = await invoke("hubs").then((answer) => answer.hubs, () => []);
    if (hubs.length) break;
  }
  if (!box.isConnected) return;
  if (hubs.length) {
    box.replaceChildren(...hubs.map((hub) => {
      const same = hubs.filter((h) => h.name === hub.name).length > 1;
      const name = (hub.name || hub.addr) + (same ? ` (${hub.hub_id.slice(-4)})` : "");
      const way = hub.via === "tailscale" ? "Vừa tìm thấy qua Tailscale." : "Vừa tìm thấy trong mạng.";
      return el("button", { type: "button", class: "choice", onclick: () => code({ ...hub, name }, choose) }, pic("w38 c-chat", "w30 c-music", "w24 c-pick"),
        el("span", null, el("b", null, `Tham gia hub ${name}`), el("span", { class: "soft" }, `${way} Máy này góp thêm card đồ hoạ.`)));
    }));
    return;
  }
  const again = button("Tìm lại", () => look(box));
  box.replaceChildren(el("div", { class: "choice" }, el("span", { class: "grow" }, el("b", null, "Chưa thấy hub nào trong mạng"),
    el("span", { class: "soft" }, about.mac
      ? "Có thể máy chủ chưa bật, hoặc Mac chưa cho AI Hub dùng mạng cục bộ: mở Cài đặt hệ thống, Quyền riêng tư và bảo mật, Mạng cục bộ rồi bật AI Hub."
      : "Nếu đã có máy chủ, kiểm tra máy đó đang bật và cùng mạng hoặc cùng Tailscale.")), again));
}

/** Asks the app whether this machine can do it, before anything is made; `next` when it can. */
async function checked(choice, host, next) {
  const text = choice.querySelector(".soft");
  const before = text.textContent;
  $("page").querySelectorAll("button").forEach((b) => { b.disabled = true; });
  text.textContent = "Đang kiểm tra cổng mạng và ổ đĩa…";
  try {
    await invoke("check", { modelsDir: about.models_dir, host, old: false });
    next();
  } catch (why) {
    failed(`${explain(why)} Chưa có gì được tạo trên máy này.`, choose);
  } finally {
    text.textContent = before;
  }
}

/** Looks at the old config before Windows asks for anything. */
async function inspect() {
  solo(head("Đang xem hub cũ…", "Chưa có gì thay đổi."), running());
  try {
    await invoke("check", { modelsDir: about.models_dir, host: true, old: true });
    ports(adopt, choose, true);
  } catch (why) {
    failed(notAdopted(why), choose);
  }
}

function notAdopted(why) {
  if (why.reason !== "config_incompatible") return ADOPT[why.reason] ?? `${explain(why)} ${SAME}`;
  // names the file that is missing or wrong
  return `Cấu hình của hub cũ chưa dùng được: ${why.text.replace(/ \([\w-]+: \w+\)$/, "").replace(/(\S+) is missing/g, "thiếu $1")}. ${SAME}`;
}

async function adopt() {
  solo(head("Đang nhận hub…", "Đang tắt các tác vụ cũ, rồi AI Hub chạy thay. Trang tự mở khi hub sẵn sàng."), running());
  try {
    await invoke("adopt", { modelsDir: about.models_dir });
  } catch (why) {
    failed(notAdopted(why), choose);
  }
}

/** The firewall question. `next`: with or without it; null when `next` makes no sense without it. */
function ports(next, back, needed = false) {
  const row = el("div", { class: "row gap" });
  const box = el("div");
  const yes = button("Cho phép", async () => {
    yes.disabled = true;
    try {
      await invoke("allow");
      next();
    } catch (why) {
      const only = needed ? "Máy này vẫn như cũ." : "Hub vẫn dùng được trên riêng máy này.";
      box.replaceChildren(say("Chưa mở được cổng", `${why.reason === "busy" ? REASONS.busy : explain(why, PORTS)} ${only}`, { kind: "b" }));
      yes.disabled = false;
      row.lastChild.focus();
    }
  }, "go");
  row.append(yes, needed ? button("Quay lại", back) : button("Chỉ dùng trên máy này", next));
  solo(head("Cho máy khác vào hub", about.mac
    ? "macOS có thể hỏi quyền dùng mạng cục bộ. Bấm cho phép để máy trong nhà và Tailscale vào được. Internet bên ngoài vẫn không vào được."
    : "Windows sẽ hỏi quyền một lần để mở cổng cho mạng nhà và Tailscale. Internet bên ngoài vẫn không vào được."), row, box);
}

async function begin() {
  solo(head("Đang dựng hub…", "Trang tự mở khi hub sẵn sàng."), running());
  try {
    await invoke("begin", { modelsDir: about.models_dir });
  } catch (why) {
    const taken = why.reason === "already_paired" ? "Máy này đã thuộc một hub. Khởi động lại AI Hub để xem máy này đang làm gì." : explain(why);
    failed(`${taken} Hub chưa được dựng.`, choose);
  }
}

function failed(text, back) {
  solo(el("h1", { tabIndex: -1 }, "Chưa chạy được"), el("p", { class: "lead", role: "alert" }, text),
    el("div", { class: "row gap" }, button("Thử lại", back, "go"), button("Mở thư mục nhật ký", () => act("logs"))));
}

// ---- joining ----

const LEAVE = [el("p", null, "Máy này rời hub cũ và không nhận việc từ đó nữa."),
  el("p", null, "Model của hub cũ vẫn còn trên ổ đĩa, nhưng hub mới không dùng chúng.")];

/** `hub`: one that was found, or null to type an address. `replace`: the user has agreed to leave the present hub. */
function code(hub, back, replace = false) {
  const box = el("div");
  const digits = el("input", { class: "code", inputMode: "numeric", autocomplete: "off", spellcheck: false, placeholder: "0000 0000", "aria-label": "Mã 8 số", "data-first": hub ? "" : null });
  digits.oninput = () => {
    const only = digits.value.replace(/\D/g, "").slice(0, 8);
    const at = digits.value.slice(0, digits.selectionStart).replace(/\D/g, "").length;
    digits.value = only.length > 4 ? `${only.slice(0, 4)} ${only.slice(4)}` : only;
    const caret = Math.min(at, 8) + (at > 4 ? 1 : 0);
    digits.setSelectionRange(caret, caret);
    box.replaceChildren(); // what was wrong with the last code
  };
  const address = el("input", { class: "field", id: "address", autocomplete: "off", spellcheck: false, value: "", "aria-describedby": "address-help", "data-first": hub ? null : "" });
  const typed = el("div", { class: "gap", hidden: Boolean(hub) }, el("label", { htmlFor: "address" }, el("h3", null, "Địa chỉ của hub")), address,
    el("p", { class: "soft", id: "address-help" }, el("small", null, "Ghi cạnh mã, ví dụ 192.168.1.20. Để trống thì máy tự tìm.")));
  const go = el("button", { class: "btn go" }, "Tham gia");
  const tell = (title, text) => box.replaceChildren(say(title, text, { kind: "b" }));
  const form = el("form", { noValidate: true }, typed, digits, el("div", { class: "row" }, go, button("Quay lại", back)), box);
  form.onsubmit = async (event) => {
    event.preventDefault();
    const given = digits.value.replace(/\D/g, "");
    if (given.length !== 8) {
      tell("Mã chưa đủ 8 số", "Gõ đủ 8 số đang hiện trên trang của hub.");
      return digits.focus();
    }
    go.disabled = true;
    go.textContent = "Đang vào hub…";
    box.replaceChildren();
    try {
      await invoke("join", { code: given, host: address.value.trim() || hub?.addr || null, modelsDir: about.models_dir, replace });
      about = null;
      solo(head("Đã vào hub", "Đang nối máy này với hub…"), running());
      if (query.get("view") === "machine") machine();
    } catch (why) {
      digits.value = "";
      if (why.reason === "other_hub") {
        // known only after the code was used
        if (await ask("Chuyển máy này sang hub khác?", [el("p", null, "Máy này đang thuộc một hub khác. Chưa có gì thay đổi."), ...LEAVE,
          el("p", null, "Mã vừa rồi đã dùng, nên cần lấy mã mới.")], "Chuyển sang hub mới")) {
          replace = true;
          tell("Cần một mã mới", "Bấm “Mời máy” trên trang của hub mới để lấy mã mới rồi gõ vào đây.");
        } else {
          tell("Máy này vẫn ở hub cũ", "Thông tin của hub cũ còn nguyên.");
        }
      } else {
        typed.hidden = typed.hidden && why.reason !== "not_found";
        if (why.reason === "not_found" && !address.value) address.value = hub?.addr || "";
        tell("Chưa vào được hub", explain(why, JOIN));
      }
      go.textContent = "Tham gia";
      go.disabled = false;
      digits.blur(); // a dialog closed with the mouse gives the focus back without a caret: typing would do nothing
      digits.focus();
    }
  };
  solo(head(hub ? `Gõ mã để vào hub ${hub.name}` : "Gõ mã để vào hub", "Trên trang của hub, bấm “Mời máy” để lấy mã 8 số."), form);
}

// ---- "Máy này" ----

/** Puts what `make` returns in `box`, when `what` it was made from has changed: focus and typing stay. */
function fill(box, what, make) {
  const now = JSON.stringify(what);
  if (box.made === now) return;
  box.made = now;
  box.replaceChildren(...[make()].flat().filter(Boolean));
}

let life = 0; // of the page that is polled now

async function machine() {
  const mine = ++life;
  const lead = el("p", { class: "lead" }, "Đang xem máy này…");
  const [news, shelf, settings, side] = [el("div"), el("div"), el("div"), el("aside", { class: "side" })];
  $("page").replaceChildren(el("div", { class: "app" }, side, el("main", null, el("h1", { tabIndex: -1 }, "Máy này"), lead, news, shelf, settings)));
  scrollTo(0, 0);
  $("page").querySelector("h1").focus();

  let now = await invoke("state");
  let facts = null;
  let wasPromoting = false;
  let became = false;
  const alive = () => mine === life && lead.isConnected;

  const draw = () => {
    if (!about) return;
    const host = now.role === "host";
    const good = now.healthy || now.tray === "good";
    const hubName = facts?.hub || about.backup?.name;
    document.body.dataset.role = now.role || "";
    fill(side, [host], () => menu(host));
    if (host) lead.textContent = `${about.name}, máy chủ của hub này.`;
    else if (!good) lead.textContent = `${about.name}, chưa nối được với hub${hubName ? ` ${hubName}` : ""}.`;
    else {
      const way = { lan: " trong mạng nhà", tailscale: " qua Tailscale" }[facts?.machine?.via] || "";
      lead.textContent = hubName ? `${about.name}, đang nối với hub ${hubName}${way}.` : `${about.name}, đang nối với hub.`;
    }
    fill(news, [now.tray, now.line, now.promoting, now.refused, now.host, now.lan, host, became, facts?.machine?.duplicate_id], () => notices(host, good));
    fill(shelf, [facts, about.name, now.promoting], () => now.promoting ? null : shelfOf(facts));
    fill(settings, [now.role, now.promoting, about.backup], () => now.promoting ? null : form(host));
  };

  const notices = (host, good) => {
    if (now.promoting) {
      return el("section", { class: "gap", role: "status" }, el("h2", null, "Đang biến máy này thành máy chủ…"),
        el("p", { class: "soft under" }, "Có thể mất hơn một phút: lấy cấu hình mới nhất, chờ máy chủ cũ dừng hẳn rồi mới bắt đầu. Đừng tắt máy."), running());
    }
    const list = [];
    if (now.refused) list.push(say("Chưa thành máy chủ được", explain(now.refused, PROMOTE), { kind: "b", buttons: [button("Thử lại", takeOver, "go"), button("Mở thư mục nhật ký", () => act("logs"))] }));
    if (became && host) list.push(say("Máy này giờ là máy chủ", good ? "Các máy khác đang tự nối sang, không phải ghép lại." : "Hub đang mở trên máy này…", { kind: "g", icon: "done" }));
    if (facts?.machine?.duplicate_id) {
      list.push(say("Hai máy đang dùng chung một mã", "Thường do chép cả thư mục cấu hình sang máy khác. Hub không cài thêm model cho tới khi một trong hai máy nhận mã mới.",
        { buttons: [button("Đây là máy khác", (event) => save({ newId: true }, event.target, "Máy này đã nhận mã mới"), "go")] }));
    }
    if (!good && now.tray) {
      const waits = now.tray === "stopped" && now.view !== "error" && !now.error;
      list.push(say(now.line, waits ? "Thường mất vài giây." : "", { buttons: waits ? [] : [button("Khởi động lại", () => act("restart"), "go"), button("Mở thư mục nhật ký", () => act("logs"))] }));
    } else if (now.host && !host) {
      list.push(say(`${now.host} đang là máy chủ`, "Máy này đã tự nối sang, không phải ghép lại.", { kind: "g", icon: "done" }));
    }
    if (host && good && !now.lan) {
      list.push(say("Máy khác chưa vào được", "Hub đang chạy trên riêng máy này.", { buttons: [button("Cho máy khác vào", () => ports(() => { act("restart"); machine(); }, machine, true))] }));
    }
    return list;
  };

  const menu = (host) => {
    const item = (text, name, open, here) => el("button", { type: "button", "aria-current": here ? "page" : null, onclick: here ? null : () => act(open) }, icon(name), text);
    const items = host
      ? [item("Tổng quan", "home", "open"), item("Model", "model", "model"), item("Dùng thử", "talk", "try")]
      : [item("Mở AI Hub", "home", "open")]; // in the browser: the hub's page is on the host
    return [el("div", { class: "brand" }, logo(), "AI Hub"), el("nav", { "aria-label": "Mục" }, items, item("Máy này", "pc", "", true)),
      host && el("div", { class: "foot" }, button([icon("plus"), "Mời máy"], () => act("invite")))];
  };

  /** Asks, then changes the machine's own settings. */
  const save = async (changes, control, done = "Đã lưu") => {
    control.disabled = true;
    try {
      await invoke("change", changes);
      about = await invoke("about");
      note(done);
      return true;
    } catch (why) {
      note(explain(why), true);
      return false;
    } finally {
      control.disabled = false;
      if (control.isConnected) control.focus();
      draw();
    }
  };
  const said = el("p", { class: "under", role: "status" });
  const note = (text, wrong) => {
    said.className = wrong ? "under bad" : "under ok";
    said.textContent = text;
  };

  const form = (host) => {
    const name = el("input", { class: "field", id: "name", maxLength: 40, value: about.name, autocomplete: "off", spellcheck: false });
    const keep = el("button", { class: "btn", disabled: true }, "Lưu");
    name.oninput = () => { keep.disabled = !name.value.trim() || name.value.trim() === about.name; };
    const naming = el("form", { class: "with", onsubmit: (event) => { event.preventDefault(); if (!keep.disabled) save({ name: name.value.trim() }, name, "Đã đổi tên máy").then(() => name.oninput()); } }, name, keep);
    const tick = (text, on, change) => {
      const input = el("input", { type: "checkbox", checked: on });
      input.onchange = () => change(input);
      return el("label", { class: "tick" }, input, text);
    };
    const ways = el("div", { role: "group", "aria-labelledby": "ways" },
      tick("Cho hub cài model vào máy này", about.accept_installs, async (input) => { if (!await save({ acceptInstalls: input.checked }, input)) input.checked = about.accept_installs; }),
      tick("Chạy cùng máy tính", about.autostart, async (input) => {
        const want = input.checked;
        input.checked = about.autostart = await invoke("autostart", { on: want });
        note(input.checked === want ? "Đã lưu" : "Hệ thống không cho đổi mục tự chạy.", input.checked !== want);
      }));
    const files = el("div", { class: "addr" }, el("code", null, about.state_dir), button("Mở", () => act("files"), "", { "aria-label": "Mở thư mục cấu hình và nhật ký" }));
    const rows = [el("label", { htmlFor: "name" }, "Tên máy"), naming];
    if (!host) {
      rows.push(el("span", null, "Hub"), el("div", null, button("Vào hub khác", async () => {
        if (await ask("Vào hub khác?", LEAVE.map((p) => p.cloneNode(true)), "Tiếp tục")) code(null, machine, true);
      })));
    }
    rows.push(el("span", null, "Thư mục model"), folder((chosen) => save({ modelsDir: chosen }, {}, "Model cài sau này nằm ở thư mục mới. Model cũ vẫn ở chỗ cũ.")),
      el("span", { id: "ways" }, "Cách chạy"), ways, el("span", null, "Cấu hình và nhật ký"), files);
    if (!host) {
      const backup = about.backup ? `Máy này giữ bản sao cấu hình, mới nhất ${when(about.backup.saved_at)}.` : "Máy này chưa có bản sao cấu hình, nên chỉ thay được khi máy chủ đang bật.";
      rows.push(el("span", null, "Khi máy chủ hỏng"), el("div", null, el("p", { class: "soft" }, backup), el("p", { class: "under" }, button("Biến máy này thành máy chủ", takeOver))));
    }
    if (about.mac) { // on Windows the uninstaller does it
      rows.push(el("span", null, "Gỡ AI Hub"), el("div", null, button("Chuẩn bị gỡ", async () => {
        if (await ask("Chuẩn bị gỡ AI Hub?", [el("p", null, "Hub trên máy này dừng, và AI Hub không còn chạy cùng máy tính."),
          el("p", null, "Model, token và key được giữ lại. Sau đó bạn kéo AI Hub vào Thùng rác.")], "Dừng và chuẩn bị gỡ")) act("leave");
      })));
    }
    return [el("div", { class: "set" }, rows), said];
  };

  async function takeOver() {
    about = await invoke("about").catch(() => about); // the backup may be newer by now
    const old = about.backup?.name || facts?.hub || "máy chủ cũ";
    const from = about.backup ? `Dùng bản sao cấu hình ${when(about.backup.saved_at)}, hoặc bản mới hơn nếu máy chủ cũ còn chạy.` : "Máy này chưa có bản sao cấu hình. Máy chủ cũ phải đang bật để lấy.";
    const yes = await ask(`Biến ${about.name} thành máy chủ?`, [el("p", null, `${from} Các máy khác tự nối sang, không phải ghép lại.`),
      el("p", null, el("b", null, "Không mang theo được:")),
      el("ul", null, el("li", null, "Việc đang chờ và kết quả chưa lấy"), el("li", null, `Model nằm trên ${old}, cho tới khi máy đó bật lại`)),
      el("p", null, `Phần mềm đang gọi bằng IP của ${old} phải đổi địa chỉ.`)], "Biến thành máy chủ");
    if (!yes) return;
    if (now.lan) act("promote");
    else ports(() => { act("promote"); machine(); }, machine, true);
  }

  // The app's state is at hand; what the hub knows takes a request, and this machine's files a program.
  const everySecond = async () => {
    while (alive()) {
      if (!document.hidden) {
        now = await invoke("state");
        if (wasPromoting && !now.promoting && !now.refused) {
          became = true;
          about = await invoke("about").catch(() => about);
        }
        wasPromoting = now.promoting;
        if (alive()) draw();
      }
      await new Promise((done) => setTimeout(done, 1000));
    }
  };
  const everyTen = async () => {
    while (alive()) {
      if (!document.hidden) {
        facts = await invoke("facts").catch(() => null);
        if (alive()) draw();
      }
      await new Promise((done) => setTimeout(done, facts ? 10000 : 2000));
    }
  };
  try {
    about = await invoke("about");
  } catch (why) {
    if (alive()) failed(explain(why), machine);
    return;
  }
  draw();
  everySecond();
  everyTen();
}

/** The machine as the hub sees it: its memory, and the models in it. */
function shelfOf(facts) {
  const pc = facts?.machine;
  const title = (small, free) => el("header", null, el("b", null, about.name), el("small", { class: "soft" }, small), free && el("small", { class: "free soft" }, free));
  if (!pc) return el("article", { class: "m shelf" }, title("Card đồ hoạ và bộ nhớ hiện khi nối được với hub."));
  if (!pc.gpu) return el("article", { class: "m shelf" }, title("Không có GPU dùng được, vẫn nhận việc không cần GPU."));
  const { name, total_mb: total, free_mb: free } = pc.gpu;
  const sized = facts.models.filter((m) => m.mb > 0);
  const others = facts.models.filter((m) => !(m.mb > 0)).map((m) => m.id);
  const rail = el("div", { class: "case" }, sized.map((m) => {
    const block = el("div", { class: `bl ${KINDS[m.kind] || "chat"} ${m.busy ? "run" : ""}`, title: `${m.id}, ${gb(m.mb)}` }, el("span", null, m.id), el("small", null, gb(m.mb)));
    block.style.width = `${Math.min(100, m.mb / total * 100)}%`;
    return block;
  }));
  rail.style.setProperty("--long", `${Math.min(100, total / 1024 / 25 * 100)}%`); // the mockup's scale: 25 GB is all of it
  return el("article", { class: "m shelf" }, title(name, `còn ${gb(free)} trống trong ${gb(total)}`), el("div", { class: "rail" }, rail),
    others.length > 0 && el("p", { class: "soft under" }, el("small", null, `Đang nạp, chưa rõ dùng bao nhiêu bộ nhớ: ${others.join(", ")}`)));
}

// ---- where to begin ----

const VIEWS = {
  none: choose,
  machine,
  starting: () => solo(head("Đang khởi động…", "Trang tự mở khi hub sẵn sàng."), running()),
  restarting: () => solo(head("Đang khởi động lại…", "Trang tự mở lại khi hub sẵn sàng."), running()),
  error: () => failed(query.get("error") || REASONS.error, () => act("restart")),
};
(VIEWS[query.get("view")] || VIEWS.starting)();
