fn main() {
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
