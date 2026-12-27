"""SPEC-0740: the runner loop records forecasts over a simulated queue."""
import datetime as dt
import threading

import pytest
import waits
from test_agentic_e2e import added, impl_done, make_cfg, make_repo, run_cli, script
from test_forecast import history

from nightwright.agentic import forecast_log as FL
from nightwright.agentic import lease as L
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S

pytestmark = pytest.mark.integration


@pytest.fixture
def queue(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()]))
    cid = added(cfg, monkeypatch)
    monkeypatch.setattr(Q, "plan_step", lambda *a, **k: Q.Step("none"))   # the test moves it
    return cfg, cid


@pytest.fixture
def leased(queue):
    """The lease a runner holds: without it every forecast is `runner_not_running`."""
    lease = L.acquire(queue[0])
    yield
    lease.release()


def runner_pool():
    pool = Q.StepPool()
    pool.runner_since = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    return pool


def tick(cfg, pool):
    Q.tick(cfg, pool=pool, admit=False)


def cycle(cfg, pool):
    """One computation, started by one tick and written by the next."""
    if pool.forecast:
        pool.forecast._started = None               # due now
    tick(cfg, pool)
    waits.join(pool.forecast.thread)
    tick(cfg, pool)


def move(cfg, cid, *path):
    for to in path:
        frm = S.read_state(cfg, cid)["state"]
        S.append_event(cfg, cid, "transition", {"from": frm, "to": to, "reason": "x"})
        S.write_state(cfg, cid, {**S.read_state(cfg, cid), "state": to})


def records(cfg, cid):
    return S.read_ledger(cfg, cid, types=("forecast",))


def test_queued_start_sent_back_and_parked(queue, leased):
    cfg, cid = queue
    history(cfg, project=S.read_state(cfg, cid).get("project") or S.INTERNAL_PROJECT)
    pool = runner_pool()
    cycle(cfg, pool)
    cycle(cfg, pool)
    assert [e["moment"] for e in records(cfg, cid)] == ["queued"]
    move(cfg, cid, "OPENING", "IMPLEMENTING", "GATING", "REVIEWING", "CLOSING")
    cycle(cfg, pool)
    cycle(cfg, runner_pool())                       # a restarted runner writes no second one
    assert [e["moment"] for e in records(cfg, cid)] == ["queued", "start"]
    move(cfg, cid, "IMPLEMENTING")
    cycle(cfg, pool)
    sent = records(cfg, cid)[-1]
    assert sent["moment"] == "change" and "sent_back" in [r["code"] for r in sent["reasons"]]
    move(cfg, cid, "PARKED")
    cycle(cfg, pool)
    assert [r["code"] for r in records(cfg, cid)[-1]["reasons"]] == ["estimate_lost"]
    assert cid in FL.latest(cfg)["campaigns"]


def test_a_slow_computation_holds_no_tick(queue, leased):
    cfg, cid = queue
    gate, calls = threading.Event(), []

    def held(c):
        calls.append(1)
        gate.wait(waits.WAIT_S)
        raise RuntimeError("boom")

    pool = runner_pool()
    pool.forecast = FL.Recorder(compute=held)
    tick(cfg, pool)
    move(cfg, cid, "OPENING")
    pool.forecast._started -= FL.INTERVAL_S         # due again, but one is in flight
    tick(cfg, pool)
    tick(cfg, pool)
    assert pool.forecast.thread.is_alive() and not pool.ids() and calls == [1]
    gate.set()
    waits.join(pool.forecast.thread)
    tick(cfg, pool)
    journal = (S.agentic_dir(cfg) / "runner.jsonl").read_text()
    assert "forecast_record_failed" in journal and "RuntimeError: boom" in journal
    assert records(cfg, cid) == []


def test_a_one_shot_tick_records_nothing(queue, monkeypatch):
    cfg, cid = queue
    pool = Q.StepPool()
    tick(cfg, pool)
    assert run_cli(cfg, monkeypatch, ["queue", "tick"]).exit_code == 0
    assert pool.forecast is None and records(cfg, cid) == []
    assert not FL.latest_path(cfg).exists()
