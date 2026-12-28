"""SPEC-0812: gates wait for a worker that is draining for an update, and local gate runs are
capped. Offline: the registry is written into a temporary data dir, and the remote run and the
local gate run are stubbed."""
import datetime as dt
import io
import json
import threading
from contextlib import ExitStack

import pytest

from nightwright.agentic import cadence as CAD
from nightwright.agentic import cli_queue as CQ
from nightwright.agentic import events as E
from nightwright.agentic import gate_jobs as GJ
from nightwright.agentic import gate_slots as GS
from nightwright.agentic import gates as G
from nightwright.agentic import journey as JY
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import sentinel as SN
from nightwright.agentic import store as S
from nightwright.agentic import workers as WK
from nightwright.tui import agentic_model as AM

from test_agentic_cadence_run import NOW, PROJECT, cw  # noqa: F401
from test_agentic_close import world  # noqa: F401
from test_agentic_sentinel import sw  # noqa: F401
from waits import join, until

pytestmark = pytest.mark.fast


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # a gate worker runs this inside a real Slurm job, whose allocation would win
    for name in ("SLURM_JOB_ID", "SLURM_CPUS_ON_NODE", "SLURM_CPUS_PER_TASK", "SLURM_MEM_PER_NODE",
                 "NW_GATE_CPUS", "PYTEST_XDIST_AUTO_NUM_WORKERS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(GS, "POLL_S", 0.02)


@pytest.fixture
def cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "agentic": {"gates": {"slots": 1}}}


def _ago(minutes=0.0) -> str:
    return (dt.datetime.now().astimezone() - dt.timedelta(minutes=minutes)).isoformat(
        timespec="seconds")


def _w(name="box", **kw):
    return {"name": name, "ssh": f"me@{name}", "slots": 1, "kinds": ["gate"], "nw": "nw",
            "enabled": True, "info": {"features": ["async"]}, **kw}


def _held(name="box", minutes=0.0, since=None, **kw):
    """A worker draining for an update since `minutes` ago."""
    return _w(name, draining=True,
              update_pending={"reason": "update", "since": since or _ago(minutes)}, **kw)


def _seed(cfg, *records):
    p = WK.path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"schema": WK.SCHEMA, "workers": list(records)}))


def _end_update(cfg, name="box"):
    rec = next(r for r in WK.load(cfg) if r["name"] == name)
    assert WK.end_update(cfg, name, rec["update_pending"]["since"], "updated")


def _local(cfg):
    return (WK.LOCAL, cfg["agentic"]["gates"]["slots"])


# ---- which workers are waited for --------------------------------------------------------------

def test_update_held_worker_is_waited_for_until_the_limit(cfg):
    since = _ago(10)
    _seed(cfg, _held(since=since, slots=2))
    hold = WK.update_hold(cfg)
    assert hold["workers"] == ["box"]
    assert dt.datetime.fromisoformat(hold["until"]) == \
        dt.datetime.fromisoformat(since) + dt.timedelta(minutes=60)
    assert WK.campaign_gate_pools(cfg) == [("box", 2)]
    assert WK.gate_pools(cfg) == [_local(cfg)]              # standalone jobs gain nothing


@pytest.mark.parametrize("record", [
    _held(minutes=61),                                      # past the limit
    _held(since="yesterday"),                               # unreadable
    _held(since=5),
    _held(cooldown_until="2999-01-01T00:00:00+00:00"),
    _held(enabled=False),
    _held(kinds=["persona"]),
    _w(draining=True),                                      # a plain drain
    _w(enabled=False),
    _w(cooldown_until="2999-01-01T00:00:00+00:00"),
], ids=["expired", "bad-since", "number-since", "cooldown", "disabled", "no-gate-kind",
        "plain-drain", "off", "cooled"])
def test_no_wait(cfg, record):
    _seed(cfg, record)
    assert WK.update_hold(cfg) is None
    assert WK.campaign_gate_pools(cfg) == WK.gate_pools(cfg) == [_local(cfg)]


def test_another_placeable_worker_takes_the_gates(cfg):
    _seed(cfg, _held(), _w("two"))
    assert WK.update_hold(cfg) is None
    assert WK.campaign_gate_pools(cfg) == [("two", 1)]


def test_until_is_the_latest_deadline(cfg):
    late = _ago(1)
    _seed(cfg, _held("box", minutes=30), _held("two", since=late))
    hold = WK.update_hold(cfg)
    assert hold["workers"] == ["box", "two"]
    assert dt.datetime.fromisoformat(hold["until"]) == \
        dt.datetime.fromisoformat(late) + dt.timedelta(minutes=60)


@pytest.mark.parametrize("raw,want", [(None, 60), (-1, 60), (True, 60), ("5", 60), (0, 0),
                                      (15, 15), (1.5, 1.5)])
def test_limit_setting(cfg, raw, want):
    cfg["agentic"]["workers"] = {"update_gate_wait_max_min": raw}
    assert WK.update_gate_wait_max_min(cfg) == want


def test_limit_zero_turns_the_wait_off_and_a_huge_one_does_not_raise(cfg):
    _seed(cfg, _held())
    cfg["agentic"]["workers"] = {"update_gate_wait_max_min": 0}
    assert WK.update_hold(cfg) is None and WK.expired_update_detail(cfg) is None
    cfg["agentic"]["workers"] = {"update_gate_wait_max_min": 1e18}
    assert WK.update_hold(cfg) is None


# ---- campaign gates ----------------------------------------------------------------------------

@pytest.fixture
def camp(cfg, tmp_path, monkeypatch):
    """Campaigns whose remote and local runs are recorded, not performed."""
    calls = {"remote": [], "local": []}
    lock = threading.Lock()

    def make(cid, project="demo"):
        wt = tmp_path / f"wt-{cid}"
        wt.mkdir()
        st = {"id": cid, "spec_id": "SPEC-0170", "project": project, "state": "GATING",
              "priority": 3, "repo": {"base": "main", "worktree": str(wt), "branch": cid}}
        S.create_campaign(cfg, st)
        return st

    def remote(worker, pcfg, state, c, seq, owner, stop=None, **kw):
        with lock:
            calls["remote"].append((state["id"], worker))
        return RG.Outcome(G.GateRun(seq, True, (), S.now_iso(), 0.0, worker=worker))

    def local(pcfg, state, c, cid, worktree, seq, stop, tier):
        with lock:
            calls["local"].append(cid)
        return G.GateRun(seq, True, (), S.now_iso(), 0.0)

    monkeypatch.setattr(RG, "run", remote)
    monkeypatch.setattr(RG, "ineligible", lambda pcfg, wt, machine=None: (
        {"title": "t", "detail": "not remote", "files": []}
        if pcfg.get("project") == "home-only" else None))
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(G, "head_tree", lambda wt: ("h", "t"))
    monkeypatch.setattr(G, "_run_all_held", local)
    return {"make": make, "calls": calls}


def _pcfg(project="demo"):
    return {"project": project, "gates": [{"name": "a", "cmd": "true", "timeout_s": 30}]}


def _start(cfg, st, stop, project="demo"):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("run", G.run_all(
        _pcfg(project), st, cfg, seq=1, stop=stop)), daemon=True)
    t.start()
    return t, out


def _waiting(cfg):
    return {w["campaign"]: w for w in GS.occupancy(cfg)["waiting"]}


@pytest.fixture
def stop():
    ev = threading.Event()
    yield ev
    ev.set()                                                # never leave a waiter behind


def test_gate_waits_and_runs_on_the_worker_after_end_update(cfg, camp, stop):
    _seed(cfg, _held())
    st = camp["make"]("c-1")
    t, out = _start(cfg, st, stop)
    assert until(lambda: "c-1" in _waiting(cfg))
    assert GS.held(cfg, "box") == [] and GS.held(cfg, None) == []
    assert camp["calls"] == {"remote": [], "local": []}
    assert Q.gate_slots.waiting(cfg, "c-1")["update_wait"]["workers"] == ["box"]
    _end_update(cfg)
    join(t)
    assert out["run"].worker == "box"
    assert camp["calls"] == {"remote": [("c-1", "box")], "local": []}


def test_waiter_queued_before_the_drain_stays_on_the_worker(cfg, camp, stop, monkeypatch):
    _seed(cfg, _w())
    st = camp["make"]("c-1")
    polls = []
    real = WK.campaign_gate_pools
    monkeypatch.setattr(WK, "campaign_gate_pools", lambda c: polls.append(1) or real(c))
    with ExitStack() as other:
        other.enter_context(GS.acquire(cfg, "x-box", pools=[("box", 1)]))
        t, out = _start(cfg, st, stop)
        assert until(lambda: "c-1" in _waiting(cfg))
        _seed(cfg, _held())                                 # the drain for an update starts
        n = len(polls)                                      # an attempt that read the old
        assert until(lambda: len(polls) >= n + 2)           # registry is over: now free box
    n = len(polls)
    assert until(lambda: len(polls) >= n + 3)
    assert "run" not in out and GS.held(cfg, None) == [] and GS.held(cfg, "box") == []
    _end_update(cfg)
    join(t)
    assert camp["calls"] == {"remote": [("c-1", "box")], "local": []}


def test_expiry_during_the_wait_runs_locally_and_says_why(cfg, camp, stop):
    _seed(cfg, _held())
    st = camp["make"]("c-1")
    t, out = _start(cfg, st, stop)
    assert until(lambda: "c-1" in _waiting(cfg))
    _seed(cfg, _held(minutes=61))
    join(t)
    why = out["run"].placement
    assert why["reason"] == "no_placeable_worker"
    assert "box" in why["detail"] and "60 min" in why["detail"]
    assert camp["calls"] == {"remote": [], "local": ["c-1"]}


def test_expired_at_the_start_runs_locally_and_says_why(cfg, camp, stop):
    _seed(cfg, _held(minutes=16))
    cfg["agentic"]["workers"] = {"update_gate_wait_max_min": 15}
    run = G.run_all(_pcfg(), camp["make"]("c-1"), cfg, seq=1)
    assert "box" in run.placement["detail"] and "15 min" in run.placement["detail"]


def test_limit_zero_runs_locally_at_once(cfg, camp):
    _seed(cfg, _held())
    cfg["agentic"]["workers"] = {"update_gate_wait_max_min": 0}
    run = G.run_all(_pcfg(), camp["make"]("c-1"), cfg, seq=1)
    assert run.placement["reason"] == "no_placeable_worker"
    assert camp["calls"] == {"remote": [], "local": ["c-1"]}


def test_two_campaigns_wait_and_an_ineligible_gate_still_runs(cfg, camp, stop):
    _seed(cfg, _held(slots=2))
    a, b = camp["make"]("c-1"), camp["make"]("c-2")
    home = camp["make"]("c-3", project="home-only")
    runs = [_start(cfg, a, stop), _start(cfg, b, stop)]
    assert until(lambda: {"c-1", "c-2"} <= set(_waiting(cfg)))
    occ = GS.occupancy(cfg)
    for st in (a, b):
        w = JY.waiting_for(st, [], occ)
        assert w["update_wait"] == WK.update_hold(cfg)
        assert "box" in JY.waiting_text(w) and "runs here after" in JY.waiting_text(w)
    t, out = _start(cfg, home, stop, project="home-only")
    join(t)
    assert out["run"].placement["reason"] == "ineligible"
    assert camp["calls"] == {"remote": [], "local": ["c-3"]}
    _end_update(cfg)
    for t, _out in runs:
        join(t)
    assert sorted(camp["calls"]["remote"]) == [("c-1", "box"), ("c-2", "box")]


def test_ledger_entry_event_and_texts(cfg, camp, stop, monkeypatch):
    monkeypatch.setattr(GS, "WAIT_EVENT_S", 0.0)
    _seed(cfg, _held())
    st = camp["make"]("c-1")
    t, _out = _start(cfg, st, stop)

    def entries():
        return [e for e in S.read_ledger(cfg, "c-1") if e["type"] == "gate_waiting"]
    assert until(lambda: entries())
    hold = WK.update_hold(cfg)
    (entry,) = entries()
    assert entry["update_wait"] == hold
    E.sync(cfg)
    (ev,) = E.read_since(cfg, 0, types=["gate_waiting"])
    assert ev["data"]["update_wait"] == hold
    local = dt.datetime.fromisoformat(hold["until"]).astimezone()
    text = f"waiting for box to finish updating (runs here after {local:%H:%M})"
    w = JY.waiting_for(st, S.read_ledger(cfg, "c-1"))       # no snapshot: from the ledger
    assert w["kind"] == "gate_slot" and w["update_wait"] == hold
    assert JY.waiting_text(w) == text
    assert JY._event_text(entry) == text
    assert AM._wait_label(w) == "waiting for a worker update"
    stop.set()
    join(t)


def test_marker_without_an_update_wait_keeps_the_old_texts(cfg):
    def boom():
        raise OSError("registry")
    with GS.acquire(cfg, "x-hold"):
        for update_wait in (boom, lambda: None):
            ev = threading.Event()
            t = threading.Thread(target=lambda: GS.acquire(
                cfg, "c-9", stop=ev, update_wait=update_wait).__enter__(), daemon=True)
            t.start()
            assert until(lambda: GS.waiting(cfg, "c-9") is not None)
            assert "update_wait" not in GS.waiting(cfg, "c-9")
            ev.set()
            join(t)
    w = {"kind": "gate_slot", "slots": 1, "held": []}
    assert JY.waiting_text(w) == "waiting for a gate slot (0/1 held)"
    assert JY.waiting_text({**w, "update_wait": {"workers": [], "until": "x"}}) \
        == JY.waiting_text(w)
    assert AM._wait_label(w) == "waiting for a gate slot"


# ---- sentinel and cadence runs -----------------------------------------------------------------

def _detached(monkeypatch, calls):
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)

    def detached(worker, pcfg, state, c, seq, logs, stop=None, durable=None):
        calls.append(worker)
        res = G.GateResult(name="full", required=True, ok=True, exit_code=0, timed_out=False,
                           duration_s=1.0, log="001-full.log", tail="")
        return G.GateRun(seq=seq, ok=True, results=(res,), started_at="", duration_s=1.0,
                         worker=worker)
    monkeypatch.setattr(RG, "run_detached", detached)


def _wait_then_end_update(cfg, run, calls, stop):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("out", run()), daemon=True)
    t.start()
    assert until(lambda: GS.occupancy(cfg)["waiting"])
    (row,) = GS.occupancy(cfg)["waiting"]
    assert row["update_wait"]["workers"] == ["box"]
    assert GS.held(cfg, "box") == [] and calls == []
    _end_update(cfg)
    join(t)
    assert calls == ["box"] and out["out"]["ok"] is True


def test_sentinel_run_waits_without_a_slot(sw, monkeypatch, stop):
    cfg, calls = sw["cfg"], []
    _seed(cfg, _held())
    _detached(monkeypatch, calls)
    _wait_then_end_update(cfg, lambda: SN.run(cfg, PROJECT, project_cfg=sw["pcfg"], stop=stop),
                          calls, stop)


def test_cadence_run_waits_without_a_slot(cw, monkeypatch, stop):
    cfg, calls = cw["cfg"], []
    _seed(cfg, _held())
    _detached(monkeypatch, calls)
    _wait_then_end_update(cfg, lambda: CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"],
                                               now=NOW, stop=stop), calls, stop)


def _capture_local(monkeypatch):
    envs = []

    def gate(gate, worktree, env, *a, **k):
        envs.append(dict(env))
        return G.GateResult(name=gate["name"], required=True, ok=True, exit_code=0,
                            timed_out=False, duration_s=1.0, log="x.log", tail="")
    monkeypatch.setattr(G, "run_gate_with_retries", gate)
    return envs


def test_local_sentinel_run_is_capped(sw, monkeypatch):
    envs = _capture_local(monkeypatch)
    pcfg = {**sw["pcfg"], "gates": [{**g, "resources": {"cpus": 24}} for g in sw["pcfg"]["gates"]]}
    SN.run(sw["cfg"], PROJECT, project_cfg=pcfg)
    assert envs and all(e["NW_GATE_CPUS"] == "5"
                        and e["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "4" for e in envs)


def test_local_cadence_run_is_capped(cw, monkeypatch):
    envs = _capture_local(monkeypatch)
    cw["pcfg"]["cadence"][0]["resources"] = {"cpus": 24}
    cw["cfg"]["agentic"]["gates"] = {"local_cpus": 3}
    CAD.run(cw["cfg"], PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    (env,) = envs
    assert env["NW_GATE_CPUS"] == "3" and env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "2"


def _wait_then_expire(cfg, run, monkeypatch, stop):
    """The limit passes while `run` waits: it runs here, capped."""
    calls = []
    _detached(monkeypatch, calls)
    envs = _capture_local(monkeypatch)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("out", run()), daemon=True)
    t.start()
    assert until(lambda: GS.occupancy(cfg)["waiting"])
    assert envs == []
    _seed(cfg, _held(minutes=61))
    join(t)
    assert calls == [] and out["out"]["ok"] is True
    assert envs and all(e["NW_GATE_CPUS"] == "5" for e in envs)


def test_sentinel_run_past_the_limit_runs_locally(sw, monkeypatch, stop):
    cfg = sw["cfg"]
    _seed(cfg, _held())
    pcfg = {**sw["pcfg"], "gates": [{**g, "resources": {"cpus": 24}} for g in sw["pcfg"]["gates"]]}
    _wait_then_expire(cfg, lambda: SN.run(cfg, PROJECT, project_cfg=pcfg, stop=stop),
                      monkeypatch, stop)


def test_cadence_run_past_the_limit_runs_locally(cw, monkeypatch, stop):
    cfg = cw["cfg"]
    _seed(cfg, _held())
    cw["pcfg"]["cadence"][0]["resources"] = {"cpus": 24}
    _wait_then_expire(cfg, lambda: CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"],
                                           now=NOW, stop=stop), monkeypatch, stop)


# ---- the local cap -----------------------------------------------------------------------------

def _campaign_gate_env(cfg, tmp_path, monkeypatch, cpus):
    envs = _capture_local(monkeypatch)
    wt = tmp_path / "wt"
    wt.mkdir()
    st = {"id": "c-1", "spec_id": None, "project": "demo", "priority": 3,
          "repo": {"base": "main", "worktree": str(wt), "branch": "b"}}
    S.create_campaign(cfg, st)
    G.run_all({"project": "demo", "gates": [
        {"name": "a", "cmd": "true", "timeout_s": 30, "resources": {"cpus": cpus}}]},
        st, cfg, seq=1)
    (env,) = envs
    return env


@pytest.mark.parametrize("setting,asked,cpus,xdist", [
    (None, 24, "5", "4"), (8, 24, "8", "7"), (None, 2, "2", "4"), (1, 24, "1", "1"),
    (0, 24, "5", "4"), (True, 24, "5", "4"), ("9", 24, "5", "4"), (2.5, 24, "5", "4"),
])
def test_local_campaign_gate_is_capped(cfg, tmp_path, monkeypatch, setting, asked, cpus, xdist):
    cfg["agentic"]["gates"]["local_cpus"] = setting
    env = _campaign_gate_env(cfg, tmp_path, monkeypatch, asked)
    assert env["NW_GATE_CPUS"] == cpus and env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == xdist


def test_xdist_already_set_is_kept(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "9")
    env = _campaign_gate_env(cfg, tmp_path, monkeypatch, 24)
    assert "PYTEST_XDIST_AUTO_NUM_WORKERS" not in env       # the inherited 9 stands


def test_no_cap_inside_a_slurm_job(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("SLURM_JOB_ID", "7")
    env = _campaign_gate_env(cfg, tmp_path, monkeypatch, 24)
    assert env["NW_GATE_CPUS"] == "24" and "PYTEST_XDIST_AUTO_NUM_WORKERS" not in env
    assert G.cap_local_sizing(cfg, {}, [], {"SLURM_JOB_ID": "7"}) == {}


# ---- the scheduler -----------------------------------------------------------------------------

def _marker(cfg, stop, held=True, cid="c-w"):
    """A live waiter marker, with or without `update_wait`."""
    def wait():
        with GS.acquire(cfg, cid, stop=stop, pools=[("box", 1)], skip=lambda _p: True,
                        update_wait=(lambda: WK.update_hold(cfg)) if held else None):
            pass
    t = threading.Thread(target=wait, daemon=True)
    t.start()
    assert until(lambda: GS.waiting(cfg, cid) is not None)
    return t


def test_a_held_step_is_on_the_remote_side(cfg, camp):
    _seed(cfg, _held())
    st = camp["make"]("c-1")
    assert Q._gate_side(Q._Ctx(cfg), st, "gate", _pcfg()) == "remote"
    assert Q._gate_side(Q._Ctx(cfg), st, "gate", _pcfg("home-only")) == "local"


def test_both_due_campaigns_start(cfg, camp, monkeypatch):
    _seed(cfg, _held())
    due = [camp["make"]("c-1"), camp["make"]("c-2")]
    monkeypatch.setattr(Q, "_awaits_gate", lambda s: True)
    monkeypatch.setattr(Q._Ctx, "project", lambda self, state: _pcfg())
    assert Q._gate_starts(Q._Ctx(cfg), Q.StepPool(), due, set(), set()) == {"c-1", "c-2"}


@pytest.mark.parametrize("held", [True, False])
def test_draining_tick_and_held_waiters(cfg, camp, stop, held):
    _seed(cfg, _held())
    remote_step = camp["make"]("c-1")
    local_step = camp["make"]("c-2", project="home-only")
    t = _marker(cfg, stop, held)
    slots = Q._DrainSlots(Q._Ctx(cfg), Q.StepPool())
    assert slots.take(local_step, _pcfg("home-only")) is held
    assert slots.take(remote_step, _pcfg()) is False
    stop.set()
    join(t)


def test_no_held_step_starts_in_a_draining_tick_with_no_waiter(cfg, camp):
    """The first held step of a draining tick: no waiter refuses it, only the capacity does."""
    _seed(cfg, _held())
    st = camp["make"]("c-1")
    ctx, pool = Q._Ctx(cfg), Q.StepPool()
    assert Q._side_of(ctx, pool, st, "gate", _pcfg()) == "remote"
    assert GS.occupancy(cfg)["waiting"] == []
    assert Q._DrainSlots(ctx, pool).take(st, _pcfg()) is False
    _end_update(cfg)                                        # back in service: its slot counts
    assert Q._DrainSlots(ctx, pool).take(st, _pcfg()) is True


@pytest.mark.parametrize("held", [True, False])
def test_sentinel_start_check_and_held_waiters(cfg, stop, monkeypatch, held):
    _seed(cfg, _held())
    started = []
    monkeypatch.setattr(Q, "_awaited_start", lambda *a: None)
    monkeypatch.setattr(SN, "candidates", lambda c: ["demo"])     # SPEC-0847: what it walks
    monkeypatch.setattr(Q, "_sentinel_due", lambda *a: {})
    monkeypatch.setattr(Q, "_sentinel_start",
                        lambda ctx, pool, project, pcfg, **k: started.append(project) or project)
    monkeypatch.setattr(Q, "_cadence_scan", lambda *a: started.append("cadence"))
    t = _marker(cfg, stop, held)
    Q._sentinel_step(Q._Ctx(cfg), Q.StepPool(), [])
    assert started == (["demo"] if held else [])
    monkeypatch.setattr(Q, "_sentinel_due", lambda *a: None)      # then the cadence scan
    started.clear()
    Q._sentinel_step(Q._Ctx(cfg), Q.StepPool(), [])
    assert started == (["cadence"] if held else [])
    stop.set()
    join(t)


# ---- standalone jobs and the check before submit -----------------------------------------------

def test_waiting_standalone_job_takes_no_slot_on_a_draining_worker(cfg, tmp_path, stop,
                                                                   monkeypatch):
    _seed(cfg, _w())
    job_id = "GATEJOB-0001"
    GJ.job_dir(cfg, job_id).mkdir(parents=True)
    GJ._write(cfg, {"schema": GJ.RECORD_SCHEMA, "id": job_id, "status": "queued",
                    "requester": "cli", "project": "demo", "branch": "b", "gate_cfg": [],
                    "repo": str(tmp_path), "base": "main", "commit": "c"})
    ran, polls = [], []
    monkeypatch.setattr(RG, "run_detached", lambda *a, **k: ran.append(a))
    real = WK.placeable_by_name
    monkeypatch.setattr(WK, "placeable_by_name",
                        lambda c, n: polls.append(1) or real(c, n))
    out = {}
    with ExitStack() as other:
        other.enter_context(GS.acquire(cfg, "x-box", pools=[("box", 1)]))
        t = threading.Thread(target=lambda: out.setdefault("rec", GJ.execute(
            cfg, job_id, stop=stop, wait_s=60, poll_s=0.02)), daemon=True)
        t.start()
        assert until(lambda: GS.waiting(cfg, job_id) is not None)
        _seed(cfg, _held())
        n = len(polls)                                      # an attempt that read the old
        assert until(lambda: len(polls) >= n + 2)           # registry is over: now free box
    n = len(polls)
    assert until(lambda: len(polls) >= n + 3 or ran)
    assert ran == [] and GS.held(cfg, "box") == []
    stop.set()
    join(t)


def _submit(cfg, tmp_path, monkeypatch, record):
    _seed(cfg, record)
    sent = []
    monkeypatch.setattr(RG, "prepare", lambda *a, **k: {})
    monkeypatch.setattr(RG, "_run_standalone",
                        lambda rec, *a: sent.append(rec["name"]) or "run")
    state = {"id": "redmain-demo", "project": "demo", "repo": {"worktree": str(tmp_path)}}
    RG.run_detached("box", {"gates": []}, state, cfg, 1, tmp_path / "logs")
    return sent


def test_sentinel_holding_a_slot_submits_to_an_update_drain(cfg, tmp_path, monkeypatch):
    assert _submit(cfg, tmp_path, monkeypatch, _held()) == ["box"]


@pytest.mark.parametrize("record", [_w(draining=True), _held(enabled=False),
                                    _held(kinds=["persona"])],
                         ids=["plain-drain", "disabled", "no-gate-kind"])
def test_run_detached_still_refuses(cfg, tmp_path, monkeypatch, record):
    with pytest.raises(RG.RemoteFailure, match="not placeable"):
        _submit(cfg, tmp_path, monkeypatch, record)


@pytest.mark.parametrize("wait,label", [
    ({"update_wait": {"workers": ["box"], "until": "2026-12-27T12:00:00+00:00"}},
     "worker update"),
    ({}, "gate slot"),
])
def test_queue_row_label(wait, label):
    from rich.console import Console
    it = {"campaign": "c-1", "state": "GATING", "loops": "0/3", "cost_usd": 0.0,
          "title": "T", "why": "", "waiting_for": {"kind": "gate_slot", **wait}}
    console = Console(width=200, record=True, file=io.StringIO())
    console.print(CQ._cards_rows([it]))
    assert label in console.export_text()
