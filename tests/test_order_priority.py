"""SPEC-0749: the queue order priority rules on hand-built facts and a hand-built schedule."""
import pytest

from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import provenance as PV
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast


def camp(n, state="QUEUED", *, after=(), priority=3, duration=1000, slot_item=None,
         locked=False, for_human=False, **kw):
    cid, created = f"C{n}", f"2026-01-{n:02d}"
    if slot_item is None:
        slot_item = state == "QUEUED" and not after
    return {"id": cid, "state": state, "kind": "spec", "project": "P",
            "order": (priority, 1, 0, created, cid), "slot": [1, 1, 0, created, cid],
            "priority": priority, "created_at": created,
            "spec_id": f"SPEC-{n}", "idea": {"id": f"IDEA-{n}"},
            "after": [{"ref": f"IDEA-{a}"} for a in after], "after_removed": [],
            "depends_on": [], "diff": [], "added": [], "named": [], "text": "", "remainders": [],
            "duration": duration, "slot_item": slot_item, "priority_locked": locked,
            "for_human": for_human, **kw}


def sched(now, moved=None):
    """A schedule with the ends `now`, and `moved` laid over them when there is an edit."""
    return lambda priorities, waits: {**now, **(moved or {})} if priorities or waits else now


def run(*camps, schedule=None, free=1, mode="suggest"):
    return O.compute({"campaigns": {c["id"]: c for c in camps}, "modes": {"P": mode},
                      "generated": {}, "free_slots": free}, schedule)


def moves(out):
    return [(r["rule"], r["edit"]["prioritize"]["campaign"], r["edit"]["prioritize"]["priority"])
            for r in out["suggestions"]]


# ---- inherit_priority -------------------------------------------------------------------------

@pytest.mark.parametrize("priority,locked,suggested", [
    (1, True, True), (2, True, True), (3, True, False), (1, False, False)])
def test_inherit_from_a_direct_dependent(priority, locked, suggested):
    out = run(camp(1, priority=4), camp(2, after=[1], priority=priority, locked=locked))
    assert moves(out) == ([("inherit_priority", "C1", priority)] if suggested else [])


def test_inherit_from_an_indirect_dependent_the_best_first_in_slot_order():
    out = run(camp(1, "QUEUED"), camp(2, after=[1], priority=2, locked=True),
              camp(3, after=[2], priority=1, locked=True), camp(4, after=[1], priority=1,
                                                                locked=True))
    # C2 inherits from C3 too; C1's `other` is the first of C3 and C4 in slot order
    assert moves(out) == [("inherit_priority", "C2", 1), ("inherit_priority", "C1", 1)]
    assert out["suggestions"][1]["other"] == "C3"


def test_inherit_from_an_indirect_dependent_alone():
    out = run(camp(1), camp(2, "PARKED", after=[1]), camp(3, after=[2], priority=2, locked=True))
    assert moves(out) == [("inherit_priority", "C1", 2)]
    assert out["suggestions"][0]["other"] == "C3"


@pytest.mark.parametrize("priority", [1, 2])
def test_prerequisite_already_as_good(priority):
    out = run(camp(1, priority=priority), camp(2, after=[1], priority=2, locked=True))
    assert not out["suggestions"]


def test_inherit_needs_no_slot_item_but_a_queued_target():
    d = camp(2, after=[1], priority=1, locked=True)
    assert moves(run(camp(1, slot_item=False), d)) == [("inherit_priority", "C1", 1)]
    assert not run(camp(1, "IMPLEMENTING"), d)["suggestions"]
    assert not run(camp(1), d, mode="off")["suggestions"]


# ---- chain_first ------------------------------------------------------------------------------

def chain(*, ahead=1350, b=1700, dependent=1000, free=1, before=4000, after=3400, extra=(),
          ahead_kw=None, b_priority=3, **kw):
    """C1 is ahead of C2 (the target), which C3 waits for."""
    camps = [camp(1, duration=ahead, **(ahead_kw or {})),
             camp(2, duration=b, priority=b_priority), camp(3, after=[2], duration=dependent)]
    ends = {"C1": 100, "C2": 200, "C3": before, "C4": 300, "C5": 300}
    kw.setdefault("schedule", sched(ends, {"C3": after}))
    return run(*camps, *extra, free=free, **kw)


def test_chain_first():
    out = chain()
    assert moves(out) == [("chain_first", "C2", 2)]
    (r,) = out["suggestions"]
    assert r["other"] == "C1" and r["locked"] is False and r["never_automatic"] is False
    assert r["estimate"] == {"before_s": 4000, "after_s": 3400}


@pytest.mark.parametrize("kw,suggested", [
    ({"free": 1}, True), ({"free": 2}, False),                  # slot items: free + 1
    ({"b": 1700, "ahead": 100}, True), ({"b": 1699, "ahead": 100}, False),      # 2700 s
    ({"after": 3400}, True), ({"after": 3401}, False),          # saves 600 s
    ({"ahead": 1350}, True), ({"ahead": 1351}, False),          # half of the chain
    ({"ahead": None}, False), ({"b": None}, False), ({"dependent": None}, False),
    ({"schedule": None}, False), ({"ahead_kw": {"for_human": True}}, False),
    ({"schedule": sched({"C1": 100, "C2": 200})}, False)])      # C3 never ends
def test_chain_first_thresholds(kw, suggested):
    assert bool(chain(**kw)["suggestions"]) is suggested


def test_chain_first_passes_no_for_human_chain():
    waiter = camp(4, after=[1], duration=10, for_human=True, priority=3)
    assert not chain(ahead=100, extra=[waiter])["suggestions"]


def test_chain_first_passes_no_related_campaign():
    # C1 also waits for C2 and is (hand-built) a slot item ahead of it
    out = run(camp(1, after=[2], slot_item=True, duration=10), camp(2, duration=3000),
              schedule=sched({"C1": 4000, "C2": 200}, {"C1": 100}))
    assert not out["suggestions"]


def test_chain_first_takes_the_smallest_raise_that_works():
    ahead = camp(1, duration=100, priority=2)
    b = camp(2, duration=3000)
    out = run(ahead, b, schedule=sched({"C1": 100, "C2": 4000}, {"C2": 3000}))
    assert moves(out) == [("chain_first", "C2", 1)]     # 2 passes nothing: C1 is older


def test_chain_first_stops_at_a_campaign_that_does_not_qualify():
    def schedule(priorities, waits):
        return {"C1": 100, "C3": 4000 if priorities.get("C3", 3) > 1 else 1000, "C2": 900}
    long = camp(2, duration=2900, priority=2)
    assert not run(camp(1, duration=100), long, camp(3, duration=3000),
                   schedule=schedule)["suggestions"]


# ---- for_human_first --------------------------------------------------------------------------

def test_for_human_first_moves_a_ready_campaign_ahead():
    out = run(camp(1, duration=None), camp(2, for_human=True, duration=10))
    assert moves(out) == [("for_human_first", "C2", 2)]
    (r,) = out["suggestions"]
    assert r["other"] == "C1" and r["estimate"] is None and not out["notices"]


def test_for_human_first_through_a_dependent():
    out = run(camp(1), camp(2), camp(3, after=[2], for_human=True))
    assert moves(out) == [("for_human_first", "C2", 2)]


def test_for_human_first_leaves_other_ordered_work():
    assert not run(camp(1, for_human=True), camp(2, for_human=True))["suggestions"]
    assert not run(camp(1), camp(2, for_human=True, priority=2))["suggestions"]


def test_for_human_first_passes_the_most_without_ordered_work():
    first, second = camp(1, priority=2), camp(2)
    b = camp(3, for_human=True)
    assert moves(run(first, second, b)) == [("for_human_first", "C3", 1)]
    assert moves(run(camp(1, priority=2, for_human=True), second, b)) == [
        ("for_human_first", "C3", 2)]


def test_for_human_first_notice_when_no_priority_can():
    out = run(camp(1, priority=1), camp(2, for_human=True, duration=3000),
              schedule=sched({"C1": 1, "C2": 2}))
    assert not out["suggestions"]
    (note,) = out["notices"]
    assert note["edit"] is None and note["target"] == "C2" and note["other"] == "C1"
    assert "C1" in note["reason"] and "estimate" not in note
    assert note["id"] == O.result_id("for_human_first", "P", "C2", "C1", [])


def test_a_dismissed_priority_result_is_left_out():
    """SPEC-0751 on the priority rules: a dismissed suggestion or notice is not returned."""
    for camps in ((camp(1), camp(2, for_human=True)),
                  (camp(1, priority=1), camp(2, for_human=True))):
        facts = {"campaigns": {c["id"]: c for c in camps}, "modes": {"P": "suggest"},
                 "generated": {}, "free_slots": 1}
        out = O.compute(facts)
        (r,) = out["suggestions"] + out["notices"]
        assert O.compute({**facts, "dismissed": {r["id"]}}) == {"suggestions": [], "notices": []}


def test_a_dismissed_priority_result_does_not_hide_the_next_rule():
    facts = {"campaigns": {c["id"]: c for c in (
        camp(1), camp(2, for_human=True), camp(3, after=[2], priority=1, locked=True))},
        "modes": {"P": "suggest"}, "generated": {}, "free_slots": 1}
    (first,) = O.compute(facts)["suggestions"]
    assert first["rule"] == "inherit_priority"
    (then,) = O.compute({**facts, "dismissed": {first["id"]}})["suggestions"]
    assert (then["rule"], then["target"]) == ("for_human_first", "C2")


@pytest.mark.parametrize("state,expected", [
    ({"ordered": {"by": "conductor"}}, True),
    ({"priority_set": {"for_human": True}}, True),
    ({"after": ["IDEA-1", {"ref": "IDEA-2", "for_human": True}]}, True),
    ({"priority_set": None, "after": ["IDEA-1"]}, False), ({}, False)])
def test_provenance_for_human(state, expected):
    assert PV.for_human(state) is expected


# ---- precedence, locked, ids ------------------------------------------------------------------

def test_one_suggestion_per_target_the_first_of_a_c_b():
    # all three hold for C2
    dependent = camp(3, after=[2], priority=1, locked=True, for_human=True)
    schedule = sched({"C1": 1, "C2": 2, "C3": 4000}, {"C3": 100})
    ahead, b = camp(1, duration=10), camp(2, duration=3000)
    assert moves(run(ahead, b, dependent, schedule=schedule)) == [("inherit_priority", "C2", 1)]
    ordered = camp(3, after=[2], for_human=True)
    assert moves(run(ahead, b, ordered, schedule=schedule)) == [("for_human_first", "C2", 2)]
    assert moves(run(ahead, b, camp(3, after=[2]), schedule=schedule)) == [
        ("chain_first", "C2", 2)]


@pytest.mark.parametrize("target,passed,locked", [
    (False, False, False), (True, False, True), (False, True, True)])
def test_locked_from_the_target_or_a_passed_campaign(target, passed, locked):
    out = run(camp(1, locked=passed), camp(2, for_human=True, locked=target))
    assert out["suggestions"][0]["locked"] is locked


@pytest.mark.parametrize("waits", [False, True])
@pytest.mark.parametrize("locked", [False, True])
def test_locked_inherit_priority_that_passes_a_locked_campaign(waits, locked):
    ahead = camp(1, priority=2, locked=locked)
    prereq = camp(2, after=[4] if waits else [])
    out = run(ahead, prereq, camp(3, after=[2], priority=1, locked=True),
              camp(4, "IMPLEMENTING"))
    (r,) = out["suggestions"]
    assert r["rule"] == "inherit_priority" and r["locked"] is locked


def test_id_follows_the_deciding_facts_not_the_durations():
    def one(**kw):
        return chain(**kw)["suggestions"][0]["id"]
    assert one() == one(b=2000, ahead=10, after=100)
    assert one() != one(ahead_kw={"priority": 2})        # another new priority


def test_priority_suggestions_follow_the_waits():
    a = camp(1, "IMPLEMENTING", diff=["a.py"], added=["a.py"])
    out = run(a, camp(2), camp(3, for_human=True, named=["a.py"]))
    assert [r["rule"] for r in out["suggestions"]] == ["add_wait", "for_human_first"]


# ---- SPEC-0802: a place in the queue set by hand -----------------------------------------------

def placed(n, seq, *, moved, priority=3, **kw):
    e = camp(n, priority=priority, **kw)
    return {**e, "order": (priority, 0, seq, "", e["id"]), "place_locked": moved,
            "slot": [1, 0, seq, e["created_at"], e["id"]]}


def test_no_prioritize_for_a_moved_campaign():
    d = camp(2, after=[1], priority=1, locked=True)
    assert moves(run(placed(1, 1, moved=False), d)) == [("inherit_priority", "C1", 1)]
    assert moves(run(placed(1, 1, moved=True), d)) == []


def test_a_prioritize_that_would_pass_a_moved_campaign_is_locked():
    for moved in (False, True):
        ahead = placed(1, 1, moved=moved)
        out = run(ahead, camp(2, for_human=True))
        (r,) = [r for r in out["suggestions"] if r["rule"] == "for_human_first"]
        assert r["locked"] is moved


def test_inherit_priority_reads_the_priority_not_the_band():
    d = camp(2, after=[1], priority=4, locked=True)
    d = {**d, "order": (1, 0, 1, "", "C2")}                 # moved into band 1
    assert moves(run(camp(1), d)) == []


def test_a_ref_resolves_to_the_newest_campaign_when_places_exist():
    old, new = placed(1, 2, moved=True, idea={"id": "IDEA-9"}), placed(2, 1, moved=True,
                                                                       idea={"id": "IDEA-9"})
    older_first = {**old, "order": (3, 0, 9, "", "C1")}
    assert O.resolve({"C1": older_first, "C2": new}, "IDEA-9", "P") == "C2"


def test_newest_of_idea_and_the_estimate(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data")}
    for n, seq in ((1, 2), (2, 1)):                  # the older one stands behind the newer
        S.create_campaign(cfg, {"id": f"C{n}", "state": "QUEUED", "project": "P", "lean": {},
                                "idea": {"id": "IDEA-9"}, "created_at": f"2026-01-0{n}"})
        S.write_state(cfg, f"C{n}", {**S.read_state(cfg, f"C{n}"),
                                     "place": {"band": 3, "seq": seq}}, place=True)
    entries = OF.ref_entries(cfg, OF.ref_states(cfg))
    assert entries["C1"]["created_at"] == "2026-01-01"
    assert O.resolve(entries, "IDEA-9", "P") == "C2"

    class Seen(Exception):
        pass

    def entry(cfg_, state, aliases, newest_of_idea):
        raise Seen(newest_of_idea("IDEA-9")["id"])

    monkeypatch.setattr(OF, "_entry", entry)
    monkeypatch.setattr(OF, "mode_for", lambda cfg_, project: ("suggest", []))
    with pytest.raises(Seen, match="C2"):
        OF.gather(cfg)


def test_an_estimate_drops_the_place_of_an_unmoved_campaign():
    def job(cid, seq, moved):
        return {"st": {"id": cid, "state": "QUEUED", "priority": 3, "created_at": cid,
                       "place": {"band": 3, "seq": seq, "moved": moved}},
                "after": set(), "take": "queued", "took": (100, 100), "floor": None}

    for moved in (False, True):
        schedule = OF._schedule([job("C1", 1, False), job("C2", 2, moved)], 1)
        assert (schedule({"C2": 1}, {})["C2"] < schedule({}, {})["C2"]) is not moved
    ends = OF._schedule([job("C1", 2, True), job("C2", 1, True)], 1)({}, {})
    assert ends["C2"] < ends["C1"]                  # the forecast follows the places
