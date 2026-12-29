"""Run credential-free planner tests with the staged, isolated Windows interpreter."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    if len(sys.argv) == 1:
        sys.argv += ["test_boundary", "test_windows_live", "test_desktop_live"]
    unittest.main(module=None)
