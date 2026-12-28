"""SPEC-0232: escalation records — plan/apply, the parks they cause, withdrawal when the
campaign leaves the park, the notifier and the reminders. Nothing real is notified: the
notifier and `shutil.which` are monkeypatched."""
import datetime as dt
import json
import threading

import pytest

import waits
from identity_fixtures import Store
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import lease as L
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

T0 = dt.datetime(2026, 10, 25, 12, 0, 0).astimezone()
CID = "SPEC-0900-20261025-aaaa"


class _Done:
    returncode, stdout, stderr = 0, "", ""


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(ESC, "_run_notify", lambda argv: seen.append(list(argv)) or _Done())
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/notify-send")
    return seen


def _cfg(tmp_path, **esc):
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
           "agentic": {"lease_ttl_s": 120}, "outbox_targets": {}, "specs_dir": str(tmp_path)}
    if esc:
        cfg["agentic"]["escalations"] = esc
    return cfg


def _camp(cfg, state="IMPLEMENTING", cid=CID, **over):
    st = {"id": cid, "spec_id": cid[:9], "project": "Meta-Tools", "profile": "balanced",
          "state": state, "repo": {"base": "main"}, "park": None,
          "counters": {"loops": 0, "runs": 0, "parks": 0},
          "cost": {"total_usd": 0.0, "cap_usd": 10.0}}
    st.update(over)
    S.create_campaign(cfg, st)
    return cid


def _parked(cfg, reason="loop_exhausted", resume_to="IMPLEMENTING", **park):
    return _camp(cfg, "PARKED", park={"reason": reason, "detail": "d", "since": S.now_iso(),
                                      "resume_to": resume_to, **park})


def _esc(cfg, cid=CID, **kw):
    kw.setdefault("question", "ship it?")
    kw.setdefault("options", ["yes", "no"])
    kw.setdefault("recommend", 1)
    if kw["recommend"] is not None:
        kw.setdefault("topic", "scope")          # SPEC-0425: human-only, never times out
    plan = ESC.plan_escalate(cfg, cid, **kw)
    return ESC.apply_escalate(cfg, plan)


def _state(cfg, cid=CID):
    return S.read_state(cfg, cid)


# ---- records -----------------------------------------------------------------------------

def test_campaignless_plan_writes_nothing_and_apply_writes_every_field(tmp_path):
    cfg = _cfg(tmp_path)
    plan = ESC.plan_escalate(cfg, None, question="runner broken?", options=["restart", "wait"],
                             recommend=2, facts=["dead 10m"], frm="conductor",
                             topic="scope")
    assert plan["park"] is None and ESC.list_all(cfg) == []
    rec = ESC.apply_escalate(cfg, plan)
    assert rec["id"] == "ESC-0001"
    assert rec == ESC.read(cfg, "ESC-0001")
    assert rec["schema"] == "nw.escalation.v1" and rec["status"] == "open"
    assert (rec["campaign"], rec["park"], rec["by"]) == (None, None, "conductor")
    assert rec["options"] == [{"n": 1, "label": "restart"}, {"n": 2, "label": "wait"}]
    assert rec["recommendation"] == 2 and rec["facts"] == ["dead 10m"]
    assert rec["mail_id"] == "human:1" and rec["notified"]["via"] == "notify-send"
    for k in ("answer", "answered_by", "answered_at", "withdrawn", "reminded_at"):
        assert rec[k] is None
    assert _esc(cfg, None, question="two")["id"] == "ESC-0002"
    assert [r["id"] for r in ESC.list_all(cfg)] == ["ESC-0002", "ESC-0001"]


def test_refusals(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(ValueError, match="not an option"):
        ESC.plan_escalate(cfg, None, question="q", options=["a"], recommend=2)
    with pytest.raises(ValueError, match="needs at least one"):
        ESC.plan_escalate(cfg, None, question="q", recommend=1)
    with pytest.raises(ValueError, match="unknown address"):
        ESC.plan_escalate(cfg, None, question="q", frm="nobody")
    _camp(cfg, "MERGED")
    with pytest.raises(ValueError, match="MERGED"):
        ESC.plan_escalate(cfg, CID, question="q")
    other = "SPEC-0901-20261025-bbbb"
    _camp(cfg, "QUEUED", cid=other)
    rec = _esc(cfg, other)
    with pytest.raises(ValueError, match=rec["id"]):
        ESC.plan_escalate(cfg, other, question="again")


# ---- parks -------------------------------------------------------------------------------

def test_parked_campaign_is_repark_keeping_resume_to_without_counting(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg, "loop_exhausted", "REVIEWING")
    st = _state(cfg)
    st["counters"]["parks"] = 1
    S.write_state(cfg, CID, st)
    rec = _esc(cfg)
    st = _state(cfg)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "human_decision"
    assert st["park"]["escalated_from"] == "loop_exhausted"
    assert st["park"]["resume_to"] == "REVIEWING"
    assert st["park"]["detail"] == f"{rec['id']}: ship it?"
    assert st["counters"]["parks"] == 1
    assert rec["park"] == {"escalated_from": "loop_exhausted", "resume_to": "REVIEWING",
                           "mode": "immediate"}
    parks = S.read_ledger(cfg, CID, types=["park"])
    assert parks[-1]["reason"] == "human_decision" and parks[-1]["by"] == "conductor"
    assert Q.park_owner(st["park"]["reason"]) == "human"


@pytest.mark.parametrize("state,resume", [("QUEUED", "QUEUED"), ("IMPLEMENTING", "IMPLEMENTING")])
def test_unstarted_or_idle_campaign_parks_immediately(tmp_path, state, resume):
    cfg = _cfg(tmp_path)
    _camp(cfg, state)
    _esc(cfg)
    st = _state(cfg)
    assert st["state"] == "PARKED" and st["park"]["resume_to"] == resume
    assert st["park"]["escalated_from"] is None and st["counters"]["parks"] == 1


def test_waiting_campaign_parks_immediately_to_its_resume_target(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "WAITING", waiting={"since": S.now_iso(), "resume_to": "GATING"})
    _esc(cfg)
    st = _state(cfg)
    assert st["state"] == "PARKED" and st["park"]["resume_to"] == "GATING"


def test_repark_after_withdraw_keeps_origin_and_does_not_count(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg, "cost_cap", "GATING")
    first = _esc(cfg)
    ESC.withdraw(cfg, first["id"], "settled", "conductor")
    assert ESC.open_for(cfg, CID) is None
    parks = _state(cfg)["counters"]["parks"]
    second = _esc(cfg, question="follow-up?")
    st = _state(cfg)
    assert second["park"]["escalated_from"] == "cost_cap"
    assert st["park"]["escalated_from"] == "cost_cap" and st["park"]["resume_to"] == "GATING"
    assert st["counters"]["parks"] == parks


def test_held_lease_defers_and_plan_step_parks_as_human_decision(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg, frm="conductor")
    finally:
        lease.release()
    st = _state(cfg)
    assert st["state"] == "IMPLEMENTING" and rec["park"]["mode"] == "deferred"
    req = st["park_requested"]
    assert req["reason"] == "human_decision" and req["by"] == "conductor"
    assert req["detail"] == f"{rec['id']}: ship it?"
    step = Q.plan_step(st, {"personas": {}})
    assert (step.kind, step.reason, step.by) == ("park", "human_decision", "conductor")
    row = Q._park_row(cfg, st, step)
    st = _state(cfg)
    assert row["reason"] == "human_decision" and st["park"]["reason"] == "human_decision"
    assert S.read_ledger(cfg, CID, types=["park"])[-1]["by"] == "conductor"
    assert ESC.open_for(cfg, CID)["id"] == rec["id"]


def test_deferred_escalation_replaces_a_human_park_request(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING", park_requested={"reason": "human", "detail": "hold on",
                                               "at": S.now_iso()})
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)
    finally:
        lease.release()
    assert _state(cfg)["park_requested"]["reason"] == "human_decision"
    assert "park requested earlier: hold on" in rec["facts"]


def test_withdrawing_a_replacing_escalation_restores_the_human_request(tmp_path):
    cfg = _cfg(tmp_path)
    earlier = {"reason": "human", "detail": "hold on", "at": S.now_iso()}
    _camp(cfg, "IMPLEMENTING", park_requested=dict(earlier))
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)
    finally:
        lease.release()
    ESC.withdraw(cfg, rec["id"], "resolved", "conductor")
    assert _state(cfg)["park_requested"] == earlier


def test_apply_refuses_when_the_park_request_changed_since_the_plan(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        plan = ESC.plan_escalate(cfg, CID, question="ship it?")
        st = _state(cfg)
        st["park_requested"] = {"reason": "human", "detail": "hold on", "at": S.now_iso()}
        S.write_state(cfg, CID, st)
        with pytest.raises(ValueError, match="changed since the plan"):
            ESC.apply_escalate(cfg, plan)
    finally:
        lease.release()
    assert ESC.open_for(cfg, CID) is None


def test_withdrawing_a_deferred_escalation_drops_the_pending_request(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)
    finally:
        lease.release()
    ESC.withdraw(cfg, rec["id"], "not needed", "conductor")
    assert "park_requested" not in _state(cfg)


def test_apply_after_the_campaign_changed_leaves_no_record(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg, "loop_exhausted")
    plan = ESC.plan_escalate(cfg, CID, question="q")
    Q.apply_resume(cfg, Q.plan_resume(cfg, CID))
    assert _state(cfg)["state"] != "PARKED"
    with pytest.raises(ValueError, match="changed since the plan"):
        ESC.apply_escalate(cfg, plan)
    assert ESC.list_all(cfg) == [] and not list(ESC.escalations_dir(cfg).glob("ESC-*.json"))


def test_a_park_that_raises_removes_the_record(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg, "loop_exhausted")
    plan = ESC.plan_escalate(cfg, CID, question="q")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(Q, "_park", boom)
    with pytest.raises(OSError):
        ESC.apply_escalate(cfg, plan)
    assert list(ESC.escalations_dir(cfg).glob("ESC-*.json")) == []
    assert ESC.open_for(cfg, CID) is None


# ---- event, mail --------------------------------------------------------------------------

def test_event_and_human_mail(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg, facts=["f1"])
    ev = E.read_since(cfg, 0, types=["escalation"])
    assert len(ev) == 1 and ev[0]["campaign"] == CID and ev[0]["by"] == "conductor"
    assert ev[0]["data"]["escalation_id"] == rec["id"] and ev[0]["data"]["recommendation"] == 1
    [msg] = M.read_inbox(cfg, "human")
    assert msg["kind"] == "question" and msg["needs_reply"] is False
    assert msg["id"] == rec["mail_id"] and msg["campaign"] == CID
    assert "1. yes (recommended)" in msg["text"] and "2. no" in msg["text"]
    assert f"answer: nw escalations show {rec['id']}" in msg["text"]
    assert msg["noticed"] == ["phone", "desktop"]                    # SPEC-0842
    assert M.unanswered(cfg, "human") == []


# ---- leaving the park ---------------------------------------------------------------------

def test_resume_withdraws_the_open_record_but_not_an_answered_one(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)
    Q.apply_resume(cfg, Q.plan_resume(cfg, CID))
    got = ESC.read(cfg, rec["id"])
    assert got["status"] == "withdrawn" and got["withdrawn"]["by"] == "human"
    assert got["withdrawn"]["reason"] == "campaign resumed by human"
    assert [e["type"] for e in E.read_since(cfg, 0, types=["escalation_withdrawn"])]
    notes = [e["text"] for e in S.read_ledger(cfg, CID, types=["note"])]
    assert any(f"escalation {rec['id']} withdrawn" in t for t in notes)
    # an answered record is left alone
    Q.apply_park(cfg, Q.plan_park(cfg, CID, "again"))
    second = _esc(cfg)
    ESC._mutate(cfg, second["id"], lambda r: r.update(status="answered", answer={"n": 1}))
    Q.apply_resume(cfg, Q.plan_resume(cfg, CID))
    assert ESC.read(cfg, second["id"])["status"] == "answered"


def test_abandon_withdraws_the_open_record(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)
    Q.apply_abandon(cfg, Q.plan_abandon(cfg, CID))
    got = ESC.read(cfg, rec["id"])
    assert got["status"] == "withdrawn"
    assert got["withdrawn"]["reason"] == "campaign abandoned by human"


def test_terminal_transition_withdraws_the_open_record(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "CLOSING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)
    finally:
        lease.release()
    Q._transition(cfg, _state(cfg), "MERGED", "merged")
    got = ESC.read(cfg, rec["id"])
    assert got["status"] == "withdrawn" and got["withdrawn"]["reason"] == "campaign MERGED"


def test_hand_edited_state_is_skipped_and_remind_due_withdraws(tmp_path, calls):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)
    st = _state(cfg)
    st["park"] = {**st["park"], "reason": "cost_cap"}
    S.write_state(cfg, CID, st)
    assert ESC.open_for(cfg, CID) is None
    assert E.ping_digest(cfg, T0)["escalations_open"] == []
    n = len(calls)
    assert ESC.remind_due(cfg, T0 + dt.timedelta(hours=3)) == []
    assert len(calls) == n
    got = ESC.read(cfg, rec["id"])
    assert got["status"] == "withdrawn" and got["withdrawn"]["reason"] == "campaign left the park"


# ---- notifier -----------------------------------------------------------------------------

def test_notify_auto_runs_notify_send(tmp_path, calls):
    cfg = _cfg(tmp_path)
    rec = _esc(cfg, None)
    assert calls == [["/usr/bin/notify-send", "--app-name=nightwright", "--urgency=critical",
                      "--", f"nw: {rec['id']} needs you", "ship it?"]]
    assert rec["notified"]["via"] == "notify-send" and rec["notified"]["ok"] is True


def test_notify_auto_without_notify_send_does_nothing(tmp_path, calls, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    rec = _esc(_cfg(tmp_path), None)
    assert calls == [] and rec["notified"]["via"] == "none"


def test_escalation_auto_uses_shared_sender(tmp_path, calls, monkeypatch):
    from nightwright import notify as N
    seen = []

    def fake(title, body, **kw):
        seen.append((title, body, kw))
        return "notify-send", ["fake", title, body], None

    monkeypatch.setattr(N, "auto_argv", fake)
    rec = _esc(_cfg(tmp_path), None)
    assert len(seen) == 1 and seen[0][2] == {"urgency": "critical"}
    assert seen[0][1] == rec["question"]
    assert calls[0][0] == "fake"


def test_notify_none_never_runs(tmp_path, calls):
    rec = _esc(_cfg(tmp_path, notify="none"), None)
    assert calls == [] and rec["notified"] == {**rec["notified"], "via": "none", "ok": True}


def test_notify_custom_argv_substitutes(tmp_path, calls):
    cfg = _cfg(tmp_path, notify=["say", "{id} {campaign} {question} rec={recommendation} {nope}"])
    _parked(cfg)
    rec = _esc(cfg)
    assert calls == [["say", f"{rec['id']} {CID} ship it? rec=1 {{nope}}"]]
    assert rec["notified"]["via"] == "command"


def test_failing_notifier_is_recorded_and_the_escalation_succeeds(tmp_path, monkeypatch):
    def boom(argv):
        raise FileNotFoundError("no such command")
    monkeypatch.setattr(ESC, "_run_notify", boom)
    rec = _esc(_cfg(tmp_path), None)
    assert rec["status"] == "open"
    assert rec["notified"]["ok"] is False and "no such command" in rec["notified"]["error"]

    class Bad:
        returncode, stdout, stderr = 3, "", "nope"
    monkeypatch.setattr(ESC, "_run_notify", lambda argv: Bad())
    rec = _esc(_cfg(tmp_path), None, question="two")
    assert rec["notified"]["ok"] is False and "exit 3" in rec["notified"]["error"]


# ---- reminders ----------------------------------------------------------------------------

def _aged(cfg, esc_id, **fields):
    ESC._mutate(cfg, esc_id, lambda r: r.update(fields))


def test_remind_due_once_per_interval_and_never_for_withdrawn(tmp_path, calls):
    cfg = _cfg(tmp_path, remind_s=600)
    rec = _esc(cfg, None)
    done = _esc(cfg, None, question="gone")
    ESC.withdraw(cfg, done["id"], "x", "conductor")
    created = dt.datetime.fromisoformat(rec["created"])
    calls.clear()
    assert ESC.remind_due(cfg, created + dt.timedelta(seconds=599)) == []
    due = created + dt.timedelta(seconds=601)
    out = ESC.remind_due(cfg, due)
    assert [o["id"] for o in out] == [rec["id"]]
    assert calls[0][-2] == f"nw: {rec['id']} still needs you"
    assert ESC.read(cfg, rec["id"])["reminded_at"]
    assert ESC.remind_due(cfg, due) == []                 # a second caller at the same time
    assert len(calls) == 1
    assert len(ESC.remind_due(cfg, due + dt.timedelta(seconds=601))) == 1


def test_remind_due_off_at_zero(tmp_path, calls):
    cfg = _cfg(tmp_path, remind_s=0)
    _esc(cfg, None)
    calls.clear()
    assert ESC.remind_due(cfg, T0 + dt.timedelta(days=30)) == []
    assert calls == []


def test_sync_ping_reminds(tmp_path, calls):
    cfg = _cfg(tmp_path, remind_s=60)
    rec = _esc(cfg, None)
    calls.clear()
    E.sync(cfg, now=dt.datetime.fromisoformat(rec["created"]) + dt.timedelta(seconds=61),
           ping=True)
    assert len(calls) == 1


def test_ping_digest_lists_open_escalations(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)
    created = dt.datetime.fromisoformat(rec["created"])
    d = E.ping_digest(cfg, created + dt.timedelta(seconds=90))
    assert d["escalations_open"] == [{"id": rec["id"], "campaign": CID, "age_s": 90}]
    assert d["counts"]["escalations_open"] == 1 and d["counts"]["needs_you"] == 1
    json.dumps(d)


# ---- review hardening ---------------------------------------------------------------------

def _infos(cfg):
    return [m for m in M.read_inbox(cfg, "human") if m["kind"] == "info"]


def test_two_plans_before_a_deferred_apply_make_one_record(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        a = ESC.plan_escalate(cfg, CID, question="a")
        b = ESC.plan_escalate(cfg, CID, question="b")
        ESC.apply_escalate(cfg, a)
        with pytest.raises(ValueError, match="changed since the plan"):
            ESC.apply_escalate(cfg, b)
    finally:
        lease.release()
    assert len(list(ESC.escalations_dir(cfg).glob("ESC-*.json"))) == 1


def test_park_reason_changed_between_plan_and_apply_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg, "loop_exhausted")
    plan = ESC.plan_escalate(cfg, CID, question="q")
    st = _state(cfg)
    st["park"]["reason"] = "cost_cap"
    S.write_state(cfg, CID, st)
    with pytest.raises(ValueError, match="changed since the plan"):
        ESC.apply_escalate(cfg, plan)
    assert not list(ESC.escalations_dir(cfg).glob("ESC-*.json"))


def test_withdraw_mails_human_info_for_manual_and_automatic_withdrawals(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)
    ESC.withdraw(cfg, rec["id"], "not needed", "conductor")
    [m] = _infos(cfg)
    assert rec["id"] in m["text"] and m["from"] == "conductor"
    assert "noticed" not in m                                        # SPEC-0842
    rec2 = _esc(cfg)
    Q.apply_resume(cfg, Q.plan_resume(cfg, CID))
    assert [rec["id"], rec2["id"]] == [r["id"] for r in reversed(ESC.list_all(cfg))]
    assert len(_infos(cfg)) == 2 and rec2["id"] in _infos(cfg)[-1]["text"]
    _parked_again = _camp(cfg, "QUEUED", cid="SPEC-0901-20261025-bbbb")
    rec3 = _esc(cfg, _parked_again)
    Q._transition(cfg, _state(cfg, _parked_again), "ABANDONED", "x", by="tick")
    last = _infos(cfg)[-1]
    assert rec3["id"] in last["text"] and last["from"] == "conductor"


@pytest.mark.parametrize("leased", [True, False])
def test_park_does_not_cancel_a_pending_escalation(tmp_path, leased):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)
    finally:
        lease.release()
    lease = L.acquire(cfg, [CID]) if leased else None
    try:
        with pytest.raises(ValueError, match=rec["id"]):
            Q.plan_park(cfg, CID, "x")
        plan = {"campaign": CID, "state": "IMPLEMENTING", "reason": "x", "resume_to": "IMPLEMENTING",
                "mode": "deferred" if leased else "immediate"}
        with pytest.raises(ValueError, match=rec["id"]):
            Q.apply_park(cfg, plan)
    finally:
        if lease:
            lease.release()
    st = _state(cfg)
    assert st["state"] == "IMPLEMENTING" and st["park_requested"]["reason"] == "human_decision"
    assert ESC.open_for(cfg, CID)["id"] == rec["id"]


def test_a_failing_mail_does_not_fail_the_escalation(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(M, "send", boom)
    rec = _esc(cfg, None)
    assert rec["mail_id"] is None and "mail: disk full" in rec["notified"]["error"]
    assert ESC.read(cfg, rec["id"])["status"] == "open"


# ---- review round 3 ------------------------------------------------------------------------

def test_escalating_again_withdraws_a_stale_open_record(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    old = _esc(cfg)
    st = _state(cfg)
    st["park"] = {**st["park"], "reason": "cost_cap"}      # hand edit: the escalation is lost
    S.write_state(cfg, CID, st)
    new = _esc(cfg, question="again")
    assert ESC.read(cfg, old["id"])["status"] == "withdrawn"
    assert [r["id"] for r in ESC.list_all(cfg, "open")] == [new["id"]]
    assert ESC.open_for(cfg, CID)["id"] == new["id"]
    assert [r["id"] for r in ESC.open_live(cfg)] == [new["id"]]


def test_withdraw_for_campaign_closes_every_open_record(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    a = _esc(cfg)
    ESC._create(cfg, {"by": "conductor", "campaign": CID, "spec_id": None, "project": None,
                      "question": "dup", "options": [], "recommendation": None,
                      "facts": [], "park": None})
    ESC.withdraw_for_campaign(cfg, CID, "done", "conductor")
    assert ESC.list_all(cfg, "open") == [] and ESC.read(cfg, a["id"])["status"] == "withdrawn"


def test_remind_due_claims_under_the_escalations_lock(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, remind_s=60)
    rec = _esc(cfg, None)
    held = []
    real_locked, real_write = E._locked, ESC._write

    class _Tracked:
        def __init__(self, path, **kw):
            self.cm = real_locked(path, **kw)

        def __enter__(self):
            self.cm.__enter__()
            held.append(1)

        def __exit__(self, *exc):
            held.pop()
            return self.cm.__exit__(*exc)
    writes = []

    def write(c, r):
        writes.append(bool(held))
        real_write(c, r)
    monkeypatch.setattr(E, "_locked", _Tracked)
    monkeypatch.setattr(ESC, "_write", write)
    ESC.remind_due(cfg, dt.datetime.fromisoformat(rec["created"]) + dt.timedelta(seconds=61))
    assert writes and all(writes)            # the claim (and the outcome) write under the lock


def test_remind_due_skips_a_record_that_raises(tmp_path, calls, monkeypatch):
    cfg = _cfg(tmp_path, remind_s=60)
    bad = _esc(cfg, None, question="bad")
    good = _esc(cfg, None, question="good")
    real = ESC._claim

    def claim(c, esc_id, *a):
        if esc_id == bad["id"]:
            raise OSError("disk gone")
        return real(c, esc_id, *a)
    monkeypatch.setattr(ESC, "_claim", claim)
    calls.clear()
    out = ESC.remind_due(cfg, dt.datetime.fromisoformat(good["created"])
                         + dt.timedelta(seconds=61))
    assert [o["id"] for o in out] == [good["id"]] and len(calls) == 1


def test_withdraw_still_mails_when_the_event_append_fails(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(E, "append", boom)
    ESC.withdraw(cfg, rec["id"], "not needed", "conductor")
    assert ESC.read(cfg, rec["id"])["status"] == "withdrawn"
    [m] = _infos(cfg)
    assert rec["id"] in m["text"]


def test_malformed_escalations_config_uses_defaults(tmp_path, calls):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["escalations"] = ["notify-send"]
    _parked(cfg)
    rec = _esc(cfg)
    assert rec["mail_id"] and rec["notified"]["ok"] and rec["notified"]["via"] == "notify-send"
    assert ESC.settings(cfg) == ESC.DEFAULTS
    cfg["agentic"]["escalations"] = {"remind_s": "soon", "notify": 5}
    ESC.remind_due(cfg, T0 + dt.timedelta(days=3))        # a bad remind_s falls back; no raise
    assert ESC.notify(cfg, rec)["ok"] is False


def test_campaign_record_and_event_carry_spec_id_and_project(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    rec = _esc(cfg)
    assert (rec["spec_id"], rec["project"]) == (CID[:9], "Meta-Tools")
    ev = [e for e in E.read_since(cfg, 0) if e["type"] == "escalation"][-1]
    assert (ev["campaign"], ev["spec_id"], ev["project"]) == (CID, CID[:9], "Meta-Tools")


# ---- SPEC-0235: answers ------------------------------------------------------------------

RV = "conformance_reviewer"
AC4 = "AC 4 output is sorted"


def _reviewed(cfg, extra_unmet=()):
    """A campaign parked `human_decision` after a review with a major, a minor and an unmet
    AC; returns its open escalation."""
    verdict = {"verdict": "fix", "score": 40, "fix_brief": "x", "loop": 0, "run": "002-r",
               "findings": [{"severity": "major", "title": "Wrong order", "files": ["a.py"]},
                            {"severity": "minor", "title": "Typo", "files": ["b.py"]}],
               "ac_assessment": [{"ac": AC4, "met": False}, {"ac": "AC 5 other", "met": True},
                                 *[{"ac": a, "met": False} for a in extra_unmet]]}
    _camp(cfg, "PARKED", last_review={"verdicts": {RV: verdict}},
          park={"reason": "loop_exhausted", "detail": "d", "since": S.now_iso(),
                "resume_to": "IMPLEMENTING"})
    return _esc(cfg, question="waive?", options=["yes", "no"])


def _answer(cfg, esc_id="ESC-0001", **kw):
    plan = ESC.plan_answer(cfg, esc_id, **kw)
    return plan, ESC.apply_answer(cfg, plan)


def test_choose_by_number_and_by_label(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg, options=["Resume now", "Abandon"])
    plan = ESC.plan_answer(cfg, "ESC-0001", choose="2")
    assert plan["answer"]["choice"] == 2 and ESC.read(cfg, "ESC-0001")["status"] == "open"
    _, rec = _answer(cfg, choose="  resume NOW ")
    assert rec["status"] == "answered" and rec["answered_by"] == "human" and rec["answered_at"]
    assert rec["answer"] == {"kind": "choose", "choice": 1, "label": "Resume now", "text": None,
                             "waive": [], "attest": [], "reason": None, "note": None}
    assert _state(cfg)["state"] == "PARKED" and _state(cfg)["park"]["reason"] == "human_decision"
    notes = [n["text"] for n in S.read_ledger(cfg, CID, types=["note"])]
    assert notes[-1] == "human: ESC-0001 chose 1 (Resume now)"
    [hd] = S.read_ledger(cfg, CID, types=["human_decision"])
    assert hd["escalation"] == "ESC-0001" and hd["kind"] == "choose"


def test_text_answer_by_steward_and_pinned_notes(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    long = "line one\n  line two " + "x" * 300
    plan, rec = _answer(cfg, text=long, note="n" * 250, by="steward:Meta-Tools",
                        human_said="ship it")
    assert rec["answered_by"] == "steward:Meta-Tools"
    one = " ".join(long.split())[:200] + "…"
    assert plan["summary"] == f"text: {one} — note: {'n' * 200}…"
    assert [n["text"] for n in S.read_ledger(cfg, CID, types=["note"])][-1] == (
        f"steward:Meta-Tools: ESC-0001 {plan['summary']}; the human said: \"ship it\" "
        "(relayed by steward:Meta-Tools)")


def test_override_stores_overrides_and_wakes_once(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan, rec = _answer(cfg, waive=[f"{RV}#0"], attest=[f"{RV}#ac0"], reason="checked by hand",
                        note="see PR")
    assert plan["summary"] == (f'waived {RV}#0; attested "{AC4}"; reason: checked by hand'
                               ' — note: see PR')
    st = _state(cfg)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "human_decision"
    ov = st["human_overrides"]
    [w] = ov["waive"]
    assert (w["id"], w["title"], w["files"], w["severity"], w["synthetic"], w["ac"]) == (
        f"{RV}#0", "Wrong order", ["a.py"], "major", False, None)
    assert (w["reason"], w["escalation"]) == ("checked by hand", "ESC-0001") and w["at"]
    [a] = ov["attest"]
    assert (a["ac"], a["reason"], a["escalation"]) == (AC4, "checked by hand", "ESC-0001")
    assert len(S.read_ledger(cfg, CID, types=["human_decision"])) == 1
    assert S.read_ledger(cfg, CID, types=["note"])[-1]["text"] == f"human: ESC-0001 {plan['summary']}"
    got = [e for e in E.read_since(cfg, 0) if e["type"] == "escalation_answered"]
    assert len(got) == 1 and got[0]["data"]["escalation_id"] == "ESC-0001"
    assert got[0]["data"]["kind"] == "override" and got[0]["data"]["summary"] == plan["summary"]
    before = len(E.read_since(cfg, 0))
    E.sync(cfg)
    assert [e["type"] for e in E.read_since(cfg, 0)[before:]].count("escalation_answered") == 0
    assert all(e["type"] != "human_decision" for e in E.read_since(cfg, 0))


def test_override_note_cuts_long_ac_text(tmp_path):
    cfg = _cfg(tmp_path)
    long_ac = "AC 9 " + "y" * 100
    _reviewed(cfg, extra_unmet=(long_ac,))
    plan = ESC.plan_answer(cfg, "ESC-0001", attest=[long_ac], reason="r")
    assert plan["summary"] == f'attested "{long_ac[:60]}…"; reason: r'
    plan = ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#1", f"{RV}#0"], reason="r")
    assert plan["summary"] == f"waived {RV}#1, {RV}#0; reason: r"


def test_waiving_a_real_finding_lists_its_ac_as_implicitly_attested(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)
    st["last_review"]["verdicts"][RV]["findings"][0]["ac"] = AC4
    S.write_state(cfg, CID, st)
    plan = ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#0"], reason="r")
    assert plan["override"]["implicitly_attested"] == [AC4]


def test_attest_by_ac_id_still_works_for_an_already_attested_ac(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)
    st["human_overrides"] = {"attest": [{"ac": AC4, "reason": "earlier"}]}
    S.write_state(cfg, CID, st)
    plan = ESC.plan_answer(cfg, "ESC-0001", attest=[f"{RV}#ac0"], reason="r")
    assert plan["answer"]["attest"] == [AC4]
    assert plan["override"]["reach"] == {AC4: [AC4]}


@pytest.mark.parametrize("kw,msg", [
    (dict(choose="3"), "not an option"),
    (dict(choose="maybe"), "not an option"),
    (dict(choose="1", text="x"), "exactly one"),
    (dict(), "exactly one"),
    (dict(text="x", waive=["a#0"], reason="r"), "exactly one"),
    (dict(choose="1", reason="r"), "--reason belongs"),
    (dict(waive=[f"{RV}#0"]), "non-empty --reason"),
    (dict(waive=[f"{RV}#0"], reason="   "), "non-empty --reason"),
    (dict(waive=["nobody#9"], reason="r"), "not a finding"),
    (dict(attest=["no such criterion at all"], reason="r"), "matches no unmet AC"),
    (dict(attest=[f"{RV}#ac7"], reason="r"), "not an AC finding"),
    (dict(text="  "), "empty --text"),
    (dict(text="x", by="not an address"), "address"),
])
def test_answer_refusals(tmp_path, kw, msg):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    with pytest.raises(ValueError, match=msg):
        ESC.plan_answer(cfg, "ESC-0001", **kw)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"


def test_attest_text_covering_two_acs_is_refused_listing_both(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg, extra_unmet=("AC 4 output is sorted and stable",))
    with pytest.raises(ValueError) as e:
        ESC.plan_answer(cfg, "ESC-0001", attest=["output is sorted"], reason="r")
    assert AC4 in str(e.value) and "AC 4 output is sorted and stable" in str(e.value)
    plan = ESC.plan_answer(cfg, "ESC-0001", attest=["AC 4 output is sorted and stable"],
                           reason="r")                     # an exact text is precise enough
    assert plan["answer"]["attest"] == ["AC 4 output is sorted and stable"]
    assert plan["override"]["reach"]["AC 4 output is sorted and stable"] == [
        "AC 4 output is sorted and stable"]                # only the exact AC (SPEC-0286)


def test_choose_needs_options_and_overrides_need_a_campaign(tmp_path):
    cfg = _cfg(tmp_path)
    _esc(cfg, None, options=[], recommend=None)
    with pytest.raises(ValueError, match="no options"):
        ESC.plan_answer(cfg, "ESC-0001", choose="1")
    with pytest.raises(ValueError, match="no campaign"):
        ESC.plan_answer(cfg, "ESC-0001", waive=["a#0"], reason="r")
    plan, rec = _answer(cfg, text="go on")                  # campaign-less: record + event only
    assert rec["status"] == "answered"
    assert [e["type"] for e in E.read_since(cfg, 0)].count("escalation_answered") == 1


def test_answered_and_withdrawn_records_are_refused(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    _answer(cfg, choose="1")
    with pytest.raises(ValueError, match="answered since"):
        ESC.plan_answer(cfg, "ESC-0001", choose="2")
    # a fresh record, withdrawn
    new = _esc(cfg)["id"]
    ESC.withdraw(cfg, new, "gone", "conductor")
    with pytest.raises(ValueError, match="withdrawn since"):
        ESC.plan_answer(cfg, new, choose="1")


def test_apply_after_a_withdrawal_is_refused_and_writes_nothing(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    plan = ESC.plan_answer(cfg, "ESC-0001", choose="1")
    ESC.withdraw(cfg, "ESC-0001", "gone", "conductor")
    n_events = len(E.read_since(cfg, 0))
    with pytest.raises(ValueError, match="withdrawn since"):
        ESC.apply_answer(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "withdrawn"
    assert S.read_ledger(cfg, CID, types=["human_decision"]) == []
    assert not [n for n in S.read_ledger(cfg, CID, types=["note"]) if "ESC-0001" in n["text"]
                and "chose" in n["text"]]
    assert len(E.read_since(cfg, 0)) == n_events


def test_apply_takes_item_lock_then_the_escalations_lock_nested(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    events = []
    real_item, real_lock = S.item_lock, E._locked
    import contextlib

    @contextlib.contextmanager
    def item(c, cid):
        events.append("item+")
        try:
            with real_item(c, cid):
                yield
        finally:
            events.append("item-")

    @contextlib.contextmanager
    def locked(path, **kw):
        name = "esc" if str(path).endswith("escalations/.lock") else "other"
        events.append(name + "+")
        try:
            with real_lock(path, **kw):
                yield
        finally:
            events.append(name + "-")
    monkeypatch.setattr(S, "item_lock", item)
    monkeypatch.setattr(E, "_locked", locked)
    plan = ESC.plan_answer(cfg, "ESC-0001", choose="1")
    events.clear()
    ESC.apply_answer(cfg, plan)
    # the escalations lock is entered and left while the item lock is held
    # (the ledger/state writes nest further, reentrant item locks inside the escalations lock)
    last_item_out = len(events) - 1 - events[::-1].index("item-")
    assert events.index("item+") < events.index("esc+") < events.index("esc-") < last_item_out
    held = 0
    for ev in events:
        held += (ev == "item+") - (ev == "item-")
        if ev == "esc+":
            assert held >= 1


def test_escalate_again_after_an_answered_text(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    _answer(cfg, text="not sure, look at the logs")
    assert _state(cfg)["park"]["reason"] == "human_decision"
    plan = ESC.plan_escalate(cfg, CID, question="which logs?", options=["a", "b"])
    rec = ESC.apply_escalate(cfg, plan)
    assert rec["id"] == "ESC-0002" and rec["status"] == "open"
    assert _state(cfg)["park"]["escalated_from"] == "loop_exhausted"
    assert ESC.read(cfg, "ESC-0001")["status"] == "answered"


def test_waiving_a_synthetic_finding_is_accepted_and_stored_as_synthetic(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan, _ = _answer(cfg, waive=[f"{RV}#ac0"], reason="r")
    assert plan["override"]["waive"][0]["synthetic"] is True
    [w] = _state(cfg)["human_overrides"]["waive"]
    assert w["id"] == f"{RV}#ac0" and w["synthetic"] is True and w["ac"] == AC4


def test_waiving_the_synthetic_fix_finding_is_stored_as_synthetic(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)
    v = st["last_review"]["verdicts"][RV]
    v["findings"] = []                      # `fix` with no finding ⇒ a synthetic `#fix`
    v["ac_assessment"] = []
    v["fix_brief"] = "please fix the ordering"
    S.write_state(cfg, CID, st)
    _answer(cfg, waive=[f"{RV}#fix"], reason="r")
    [w] = _state(cfg)["human_overrides"]["waive"]
    assert w["id"] == f"{RV}#fix" and w["synthetic"] is True and w["severity"] == "major"


def test_waiving_a_merged_finding_by_its_merged_id(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)
    shared = {"severity": "major", "title": "Wrong order", "files": ["a.py"]}
    base = {"verdict": "fix", "score": 40, "fix_brief": "x", "loop": 0, "run": "003-t",
            "findings": [dict(shared)], "ac_assessment": []}
    st["last_review"]["verdicts"][RV] = {**base, "run": "002-r"}
    st["last_review"]["verdicts"]["test_reviewer"] = base
    S.write_state(cfg, CID, st)
    from nightwright.agentic import profiles as PR
    tri = Q.triage_reviews(st["last_review"]["verdicts"], PR.resolve_profile(cfg, "balanced"))
    [merged] = [f for f in tri["blocking"] if f["title"] == "Wrong order"]
    assert sorted(merged["personas"]) == ["conformance_reviewer", "test_reviewer"]
    plan, _ = _answer(cfg, waive=[merged["id"]], reason="r")
    assert plan["answer"]["waive"] == [merged["id"]]
    [w] = _state(cfg)["human_overrides"]["waive"]
    assert (w["id"], w["title"], w["files"], w["synthetic"]) == (
        merged["id"], "Wrong order", ["a.py"], False)


def test_a_deferred_escalation_is_refused_until_the_campaign_parks(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg, frm="conductor")
    finally:
        lease.release()
    assert rec["park"]["mode"] == "deferred"
    with pytest.raises(ValueError, match="pending: the campaign has not parked yet"):
        ESC.plan_answer(cfg, rec["id"], choose="1")
    # the campaign changes under a plan made before: apply re-checks under the lock
    st = _state(cfg)
    before = dict(st)
    # no plan is possible now, so build one by hand
    plan = {"id": rec["id"], "campaign": CID, "by": "human", "summary": "chose 1 (yes)",
            "answer": {"kind": "choose", "choice": 1, "label": "yes", "text": None, "waive": [],
                       "attest": [], "reason": None, "note": None}, "override": None}
    n_events = len(E.read_since(cfg, 0))
    with pytest.raises(ValueError, match="pending"):
        ESC.apply_answer(cfg, plan)
    assert ESC.read(cfg, rec["id"])["status"] == "open"
    assert _state(cfg) == before
    assert S.read_ledger(cfg, CID, types=["human_decision"]) == []
    assert len(E.read_since(cfg, 0)) == n_events
    # once the park lands, the answer is accepted
    step = Q.plan_step(_state(cfg), {"personas": {}})
    Q._park_row(cfg, _state(cfg), step)
    _, done = _answer(cfg, rec["id"], choose="1")
    assert done["status"] == "answered"


def test_two_overrides_accumulate(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _answer(cfg, waive=[f"{RV}#0"], reason="first")
    _esc(cfg, question="again?")
    _answer(cfg, "ESC-0002", waive=[f"{RV}#1"], attest=[AC4], reason="second")
    ov = _state(cfg)["human_overrides"]
    assert [w["id"] for w in ov["waive"]] == [f"{RV}#0", f"{RV}#1"]
    assert [a["ac"] for a in ov["attest"]] == [AC4]
    assert [w["escalation"] for w in ov["waive"]] == ["ESC-0001", "ESC-0002"]



def test_apply_leaves_the_whole_park_unchanged_for_every_form(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    for n, kw in enumerate((dict(choose="1"), dict(text="go on"),
                            dict(waive=[f"{RV}#0"], attest=[f"{RV}#ac0"], reason="r")), 1):
        if n > 1:
            _esc(cfg)                                    # a fresh record re-parks (own detail)
        before = _state(cfg)["park"]
        assert set(before) >= {"reason", "detail", "since", "resume_to"}
        _answer(cfg, f"ESC-{n:04d}", **kw)
        st = _state(cfg)
        assert st["park"] == before and st["state"] == "PARKED"


def test_a_repeated_waive_id_is_stored_once(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan, _ = _answer(cfg, waive=[f"{RV}#0", f"{RV}#0"], reason="r")
    assert plan["answer"]["waive"] == [f"{RV}#0"]
    assert [w["id"] for w in _state(cfg)["human_overrides"]["waive"]] == [f"{RV}#0"]
    assert plan["summary"] == f"waived {RV}#0; reason: r"


def test_mixed_and_reasonless_forms_raise_the_form_error(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    for kw in (dict(choose="1", text="x"), dict(), dict(choose="1", reason="r"),
               dict(waive=[f"{RV}#0"])):
        with pytest.raises(ESC.AnswerFormError):
            ESC.plan_answer(cfg, "ESC-0001", **kw)
    with pytest.raises(ValueError) as e:                  # other refusals are plain errors
        ESC.plan_answer(cfg, "ESC-0001", choose="9")
    assert not isinstance(e.value, ESC.AnswerFormError)


def test_an_unreadable_campaign_state_refuses_every_answer_form(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan = ESC.plan_answer(cfg, "ESC-0001", choose="1")
    S._state_path(cfg, CID).write_text("{not json")
    for kw in (dict(choose="1"), dict(text="x"), dict(waive=[f"{RV}#0"], reason="r")):
        with pytest.raises(ValueError, match="missing or unreadable"):
            ESC.plan_answer(cfg, "ESC-0001", **kw)
    n_events = len(E.read_since(cfg, 0))
    with pytest.raises(ValueError, match="missing or unreadable"):
        ESC.apply_answer(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    assert len(E.read_since(cfg, 0)) == n_events


def test_waiving_a_finding_whose_ac_covers_two_unmet_acs_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg, extra_unmet=("AC 4 output is sorted and stable",))
    st = _state(cfg)
    st["last_review"]["verdicts"][RV]["findings"][0]["ac"] = "output is sorted"
    S.write_state(cfg, CID, st)
    with pytest.raises(ValueError) as e:
        ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#0"], reason="r")
    assert "covers 2 ACs" in str(e.value) and AC4 in str(e.value)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"


def test_plan_override_stores_resolved_ac_text(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan = ESC.plan_answer(cfg, "ESC-0001", attest=["output is sorted"], reason="r")
    assert plan["override"]["attest"] == [AC4]             # the full AC, not the typed text
    assert plan["override"]["reach"][AC4] == [AC4]
    st = _state(cfg)
    st["last_review"]["verdicts"][RV]["findings"][0]["ac"] = "output is sorted"
    S.write_state(cfg, CID, st)
    plan = ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#0"], reason="r")
    [w] = plan["override"]["waive"]
    assert w["ac"] == "output is sorted" and w["resolved_ac"] == [AC4]
    assert plan["override"]["implicitly_attested"] == [AC4]


def test_answer_state_write_failure_keeps_record_open(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan = ESC.plan_answer(cfg, "ESC-0001", attest=[f"{RV}#ac0"], reason="r")
    real = S.write_state
    boom = {"n": 0}

    def flaky(*a, **kw):
        boom["n"] += 1
        if boom["n"] == 1:
            raise OSError("disk full")
        return real(*a, **kw)
    monkeypatch.setattr(S, "write_state", flaky)
    with pytest.raises(OSError, match="disk full"):
        ESC.apply_answer(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    assert "human_overrides" not in _state(cfg)
    rec = ESC.apply_answer(cfg, plan)                       # the retry goes through
    assert rec["status"] == "answered" and _state(cfg)["human_overrides"]["attest"][0]["ac"] == AC4
    assert [e for e in E.read_since(cfg, 0) if e["type"] == "escalation_answered"]


def test_apply_answer_returns_event_error_without_persisting_it(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    plan = ESC.plan_answer(cfg, "ESC-0001", choose="1")
    monkeypatch.setattr(E, "append", lambda *a, **kw: (_ for _ in ()).throw(OSError("nope")))
    rec = ESC.apply_answer(cfg, plan)
    assert rec["status"] == "answered" and rec["event_error"] == "nope"
    assert "event_error" not in ESC.read(cfg, "ESC-0001")


def test_waived_partial_ac_finding_clears_full_ac_on_next_triage(tmp_path):
    from nightwright.agentic import queue as Q
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)
    st["last_review"]["verdicts"][RV]["findings"][0]["ac"] = "output is sorted"
    S.write_state(cfg, CID, st)
    _answer(cfg, waive=[f"{RV}#0"], reason="r")
    st = _state(cfg)
    hw, at = Q.human_overrides_of(st)
    out = Q.triage_reviews(st["last_review"]["verdicts"], {"name": "balanced"}, (), hw, at)
    assert out["attested"] == [AC4] and f"{RV}#ac0" not in out["synthetic"]


# ---- SPEC-0286: overrides are idempotent, withdrawable and exact ------------------------------

def _half_answered(cfg, monkeypatch):
    """ESC-0001 answered with one waive and one attest whose record write fails once: the
    overrides are stored and the record stays open."""
    plan = ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#1"], attest=[f"{RV}#ac0"], reason="r")
    real = ESC._write
    boom = {"n": 0}

    def flaky(cfg_, rec):
        if rec.get("status") == "answered" and not boom["n"]:
            boom["n"] += 1
            raise OSError("disk full")
        return real(cfg_, rec)
    monkeypatch.setattr(ESC, "_write", flaky)
    with pytest.raises(OSError, match="disk full"):
        ESC.apply_answer(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    return plan


def _overrides(cfg, esc_id):
    h = _state(cfg).get("human_overrides") or {}
    return ([w for w in h.get("waive") or [] if w.get("escalation") == esc_id],
            [a for a in h.get("attest") or [] if a.get("escalation") == esc_id])


def test_answer_retry_after_record_write_failure_does_not_duplicate_overrides(tmp_path,
                                                                                monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    plan = _half_answered(cfg, monkeypatch)
    waive, attest = _overrides(cfg, "ESC-0001")
    assert len(waive) == len(attest) == 1                 # stored before the record closed
    rec = ESC.apply_answer(cfg, plan)                      # the retry
    assert rec["status"] == "answered"
    waive, attest = _overrides(cfg, "ESC-0001")
    assert len(waive) == len(attest) == 1
    assert waive[0]["id"] == f"{RV}#1" and attest[0]["ac"] == AC4


def test_fresh_plan_retry_after_record_write_failure_accepts_the_same_override(tmp_path,
                                                                               monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)
    # the stored half-written waiver hides RV#1 from the overridden view, but the CLI/TUI
    # retry builds a new plan that must still accept it
    assert f"{RV}#1" not in [f["id"] for f in ESC.answerable_findings(cfg, _state(cfg))]
    plan = ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#1"], attest=[f"{RV}#ac0"], reason="r")
    assert plan["answer"]["waive"] == [f"{RV}#1"] and plan["answer"]["attest"] == [AC4]
    assert ESC.apply_answer(cfg, plan)["status"] == "answered"
    waive, attest = _overrides(cfg, "ESC-0001")
    assert len(waive) == len(attest) == 1
    assert waive[0]["id"] == f"{RV}#1" and attest[0]["ac"] == AC4


def test_text_answer_after_half_written_override_drops_its_overrides(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)
    assert _overrides(cfg, "ESC-0001") != ([], [])
    plan = ESC.plan_answer(cfg, "ESC-0001", text="resume as is")
    assert ESC.apply_answer(cfg, plan)["status"] == "answered"
    assert _overrides(cfg, "ESC-0001") == ([], [])
    assert f"{RV}#1" in [f["id"] for f in ESC.answerable_findings(cfg, _state(cfg))]


def test_withdraw_strips_that_escalations_overrides(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)                                       # an earlier, answered ESC-0000
    st["human_overrides"] = {
        "waive": [{"id": "x#0", "title": "t", "files": [], "severity": "minor", "ac": None,
                   "resolved_ac": [], "synthetic": False, "reason": "old",
                   "escalation": "ESC-0000", "at": S.now_iso()}],
        "attest": [{"ac": "AC 1 old", "reason": "old", "escalation": "ESC-0000",
                    "at": S.now_iso()}]}
    S.write_state(cfg, CID, st)
    _half_answered(cfg, monkeypatch)
    assert _overrides(cfg, "ESC-0001") != ([], [])
    ESC.apply_withdraw(cfg, ESC.plan_withdraw(cfg, "ESC-0001", reason="gave up", by="human"))
    assert ESC.read(cfg, "ESC-0001")["status"] == "withdrawn"
    assert _overrides(cfg, "ESC-0001") == ([], [])
    old_w, old_a = _overrides(cfg, "ESC-0000")
    assert [w["id"] for w in old_w] == ["x#0"] and [a["ac"] for a in old_a] == ["AC 1 old"]
    h = _state(cfg)["human_overrides"]
    assert len(h["waive"]) == len(h["attest"]) == 1
    assert _state(cfg)["state"] == "PARKED"                # never resumes the campaign
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == "escalation ESC-0001 withdrawn: gave up; 2 override(s) removed"


def test_withdraw_state_write_failure_leaves_the_record_open_to_retry(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)
    real = S.write_state
    monkeypatch.setattr(S, "write_state", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    plan = ESC.plan_withdraw(cfg, "ESC-0001", reason="gave up", by="human")
    with pytest.raises(OSError):
        ESC.apply_withdraw(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"   # not closed over live overrides
    monkeypatch.setattr(S, "write_state", real)
    ESC.apply_withdraw(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "withdrawn"
    assert _overrides(cfg, "ESC-0001") == ([], [])


def test_withdraw_retry_after_record_write_failure_keeps_the_override_count(tmp_path,
                                                                            monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)
    real = ESC._write
    boom = {"n": 0}

    def flaky(cfg_, rec):                 # the state is stripped, then the close fails once
        if rec.get("status") == "withdrawn" and not boom["n"]:
            boom["n"] += 1
            raise OSError("disk full")
        return real(cfg_, rec)
    monkeypatch.setattr(ESC, "_write", flaky)
    plan = ESC.plan_withdraw(cfg, "ESC-0001", reason="gave up", by="human")
    with pytest.raises(OSError, match="disk full"):
        ESC.apply_withdraw(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    assert _overrides(cfg, "ESC-0001") == ([], [])         # already gone from the state
    ESC.apply_withdraw(cfg, plan)                           # the retry strips nothing more
    assert ESC.read(cfg, "ESC-0001")["status"] == "withdrawn"
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == "escalation ESC-0001 withdrawn: gave up; 2 override(s) removed"


def test_system_withdraw_keeps_the_half_written_overrides(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)
    real = S.write_state                  # a human withdraw counted them, then failed to strip
    monkeypatch.setattr(S, "write_state", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        ESC.apply_withdraw(cfg, ESC.plan_withdraw(cfg, "ESC-0001", reason="x", by="human"))
    monkeypatch.setattr(S, "write_state", real)
    before = _overrides(cfg, "ESC-0001")
    assert len(before[0]) == len(before[1]) == 1
    rec = ESC.withdraw_for_campaign(cfg, CID, "resumed", "nw")   # clear_request=False
    assert rec["status"] == "withdrawn" and "overrides_removed" not in rec
    assert _overrides(cfg, "ESC-0001") == before            # the resume keeps them (Non-goal)
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == "escalation ESC-0001 withdrawn: resumed"


def test_withdraw_before_the_park_drops_the_request_and_the_overrides_in_one_write(
        tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)                   # deferred: a human_decision park request, not parked
    finally:
        lease.release()
    st = _state(cfg)
    assert st["park_requested"]["reason"] == "human_decision"
    st["human_overrides"] = {
        "waive": [{"id": "x#0", "reason": "r", "escalation": rec["id"], "at": S.now_iso()},
                  {"id": "x#1", "reason": "old", "escalation": "ESC-0000", "at": S.now_iso()}],
        "attest": [{"ac": "AC 1", "reason": "r", "escalation": rec["id"], "at": S.now_iso()}]}
    S.write_state(cfg, CID, st)
    real, writes = S.write_state, []
    monkeypatch.setattr(S, "write_state", lambda *a, **k: (writes.append(a), real(*a, **k)))
    ESC.apply_withdraw(cfg, ESC.plan_withdraw(cfg, rec["id"], reason="gave up", by="human"))
    assert len(writes) == 1
    st = _state(cfg)
    assert "park_requested" not in st
    assert [w["id"] for w in st["human_overrides"]["waive"]] == ["x#1"]
    assert st["human_overrides"]["attest"] == []
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == f"escalation {rec['id']} withdrawn: gave up; 2 override(s) removed"


def test_answer_after_a_failed_withdraw_drops_its_stale_count(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)
    real_state, real_write = S.write_state, ESC._write
    monkeypatch.setattr(S, "write_state", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    plan = ESC.plan_withdraw(cfg, "ESC-0001", reason="gave up", by="human")
    with pytest.raises(OSError):                   # counted 2 on the record, state not stripped
        ESC.apply_withdraw(cfg, plan)
    assert ESC.read(cfg, "ESC-0001")["overrides_removed"] == 2
    monkeypatch.setattr(S, "write_state", real_state)
    # a --text answer strips the 2 overrides, then its record write fails
    monkeypatch.setattr(ESC, "_write", lambda c, r: (_ for _ in ()).throw(OSError("full"))
                        if r.get("status") == "answered" else real_write(c, r))
    with pytest.raises(OSError):
        ESC.apply_answer(cfg, ESC.plan_answer(cfg, "ESC-0001", text="resume as is"))
    rec = ESC.read(cfg, "ESC-0001")
    assert rec["status"] == "open" and "overrides_removed" not in rec
    assert _overrides(cfg, "ESC-0001") == ([], [])
    monkeypatch.setattr(ESC, "_write", real_write)
    ESC.apply_withdraw(cfg, plan)                  # strips nothing: the answer did it
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == "escalation ESC-0001 withdrawn: gave up"


def test_refused_withdraw_of_an_answered_record_leaves_the_state_alone(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg, "IMPLEMENTING")
    lease = L.acquire(cfg, [CID])
    try:
        rec = _esc(cfg)                   # deferred: a human_decision park request, not parked
    finally:
        lease.release()
    st = _state(cfg)
    st["human_overrides"] = {
        "waive": [{"id": "x#0", "reason": "r", "escalation": rec["id"], "at": S.now_iso()}],
        "attest": [{"ac": "AC 1", "reason": "r", "escalation": rec["id"], "at": S.now_iso()}]}
    S.write_state(cfg, CID, st)
    ESC._write(cfg, {**rec, "status": "answered", "answered_at": S.now_iso()})
    before = _state(cfg)
    assert before["park_requested"]["reason"] == "human_decision"
    writes = []
    monkeypatch.setattr(S, "write_state", lambda *a, **k: writes.append(a))
    with pytest.raises(ValueError, match="answered, not open"):
        ESC.withdraw(cfg, rec["id"], "gave up", "human")
    assert writes == [] and _state(cfg) == before
    assert ESC.read(cfg, rec["id"])["status"] == "answered"


def test_malformed_overrides_survive_withdraw_and_answer(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    st = _state(cfg)
    st["human_overrides"] = {"waive": None, "attest": [
        "junk", 7, {"ac": "AC 1", "reason": "r", "escalation": "ESC-0001", "at": S.now_iso()}]}
    S.write_state(cfg, CID, st)
    ESC.apply_withdraw(cfg, ESC.plan_withdraw(cfg, "ESC-0001", reason="gave up", by="human"))
    assert _state(cfg)["human_overrides"] == {"waive": None, "attest": ["junk", 7]}
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == "escalation ESC-0001 withdrawn: gave up; 1 override(s) removed"
    # a later answer resets the non-list key and keeps the junk it cannot read
    st = _state(cfg)
    st["human_overrides"]["waive"] = "bad"
    S.write_state(cfg, CID, st)
    esc = _esc(cfg, question="waive?", options=["yes", "no"])["id"]
    _answer(cfg, esc, waive=[f"{RV}#1"], attest=[f"{RV}#ac0"], reason="r")
    h = _state(cfg)["human_overrides"]
    assert [w["id"] for w in h["waive"]] == [f"{RV}#1"]
    assert h["attest"][:2] == ["junk", 7] and h["attest"][2]["ac"] == AC4
    hw, at = Q.human_overrides_of(_state(cfg))
    assert [w["id"] for w in hw] == [f"{RV}#1"] and at == [AC4]


def test_withdraw_without_overrides_keeps_the_plain_note(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    ESC.apply_withdraw(cfg, ESC.plan_withdraw(cfg, "ESC-0001", reason="gave up", by="human"))
    note = S.read_ledger(cfg, CID, types=["note"])[-1]["text"]
    assert note == "escalation ESC-0001 withdrawn: gave up"


def test_waiver_resolved_ac_keeps_only_the_exact_ac(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    short, long_ = "pytest passes", "pytest passes with the new regression tests"
    _reviewed(cfg)
    st = _state(cfg)
    v = st["last_review"]["verdicts"][RV]
    v["ac_assessment"] = [{"ac": short, "met": False}, {"ac": long_, "met": False}]
    v["findings"][0]["ac"] = short
    S.write_state(cfg, CID, st)
    plan = ESC.plan_answer(cfg, "ESC-0001", waive=[f"{RV}#0"], reason="r")
    assert plan["override"]["waive"][0]["resolved_ac"] == [short]
    real = ESC._write                     # the record write fails: overrides stored, record open
    monkeypatch.setattr(ESC, "_write", lambda c, r: (_ for _ in ()).throw(OSError("full"))
                        if r.get("status") == "answered" else real(c, r))
    with pytest.raises(OSError):
        ESC.apply_answer(cfg, plan)
    st = _state(cfg)
    hw, at = Q.human_overrides_of(st)
    out = Q.triage_reviews(st["last_review"]["verdicts"], {"name": "balanced"}, (), hw, at)
    assert out["attested"] == [short] and out["outcome"] == "fix"   # the longer AC stays unmet
    # ... and visible: the waived finding no longer covers it, so it has its own synthetic major
    assert [(b["id"], b["title"]) for b in out["blocking"]] == [(f"{RV}#ac1", long_)]
    assert f"{RV}#ac1" in out["synthetic"]
    assert f"{RV}#ac1" in [f["id"] for f in ESC.answerable_findings(cfg, st)]
    monkeypatch.setattr(ESC, "_write", real)
    assert ESC.apply_answer(cfg, plan)["status"] == "answered"
    _esc(cfg, question="attest?")         # a later escalation sees ESC-0001's waiver applied
    again = ESC.plan_answer(cfg, "ESC-0002", attest=[f"{RV}#ac1"], reason="r")
    assert again["override"]["attest"] == [long_]


# ---- SPEC-0401: the stat-only signature lives here ---------------------------------------

def test_signature_is_sorted_stat_tuples_and_moves_on_a_write(tmp_path):
    cfg = _cfg(tmp_path)
    assert ESC.signature(cfg) == ()
    _esc(cfg, cid=None, question="first")
    _esc(cfg, cid=None, question="second")
    d = ESC.escalations_dir(cfg)
    want = tuple(sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns)
                        for p in d.glob("ESC-*.json")))
    s1 = ESC.signature(cfg)
    assert s1 == want and [n for n, *_ in s1] == ["ESC-0001.json", "ESC-0002.json"]
    ESC.withdraw(cfg, "ESC-0001", "r", "human")
    assert ESC.signature(cfg) != s1


def test_the_tui_no_longer_defines_its_own_signature():
    from nightwright.tui import agentic_model as AM
    assert not hasattr(AM, "escalations_signature")


# ---- SPEC-0403: the public unmet-AC accessor -------------------------------------------------

def test_unmet_acs_in_first_occurrence_order_and_accepted_by_attest(tmp_path):
    cfg = _cfg(tmp_path)
    _reviewed(cfg, extra_unmet=("AC 7 bravo", "AC 6 alpha", "AC 7 bravo"))
    st = _state(cfg)
    other = {**st["last_review"]["verdicts"][RV],
             "ac_assessment": [{"ac": "AC 6 alpha", "met": False},
                               {"ac": "AC 8 charlie", "met": False}]}
    st["last_review"]["verdicts"]["test_reviewer"] = other
    S.write_state(cfg, CID, st)
    got = ESC.unmet_acs(cfg, _state(cfg))
    assert got == [AC4, "AC 7 bravo", "AC 6 alpha", "AC 8 charlie"]
    assert got == ESC._review_findings(cfg, _state(cfg))[1]
    for text in got:
        plan = ESC.plan_answer(cfg, "ESC-0001", attest=[text], reason="r")
        assert plan["answer"]["attest"] == [text]


def test_unmet_acs_ignores_the_escalations_own_half_written_overrides(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _reviewed(cfg)
    _half_answered(cfg, monkeypatch)                      # ESC-0001 attested AC4, record open
    assert _overrides(cfg, "ESC-0001")[1]
    # an attested AC stays listed (`plan_answer` validates `--attest` against the same list,
    # and accepts it), with or without `esc_id`
    assert ESC.unmet_acs(cfg, _state(cfg), "ESC-0001") == [AC4]
    assert ESC.unmet_acs(cfg, _state(cfg)) == [AC4]
    plan = ESC.plan_answer(cfg, "ESC-0001", attest=[AC4], reason="r")
    assert plan["answer"]["attest"] == [AC4]
    assert ESC.unmet_acs(cfg, {"profile": "balanced"}) == []


# ---- SPEC-0704: every question for the human is one record -----------------------------------

STEWARD = "steward:Meta-Tools"


@pytest.fixture
def subj(tmp_path):
    """Two known projects and two ideas; IDEA-7 cites a spec that is not in this checkout."""
    store = Store(tmp_path / "w")
    store.cfg.update(agentic={"lease_ttl_s": 120}, org_files=[str(store.org / "ideas.org")],
                     outbox_targets={
        "Meta-Tools": {"repo_path": str(tmp_path)}, "Other": {"repo_path": str(tmp_path)}})
    (store.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    store.idea("IDEA-7", project="Meta-Tools", spec="SPEC-0688")
    store.idea("IDEA-8", project="Other")
    store.idea("IDEA-9")
    return store.cfg


def _ask(cfg, question="Accept the draft?", frm=STEWARD, **kw):
    return ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, None, question=question, frm=frm, **kw))


def _about(rec):
    return rec["project"], rec["idea_id"], rec["spec_id"]


def test_a_question_without_a_campaign_names_its_subject(subj):
    rec = _ask(subj, idea="idea-7")
    assert _about(rec) == ("Meta-Tools", "IDEA-7", "SPEC-0688")
    assert (rec["topic"], rec["askers"], rec["campaign"]) == ("scope", [STEWARD], None)
    assert _about(_ask(subj, "And this?", spec="SPEC-0999")) == ("Meta-Tools", None, "SPEC-0999")
    assert _about(_ask(subj, "Only the project?")) == ("Meta-Tools", None, None)
    assert _about(_ask(subj, "Ask Other?", frm="conductor", idea="IDEA-8")) == \
        ("Other", "IDEA-8", None)
    assert S.list_campaigns(subj) == []


@pytest.mark.parametrize("kw, message", [
    ({"project": "Other"}, "cannot ask about Other"),
    ({"idea": "IDEA-8"}, "belongs to Other"),
    ({"idea": "IDEA-404"}, "unknown idea"),
    ({"spec": "not a spec"}, "not a spec id"),
    ({"project": "Nope"}, "unknown project"),
    ({"topic": "recovery"}, "can time out"),
    ({"topic": "judgment"}, "can time out"),
    ({"frm": "conductor", "idea": "IDEA-9"}, "has no project"),
    ({"frm": "conductor", "spec": "SPEC-0999"}, "has no project"),
])
def test_a_wrong_subject_is_refused(subj, kw, message):
    with pytest.raises(ValueError, match=message):
        _ask(subj, **kw)
    assert ESC.list_all(subj) == []


def test_a_parked_campaign_on_the_subject_wants_defer(subj):
    cid = _camp(subj, "PARKED", idea={"id": "IDEA-7", "heading": "h"}, spec_id="SPEC-0688",
                park={"reason": "loop_exhausted", "since": S.now_iso()})
    for kw in ({"idea": "IDEA-7"}, {"spec": "SPEC-0688"}):
        with pytest.raises(ValueError, match=f"nw queue escalate {cid} --defer"):
            _ask(subj, **kw)
    with pytest.raises(ValueError, match="without a campaign"):
        ESC.plan_escalate(subj, cid, question="q", idea="IDEA-7")


def test_the_same_question_is_one_record(subj, calls):
    first = _ask(subj, idea="IDEA-7")
    mails, notes = len(M.read_inbox(subj, "human")), len(calls)
    again = _ask(subj, "  accept THE\n draft? ", spec="SPEC-0688", frm="conductor",
                 project="Meta-Tools", topic="scope")
    assert again["existing"] is True and again["id"] == first["id"]
    assert ESC.read(subj, first["id"])["askers"] == [STEWARD, "conductor"]
    assert (len(M.read_inbox(subj, "human")), len(calls)) == (mails, notes)
    with pytest.raises(ValueError, match="ESC-0001 already asks about.*--another"):
        _ask(subj, "Something else?", idea="IDEA-7")
    assert _ask(subj, "Something else?", idea="IDEA-7", another=True)["id"] == "ESC-0002"
    assert _ask(subj, "A plain one?")["id"] == "ESC-0003"          # no subject: text only
    assert _ask(subj, "Another plain one?")["id"] == "ESC-0004"
    assert _ask(subj, "a plain  one?")["id"] == "ESC-0003"


def test_the_same_question_on_a_campaign_is_one_record(tmp_path, calls):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg)
    before = len(calls), len(M.read_inbox(cfg, "human"))
    again = _esc(cfg, question="Ship  IT?")
    assert (again["id"], again["existing"]) == ("ESC-0001", True)
    assert (len(calls), len(M.read_inbox(cfg, "human"))) == before
    with pytest.raises(ValueError, match="already has an open escalation"):
        _esc(cfg, question="something else?")


def test_a_question_that_may_time_out_joins_no_human_only_one(subj):
    first = _ask(subj, "Retry?", frm="conductor", topic="recovery")
    second = _ask(subj, "Retry?", frm="conductor", topic="scope")
    assert first["id"] != second["id"] and not second.get("existing")


def test_two_calls_at_once_open_one_record(subj, calls):
    plans = [ESC.plan_escalate(subj, None, question="Both?", frm=STEWARD, idea="IDEA-7")
             for _ in range(2)]
    assert [p["existing"] for p in plans] == [None, None]
    gate, out = threading.Barrier(2), []

    def go(plan):
        gate.wait(waits.WAIT_S)
        out.append(ESC.apply_escalate(subj, plan))

    threads = [threading.Thread(target=go, args=(p,)) for p in plans]
    for t in threads:
        t.start()
    for t in threads:
        waits.join(t, waits.WAIT_S)
    assert [r["id"] for r in out] == ["ESC-0001"] * 2 and len(ESC.list_all(subj)) == 1
    assert sorted(bool(r.get("existing")) for r in out) == [False, True]
    assert len(M.read_inbox(subj, "human")) == 1 and len(calls) == 1


def test_a_record_closed_since_the_plan_is_not_joined(subj):
    _ask(subj, idea="IDEA-7")
    plan = ESC.plan_escalate(subj, None, question="Accept the draft?", frm=STEWARD, idea="IDEA-7")
    ESC.withdraw(subj, "ESC-0001", by=STEWARD, reason="moot")
    with pytest.raises(ValueError, match="changed since the plan"):
        ESC.apply_escalate(subj, plan)


def _events(cfg, kind):
    path = S.agentic_dir(cfg) / "events.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r["type"] == kind]


def test_an_answer_mails_the_steward_that_asked(subj):
    _ask(subj, idea="IDEA-7")
    plan, rec = _answer(subj, text="Accept it", by="human")
    assert plan["actor"] == "the Meta-Tools steward" and "mail_error" not in rec
    (mail,) = M.read_inbox(subj, STEWARD)
    assert mail["kind"] == "info" and mail["re"] is None
    for part in ("ESC-0001", "IDEA-7", "Accept the draft?", "Accept it"):
        assert part in mail["text"]
    (ev,) = _events(subj, "escalation_answered")
    assert ev["data"]["askers"] == [STEWARD]
    with pytest.raises(ValueError):
        _answer(subj, text="again")
    assert len(M.read_inbox(subj, STEWARD)) == 1


def test_the_answerer_is_not_mailed_and_a_withdrawal_mails(subj):
    _ask(subj, idea="IDEA-7")
    _answer(subj, text="ok", by=STEWARD, human_said="ok")
    assert M.read_inbox(subj, STEWARD) == []
    _ask(subj, "Another?")
    ESC.withdraw(subj, "ESC-0002", by="conductor", reason="moot")
    (mail,) = M.read_inbox(subj, STEWARD)
    assert "ESC-0002" in mail["text"] and "moot" in mail["text"]


def test_a_failed_mail_leaves_the_record_answered(subj, monkeypatch):
    _ask(subj, idea="IDEA-7")

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(M, "send", broken)
    _, rec = _answer(subj, text="ok")
    assert rec["mail_error"] == f"{STEWARD}: disk full"
    stored = ESC.read(subj, "ESC-0001")
    assert stored["status"] == "answered" and "mail_error" not in stored


@pytest.mark.parametrize("topic", [None, *ESC.TOPICS])
@pytest.mark.parametrize("kind", [None, "cost", "deferral", "red_main", "worker_lost"])
def test_human_only_over_every_topic_and_kind(topic, kind):
    auto = kind != "cost" and (topic in ESC.AUTO_TOPICS or (
        topic is None and kind in ESC.RECOVERY_KINDS))
    assert ESC.human_only({"topic": topic, "kind": kind}) is not auto


def test_only_the_human_s_words_answer_a_human_only_record(subj):
    _ask(subj, idea="IDEA-7")
    for kw in ({"by": "conductor"}, {"by": STEWARD}, {"by": STEWARD, "human_said": "  "},
               {"by": "human", "relayed_by": "agent:session"}):
        with pytest.raises(ValueError, match="only the human answers ESC-0001.*--human-said"):
            _answer(subj, text="ok", **kw)
    with pytest.raises(ValueError, match="belongs to Meta-Tools"):
        _answer(subj, text="ok", by="steward:Other", human_said="ok")
    assert ESC.read(subj, "ESC-0001")["status"] == "open"
    _, rec = _answer(subj, text="ok", by="conductor", human_said="yes, do it")
    assert (rec["answered_by"], rec["answer"]["human_said"]) == ("conductor", "yes, do it")
    _ask(subj, "Next?")
    _, rec = _answer(subj, "ESC-0002", text="ok", by="human", human_said="fine",
                     relayed_by="agent:session")
    assert (rec["answered_by"], rec["answer"]["relayed_by"]) == ("human", "agent:session")


def test_a_recovery_record_needs_no_human_words(tmp_path):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _esc(cfg, topic="recovery")
    _, rec = _answer(cfg, choose="1", by="conductor")
    assert rec["answered_by"] == "conductor" and "human_said" not in rec["answer"]


# ---- SPEC-0766: the human's decision, the carrier, and the result --------------------------

_DASH = {"via": "dashboard", "login": "h@example", "node": "phone", "node_ip": "100.0.0.1"}


@pytest.mark.parametrize("status,by,answer,topic,counts", [
    ("open", None, None, "scope", False),                                       # 1
    ("answered", "conductor", {"auto": True, "human_said": "x"}, "judgment", False),     # 2
    ("answered", "steward:Meta-Tools", {"human_said": "ship it"}, "scope", True),        # 3
    ("answered", "conductor", {"origin": {"via": "cli"}}, "recovery", False),            # 4
    ("answered", "human", {"relayed_by": "agent:session"}, "scope", False),              # 5
    ("answered", "human", {"origin": {"via": "cli", "agent": "agent:session"}},
     "recovery", False),                                                                 # 5
    ("answered", "human", {"origin": _DASH}, "recovery", True),                          # 6
    ("answered", "human", {"origin": {"via": "cli", "agent": None}}, "scope", True),     # 6
    ("answered", "human", {}, "scope", True),                                            # 7
    ("answered", "human", {}, "recovery", False),                                        # 7
])
def test_human_decision_rules(status, by, answer, topic, counts):
    got, why = ESC.human_decision({"status": status, "answered_by": by, "answer": answer,
                                   "topic": topic})
    assert got is counts and why


def _loose(cfg, **kw):
    """A question without a campaign."""
    kw.setdefault("question", "do it?")
    kw.setdefault("options", ["yes", "no"])
    kw.setdefault("recommend", None)
    return _esc(cfg, None, **kw)


@pytest.mark.parametrize("kw,carrier", [
    ({"frm": "steward:Meta-Tools"}, "steward:Meta-Tools"),
    ({"frm": "conductor"}, "conductor"),
    ({"frm": "steward:Meta-Tools", "carrier": "conductor"}, "conductor"),
    ({"frm": "conductor", "project": "Meta-Tools", "carrier": "steward:Meta-Tools"},
     "steward:Meta-Tools"),
])
def test_every_record_without_a_campaign_has_a_carrier(subj, kw, carrier):
    cfg = subj
    rec = _loose(cfg, **kw)
    assert rec["carrier"] == carrier == ESC.read(cfg, rec["id"])["carrier"]
    who = "conductor" if carrier == "conductor" else "Meta-Tools steward"
    assert ESC.actor(rec) == f"the {who}"


def test_an_invalid_carrier_writes_nothing(subj):
    cfg = subj
    for kw in ({"frm": "conductor", "carrier": "steward:Meta-Tools"},       # no project
               {"frm": "steward:Meta-Tools", "carrier": "steward:Other"},
               {"frm": "conductor", "carrier": "human"}):
        with pytest.raises(ValueError, match="--carrier"):
            _loose(cfg, **kw)
    _parked(cfg)
    with pytest.raises(ValueError, match="without a campaign"):
        _esc(cfg, carrier="conductor")
    assert ESC.list_all(cfg) == []


def test_a_join_keeps_the_carrier_and_an_old_open_record_gets_the_default(subj):
    cfg = subj
    _loose(cfg, frm="steward:Meta-Tools")
    with pytest.raises(ValueError, match="carried out by steward:Meta-Tools"):
        _loose(cfg, frm="conductor", project="Meta-Tools", carrier="conductor")
    joined = _loose(cfg, frm="conductor", project="Meta-Tools")
    assert joined["existing"] and joined["carrier"] == "steward:Meta-Tools"
    ESC._mutate(cfg, "ESC-0001", lambda r: r.pop("carrier"))
    assert ESC.read(cfg, "ESC-0001")["carrier"] == "steward:Meta-Tools"
    assert ESC.carrier_of({"askers": ["steward:Meta-Tools"], "campaigns": ["c"]}) == "conductor"


def test_the_answer_writes_the_apply_block_and_mails_the_carrier(subj):
    cfg = subj
    _loose(cfg, frm="conductor", project="Meta-Tools", carrier="steward:Meta-Tools")
    _, rec = _answer(cfg, choose="1", origin=_DASH)
    assert rec["answer"]["origin"] == _DASH and ESC.unapplied(cfg, rec)
    assert rec["apply"] == {"raised": 0, "raised_at": None, "applied_at": None,
                            "applied_by": None, "result": None}
    (mail,) = M.read_inbox(cfg, "steward:Meta-Tools")          # the carrier did not ask
    assert mail["text"].endswith("check: nw escalations show ESC-0001")
    assert ('nw escalations applied ESC-0001 --by steward:Meta-Tools --result "…" --yes'
            in mail["text"])
    assert "steward that asked applies it" not in mail["text"]
    assert "carried out by: steward:Meta-Tools\n" in mail["text"]                 # SPEC-0821
    (ev,) = E.read_since(cfg, 0, types=["escalation_answered"])
    assert ev["data"]["carrier"] == "steward:Meta-Tools"


def test_a_campaign_answer_has_no_apply_block(subj):
    cfg = subj
    _parked(cfg)
    _esc(cfg, frm="steward:Meta-Tools")
    _, rec = _answer(cfg, choose="1")
    assert "apply" not in rec and rec["carrier"] == "conductor"
    (mail,) = M.read_inbox(cfg, "steward:Meta-Tools")
    assert "carried out by: conductor\nThe conductor applies it; you do not need to." \
        in mail["text"]
    assert "applied ESC" not in mail["text"]
    assert mail["text"].endswith("check: nw escalations show ESC-0001")


# ---- a campaign's answer (SPEC-0821) -----------------------------------------------------

def _parked_answer(cfg, **answer):
    """A steward-asked campaign record, answered; the campaign stays parked."""
    _parked(cfg)
    _esc(cfg, frm=STEWARD)
    return _answer(cfg, **(answer or {"choose": "1"}))[1]


def _stored(cfg, esc_id="ESC-0001"):
    return json.loads((ESC.escalations_dir(cfg) / f"{esc_id}.json").read_text())


def _after(rec, seconds):
    return dt.datetime.fromisoformat(rec["answered_at"]) + dt.timedelta(seconds=seconds)


def test_the_conductor_carries_a_campaign_record_a_steward_asked(subj):
    cfg = subj
    _parked(cfg)
    opened = _esc(cfg, frm=STEWARD)
    assert ESC.carrier_of(opened) == "conductor" == _stored(cfg)["carrier"]
    assert ESC.carrier_of({**opened, "carrier": STEWARD}) == "conductor"
    assert ESC.actor(opened) == "the conductor"
    _, rec = _answer(cfg, choose="1")
    assert _stored(cfg)["carrier"] == "conductor"
    (ev,) = _events(cfg, "escalation_answered")
    assert ev["data"]["carrier"] == "conductor" and ev["data"]["askers"] == [STEWARD]


def test_an_older_campaign_record_gets_the_carrier_and_counts(subj):
    cfg = subj
    _parked(cfg)
    _esc(cfg, frm=STEWARD)
    ESC._mutate(cfg, "ESC-0001", lambda r: r.pop("carrier"))
    assert ESC.read(cfg, "ESC-0001")["carrier"] == "conductor"       # still open
    _answer(cfg, choose="1")
    path = ESC.escalations_dir(cfg) / "ESC-0001.json"
    path.write_text(json.dumps({k: v for k, v in _stored(cfg).items() if k != "carrier"}))
    old = ESC.read(cfg, "ESC-0001")
    assert "carrier" not in old and ESC.carrier_of(old) == "conductor"
    assert ESC.unapplied(cfg, old)


def _resume(cfg):
    st = _state(cfg)
    st.update(state="IMPLEMENTING", park=None)
    S.write_state(cfg, CID, st)


def _other_reason(cfg):
    st = _state(cfg)
    st["park"]["reason"] = "loop_exhausted"
    S.write_state(cfg, CID, st)


def _later_park(cfg):
    st = _state(cfg)
    st["park"]["since"] = "2999-01-01T00:00:00+00:00"
    S.write_state(cfg, CID, st)


def _hold(cfg, by):
    st = _state(cfg)
    st["park"]["park_request"] = {"reason": "human", "detail": "mine", "at": S.now_iso(),
                                  "by": by}
    S.write_state(cfg, CID, st)


def _garble(cfg):
    (S.campaign_dir(cfg, CID) / "state.json").write_text("{nope")


@pytest.mark.parametrize("move", [
    _resume, _other_reason, _later_park, lambda c: _hold(c, "human"),
    lambda c: _esc(c, question="and now?"), _garble,
], ids=["resumed", "other-reason", "parked-again", "human-hold", "newer-question",
        "unreadable"])
def test_a_campaign_answer_is_unapplied_only_while_parked_on_it(subj, calls, move):
    cfg = subj
    rec = _parked_answer(cfg)
    assert ESC.unapplied(cfg, rec)
    move(cfg)
    assert not ESC.unapplied(cfg, ESC.read(cfg, "ESC-0001"))
    assert ESC.apply_due(cfg, _after(rec, 3600)) == []
    with pytest.raises(ValueError, match="not waiting for this answer"):
        ESC.plan_applied(cfg, "ESC-0001", result="done", by="conductor", env={})


def test_an_agents_hold_does_not_hide_the_answer(subj):
    cfg = subj
    rec = _parked_answer(cfg)
    _hold(cfg, "conductor")
    assert ESC.unapplied(cfg, rec)


def test_apply_due_reminds_the_conductor_of_a_parked_answer(subj, calls):
    cfg = subj
    rec = _parked_answer(cfg)
    before = {a: len(M.read_inbox(cfg, a)) for a in ("human", STEWARD, "conductor")}
    events, notified = len(_events(cfg, "message")), len(calls)
    assert ESC.apply_due(cfg, _after(rec, 299)) == []
    due = _after(rec, 300)
    assert ESC.apply_due(cfg, due) == [{"id": "ESC-0001", "carrier": "conductor"}]
    assert ESC.apply_due(cfg, due) == []
    assert ESC.apply_due(cfg, due + dt.timedelta(seconds=299)) == []
    assert len(ESC.apply_due(cfg, due + dt.timedelta(seconds=300))) == 1
    mails = M.read_inbox(cfg, "conductor")[before["conductor"]:]
    assert len(mails) == 2
    assert (mails[0]["kind"], mails[0]["from"], mails[0]["campaign"]) == (
        "info", "conductor", CID)
    for part in ("ESC-0001", "chose 1 (yes)", "still parked human_decision",
                 "nw escalations show ESC-0001", "leaves it parked",
                 "nw escalations applied ESC-0001 --by conductor"):
        assert part in mails[0]["text"], part
    new = _events(cfg, "message")[events:]
    assert [e["campaign"] for e in new] == [CID, CID]
    assert _stored(cfg)["park_remind"]["raised"] == 2 and "apply" not in _stored(cfg)
    for a in ("human", STEWARD):
        assert len(M.read_inbox(cfg, a)) == before[a], a
    assert len(calls) == notified


def test_concurrent_followers_claim_a_parked_answer_once(subj, monkeypatch):
    cfg = subj
    rec = _parked_answer(cfg)
    due = _after(rec, 300)
    stale = ESC.list_all(cfg, "answered")           # both followers listed it before a claim
    monkeypatch.setattr(ESC, "list_all", lambda c, status=None: stale)
    assert len(ESC.apply_due(cfg, due)) == 1 and ESC.apply_due(cfg, due) == []


@pytest.mark.parametrize("settings,campaign,loose", [
    ({"park_apply_remind_s": 0}, 0, 1),
    ({"apply_remind_s": 0}, 1, 0),
    ({"park_apply_remind_s": "soon"}, 1, 1),
    ({"apply_remind_s": "soon", "park_apply_remind_s": 0}, 0, 1),
])
def test_each_reminder_setting_rules_only_its_own_records(subj, settings, campaign, loose):
    cfg = subj
    cfg["agentic"]["escalations"] = settings
    rec = _parked_answer(cfg)
    _loose(cfg, frm="conductor")
    _answer(cfg, "ESC-0002", choose="1")
    got = [r["id"] for r in ESC.apply_due(cfg, _after(rec, 7200))]
    assert got.count("ESC-0001") == campaign and got.count("ESC-0002") == loose


def test_a_park_setting_that_is_not_a_number_counts_as_300(subj):
    cfg = subj
    cfg["agentic"]["escalations"] = {"park_apply_remind_s": "soon"}
    rec = _parked_answer(cfg)
    assert ESC.apply_due(cfg, _after(rec, 299)) == []
    assert len(ESC.apply_due(cfg, _after(rec, 300))) == 1


def test_applied_ends_the_reminders_of_a_parked_answer(subj):
    cfg = subj
    rec = _parked_answer(cfg)
    ESC.apply_applied(cfg, ESC.plan_applied(cfg, "ESC-0001", result="stays", by="conductor",
                                            env={}))
    block = _stored(cfg)["apply"]
    assert (block["applied_by"], block["result"]) == ("conductor", "stays")
    assert block["applied_at"] and not ESC.unapplied(cfg, ESC.read(cfg, "ESC-0001"))
    assert ESC.apply_due(cfg, _after(rec, 7200)) == []
    with pytest.raises(ValueError, match="already applied"):
        ESC.plan_applied(cfg, "ESC-0001", result="again", by="conductor", env={})


def test_applied_is_rechecked_when_the_campaign_moved_after_the_plan(subj):
    cfg = subj
    _parked_answer(cfg)
    plan = ESC.plan_applied(cfg, "ESC-0001", result="stays", by="conductor", env={})
    _resume(cfg)
    before = _stored(cfg)
    with pytest.raises(ValueError, match="not waiting for this answer"):
        ESC.apply_applied(cfg, plan)
    assert _stored(cfg) == before


def test_a_reversal_of_a_campaign_answer_starts_over(subj):
    cfg = subj
    _parked(cfg)
    _esc(cfg, recommend=1, topic="judgment")
    later = ESC._until_s(ESC.read(cfg, "ESC-0001")["auto"]["due_at"], T0)
    plan = ESC.plan_answer(cfg, "ESC-0001", auto=True, by="conductor",
                           now=T0 + dt.timedelta(seconds=later + 1))
    rec = ESC.apply_answer(cfg, plan)
    assert len(ESC.apply_due(cfg, _after(rec, 300))) == 1
    ESC.apply_applied(cfg, ESC.plan_applied(cfg, "ESC-0001", result="stays", by="conductor",
                                            env={}))
    assert {"park_remind", "apply"} <= set(_stored(cfg))
    _, rec = _answer(cfg, choose="2")
    assert not {"park_remind", "apply"} & set(_stored(cfg))
    assert ESC.unapplied(cfg, rec)


def test_a_reversal_makes_the_record_unapplied_again(subj):
    cfg = subj
    _loose(cfg, frm="conductor", recommend=1, topic="judgment")
    later = ESC._until_s(ESC.read(cfg, "ESC-0001")["auto"]["due_at"], T0)
    when = T0 + dt.timedelta(seconds=later + 1)
    plan = ESC.plan_answer(cfg, "ESC-0001", auto=True, by="conductor", now=when)
    rec = ESC.apply_answer(cfg, plan)
    assert rec["answer"]["origin"] == {"via": "auto"} and ESC.unapplied(cfg, rec)
    ESC.apply_applied(cfg, ESC.plan_applied(cfg, "ESC-0001", result="done", env={}))
    assert not ESC.unapplied(cfg, ESC.read(cfg, "ESC-0001"))
    _, rec = _answer(cfg, choose="2")
    assert ESC.unapplied(cfg, rec) and rec["apply"]["result"] is None


def test_apply_due_raises_to_the_carrier_once_per_interval(subj, calls):
    cfg = subj
    _loose(cfg, frm="steward:Meta-Tools")
    _, rec = _answer(cfg, choose="1")
    at = dt.datetime.fromisoformat(rec["answered_at"])
    human, steward = len(M.read_inbox(cfg, "human")), len(M.read_inbox(cfg, "steward:Meta-Tools"))
    notified = len(calls)
    assert ESC.apply_due(cfg, at + dt.timedelta(seconds=1799)) == []
    due = at + dt.timedelta(seconds=1800)
    assert ESC.apply_due(cfg, due) == [{"id": "ESC-0001", "carrier": "steward:Meta-Tools"}]
    assert ESC.apply_due(cfg, due) == []
    assert len(ESC.apply_due(cfg, due + dt.timedelta(seconds=1800))) == 1
    mails = M.read_inbox(cfg, "steward:Meta-Tools")[steward:]
    assert len(mails) == 2 and mails[0]["kind"] == "info" and mails[0]["from"] == "conductor"
    for part in ("ESC-0001", "chose 1 (yes)", "nw escalations show ESC-0001",
                 "nw escalations applied ESC-0001 --by steward:Meta-Tools"):
        assert part in mails[0]["text"], part
    assert ESC.read(cfg, "ESC-0001")["apply"]["raised"] == 2
    assert len(M.read_inbox(cfg, "human")) == human and len(calls) == notified
    ESC.apply_applied(cfg, ESC.plan_applied(cfg, "ESC-0001", result="done", env={}))
    assert ESC.apply_due(cfg, due + dt.timedelta(days=1)) == []


def test_apply_due_mails_the_conductor_carrier(subj):
    cfg = subj
    _loose(cfg, frm="conductor")
    _answer(cfg, choose="1")
    assert ESC.apply_due(cfg, T0 + dt.timedelta(days=3000)) == [
        {"id": "ESC-0001", "carrier": "conductor"}]
    assert M.read_inbox(cfg, "conductor")[-1]["from"] == "conductor"


@pytest.mark.parametrize("case", ["old", "disabled"])
def test_apply_due_mails_nobody(subj, case):
    cfg = subj
    if case == "disabled":
        cfg["agentic"]["escalations"] = {"apply_remind_s": 0}
    _loose(cfg, frm="conductor")
    _answer(cfg, choose="1")
    if case == "old":
        ESC._mutate(cfg, "ESC-0001", lambda r: r.pop("apply"))
    assert ESC.apply_due(cfg, T0 + dt.timedelta(days=3000)) == []
    assert M.read_inbox(cfg, "conductor") == []


def test_apply_due_waits_for_the_next_interval_after_a_failed_mail(subj, monkeypatch):
    cfg = subj
    _loose(cfg, frm="conductor")
    _answer(cfg, choose="1")

    def boom(*a, **k):
        raise OSError("disk full")
    send = M.send
    monkeypatch.setattr(M, "send", boom)
    due = T0 + dt.timedelta(days=3000)
    assert ESC.apply_due(cfg, due) == []
    assert ESC.read(cfg, "ESC-0001")["apply"]["raised"] == 1
    monkeypatch.setattr(M, "send", send)
    assert ESC.apply_due(cfg, due + dt.timedelta(seconds=1799)) == []
    assert len(ESC.apply_due(cfg, due + dt.timedelta(seconds=1800))) == 1


def test_a_second_apply_of_the_same_record_is_refused_under_the_lock(subj):
    cfg = subj
    _loose(cfg, frm="conductor")
    _answer(cfg, choose="1")
    first, second = (ESC.plan_applied(cfg, "ESC-0001", result=r, env={}) for r in ("a", "b"))
    ESC.apply_applied(cfg, first)
    path = ESC.escalations_dir(cfg) / "ESC-0001.json"
    before = path.read_bytes()
    with pytest.raises(ValueError, match="already applied"):
        ESC.apply_applied(cfg, second)
    assert path.read_bytes() == before


def test_the_follower_raises_an_unapplied_answer(subj):
    cfg = subj
    _loose(cfg, frm="conductor")
    _, rec = _answer(cfg, choose="1")
    later = dt.datetime.fromisoformat(rec["answered_at"]) + dt.timedelta(seconds=1801)
    E.sync(cfg, now=later, ping=True)
    assert ESC.read(cfg, "ESC-0001")["apply"]["raised"] == 1
