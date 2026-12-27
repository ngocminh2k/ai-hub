//! The command line, where things are, and `processes.json` with its variables filled in.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

use serde::Deserialize;
use serde_json::Value;

use crate::firewall::{self, Double, Programs};
use crate::procs::Launch;

/// What the installer wants of the app, instead of running it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Leave {
    Quit, // pass "Thoát" on to the app that runs
    Stop,
    Uninstall,
}

#[derive(Default)]
pub struct Options {
    pub leave: Option<Leave>,
    pub silent: bool, // --uninstall without a message
    pub headless: bool,
    pub autostart: bool, // started by the system at login: stay in the tray
    pub role: Option<String>,
    pub state: Option<PathBuf>,
    pub port_base: Option<u16>,
    pub bundle: Option<PathBuf>, // the folder with python, bin and app, when it is not where the app is
    pub processes: Option<PathBuf>, // instead of the built-in processes.json
}

impl Options {
    pub fn parse(mut args: impl Iterator<Item = String>) -> Result<Self, String> {
        let mut o = Self::default();
        while let Some(name) = args.next() {
            let mut value = || args.next().ok_or(format!("{name} needs a value"));
            match name.as_str() {
                "--headless" => o.headless = true,
                "--autostart" => o.autostart = true,
                "--quit" => o.leave = Some(Leave::Quit),
                "--stop" => o.leave = Some(Leave::Stop),
                "--uninstall" => o.leave = Some(Leave::Uninstall),
                "--silent" => o.silent = true,
                "--role" => o.role = Some(value()?).filter(|r| r == "host" || r == "worker"),
                "--state-dir" => o.state = Some(value()?.into()),
                "--port-base" => o.port_base = Some(value()?.parse().map_err(|_| "--port-base needs a port")?),
                "--bundle" => o.bundle = Some(value()?.into()),
                "--processes" => o.processes = Some(value()?.into()),
                _ => return Err(format!("unknown option {name}")),
            }
        }
        if o.headless && (o.role.is_none() || o.state.is_none() || o.port_base.is_none()) {
            return Err("--headless needs --role host|worker, --state-dir and --port-base".into());
        }
        if o.port_base.is_some_and(|n| n == 0 || n > u16::MAX - 2) {
            return Err("--port-base is out of range".into());
        }
        Ok(o)
    }
}

/// `processes.json`: what the hub consists of, and where news of a release is.
#[derive(Deserialize)]
pub struct Shipped {
    pub release: Release,
    pub processes: Vec<Process>,
    /// What opens a link or a folder, instead of the system's way. For tests: no browser on the screen.
    pub opener: Option<Vec<String>>,
    /// For tests: not the firewall of the machine they run on.
    pub firewall: Option<Double>,
    /// For tests: a file instead of the entry of the user who runs them.
    pub autostart: Option<PathBuf>,
    /// For tests: how long an adopted hub has to get ready.
    pub trial_seconds: Option<u64>,
}

#[derive(Clone, Deserialize)]
pub struct Release {
    pub url: String,
    pub page: String,
}

#[derive(Clone, Deserialize)]
pub struct Process {
    pub id: String,
    pub roles: Vec<String>,
    exe: String,
    args: Vec<String>,
    cwd: String,
    #[serde(default)]
    env: BTreeMap<String, String>,
    #[serde(default)]
    pub after: Vec<String>,
    ready: String,    // "line", or "tcp:<port>"
    pub stop: String, // "line", or "end": no question asked
    #[serde(default)]
    pub stop_seconds: u64,
}

impl Shipped {
    pub fn load(file: Option<&Path>) -> Result<Self, String> {
        let text = match file {
            Some(file) => std::fs::read_to_string(file).map_err(|e| format!("{}: {e}", file.display()))?,
            None => include_str!("../processes.json").into(),
        };
        serde_json::from_str(&text).map_err(|e| format!("processes.json: {e}"))
    }
}

pub struct Paths {
    pub state: PathBuf,
    pub python: PathBuf,
    pub app: PathBuf,
    bin: PathBuf,
    headless: bool,
    /// Made when the firewall step is done, with the program that was let in; without it only this machine reaches the
    /// hub. Kept with the app's own files: a copied ~/.nats-lan must not open a machine whose firewall was never asked.
    pub lan_mark: Option<PathBuf>,
    pub firewall: Option<Double>,
    own_ports: bool,
    open: AtomicBool, // what `look_at_firewall` found: the same for every process of one start
    nats_port: u16,
    pub router_port: u16,
    pub pair_port: u16,
}

impl Paths {
    pub fn new(o: &Options) -> Result<Self, String> {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        let beside = exe.parent().ok_or("the app has no folder")?;
        let (root, bin) = match &o.bundle {
            Some(folder) => (folder.clone(), folder.join("bin")),
            None if cfg!(windows) => (beside.to_owned(), beside.join("bin")),
            None => (beside.join("../Resources"), beside.to_owned()), // AI Hub.app/Contents/MacOS
        };
        let home = std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" });
        let state = match (&o.state, home) {
            (Some(state), _) => std::path::absolute(state).map_err(|e| e.to_string())?,
            (None, Some(home)) => Path::new(&home).join(".nats-lan"),
            (None, None) => return Err("this user has no home folder".into()),
        };
        let (nats_port, router_port, pair_port) = o.port_base.map_or((4222, 8131, 8132), |n| (n, n + 1, n + 2));
        Ok(Self {
            state,
            python: root.join(if cfg!(windows) { "python/python.exe" } else { "python/bin/python3" }),
            app: root.join("app"),
            bin,
            headless: o.headless,
            lan_mark: None,
            firewall: None,
            own_ports: o.port_base.is_some(),
            open: AtomicBool::new(false),
            nats_port,
            router_port,
            pair_port,
        })
    }

    /// Whether other machines may reach the hub of this one.
    pub fn lan(&self) -> bool {
        self.open.load(Ordering::SeqCst)
    }

    /// Finds out again. The mark alone is not enough: rules can be deleted, and a program that then listens for other
    /// machines makes Windows ask, which mostly ends in a rule that blocks it.
    pub fn look_at_firewall(&self) -> bool {
        let programs = self.programs();
        let marked = self.lan_mark.as_ref().and_then(|mark| std::fs::read_to_string(mark).ok());
        let open = !self.headless
            && self.has_firewall()
            && marked.is_some_and(|program| program == programs.python)
            && firewall::is_open(&programs, self.firewall.as_ref());
        self.open.store(open, Ordering::SeqCst);
        open
    }

    /// The rules are for the standard ports, so a profile with ports of its own has nothing to open.
    pub fn has_firewall(&self) -> bool {
        self.firewall.is_some() || !self.own_ports
    }

    pub fn programs(&self) -> Programs {
        Programs::new(&self.nats_server(), &self.python)
    }

    pub fn nats_server(&self) -> PathBuf {
        self.bin.join(if cfg!(windows) { "nats-server.exe" } else { "nats-server" })
    }

    /// There while an old hub's successor did get ready but `keep` could not write that down yet.
    pub fn good_mark(&self) -> PathBuf {
        self.state.join("old-tasks.good")
    }

    /// An old hub was switched off for this one, which has not shown yet that it runs.
    pub fn is_trial(&self) -> bool {
        if self.good_mark().exists() {
            return false;
        }
        let record = std::fs::read(self.state.join("old-tasks.json")).unwrap_or_default();
        serde_json::from_slice::<Value>(&record).unwrap_or_default()["pending"] == true
    }

    /// hub.json, or null.
    pub fn hub(&self) -> Value {
        let text = std::fs::read(self.state.join("hub.json")).unwrap_or_default();
        serde_json::from_slice(text.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&text)).unwrap_or_default()
    }

    /// Where NATS listens. A member that becomes the host takes over the port of its hub, whatever its own were.
    pub fn nats_port(&self) -> u16 {
        let url = self.hub()["url"].as_str().and_then(|url| url.rsplit_once(':')?.1.parse().ok());
        url.unwrap_or(self.nats_port)
    }

    pub fn fill(&self, text: &str) -> String {
        let folder = |p: &Path| p.to_string_lossy().into_owned();
        // {state} last: only our own folders are put in, but a folder's name could hold a brace
        [
            ("{bind}", if self.lan() { "0.0.0.0" } else { "127.0.0.1" }.to_owned()),
            ("{nats_port}", self.nats_port().to_string()),
            ("{router_port}", self.router_port.to_string()),
            ("{pair_port}", self.pair_port.to_string()),
            ("{python}", folder(&self.python)),
            ("{bin}", folder(&self.bin)),
            ("{app}", folder(&self.app)),
            ("{state}", folder(&self.state)),
        ]
        .iter()
        .fold(text.to_owned(), |text, (name, value)| text.replace(name, value))
    }

    pub fn launch(&self, p: &Process) -> Launch {
        let mut env = self.environment();
        env.extend(p.env.iter().map(|(name, value)| (name.clone(), self.fill(value).into())));
        if self.headless && p.id == "router" {
            env.insert("AI_HUB_HEADLESS_PAIR_PORT".into(), self.pair_port.to_string().into());
            // never with a window
        }
        Launch {
            exe: self.fill(&p.exe).into(),
            args: p.args.iter().map(|a| self.fill(a)).collect(),
            cwd: self.fill(&p.cwd).into(),
            env,
        }
    }

    /// The port that means "ready", for a process that does not speak the `@aihub` channel.
    pub fn ready_port(&self, p: &Process) -> Option<u16> {
        self.fill(&p.ready).strip_prefix("tcp:")?.parse().ok()
    }

    /// Only what a process needs of the user's environment: a PYTHONPATH or AI_HUB_URL left there must not count.
    pub fn environment(&self) -> BTreeMap<String, OsString> {
        const KEEP: &[&str] = if cfg!(windows) {
            &[
                "SystemRoot",
                "SystemDrive",
                "windir",
                "ComSpec",
                "PATHEXT",
                "TEMP",
                "TMP",
                "USERPROFILE",
                "HOMEDRIVE",
                "HOMEPATH",
                "USERNAME",
                "USERDOMAIN",
                "COMPUTERNAME",
                "APPDATA",
                "LOCALAPPDATA",
                "ProgramData",
                "ProgramFiles",
                "ProgramFiles(x86)",
                "ProgramW6432",
                "NUMBER_OF_PROCESSORS",
                "PROCESSOR_ARCHITECTURE",
                "OS",
            ]
        } else {
            &["HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE"]
        };
        let mut env: BTreeMap<_, _> =
            KEEP.iter().filter_map(|name| Some((name.to_string(), std::env::var_os(name)?))).collect();
        let path = if cfg!(windows) {
            let root = std::env::var("SystemRoot").unwrap_or(r"C:\Windows".into());
            format!(r"{root}\System32;{root};{root}\System32\Wbem;{root}\System32\WindowsPowerShell\v1.0")
        } else {
            "/usr/bin:/bin:/usr/sbin:/sbin".into()
        };
        for (name, value) in [
            ("PATH", path.into()),
            ("AI_HUB_DIR", self.state.clone().into_os_string()),
            ("AI_HUB_BIN", self.bin.clone().into_os_string()),
            ("AI_HUB_LAN", if self.lan() { "1" } else { "0" }.into()),
            // for the processes the hub starts itself, which do not get our -B and -s
            ("PYTHONDONTWRITEBYTECODE", "1".into()),
            ("PYTHONNOUSERSITE", "1".into()),
            ("PYTHONUTF8", "1".into()), // a name with accents must not break a log line
        ] {
            env.insert(name.into(), value);
        }
        env
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn options(line: &str) -> Result<Options, String> {
        Options::parse(line.split_whitespace().map(String::from))
    }

    #[test]
    fn headless_needs_its_own_place() {
        assert!(options("--headless --role host --state-dir x --port-base 5000").is_ok());
        for bad in [
            "--headless",
            "--headless --role host --port-base 5000", // would be the real hub's folder
            "--headless --role host --state-dir x",
            "--headless --role boss --state-dir x --port-base 5000",
            "--port-base 65534",
            "--port-base",
            "--what",
        ] {
            assert!(options(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn the_shipped_list_is_complete_and_the_environment_is_ours() {
        std::env::set_var("PYTHONPATH", "elsewhere");
        std::env::set_var("AI_HUB_URL", "elsewhere");
        let paths =
            Paths::new(&options("--headless --role host --state-dir s --port-base 5000 --bundle b").unwrap()).unwrap();
        let list = Shipped::load(None).unwrap().processes;
        assert_eq!(list.iter().map(|p| p.id.as_str()).collect::<Vec<_>>(), ["nats", "registry", "router", "worker"]);
        assert_eq!(paths.ready_port(&list[0]), Some(5000));
        for p in &list {
            let launch = paths.launch(p);
            let env = launch.env.iter().map(|(name, value)| format!("{name}={}", value.to_string_lossy()));
            let all: Vec<_> = launch.args.iter().cloned().chain(env).collect();
            assert!(!all.iter().any(|text| text.contains("elsewhere") || text.contains('{')), "{all:?}");
            assert!(launch.env.contains_key("PATH") && launch.env["AI_HUB_LAN"] == "0");
            assert!(p.ready == "line" || p.ready.starts_with("tcp:"));
            assert_eq!(p.stop == "line", p.args.contains(&"--app".to_owned()));
            assert_eq!(launch.env.contains_key("AI_HUB_HEADLESS_PAIR_PORT"), p.id == "router");
        }
    }

    #[test]
    fn only_the_firewall_step_opens_a_hub_with_a_window() {
        let folder = std::env::temp_dir().join(format!("aihub lan {}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let state = folder.to_string_lossy().into_owned();
        let args = ["--state-dir", &state, "--port-base", "5000", "--bundle", "b"].map(String::from);
        let mut paths = Paths::new(&Options::parse(args.into_iter()).unwrap()).unwrap();
        let mut router = Shipped::load(None).unwrap().processes;
        let router = router.remove(2);
        let seen = |paths: &Paths| {
            let env = paths.launch(&router).env;
            assert!(!env.contains_key("AI_HUB_HEADLESS_PAIR_PORT"));
            (env["AI_GATEWAY_HOST"].clone().into_string().unwrap(), env["AI_HUB_LAN"].clone().into_string().unwrap())
        };
        let closed = ("127.0.0.1".to_owned(), "0".to_owned());
        assert_eq!(seen(&paths), closed);
        let (mark, rules) = (folder.join("lan-open"), folder.join("rules.txt"));
        paths.lan_mark = Some(mark.clone());
        paths.firewall = Some(Double { run: vec![], rules: rules.clone() });
        assert!(!paths.look_at_firewall());
        std::fs::write(&mark, &paths.programs().python).unwrap();
        #[cfg(windows)]
        {
            assert!(!paths.look_at_firewall()); // the mark, but no rules
            let rule = |app: &str, ports: &str| {
                format!("v2.33|Action=Allow|Active=TRUE|Dir=In|{ports}|App={app}|EmbedCtxt=AI Hub|\n")
            };
            let Programs { nats, python } = paths.programs();
            let all = [
                rule(&nats, "Protocol=6|LPort=4222"),
                rule(&python, "Protocol=6|LPort=8131|LPort=8132"),
                rule(&python, "Protocol=17|LPort=5353"),
            ];
            std::fs::write(&rules, all.concat()).unwrap();
        }
        assert_eq!(seen(&paths), closed); // decided once for all processes of a start
        assert!(paths.look_at_firewall());
        assert_eq!(seen(&paths), ("0.0.0.0".into(), "1".into()));
        std::fs::write(&mark, "of an app in another folder").unwrap();
        assert!(!paths.look_at_firewall());
        std::fs::write(&mark, &paths.programs().python).unwrap();
        paths.firewall = None;
        assert!(!paths.look_at_firewall()); // ports of its own
        paths.firewall = Some(Double { run: vec![], rules });
        paths.headless = true;
        assert!(!paths.look_at_firewall());
        // the port of the hub that was taken over
        assert_eq!(paths.nats_port(), 5000);
        std::fs::write(folder.join("hub.json"), r#"{"url": "tls://127.0.0.1:6000"}"#).unwrap();
        assert_eq!(paths.nats_port(), 6000);
        std::fs::remove_dir_all(folder).unwrap();
    }
}
