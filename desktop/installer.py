"""The Windows installer: python desktop/installer.py. Makes the package (bundle.py), then Tauri's CLI builds the app
and packs both. Needs the CLI (cargo install tauri-cli --version 2.11.4 --locked); it downloads NSIS and WebView2."""
import os, shutil, subprocess, sys
from pathlib import Path

SHELL = Path(__file__).resolve().parent / "src-tauri"
PACKAGE = SHELL / "target" / "package"

if __name__ == "__main__":
    if sys.platform != "win32":
        sys.exit("the Windows installer is made on Windows")
    if not shutil.which("cargo-tauri"):
        sys.exit("missing: Tauri's CLI. cargo install tauri-cli --version 2.11.4 --locked")
    # the pinned tools are downloaded here, not into the hub of whoever builds; before hub is imported
    os.environ["AI_HUB_DIR"] = str(SHELL / "target" / "package-tools")
    import bundle
    if PACKAGE.exists():
        shutil.rmtree(PACKAGE)  # ours: the last build
    bundle.build("windows", PACKAGE)
    if missing := [n for n in bundle.DLLS if not (PACKAGE / "bin" / n).is_file()]:
        sys.exit(f"missing: {', '.join(missing)}, see above")
    subprocess.run(["cargo", "tauri", "build", "--config", "installer/tauri.windows-installer.json", "--", "--locked"],
                   cwd=SHELL, check=True)
    for made in (SHELL / "target" / "release" / "bundle" / "nsis").glob("*.exe"):
        print(f"{made} {made.stat().st_size / 1e6:.1f} MB")
