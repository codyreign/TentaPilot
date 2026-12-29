"""Package the Windows link, unpacked preview and optional store submission."""
import base64
import hashlib
import json
from pathlib import Path
import re
import struct
import zipfile

UI = Path(__file__).resolve().parents[1] / "desktop"
NATIVE = "com.tentapilot.chrome"
HOST = "TentaPilot.ChromeHost.exe"
SIZES = (16, 24, 32, 48, 64, 128)
STATIC = ("manifest.json", "worker.js", "router.js", "popup.js", "popup.css", "popup.html",
          "controls.js", "editor.js", "shared.js", *(f"octopus{size}.png" for size in SIZES))


def stage_companion(root: Path, deps: Path, submission: Path | None = None):
    source = UI.parents[1] / "extension"
    for name in STATIC:
        path = source / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError("Missing or linked Chrome extension file")
    manifest = json.loads((source / "manifest.json").read_bytes())
    digest = hashlib.sha256(base64.b64decode(manifest["key"], validate=True)).hexdigest()
    extension_id = digest[:32].translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    origin = f"chrome-extension://{extension_id}/"
    channel = (UI / "tentapilot/chrome.py").read_text(encoding="utf-8")
    if not all(f'"{s}"' in channel for s in (origin, NATIVE, HOST)):
        raise ValueError("Chrome native host and extension identity differ")
    marker = (deps / "chrome-distribution.txt").read_bytes()
    if not re.fullmatch(rb"TentaPilotChrome/(preview|[a-p]{32})", marker) or any(
            marker not in (deps / name).read_bytes() for name in (HOST, "TentaPilot.exe")):
        raise ValueError("Desktop and native host release channels must match")
    preview = marker.endswith(b"/preview")
    if not preview:
        origin = "chrome-extension://" + marker.split(b"/")[1].decode("ascii") + "/"
    if (manifest["manifest_version"] != 3 or
            set(manifest["permissions"]) != {"alarms", "scripting", "storage", "nativeMessaging"} or
            set(manifest["host_permissions"]) != {"https://*/*", "http://*/*"} or
            manifest["name"] != "TentaPilot" or manifest["action"]["default_title"] != "TentaPilot" or
            manifest["icons"] != {str(size): f"octopus{size}.png" for size in SIZES} or
            manifest["action"]["default_icon"] != manifest["icons"] or
            manifest["incognito"] != "not_allowed" or
            set(manifest) & {"optional_host_permissions", "content_scripts", "externally_connectable"}):
        raise ValueError("Unexpected permissions in companion manifest")
    native = dict(name=NATIVE, description="TentaPilot for Chrome", path=HOST,
                  type="stdio", allowed_origins=[origin])
    files = {HOST: (deps / HOST).read_bytes(),
             NATIVE + ".json": (json.dumps(native, indent=2) + "\n").encode()}
    for name in STATIC:
        files["extension/" + name] = (source / name).read_bytes()
    # Chrome loads this folder directly from a clone. Package the same bytes.
    icon = (deps / "TentaPilot.ico").read_bytes()
    checked = set()
    for n in range(struct.unpack_from("<H", icon, 4)[0]):
        size, height, _, _, _, _, length, offset = struct.unpack_from("<BBBBHHII", icon, 6 + n * 16)
        if size == height and str(size) in manifest["icons"]:
            png = icon[offset:offset + length]
            if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) != length:
                raise ValueError("Invalid icon resource")
            # GDI rasterization can differ across Windows versions.
            repo_png = files[f"extension/octopus{size}.png"]
            if not repo_png.startswith(b"\x89PNG\r\n\x1a\n") or struct.unpack_from(">II", repo_png, 16) != (size, size):
                raise ValueError("Invalid Chrome icon resource")
            checked.add(size)
    if checked != set(SIZES):
        raise ValueError("Missing Windows icon resource")
    if submission is not None:
        # The Web Store assigns its own extension identity. Never include
        # the preview key, native binaries, profiles or a host manifest.
        package = {n.split("/", 1)[1]: b for n, b in files.items() if n.startswith("extension/")}
        del manifest["key"]
        package["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
        with zipfile.ZipFile(submission, "x", zipfile.ZIP_DEFLATED) as bundle:
            for name, data in sorted(package.items()):
                bundle.writestr(name, data)
        with zipfile.ZipFile(submission) as bundle:
            if set(bundle.namelist()) != set(package) or any(bundle.read(n) != b for n,b in package.items()):
                raise ValueError("Extension archive verification failed")
    if not preview:
        if (root / "extension").exists():
            raise ValueError("Stage a store release in a clean directory")
        files = {n: b for n,b in files.items() if not n.startswith("extension/")}
    if root.resolve() != root or (deps / HOST).resolve() != deps / HOST:
        raise ValueError("Unexpected helper location")
    for name, data in files.items():
        target = root / name
        if target.resolve() != target or not target.is_relative_to(root):
            raise ValueError("Unexpected companion file path")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file() or target.read_bytes() != data:
            target.write_bytes(data)
        if target.read_bytes() != data:
            raise ValueError("Companion verification failed")


if __name__ == "__main__":
    import sys
    stage_companion(*(Path(x).resolve() for x in sys.argv[1:]))
