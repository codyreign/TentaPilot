"""Build TentaPilot for Windows without using an installed copy or account."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from community_release import build
from windows_package import manifest

VERSION = "3.13.17"
ARCHIVE = f"python-{VERSION}-embed-amd64.zip"
PYTHON_SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
SHELL = "clients/desktop/shell/Cargo.toml"
DESKTOP = "clients/Cargo.toml"
TARGET = "x86_64-pc-windows-msvc"


def runtime(stage: Path, archive: Path, wheels: Path | None, env: dict[str, str]) -> None:
    if hashlib.sha256(archive.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise ValueError("Unexpected embedded Python archive. Check the version and download.")
    dest = stage / "brain/python"
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            if not (dest / entry.filename).resolve().is_relative_to(dest):
                raise ValueError("Unsafe archive path")
        z.extractall(dest)
    pip = [
        sys.executable, "-I", "-B", "-m", "pip", "--isolated", "install",
        "--disable-pip-version-check", "--only-binary=:all:", "--no-deps", "--no-compile",
        "--require-hashes", "--platform", "win_amd64", "--python-version", "3.13",
        "--target", str(dest / "Lib/site-packages"),
        "-r", "clients/desktop/requirements-worker.txt",
    ]
    if wheels:
        pip.extend(["--no-index", "--find-links", str(wheels)])
    subprocess.run(pip, cwd=ROOT, env=env, check=True)
    manifest(stage)


def prerequisites() -> list[dict]:
    checks = []

    def check(name, ok, fix):
        checks.append(dict(name=name, ready=bool(ok), fix="" if ok else fix))

    check("platform", sys.platform == "win32" and platform.machine().lower() in ("amd64", "x86_64")
          and sys.maxsize > 2**32, "Build on Windows x64 using a 64-bit Python.")
    check("python", sys.version_info >= (3, 11), "Use Python 3.11 or later.")
    check("pip", importlib.util.find_spec("pip"), "Install pip for this interpreter.")
    rustc = shutil.which("rustc")
    try:
        info = subprocess.check_output([rustc, "-vV"], text=True, timeout=15) if rustc else ""
        version = tuple(int(v) for v in info.split()[1].split(".")[:2]) if info else ()
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        version, info = (), ""
    check("rust", version >= (1, 88) and f"host: {TARGET}" in info and shutil.which("cargo"),
          "Use the Rust MSVC x64 toolchain (1.88 or later) with Cargo.")
    pf = Path(os.environ.get("ProgramFiles(x86)", ""))
    vswhere = pf / "Microsoft Visual Studio/Installer/vswhere.exe"
    msvc = shutil.which("cl.exe")
    if not msvc and vswhere.is_absolute() and vswhere.is_file():
        try:
            msvc = subprocess.check_output([
                str(vswhere), "-latest", "-products", "*", "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"
            ], text=True, timeout=10).strip()
        except (OSError, subprocess.SubprocessError):
            msvc = None
    check("msvc", msvc, "Add Desktop development with C++ in Visual Studio Build Tools.")
    sdk = pf / "Windows Kits/10/bin"
    check("sdk", shutil.which("rc.exe") or (sdk.is_absolute() and any(sdk.glob("*/x64/rc.exe"))),
          "Select a Windows SDK in Visual Studio Installer or open a Developer PowerShell.")
    return checks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Report build prerequisites and exit.")
    parser.add_argument("--json", action="store_true", help="Print --check results as JSON.")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/TentaPilot")
    parser.add_argument("--offline", type=Path, metavar="CACHE",
                        help="Folder containing the embedded Python zip and all wheels. Cargo must be cached.")
    args = parser.parse_args()
    if args.json and not args.check:
        parser.error("Use --json with --check.")
    checks = prerequisites()
    ready = all(check["ready"] for check in checks)
    if args.check or not ready:
        if args.json:
            print(json.dumps(dict(ready=ready, checks=checks)))
        else:
            for item in checks:
                print("OK" if item["ready"] else "Missing", item["name"], item["fix"])
        raise SystemExit(0 if ready else 1)
    output = args.output.absolute()
    if output.exists() or output.resolve() != output:
        parser.error("Choose an unused output directory with no links. Keep installed copies separate.")
    cache = args.offline.resolve(strict=True) if args.offline else None
    env = os.environ.copy()
    # Avoid inheriting a private build binding or a different target from a developer shell.
    for name in ("FREEFALL_VAULT_TARGET", "TENTA_PROFILE", "TENTA_EDITION", "TENTA_CHANNEL",
                 "CARGO_BUILD_TARGET", "CARGO_TARGET_DIR", "CARGO_ENCODED_RUSTFLAGS"):
        env.pop(name, None)
    # Preserve paths containing spaces as one argument per rustc option.
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join([
        "--remap-path-prefix", f"{Path.home()}=home",
        "--remap-path-prefix", f"{ROOT}=src",
    ])
    env.pop("RUSTFLAGS", None)
    with tempfile.TemporaryDirectory(prefix="tentapilot-") as temp:
        work = Path(temp).resolve()
        stage, shell = work / "stage", work / "shell"
        archive = (cache or work) / ARCHIVE
        if not cache:
            url = f"https://www.python.org/ftp/python/{VERSION}/{ARCHIVE}"
            with urllib.request.urlopen(url, timeout=60) as response:
                archive.write_bytes(response.read())
            for cargo in (DESKTOP, SHELL):
                subprocess.run(["cargo", "fetch", "--manifest-path", cargo, "--locked", "--target", TARGET],
                               env=env, cwd=ROOT, check=True)
        runtime(stage, archive, cache, env)
        env["CARGO_TARGET_DIR"] = str(ROOT / "build/cargo")
        subprocess.run(["cargo", "build", "--manifest-path", DESKTOP, "-p", "freefall-desktop",
                        "--locked", "--offline", "--release"], env=env, cwd=ROOT, check=True)
        command = [sys.executable, "-I", "-B", str(HERE / "build_bar.py"), str(shell), "--community"]
        if cache:
            command.extend(["--wheels", str(cache)])
        subprocess.run(command, env=env, cwd=ROOT, check=True)
        build(stage, shell, Path(env["CARGO_TARGET_DIR"]) / "release", output)
    print(f"Built and self-tested {output / 'TentaPilot.exe'}")


if __name__ == "__main__":
    main()
