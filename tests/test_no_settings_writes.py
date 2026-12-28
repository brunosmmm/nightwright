"""SPEC-0424 AC6: no code path writes `~/.claude/settings.json` except `agent_permissions.py`
(`nw skills install`, SPEC-0320). Scans the src tree, so it is a tree guard (SPEC-0421)."""
import ast
import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.fast, pytest.mark.tree_guard]

ROOT = Path(__file__).resolve().parents[1]


def _reads_settings_only(source: str, reader: str) -> bool:
    """Every settings file name in `source` is inside the function `reader`, which calls no
    writer."""
    tree = ast.parse(source)
    inside = [n for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == reader
              for n in ast.walk(f)]
    named = [n for n in ast.walk(tree) if isinstance(n, ast.Constant)
             and n.value in ("settings.json", "settings.local.json")]
    calls = [ast.unparse(n.func) for n in inside if isinstance(n, ast.Call)]
    writes = [c for c in calls if c == "os.replace"
              or c.split(".")[-1] in ("open", "write_text", "write_bytes", "fdopen", "_write")]
    return bool(named) and all(n in inside for n in named) and not writes


def test_only_agent_permissions_writes_claude_settings():             # SPEC-0424 AC6
    """Only `agent_permissions.py` builds a `settings.json` path and writes files; the others
    that build one (doctor's retention check) only read it; help texts merely name it.
    `skill_note.py` (SPEC-0839) also writes files, its skill records: it is let through only
    while the settings files are named in `_enabled` alone and `_enabled` calls no writer."""
    src = ROOT / "src" / "nightwright"
    builders = {}
    for f in src.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        if re.search(r'/\s*"settings\.json"', text):
            builders[f.relative_to(src).as_posix()] = bool(
                re.search(r"open\(|write_text|write_bytes|fdopen|os\.replace", text))
    assert "agent_permissions.py" in builders
    writers = {name for name, writes in builders.items() if writes}
    if _reads_settings_only((src / "skill_note.py").read_text(encoding="utf-8"), "_enabled"):
        writers.discard("skill_note.py")
    assert writers <= {"agent_permissions.py"}, writers
    assert builders.get("doctor.py") is not True


_READER = """
def _enabled():
    return _json(Path("settings.json")), _json(Path("settings.local.json"))
"""


@pytest.mark.parametrize("source,allowed", [
    (_READER, True),
    (_READER + 'def other():\n    Path("settings.json").write_text("")\n', False),
    (_READER + 'LOCAL = "settings.local.json"\n', False),
    (_READER + '    Path("x").write_text("")\n', False),
    (_READER + '    Path("x").write_bytes(b"")\n', False),
    (_READER + '    open("x", "w")\n', False),
    (_READER + '    os.fdopen(3, "w")\n', False),
    (_READER + '    os.replace("a", "b")\n', False),
    (_READER + '    _write(Path("x"), {})\n', False),
    (_READER.replace("_enabled", "renamed"), False),
    ("def _enabled():\n    pass\n", False)])
def test_the_read_only_exception_is_narrow(source, allowed):
    assert _reads_settings_only(source, "_enabled") is allowed
