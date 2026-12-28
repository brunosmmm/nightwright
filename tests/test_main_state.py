"""SPEC-0846: one state per registered project for what was checked on its main."""
import fcntl
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import datetime as dt
from pathlib import Path
import pytest
from click.testing import CliRunner

from test_agentic_close import (_commit, _git, _git_env, _pcfg, _project_yaml,  # noqa: F401
                                world)
from nightwright.agentic import git_net as GN
from nightwright.agentic import cadence as CAD
from nightwright.agentic import close as CL
from nightwright.agentic import gates as G
from nightwright.agentic import gitops as git
from nightwright.agentic import main_state as MS
from nightwright.agentic import project as P
from nightwright.agentic import redmain as RM
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import sentinel as SN
from nightwright.agentic.dashboard import snapshot as SNAP
from nightwright.cli import cli

pytestmark = pytest.mark.fast

PROJECT = "demo"
LINT, TEST = "true lint", "true test"


def _at(hour):
    return f"2026-12-28T{hour:02d}:00:00+00:00"


@pytest.fixture
def cfg(tmp_path, _git_env):
    (tmp_path / "data").mkdir()
    (tmp_path / "config").mkdir()
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {}, "outbox_targets": {"Meta-Tools": {"repo_path": ""}}}


def _yaml(gates, cadence):
    out = "schema: nw.project.v1\nbase: main\nmerge:\n  policy: merge\ngates:\n"
    for g in gates:
        name, cmd, *extra = g
        out += f"  - {{name: {name}, cmd: '{cmd}', timeout_s: 30{''.join(', ' + e for e in extra)}}}\n"
    if cadence:
        out += "cadence:\n" + "".join(
            f"  - {{name: {n}, cmd: '{c}', every_n_merges: 1}}\n" for n, c in cadence)
    return out


def _repo(cfg, tmp_path, name=PROJECT, gates=(("lint", LINT), ("test", TEST)), cadence=()):
    """A registered project with a committed config; returns (root, tip)."""
    root = tmp_path / "repos" / name
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    (root / "sub").mkdir()
    tip = _commit(root, ".nw/project.yaml", _yaml(gates, cadence), "config")
    cfg["outbox_targets"][name] = {"repo_path": str(root)}
    return root, tip


def _row(cfg, name=PROJECT):
    return next(r for r in MS.statuses(cfg) if r["project"] == name)


def _green(cfg, sha, at=8, name=PROJECT):
    SN._write(SN.state_path(cfg, name),
              {**SN.empty_state(), "last_green_sha": sha, "last_green_at": _at(at)})


def _last(cfg, sha, ok, at=9, **kw):
    SN._write_last(cfg, PROJECT, {"sha": sha, "ok": ok, "at": _at(at), "error": None, **kw})


def _jobs(cfg, **rows):
    CAD._write(cfg, PROJECT, {"schema": CAD.SCHEMA, "jobs": {
        n: {**CAD.initial_row(0), **r} for n, r in rows.items()}})


def test_a_pull_request_project_is_read_at_the_remote_base(cfg, tmp_path):
    """SPEC-0847: `passing` is about the commit the sentinel tests, not the local base."""
    root, _ = _repo(cfg, tmp_path)
    text = _yaml((("lint", LINT),), ()).replace("policy: merge", "policy: pr")
    remote = _commit(root, ".nw/project.yaml", text, "pr")
    _git(root, "update-ref", "refs/remotes/origin/main", remote)
    local = _commit(root, "more.txt", "x\n", "local only")
    _green(cfg, local)
    assert _row(cfg)["state"] == "not_checked"
    _green(cfg, remote)
    assert _row(cfg)["state"] == "passing"


def _job(sha, ok=True, at=8):
    return {"last_run_sha": sha, "last_ok": ok, "last_run_at": _at(at),
            **({"last_green_sha": sha, "last_green_at": _at(at)} if ok else {})}


def _merge(cfg, sha, at=8):
    p = MS.record_path(cfg, PROJECT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"sha": sha, "at": _at(at)}))


def _state(row):
    return row["state"], row["reason"], row["checked_at"]


# ---- states (AC1-AC3) ----------------------------------------------------------------------

def test_never_checked_and_an_attempt_that_did_not_finish(cfg, tmp_path):
    _, tip = _repo(cfg, tmp_path, cadence=[("ct", TEST)])
    assert _state(_row(cfg)) == ("never", None, None)
    _last(cfg, tip, None)
    assert _state(_row(cfg)) == ("never", "the last check did not finish", None)


@pytest.mark.parametrize("case", ["sentinel", "merge", "cadence"])
def test_each_of_the_three_ways_to_pass_at_the_tip(cfg, tmp_path, case):
    _, tip = _repo(cfg, tmp_path, cadence=[("cl", LINT), ("ct", TEST)])
    if case == "sentinel":
        _green(cfg, tip, at=8)
    elif case == "merge":
        _merge(cfg, tip, at=8)
    else:                           # `checked_at` is the oldest of the covering jobs
        _jobs(cfg, cl=_job(tip, at=10), ct=_job(tip, at=8))
    assert _state(_row(cfg)) == ("passing", None, _at(8))


@pytest.mark.parametrize("case", ["sentinel", "merge", "cadence"])
def test_main_moved_after_a_green_check(cfg, tmp_path, case):
    root, tip = _repo(cfg, tmp_path, cadence=[("cl", LINT), ("ct", TEST)])
    {"sentinel": lambda: _green(cfg, tip), "merge": lambda: _merge(cfg, tip),
     "cadence": lambda: _jobs(cfg, cl=_job(tip), ct=_job(tip))}[case]()
    _commit(root, "new.txt", "x", "untested")
    assert _state(_row(cfg)) == ("not_checked", "main has changed", _at(8))


def test_cadence_jobs_partly_at_the_tip_are_not_passing(cfg, tmp_path):
    root, old = _repo(cfg, tmp_path, cadence=[("cl", LINT), ("ct", TEST)])
    tip = _commit(root, "new.txt", "x", "more")
    _jobs(cfg, cl=_job(tip, at=10), ct=_job(old, at=8))
    assert _state(_row(cfg)) == ("not_checked", MS.PARTLY, _at(10))


def test_a_close_gate_without_a_cadence_job_is_not_covered(cfg, tmp_path):
    _, tip = _repo(cfg, tmp_path, cadence=[("cl", LINT)])
    _jobs(cfg, cl=_job(tip))
    assert _state(_row(cfg)) == ("not_checked", MS.PARTLY, _at(8))


def test_a_close_gate_in_another_folder_is_not_covered(cfg, tmp_path):
    _, tip = _repo(cfg, tmp_path, gates=[("lint", LINT, "cwd: sub")], cadence=[("cl", LINT)])
    _jobs(cfg, cl=_job(tip))
    assert _row(cfg)["state"] == "not_checked"


def test_not_set_up_reasons_and_never_passing_on_a_green_record(cfg, tmp_path):
    cfg["outbox_targets"]["nowhere"] = {"repo_path": ""}
    (tmp_path / "plain").mkdir()
    cfg["outbox_targets"]["plain"] = {"repo_path": str(tmp_path / "plain")}
    root, tip = _repo(cfg, tmp_path, name="bare", gates=[("loop", "true", "when: loop")])
    _green(cfg, tip, name="bare")
    broken, _ = _repo(cfg, tmp_path, name="broken")
    (broken / ".nw" / "project.yaml").write_text("gates: [")
    got = {r["project"]: (r["state"], r["reason"]) for r in MS.statuses(cfg)}
    assert got["nowhere"] == ("not_set_up", "no repository")
    assert got["plain"] == ("not_set_up", "no .nw/project.yaml")
    assert got["bare"] == ("not_set_up", "no tests")
    assert got["broken"] == ("not_set_up", ".nw/project.yaml cannot be read")


@pytest.mark.parametrize("record", ["sentinel", "last", "cadence", "merge", "red"])
def test_a_broken_record_is_not_passing_and_does_not_hide_another_proof(cfg, tmp_path, record):
    _, tip = _repo(cfg, tmp_path, cadence=[("ct", TEST)])
    path = {"sentinel": SN.state_path(cfg, PROJECT), "last": SN._side(cfg, PROJECT, ".last.json"),
            "cadence": CAD.state_path(cfg, PROJECT), "merge": MS.record_path(cfg, PROJECT),
            "red": RM.path(cfg, PROJECT)}[record]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    assert _state(_row(cfg))[:2] == ("not_checked", "could not be read")
    if record == "merge":
        _green(cfg, tip)
    else:
        _merge(cfg, tip)
    assert _row(cfg)["state"] == "passing"


@pytest.mark.parametrize("record,text", [("merge", "[]"),
                                         ("cadence", '{"schema": "nw.cadence.v1", "jobs": {"ct": 1}}')])
def test_a_record_of_the_wrong_shape_is_not_checked(cfg, tmp_path, record, text):
    _repo(cfg, tmp_path, cadence=[("ct", TEST)])
    path = MS.record_path(cfg, PROJECT) if record == "merge" else CAD.state_path(cfg, PROJECT)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    assert _state(_row(cfg))[:2] == ("not_checked", "could not be read")


def test_a_git_error_is_not_checked_for_that_project_only(cfg, tmp_path):
    root, tip = _repo(cfg, tmp_path, name="gone")
    _green(cfg, tip, name="gone")
    subprocess.run(["rm", "-rf", str(root / ".git")], check=True)
    _, ok = _repo(cfg, tmp_path)
    _green(cfg, ok)
    assert _state(_row(cfg, "gone"))[:2] == ("not_checked", "could not be read")
    assert _row(cfg)["state"] == "passing"


def test_an_unexpected_error_is_not_checked(cfg, tmp_path, monkeypatch):
    _, tip = _repo(cfg, tmp_path)
    _green(cfg, tip)

    def boom(*a):
        raise RuntimeError("boom")
    monkeypatch.setattr(MS, "checking", boom)
    assert _row(cfg)["state"] == "passing"
    _commit(tmp_path / "repos" / PROJECT, "n", "n", "n")
    assert _state(_row(cfg)) == ("not_checked", "could not be read", None)


def test_the_reason_for_an_unfinished_and_a_cleared_run(cfg, tmp_path):
    root, tip = _repo(cfg, tmp_path)
    _green(cfg, tip, at=8)
    new = _commit(root, "new.txt", "x", "more")
    _last(cfg, new, None, at=9)
    assert _state(_row(cfg)) == ("not_checked", "the last check did not finish", _at(8))
    _last(cfg, new, False, at=9, cleared=True)
    assert _state(_row(cfg)) == ("not_checked", "the last failure was cleared", _at(9))


@pytest.mark.parametrize("case", ["sentinel", "cadence"])
def test_an_uncleared_red_verdict_at_the_tip_is_failing(cfg, tmp_path, case):
    root, tip = _repo(cfg, tmp_path, cadence=[("ct", TEST)])
    _merge(cfg, tip)                    # a red verdict wins over a passing proof
    if case == "sentinel":
        _last(cfg, tip, False, at=9)
    else:
        _jobs(cfg, ct=_job(tip, ok=False, at=9))
    row = _row(cfg)
    assert (row["state"], row["since"], row["held"], row["fix_campaign"]) == \
        ("failing", _at(9), False, None)
    _commit(root, "new.txt", "x", "moved on")
    assert _row(cfg)["state"] == "not_checked"


# ---- open episodes (AC3, AC8) --------------------------------------------------------------

def _scheduled(cfg, tmp_path, cmd="true nightly"):
    _, tip = _repo(cfg, tmp_path, cadence=[("nightly", cmd)])
    RM.on_red(cfg, PROJECT, tip, ["tests/t.py::a"], source="cadence:nightly")
    return tip


def test_an_open_episode_is_failing_with_its_fields(cfg, tmp_path):
    tip = _scheduled(cfg, tmp_path)
    _merge(cfg, tip)
    RM.set_escalation(cfg, PROJECT, "ESC-7")
    row = _row(cfg)
    assert row["state"] == "failing" and row["since"] == RM.read(cfg, PROJECT)["opened_at"]
    assert (row["held"], row["untouched_may_merge"], row["escalation"], row["recheck"],
            row["fix_campaign"]) == (True, True, "ESC-7", None, None)
    assert row["nobody"] is True                            # SPEC-0856: repair is off


def test_a_failing_row_names_the_fix_that_has_no_outcome(cfg, tmp_path):
    _scheduled(cfg, tmp_path)
    rec = RM.read(cfg, PROJECT)
    fix = {"kind": "fixforward"}
    failed = {**fix, "campaign": "fix-old", "outcome": "failed"}
    merged = {**fix, "campaign": "fix-merged", "outcome": "merged", "merged_sha": "c" * 40}
    running = {**fix, "campaign": "fix-open", "outcome": None}
    RM._save(cfg, PROJECT, {**rec, "fixes": [failed, running, merged]})
    assert _row(cfg)["fix_campaign"] == "fix-open"
    RM._save(cfg, PROJECT, {**rec, "fixes": [failed, merged]})
    assert _row(cfg)["fix_campaign"] is None


def test_a_red_of_a_gate_command_holds_everything(cfg, tmp_path):
    _scheduled(cfg, tmp_path, cmd=TEST)
    row = _row(cfg)
    assert (row["held"], row["untouched_may_merge"]) == (True, False)


@pytest.mark.parametrize("setting,held", [("allow_untouched", True), ("hold_merges", False)])
def test_held_and_untouched_follow_the_settings(cfg, tmp_path, setting, held):
    _scheduled(cfg, tmp_path)
    cfg["agentic"] = {"red_main": {setting: False}}
    row = _row(cfg)
    assert (row["state"], row["held"], row["untouched_may_merge"]) == ("failing", held, False)


def test_fixed_since_and_a_pull_request_policy_hold_nothing(cfg, tmp_path):
    _scheduled(cfg, tmp_path)
    rec = RM.read(cfg, PROJECT)
    RM._save(cfg, PROJECT, {**rec, "fixed_since": True})
    assert _row(cfg)["held"] is False
    RM._save(cfg, PROJECT, rec)
    root = tmp_path / "repos" / PROJECT
    yaml = (root / ".nw" / "project.yaml").read_text().replace("policy: merge", "policy: pr")
    (root / ".nw" / "project.yaml").write_text(yaml)
    assert _row(cfg)["held"] is False


def test_with_red_main_off_an_episode_is_ignored(cfg, tmp_path):
    _scheduled(cfg, tmp_path)
    cfg["agentic"] = {"red_main": {"enabled": False}}
    assert _row(cfg)["state"] == "never"


def test_an_unregistered_project_with_an_open_episode_has_a_row(cfg):
    RM.on_red(cfg, "stray", "a" * 40, ["t::a"])
    row = _row(cfg, "stray")
    assert row["state"] == "failing" and row["held"] is True
    RM.on_green(cfg, "stray", "b" * 40)
    assert [r for r in MS.statuses(cfg) if r["project"] == "stray"] == []


def test_the_order(cfg, tmp_path):
    for name in ("b-pass", "a-pass", "stale", "busy", "new", "red-new", "red-old", "rechecking"):
        root, tip = _repo(cfg, tmp_path, name=name)
        if name.endswith("-pass"):
            _green(cfg, tip, name=name)
        if name == "stale":
            _green(cfg, "a" * 40, name=name)
    cfg["outbox_targets"]["bare"] = {"repo_path": ""}
    del cfg["outbox_targets"]["Meta-Tools"]
    cfg["outbox_targets"]["Meta-Tools"] = {"repo_path": ""}
    hour = 3600.0
    RM.on_red(cfg, "red-new", "a" * 40, ["t::a"], now=20 * hour)
    RM.on_red(cfg, "red-old", "a" * 40, ["t::a"], now=10 * hour)
    RM.on_red(cfg, "rechecking", "a" * 40, ["t::a"], now=hour)
    rec = RM.read(cfg, "rechecking")
    RM._save(cfg, "rechecking", {**rec, "fixes": [
        {"campaign": "c", "outcome": "merged", "merged_sha": "c" * 40}]})
    with SN.run_lock(cfg, "busy"):
        rows = MS.statuses(cfg)
    assert [(r["project"], r["state"]) for r in rows] == [
        ("red-old", "failing"), ("red-new", "failing"), ("rechecking", "failing"),
        ("stale", "not_checked"), ("new", "never"), ("Meta-Tools", "not_set_up"),
        ("bare", "not_set_up"), ("busy", "checking"), ("a-pass", "passing"),
        ("b-pass", "passing")]
    assert rows[2]["recheck"]["job"] == "sentinel"
    assert all(set(r) == {"project", "state", "checked_at", "reason"} for r in rows[3:])


@pytest.mark.parametrize("layout", ["loose", "packed", "linked-worktree"])
def test_the_tip_is_read_from_the_ref_files(cfg, tmp_path, monkeypatch, layout):
    root, tip = _repo(cfg, tmp_path)
    _green(cfg, tip)
    if layout == "packed":
        _git(root, "pack-refs", "--all")
    if layout == "linked-worktree":
        _git(root, "worktree", "add", "-q", "-b", "other", str(tmp_path / "linked"))
        cfg["outbox_targets"][PROJECT] = {"repo_path": str(tmp_path / "linked")}

    def no_git(*a, **kw):
        raise AssertionError("subprocess")
    with monkeypatch.context() as m:
        m.setattr(subprocess, "Popen", no_git)
        assert _row(cfg)["state"] == "passing"


def test_the_dashboard_watermark_moves_with_main_and_the_records(cfg, tmp_path):
    root, tip = _repo(cfg, tmp_path)
    MS.statuses(cfg)
    seen = [SNAP.watermark(cfg)]
    assert SNAP.watermark(cfg) == seen[0]
    for change in (lambda: _commit(root, "new.txt", "x", "outside the queue"),
                   lambda: _merge(cfg, tip), lambda: _green(cfg, tip),
                   lambda: _last(cfg, tip, True), lambda: _jobs(cfg)):
        change()
        seen.append(SNAP.watermark(cfg))
        assert seen[-1] != seen[-2]


def test_the_watermark_before_the_first_read_is_the_one_after_it(cfg, tmp_path):
    root, _ = _repo(cfg, tmp_path)
    before = MS.signature(cfg)
    MS.statuses(cfg)
    assert MS.signature(cfg) == before
    _commit(root, "new.txt", "x", "outside the queue")
    assert MS.signature(cfg) != before


def test_a_failing_first_read_is_not_retried_by_the_watermark(cfg, monkeypatch):
    calls = []

    def boom(_cfg):
        calls.append(1)
        raise ValueError("org file")
    monkeypatch.setattr(MS, "statuses", boom)
    assert MS.signature(cfg) == MS.signature(cfg) == ()
    assert len(calls) == 1


def test_the_watermark_of_a_missing_data_dir_reads_no_project(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(MS, "statuses", lambda _cfg: pytest.fail("read"))
    assert MS.signature({**cfg, "data_dir": str(tmp_path / "nothing")}) == ()


# ---- checking now (AC5) --------------------------------------------------------------------

def _files(cfg):
    return {str(p): p.read_bytes() for p in Path(cfg["data_dir"]).rglob("*") if p.is_file()}


def test_checking_while_the_lock_is_held_and_not_after(cfg, tmp_path, monkeypatch):
    _repo(cfg, tmp_path)
    _record_job(cfg, "detached", project="other")
    with SN.run_lock(cfg, PROJECT):
        before = _files(cfg)

        def no_lock(*a):
            raise AssertionError("statuses took a lock")
        monkeypatch.setattr(fcntl, "flock", no_lock)
        assert _row(cfg)["state"] == "checking"
        assert ("held", f"{PROJECT}.lock") in MS.signature(cfg)
        assert _files(cfg) == before
        monkeypatch.undo()
    assert SN._holder(SN._side(cfg, PROJECT, ".lock")) == ""
    assert MS.checking(cfg, PROJECT) is False


def test_reading_without_records_writes_nothing(cfg, tmp_path):
    _repo(cfg, tmp_path, cadence=[("ct", TEST)])
    MS.statuses(cfg)
    assert _files(cfg) == {}


def _lock_file(cfg, text, name=PROJECT):
    path = SN._side(cfg, name, ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return path


@pytest.mark.parametrize("text", ["", "999999999", "0", "-1", "garbage", "9" * 30, b"\xff\xfe"])
def test_a_stale_or_unusable_lock_file_is_not_a_run(cfg, text):
    _lock_file(cfg, text)
    assert MS.checking(cfg, PROJECT) is False
    assert not any(e[0] == "held" for e in MS.signature(cfg))


def test_a_live_process_that_holds_no_lock_on_the_file_is_not_a_run(cfg):
    """SPEC-0860 AC1."""
    assert MS.checking(cfg, PROJECT) is False           # no lock file
    _lock_file(cfg, f"{os.getpid()}\n")
    assert MS.checking(cfg, PROJECT) is False
    with SN.run_lock(cfg, "other"):
        assert MS.checking(cfg, "other") is True
        assert MS.checking(cfg, PROJECT) is False


_HOLDER = """import json, sys
from nightwright.agentic import sentinel as SN
with SN.run_lock(json.loads(sys.argv[1]), sys.argv[2]):
    print("held", flush=True)
    sys.stdin.read()
"""


@pytest.fixture
def holder(cfg):
    """A child process that holds the run lock of the project until it is killed."""
    env = {**os.environ, "PYTHONPATH": str(Path(SN.__file__).parents[2])}
    child = subprocess.Popen([sys.executable, "-c", _HOLDER, json.dumps(cfg), PROJECT],
                             env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline() == "held\n"
        yield child
    finally:
        child.kill()
        child.communicate()


def test_a_killed_holder_is_not_a_run_and_moves_the_watermark(cfg, holder):
    """SPEC-0860 AC2 and AC6: the kill changes no file."""
    path = SN._side(cfg, PROJECT, ".lock")
    assert MS.checking(cfg, PROJECT) is True
    before, seen, stat = _files(cfg), MS.signature(cfg), os.stat(path)
    assert MS.signature(cfg) == seen
    holder.kill()
    holder.wait()
    assert _files(cfg) == before and os.stat(path).st_mtime_ns == stat.st_mtime_ns
    assert SN._holder(path) == str(holder.pid)
    assert MS.checking(cfg, PROJECT) is False
    assert MS.signature(cfg) != seen


@pytest.mark.parametrize("line,held", [
    ("1: FLOCK  ADVISORY  WRITE {pid} fe:ff:{ino} 0 EOF", True),        # another device
    ("1: -> FLOCK  ADVISORY  WRITE {pid} fe:ff:{ino} 0 EOF", False),    # only waiting
    ("1: POSIX  ADVISORY  WRITE {pid} fe:ff:{ino} 0 EOF", False),
    ("1: FLOCK  ADVISORY  WRITE 1{pid} fe:ff:{ino} 0 EOF", False),
    ("1: FLOCK  ADVISORY  WRITE {pid} fe:ff:1{ino} 0 EOF", False),
    ("1: FLOCK", False),
    ("", False),
], ids=["other-device", "waiting", "posix", "other-pid", "other-inode", "short", "empty"])
def test_the_lock_table_is_matched_by_pid_and_inode(cfg, tmp_path, monkeypatch, line, held):
    """SPEC-0860 AC3."""
    path = _lock_file(cfg, "4321\n")
    table = tmp_path / "locks"
    table.write_text(line.format(pid=4321, ino=os.stat(path).st_ino) + "\n")
    monkeypatch.setattr(MS, "LOCKS", table)
    assert MS.checking(cfg, PROJECT) is held


def test_an_unreadable_lock_table_holds_no_lock(cfg, tmp_path, monkeypatch):
    """SPEC-0860 AC3: the state falls to the next one, with no error."""
    _repo(cfg, tmp_path)
    monkeypatch.setattr(MS, "LOCKS", tmp_path / "no-table")
    with SN.run_lock(cfg, PROJECT):
        assert MS.checking(cfg, PROJECT) is False
        assert _state(_row(cfg)) == ("never", None, None)
        assert not any(e[0] == "held" for e in MS.signature(cfg))


def _record_job(cfg, state, project=PROJECT):
    job = f"sentinel-{project}-gate-001-t1"
    RJ.path(cfg, job).parent.mkdir(parents=True, exist_ok=True)
    RJ.path(cfg, job).write_text(json.dumps(
        {"schema": RJ.SCHEMA, "job_id": job, "kind": "standalone", "project": project,
         **({} if state is None else {"state": state})}))
    return job


@pytest.mark.parametrize("state", [*RJ.STATES, None])
def test_a_standalone_remote_job_is_a_run_only_while_live(cfg, state):
    """SPEC-0860 AC4."""
    job = _record_job(cfg, state)
    assert MS.checking(cfg, PROJECT) is (state in RJ.LIVE)
    assert MS.checking(cfg, "other") is False
    assert (("job", job) in MS.signature(cfg)) is (state in RJ.LIVE)
    RJ.path(cfg, job).unlink()
    assert MS.checking(cfg, PROJECT) is False


def test_a_finished_job_moves_the_watermark(cfg):
    """SPEC-0860 AC6."""
    _record_job(cfg, "attached")
    seen = MS.signature(cfg)
    _record_job(cfg, "done")
    assert MS.signature(cfg) != seen


# ---- the merge record (AC4) ----------------------------------------------------------------

GATES = (("loop", "true loop", "when: loop"), ("lint", LINT, "when: close"), ("test", TEST))
SHA = "a" * 40


def _run(results=(("lint", True), ("test", True)), head=SHA, **kw):
    return G.GateRun(seq=1, ok=True, started_at=_at(8), duration_s=0.0, head=head, results=tuple(
        G.GateResult(n, True, ok, 0 if ok else 1, False, 0.0, f"{n}.log", "")
        for n, ok in results), **kw)


def _record(cfg, tmp_path, run, project=PROJECT, ran=GATES, merged=None):
    """`record_merge` of a run of `ran`'s gates, when the merged root's config has `merged`'s."""
    roots = {}
    for name, gates in (("before", ran), ("after", ran if merged is None else merged)):
        roots[name] = tmp_path / name
        (roots[name] / ".nw").mkdir(parents=True, exist_ok=True)
        (roots[name] / ".nw" / "project.yaml").write_text(_yaml(gates, ()))
    pcfg = P.load_project_config(P.config_path(roots["before"]))
    MS.record_merge(cfg, project, pcfg, roots["after"], SHA, run)


def test_a_complete_close_run_on_the_merged_commit_writes_the_record(cfg, tmp_path):
    _record(cfg, tmp_path, _run())
    doc = json.loads(MS.record_path(cfg, PROJECT).read_text())
    assert doc["sha"] == SHA and doc["at"]


@pytest.mark.parametrize("run", [
    None,
    _run(results=(("lint", True),)),                        # skipped or missing
    _run(results=(("lint", True),), reused=("test",)),      # reused
    _run(results=(("lint", True), ("test", False))),        # failed
    _run(interrupted=True),
    _run(head="b" * 40),
], ids=["none", "missing", "reused", "failed", "interrupted", "another-commit"])
def test_an_incomplete_run_leaves_the_record_as_it_is(cfg, tmp_path, run):
    _record(cfg, tmp_path, run)
    assert not MS.record_path(cfg, PROJECT).exists()
    _merge(cfg, "old")
    _record(cfg, tmp_path, run)
    assert json.loads(MS.record_path(cfg, PROJECT).read_text())["sha"] == "old"


@pytest.mark.parametrize("merged", [
    (*GATES, ("new", "true new")),
    (GATES[1], ("test", "true other")),
    (GATES[1], ("test", TEST, "cwd: sub")),
    (("loop", "true loop", "when: close"), *GATES[1:]),
], ids=["added", "another-command", "another-folder", "moved-to-close"])
def test_a_close_gate_that_the_merge_adds_or_changes_writes_no_record(cfg, tmp_path, merged):
    _merge(cfg, "old")
    _record(cfg, tmp_path, _run(), merged=merged)
    assert json.loads(MS.record_path(cfg, PROJECT).read_text())["sha"] == "old"


def test_a_close_gate_that_the_merge_removes_still_writes_the_record(cfg, tmp_path):
    _record(cfg, tmp_path, _run(), merged=GATES[:2])
    assert json.loads(MS.record_path(cfg, PROJECT).read_text())["sha"] == SHA


def test_a_merged_config_that_cannot_be_read_writes_no_record(cfg, tmp_path):
    pcfg = {"gates": [{"name": "lint", "cmd": LINT}]}
    with pytest.raises((OSError, ValueError)):
        MS.record_merge(cfg, PROJECT, pcfg, tmp_path / "nowhere", SHA, _run())
    assert _files(cfg) == {}


def test_no_close_gates_or_no_project_writes_no_record(cfg, tmp_path):
    _record(cfg, tmp_path, _run(), ran=GATES[:1])
    _record(cfg, tmp_path, _run(), project=None)
    assert _files(cfg) == {}


def test_a_close_writes_the_record_of_the_merged_commit(world):
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED", out
    doc = json.loads(MS.record_path(world["cfg"], PROJECT).read_text())
    assert doc["sha"] == out.close["merged_sha"] == git.rev_parse(world["root"], "main")


def test_a_close_that_adds_a_close_gate_writes_no_record(world):
    pcfg = _pcfg(world)
    _commit(world["state"]["repo"]["worktree"], ".nw/project.yaml",
            _project_yaml(gates=("true", "test -f feature.txt")), "add a gate")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED", out
    assert len(P.gates_for(P.load_project_config(P.config_path(world["root"])), "close")) == 2
    assert not MS.record_path(world["cfg"], PROJECT).exists()


def test_a_record_that_cannot_be_written_is_a_minor_finding_not_a_park(world, monkeypatch):
    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(SN, "write_main_check", full)
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED", out
    finding = next(p for t, p in out.events if t == "finding" and p["gate"] == "main-check")
    assert finding["severity"] == "minor" and "disk full" in finding["detail"]


# ---- the command line (AC10) ---------------------------------------------------------------

def test_main_status_prints_the_rows(cfg, tmp_path, monkeypatch):
    _, tip = _repo(cfg, tmp_path)
    _green(cfg, tip)
    RM.on_red(cfg, "stray", "a" * 40, ["t::a"])
    runner = CliRunner()
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    got = runner.invoke(cli, ["queue", "main-status", "--json"])
    text = runner.invoke(cli, ["queue", "main-status"])
    assert got.exit_code == 0 == text.exit_code, got.output + text.output
    lines = text.output.strip().splitlines()
    assert [r.split()[0] for r in lines] == ["stray", "Meta-Tools", PROJECT]
    assert "failing" in lines[0] and "since " in lines[0]
    assert "not set up" in lines[1] and "no repository" in lines[1]
    assert "passing" in lines[2] and "checked " in lines[2] and " ago" in lines[2]
    assert json.loads(got.output) == MS.statuses(cfg)


# ---- SPEC-0859: nw cannot sign in ----------------------------------------------------------

SIGNIN = "could not sign in to GitHub"


def _pr_project(cfg, tmp_path):
    """A pull-request project at `tip` of its remote base, the remote an SSH URL."""
    root, _ = _repo(cfg, tmp_path)
    text = _yaml((("lint", LINT),), ()).replace("policy: merge", "policy: pr")
    tip = _commit(root, ".nw/project.yaml", text, "pr")
    _git(root, "update-ref", "refs/remotes/origin/main", tip)
    _git(root, "remote", "add", "origin", "git@github.com:o/r.git")
    return root, tip


def _refusal(cfg, root):
    GN._refuse(cfg, "fetch", str(root), "origin", "github.com", "Permission denied (publickey)")


def _human_fetch(root, tip):
    (root / ".git" / "FETCH_HEAD").write_text(f"{tip}\t\tbranch 'main' of github.com:o/r\n")
    later = dt.datetime.now().timestamp() + 1
    os.utime(root / ".git" / "FETCH_HEAD", (later, later))


@pytest.mark.parametrize("before,fetched,after", [
    ("never", False, "not_checked"), ("never", True, "not_checked"),
    ("not_checked", False, "not_checked"), ("passing", False, "not_checked"),
    ("passing", True, "passing"), ("failing", False, "failing"), ("failing", True, "failing"),
    ("checking", False, "checking"), ("not_set_up", False, "not_set_up")])
def test_each_state_with_a_refused_sign_in(cfg, tmp_path, monkeypatch, before, fetched, after):
    root, tip = _pr_project(cfg, tmp_path)
    if before == "passing":
        _green(cfg, tip)
    elif before == "failing":
        _last(cfg, tip, False)
    elif before == "not_checked":
        _green(cfg, "0" * 40)
    elif before == "checking":
        monkeypatch.setattr(MS, "checking", lambda *a: True)
    elif before == "not_set_up":
        (root / ".nw" / "project.yaml").write_text(
            "schema: nw.project.v1\nbase: main\nmerge:\n  policy: pr\n")
    plain = _row(cfg)
    assert plain["state"] == before and "signin" not in plain
    _refusal(cfg, root)
    if fetched:
        _human_fetch(root, tip)
    row = _row(cfg)
    assert row["state"] == after
    if before in ("checking", "not_set_up"):
        assert row == plain
        return
    assert row["signin"] == SIGNIN and (row["fetched_at"] is not None) is fetched
    if after == "not_checked":
        assert row["reason"] == SIGNIN
    else:
        assert row["reason"] == plain["reason"]


def test_an_open_episode_and_a_merge_policy_project_with_a_refusal(cfg, tmp_path):
    root, tip = _pr_project(cfg, tmp_path)
    _refusal(cfg, root)
    RM.on_red(cfg, PROJECT, tip, ["lint"], root=root, base="main", source="sentinel",
              gates=["lint"])
    row = _row(cfg)
    assert (row["state"], row["signin"]) == ("failing", SIGNIN)
    other, _ = _repo(cfg, tmp_path, name="local")
    _refusal(cfg, other)
    assert "signin" not in _row(cfg, "local")


def test_reading_a_refusal_starts_no_process_and_the_watermark_follows_a_fetch(cfg, tmp_path,
                                                                               monkeypatch):
    root, tip = _pr_project(cfg, tmp_path)
    _green(cfg, tip)
    MS.statuses(cfg)
    before = MS.signature(cfg)
    _refusal(cfg, root)
    refused = MS.signature(cfg)
    assert refused != before

    def no_process(*a, **k):
        raise AssertionError("main_state started a process")

    with monkeypatch.context() as m:
        m.setattr("subprocess.Popen", no_process)
        assert _row(cfg)["state"] == "not_checked"
    seen = MS.signature(cfg)
    _human_fetch(root, tip)
    assert MS.signature(cfg) != seen
    log = root / ".git" / "logs" / "refs" / "remotes" / "origin" / "main"
    seen = MS.signature(cfg)
    os.utime(log, (1, 1))
    assert MS.signature(cfg) != seen
    assert GN.record(cfg, root, "origin")                       # reading removes nothing


@pytest.mark.parametrize("case,text", [
    ("never", SIGNIN), ("passing", "main as fetched"), ("failing", SIGNIN),
    ("failing-fetched", "main as fetched")])
def test_the_main_status_command_says_why(cfg, tmp_path, monkeypatch, case, text):
    root, tip = _pr_project(cfg, tmp_path)
    if case == "passing":
        _green(cfg, tip)
    elif case.startswith("failing"):
        _last(cfg, tip, False)
    _refusal(cfg, root)
    if case in ("passing", "failing-fetched"):
        _human_fetch(root, tip)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    out = CliRunner().invoke(cli, ["queue", "main-status"], obj=cfg)
    assert out.exit_code == 0, out.output
    assert text in out.output and "never checked" not in out.output
    [row] = [r for r in json.loads(CliRunner().invoke(
        cli, ["queue", "main-status", "--json"], obj=cfg).output) if r["project"] == PROJECT]
    assert row["signin"] == SIGNIN and "fetched_at" in row


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_dashboards_main_row_renders_both_keys():
    """`mainRow` itself, with the DOM helpers replaced by ones that keep the text."""
    js = (Path(MS.__file__).parent / "dashboard" / "static" / "home.js").read_text()
    start = js.index("function mainRow(")
    body = js[start:js.index("\n  }\n", start) + 4]
    rows = [{"state": "passing", "signin": SIGNIN, "fetched_at": "2h"},
            {"state": "failing", "signin": SIGNIN, "fetched_at": "3h"},
            {"state": "failing", "signin": SIGNIN, "fetched_at": None},
            {"state": "not_checked", "reason": SIGNIN, "signin": SIGNIN, "fetched_at": "4h"},
            {"state": "passing"}]
    script = """
var view = {snap: {}};
function el(tag, cls, kids) { return [].concat(kids || []).join(""); }
function aged(cls, age, before, after) { return before + age + (after || ""); }
function ageOf(ts) { return ts; }
function fixLine() { return ""; }
function heldText() { return ""; }
""" + body + "console.log(JSON.stringify(" + json.dumps(rows) + ".map(mainRow)));"
    out = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                    text=True).stdout)
    assert "main as fetched 2h ago" in out[0] and "main as fetched 3h ago" in out[1]
    assert SIGNIN in out[2] and "as fetched" not in out[2]
    assert out[3].count(SIGNIN) == 1 and "as fetched" not in out[3]
    assert SIGNIN not in out[4] and "as fetched" not in out[4]
