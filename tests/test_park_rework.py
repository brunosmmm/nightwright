"""SPEC-0722: a person applies and undoes the park judge's `rework`. Temp config dir, data dir
and repo; a scripted runner plays the spec writer and reviewer."""
from pathlib import Path

import pytest
from click.testing import CliRunner

from test_park_judge import CID, REL, Runner, World, _commit, _git

from nightwright.agentic import close as CL
from nightwright.agentic import decisions as DEC
from nightwright.agentic import park_apply as PA
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic.runner import RunResult
from nightwright.cli import cli

pytestmark = pytest.mark.fast

SPEC = """---
id: SPEC-0001
title: "Feature"
status: accepted
owner: user
created: 2026-12-26
kind: feature
parent: none
---

## Context

c

## Goals / Non-goals

g

## Decision

d

## Design

e

## Acceptance criteria

- [ ] the file exists
- [ ] a real merge works
- [ ] the log names the file

## Test plan

- run the gates

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed.
"""
# the worktree spec at apply: the implementer ticked what it finished
TICKED = (SPEC.replace("status: accepted", "status: in-progress")
          .replace("- [ ] the file exists", "- [x] the file exists")
          .replace("- [ ] Test plan executed.", "- [x] Test plan executed."))
REWORK = {"choice": "rework", "reason": "AC2 cannot be run", "human": None,
          "acs": [{"ac": "AC2"}]}
NEW = "a merge of a temporary repo works"
MINOR = [{"severity": "minor", "title": "wording", "suggested_fix": "reword"}]
MAJOR = [{"severity": "major", "title": "weaker", "suggested_fix": "restore"}]


def proposed(text):
    return text.replace("status: in-progress", "status: proposed") \
        .replace("status: accepted", "status: proposed")


def reword(text):
    return proposed(text).replace("a real merge works", NEW)


def again(text):
    return reword(text).replace("## Design\n\ne", "## Design\n\ne, revised")


def write(change=reword):
    return ("spec_writer", change)


def review(verdict="approve", findings=()):
    return ("spec_reviewer", {"verdict": verdict, "size": "s", "tone": "cost-effective",
                              "rationale": f"{verdict} it", "findings": list(findings),
                              "suggested_splits": ["part"] if verdict == "split" else []})


class Scripted:
    detachable = False

    def __init__(self, world, steps):
        self.world, self.steps, self.requests = world, list(steps), []

    def run(self, req, **_kw):
        self.requests.append(req)
        persona, what = self.steps.pop(0)
        assert req.persona == persona
        verdict = what
        if persona == "spec_writer":
            path = self.world.wt / REL
            if what:
                path.write_text(what(path.read_text()))
            verdict = {"spec_path": REL, "title": "Feature"}
        return RunResult(exit_code=0, timed_out=False, interrupted=False, duration_s=1.0,
                         is_error=False, cost_usd=0.1, usage={}, session_id="s",
                         verdict=verdict, verdict_ok=True, result_text="", raw_path=None)


class W(World):
    def judged(self, *, rec=REWORK, spec=TICKED, **state):
        """A `spec_status` park with a recorded `rework` suggestion and the guard's copy."""
        _commit(self.wt, REL, spec)
        meta = {"id": "SPEC-0001", "rel_path": REL}
        cdir = store.campaign_dir(self.cfg, CID)
        cdir.mkdir(parents=True, exist_ok=True)
        assert not Q._replace_spec_at_open_snapshot(cdir, cdir / CL.SPEC_AT_OPEN, SPEC.encode(),
                                                    meta)
        self.park(spec=meta, **state)
        self.tick(Runner(rec))
        assert self.record()["status"] == "suggested", self.record()
        return self

    def play(self, *steps):
        runner = Scripted(self, steps)
        for _ in steps:
            self.tick(runner)
        assert not runner.steps
        return runner

    def apply(self, **kw):
        return PA.apply(self.cfg, CID, write=True, **kw)

    def undo(self, **kw):
        return PA.undo(self.cfg, CID, write=True, **kw)

    def spec(self):
        return (self.wt / REL).read_text()

    def guard(self):
        return (store.campaign_dir(self.cfg, CID) / CL.SPEC_AT_OPEN).read_text()

    def write_state(self, **fields):
        st = self.state()
        st.update(fields)
        store.write_state(self.cfg, CID, st)

    def snapshot(self):
        return (self.state(), store.read_ledger(self.cfg, CID), self.spec(), self.guard(),
                _git(self.wt, "rev-parse", "HEAD"), DEC.read(self.cfg, campaign=CID))

    def blocked(self, run=None, **kw):
        before = self.snapshot()
        with pytest.raises(PA.Blocked) as e:
            (run or self.apply)(**kw)
        assert self.snapshot() == before
        return e.value.codes

    def hold(self, resume_to="GATING"):
        Q._park(self.cfg, self.state(), "human", "stopped", resume_to)

    def parked(self):
        st = self.state()
        assert st["state"] == "PARKED", (st["state"], st.get("park"))
        return st["park"]

    def waive(self, by="human"):
        return Q.apply_waive_advisory(self.cfg, CID, by=by)

    def waive_refused(self, match, by="human"):
        before = self.snapshot()
        with pytest.raises(ValueError, match=match):
            self.waive(by)
        assert self.snapshot() == before


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    return W(tmp_path, monkeypatch)


def limit(world, findings=MINOR):
    world.judged()
    world.apply()
    world.play(write(), review("revise", findings), write(again), review("revise", findings))
    assert world.parked()["detail"] == "rework review limit reached"


# ---- apply ------------------------------------------------------------------------------------

def test_apply_enters_spec_writing_with_the_note(world):
    world.judged(cost={"cap_usd": 7}, counters={"loops": 2})
    before = world.snapshot()
    assert not PA.apply(world.cfg, CID)["written"]
    assert world.snapshot() == before
    got = world.apply()
    st = world.state()
    assert got["state"] == st["state"] == "SPEC_WRITING"
    assert st["cost"]["cap_usd"] == 7 and st["counters"]["loops"] == 2
    note, = st["pending_brief"]["human_notes"]
    assert note.startswith("Park judge (a model, not a person):")
    assert "AC2 cannot be run" in note and "old text: a real merge works" in note
    assert st["judge_rework"]["acs"] == ["AC2"] and st["judge_rework"]["reviews"] == 0
    cdir = store.campaign_dir(world.cfg, CID)
    assert (cdir / PA.REWORK_BEFORE).read_text() == TICKED
    assert (cdir / PA.REWORK_GUARD).read_text() == SPEC


def _base_file(name):
    return lambda w: _commit(w.root, f"docs/specs/{name}", "x\n")


@pytest.mark.parametrize("code,change", [
    ("spec_on_base", _base_file("0001-t.md")),
    ("spec_on_base", _base_file("0001-other-name.md")),
    ("rework_no_criteria", lambda w: w.write_state(judgements=[{**w.record(), "acs": []}])),
    ("rework_no_criteria", lambda w: w.write_state(
        judgements=[{**w.record(), "acs": [{"ac": "AC9"}]}])),
    ("spec_drifted", lambda w: _commit(w.wt, REL, w.spec() + "\nmore\n")),
    ("spec_drifted", lambda w: (store.campaign_dir(w.cfg, CID) / CL.SPEC_AT_OPEN)
     .write_text(SPEC + "tampered\n")),
    ("already_applied", lambda w: w.write_state(
        applied_judgements=[{"choice": "rework", "status": "undone"}])),
])
def test_each_blocker_changes_nothing(world, code, change):
    world.judged()
    change(world)
    assert code in world.blocked()


def test_only_a_person_applies(world):
    world.judged()
    assert world.blocked(by="conductor") == ["not_human", "mode", "not_listed"]


def test_a_change_under_the_lock_prevents_the_apply(world, monkeypatch):
    world.judged()
    plan = Q.plan_resume

    def changed(*args, **kw):
        _commit(world.root, "docs/specs/0001-t.md", "x\n")
        return plan(*args, **kw)
    monkeypatch.setattr(Q, "plan_resume", changed)
    with pytest.raises(PA.Blocked) as e:
        world.apply()
    assert e.value.codes == ["spec_on_base"]
    assert world.state()["state"] == "PARKED" and not world.state().get("judge_rework")


def test_resume_and_the_phase_pick_stay_in_the_spec_phase(world):
    world.judged()
    world.apply()
    world.hold("SPEC_WRITING")
    for to in ("IMPLEMENTING", "GATING", "CLOSING"):
        with pytest.raises(ValueError, match="not accepted"):
            Q.plan_resume(world.cfg, CID, to=to)
    assert Q.worktree_resume_state(world.state(), world.wt) == ("SPEC_WRITING", None)
    (world.wt / REL).write_text(proposed(TICKED))
    world.write_state(pending_brief=None)
    assert Q.worktree_resume_state(world.state(), world.wt) == ("SPEC_REVIEW", None)
    with pytest.raises(ValueError, match="worktree is dirty"):      # SPEC-0768
        Q.plan_resume(world.cfg, CID, to="SPEC_REVIEW")
    _commit(world.wt, REL, proposed(TICKED))
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, CID, to="SPEC_REVIEW"))
    assert world.state()["state"] == "SPEC_REVIEW"


# ---- review and accept ------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["spec", "idea"])
def test_an_approve_accepts_with_the_ticks_kept(world, kind):
    spec = TICKED
    extra = {}
    if kind == "idea":
        spec = TICKED.replace("kind: feature", "kind: feature\nsource_idea: IDEA-1")
        extra = {"kind": "idea", "idea": {"id": "IDEA-1"}}
    world.judged(spec=spec, **extra)
    # an earlier accept does not skip the review of a rework
    store.append_event(world.cfg, CID, "spec_accepted", {"spec_id": "SPEC-0001", "round": 1})
    world.apply()
    runner = world.play(write(), review())
    asked = runner.requests[-1].prompt
    for part in ("AC2 cannot be run", "a model's claim", "- AC2: a real merge works",
                 "-- [ ] a real merge works", f"+- [ ] {NEW}", "Report as `must_fix`"):
        assert part in asked, part
    st = world.state()
    assert st["state"] == "IMPLEMENTING" and "judge_rework" not in st, st.get("park")
    assert "- [x] the file exists" in world.spec() and "status: accepted" in world.spec()
    assert world.guard() == world.spec()
    assert CL._spec_at_open_trusted(world.cfg, st, store.campaign_dir(world.cfg, CID)
                                    / CL.SPEC_AT_OPEN)
    assert "AC2" in st["pending_brief"]["fix_brief"]
    entry, = PA.entries(st)
    assert set(entry["commits"]) == set(
        _git(world.wt, "rev-list", f"{entry['head']}..HEAD").split())


def test_the_second_writer_brief_holds_the_note_once(world):
    world.judged()
    world.apply()
    runner = world.play(write(), review("revise", MAJOR), write(again), review())
    second = runner.requests[2].prompt
    assert second.count("old text: a real merge works") == 1
    assert "Rewrite only those criteria" in second
    assert world.state()["state"] == "IMPLEMENTING"


@pytest.mark.parametrize("change,problem", [
    (reword, None),
    (lambda t: reword(t).replace("the log names the file", "the log names it"), "AC3"),
])
def test_an_approve_with_a_failed_check_or_must_fix_is_a_revise(world, change, problem):
    world.judged()
    world.apply()
    findings = [] if problem else [{"severity": "must_fix", "title": "weaker",
                                    "suggested_fix": "restore"}]
    world.play(write(change), review("approve", findings))
    st = world.state()
    assert st["state"] == "SPEC_WRITING" and st["judge_rework"]["reviews"] == 1
    titles = " ".join(f["title"] for f in st["pending_brief"]["must_fix"])
    assert (problem or "weaker") in titles
    assert world.guard() == SPEC
    assert store.read_ledger(world.cfg, CID, types=["spec_review"])[-1]["verdict"] == "revise"


def test_the_second_review_that_does_not_accept_parks_and_a_resume_allows_one_more(world):
    limit(world, MAJOR)
    park = world.parked()
    assert park["reason"] == "spec_review_exhausted" and park["resume_to"] == "SPEC_WRITING"
    assert world.state()["pending_brief"]["must_fix"]
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, CID))
    world.play(write(lambda t: proposed(t) + "\n"), review())
    assert world.state()["state"] == "IMPLEMENTING"


def test_a_split_parks(world):
    world.judged()
    world.apply()
    world.play(write(), review("split"))
    park = world.parked()
    assert park["reason"] == "spec_review_exhausted" and park["resume_to"] == "SPEC_WRITING"
    world.waive_refused("advisory")


def test_an_unchanged_rewrite_after_a_revise_parks_without_a_retry(world):
    world.judged()
    world.apply()
    world.play(write(), review("revise", MINOR), write(None))
    park = world.parked()
    assert park["reason"] == "spec_review_exhausted"
    assert park["detail"] == "the revision did not change the spec"
    assert world.waive()["state"]["state"] == "IMPLEMENTING"


def test_an_unchanged_first_write_parks_spec_write_failed(world):
    world.judged()
    world.apply()
    world.play(write(None), write(None))
    assert world.parked()["reason"] == "spec_write_failed"
    assert world.state()["judge_rework"]


# ---- the waiver -------------------------------------------------------------------------------

def test_a_person_waives_minor_findings_at_the_review_limit(world):
    limit(world)
    world.waive_refused("human only", by="conductor")
    with pytest.raises(ValueError, match="human only"):
        Q.plan_waive_advisory(world.cfg, CID)
    got = CliRunner().invoke(cli, ["queue", "waive-advisory", CID, "--by", "human", "--yes"],
                             catch_exceptions=False)
    assert got.exit_code == 0, got.output
    st = world.state()
    assert st["state"] == "IMPLEMENTING" and "judge_rework" not in st
    assert "status: accepted" in world.spec() and world.guard() == world.spec()
    assert "AC2" in st["pending_brief"]["fix_brief"]
    head = _git(world.wt, "rev-parse", "HEAD").strip()
    assert head in PA.entries(st)[0]["commits"]


def test_a_waiver_of_a_major_finding_is_refused(world):
    limit(world, MAJOR)
    world.waive_refused("major")


def test_a_waiver_that_fails_the_code_check_is_refused_before_any_write(world, monkeypatch):
    limit(world)
    monkeypatch.setattr(PA, "rework_problems", lambda *a, **kw: ["AC3 changed"])
    world.waive_refused("rework check failed")


# ---- the code check ---------------------------------------------------------------------------

RULES = [
    ("- [ ] the log names the file\n", "", "criteria"),
    ("the log names the file", "the log names it", "AC3"),
    ("- [x] the file exists", "- [ ] the file exists", "AC1"),
    ("a real merge works", "(post-merge) a real merge works", "gained"),
    ("- [ ] a real merge works", "- [x] a real merge works", "AC2 is newly ticked"),
    ("- [ ] the log names the file\n", "- [ ] the log names the file\n- [x] more\n",
     "AC4 is newly ticked"),
    ("- [ ] Acceptance criteria all met.\n", "", "box removed"),
    ("Acceptance criteria all met.", "Most criteria met.", "box removed, reworded"),
    ("- [ ] Acceptance criteria all met.", "- [x] Acceptance criteria all met.",
     "box newly ticked"),
    ("- [ ] Acceptance criteria all met.\n- [x] Test plan executed.",
     "- [x] Test plan executed.\n- [ ] Acceptance criteria all met.", "reworded or moved"),
]


@pytest.mark.parametrize("old,new,problem", RULES)
def test_each_rule(old, new, problem):
    after = TICKED.replace(old, new)
    assert after != TICKED
    for reviewed in (True, False):
        got = PA.rework_problems(TICKED, after, ["AC2"], reviewed=reviewed)
        assert any(problem in p for p in got), got


@pytest.mark.parametrize("reviewed", [True, False])
def test_a_reworded_named_criterion_loses_its_tick(reviewed):
    kept = TICKED.replace("the file exists", "the file is there")
    got = PA.rework_problems(TICKED, kept, ["AC1"], reviewed=reviewed)
    assert got == ["AC1 was reworded and is still ticked"]
    unticked = kept.replace("- [x] the file is there", "- [ ] the file is there")
    assert PA.rework_problems(TICKED, unticked, ["AC1"], reviewed=reviewed) == []


def test_the_test_plan_rule_needs_no_review():
    after = TICKED.replace("- run the gates", "- run nothing")
    assert PA.rework_problems(TICKED, after, ["AC2"], reviewed=True) == []
    assert PA.rework_problems(TICKED, after, ["AC2"], reviewed=False)
    assert PA.rework_problems(TICKED, reword(TICKED), ["AC2"], reviewed=False) == []
    appended = TICKED.replace("\n## Test plan", "- [ ] one more\n\n## Test plan")
    assert PA.rework_problems(TICKED, appended, ["AC2"], reviewed=False) == []


@pytest.mark.parametrize("old,new,problem", [*RULES, ("- run the gates", "- run nothing",
                                                     "Test plan")])
def test_each_accept_path_runs_the_check(world, old, new, problem):
    world.judged()
    world.apply()
    (world.wt / REL).write_text(world.spec().replace(old, new))
    st, reviewed_only = world.state(), problem == "Test plan"
    clf = {"target": "IMPLEMENTING", "left_advisory": [],
           "waived": [{"id": "spec_reviewer#0", "severity": "minor", "title": "wording"}]}
    # approve and waiver rest on a review of the file, so the Test plan is the reviewer's
    verdict = PA.rework_verdict(world.cfg, st, {"verdict": "approve", "findings": []})
    assert verdict["verdict"] == ("approve" if reviewed_only else "revise")
    if reviewed_only:
        Q._refuse_rework_waiver(world.cfg, st, clf, by="human")
    else:
        with pytest.raises(ValueError, match=problem):
            Q._refuse_rework_waiver(world.cfg, st, clf, by="human")
    got = []
    Q._finish_amend(world.cfg, st, {"path": REL},
                    lambda to, reason, park=None: got.append((to, park)))
    (to, park), = got
    assert to == "PARKED" and park["resume_to"] == "SPEC_WRITING"
    assert park["reason"] == "spec_review_exhausted" and problem in park["detail"]
    assert world.guard() == SPEC


# ---- undo -------------------------------------------------------------------------------------

@pytest.mark.parametrize("accepted", [False, True])
def test_a_full_undo_restores_the_spec_and_the_park(world, accepted):
    world.judged()
    parked = world.state()["park"]
    meta = world.state()["spec"]
    world.apply()
    if accepted:
        world.play(write(), review())
        world.hold("IMPLEMENTING")
    else:
        world.play(write(), review("revise", MAJOR))
        world.hold("SPEC_WRITING")
    got = world.undo()
    st = world.state()
    assert got["park"] == "spec_status" and st["park"] == parked, got
    assert world.spec() == TICKED and world.guard() == SPEC
    assert st["spec"]["sha256_at_open"] == meta["sha256_at_open"]
    assert "judge_rework" not in st and not st["pending_brief"]
    assert "spec_review" not in st and "admission" not in st
    assert PA.entries(st)[0]["status"] == "undone"
    assert [r["rule"] for r in DEC.read(world.cfg, campaign=CID)][-2:] == [
        "park_judge.apply.rework", "park_judge.undo"]
    kinds = [e["type"] for e in store.read_ledger(world.cfg, CID)]
    assert "judgement_applied" in kinds and "judgement_undone" in kinds
    assert "applied rework by human" in "\n".join(PA.lines(PA.listing(world.cfg, st)))


def test_undo_after_other_work_parks_judgement_undone(world):
    world.judged()
    world.apply()
    world.play(write(), review())
    _commit(world.wt, "work.py", "x = 1\n")
    world.hold()
    got = world.undo()
    assert got["park"] == "judgement_undone" and got["changed"] == ["work.py"]
    assert world.parked()["resume_to"] == "GATING" and world.spec() == TICKED


@pytest.mark.parametrize("tamper", [False, True])
@pytest.mark.parametrize("name", [PA.REWORK_BEFORE, PA.REWORK_GUARD])
def test_a_missing_or_changed_snapshot_blocks_the_undo(world, name, tamper):
    world.judged()
    world.apply()
    world.hold("SPEC_WRITING")
    path = store.campaign_dir(world.cfg, CID) / name
    if tamper:
        path.write_text(path.read_text() + "altered\n")
    else:
        path.unlink()
    assert world.blocked(world.undo) == ["snapshot_missing"]


def _edit_spec(w):
    (w.wt / REL).write_text(w.spec() + "\nmy note\n")


def _stage_a_file(w):
    (w.wt / "mine.txt").write_text("mine\n")
    _git(w.wt, "add", "mine.txt")


@pytest.mark.parametrize("change", [_edit_spec, _stage_a_file])
@pytest.mark.parametrize("under_lock", [False, True])
def test_uncommitted_work_blocks_the_undo(world, monkeypatch, change, under_lock):
    world.judged()
    world.apply()
    world.play(write(), review())
    world.hold()
    if under_lock:          # the change lands between the check and the write
        validate = DEC.validate_request

        def then_change(*args):
            change(world)
            return validate(*args)
        monkeypatch.setattr(DEC, "validate_request", then_change)
    else:
        change(world)
    state, head = world.state(), _git(world.wt, "rev-parse", "HEAD")
    with pytest.raises(PA.Blocked) as e:
        world.undo()
    assert e.value.codes == ["worktree_dirty"]
    assert world.state() == state and _git(world.wt, "rev-parse", "HEAD") == head
    assert _git(world.wt, "status", "--porcelain").strip()     # the work is still there
    if change is _edit_spec:
        assert "my note" in world.spec()


def test_apply_under_revise_pending_revises_is_reviewed_and_undo_restores_it(world):
    earlier = {"round": 1, "verdict": "revise", "sha": "abc"}
    world.judged(admission="revise_pending", spec_review=earlier)
    world.apply()
    runner = world.play(write(), review("revise", MAJOR))
    assert "Revise mode" in runner.requests[0].prompt
    assert world.state()["spec_review"] != earlier
    world.hold("SPEC_WRITING")
    world.undo()
    st = world.state()
    assert st["admission"] == "revise_pending" and st["spec_review"] == earlier


def test_an_approve_from_before_the_apply_does_not_skip_the_review(world, tmp_path):
    world.judged()
    rewritten = tmp_path / "rewritten.md"
    rewritten.write_text(reword(TICKED))
    store.append_event(world.cfg, CID, "spec_review", {
        "verdict": "approve", "spec_sha256": Q._spec_sha(rewritten), "round": 1,
        "counts": {}, "run_id": "000-spec_reviewer"})
    world.apply()
    world.play(write())
    assert Q._spec_sha(world.wt / REL) == Q._spec_sha(rewritten)
    world.play(review())            # fails unless the reviewer runs
    assert world.state()["state"] == "IMPLEMENTING"


def test_undo_after_handoff_only_records(world):
    world.judged()
    world.apply()
    world.play(write(), review())
    world.write_state(state="HANDED_OFF")
    head, spec = _git(world.wt, "rev-parse", "HEAD"), world.spec()
    got = world.undo()
    assert got["record_only"] and "PR" in got["manual_step"]
    assert _git(world.wt, "rev-parse", "HEAD") == head and world.spec() == spec


def test_an_accept_that_failed_after_its_commit_finishes_without_a_review(world, monkeypatch):
    world.judged()
    world.apply()
    world.play(write())
    replace = Q._replace_spec_at_open_snapshot
    monkeypatch.setattr(Q, "_replace_spec_at_open_snapshot", lambda *a: "disk full")
    world.play(review())
    assert world.parked()["resume_to"] == "SPEC_REVIEW"
    head = _git(world.wt, "rev-parse", "HEAD").strip()
    assert head in PA.entries(world.state())[0]["commits"]
    monkeypatch.setattr(Q, "_replace_spec_at_open_snapshot", replace)
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, CID))
    runner = Scripted(world, [])
    world.tick(runner)
    assert world.state()["state"] == "IMPLEMENTING" and not runner.requests


def test_undo_reruns_the_generated_files(world):
    _commit(world.root, ".nw/project.yaml",
            "schema: nw.project.v1\nproject: demo\nbase: main\n"
            "gates:\n  - {name: g, cmd: 'true', timeout_s: 30, required: true}\n"
            "merge:\n  policy: merge\n  regenerate:\n"
            f"    - {{path: gen.md, cmd: 'cp {REL} gen.md'}}\n")
    # SPEC-0775: a behind branch is rebased at the judgement's resume, which undo counts as a change
    _git(world.wt, "rebase", "-q", "main")
    world.judged()
    _commit(world.wt, "gen.md", TICKED)
    world.apply()
    world.play(write(), review())
    assert (world.wt / "gen.md").read_text() == world.spec()
    world.hold()
    assert world.undo()["park"] == "spec_status"
    assert (world.wt / "gen.md").read_text() == TICKED
    assert not _git(world.wt, "status", "--porcelain").strip()


def test_a_failing_regenerate_command_leaves_the_undo_undone(world):
    flag = world.tmp / "fail"
    _commit(world.root, ".nw/project.yaml",
            "schema: nw.project.v1\nproject: demo\nbase: main\n"
            "gates:\n  - {name: g, cmd: 'true', timeout_s: 30, required: true}\n"
            "merge:\n  policy: merge\n  regenerate:\n"
            f"    - {{path: gen.md, cmd: 'cp {REL} gen.md && test ! -e {flag}'}}\n")
    world.judged()
    _commit(world.wt, "gen.md", TICKED)
    world.apply()
    world.play(write(), review())
    world.hold()
    flag.touch()
    before = world.snapshot()
    with pytest.raises(ValueError, match="regenerate"):
        world.undo()
    assert world.snapshot() == before
    assert not _git(world.wt, "status", "--porcelain").strip()
    assert (world.wt / "gen.md").read_text() == world.spec()


def test_the_waiver_preview_refuses_a_person_where_the_write_would(world, monkeypatch):
    limit(world)
    world.waive()
    world.hold()
    monkeypatch.setattr(Q, "_waive_classification", lambda *a: {
        "kind": "waive", "target": "CLOSING", "waived": [], "left_advisory": []})
    with pytest.raises(ValueError, match="bad --by"):
        Q.plan_waive_advisory(world.cfg, CID, by="human")


def test_the_command_previews_a_rework(world):
    world.judged()
    got = CliRunner().invoke(cli, ["queue", "apply-judgement", CID], catch_exceptions=False)
    assert got.exit_code == 0 and "rework" in got.output and "SPEC_WRITING" in got.output


def test_the_conductor_skill_and_operate_describe_a_rework():
    root = Path(__file__).resolve().parents[1]
    skill = (root / "skills" / "nw-conduct" / "SKILL.md").read_text(encoding="utf-8")
    assert "A spec a person had reworked" in skill and "`--by human`" in skill
    operate = (root / "docs" / "product" / "loop" / "operate.md").read_text(encoding="utf-8")
    for command in ("apply-judgement", "waive-advisory <id> --by human", "undo-judgement"):
        assert command in operate
