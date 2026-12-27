"""SPEC-0719: a person applies and undoes the park judge's `implement` and `defer`. Temp config
dir, data dir and repo; the persona runner is the park judge's recording stub."""
import json

import pytest
from click.testing import CliRunner

from test_park_judge import CID, DEFER, REL, Runner, World, _commit, _git

from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import gitops as G
from nightwright.agentic import park_apply as PA
from nightwright.agentic import park_judge as PJ
from nightwright.agentic import personas as PS
from nightwright.agentic import profiles as PR
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.cli import cli

pytestmark = pytest.mark.fast

MARKED = """---
id: SPEC-0001
title: "Feature"
status: in-progress
owner: t
created: 2026-12-26
source_idea: none
parent: none
---

## Context

c

## Decision

d

## Acceptance criteria

- [x] the file exists
- [ ] (post-merge) a real merge works. Check: watch the next merge

## Test plan

- run the gates

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed.
"""
PLAIN = MARKED.replace("(post-merge) ", "")
IMPLEMENT = {"choice": "implement", "reason": "the check can run now", "human": None,
             "acs": [{"ac": "AC2"}]}


class W(World):
    def judged(self, verdict=DEFER, text=None, **state):
        """A `spec_status` park with a recorded suggestion."""
        text = text or (PLAIN if verdict is IMPLEMENT else MARKED)
        _commit(self.wt, REL, text)
        self.park(**state)
        self.tick(Runner(verdict))
        assert self.record()["status"] == "suggested", self.record()
        return self

    def write(self, **fields):
        st = self.state()
        st.update(fields)
        store.write_state(self.cfg, CID, st)

    def spec(self):
        return (self.wt / REL).read_text()

    def snapshot(self):
        return (self.state(), store.read_ledger(self.cfg, CID), self.spec(),
                _git(self.wt, "rev-parse", "HEAD"), DEC.read(self.cfg, campaign=CID))

    def apply(self, **kw):
        return PA.apply(self.cfg, CID, write=True, **kw)

    def undo(self, **kw):
        return PA.undo(self.cfg, CID, write=True, **kw)

    def blocked(self, run=None, **kw):
        before = self.snapshot()
        with pytest.raises(PA.Blocked) as e:
            (run or self.apply)(**kw)
        assert self.snapshot() == before
        return e.value.codes

    def close_records(self):
        """What the close writes before `spec_dod`, without merging."""
        events = []
        AD.recompute(self.cfg, self.state(), self.wt, REL, [], None, events)

    def repark(self, reason="human"):
        st = self.state()
        Q._park(self.cfg, st, reason, "stopped", "CLOSING")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    return W(tmp_path, monkeypatch)


def _nw(*args):
    return CliRunner().invoke(cli, ["queue", *args], catch_exceptions=False)


# ---- nothing without a person -----------------------------------------------------------------

@pytest.mark.parametrize("mode", ["off", "suggest"])
def test_a_tick_applies_nothing_and_the_conductor_is_blocked(world, mode):
    world.judged()
    world.configure({"mode": mode})
    runner = world.tick(Runner())
    world.tick(runner)
    assert world.state()["state"] == "PARKED" and not PA.entries(world.state())
    assert world.blocked(by="conductor") == ["not_human", "mode", "not_listed"]
    world.apply()
    world.repark()
    assert world.blocked(world.undo, by="conductor") == ["not_human"]
    for args in (["apply-judgement"], ["undo-judgement"]):
        got = _nw(*args, CID, "--by", "conductor", "--yes")
        assert got.exit_code == 1 and "not_human" in got.output


def test_an_env_address_that_is_not_human_is_blocked(world, monkeypatch):
    world.judged()
    monkeypatch.setenv("NW_MAILBOX_ADDR", "conductor")
    got = _nw("apply-judgement", CID, "--yes")
    assert got.exit_code == 1 and "not_human" in got.output


# ---- the apply check --------------------------------------------------------------------------

def _set_record(**fields):
    def change(w):
        st = w.state()
        st["judgements"][-1].update(fields)
        store.write_state(w.cfg, CID, st)
    return change


def _set_park(**fields):
    def change(w):
        w.write(park={**w.state()["park"], **fields})
    return change


def _dirty(w):
    (w.wt / ".nw" / "project.yaml").write_text("changed\n")


def _escalate(w):
    st = w.state()
    ESC.apply_escalate(w.cfg, ESC.plan_escalate(w.cfg, CID, question="q?"))
    w.write(judgements=st["judgements"])


BLOCKERS = [
    ("not_suggested", _set_record(status="refused")),
    ("not_suggested", lambda w: w.write(judgements=[])),
    ("choice_unsupported", _set_record(choice="escalate")),
    ("human_choice", _set_record(human={"topic": "scope"})),
    ("stale", _set_park(detail="another failure")),
    ("stale", lambda w: _commit(w.wt, REL, w.spec() + "\nmore\n")),
    ("stale", lambda w: w.write(last_gate={"gate_seq": 9, "ok": True})),
    ("stale", lambda w: w.write(last_review={"loop": 1, "verdicts": {"r": {"run": "9"}}})),
    ("held", lambda w: w.write(park_requested={"reason": "human", "by": "human"})),
    ("escalation_open", _escalate),
    ("red_base", _set_park(red_main="e1")),
    ("red_base", lambda w: w.write(kind="fixforward")),
    ("campaign_kind", lambda w: w.write(kind="merge")),
    ("worktree_dirty", _dirty),
    ("already_applied", lambda w: w.write(applied_judgements=[
        {"choice": "defer", "status": "undone"}])),
]


@pytest.mark.parametrize("code,change", BLOCKERS)
def test_each_blocker_blocks_and_changes_nothing(world, code, change):
    world.judged()
    change(world)
    assert code in world.blocked()


@pytest.mark.parametrize("code,verdict,old,new", [
    ("defer_unmarked", DEFER, "(post-merge) ", ""),
    ("defer_not_recordable", DEFER, "- [x] Test plan executed.", "- [ ] Test plan executed."),
    ("implement_post_merge_only", IMPLEMENT, "- [ ] a real", "- [ ] (post-merge) a real"),
])
def test_the_criteria_rows(world, code, verdict, old, new):
    text = (PLAIN if verdict is IMPLEMENT else MARKED).replace(old, new)
    world.judged(verdict, text)
    assert code in world.blocked()


@pytest.mark.parametrize("change,says", [
    # SPEC-0768: the worktree check under the lock comes before the blockers
    (lambda w: (w.wt / REL).write_text(w.spec() + "\nedited\n"), "worktree is dirty"),
    (lambda w: w.repark("spec_status"), "stale"),
    (lambda w: w.write(last_gate={"gate_seq": 9, "ok": True}), "stale"),
])
def test_a_change_between_check_and_write_prevents_the_apply(world, monkeypatch, change, says):
    world.judged()
    write, after = Q._write_decision, []

    def during(cfg, cid, request):                  # the last step before the item lock
        write(cfg, cid, request)
        change(world)
        after.append(world.snapshot())

    monkeypatch.setattr(Q, "_write_decision", during)
    with pytest.raises(ValueError, match=says):
        world.apply()
    assert [world.snapshot()] == after              # state, ledger, spec, HEAD, decisions
    assert DEC.read(world.cfg, campaign=CID) == []
    st = world.state()
    assert st["state"] == "PARKED" and not PA.entries(st) and "judge_defer" not in st


def test_a_change_between_check_and_write_prevents_the_undo(world, monkeypatch):
    world.judged()
    world.apply()
    world.repark()
    validate, after = DEC.validate_request, []

    def during(*args):                              # called between the check and the lock
        monkeypatch.setattr(DEC, "validate_request", validate)
        request = validate(*args)
        world.write(state="CLOSING")
        after.append(world.snapshot())
        return request

    monkeypatch.setattr(DEC, "validate_request", during)
    with pytest.raises(PA.Blocked) as e:
        world.undo()
    assert e.value.codes == ["active"] and [world.snapshot()] == after
    assert [d["rule"] for d in DEC.read(world.cfg, campaign=CID)] == ["park_judge.apply.defer"]
    assert PA.entries(world.state())[0]["status"] == "applied"


def test_a_failed_undo_commit_leaves_no_undo_record(world, monkeypatch):
    world.judged()
    world.apply()
    world.close_records()
    world.repark()

    def fail(*_a, **_kw):
        raise G.GitError(["git", "commit"], 1, "commit failed")

    monkeypatch.setattr(AD, "_commit", fail)
    with pytest.raises(G.GitError):
        world.undo()
    assert [d["rule"] for d in DEC.read(world.cfg, campaign=CID)
            if d["rule"].startswith("park_judge.")] == ["park_judge.apply.defer"]
    assert PA.entries(world.state())[0]["status"] == "applied"


# ---- the actions ------------------------------------------------------------------------------

def test_previews_write_nothing(world):
    world.judged()
    before = world.snapshot()
    got = _nw("apply-judgement", CID)
    assert got.exit_code == 0 and "would apply defer" in got.output
    assert PJ.ASSERTION in got.output and world.snapshot() == before
    world.apply()
    world.repark()
    before = world.snapshot()
    got = _nw("undo-judgement", CID)
    assert got.exit_code == 0 and "would undo defer" in got.output and world.snapshot() == before


def test_defer_reaches_close_with_the_setting_off(world):
    world.judged()
    assert not AD.effective(world.cfg, "demo")[0]["accept_postmerge"]
    assert _nw("apply-judgement", CID, "--yes").exit_code == 0
    st = world.state()
    assert st["state"] == "CLOSING" and st["judge_defer"]["sha256"]
    world.tick(Runner())
    st = world.state()
    assert st["state"] == "MERGED", st.get("park")
    [record] = st["deferrals"]
    assert record["key"] == "AC2" and record["how_to_check"] == "watch the next merge"
    assert record["idea_id"], record
    merged = (world.root / REL).read_text()
    assert f"- AC2 — pending — {CID} — watch the next merge" in merged
    assert "- [ ] (post-merge)" in merged and "status: done" in merged
    [logged] = [d for d in DEC.read(world.cfg, campaign=CID) if d["rule"] == "close.postmerge"]
    assert "undo-judgement" in logged["rationale"]


def test_the_grant_covers_only_the_criteria_it_named(world):
    world.judged()
    world.apply()
    assert AD.accept_on(world.cfg, world.state())
    for extra in ("- [ ] unmarked\n", "- [ ] (post-merge) new one. Check: look\n"):
        (world.wt / REL).write_text(MARKED.replace("\n## Test plan", f"{extra}\n## Test plan"))
        assert not AD.accept_on(world.cfg, world.state())
        world.close_records()
        assert not world.state().get("deferrals")


def test_a_grant_marks_the_review_and_tells_the_personas(world):
    world.judged()

    def marked():
        [entry] = AD.mark_postmerge(world.cfg, world.state(), [{"ac": "AC2", "met": False}])
        return entry.get("post_merge", False)

    def told(persona):
        req = PS.build_request(world.cfg, PR.resolve_profile(world.cfg, "balanced"),
                               P.load_project_config(world.root / ".nw" / "project.yaml"),
                               world.state(), persona, run_dir=world.tmp / "runs" / persona)
        return AD.PROMPT_NOTE in req.prompt

    personas = ("implementer", "conformance_reviewer")
    assert not marked() and not any(map(told, personas))
    world.apply()
    assert not AD.effective(world.cfg, "demo")[0]["accept_postmerge"]
    assert marked() and all(map(told, personas))


def test_implement_enters_implementing_with_the_note(world):
    world.judged(IMPLEMENT, cost={"cap_usd": 7.0}, counters={"loops": 2, "review_rounds": 3})
    before, text = world.state(), world.spec()
    world.apply()
    st = world.state()
    assert st["state"] == "IMPLEMENTING" and world.spec() == text
    [note] = st["pending_brief"]["human_notes"]
    assert note.startswith("Park judge (a model, not a person): the check can run now")
    assert "AC2" in note and "do not tick" in note.lower()
    assert "human_notes" not in st          # SPEC-0795: the judge's text is not the human's
    assert st["cost"]["cap_usd"] == 7.0
    assert {k: st["counters"][k] for k in ("loops", "review_rounds")} \
        == {k: before["counters"][k] for k in ("loops", "review_rounds")}
    world.repark("spec_status")
    with pytest.raises(ValueError, match="resume to CLOSING"):
        Q.plan_resume(world.cfg, CID, to="IMPLEMENTING")


def test_a_choice_applies_once_across_an_undo(world):
    world.judged()
    world.apply()
    world.repark()
    world.undo()
    st = world.state()
    st["judgements"].append(PJ.new_record(world.cfg, st, PJ.cause_key(st)) | {
        "status": "suggested", "choice": "defer", "acs": DEFER["acs"]})
    store.write_state(world.cfg, CID, st)
    world.configure({"mode": "suggest"})                    # a restart reads the state again
    assert world.blocked() == ["already_applied"]


# ---- undo -------------------------------------------------------------------------------------

@pytest.mark.parametrize("state", ["PARKED", "QUEUED", "WAITING"])
def test_undo_with_no_other_change_restores_the_park(world, state):
    world.judged(IMPLEMENT)
    park = world.state()["park"]
    world.apply()
    if state == "PARKED":
        world.repark()
    else:
        world.write(state=state)
    got = world.undo()
    st = world.state()
    assert got["park"] == "spec_status" and st["state"] == "PARKED" and st["park"] == park
    assert not (st.get("pending_brief") or {}).get("human_notes")
    assert PA.entries(st)[0]["status"] == "undone"


def test_undo_defer_removes_the_grant_records_and_lines(world):
    world.judged()
    park, text = world.state()["park"], world.spec()
    world.apply()
    world.close_records()
    assert "status: done" in world.spec() and world.state()["deferrals"]
    world.repark()
    got = world.undo()
    st = world.state()
    assert got["park"] == "spec_status" and st["park"] == park, got
    assert world.spec() == text and not st["deferrals"] and "judge_defer" not in st
    assert _git(world.wt, "status", "--porcelain", "--untracked-files=no") == ""
    assert _git(world.wt, "log", "-1", "--format=%s") == f"nw({CID}): undo park judge defer"


def test_undo_defer_keeps_a_later_spec_edit(world):
    world.judged()
    world.apply()
    world.close_records()
    _commit(world.wt, REL, world.spec().replace("\nd\n", "\nd, edited later\n"))
    world.repark()
    got = world.undo()
    st = world.state()
    assert "d, edited later" in world.spec()
    assert "## Post-merge checks" not in world.spec() and "status: in-progress" in world.spec()
    assert not st["deferrals"] and "judge_defer" not in st
    assert got["park"] == "judgement_undone" and got["changed"] == [REL], got


def test_undo_defer_sees_another_commit_that_was_reverted(world):
    world.judged()
    world.apply()
    world.close_records()
    _commit(world.wt, "code.txt", "new work\n")
    _git(world.wt, "rm", "-q", "code.txt")
    _git(world.wt, "commit", "-q", "-m", "take it back")
    world.repark()
    got = world.undo()
    assert got["park"] == "judgement_undone" and got["changed"] == ["code.txt"], got


def test_undo_sees_an_edit_to_an_untracked_file(world):
    world.judged(IMPLEMENT)
    (world.wt / "scratch.txt").write_text("one\n")
    world.apply()
    (world.wt / "scratch.txt").write_text("two\n")
    world.repark()
    assert world.undo()["changed"] == ["scratch.txt"]


# ---- holds ------------------------------------------------------------------------------------

def _hold(by, detail):
    return {"reason": "human", "detail": detail, "at": "2026-12-27T10:00:00-05:00", "by": by}


def test_a_hold_blocks_an_undo_by_anyone_else(world):
    world.judged()
    world.apply()
    world.repark()
    world.write(park={**world.state()["park"], "park_request": _hold("human", "wait")})
    assert world.blocked(world.undo, by="conductor") == ["not_human", "held"]
    assert world.undo()["park"] == "spec_status"            # a person releases any hold


@pytest.mark.parametrize("fields", [
    lambda st: {"state": "QUEUED", "park_requested": _hold("human", "mine")},
    lambda st: {"park": {**st["park"], "park_request": _hold("human", "mine")}},
    lambda st: {"park": {**st["park"], "park_request": _hold("human", "mine")},
                "park_requested": _hold("queue", "weaker")},
])
def test_the_restored_park_keeps_the_stronger_hold(world, fields):
    world.judged()
    world.apply()
    world.repark()
    world.write(**fields(world.state()))
    world.undo()
    st = world.state()
    assert st["state"] == "PARKED" and st["park"]["reason"] == "spec_status"
    assert st["park"]["park_request"] == _hold("human", "mine")
    assert "park_requested" not in st


def test_apply_is_blocked_by_a_standing_hold(world):
    world.judged()
    world.write(park={**world.state()["park"], "park_request": _hold("human", "wait")})
    assert "held" in world.blocked()


def test_undo_keeps_what_accept_postmerge_supports(world):
    world.judged()
    world.apply()
    world.close_records()
    world.repark()
    world.configure({"mode": "suggest", "accept_postmerge": True})
    got = world.undo()
    assert got["kept_records"] == ["AC2"] and got["park"] == "judgement_undone"
    assert world.state()["deferrals"] and "## Post-merge checks" in world.spec()


def _spec_only(w):
    _commit(w.wt, REL, w.spec().replace("- [ ] a real", "- [x] a real"))


def _uncommitted(w):
    (w.wt / ".nw" / "project.yaml").write_text(
        (w.wt / ".nw" / "project.yaml").read_text() + "\n")


def _new_file(w):
    (w.wt / "new.txt").write_text("x\n")


@pytest.mark.parametrize("change", [_spec_only, _uncommitted, _new_file])
def test_any_change_since_apply_parks_judgement_undone(world, change):
    world.judged(IMPLEMENT)
    world.apply()
    change(world)
    world.repark()
    got = world.undo()
    park = world.state()["park"]
    assert got["changed"] and park["reason"] == "judgement_undone", got
    assert park["resume_to"] == "GATING"
    for to in ("CLOSING", "IMPLEMENTING"):
        with pytest.raises(ValueError, match="resume to GATING"):
            Q.plan_resume(world.cfg, CID, to=to)
    if change is _uncommitted:                      # SPEC-0768: GATING takes a clean tree
        with pytest.raises(ValueError, match="worktree is dirty"):
            Q.plan_resume(world.cfg, CID)
        _git(world.wt, "commit", "-q", "-a", "-m", "keep the change")
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, CID))
    assert world.state()["state"] == "GATING"


def test_an_undone_change_is_reviewed_before_close(world):
    world.judged(IMPLEMENT)
    world.apply()
    _commit(world.wt, "code.txt", "new work\n")
    world.repark()
    world.undo()
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, CID))
    for _ in range(3):
        Q.tick(world.cfg, runner=Runner())
        if world.state()["state"] != "GATING":
            break
    moves = [(e["from"], e["to"]) for e in world.events("transition")]
    assert ("GATING", "REVIEWING") in moves, (moves, world.state().get("park"))


@pytest.mark.parametrize("state,code", [
    ("IMPLEMENTING", "active"), ("CLOSING", "active"), ("GATING", "active"),
    ("MERGED", "merged"), ("ABANDONED", "abandoned"),
])
def test_undo_refused(world, state, code):
    world.judged()
    world.apply()
    world.write(state=state)
    assert world.blocked(world.undo) == [code]


def test_undo_without_an_entry_or_with_a_run_open(world, monkeypatch):
    world.judged()
    assert world.blocked(world.undo) == ["nothing_applied"]
    world.apply()
    world.repark()
    monkeypatch.setattr(Q, "_open_runs", lambda *a: [{"run_id": "1"}])
    assert world.blocked(world.undo) == ["run_open"]


def test_undo_after_handoff_only_records(world):
    world.judged()
    world.apply()
    world.close_records()
    world.write(state="HANDED_OFF")
    text, records = world.spec(), world.state()["deferrals"]
    got = _nw("undo-judgement", CID, "--yes", "--json")
    doc = json.loads(got.output)
    assert doc["record_only"] and "close the PR" in doc["manual_step"]
    st = world.state()
    assert st["state"] == "HANDED_OFF" and st["deferrals"] == records and world.spec() == text
    assert PA.entries(st)[0]["status"] == "undone"


# ---- records and surfaces ---------------------------------------------------------------------

def test_records_events_and_listings(world):
    world.judged()
    world.apply()

    def listed():
        view = json.loads(_nw("auto-decisions", "--json").output)
        [row] = view["campaigns"]
        [entry] = row["applied"]
        text = _nw("auto-decisions").output
        shown = CliRunner().invoke(cli, ["campaign", "show", CID], catch_exceptions=False).output
        for out in (text, shown):
            assert "applied defer by human" in out and "judge's reason: only after merge" in out
            assert PJ.ASSERTION in out and "undo: " in out and "AC2" in out
        assert entry["reason"] == "only after merge" and entry["assertion"] == PJ.ASSERTION
        return entry

    assert listed()["undo"] == f"nw queue park {CID} --reason <why> --yes, then nw queue undo-judgement {CID} --yes"
    world.repark()
    assert listed()["undo"] == f"nw queue undo-judgement {CID} --yes"
    world.undo()
    assert listed()["status"] == "undone"
    rows = [(d["by"], d["kind"], d["rule"]) for d in DEC.read(world.cfg, campaign=CID)]
    assert rows == [("human", "resume", "park_judge.apply.defer"),
                    ("human", "other", "park_judge.undo")]
    [applied] = world.events("judgement_applied")
    [undone] = world.events("judgement_undone")
    assert (applied["choice"], applied["to"], applied["by"]) == ("defer", "CLOSING", "human")
    assert applied["undo"] == f"nw queue undo-judgement {CID} --yes"
    assert undone["manual_step"] is None and undone["run_id"] == applied["run_id"]
    assert {"judgement_applied", "judgement_undone"} <= set(E.EVENT_TYPES)


@pytest.mark.parametrize("state,undo", [
    ("MERGED", "record the check with `nw spec postmerge`, or revert the merge"),
    ("ABANDONED", "nothing will merge"),
    ("HANDED_OFF", f"nw queue undo-judgement {CID} --yes (record only); "
                   "close the PR https://example.invalid/pr/1 or edit its branch"),
])
def test_applied_entries_of_finished_campaigns_are_listed(world, state, undo):
    world.judged()
    world.apply()
    store.append_event(world.cfg, CID, "close", {
        "mode": "pr", "merged_sha": None, "pr_url": "https://example.invalid/pr/1",
        "gates_seq": None, "worktree_removed": False})
    world.write(state=state)
    [row] = json.loads(_nw("auto-decisions", "--json").output)["campaigns"]   # without --all
    assert row["state"] == state and [e["undo"] for e in row["applied"]] == [undo]
    assert f"undo: {undo}" in _nw("auto-decisions").output
