"""SPEC-0631: a request to hold a campaign always wins — no automatic resume leaves it, no tick
write loses it, only its holder or a human releases it, and every park view says who asked."""
import io
from types import SimpleNamespace

import pytest
from rich.console import Console

from test_advisory_waiver import waiver_world  # noqa: F401  (fixture)
from test_agentic_e2e import added, impl_done, make_cfg, make_repo, run_cli, script
from test_agentic_queue import PROFILE, _rr
from nightwright.agentic import cli_queue as CQ
from nightwright.agentic import close as CL
from nightwright.agentic import decisions as D
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import mailbox as MB
from nightwright.agentic import packet as PKT
from nightwright.agentic import queue as Q
from nightwright.agentic import restart as RS
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import parked as PK
from nightwright.agentic.runner import FakeRunner
from nightwright.tui.agentic_model import header_lines
from nightwright.tui.campaign_overview import reason as overview_reason

pytestmark = pytest.mark.fast

DECIDE = {"kind": "wait", "rule": "parked.held", "rationale": "hold it", "by": "conductor"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A campaign opened into IMPLEMENTING."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()] * 6))
    cid = added(cfg, monkeypatch)
    Q.tick(cfg)
    assert S.read_state(cfg, cid)["state"] == "IMPLEMENTING"
    return cfg, cid


def _req(by="human", detail="wait for the demo", **over):
    return {"reason": "human", "detail": detail, "at": S.now_iso(), "by": by, **over}


def _set(cfg, cid, **over):
    st = S.read_state(cfg, cid)
    st.update(over)
    S.write_state(cfg, cid, st)
    return st


def _parked(cfg, cid, *, reason="human", by="human", resume_to="IMPLEMENTING", **over):
    """PARKED with a hold by `by` (None: no hold)."""
    park = {"reason": reason, "detail": "d", "since": S.now_iso(), "resume_to": resume_to, **over}
    if by:
        park["park_request"] = _req(by)
    return _set(cfg, cid, state="PARKED", park=park)


def _plan_park(cfg, cid, by="human", detail="wait for the demo"):
    return Q.plan_park(cfg, cid, detail, by=by,
                       decision=None if by == "human" else {**DECIDE, "by": by})


# ---- no automatic resume leaves a hold -----------------------------------------------------------

def test_hold_requested_during_closing_survives_base_moving(world, monkeypatch):
    cfg, cid = world
    _set(cfg, cid, state="CLOSING", closing={"attempts": 0, "entered_at": S.now_iso()})

    def prepare(*a, **kw):
        _set(cfg, cid, park_requested=_req())       # asked while the close runs
        events = []
        return CL.PreparedClose(outcome=CL._park("base_moving", "main moved", "CLOSING", events),
                                policy="merge", events=events)

    monkeypatch.setattr(CL, "prepare_close", prepare)
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "base_moving", st
    assert st["park"]["park_request"]["detail"] == "wait for the demo"
    assert "auto" not in st["park"] and "park_requested" not in st
    monkeypatch.setattr(Q.AP, "due", lambda pending, now: list(pending))     # past every delay
    Q.tick(cfg)
    Q.tick(cfg)
    assert S.read_state(cfg, cid)["state"] == "PARKED"


def _recoveries(cfg, cid) -> list:
    return [r for r in D.read(cfg, campaign=cid) if r["rule"] == "parked.config_invalid"]


@pytest.mark.parametrize("by", ["human", "conductor", "queue", None])
def test_config_recovered_leaves_a_held_park(world, by):
    cfg, cid = world
    _parked(cfg, cid, reason="config_invalid", by=by)
    Q.tick(cfg, admit=False)
    assert (S.read_state(cfg, cid)["state"] == "PARKED") is bool(by)     # None: the control
    assert len(_recoveries(cfg, cid)) == (0 if by else 1)


def test_cost_policy_leaves_a_held_park(world):
    cfg, cid = world
    cfg["agentic"]["cost_cap_policy"] = {"enabled": True}
    report = Q.TickReport()
    kw = {"busy_count": lambda: 0, "slots": 2, "report": report}
    _parked(cfg, cid, reason="cost_cap")
    assert Q._cost_policy_parked(cfg, set(), **kw) == []
    assert S.read_state(cfg, cid)["state"] == "PARKED" and not report.steps
    _parked(cfg, cid, reason="cost_cap", by=None)           # control: not held, it resumes
    assert Q._cost_policy_parked(cfg, set(), **kw)


@pytest.mark.parametrize("by", ["human", None])
def test_restart_resume_leaves_a_held_park(world, monkeypatch, by):
    cfg, cid = world
    monkeypatch.setattr(RS, "_save", lambda *a: None)
    _parked(cfg, cid, reason="restart", restart_id="r1", by=by)
    plan = {"id": "r1", "targets": [{"campaign": cid}]}
    RS._resume(cfg, plan, by="human")
    assert (S.read_state(cfg, cid)["state"] == "PARKED") is bool(by)     # None: the control
    assert len(plan["resumed"]) == (0 if by else 1)


def test_auto_resume_gives_up_a_park_left_with_auto_and_a_hold(world):
    cfg, cid = world
    _parked(cfg, cid, reason="base_moving", resume_to="CLOSING",
            auto={"rule": "parked.base_moving", "n": 0, "raise_cap": None,
                  "resume_at": "2020-01-01T00:00:00+00:00"})
    report = Q.TickReport()
    assert Q._auto_resume_step(cfg, set(), busy_count=lambda: 0, slots=2, report=report) == []
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and "auto" not in st["park"]
    failed = S.read_ledger(cfg, cid, types=["auto_resume_failed"])
    assert failed[-1]["error"] == "the park holds a request"


@pytest.mark.parametrize("by,abandoned", [("human", False), ("queue", True)])
def test_red_abandon_leaves_a_humans_hold(world, by, abandoned):
    cfg, cid = world
    _parked(cfg, cid, by=by)
    assert Q._red_abandon(cfg, cid, "red_main.moot", "moot") is abandoned
    assert (S.read_state(cfg, cid)["state"] == "ABANDONED") is abandoned


# ---- no tick write loses a request ---------------------------------------------------------------

def test_park_write_with_a_stale_snapshot_writes_nothing(world):
    cfg, cid = world
    stale = S.read_state(cfg, cid)
    _set(cfg, cid, park_requested=_req())
    assert Q._park_row(cfg, stale, Q.Step("park", reason="loop_exhausted")) is None
    st = S.read_state(cfg, cid)
    assert st["state"] == "IMPLEMENTING" and st["park_requested"]["by"] == "human"
    Q.tick(cfg)                                             # the next tick decides
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["park_request"]["by"] == "human"


def _inject_at(monkeypatch, cfg, cid, name, **over):
    """Write `over` to the campaign just as the tick calls `queue.<name>`."""
    real = getattr(Q, name)

    def wrapped(*a, **kw):
        _set(cfg, cid, **(over or {"park_requested": _req()}))
        return real(*a, **kw)

    monkeypatch.setattr(Q, name, wrapped)


def test_request_after_the_listing_blocks_admission(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()]))
    cid = added(cfg, monkeypatch)
    _inject_at(monkeypatch, cfg, cid, "pick_admissions")
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["state"] == "QUEUED" and st["park_requested"]["by"] == "human", st


def test_request_after_the_listing_blocks_the_slot_write(world, monkeypatch):
    cfg, cid = world
    _set(cfg, cid, state="WAITING", waiting={"resume_to": "IMPLEMENTING", "since": S.now_iso()})
    _inject_at(monkeypatch, cfg, cid, "admission_key")
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["state"] == "WAITING" and st["park_requested"]["by"] == "human", st


def test_request_after_the_listing_blocks_config_recovery(world, monkeypatch):
    cfg, cid = world
    _parked(cfg, cid, reason="config_invalid", by=None)
    real = Q._Ctx.project

    def project(ctx, st):                       # between the listing and the recovery write
        _set(cfg, cid, park={**st["park"], "park_request": _req()})
        return real(ctx, st)

    monkeypatch.setattr(Q._Ctx, "project", project)
    Q.tick(cfg, admit=False)
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    assert not _recoveries(cfg, cid)            # a skipped resume records no decision


def test_request_after_the_listing_blocks_red_fix_admission(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()]))
    cid = added(cfg, monkeypatch)
    stale = S.read_state(cfg, cid)
    _set(cfg, cid, park_requested=_req())
    report = Q.TickReport()
    Q._admit_red_fix(Q._Ctx(cfg), report, stale)
    st = S.read_state(cfg, cid)
    assert st["state"] == "QUEUED" and st["park_requested"]["by"] == "human", st
    assert report.admitted == 0 and report.steps == []


@pytest.mark.parametrize("state,kind,persona", [
    ("SPEC_WRITING", "write_spec", "spec_writer"),
    ("SPEC_REVIEW", "spec_review", "spec_reviewer"),
    ("REVIEWING", "review", "review_triager"),
    ("REVIEWING", "review", PKT.MARSHAL),
    ("REVIEWING", "review", Q.CO.NAME)])
def test_request_survives_every_interrupted_write(world, state, kind, persona):
    cfg, cid = world
    stale = _set(cfg, cid, state=state, last_review={})
    _set(cfg, cid, park_requested=_req())
    step = Q.Step(kind, persona=persona)
    res = Q.StepResult(cid, step, state, run_id=f"009-{persona}", budget=0.5,
                       run_result=_rr(None, ok=False, interrupted=True), interrupted=True)
    if kind == "review":
        res = Q.StepResult(cid, step, state, reviews=[res])
    assert Q._apply(Q._Ctx(cfg), stale, res)["reason"] == "interrupted"
    st = S.read_state(cfg, cid)
    assert st["state"] == state and st["park_requested"]["by"] == "human", st


def test_backlog_write_keeps_a_request(world):
    cfg, cid = world
    stale = S.read_state(cfg, cid)
    _set(cfg, cid, park_requested=_req())
    Q._record_backlog(cfg, stale, True, [])
    st = S.read_state(cfg, cid)
    assert st["backlog"]["ready"] and st["park_requested"]["by"] == "human"


def test_steward_notice_write_keeps_a_request(world, monkeypatch):
    cfg, cid = world
    stale = S.read_state(cfg, cid)
    _set(cfg, cid, park_requested=_req())
    monkeypatch.setattr(E, "reader_holder", lambda *a: {"pid": 1})
    monkeypatch.setattr(MB, "validate_address", lambda c, addr: addr)
    monkeypatch.setattr(MB, "send", lambda *a, **kw: {"id": "m1"})
    Q._notify_steward(cfg, {**stale, "project": "P"}, "PARKED", "r", 7, "tick")
    st = S.read_state(cfg, cid)
    assert st["steward_notified"] == ["PARKED#7"] and st["park_requested"]["by"] == "human"


def test_marshal_prepare_write_keeps_a_request(world, monkeypatch):
    cfg, cid = world
    stale = _set(cfg, cid, state="REVIEWING")
    _set(cfg, cid, park_requested=_req())
    monkeypatch.setattr(PKT, "current", lambda st: {"ok": False, "loop": 0})
    gate = SimpleNamespace(release_campaign_reservations=lambda *a: None,
                           release_admit_charge=lambda *a: None)
    Q._prepare_marshal(Q._Ctx(cfg), gate, stale, Q.Step("review"), PROFILE, [], Q.TickReport())
    assert S.read_state(cfg, cid)["park_requested"]["by"] == "human"


def test_snapshot_write_is_dropped_when_the_state_moved(world):
    cfg, cid = world
    stale = S.read_state(cfg, cid)
    _parked(cfg, cid)
    before = S.read_state(cfg, cid)
    assert Q._write_snapshot(cfg, cid, stale) is False
    assert S.read_state(cfg, cid) == before and before["park"]["park_request"]


@pytest.mark.parametrize("requested", [True, False])
def test_cost_escalation_waits_when_the_park_is_stale(world, monkeypatch, requested):
    cfg, cid = world
    cfg["agentic"]["cost_cap_policy"] = {"enabled": True}
    ctx, report, escalated = Q._Ctx(cfg), Q.TickReport(), []
    monkeypatch.setattr(Q, "_cost_phantom_first", lambda *a: False)
    monkeypatch.setattr(Q, "_cost_decide",
                        lambda *a: (SimpleNamespace(action="escalate"), []))
    monkeypatch.setattr(Q, "_cost_escalate", lambda *a: escalated.append(a))
    stale = S.read_state(cfg, cid)
    if requested:
        _set(cfg, cid, park_requested=_req())
    step = Q.Step("park", reason="cost_cap", budget=4.0)
    assert Q._cost_policy_step(ctx, stale, PROFILE, {}, step, report) is None
    assert len(escalated) == len(report.steps) == (0 if requested else 1)   # False: control


def test_apply_park_on_a_campaign_that_parked_after_the_plan(world):
    cfg, cid = world
    plan = _plan_park(cfg, cid, "conductor")
    _parked(cfg, cid, reason="base_moving", by=None, auto={"rule": "parked.base_moving"})
    st = Q.apply_park(cfg, plan)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "base_moving"
    assert st["park"]["park_request"]["by"] == "conductor" and "auto" not in st["park"]
    assert S.read_state(cfg, cid)["park"]["decision_request"]["rule"] == "parked.held"
    assert "park requested: wait for the demo" in \
        S.read_ledger(cfg, cid, types=["note"])[-1]["text"]


def test_agent_attaching_to_a_humans_hold_does_not_replace_it(world):
    cfg, cid = world
    plan = _plan_park(cfg, cid, "conductor", "mine")
    _parked(cfg, cid, reason="base_moving", by="human")
    st = Q.apply_park(cfg, plan)
    assert st["park"]["park_request"]["by"] == "human"
    assert S.read_state(cfg, cid)["park"]["park_request"]["detail"] == "wait for the demo"
    assert "not recorded as the hold: human holds it" in \
        S.read_ledger(cfg, cid, types=["note"])[-1]["text"]


def test_waive_planned_before_a_hold_refuses_at_apply(waiver_world, monkeypatch):
    cfg, cid = waiver_world[:2]
    st = S.read_state(cfg, cid)
    st["repo"]["head"] = Q.git.rev_parse(waiver_world[2])
    S.write_state(cfg, cid, st)
    real = Q.plan_resume

    def plan_then_hold(*a, **kw):
        plan = real(*a, **kw)
        # the waiver's own actor holds it, so only the same-park check can refuse
        _set(cfg, cid, park={**S.read_state(cfg, cid)["park"],
                             "park_request": _req("conductor")})
        return plan

    monkeypatch.setattr(Q, "plan_resume", plan_then_hold)
    with pytest.raises(ValueError, match="the park changed"):
        Q.apply_waive_advisory(cfg, cid, by="conductor")
    after = S.read_state(cfg, cid)
    assert after["state"] == "PARKED" and after["park"]["park_request"]["by"] == "conductor"


@pytest.mark.parametrize("by", ["human", None])
def test_parked_event_and_digest_carry_the_hold(world, by):
    cfg, cid = world
    if by:
        _set(cfg, cid, park_requested=_req(by))
    st = S.read_state(cfg, cid)
    Q._park(cfg, st, "loop_exhausted", "3/3", "IMPLEMENTING")
    kind, data = E._project_ledger_event(S.read_ledger(cfg, cid, types=["park"])[-1], st,
                                         E.settings(cfg), False)
    row = next(p for p in E.ping_digest(cfg)["parked"] if p["campaign"] == cid)
    assert kind == "parked"
    for seen in (data, row):
        if by:
            assert seen["park_request"]["by"] == by
            assert seen["park_request"]["detail"] == "wait for the demo"
        else:
            assert "park_request" not in seen


def _request_during_run_start(monkeypatch, cfg, cid):
    real = S.append_event

    def append(c, campaign, etype, payload, **kw):
        if etype == "run.start":                    # before the run-start write of the snapshot
            _set(cfg, cid, park_requested=_req())
        return real(c, campaign, etype, payload, **kw)

    monkeypatch.setattr(S, "append_event", append)


@pytest.mark.parametrize("when", ["before_start_write", "while_running"])
@pytest.mark.parametrize("kind,persona", [("implement", "implementer"),
                                          ("review", "conformance_reviewer")])
def test_request_survives_run_start_and_interrupted_step(world, monkeypatch, when, kind,
                                                         persona):
    cfg, cid = world
    if kind == "review":
        _set(cfg, cid, state="REVIEWING")
    ctx = Q._Ctx(cfg, runner=FakeRunner(cfg["agentic"]["fake_script"]))
    st = S.read_state(cfg, cid)
    step = Q.Step(kind, persona=persona)
    if when == "before_start_write":
        _request_during_run_start(monkeypatch, cfg, cid)
    run_id, _, budget = Q._prepare_run(ctx, st, persona, step)
    if when == "while_running":
        _set(cfg, cid, park_requested=_req())
    else:
        assert S.read_state(cfg, cid)["park_requested"]["by"] == "human"
        st.pop("park_requested", None)              # the interrupted write must keep it anyway
    res = Q.StepResult(cid, step, st["state"], run_id=run_id, budget=budget,
                       run_result=_rr(None, ok=False, interrupted=True), interrupted=True)
    if kind == "review":
        res = Q.StepResult(cid, step, st["state"], reviews=[res])
    assert Q._apply(ctx, st, res)["reason"] == "interrupted"
    after = S.read_state(cfg, cid)
    assert after["park_requested"]["detail"] == "wait for the demo", after
    Q._park_row(cfg, after, Q.plan_step(after, PROFILE))
    assert S.read_state(cfg, cid)["park"]["park_request"]["by"] == "human"


# ---- who may release, and whose request holds ----------------------------------------------------

@pytest.mark.parametrize("holder,by,ok", [
    ("human", "human", True), ("conductor", "human", True), ("queue", "human", True),
    ("human", "conductor", False), ("human", "steward:P", False),
    ("steward:P", "conductor", False), ("conductor", "conductor", True),
    ("steward:P", "steward:P", True), ("queue", "conductor", True),
    ("human", "queue", False), ("conductor", "queue", False), ("queue", "queue", False)])
def test_resume_permission_at_plan_and_apply(world, holder, by, ok):
    cfg, cid = world
    decision = None if by in ("human", "queue") else {**DECIDE, "by": by, "kind": "resume"}
    _parked(cfg, cid, by=None)
    early = Q.plan_resume(cfg, cid, by=by, decision=decision)          # before the hold
    _parked(cfg, cid, by=holder)
    if ok:
        Q.apply_resume(cfg, Q.plan_resume(cfg, cid, by=by, decision=decision))
        assert S.read_state(cfg, cid)["park"] is None
        return
    for call in (lambda: Q.plan_resume(cfg, cid, by=by, decision=decision),
                 lambda: Q.apply_resume(cfg, early)):
        with pytest.raises(ValueError, match=f"{holder} asked to hold it .*wait for the demo"):
            call()
    assert S.read_state(cfg, cid)["state"] == "PARKED"


@pytest.mark.parametrize("first,second,winner", [
    ("human", "conductor", "human"), ("steward:P", "conductor", "steward:P"),
    ("queue", "conductor", "conductor"), ("queue", "steward:P", "steward:P"),
    ("conductor", "queue", "conductor"), ("human", "queue", "human"),
    ("conductor", "human", "human"), ("conductor", "conductor", "conductor")])
@pytest.mark.parametrize("mode", ["deferred", "immediate"])
def test_request_precedence(world, mode, first, second, winner):
    cfg, cid = world
    _set(cfg, cid, park_requested=_req(first, "first"))
    st = Q.apply_park(cfg, {**_plan_park(cfg, cid, second, "second"), "mode": mode})
    held = st["park_requested"] if mode == "deferred" else st["park"]["park_request"]
    assert held["by"] == winner
    assert held["detail"] == ("first" if winner != second else "second")
    assert "park requested: second" in str(S.read_ledger(cfg, cid, types=["note"])) \
        or (mode == "immediate" and winner == second)


def test_a_stewards_park_over_a_queue_request_is_the_stewards_hold(world):
    cfg, cid = world
    _set(cfg, cid, park_requested=_req("queue", "red base"))
    Q.apply_park(cfg, _plan_park(cfg, cid, "steward:P", "mine"))
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    with pytest.raises(ValueError, match="steward:P asked to hold it"):
        Q.plan_resume(cfg, cid, by="conductor",
                      decision={**DECIDE, "kind": "resume"})


# ---- escalations ---------------------------------------------------------------------------------

def _escalate(cfg, cid):
    return ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, campaign=cid, question="ship it?",
                                                     options=["yes", "no"], frm="conductor"))


@pytest.mark.parametrize("mode", ["immediate_parked", "immediate_live", "deferred"])
def test_escalating_a_held_park_keeps_the_hold(world, monkeypatch, mode):
    cfg, cid = world
    if mode == "immediate_parked":
        _parked(cfg, cid, reason="loop_exhausted")
    else:
        _set(cfg, cid, park_requested=_req())
    if mode == "deferred":
        monkeypatch.setattr(Q.L, "is_held", lambda c: True)
    rec = _escalate(cfg, cid)
    if mode == "deferred":
        st = S.read_state(cfg, cid)
        assert st["park_requested"]["replaces"]["by"] == "human" and Q.hold_of(st)
        Q._park_row(cfg, st, Q.plan_step(st, PROFILE))
    st = S.read_state(cfg, cid)
    assert st["park"]["reason"] == "human_decision", st
    assert st["park"]["park_request"]["detail"] == "wait for the demo"
    ESC.apply_withdraw(cfg, ESC.plan_withdraw(cfg, rec["id"], reason="no longer", by="human"))
    st = S.read_state(cfg, cid)
    assert st["park"]["park_request"]["by"] == "human"
    with pytest.raises(ValueError, match="asked to hold it"):
        Q.plan_resume(cfg, cid, by="conductor", decision={**DECIDE, "kind": "resume"})


# ---- views ---------------------------------------------------------------------------------------

def _plain(renderable) -> str:
    out = io.StringIO()
    Console(file=out, width=260).print(renderable)
    return out.getvalue()


@pytest.mark.parametrize("by,owner", [("human", "human"), ("steward:P", "conductor")])
def test_views_show_who_asked_and_why(world, monkeypatch, by, owner):
    cfg, cid = world
    st = _parked(cfg, cid, reason="loop_exhausted", by=by)
    line = f"held by {by} ({st['park']['park_request']['at']}): wait for the demo"
    assert Q.hold_line(st) == line

    item = next(i for i in Q.queue_payload(cfg)["items"] if i["campaign"] == cid)
    assert item["hold"] == line and item["park"]["owner"] == owner
    monkeypatch.setenv("COLUMNS", "260")
    for args in (["queue", "list"], ["campaign", "show", cid], ["campaign", "list"]):
        out = " ".join(run_cli(cfg, monkeypatch, args).output.split())
        assert f"held by {by}" in out, (args, out)
    assert f"held by {by}" in _plain(CQ._dashboard(Q.dashboard_payload(cfg), 260))   # watch

    assert line in [t.plain for t in header_lines(cfg, st)]
    why = overview_reason({"header": {"state": "PARKED", "park": st["park"]}}, st)
    assert why[0] == "why parked" and why[1].startswith(line)

    block = PK.handover(cfg, cid, st, S.read_ledger(cfg, cid))
    assert block["hold"] == line and block["owner"] == owner
    assert (block["waits_on"] == "you") is (by == "human")


def test_views_show_a_pending_request(world):
    cfg, cid = world
    st = _set(cfg, cid, park_requested=_req("conductor"))
    line = "park requested by conductor: wait for the demo"
    assert Q.hold_line(st) == line
    assert next(i for i in Q.queue_payload(cfg)["items"] if i["campaign"] == cid)["hold"] == line
    assert line in [t.plain for t in header_lines(cfg, st)]
    assert "conductor" in overview_reason({"header": {"state": "IMPLEMENTING"}}, st)[1]


def test_no_hold_no_line():
    assert Q.hold_line({"state": "PARKED", "park": {"reason": "human"}}) is None
    assert Q.hold_of({"state": "IMPLEMENTING",
                      "park_requested": {"reason": "human_decision", "detail": "q"}}) is None
