"""SPEC-0775: a resume updates a parked campaign's branch before the state's own step."""
import json
from pathlib import Path

import pytest

import waits
from test_advisory_waiver import _commit_reviewed_draft, _spec_review_parked
from test_agentic_e2e import _git, _write, added, make_cfg, make_repo, script
from test_agentic_resolver import (APP_BRANCH, APP_MERGED, FAKE_CLAUDE, World, _adopt_until,
                                   _resolver_ends, _start_live, _verdict, gave_up, resolver)
from nightwright.agentic import mailbox as MB
from nightwright.agentic import queue as Q
from nightwright.agentic import restart as R
from nightwright.agentic import runproc as RP
from nightwright.agentic import store as S
from nightwright.agentic.runner import ClaudeRunner

pytestmark = pytest.mark.integration


@pytest.fixture
def setups(monkeypatch):
    """The counted `_run_worktree_setup`; set `fail` to make the next runs raise."""
    class Setups(list):
        fail = False

    calls = Setups()

    def run(pcfg, worktree):
        calls.append(str(worktree))
        if calls.fail:
            raise Q.GitError(["uv sync"], 1, "uv sync exited 1")
        return True

    monkeypatch.setattr(Q, "_run_worktree_setup", run)
    return calls


def _world(tmp_path, monkeypatch, *entries, setups=None, **kw):
    """An opened campaign in IMPLEMENTING; `setups` then counts only what follows the open."""
    w = World(tmp_path, monkeypatch, list(entries), **kw)
    w.open_and_conflict(main_edit=False)
    if setups is not None:
        setups.clear()
    w.wt = Path(w.st()["repo"]["worktree"])
    return w


def _commit(root, rel, text):
    _write(Path(root), rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", f"change {rel}")
    return _git(root, "rev-parse", "HEAD")


def _park(cfg, cid, target, reason="human"):
    Q._park(cfg, S.read_state(cfg, cid), reason, "x", target)


def _resume(cfg, cid, target, **kw):
    return Q.apply_resume(cfg, {"campaign": cid, "to": target, "by": "human"}, **kw)


def _park_resume(w, target="IMPLEMENTING", **kw):
    _park(w.cfg, w.cid, target)
    return _resume(w.cfg, w.cid, target, **kw)


def _planned(cfg, cid):
    st = S.read_state(cfg, cid)
    return Q.plan_step(st, Q._Ctx(cfg).profile(st), Q._Ctx(cfg).project(st))


def _update(w):
    """Run the `update` step alone, as the tick does."""
    ctx = Q._Ctx(w.cfg)
    st = w.st()
    Q._apply(ctx, st, Q._do_update(ctx, st))
    return w.st()


def _record(st):
    return st.get("base_update")


# ---- requesting ---------------------------------------------------------------------------

SIX = ("SPEC_WRITING", "SPEC_REVIEW", "IMPLEMENTING", "GATING", "REVIEWING",
       "DIVERGENCE_TRIAGE")                                     # the spec's list, literally


@pytest.mark.parametrize("target", SIX)
def test_a_resume_into_an_active_state_plans_the_update(tmp_path, monkeypatch, target):
    w = _world(tmp_path, monkeypatch)
    st = _park_resume(w, target)
    assert st["state"] == target
    assert _record(st) == {"from_head": w.head(), "resolve": None, "resolve_attempts": 0,
                           "resolve_failed": None, "resolve_last_verified": False}
    assert _planned(w.cfg, w.cid).kind == "update"


def test_a_resume_waiting_for_a_slot_keeps_the_record(tmp_path, monkeypatch, setups):
    w = _world(tmp_path, monkeypatch, setups=setups)
    _commit(w.repo, "upstream.txt", "base\n")
    st = _park_resume(w, busy=99, slots=1)
    assert st["state"] == "WAITING" and _record(st)
    w.tick()                                                    # a slot is free: admitted
    if _record(w.st()):
        assert _planned(w.cfg, w.cid).kind == "update"
        w.tick()
    assert w.st()["state"] == "IMPLEMENTING" and not _record(w.st())
    assert w.findings("campaign branch rebased onto main at resume")
    assert not w.ledger("run.start")                            # the update came first


def test_a_spec_review_waiver_requests_the_update(tmp_path, monkeypatch):
    cfg, cid, worktree, spec_rel = _spec_review_parked(
        tmp_path, monkeypatch, [{"severity": "nit", "title": "comma"}])
    monkeypatch.setattr(MB, "send", lambda *a, **k: None)
    _commit_reviewed_draft(cfg, cid, worktree, spec_rel)
    Q.apply_waive_advisory(cfg, cid, by="conductor")
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING" and _record(st)["from_head"]
    assert _planned(cfg, cid).kind == "update"


@pytest.mark.parametrize("target", ["CLOSING", "QUEUED"])
@pytest.mark.parametrize("stale", [False, True])
def test_close_and_queue_targets_set_and_keep_no_record(tmp_path, monkeypatch, target, stale):
    w = _world(tmp_path, monkeypatch)
    if stale:
        _park_resume(w)                                         # an earlier parked attempt
    assert not _record(_park_resume(w, target))


@pytest.mark.parametrize("kind", ["merge", "split", "revert", "red_fix", "no_checkout"])
def test_excluded_campaigns_set_no_record(tmp_path, monkeypatch, kind):
    w = _world(tmp_path, monkeypatch)
    st = w.st()
    if kind == "no_checkout":
        st["repo"]["worktree"] = str(tmp_path / "gone")
    else:
        st["kind"] = next(iter(Q.RM.RED_KINDS)) if kind == "red_fix" else kind
    Q._request_base_update(st, "IMPLEMENTING")
    assert not _record(st)


# ---- the update step ----------------------------------------------------------------------

def test_a_behind_branch_is_rebased_before_the_step(tmp_path, monkeypatch, setups):
    w = _world(tmp_path, monkeypatch, setups=setups)
    _commit(w.wt, "mine.txt", "campaign\n")
    before = w.head()
    base = _commit(w.repo, "upstream.txt", "base\n")
    _park_resume(w)
    w.tick()
    st = w.st()
    assert st["state"] == "IMPLEMENTING" and not _record(st)
    assert _git(w.wt, "log", "--format=%s", f"{base}..HEAD") == "change mine.txt"
    assert st["repo"]["head"] == w.head() != before
    assert st["repo"]["base_sha_at_open"] == base and len(setups) == 1
    f, = w.findings("campaign branch rebased onto main at resume")
    assert "1 commit(s) behind" in f["detail"] and before in f["detail"]
    assert w.head() in f["detail"]
    assert _planned(w.cfg, w.cid).kind == "implement"


def test_a_current_branch_is_left_alone(tmp_path, monkeypatch, setups):
    w = _world(tmp_path, monkeypatch, setups=setups)
    _commit(w.wt, "mine.txt", "campaign\n")
    (w.wt / "mine.txt").write_text("unfinished\n")
    before = w.head()
    _park_resume(w)
    st = _update(w)
    assert not _record(st) and w.head() == before and setups == []
    assert (w.wt / "mine.txt").read_text() == "unfinished\n"    # for the next implementer
    assert not w.findings("campaign branch rebased onto main at resume")


def test_leftover_changes_are_committed_and_untracked_files_kept(tmp_path, monkeypatch, setups):
    w = _world(tmp_path, monkeypatch)
    _commit(w.wt, "mine.txt", "campaign\n")
    (w.wt / "mine.txt").write_text("unfinished\n")
    (w.wt / "scratch.txt").write_text("notes\n")
    _commit(w.repo, "upstream.txt", "base\n")
    _park_resume(w)
    _update(w)
    message = f"nw({w.cid}): leftover changes before base update"
    assert message in _git(w.wt, "log", "--format=%s")
    assert [e["message"] for e in w.ledger("commit")] == [message]
    assert _git(w.wt, "status", "--porcelain") == "?? scratch.txt"
    assert (w.wt / "mine.txt").read_text() == "unfinished\n"


def test_a_pr_policy_campaign_lands_on_the_fetched_base(tmp_path, monkeypatch, setups):
    repo = make_repo(tmp_path, policy="pr", with_origin=True)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cid = added(cfg, monkeypatch)
    Q.tick(cfg)
    origin = str(tmp_path / "origin.git")
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-b", "main", origin, str(other))
    remote_head = _commit(other, "upstream.txt", "base\n")
    _git(other, "push", "-q", "origin", "main")
    _park(cfg, cid, "IMPLEMENTING")
    _resume(cfg, cid, "IMPLEMENTING")
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING" and st["repo"]["base_sha_at_open"] == remote_head
    assert _git(st["repo"]["worktree"], "rev-parse", "HEAD") == remote_head

    _git(repo, "remote", "set-url", "origin", str(tmp_path / "unreachable.git"))
    _park(cfg, cid, "GATING")
    _resume(cfg, cid, "GATING")
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "open_failed"
    assert st["park"]["resume_to"] == "GATING" and "cannot fetch" in st["park"]["detail"]


# ---- conflicts ----------------------------------------------------------------------------

def _conflicting(tmp_path, monkeypatch, *resolvers, **kw):
    w = _world(tmp_path, monkeypatch, *resolvers, **kw)
    _commit(w.wt, "src/app.py", APP_BRANCH)
    w.pre = w.head()
    w.main_conflict()
    _park_resume(w)
    return w


def _parked(w, reason):
    st = w.drive(lambda s: s["state"] == "PARKED", limit=8)
    assert st["park"]["reason"] == reason and st["park"]["resume_to"] == "IMPLEMENTING"
    assert w.head() == w.pre
    return st


def test_a_verified_resolution_continues_to_the_step(tmp_path, monkeypatch, setups):
    w = _conflicting(tmp_path, monkeypatch, resolver())
    setups.clear()
    w.tick()
    st = w.st()
    assert st["state"] == "IMPLEMENTING" and st["base_update"]["resolve"]["pre_head"] == w.pre
    assert not st.get("closing") and setups == []
    assert _planned(w.cfg, w.cid).kind == "resolve" and not R._parks(w.cfg, {**st, "state": "GATING"})
    w.tick()
    st = w.st()
    assert st["state"] == "IMPLEMENTING" and st["base_update"]["resolve_attempts"] == 1
    assert [e["type"] for e in w.ledger("rebase_resolved")] == ["rebase_resolved"]
    w.tick()
    st = w.st()
    assert not _record(st) and len(setups) == 1
    assert (w.wt / "src" / "app.py").read_text() == APP_MERGED
    assert st["repo"]["base_sha_at_open"] == _git(w.repo, "rev-parse", "main")


def test_resolver_opt_out_parks_rebase_conflict(tmp_path, monkeypatch, setups):
    w = _conflicting(tmp_path, monkeypatch, resolver_cfg="false")
    _parked(w, "rebase_conflict")
    assert w.run_ids() == []


def test_two_failed_runs_park_and_a_resume_resets_the_budget(tmp_path, monkeypatch, setups):
    w = _conflicting(tmp_path, monkeypatch, gave_up(), gave_up())
    st = _parked(w, "rebase_conflict")
    assert len(w.run_ids()) == 2 and "2 attempts" in st["park"]["detail"]
    from_head = st["base_update"]["from_head"]
    st = _resume(w.cfg, w.cid, "IMPLEMENTING")
    assert st["base_update"] == {"from_head": from_head, "resolve": None, "resolve_attempts": 0,
                                 "resolve_failed": None, "resolve_last_verified": False}


def test_spent_runs_with_a_verified_last_one_park_base_moving(tmp_path, monkeypatch, setups):
    w = _conflicting(tmp_path, monkeypatch)
    st = w.st()
    st["base_update"].update(resolve_attempts=Q.MAX_RESOLVE_RUNS, resolve_last_verified=True)
    S.write_state(w.cfg, w.cid, st)
    _parked(w, "base_moving")


def test_the_cost_cap_parks_the_resolver_in_the_state(tmp_path, monkeypatch, setups):
    prof = {"campaign_cap_usd": 2.0, "personas": {"implementer": {"max_budget_usd": 0.5},
                                                  "conflict_resolver": {"max_budget_usd": 2.5}}}
    w = _conflicting(tmp_path, monkeypatch, profile=prof, allowance=0)
    _parked(w, "cost_cap")
    assert w.run_ids() == []


def test_a_resolver_running_during_an_update_is_adopted(tmp_path, monkeypatch, setups):
    w = _conflicting_with_untracked(tmp_path, monkeypatch)
    w.tick()                                                    # dispatch
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "bin" / "claude").symlink_to(FAKE_CLAUDE)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.setattr(RP, "GRACE_S", 1.0)
    monkeypatch.setenv("NW_RUNPROC_GRACE_S", "1")
    release = tmp_path / "release-resolver"
    for key, value in {
            "RELEASE": str(release), "SLEEP_S": "120", "VERDICT": json.dumps(_verdict()),
            "PRE_SHELL": "git rebase $NW_REBASE_TARGET || true",
            "EDITS": json.dumps([{"path": "src/app.py", "write": APP_MERGED}]),
            "SHELL": "git add src/app.py && GIT_EDITOR=true git rebase --continue"}.items():
        monkeypatch.setenv(f"FAKE_CLAUDE_{key}", value)
    w.runner = ClaudeRunner()
    w.release = lambda: release.write_text("")
    w.pools = []
    w.at_work = lambda: (Q.git.rebase_in_progress(w.wt)
                         and (w.wt / "src" / "app.py").read_text() == APP_MERGED)
    try:
        _start_live(w)
        st = _adopt_until(w, lambda s: _resolver_ends(w))
        assert st["state"] == "IMPLEMENTING" and st["park"] is None     # not restored or parked
        assert len(w.ledger("rebase_resolved")) == 1 and len(w.run_ids()) == 1
        _assert_untracked(w)
    finally:
        w.release()
        for pool in w.pools:
            pool.detach_force()
            pool.shutdown()
        for d in S.runs_dir(w.cfg, w.cid).glob("*conflict_resolver"):
            RP.terminate_run(d)
            RP.terminate_run(d, kill=True)


UNTRACKED = {"notes.txt": "mine\n", "new/module.py": "x = 1\n"}


def _conflicting_with_untracked(tmp_path, monkeypatch, *resolvers):
    w = _world(tmp_path, monkeypatch, *resolvers)
    _commit(w.wt, "src/app.py", APP_BRANCH)
    w.pre = w.head()
    for rel, text in UNTRACKED.items():
        _write(w.wt, rel, text)
    w.main_conflict()
    _park_resume(w)
    return w


def _assert_untracked(w):
    for rel, text in UNTRACKED.items():
        assert (w.wt / rel).read_text() == text, rel
    assert not _git(w.wt, "log", "--format=%H", "--", *UNTRACKED)       # nobody committed them


def test_untracked_files_survive_a_verified_resolution(tmp_path, monkeypatch, setups):
    # the fake resolver runs `git add -A`: the files must be out of its way
    w = _conflicting_with_untracked(tmp_path, monkeypatch, resolver())
    w.drive(lambda s: not _record(s), limit=6)
    assert w.ledger("rebase_resolved") and (w.wt / "src" / "app.py").read_text() == APP_MERGED
    _assert_untracked(w)


@pytest.mark.parametrize("runs", [1, 2])
def test_untracked_files_survive_failed_resolutions(tmp_path, monkeypatch, setups, runs):
    w = _conflicting_with_untracked(tmp_path, monkeypatch, gave_up(), gave_up())
    w.tick()                                                    # dispatch
    for _ in range(runs):
        w.tick()
        _assert_untracked(w)
    st = w.st()
    assert st["state"] == ("PARKED" if runs == 2 else "IMPLEMENTING")
    assert w.head() == w.pre and not w.findings("untracked files were not put back")


def test_a_usage_pause_and_a_step_error_keep_the_state(tmp_path, monkeypatch, setups):
    w = _conflicting_with_untracked(tmp_path, monkeypatch, gave_up())
    w.tick()                                                    # dispatch
    with monkeypatch.context() as m:
        m.setattr(Q, "_usage_paused", lambda *a, **k: True)
        w.tick()
    st = w.st()
    assert st["state"] == "IMPLEMENTING" and st["base_update"]["resolve"]
    assert not st["base_update"]["resolve_attempts"]

    def broken(*a):
        raise Q.GitError(["git", "reset"], 1, "boom")

    monkeypatch.setattr(Q.git, "restore_branch", broken)
    w.tick()
    st = w.st()
    assert st["state"] == "PARKED" and st["park"]["resume_to"] == "IMPLEMENTING"
    assert "resolve step failed" in st["park"]["detail"] and st["base_update"]
    _assert_untracked(w)


def test_put_back_never_overwrites(tmp_path):
    wt, aside = tmp_path / "wt", tmp_path / "aside"
    _git(tmp_path, "init", "-q", str(wt))
    _write(wt, "a.txt", "old\n")
    _write(wt, "dir/b.txt", "b\n")
    (wt / "link").symlink_to("a.txt")
    Q.git.save_untracked(wt, aside)
    Q.git.clean_untracked(wt)
    _write(wt, "a.txt", "from the base\n")
    kept = Q.git.put_back_untracked(aside, wt)
    assert (wt / "a.txt").read_text() == "from the base\n"
    assert (wt / "dir" / "b.txt").read_text() == "b\n" and (wt / "link").is_symlink()
    assert [Path(k).read_text() for k in kept] == ["old\n"]


# ---- failures -----------------------------------------------------------------------------

def test_a_leftover_rebase_parks_and_is_not_aborted(tmp_path, monkeypatch, setups):
    w = _conflicting(tmp_path, monkeypatch)
    assert Q.git.git(w.wt, "rebase", "main", check=False).returncode
    _update(w)
    st = w.st()
    assert st["park"]["reason"] == "open_failed" and st["park"]["resume_to"] == "IMPLEMENTING"
    assert "unfinished rebase" in st["park"]["detail"] and Q.git.rebase_in_progress(w.wt)


@pytest.mark.parametrize("what", ["other_branch", "unmerged", "commit"])
def test_a_broken_checkout_or_failed_leftover_commit_parks(tmp_path, monkeypatch, setups, what):
    w = _conflicting(tmp_path, monkeypatch) if what == "unmerged" else _world(tmp_path, monkeypatch)
    if what == "other_branch":
        _commit(w.repo, "upstream.txt", "base\n")
        _park_resume(w)
        _git(w.wt, "checkout", "-q", "-b", "elsewhere")
        expect = "is not checked out"
    elif what == "unmerged":
        assert Q.git.git(w.wt, "merge", "main", check=False).returncode
        (w.wt / _git(w.wt, "rev-parse", "--git-path", "MERGE_HEAD")).unlink()
        expect = "unmerged files"
    else:
        _commit(w.wt, "mine.txt", "campaign\n")
        _commit(w.repo, "upstream.txt", "base\n")
        (w.wt / "mine.txt").write_text("unfinished\n")
        _park_resume(w)
        hook = w.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho refused by hook >&2\nexit 1\n")
        hook.chmod(0o755)
        expect = "refused by hook"
    head = w.head()
    st = _update(w)
    assert st["park"]["reason"] == "open_failed" and st["park"]["resume_to"] == "IMPLEMENTING"
    assert expect in st["park"]["detail"] and w.head() == head and _record(st)


def test_a_current_dirty_branch_is_not_regenerated(tmp_path, monkeypatch, setups):
    w = _world(tmp_path, monkeypatch, setups=setups)
    st = w.st()
    st["repo"]["base_sha_at_open"] = None                       # setup is still owed
    S.write_state(w.cfg, w.cid, st)
    _commit(w.wt, "mine.txt", "campaign\n")
    (w.wt / "mine.txt").write_text("unfinished\n")
    monkeypatch.setattr(Q.CL, "_regenerate_after_rebase",
                        lambda *a, **k: pytest.fail("regeneration on leftover changes"))
    head = w.head()
    _park_resume(w)
    st = _update(w)
    assert st["state"] == "IMPLEMENTING" and not _record(st) and len(setups) == 1
    assert st["repo"]["base_sha_at_open"] is None and w.head() == head
    assert (w.wt / "mine.txt").read_text() == "unfinished\n"


def test_an_older_snapshot_does_not_overwrite_the_record(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    snapshot = w.st()
    snapshot["base_update"] = None              # a run that started before the park and resume
    record = _record(_park_resume(w))
    ctx = Q._Ctx(w.cfg)
    Q._apply(ctx, snapshot, Q.StepResult(w.cid, Q.Step("implement", persona="implementer"),
                                         "IMPLEMENTING", error="boom"))
    st = w.st()
    assert st["state"] == "PARKED" and st["base_update"] == record


@pytest.mark.parametrize("what", ["setup", "regeneration"])
def test_a_failed_setup_or_regeneration_runs_again(tmp_path, monkeypatch, setups, what):
    w = _world(tmp_path, monkeypatch, setups=setups)
    broken = []
    if what == "setup":
        setups.fail = True
    else:
        monkeypatch.setattr(Q.CL, "_regenerate_after_rebase",
                            lambda *a, **k: "regenerate failed: boom" if broken else None)
        broken.append(True)
    base = _commit(w.repo, "upstream.txt", "base\n")
    _park_resume(w, "GATING")
    st = _update(w)
    assert st["park"]["reason"] == "open_failed" and st["park"]["resume_to"] == "GATING"
    assert st["repo"]["base_sha_at_open"] != base
    setups.fail = False
    broken.clear()
    _resume(w.cfg, w.cid, "GATING")
    st = _update(w)
    assert st["state"] == "GATING" and not _record(st) and len(setups) == 2
    assert st["repo"]["base_sha_at_open"] == base


def test_stop_and_restart_wait_for_a_running_update(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    _commit(w.repo, "upstream.txt", "base\n")
    _park_resume(w)

    class Lease:
        def __init__(self):
            self.info = {}

        def update_info(self, **kw):
            self.info.update(kw)

        def end_busy(self, prev):
            self.info["busy"] = prev

    lease, seen = Lease(), []
    monkeypatch.setattr(Q, "_run_worktree_setup",
                        lambda *a: seen.append(Q.close_guard({"busy": lease.info["busy"]})))
    ctx = Q._Ctx(w.cfg)
    ctx.lease = lease
    Q._do_update(ctx, w.st())
    busy, = seen
    assert busy["kind"] == "update"
    assert busy["budget_s"] == Q.events_settings(w.cfg)["open_budget_s"]
    assert lease.info["busy"] is None


# ---- review and gate ordering -------------------------------------------------------------

@pytest.mark.parametrize("how", ["behind", "hand_rebase", "unchanged"])
def test_a_changed_head_is_gated_before_the_review(tmp_path, monkeypatch, setups, how):
    w = _world(tmp_path, monkeypatch)
    _commit(w.wt, "mine.txt", "campaign\n")
    if how != "unchanged":
        _commit(w.repo, "upstream.txt", "base\n")
    if how == "hand_rebase":
        _park_resume(w, "REVIEWING")                            # an attempt that parked
        _park(w.cfg, w.cid, "REVIEWING")
        _git(w.wt, "rebase", "-q", "main")
        _resume(w.cfg, w.cid, "REVIEWING")
    else:
        _park_resume(w, "REVIEWING")
    st = _update(w)
    assert not _record(st)
    assert st["state"] == ("REVIEWING" if how == "unchanged" else "GATING")
    assert _planned(w.cfg, w.cid).kind == ("review" if how == "unchanged" else "gate")


def test_a_gating_campaign_awaiting_its_update_is_not_waiting_for_a_gate(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    st = _park_resume(w, "GATING")
    assert not Q._awaits_gate(st)
    assert Q._awaits_gate({**st, "base_update": None})
    st["gate_exclusive"] = {"entered_at": S.now_iso()}
    assert Q._exclusive_held(Q._Ctx(w.cfg), Q.StepPool(), [st]) == []
