"""SPEC-0886: no wait for shared files alone on held work, on hand-built facts and on a tick."""
import pytest

from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_history as H
from nightwright.agentic import ordering_store as ST

from test_order_auto import changes, refs, set_mode, share, tick, world  # noqa: F401
from test_order_drop_wait import camp, facts, removals
from test_order_suggestions_integration import campaign, nw, set_slots, set_state

pytestmark = pytest.mark.fast

OWN = {"by": "ordering"}
HIST = {"P": {"files": {"r": {"samples": 14, "conflicts": 1, "repair_s": 600}},
              "typical_s": 3600}}


def one(n, state="QUEUED", **kw):
    """A campaign whose footprint is the file `r`; its waits are ordering's."""
    kw.setdefault("files", ["r"])
    kw.setdefault("by", OWN)
    return camp(n, state, **kw)


def adds(f):
    return [(r["target"], r["edit"]["add_wait"]["ref"])
            for r in O.compute(f)["suggestions"] if r["rule"] == "add_wait"]


def apply_all(f):
    """Apply the first removal or addition, compute again, until nothing is left."""
    for _ in range(30):
        found = O.compute(f)["suggestions"]
        if not found:
            return f
        f = O.with_edit(f, found[0]["edit"], {"by": "ordering", "at": "t"})
    raise AssertionError("the order does not settle")


def waits_of(f, cid_):
    return [a["ref"] for a in f["campaigns"][cid_]["after"]]


def test_no_wait_on_a_queued_item_that_waits():
    assert adds(facts(one(1), one(2))) == [("C2", "IDEA-1")]
    assert adds(facts(one(1, after=["IDEA-9"]), one(2))) == []


@pytest.mark.parametrize("state,kw,waits", [
    ("IMPLEMENTING", {}, True),
    ("WAITING", {"slot_item": False, "resume_to": "IMPLEMENTING"}, False),
    ("WAITING", {"slot_item": True, "resume_to": "IMPLEMENTING"}, True),
    ("WAITING", {"slot_item": False, "resume_to": "GATING", "diff": ["r"]}, True),
    ("PARKED", {"resume_to": "IMPLEMENTING"}, False),
])
def test_held_states(state, kw, waits):
    assert bool(adds(facts(one(1, state, **kw), one(2)))) is waits


def test_a_wait_added_in_this_computation_makes_its_holder_held():
    assert adds(facts(one(1), one(2), one(3))) == [("C2", "IDEA-1"), ("C3", "IDEA-1")]


def test_a_needed_wait_is_still_added_on_a_held_item():
    assert adds(facts(one(1, after=["IDEA-9"]), one(2), yes=[(2, 1)])) == [("C2", "IDEA-1")]


def test_the_own_wait_on_a_held_item_is_removed():
    (r,) = removals(facts(one(1, after=["IDEA-9"]), one(2, after=["IDEA-1"])))
    assert (r["target"], r["edit"]["drop_wait"]["add"]) == ("C2", [])
    assert (r["own_lapsed"], r["locked"], r["why"], r["cheap"]) == (True, False, "held", [])
    assert removals(facts(one(1), one(2, after=["IDEA-1"]))) == []


@pytest.mark.parametrize("by", [{"by": b} for b in ("human", "steward", "conductor", "agent")])
def test_another_actors_wait_stays(by):
    f = facts(one(1, after=["IDEA-9"]), one(2, after=["IDEA-1"], by=by), free_slots=4,
              history=HIST)
    assert removals(f) == []


@pytest.mark.parametrize("reason", ["needs", "adds", "depends", "text"])
def test_a_wait_with_another_reason_stays(reason):
    y = one(1, after=["IDEA-9"], added=["new.py"] if reason == "adds" else [])
    x = one(2, after=["IDEA-1"], named=["new.py"] if reason == "adds" else [],
            depends_on=["IDEA-1"] if reason == "depends" else [],
            text="after IDEA-1 lands" if reason == "text" else "")
    f = facts(y, x, yes=[(2, 1)] if reason == "needs" else (), free_slots=4, history=HIST)
    assert removals(f) == []


def test_four_items_behind_a_blocked_one_leave_one_startable():
    """2026-12-29 03:21: four items wait behind one that needs an unbuilt item."""
    f = facts(one(1, files=["a", "b"], after=["IDEA-9"]),
              *(one(n, files=[path], after=["IDEA-1"])
                for n, path in ((2, "a"), (3, "a"), (4, "b"), (5, "b"))))
    assert [r["target"] for r in removals(f)] == ["C2", "C3", "C4", "C5"]
    after = apply_all(f)
    assert [waits_of(after, f"C{n}") for n in (2, 3, 4, 5)] == [[], ["IDEA-2"], [], ["IDEA-4"]]


def behind(*, yes=(), x=None, needed=None, others=()):
    """C3 waits for C2, which waits for C1: C3 shares a file with C2 only."""
    return facts(one(1, **{"files": ["other"], **(needed or {})}), one(2, after=["IDEA-1"],
                 files=["r"], by={"by": "human"}), one(3, after=["IDEA-2"], **(x or {})),
                 *others, yes=yes)


def test_a_released_node_x_needs_gets_the_wait_held_or_not():
    for needed in ({}, {"after": ["IDEA-9"]}):
        (r,) = [r for r in removals(behind(yes=[(3, 1)], needed=needed)) if r["target"] == "C3"]
        assert (r["target"], r["edit"]["drop_wait"]["add"]) == ("C3", ["C1"])


@pytest.mark.parametrize("why", ["removed", "cycle", "follow_up"])
def test_the_old_wait_stays_when_the_needed_wait_cannot_be_added(why):
    f = behind(yes=[(3, 1)])
    camps = f["campaigns"]
    if why == "removed":
        camps["C3"]["after_removed"] = [{"ref": "IDEA-1", "by": "human", "at": "t"}]
    elif why == "follow_up":
        camps["C1"]["follow_ups"] = ["C1"]
    else:
        camps["C1"]["after"] = [{"ref": "C3", "kind": "campaign", "by": "human"}]
        camps["C1"]["waits"] = {"C3": ["C3"]}
    assert [r for r in removals(f) if r["target"] == "C3"] == []


def test_a_released_node_without_a_shared_file_or_reason_is_not_added():
    for needed in ({}, {"files": []}):                     # the second: unknown footprint
        (r,) = [r for r in removals(behind(needed=needed)) if r["target"] == "C3"]
        assert r["edit"]["drop_wait"]["add"] == []


@pytest.mark.parametrize("held,added", [(False, ["C1"]), (True, [])])
def test_a_released_node_that_only_shares_files_is_added_unless_held(held, added):
    f = facts(one(1, **({"after": ["IDEA-9"]} if held else {})),
              one(2, after=["IDEA-1", "IDEA-8"], by={"by": "human"}),
              one(3, after=["IDEA-2"]))
    (r,) = [r for r in removals(f) if r["target"] == "C3"]
    assert r["edit"]["drop_wait"]["add"] == added


def test_the_wait_stays_when_another_campaign_would_lose_what_it_needs():
    f = facts(one(1, after=["IDEA-9"]), one(2, after=["IDEA-1"]),
              one(3, after=["IDEA-2"], files=["other"], by={"by": "human"}), yes=[(3, 1)])
    assert [r for r in removals(f) if r["target"] == "C2"] == []


def test_the_older_drop_rule_adds_no_shared_only_wait_on_held_work():
    def made(held):
        f = facts(one(1, **({"state": "PARKED", "resume_to": "IMPLEMENTING"} if held else {})),
                  one(2, files=["b"], after=["IDEA-1"], by={"by": "human"}),
                  one(3, after=["IDEA-2"], by={"by": "human"}))
        (r,) = [r for r in removals(f) if r["target"] == "C3"]
        return r["edit"]["drop_wait"]["add"]

    assert made(False) == ["C1"]
    assert made(True) == []


@pytest.mark.parametrize("kw", [{"free_slots": 0}, {"free_slots": 4, "history": {}}])
def test_an_own_wait_stays_with_full_slots_or_no_history(kw):
    assert removals(facts(one(1), one(2, after=["IDEA-1"]), **{"history": HIST, **kw})) == []


def test_a_needed_wait_is_added_also_on_a_cheap_pair():
    assert adds(facts(one(1), one(2), yes=[(2, 1)], free_slots=4, history=HIST))


def test_a_dismissed_removal_or_notice_is_not_made_again():
    f = facts(one(1, after=["IDEA-9"]), one(2, after=["IDEA-1"]))
    (r,) = removals(f)
    assert removals({**f, "dismissed": [r["id"]]}) == []
    cheap = facts(one(1), one(2), free_slots=4, history=HIST)
    (note,) = O.compute(cheap)["notices"]
    out = O.compute({**cheap, "dismissed": [note["id"]]})
    assert out == {"suggestions": [], "notices": []}


def test_a_cheap_removal_is_not_undone_by_full_slots():
    f = facts(one(1), one(2, after=["IDEA-1"]), free_slots=4, history=HIST)
    (r,) = removals(f)
    assert (r["why"], r["cheap"]) == ("cheap", [["C2", "C1"]])
    f = O.with_edit(f, r["edit"], {"by": "ordering", "at": "t"})
    f["released"] = r["cheap"]
    for free in (0, 4, 0, 4):
        out = O.compute({**f, "free_slots": free})
        assert out["suggestions"] == []
        assert "run together" in out["notices"][0]["reason"]


def test_a_removed_wait_comes_back_with_a_new_id_once_its_ground_is_gone():
    f = facts(one(1), one(2))
    (first,) = O.compute(f)["suggestions"]
    (again,) = O.compute({**f, "lapsed": {"C2 C1": "t"}})["suggestions"]
    assert again["id"] != first["id"] and again["edit"] == first["edit"]
    costly = {"P": {"files": {"r": {"samples": 14, "conflicts": 9, "repair_s": 600}},
                    "typical_s": 3600}}
    assert adds({**f, "released": [["C2", "C1"]], "history": costly, "free_slots": 4})


@pytest.mark.parametrize("mode", ["suggest", "auto"])
def test_the_tick_removes_the_own_wait_on_held_work(world, mode):
    share(world)
    set_mode(world.cfg)
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002"))
    set_mode(world.cfg, mode)
    set_state(world.cfg, "SPEC-0001", "PARKED")
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002")) == []
    assert [c.get("why") for c in changes(world.cfg)] == [None, "held"]
    set_mode(world.cfg)
    set_state(world.cfg, "SPEC-0001", "QUEUED")
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002"))


def test_an_undone_held_removal_is_not_made_again(world):
    share(world)
    set_mode(world.cfg)
    tick(world.cfg)
    set_state(world.cfg, "SPEC-0001", "PARKED")
    tick(world.cfg)
    nw("order", "undo", changes(world.cfg)[-1]["id"], "--by", "conductor")
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002"))
    assert [c["status"] for c in changes(world.cfg)][-1] == "undone"
    assert len(changes(world.cfg)) == 2


def test_the_tick_removes_a_cheap_wait_once_and_adds_it_back_when_costly(world, monkeypatch):
    row = {"samples": 14, "conflicts": 1, "repair_s": 600}
    share(world)
    set_mode(world.cfg)
    set_slots(world.cfg, 1)
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002"))           # no history yet
    monkeypatch.setattr(H, "summarize", lambda *a, **k: {
        "files": {"pyproject.toml": row}, "typical_s": 3600})
    for slots in (4, 1, 4, 1, 4):
        set_slots(world.cfg, slots)
        tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002")) == []
    assert [c.get("why") for c in changes(world.cfg)] == [None, "cheap"]
    assert F.collect(world.cfg)["released"]
    assert ST.load(world.cfg)["measure"]["together"]
    row["conflicts"] = 9
    set_slots(world.cfg, 5)                                 # moves the change key
    tick(world.cfg)
    assert refs(campaign(world.cfg, "SPEC-0002"))


def test_the_facts_carry_each_projects_history(world):
    got = F.collect(world.cfg)
    (history,) = got["history"].values()
    assert history == {"files": {}, "typical_s": None}


def test_the_older_drop_rule_adds_no_wait_on_a_pair_let_go_as_cheap():
    f = facts(one(1), one(2, files=["b"], after=["IDEA-1"], by={"by": "human"}),
              one(3, after=["IDEA-2"], by={"by": "human"}), history=HIST,
              released=[["C3", "C1"]])
    (r,) = [r for r in removals(f) if r["target"] == "C3"]
    assert r["edit"]["drop_wait"]["add"] == []


def test_a_shared_only_wait_a_person_removed_is_left_out_of_the_edit():
    f = facts(one(1), one(2, after=["IDEA-1"], by={"by": "human"}), one(3, after=["IDEA-2"]))
    (r,) = [r for r in removals(f) if r["target"] == "C3"]
    assert r["edit"]["drop_wait"]["add"] == ["C1"]
    f["campaigns"]["C3"]["after_removed"] = [{"ref": "IDEA-1", "by": "human", "at": "t"}]
    (r,) = [r for r in removals(f) if r["target"] == "C3"]
    assert r["edit"]["drop_wait"]["add"] == []


def behind_a_parked_item(yes=()):
    """C3 waits for C2, which waits for the parked C1; C4 waits for C3 and shares `r`."""
    by = {"by": "human"}
    return facts(one(1, "PARKED", resume_to="IMPLEMENTING"),
                 one(2, files=["b"], after=["IDEA-1"], by=by), one(3, after=["IDEA-2"], by=by),
                 one(4, after=["IDEA-3"], by=by), yes=yes)


def test_another_waiter_brings_no_shared_only_wait_on_held_work():
    (r,) = [r for r in removals(behind_a_parked_item()) if r["target"] == "C3"]
    assert r["edit"]["drop_wait"]["add"] == []


def test_the_old_wait_stays_when_another_waiter_needs_the_held_work():
    f = behind_a_parked_item(yes=[(4, 1)])
    assert [r for r in removals(f) if r["target"] == "C3"] == []


def two_nodes(*, first=None, second=None, yes=()):
    """C2's one own `after` entry stands for C1 and C5."""
    return facts(one(1, **(first or {})),
                 one(2, after=["IDEA-1"], waits={"IDEA-1": ["IDEA-1", "IDEA-5"]}),
                 one(5, **(second or {})), yes=yes)


HELD = {"after": ["IDEA-9"]}


def on_c2(f):
    return [r for r in removals(f) if r["target"] == "C2"]


def test_an_entry_for_two_held_nodes_is_removed_with_both_pairs():
    (r,) = on_c2(two_nodes(first=HELD, second=HELD))
    assert (r["why"], r["pairs"]) == ("held", [["C2", "C1"], ["C2", "C5"]])


@pytest.mark.parametrize("kw", [{"first": HELD}, {"second": HELD},
                                {"first": HELD, "second": HELD, "yes": [(2, 5)]}])
def test_an_entry_for_two_nodes_stays_while_one_of_them_is_worth_waiting_for(kw):
    assert on_c2(two_nodes(**kw)) == []
