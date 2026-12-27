"""SPEC-0768: a resume is refused when the campaign's worktree is half merged or dirty."""
import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from test_advisory_waiver import _reviewed, _spec_review_parked, waiver_world  # noqa: F401
from test_agentic_queue import opened  # noqa: F401  (fixture)
from test_agentic_queue_autopark import _due, _phantom, _step0a
from test_park_apply import IMPLEMENT, W
from test_park_judge import CID, World
from nightwright.agentic import decisions as DEC
from nightwright.agentic import park_apply as PA
from nightwright.agentic import queue as Q
from nightwright.agentic import restart as R
from nightwright.agentic import store
from nightwright.cli import cli

pytestmark = pytest.mark.fast

TARGETS = Q.RESUMABLE_STATES
DIRTY_REFUSED = ("SPEC_WRITING", "SPEC_REVIEW", "GATING", "REVIEWING", "CLOSING")
DIRTY_ALLOWED = ("IMPLEMENTING", "DIVERGENCE_TRIAGE", "QUEUED")


def _run(wt, *args):
    """git that may stop on a conflict."""
    return subprocess.run(["git", "-C", str(wt), *args], capture_output=True, text=True)


def _must(wt, *args):
    r = _run(wt, *args)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.strip()


def _put(wt, text, rel="f.txt"):
    (Path(wt) / rel).write_text(text)
    _must(wt, "add", rel)
    _must(wt, "commit", "-q", "-m", f"{rel} {text.strip()}")
    return _must(wt, "rev-parse", "HEAD")


def _diverge(wt, *texts):
    """`side` holds one commit per text on f.txt; HEAD holds a conflicting one."""
    _put(wt, "base\n")
    branch = _must(wt, "symbolic-ref", "--short", "HEAD")
    _must(wt, "checkout", "-q", "-b", "side")
    shas = [_put(wt, t) for t in texts]
    _must(wt, "checkout", "-q", branch)
    _put(wt, "ours\n")
    return shas


def _merge(wt):
    _diverge(wt, "theirs\n")
    assert _run(wt, "merge", "side").returncode


def _rebase(wt):
    _diverge(wt, "theirs\n")
    assert _run(wt, "rebase", "side").returncode


def _resolved_merge(wt):
    _merge(wt)
    (Path(wt) / "f.txt").write_text("both\n")
    _must(wt, "add", "f.txt")


def _cherry_pick(wt):
    shas = _diverge(wt, "theirs\n")
    assert _run(wt, "cherry-pick", shas[0]).returncode


def _revert(wt):
    first = _put(wt, "one\n")
    _put(wt, "two\n")
    assert _run(wt, "revert", "--no-edit", first).returncode


def _sequence(wt):
    shas = _diverge(wt, "theirs\n", "more\n")
    assert _run(wt, "cherry-pick", *shas).returncode
    (Path(wt) / "f.txt").write_text("both\n")
    _must(wt, "add", "f.txt")
    _must(wt, "commit", "-q", "-m", "resolved")        # only the sequencer is left


def _bisect(wt):
    _put(wt, "base\n")
    _must(wt, "bisect", "start")


def _stash_conflict(wt):
    """Unmerged files with no operation under way."""
    _put(wt, "base\n")
    (Path(wt) / "f.txt").write_text("stashed\n")
    _must(wt, "stash", "push", "-q")
    _put(wt, "ours\n")
    assert _run(wt, "stash", "apply").returncode


def _dirty(wt):
    _put(wt, "base\n")
    (Path(wt) / "f.txt").write_text("edited\n")


BROKEN = {"merge": _merge, "rebase": _rebase, "resolved_merge": _resolved_merge,
          "cherry-pick": _cherry_pick, "revert": _revert, "sequence": _sequence,
          "bisect": _bisect, "unmerged": _stash_conflict}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    w = World(tmp_path, monkeypatch)
    w.park("human")
    return w


def _tree(wt):
    wt = Path(wt)
    return (_must(wt, "rev-parse", "HEAD"), _must(wt, "ls-files", "-s"),
            _must(wt, "status", "--porcelain"),
            (wt / "f.txt").read_text() if (wt / "f.txt").exists() else None)


def _snapshot(cfg, cid, wt):
    return (store.read_state(cfg, cid), store.read_ledger(cfg, cid),
            DEC.read(cfg, campaign=cid), _tree(wt))


def _resume(target, *extra):
    return CliRunner().invoke(cli, ["queue", "resume", CID, "--to", target, *extra])


def _refused(w, target, *names):
    before = _snapshot(w.cfg, CID, w.wt)
    for extra in ((), ("--yes",)):
        r = _resume(target, *extra)
        assert r.exit_code != 0, r.output
        said = "".join(r.output.split())                   # the console wraps long lines
        for name in (str(w.wt), *names):
            assert "".join(name.split()) in said, r.output
    with pytest.raises(ValueError):
        Q.apply_resume(w.cfg, {"campaign": CID, "to": target, "by": "human"})
    assert _snapshot(w.cfg, CID, w.wt) == before


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("kind", ["merge", "rebase"])
def test_a_conflicted_merge_or_rebase_refuses_every_target(world, kind, target):
    BROKEN[kind](world.wt)
    _refused(world, target, "f.txt", f"unfinished {kind}", "finish or abort the operation")


@pytest.mark.parametrize("kind,name", [
    ("resolved_merge", "unfinished merge"), ("cherry-pick", "unfinished cherry-pick"),
    ("revert", "unfinished revert"), ("sequence", "unfinished sequence"),
    ("bisect", "unfinished bisect"), ("unmerged", "unmerged files")])
def test_every_unfinished_operation_refuses(world, kind, name):
    BROKEN[kind](world.wt)
    more = ("f.txt", "resolve and commit them, or discard them") if kind == "unmerged" else ()
    _refused(world, "IMPLEMENTING", name, *more)


@pytest.mark.parametrize("target", DIRTY_REFUSED)
def test_uncommitted_changes_refuse_a_target_that_would_not_take_them_up(world, target):
    _dirty(world.wt)
    _refused(world, target, "f.txt", "commit or discard", "resume to IMPLEMENTING")


def _resumes(w, target):
    tree = _tree(w.wt) if (w.wt / ".git").exists() else None
    r = _resume(target)
    assert r.exit_code == 0, r.output
    r = _resume(target, "--yes")
    assert r.exit_code == 0, r.output
    assert store.read_state(w.cfg, CID)["state"] != "PARKED"
    if tree:
        assert _tree(w.wt) == tree


@pytest.mark.parametrize("target", DIRTY_ALLOWED)
def test_uncommitted_changes_do_not_refuse_a_target_that_takes_them_up(world, target):
    _dirty(world.wt)
    _resumes(world, target)


@pytest.mark.parametrize("tree", ["clean", "untracked", "missing"])
def test_clean_untracked_only_and_missing_checkout_resume(world, tree):
    if tree == "untracked":
        (world.wt / "new.txt").write_text("x\n")
    elif tree == "missing":
        world.wt.rename(world.tmp / "gone")
    _resumes(world, "CLOSING")


def test_a_failing_git_command_refuses_with_its_output(world):
    (world.wt / ".git").write_text("gitdir: /nonexistent\n")
    with pytest.raises(ValueError, match="cannot tell whether the worktree(?s:.*)does not point to a valid repository"):
        Q.plan_resume(world.cfg, CID)


@pytest.mark.parametrize("when", ["before_apply", "before_the_lock"])
def test_a_tree_that_breaks_after_the_plan_is_refused(world, monkeypatch, when):
    plan = Q.plan_resume(world.cfg, CID, to="CLOSING")
    called = []
    plan["under_lock"] = called.append
    plan["decision"] = DEC.validate_request("resume", "parked.human_decision", "why", "conductor")
    plan["by"] = "conductor"
    if when == "before_apply":
        _dirty(world.wt)
    else:
        monkeypatch.setattr(Q, "_write_decision", lambda *a: _dirty(world.wt))
    with pytest.raises(ValueError, match="worktree is dirty"):
        Q.apply_resume(world.cfg, plan)
    assert not called and not DEC.read(world.cfg, campaign=CID)
    assert store.read_state(world.cfg, CID)["state"] == "PARKED"


# ---- waivers -----------------------------------------------------------------------------------

def _waiver_refused(cfg, cid, wt, match):
    before = _snapshot(cfg, cid, wt)
    for call in (Q.plan_waive_advisory, Q.apply_waive_advisory):
        with pytest.raises(ValueError, match=match):
            call(cfg, cid)
    assert _snapshot(cfg, cid, wt) == before


@pytest.mark.parametrize("break_it,match", [(_merge, "unfinished merge(?s:.*)f.txt"),
                                            (_bisect, "unfinished bisect"),
                                            (_dirty, "worktree is dirty(?s:.*)f.txt")])
def test_an_advisory_waiver_on_a_blocked_worktree_writes_nothing(waiver_world, break_it, match):
    cfg, cid, wt, _rel, _cap = waiver_world
    break_it(wt)
    _reviewed(cfg, cid)                         # HEAD is the reviewed commit: still a waive
    _waiver_refused(cfg, cid, wt, match)


@pytest.mark.parametrize("break_it,match", [(_merge, "unfinished merge(?s:.*)f.txt"),
                                            (_bisect, "unfinished bisect")])
def test_a_spec_review_waiver_on_a_blocked_worktree_writes_nothing(tmp_path, monkeypatch,
                                                                   break_it, match):
    cfg, cid, wt, _rel = _spec_review_parked(tmp_path, monkeypatch,
                                             [{"severity": "nit", "title": "comma"}])
    break_it(wt)
    _waiver_refused(cfg, cid, wt, match)


# ---- park judge --------------------------------------------------------------------------------

def test_a_refused_park_judge_apply_records_no_applied_judgement(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    w = W(tmp_path, monkeypatch).judged(IMPLEMENT)
    _must(w.wt, "bisect", "start")           # a clean tree: `apply_blockers` does not see it
    before = w.snapshot()
    with pytest.raises(ValueError, match="unfinished bisect"):
        w.apply()
    assert w.snapshot() == before and not w.state().get("applied_judgements")


# ---- the queue's own resumes -------------------------------------------------------------------

def _journaled(cfg, kind):
    lines = Q.runner_journal_path(cfg).read_text().splitlines()
    return [r for r in map(json.loads, lines) if r["kind"] == kind]


def test_a_refused_scheduled_resume_stays_parked(opened):
    cfg, cid, _ctx = opened
    st = store.read_state(cfg, cid)
    st["cost"].update(total_usd=8.0, cap_usd=10.0)
    store.write_state(cfg, cid, st)
    _phantom(cfg, cid)
    Q._park_row(cfg, store.read_state(cfg, cid),
                Q.Step("park", reason="cost_cap", budget=4.0, resume_to="IMPLEMENTING"))
    assert store.read_state(cfg, cid)["park"]["auto"]
    _merge(store.read_state(cfg, cid)["repo"]["worktree"])
    _due(cfg, cid)
    report, resumed = _step0a(cfg)
    st = store.read_state(cfg, cid)
    assert st["state"] == "PARKED" and "auto" not in st["park"] and not resumed
    failed = store.read_ledger(cfg, cid, types=["auto_resume_failed"])
    assert "unfinished merge" in failed[-1]["error"]


def test_a_refused_cost_policy_resume_stays_parked(opened, cost_policy_on):
    cfg, cid, ctx = opened
    st = store.read_state(cfg, cid)
    base = float(ctx.profile(st)["campaign_cap_usd"])
    st["cost"].update(total_usd=base - 1.0, cap_usd=base)
    store.write_state(cfg, cid, st)
    Q._park(cfg, store.read_state(cfg, cid), "cost_cap", "d", "IMPLEMENTING", auto_ok=False)
    _merge(st["repo"]["worktree"])
    report, resumed = _step0a(cfg)
    assert store.read_state(cfg, cid)["state"] == "PARKED" and not resumed
    assert "unfinished merge" in _journaled(cfg, "cost_policy_resume_failed")[-1]["error"]
    assert not [r for r in DEC.read(cfg, campaign=cid) if r.get("kind") == "resume"]


def test_a_refused_config_recovery_stays_parked(opened):
    cfg, cid, _ctx = opened
    Q._park(cfg, store.read_state(cfg, cid), "config_invalid", "d", "GATING")
    _dirty(store.read_state(cfg, cid)["repo"]["worktree"])
    Q.tick(cfg)
    assert store.read_state(cfg, cid)["state"] == "PARKED"
    assert "worktree is dirty" in _journaled(cfg, "config_resume_refused")[-1]["error"]


def test_a_refused_restart_resume_stays_parked(world):
    st = store.read_state(world.cfg, CID)
    st["park"] = {"reason": "restart", "resume_to": "CLOSING", "restart_id": "R-1"}
    store.write_state(world.cfg, CID, st)
    _merge(world.wt)
    plan = {"id": "R-1", "targets": [{"campaign": CID}]}
    R._resume(world.cfg, plan, by="human")
    assert store.read_state(world.cfg, CID)["state"] == "PARKED" and plan["resumed"] == []
    R._resume(world.cfg, plan, by="human")                  # `--continue`: recorded once
    assert [(s["campaign"], s["refused"]) for s in plan["skipped"]] == [(CID, True)]
    assert len(_journaled(world.cfg, "restart_resume_refused")) == 1
    notes = [e["text"] for e in store.read_ledger(world.cfg, CID, types=["note"])
             if "left parked" in e["text"]]
    assert len(notes) == 1 and "unfinished merge" in notes[0]
    assert store.read_state(world.cfg, CID)["park"]["detail"] == notes[0]
    _must(world.wt, "merge", "--abort")
    R._resume(world.cfg, plan, by="human")
    assert store.read_state(world.cfg, CID)["state"] == "CLOSING" and plan["skipped"] == []


def test_the_restart_command_prints_a_campaign_it_left_parked(world, monkeypatch):
    st = store.read_state(world.cfg, CID)
    st.update(state="GATING", park=None, created_at="2026-01-01T00:00:00+00:00")
    store.write_state(world.cfg, CID, st)
    _dirty(world.wt)
    monkeypatch.setattr(R, "_start", lambda cfg, plan, **kw: plan.update(
        start={"started": True, "pid": 1, "log": "x.log"}))
    r = CliRunner().invoke(cli, ["queue", "restart", "--yes"])
    assert r.exit_code == 0, r.output
    said = "".join(r.output.split())
    assert "✓restart" not in said, r.output
    for part in ("left parked 1", f"left parked {CID}", "worktree is dirty", "f.txt",
                 f"nw queue resume {CID}"):
        assert "".join(part.split()) in said, r.output


def test_the_conduct_skill_states_the_refused_resume_rule():
    text = (Path(__file__).resolve().parents[1] / "skills/nw-conduct/SKILL.md").read_text()
    start = text.index("**A refused resume (SPEC-0768).**")
    said = " ".join(text[start:].split("\n\n", 1)[0].split())
    for rule in ("Do not retry it as it is",
                 "Send the worktree repair (finish or abort the operation, commit or discard the "
                 "changes) to a sub-agent, then resume.",
                 "Where only tracked changes block, you may resume to `IMPLEMENTING` instead, if "
                 "the park allows that target."):
        assert rule in said
