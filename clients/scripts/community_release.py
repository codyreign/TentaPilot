"""Make an independent Windows build from the credential-free readiness runtime.

Only public runtime modules are copied. Never point a community build at the
project installation. The DLL must be compiled without a project vault target.
"""
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parent))
from windows_package import MODULES, PACKAGES, ROOT, copy, copy_shell, sha, manifest


def build(stage, binaries, native, app):
    if app.exists():
        raise ValueError("Use a clean output directory")
    if b"Freefall/OpenAI-Realtime/v1/" in (native/"freefall_desktop.dll").read_bytes():
        raise ValueError("A project-bound audio DLL cannot be distributed")
    app.mkdir(parents=True)
    python=Path("brain/python")
    site=python/"Lib/site-packages"
    for line in (stage/"SHA256SUMS.txt").read_text().splitlines():
        digest, name=line.split("  ",1)
        rel=Path(name)
        if not rel.is_relative_to(python):
            continue
        if rel.is_relative_to(site):
            part=rel.relative_to(site).parts[0]
            if part.split("-")[0] not in PACKAGES and not part.startswith("_cffi_backend."):
                continue
        source=(stage/rel).resolve()
        target=(app/rel).resolve()
        if not source.is_relative_to(stage) or not target.is_relative_to(app) or sha(source)!=digest:
            raise ValueError("Unexpected or changed runtime input")
        target.parent.mkdir(parents=True,exist_ok=True)
        copy(source,target)
    (app/python/"python313._pth").write_text("python313.zip\n.\nLib\\site-packages\n",encoding="ascii")
    pkg=app/site/"freefall"
    for m in (*MODULES,"redact","config","live/desktop","live/decisions","live/script_engine","live/public_web","live/selected_window","live/community","live/trace_speech","live/workflow","live/workspace","live/documents","live/planner","live/recall","live/learning","live/research","live/context_shadow"):
        (pkg/m).parent.mkdir(exist_ok=True,parents=True)
        copy(ROOT/"src/freefall"/(m+".py"),pkg/(m+".py"))
    desktop=app/"brain/desktop"
    desktop.mkdir()
    copy(binaries/"VoiceIO.exe",desktop/"VoiceIO.exe")
    copy(native/"freefall_desktop.dll",desktop/"freefall_desktop.dll")
    (pkg/"live/windows_identity.py").write_text(
        f"COMMUNITY=True\nSPEECH={sha(desktop/'VoiceIO.exe')!r}\nAUDIO_DLL={sha(desktop/'freefall_desktop.dll')!r}\n",
        encoding="ascii")
    copy(ROOT/"LICENSE",app/"LICENSE.txt")
    copy(ROOT/"clients/desktop/CREDITS.txt",app/"CREDITS.txt")
    copy_shell(app,binaries)
    manifest(app)


if __name__=="__main__":
    build(*(Path(v).resolve() for v in sys.argv[1:]))
