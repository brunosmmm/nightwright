"""SPEC-0772, tick by tick: the limit holds, waiting campaigns get the next slot, finished work is
capped by project. Agent runs, opens, gates and closes are faked at the tick's own seams."""
import copy
import datetime as dt
from concurrent.futures import Future

import pytest

from nightwright.agentic import events as E
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import snapshot as SNAP
from test_agentic_events import _cfg

pytestmark = pytest.mark.integration

RESOLVE = {"resolve": {"conflicts": ["a"], "target": "main", "target_sha": "x", "pre_head": "y",
                       "fork": "z", "branch": "b"}}
AGO = "2026-01-01T00:00:00+00:00"


class World:
    def __init__(self, tmp_path, monkeypatch):
        self.cfg = _cfg(tmp_path)
        self.slots, self.runs, self.red = 4, [], set()
        monkeypatch.setattr(Q, "slots_for", lambda *a, **kw: self.slots)
        monkeypatch.setattr(Q.P, "project_config",
                            lambda *a: {**copy.deepcopy(Q.P.PROJECT_DEFAULTS), "_root": str(tmp_path)})
        monkeypatch.setattr(Q.RM, "is_red", lambda cfg, project: project in self.red)
        monkeypatch.setattr(Q, "_red_main_step", lambda *a, **kw: None)
        monkeypatch.setattr(Q, "backlog_readiness", lambda *a: (True, []))
        monkeypatch.setattr(Q, "_do_open", lambda ctx, st: None)
        monkeypatch.setattr(Q, "_apply", lambda ctx, st, res: {"campaign": st["id"]})
        plan = Q.plan_step

        def planned(st, *a, **kw):
            step = plan(st, *a, **kw)
            return Q.Step("none") if step.kind in ("gate", "close", "open", "park") else step

        def prepared(ctx, st, *a):
            self.runs.append(st["id"])
            return "r", None, 0.0

        monkeypatch.setattr(Q, "plan_step", planned)
        monkeypatch.setattr(Q, "_prepare_run", prepared)
        monkeypatch.setattr(Q, "_prepare_reviews",
                            lambda ctx, pg, st, *a: self.runs.append(st["id"]))
        monkeypatch.setattr(Q, "_submit", lambda *a: None)
        monkeypatch.setattr(Q, "_hold_local_backend_before_prepare", lambda *a: False)

    def add(self, cid, state, *, project="P", **fields):
        S.create_campaign(self.cfg, {
            "id": cid, "kind": "implement", "spec_id": cid, "project": project, "priority": 3,
            "profile": "balanced", "state": state, "created_at": AGO, "repo": {"base": "main"},
            "cost": {"total_usd": 0.0, "cap_usd": 10.0}, **fields})
        return cid

    def granted(self, cid, state="IMPLEMENTING", **fields):
        return self.add(cid, state, slot={"since": AGO}, **fields)

    def get(self, cid):
        return S.read_state(self.cfg, cid)

    def move(self, cid, to):
        Q._transition(self.cfg, self.get(cid), to, "test")

    def held(self):
        return Q.slot_ids(S.list_campaigns(self.cfg))

    def tick(self, **kw):
        self.runs = []
        report = Q.tick(self.cfg, **kw)
        assert len(self.held()) <= self.slots, sorted(self.held())
        return report

    def waits(self, cid):
        return [(e["cause"], e.get("detail"))
                for e in S.read_ledger(self.cfg, cid, types=["wait"])]


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_gating_and_closing_hold_no_slot(w):                                    # AC1
    for n in range(3):
        w.add(f"close{n}", "CLOSING", closing={})
    w.add("gate", "GATING")
    w.add("new", "QUEUED")
    w.tick()
    assert w.get("new")["state"] == "OPENING" and "slot" in w.get("new")


def test_a_returning_campaign_waits_in_its_state_then_goes_first(w):       # AC2, AC3, AC9
    w.slots = 1
    w.granted("holder")
    w.add("back", "GATING")
    w.move("back", "TRIAGING")
    w.add("older", "QUEUED")
    for _ in range(3):
        w.tick()
        assert "back" not in w.runs and w.get("back")["state"] == "TRIAGING"
    assert ("campaign_slot", None) in w.waits("back")
    sett = {**E.settings(w.cfg), "stuck_after_s": 0}
    later = dt.datetime.now().astimezone() + dt.timedelta(hours=5)
    assert "back" not in [r["campaign"] for r in E.stuck_items(w.cfg, later, sett)]
    w.move("holder", "GATING")
    w.tick()
    assert "back" in w.runs and w.get("older")["state"] == "QUEUED"
    assert "slot_wait" not in w.get("back")
    # the stuck clock starts no earlier than the grant
    sett = {**sett, "stuck_after_s": 600}
    soon = dt.datetime.now().astimezone() + dt.timedelta(seconds=60)
    assert "back" not in [r["campaign"] for r in E.stuck_items(w.cfg, soon, sett)]


def test_the_longest_wait_goes_first_and_a_priority_before_it(w):               # AC3
    w.slots = 0
    w.add("second", "IMPLEMENTING", slot_wait={"since": "2026-01-03T00:00:00+00:00"})
    w.add("first", "IMPLEMENTING", slot_wait={"since": "2026-01-02T00:00:00+00:00"})
    w.add("urgent", "QUEUED", priority=1)
    order = []
    for slots in (1, 2, 3):
        w.slots = slots
        w.tick()
        order += [c for c in sorted(w.held()) if c not in order]
    assert order == ["urgent", "first", "second"]


def test_a_conflict_resolution_waits_for_a_slot_and_keeps_its_closing(w):       # AC4
    w.slots = 1
    w.granted("holder")
    w.add("conflict", "CLOSING", closing=dict(RESOLVE, attempts=2))
    w.tick()
    assert "conflict" not in w.runs
    assert w.get("conflict")["closing"]["attempts"] == 2 and "slot_wait" in w.get("conflict")
    w.move("holder", "GATING")
    w.tick()
    assert "conflict" in w.runs


def test_the_repair_of_a_red_project_gets_the_next_slot(w):                     # AC5
    w.slots = 1
    w.red = {"P"}
    w.granted("holder")
    w.add("urgent", "QUEUED", priority=1, project="Q")
    w.add("repair", "QUEUED", priority=5, kind="fixforward")
    w.add("fix-merge", "QUEUED", kind="merge", fixes_red=True)
    w.add("plain-merge", "QUEUED", kind="merge")
    w.add("revert", "QUEUED", kind="revert")
    w.tick()
    for cid in ("fix-merge", "plain-merge", "revert"):
        assert w.get(cid)["state"] == "OPENING" and "slot" not in w.get(cid)
    assert w.get("repair")["state"] == "QUEUED"
    w.move("holder", "GATING")
    w.tick()
    assert w.get("repair")["state"] == "OPENING" and w.get("urgent")["state"] == "QUEUED"


def test_a_project_with_too_much_finished_work_starts_nothing_new(w):     # AC6, AC9
    for n in range(4):
        w.add(f"close{n}", "CLOSING", closing={})
    w.add("parked", "PARKED", park={"reason": "human"})
    w.add("new", "QUEUED", priority=1)
    w.add("other", "QUEUED", project="Q")
    w.add("merge", "QUEUED", kind="merge")
    w.tick()
    assert w.get("new")["state"] == "QUEUED" and w.waits("new") == [("other", "merge_pile")]
    assert w.get("other")["state"] == "OPENING" and w.get("merge")["state"] == "OPENING"
    sett = {**E.settings(w.cfg), "ready_grace_s": 0}
    later = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    assert E.ready_not_admitted_items(w.cfg, later, sett) == []
    assert [r.get("project_cap") for r in Q.backlog_view(w.cfg)] == [True]
    # ...and it reaches the page, with the reason in words
    for rows in (Q.dashboard_payload(w.cfg)["backlog"], SNAP.build(w.cfg)["backlog"]["rows"]):
        (row,) = rows
        assert row["campaign"] == "new" and row["project_cap"] is True
        assert row["why"] == "P has too much finished work to merge"
    w.red = {"P"}
    w.add("repair", "QUEUED", fixes_red=True)
    w.tick()
    assert w.get("repair")["state"] == "OPENING" and w.get("new")["state"] == "QUEUED"
    w.move("close0", "MERGED")
    w.tick()
    assert w.get("new")["state"] == "OPENING"


def test_the_morning_of_the_context(w):
    for n in range(3):
        w.add(f"mt{n}", "CLOSING", closing={}, project="Meta-Tools")
    w.add("repair", "CLOSING", closing={}, project="Meta-Tools", fixes_red=True)
    for n in range(2):
        w.add(f"bw{n}", "CLOSING", closing={}, project="boardwright")
    w.add("BOARDWRIGHT-0026", "QUEUED", project="boardwright")
    w.red = {"Meta-Tools"}
    w.tick()
    assert w.get("BOARDWRIGHT-0026")["state"] == "OPENING"


@pytest.mark.parametrize("state,fields", [("IMPLEMENTING", {}),
                                          ("CLOSING", {"closing": RESOLVE})])
def test_a_state_from_before_the_change_is_granted(w, state, fields):           # AC11
    w.add("old", state, **fields)
    w.tick()
    assert "slot" in w.get("old") and w.runs == ["old"]


def test_a_state_from_before_the_change_waits_when_full(w):                     # AC11
    w.slots = 0
    w.add("old", "IMPLEMENTING")
    w.tick()
    assert "slot_wait" in w.get("old") and w.runs == []


def test_a_draining_tick_grants_and_a_non_admitting_one_does_not(w):            # AC12
    w.add("back", "GATING")
    w.move("back", "TRIAGING")
    w.tick(admit=False)
    assert "slot" not in w.get("back") and w.runs == []
    w.tick(draining=True)
    assert "slot" in w.get("back")


def test_a_waiting_campaign_resumes_with_a_grant(w):
    w.slots = 1
    w.granted("holder")
    w.add("wait", "WAITING", waiting={"resume_to": "IMPLEMENTING", "since": AGO})
    w.add("to-gate", "WAITING", waiting={"resume_to": "GATING", "since": AGO})
    w.tick()
    assert w.get("to-gate")["state"] == "GATING" and w.get("wait")["state"] == "WAITING"
    w.move("holder", "CLOSING")
    w.tick()
    assert w.get("wait")["state"] == "IMPLEMENTING" and "slot" in w.get("wait")


def test_a_campaign_waiting_for_a_slot_raises_no_stuck_or_silent_alarm(w):    # AC9
    w.slots = 0
    w.add("waits", "IMPLEMENTING")
    w.tick()
    assert WT.in_force(S.read_ledger(w.cfg, "waits"))["cause"] == "campaign_slot"
    sett = E.settings(w.cfg)
    later = dt.datetime.now().astimezone() + dt.timedelta(seconds=sett["silent_after_s"] + 7200)
    w.granted("old-grant")
    w.add("new-grant", "IMPLEMENTING",                  # granted a moment before `later`
          slot={"since": (later - dt.timedelta(seconds=10)).isoformat()})

    def alarmed(type_):
        return sorted(c[2] for c in E.watchdog_checks(w.cfg, later) if c[1] == type_)

    assert alarmed("campaign_silent") == ["old-grant"]
    assert [r["campaign"] for r in E.stuck_items(w.cfg, later, sett)] == ["old-grant"]
    assert E.waiting_not_admitted_items(w.cfg, later, sett) == []          # no slot is free


def test_a_run_in_flight_is_granted_whatever_the_count(w):              # AC2, the deploy case
    w.slots = 1
    w.granted("holder")
    w.add("running", "IMPLEMENTING")             # from before the change: its run still goes
    w.add("waits", "IMPLEMENTING")
    w.add("queued", "QUEUED")
    pool = Q.StepPool()
    pool.adopted = True
    pool.flights["running"] = Q._Flight(w.get("running"), None,
                                        tasks=[(Q.Step("implement"), Future(), None)])
    Q.tick(w.cfg, pool=pool)
    assert "slot" in w.get("running") and "slot_wait" not in w.get("running")
    assert "slot" not in w.get("waits") and "slot_wait" in w.get("waits")
    assert w.get("queued")["state"] == "QUEUED" and w.runs == ["holder"]       # nothing new
    assert w.held() == {"holder", "running"}                     # over, until the run ends
