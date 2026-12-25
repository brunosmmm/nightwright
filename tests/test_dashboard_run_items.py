"""SPEC-0657: runs tests/js/runitems.test.js (the opened item's models and DOM) under node."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
# named so an edit of the script selects this module (tools/affected_tests.py)
SOURCE = ROOT / "src" / "nightwright" / "agentic" / "dashboard" / "static" / "runitems.js"


def test_runitems_under_node():
    assert SOURCE.is_file()
    node = shutil.which("node")
    assert node, "node is required to run tests/js/runitems.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "runitems.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"node --test runitems.test.js failed:\n{r.stdout}\n{r.stderr}"
