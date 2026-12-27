"""SPEC-0802: a place in the queue set by hand, its Undo and the priority changes around it."""
import json
import threading

import pytest
from click.testing import CliRunner

import waits

from nightwright.agentic import order_hand as OH
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli

pytestmark = pytest.mark.fast


@pytest.fixture
def cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data")}


def add(cfg, cid, priority=3, state="QUEUED", n=None, **kw):
    n = n or ord(cid[0])
    S.create_campaign(cfg, {"id": cid, "state": state, "priority": priority, "project": "P",
                            "spec_id": f"SPEC-{n:04d}", "created_at": f"2026-01-01T00:00:{n % 60:02d}Z",
                            "lean": {}, **kw})


def order(cfg):
    queued = [s for s in S.list_campaigns(cfg) if s["state"] == "QUEUED"]
    return "".join(s["id"] for s in sorted(queued, key=Q.admission_key))


def place(cfg, cid):
    return S.read_state(cfg, cid).get("place")


def set_state(cfg, cid, state):
    S.write_state(cfg, cid, {**S.read_state(cfg, cid), "state": state})


def prioritize(cfg, cid, priority, by="human"):
    plan = Q.plan_prioritize(cfg, cid, priority, by=by)
    Q.apply_prioritize(cfg, plan)
    return plan


@pytest.fixture
def abcd(cfg):
    for cid in "ABCD":
        add(cfg, cid)
    return cfg


def test_without_places_the_order_is_priority_then_age(cfg):
    add(cfg, "A", 3)
    add(cfg, "B", 1)
    add(cfg, "C", 3)
    assert order(cfg) == "BAC"
    assert all(place(cfg, c) is None for c in "ABC")


def test_move_first_last_and_between(abcd):
    assert OH.move(abcd, "C", "A") == {"campaign": "C", "from": 3, "to": 1}
    assert order(abcd) == "CABD"
    OH.move(abcd, "C", None)
    assert order(abcd) == "ABDC"
    OH.move(abcd, "A", "D")
    assert order(abcd) == "BADC"
    assert [r["campaign"] for r in Q.backlog_view(abcd, readiness=lambda s: (True, []))] == list("BADC")
    states = S.list_campaigns(abcd)
    assert [s["id"] for s in Q.pick_admissions(states, 0, 2, lambda s: (True, []))] == ["B", "A"]
    assert [s["id"] for s in Q.slot_order([], states)] == list("BADC")


def test_move_across_groups_takes_the_band_of_the_neighbour_and_keeps_priority(cfg):
    add(cfg, "A", 1)
    add(cfg, "B", 2)
    add(cfg, "C", 4)
    OH.move(cfg, "C", "B")                       # below A: band 1
    assert order(cfg) == "ACB" and place(cfg, "C")["band"] == 1
    assert S.read_state(cfg, "C")["priority"] == 4
    OH.move(cfg, "B", "A")                       # first: the band of the one below
    assert order(cfg) == "BAC" and place(cfg, "B")["band"] == 1
    assert place(cfg, "C")["moved"] and place(cfg, "B")["moved"] and not place(cfg, "A")["moved"]


def test_a_later_arrival_stands_behind_the_placed_ones_of_its_band_or_better(cfg):
    add(cfg, "A", 2)
    add(cfg, "B", 4)
    OH.move(cfg, "B", "A")                       # B and A are both band 2 now
    add(cfg, "C", 2)
    add(cfg, "D", 1)
    add(cfg, "E", 3)
    assert order(cfg) == "DBACE"
    add(cfg, "F", 5)
    assert order(cfg) == "DBACEF"


def test_a_moved_item_that_waits_is_not_admitted(abcd):
    OH.move(abcd, "D", "A")
    picks = Q.pick_admissions(S.list_campaigns(abcd), 0, 1,
                              lambda s: (s["id"] != "D", ["C is not done"]))
    assert [s["id"] for s in picks] == ["A"]


def test_slot_order_keeps_waiting_first_within_a_band(abcd):
    add(abcd, "W", 3, state="WAITING", waiting={"since": "2026-02-01T00:00:00Z"})
    add(abcd, "V", 4, state="WAITING", waiting={"since": "2026-01-01T00:00:00Z"})
    OH.move(abcd, "D", "A")
    states = {s["id"]: s for s in S.list_campaigns(abcd)}
    got = Q.slot_order([states["V"], states["W"]], [states[c] for c in "ABCD"])
    assert [s["id"] for s in got] == list("WDABCV")


def test_parked_keeps_its_rank_through_later_moves(abcd):
    OH.move(abcd, "C", "B")                      # A C B D
    set_state(abcd, "C", "PARKED")
    OH.move(abcd, "D", "A")                      # D A B, C still after A
    set_state(abcd, "C", "QUEUED")
    assert order(abcd) == "DACB"


def test_parked_first_item_yields_to_the_place_given_after_it(abcd):
    OH.move(abcd, "B", "A")                      # B A C D
    set_state(abcd, "B", "PARKED")
    OH.move(abcd, "C", "A")                      # C goes first among the queued
    set_state(abcd, "B", "QUEUED")
    assert order(abcd) == "BCAD"                 # B keeps its rank before A
    assert len({place(abcd, c)["seq"] for c in "ABCD"}) == 4


def test_the_move_is_noted_and_refusals_write_nothing(abcd):
    set_state(abcd, "D", "OPENING")
    for args, why in [(("D", "A"), "no longer queued"), (("A", "D"), "no longer queued"),
                      (("A", "B"), "already stands there"), (("C", None), "already stands there")]:
        with pytest.raises(OH.Refused, match=why):
            OH.move(abcd, *args)
    with pytest.raises(ValueError, match="another campaign"):
        OH.move(abcd, "A", "A")
    assert OH.load_moves(abcd) == [] and all(place(abcd, c) is None for c in "ABCD")
    OH.move(abcd, "B", "A")
    (note,) = [e for e in S.read_ledger(abcd, "B") if e["type"] == "note"]
    assert note["text"] == "moved in the queue by hand: 2 → 1" and note["by"] == "human"
    assert "ordered" not in S.read_state(abcd, "B")


def test_an_empty_queue_and_a_single_item(cfg):
    with pytest.raises(OH.Refused):
        OH.move(cfg, "A", None)
    with pytest.raises(OH.Refused, match="no move to undo"):
        OH.undo(cfg)
    add(cfg, "A")
    with pytest.raises(OH.Refused, match="already stands there"):
        OH.move(cfg, "A", None)


def test_undo_last_and_undo_all(abcd):
    OH.move(abcd, "C", "A")                      # CABD
    OH.move(abcd, "D", "A")                      # CDAB
    assert OH.undo(abcd) == 1
    assert order(abcd) == "CABD" and len(OH.load_moves(abcd)) == 1
    OH.move(abcd, "D", "C")
    assert OH.undo(abcd, all_=True) == 2
    assert order(abcd) == "ABCD" and OH.load_moves(abcd) == []
    assert all(place(abcd, c) is None for c in "ABCD")


@pytest.mark.parametrize("all_,pruned", [(True, False), (False, True), (True, True)])
def test_undo_makes_a_later_arrival_unplaced_again(cfg, all_, pruned):
    add(cfg, "A")
    add(cfg, "B")
    OH.move(cfg, "B", "A")
    add(cfg, "C")
    OH.move(cfg, "C", "B")                       # places C
    if pruned:
        set_state(cfg, "C", "MERGED")            # its entry goes; C is out of the queue
        add(cfg, "D")
        OH.move(cfg, "D", "B")
        set_state(cfg, "D", "OPENING")           # places D, and its entry goes too
        set_state(cfg, "D", "QUEUED")
        set_state(cfg, "D", "MERGED")
        add(cfg, "E")
        S.write_state(cfg, "E", {**S.read_state(cfg, "E"),
                                 "place": {"band": 3, "seq": 0, "moved": False}}, place=True)
    OH.undo(cfg, all_=all_)
    assert order(cfg) == ("ABE" if pruned else "ABC")
    assert place(cfg, "E" if pruned else "C") is None


def test_entries_of_campaigns_that_left_are_pruned(abcd):
    OH.move(abcd, "C", "A")
    OH.move(abcd, "B", "C")
    set_state(abcd, "B", "OPENING")
    assert [m["campaign"] for m in OH.listed_moves(abcd)] == ["C"]
    OH.move(abcd, "D", "C")
    assert [m["campaign"] for m in OH.load_moves(abcd)] == ["C", "D"]
    set_state(abcd, "C", "PARKED")
    set_state(abcd, "D", "OPENING")
    (row,) = OH.listed_moves(abcd)
    assert row["campaign"] == "C" and row["parked"] and row["title"]


@pytest.mark.parametrize("text", ["{", '{"a": 1}', '[{"id": "x"}]'])
def test_an_unreadable_record_refuses_move_and_undo_but_not_admission(abcd, text):
    OH.moves_path(abcd).write_text(text)
    assert OH.listed_moves(abcd) is None
    for call in (lambda: OH.move(abcd, "B", "A"), lambda: OH.move(abcd, "B", "A", write=False),
                 lambda: OH.undo(abcd)):
        with pytest.raises(OH.Refused, match="cannot be read"):
            call()
    assert order(abcd) == "ABCD"
    prioritize(abcd, "B", 1)
    assert order(abcd) == "BACD" and OH.moves_path(abcd).read_text() == text


def test_a_tick_with_an_older_state_does_not_write_the_old_place_back(abcd):
    stale = S.read_state(abcd, "B")
    OH.move(abcd, "B", "A")
    assert Q._write_snapshot(abcd, "B", stale)
    assert order(abcd) == "BACD"
    stale = S.read_state(abcd, "B")
    OH.undo(abcd)
    Q._write_snapshot(abcd, "B", stale)
    assert place(abcd, "B") is None


def test_a_move_waits_for_the_item_lock(abcd):
    done = threading.Event()
    with S.item_lock(abcd, "B"):
        t = threading.Thread(target=lambda: (OH.move(abcd, "B", "A"), done.set()))
        t.start()
        assert not done.wait(0.2)
    waits.join(t)
    assert order(abcd) == "BACD"


@pytest.mark.parametrize("by", ["agent", "conductor"])
def test_a_change_that_is_not_a_persons_leaves_a_moved_campaign(abcd, by):
    OH.move(abcd, "C", "A")
    plan = prioritize(abcd, "C", 5, by=by)
    assert order(abcd) == "CABD" and plan["keeps_place"]
    assert S.read_state(abcd, "C")["priority"] == 5
    notes = [e["text"] for e in S.read_ledger(abcd, "C") if e["type"] == "note"]
    assert notes[-1].endswith("it keeps the place a person gave it")
    assert [m["campaign"] for m in OH.load_moves(abcd)] == ["C"]
    # an item nobody moved goes to its new group
    prioritize(abcd, "B", 2, by=by)
    assert place(abcd, "B") is None and order(abcd) == "BCAD"


def test_a_persons_change_moves_it_and_undo_does_not_reverse_that(abcd):
    OH.move(abcd, "C", "A")
    OH.move(abcd, "D", "A")                      # CDAB
    prioritize(abcd, "C", 5)
    assert order(abcd) == "DABC" and place(abcd, "C") is None
    assert [m["campaign"] for m in OH.load_moves(abcd)] == ["D"]
    assert "C" not in OH.load_moves(abcd)[0]["before"]
    OH.undo(abcd, all_=True)
    assert S.read_state(abcd, "C")["priority"] == 5 and place(abcd, "C") is None
    assert order(abcd) == "ABDC"


def test_the_same_priority_again_keeps_the_place(abcd):
    OH.move(abcd, "C", "A")
    prioritize(abcd, "C", 3)
    assert order(abcd) == "CABD"


def test_the_record_file_is_in_the_data_dir(abcd, tmp_path):
    OH.move(abcd, "C", "A")
    (entry,) = json.loads((tmp_path / "data" / "queue_moves.json").read_text())
    assert entry["campaign"] == "C" and entry["from"] == 3 and entry["before"]["A"] is None


def test_a_campaign_that_leaves_while_the_move_is_made(abcd, monkeypatch):
    listed = OH._states(abcd)
    monkeypatch.setattr(OH, "_states", lambda cfg: listed)
    set_state(abcd, "C", "OPENING")
    with pytest.raises(OH.Refused, match="no longer queued"):
        OH.move(abcd, "C", "A")
    assert OH.load_moves(abcd) == [] and all(place(abcd, c) is None for c in "ABCD")
    set_state(abcd, "D", "MERGED")               # another one left: it gets no place
    OH.move(abcd, "B", "A")
    assert place(abcd, "D") is None and place(abcd, "B")["seq"] == 1


@pytest.mark.parametrize("call", [lambda c: OH.move(c, "B", "A"),
                                  lambda c: prioritize(c, "B", 1),
                                  lambda c: ST._apply_one(
                                      c, {"id": "x", "reason": "r", "edit": {"prioritize": {
                                          "campaign": "B", "priority": 1}}},
                                      write=True, named=True, by="human", why=None,
                                      for_human=False)], ids=["move", "priority", "suggestion"])
def test_the_order_lock_is_taken_before_the_item_lock(abcd, call):
    done = threading.Event()
    with S.order_lock(abcd):
        t = threading.Thread(target=lambda: (call(abcd), done.set()))
        t.start()
        assert not done.wait(0.2)
        with S.item_lock(abcd, "B"):             # not held while it waits for the order lock
            pass
    waits.join(t)
    assert done.is_set() and order(abcd) == "BACD"


def test_prioritize_says_the_place_is_kept(abcd, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: abcd)
    OH.move(abcd, "C", "A")
    args = ["queue", "prioritize", "C", "5", "--by", "conductor", "--yes"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert "it keeps the place a person gave it" in result.output


@pytest.mark.parametrize("state,moved,locked", [
    ("QUEUED", True, True), ("PARKED", True, True), ("QUEUED", False, False),
    ("WAITING", True, False)])
def test_the_order_facts_mark_a_moved_campaign(cfg, state, moved, locked):
    add(cfg, "A", state=state)
    entry = {}
    OF._add_schedule_facts(entry, {**S.read_state(cfg, "A"),
                                   "place": {"band": 3, "seq": 1, "moved": moved}}, None)
    assert entry["place_locked"] is locked


@pytest.mark.parametrize("all_", [False, True], ids=["last", "all"])
def test_undo_restores_held_campaigns_too(abcd, all_):
    OH.move(abcd, "C", "A")                      # CABD
    OH.move(abcd, "D", "C")                      # DCAB
    set_state(abcd, "C", "PARKED")
    set_state(abcd, "B", "OPENING")
    OH.undo(abcd, all_=all_)
    set_state(abcd, "C", "QUEUED")
    set_state(abcd, "B", "QUEUED")
    if all_:
        assert order(abcd) == "ABCD" and all(place(abcd, c) is None for c in "ABCD")
    else:
        assert order(abcd) == "CABD"
        assert [place(abcd, c)["seq"] for c in "CABD"] == [1, 2, 3, 4]


@pytest.mark.parametrize("all_,state", [(False, "PARKED"), (True, "PARKED"), (False, "OPENING")])
def test_undo_unplaces_a_held_campaign_the_entry_does_not_name(cfg, all_, state):
    add(cfg, "A")
    add(cfg, "B")
    OH.move(cfg, "B", "A")                       # the entry that undo takes: no C in it
    add(cfg, "C")
    add(cfg, "D")
    OH.move(cfg, "D", "B")                       # places C
    set_state(cfg, "D", "MERGED")                # that entry is pruned
    assert place(cfg, "C")
    set_state(cfg, "C", state)
    OH.undo(cfg, all_=all_)
    assert place(cfg, "C") is None
    set_state(cfg, "C", "QUEUED")
    assert order(cfg) == "ABC"


def test_an_opening_campaign_keeps_its_rank_through_a_move(abcd):
    OH.move(abcd, "C", "B")                      # ACBD
    set_state(abcd, "C", "OPENING")
    OH.move(abcd, "D", "A")                      # D A B, C still after A
    assert place(abcd, "C")["seq"] == 3
    set_state(abcd, "C", "QUEUED")
    assert order(abcd) == "DACB"


def test_a_change_for_a_human_is_a_persons(abcd):
    OH.move(abcd, "C", "A")
    Q.apply_prioritize(abcd, Q.plan_prioritize(abcd, "C", 5, by="conductor", for_human=True))
    assert place(abcd, "C") is None and order(abcd) == "ABDC"
    assert OH.load_moves(abcd) == []
