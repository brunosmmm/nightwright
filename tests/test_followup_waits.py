"""SPEC-0818: a follow-up idea never blocks earlier or planned work. Uses the SPEC-0176 harness
(temp repo + temp org) for the queue, and the pure order rules for the suggestions."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import idea_origin as IO
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import close as CL
from nightwright.agentic.dashboard import idea_actions as IA
from nightwright.agentic import followups as FU
from nightwright.agentic import order_late as OL
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import queue as Q
from nightwright.agentic import repeats as RP
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import spec_write as SW
from nightwright.agentic import split_parts as SPL
from nightwright.agentic import steward_questions as SQ
from nightwright.agentic import store
from nightwright.cli import cli

from test_agentic_e2e import make_cfg, make_repo, script, write_review
from test_agentic_remainders import CID as RCID
from test_agentic_remainders import World as RemainderWorld
from test_order_drop_wait import camp, facts, part
from test_park_judge import CID as PCID
from test_park_judge import _commit
from test_park_judge import REL as PREL
from test_park_rework import Scripted, W, review, write

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
POSTMERGE = "Run post-merge check AC8 of SPEC-0001 [postmerge SPEC-0001-20261226-abcd AC8]"


FCID = "SPEC-0001-20261226-abcd"


@pytest.mark.parametrize("origin,title,kind", [
    (IO.postmerge_check(FCID, "AC8"), "a title replaced by hand", "post-merge check"),
    (IO.check_failed(FCID, "AC8"), "a title replaced by hand", "failed post-merge check"),
    (IO.review_leftover(FCID), "a title replaced by hand", "review follow-up"),
    (IO.review_leftover("0123456789ab"), "a title replaced by hand", "review follow-up"),
    (None, f"Stage gate doubled: 1s to 9s {RP.marker('demo', 'stage', 'gate')}",
     "repeated-failure bug"),
    # SPEC-0857: a title marker without `:ORIGIN:` is an ordinary idea
    (None, POSTMERGE, None),
    (None, FU.group_title(FCID, "SPEC-0001", 2), None),
    (None, "nwfu:0123456789ab [SPEC-0001] reviewer: a title", None),
    (None, f"Post-merge check AC8 of SPEC-0001 failed [checkfail {FCID} AC8]", None),
    ("something else", "an ordinary idea", None),
])
def test_the_kinds(origin, title, kind):
    assert FU.follow_up_kind(origin, title) == kind


def _campaign_of(cfg, idea_id, **snapshot):
    """An idea campaign of `idea_id` whose stored snapshot is exactly `snapshot`."""
    st = queued(cfg, idea_id)
    st["idea"] = {"id": idea_id, **snapshot}
    store.write_state(cfg, st["id"], st)


@pytest.mark.parametrize("snapshot,kind", [
    ({"origin": None, "heading": POSTMERGE}, None),                     # the key is authoritative
    ({"origin": IO.postmerge_check(FCID, "AC8"), "heading": "replaced"}, "post-merge check"),
    ({"heading": POSTMERGE}, "post-merge check"),                       # stored without the key
    ({"heading": FU.group_title(FCID, "SPEC-0001", 1)}, "review follow-up"),
    ({"heading": "planned"}, None),
])
def test_a_stored_snapshot_decides(env, monkeypatch, snapshot, kind):
    cfg, _follow, plain = env
    _campaign_of(cfg, plain, **snapshot)

    def parsed(*_a, **_k):
        raise AssertionError("the ideas file is not parsed for a snapshot (SPEC-0454)")
    monkeypatch.setattr(Q, "_idea_task", parsed)
    assert Q.follow_up_of(cfg, {"ref": plain, "kind": "idea"}) == kind


def test_a_new_snapshot_has_the_origin_and_a_refresh_keeps_it(env):
    cfg, follow, plain = env
    value = IO.postmerge_check(FCID, "AC8")
    st = queued(cfg, follow)
    assert "origin" not in st["idea"]                       # the backfill has not run
    IO.backfill(cfg)
    st = queued(cfg, idea(cfg))
    assert st["idea"]["origin"] is None
    st["idea"]["origin"] = value                            # not what the idea's property says
    Q._reset_spec_write(cfg, st)
    assert st["idea"]["origin"] == value and st["idea"]["heading"] == "planned work"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    follow = OW.add_idea(cfg, POSTMERGE, origin=IO.postmerge_check(FCID, "AC8"))[2]
    plain = OW.add_idea(cfg, "an ordinary idea")[2]
    return cfg, follow, plain


def nw(*args):
    return CliRunner().invoke(cli, ["queue", *args])


def idea(cfg, title="planned work", after=None):
    props = [("AFTER", after)] if after else []
    return OW.add_idea(cfg, title, extra_props=props)[2]


def queued(cfg, idea_id, by="human", **kw):
    plan = Q.plan_add_idea(cfg, idea_id, by=by, **kw)
    Q.apply_add_idea(cfg, plan, by=by)
    return store.read_state(cfg, plan["campaign"])


def follow_campaign(cfg, follow):
    """The follow-up's own idea campaign, which writes SPEC-0001."""
    st = queued(cfg, follow)
    st["spec_id"] = "SPEC-0001"
    store.write_state(cfg, st["id"], st)
    return st["id"]


def refs(cfg, cid):
    return [e["ref"] for e in Q.after_entries(store.read_state(cfg, cid))]


def ready(cfg, cid):
    return Q.backlog_readiness(cfg, store.read_state(cfg, cid))[0]


def notes(cfg, cid):
    return [e["text"] for e in store.read_ledger(cfg, cid, types=["note"])]


@pytest.mark.parametrize("via", ["idea", "campaign", "spec"])
def test_an_agent_is_refused_and_a_human_or_for_human_is_not(env, via):
    cfg, follow, plain = env
    fc = follow_campaign(cfg, follow)
    ref = {"idea": follow, "campaign": fc, "spec": "SPEC-0001"}[via]
    target = idea(cfg)
    message = (f"--after {ref}: {ref} is a post-merge check, an automatic follow-up; no work "
               "waits on a follow-up (SPEC-0818)")
    for extra in ((), ("--yes",)):                              # the dry run shows it too
        got = nw("add", target, "--after", ref, "--by", "conductor", *extra)
        assert got.exit_code == 1 and message in got.output, got.output
    assert Q._open_idea_campaign(cfg, target) is None
    waiter = queued(cfg, idea(cfg, "other work"))["id"]
    for extra in ((), ("--yes",)):
        got = nw("after", waiter, "--add", ref, "--by", "conductor", *extra)
        assert got.exit_code == 1 and message in got.output, got.output
    assert refs(cfg, waiter) == []

    assert nw("add", target, "--after", ref, "--by", "conductor", "--for-human",
              "--yes").exit_code == 0
    ordered = Q._open_idea_campaign(cfg, target)["id"]
    assert refs(cfg, ordered) == [ref] and not ready(cfg, ordered)
    assert nw("after", waiter, "--add", ref, "--yes").exit_code == 0       # the human
    assert refs(cfg, waiter) == [ref] and not ready(cfg, waiter)


def test_an_ordinary_wait_is_as_before(env):
    cfg, _follow, plain = env
    cid = queued(cfg, idea(cfg), by="conductor", after=[plain])["id"]
    assert refs(cfg, cid) == [plain] and not ready(cfg, cid)


@pytest.mark.parametrize("who", [{"by": "human"}, {"by": "conductor", "for_human": True}])
def test_the_commands_after_wins_over_the_ideas_own(env, who):
    cfg, follow, _plain = env
    cid = queued(cfg, idea(cfg, after=follow), after=[follow], **who)["id"]
    [entry] = Q.after_entries(store.read_state(cfg, cid))
    assert entry["source"] == "option" and not ready(cfg, cid)
    assert Q.ignored_wait(cfg, store.read_state(cfg, cid), entry) is None


def test_a_follow_up_in_the_ideas_after_is_left_out_and_said(env):
    cfg, follow, plain = env
    target = idea(cfg, after=f"{follow} {plain}")
    got = nw("add", target)
    assert got.exit_code == 0 and f"wait on {follow} (from :AFTER:) left out" in \
        " ".join(got.output.split())
    st = queued(cfg, target, by="conductor")
    assert refs(cfg, st["id"]) == [plain]
    assert any(f"wait on {follow} (from :AFTER:) left out: a post-merge check" in t
               for t in notes(cfg, st["id"]))


def test_a_batch_is_not_refused_for_an_ideas_after(env):
    cfg, follow, _plain = env
    target = idea(cfg, after=follow)
    queued(cfg, follow)                     # so the follow-up's own batch item is refused
    shown = " ".join(nw("add", target, idea(cfg, "z")).output.split())
    assert "left" in shown and "from :AFTER:" in shown
    batch = Q.plan_add_batch(cfg, [target, follow], by="conductor")
    assert [it["id"] for it in batch["items"] if "error" in it] == [follow]
    Q.apply_add_batch(cfg, batch, skip_invalid=True, by="conductor")
    assert refs(cfg, Q._open_idea_campaign(cfg, target)["id"]) == []
    other = Q.plan_add_batch(cfg, [idea(cfg, "x"), idea(cfg, "y")], after=[follow],
                             by="conductor")
    assert all("follow-up" in it["error"] for it in other["items"])


def test_a_needs_note_on_a_follow_up_still_queues_the_part(tmp_path, monkeypatch):
    w = RemainderWorld(tmp_path, monkeypatch,
                       lines="- unfiled: Part — do it (needs: IDEA-001)")
    follow = OW.add_idea(w.cfg, POSTMERGE, project="demo",
                         origin=IO.postmerge_check(FCID, "AC8"))[2]
    assert follow == "IDEA-001"
    w.start()
    [part] = w.parts().values()
    assert not part.get("after")
    assert not any(t.properties.get("AFTER") for t in w.ideas().values())
    [event] = w.events("remainders_queued")
    [done] = event["queued"]
    assert done["left_out"] == [f"{follow} is a post-merge check, an automatic follow-up "
                                "(SPEC-0818)"]
    assert f"left out: {follow}" in w.sent[-1], w.sent


def unordered(cfg, follow, **entry):
    """A campaign with a stored wait on `follow` that the human did not order."""
    cid = queued(cfg, idea(cfg))["id"]
    st = store.read_state(cfg, cid)
    st["after"] = [{"ref": follow, "kind": "idea", "by": "conductor", "source": "option",
                    **entry}]
    store.write_state(cfg, cid, st)
    return cid


@pytest.mark.parametrize("entry", [{}, {"by": "human", "source": "idea_after"},
                                   {"by": None, "source": None}])
def test_an_unordered_wait_holds_nothing_and_is_noted_once(env, entry, monkeypatch):
    cfg, follow, plain = env
    cid = unordered(cfg, follow, **entry)
    assert ready(cfg, cid)
    sent = []
    monkeypatch.setattr("nightwright.agentic.mailbox.send", lambda *a, **kw: sent.append(kw))
    for _ in range(3):
        Q.resolve_dependency_conflicts(cfg, [store.read_state(cfg, cid)])
    assert sent == []
    assert [t for t in notes(cfg, cid) if "ignored" in t] == [
        f"wait on {follow} ignored: post-merge check, an automatic follow-up (SPEC-0818)"]
    assert store.read_state(cfg, cid)["after_ignored"] == [follow]
    assert refs(cfg, cid) == [follow]                           # it stays, and can be removed
    assert nw("after", cid, "--remove", follow, "--yes").exit_code == 0
    assert refs(cfg, cid) == []


def test_a_human_repeating_an_ignored_wait_orders_it(env):
    cfg, follow, _plain = env
    cid = unordered(cfg, follow, by="human", source="idea_after")
    assert ready(cfg, cid)
    assert nw("after", cid, "--add", follow, "--yes").exit_code == 0
    assert Q.after_entries(store.read_state(cfg, cid))[0]["source"] == "option"
    assert not ready(cfg, cid)


def test_the_spec_need_not_depend_on_an_ignored_follow_up(env):
    cfg, follow, _plain = env
    OW.set_property(cfg, OW.resolve_selector(cfg, follow), "SPEC", "SPEC-0001")
    ORG.invalidate_tasks_cache()
    cid = unordered(cfg, follow)
    st = store.read_state(cfg, cid)
    must = Q._must_depend_on(cfg, st)
    assert must == []
    fm = {"id": "SPEC-0002", "title": "t", "status": "draft"}
    assert not [p for p in SW._front_matter_problems(fm, "SPEC-0002", st["idea"], must)
                if "depends_on" in p]
    st["after"][0]["for_human"] = True
    assert Q._must_depend_on(cfg, st) == [{"spec_id": "SPEC-0001", "ref": follow}]


def test_every_other_reader_skips_an_ignored_wait(env, monkeypatch):
    cfg, follow, plain = env
    cid = unordered(cfg, follow)
    st = store.read_state(cfg, cid)
    st["after"].append({"ref": plain, "kind": "idea", "by": "human", "source": "option"})
    store.write_state(cfg, cid, st)
    run = SimpleNamespace(cfg=cfg, states={cid: st}, closing=None)
    assert [ref for ref, *_ in OL._blockers(run, st)] == [plain]
    assert [e["ref"] for e in SPL._node(cfg, st, "campaign", cid)[2]] == [plain]
    st["after"][1].update(ref="SPEC-0009", kind="spec")
    st["after"].append({"ref": "SPEC-0001", "kind": "spec", "by": "conductor"})
    follow_st = queued(cfg, follow)
    follow_st["spec_id"] = "SPEC-0001"
    store.write_state(cfg, follow_st["id"], follow_st)
    store.write_state(cfg, cid, st)
    row = {"id": cid, "project": st["project"], "spec_status": None}
    specs_dir = Q._specs_dir_of(st)
    assert RV._unmet(cfg, specs_dir, {}, row, st) == ["SPEC-0009"]
    [(_project, waiting)] = SQ._waiters(cfg, [store.read_state(cfg, cid)])
    assert waiting == {"SPEC-0009"}
    seen = []
    monkeypatch.setattr(Q, "_idea_itself_met",
                        lambda _cfg, _st, ref, **kw: seen.append(ref) or (False, "", {}, None))
    SPL.notices(cfg, st)
    assert seen == []


def test_the_order_facts_leave_an_ignored_wait_out(env):
    cfg, follow, _plain = env
    fc = queued(cfg, follow)["id"]
    cid = unordered(cfg, follow)
    st = store.read_state(cfg, cid)
    st.update(priority=1, priority_set={"by": "human"})
    store.write_state(cfg, cid, st)

    def inherited():
        gathered = F.gather(cfg)[0]
        return gathered, [r for r in O.compute(gathered)["suggestions"]
                          + O.compute(gathered)["notices"] if r["target"] == fc]

    gathered, about_follow = inherited()
    assert gathered["campaigns"][cid]["after"] == []
    assert gathered["campaigns"][cid]["waits"] == {}
    assert follow in gathered["campaigns"][fc]["follow_ups"]
    assert about_follow == []
    st["after"][0]["for_human"] = True                      # the control: an ordered wait counts
    store.write_state(cfg, cid, st)
    assert inherited()[1]


def test_no_suggestion_proposes_a_wait_on_a_follow_up():
    def added(follow_ups):
        f = facts(camp(1, named=["new.py"]), camp(2, added=["new.py"], follow_ups=follow_ups))
        return [r["edit"] for r in O.compute(f)["suggestions"] if r["rule"] == "add_wait"]

    assert added([])
    assert added(["IDEA-2"]) == []

    def removal(follow_ups):
        f = facts(camp(1, follow_ups=follow_ups), camp(2, after=["IDEA-1"]),
                  camp(3, after=["IDEA-2"]), yes=[(3, 1)])
        return [r["edit"]["drop_wait"] for r in O.compute(f)["suggestions"]
                if r["rule"] == "drop_wait" and r["target"] == "C3"]

    assert removal([])[0]["add"] == ["C1"]
    assert removal(["C1"]) == []


def test_an_unbuilt_part_that_is_a_follow_up_is_not_proposed():
    def proposed(follow_ups):
        f = facts(camp(1, remainders=[part()]),
                  camp(2, after=["C1"], text="It needs the Slow path estimate."),
                  camp(50, follow_ups=follow_ups))
        return [r["edit"]["add_wait"]["ref"] for r in O.compute(f)["suggestions"]
                if r["rule"] == "incomplete_prereq"]

    assert proposed([]) == ["IDEA-50"]
    assert proposed(["IDEA-50"]) == []


def test_the_order_facts_name_every_ref_that_leads_to_a_follow_up(env):
    cfg, follow, plain = env
    fc = follow_campaign(cfg, follow)
    other = queued(cfg, plain)["id"]
    campaigns = F.gather(cfg)[0]["campaigns"]
    assert campaigns[fc]["follow_ups"] == [follow, "SPEC-0001", fc]
    assert "follow_ups" not in campaigns[other]


def test_the_personas_and_the_conductor_hold_the_rules():
    personas = ROOT / "src" / "nightwright" / "agentic" / "personas"
    writer = " ".join((personas / "spec_writer.md").read_text().split())
    assert "depend on another spec's open post-merge check, or on an automatic follow-up" in writer
    reviewer = " ".join((personas / "spec_reviewer.md").read_text().split())
    assert "is a `must_fix` finding whose `suggested_fix` removes the condition" in reviewer
    skill = (ROOT / "skills" / "nw-conduct" / "SKILL.md").read_text()
    assert "nw queue resume <id> --to SPEC_WRITING --note 'Remove the condition on" in skill
    assert "Never pass `--for-human` for a wait on a follow-up" in skill
    schema = (ROOT / "docs" / "specs" / "SCHEMA.md").read_text()
    assert "**Work never waits on a follow-up** (SPEC-0818)" in schema


FULL = """---
id: SPEC-0001
title: "Feature"
status: in-progress
owner: user
created: 2026-12-27
source_idea: IDEA-1
parent: SPEC-0000
---

## Context

c

## Goals / Non-goals

g

## Decision

Start only after SPEC-0009 AC1 passed.

## Design

d

## Alternatives considered

a

## Acceptance criteria

- [ ] it works

## Test plan

- run the gates

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
"""


def rewrite_of_a_blocked_spec(world, kind="spec", earlier=None):
    """Park an accepted spec `implementer_blocked` and resume it to SPEC_WRITING with a note;
    returns the note and the writer's edit. `earlier` is the verdict of an older review."""
    full = FULL if kind == "spec" else FULL.replace("parent: SPEC-0000", "parent: none")
    _commit(world.wt, PREL, full)
    cdir = store.campaign_dir(world.cfg, PCID)
    cdir.mkdir(parents=True, exist_ok=True)
    meta = {"id": "SPEC-0001", "rel_path": PREL}
    assert not Q._replace_spec_at_open_snapshot(cdir, cdir / CL.SPEC_AT_OPEN, full.encode(),
                                                meta)
    extra = {}
    if kind == "idea":                  # its spec was accepted once, as the ledger says
        extra = {"kind": "idea", "spec_id": "SPEC-0001",
                 "idea": {"id": "IDEA-1", "heading": "planned"}}
        store.append_event(world.cfg, PCID, "spec_accepted", {"spec_id": "SPEC-0001", "round": 1})
    if earlier:
        store.append_event(world.cfg, PCID, "spec_review", {
            "verdict": earlier, "spec_sha256": "0" * 64, "round": 1, "counts": {},
            "run_id": "000-spec_reviewer"})
    world.park(reason="implementer_blocked", spec=meta, **extra)
    note = "Remove the condition on SPEC-0009 AC1: work never waits on a follow-up (SPEC-0818)"
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, PCID, to="SPEC_WRITING", note=note,
                                            by="human"))

    def remove(text):
        return text.replace("status: in-progress", "status: proposed").replace(
            "Start only after SPEC-0009 AC1 passed.", "Build on what is merged.")

    return note, remove


@pytest.mark.parametrize("earlier", [None, "revise", "approve"])
@pytest.mark.parametrize("kind", ["spec", "idea"])
def test_a_blocked_campaign_resumes_to_spec_writing_and_the_new_text_is_accepted(
        tmp_path, monkeypatch, kind, earlier):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    world = W(tmp_path, monkeypatch)
    note, remove = rewrite_of_a_blocked_spec(world, kind, earlier)
    runner = world.play(write(remove), review())            # the reviewer runs again
    assert note in runner.requests[0].prompt
    assert world.state()["state"] == "IMPLEMENTING", world.state().get("park")
    assert world.guard() == world.spec() and "Build on what is merged." in world.spec()
    assert not world.state().get("spec_reopened") and not world.state().get("pending_brief")
    ok, gate, _events = CL.spec_guard(world.cfg, world.state())
    assert ok, gate


def test_a_failed_accept_of_the_rewrite_resumes_without_a_second_review(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    world = W(tmp_path, monkeypatch)
    _note, remove = rewrite_of_a_blocked_spec(world, "idea", "revise")
    real = Q._commit_accept

    def broken(*args, **kw):
        raise ValueError("disk full")

    monkeypatch.setattr(Q, "_commit_accept", broken)
    world.play(write(remove), review())
    assert world.parked()["reason"] == "spec_review_exhausted"
    monkeypatch.setattr(Q, "_commit_accept", real)
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, PCID, to="SPEC_REVIEW", by="human"))
    world.tick(Scripted(world, []))                         # no reviewer run is left to take
    assert world.state()["state"] == "IMPLEMENTING", world.state().get("park")
    assert world.guard() == world.spec() and not world.state().get("spec_reopened")


def second_spec(cfg):
    specs = Path(cfg["specs_dir"])
    text = (specs / "0001-trivial.md").read_text().replace("SPEC-0001", "SPEC-0002")
    (specs / "0002-other.md").write_text(text)
    write_review(cfg, specs / "0002-other.md", "SPEC-0002")


def test_a_spec_campaigns_add_is_refused_on_the_command_line(env):
    cfg, follow, _plain = env
    second_spec(cfg)
    message = (f"--after {follow}: {follow} is a post-merge check, an automatic follow-up; no "
               "work waits on a follow-up (SPEC-0818)")
    for extra in ((), ("--yes",)):
        got = nw("add", "SPEC-0001", "--after", follow, "--by", "conductor", *extra)
        assert got.exit_code == 1 and message in got.output, got.output
        got = nw("add", "SPEC-0001", "SPEC-0002", "--after", follow, "--by", "conductor",
                 "--json", *extra)
        items = json.loads(got.output)["items"]
        assert len(items) == 2 and all(message in it["error"] for it in items), got.output
        assert got.exit_code == (1 if extra else 0)         # a batch dry run lists its errors
    assert store.list_campaigns(cfg, include_terminal=True) == []


@pytest.mark.parametrize("who", [{"by": "human"}, {"by": "conductor", "for_human": True}])
def test_a_spec_campaigns_ordered_wait_is_stored_and_holds(env, who):
    cfg, follow, _plain = env
    plan = Q.plan_add(cfg, "SPEC-0001", after=[follow], **who)
    Q.apply_add(cfg, plan, by=who["by"])
    st = store.read_state(cfg, plan["campaign"])
    [entry] = Q.after_entries(st)
    assert entry["ref"] == follow and Q.ignored_wait(cfg, st, entry) is None
    assert not ready(cfg, st["id"])


def test_a_relayed_order_after_add_holds(env):
    cfg, follow, _plain = env
    waiter = queued(cfg, idea(cfg))["id"]
    got = nw("after", waiter, "--add", follow, "--by", "conductor", "--for-human", "--yes")
    assert got.exit_code == 0, got.output
    assert refs(cfg, waiter) == [follow] and not ready(cfg, waiter)


def test_the_dashboard_add_says_what_was_left_out(env):
    cfg, follow, _plain = env
    plan = Q.plan_add_idea(cfg, idea(cfg, after=follow))
    lines = IA._effects(cfg, plan, "s", Q.slot_counts(cfg))
    assert any(f"wait on {follow} (from :AFTER:) left out" in line for line in lines)


@pytest.mark.parametrize("reason,to", [("implementer_blocked", "IMPLEMENTING"),
                                       ("triage_escalated", "SPEC_WRITING")])
def test_only_a_blocked_rewrite_reopens_the_accepted_spec(tmp_path, monkeypatch, reason, to):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    world = W(tmp_path, monkeypatch)
    world.park(reason=reason)
    Q.apply_resume(world.cfg, Q.plan_resume(world.cfg, PCID, to=to, note="n", by="human"))
    assert not world.state().get("spec_reopened")


def test_a_spec_campaigns_revision_keeps_its_own_front_matter():
    fm = {"id": "SPEC-0002", "status": "proposed", "owner": "t", "source_idea": "IDEA-1",
          "parent": "SPEC-0001"}
    sw = {"own_links": {"source_idea": "IDEA-1", "source_request": "", "parent": "SPEC-0001",
                        "owner": "t", "kind": ""}}
    assert SW._front_matter_problems(fm, "SPEC-0002", None, (), sw) == []
    changed = {**fm, "parent": "none", "source_request": "REQ-1", "owner": "user",
               "kind": "epic"}
    del changed["source_idea"]
    got = SW._front_matter_problems(changed, "SPEC-0002", None, (), sw)
    assert [p.split()[2] for p in got] == ["source_idea", "source_request", "parent", "owner",
                                           "kind"]


@pytest.mark.parametrize("ref,kind", [("IDEA-999", "idea"), ("SPEC-0001", "spec"),
                                      ("IDEA-999-20261227-none", "campaign")])
def test_a_target_nothing_can_be_read_of_is_no_follow_up(env, ref, kind):
    cfg, _follow, _plain = env
    assert Q.follow_up_of(cfg, {"ref": ref, "kind": kind}) is None
