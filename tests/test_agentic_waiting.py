"""SPEC-0200: WAITING — a started campaign that needs a slot waits ahead of the not-started
backlog, and resume never runs more campaigns than the profile's slots."""
import json

import pytest
from rich.console import Console

from test_agentic_e2e import (_git, _write, added, impl_done, make_cfg, make_repo, run_cli, script,
                              write_review)
from nightwright.agentic import cli_queue as CQ
from nightwright.agentic import events as E
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast


@pytest.fixture
def two(tmp_path, monkeypatch):
    """slots = 1; SPEC-0001 and SPEC-0002 queued."""
    repo = make_repo(tmp_path)
    second = _write(repo, "docs/specs/0002-second.md",
                    (repo / "docs/specs/0001-trivial.md").read_text().replace("SPEC-0001", "SPEC-0002"))
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()]))
    write_review(cfg, second, "SPEC-0002")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "second")
    monkeypatch.setattr(Q, "slots_for", lambda cfg, profile_name=None: 1)
    a = added(cfg, monkeypatch, "SPEC-0001")
    b = added(cfg, monkeypatch, "SPEC-0002")
    return cfg, a, b


def _set(cfg, cid, **fields):
    st = {**S.read_state(cfg, cid), **fields}
    if Q.needs_claude(st):                      # SPEC-0772: a running campaign holds its grant
        st.setdefault("slot", {"since": S.now_iso()})
    S.write_state(cfg, cid, st)


def _started_parked(cfg, cid):
    """A campaign that was opened and worked on, then parked by a human."""
    _set(cfg, cid, state="PARKED",
         park={"reason": "human", "detail": "pause", "resume_to": "IMPLEMENTING"},
         counters={"loops": 1, "runs": 2, "gate_runs": 1, "gate_retries": 0,
                   "triage_retries": 0, "blocked_streak": 0, "close_attempts": 0, "parks": 1},
         pending_brief={"source": "triage", "fix_brief": "fix it", "must_fix": [],
                        "human_notes": []},
         repo={**S.read_state(cfg, cid)["repo"], "head": "abc123"})


def test_resume_with_full_slots_waits_and_keeps_its_work(two, monkeypatch):
    cfg, a, b = two
    _set(cfg, a, state="IMPLEMENTING")                    # the one slot is busy
    _started_parked(cfg, b)
    plan = Q.plan_resume(cfg, b, note="go on")
    assert plan["waits_for_slot"] is True
    Q.apply_resume(cfg, plan)
    st = S.read_state(cfg, b)
    assert st["state"] == "WAITING" and st["waiting"]["resume_to"] == "IMPLEMENTING"
    assert st["park"] is None and st["counters"]["loops"] == 1 and st["repo"]["head"] == "abc123"
    assert st["pending_brief"]["human_notes"] == ["go on"]
    trans = S.read_ledger(cfg, b, types=["transition"])[-1]
    assert (trans["from"], trans["to"], trans["reason"]) == ("PARKED", "WAITING", "resumed_waiting")
    assert sum(1 for s in S.list_campaigns(cfg) if s["state"] in Q.ACTIVE_STATES) == 1


def test_resume_with_a_free_slot_goes_straight_to_its_target(two):
    cfg, a, b = two
    _started_parked(cfg, b)
    plan = Q.plan_resume(cfg, b)
    assert plan["waits_for_slot"] is False
    Q.apply_resume(cfg, plan)
    assert S.read_state(cfg, b)["state"] == "IMPLEMENTING"


def test_resume_to_queued_never_waits(two):
    cfg, a, b = two
    _set(cfg, a, state="IMPLEMENTING")
    _set(cfg, b, state="PARKED", park={"reason": "human", "detail": "x", "resume_to": "QUEUED"})
    Q.apply_resume(cfg, Q.plan_resume(cfg, b))
    assert S.read_state(cfg, b)["state"] == "QUEUED"


def test_waiting_takes_the_free_slot_before_the_backlog_without_reopening(two):
    cfg, a, b = two                                      # a is QUEUED (older), b waits
    _started_parked(cfg, b)
    _set(cfg, b, state="WAITING", park=None,
         waiting={"resume_to": "GATING", "since": S.now_iso(), "reason": "resumed"})
    report = Q.tick(cfg, admit=True)
    steps = {(r["campaign"], r["from"], r["to"]) for r in report.steps}
    assert (b, "WAITING", "GATING") in steps
    # SPEC-0395: the WAITING item resumed into GATING, which holds no profile slot, so the
    # backlog is admitted in the same tick
    assert S.read_state(cfg, a)["state"] != "QUEUED"
    assert "waiting" not in S.read_state(cfg, b)
    assert not any(e["to"] == "OPENING" for e in S.read_ledger(cfg, b, types=["transition"])
                   if e["from"] == "WAITING")


def test_waiting_order_is_priority_then_age(tmp_path, monkeypatch, two):
    cfg, a, b = two
    for cid, pri in ((a, 3), (b, 1)):
        _set(cfg, cid, state="WAITING", priority=pri,
             waiting={"resume_to": "IMPLEMENTING", "since": S.now_iso(), "reason": "resumed"})
    Q.tick(cfg)
    assert S.read_state(cfg, b)["state"] not in ("WAITING", "QUEUED")
    assert S.read_state(cfg, a)["state"] == "WAITING"


def test_no_continue_when_admissions_are_stopped(two):
    cfg, a, b = two
    _set(cfg, b, state="WAITING", waiting={"resume_to": "IMPLEMENTING", "since": S.now_iso(),
                                           "reason": "resumed"})
    Q.tick(cfg, admit=False)
    assert S.read_state(cfg, b)["state"] == "WAITING"


def test_waiting_can_be_parked_abandoned_and_prioritized(two):
    cfg, a, b = two
    _set(cfg, b, state="WAITING", waiting={"resume_to": "GATING", "since": S.now_iso(),
                                           "reason": "resumed"})
    Q.apply_prioritize(cfg, Q.plan_prioritize(cfg, b, 1))
    assert S.read_state(cfg, b)["priority"] == 1
    plan = Q.plan_park(cfg, b, "hold")
    assert plan["mode"] == "immediate" and plan["resume_to"] == "GATING"
    Q.apply_park(cfg, plan)
    assert S.read_state(cfg, b)["state"] == "PARKED"
    _set(cfg, a, state="WAITING", waiting={"resume_to": "IMPLEMENTING", "since": S.now_iso(),
                                           "reason": "resumed"})
    Q.plan_abandon(cfg, a)                               # allowed (no ValueError)


def test_events_listing_and_dashboard_show_waiting(two, monkeypatch):
    cfg, a, b = two
    _set(cfg, a, state="IMPLEMENTING")
    _started_parked(cfg, b)
    Q.apply_resume(cfg, Q.plan_resume(cfg, b))
    E.sync(cfg)
    types = [ev["type"] for ev in E.read_since(cfg, 0)]
    assert "waiting" in types
    r = run_cli(cfg, monkeypatch, ["queue", "list"])
    assert "Waiting for a slot (1)" in r.output and b in r.output, r.output
    p = Q.dashboard_payload(cfg)
    assert [w["campaign"] for w in p["waiting"]] == [b] and p["totals"]["waiting"] == 1
    c = Console(width=120, record=True)
    c.print(CQ._dashboard(p, 120))
    assert "Waiting for a slot (1)" in c.export_text()
    _set(cfg, a, state="MERGED")
    Q.tick(cfg)
    E.sync(cfg)
    admitted = [ev for ev in E.read_since(cfg, 0) if ev["type"] == "admitted"
                and ev["campaign"] == b]
    assert admitted and admitted[-1]["data"].get("from") == "WAITING"


# ---- SPEC-0666: free slots go by priority across WAITING and ready QUEUED -----------------------

def _item(cid, state="QUEUED", priority=3, created="2026-12-20T10:00:00", since=None):
    st = {"id": cid, "state": state, "priority": priority, "created_at": created}
    if since:
        st["waiting"] = {"since": since}
    return st


def test_slot_order_is_priority_then_waiting_then_wait_time():
    waiting = [
        _item("w-new", "WAITING", created="2026-12-01", since="2026-12-25T12:00:00"),
        _item("w-old", "WAITING", created="2026-12-02", since="2026-12-25T11:00:00"),
        _item("w-no-since", "WAITING", created="2026-12-03"),     # falls back to created_at
        _item("w-low", "WAITING", priority=4, since="2026-12-01T00:00:00"),
    ]
    queued = [_item("q-new", created="2026-12-21"), _item("q-old", created="2026-11-01"),
              _item("q-high", priority=1)]
    assert [s["id"] for s in Q.slot_order(waiting, queued)] == [
        "q-high", "w-no-since", "w-old", "w-new", "q-old", "q-new", "w-low"]


def _waiting(cfg, cid, priority, since=None):
    _set(cfg, cid, state="WAITING", priority=priority,
         waiting={"resume_to": "IMPLEMENTING", "since": since or S.now_iso(), "reason": "resumed"})


def _admissions(cfg, cid):
    return [e for e in S.read_ledger(cfg, cid, types=["transition"]) if e["to"] == "OPENING"]


@pytest.mark.parametrize("queued_priority,admitted", [(1, True), (2, False)])
def test_the_free_slot_goes_by_priority_and_waiting_wins_a_tie(two, queued_priority, admitted):
    cfg, a, b = two
    _set(cfg, a, priority=queued_priority)
    _waiting(cfg, b, 2)
    Q.tick(cfg)
    assert bool(_admissions(cfg, a)) is admitted
    assert (S.read_state(cfg, b)["state"] == "WAITING") is admitted


def test_the_longer_wait_continues_first_even_if_created_later(two):
    cfg, a, b = two                                     # b was created after a
    _waiting(cfg, a, 3, since="2026-12-25T12:00:00+00:00")
    _waiting(cfg, b, 3, since="2026-12-25T11:00:00+00:00")
    Q.tick(cfg)
    assert S.read_state(cfg, b)["state"] != "WAITING"
    assert S.read_state(cfg, a)["state"] == "WAITING"


@pytest.mark.parametrize("why", ["blocked", "park_requested", "temp_pressure"])
def test_an_item_that_cannot_be_admitted_keeps_no_slot_from_waiting(two, monkeypatch, why):
    cfg, a, b = two
    _set(cfg, a, priority=1)
    _waiting(cfg, b, 2)
    if why == "blocked":
        monkeypatch.setattr(Q, "backlog_readiness", lambda cfg, st: (False, ["SPEC-9999"]))
    elif why == "park_requested":
        _set(cfg, a, park_requested={"reason": "human", "detail": "x", "by": "human"})
    else:
        monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg: "hot")
    report = Q.tick(cfg)
    assert S.read_state(cfg, b)["state"] != "WAITING" and not _admissions(cfg, a)
    assert report.admission_paused == ("temp_pressure" if why == "temp_pressure" else None)


def test_a_failed_open_still_uses_the_slot(two, monkeypatch):
    cfg, a, b = two
    _set(cfg, a, priority=1)
    _waiting(cfg, b, 2)
    monkeypatch.setattr(Q, "_do_open", lambda ctx, st: Q.StepResult(
        st["id"], Q.Step("open"), "OPENING", error="boom"))
    report = Q.tick(cfg)
    assert report.admitted == 1 and _admissions(cfg, a)
    assert S.read_state(cfg, a)["state"] != "OPENING"       # the open failed
    assert S.read_state(cfg, b)["state"] == "WAITING"
