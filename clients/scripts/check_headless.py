"""Run against a candidate Windows package. Never open the interactive app."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "clients/desktop/tests"


def verify(root):
    lines = (root / "SHA256SUMS.txt").read_text("utf-8").splitlines()
    known = {}
    for line in lines:
        digest, name = line.split("  ", 1)
        file = root / name
        if (
            file.resolve() != file
            or not file.is_relative_to(root)
            or name in known
            or hashlib.sha256(file.read_bytes()).hexdigest() != digest
        ):
            raise ValueError("Package integrity check failed")
        known[name] = digest
    if {
        "TentaPilot.exe",
        "brain/desktop/VoiceIO.exe",
        "brain/companion/TentaPilot.ChromeHost.exe",
        "brain/python/python.exe",
        "brain/python/Lib/site-packages/tentapilot/ui.py",
    } - known.keys():
        raise ValueError("Incomplete desktop package")
    if any(
        name.lower().endswith((".cs", ".csproj", ".runtimeconfig.json", ".winforms.dll")) for name in known
    ):
        raise ValueError("Unexpected managed component")
    return known


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    root = args.package.resolve()
    if (root / "brain/reservations.sqlite").exists():
        parser.error("Use a separate candidate without a live ledger")
    before = verify(root)

    def call(*args, **kwargs):
        return subprocess.run(args, cwd=ROOT, check=True, timeout=50, **kwargs)

    result = call(root / "TentaPilot.exe", "--self-test", capture_output=True)
    if json.loads(result.stdout) != {"selfTest": True}:
        raise ValueError("Self-test failed")
    python = root / "brain/python/python.exe"
    call(python, "-I", "-B", TESTS / "test_shell.py")
    if "brain/desktop/GrantView.exe" in before:
        call(python, "-I", "-B", ROOT / "clients/tests/verify_grant_view.py")
    call(sys.executable, "-I", "-B", TESTS / "check_wire.py", root)
    if before != verify(root):
        raise ValueError("Manifest changed during verification")
    print("Passed desktop checks and verified", len(before), "package files.")


if __name__ == "__main__":
    main()
