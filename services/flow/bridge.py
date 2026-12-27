"""Makes one image or video in Google Flow through the owner's signed-in ego lite, a browser by Citro Labs.

Taken from tools/flow_bridge.py of muse-flow2api, commit 8eb5696 (MIT, see LICENSE in this folder), without its HTTP
server and its .env. gateway/flow.py is the part that knows the hub. Changed here: a profile is found by its id, the
page script is cut in three so that check() opens Flow the same way and presses nothing, it says whether it had pressed
generate when it failed, and ego lite is started through explorer.exe. An image that the page shows but that is
not recognised as the result is never a refusal."""
import json, os, re, shutil, subprocess, tempfile, time, unicodedata, uuid
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4")
MAX_PROMPT = 15000
# Auto moves to the next profile only for these: nothing was generated or charged.
SWITCH = ("not_signed_in", "no_access", "no_profile", "no_credits", "needs_consent")
NO_CREDITS = re.compile(r"(?:not|n't) (?:have )?enough (?:\w+ )?credits|insufficient (?:\w+ )?credits"
                        r"|out of (?:\w+ )?credits|không (?:có )?đủ (?:số )?tín dụng|hết tín dụng"
                        r"|còn (?<![\d.,])0 (?:ảnh|hình ảnh|video)"
                        r"|(?<![\d.,])\b0 (?:images?|videos?|generations?) (?:left|remaining|available)"
                        r"|hết lượt|(?<![\d.,])\b0 ảnh còn lại"
                        r"|đạt (?:tới |đến )?giới hạn|giới hạn[^.!?]{0,40}(?:h[àằ]ng ngày|mỗi ngày|trong ngày)"
                        r"|daily (?:\w+ ){0,3}limit|reached (?:\w+ ){0,4}limit|limit (?:has been )?reached"
                        r"|out of (?:\w+ ){0,2}generations")
POLICY = re.compile(r"polic|guideline|violat|chính sách|vi phạm|nguyên tắc")
FAILURE = re.compile(r"something went wrong|\berror\b|\bfail(?:ed|ure|s)?\b"
                     r"|(?<!xin )\blỗi\b|không thành công|thất bại")
CANNOT = re.compile(r"\bcan't\b|\bcannot\b|\bunable\b|không thể")

# Which tile is the result. Passed to page.evaluate, so it is self-contained; tests/test_flow_page.py runs it.
PAGE_JS = r"""
const flowScan = ({ files, approved, known, before, want, scroll }) => {
  if (!location.pathname.includes("/project/")) return null;
  // Tile and ingredient chip share the asset; only the size suffix after the last "=" differs.
  const asset = (url) => (url || "").replace(/=[^=]*$/, "");
  const chipImages = "flow-image-ingredient-chip img, flow-video-ingredient-chip img";
  const sources = new Set([...document.querySelectorAll(chipImages)].map((i) => asset(i.src)));
  const chips = [...document.querySelectorAll(
    "flow-chat-ingredient-row flow-image-ingredient-chip, flow-chat-ingredient-row flow-video-ingredient-chip")]
    .filter((c) => {
      const i = c.querySelector("img");
      return i ? i.complete && i.naturalWidth > 0 : c.matches("flow-video-ingredient-chip");
    }).length;
  // Whatever their shape, loaded or not: with one of these something was made.
  const fresh = [...document.querySelectorAll("flow-image-tile img")]
    .filter((i) => !before.includes(i.src) && !sources.has(asset(i.src)));
  const image = chips < files ? null : fresh.find((i) =>
    i.complete && Math.max(i.naturalWidth, i.naturalHeight) > 300 && i.src.startsWith("https://flow.google.com/asb/") &&
    Math.abs(i.naturalWidth / i.naturalHeight / want - 1) < 0.08);
  const thumb = (tile) => tile.querySelector("img.thumbnail");
  const all = [...document.querySelectorAll("flow-video-tile")];
  const ids = all.map(thumb).filter(Boolean).map((i) => asset(i.src));
  const ignored = new Set([...sources, ...known]);
  // With reference files nothing is generated before the approval: every tile until then is a source.
  const tiles = files && !approved ? [] : all.filter((t) => !thumb(t) || !ignored.has(asset(thumb(t).src)));
  const player = tiles.map((t) => t.querySelector("video")?.currentSrc)
    .find((url) => url && url.startsWith("https://flow.google.com/asb/") && !ignored.has(asset(url)));
  const tile = tiles.find(thumb);
  let at = null;
  if (scroll && tile && !player) {
    tile.scrollIntoView({ block: "center" });
    const r = tile.getBoundingClientRect();
    at = { x: r.x + r.width / 2, y: r.y + r.height / 2 };
  }
  return {
    chips, ids, at,
    image: image ? image.src : null,
    player: player || null,
    tiles: tiles.length,
    fresh: fresh.length,
    tileText: tiles.map((t) => t.innerText).join(" ").normalize("NFC"),
    thumbnail: !!tile,
  };
};
"""

# Opens Flow with one profile and waits for the box to type in: the part that check() shares.
OPENING = PAGE_JS + r"""
const fs = await import("node:fs/promises");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let pressed = false, approved = false, credits = null, reply = "", known = [];
const fail = (flow, message) => { throw Object.assign(new Error(message), { flow }); };
try {
  const deadline = Date.now() + TIMEOUT * 1000;
  // By id only: a missing one fails, never another profile, also not one with the same name.
  const profile = (await profiles()).find((p) => String(p.id) === PROFILE);
  if (!profile) fail("no_profile", "ego lite has no such account any more");
  const task = await createTaskSpace(SPACE, { profileId: profile.id });
  const page = task.page("p1");
  await page.goto("https://flow.google.com");
  const skip = "loc=role:button[name='Skip']";
  try {
    await page.waitForSelector(skip, { timeout: 8000 });
    await page.click(skip);
  } catch {} // no onboarding overlay
  const box = 'loc=css:[contenteditable="true"]';
  try {
    await page.waitForSelector(box, { timeout: 30000 });
  } catch {
    if (new URL(await page.url()).hostname === "accounts.google.com")
      fail("not_signed_in", "not signed in to Google");
    fail("no_access", "no access to Google Flow (the composer never appeared)");
  }
"""

# Types, presses generate once, waits and saves the result.
WORK = r"""  if (FILES.length) {
    const checkConsent = async () => {
      const asked = await page.evaluate(() => [...document.querySelectorAll('[role="dialog"], mat-dialog-container')]
        .some((d) => /I agree|Tôi đồng ý/i.test((d.innerText || "").normalize("NFC"))));
      // Accepting terms is the owner's decision: never click it.
      if (asked) fail("needs_consent", "Flow asks to accept its upload terms: open https://flow.google.com with this "
        + 'profile, add an image and a video once (Flow asks for each kind) and press "I agree, do not show again"');
    };
    const chooser = page.waitForFileChooser({ timeout: 15000 });
    chooser.catch(() => {});
    try {
      await page.click('loc=css:button[aria-label="Upload"], button[aria-label="Tải lên"]');
      await (await chooser).setFiles(FILES);
    } catch (err) {
      await checkConsent();
      fail("error", "Upload step failed: " + err.message);
    }
    const uploadEnd = Math.min(Date.now() + 90000, deadline);
    let alerts = "";
    for (;;) {
      await sleep(1000);
      await checkConsent();
      const state = await page.evaluate(() => ({
        files: [...document.querySelectorAll("button[aria-label]")].filter((b) =>
          /^(Remove uploaded|(Xóa|Xoá) .*tải lên)/i.test(b.getAttribute("aria-label").normalize("NFC"))).length,
        alerts: [...document.querySelectorAll('[role="alert"], simple-snack-bar')]
          .map((e) => (e.innerText || "").trim()).filter(Boolean).join(" "),
      }));
      alerts = state.alerts || alerts; // a snack bar disappears: keep its words
      if (state.files === FILES.length) break;
      if (Date.now() >= uploadEnd) fail(Date.now() >= deadline ? "timeout" : "error", `Upload step: Flow attached ${state.files} of ${FILES.length} files`
        + (alerts ? ": " + alerts.slice(0, 600) : ""));
    }
  }
  await page.click(box);
  await page.keyboard.insertText(TEXT);
  const before = await page.evaluate(() => [...document.images].map((i) => i.src));
  if (Date.now() >= deadline) fail("timeout", "Timed out before Start: nothing was generated");
  pressed = true; // set before clicking: from here on something may be generated
  await page.click('loc=css:button[aria-label="Start generation"], button[aria-label="Bắt đầu tạo"]');
  const tail = async () => " | page: " + await page.evaluate(() => document.body.innerText.slice(-300));
  // Everything on the page belongs to this request: each job is a new project.
  const probe = () => page.evaluate(() => {
    if (!location.pathname.includes("/project/")) return null;
    const norm = (s) => (s || "").normalize("NFC").replace(/\u2019/g, "'").trim();
    const labels = [...document.querySelectorAll("button[aria-label]")]
      .map((b) => b.getAttribute("aria-label").normalize("NFC"));
    const replies = [...document.querySelectorAll("flow-a2ui-message-renderer")]
      .map((r) => norm(r.innerText)).filter(Boolean);
    // Spend approval: the question sits in the block around the radio group.
    const group = [...document.querySelectorAll('[role="radiogroup"], mat-radio-group')]
      .find((g) => /Từ chối|\bReject\b/.test(norm(g.innerText)));
    let el = group;
    for (let i = 0; i < 3 && el?.parentElement && !/tín dụng|credit/i.test(norm(el.innerText)); i++) el = el.parentElement;
    return {
      idle: labels.some((l) => l === "Start generation" || l === "Bắt đầu tạo") &&
        !labels.some((l) => l === "Stop" || l === "Dừng"),
      reply: replies.at(-1) || "",
      question: el ? norm(el.innerText) : null,
      vi: !!group && norm(group.innerText).includes("Từ chối"),
    };
  });
  const FAILED = /generation failed|failed to generate|(couldn't|could not|unable to) generate|something went wrong|violat|policy|không thể tạo|không thành công|đã xảy ra lỗi|vi phạm|chính sách/i;
  const grace = KIND === "video" ? 15000 : 30000;
  let idleSince = null;
  const [w, h] = RATIO.split(":").map(Number);
  const scan = (scroll = false) =>
    page.evaluate(flowScan, { files: FILES.length, approved, known, before, want: w / h, scroll });
  const findVideo = async () => {
    const found = await scan(true);
    // Already playing: clicking again would only pause it.
    if (found?.player) return found.player;
    if (!found?.at) return null;
    // The <video> only exists after a click on the tile; hovering does nothing in the chat feed.
    await page.mouse.click(found.at.x, found.at.y);
    await sleep(3000);
    return (await scan())?.player;
  };
  const findImage = async () => (await scan())?.image;
  const waitForMedia = async () => {
    while (Date.now() < deadline) {
      await sleep(3000);
      const chat = await probe();
      const media = await scan();
      if (!chat || !media) continue;
      const state = { ...media, ...chat };
      reply = state.reply || reply;
      if (state.question && !approved) {
        idleSince = null;
        if (KIND !== "video") continue;
        const question = state.question;
        const videos = [...question.matchAll(/(?<![\d.,])(\d+(?:[.,]\d+)?)\s*video/gi)].map((m) => m[1]);
        const price = question.match(/(\d+(?:[.,]\d+)?)\s*(?:tín dụng|credit)/i);
        if (!price || !videos.length || videos.some((n) => n !== "1")) {
          await page.click(`loc=role:radio[name="${state.vi ? "Từ chối" : "Reject"}"]`);
          fail("error", "Rejected the spend approval: " + question.slice(0, 600));
        }
        if (state.chips < FILES.length) {
          await page.click(`loc=role:radio[name="${state.vi ? "Từ chối" : "Reject"}"]`);
          fail("error", `Rejected the spend approval: the references were not attached (${state.chips} of ${FILES.length})`);
        }
        if (FILES.length) known = state.ids; // nothing is generated yet: these tiles are all sources
        approved = true; // set before clicking: never approve twice
        credits = Number(price[1].replace(",", "."));
        await page.click(`loc=role:radio[name="${state.vi ? "Phê duyệt" : "Approve"}"]`);
        continue;
      }
      const src = await (KIND === "video" ? findVideo() : findImage());
      if (src) return src;
      if (!state.idle) { idleSince = null; continue; }
      idleSince ??= Date.now();
      if (Date.now() - idleSince < grace || state.thumbnail) continue;
      // No reply and no tile (an attached video can still be uploading) is never a failure.
      // Once approved (or a tile exists) a render takes minutes: idle alone proves nothing.
      if (!approved && !state.tiles && !state.fresh) {
        if (state.reply) fail("declined", "Flow did not start a generation");
      } else if (FAILED.test(state.reply + " " + state.tileText)) {
        reply = state.reply || state.tileText;
        fail("failed", "Flow reported that the generation failed");
      }
    }
    fail("timeout", `Timed out waiting for the generated ${KIND}` + (reply ? "" : await tail()));
  };
  const src = await waitForMedia();
  if (KIND === "video") {
  // fetch() from the Flow page fails on CORS: follow the redirect in a tab, then fetch same-origin.
    const p2 = await task.newPage();
    try {
      await p2.goto(src, { timeout: 30000 });
      const res = await p2.fetch(await p2.url(), { saveAs: OUT, timeout: 120000 });
      if (!res.ok) throw new Error("Video download failed: HTTP " + res.status);
    } finally {
      await p2.close();
    }
    await fs.writeFile(OUT + ".json", JSON.stringify({ mime: "video/mp4", credits }), "utf8");
  } else {
  const dataUrl = await page.evaluate(async (url) => {
    // The page shows a thumbnail; "=s0" is the original size.
    let res = await fetch(url.replace(/=[^=]*$/, "=s0"), { credentials: "include" }).catch(() => null);
    if (!res?.ok) res = await fetch(url, { credentials: "include" });
    if (!res.ok) throw new Error("Image download failed: HTTP " + res.status);
    const blob = await res.blob();
    return await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(blob);
    });
  }, src);
  const [head, b64] = dataUrl.split(",", 2);
  await fs.writeFile(OUT, Buffer.from(b64, "base64"));
  await fs.writeFile(OUT + ".json", JSON.stringify({ mime: head.slice(5).split(";")[0] }), "utf8");
  }
"""

ENDING = r"""} catch (err) {
  await fs.writeFile(OUT + ".json", JSON.stringify({ error: String((err && err.message) || err),
    code: (err && err.flow) || "error", reply: reply.slice(0, 600), credits, approved, pressed }), "utf8");
}
"""

SCRIPT = OPENING + WORK + ENDING
CHECK = OPENING + r"""  await fs.writeFile(OUT + ".json", JSON.stringify({ ok: true }), "utf8");
""" + ENDING

CLEANUP = r"""
const task = await useTaskSpace(SPACE);
await task.finish({ keep: [] });
"""

# Lists profiles only: no task space, so no profile is opened or signed in to.
PROFILES_SCRIPT = r"""
const fs = await import("node:fs/promises");
const list = (await profiles()).map((p) => ({ id: p.id, name: p.name }));
await fs.writeFile(OUT, JSON.stringify(list), "utf8");
"""


def build_script(body: str, **values) -> str:
    """Inputs enter the script only as JSON literals (ASCII-escaped), never as code."""
    return "".join(f"const {k} = {json.dumps(v)};\n" for k, v in values.items()) + body


def ego_dirs() -> list[Path]:
    """Where ego lite may be installed: registry entries, then the standard folders (Windows)."""
    if os.name != "nt":
        return []
    import winreg
    found = []
    current = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key, value in ((rf"{current}\App Paths\ego.exe", ""),
                           (rf"{current}\Uninstall\Citro Labs ego lite", "InstallLocation")):
            try:
                with winreg.OpenKey(hive, key) as opened:
                    text = str(winreg.QueryValueEx(opened, value)[0]).strip('"')
            except OSError:
                continue
            if text:
                found.append(Path(text) if value else Path(text).parent)
    return found + [Path(os.environ[name], "Citro Labs", "ego lite", "Application")
                    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(name)]


def find_ego() -> str | None:
    """ego-browser from PATH, else from the install. Resolved per call, so upgrades keep working."""
    exe = shutil.which("ego-browser")
    if exe or os.name != "nt":
        return exe
    candidates = [Path.home() / ".local/share/ego/active_version_dir/ego-browser.exe"]
    for base in ego_dirs():
        versions = sorted((p for p in base.glob("*") if re.fullmatch(r"\d+(\.\d+)+", p.name)),
                          key=lambda p: [int(n) for n in p.name.split(".")], reverse=True)
        candidates += [folder / "ego-browser.exe" for folder in (base / "Current", *versions)]
    return next((str(p) for p in candidates if p.is_file()), None)


def running() -> bool:
    found = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ego.exe", "/NH"], capture_output=True,
                           creationflags=NO_WINDOW, timeout=10)
    return b"ego.exe" in found.stdout.lower()


def open_outside(program: Path) -> None:
    """Start a program that lives on when the hub ends: the app runs the router in a job that kills all it started.
    The desktop's own explorer.exe starts it, the one called here only passes the path on."""
    subprocess.run([str(Path(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")), str(program)], timeout=30)


def open_ego() -> None:
    """Open ego lite when it is installed and not running."""
    app = next((p / "ego.exe" for p in ego_dirs() if (p / "ego.exe").is_file()), None)
    if app and not running():
        open_outside(app)
        for _ in range(20):
            time.sleep(1)
            if running():
                return time.sleep(4)  # until it answers ego-browser
        raise RuntimeError("ego lite did not start")


def ego_profiles(tmp) -> list[dict]:
    """The profiles of ego lite, [{"id", "name"}] by name. Opens none; ego lite must be running."""
    with tempfile.TemporaryDirectory(dir=tmp, ignore_cleanup_errors=True) as work:
        out = Path(work, "profiles.json")
        run_ego(build_script(PROFILES_SCRIPT, OUT=out.as_posix()), work, 15)
        if not out.is_file():
            raise RuntimeError("ego lite did not list its accounts")
        found = [{"id": str(p["id"]), "name": str(p["name"])} for p in json.loads(out.read_text(encoding="utf-8"))]
    return sorted(found, key=lambda p: p["name"].casefold())  # listed order = Auto order


def run_ego(script: str, workdir: str, timeout: float) -> str:
    """Run one ego-browser round; return its output. Kills the process tree on timeout."""
    exe = find_ego()
    if not exe:
        raise RuntimeError("ego lite is not installed")
    cmd = [exe, "nodejs"]
    if exe.lower().endswith((".cmd", ".bat")):
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/c", *cmd]
    path = Path(workdir, f"round-{uuid.uuid4().hex}.mjs")
    path.write_text(script, encoding="utf-8")
    with path.open("rb") as stdin:
        return _run(cmd, stdin, path.with_suffix(".log"), timeout)[1]


def _run(cmd, stdin, log: Path, timeout: float) -> tuple[int, str]:
    """-> (exit code, output). Output goes to a file, not a pipe: a surviving grandchild cannot hang us."""
    with log.open("wb") as out:
        proc = subprocess.Popen(cmd, stdin=stdin, stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                                   creationflags=NO_WINDOW, timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            proc.kill()
            proc.wait()
            raise RuntimeError(f"no end after {timeout:g} s") from None
    return proc.returncode, log.read_text(encoding="utf-8", errors="replace")


def find_winget() -> str | None:
    """From PATH, else where Windows keeps it: the app gives the router a short PATH."""
    alias = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WindowsApps", "winget.exe")
    return shutil.which("winget") or (alias if os.path.lexists(alias) else None)


def install(tmp, timeout: float = 900) -> None:
    """Install ego lite for this user. Only with the owner's consent: gateway/flow.py asks for it."""
    with tempfile.TemporaryDirectory(dir=tmp, ignore_cleanup_errors=True) as work:
        code, output = _run([find_winget(), "install", "-e", "--id", "CitroLabs.EgoLite", "--scope", "user", "--silent",
                             "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"],
                            subprocess.DEVNULL, Path(work, "winget.log"), timeout)
    if not find_ego():  # it may also say that there is nothing to do
        lines = [line.strip() for line in re.split(r"[\r\n]+", output) if re.search(r"\w", line)]
        said = lines[-1][:300] if lines else "it said nothing"
        raise RuntimeError(f"winget ended with {code & 0xFFFFFFFF:#x}: {said}")


def classify(code: str, reply: str, message: str = "") -> tuple[int, str]:
    """HTTP status and message for a failed attempt; reply is Flow's own text."""
    if code in ("not_signed_in", "no_access", "no_profile", "needs_consent"):
        return 503, message
    if code == "timeout":
        return 504, message + (f" | last Flow reply: {reply}" if reply else "")
    if code not in ("declined", "failed"):
        return 502, message
    text = unicodedata.normalize("NFC", reply).lower().replace("\u2019", "'")
    status = next((status for pattern, status in ((NO_CREDITS, 402), (POLICY, 400), (FAILURE, 502), (CANNOT, 400))
                   if pattern.search(text)), 502)
    return status, f"{message}: {reply}"


def build_text(prompt: str, ratio: str, kind: str, duration: int | None, resolution: str | None,
               attached: bool = False, mode: str | None = None) -> str:
    if mode == "edit":
        return f"Edit the attached video (do not create a new one from scratch, 1 video): {prompt}"
    if mode == "extend":
        return f"Extend the attached video by {duration} seconds, continuing seamlessly from its last frame (1 video). {prompt}"
    if kind == "video":
        reference = "Use the attached files as reference: " if attached else ""
        return f"create 1 video {duration} seconds, {ratio}, {resolution}. {reference}{prompt}"
    if attached:
        return f"Create exactly 1 image from the attached files, aspect ratio {ratio}: {prompt}"
    return f"Tạo đúng 1 hình ảnh: {prompt}, tỉ lệ {ratio}"


def _round(script: str, tmp, profile: str, timeout: float, limit: float, **values) -> tuple[dict, bytes]:
    """Run a page script in a task space of its own -> (what it reports, the file it saved)."""
    space = f"flow-{uuid.uuid4().hex}"
    with tempfile.TemporaryDirectory(dir=tmp, ignore_cleanup_errors=True) as work:
        out, meta = Path(work, "media.bin"), Path(work, "media.bin.json")
        try:
            output = run_ego(build_script(script, PROFILE=profile, TIMEOUT=timeout, SPACE=space, OUT=out.as_posix(),
                                          **values), work, limit)
            if not meta.is_file():
                print("flow: ego-browser said: " + output[-400:], flush=True)
                raise RuntimeError("ego lite gave no result")
            return json.loads(meta.read_text(encoding="utf-8")), out.read_bytes() if out.is_file() else b""
        finally:
            try:
                run_ego(build_script(CLEANUP, SPACE=space), work, 60)
            except Exception:  # noqa: BLE001 - cleanup is best effort
                pass


def check(tmp, profile: str) -> tuple[str, str]:
    """Open Flow until the box to type in shows, then close it: nothing is generated. -> ("ok" or a code, message)"""
    result, _ = _round(CHECK, tmp, profile, 60, 90)
    return ("ok", "") if result.get("ok") else (result.get("code", "error"), result["error"])


def generate(tmp, profile: str, prompt: str, ratio: str, timeout: int, kind: str = "image", files: list[str] = (),
             duration: int | None = None, resolution: str | None = None, mode: str | None = None
             ) -> tuple[int, str, dict]:
    """One attempt with one profile -> (HTTP status, code, {"message"} or {"data", "mime"})."""
    result, data = _round(SCRIPT, tmp, profile, timeout, timeout + (240 if kind == "video" else 60),  # extra download
                          TEXT=build_text(prompt, ratio, kind, duration, resolution, bool(files), mode),
                          FILES=list(files), RATIO=ratio, KIND=kind)
    if result.get("credits") is not None:
        print(f"flow {kind}: approved {result['credits']} credits", flush=True)
    if "error" in result:
        code = result.get("code", "error")
        status, message = classify(code, result.get("reply", ""), result["error"])
        if status == 402 and code == "declined" and not result.get("approved"):
            code = "no_credits"
        elif code == "failed" and kind == "image":
            status = 502  # an image was seen: whatever Flow says, it may have been charged
        elif code in ("timeout", "error") and (not result.get("pressed", True)
                                               or message.startswith("Rejected the spend approval")):
            code = "not_started"  # nothing was generated or charged
        return status, code, {"message": message}
    if kind == "video" and data[4:8] != b"ftyp":
        raise RuntimeError("the downloaded file is not an MP4")
    return 200, "ok", {"data": data, "mime": result["mime"]}
