//! The tray and the window. Called from the runner's thread only: making a window on the main one can hang Windows.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tauri::image::Image;
use tauri::menu::{CheckMenuItemBuilder, Menu, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};
use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::{include_image, AppHandle, Manager, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

use crate::autostart::Autostart;
use crate::config::{Paths, Shipped};
use crate::procs;
use crate::run::{menu, Command, Input, Shown};

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

const PAGES: &str = if cfg!(windows) { "http://tauri.localhost" } else { "tauri://localhost" };

pub struct Ui {
    app: AppHandle,
    autostart: Autostart,
    tray: TrayIcon,
    data: PathBuf, // the web view's files, and the mark that the first notice was given
    state: PathBuf,
    port: u16,
    opener: Vec<String>,
    release_page: String,
    /// Our router has its port, so the page may be opened. Never otherwise: another program could be there.
    router_up: Arc<AtomicBool>,
    /// Opened when the hub's page has loaded and is logged in.
    then: Arc<Mutex<Option<&'static str>>>,
    drawn: Option<Shown>,
    page: Option<Url>,
    machine: bool, // the user is at "Máy này": the hub's state does not take that away
}

impl Ui {
    pub fn new(
        app: &AppHandle,
        send: Sender<Input>,
        data: PathBuf,
        paths: &Paths,
        shipped: &Shipped,
        autostart: Autostart,
    ) -> Result<Self> {
        let (clicks, choices) = (send.clone(), send);
        let tray = TrayIconBuilder::new()
            .icon(icon("stopped"))
            .show_menu_on_left_click(false)
            .on_tray_icon_event(move |_, event| {
                let left = MouseButton::Left;
                if matches!(event, TrayIconEvent::Click { button, button_state: MouseButtonState::Up, .. } if button == left)
                {
                    let _ = clicks.send(Input::Do(Command::Open));
                }
            })
            .on_menu_event(move |_, event| {
                let command = match event.id().as_ref() {
                    "open" => Command::Open,
                    "invite" => Command::Section("/#moi"),
                    "machine" => Command::Machine,
                    "restart" => Command::Restart,
                    "autostart" => Command::Autostart,
                    "logs" => Command::Logs,
                    "download" => Command::Download,
                    "quit" => Command::Quit,
                    _ => return,
                };
                let _ = choices.send(Input::Do(command));
            })
            .build(app)?;
        Ok(Self {
            app: app.clone(),
            autostart,
            tray,
            data,
            state: paths.state.clone(),
            port: paths.router_port,
            opener: shipped.opener.clone().unwrap_or_else(procs::opener),
            release_page: shipped.release.page.clone(),
            router_up: Arc::default(),
            then: Arc::default(),
            drawn: None,
            page: None,
            machine: false,
        })
    }

    /// Makes the tray and an open window match. False when the tray could not be drawn: call again later.
    pub fn show(&mut self, shown: &Shown) -> bool {
        self.router_up.store(shown.view == "hub", Ordering::SeqCst);
        if let Some(window) = self.window() {
            if let Err(e) = self.turn_to(&window, self.page_for(shown)) {
                eprintln!("window: {e}");
            }
        }
        if self.drawn.as_ref() != Some(shown) {
            self.drawn = self.draw(shown).is_ok().then(|| shown.clone());
        }
        self.drawn.is_some()
    }

    fn draw(&self, shown: &Shown) -> Result<()> {
        let list = Menu::new(&self.app)?;
        for (id, text) in menu(shown) {
            let text = text.replace('&', "&&"); // one alone underlines the next letter
            if id == "autostart" {
                let on = self.autostart.is_on();
                list.append(&CheckMenuItemBuilder::with_id(id, text).checked(on).build(&self.app)?)?;
            } else {
                list.append(&MenuItemBuilder::with_id(id, text).enabled(id != "line").build(&self.app)?)?;
            }
        }
        self.tray.set_menu(Some(list))?;
        self.tray.set_icon(Some(icon(shown.tray)))?;
        self.tray.set_tooltip(Some(format!("AI Hub: {}", shown.line).chars().take(120).collect::<String>()))?;
        Ok(())
    }

    pub fn command(&mut self, command: Command, shown: &Shown) -> Result<()> {
        match command {
            Command::Open if shown.role.as_deref() == Some("worker") => self.open_in_browser(),
            Command::Section(_) if shown.role.as_deref() == Some("worker") => self.open_in_browser(),
            Command::Open => {
                self.machine = false;
                self.open(self.page_for(shown))
            }
            Command::Section(part) => {
                self.machine = false;
                let page = self.page_for(shown);
                if shown.view == "hub" && self.window().is_some() && self.page.as_ref() == Some(&page) {
                    return self.navigate_to(part);
                }
                *self.then.lock().unwrap_or_else(|e| e.into_inner()) = Some(part);
                self.open(page)
            }
            Command::Machine => {
                self.machine = shown.role.is_some(); // else the first screen: there is nothing to show yet
                self.open(self.page_for(shown))
            }
            Command::Autostart => {
                let done = self.autostart.set(!self.autostart.is_on());
                self.drawn = None; // the tick
                done.then_some(()).ok_or_else(|| "the system does not allow it".into())
            }
            Command::Logs => {
                let folder = self.state.join("logs");
                std::fs::create_dir_all(&folder)?;
                self.open_outside(&folder.to_string_lossy())
            }
            Command::Files => self.open_outside(&self.state.to_string_lossy()),
            Command::Download => self.open_outside(&self.release_page),
            Command::Closed => self.closed(),
            Command::Restart
            | Command::Promote
            | Command::Adopted
            | Command::Leave
            | Command::Quit
            | Command::QuitNow => {
                Ok(()) // the runner's
            }
        }
    }

    // ---- the window ----

    fn window(&self) -> Option<WebviewWindow> {
        self.app.get_webview_window("main")
    }

    fn hub_url(&self, rest: &str) -> Url {
        format!("http://127.0.0.1:{}{rest}", self.port).parse().expect("a valid address")
    }

    /// The page that belongs to a state, without a key: this is what is compared and kept.
    fn page_for(&self, shown: &Shown) -> Url {
        // A member has no other page of its own; the hub's page is on the host.
        let member = shown.role.as_deref() == Some("worker") && shown.view != "error";
        if self.machine || member {
            return own_page("machine", "");
        }
        if shown.view == "hub" {
            return self.hub_url(&format!("/?{}", shown.router));
        }
        own_page(shown.view, &shown.error)
    }

    fn open(&mut self, page: Url) -> Result<()> {
        if let Some(window) = self.window() {
            self.turn_to(&window, page)?;
            window.unminimize()?;
            window.show()?;
            return Ok(window.set_focus()?);
        }
        let ours = Guard { port: self.port, router_up: self.router_up.clone() };
        let theirs = Guard { port: self.port, router_up: self.router_up.clone() };
        let (opener, opener2) = (self.opener.clone(), self.opener.clone());
        let then = self.then.clone();
        WebviewWindowBuilder::new(&self.app, "main", WebviewUrl::External(self.real(&page)))
            .title("AI Hub")
            .inner_size(1100.0, 760.0)
            .min_inner_size(480.0, 400.0)
            .data_directory(self.data.join("webview"))
            .on_navigation(move |url| match ours.judge(url) {
                Judged::Ours => true,
                Judged::Outside => {
                    let _ = outside(&opener, url.as_str());
                    false
                }
                Judged::No => false,
            })
            .on_new_window(move |mut url, _| {
                match theirs.judge(&url) {
                    // the hub's own documents: in the browser too, and never with a key
                    Judged::Ours if url.scheme() == "http" => {
                        url.set_fragment(None);
                        let _ = outside(&opener2, url.as_str());
                    }
                    Judged::Outside => drop(outside(&opener2, url.as_str())),
                    _ => {}
                }
                NewWindowResponse::Deny
            })
            .on_page_load(move |window, load| {
                let hub = load.url().host_str() == Some("127.0.0.1");
                if hub && load.event() == PageLoadEvent::Finished {
                    if let Some(rest) = then.lock().unwrap_or_else(|e| e.into_inner()).take() {
                        let _ = load.url().join(rest).map(|url| window.navigate(url));
                    }
                }
            })
            .on_document_title_changed(|window, title| {
                let _ = window.set_title(&title);
            })
            .build()?;
        self.page = Some(page);
        Ok(())
    }

    fn turn_to(&mut self, window: &WebviewWindow, page: Url) -> Result<()> {
        if self.page.as_ref() != Some(&page) {
            window.navigate(self.real(&page))?;
            self.page = Some(page);
        }
        Ok(())
    }

    fn navigate_to(&self, rest: &str) -> Result<()> {
        let Some(window) = self.window() else { return Ok(()) };
        window.navigate(self.hub_url(rest))?;
        window.unminimize()?;
        Ok(window.set_focus()?)
    }

    /// The hub's page is opened by its login link. The key is read now, and goes nowhere but into the web view.
    fn real(&self, page: &Url) -> Url {
        if page.host_str() != Some("127.0.0.1") {
            return page.clone();
        }
        self.hub_url(&format!("/{}", login(&self.state)))
    }

    fn closed(&mut self) -> Result<()> {
        (self.page, self.machine) = (None, false);
        let mark = self.data.join("tray-notice-given");
        if !mark.exists() {
            std::fs::create_dir_all(&self.data)?;
            std::fs::write(mark, "")?;
            std::thread::spawn(|| {
                procs::tell("AI Hub vẫn chạy ở khay hệ thống. Muốn tắt hẳn, chọn Thoát ở đó.", false)
            });
        }
        Ok(())
    }

    // ---- the browser ----

    fn open_outside(&self, target: &str) -> Result<()> {
        outside(&self.opener, target)
    }

    /// The hub's page on the host, logged in. A browser gets its address as a process argument, where the key must
    /// not be: it gets a one-time address of ours instead, which sends it on.
    fn open_in_browser(&self) -> Result<()> {
        let hub: serde_json::Value = serde_json::from_slice(&std::fs::read(self.state.join("hub.json"))?)?;
        let url: Url = hub["url"].as_str().ok_or("hub.json has no url")?.parse()?;
        // an address if one is known: names in .local are slow or unknown in some browsers
        let known = hub["ip"].as_str().or(hub["addrs"][0].as_str());
        let host = known.or(url.host_str()).ok_or("hub.json has no host")?;
        let target: Url = format!("http://{host}:{}/{}", self.port, login(&self.state)).parse()?;
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        let path = format!("/{:032x}", nonce());
        let once = format!("http://{}{path}", listener.local_addr()?);
        std::thread::spawn(move || forward(&listener, &path, &target));
        self.open_outside(&once)
    }
}

enum Judged {
    Ours,
    Outside,
    No,
}

struct Guard {
    port: u16,
    router_up: Arc<AtomicBool>,
}

impl Guard {
    fn judge(&self, url: &Url) -> Judged {
        let router_up = self.router_up.load(Ordering::SeqCst);
        let hub = url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port() == Some(self.port);
        let own = format!("{}://{}", url.scheme(), url.host_str().unwrap_or_default()) == PAGES;
        match (own, url.path()) {
            (true, "/index.html") => Judged::Ours,
            (true, _) => Judged::No,
            _ if hub && router_up => Judged::Ours,
            _ if hub => Judged::No,
            _ if matches!(url.scheme(), "http" | "https") => Judged::Outside,
            _ => Judged::No,
        }
    }
}

/// A page that comes with the app (ui/index.html).
fn own_page(view: &str, error: &str) -> Url {
    let mut url: Url = format!("{PAGES}/index.html").parse().expect("a valid address");
    url.query_pairs_mut().append_pair("view", view).append_pair("error", error);
    url
}

/// `#key=...`, or nothing without a key: the page then asks for it.
fn login(state: &Path) -> String {
    let key = std::fs::read_to_string(state.join("router-key.txt")).unwrap_or_default();
    let key = key.trim_start_matches('\u{feff}').trim();
    if key.is_empty() {
        return String::new();
    }
    let safe = |b: u8| match b {
        b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' => (b as char).to_string(),
        _ => format!("%{b:02X}"),
    };
    format!("#key={}", key.bytes().map(safe).collect::<String>())
}

fn outside(opener: &[String], target: &str) -> Result<()> {
    let argv: Vec<_> = opener.iter().cloned().chain([target.to_owned()]).collect();
    procs::open_outside(&argv)?;
    Ok(())
}

/// Random enough to not be guessed within its minute: the standard library's hash keys come from the system.
fn nonce() -> u128 {
    use std::hash::{BuildHasher, RandomState};
    let half = || u128::from(RandomState::new().hash_one(std::time::SystemTime::now()));
    half() << 64 | half()
}

/// Answers the one request for `path` with the way to `target`, for at most a minute.
fn forward(listener: &TcpListener, path: &str, target: &Url) {
    let deadline = std::time::Instant::now() + Duration::from_secs(60);
    let _ = listener.set_nonblocking(true);
    while std::time::Instant::now() < deadline {
        let Ok((mut client, _)) = listener.accept() else {
            std::thread::sleep(Duration::from_millis(100));
            continue;
        };
        let _ = client.set_nonblocking(false);
        let _ = client.set_read_timeout(Some(Duration::from_secs(2)));
        let mut request = [0; 2048];
        let size = client.read(&mut request).unwrap_or(0);
        if request[..size].starts_with(format!("GET {path} ").as_bytes()) {
            let _ = write!(
                client,
                "HTTP/1.1 302 Found\r\nLocation: {target}\r\nCache-Control: no-store\r\n\
                 Referrer-Policy: no-referrer\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            );
            return;
        }
        let _ = client.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    }
}

fn icon(tray: &str) -> Image<'static> {
    match tray {
        "good" => include_image!("icons/tray-good.png"),
        "attention" => include_image!("icons/tray-attention.png"),
        _ => include_image!("icons/tray-stopped.png"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_our_router_and_our_pages_are_shown() {
        let judge = |up: bool, url: &str| {
            let guard = Guard { port: 5001, router_up: Arc::new(up.into()) };
            match guard.judge(&url.parse().unwrap()) {
                Judged::Ours => "ours",
                Judged::Outside => "outside",
                Judged::No => "no",
            }
        };
        assert_eq!(judge(true, "http://127.0.0.1:5001/#key=1"), "ours");
        assert_eq!(judge(false, "http://127.0.0.1:5001/#key=1"), "no"); // whoever has the port now
        assert_eq!(judge(true, "http://127.0.0.1:5002/"), "outside");
        assert_eq!(judge(true, "http://127.0.0.1:5001@example.com/"), "outside");
        assert_eq!(judge(true, "https://example.com/"), "outside");
        for bad in ["file:///C:/x", "javascript:alert(1)", "ms-settings:x", "data:text/html,x"] {
            assert_eq!(judge(true, bad), "no", "{bad}");
        }
        assert_eq!(judge(false, own_page("error", "a & b").as_str()), "ours");
        assert_eq!(judge(false, &format!("{PAGES}/fonts/OFL.txt")), "no");
    }

    #[test]
    fn a_key_with_odd_characters_stays_one_value() {
        let folder = std::env::temp_dir().join(format!("aihub key {}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        assert_eq!(login(&folder), "");
        std::fs::write(folder.join("router-key.txt"), "\u{feff}a&b #1\r\n").unwrap();
        assert_eq!(login(&folder), "#key=a%26b%20%231");
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn the_browser_is_sent_on_once() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let target: Url = "http://10.0.0.2:8131/#key=k".parse().unwrap();
        let server = std::thread::spawn(move || forward(&listener, "/secret", &target));
        let get = |path: &str| {
            let mut s = std::net::TcpStream::connect(address).unwrap();
            write!(s, "GET {path} HTTP/1.1\r\n\r\n").unwrap();
            let mut answer = String::new();
            s.read_to_string(&mut answer).unwrap();
            answer
        };
        assert!(!get("/other").contains("key"));
        assert!(get("/secret").contains("Location: http://10.0.0.2:8131/#key=k\r\n"));
        server.join().unwrap(); // gone after the one answer
    }
}
