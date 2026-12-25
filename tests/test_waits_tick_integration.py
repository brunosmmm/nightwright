"""SPEC-0664: the tick records why a campaign is not running."""
import datetime as dt

import pytest
from test_agentic_e2e import added, impl_done, make_cfg, make_repo, run_cli, script

from nightwright.agentic import events as E
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S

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
    twice(cfg, cid, ("other", "between_steps"))


@pytest.mark.parametrize("row", ["dependency", "full", "held", "temp"])
def test_queued_rows(opened, monkeypatch, row):
    cfg, cid, queued = opened
    S.write_state(cfg, cid, queued)
    expected = {"dependency": ("dependency", "SPEC-0002,SPEC-0009"),
                "full": ("campaign_slot", None), "held": ("parked", "human"),
                "temp": ("other", "temp_pressure")}[row]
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


def test_red_base_and_close_train(opened, monkeypatch):
    cfg, cid, _ = opened
    put(cfg, cid, "CLOSING")
    other = cid + "-b"
    S.campaign_dir(cfg, other).mkdir(parents=True)
    S.write_state(cfg, other, {**S.read_state(cfg, cid), "id": other})
    head, member = sorted((S.read_state(cfg, c) for c in (cid, other)), key=Q._train_key)
    head, member = head["id"], member["id"]
    monkeypatch.setattr(Q.CL, "close_hold",
                        lambda cfg_, st, pcfg: "red" if st["id"] == head else None)
    Q.tick(cfg)                  # single shot: the head's held close is applied in the tick
    Q.tick(cfg)
    assert waits(cfg, head) == [("merge_held", "red_base")]
    assert waits(cfg, member) == [("merge_held", "close_train")]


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
    assert {c[1] for c in before} & {"campaign_silent", "state_stuck"}
    monkeypatch.setattr(S, "now_iso", lambda: later.isoformat(timespec="seconds"))
    real(cfg, cid, "wait", {"cause": "other", "detail": "between_steps"})
    assert E.sync(cfg) == []
    assert E.watchdog_checks(cfg, later) == before
