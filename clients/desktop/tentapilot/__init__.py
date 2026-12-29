"""TentaPilot desktop. UI, worker protocol and platform adapters are independent."""

from pathlib import Path
import os
import sys

VERSION = "0.9.0.0"
HOME = Path(sys.executable).resolve().parent
BRAIN = HOME / "brain"
STATE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TentaPilot"


def windows_paths(root):
    # The private Windows interpreter disables site and .pth execution.
    base = root / "python/Lib/site-packages"
    dlls = base / "pywin32_system32"
    if dlls.is_dir():
        global _dlls
        _dlls = os.add_dll_directory(str(dlls))
        sys.path.extend(str(base / name) for name in ("win32", "win32/lib", "pywin32_system32", "Pythonwin"))
