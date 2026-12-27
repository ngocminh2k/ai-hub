fn main() {
    // The libraries of the program come from System32 only, never from its folder, where the user can write: the
    // firewall step runs it with administrator rights. What it loads later: `only_from_windows` in main.rs.
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc") {
        println!("cargo:rustc-link-arg-bins=/DEPENDENTLOADFLAG:0x800");
    }
    // Listed, so that each needs a permission: capabilities/own-pages.json gives them to the app's own pages only.
    let commands = &[
        "state",
        "about",
        "hubs",
        "facts",
        "check",
        "allow",
        "begin",
        "adopt",
        "join",
        "change",
        "autostart",
        "pick_folder",
        "act",
    ];
    let manifest = tauri_build::AppManifest::new().commands(commands);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest)).expect("tauri-build");
}
