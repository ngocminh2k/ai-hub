//! AI Hub desktop shell: keeps the hub's processes running, shows their state in the tray, and opens the hub's page
//! in a window. What it does is in openspec/changes/add-desktop-app/design.md.

#![windows_subsystem = "windows"]

mod autostart;
mod config;
#[cfg_attr(unix, allow(dead_code))] // only Windows has rules
mod firewall;
mod hub;
mod leave;
mod log;
mod pages;
mod procs;
mod run;
mod ui;

use std::path::Path;
use std::process::exit;

use tauri::Manager;

use config::{Leave, Options, Paths, Shipped};
use run::{Command, Input, Runner};

fn main() {
    #[cfg(unix)]
    {
        let args: Vec<String> = std::env::args().skip(1).collect();
        if args.first().map(String::as_str) == Some("--guard") {
            // Before anything graphical: the guard is this same program, one per process of the hub.
            exit(procs::guard(&args[1..]));
        }
    }
    #[cfg(windows)]
    {
        only_from_windows();
        let args: Vec<String> = std::env::args().skip(1).collect();
        if args.first().map(String::as_str) == Some("--firewall") {
            exit(firewall::step(args.get(1).map(String::as_str)));
        }
    }
    let set_up = || {
        let options = Options::parse(std::env::args().skip(1))?;
        let mut paths = Paths::new(&options)?;
        let shipped = Shipped::load(options.processes.as_deref())?;
        if let Some(leave @ (Leave::Stop | Leave::Uninstall)) = options.leave {
            let context = context(&options, &paths);
            leave::stop(&context.config().identifier, &paths);
            if leave == Leave::Stop {
                exit(0);
            }
            let data = std::env::var_os("LOCALAPPDATA").map(|data| Path::new(&data).join(&context.config().identifier));
            let own = options.state.is_some().then(|| paths.state.join("desktop"));
            paths.firewall.clone_from(&shipped.firewall);
            exit(leave::uninstall(&own.or(data).unwrap_or_default(), &paths, options.silent));
        }
        // Before Tauri: the web view starts processes of its own, and they must be covered too.
        let supervisor = procs::Supervisor::new().map_err(|e| format!("cannot guard the hub's processes: {e}"))?;
        Ok::<_, String>((options, paths, shipped, supervisor))
    };
    let (options, paths, shipped, supervisor) = set_up().unwrap_or_else(|e| {
        eprintln!("{e}");
        exit(hub::BAD_CONFIG);
    });
    if options.headless {
        exit(Runner::new(options, paths, shipped, supervisor).run());
    }
    with_window(options, paths, shipped, supervisor);
}

/// Libraries that are asked for by name from now on come from System32, never from the program's folder, where the user
/// can write. Those it is linked to are loaded before this: build.rs.
#[cfg(windows)]
fn only_from_windows() {
    use windows_sys::Win32::System::LibraryLoader::{SetDefaultDllDirectories, LOAD_LIBRARY_SEARCH_SYSTEM32};
    // SAFETY: takes a number and changes only this process.
    if unsafe { SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32) } == 0 {
        exit(1);
    }
}

fn context(options: &Options, paths: &Paths) -> tauri::Context {
    let mut context = tauri::generate_context!();
    if options.state.is_some() {
        // Another profile is another app: one instance each, and none of them is the user's.
        use std::hash::{DefaultHasher, Hash, Hasher};
        let mut hash = DefaultHasher::new();
        paths.state.hash(&mut hash);
        context.config_mut().identifier += &format!(".{:016x}", hash.finish());
    }
    context
}

fn with_window(options: Options, paths: Paths, shipped: Shipped, supervisor: procs::Supervisor) {
    let context = context(&options, &paths);
    let (own_state, quit) = (options.state.is_some(), options.leave == Some(Leave::Quit));
    let state = paths.state.clone();
    let mut runner = Runner::new(options, paths, shipped, supervisor);
    let send = runner.sender();
    let again = send.clone();

    let app = tauri::Builder::default()
        // First: a second app ends here, before it starts anything.
        .plugin(tauri_plugin_single_instance::init(move |_, args, _| {
            let quit = args.iter().any(|a| a == "--quit");
            drop(again.send(Input::Do(if quit { Command::QuitNow } else { Command::Open })));
        }))
        .plugin(tauri_plugin_autostart::Builder::new().arg("--autostart").build())
        .invoke_handler(pages::handler())
        .setup(move |app| {
            if quit {
                exit(0); // nothing runs that could be told
            }
            let data = if own_state { state.join("desktop") } else { app.path().app_local_data_dir()? };
            runner.attach(app.handle(), data)?;
            let handle = app.handle().clone();
            std::thread::spawn(move || handle.exit(runner.run()));
            Ok(())
        })
        .build(context);
    let app = app.unwrap_or_else(|e| {
        eprintln!("{e}");
        exit(1);
    });
    app.run(move |_, event| match event {
        tauri::RunEvent::WindowEvent { event: tauri::WindowEvent::Destroyed, .. } => {
            let _ = send.send(Input::Do(Command::Closed));
        }
        // The last window was closed: the hub goes on. With a code it is our own exit.
        tauri::RunEvent::ExitRequested { code: None, api, .. } => api.prevent_exit(),
        #[cfg(target_os = "macos")]
        tauri::RunEvent::Reopen { .. } => drop(send.send(Input::Do(Command::Open))),
        _ => {}
    });
}
