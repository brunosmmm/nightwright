"""SPEC-0772: a campaign slot is a grant held only while Claude works; one summary of the rest."""
import pytest

from nightwright.agentic import cli_conduct as CC
from nightwright.agentic import cli_queue as CQ
from nightwright.agentic import events as E
from nightwright.agentic import forecast as FC
from nightwright.agentic import lease as L
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import snapshot as SNAP
from nightwright.tui import agentic_model as TUI
from test_agentic_events import _campaign, _cfg, _set_state

pytestmark = pytest.mark.fast

GRANT = {"since": "2026-01-01T00:00:00+00:00"}
RESOLVE = {"resolve": {"conflicts": ["a"]}}
CLAUDE = ("OPENING", "SPEC_WRITING", "SPEC_REVIEW", "IMPLEMENTING", "TRIAGING", "REVIEWING",
          "DIVERGENCE_TRIAGE")


@pytest.mark.parametrize("kind", ["idea", "implement", "fixforward", "merge", "revert"])
@pytest.mark.parametrize("state", Q.STATES)
def test_needs_claude_over_every_state_and_kind(state, kind):
    works = kind not in ("merge", "revert")
    assert Q.needs_claude({"state": state, "kind": kind}) is (state in CLAUDE and works)
    resolving = {"state": state, "kind": kind, "closing": RESOLVE}
    assert Q.needs_claude(resolving) is (state == "CLOSING" or (state in CLAUDE and works))


def test_a_state_write_keeps_one_of_slot_and_slot_wait(tmp_path):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, state="QUEUED")

    def move(to, **fields):
        st = S.read_state(cfg, cid)
        st.update(fields)
        Q._transition(cfg, st, to, "t")
        got = S.read_state(cfg, cid)
        return "slot" in got, "slot_wait" in got

    assert move("IMPLEMENTING") == (False, True)          # no transition gives a grant
    assert move("REVIEWING", slot=GRANT) == (True, False)
    assert move("TRIAGING") == (True, False)              # kept between Claude states
    for off in ("GATING", "CLOSING", "PARKED", "WAITING", "MERGED"):
        move("IMPLEMENTING")
        st = S.read_state(cfg, cid)
        S.write_state(cfg, cid, {**st, "slot": GRANT})
        assert move(off) == (False, False), off
    st = {"state": "CLOSING", "closing": RESOLVE}
    Q.sync_slot(st)
    assert "slot_wait" in st
    st["closing"] = {}
    Q.sync_slot(st)
    assert "slot_wait" not in st


def test_slot_order_puts_the_repair_first_then_the_longest_wait():
    def row(cid, priority, since=None):
        st = {"id": cid, "priority": priority, "created_at": "2026-01-01T00:00:00+00:00"}
        return {**st, "slot_wait": {"since": since}} if since else st
    waiting = [row("late", 3, "2026-01-03"), row("early", 3, "2026-01-02")]
    queued = [row("new", 3), row("high", 1), row("repair", 5)]
    got = [s["id"] for s in Q.slot_order(waiting, queued, {"repair"})]
    assert got == ["repair", "high", "early", "late", "new"]


@pytest.mark.parametrize("value,got", [(None, 4), (0, 4), (-1, 4), (True, 4), ("2", 4),
                                       (2.0, 4), (1, 1), (7, 7)])
def test_max_finished_fallback(value, got):
    assert Q.max_finished({"merge": {"max_finished": value}}) == got
    assert Q.max_finished({}) == 4


def _fixture(tmp_path):
    """One campaign of every bucket, a queued one and a parked one, with its live lease."""
    cfg = _cfg(tmp_path)

    def add(cid, state, **fields):
        _campaign(cfg, cid, state=state)
        _set_state(cfg, cid, **fields)

    add("SPEC-0901-x", "IMPLEMENTING", slot=GRANT)
    add("SPEC-0902-x", "CLOSING", closing=RESOLVE, slot=GRANT)
    add("SPEC-0903-x", "GATING")
    add("SPEC-0904-x", "CLOSING", closing={})             # its close runs
    add("SPEC-0905-x", "CLOSING", closing={})             # held or queued to merge
    add("SPEC-0906-x", "TRIAGING")                        # waits without a grant
    add("SPEC-0907-x", "WAITING", waiting={"resume_to": "IMPLEMENTING", "since": GRANT["since"]})
    add("SPEC-0908-x", "QUEUED", backlog={"ready": True, "blocked_by": [], "since": GRANT["since"]})
    add("SPEC-0909-x", "PARKED", park={"reason": "human"})
    lease = L.acquire(cfg, ["test"], ttl_s=10 ** 6)
    lease.update_info(in_flight=["SPEC-0901-x", "SPEC-0904-x"], agent_flights=["SPEC-0901-x"],
                      slot_freed_at=GRANT["since"])
    return cfg, lease


LINE = "Claude working 2 of 4 · testing 2 · waiting to merge 1 · waiting for a slot 2"
COUNTS = {"busy": 2, "testing": 2, "merge_waiting": 1, "slot_waiting": 2}


def test_every_surface_reports_the_same_counts_and_words(tmp_path, monkeypatch):
    cfg, lease = _fixture(tmp_path)
    monkeypatch.setattr(Q, "slots_for", lambda *a, **kw: 4)
    try:
        summary = Q.slot_summary(cfg, S.list_campaigns(cfg))
        assert {k: summary[k] for k in COUNTS} == COUNTS
        assert (summary["text"], summary["free"], summary["over"], summary["held"]) == (LINE, 2, 0, 0)
        payload = Q.queue_payload(cfg)
        assert payload["slots"] == summary
        watch = Q.dashboard_payload(cfg)
        assert watch["slots"] == summary and SNAP.build(cfg)["slots"] == summary
        assert LINE in _rendered(CQ._dash_header(watch))
        assert LINE in TUI.header_line(watch, [])
        assert CC.conduct_status(cfg)["slots"] == summary
        counts = Q.slot_counts(cfg)
        assert counts == {"total": 4, "busy": 2, "free": 2}
        rows = S.list_campaigns(cfg)
        assert E._occupied(rows, L.lease_status(cfg)) == 2
        monkeypatch.setattr(Q, "slots_for", lambda *a, **kw: 3)
        sett = {**E.settings(cfg), "ready_grace_s": 0, "waiting_grace_s": 0}
        import datetime as dt
        now = dt.datetime.now().astimezone()
        (ready,) = E.ready_not_admitted_items(cfg, now, sett)
        waits = E.waiting_not_admitted_items(cfg, now, sett)
        for row in (ready, waits[0]):
            assert {"busy": row["active"], **{k: row[k] for k in COUNTS if k != "busy"}} == COUNTS
    finally:
        lease.release()


def _rendered(panel) -> str:
    from rich.console import Console
    console = Console(width=240)
    with console.capture() as got:
        console.print(panel)
    return got.get()


def test_without_a_runner_every_closing_one_waits_to_merge(tmp_path, monkeypatch):
    cfg, lease = _fixture(tmp_path)
    lease.release()
    monkeypatch.setattr(Q, "slots_for", lambda *a, **kw: 1)
    got = Q.slot_summary(cfg, S.list_campaigns(cfg))
    assert (got["busy"], got["testing"], got["merge_waiting"], got["over"], got["free"]) \
        == (2, 1, 2, 1, 0)
    assert Q.slot_summary(cfg, S.list_campaigns(cfg), project="other")["busy"] == 0


def test_a_holder_the_dispatch_gate_holds_is_working_and_shown_held(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _campaign(cfg, "SPEC-0901-x")
    _set_state(cfg, "SPEC-0901-x", slot=GRANT)
    monkeypatch.setattr(Q.PG, "held_by", lambda *a, **kw: "persona_cap")
    got = Q.slot_summary(cfg, S.list_campaigns(cfg))
    assert got["busy"] == 1 and got["held"] == 1 and "1 of 2 (1 held) · " in got["text"]


def test_resume_waits_for_a_slot_only_when_it_needs_one(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(Q, "slots_for", lambda *a, **kw: 1)
    monkeypatch.setattr(Q, "_refuse_broken_worktree", lambda *a: None)
    cid = _campaign(cfg, "SPEC-0901-x", state="PARKED")
    _set_state(cfg, cid, park={"reason": "human", "resume_to": "IMPLEMENTING"})
    _campaign(cfg, "SPEC-0902-x", state="GATING")
    assert not Q.plan_resume(cfg, cid)["waits_for_slot"]
    _campaign(cfg, "SPEC-0903-x", state="CLOSING")
    assert not Q.plan_resume(cfg, cid)["waits_for_slot"]
    _campaign(cfg, "SPEC-0904-x", state="IMPLEMENTING")          # waits without a grant
    assert Q.plan_resume(cfg, cid)["waits_for_slot"]
    assert not Q.plan_resume(cfg, cid, to="GATING")["waits_for_slot"]


@pytest.mark.parametrize("state,starts", [("GATING", 0.0), ("CLOSING", 0.0),
                                          ("IMPLEMENTING", 100.0)])
def test_forecast_gives_gating_and_closing_no_slot(state, starts):
    def job(cid, st, take):
        return {"st": {"id": cid, "priority": 3, "created_at": "", **st}, "after": set(),
                "take": take, "took": (100.0, 100.0), "floor": None}
    ends = FC.simulate([job("a", {"state": state}, "running"),
                        job("b", {"state": "QUEUED"}, "queued")], 1, 0)
    assert ends["b"] == starts + 100.0


def test_order_suggestions_give_gating_and_closing_no_slot(tmp_path, monkeypatch):    # AC10
    cfg = _cfg(tmp_path)
    monkeypatch.setattr(Q, "slots_for", lambda *a, **kw: 4)
    for cid, state, fields in (("SPEC-0901-x", "GATING", {}),
                               ("SPEC-0902-x", "CLOSING", {"closing": {}}),
                               ("SPEC-0903-x", "CLOSING", {"closing": RESOLVE, "slot": GRANT}),
                               ("SPEC-0904-x", "IMPLEMENTING", {"slot": GRANT})):
        _campaign(cfg, cid, state=state)
        _set_state(cfg, cid, **fields)
    facts, _schedule = OF.gather(cfg)
    assert facts["free_slots"] == 2                  # the resolver and the implementer
