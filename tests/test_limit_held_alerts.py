"""SPEC-0902: alerts a recorded usage limit explains wake nobody and are reported per backend."""
import datetime as dt
import io
import json

import pytest

from nightwright.agentic import events as E
from nightwright.agentic import quiet as QT
from nightwright.agentic import store
from nightwright.agentic import usage_limits as UL
from nightwright.agentic import waits as WT

pytestmark = pytest.mark.fast

BOUND = 3900                                  # gate_budget_s + grace


def at(hours=0, seconds=0):
    return T + dt.timedelta(hours=hours, seconds=seconds)


T = dt.datetime.now().astimezone().replace(microsecond=0)
HOLDING = at(-2.5)                            # inside the period [T-3h, T-2h)
AFTER = at(-2, 60)


@pytest.fixture
def cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {"lease_ttl_s": 120}, "specs_dir": str(tmp_path)}


def period(cfg, start=-3, end=-2, reset=None, backend="claude"):
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"id": f"p-{backend}{start}", "backend": backend, "kind": "weekly",
           "start": at(start).isoformat(), "until": at(end).isoformat(), "end": None,
           "reset_at": at(end if reset is None else reset).isoformat()}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def campaign(cfg, monkeypatch, cid="SPEC-0001-20261228-aaaa", state="IMPLEMENTING",
             wait="usage_limit", backend="claude"):
    """A campaign whose ledger is all older than the limit's end."""
    with monkeypatch.context() as m:
        m.setattr(store, "now_iso", lambda *a, **k: at(-3).isoformat())
        store.create_campaign(cfg, {"schema": "nw.campaign.v1", "id": cid, "state": state,
                                    "spec_id": "SPEC-0001", "project": "P"})
        if wait:
            store.append_event(cfg, cid, "wait", {"cause": wait, "detail": backend})
    return cid


def alert(type_="campaign_silent", cid="SPEC-0001-20261228-aaaa", eid=1, **data):
    clock = {"campaign_silent": "silent_s", "state_stuck": "stuck_s"}.get(type_)
    if clock:
        data = {"state": "IMPLEMENTING", clock: 900, **data}
    return {"id": eid, "ts": HOLDING.isoformat(), "type": type_, "campaign": cid, "data": data}


def late(reason="usage_limit", subject="claude", eid=1, cid="SPEC-0001-20261228-aaaa"):
    return alert("order_late", cid, eid, order="O-1", part="1", reason=reason, subject=subject,
                 cause=reason, idle_s=900)


def ctx(cfg, now=HOLDING, reader="conductor", digest=None, lease=None):
    return QT.Ctx(cfg, reader, now=now, lease=lease or {"held": False}, digest=digest)


def ping(*, stuck=(), late_backends=()):
    return {"blocked": [], "parked": [], "stuck": [{"campaign": c} for c in stuck],
            "waiting": [], "ready_not_admitted": [], "waiting_not_admitted": [],
            "runner": None, "counts": {},
            "late_orders": [{"event": 7, "age_s": 900, "reason": "usage_limit", "subject": b}
                            for b in late_backends]}


ALERTS = [alert(), alert("state_stuck"), late()]


@pytest.mark.parametrize("ev", ALERTS, ids=lambda e: e["type"])
def test_alerts_of_a_holding_limit_are_held(cfg, monkeypatch, ev):
    period(cfg)
    campaign(cfg, monkeypatch)
    assert QT.classify(cfg, ev, ctx(cfg)) == "hold"


@pytest.mark.parametrize("ev", ALERTS, ids=lambda e: e["type"])
def test_alerts_wake_after_the_period_and_for_another_reader(cfg, monkeypatch, ev):
    period(cfg)
    campaign(cfg, monkeypatch)
    assert QT.classify(cfg, ev, ctx(cfg, AFTER)) == "wake"
    assert QT.classify(cfg, ev, ctx(cfg, reader="steward:P")) == "wake"


def test_no_holding_limit_or_another_reason_wakes(cfg, monkeypatch):
    campaign(cfg, monkeypatch)                                  # no period recorded
    assert QT.classify(cfg, alert(), ctx(cfg)) == "wake"
    period(cfg, backend="cursor")                               # another backend's
    assert QT.classify(cfg, alert(), ctx(cfg)) == "wake"
    period(cfg)
    assert QT.classify(cfg, late("waiting_human", "x"), ctx(cfg)) == "wake"
    assert QT.classify(cfg, late("red_main", "claude"), ctx(cfg)) == "wake"
    other = campaign(cfg, monkeypatch, "SPEC-0001-20261228-bbbb", wait="gate_slot")
    assert QT.classify(cfg, alert(cid=other), ctx(cfg)) == "wake"


def test_an_unreadable_record_delivers_the_alert(cfg, monkeypatch):
    period(cfg)
    cid = campaign(cfg, monkeypatch)
    assert WT.limit_hold(cfg, cid, HOLDING) == ("claude", at(-2))

    def boom(*a, **k):
        raise OSError("no")
    monkeypatch.setattr(store, "read_ledger", boom)
    assert WT.limit_hold(cfg, cid, HOLDING) is None
    assert QT.classify(cfg, alert(), ctx(cfg)) == "wake"
    assert WT.limit_hold(cfg, None, HOLDING) is None


def test_until_is_the_reset_time(cfg, monkeypatch):
    period(cfg, reset=-1)
    cid = campaign(cfg, monkeypatch)
    assert WT.limit_hold(cfg, cid, HOLDING) == ("claude", at(-1))


def test_ping_leaves_held_items_out_and_keeps_the_event(cfg, monkeypatch):
    period(cfg)
    cid = campaign(cfg, monkeypatch)
    data = ping(stuck=[cid], late_backends=["claude"])
    ev = alert("conductor_ping", None, **data)
    before = json.dumps(ev)
    c = ctx(cfg)
    assert QT.classify(cfg, ev, c) == "hold"                    # no other item
    c.digest.add(ev, c)
    assert c.digest.pending["ping_items"] == [] and not c.digest.worth_printing
    assert json.dumps(ev) == before                             # the recorded ping is unchanged
    later = ctx(cfg, AFTER)
    assert QT.classify(cfg, ev, later) == "wake"
    assert [k for k, _ in QT._ping_fp(data, later)] == ["late_order", "stuck"]
    assert len(QT._ping_fp(data, ctx(cfg, reader="steward:P"))) == 2


def test_ping_with_another_item_still_wakes_without_the_held_ones(cfg, monkeypatch):
    period(cfg)
    cid = campaign(cfg, monkeypatch)
    ev = alert("conductor_ping", None, **ping(stuck=[cid, "other"], late_backends=["cursor"]))
    c = ctx(cfg)
    assert QT.classify(cfg, ev, c) == "wake"
    c.digest.note_ping_wake(ev, c)
    assert c.digest.last_ping_fp == [["late_order", "7:0"], ["stuck", "other"]]


def follow(cfg, now, **kw):
    out = io.StringIO()
    E.follow(cfg, "conductor", poll_s=0, out=out, code_root=None, now=lambda: now,
             stop=lambda: True, **{"quiet": True, **kw})
    return out.getvalue().splitlines()


def emit(cfg, ev):
    return E.append(cfg, ev["type"], campaign=ev["campaign"], data=ev["data"], by="watchdog")


def test_a_limit_only_digest_waits_for_the_next_one(cfg, monkeypatch):
    period(cfg, -3, 10, reset=11)
    a = campaign(cfg, monkeypatch, state="MERGED")         # no watchdog alerts of its own
    b = campaign(cfg, monkeypatch, "SPEC-0001-20261228-bbbb", state="MERGED")
    E.cursor_set(cfg, "conductor", 0)
    for ev in (alert(cid=a), alert("state_stuck", a), late(cid=b)):
        emit(cfg, ev)
    assert follow(cfg, at(2)) == []                             # due, holds only limit entries
    entries = QT.Digest.load(cfg, "conductor").pending["usage_limit"]
    assert entries == [{"backend": "claude", "until": at(11).isoformat(), "campaigns": [a, b],
                        "alerts": 3}]
    assert QT.Digest.load(cfg, "conductor").pending["held"] == {}

    E.append(cfg, "admitted", campaign=a, data={}, by="queue")
    line, = follow(cfg, at(3))
    data = json.loads(line)["data"]
    assert data["usage_limit"] == entries and data["held"] == {"admitted": 1}
    assert data["reconciled"] == []
    hhmm = at(11).astimezone().strftime("%H:%M")
    assert f"claude limit until {hhmm}: 3 alerts held for 2 campaigns" in E.summary_line(
        json.loads(line))
    assert QT.Digest.load(cfg, "conductor").pending["usage_limit"] == []


def test_a_newer_reset_replaces_the_older_one(cfg, monkeypatch):
    period(cfg)
    campaign(cfg, monkeypatch)
    digest = ctx(cfg).digest
    digest.add(alert(eid=1), ctx(cfg, digest=digest))
    period(cfg, reset=5)
    digest.add(alert(eid=2), ctx(cfg, digest=digest))
    row, = digest.pending["usage_limit"]
    assert row["until"] == at(5).isoformat() and row["alerts"] == 2
    assert len(row["campaigns"]) == 1


def test_a_wrong_typed_limit_list_ignores_the_file():
    assert not QT._well_typed({"usage_limit": [{"backend": 1}]})
    assert QT._well_typed({})                                   # a file without it


def watched(cfg, monkeypatch, state="IMPLEMENTING", replay=None):
    period(cfg)
    cid = campaign(cfg, monkeypatch, state=state)
    c = ctx(cfg)
    ev = alert(state=state)
    c.digest.track_watch(cfg, ev, replay, QT.limit_alert(ev, c))
    return cid, c.digest


def poll(cfg, digest, now, lease=None):
    return digest.watch_wakes(ctx(cfg, now, digest=digest, lease=lease))


def test_an_idle_campaign_wakes_past_the_bound_after_the_limit(cfg, monkeypatch):
    _cid, digest = watched(cfg, monkeypatch)
    assert poll(cfg, digest, at(-2, -1)) == []                  # still holding
    assert poll(cfg, digest, AFTER) == []                       # the bound counts from here
    assert poll(cfg, digest, AFTER + dt.timedelta(seconds=BOUND)) == []
    woken, = poll(cfg, digest, AFTER + dt.timedelta(seconds=BOUND + 1))
    assert woken["type"] == "campaign_silent" and woken["data"]["silent_s"] > BOUND
    assert digest.watches == []


@pytest.mark.parametrize("change", ["note", "state"])
def test_a_campaign_that_moved_is_dropped(cfg, monkeypatch, change):
    cid, digest = watched(cfg, monkeypatch)
    poll(cfg, digest, AFTER)
    if change == "note":
        store.append_event(cfg, cid, "note", {"text": "back", "author": "x"})
    else:
        state = store.read_state(cfg, cid)
        store.write_state(cfg, cid, {**state, "state": "GATING"})
    assert poll(cfg, digest, AFTER + dt.timedelta(seconds=BOUND + 1)) == []
    assert digest.watches == []


def test_a_later_wait_record_does_not_count_as_activity(cfg, monkeypatch):
    cid, digest = watched(cfg, monkeypatch)
    poll(cfg, digest, AFTER)
    store.append_event(cfg, cid, "wait", {"cause": "gate_slot", "detail": "x"})
    assert len(poll(cfg, digest, AFTER + dt.timedelta(seconds=BOUND + 1))) == 1


def test_a_new_limit_starts_the_bound_again(cfg, monkeypatch):
    _cid, digest = watched(cfg, monkeypatch)
    poll(cfg, digest, AFTER)
    period(cfg, -2 + 0.1, -1)                                   # holds again from T-1h54
    assert poll(cfg, digest, at(-1.5)) == []
    assert "since" not in digest.watches[0]
    assert poll(cfg, digest, at(-1, 1)) == []
    assert len(poll(cfg, digest, at(-1, BOUND + 2))) == 1


def test_red_hold_comes_first_and_keeps_the_mark(cfg, monkeypatch):
    cid, digest = watched(cfg, monkeypatch, state="CLOSING")
    monkeypatch.setattr(QT.Ctx, "red_held", property(lambda self: {cid}))
    assert poll(cfg, digest, at(5)) == []
    assert digest.watches[0]["limit_held"] and digest.watches[0]["red_held"]
    monkeypatch.setattr(QT.Ctx, "red_held", property(lambda self: set()))
    assert poll(cfg, digest, at(6)) == []                       # the hold just ended
    assert poll(cfg, digest, at(6, 1)) == []
    assert digest.watches[0]["limit_held"]


def test_a_replay_keeps_a_limit_held_event_of_any_age(cfg, monkeypatch):
    _cid, digest = watched(cfg, monkeypatch, replay=at(50))
    assert len(digest.watches) == 1
    digest.watches = []
    digest.track_watch(cfg, alert(), at(50))                    # unmarked: history
    assert digest.watches == []


def test_the_follower_holds_a_silent_alert_and_wakes_after_the_limit(cfg, monkeypatch):
    period(cfg)
    cid = campaign(cfg, monkeypatch)
    E.cursor_set(cfg, "conductor", 0)
    emit(cfg, alert(cid=cid))

    def silent(now):
        return [x for x in follow(cfg, now) if json.loads(x)["type"] == "campaign_silent"]
    assert silent(HOLDING) == []
    mark, = [w for w in QT.Digest.load(cfg, "conductor").watches
             if w["type"] == "campaign_silent"]              # the watchdog raises others too
    assert mark["limit_held"] and mark["backend"] == "claude"
    assert silent(AFTER) == []
    assert len(silent(AFTER + dt.timedelta(seconds=BOUND + 1))) == 1


def test_unreadable_decisions_leave_reconciled_empty(cfg, monkeypatch):
    digest = QT.Digest.load(cfg, "conductor")
    digest.add({"id": 1, "type": "merged", "campaign": "c", "data": {}})

    def boom(*a, **k):
        raise OSError("no")
    monkeypatch.setattr(QT.decisions, "read", boom)
    assert json.loads(digest.line(cfg=cfg))["data"]["reconciled"] == []


def ledger_at(cfg, monkeypatch, cid, when, type_="note", payload=None):
    with monkeypatch.context() as m:
        m.setattr(store, "now_iso", lambda *a, **k: when.isoformat())
        store.append_event(cfg, cid, type_, payload or {"text": "x", "author": "x"})


def test_an_older_limit_does_not_date_the_hold_that_a_new_cause_ended(cfg, monkeypatch):
    period(cfg, -8, -6)                                        # an earlier claude limit
    cid, digest = watched(cfg, monkeypatch)
    ledger_at(cfg, monkeypatch, cid, at(-5))                    # work before the alert
    store.append_event(cfg, cid, "wait", {"cause": "gate_slot", "detail": "x"})
    assert poll(cfg, digest, HOLDING) == []                     # the current limit still holds
    assert len(poll(cfg, digest, HOLDING + dt.timedelta(seconds=BOUND + 1))) == 1


def test_a_forecast_record_does_not_count_as_activity(cfg, monkeypatch):
    cid, digest = watched(cfg, monkeypatch)
    poll(cfg, digest, AFTER)
    store.append_event(cfg, cid, "forecast", {"moment": "x", "low": None, "high": None,
                                             "no_time": None, "reasons": [], "facts": {}})
    assert len(poll(cfg, digest, AFTER + dt.timedelta(seconds=BOUND + 1))) == 1


def test_activity_between_the_limits_end_and_the_first_poll_drops_the_watch(cfg, monkeypatch):
    cid, digest = watched(cfg, monkeypatch)
    ledger_at(cfg, monkeypatch, cid, at(-2, 10))                # ended at -2, first poll at +60s
    poll(cfg, digest, AFTER)
    assert poll(cfg, digest, AFTER + dt.timedelta(seconds=BOUND + 1)) == []
    assert digest.watches == []


def test_each_backend_has_its_own_digest_entry(cfg, monkeypatch):
    period(cfg, reset=1)
    period(cfg, reset=2, backend="cursor")
    a = campaign(cfg, monkeypatch)
    b = campaign(cfg, monkeypatch, "SPEC-0001-20261228-bbbb", backend="cursor")
    digest = ctx(cfg).digest
    for eid, ev in enumerate((alert(cid=a), alert(cid=b), alert("state_stuck", b)), 1):
        digest.add({**ev, "id": eid}, ctx(cfg, digest=digest))
    assert digest.pending["usage_limit"] == [
        {"backend": "claude", "until": at(1).isoformat(), "campaigns": [a], "alerts": 1},
        {"backend": "cursor", "until": at(2).isoformat(), "campaigns": [b], "alerts": 2}]
    text = E.summary_line(json.loads(digest.line()))
    for backend, hours, words in (("claude", 1, "1 alert held for 1 campaign"),
                                  ("cursor", 2, "2 alerts held for 1 campaign")):
        hhmm = at(hours).astimezone().strftime("%H:%M")
        assert f"{backend} limit until {hhmm}: {words}" in text


def test_the_follower_with_the_quiet_stream_off_prints_the_alerts(cfg, monkeypatch):
    period(cfg)
    cid = campaign(cfg, monkeypatch)
    E.cursor_set(cfg, "conductor", 0)
    ids = [emit(cfg, ev)["id"] for ev in (alert(cid=cid), late(cid=cid))]
    printed = [json.loads(x)["id"] for x in follow(cfg, HOLDING, quiet=False)]
    assert set(ids) <= set(printed)
