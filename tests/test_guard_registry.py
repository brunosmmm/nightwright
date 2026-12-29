"""SPEC-0421: the `tree_guard` registry. A test module that scans the tests or src tree is marked
`pytestmark = pytest.mark.tree_guard`, so `tools/affected_tests.py --guards` always runs it at the
loop gate (the close runs whole tiers, SPEC-0714); this test keeps the marks and the detector in agreement."""
import ast
import importlib.util
import tomllib
from pathlib import Path

import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.tree_guard]

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("affected_tests_registry", ROOT / "tools" / "affected_tests.py")
AT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(AT)

# module -> why it scans a tree root without being a guard (none today)
GUARD_EXEMPT: dict[str, str] = {}
GUARDED_ROOTS = {"tests", "src/nightwright", "src"}


def _scan(repo):
    """(detected tree scanners, marked guards) of the test modules under `repo`."""
    ix = AT.Index(repo)
    scanners = {ix.mods[m] for m, i in ix.info.items()
                if AT._is_test_module(ix.mods[m]) and i.tree_roots & GUARDED_ROOTS}
    return scanners, set(AT._guards(ix))


def test_every_tree_scanner_is_marked_or_exempt():
    scanners, marked = _scan(ROOT)
    missing = sorted(scanners - marked - set(GUARD_EXEMPT))
    assert not missing, f"scan the tests/src tree but lack `pytestmark = pytest.mark.tree_guard`: {missing}"


def test_every_marked_module_is_a_detected_scanner():
    scanners, marked = _scan(ROOT)
    assert not sorted(marked - scanners), "stale tree_guard marks (no scan detected)"


def test_no_module_is_both_marked_and_exempt():
    _, marked = _scan(ROOT)
    assert not sorted(marked & set(GUARD_EXEMPT))
    assert all(reason.strip() for reason in GUARD_EXEMPT.values())


def test_the_named_guards_are_registered():
    _, marked = _scan(ROOT)
    assert {"tests/test_test_waits.py", "tests/test_no_textual_skips.py",
            "tests/test_rich_output_guard.py", "tests/test_guard_registry.py"} <= marked


def test_pytest_gates_pass_guards():
    gates = {g["name"]: g for g in yaml.safe_load((ROOT / ".nw" / "project.yaml").read_text())["gates"]}
    assert "--guards" in gates["pytest-affected"]["cmd"]
    # SPEC-0714: the close selects no tests: it runs whole tiers, and every guard is in one of them
    assert not any("affected_tests" in g["cmd"] for g in gates.values() if g.get("when") == "close")
    first = {p.name: next((ln for ln in p.read_text().splitlines()
                           if ln.startswith("pytestmark =")), "")
             for p in (ROOT / "tests").glob("test_*.py")}
    marks = [(name, line) for name, line in first.items() if "mark.tree_guard" in line]
    assert len(marks) > 5
    for name, line in marks:
        assert any(f"mark.{t}," in line for t in ("fast", "tui", "integration")), name


def test_marker_is_registered_in_pyproject():
    markers = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]["markers"]
    assert any(m.startswith("tree_guard:") for m in markers)


def _copy_tests(tmp_path):
    dest = tmp_path / "repo"
    (dest / "tests").mkdir(parents=True)
    for p in (ROOT / "tests").glob("test_test_waits.py"):
        (dest / "tests" / p.name).write_text(p.read_text())
    return dest


def test_removing_the_mark_is_reported(tmp_path):
    dest = _copy_tests(tmp_path)
    scanners, marked = _scan(dest)
    assert scanners == marked == {"tests/test_test_waits.py"}
    f = dest / "tests" / "test_test_waits.py"
    f.write_text(
        f.read_text().replace(
            "pytestmark = [pytest.mark.fast, pytest.mark.tree_guard]",
            "pytestmark = pytest.mark.fast",
        )
    )
    scanners, marked = _scan(dest)
    assert scanners - marked == {"tests/test_test_waits.py"}     # test (a) would fail


def test_a_new_unmarked_globbing_module_is_reported(tmp_path):
    dest = _copy_tests(tmp_path)
    (dest / "tests" / "test_new_guard.py").write_text(
        "from pathlib import Path\n\nFILES = sorted((Path(__file__).parent).glob('test_*.py'))\n")
    scanners, marked = _scan(dest)
    assert scanners - marked == {"tests/test_new_guard.py"}


def test_loop_gate_runs_on_a_tool_that_predates_the_flag(tmp_path):
    import subprocess
    gates = {g["name"]: g for g in yaml.safe_load((ROOT / ".nw" / "project.yaml").read_text())["gates"]}
    cmd = gates["pytest-affected"]["cmd"].replace("uv run pytest -q -x -n 2;", "echo RAN;", 1)
    (tmp_path / "tools").mkdir()
    # an old tool: no --guards in its help, and it rejects the flag
    (tmp_path / "tools" / "affected_tests.py").write_text(
        "import sys\nif '--help' in sys.argv:\n    print('usage: affected_tests [--include P]')\n"
        "    sys.exit(0)\nif '--guards' in sys.argv:\n    sys.exit(2)\nprint('OLD OK', *sys.argv[1:])\n")
    r = subprocess.run(["sh", "-c", cmd], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("OLD OK"), r.stderr
    # the real tool gets the flag
    (tmp_path / "tools" / "affected_tests.py").write_text(
        "import sys\nprint('--guards' if '--guards' in sys.argv[1:] else 'NO', *sys.argv[1:2])\n"
        "sys.exit(0) if '--help' not in sys.argv else print('--guards')\n")
    r = subprocess.run(["sh", "-c", cmd], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and "--guards" in r.stdout, r.stdout + r.stderr


# ---- SPEC-0984: what lets `-m integration` skip a file that never names the mark ---------------

def _mark_leaks(tests):
    """The ways an integration test could reach a test file without the word `integration`, which
    `tests/collect_filter.py` skips: a helper that applies the mark, or an import of marks or tests
    from another test module."""
    out = []
    for p in sorted(tests.rglob("*.py")):
        source = p.read_bytes()
        helper = not p.name.startswith("test_")
        if not helper and b"integration" in source:
            continue
        for n in ast.walk(ast.parse(source)):
            where = f"{p.relative_to(tests).as_posix()}:{getattr(n, 'lineno', 0)}"
            if helper and isinstance(n, ast.Attribute):
                owner = getattr(n.value, "attr", getattr(n.value, "id", ""))
                if n.attr == "add_marker" or (n.attr, owner) == ("integration", "mark"):
                    out.append(f"{where}: a helper applies the integration mark")
            elif (not helper and isinstance(n, ast.ImportFrom)
                  and (n.module or "").split(".")[-1].startswith("test_")):
                for name in (x for a in n.names for x in (a.name, a.asname) if x):
                    if name in ("*", "pytestmark") or name.startswith(("test_", "Test")):
                        out.append(f"{where}: imports {name} from a test module")
    return out


def test_no_integration_test_can_hide_from_the_collection_filter():
    assert _mark_leaks(ROOT / "tests") == []


@pytest.mark.parametrize("name,source", [
    ("helper.py", "import pytest\nmarked = pytest.mark.integration\n"),
    ("helper.py", "from pytest import mark\nmarked = mark.integration\n"),
    ("conftest.py", "def pytest_collection_modifyitems(items):\n"
                    "    items[0].add_marker('integration')\n"),
    ("sub/helper.py", "import pytest\npytestmark = pytest.mark.integration\n"),
    ("test_star.py", "from test_other import *\n"),
    ("test_marks.py", "from test_other import pytestmark\n"),
    ("test_func.py", "from test_other import test_a\n"),
    ("test_class.py", "from test_other import TestA\n"),
    ("test_alias.py", "from test_other import helper as test_b\n"),
    ("test_dotted.py", "def f():\n    from tests.test_other import test_a\n"),
])
def test_each_way_around_the_collection_filter_is_reported(tmp_path, name, source):
    (tmp_path / "sub").mkdir()
    (tmp_path / name).write_text(source)
    found = _mark_leaks(tmp_path)
    assert len(found) == 1 and found[0].startswith(f"{name}:"), found


@pytest.mark.parametrize("name,source", [
    ("helper.py", "import pytest\nmarked = pytest.mark.remote\n"),
    ("test_names.py", "from test_other import make_repo, _git\n"),
    ("test_module.py", "import test_other\n"),
    ("test_lib.py", "from helper import test_a\n"),
    ("test_named.py", "# integration\nfrom test_other import test_a\n"),
])
def test_what_cannot_get_around_the_collection_filter_passes(tmp_path, name, source):
    (tmp_path / name).write_text(source)
    assert _mark_leaks(tmp_path) == []
