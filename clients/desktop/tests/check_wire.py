"""Recreate just the Python transport and extension in a scratch package."""

from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tempfile
import shutil


def check(app):
    tests = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / ".synthetic-wire").touch()
        for src in app.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(app)
            name = rel.as_posix()
            if name != "TentaPilot.exe" and not name.startswith(("brain/companion/", "brain/python/")):
                continue
            if "site-packages" in rel.parts and rel.parts[4] not in (
                "tentapilot",
                "win32",
                "pywin32_system32",
            ):
                continue
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        shutil.copyfile(
            tests / "wire_client.py", root / "brain/python/Lib/site-packages/tentapilot/diagnostics.py"
        )

        def digest(path):
            return hashlib.sha256((root / path).read_bytes()).hexdigest()

        env = dict(
            os.environ,
            TENTAPILOT_WIRE_FIXTURE=str(root),
            TENTAPILOT_WIRE_CLIENT=digest("TentaPilot.exe"),
            TENTAPILOT_WIRE_HOST=digest("brain/companion/TentaPilot.ChromeHost.exe"),
        )
        subprocess.run(
            ["node", "--test", str(tests / "ChromeWire.test.cjs")], env=env, check=True, timeout=28
        )


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
