"""SPEC-0714: parallel gate groups (steps, scheduling, request, validation) and the rerun of
failing ids alone. The worker job is in `test_gate_groups_worker.py`."""
import json
import threading

import pytest

from nightwright.agentic import gate_groups as GG
from nightwright.agentic import gate_resources as GR
from nightwright.agentic import gates as G
from nightwright.agentic import project as P
from nightwright.agentic import remote_gates as RG

pytestmark = pytest.mark.fast


def _gate(name, cmd="true", group="s", **kw):
    return {"name": name, "cmd": cmd, "timeout_s": 60, "required": True,
            **({"parallel": group} if group else {}), **kw}


def _names(steps):
    return [[g["name"] for g in s] for s in steps]


# ---- steps, the scheduler, the request, validation ---------------------------------------------

def test_steps_join_neighbors_of_one_group():
    gates = [_gate("a", group=None), _gate("b"), _gate("c"), _gate("d", group="t"),
             _gate("e", group=None), _gate("f", group=None)]
    assert _names(GG.steps(gates)) == [["a"], ["b", "c"], ["d"], ["e"], ["f"]]
    assert GG.steps([]) == [] and GG.steps(None) == []


def test_run_overlaps_what_fits_and_yields_in_order():
    both = threading.Barrier(2, timeout=30)
    active, peak, lock = [0], [0], threading.Lock()

    def fn(name, cut):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        if name != "c":
            both.wait()                         # passes only when a and b overlap
        with lock:
            active[0] -= 1
        return name
    # c needs more than there is: it is cut to the whole budget and runs alone
    assert list(GG.run(["a", "b", "c"], [(2, 1), (2, 1), (9, 9)], (4, 2), fn)) == ["a", "b", "c"]
    assert peak[0] == 2


def test_an_error_in_one_member_cuts_the_others():
    def fn(name, cut):
        if name == "bad":
            raise RuntimeError("boom")
        assert cut.wait(30)
        return name
    got = GG.run(["slow", "bad"], [(1,), (1,)], (2,), fn)
    assert next(got) == "slow"
    with pytest.raises(RuntimeError, match="boom"):
        next(got)


def test_the_job_request_sums_a_group():
    res = lambda c, m, *lic: {"resources": {"cpus": c, "mem": m, "licenses": list(lic)}}  # noqa: E731
    gates = [_gate("lint", group=None, **res(6, "1G", "x:2")), _gate("a", **res(4, "2G", "x")),
             _gate("b", **res(4, "3G", "x:2"))]
    req = GR.job_request(gates, {}, time_s=1)
    assert (req["cpus"], req["mem_mb"], req["licenses"]) == (8, 5120, {"x": 3})
    one = GR.job_request(gates, {}, time_s=1, parallel=False)
    assert (one["cpus"], one["mem_mb"], one["licenses"]) == (6, 3072, {"x": 2})


PYTEST = {"results": {"format": "pytest"}}


@pytest.mark.parametrize("gates,needle", [
    ([_gate("a"), _gate("b", group=None), _gate("c")], "next to each other"),
    ([_gate("a", writes=["x"]), _gate("b")], "writes cannot be combined"),
    ([_gate("a", group=3)], "parallel: must be a non-empty group name"),
    ([_gate("a", rerun_failing=True)], "only valid with results"),
    ([_gate("a", rerun_failing="yes", **PYTEST)], "must be true or false"),
    ([_gate("a", rerun_failing=True, retries=1, **PYTEST)], "combined with retries"),
    ([_gate("a", "pytest -q -x t", rerun_failing=True, **PYTEST)], "must not stop"),
    ([_gate("a", "pytest -qx", rerun_failing=True, **PYTEST)], "must not stop"),
    ([_gate("a", "pytest --maxfail=2", rerun_failing=True, **PYTEST)], "must not stop"),
])
def test_validation_refuses(gates, needle):
    with pytest.raises(ValueError, match=needle):
        P.validate({"schema": P.SCHEMA, "gates": gates})


def test_validation_accepts_a_group_split_only_by_another_tier():
    gates = [_gate("a", when="close"), _gate("l", group=None, when="loop"),
             _gate("b", "pytest -q -m x -n 3", when="close", rerun_failing=True, retries=0, **PYTEST)]
    P.validate({"schema": P.SCHEMA, "gates": gates})
    assert _names(GG.steps(P.gates_for({"gates": gates}, "close"))) == [["a", "b"]]
    assert RG.job_timeout_s({}, gates[2:]) - RG.job_timeout_s({}, []) == 120       # and its rerun


# ---- rerun_failing -----------------------------------------------------------------------------

def _rerun(tmp_path, *, first="1 failed, 7 passed", code=1, second=0, ids=("t.py::a",)):
    """A gate whose main run prints `first`; the rerun of its ids exits `second`."""
    lines = "".join(f"echo FAILED {i}; " for i in ids)
    gate = _gate("t", f"{lines}echo '{first} in 1.00s'; exit {code}", rerun_failing=True,
                 retry_cmd=f"echo rerun {{failing}}; exit {second}", **PYTEST)
    return G.run_gate_with_retries(gate, tmp_path, {}, tmp_path / "001-t.log", {})


def test_a_flaky_test_leaves_the_gate_green_with_its_rerun_on_record(tmp_path):
    r = _rerun(tmp_path)
    assert r.ok and r.exit_code == 0 and r.flaky == ("t.py::a",)
    assert [(a["kind"], a["ok"], a["failing"]) for a in r.attempts] == [
        ("full", False, ["t.py::a"]), ("targeted", True, [])]
    assert (r.summary["passed"], r.summary["failed"], r.summary["failing"]) == (8, 0, [])
    side = json.loads((tmp_path / "001-t.json").read_text())
    assert side["ok"] and side["flaky"] == ["t.py::a"] and side["error"] is None


def test_a_reproduced_failure_is_red_after_one_rerun(tmp_path):
    r = _rerun(tmp_path, second=1)
    assert not r.ok and not r.flaky and r.summary["failing"] == ["t.py::a"]
    assert [a["kind"] for a in r.attempts] == ["full", "targeted"]


@pytest.mark.parametrize("kw", [
    {"first": "2 failed, 7 passed"},            # one failing id is not listed
    {"code": 2},                                # interrupted, not only failing tests
    {"code": 3},                                # an internal error
])
def test_a_red_that_the_ids_do_not_explain_has_no_rerun(tmp_path, kw):
    r = _rerun(tmp_path, **kw)
    assert not r.ok and not r.attempts and not (tmp_path / "001-t.r1.log").exists()


def test_a_rerun_that_never_ran_the_ids_is_red(tmp_path):
    r = _rerun(tmp_path, second=4)
    assert not r.ok and [a["kind"] for a in r.attempts] == ["full", "targeted"]


# ---- this repository ---------------------------------------------------------------------------

def test_this_repository_skips_the_suites_for_docs_and_keeps_the_rest_of_a_group():
    from pathlib import Path
    doc = P.load_project_config(Path(__file__).resolve().parents[1] / ".nw" / "project.yaml")
    close = P.gates_for(doc, "close")
    run, _ = P.split_gates_by_paths(close, ["docs/specs/0714-x.md", "docs/LEDGER.md"])
    assert [g["name"] for g in run] == ["spec-lint", "docs-tests"]
    run, _ = P.split_gates_by_paths(close, ["src/nightwright/x.py"])
    suites = ["pytest", "pytest-tui", "pytest-integration", "pytest-remote"]   # SPEC-0773
    assert _names(GG.steps(run)) == [["spec-lint"], suites]
    left = [g for g in run if g["name"] != "pytest"]        # as a reused `pytest` leaves it
    assert _names(GG.steps(left)) == [["spec-lint"], suites[1:]]
