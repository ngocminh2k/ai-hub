//! What the app's own pages (ui/) may ask: the commands named in capabilities/own-pages.json. The hub's page is not one
//! of them. Nothing here answers with a token or a key.

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::Path;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{json, Value};
use tauri::ipc::Invoke;
use tauri::{State, WebviewWindow};

use crate::autostart::Autostart;
use crate::config::Paths;
use crate::firewall::{self, Why};
use crate::log::Log;
use crate::procs::{self, Supervisor};
use crate::run::{ask, ports_are_free, Command, Input, Refusal, Shown};

/// Less than this on a disk and nothing is set up on it: the hub's own files need little, its queue and logs grow.
const ROOM: u64 = 1 << 30;

type Answer<T> = Result<T, Refusal>;

/// All a command needs. `Clone` takes it to a thread where it may wait.
#[derive(Clone)]
pub struct Desk {
    send: Sender<Input>,
    supervisor: Arc<Supervisor>,
    paths: Arc<Paths>,
    shown: Arc<Mutex<Shown>>,
    changing: Arc<Mutex<()>>, // one at a time writes the hub's files
}

impl Desk {
    pub fn new(
        send: &Sender<Input>,
        supervisor: &Arc<Supervisor>,
        paths: &Arc<Paths>,
        shown: &Arc<Mutex<Shown>>,
        changing: &Arc<Mutex<()>>,
    ) -> Self {
        let (send, supervisor) = (send.clone(), supervisor.clone());
        Self { send, supervisor, paths: paths.clone(), shown: shown.clone(), changing: changing.clone() }
    }

    fn shown(&self) -> Shown {
        self.shown.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn ask(&self, verb: &str, input: Value) -> Answer<Value> {
        ask(&self.supervisor, &self.paths, &mut Log::new(&self.paths.state.join("logs"), "pages"), verb, input)
    }

    /// Something that writes the hub's files; `restart`: the hub starts again with what was written.
    fn write(&self, restart: bool, work: impl FnOnce(&Self) -> Answer<Value>) -> Answer<Value> {
        let busy = || Refusal::new("busy", "another change is being made");
        let _only = self.changing.try_lock().map_err(|_| busy())?;
        if self.shown().promoting {
            return Err(busy());
        }
        let done = work(self)?;
        if restart {
            let _ = self.send.send(Input::Do(Command::Restart));
        }
        Ok(done)
    }

    /// The router of the hub this member belongs to. The machine at that address has just shown the hub's
    /// certificate, so it may get the key. What /v1/hub says is no proof: anybody can say the same.
    fn proven_hub(&self) -> Answer<String> {
        let found = self.ask("find-hub", json!({}))?;
        let port = router_port(&self.paths).ok_or_else(|| Refusal::new("error", "no port for the router"))?;
        Ok(format!("{}:{port}", found["address"].as_str().unwrap_or_default()))
    }

    /// The hub's page on the host, logged in. A browser gets its address as a process argument and keeps it in its
    /// history, so there is a one-time code in it, never the key.
    pub fn hub_page(&self) -> Answer<String> {
        let (address, key) = (self.proven_hub()?, key(&self.paths));
        let said = Some(key).filter(|key| !key.is_empty());
        let said = said.and_then(|key| request("POST", &address, "/v1/admin/login-code", &key)).unwrap_or_default();
        let safe = |code: &&str| code.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b));
        // without a code, from a hub that is older than this app, the page asks for the key
        let login = said["code"].as_str().filter(safe).map(|code| format!("#code={code}"));
        Ok(format!("http://{address}/{}", login.unwrap_or_default()))
    }
}

/// Runs what may take a while where it holds nothing up.
async fn aside<T: Send + 'static>(desk: State<'_, Desk>, work: impl FnOnce(Desk) -> T + Send + 'static) -> Answer<T> {
    let desk = desk.inner().clone();
    tauri::async_runtime::spawn_blocking(move || work(desk)).await.map_err(|e| Refusal::new("error", e.to_string()))
}

pub fn handler() -> impl Fn(Invoke) -> bool + Send + Sync + 'static {
    tauri::generate_handler![
        state,
        about,
        hubs,
        facts,
        check,
        allow,
        begin,
        adopt,
        join,
        change,
        autostart,
        pick_folder,
        act
    ]
}

/// What the tray shows.
#[tauri::command]
fn state(desk: State<'_, Desk>) -> Shown {
    desk.shown()
}

/// This machine, from its own files.
#[tauri::command]
async fn about(auto: State<'_, Autostart>, desk: State<'_, Desk>) -> Answer<Value> {
    let autostart = auto.is_on();
    aside(desk, move |desk| {
        let mut about = desk.ask("status", json!({}))?;
        let name = worker(&desk.paths)["name"].as_str().map(String::from);
        about["name"] = name.or_else(procs::host_name).unwrap_or_default().into();
        about["state_dir"] = desk.paths.state.to_string_lossy().into();
        about["autostart"] = autostart.into();
        about["mac"] = cfg!(target_os = "macos").into();
        Ok(about)
    })
    .await?
}

/// The hubs that can be joined from here.
#[tauri::command]
async fn hubs(desk: State<'_, Desk>) -> Answer<Value> {
    aside(desk, |desk| desk.ask("discover", json!({}))).await?
}

/// What the hub knows of this machine: {"hub", "machine", "models"}; null while the hub does not answer.
#[tauri::command]
async fn facts(desk: State<'_, Desk>) -> Answer<Value> {
    aside(desk, |desk| {
        let id = worker(&desk.paths)["machine_id"].clone();
        let Some((address, hub)) = hub_now(&desk).filter(|_| id.is_string()) else { return Value::Null };
        let key = key(&desk.paths);
        let get = |path| get(&address, path, &key).unwrap_or_default();
        let of_this = |list: &Value, name: &str| -> Option<Value> {
            list.as_array()?.iter().find(|row| row[name] == id).cloned()
        };
        let machine = of_this(&get("/v1/machines")["machines"], "id");
        let models = get("/v1/models");
        let models = models["data"].as_array().into_iter().flatten().filter_map(|model| {
            let here = of_this(&model["machines"], "machine_id").filter(|m| m["device"].is_string())?; // in memory
            Some(json!({"id": model["id"], "kind": model["kind"], "mb": here["vram_mb"], "busy": here["state"] == "busy"}))
        });
        json!({"hub": hub["name"], "machine": machine, "models": models.collect::<Vec<_>>()})
    })
    .await
}

/// Whether this machine can become what the user chose. `old`: the host of the hub that was set up here by hand, which
/// has the ports now. Makes nothing.
#[tauri::command]
async fn check(desk: State<'_, Desk>, models_dir: String, host: bool, old: bool) -> Answer<()> {
    aside(desk, move |desk| {
        ready_for(&desk.paths, Some(&models_dir), host && !old)?;
        if old {
            desk.ask("check-old", json!({}))?;
        }
        Ok(())
    })
    .await?
}

/// The firewall step: Windows asks the user for administrator rights.
#[tauri::command]
async fn allow(desk: State<'_, Desk>) -> Answer<()> {
    aside(desk, |desk| {
        let paths = &desk.paths;
        let _only = desk.changing.try_lock().map_err(|_| Refusal::new("busy", "another change is being made"))?;
        let Some(mark) = paths.lan_mark.as_ref().filter(|_| paths.has_firewall()) else {
            return Err(Refusal::new("no_firewall_step", "a profile with ports of its own"));
        };
        let programs = paths.programs();
        if !firewall::is_open(&programs, paths.firewall.as_ref()) {
            firewall::change("add", &programs, paths.firewall.as_ref()).map_err(|why| match why {
                Why::Declined => Refusal::new("declined", "the user said no"),
                Why::Failed => Refusal::new("firewall_failed", "the rules were not made"),
            })?;
        }
        let write = || {
            std::fs::create_dir_all(mark.parent()?).ok()?;
            std::fs::write(mark, &programs.python).ok()
        };
        write().ok_or_else(|| Refusal::new("not_writable", "cannot write the mark"))?;
        if !paths.look_at_firewall() {
            return Err(Refusal::new("firewall_failed", "the rules are gone again"));
        }
        Ok(())
    })
    .await?
}

/// Makes the hub of which this machine is the host.
#[tauri::command]
async fn begin(desk: State<'_, Desk>, models_dir: String) -> Answer<Value> {
    aside(desk, move |desk| {
        desk.write(true, |desk| {
            ready_for(&desk.paths, Some(&models_dir), true)?;
            desk.ask("init", json!({"models_dir": models_dir, "port": desk.paths.nats_port()}))
        })
    })
    .await?
}

/// Runs the hub that was set up here by hand, instead of its scheduled tasks. The runner gives it a time to get ready
/// and otherwise brings the old one back.
#[tauri::command]
async fn adopt(auto: State<'_, Autostart>, desk: State<'_, Desk>, models_dir: String) -> Answer<()> {
    let auto = auto.inner().clone();
    aside(desk, move |desk| {
        let done = desk.write(false, |desk| {
            if !desk.paths.look_at_firewall() {
                // the old hub served other machines
                return Err(Refusal::new("lan_closed", "the firewall step comes first"));
            }
            ready_for(&desk.paths, Some(&models_dir), false)?; // its ports are taken: by the old hub
            if !auto.take() {
                return Err(Refusal::new("no_autostart", "the hub would be gone after the next start of the PC"));
            }
            let _ = std::fs::remove_file(desk.paths.good_mark()); // of an earlier one
            let done = desk
                .ask("take-over", json!({"models_dir": models_dir}))
                .and_then(|done| ports_are_free(&desk.paths, 15).map(|()| done));
            if done.is_err() {
                desk.ask("give-back", json!({})).map_err(|why| Refusal::new("not_given_back", why.text))?;
                auto.undo();
            }
            done
        });
        done.map(|_| drop(desk.send.send(Input::Do(Command::Adopted))))
    })
    .await?
}

/// Joins a hub with its code. `replace`: also when this machine belongs to another one.
#[tauri::command]
async fn join(
    desk: State<'_, Desk>,
    code: String,
    host: Option<String>,
    models_dir: String,
    replace: bool,
) -> Answer<Value> {
    aside(desk, move |desk| {
        desk.write(true, |desk| {
            ready_for(&desk.paths, Some(&models_dir), false)?;
            let mut input = json!({"code": code, "models_dir": models_dir, "replace": replace});
            if let Some(host) = host.filter(|h| !h.trim().is_empty()) {
                input["host"] = host.trim().into();
            }
            desk.ask("pair", input)
        })
    })
    .await?
}

/// Changes worker.json, which the running worker reads again by itself.
#[tauri::command]
async fn change(
    desk: State<'_, Desk>,
    name: Option<String>,
    accept_installs: Option<bool>,
    models_dir: Option<String>,
    new_id: Option<bool>,
) -> Answer<Value> {
    let all = json!({"name": name, "accept_installs": accept_installs, "models_dir": models_dir, "new_id": new_id});
    let given: serde_json::Map<_, _> = all
        .as_object()
        .into_iter()
        .flatten()
        .filter(|(_, v)| !v.is_null())
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    aside(desk, move |desk| desk.write(false, |desk| desk.ask("set", given.into()))).await?
}

/// Returns what the system says afterwards.
#[tauri::command(async)]
fn autostart(auto: State<'_, Autostart>, desk: State<'_, Desk>, on: bool) -> bool {
    let is = || auto.is_on();
    if is() != on {
        let _ = desk.send.send(Input::Do(Command::Autostart)); // the tray's tick follows
        for _ in 0..20 {
            if is() == on {
                break;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
    is()
}

/// The folder the user chooses, or null.
#[tauri::command]
async fn pick_folder(window: WebviewWindow, desk: State<'_, Desk>, from: String) -> Answer<Option<String>> {
    #[cfg(windows)]
    let owner = window.hwnd().map_or(0, |w| w.0 as isize);
    #[cfg(not(windows))]
    let owner = {
        let _ = window;
        0
    };
    aside(desk, move |_| procs::pick_folder(&from, owner)).await
}

#[tauri::command]
fn act(desk: State<'_, Desk>, name: &str) {
    let command = match name {
        "open" => Command::Open,
        "model" => Command::Section("/#model"),
        "try" => Command::Section("/#dung-thu"),
        "invite" => Command::Section("/#moi"),
        "restart" => Command::Restart,
        "logs" => Command::Logs,
        "files" => Command::Files,
        "promote" => Command::Promote,
        "leave" => Command::Leave,
        _ => return,
    };
    let _ = desk.send.send(Input::Do(command));
}

// ---- what the commands use ----

pub fn worker(paths: &Paths) -> Value {
    serde_json::from_slice(&std::fs::read(paths.state.join("worker.json")).unwrap_or_default()).unwrap_or_default()
}

/// Ports (a host only) and disks, before anything is made.
pub fn ready_for(paths: &Paths, models: Option<&str>, host: bool) -> Answer<()> {
    if host {
        ports_are_free(paths, 5)?;
    }
    for folder in [Some(paths.state.as_path()), models.map(Path::new)].into_iter().flatten() {
        let there = folder.ancestors().find(|f| f.is_dir());
        room(folder, there.and_then(procs::free_space))?;
    }
    Ok(())
}

fn room(folder: &Path, free: Option<u64>) -> Answer<()> {
    let folder = folder.display();
    match free {
        None => Err(Refusal::new("no_disk", format!("Không thấy ổ đĩa của thư mục {folder}. Chọn thư mục khác."))),
        Some(free) if free < ROOM => Err(Refusal::new(
            "disk_low",
            format!(
                "Ổ đĩa của thư mục {folder} chỉ còn {} MB trống. AI Hub cần ít nhất 1 GB. Dọn bớt ổ đĩa đó rồi thử lại.",
                free >> 20
            ),
        )),
        Some(_) => Ok(()),
    }
}

/// (epoch, host_id) as hub/core.py reads it: of two hosts of one hub the greater one counts.
pub fn host_pair(said: &Value) -> Option<(u64, String)> {
    let id = said["host_id"].as_str().filter(|id| id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()))?;
    Some((said["epoch"].as_u64()?, id.into()))
}

fn hub_now(desk: &Desk) -> Option<(String, Value)> {
    let shown = desk.shown();
    match shown.role.as_deref() {
        // only while the router is ours: another program could have its port
        Some("host") if shown.view == "hub" => {
            let address = format!("127.0.0.1:{}", desk.paths.router_port);
            let hub = get(&address, "/v1/hub", "")?;
            Some((address, hub))
        }
        Some("worker") => {
            let address = desk.proven_hub().ok()?;
            let hub = get(&address, "/v1/hub", "")?;
            (hub["hub_id"] == desk.paths.hub()["hub_id"]).then_some((address, hub))
        }
        _ => None,
    }
}

fn key(paths: &Paths) -> String {
    let key = std::fs::read_to_string(paths.state.join("router-key.txt")).unwrap_or_default();
    key.trim_start_matches('\u{feff}').trim().into()
}

/// Of a member's hub. --port-base: the router's port comes after that of NATS.
fn router_port(paths: &Paths) -> Option<u16> {
    if paths.nats_port() == 4222 {
        Some(paths.router_port)
    } else {
        paths.nats_port().checked_add(1)
    }
}

/// The hub this member belongs to: (address of its router, what /v1/hub says there). An address that is another
/// machine's now is passed over. Only a claim: before the key is sent, see `proven_hub`.
pub fn hub_of(paths: &Paths) -> Option<(String, Value)> {
    let saved = paths.hub();
    let id = saved["hub_id"].as_str()?;
    let port = router_port(paths)?;
    let known = saved["addrs"].as_array().into_iter().flatten();
    let mut hosts = [&saved["ip"]].into_iter().chain(known).filter_map(Value::as_str);
    hosts.find_map(|host| {
        let address = format!("{host}:{port}");
        let hub = get(&address, "/v1/hub", "")?;
        (hub["hub_id"] == id).then_some((address, hub))
    })
}

fn get(address: &str, path: &str, key: &str) -> Option<Value> {
    request("GET", address, path, key)
}

/// Without a body, as HTTP/1.0: the answer ends with the connection. Not curl: a key would be among its arguments.
fn request(method: &str, address: &str, path: &str, key: &str) -> Option<Value> {
    if key.bytes().any(|b| b.is_ascii_control()) {
        return None;
    }
    let to = address.to_socket_addrs().ok()?.next()?;
    let mut stream = TcpStream::connect_timeout(&to, Duration::from_secs(2)).ok()?;
    stream.set_read_timeout(Some(Duration::from_secs(10))).ok()?;
    let login = if key.is_empty() { String::new() } else { format!("Authorization: Bearer {key}\r\n") };
    // in one piece: a server may answer and close after the first
    stream.write_all(format!("{method} {path} HTTP/1.0\r\nHost: {address}\r\n{login}\r\n").as_bytes()).ok()?;
    let mut answer = Vec::new();
    stream.take(8 << 20).read_to_end(&mut answer).ok()?;
    let body = answer.windows(4).position(|w| w == b"\r\n\r\n")? + 4;
    let ok = answer.split(|b| *b == b' ').nth(1)?.starts_with(b"2");
    serde_json::from_slice(&answer[body..]).ok().filter(|_| ok)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn a_disk_that_is_full_or_missing_stops_it() {
        let reason = |free| room(Path::new("x"), free).err().map(|e| e.reason);
        assert_eq!(reason(Some(ROOM)), None);
        assert_eq!(reason(Some(ROOM - 1)).unwrap(), "disk_low");
        assert_eq!(reason(None).unwrap(), "no_disk");
        assert!(room(Path::new("x"), Some(300 << 20)).unwrap_err().text.contains("300 MB"));
    }

    #[test]
    fn hosts_are_compared_like_the_hub_does() {
        let pair = |epoch: u64, c: char| host_pair(&json!({"epoch": epoch, "host_id": c.to_string().repeat(32)}));
        assert!(pair(2, 'a') > pair(1, 'b') && pair(2, 'b') > pair(2, 'a'));
        assert_eq!(host_pair(&json!({"epoch": 2, "host_id": "x"})), None);
        assert_eq!(host_pair(&json!({"hub_id": "1"})), None);
    }

    /// An address that was given to another machine: its answer is not taken, and it never sees the key.
    #[test]
    fn only_the_right_hub_is_asked() {
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = server.local_addr().unwrap().port();
        let folder = std::env::temp_dir().join(format!("aihub pages {}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let args = ["--state-dir", &folder.to_string_lossy(), "--bundle", "b"].map(String::from);
        let paths = Paths::new(&crate::config::Options::parse(args.into_iter()).unwrap()).unwrap();
        let says = |id: &str| {
            let hub = json!({"url": format!("tls://ai-hub.local:{}", port - 1), "ip": "127.0.0.1", "hub_id": id});
            std::fs::write(folder.join("hub.json"), hub.to_string()).unwrap();
        };
        let served = std::thread::spawn(move || {
            (0..2)
                .map(|_| {
                    let (mut client, _) = server.accept().unwrap();
                    let mut request = [0; 1024];
                    let size = client.read(&mut request).unwrap();
                    client.write_all(b"HTTP/1.0 200 OK\r\n\r\n{\"hub_id\": \"aa\", \"name\": \"PC-A\"}").unwrap();
                    String::from_utf8_lossy(&request[..size]).into_owned()
                })
                .collect::<String>()
        });
        says("bb");
        assert!(hub_of(&paths).is_none());
        says("aa");
        assert_eq!(hub_of(&paths).unwrap().1["name"], "PC-A");
        assert!(!served.join().unwrap().contains("Authorization"));
        std::fs::remove_dir_all(folder).unwrap();
    }
}
