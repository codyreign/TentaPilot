"""Build the Windows shell and stage the runtime for the isolated CPython 3.13 worker."""

import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "clients/desktop"
SHELL = UI / "shell"
MODULES = {
    "win32api",
    "win32cred",
    "win32crypt",
    "win32event",
    "win32file",
    "win32gui",
    "win32pipe",
    "win32process",
    "win32security",
}
QT = {
    "Qt6Core.dll",
    "Qt6Gui.dll",
    "Qt6Widgets.dll",
    "QtCore.pyd",
    "QtGui.pyd",
    "QtWidgets.pyd",
    "pyside6.abi3.dll",
    "plugins/platforms/qwindows.dll",
    "plugins/platforms/qoffscreen.dll",
    "plugins/styles/qmodernwindowsstyle.dll",
}


def wanted(path):
    package, *tail = path.parts
    name = "/".join(tail)
    if not tail or "__pycache__" in path.parts:
        return False
    if package.endswith(".dist-info"):
        return tail[0] in ("licenses", "METADATA", "WHEEL")
    if package == "comtypes":
        return tail[0] not in ("test", "tests") and path.suffix == ".py"
    if package == "win32":
        return name == "lib/pywintypes.py" or (path.stem in MODULES and path.suffix == ".pyd")
    if package == "pywin32_system32":
        return name == "pywintypes313.dll"
    if package == "shiboken6":
        return len(tail) == 1 and path.suffix in (".py", ".dll", ".pyd")
    if package == "PySide6":
        return (
            name in QT
            or (
                len(tail) == 1 and (path.suffix == ".py" or name.startswith(("msvcp", "vcruntime", "concrt")))
            )
            or name in ("support/__init__.py", "support/deprecated.py")
        )
    return False


def copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def python_package(dest, wheels):
    runtime = dest / "runtime"
    if runtime.exists():
        raise ValueError("Use a new build directory")
    with tempfile.TemporaryDirectory() as temp:
        pip = [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--only-binary=:all:",
            "--no-deps",
            "--no-compile",
            "--require-hashes",
            "--platform",
            "win_amd64",
            "--python-version",
            "3.13",
            "--target",
            temp,
            "-r",
            str(UI / "requirements-windows.txt"),
        ]
        if wheels:
            pip.extend(["--no-index", "--find-links", str(wheels.resolve())])
        subprocess.run(pip, check=True)
        for file in Path(temp).rglob("*"):
            rel = file.relative_to(temp)
            if file.is_file() and wanted(rel):
                copy(file, runtime / rel)
    for file in (UI / "tentapilot").iterdir():
        if file.suffix in (".py", ".json"):
            copy(file, runtime / "tentapilot" / file.name)
    copy(ROOT / "extension/octopus128.png", runtime / "tentapilot/octopus128.png")
    # Pre-create the package so loading a type library never adds files to
    # the manifest. The adapters keep generated wrappers in memory.
    gen = runtime / "comtypes/gen"
    gen.mkdir(exist_ok=True)
    (gen / "__init__.py").write_bytes(b"# In-memory COM wrapper namespace.\n")


def icon():
    data = bytearray()
    sizes = (16, 24, 32, 48, 64, 128)
    head = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    for size in sizes:
        png = (ROOT / f"extension/octopus{size}.png").read_bytes()
        if not png.startswith(b"\x89PNG\r\n\x1a\n") or struct.unpack_from(">II", png, 16) != (size, size):
            raise ValueError("Invalid launcher artwork")
        head.extend(
            struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(png), 6 + 16 * len(sizes) + len(data))
        )
        data.extend(png)
    return head + data


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--webview", type=Path, help="Directory with the WebView2 SDK license")
    p.add_argument("--community", action="store_true")
    p.add_argument("--profile", default="")
    p.add_argument("--store-id", default="")
    p.add_argument("--wheels", type=Path)
    args = p.parse_args()
    if args.profile and not re.fullmatch("[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", args.profile):
        p.error("Invalid public profile")
    channel = (UI / "chrome-distribution.txt").read_text(encoding="ascii").strip()
    if args.store_id:
        if not re.fullmatch("[a-p]{32}", args.store_id):
            p.error("Invalid Web Store ID")
        channel = "TentaPilotChrome/" + args.store_id
    if not re.fullmatch("TentaPilotChrome/(preview|[a-p]{32})", channel):
        p.error("Invalid Chrome distribution")
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    if not args.community:
        if not args.webview:
            p.error("Project builds require the WebView2 SDK license")
        copy(args.webview / "LICENSE.txt", dest / "LICENSE.txt")
    ico = dest / "TentaPilot.ico"
    ico.write_bytes(icon())
    (dest / "chrome-distribution.txt").write_bytes(channel.encode("ascii"))
    env = dict(
        os.environ,
        TENTA_ICON=str(ico),
        TENTA_CHANNEL=channel,
        TENTA_PROFILE=args.profile,
        TENTA_EDITION="community" if args.community else "project",
    )
    target = Path(env.get("CARGO_TARGET_DIR", dest / "target")).resolve()
    programs = ["TentaPilot", "ChromeHost", "VoiceIO"]
    if not args.community:
        programs.append("GrantView")
    common = [
        "--manifest-path",
        str(SHELL / "Cargo.toml"),
        "--release",
        "--locked",
        "--offline",
        "--target-dir",
        str(target),
    ]
    subprocess.run(
        ["cargo", "build", *common, *(arg for name in programs for arg in ("--bin", name))],
        env=env,
        check=True,
    )
    if not args.community:
        subprocess.run(["cargo", "test", *common, "--bin", "GrantView"], env=env, check=True)
    for exe in programs:
        name = "TentaPilot.ChromeHost" if exe == "ChromeHost" else exe
        copy(target / "release" / (exe + ".exe"), dest / (name + ".exe"))
    python_package(dest, args.wheels)


if __name__ == "__main__":
    main()
