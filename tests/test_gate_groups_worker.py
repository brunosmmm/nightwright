"""SPEC-0714: a parallel gate group in a real worker job (a subprocess) and in a coordinator run."""
import time

import pytest

from nightwright.agentic import gate_resources as GR
from nightwright.agentic import gates as G
from test_gate_groups import _gate
from test_worker import Job, _bundle_job, _no_finish_gc, _run, src, wenv  # noqa: F401
from waits import until

pytestmark = pytest.mark.integration


# ---- the worker job ----------------------------------------------------------------------------

def _meets(tmp_path, me, other, then="true"):
    """A command that ends only when `other` runs at the same time."""
    return (f'touch "{tmp_path}/{me}"; for i in $(seq 600); do [ -f "{tmp_path}/{other}" ] && '
            f'break; sleep 0.05; done; [ -f "{tmp_path}/{other}" ] || exit 9; {then}')


CPUS = {"resources": {"cpus": 2, "mem": "1G"}}


def test_a_group_overlaps_and_every_failure_is_reported(src, tmp_path, wenv):  # noqa: F811
    h, data = _bundle_job(src, tmp_path, [
        _gate("lint", 'echo "cpus $NW_GATE_CPUS"', group=None),
        _gate("a", _meets(tmp_path, "A", "B", "exit 1"), resources={"cpus": 1, "mem": "1G"}),
        _gate("b", _meets(tmp_path, "B", "A", 'echo "cpus $NW_GATE_CPUS"; exit 3'),
              resources={"cpus": 1, "mem": "1G"}),
        _gate("last", group=None, resources={"cpus": 1, "mem": "1G"})])
    job, fin, rc = _run(wenv, h, data)
    assert rc == 0 and fin["type"] == "done" and not fin["ok"] and not fin["interrupted"]
    got = [f["result"] for f in job.frames if f["type"] == "gate"]
    assert [(r["name"], r["exit_code"]) for r in got] == [("lint", 0), ("a", 1), ("b", 3), ("last", 0)]
    assert got[2]["tail"] == "cpus 1"           # its own share, not the job's 2


def test_members_that_do_not_fit_take_turns(src, tmp_path, wenv):  # noqa: F811
    alone = f'mkdir "{tmp_path}/busy" || exit 9; sleep 0.3; rmdir "{tmp_path}/busy"'
    gates = [_gate(n, alone, **CPUS) for n in "abc"]
    h, data = _bundle_job(src, tmp_path, gates)
    h["payload"]["resources"] = {**GR.job_request(gates, {}, time_s=60), "cpus": 3}
    job, fin, _rc = _run(wenv, h, data)
    assert fin["ok"], [f.get("result") for f in job.frames]


def test_a_cancel_ends_every_member(src, tmp_path, wenv):  # noqa: F811
    wait = 'touch "{0}/{1}"; exec sleep 300'
    gates = [_gate(n, wait.format(tmp_path, n), resources={"cpus": 1, "mem": "1G"}) for n in "ab"]
    gates.append(_gate("late", f'touch "{tmp_path}/late"', resources={"cpus": 1, "mem": "1G"}))
    h, data = _bundle_job(src, tmp_path, gates)
    h["payload"]["resources"] = {**GR.job_request(gates, {}, time_s=60), "cpus": 2}
    job = Job(wenv, h, data)
    assert until(lambda: all((tmp_path / n).exists() for n in "ab"))
    t0 = time.monotonic()
    job.close()                                 # EOF is a cancel
    fin = job.final()
    assert fin["type"] == "done" and fin["interrupted"] and not fin["ok"]
    assert time.monotonic() - t0 < 60 and not (tmp_path / "late").exists()
    assert all(f["result"]["interrupted"] for f in job.frames if f["type"] == "gate")


# ---- coordinator runs, the fix job, paths -------------------------------------------------------

@pytest.fixture
def camp(tmp_path):
    from nightwright.agentic import store as S
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "conf")}
    wt = tmp_path / "wt"
    wt.mkdir()
    state = {"id": "SPEC-0001-20261226-abcd", "spec_id": "SPEC-0001", "project": "demo",
             "repo": {"worktree": str(wt), "base": "main"}}
    S.campaign_dir(cfg, state["id"]).mkdir(parents=True)
    return cfg, state


def test_a_coordinator_run_takes_the_group_one_by_one(camp, tmp_path, monkeypatch):
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    alone = f'mkdir "{tmp_path}/busy" || exit 9; sleep 0.2; rmdir "{tmp_path}/busy"; echo $NW_GATE_CPUS'
    cfg, state = camp
    run = G.run_all({"gates": [_gate(n, alone, **CPUS) for n in "ab"]}, state, cfg, seq=1)
    assert run.ok and [r.tail for r in run.results] == ["2", "2"]


def test_a_fix_does_not_run_its_job_twice(camp):
    cfg, state = camp
    fix = {**state, "cadence_job": "tui"}
    proj = {"gates": [_gate("suite", "exit 0")], "cadence": [{"name": "tui", "cmd": "exit 0"}]}
    names = lambda p, n: [r.name for r in G.run_all(p, fix, cfg, seq=n, tier="close").results]  # noqa: E731
    assert names(proj, 1) == ["suite"]
    # the close skipped it (`paths`), or it runs elsewhere in the tree: the job is appended
    assert names({**proj, "gates": []}, 2) == ["tui"]
    assert names({**proj, "gates": [_gate("suite", "exit 0", cwd="./")]}, 3) == ["suite", "tui"]
