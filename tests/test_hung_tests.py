"""SPEC-0758: with this project's pytest settings a test that hangs fails by name."""
import subprocess
import sys
from pathlib import Path

import pytest

import waits

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent


def test_a_hung_test_ends_its_worker_and_is_reported_as_failed(tmp_path):
    (tmp_path / "test_probe.py").write_text(
        "import threading\n\n\ndef test_fine():\n    pass\n\n\n"
        "def test_hangs():\n    threading.Event().wait()\n")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", "1", "-x", "-p", "no:cacheprovider",
         "-c", str(ROOT / "pyproject.toml"), "--rootdir", str(tmp_path),
         "-o", "faulthandler_timeout=1", str(tmp_path / "test_probe.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=max(60, waits.WAIT_S))
    assert done.returncode == 1, done.stdout + done.stderr
    assert "crashed while running 'test_probe.py::test_hangs'" in done.stdout
    assert "in test_hangs" in done.stderr + done.stdout          # the stack says where
