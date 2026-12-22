"""SPEC-0619: per-node `work_s` / `wait_s` and the overlay's `time` totals."""
import datetime as dt
import json
from pathlib import Path

import pytest

from fixtures.dashboard_data import DRILL, seed_drill
from nightwright.agentic import flow as FL
from nightwright.agentic import flowread as FLR
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import campaign as CP

pytestmark = pytest.mark.fast

T0 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)
PARENTS = {n["parent"] for n in FL.definition()["nodes"] if n["parent"]}
LEAVES = tuple(n["id"] for n in FL.definition()["nodes"] if n["id"] not in PARENTS)


def _ts(minutes):
    return (T0 + dt.timedelta(minutes=minutes)).isoformat()


def _moves(*steps):
    """`(minute, to)` steps after QUEUED as transition events."""
    out, cur = [], "QUEUED"
    for minute, to in steps:
        out.append({"type": "transition", "from": cur, "to": to, "ts": _ts(minute)})
        cur = to
    return out


def _run(persona, start, minutes, status="ok"):
    return {"persona": persona, "started_at": _ts(start), "status": status, "loop": 0,
            "duration_s": None if minutes is None else minutes * 60.0, "cost_usd": 1.0}


def _gate(start, minutes, *, started=True):
    event = {"type": "gate", "ts": _ts(start + minutes), "duration_s": minutes * 60.0}
    return {**event, "started_at": _ts(start)} if started else event


def _state(state, **extra):
    return {"id": "c1", "state": state, "created_at": _ts(0), **extra}


def _overlay(state, ledger, runs=(), now=120):
    return FL.overlay(state, ledger, runs=list(runs), now=T0 + dt.timedelta(minutes=now))


def _figures(doc, *ids):
    return {i: (doc["nodes"][i]["work_s"], doc["nodes"][i]["wait_s"]) for i in ids}


def _time(wall, work, wait, pending=0, off_work=0, off_wait=0, queue=0):
    return {"wall_s": wall, "work_s": work, "wait_s": wait, "queue_s": queue,
            "pending_s": pending, "off_node_work_s": off_work, "off_node_wait_s": off_wait}


def _finished():
    """A queue wait, a gate fix loop with a timed-out run, two overlapping reviewers, a park."""
    ledger = _moves((10, "OPENING"), (11, "IMPLEMENTING"), (18, "GATING"), (20, "TRIAGING"),
                    (21, "IMPLEMENTING"), (25, "GATING"), (26, "REVIEWING"), (40, "PARKED"),
                    (100, "CLOSING"), (102, "MERGED"))
    ledger += [_gate(18, 2), _gate(25, 1, started=False), {"type": "close", "ts": _ts(102)}]
    runs = [_run("implementer", 12, 5), _run("gate_triager", 20, 1),
            _run("implementer", 21, 4, "timeout"), _run("review_marshal", 27, 1),
            _run("conformance_reviewer", 29, 6), _run("test_reviewer", 30, 6),
            _run("review_triager", 38, 1), _run("mystery", 100, 1)]
    return _overlay(_state("MERGED"), ledger, runs, now=500)


def test_work_and_wait_of_a_finished_campaign():
    doc = _finished()
    assert _figures(doc, *LEAVES) == {
        "spec_write": (None, None), "spec_review": (None, None),
        "implement": (540, 780),            # queue and opening wait; the timed-out run is work
        "gate_run": (180, 0), "gate_triage": (60, 0),
        "review_packet": (60, 60),
        "reviewers": (420, 60),             # overlapping reviewers count once
        "collator": (None, None),
        "review_triage": (60, 180),         # idle before the triager and after it
        "divergence": (None, None),
        "close": (0, 3660),                 # the park waits for the step it resumes into
        "delivered": (0, 0)}
    assert doc["time"] == _time(6120, 1380, 4740, off_work=60, queue=600)


def test_node_and_off_node_figures_sum_to_the_totals():
    doc = _finished()
    nodes, total = doc["nodes"], doc["time"]
    for key, off in (("work_s", "off_node_work_s"), ("wait_s", "off_node_wait_s")):
        assert sum(nodes[i][key] or 0 for i in LEAVES) + total[off] == total[key]
    assert total["wait_s"] == total["wall_s"] - total["work_s"] - total["pending_s"]


def test_work_outside_the_window_is_clipped():
    ledger = _moves((10, "OPENING"), (11, "IMPLEMENTING"), (18, "GATING"), (20, "CLOSING"),
                    (22, "MERGED"))
    ledger += [_gate(21, 5), {"type": "close", "ts": _ts(22)}]      # the gate ends after it
    runs = [_run("implementer", -5, 8),                             # starts before created_at
            _run("implementer", 12, 5), _run("mystery", 20, 10)]
    doc = _overlay(_state("MERGED"), ledger, runs, now=500)
    assert _figures(doc, "implement", "gate_run", "close") == {
        "implement": (480, 600), "gate_run": (60, 120), "close": (0, 0)}
    assert doc["time"] == _time(1320, 600, 720, off_work=120, queue=420)


def test_a_group_is_the_sum_of_its_reached_leaves():
    doc = _finished()
    assert _figures(doc, "spec", "gates", "review") == {
        "spec": (None, None), "gates": (240, 0), "review": (540, 300)}


def test_the_other_figures_of_a_node_do_not_move():
    node = _finished()["nodes"]["implement"]
    assert {k: node[k] for k in ("visits", "time_s", "cost_usd", "runs")} == {
        "visits": 2, "time_s": 660, "cost_usd": 2.0, "runs": 2}


def test_a_campaign_with_nothing_recorded():
    doc = _overlay(_state("QUEUED"), [], now=5)
    assert _figures(doc, *LEAVES) == {i: (None, None) for i in LEAVES}
    assert doc["time"] == _time(300, 0, 300, off_wait=300, queue=300)


IMPLEMENTED = ((10, "OPENING"), (11, "IMPLEMENTING"))


# SPEC-0622: queue wait is the idle time in QUEUED alone
@pytest.mark.parametrize("state,steps,now,queue,wait", [
    # queued ten minutes, then an opening minute that is wait but not queue wait
    ("MERGED", (*IMPLEMENTED, (12, "MERGED")), 500, 600, 720),
    # parked and waiting time are not in it
    ("PARKED", (*IMPLEMENTED, (12, "PARKED")), 60, 600, 3600),
    ("WAITING", (*IMPLEMENTED, (12, "WAITING")), 60, 600, 3600),
    ("QUEUED", (), 45, 2700, 2700),
])
def test_queue_seconds_are_the_idle_time_in_queued(state, steps, now, queue, wait):
    ledger = _moves(*steps)
    if state == "MERGED":
        ledger.append({"type": "close", "ts": _ts(12)})
    time = _overlay(_state(state), ledger, now=now)["time"]
    assert (time["queue_s"], time["wait_s"]) == (queue, wait)


def test_a_campaign_never_queued_has_no_queue_seconds():
    ledger = [{"type": "transition", "from": "QUEUED", "to": "IMPLEMENTING", "ts": _ts(0)}]
    time = _overlay(_state("IMPLEMENTING"), ledger, now=30)["time"]
    assert (time["queue_s"], time["wait_s"]) == (0, 1800)


def test_work_during_the_queue_is_not_queue_wait():
    ledger = _moves(*IMPLEMENTED)
    time = _overlay(_state("IMPLEMENTING"), ledger, [_run("implementer", 2, 5)], now=30)["time"]
    assert time["queue_s"] == 300


@pytest.mark.parametrize("gates,figures,time", [
    ([], (0, 0), _time(1800, 300, 780, pending=720, queue=600)),
    # a recorded gate in the open visit: idle before it is wait, only the tail is pending
    ([_gate(19, 1)], (60, 60), _time(1800, 360, 840, pending=600, queue=600)),
])
def test_live_gating_tail_is_pending(gates, figures, time):
    ledger = _moves(*IMPLEMENTED, (18, "GATING")) + gates
    doc = _overlay(_state("GATING"), ledger, [_run("implementer", 12, 5)], now=30)
    assert _figures(doc, "gate_run")["gate_run"] == figures
    assert doc["time"] == time


@pytest.mark.parametrize("state,extra,leaf", [
    ("WAITING", {"waiting": {"resume_to": "GATING"}}, "gate_run"),
    ("WAITING", {"waiting": {"resume_to": "QUEUED"}}, "implement"),
    ("WAITING", {}, "implement"),
    ("PARKED", {"park": {"resume_to": "REVIEWING"}}, "review_packet"),
    ("PARKED", {"park": {"resume_to": "CLOSING"}}, "close"),
    ("PARKED", {"park": {}}, "implement"),
])
def test_live_held_campaign_waits_for_where_it_resumes(state, extra, leaf):
    ledger = _moves(*IMPLEMENTED, (18, state))
    doc = _overlay(_state(state, **extra), ledger, [_run("implementer", 11, 7)], now=30)
    before = 660                                    # queue and opening, on implement
    assert doc["nodes"][leaf]["wait_s"] == 720 + (before if leaf == "implement" else 0)
    assert doc["nodes"]["implement"]["wait_s"] == before + (720 if leaf == "implement" else 0)
    assert doc["time"]["off_node_wait_s"] == 0


def test_idle_review_time_is_on_the_next_reviewing_run():
    ledger = _moves(*IMPLEMENTED, (12, "GATING"), (13, "REVIEWING"))
    doc = _overlay(_state("REVIEWING"), ledger, [_run("findings_collator", 16, 1)], now=20)
    assert _figures(doc, "collator", "review_triage") == {
        "collator": (60, 180), "review_triage": (0, 180)}


def test_a_running_run_counts_up_to_now():
    ledger = _moves(*IMPLEMENTED)
    doc = _overlay(_state("IMPLEMENTING"), ledger,
                   [_run("implementer", 12, None, "running")], now=30)
    assert _figures(doc, "implement")["implement"] == (1080, 720)


def test_a_run_without_a_duration_ends_at_the_next_transition():
    ledger = _moves(*IMPLEMENTED, (15, "GATING"), (16, "CLOSING"))
    doc = _overlay(_state("CLOSING"), ledger,
                   [_run("implementer", 12, None, "interrupted")], now=20)
    assert doc["nodes"]["implement"]["work_s"] == 180
    doc = _overlay(_state("IMPLEMENTING"), _moves(*IMPLEMENTED),
                   [_run("implementer", 12, None, "interrupted")], now=20)
    assert doc["nodes"]["implement"]["work_s"] == 0


def test_a_gate_outside_gating_is_still_gate_run_work():
    ledger = _moves(*IMPLEMENTED, (12, "CLOSING")) + [_gate(13, 2)]
    doc = _overlay(_state("CLOSING"), ledger, now=20)
    assert doc["nodes"]["gate_run"]["visits"] == 0
    assert _figures(doc, "gate_run", "close") == {"gate_run": (120, 0), "close": (0, 360)}


def _write_campaign(cfg, cid, state, ledger):
    root = Path(S.campaign_dir(cfg, cid))
    root.mkdir(parents=True)
    (root / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (root / "ledger.jsonl").write_text(
        "".join(json.dumps({"seq": i, **e}) + "\n" for i, e in enumerate(ledger)),
        encoding="utf-8")


def test_an_orphaned_run_does_not_absorb_the_park(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    start = {"type": "run.start", "ts": _ts(12), "run_id": "001-implementer",
             "persona": "implementer"}
    ledger = _moves(*IMPLEMENTED, (15, "PARKED"))
    state = _state("PARKED", park={"resume_to": "IMPLEMENTING"})
    _write_campaign(cfg, "c1", state, [*ledger[:2], start, ledger[2]])
    events = S.read_ledger(cfg, "c1")
    doc = FLR.campaign_overlay(cfg, "c1", state, events, now=T0 + dt.timedelta(minutes=60))
    assert _figures(doc, "implement")["implement"] == (180, 3420)
    assert doc["time"] == _time(3600, 180, 3420, queue=600)


def test_building_the_documents_writes_nothing(tmp_path):
    cfg = seed_drill(tmp_path)["cfg"]
    root = Path(cfg["data_dir"])

    def tree():
        return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) if p.is_file() else None
                for p in root.rglob("*")}
    before = tree()
    now = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    overlay = FLR.campaign_overlay(cfg, DRILL, S.read_state(cfg, DRILL),
                                   S.read_ledger(cfg, DRILL), now=now)
    drilldown = CP.build(cfg, DRILL)
    aggregate = FLR.AggregateReader(cfg).read(now=now)
    assert tree() == before
    assert "time" in overlay and "time" in drilldown["flow"]
    assert "time" not in aggregate and aggregate["sample"]["campaigns"]
    assert all("work_s" not in n and "wait_s" not in n for n in aggregate["nodes"].values())


def _spent(persona, cost, frac, loop=0):
    return {**_run(persona, 12, 1), "cost_usd": cost, "budget_frac": frac, "loop": loop}


def test_a_node_carries_the_highest_budget_share_of_its_runs():
    """SPEC-0624: the maximum, never a mean; a group counts its leaves' runs."""
    runs = [_spent("implementer", 1.0, 0.25), _spent("implementer", 4.0, 0.98),
            _spent("implementer", 1.0, None), _spent("conformance_reviewer", 2.0, 0.4),
            _spent("test_reviewer", 3.0, 1.04), _spent("gate_triager", None, None)]
    doc = _overlay(_state("REVIEWING"), _moves((10, "OPENING"), (11, "IMPLEMENTING")), runs)
    got = {i: doc["nodes"][i]["budget_frac"] for i in doc["nodes"]}
    assert (got["implement"], got["reviewers"], got["review"]) == (0.98, 1.04, 1.04)
    assert got["gate_triage"] is None and got["close"] is None
    assert all("budget_frac" in row for row in doc["nodes"].values())


@pytest.mark.parametrize("runs,want", [
    ([], 0),
    ([_spent("implementer", 2.0, 0.1)], 0),                                    # no loop
    ([_spent("implementer", 2.0, 0.1), _spent("implementer", 1.25, 0.1, 1),
      _spent("gate_triager", 0.5, 0.1, 2), _spent("implementer", None, None, 1),
      _spent("implementer", -1.0, None, 1)], 1.75),
    ([_spent("mystery", 0.3, None, 1), _spent("implementer", 0.1, 0.1, 1)], 0.4),   # unplaced
])
def test_loop_cost_is_the_cost_of_fix_loop_runs(runs, want):
    assert _overlay(_state("IMPLEMENTING"), [], runs)["loop_cost_usd"] == want
