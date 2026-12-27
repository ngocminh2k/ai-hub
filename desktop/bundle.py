"""The folder the installer ships (add-desktop-app design section 2): the hub's code, its own Python with the
libraries, nats-server and uv. Run it on the system it builds for, with the repo's Python:
python desktop/bundle.py --platform windows|macos --out <empty folder>"""
import argparse, hashlib, json, os, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hub import pairing, tools  # noqa: E402

LOCK = ROOT / "desktop" / "requirements.lock"
# app\ is what design section 2 lists plus pairing.BUNDLE: without the latter an installed hub cannot invite
APP = sorted({"hub", "gateway", "adapters", "docs", "join.ps1", "tools.json", *pairing.BUNDLE})
DLLS = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def layout(out, platform):
    """-> (folder of nats-server and uv, of Python, of the hub's code)"""
    out = Path(out)
    if platform == "windows":
        return out / "bin", out / "python", out / "app"
    resources = out / "Contents" / "Resources"
    return out / "Contents" / "MacOS", resources / "python", resources / "app"


def app_files(root=ROOT):
    """The files of APP that git tracks or would add: nothing ignored, so nothing private that lies around."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                          "--", *APP], capture_output=True, check=True, timeout=30).stdout.decode()
    return sorted(n for n in set(out.split("\0"))
                  if n and (Path(root) / n).is_file() and not {"__pycache__", "tests"} & set(n.split("/")))


def copy_app(app, root=ROOT):
    """The code, and bundle-manifest.json over the part of it a joining machine gets."""
    manifest = {}
    for name in app_files(root):
        target = app / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(root) / name, target)
        if name.split("/")[0] in pairing.BUNDLE:
            manifest[name] = hashlib.sha256(target.read_bytes()).hexdigest()
    (app / pairing.MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")


def redist():
    """The newest folder of the VC++ runtime that Visual Studio or its Build Tools have for shipping, or None."""
    roots = [os.environ.get(n, "") for n in ("ProgramFiles", "ProgramFiles(x86)")]
    found = [f for root in roots if root
             for f in Path(root, "Microsoft Visual Studio").glob("*/*/VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT")
             if f.parts[-3].replace(".", "").isdigit() and all((f / n).is_file() for n in DLLS)]
    return max(found, key=lambda f: [int(n) for n in f.parts[-3].split(".")], default=None)


def copy_dlls(python, bin_dir):
    """The VC++ runtime llama.cpp needs (hub/tools.py looks for it next to nats-server) -> what is missing."""
    source = redist() or python  # all from one place: they belong together
    missing = [n for n in DLLS if not (source / n).is_file()]
    for name in set(DLLS) - set(missing):
        shutil.copy2(source / name, bin_dir / name)
    if missing:
        print(f"WARNING: not in the packaged Python: {', '.join(missing)}. Before making an installer, put them in "
              f"{bin_dir} from the redistributable folder of Visual Studio or its Build Tools "
              r"(VC\Redist\MSVC\<version>\x64\Microsoft.VC*.CRT), whose licence allows shipping them. "
              "Not from System32.")
    return missing


def build(platform, out):
    if sys.platform != {"windows": "win32", "macos": "darwin"}[platform]:
        sys.exit(f"build for {platform} on {platform}: uv has to run the packaged Python")
    out = Path(out).resolve()
    if out.exists() and any(out.iterdir()):
        sys.exit(f"{out} is not empty")
    os.environ.pop("AI_HUB_BIN", None)  # the pinned downloads, not those of an installed app
    bin_dir, python, app = layout(out, platform)
    exe = ".exe" if platform == "windows" else ""
    shutil.copytree(tools.ensure("python-build-standalone", platform), python, symlinks=True,
                    ignore=shutil.ignore_patterns(".ok"))
    bin_dir.mkdir(parents=True)
    for name in ("nats-server", "uv"):
        shutil.copy2(tools.ensure(name, platform) / (name + exe), bin_dir / (name + exe))
    scripts = python / ("Scripts" if exe else "bin")
    own = set(scripts.glob("*"))
    subprocess.run([str(bin_dir / ("uv" + exe)), "pip", "install", "--no-config", "--require-hashes", "--no-build",
                    "--link-mode=copy",  # a hard link would share uv's cache with the package
                    "--python", str(python / ("python.exe" if exe else "bin/python3")), "-r", str(LOCK)], check=True)
    for launcher in set(scripts.glob("*")) - own:  # they hold the path of this build machine and break when moved
        launcher.unlink()
    copy_app(app)
    if platform == "windows":
        copy_dlls(python, bin_dir)
    total = 0
    for part in (bin_dir, python, app):
        size = sum(f.stat().st_size for f in part.rglob("*") if f.is_file() and not f.is_symlink())
        total += size
        print(f"{part.relative_to(out).as_posix():<28} {size / 1e6:7.1f} MB")
    print(f"{'total':<28} {total / 1e6:7.1f} MB")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", required=True, choices=["windows", "macos"])
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    build(a.platform, a.out)
