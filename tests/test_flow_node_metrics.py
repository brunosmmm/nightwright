"""SPEC-0619: per-node `work_s` / `wait_s` and the overlay's `time` totals."""
import datetime as dt
import json
from pathlib import Path

import pytest
from identity_fixtures import without_names_files

from fixtures.dashboard_data import DRILL, seed_drill
from nightwright.agentic import flow as FL
from nightwright.agentic import flowread as FLR
from nightwright.agentic import followups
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


def _time(wall, work, wait, pending=0, off_work=0, off_wait=0, queue=0, parked=0):
    return {"wall_s": wall, "work_s": work, "wait_s": wait, "queue_s": queue,
            "pending_s": pending, "parked_s": parked,
            "off_node_work_s": off_work, "off_node_wait_s": off_wait}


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
        "close": (0, 60),                   # the park is nobody's wait
        "delivered": (0, 0)}
    assert doc["time"] == _time(2520, 1380, 1140, off_work=60, queue=600, parked=3600)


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
    # parked and waiting time are not in it; parked time is not wait either (SPEC-0628)
    ("PARKED", (*IMPLEMENTED, (12, "PARKED")), 60, 600, 720),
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
    held = 0 if state == "PARKED" else 720          # parked time is no node's wait (SPEC-0628)
    assert doc["nodes"]["implement"]["wait_s"] == before + (held if leaf == "implement" else 0)
    if leaf != "implement":
        assert doc["nodes"][leaf]["wait_s"] == (held or None)
    assert doc["time"]["off_node_wait_s"] == 0
    assert doc["time"]["parked_s"] == 720 - held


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
    assert _figures(doc, "implement")["implement"] == (180, 720)
    assert doc["time"] == _time(900, 180, 720, queue=600, parked=2700)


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
    assert without_names_files(tree()) == without_names_files(before)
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


# ---- SPEC-0625: gate counts, timeouts and finding groups -------------------------------------

def _red(ok=False, **result):
    return {"type": "gate", "ok": ok, "results": [{"ok": ok, "required": True, **result}]}


def test_gate_counts_and_timeouts():
    ledger = [_red(ok=True), _red(), _red(timed_out=True), _red(interrupted=True),
              _red(timed_out=True, required=False)]
    runs = [_run("implementer", 1, 1, status="timeout"), _run("review_triager", 2, 1, status="timeout"),
            _run("implementer", 3, 1)]
    nodes = _overlay(_state("GATING"), ledger, runs)["nodes"]
    assert (nodes["gate_run"]["gate_ok"], nodes["gate_run"]["gate_fail"]) == (1, 3)
    assert {i: nodes[i]["timeouts"] for i in
            ("gate_run", "gates", "implement", "review_triage", "review", "close")} == {
        "gate_run": 1, "gates": 1, "implement": 1, "review_triage": 1, "review": 1, "close": 0}
    assert "gate_ok" not in nodes["gates"]


@pytest.mark.parametrize("state,finished", [("MERGED", True), ("ABANDONED", True),
                                            ("HANDED_OFF", True), ("PARKED", False)])
def test_finished_follows_the_terminal_states(state, finished):
    assert _overlay(_state(state), [])["finished"] is finished


def _finding(title, persona="test_reviewer", severity="minor", files=("a.py",), detail="d"):
    return {"type": "finding", "persona": persona, "severity": severity, "title": title,
            "files": list(files), "detail": detail}


def _fix():
    return {"type": "transition", "to": "IMPLEMENTING", "reason": "review_fix"}


def _said(persona, ok=True, **status):
    return {"type": "run.end", "persona": persona, "verdict_ok": ok,
            "verdict": {"prior_status": [{"id": k, "status": v} for k, v in status.items()]}}


def _key(title, files=("a.py",)):
    return followups.finding_key("SPEC-1", title, list(files))


def _groups(ledger, reports=()):
    leaves = FL._persona_leaves(())
    return FL.finding_groups("SPEC-1", ledger, leaves, reports)


def test_findings_group_by_fingerprint():
    groups = _groups([
        _finding("Race in  the loop", files=("b.py", "a.py")),
        _finding("race in the loop", files=("a.py", "b.py"), detail="x" * 2000),
        _finding("race in the loop", files=("c.py",)),
        _finding("noise", severity="info"),
        _finding("implementer blocker", "implementer", "major", (), "no network\nmore"),
        _finding("implementer blocker", "implementer", "major", (), "no disk")])
    assert sorted(g["title"] for g in groups) == sorted(
        ["no network", "no disk", "race in the loop", "race in the loop"])
    merged = next(g for g in groups if g["files"] == ["a.py", "b.py"])
    assert len(merged["detail"]) == 1000 and merged["loops"] == [1] and merged["status"] is None


def test_loops_count_fix_transitions_and_survive_a_budget_reset():
    ledger = [_finding("t"), _fix(), _finding("t"),
              {"type": "retry", "reset_loops": True}, _fix(), _fix(), _fix(),
              _said("test_reviewer", **{_key("t"): "open"}),       # the packet would call this loop 1
              _fix(), _said("test_reviewer", ok=False, **{_key("t"): "fixed"}),
              _said("test_reviewer", **{_key("unknown"): "open"})]
    [group] = _groups(ledger)
    assert group["loops"] == [1, 2, 5] and group["status"] == "open"


@pytest.mark.parametrize("tail,reports,status", [
    ([], (), None),
    ([_fix(), _said("test_reviewer", **{_key("t"): "fixed"})], (), "fixed"),
    ([_fix(), _said("test_reviewer", **{_key("t"): "fixed"}), _finding("t")], (), "open"),
    ([_said("a", **{_key("t"): "fixed"}), _said("b", **{_key("t"): "open"})], (), "open"),
    ([_said("a", **{_key("t"): "open"}), _said("b", **{_key("t"): "fixed"})], (), "fixed"),
    ([_said("a", **{_key("t"): "open"})], ((_key("t"), None, None, "waived"),), "waived"),
])
def test_finding_status(tail, reports, status):
    [group] = _groups([_finding("t")] + tail, reports)
    assert group["status"] == status
    assert None not in group["loops"]


def test_finding_severity_node_and_order():
    # "low once" comes before "low twice", so only the loop count puts the latter first
    groups = _groups([
        _finding("waived", severity="blocker"), _finding("done", severity="blocker"),
        _finding("low once", severity="nit"), _finding("low once"),
        _finding("low twice", persona="close"), _fix(), _finding("low twice", persona="close"),
        _finding("high once", "implementer", "major"),
        _finding("high once", "implementer", "must_fix"),
        _finding("was high", severity="critical"), _finding("was high", "nobody", "nit"),
        _said("test_reviewer", **{_key("done"): "fixed"})],
        ((_key("waived"), None, None, "waived"),))
    assert [g["title"] for g in groups] == [
        "high once", "was high", "low twice", "low once", "waived", "done"]
    by = {g["title"]: g for g in groups}
    assert (by["was high"]["severity"], by["was high"]["node"]) == ("critical", None)
    assert (by["high once"]["severity"], by["low once"]["severity"]) == ("must_fix", "minor")
    assert by["was high"]["personas"] == ["test_reviewer", "nobody"]
    assert (by["low twice"]["node"], by["high once"]["node"]) == ("close", "implement")
    assert by["done"]["node"] == "reviewers"


def test_waived_findings_come_from_the_packets(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    cdir = S.campaign_dir(cfg, "c1")
    cdir.mkdir(parents=True)
    (cdir / "packet-loop-1.json").write_text("{not json", encoding="utf-8")
    (cdir / "packet-loop-2.json").write_text(json.dumps({"findings": [
        {"id": _key("t"), "status": "waived", "loop": 7}, {"id": "other", "status": "open"}]}),
        encoding="utf-8")
    doc = FLR.campaign_overlay(cfg, "c1", _state("PARKED", spec_id="SPEC-1"), [_finding("t")],
                               now=T0 + dt.timedelta(minutes=5))
    [group] = doc["findings"]
    assert (group["status"], group["loops"]) == ("waived", [1])


# SPEC-0628: parked time is left out of wall and wait, and reported on its own


def _parked_midway(park):
    """Queued, implementing, parked `park` minutes mid-campaign, resumed and merged."""
    back = 20 + park
    ledger = _moves(*IMPLEMENTED, (20, "PARKED"), (back, "QUEUED"), (back + 5, "IMPLEMENTING"),
                    (back + 15, "CLOSING"), (back + 17, "MERGED"))
    ledger.append({"type": "close", "ts": _ts(back + 17)})
    runs = [_run("implementer", 12, 5), _run("implementer", back + 6, 8)]
    return _overlay(_state("MERGED"), ledger, runs, now=back + 500)


def test_a_longer_park_changes_only_the_parked_seconds():
    short, long = _parked_midway(3), _parked_midway(60_000)
    assert (short["time"].pop("parked_s"), long["time"].pop("parked_s")) == (180, 3_600_000)
    assert short["time"] == long["time"]
    assert _figures(short, *LEAVES) == _figures(long, *LEAVES)


def test_two_parks_add_up_and_a_queued_wait_between_them_counts():
    ledger = _moves(*IMPLEMENTED, (15, "PARKED"), (25, "QUEUED"), (30, "PARKED"),
                    (60, "QUEUED"), (62, "IMPLEMENTING"))
    doc = _overlay(_state("IMPLEMENTING"), ledger, now=70)
    assert doc["time"] == _time(1800, 0, 1800, queue=1020, parked=2400)


def test_a_campaign_parked_while_queued_keeps_its_queue_wait():
    ledger = _moves((5, "PARKED"))
    doc = _overlay(_state("PARKED", park={"resume_to": "QUEUED"}), ledger, now=65)
    assert doc["time"]["queue_s"] == doc["time"]["wait_s"] == doc["time"]["wall_s"] == 300
    assert doc["time"]["parked_s"] == 3600


def test_a_live_parked_campaign_stops_at_the_park():
    ledger = _moves(*IMPLEMENTED, (20, "PARKED"))
    state = _state("PARKED", park={"resume_to": "IMPLEMENTING"})
    runs = [_run("implementer", 12, None, "running")]
    early, late = (_overlay(state, ledger, runs, now=n) for n in (30, 9000))
    assert (early["time"].pop("parked_s"), late["time"].pop("parked_s")) == (600, 538_800)
    assert early["time"] == late["time"]
    assert early["time"]["wall_s"] == 1200
    assert _figures(early, *LEAVES) == _figures(late, *LEAVES)


def test_a_gate_ending_after_the_park_stays_work():
    ledger = _moves(*IMPLEMENTED, (12, "GATING"), (15, "PARKED")) + [_gate(14, 3)]
    time = _overlay(_state("PARKED"), ledger, now=47)["time"]
    assert (time["work_s"], time["parked_s"], time["wall_s"]) == (180, 1800, 1020)
    assert time["wall_s"] == time["work_s"] + time["wait_s"] + time["pending_s"]


def test_a_later_item_of_a_packet_is_not_a_waived_finding(tmp_path):                 # SPEC-0688 AC13
    from nightwright.agentic.packet import LATER_EVIDENCE
    cfg = {"data_dir": str(tmp_path)}
    cdir = S.campaign_dir(cfg, "c1")
    cdir.mkdir(parents=True)
    (cdir / "packet-loop-2.json").write_text(json.dumps({"findings": [
        {"id": _key("later"), "status": "waived", "evidence": LATER_EVIDENCE},
        {"id": _key("old"), "status": "waived", "evidence": "triager waiver: taste"}]}),
        encoding="utf-8")
    doc = FLR.campaign_overlay(cfg, "c1", _state("PARKED", spec_id="SPEC-1"),
                               [_finding("later"), _finding("old")],
                               now=T0 + dt.timedelta(minutes=5))
    status = {g["title"]: g["status"] for g in doc["findings"]}
    assert status["old"] == "waived" and status["later"] != "waived"
