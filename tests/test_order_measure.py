"""SPEC-0886: the measured cost of ordering waits, and `nw queue order stats`."""
import datetime as dt
import json
import time
from types import SimpleNamespace

import pytest

from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_history as H
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import store as S
from nightwright.agentic import waits as W

from test_order_auto import cid, set_mode, share, tick, world  # noqa: F401
from test_order_drop_wait import camp, facts
from test_order_suggestions_integration import nw, set_slots, set_state

pytestmark = pytest.mark.fast


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=time.time())
    monkeypatch.setattr(ST.time, "time", lambda: now.t)
    monkeypatch.setattr(W, "load_periods", lambda cfg: ())
    return now


def wait(cid_, project="P", only_own=True, on=("C1",), rate=None, shared_only=True):
    return {"campaign": cid_, "ref": "IDEA-1", "project": project, "on": list(on),
            "files": ["r"], "rate": rate, "only_own": only_own, "shared_only": shared_only}


def record(clock, *waits, free=1, items=0):
    return {"measure": {"last": clock.t, "waits": list(waits), "free_slots": free,
                        "slot_items": items}, "entries": {}}


def sums(rec, project="P"):
    (row,) = rec["measure"]["days"][project].values()
    return row


def test_waited_and_empty_slot_time(clock):
    rec = record(clock, wait("C2"), wait("C3"), wait("C4", only_own=False))
    clock.t += 100
    assert ST._accrue({}, rec)
    assert (sums(rec)["waited_s"], sums(rec)["empty_s"], sums(rec)["empty_clock_s"]) == (
        200, 100, 100)
    assert list(rec["measure"]["clock"].values()) == [100]


def test_no_empty_slot_time_without_an_empty_slot(clock):
    rec = record(clock, wait("C2"), free=1, items=1)
    clock.t += 100
    ST._accrue({}, rec)
    assert (sums(rec)["waited_s"], sums(rec)["empty_s"]) == (100, 0)
    assert "clock" not in rec["measure"]


def test_one_tick_adds_at_most_300_seconds(clock):
    rec = record(clock, wait("C2"))
    clock.t += 3000
    ST._accrue({}, rec)
    assert sums(rec)["waited_s"] == 300


def test_nothing_is_added_under_a_usage_limit(clock, monkeypatch):
    at = dt.datetime.fromtimestamp(clock.t).astimezone()
    monkeypatch.setattr(W, "load_periods", lambda cfg: (
        W.Period(at, at + dt.timedelta(hours=1), "claude", None),))
    rec = record(clock, wait("C2"))
    clock.t += 100
    ST._accrue({}, rec)
    assert "days" not in rec["measure"]
    assert rec["measure"]["last"] == clock.t            # not added later either


def test_an_ended_wait_counts_what_it_avoided(clock, monkeypatch):
    states = {"C1": "MERGED", "C9": "ABANDONED", "C6": "ABANDONED"}
    monkeypatch.setattr(ST, "_state_of", lambda cfg, c: states.get(c, "QUEUED"))
    rec = record(clock, wait("C2", rate=0.25), wait("C3"), wait("C4", on=("C9",), rate=1),
                 wait("C5", rate=1, shared_only=False), wait("C6", rate=1))
    ST._remeasure({}, rec, {"campaigns": {}}, {"notices": []})
    assert (sums(rec)["avoided"], sums(rec)["unrated"]) == (0.25, 1)
    assert rec["measure"]["waits"] == []


def test_the_stored_waits_and_their_rates():
    f = facts(camp(1, files=["r"], waits={}), camp(2, files=["r"], after=["IDEA-1"],
                                                    by={"by": "ordering"}))
    f["campaigns"]["C2"]["waits"] = {"IDEA-1": ["IDEA-1"]}
    f["history"] = {"P": {"files": {"r": {"samples": 10, "conflicts": 5, "repair_s": 1}}}}
    (got,) = ST._own_waits(f)
    assert (got["campaign"], got["on"], got["files"], got["rate"], got["only_own"],
            got["shared_only"]) == ("C2", ["C1"], ["r"], 0.5, True, True)


def own_wait_facts(**kw):
    """C2 waits for C1 by ordering; `r` is their shared file."""
    f = facts(camp(1, files=["r"], waits={}),
              camp(2, files=["r"], after=["IDEA-1"], by={"by": "ordering"}), **kw)
    f["history"] = {"P": {"files": {"r": {"samples": 9, "conflicts": 5, "repair_s": 1}}}}
    return f


@pytest.mark.parametrize("change,only_own,shared_only", [
    ("none", True, True), ("person_wait", False, True), ("dep", False, True),
    ("dep_on_it", False, False), ("needs", True, False),
])
def test_what_holds_or_justifies_a_stored_wait(change, only_own, shared_only):
    f = own_wait_facts(yes=[(2, 1)] if change == "needs" else ())
    second = f["campaigns"]["C2"]
    if change == "person_wait":
        second["after"].append({"ref": "IDEA-9", "kind": "idea", "by": "human"})
        second["waits"]["IDEA-9"] = ["IDEA-9"]
    elif change.startswith("dep"):
        second["depends_on"] = ["IDEA-1" if change == "dep_on_it" else "IDEA-9"]
    (got,) = ST._own_waits(f)
    assert (got["only_own"], got["shared_only"]) == (only_own, shared_only)
    assert got["rate"] is None                          # nine samples are too few


@pytest.mark.parametrize("state", ["IMPLEMENTING", "WAITING", "PARKED"])
def test_only_queued_waits_are_stored(state):
    f = own_wait_facts()
    f["campaigns"]["C2"]["state"] = state
    assert ST._own_waits(f) == []


def test_a_cheap_pair_is_recorded_once_when_both_are_in_flight(clock, monkeypatch):
    state = {"C1": "IMPLEMENTING", "C2": "QUEUED"}
    monkeypatch.setattr(ST, "_state_of", lambda cfg, c: state[c])
    notice = {"cheap": ["C2", "C1"], "project": "P", "files": ["r"]}
    rec, empty = {"entries": {}}, {"campaigns": {}}
    ST._remeasure({}, rec, empty, {"notices": [notice]})
    assert rec["measure"]["together"]["C1 C2"]["at"] is None
    state["C2"] = "GATING"
    ST._remeasure({}, rec, empty, {"notices": [notice]})
    started = clock.t
    clock.t += 50
    ST._remeasure({}, rec, empty, {"notices": [notice]})
    (row,) = rec["measure"]["together"].values()
    assert row["at"] == started


def test_the_change_key_moves_with_the_slots_and_a_freed_slot(world):
    before = ST.change_key(world.cfg)
    set_slots(world.cfg, 7)
    slots = ST.change_key(world.cfg)
    assert slots != before
    st = S.list_campaigns(world.cfg)[0]
    S.write_state(world.cfg, st["id"], {**st, "state": "CLOSING"})
    closing = ST.change_key(world.cfg)
    S.write_state(world.cfg, st["id"], {**st, "state": "CLOSING",
                                        "closing": {"resolve": {"x": 1}}})
    assert ST.change_key(world.cfg) != closing


def test_an_unchanged_tick_measures_without_gathering(world, clock, monkeypatch):
    share(world)
    set_mode(world.cfg)
    tick(world.cfg)
    tick(world.cfg)
    assert ST.load(world.cfg)["measure"]["waits"]
    monkeypatch.setattr(F, "gather", lambda *a, **k: pytest.fail("gathered"))
    clock.t += 60
    tick(world.cfg)
    project = next(iter(ST.load(world.cfg)["measure"]["days"]))
    (row_,) = ST.load(world.cfg)["measure"]["days"][project].values()
    assert row_["waited_s"] == pytest.approx(60, abs=1)


def test_a_failure_in_measurement_is_journaled_and_the_tick_still_refreshes(world, monkeypatch):
    def broken(*a):
        raise RuntimeError("boom")

    seen = []
    monkeypatch.setattr(ST, "_accrue", broken)
    monkeypatch.setattr(ST, "_remeasure", broken)
    monkeypatch.setattr(ST, "_journal_failed", lambda cfg, e: seen.append(str(e)))
    share(world)
    set_mode(world.cfg)
    tick(world.cfg)
    assert ST.load(world.cfg)["changes"] and "boom" in seen


def measured_record(clock):
    day = dt.date.fromtimestamp(clock.t).isoformat()
    old = (dt.date.fromtimestamp(clock.t) - dt.timedelta(days=10)).isoformat()
    day_row = {"waited_s": 7200, "empty_s": 3600, "empty_clock_s": 3600, "avoided": 0.5,
               "unrated": 1}
    return {"schema": ST.SCHEMA, "key": None, "watched": [], "entries": {}, "measure": {
        "days": {"P": {day: day_row, old: day_row}, "Q": {day: day_row}},
        "clock": {day: 3600, old: 3600},
        "together": {"A B": {"project": "P", "pair": ["B", "A"], "files": ["r"],
                             "at": clock.t - 60},
                     "C D": {"project": "Q", "pair": ["C", "D"], "files": ["r"],
                             "at": clock.t - 10 * 86400},
                     "E F": {"project": "P", "pair": ["E", "F"], "files": ["r"],
                             "at": None}}}}


def test_stats_per_project_and_days(world, clock):
    ST._save(world.cfg, measured_record(clock))
    path = H.cache_path(world.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)

    def row(merged, conflicts=(), repairs=()):
        return {"project": "P", "start": 0, "merged": merged, "files": ["r"],
                "conflicts": list(conflicts), "repairs": list(repairs)}

    path.write_text(json.dumps({"schema": H.SCHEMA, "campaigns": {
        "A": row(100), "B": row(200, [[150, ["r"]]], [[160, 1800]])}}))
    got = ST.stats(world.cfg)["measured"]
    assert got == {"days": 7, "waited_h": 4.0, "empty_slot_h": 2.0, "empty_clock_h": 1.0,
                   "conflicts_avoided": 1.0, "unrated_waits": 2, "run_together": 1,
                   "together_conflicted": 1, "repair_h": 0.5}
    one = ST.stats(world.cfg, "P", days=30)["measured"]
    assert (one["waited_h"], one["empty_clock_h"], one["run_together"]) == (4.0, 2.0, 1)
    assert ST.stats(world.cfg, "Q", days=30)["measured"]["run_together"] == 1
    out = json.loads(nw("order", "stats", "--json", "--days", "30", "--project", "P"))
    assert out["measured"] == one
    text = nw("order", "stats")
    for line in ("waited_h  4.0", "empty_slot_h  2.0", "empty_clock_h  1.0",
                 "conflicts_avoided  1.0", "run_together  1", "total  open 0"):
        assert line in text


def test_stats_with_no_data_and_a_damaged_cache(world):
    H.cache_path(world.cfg).parent.mkdir(parents=True, exist_ok=True)
    H.cache_path(world.cfg).write_text("[")
    got = ST.stats(world.cfg)["measured"]
    assert got.pop("days") == 7 and set(got.values()) == {0}


def test_stats_refuses_less_than_a_day(world):
    with pytest.raises(AssertionError, match="--days"):
        nw("order", "stats", "--days", "0")


def test_a_tick_skips_measuring_under_a_held_lock_or_an_unreadable_record(world, clock):
    ST._save(world.cfg, {"schema": ST.SCHEMA, "key": None, "watched": [], "entries": {},
                         **{"measure": record(clock, wait("C2"))["measure"]}})
    clock.t += 100
    with ST._locked(world.cfg):
        ST._measure_tick(world.cfg)
    assert "days" not in ST.load(world.cfg)["measure"]
    ST.record_path(world.cfg).write_text("{broken")
    ST._measure_tick(world.cfg)
    assert ST.lapsed_facts(world.cfg) == ([], {})
    assert ST.record_path(world.cfg).read_text() == "{broken"


def test_undone_and_dismissed_removals_release_nothing(world):
    change = {"campaign": "C2", "edit": "drop_wait", "added": [], "why": "cheap", "at": "t",
              "cheap": [["C2", "C1"]], "pairs": [["C2", "C1"]]}
    ST._save(world.cfg, {"schema": ST.SCHEMA, "key": None, "watched": [], "entries": {},
                         "changes": [{**change, "id": "a", "status": "made"},
                                     {**change, "id": "b", "status": "undone",
                                      "cheap": [["X", "Y"]]},
                                     {**change, "id": "c", "status": "dismissed",
                                      "pairs": [["X", "Y"]]}]})
    assert ST.lapsed_facts(world.cfg) == ([["C2", "C1"]], {"C2 C1": "t"})
