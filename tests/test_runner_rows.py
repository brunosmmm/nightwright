"""SPEC-0902: the runner records its two routine rows, raises `runner_behind`, and a conductor
follower's reload that changes no skill is quiet."""
import datetime as dt
import io
import json
import os
import subprocess

import pytest

from nightwright.agentic import cli_scope as CS
from nightwright.agentic import codewatch as CW
from nightwright.agentic import decisions as DEC
from nightwright.agentic import events as E
from nightwright.agentic import lease as L
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet as QT
from nightwright.agentic import store

pytestmark = pytest.mark.fast

CID = "SPEC-0001-20261228-aaaa"
T = dt.datetime.now().astimezone().replace(microsecond=0)


@pytest.fixture
def cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {"lease_ttl_s": 120}, "specs_dir": str(tmp_path)}


def campaign(cfg, state="CLOSING", **extra):
    st = {"schema": "nw.campaign.v1", "id": CID, "state": state, "spec_id": "SPEC-0001",
          "project": "P", **extra}
    store.create_campaign(cfg, st)
    return st


def records(cfg, rule):
    return [r for r in DEC.read(cfg) if r["rule"] == rule]


def dispatches(cfg):
    DEC.record(cfg, kind="dispatch", rule="other", rationale="look", campaign=CID)
    DEC.record(cfg, kind="dispatch", rule="other", rationale="look at the queue")


def still_open(cfg):
    return [r["campaign"] for r in DEC.open_dispatches(DEC.read(cfg))]


# ---- the reconcile at a merge ---------------------------------------------------------------

def reconcile(monkeypatch, *findings):
    def ran(cfg, state, events, outcome):
        events.extend(("finding", {"severity": s, "title": t}) for s, t in findings)
    monkeypatch.setattr(Q, "_reconcile_merged_spec", ran)


@pytest.mark.parametrize("findings, state, outcome, clean", [
    ((), {}, "MERGED", True),
    ((("info", "idea reconcile: spec has no source_idea"),), {}, "MERGED", True),
    ((("minor", "idea reconcile failed"),), {}, "MERGED", False),
    ((("minor", "idea reconcile mismatch"),), {}, "MERGED", False),
    ((("info", "idea reconcile skipped: spec store is not this repo"),), {}, "MERGED", False),
    ((("info", "project idea reconcile waits for the merge"),), {}, "MERGED", False),
    ((), {}, "HANDED_OFF", False),
    ((), {"spec_id": None}, "MERGED", False),
    ((), {"kind": "split"}, "MERGED", False),
    ((), {"spec_id": "PROJ-0001"}, "MERGED", False),            # outbound: the conductor's
])
def test_only_a_clean_reconcile_is_recorded_as_one(cfg, monkeypatch, findings, state, outcome,
                                                   clean):
    reconcile(monkeypatch, *findings)
    st = {"id": CID, "spec_id": "SPEC-0001", **state}
    assert Q._reconcile_closed(cfg, st, [], outcome) is clean


def test_the_record_is_listed_in_reconciled_and_answers_no_dispatch(cfg):
    st = campaign(cfg)
    dispatches(cfg)
    Q._record_reconcile(cfg, st)
    rec, = records(cfg, "conductor_digest.reconcile")
    assert (rec["by"], rec["kind"], rec["campaign"]) == ("queue", "reconcile", CID)
    assert still_open(cfg) == [CID, None]
    digest = QT.Digest.load(cfg, "conductor")
    digest.add({"id": 1, "type": "merged", "campaign": CID, "data": {}})
    digest.add({"id": 2, "type": "merged", "campaign": "other", "data": {}})
    line = json.loads(digest.line(cfg=cfg))
    assert line["data"]["reconciled"] == [CID]
    assert f"reconciled={CID}" in E.summary_line(line)
    DEC.record(cfg, kind="no_action", rule="other", rationale="done", campaign=CID)
    assert still_open(cfg) == [None]                            # a conductor record closes


def test_a_failed_record_is_journalled_only(cfg, monkeypatch):
    def boom(*a, **k):
        raise ValueError("full")
    monkeypatch.setattr(DEC, "record", boom)
    Q._record_reconcile(cfg, {"id": CID, "spec_id": "SPEC-0001"})
    assert "decision_record_failed" in Q.runner_journal_path(cfg).read_text()


@pytest.mark.parametrize("clean", [True, False])
def test_the_sweep_records_after_the_lock(cfg, monkeypatch, clean):
    campaign(cfg, "HANDED_OFF")
    reconcile(monkeypatch, *(() if clean else (("minor", "idea reconcile failed"),)))
    for name in ("_release_idea_link", "_queue_split_children", "_queue_remainders",
                 "_transition"):
        monkeypatch.setattr(Q, name, lambda *a, **k: None)
    monkeypatch.setattr(Q.AD, "capture_followups", lambda *a, **k: None)
    Q._sweep_write(cfg, CID, {"action": "merge"},
                   {"merge_sha": "abc", "merged_at": T.isoformat()})
    assert len(records(cfg, "conductor_digest.reconcile")) == int(clean)


# ---- new code -------------------------------------------------------------------------------

def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c",
                           "user.name=t", *args], check=True, capture_output=True, text=True,
                          timeout=60).stdout.strip()


def commit(repo, path="src/nightwright/agentic/a.py"):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8") as f:
        f.write("# x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "c")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    git(root, "init", "-q")
    commit(root)
    return root


def start(cfg, repo, **kw):
    """Run the queue briefly; the lease info as its first tick saw it."""
    seen = []
    Q.run(cfg, code_root=repo, on_tick=lambda report: seen.append(L.read_lease(cfg)), **kw)
    return seen[0]


@pytest.mark.parametrize("path, recorded", [("src/nightwright/agentic/a.py", 1),
                                            ("src/nightwright/other.py", 0)])
def test_a_start_on_new_agentic_code_is_confirmed(cfg, repo, path, recorded):
    campaign(cfg, "MERGED")
    old = git(repo, "rev-parse", "HEAD")
    start(cfg, repo, once=True)
    assert records(cfg, "code_changed") == []
    dispatches(cfg)
    new = commit(repo, path)
    info = start(cfg, repo, once=True)
    assert len(records(cfg, "code_changed")) == recorded
    for rec in records(cfg, "code_changed"):
        assert (rec["by"], rec["kind"]) == ("queue", "no_action")
        assert old in rec["rationale"] and new in rec["rationale"]
    assert still_open(cfg) == [CID, None]
    assert info["reexec"] is False
    start(cfg, repo, once=True)                                 # the same code
    assert len(records(cfg, "code_changed")) == recorded


def test_a_failed_confirmation_record_is_journalled_only(cfg, repo, monkeypatch):
    old = git(repo, "rev-parse", "HEAD")

    def boom(*a, **k):
        raise ValueError("full")
    monkeypatch.setattr(DEC, "record", boom)
    Q._confirm_new_code(cfg, repo, old, commit(repo))
    assert "decision_record_failed" in Q.runner_journal_path(cfg).read_text()


def test_a_start_whose_diff_fails_confirms_nothing(cfg, repo):
    Q.journal(cfg, "start", argv=[], interval_s=1, code_sha="0" * 40)
    start(cfg, repo, once=True)
    assert records(cfg, "code_changed") == []


def test_a_failing_behind_check_breaks_no_sync(runner, repo, monkeypatch):
    def boom():
        raise OSError("no")
    monkeypatch.setattr(Q, "code_checkout", boom)
    assert runner.sync(0) == [] and runner.sync(700) == []


def test_a_reexecing_runner_says_so_in_its_lease(cfg, repo):
    info = start(cfg, repo, reexec=True, max_ticks=1)
    assert info["reexec"] is True and info["reexec_deferred"] is False


class Runner:
    """A held lease of a runner on the checkout's first commit."""

    def __init__(self, cfg, repo, monkeypatch):
        self.cfg, self.sha = cfg, git(repo, "rev-parse", "HEAD")
        monkeypatch.setattr(Q, "code_checkout", lambda: repo)
        self.lease = L.acquire(cfg)
        self.lease.update_info(code_sha=self.sha, reexec=True)

    def sync(self, seconds, heartbeat=True):
        now = T + dt.timedelta(seconds=seconds)
        if heartbeat:
            self.lease.update_info(heartbeat_at=store.now_iso(now))
        return [e for e in E.sync(self.cfg, now=now) if e["type"] == "runner_behind"]


@pytest.fixture
def runner(cfg, repo, monkeypatch):
    r = Runner(cfg, repo, monkeypatch)
    yield r
    r.lease.release()


def test_old_code_is_raised_once_per_running_sha_while_head_moves(runner, repo):
    assert runner.sync(0) == []
    commit(repo)
    assert runner.sync(10) == []
    commit(repo, "docs/x.md")
    assert runner.sync(300) == []
    head = commit(repo)
    assert runner.sync(610) == []                               # exactly 600 s
    ev, = runner.sync(611)
    assert ev["data"] == {"running_sha": runner.sha, "head_sha": head, "behind_s": 601}
    commit(repo)
    assert runner.sync(2000) == []
    assert "runner_behind" in CS.HEALTH_TYPES
    assert QT.RULES["runner_behind"] == "wake"


@pytest.mark.parametrize("info", [
    {"draining": {"reason": "code_changed", "since": T.isoformat()}},
    {"reexec_deferred": True}, {"reexec": False}, {"reexec": None}])
def test_a_drain_a_deferral_or_no_reexec_raises_nothing(runner, repo, info):
    commit(repo)
    assert runner.sync(0) == []
    runner.lease.update_info(**info)
    assert runner.sync(700) == []
    runner.lease.update_info(draining=None, reexec_deferred=False, reexec=True)
    assert runner.sync(701) == []                               # the clock was dropped
    assert len(runner.sync(1302)) == 1


def test_a_newer_running_sha_is_raised_again_on_its_own_clock(runner, repo):
    commit(repo)
    assert runner.sync(0) == []
    assert len(runner.sync(601)) == 1
    newer = commit(repo)                                        # the runner takes this one
    runner.lease.update_info(code_sha=newer)
    commit(repo)                                                # and falls behind again
    assert runner.sync(2000) == []
    assert runner.sync(2600) == []
    ev, = runner.sync(2601)
    assert ev["data"]["running_sha"] == newer and ev["data"]["behind_s"] == 601
    assert runner.sync(4000) == []


def test_a_lease_without_a_sha_uses_the_start_rows(runner, repo, monkeypatch):
    monkeypatch.setattr(Q, "_CODE_MEMO", {})
    Q.journal(runner.cfg, "start", argv=[], interval_s=1, code_sha=runner.sha)
    runner.lease.update_info(code_sha=None)
    commit(repo)
    assert runner.sync(0) == []
    ev, = runner.sync(601)
    assert ev["data"]["running_sha"] == runner.sha


def test_a_stale_lease_raises_nothing(runner, repo):
    commit(repo)
    assert runner.sync(0) == []
    assert runner.sync(700, heartbeat=False) == []


@pytest.mark.parametrize("case", ["other_path", "failed_diff"])
def test_no_agentic_difference_raises_nothing(runner, repo, case):
    if case == "failed_diff":
        runner.lease.update_info(code_sha="0" * 40)
    commit(repo, "src/nightwright/other.py" if case == "other_path" else "docs/y.md")
    assert runner.sync(0) == []
    assert runner.sync(700) == []


# ---- the quiet reload -------------------------------------------------------------------------

@pytest.mark.parametrize("change, quiet, printed", [
    ({"skills_changed": []}, True, False),
    ({"skills_changed": ["nw-conduct"]}, True, True),
    ({"skills_changed": [], "diff_failed": True}, True, True),
    ({"skills_changed": []}, False, True),
])
def test_only_a_reload_that_changes_nothing_is_silent(cfg, monkeypatch, change, quiet, printed):
    full = {"from_sha": "a" * 40, "to_sha": "b" * 40, "paths": [], **change}
    monkeypatch.setattr(CW.Watcher, "poll", lambda self, now: full)
    monkeypatch.setattr(CW, "safe_to_restart", lambda *a: True)
    out = io.StringIO()
    res = E.follow(cfg, "conductor", poll_s=0, out=out, code_root=None, quiet=quiet,
                   preflight=lambda: True)
    assert isinstance(res, E.Restart)
    os.close(res.fd)
    assert ("code_reloaded" in out.getvalue()) is printed
    if quiet:
        assert [r["action"] for r in QT.read_deliveries(cfg, "conductor")] == \
            ["wake" if printed else "hold"]
