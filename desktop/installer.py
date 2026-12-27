"""The installer of the system it runs on, Windows' .exe or the Mac's .dmg: python desktop/installer.py
Makes the package (bundle.py); then Tauri's CLI builds the app and packs both. All of it stays in src-tauri/target.
Needs the CLI, in desktop/src-tauri: cargo install tauri-cli --version 2.11.4 --locked --root target/tools"""
import os, shutil, subprocess, sys
from pathlib import Path

SHELL = Path(__file__).resolve().parent / "src-tauri"
PACKAGE = SHELL / "target" / "package"
MAGIC = {bytes.fromhex(n) for n in ("cffaedfe", "cafebabe")}  # of a program or library for the Mac


def ready_for_mac():
    """Links become files, which is all that Tauri packs; what runs is signed from the inside out (the app: by Tauri)."""
    files = [f for f in PACKAGE.rglob("*") if f.is_file()]
    for link in [f for f in files if f.is_symlink()]:
        real = link.resolve()
        link.unlink()
        shutil.copy2(real, link)
    for file in files:
        with open(file, "rb") as f:
            program = f.read(4) in MAGIC
        if program:
            subprocess.run(["codesign", "--force", "--sign", "-", str(file)], check=True)


def flags():
    """No path of this machine, and so no user name, in the program."""
    places = {os.environ.get("CARGO_HOME", Path.home() / ".cargo"): "cargo",
              os.environ.get("RUSTUP_HOME", Path.home() / ".rustup"): "rust", SHELL: "aihub"}
    windows = ["-Clink-arg=/PDBALTPATH:%_PDB%"] if sys.platform == "win32" else []
    return "\x1f".join([f"--remap-path-prefix={place}={name}" for place, name in places.items()] + windows)


if __name__ == "__main__":
    platform = {"win32": "windows", "darwin": "macos"}.get(sys.platform) or sys.exit("only on Windows and macOS")
    os.environ["PATH"] = str(SHELL / "target" / "tools" / "bin") + os.pathsep + os.environ["PATH"]
    if not shutil.which("cargo-tauri"):
        sys.exit(f"missing: Tauri's CLI\n{__doc__}")
    # the pinned tools are downloaded here, not into the hub of whoever builds; before hub is imported
    os.environ["AI_HUB_DIR"] = str(SHELL / "target" / "package-tools")
    import bundle
    if PACKAGE.exists():
        shutil.rmtree(PACKAGE)  # ours: the last build
    bundle.build(platform, PACKAGE)
    if platform == "macos":
        ready_for_mac()
    elif missing := [n for n in bundle.DLLS if not (PACKAGE / "bin" / n).is_file()]:
        sys.exit(f"missing: {', '.join(missing)}, see above")
    subprocess.run(["cargo", "tauri", "build", "--config", f"installer/{platform}.json", "--", "--locked"], cwd=SHELL,
                   env=os.environ | {"CARGO_ENCODED_RUSTFLAGS": flags()}, check=True)
    for made in (SHELL / "target" / "release" / "bundle").glob("nsis/*.exe" if platform == "windows" else "dmg/*.dmg"):
        print(f"{made} {made.stat().st_size / 1e6:.1f} MB")
