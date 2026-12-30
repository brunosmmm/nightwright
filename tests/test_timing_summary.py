"""SPEC-0988: a run with `-m integration` says at its end where its time went."""
import inspect
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import timing_summary
from nightwright.agentic.gate_results import parse_pytest

pytestmark = pytest.mark.fast

TESTS = Path(__file__).resolve().parent


class Run:
    """A `TimingSummary` fed made-up reports at made-up times."""

    def __init__(self, start=100.0):
        self.now = start
        self.plugin = timing_summary.TimingSummary(clock=lambda: self.now)
        self.plugin.pytest_sessionstart(session=None)

    def report(self, at, nodeid, duration, worker=None):
        self.now = at
        report = SimpleNamespace(nodeid=nodeid, duration=duration)
        if worker:
            report.node = SimpleNamespace(gateway=SimpleNamespace(id=worker))
        self.plugin.pytest_runtest_logreport(report)

    def summary(self, at):
        self.now = at
        lines = []
        self.plugin.pytest_terminal_summary(SimpleNamespace(write_line=lines.append))
        return lines


@pytest.fixture
def libyaml(monkeypatch):
    monkeypatch.setattr(yaml, "__with_libyaml__", True)


def test_a_two_worker_run(libyaml):
    run = Run(start=100.0)
    run.report(103.0, "t.py::a", 1.0, "gw0")        # the first test started at 102
    run.report(104.0, "t.py::b", 0.5, "gw1")
    run.report(105.0, "t.py::a", 2.0, "gw0")        # call
    run.report(106.0, "t.py::a", 0.5, "gw0")        # teardown
    run.report(118.0, "t.py::b", 10.0, "gw1")
    run.report(120.0, "t.py::b", 0.25, "gw1")
    assert run.summary(at=125.0) == [
        "timing: workers=2 wall=25.0s test-phase=18.0s tests=2 summed=14.2s busy=40%",
        "timing: last report per worker spread 14.0s; summed time per worker 3.5s to 10.8s",
        f"timing: libyaml=yes python={platform.python_version()}",
        "timing: slowest tests (setup+call+teardown):",
        "timing:   10.8s t.py::b",
        "timing:   3.5s t.py::a",
    ]


def test_a_serial_run_is_one_worker_with_no_spread(libyaml):
    run = Run(start=10.0)
    run.report(12.0, "t.py::a", 1.0)
    run.report(20.0, "t.py::b", 4.0)
    assert run.summary(at=21.0)[:2] == [
        "timing: workers=1 wall=11.0s test-phase=9.0s tests=2 summed=5.0s busy=56%",
        "timing: last report per worker spread 0.0s; summed time per worker 5.0s to 5.0s",
    ]


def test_only_the_thirty_slowest_tests_are_listed_slowest_first():
    run = Run()
    for i in range(35):
        seconds = float((i * 8) % 35)               # every value of 0..34, out of order
        run.report(200.0 + i, f"t.py::t{seconds:02.0f}", seconds)
    lines = run.summary(at=300.0)
    assert " tests=35 " in lines[0]
    assert lines[4:] == [f"timing:   {s}.0s t.py::t{s:02d}" for s in range(34, 4, -1)]


def test_a_test_phase_of_no_length_gives_busy_zero():
    run = Run()
    run.report(100.0, "t.py::a", 0.0)
    assert run.summary(at=100.0)[0].endswith(" test-phase=0.0s tests=1 summed=0.0s busy=0%")


def test_without_libyaml_the_line_says_no(monkeypatch):
    monkeypatch.setattr(yaml, "__with_libyaml__", False)
    run = Run()
    run.report(101.0, "t.py::a", 1.0)
    assert run.summary(at=102.0)[2].startswith("timing: libyaml=no python=")


def test_nothing_is_written_without_reports():
    assert Run().summary(at=101.0) == []


def _conftest_configure(config):
    """The `pytest_configure` this run has registered from `tests/conftest.py`."""
    [hook] = [i.function for i in config.hook.pytest_configure.get_hookimpls()
              if Path(i.function.__code__.co_filename) == TESTS / "conftest.py"]
    return hook


def _registered(hook, markexpr, **attrs):
    plugins = {}
    manager = SimpleNamespace(has_plugin=lambda name: name == "tui_budget",
                              register=lambda plugin, name: plugins.update({name: plugin}))
    hook(SimpleNamespace(option=SimpleNamespace(markexpr=markexpr), pluginmanager=manager,
                         **attrs))
    return plugins


@pytest.mark.parametrize("markexpr", ["integration", "  integration  "])
def test_the_conftest_registers_it_for_an_integration_run(request, markexpr):
    plugins = _registered(_conftest_configure(request.config), markexpr)
    assert list(plugins) == ["timing_summary"]
    assert isinstance(plugins["timing_summary"], timing_summary.TimingSummary)


@pytest.mark.parametrize("markexpr,attrs", [
    ("", {}), ("remote", {}), ("integration or tree_guard", {}),
    ("not (integration or tui or remote or perf)", {}),
    ("integration", {"workerinput": {}}),
])
def test_the_conftest_registers_nothing_elsewhere(request, markexpr, attrs):
    assert _registered(_conftest_configure(request.config), markexpr, **attrs) == {}


GREEN = """import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("n", range(4))
def test_green(n):
    pass
"""
RED = GREEN + """

def test_red():
    print("boom")
    assert False
"""


def _project(root, source, hook):
    """A small project; with `hook` it registers the helper as `tests/conftest.py` does."""
    root.mkdir()
    (root / "pytest.ini").write_text("[pytest]\nmarkers =\n    integration: slow\n")
    (root / "test_small.py").write_text(source)
    if hook:
        shutil.copy(timing_summary.__file__, root / "timing_summary.py")
        (root / "tui_budget.py").write_text("")     # the real hook's other plugin
        (root / "conftest.py").write_text(inspect.getsource(hook))
    return root


def _pytest(root, *args):
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "2",
                        *args], cwd=root, env=env, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


@pytest.mark.parametrize("source,code", [(GREEN, 0), (RED, 1)], ids=["green", "red"])
def test_a_run_prints_it_once_and_reads_the_same(request, tmp_path, source, code):
    hook = _conftest_configure(request.config)
    with_code, with_out = _pytest(_project(tmp_path / "with", source, hook), "-m", "integration")
    bare_code, bare_out = _pytest(_project(tmp_path / "bare", source, None), "-m", "integration")
    assert with_code == bare_code == code, with_out + bare_out
    assert parse_pytest(with_out) == parse_pytest(bare_out)
    assert parse_pytest(with_out)["failing"] == (["test_small.py::test_red"] if code else [])
    lines = [ln for ln in with_out.splitlines() if ln.startswith("timing: ")]
    tests = 4 + code
    assert [ln for ln in lines if "workers=" in ln] == lines[:1]
    assert lines[0].startswith("timing: workers=2 ") and f" tests={tests} " in lines[0]
    assert lines[1].startswith("timing: last report per worker spread ")
    assert lines[2].startswith("timing: libyaml=")
    assert lines[3] == "timing: slowest tests (setup+call+teardown):"
    assert len(lines) == 4 + tests
    assert "timing:" not in bare_out


def test_a_run_without_the_mark_expression_prints_nothing(request, tmp_path):
    hook = _conftest_configure(request.config)
    code, out = _pytest(_project(tmp_path / "plain", GREEN, hook))
    assert code == 0 and "4 passed" in out, out
    assert "timing:" not in out
