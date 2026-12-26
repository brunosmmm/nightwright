"""SPEC-0465: pytest gate for `tests/js/pi_exec.test.js` (node --test)."""
import shutil
import subprocess
import sys
from pathlib import Path

from waits import WAIT_S
import pytest

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
JS_TEST = ROOT / "tests" / "js" / "pi_exec.test.js"
PI_EXEC = ROOT / "src" / "nightwright" / "agentic" / "pi_exec.mjs"


def test_pi_exec_under_node():
    node = shutil.which("node")
    assert node, "node is required to run tests/js/pi_exec.test.js"
    assert PI_EXEC.is_file()
    r = subprocess.run([node, "--test", str(JS_TEST)], cwd=ROOT, capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test pi_exec.test.js failed:\n{r.stdout}\n{r.stderr}"


@pytest.mark.integration
def test_pi_exec_js_edit_selects_this_module(monkeypatch):
    # A full gate sets NW_AFFECTED_FULL, and the selector then returns tests: [].
    # This assertion is about the file, so it has to see a normal selector.
    for key in ("NW_SENTINEL", "NW_CAMPAIGN", "NW_AFFECTED_FULL", "NW_AFFECTED_STRICT", "NW_BASE",
              "NW_GREEN_BASE"):
        monkeypatch.delenv(key, raising=False)
    r = subprocess.run(
        [sys.executable, "tools/affected_tests.py", "--changed", str(PI_EXEC), "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=WAIT_S,
    )
    assert r.returncode == 0, r.stderr
    import json

    sel = json.loads(r.stdout)
    assert "tests/test_pi_exec_js.py" in sel.get("tests", [])
