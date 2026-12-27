//! What the installer asks of the app before it replaces or removes it (design.md section 15): `--stop` and
//! `--uninstall`. Both return when no process of the app and of its hub is left.

use std::path::Path;

use crate::config::Paths;
use crate::pages;

/// Ends the app that runs with these files, the way "Thoát" does.
#[cfg(windows)]
pub fn stop(identifier: &str, paths: &Paths) {
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::process::Command;
    use std::ptr;
    use std::time::{Duration, Instant};

    use windows_sys::Win32::Foundation::WAIT_OBJECT_0;
    use windows_sys::Win32::System::Threading::*;
    use windows_sys::Win32::UI::WindowsAndMessaging::{FindWindowW, GetWindowThreadProcessId};

    use crate::procs::wide;

    // The window through which a second start reaches the first (tauri-plugin-single-instance).
    let mut pid = 0;
    // SAFETY: strings that end with 0, a place for the process id, and a handle that is owned once it is known to be
    // valid. A window that has gone meanwhile leaves the id 0.
    let app = unsafe {
        let window =
            FindWindowW(wide(&format!("{identifier}-sic")).as_ptr(), wide(&format!("{identifier}-siw")).as_ptr());
        if !window.is_null() {
            GetWindowThreadProcessId(window, &mut pid);
        }
        let app = if pid == 0 { ptr::null_mut() } else { OpenProcess(PROCESS_SYNCHRONIZE | PROCESS_TERMINATE, 0, pid) };
        if app.is_null() {
            return;
        }
        OwnedHandle::from_raw_handle(app)
    };
    let args = std::env::args().skip(1).filter(|a| !["--stop", "--uninstall", "--silent"].contains(&a.as_str()));
    let _ = std::env::current_exe().and_then(|exe| Command::new(exe).args(args).arg("--quit").status());
    // SAFETY: a valid handle. A hub that does not stop by itself ends with the app, whose job it is in.
    unsafe {
        if WaitForSingleObject(app.as_raw_handle(), 40_000) != WAIT_OBJECT_0 {
            TerminateProcess(app.as_raw_handle(), 1);
            WaitForSingleObject(app.as_raw_handle(), 5_000);
        }
    }
    // Windows ends the job's processes a moment later, and until then their files cannot be replaced.
    let nats = &paths.nats_server();
    let deadline = Instant::now() + Duration::from_secs(10);
    while nats.exists() && std::fs::OpenOptions::new().write(true).open(nats).is_err() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(100));
    }
}

/// What stays when the app goes, and where.
pub fn kept(paths: &Paths, done: &str) -> String {
    let models = pages::worker(paths)["models_dir"].as_str().map(String::from);
    let models = models.unwrap_or_else(|| paths.state.join("models").display().to_string());
    format!(
        "{done}\n\nCác file sau được giữ lại; cài lại thì các máy đã ghép tự nối, không phải mời lại.\n\n\
         Cấu hình, token và key: {}\nModel: {models}",
        paths.state.display()
    )
}

/// After `stop`: takes back what the app has changed in the system. Autostart is the uninstaller's: it removes the entry
/// by itself. The hub's files stay, and the text says where. Returns the code to exit with.
#[cfg(windows)]
pub fn uninstall(data: &Path, paths: &Paths, silent: bool) -> i32 {
    use crate::{firewall, procs};

    let (programs, double) = (paths.programs(), paths.firewall.as_ref());
    let left = paths.has_firewall()
        && firewall::is_ours_there(&programs, double) // else Windows need not ask
        && firewall::change("remove", &programs, double).is_err();
    let _ = std::fs::remove_file(data.join("lan-open"));
    if !silent {
        let mut text = kept(paths, "AI Hub đã dừng.");
        if left {
            text += "\n\nLuật tường lửa của AI Hub vẫn còn. Muốn xoá: mở Windows Defender Firewall with Advanced \
                     Security, chọn Inbound Rules rồi xoá nhóm AI Hub.";
        }
        if paths.state.join("old-tasks.json").exists() {
            text += "\n\nHub cũ dựng bằng tác vụ Windows vẫn đang tắt. Tên các tác vụ nằm trong old-tasks.json ở \
                     thư mục cấu hình; bật lại bằng Task Scheduler.";
        }
        procs::tell(&text, false);
    }
    i32::from(left)
}

#[cfg(unix)]
pub fn stop(_: &str, _: &Paths) {}

#[cfg(unix)]
pub fn uninstall(_: &Path, _: &Paths, _: bool) -> i32 {
    crate::hub::BAD_CONFIG // there "Chuẩn bị gỡ" does it
}
