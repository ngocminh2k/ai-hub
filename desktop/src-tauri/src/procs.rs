//! Starts the hub's processes so that none of them, or of theirs, outlives the app (design.md section 5).
//! No Tauri types here.

use std::collections::BTreeMap;
use std::ffi::OsString;
use std::path::PathBuf;

pub use imp::*;

/// What to start, with every variable filled in. `exe` is a full path: no shell, no search.
pub struct Launch {
    pub exe: PathBuf,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub env: BTreeMap<String, OsString>,
}

/// Windows: the app puts itself in a job that kills its members when its last handle closes. Whatever the app
/// starts, the hub's processes and the web view's alike, is in the job from the moment it exists, and the app
/// holds the only handle, so however the app ends, Windows ends them all. Each process of the hub also gets a job
/// of its own inside that one: ending it ends what it started, and nothing else.
#[cfg(windows)]
mod imp {
    use std::io;
    use std::mem::{size_of, size_of_val, zeroed};
    use std::os::windows::io::{AsRawHandle, FromRawHandle, IntoRawHandle, OwnedHandle};
    use std::os::windows::process::CommandExt;
    use std::path::Path;
    use std::process::{Child, Command, Stdio};
    use std::ptr;
    use std::sync::Arc;

    use windows_sys::Win32::Foundation::{HANDLE, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::NetworkManagement::IpHelper::{
        GetExtendedTcpTable, MIB_TCP6TABLE_OWNER_PID, MIB_TCPTABLE_OWNER_PID, TCP_TABLE_OWNER_PID_LISTENER,
    };
    use windows_sys::Win32::Networking::WinSock::{AF_INET, AF_INET6};
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    use windows_sys::Win32::System::Com::CoTaskMemFree;
    use windows_sys::Win32::System::Diagnostics::ToolHelp::*;
    use windows_sys::Win32::System::JobObjects::*;
    use windows_sys::Win32::System::Ole::{OleInitialize, OleUninitialize};
    use windows_sys::Win32::System::SystemInformation::{ComputerNameDnsHostname, GetComputerNameExW};
    use windows_sys::Win32::System::Threading::*;
    use windows_sys::Win32::UI::Shell::*;
    use windows_sys::Win32::UI::WindowsAndMessaging::*;

    use super::Launch;

    /// Its members end with its last handle. `limits` are added to that.
    fn job(limits: u32) -> io::Result<OwnedHandle> {
        // SAFETY: no attributes and no name: a private job, with a handle that children do not inherit.
        let job = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };
        if job.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: a new handle that nothing else owns.
        let job = unsafe { OwnedHandle::from_raw_handle(job) };
        // SAFETY: a plain C struct, for which all zeroes means "no limits".
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = unsafe { zeroed() };
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | limits;
        // SAFETY: the pointer and the length describe `info`; the handle is valid.
        check(unsafe {
            SetInformationJobObject(
                job.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                size_of_val(&info) as u32,
            )
        })?;
        Ok(job)
    }

    fn check(done: i32) -> io::Result<()> {
        if done == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }

    pub struct Supervisor(());

    /// A process of the hub and everything it started.
    #[derive(Clone)]
    pub struct Tree(Arc<OwnedHandle>);

    impl Tree {
        pub fn kill(&self) {
            // SAFETY: a valid job handle.
            unsafe { TerminateJobObject(self.0.as_raw_handle(), 1) };
        }

        /// Its process has ended: so must what that started.
        pub fn sweep(&self) {
            self.kill();
        }
    }

    impl Supervisor {
        /// Call once, before anything starts a process.
        pub fn new() -> io::Result<Self> {
            // BREAKAWAY_OK only lets `open_outside` leave, which asks for it. The hub's processes cannot: their own
            // jobs do not allow it.
            let job = job(JOB_OBJECT_LIMIT_BREAKAWAY_OK)?;
            // SAFETY: both handles are valid.
            check(unsafe { AssignProcessToJobObject(job.as_raw_handle(), GetCurrentProcess()) })?;
            // Never closed by us: closing it would end this process too. Windows closes it when the app ends.
            let _ = job.into_raw_handle();
            Ok(Self(()))
        }

        /// Starts a process without a window. `pipes` sets its stdin, stdout and stderr.
        pub fn spawn(&self, launch: &Launch, pipes: impl FnOnce(&mut Command)) -> io::Result<(Child, Tree)> {
            let native = |p: &Path| p.to_string_lossy().replace('/', "\\");
            let mut command = Command::new(native(&launch.exe));
            command.args(&launch.args).current_dir(native(&launch.cwd)).env_clear().envs(&launch.env);
            command.creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED);
            pipes(&mut command);
            let tree = Tree(Arc::new(job(0)?));
            let mut child = command.spawn()?;
            // Suspended until it is in its job, so nothing it starts can be outside.
            // SAFETY: both handles are valid.
            let done = check(unsafe { AssignProcessToJobObject(tree.0.as_raw_handle(), child.as_raw_handle()) })
                .and_then(|()| resume(child.id()));
            if let Err(e) = done {
                let _ = child.kill();
                return Err(e);
            }
            Ok((child, tree))
        }
    }

    /// Lets a process that was created suspended run. std does not give out the handle of its only thread.
    fn resume(pid: u32) -> io::Result<()> {
        // SAFETY: plain calls; `entry` has its size set, and each handle is owned as soon as it is known to be valid.
        unsafe {
            let all = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
            if all == INVALID_HANDLE_VALUE {
                return Err(io::Error::last_os_error());
            }
            let all = OwnedHandle::from_raw_handle(all);
            let mut entry: THREADENTRY32 = zeroed();
            entry.dwSize = size_of::<THREADENTRY32>() as u32;
            let mut more = Thread32First(all.as_raw_handle(), &mut entry);
            while more != 0 {
                if entry.th32OwnerProcessID == pid {
                    let thread = OpenThread(THREAD_SUSPEND_RESUME, 0, entry.th32ThreadID);
                    if thread.is_null() {
                        return Err(io::Error::last_os_error());
                    }
                    let thread = OwnedHandle::from_raw_handle(thread);
                    return check((ResumeThread(thread.as_raw_handle()) != u32::MAX).into());
                }
                more = Thread32Next(all.as_raw_handle(), &mut entry);
            }
        }
        Err(io::ErrorKind::NotFound.into())
    }

    /// Starts a program that is to outlive the app.
    pub fn open_outside(argv: &[String]) -> io::Result<u32> {
        let start = |flags| {
            let mut command = Command::new(&argv[0]);
            command.args(&argv[1..]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
            command.creation_flags(CREATE_NO_WINDOW | flags).spawn()
        };
        // Refused when whoever started the app has it in a job that nothing may leave.
        Ok(start(CREATE_BREAKAWAY_FROM_JOB).or_else(|_| start(0))?.id())
    }

    pub fn opener() -> Vec<String> {
        let root = std::env::var("SystemRoot").unwrap_or(r"C:\Windows".into());
        vec![format!(r"{root}\System32\rundll32.exe"), "url.dll,FileProtocolHandler".into()]
    }

    pub fn curl() -> Command {
        let root = std::env::var("SystemRoot").unwrap_or(r"C:\Windows".into());
        let mut curl = Command::new(format!(r"{root}\System32\curl.exe"));
        curl.creation_flags(CREATE_NO_WINDOW);
        curl
    }

    /// The program that listens on a TCP port: its process id and its name.
    pub fn listener(port: u16) -> Option<(u32, String)> {
        let pid = owner(port, AF_INET.into()).or_else(|| owner(port, AF_INET6.into()))?;
        Some((pid, name(pid).unwrap_or(format!("PID {pid}"))))
    }

    /// Whether it is `pid` that listens on the port.
    pub fn listens(pid: u32, port: u16) -> bool {
        owner(port, AF_INET.into()) == Some(pid) || owner(port, AF_INET6.into()) == Some(pid)
    }

    fn owner(port: u16, family: u32) -> Option<u32> {
        let mut table = vec![0u32; 4096];
        let find = |p: u32, pid: u32| ((p as u16).swap_bytes() == port).then_some(pid);
        for _ in 0..5 {
            let mut size = size_of_val(&table[..]) as u32;
            // SAFETY: the buffer is `size` bytes long and aligned for the tables, which consist of u32 (and bytes).
            let answer = unsafe {
                GetExtendedTcpTable(table.as_mut_ptr().cast(), &mut size, 0, family, TCP_TABLE_OWNER_PID_LISTENER, 0)
            };
            if answer == 0 {
                // SAFETY: Windows filled the table and says how many rows it has.
                return unsafe {
                    if family == u32::from(AF_INET) {
                        let t = table.as_ptr().cast::<MIB_TCPTABLE_OWNER_PID>();
                        let rows = std::slice::from_raw_parts((&raw const (*t).table).cast(), table[0] as usize);
                        rows.iter().find_map(|r: &Row4| find(r.dwLocalPort, r.dwOwningPid))
                    } else {
                        let t = table.as_ptr().cast::<MIB_TCP6TABLE_OWNER_PID>();
                        let rows = std::slice::from_raw_parts((&raw const (*t).table).cast(), table[0] as usize);
                        rows.iter().find_map(|r: &Row6| find(r.dwLocalPort, r.dwOwningPid))
                    }
                };
            }
            table.resize(size as usize / 4 + 1024, 0); // too small, or it grew since
        }
        None
    }
    type Row4 = windows_sys::Win32::NetworkManagement::IpHelper::MIB_TCPROW_OWNER_PID;
    type Row6 = windows_sys::Win32::NetworkManagement::IpHelper::MIB_TCP6ROW_OWNER_PID;

    fn name(pid: u32) -> Option<String> {
        let mut text = [0u16; 1024];
        let mut size = text.len() as u32;
        // SAFETY: the buffer and its length belong together; the handle is owned once it is known to be valid.
        unsafe {
            let process: HANDLE = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if process.is_null() {
                return None;
            }
            let process = OwnedHandle::from_raw_handle(process);
            check(QueryFullProcessImageNameW(process.as_raw_handle(), 0, text.as_mut_ptr(), &mut size)).ok()?;
        }
        Path::new(&String::from_utf16_lossy(&text[..size as usize])).file_name()?.to_str().map(String::from)
    }

    pub fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain([0]).collect()
    }

    /// The name of this computer.
    pub fn host_name() -> Option<String> {
        let mut text = [0u16; 256];
        let mut size = text.len() as u32;
        // SAFETY: the buffer and its length belong together.
        check(unsafe { GetComputerNameExW(ComputerNameDnsHostname, text.as_mut_ptr(), &mut size) }).ok()?;
        Some(String::from_utf16_lossy(&text[..size as usize]))
    }

    /// The bytes this user can still write in a folder that exists.
    pub fn free_space(folder: &Path) -> Option<u64> {
        let mut free = 0;
        // SAFETY: a string that ends with 0, and one place for the only number asked for.
        let done = unsafe {
            GetDiskFreeSpaceExW(wide(&folder.to_string_lossy()).as_ptr(), &mut free, ptr::null_mut(), ptr::null_mut())
        };
        check(done).ok().map(|()| free)
    }

    /// Lets the user choose a folder, starting at `from`. `owner`: the window it belongs to. None: cancelled.
    pub fn pick_folder(from: &str, owner: isize) -> Option<String> {
        /// The dialog is there: select the folder whose name is in `data`.
        unsafe extern "system" fn start(dialog: HANDLE, message: u32, _: isize, data: isize) -> i32 {
            if message == BFFM_INITIALIZED {
                // SAFETY: the dialog's own window, and the string that `pick_folder` keeps until the dialog ends.
                unsafe { SendMessageW(dialog, BFFM_SETSELECTIONW, 1, data) };
            }
            0
        }
        let (from, title) = (wide(from), wide("Chọn nơi để model"));
        // A thread of its own: the dialog needs one that nobody else has set up for COM.
        std::thread::spawn(move || {
            let ask = BROWSEINFOW {
                hwndOwner: owner as HANDLE,
                lpszTitle: title.as_ptr(),
                ulFlags: BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX,
                lpfn: Some(start),
                lParam: from.as_ptr() as isize,
                ..Default::default()
            };
            let mut path = [0u16; 4096];
            // SAFETY: the strings in `ask` live until the dialog has ended; the list it returns is ours to free.
            let done = unsafe {
                let ole = OleInitialize(ptr::null()) >= 0;
                let chosen = SHBrowseForFolderW(&ask);
                let done = !chosen.is_null()
                    && SHGetPathFromIDListEx(chosen, path.as_mut_ptr(), path.len() as u32, GPFIDL_DEFAULT) != 0;
                CoTaskMemFree(chosen.cast());
                if ole {
                    OleUninitialize();
                }
                done
            };
            let end = path.iter().position(|c| *c == 0).filter(|_| done)?;
            Some(String::from_utf16_lossy(&path[..end]))
        })
        .join()
        .ok()?
    }

    /// A message with OK, or a question with OK and Cancel. Returns when it is answered; true: OK.
    pub fn tell(text: &str, question: bool) -> bool {
        let kind = if question { MB_OKCANCEL | MB_ICONQUESTION } else { MB_OK | MB_ICONINFORMATION };
        // SAFETY: two strings that end with 0 and live until the call returns.
        let answer = unsafe {
            MessageBoxW(ptr::null_mut(), wide(text).as_ptr(), wide("AI Hub").as_ptr(), kind | MB_SETFOREGROUND)
        };
        answer == IDOK
    }
}

/// macOS (and other Unix): the system does not end children with their parent, so each command runs under
/// `--guard`, this same program, which watches a pipe whose only write end the app holds. The command and what it
/// starts are a process group with the guard's process id as its number, so the app can end them without the guard.
#[cfg(unix)]
mod imp {
    use std::ffi::CString;
    use std::io::{self, PipeReader, PipeWriter};
    use std::net::TcpStream;
    use std::os::fd::AsRawFd;
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::process::{CommandExt, ExitStatusExt};
    use std::path::Path;
    use std::process::{Child, Command, ExitStatus, Stdio};
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::thread::sleep;
    use std::time::{Duration, Instant};

    use super::Launch;

    pub struct Supervisor {
        lifeline: PipeReader,
        _held: PipeWriter, // close-on-exec, as std makes it: only the app has the write end
    }

    impl Supervisor {
        pub fn new() -> io::Result<Self> {
            let (lifeline, held) = io::pipe()?;
            Ok(Self { lifeline, _held: held })
        }

        /// Starts a process under a guard. The guard passes on stdin, stdout and the exit code, so for the app it
        /// stands for the process. `pipes` sets its stdin, stdout and stderr.
        pub fn spawn(&self, launch: &Launch, pipes: impl FnOnce(&mut Command)) -> io::Result<(Child, Tree)> {
            let fd = self.lifeline.as_raw_fd();
            let mut guard = Command::new(std::env::current_exe()?);
            guard.arg("--guard").arg(fd.to_string()).arg("--").arg(&launch.exe).args(&launch.args);
            guard.current_dir(&launch.cwd).env_clear().envs(&launch.env).process_group(0);
            pipes(&mut guard);
            // SAFETY: fcntl is async-signal-safe; it changes the forked child's flag only.
            unsafe {
                guard.pre_exec(move || match libc::fcntl(fd, libc::F_SETFD, 0) {
                    -1 => Err(io::Error::last_os_error()),
                    _ => Ok(()),
                })
            };
            let child = guard.spawn()?;
            let tree = Tree(child.id() as libc::pid_t);
            Ok((child, tree))
        }
    }

    /// The guard of a process of the hub.
    #[derive(Clone)]
    pub struct Tree(libc::pid_t);

    impl Tree {
        /// SIGTERM: the guard then ends the group, by force after 3 seconds.
        pub fn kill(&self) {
            // SAFETY: a plain system call.
            unsafe { libc::kill(self.0, libc::SIGTERM) };
        }

        /// The guard has ended. If it was killed, its command and what that started still run: ends them.
        pub fn sweep(&self) {
            // SAFETY: a plain system call. While the group has a member, the system gives its number to no other.
            unsafe { libc::killpg(self.0, libc::SIGKILL) };
        }
    }

    /// Starts a program that is to outlive the app: `open` hands over to the system, which starts it.
    pub fn open_outside(argv: &[String]) -> io::Result<u32> {
        let mut command = Command::new(&argv[0]);
        command.args(&argv[1..]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        let mut child = command.spawn()?;
        let pid = child.id();
        std::thread::spawn(move || child.wait());
        Ok(pid)
    }

    pub fn opener() -> Vec<String> {
        vec!["/usr/bin/open".into()]
    }

    pub fn curl() -> Command {
        Command::new("/usr/bin/curl")
    }

    /// The program that listens on a TCP port: its process id and its name. lsof does not see other users' programs.
    pub fn listener(port: u16) -> Option<(u32, String)> {
        let find = ["-nP", &format!("-iTCP:{port}"), "-sTCP:LISTEN", "-Fpc"].map(String::from);
        let out = Command::new("/usr/sbin/lsof").args(find).output().map(|o| o.stdout).unwrap_or_default();
        let out = String::from_utf8_lossy(&out);
        let field = |mark| out.lines().find_map(|line| line.strip_prefix(mark));
        if let (Some(pid), Some(name)) = (field('p').and_then(|p| p.parse().ok()), field('c')) {
            return Some((pid, name.into()));
        }
        TcpStream::connect(("127.0.0.1", port)).ok().map(|_| (0, "?".into()))
    }

    /// Whether it is `_pid` that listens on the port. That is the guard, so this cannot be looked up: a process that
    /// found the port taken has ended soon after, which the caller sees.
    pub fn listens(_pid: u32, _port: u16) -> bool {
        sleep(Duration::from_millis(500));
        true
    }

    /// The name of this computer.
    pub fn host_name() -> Option<String> {
        let mut text = [0u8; 256];
        // SAFETY: the buffer and its length belong together; the last byte stays 0.
        if unsafe { libc::gethostname(text.as_mut_ptr().cast(), text.len() - 1) } != 0 {
            return None;
        }
        let name = std::ffi::CStr::from_bytes_until_nul(&text).ok()?.to_string_lossy();
        Some(name.trim_end_matches(".local").into())
    }

    /// The bytes this user can still write in a folder that exists.
    pub fn free_space(folder: &Path) -> Option<u64> {
        let path = CString::new(folder.as_os_str().as_bytes()).ok()?;
        // SAFETY: a plain C struct that the call fills in, and a string that ends with 0.
        let disk = unsafe {
            let mut disk: libc::statvfs = std::mem::zeroed();
            (libc::statvfs(path.as_ptr(), &mut disk) == 0).then_some(disk)
        }?;
        #[allow(clippy::unnecessary_cast)] // the types differ between systems
        Some(disk.f_bavail as u64 * disk.f_frsize as u64)
    }

    /// Lets the user choose a folder, starting at `from`. None: cancelled.
    pub fn pick_folder(from: &str, _owner: isize) -> Option<String> {
        const SCRIPT: &str = "on run argv\nset at to POSIX file (item 1 of argv)\ntry\n\
            set chosen to choose folder with prompt \"Chọn nơi để model\" default location at\n\
            on error number n\nif n is -128 then error number -128\n\
            set chosen to choose folder with prompt \"Chọn nơi để model\"\nend try\nPOSIX path of chosen\nend run";
        let chosen = Command::new("/usr/bin/osascript").args(["-e", SCRIPT, from]).output().ok()?;
        let path = String::from_utf8(chosen.stdout).ok()?;
        let path = path.trim_end_matches('\n');
        let path = if path.len() > 1 { path.trim_end_matches('/') } else { path };
        (chosen.status.success() && !path.is_empty()).then(|| path.into())
    }

    /// A message with OK, or a question with OK and Cancel. Returns when it is answered; true: OK.
    pub fn tell(text: &str, question: bool) -> bool {
        const SCRIPT: &str = "on run argv\nif item 2 of argv is \"ask\" then\n\
            display dialog (item 1 of argv) with title \"AI Hub\" buttons {\"Cancel\", \"OK\"} cancel button 1\n\
            else\ndisplay dialog (item 1 of argv) with title \"AI Hub\" buttons {\"OK\"} default button 1\n\
            end if\nend run";
        let kind = if question { "ask" } else { "tell" };
        let shown = Command::new("/usr/bin/osascript").args(["-e", SCRIPT, text, kind]).output();
        shown.is_ok_and(|o| o.status.success())
    }

    static STOP: AtomicBool = AtomicBool::new(false);

    extern "C" fn stop(_: libc::c_int) {
        STOP.store(true, Ordering::SeqCst);
    }

    /// The `--guard <fd> -- <program> <args>...` process. Returns the code to exit with.
    pub fn guard(args: &[String]) -> i32 {
        const BAD_CONFIG: i32 = 78;
        let [fd, _, program, rest @ ..] = args else { return BAD_CONFIG };
        let Ok(fd) = fd.parse::<libc::c_int>() else { return BAD_CONFIG };
        // SAFETY: plain system calls; the handler only stores to an atomic.
        unsafe {
            // Not for the command or its children.
            if libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) == -1 {
                return BAD_CONFIG;
            }
            // Stopping a guard stops its command; without this the command would be left running.
            for signal in [libc::SIGTERM, libc::SIGINT, libc::SIGHUP] {
                libc::signal(signal, stop as extern "C" fn(libc::c_int) as libc::sighandler_t);
            }
        }
        // SAFETY: plain system calls.
        let (group, home) = unsafe { (libc::getpid(), libc::getpgid(libc::getppid())) };
        let Ok(mut child) = Command::new(program).args(rest).spawn() else { return 127 };
        // The command has the group that the app made for this guard; the guard itself goes back to the app's. That
        // fails only if the app is gone: then the guard ends with the group.
        // SAFETY: a plain system call.
        unsafe { libc::setpgid(0, home) };
        // SAFETY: signals the command's process group.
        let signal = |signal| unsafe { libc::killpg(group, signal) };

        while !STOP.load(Ordering::SeqCst) {
            if let Ok(Some(status)) = child.try_wait() {
                signal(libc::SIGKILL); // whatever it left in its group must not outlive this guard
                return code(status);
            }
            let mut pipe = libc::pollfd { fd, events: libc::POLLIN, revents: 0 };
            // Nothing is ever written: any event means every write end is closed, so the app is gone.
            // SAFETY: one valid pollfd.
            if unsafe { libc::poll(&mut pipe, 1, 100) } > 0 {
                break;
            }
        }

        signal(libc::SIGTERM);
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            // try_wait first: it reaps the command, which would otherwise keep the group alive.
            if matches!(child.try_wait(), Ok(Some(_))) && signal(0) != 0 {
                break;
            }
            sleep(Duration::from_millis(50));
        }
        signal(libc::SIGKILL);
        child.wait().map_or(1, code)
    }

    fn code(status: ExitStatus) -> i32 {
        status.code().unwrap_or_else(|| 128 + status.signal().unwrap_or(0))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ping() -> Vec<String> {
        let name = if cfg!(windows) { r"C:\Windows\System32\PING.EXE" } else { "/sbin/ping" };
        [name, if cfg!(windows) { "-n" } else { "-c" }, "30", "127.0.0.1"].map(String::from).to_vec()
    }

    #[test]
    fn finds_who_listens() {
        let socket = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = socket.local_addr().unwrap().port();
        let (pid, name) = listener(port).unwrap();
        assert!(pid == std::process::id() && name.starts_with("aihub"), "{pid} {name}");
        assert!(listens(pid, port));
        drop(socket);
        assert_eq!(listener(port), None);
    }

    #[test]
    fn knows_this_machine() {
        assert!(!host_name().unwrap().is_empty());
        assert!(free_space(&std::env::temp_dir()).unwrap() > 0);
        assert_eq!(free_space(&std::env::temp_dir().join("no such folder")), None);
    }

    /// Not a test: the "app" that `a_browser_outlives_the_app` starts and that ends at once.
    #[test]
    #[ignore]
    fn short_lived_app() {
        let app = Supervisor::new().unwrap();
        let ping = ping();
        let launch = Launch {
            exe: (&ping[0]).into(),
            args: ping[1..].to_vec(),
            cwd: std::env::temp_dir(),
            env: std::env::vars_os().map(|(k, v)| (k.into_string().unwrap(), v)).collect(),
        };
        let quiet = |c: &mut std::process::Command| {
            c.stdout(std::process::Stdio::null());
        };
        println!("\ninside {}", app.spawn(&launch, quiet).unwrap().0.id());
        println!("outside {}", open_outside(&ping).unwrap());
        std::process::exit(0);
    }

    #[test]
    #[cfg(windows)]
    fn a_browser_outlives_the_app_and_the_hub_does_not() {
        let me = std::env::current_exe().unwrap();
        let args = ["--ignored", "--exact", "--nocapture", "procs::tests::short_lived_app"];
        // a file, not a pipe: the browser holds what it inherits
        let file = std::env::temp_dir().join(format!("aihub outside {}", std::process::id()));
        let out = std::fs::File::create(&file).unwrap();
        assert!(std::process::Command::new(me).args(args).stdout(out).status().unwrap().success());
        std::thread::sleep(std::time::Duration::from_millis(500));
        let text = std::fs::read_to_string(&file).unwrap();
        let running = |name: &str| {
            let pid = text.lines().find_map(|line| line.strip_prefix(name)).unwrap().trim().to_owned();
            let list = std::process::Command::new("tasklist").args(["/FI", &format!("PID eq {pid}"), "/NH"]).output();
            (String::from_utf8_lossy(&list.unwrap().stdout).contains("PING"), pid)
        };
        let (inside, outside) = (running("inside "), running("outside "));
        let _ = std::process::Command::new("taskkill").args(["/F", "/PID", &outside.1]).output();
        let _ = std::fs::remove_file(file);
        assert_eq!((inside.0, outside.0), (false, true));
    }
}
