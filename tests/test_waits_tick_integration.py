"""SPEC-0664: the tick records why a campaign is not running."""
import datetime as dt
import json
import threading

import pytest
from test_agentic_e2e import added, impl_done, make_cfg, make_repo, run_cli, script

from nightwright.agentic import events as E
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic import tmp_space as TS
from nightwright.agentic import usage_limits as UL
from nightwright.agentic import waits as WT

pytestmark = pytest.mark.integration


@pytest.fixture
def opened(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()] * 6))
    cid = added(cfg, monkeypatch)
    queued = S.read_state(cfg, cid)
    run_cli(cfg, monkeypatch, ["queue", "tick"])
    assert S.read_state(cfg, cid)["state"] == "IMPLEMENTING"
    return cfg, cid, queued


def put(cfg, cid, to, **kw):
    S.write_state(cfg, cid, {**S.read_state(cfg, cid), "state": to, **kw})


def waits(cfg, cid):
    return [(e["cause"], e["detail"]) for e in S.read_ledger(cfg, cid, types=["wait"])]


def tick(cfg, pool=None, **kw):
    pool = pool or Q.StepPool()
    Q.tick(cfg, pool=pool, **kw)
    assert not pool.ids()


def twice(cfg, cid, expected, **kw):
    pool = Q.StepPool()
    tick(cfg, pool, **kw)
    tick(cfg, pool, **kw)
    assert waits(cfg, cid)[-1] == expected
    assert waits(cfg, cid).count(expected) == 1


def test_drain_restart_and_a_cause_that_clears(opened, monkeypatch):
    cfg, cid, _ = opened
    put(cfg, cid, "SPEC_WRITING")
    held = ("runner_restart", "draining")
    twice(cfg, cid, held, draining=True)
    new = Q.StepPool()
    new.runner_since = (dt.datetime.now().astimezone() + dt.timedelta(minutes=1)).isoformat()
    tick(cfg, new, draining=True)
    assert waits(cfg, cid) == [held, held]
    monkeypatch.setattr(Q, "plan_step", lambda *a, **k: Q.Step("none"))
    twice(cfg, cid, ("between_steps", None))


@pytest.mark.parametrize("row", ["dependency", "full", "held", "temp"])
def test_queued_rows(opened, monkeypatch, row):
    cfg, cid, queued = opened
    S.write_state(cfg, cid, queued)
    expected = {"dependency": ("dependency", "SPEC-0002,SPEC-0009"),
                "full": ("campaign_slot", None), "held": ("parked", "human"),
                "temp": ("temp_space", None)}[row]
    if row == "dependency":
        monkeypatch.setattr(Q, "backlog_readiness",
                            lambda *a: (False, ["SPEC-0009", "SPEC-0002"]))
    elif row == "full":
        monkeypatch.setattr(Q, "slots_for", lambda *a: 0)
    elif row == "held":
        put(cfg, cid, "QUEUED", park_requested={"reason": "human", "by": "human", "detail": "x"})
    else:
        monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg_: True)
    twice(cfg, cid, expected)


@pytest.mark.parametrize("row", ["rate_limited", "persona_cap", "backend_unavailable"])
def test_dispatch_holds(opened, monkeypatch, row):
    cfg, cid, _ = opened
    if row == "rate_limited":
        until = dt.datetime.now().timestamp() + 600
        monkeypatch.setattr(PG, "backoff_until", lambda *a, **k: until)
    elif row == "persona_cap":
        monkeypatch.setattr(PG, "max_personas", lambda cfg_: 1)
        monkeypatch.setattr(PG.Gate, "live", lambda self: 5)
    else:
        monkeypatch.setattr(PG.Gate, "backend_fault", lambda self, *a, **k: "no backend")
    twice(cfg, cid, ("other", row))


def test_table_order_wins_when_rows_match_together(opened, monkeypatch):
    cfg, cid, queued = opened
    S.write_state(cfg, cid, queued)
    put(cfg, cid, "QUEUED", park_requested={"reason": "human", "by": "human", "detail": "x"})
    monkeypatch.setattr(Q, "backlog_readiness", lambda *a: (False, ["SPEC-0002"]))
    twice(cfg, cid, ("dependency", "SPEC-0002"))
    assert waits(cfg, cid) == [("dependency", "SPEC-0002")]
    for first, second in zip(Q._WAIT_ORDER, Q._WAIT_ORDER[1:]):
        for order in ((first, second), (second, first)):
            found = {}
            for row in order:
                Q._match_wait(found, {"id": "c", "state": "s"}, *row)
            assert min(found["c"], key=lambda m: Q._wait_rank(m[1], m[2]))[1:] == first


@pytest.mark.parametrize("why", ["in_flight", "stopping"])
def test_no_between_steps_while_busy_or_stopping(opened, monkeypatch, why):
    cfg, cid, _ = opened
    WT.record(cfg, cid, "other", "rate_limited")
    monkeypatch.setattr(Q, "plan_step", lambda *a, **k: Q.Step("none"))
    pool, stop = Q.StepPool(), threading.Event()
    if why == "in_flight":
        monkeypatch.setattr(pool, "ids", lambda: {cid})
    else:
        stop.set()
    Q.tick(cfg, pool=pool, stop=stop)
    assert waits(cfg, cid) == [("other", "rate_limited")]
    tick(cfg)                                            # idle again: replaced
    assert waits(cfg, cid)[-1] == ("between_steps", None)


def test_a_new_runner_process_records_again(opened, monkeypatch):
    cfg, cid, queued = opened
    S.write_state(cfg, cid, queued)
    monkeypatch.setattr(Q, "backlog_readiness", lambda *a: (False, ["SPEC-0002"]))
    Q.run(cfg, once=True)
    later = (dt.datetime.now().astimezone() + dt.timedelta(minutes=1)).isoformat(
        timespec="seconds")
    monkeypatch.setattr(S, "now_iso", lambda: later)
    Q.run(cfg, once=True)
    assert waits(cfg, cid) == [("dependency", "SPEC-0002")] * 2


def test_exclusive_regate_on_the_close_path(opened, monkeypatch):
    cfg, cid, _ = opened
    put(cfg, cid, "CLOSING")
    monkeypatch.setattr(Q, "_exclusive_held", lambda *a: ["other"])
    monkeypatch.setattr(Q, "_close_regates", lambda *a: True)
    twice(cfg, cid, ("gate_slot", "exclusive"))


@pytest.mark.parametrize("member_held", [False, True])
def test_red_base_and_close_train(opened, monkeypatch, member_held):
    cfg, cid, _ = opened
    put(cfg, cid, "CLOSING")
    other = cid + "-b"
    S.campaign_dir(cfg, other).mkdir(parents=True)
    S.write_state(cfg, other, {**S.read_state(cfg, cid), "id": other})
    head, member = sorted((S.read_state(cfg, c) for c in (cid, other)), key=Q._train_key)
    head, member = head["id"], member["id"]
    monkeypatch.setattr(Q.CL, "close_hold",
                        lambda cfg_, st, pcfg, **kw: "red" if member_held or st["id"] == head
                        else None)
    Q.tick(cfg)                  # single shot: the head's held close is applied in the tick
    Q.tick(cfg)
    assert waits(cfg, head) == [("merge_held", "red_base")]
    assert waits(cfg, member) == [("merge_held", "red_base" if member_held else "close_train")]


def test_exclusive_regate(opened, monkeypatch):
    cfg, cid, _ = opened
    put(cfg, cid, "GATING")
    monkeypatch.setattr(Q, "_gate_starts", lambda *a: set())
    twice(cfg, cid, ("gate_slot", "exclusive"))


def test_failing_write_and_no_activity(opened, monkeypatch):
    cfg, cid, _ = opened
    put(cfg, cid, "SPEC_WRITING")
    real = S.append_event

    def failing(cfg_, c, type_, *a, **k):
        if type_ == "wait":
            raise OSError("disk full")
        return real(cfg_, c, type_, *a, **k)

    monkeypatch.setattr(S, "append_event", failing)
    tick(cfg, draining=True)
    assert waits(cfg, cid) == []
    assert any(r["kind"] == "wait_record_failed" for r in Q.read_journal(cfg))
    monkeypatch.setattr(S, "append_event", real)

    later = dt.datetime.now().astimezone() + dt.timedelta(days=2)
    E.sync(cfg)
    before = E.watchdog_checks(cfg, later)
    assert {"campaign_silent", "state_stuck"} <= {c[1] for c in before}
    monkeypatch.setattr(S, "now_iso", lambda: later.isoformat(timespec="seconds"))
    real(cfg, cid, "wait", {"cause": "other", "detail": "between_steps"})
    assert E.sync(cfg) == []
    assert E.watchdog_checks(cfg, later) == before


# ---- usage limits (SPEC-0872) ----------------------------------------------------------------

def stamp(**delta):
    return (dt.datetime.now().astimezone() + dt.timedelta(**delta)).isoformat(timespec="seconds")


def backend_of(cfg, cid):
    got, = WT.next_backends(cfg, {**S.read_state(cfg, cid), "state": "IMPLEMENTING"})
    return got


def limit(cfg, backend, **ended):
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "p", "backend": backend, "kind": "weekly",
                                "start": stamp(hours=-1), "until": stamp(hours=1), "end": None,
                                **ended}) + "\n")


def hold_file(path, **kw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"until": stamp(hours=1), **kw}))


def derived(cfg, cid):
    """The current wait as read without the tick's `wait` events."""
    ledger = [e for e in S.read_ledger(cfg, cid) if e["type"] != "wait"]
    state = S.read_state(cfg, cid)
    runs = WT._read(cfg, cid, dt.datetime.now().astimezone())[2]
    last = WT.segments(state, ledger, runs, WT.load_evidence(cfg, [state]),
                       dt.datetime.now().astimezone() + dt.timedelta(minutes=1))[-1]
    return last["cause"], last["detail"]


def test_a_usage_pause_hold_is_the_limit_whatever_the_backend(opened):
    cfg, cid, _ = opened
    limit(cfg, "another")
    hold_file(PG.usage_path(cfg))
    twice(cfg, cid, ("usage_limit", "another"))


def test_a_usage_pause_with_no_period_stays_rate_limited(opened):
    cfg, cid, _ = opened
    hold_file(PG.usage_path(cfg))
    twice(cfg, cid, ("other", "rate_limited"))


def test_a_short_backoff_is_the_limit_only_inside_a_period_of_its_backend(opened):
    cfg, cid, _ = opened
    hold_file(PG.rate_limit_path(cfg), backoff_s=60)
    limit(cfg, "another")
    twice(cfg, cid, ("other", "rate_limited"))
    limit(cfg, backend_of(cfg, cid))
    twice(cfg, cid, ("usage_limit", backend_of(cfg, cid)))


def test_an_idle_limited_item_records_the_limit_and_the_reading_agrees(opened, monkeypatch):
    cfg, cid, _ = opened
    monkeypatch.setattr(Q, "plan_step", lambda *a, **k: Q.Step("none"))
    backend = backend_of(cfg, cid)
    limit(cfg, backend)
    twice(cfg, cid, ("usage_limit", backend))        # no row of the table matched
    assert derived(cfg, cid) == ("usage_limit", backend)
    limit(cfg, backend, end=stamp(minutes=-1))       # over: between steps again
    twice(cfg, cid, ("between_steps", None))
    assert derived(cfg, cid) == ("between_steps", None)


def test_a_slot_held_by_paused_items_is_the_limit(opened, monkeypatch):
    cfg, cid, queued = opened
    other = cid + "-b"
    S.campaign_dir(cfg, other).mkdir(parents=True)
    S.write_state(cfg, other, {**queued, "id": other})
    monkeypatch.setattr(Q, "backlog_readiness", lambda *a: (True, []))
    monkeypatch.setattr(Q, "slots_for", lambda *a, **k: 1)
    backend = backend_of(cfg, cid)
    hold_file(PG.usage_path(cfg))
    tick(cfg)
    assert waits(cfg, other) == [("campaign_slot", None)]
    limit(cfg, backend)
    tick(cfg)
    assert waits(cfg, other)[-1] == ("usage_limit", backend)
    assert derived(cfg, other) == ("usage_limit", backend)


def test_kept_rows_beat_the_limit(opened):
    cfg, cid, _ = opened
    put(cfg, cid, "SPEC_WRITING")
    limit(cfg, next(iter(WT.next_backends(cfg, S.read_state(cfg, cid)))))
    twice(cfg, cid, ("runner_restart", "draining"), draining=True)


def test_a_kept_row_beats_a_usage_pause_hold_on_the_same_item(opened, monkeypatch):
    """A drain defers a step before the dispatch gate, so no real tick holds an item both ways:
    the pause hold is put on the gate here, beside the drain's row."""
    cfg, cid, _ = opened
    put(cfg, cid, "SPEC_WRITING")
    limit(cfg, "another")
    real = PG.Gate.__init__

    def held(self, *a, **k):
        real(self, *a, **k)
        self.holds[cid] = {"held_by": "usage_pause"}

    monkeypatch.setattr(PG.Gate, "__init__", held)
    twice(cfg, cid, ("runner_restart", "draining"), draining=True)
    assert ("usage_limit", "another") not in waits(cfg, cid)
    monkeypatch.setattr(Q, "plan_step", lambda *a, **k: Q.Step("none"))
    twice(cfg, cid, ("usage_limit", "another"))      # the hold alone: the drain has no step left


LOW = {"path": "/tmp", "free_mb": 502, "free_inodes": 9, "free_inodes_pct": 90.0,
       "thresholds": {"tmp_min_free_mb": 512, "tmp_min_free_inodes_pct": 10}}


def test_a_limit_keeps_the_temp_space_wait_and_listings_name_it(opened, monkeypatch):
    """SPEC-0887: a usage limit in force does not turn it into `usage_limit`."""
    cfg, cid, queued = opened
    S.write_state(cfg, cid, queued)
    monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg: LOW)
    limit(cfg, "claude")
    twice(cfg, cid, ("temp_space", None))
    out = run_cli(cfg, monkeypatch, ["queue", "list"]).output
    assert "⧗ low temporary space" in out
    monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg: None)
    assert "low temporary space" not in run_cli(cfg, monkeypatch, ["queue", "list"]).output


def test_a_cleanup_that_ends_the_pressure_admits_in_the_same_tick(opened, monkeypatch):
    cfg, cid, queued = opened
    S.write_state(cfg, cid, queued)
    calls = []
    monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg: LOW)
    monkeypatch.setattr(Q.disk_clean, "low_space", lambda cfg: None)
    tick(cfg)
    note = TS.read_note(cfg)
    assert S.read_state(cfg, cid)["state"] == "QUEUED"
    assert (note["path"], note["free_mb"], note["removed"]) == ("/tmp", 502, None)
    monkeypatch.setattr(Q.disk_clean, "low_space",
                        lambda cfg: calls.append(1) or {"count": 1, "mb": 3})
    monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg: None if calls else LOW)
    tick(cfg)
    assert calls and S.read_state(cfg, cid)["state"] == "IMPLEMENTING"
    assert TS.read_note(cfg) is None                    # deleted: no pressure any more


def test_the_pause_note_is_rewritten_and_measured_no_more_often_than_said(tmp_path,
                                                                          monkeypatch):
    cfg, seen = {"data_dir": str(tmp_path)}, []
    monkeypatch.setattr(TS, "largest",
                        lambda cfg, path: seen.append(path) or {"largest": [{"mb": 1}]})
    t0 = dt.datetime.now().astimezone()

    def write(s, free=502, removed=None):
        TS.write_note(cfg, {**LOW, "free_mb": free}, removed, now=t0 + dt.timedelta(seconds=s))
        return TS.read_note(cfg)

    assert write(0)["largest"] == [{"mb": 1}] and len(seen) == 1
    assert write(30, free=400)["free_mb"] == 502
    assert write(61, free=400)["free_mb"] == 400 and len(seen) == 1
    got = write(70, removed={"count": 2, "mb": 5})
    assert (got["removed"]["count"], got["removed"]["mb"]) == (2, 5)
    assert write(302)["removed"]["count"] == 2 and len(seen) == 2
    monkeypatch.setattr(TS, "_atomic_write", lambda *a: (_ for _ in ()).throw(OSError("full")))
    write(600)                                          # a failure never fails the tick


@pytest.mark.parametrize("pressure,kept", [(LOW, True), (None, False)])
def test_a_draining_tick_keeps_the_note_only_under_pressure(opened, monkeypatch, pressure,
                                                            kept):
    cfg, _, _ = opened
    TS.write_note(cfg, LOW)
    monkeypatch.setattr(Q, "events_temp_pressure", lambda cfg: pressure)
    tick(cfg, draining=True)
    assert (TS.read_note(cfg) is not None) is kept
