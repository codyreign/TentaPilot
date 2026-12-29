"""File integrity, runtime layout and licensing shared by both Windows packages."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MODULES = ("__init__", "types", "providers/base", "live/base", "live/openai",
           "live/guarded_transport", "live/credit_fixture", "live/credit_budget",
           "live/gui_budget_status", "live/pilot_readiness", "live/windows_guard", "live/windows_host", "live/windows_billing")
PACKAGES = {"PIL", "pillow", "certifi", "websockets", "cryptography", "cffi", "pycparser"}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def copy(src,dst):
    if not dst.is_file() or sha(src)!=sha(dst):
        shutil.copyfile(src,dst)
    if sha(src)!=sha(dst):
        raise ValueError("Copy did not match")

def copy_browser(app,deps):
    """Every Windows distribution includes the TentaPilot Chrome extension."""
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from chrome_companion import stage_companion
    if (app/"brain/browser").exists():
        raise ValueError("Use a clean release directory or migrate the prior runtime first")
    stage_companion(app/"brain/companion",deps)

def copy_shell(app,deps):
    runtime=deps/"runtime"
    site=app/"brain/python/Lib/site-packages"
    notices=app/"notices"
    notices.mkdir(exist_ok=True)
    for name in ("GPL-3.0.txt","LGPL-3.0.txt"):
        copy(ROOT/"clients/desktop/notices"/name,notices/name)
    if not (runtime/"tentapilot/__main__.py").is_file():
        raise ValueError("Build the Python desktop package first")
    for source in runtime.rglob("*"):
        if not source.is_file():
            continue
        dest=site/source.relative_to(runtime)
        if source.resolve()!=source or dest.resolve()!=dest or not dest.is_relative_to(app):
            raise ValueError("Unexpected desktop package path")
        dest.parent.mkdir(exist_ok=True,parents=True)
        copy(source,dest)
    copy_browser(app,deps)
    copy(deps/"TentaPilot.exe",app/"TentaPilot.exe")
    result=subprocess.run([str(app/"TentaPilot.exe"),"--self-test"],cwd=app,check=True,
                          capture_output=True,timeout=20)
    if json.loads(result.stdout).get("selfTest") is not True:
        raise ValueError("Windows shell self-test failed")

def manifest(app):
    files=[f for f in sorted(app.rglob("*")) if f.is_file() and f.suffix not in (".bin",".sqlite")
           and f.name not in ("SHA256SUMS.txt","last-stage.txt","last-stage.part") and not f.name.startswith("reservations.sqlite")]
    (app/"SHA256SUMS.txt").write_text("".join(f"{sha(f)}  {f.relative_to(app).as_posix()}\n" for f in files),encoding="utf-8")
    print("Desktop files verified:",len(files))
