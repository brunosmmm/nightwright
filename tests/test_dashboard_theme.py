"""SPEC-0646: the gate's entry to the theme picker's node test (pytest does not run `.js` files).
Runs `node --test tests/js/theme.test.js` on the shipped `static/theme.js`. Naming the script
here makes `tools/affected_tests.py` select this test for an edit of it."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from waits import WAIT_S

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/nightwright/agentic/dashboard/static/theme.js"


def test_theme_script_under_node():
    node = shutil.which("node")
    assert node, "node is required to run tests/js/theme.test.js (the theme picker's tests)"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "theme.test.js")], cwd=ROOT,
                       env={"NW_THEME_JS": str(SOURCE), "PATH": str(Path(node).parent)},
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test theme.test.js failed:\n{r.stdout}\n{r.stderr}"
    assert re.search(r"pass\s+[1-9]", r.stdout) and re.search(r"skipped\s+0\b", r.stdout), r.stdout
