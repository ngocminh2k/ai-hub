//! Lets other machines through the Windows firewall, once, with the user's consent (design.md section 13), and knows
//! whether they still can get in. macOS has no such step: there only the user's choice counts.

use std::path::{Path, PathBuf};

use serde::Deserialize;

pub use imp::*;

/// Instead of the real firewall, for tests: a command that gets what `firewall.ps1` gets, and a file of rules, a line
/// each, as the registry has them.
#[derive(Clone, Deserialize)]
pub struct Double {
    pub run: Vec<String>,
    pub rules: PathBuf,
}

/// The programs that listen, and whose rules are meant.
pub struct Programs {
    pub nats: String,
    pub python: String,
}

impl Programs {
    pub fn new(nats: &Path, python: &Path) -> Self {
        let native = |p: &Path| p.to_string_lossy().replace('/', if cfg!(windows) { "\\" } else { "/" });
        Self { nats: native(nats), python: native(python) }
    }
}

#[derive(Debug, PartialEq)]
pub enum Why {
    Declined,
    Failed,
}

struct Rule<'a> {
    text: &'a str,
}

/// "v2.33|Action=Allow|Active=TRUE|Dir=In|Protocol=6|LPort=8131|LPort=8132|App=C:\...|Name=...|EmbedCtxt=AI Hub|"
impl Rule<'_> {
    fn has(&self, name: &str, value: &str) -> bool {
        self.text.split('|').filter_map(|part| part.split_once('=')).any(|(n, v)| n == name && v == value)
    }

    fn is_for(&self, program: &str) -> bool {
        let app = self.text.split('|').find_map(|part| part.strip_prefix("App="));
        app.is_some_and(|app| expand(app).to_lowercase() == program.to_lowercase())
    }

    fn counts(&self) -> bool {
        self.has("Active", "TRUE") && self.has("Dir", "In")
    }
}

/// %NAME% as the environment has it: Windows keeps some paths that way.
fn expand(path: &str) -> String {
    let mut parts = path.split('%');
    let mut out = parts.next().unwrap_or_default().to_owned();
    while let (Some(name), Some(rest)) = (parts.next(), parts.next()) {
        out += &std::env::var(name).unwrap_or_default();
        out += rest;
    }
    out
}

/// Whether our three rules are all there and nothing blocks the two programs.
fn lets_in(rules: &[String], programs: &Programs) -> bool {
    let rules: Vec<_> = rules.iter().map(|text| Rule { text }).filter(Rule::counts).collect();
    let open = |program: &str, protocol: &str, port: &str| {
        rules.iter().any(|r| {
            r.has("EmbedCtxt", "AI Hub")
                && r.has("Action", "Allow")
                && r.has("Protocol", protocol)
                && r.has("LPort", port)
                && r.is_for(program)
        })
    };
    let (nats, python) = (&programs.nats, &programs.python);
    open(nats, "6", "4222")
        && open(python, "6", "8131")
        && open(python, "6", "8132")
        && open(python, "17", "5353")
        && !rules.iter().any(|r| r.has("Action", "Block") && (r.is_for(nats) || r.is_for(python)))
}

fn any_of_ours(rules: &[String], programs: &Programs) -> bool {
    let ours = |r: &Rule| r.has("EmbedCtxt", "AI Hub") && (r.is_for(&programs.nats) || r.is_for(&programs.python));
    rules.iter().map(|text| Rule { text }).any(|r| ours(&r))
}

#[cfg(windows)]
mod imp {
    use std::mem::size_of;
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    use std::ptr;
    use std::time::Duration;

    use windows_sys::Win32::Foundation::{ERROR_CANCELLED, ERROR_SUCCESS, WAIT_OBJECT_0};
    use windows_sys::Win32::System::Ole::{OleInitialize, OleUninitialize};
    use windows_sys::Win32::System::Registry::*;
    use windows_sys::Win32::System::SystemInformation::GetSystemWindowsDirectoryW;
    use windows_sys::Win32::System::Threading::{GetExitCodeProcess, WaitForSingleObject, CREATE_NO_WINDOW};
    use windows_sys::Win32::UI::Shell::{ShellExecuteExW, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW};
    use windows_sys::Win32::UI::WindowsAndMessaging::SW_HIDE;

    use super::{any_of_ours, lets_in, Double, Programs, Why};
    use crate::procs::wide;

    const RULES: &str = r"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules";

    /// The `--firewall add|remove` process, which has administrator rights. It takes no path from outside: the
    /// programs are those next to it. Returns the code to exit with.
    pub fn step(action: Option<&str>) -> i32 {
        let Some(action) = action.filter(|a| ["add", "remove"].contains(a)) else { return crate::hub::BAD_CONFIG };
        let Some(beside) = std::env::current_exe().ok().and_then(|exe| Some(exe.parent()?.to_owned())) else {
            return 1;
        };
        let (nats, python) = (beside.join(r"bin\nats-server.exe"), beside.join(r"python\python.exe"));
        if action == "add" && !(nats.is_file() && python.is_file()) {
            return crate::hub::BAD_CONFIG; // not an installed app
        }
        // From Windows itself: the user's own environment can name another folder.
        let mut root = [0; 260];
        // SAFETY: a buffer with its length. It says how much it wrote, or how much it would need.
        let size = unsafe { GetSystemWindowsDirectoryW(root.as_mut_ptr(), root.len() as u32) } as usize;
        let Some(root) = root.get(..size).filter(|r| !r.is_empty()).map(String::from_utf16_lossy) else { return 1 };
        let mut shell = Command::new(format!(r"{root}\System32\WindowsPowerShell\v1.0\powershell.exe"));
        shell.args(["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]);
        shell.arg(include_str!("firewall.ps1"));
        // Nothing of the user's environment: with these rights a module from their folders must not be loaded.
        shell.env_clear().env("SystemRoot", &root).env("windir", &root).env("TEMP", format!(r"{root}\Temp"));
        shell.env("PSModulePath", format!(r"{root}\System32\WindowsPowerShell\v1.0\Modules"));
        run(shell, action, &Programs::new(&nats, &python))
    }

    fn run(mut command: Command, action: &str, programs: &Programs) -> i32 {
        command.env("AIHUB_FIREWALL", action).env("AIHUB_NATS", &programs.nats).env("AIHUB_PYTHON", &programs.python);
        command.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).creation_flags(CREATE_NO_WINDOW);
        command.status().ok().and_then(|status| status.code()).unwrap_or(1)
    }

    /// Asks Windows, which asks the user, and waits until the rules are made or gone.
    pub fn change(action: &str, programs: &Programs, double: Option<&Double>) -> Result<(), Why> {
        let code = match double {
            Some(double) => {
                let mut command = Command::new(&double.run[0]);
                command.args(&double.run[1..]);
                run(command, action, programs)
            }
            None => elevated(action)?,
        };
        let done = || {
            let rules = rules(double);
            if action == "add" {
                lets_in(&rules, programs)
            } else {
                !any_of_ours(&rules, programs)
            }
        };
        match code {
            // Windows may write them a moment later
            0 if (0..15).any(|i| {
                done()
                    || (i < 14 && {
                        std::thread::sleep(Duration::from_millis(200));
                        false
                    })
            }) =>
            {
                Ok(())
            }
            1223 => Err(Why::Declined), // ERROR_CANCELLED, from the double
            _ => Err(Why::Failed),
        }
    }

    /// This same program, from a folder the user can write: it loads no DLL from there (build.rs). Somebody who can
    /// replace the program itself gets what the user then allows; that is a risk of every install per user.
    fn elevated(action: &str) -> Result<i32, Why> {
        let exe = std::env::current_exe().map_err(|_| Why::Failed)?;
        let (verb, exe, args) = (wide("runas"), wide(&exe.to_string_lossy()), wide(&format!("--firewall {action}")));
        let mut info = SHELLEXECUTEINFOW {
            cbSize: size_of::<SHELLEXECUTEINFOW>() as u32,
            fMask: SEE_MASK_NOCLOSEPROCESS,
            lpVerb: verb.as_ptr(),
            lpFile: exe.as_ptr(),
            lpParameters: args.as_ptr(),
            nShow: SW_HIDE,
            ..Default::default()
        };
        // SAFETY: the strings live until the call has returned; the process handle it gives is ours, and is checked.
        unsafe {
            let ole = OleInitialize(ptr::null()) >= 0;
            let started = ShellExecuteExW(&mut info) != 0;
            let error = std::io::Error::last_os_error().raw_os_error();
            if ole {
                OleUninitialize();
            }
            if !started || info.hProcess.is_null() {
                return Err(if error == Some(ERROR_CANCELLED as i32) { Why::Declined } else { Why::Failed });
            }
            let process = OwnedHandle::from_raw_handle(info.hProcess);
            let mut code = 1;
            if WaitForSingleObject(process.as_raw_handle(), 120_000) != WAIT_OBJECT_0
                || GetExitCodeProcess(process.as_raw_handle(), &mut code) == 0
            {
                return Err(Why::Failed);
            }
            Ok(code as i32)
        }
    }

    pub fn is_open(programs: &Programs, double: Option<&Double>) -> bool {
        lets_in(&rules(double), programs)
    }

    pub fn is_ours_there(programs: &Programs, double: Option<&Double>) -> bool {
        any_of_ours(&rules(double), programs)
    }

    /// Returns when rules may have changed.
    pub fn wait_for_change(double: Option<&Double>) {
        if let Some(double) = double {
            let when = || std::fs::metadata(&double.rules).and_then(|m| m.modified()).ok();
            let before = when();
            while when() == before {
                std::thread::sleep(Duration::from_millis(200));
            }
            return;
        }
        let changed = Key::open(KEY_NOTIFY).is_some_and(|key| {
            // SAFETY: an open key; without an event the call returns when something has changed.
            let filter = REG_NOTIFY_CHANGE_LAST_SET | REG_NOTIFY_CHANGE_NAME;
            unsafe { RegNotifyChangeKeyValue(key.0, 0, filter, ptr::null_mut(), 0) == ERROR_SUCCESS }
        });
        // One change is often several.
        std::thread::sleep(Duration::from_secs(if changed { 1 } else { 60 }));
    }

    struct Key(HKEY);

    impl Key {
        fn open(rights: u32) -> Option<Self> {
            let mut key = ptr::null_mut();
            // SAFETY: a string that ends with 0, and a place for the key.
            let done = unsafe { RegOpenKeyExW(HKEY_LOCAL_MACHINE, wide(RULES).as_ptr(), 0, rights, &mut key) };
            (done == ERROR_SUCCESS).then_some(Self(key))
        }
    }

    impl Drop for Key {
        fn drop(&mut self) {
            // SAFETY: opened by us, closed once.
            unsafe { RegCloseKey(self.0) };
        }
    }

    /// All rules of this machine, as text. Everybody may read them. None can be read: none let anybody in.
    fn rules(double: Option<&Double>) -> Vec<String> {
        if let Some(double) = double {
            let text = std::fs::read_to_string(&double.rules).unwrap_or_default();
            return text.lines().map(String::from).collect();
        }
        let mut found = vec![];
        let Some(key) = Key::open(KEY_QUERY_VALUE) else { return found };
        let (mut name, mut data) = (vec![0u16; 1 << 14], vec![0u16; 1 << 16]);
        for i in 0.. {
            let (mut name_len, mut size, mut kind) = (name.len() as u32, (data.len() * 2) as u32, 0);
            // SAFETY: each buffer goes with its own length.
            let done = unsafe {
                let (name, data) = (name.as_mut_ptr(), data.as_mut_ptr());
                RegEnumValueW(key.0, i, name, &mut name_len, ptr::null(), &mut kind, data.cast(), &mut size)
            };
            match done {
                ERROR_SUCCESS if kind == REG_SZ => {
                    let text = String::from_utf16_lossy(&data[..size as usize / 2]);
                    found.push(text.trim_end_matches('\0').to_owned());
                }
                ERROR_SUCCESS => {}
                _ => break, // the last one, or one that is too long to be a rule
            }
        }
        found
    }

    #[cfg(test)]
    mod tests {
        /// Only reads. Every Windows comes with rules, and with none for a program that does not exist.
        #[test]
        fn reads_the_rules_of_this_machine() {
            let rules = super::rules(None);
            assert!(rules.iter().any(|r| r.contains("|Dir=In|")), "{}", rules.len());
            let nobody = super::Programs { nats: r"C:\no\nats.exe".into(), python: r"C:\no\python.exe".into() };
            assert!(!super::is_open(&nobody, None) && !super::is_ours_there(&nobody, None));
        }
    }
}

#[cfg(unix)]
mod imp {
    use super::{Double, Programs, Why};

    pub fn change(_: &str, _: &Programs, _: Option<&Double>) -> Result<(), Why> {
        Ok(())
    }

    pub fn is_open(_: &Programs, _: Option<&Double>) -> bool {
        true
    }

    pub fn wait_for_change(_: Option<&Double>) {
        loop {
            std::thread::park();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_three_rules_and_no_block() {
        let programs =
            Programs { nats: r"C:\Máy\AI Hub\bin\nats-server.exe".into(), python: r"C:\Máy\py.exe".into() };
        let rule = |action: &str, more: &str, app: &str| {
            format!(
                "v2.33|Action={action}|Active=TRUE|Dir=In|{more}|RA4=LocalSubnet|App={app}|Name=x|EmbedCtxt=AI Hub|"
            )
        };
        // Windows writes programs in small letters when it makes a rule itself
        let nats = rule("Allow", "Protocol=6|LPort=4222", &programs.nats.to_lowercase());
        let router = rule("Allow", "Protocol=6|LPort=8131|LPort=8132", &programs.python);
        let names = rule("Allow", "Protocol=17|LPort=5353", &programs.python);
        let all = vec![nats.clone(), router.clone(), names.clone()];
        assert!(lets_in(&all, &programs) && any_of_ours(&all, &programs));
        for i in 0..3 {
            let mut fewer = all.clone();
            fewer.remove(i);
            assert!(!lets_in(&fewer, &programs) && any_of_ours(&fewer, &programs));
            let mut off = all.clone();
            off[i] = off[i].replace("Active=TRUE", "Active=FALSE");
            assert!(!lets_in(&off, &programs));
        }
        let with = |more: String| [all.clone(), vec![more]].concat();
        assert!(!lets_in(&with(rule("Block", "Protocol=6|Profile=Public", &programs.python)), &programs));
        assert!(lets_in(&with(rule("Block", "Protocol=6", r"C:\other\python.exe")), &programs));
        assert!(lets_in(&with(rule("Block", "Protocol=6", &programs.python).replace("Dir=In", "Dir=Out")), &programs));
        assert!(!any_of_ours(&[router.replace("EmbedCtxt=AI Hub", "EmbedCtxt=mine")], &programs));
    }

    #[test]
    fn variables_in_a_path() {
        std::env::set_var("AIHUB_TEST_PLACE", r"C:\here");
        assert_eq!(expand(r"%AIHUB_TEST_PLACE%\a.exe"), r"C:\here\a.exe");
        assert_eq!(expand(r"C:\100% sure\a.exe"), r"C:\100"); // odd, and never one of ours
        assert_eq!(expand(r"C:\plain.exe"), r"C:\plain.exe");
    }
}
