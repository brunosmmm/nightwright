"""SPEC-0984: a run with `-m integration` skips test files that never name the mark."""
import inspect
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import collect_filter

pytestmark = pytest.mark.fast

TESTS = Path(__file__).resolve().parent
PLAIN = "def test_a():\n    pass\n\n\ndef test_b():\n    pass\n"
MODULE_MARK = "import pytest\n\npytestmark = pytest.mark.integration\n\n\ndef test_a():\n    pass\n"
FUNCTION_MARK = ("import pytest\n\n\n@pytest.mark.integration\ndef test_a():\n    pass\n\n\n"
                 "def test_b():\n    pass\n")


def _file(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.parametrize("markexpr", ["integration", "  integration  "])
def test_a_test_file_without_the_word_is_skipped(tmp_path, markexpr):
    for name in ("test_plain.py", "sub/test_plain.py", "test_empty.py"):
        path = _file(tmp_path, name, "" if name == "test_empty.py" else PLAIN)
        assert collect_filter.ignores(path, markexpr, tmp_path) is True


@pytest.mark.parametrize("name,text", [("test_module.py", MODULE_MARK),
                                       ("test_function.py", FUNCTION_MARK),
                                       ("helper.py", PLAIN), ("conftest.py", PLAIN),
                                       ("plain_test.py", PLAIN), ("test_data.txt", PLAIN)])
def test_marked_files_and_non_test_files_are_kept(tmp_path, name, text):
    assert collect_filter.ignores(_file(tmp_path, name, text), "integration", tmp_path) is None


def test_directories_and_files_outside_the_tests_are_kept(tmp_path):
    root = tmp_path / "tests"
    (root / "test_dir.py").mkdir(parents=True)
    assert collect_filter.ignores(root / "test_dir.py", "integration", root) is None
    outside = _file(tmp_path, "other/test_plain.py", PLAIN)
    assert collect_filter.ignores(outside, "integration", root) is None
    assert collect_filter.ignores(outside, "integration") is None       # the default root


@pytest.mark.parametrize("markexpr", ["", "remote", "integration or tree_guard",
                                      "integration and integration",
                                      "not (integration or tui or remote or perf)"])
def test_other_mark_expressions_skip_nothing(tmp_path, markexpr):
    path = _file(tmp_path, "test_plain.py", PLAIN)
    assert collect_filter.ignores(path, markexpr, tmp_path) is None


def _conftest_hook(config):
    """The `pytest_ignore_collect` this run has registered from `tests/conftest.py`."""
    [hook] = [i.function for i in config.hook.pytest_ignore_collect.get_hookimpls()
              if Path(i.function.__code__.co_filename) == TESTS / "conftest.py"]
    return hook


def test_the_conftest_hook_gives_the_helpers_answer(request, monkeypatch):
    monkeypatch.setattr(collect_filter, "ignores", lambda path, expr: ("answer", path, expr))
    config = SimpleNamespace(option=SimpleNamespace(markexpr="integration"))
    hook = _conftest_hook(request.config)
    assert hook(collection_path=TESTS / "x.py", config=config) == (
        "answer", TESTS / "x.py", "integration")


def test_a_run_collects_fewer_files_and_lists_the_same_tests(request, tmp_path):
    """A small project with the real helper and the real hook, run by a real pytest."""
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copy(collect_filter.__file__, tests / "collect_filter.py")
    _file(tests, "conftest.py", inspect.getsource(_conftest_hook(request.config)))
    _file(tmp_path, "pytest.ini", "[pytest]\nmarkers =\n    integration: slow\n")
    _file(tests, "test_module.py", MODULE_MARK)
    _file(tests, "test_function.py", FUNCTION_MARK)
    _file(tests, "test_plain.py", PLAIN)
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}

    def collect(markexpr):
        r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p",
                            "no:cacheprovider", "-m", markexpr], cwd=tmp_path, env=env,
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        lines = r.stdout.splitlines()
        return [ln for ln in lines if "::" in ln], lines[-1]

    on, on_total = collect("integration")
    off, off_total = collect("integration and integration")
    assert on == off == ["tests/test_function.py::test_a", "tests/test_module.py::test_a"]
    assert on_total.startswith("2/3 tests collected")
    assert off_total.startswith("2/5 tests collected")
