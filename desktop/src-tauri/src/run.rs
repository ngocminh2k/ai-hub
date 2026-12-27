//! Runs the hub: does what `hub.rs` decides, reads what the processes say, and tells the tray and the window.
//! Everything goes through one channel to one thread, which sleeps when nothing happens.

use std::io::{pipe, BufRead, BufReader, PipeReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{ChildStdin, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::thread::{sleep, spawn};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Manager};

use crate::autostart::Autostart;
use crate::config::{Options, Paths, Process, Shipped};
use crate::firewall;
use crate::hub::{wait, Action, Health, Hub, Then, HUB_LOST};
use crate::leave;
use crate::log::Log;
use crate::pages;
use crate::procs::{self, Launch, Supervisor, Tree};
use crate::ui::Ui;

const LONGEST_LINE: u64 = 1 << 16;
const REPLACED: &str = "Một máy khác trong hub đã thành máy chủ. Máy này giờ là máy tham gia: không phải ghép lại, \
    và model ở đây vẫn dùng được.";
/// An adopted hub that is not ready by then gives way to the old one again.
const TRIAL: u64 = 60;
/// How long until `keep` is tried again.
const KEEP_AGAIN: Duration = Duration::from_secs(5);
const GIVEN_BACK: &str = "AI Hub chưa chạy thay hub cũ được, nên hub cũ đã được bật lại như trước. \
    Mở thư mục nhật ký để xem chi tiết.";
const NOT_GIVEN_BACK: &str =
    "AI Hub chưa chạy thay hub cũ được, và Windows không cho bật lại hub cũ. Mở Task Scheduler \
    và bật lại các tác vụ ghi trong old-tasks.json ở thư mục cấu hình.";
const READY_TO_GO: &str =
    "AI Hub đã dừng và không còn chạy cùng máy tính. Giờ kéo AI Hub từ Applications vào Thùng rác.";
/// Why not as an administrator: with Windows' Administrator Protection that is another account, in whose folders there is
/// no hub, and WebView2 may not start.
const NO_WINDOW: &str = "Không mở được cửa sổ của AI Hub. Phần chạy nền không bị ảnh hưởng.\n\n\
    Hãy chọn Thoát ở khay hệ thống rồi mở lại AI Hub như bình thường, không chọn \"Run as administrator\". \
    Nếu vẫn không được, khởi động lại máy. Chi tiết ở app.log trong thư mục nhật ký.";
const DAY: Duration = Duration::from_secs(24 * 3600);

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Command {
    Open,
    Section(&'static str), // the hub's page, at one of its parts: "/#moi"
    Machine,
    Restart,
    Autostart,
    Logs,
    Files,
    Download,
    Quit,
    QuitNow,
    Closed, // the window
    Promote,
    Leave,   // "Chuẩn bị gỡ": quit, and take back what the app has changed in the system
    Adopted, // an old hub was switched off for this one
}

pub enum Input {
    Frame(u64, Frame),
    Listening(u64),
    Exited(u64, i32),
    Do(Command),
    Release(String),
    Firewall, // its rules may have changed
    Promoted(Result<Value, Refusal>),
    Host((u64, String), String), // the hub's host now, and its name
}

/// Why something was not done: a code for the page, and words for the log.
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct Refusal {
    pub reason: String,
    pub text: String,
}

impl Refusal {
    pub fn new(reason: &str, text: impl Into<String>) -> Self {
        Self { reason: reason.into(), text: text.into() }
    }
}

/// What a process says after `@aihub `.
#[derive(Deserialize)]
pub struct Frame {
    v: u32,
    state: String,
    reason: Option<String>,
    #[serde(default)]
    jobs: Vec<Job>,
}

#[derive(Clone, Deserialize, PartialEq, Serialize)]
pub struct Job {
    id: String,
    model: String,
}

/// All that the tray and the window show.
#[derive(Clone, Default, PartialEq, Serialize)]
pub struct Shown {
    pub tray: &'static str, // good, attention, stopped
    pub line: String,
    pub view: &'static str, // none, starting, restarting, error, hub
    pub error: String,
    pub role: Option<String>,
    pub jobs: Vec<Job>,
    pub update: Option<String>,
    pub router: u64,   // another number: another router, so the page must be opened again
    pub lan: bool,     // other machines may reach the hub of this one
    pub healthy: bool, // all parts are ready, whoever can reach them
    pub promoting: bool,
    pub refused: Option<Refusal>, // why it did not become the host
    pub host: Option<String>,     // the name of the machine that took over as the host
}

/// The tray's menu: (id, text). The first line only informs.
pub fn menu(shown: &Shown) -> Vec<(&'static str, String)> {
    let mut items = vec![("line", shown.line.clone()), ("open", "Mở AI Hub".into())];
    if shown.role.as_deref() == Some("host") {
        items.push(("invite", "Mời máy…".into()));
    }
    items.extend([
        ("machine", "Máy này".into()),
        ("restart", "Khởi động lại".into()),
        ("autostart", "Chạy cùng máy tính".into()),
        ("logs", "Mở thư mục nhật ký".into()),
    ]);
    items.extend(shown.update.iter().map(|version| ("download", format!("Có bản mới: {version}"))));
    items.push(("quit", "Thoát".into()));
    items
}

struct Running {
    run: u64,
    pid: u32,
    stdin: Option<ChildStdin>,
    tree: Tree,
    jobs: Vec<Job>,
}

struct Part {
    process: Process,
    log: Arc<Mutex<Log>>,
    now: Option<Running>,
    holder: Option<(u16, String)>, // who had the port it wanted
}

pub struct Runner {
    options: Options,
    paths: Arc<Paths>,
    shipped: Shipped,
    supervisor: Arc<Supervisor>,
    ui: Option<Ui>,
    autostart: Option<Autostart>,
    leaving: bool,
    send: Sender<Input>,
    inbox: Receiver<Input>,
    log: Log,
    parts: Vec<Part>,
    hub: Option<Hub>,
    since: Instant, // when `hub` was made
    flips: usize,   // role changes in a row that came quickly
    role: Option<String>,
    trial: Option<Instant>, // until when an adopted hub has to be ready; then when to try `keep` again
    good: bool,             // it did get ready: never given back, whatever happens to `keep`
    promoting: bool,        // this machine is becoming the host: its files change, so nothing starts or ends meanwhile
    refused: Option<Refusal>,
    changing: Arc<Mutex<()>>, // held by a page while it writes the hub's files
    // ponytail: in memory, so a host that changed while this app was off is no news; keep it in a file if it should be
    host: Option<(u64, String)>, // (epoch, host_id) of the hub's host, as last seen
    new_host: Option<String>,
    seen: Arc<Mutex<Shown>>, // `shown`, for the app's own pages
    error: String,
    was_good: bool,
    update: Option<String>,
    shown: Shown,
    runs: u64,
}

impl Runner {
    pub fn new(options: Options, paths: Paths, shipped: Shipped, supervisor: Supervisor) -> Self {
        let (send, inbox) = channel();
        Self {
            log: Log::new(&paths.state.join("logs"), "app"),
            options,
            paths: Arc::new(paths),
            shipped,
            supervisor: Arc::new(supervisor),
            ui: None,
            autostart: None,
            leaving: false,
            send,
            inbox,
            parts: vec![],
            hub: None,
            since: Instant::now(),
            flips: 0,
            role: None,
            trial: None,
            good: false,
            promoting: false,
            refused: None,
            changing: Arc::default(),
            host: None,
            new_host: None,
            seen: Arc::default(),
            error: String::new(),
            was_good: false,
            update: None,
            shown: Shown::default(),
            runs: 0,
        }
    }

    pub fn sender(&self) -> Sender<Input> {
        self.send.clone()
    }

    /// With a tray and a window. Without this: --headless.
    pub fn attach(&mut self, app: &AppHandle, data: PathBuf) -> crate::ui::Result<()> {
        if let Some(paths) = Arc::get_mut(&mut self.paths) {
            paths.lan_mark = Some(data.join("lan-open"));
            paths.firewall.clone_from(&self.shipped.firewall);
        }
        app.manage(pages::Desk::new(&self.send, &self.supervisor, &self.paths, &self.seen, &self.changing));
        std::fs::create_dir_all(&data)?;
        let autostart = Autostart::new(app, &self.options, &self.shipped, &data);
        app.manage(autostart.clone());
        self.autostart = Some(autostart.clone());
        self.ui = Some(Ui::new(app, self.send.clone(), data, &self.paths, &self.shipped, autostart)?);
        Ok(())
    }

    /// Until the user quits. Returns the exit code.
    pub fn run(mut self) -> i32 {
        if self.ui.is_some() {
            self.watch_releases();
            self.watch_firewall();
            self.settle_autostart();
            if !self.options.autostart {
                let _ = self.send.send(Input::Do(Command::Open));
            }
        }
        if self.paths.good_mark().exists() {
            (self.trial, self.good) = (Some(Instant::now()), true);
        }
        self.start(None);
        self.listen_to_stdin(); // only now: a pairing code on stdin was for `start`
        loop {
            if self.options.headless && self.hub.is_none() {
                return 1; // nobody is there to try again
            }
            self.judge_trial();
            let now = Instant::now();
            let todo = self.hub.as_mut().map(|h| h.poll(now)).unwrap_or_default();
            todo.into_iter().for_each(|action| self.act(action));
            match self.hub.as_ref().and_then(Hub::stopped).filter(|_| !self.promoting) {
                Some(Then::Quit) => {
                    self.farewell();
                    return 0;
                }
                Some(Then::Restart) => {
                    let before = self.role.clone();
                    self.start(before);
                    continue;
                }
                None => {}
            }
            let complete = self.show();
            // A tray that could not be drawn (no taskbar yet) is tried again.
            let retry = (!complete).then(|| Instant::now() + Duration::from_secs(5));
            let wake = self
                .hub
                .as_ref()
                .and_then(|h| h.wake(Instant::now()))
                .into_iter()
                .chain(retry)
                .chain(self.trial.filter(|end| *end > now))
                .min();
            let input = match wake {
                Some(at) => self.inbox.recv_timeout(at.saturating_duration_since(Instant::now())),
                None => self.inbox.recv().map_err(|_| RecvTimeoutError::Disconnected),
            };
            if let Ok(input) = input {
                if self.handle(input) {
                    self.farewell();
                    return 0;
                }
            }
        }
    }

    // ---- starting ----

    /// Asks which role this machine has and starts over with its processes. `before`: the role until now.
    fn start(&mut self, before: Option<String>) {
        (self.hub, self.was_good) = (None, false);
        self.error.clear();
        self.parts.clear();
        self.paths.look_at_firewall();
        self.show();
        if self.trial.is_none() && self.left_half_way() {
            return self.give_back(); // it did not get ready, or the app ended before that was known
        }
        self.start_role(before);
        if self.hub.is_none() && !self.good && self.trial.take().is_some() {
            self.give_back();
        }
    }

    fn start_role(&mut self, before: Option<String>) {
        match self.role_now() {
            Ok(role) => {
                if (self.role.as_deref(), role.as_deref()) == (Some("host"), Some("worker")) && self.ui.is_some() {
                    spawn(|| procs::tell(REPLACED, false));
                }
                self.role = role;
            }
            Err(why) => return self.fail(why),
        }
        let Some(role) = self.role.clone() else { return };
        if role == "host" {
            if let Err(why) = ports_are_free(&self.paths, 5) {
                return self.fail(why);
            }
        }
        // A process that says "the role changed" when it did not must not make us spin.
        let now = Instant::now();
        let quick = before.as_ref() == Some(&role) && now - self.since < Duration::from_secs(60);
        self.flips = if quick { self.flips + 1 } else { 0 };
        let not_before = if self.flips > 1 { now + wait(self.flips - 1) } else { now };
        self.since = now;

        let list: Vec<_> = self.shipped.processes.iter().filter(|p| p.roles.contains(&role)).cloned().collect();
        self.hub = Some(Hub::new(&list, now, not_before));
        let logs = self.paths.state.join("logs");
        let part = |process: Process| Part {
            log: Arc::new(Mutex::new(Log::new(&logs, &process.id))),
            process,
            now: None,
            holder: None,
        };
        self.parts = list.into_iter().map(part).collect();
        self.say(json!({"event": "starting", "role": role}));
    }

    // ---- a hub that was adopted ----

    fn judge_trial(&mut self) {
        let (Some(until), Some(hub)) = (self.trial, &mut self.hub) else { return };
        let now = Instant::now();
        if hub.stopping.is_some() {
            return;
        }
        if self.good && now < until {
            return;
        }
        if self.good || hub.health(now) == Health::Good {
            self.good = true;
            let mark = self.paths.good_mark(); // for the next start, if this one cannot do it
            let _ = std::fs::write(&mark, "");
            match self.ask("keep", json!({})) {
                Ok(_) => {
                    (self.trial, self.good) = (None, false);
                    let _ = std::fs::remove_file(mark);
                    self.autostart.iter().for_each(Autostart::keep);
                    self.say(json!({"event": "adopted"}));
                }
                Err(why) => {
                    self.log.note(&why.text);
                    self.trial = Some(Instant::now() + KEEP_AGAIN);
                }
            }
        } else if now >= until || hub.has_failed() {
            self.trial = None;
            hub.stop(Then::Restart); // and then `start` gives back
        }
    }

    /// A page may be switching the old hub off right now: then what it leaves counts.
    fn left_half_way(&self) -> bool {
        !self.good && self.paths.is_trial() && {
            let _done = self.changing.lock().unwrap_or_else(|e| e.into_inner());
            self.paths.is_trial()
        }
    }

    /// The app ended between switching autostart on and the rest: before the old tasks were off, or after `keep`.
    fn settle_autostart(&self) {
        if let Some(autostart) = self.autostart.as_ref().filter(|_| !self.paths.is_trial()) {
            match self.paths.state.join("old-tasks.json").exists() {
                true => autostart.keep(),
                false => autostart.undo(),
            }
        }
    }

    /// The last thing before the app ends. Nothing of the hub runs any more.
    fn farewell(&mut self) {
        if self.left_half_way() {
            self.give_back();
        }
        if self.leaving {
            let off = self.autostart.as_ref().is_none_or(|a| a.set(false));
            let _ = self.paths.lan_mark.as_ref().map(std::fs::remove_file);
            self.say(json!({"event": "left", "autostart_off": off}));
            procs::tell(&leave::kept(&self.paths, READY_TO_GO), false);
        }
    }

    /// The old hub runs again as before. This app's own has ended.
    fn give_back(&mut self) {
        self.role = None;
        let _ = ports_are_free(&self.paths, 15);
        let done = self.ask("give-back", json!({}));
        if done.is_ok() {
            self.autostart.iter().for_each(Autostart::undo);
        } // else the next start tries again
        self.say(json!({"event": "given back", "done": done.is_ok()}));
        self.fail(match done {
            Ok(_) => Refusal::new("given_back", GIVEN_BACK),
            Err(why) => Refusal::new(&why.reason, format!("{NOT_GIVEN_BACK} ({})", why.text)),
        });
    }

    fn fail(&mut self, why: Refusal) {
        self.log.note(&why.text);
        self.error = why.text;
        self.show();
    }

    fn role_now(&mut self) -> Result<Option<String>, Refusal> {
        let status = self.ask("status", json!({}))?;
        let role = |answer: &Value| answer["role"].as_str().map(String::from);
        if role(&status).as_deref() == Some("host") {
            let record = std::fs::read(self.paths.state.join("host.json")).unwrap_or_default();
            self.role = role(&status);
            self.host = pages::host_pair(&serde_json::from_slice(&record).unwrap_or_default());
            self.new_host = None;
            // Another machine may have taken over while this one was off. Not knowing must not keep the hub down.
            return Ok(match self.ask("check-host", json!({})) {
                Ok(answer) => role(&answer).or(role(&status)),
                Err(why) => {
                    self.log.note(&why.text);
                    role(&status)
                }
            });
        }
        if role(&status).is_some() || !self.options.headless {
            return Ok(role(&status));
        }
        let models = &status["models_dir"];
        if self.options.role.as_deref() == Some("host") {
            self.ask("init", json!({"models_dir": models, "port": self.paths.nats_port()}))?;
        } else {
            let mut line = String::new(); // {"code", "host"?, "port"?}
            std::io::stdin().read_line(&mut line).map_err(|e| Refusal::new("error", e.to_string()))?;
            let mut pair: Value = serde_json::from_str(&line).unwrap_or_default();
            if !pair.is_object() {
                return Err(Refusal::new("bad_request", "Cần một dòng JSON có mã ghép trên stdin."));
            }
            pair["models_dir"] = models.clone();
            self.ask("pair", pair)?;
        }
        Ok(role(&self.ask("status", json!({}))?))
    }

    fn ask(&mut self, verb: &str, input: Value) -> Result<Value, Refusal> {
        ask(&self.supervisor, &self.paths, &mut self.log, verb, input)
    }

    /// Makes this member the host. It can take minutes, so not in this thread; `Input::Promoted` is the end of it.
    fn promote(&mut self) {
        if self.promoting || self.hub.is_none() || self.role.as_deref() != Some("worker") {
            return;
        }
        if self.ui.is_some() && !self.paths.lan() {
            // It would answer nobody, and the old host would have stopped for it.
            self.refused = Some(Refusal::new("lan_closed", "the firewall step comes first"));
            return;
        }
        (self.promoting, self.refused) = (true, None);
        let (send, supervisor, paths) = (self.send.clone(), self.supervisor.clone(), self.paths.clone());
        spawn(move || {
            let mut log = Log::new(&paths.state.join("logs"), "promote");
            let done = pages::ready_for(&paths, None, true)
                .and_then(|()| ask(&supervisor, &paths, &mut log, "promote", json!({})));
            let _ = send.send(Input::Promoted(done));
        });
    }

    // ---- running ----

    fn act(&mut self, action: Action) {
        match action {
            Action::Start(i) => {
                self.runs += 1;
                let run = self.runs;
                let id = self.parts[i].process.id.clone();
                match self.launch(i, run) {
                    Ok(running) => {
                        self.say(json!({"event": "spawned", "id": id, "pid": running.pid}));
                        self.parts[i].now = Some(running);
                    }
                    Err(e) => {
                        self.log.note(&format!("cannot start {id}: {e}"));
                        self.ended(i, 1);
                    }
                }
            }
            Action::Ask(i) => {
                if let Some(stdin) = self.parts[i].now.as_mut().and_then(|r| r.stdin.as_mut()) {
                    let _ = stdin.write_all(b"{\"v\":1,\"cmd\":\"stop\"}\n"); // gone already: its exit is on the way
                }
            }
            Action::Kill(i) => {
                if let Some(running) = &self.parts[i].now {
                    running.tree.kill();
                }
            }
        }
    }

    fn launch(&self, i: usize, run: u64) -> std::io::Result<Running> {
        let part = &self.parts[i];
        let (reader, writer) = pipe()?;
        let errors = writer.try_clone()?;
        let (mut child, tree) = self.supervisor.spawn(&self.paths.launch(&part.process), |c| {
            c.stdin(Stdio::piped()).stdout(writer).stderr(errors);
        })?;
        let (pid, stdin) = (child.id(), child.stdin.take());
        note(&part.log, &format!("started, pid {pid}"));

        let ended = Arc::new(AtomicBool::new(false));
        let port = self.paths.ready_port(&part.process);
        let (read_all, all_read) = channel::<()>();
        let (send, log) = (self.send.clone(), part.log.clone());
        spawn(move || {
            read(reader, port.is_none(), run, &send, &log);
            drop(read_all);
        });
        if let Some(port) = port {
            let (send, ended) = (self.send.clone(), ended.clone());
            spawn(move || {
                let address = SocketAddr::from(([127, 0, 0, 1], port));
                while !ended.load(Ordering::Relaxed) {
                    // Its own port, not that of a program that was there first.
                    let open = TcpStream::connect_timeout(&address, Duration::from_millis(500)).is_ok();
                    if open && procs::listens(pid, port) && !ended.load(Ordering::Relaxed) {
                        let _ = send.send(Input::Listening(run));
                        break;
                    }
                    sleep(Duration::from_millis(100));
                }
            });
        }
        let (send, log, rest) = (self.send.clone(), part.log.clone(), tree.clone());
        spawn(move || {
            let code = child.wait().ok().and_then(|status| status.code()).unwrap_or(1);
            ended.store(true, Ordering::Relaxed);
            rest.sweep();
            let _ = all_read.recv_timeout(Duration::from_secs(2)); // its last words come before its end
            note(&log, &format!("ended with code {code}"));
            let _ = send.send(Input::Exited(run, code));
        });
        Ok(Running { run, pid, stdin, tree, jobs: vec![] })
    }

    /// Returns true to leave at once.
    fn handle(&mut self, input: Input) -> bool {
        let now = Instant::now();
        let find = |parts: &[Part], run| parts.iter().position(|p| p.now.as_ref().is_some_and(|r| r.run == run));
        match input {
            Input::Listening(run) => {
                if let (Some(i), Some(hub)) = (find(&self.parts, run), &mut self.hub) {
                    hub.ready(i, now);
                }
            }
            Input::Frame(run, frame) => {
                if let (Some(i), Some(hub)) = (find(&self.parts, run), &mut self.hub) {
                    match frame.state.as_str() {
                        "ready" => {
                            let again = !hub.is_ready(i);
                            hub.ready(i, now);
                            if again && self.role.as_deref() == Some("worker") {
                                self.look_for_host();
                            }
                        }
                        _ => hub.degraded(i, frame.reason, now),
                    }
                    if let Some(running) = &mut self.parts[i].now {
                        running.jobs = frame.jobs;
                    }
                }
            }
            Input::Exited(run, code) => {
                if let Some(i) = find(&self.parts, run) {
                    self.ended(i, code);
                }
            }
            Input::Promoted(done) => {
                self.promoting = false;
                self.say(match &done {
                    Ok(answer) => json!({"event": "promoted", "epoch": answer["epoch"]}),
                    Err(why) => json!({"event": "not promoted", "text": why.text}),
                });
                match (done, &mut self.hub) {
                    (Ok(_), Some(hub)) => hub.stop(Then::Restart),
                    (Err(why), _) => self.refused = Some(why),
                    _ => {}
                }
            }
            Input::Host(pair, name) => self.host_is(pair, name),
            Input::Do(Command::Promote) => self.promote(),
            Input::Do(Command::Adopted) => {
                if self.hub.is_none() {
                    self.good = false;
                    self.trial = Some(now + Duration::from_secs(self.shipped.trial_seconds.unwrap_or(TRIAL)));
                    self.start(None);
                }
            }
            Input::Firewall => {
                let was = self.paths.lan();
                if !self.promoting && self.paths.look_at_firewall() != was && self.role.as_deref() == Some("host") {
                    if let Some(hub) = &mut self.hub {
                        hub.stop(Then::Restart); // to listen where it may now
                    }
                }
            }
            Input::Release(version) => self.update = Some(version),
            Input::Do(Command::Restart) => match &mut self.hub {
                Some(hub) => hub.stop(Then::Restart),
                None => self.start(None),
            },
            Input::Do(Command::Quit) if self.ui.is_some() && !self.shown.jobs.is_empty() => {
                let (send, text) = (self.send.clone(), leaving(&self.shown.jobs));
                spawn(move || procs::tell(&text, true).then(|| send.send(Input::Do(Command::QuitNow))));
            }
            Input::Do(command @ (Command::Quit | Command::QuitNow | Command::Leave)) => {
                self.leaving |= command == Command::Leave;
                match &mut self.hub {
                    Some(hub) => hub.stop(Then::Quit),
                    None => return true,
                }
            }
            Input::Do(command) => {
                if let Some(ui) = &mut self.ui {
                    if let Err(e) = ui.command(command, &self.shown) {
                        self.log.note(&format!("{command:?}: {e}"));
                        if matches!(command, Command::Open | Command::Section(_) | Command::Machine) {
                            spawn(|| procs::tell(NO_WINDOW, false));
                        }
                    }
                }
            }
        }
        false
    }

    /// A member is connected: which host does the hub have now? Its page may start later than its NATS.
    fn look_for_host(&self) {
        let (send, paths) = (self.send.clone(), self.paths.clone());
        spawn(move || {
            for _ in 0..6 {
                if let Some((pair, name)) = pages::hub_of(&paths).and_then(|(_, hub)| {
                    Some((pages::host_pair(&hub)?, hub["name"].as_str().unwrap_or_default().to_owned()))
                }) {
                    let _ = send.send(Input::Host(pair, name));
                    return;
                }
                sleep(Duration::from_secs(5));
            }
        });
    }

    fn host_is(&mut self, pair: (u64, String), name: String) {
        if self.role.as_deref() != Some("worker") || self.host.as_ref().is_some_and(|seen| *seen >= pair) {
            return; // an answer from before
        }
        if self.host.replace(pair).is_some() {
            self.say(json!({"event": "host changed", "name": name}));
            self.new_host = Some(if name.is_empty() { "Máy khác".into() } else { name });
        }
    }

    fn ended(&mut self, i: usize, code: i32) {
        let part = &mut self.parts[i];
        part.now = None;
        let port = match part.process.id.as_str() {
            "router" => Some(self.paths.router_port),
            _ => self.paths.ready_port(&part.process),
        };
        part.holder = port.and_then(|port| Some((port, procs::listener(port)?.1)));
        self.say(json!({"event": "exited", "id": self.parts[i].process.id, "code": code}));
        if let Some(hub) = &mut self.hub {
            hub.exited(i, code, Instant::now());
        }
    }

    // ---- showing ----

    /// Tells the tray, the window and stdout when something changed. False: the tray could not be drawn.
    fn show(&mut self) -> bool {
        let shown = self.look();
        if shown != self.shown {
            let mut event = json!({"event": "state"});
            for (name, value) in serde_json::to_value(&shown).unwrap_or_default().as_object().into_iter().flatten() {
                event[name] = value.clone();
            }
            event["menu"] = json!(menu(&shown).into_iter().map(|(_, text)| text).collect::<Vec<_>>());
            self.say(event);
            if shown.line != self.shown.line {
                self.log.note(&shown.line);
            }
            self.shown = shown;
            self.seen.lock().unwrap_or_else(|e| e.into_inner()).clone_from(&self.shown);
        }
        self.ui.as_mut().is_none_or(|ui| ui.show(&self.shown))
    }

    fn look(&mut self) -> Shown {
        let now = Instant::now();
        let router = self.parts.iter().find(|p| p.process.id == "router").and_then(|p| p.now.as_ref());
        let mut shown = Shown {
            tray: "stopped",
            role: self.role.clone(),
            update: self.update.clone(),
            jobs: self.parts.iter().flat_map(|p| p.now.iter()).flat_map(|r| r.jobs.clone()).collect(),
            router: router.map_or(0, |r| r.run),
            lan: self.paths.lan(),
            promoting: self.promoting,
            refused: self.refused.clone(),
            host: self.new_host.clone(),
            ..Shown::default()
        };
        let Some(hub) = &self.hub else {
            (shown.line, shown.view) = match () {
                () if !self.error.is_empty() => (format!("Đã dừng: {}", self.error), "error"),
                () if self.shown.view.is_empty() => ("Đang khởi động…".into(), "starting"),
                () if self.role.is_none() => ("Chưa thiết lập".into(), "none"),
                () => ("Đang khởi động lại…".into(), "restarting"),
            };
            shown.error.clone_from(&self.error);
            return shown;
        };
        if let Some(then) = hub.stopping {
            shown.line = if then == Then::Quit { "Đang dừng…" } else { "Đang khởi động lại…" }.into();
            shown.view = "restarting";
            return shown;
        }
        let bad: Vec<_> = hub.bad(now).into_iter().map(|(i, reason)| self.describe(i, reason)).collect();
        let bad = bad.join("; ");
        let health = hub.health(now);
        self.was_good |= health == Health::Good;
        shown.healthy = health == Health::Good;
        (shown.tray, shown.line) = match health {
            Health::Good if shown.role.as_deref() == Some("worker") => match &shown.host {
                Some(name) => ("good", format!("Đã nối với hub. {name} đang là máy chủ")),
                None => ("good", "Đã nối với hub".into()),
            },
            Health::Good if self.ui.is_some() && !shown.lan => {
                ("attention", "Chạy tốt trên máy này. Máy khác chưa vào được".into())
            }
            Health::Good => ("good", "Chạy tốt".into()),
            Health::Settling if self.was_good => ("good", format!("Đang mở lại: {}", hub.unready().join(", "))),
            Health::Settling => ("stopped", "Đang khởi động…".into()),
            Health::Bad => ("attention", format!("Cần chú ý: {bad}")),
            Health::Dead => ("stopped", format!("Đã dừng: {bad}")),
        };
        shown.view = match () {
            () if hub.is_up("router") => "hub",
            () if hub.has_failed() => "error",
            () if self.was_good => "restarting",
            () => "starting",
        };
        if shown.view == "error" {
            let taken = self.parts.iter().filter(|p| p.now.is_none()).find_map(|p| p.holder.as_ref());
            shown.error = taken.map_or(bad, |(port, program)| port_taken(*port, program));
        }
        shown
    }

    fn describe(&self, i: usize, reason: Option<&str>) -> String {
        let part = &self.parts[i];
        let why = match (&part.holder, reason) {
            (Some((port, program)), _) if part.now.is_none() => {
                format!("cổng {port} đang do chương trình {program} giữ")
            }
            (_, Some(HUB_LOST)) => "mất kết nối với hub".into(),
            (_, Some("port_in_use")) => "cổng đang có chương trình khác giữ".into(),
            (_, Some("bad_config")) => "cấu hình sai, xem nhật ký".into(),
            (_, Some(other)) => other.chars().filter(|c| !c.is_control()).take(80).collect(),
            (_, None) => return part.process.id.clone(),
        };
        format!("{} ({why})", part.process.id)
    }

    /// One line of JSON on stdout: what the tests, and whoever runs `--headless`, go by.
    fn say(&mut self, event: Value) {
        if event["event"] != "state" {
            self.log.note(&event.to_string());
        }
        let _ = writeln!(std::io::stdout(), "{event}"); // not println, which panics when nobody reads
    }

    // ---- from outside ----

    /// {"cmd": "open" | "machine" | "restart" | "promote" | "stop"}, a line each. Nobody there: nothing to do.
    fn listen_to_stdin(&self) {
        let send = self.send.clone();
        spawn(move || {
            for line in std::io::stdin().lines().map_while(Result::ok) {
                let command = match serde_json::from_str::<Value>(&line).unwrap_or_default()["cmd"].as_str() {
                    Some("open") => Command::Open,
                    Some("machine") => Command::Machine,
                    Some("restart") => Command::Restart,
                    Some("promote") => Command::Promote,
                    Some("stop") => Command::Quit,
                    _ => continue,
                };
                let _ = send.send(Input::Do(command));
            }
        });
    }

    fn watch_firewall(&self) {
        let (send, paths) = (self.send.clone(), self.paths.clone());
        spawn(move || {
            while send.send(Input::Firewall).is_ok() {
                firewall::wait_for_change(paths.firewall.as_ref());
            }
        });
    }

    fn watch_releases(&self) {
        let (send, url) = (self.send.clone(), self.shipped.release.url.clone());
        spawn(move || loop {
            // curl is part of Windows 10, 11 and macOS and uses their certificates. No answer: no news, no message.
            // -q: not the user's settings. Nothing about the machine or the user is sent.
            let options = ["-q", "-sf", "--max-time", "30", "--max-filesize", "65536", "-A", "aihub", &url];
            let answer = procs::curl().args(options).stdin(Stdio::null()).output().map(|o| o.stdout);
            let news: Value = serde_json::from_slice(&answer.unwrap_or_default()).unwrap_or_default();
            if let Some(version) = news["version"].as_str().filter(|v| newer(v, env!("CARGO_PKG_VERSION"))) {
                let _ = send.send(Input::Release(version.into()));
            }
            sleep(DAY);
        });
    }
}

/// `python -m hub app <verb>`: a line of JSON in, a line of JSON out.
pub fn ask(supervisor: &Supervisor, paths: &Paths, log: &mut Log, verb: &str, input: Value) -> Result<Value, Refusal> {
    let launch = Launch {
        exe: paths.python.clone(),
        args: ["-B", "-s", "-m", "hub", "app", verb].map(String::from).to_vec(),
        cwd: paths.app.clone(),
        env: paths.environment(),
    };
    let cannot = |e: std::io::Error| Refusal::new("no_python", format!("Không chạy được Python của AI Hub: {e}"));
    let (reader, writer) = pipe().map_err(cannot)?;
    let errors = writer.try_clone().map_err(cannot)?;
    let (mut child, tree) = supervisor
        .spawn(&launch, |c| {
            c.stdin(Stdio::piped()).stdout(writer).stderr(errors);
        })
        .map_err(cannot)?;
    if let Some(mut stdin) = child.stdin.take() {
        let _ = writeln!(stdin, "{input}"); // ended already: its answer, or none, says so
    }
    let (send, answer) = channel();
    spawn(move || {
        let lines = BufReader::new(reader.take(1 << 20)).lines().map_while(Result::ok);
        let _ = send.send(lines.collect::<Vec<_>>());
    });
    let patience = match verb {
        "promote" | "take-over" | "give-back" => 240,
        _ => 60,
    };
    let lines = answer.recv_timeout(Duration::from_secs(patience)).unwrap_or_default();
    tree.kill();
    let _ = child.wait();
    for line in lines.iter().rev() {
        let Ok(answer) = serde_json::from_str::<Value>(line) else { continue };
        if answer["ok"] == true {
            return Ok(answer);
        }
        if let Some(message) = answer["message"].as_str() {
            let reason = answer["reason"].as_str().unwrap_or("error");
            return Err(Refusal::new(reason, format!("{message} ({verb}: {reason})")));
        }
    }
    lines.iter().for_each(|line| log.line(line.as_bytes()));
    Err(Refusal::new("no_answer", format!("Python của AI Hub không trả lời ({verb}). Xem nhật ký.")))
}

/// Waits `patience` seconds for them: those of a hub that has just ended need a moment.
pub fn ports_are_free(p: &Paths, patience: u64) -> Result<(), Refusal> {
    let deadline = Instant::now() + Duration::from_secs(patience);
    for port in [p.nats_port(), p.router_port, p.pair_port] {
        while let Some((_, holder)) = procs::listener(port) {
            if Instant::now() > deadline {
                return Err(Refusal::new("port_taken", port_taken(port, &holder)));
            }
            sleep(Duration::from_millis(200));
        }
    }
    Ok(())
}

fn port_taken(port: u16, program: &str) -> String {
    format!("Cổng {port} đang do chương trình {program} giữ. Tắt chương trình đó rồi thử lại.")
}

fn note(log: &Mutex<Log>, text: &str) {
    log.lock().unwrap_or_else(|e| e.into_inner()).note(text);
}

/// What a process prints: frames to the runner, all else to its log.
fn read(from: PipeReader, frames: bool, run: u64, send: &Sender<Input>, log: &Mutex<Log>) {
    let mut from = BufReader::new(from);
    let mut line = Vec::new();
    loop {
        line.clear();
        // A line that never ends arrives in pieces.
        match from.by_ref().take(LONGEST_LINE).read_until(b'\n', &mut line) {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let text = line.trim_ascii_end();
        if let Some(frame) = text.strip_prefix(b"@aihub ").filter(|_| frames) {
            match serde_json::from_slice::<Frame>(frame) {
                Ok(frame) if frame.v == 1 => drop(send.send(Input::Frame(run, frame))),
                _ => note(log, "a line of the app channel that cannot be read"),
            }
        } else if !text.is_empty() {
            log.lock().unwrap_or_else(|e| e.into_inner()).line(text);
        }
    }
}

fn leaving(jobs: &[Job]) -> String {
    let models: Vec<_> = jobs.iter().map(|j| j.model.as_str()).collect();
    format!(
        "Máy này đang chạy {} việc: {}.\n\nThoát thì việc được chờ thêm tối đa 10 giây, rồi hub dừng. Thoát?",
        jobs.len(),
        models.join(", ")
    )
}

/// Versions are numbers with dots. Anything else is never newer.
fn newer(theirs: &str, ours: &str) -> bool {
    let parts = |v: &str| v.split('.').map(|n| n.parse().ok()).collect::<Option<Vec<u32>>>();
    matches!((parts(theirs), parts(ours)), (Some(theirs), Some(ours)) if theirs > ours)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn versions() {
        assert!(newer("0.10.0", "0.9.9") && newer("1.0", "0.9.9"));
        for not in ["0.9.9", "0.9.8", "", "v1.0", "1.0-beta", "1.0<b>"] {
            assert!(!newer(not, "0.9.9"), "{not}");
        }
    }

    #[test]
    fn menus() {
        let ids = |s: &Shown| menu(s).into_iter().map(|(id, _)| id).collect::<Vec<_>>();
        let mut shown = Shown { role: Some("host".into()), line: "Chạy tốt".into(), ..Shown::default() };
        let all = ["line", "open", "invite", "machine", "restart", "autostart", "logs", "quit"];
        assert_eq!(ids(&shown), all);
        assert_eq!(menu(&shown)[0].1, "Chạy tốt");
        shown.update = Some("2.0".into());
        assert_eq!(menu(&shown)[7], ("download", "Có bản mới: 2.0".into()));
        shown.role = Some("worker".into());
        assert!(!ids(&shown).contains(&"invite"));
    }

    #[test]
    fn the_question_names_what_runs() {
        let job = |m: &str| Job { id: "1".into(), model: m.into() };
        assert!(leaving(&[job("qwen3"), job("music")]).starts_with("Máy này đang chạy 2 việc: qwen3, music."));
    }
}
