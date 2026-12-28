"""SPEC-0493: the runner starts cadence jobs (`cadence.pick` / `cadence.run`, the
`queue._sentinel_step` scan and harvest, `_red_main_step` for cadence projects) and
`nw gate cadence run`. Real git repos in tmp_path; the worker is faked at `run_detached`."""
import contextlib
import datetime as dt
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import waits

from test_agentic_close import _commit, _git_env, world  # noqa: F401
from nightwright.agentic import cadence as CAD
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import flaky as FL
from nightwright.agentic import gate_slots
from nightwright.agentic import gates as G
from nightwright.agentic import gitops as git
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import sentinel as SN
from nightwright.agentic import workers as WK
from nightwright.cli import cli

pytestmark = pytest.mark.fast

PROJECT = "demo"
NOW = dt.datetime(2026, 11, 9, 12, 0, tzinfo=dt.timezone.utc).timestamp()
H = 3600


def _job(name, **kw):
    return {"name": name, "cmd": "test ! -f broken.txt", "timeout_s": 30, **kw}


@pytest.fixture
def cw(world, monkeypatch):
    """`world` whose project has two cadence jobs; red_main on, notifications off."""
    cfg = world["cfg"]
    cfg["agentic"] = {"escalations": {"notify": "none"},        # SPEC-0856: repair is on
                      "red_main": {"projects": {PROJECT: {"repair": True, "revert": True}}}}
    pcfg = P.load_project_config(world["root"] / ".nw" / "project.yaml")
    pcfg["_root"] = str(world["root"])
    pcfg["cadence"] = [_job("tui", every_n_merges=10, every_hours=24),
                       _job("perf", every_hours=24)]
    monkeypatch.setattr(P, "project_config", lambda c, p: pcfg)
    monkeypatch.setattr(P, "project_root", lambda c, p: world["root"])
    return {**world, "pcfg": pcfg}


def _row(cfg, job):
    return json.loads(CAD.state_path(cfg, PROJECT).read_text())["jobs"][job]


def _events(cfg, type_):
    return [e for e in E.read_since(cfg, 0, types=[type_]) if e["project"] == PROJECT]


def _journal(cfg, kind):
    return [r for r in Q.read_journal(cfg) if r.get("kind") == kind]


# ---- cadence.run ---------------------------------------------------------------------------

def test_busy_before_prepare_and_running_while_a_job_runs(cw, monkeypatch):
    cfg = cw["cfg"]
    prepared = []
    monkeypatch.setattr(SN, "_prepare_worktree", lambda *a: prepared.append(a) or "x")
    with SN.run_lock(cfg, PROJECT):
        with pytest.raises(SN.Busy):
            CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"])
    assert prepared == []
    seen = []
    real = G.run_gate_with_retries

    def spy(*a, **k):
        seen.append(SN.running(cfg, PROJECT))
        return real(*a, **k)
    monkeypatch.undo()
    monkeypatch.setattr(G, "run_gate_with_retries", spy)
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is True and seen == [True]
    assert not SN.running(cfg, PROJECT)
    assert not (SN.worktree_path(cfg, PROJECT).parent / f"{PROJECT}.last.json").exists()
    assert not SN.state_path(cfg, PROJECT).exists(), "no sentinel state is created"


def test_green_local_run_events_logs_and_state(cw):
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW, reason="forced")
    sha = git.rev_parse(cw["root"])
    assert set(out) == {"project", "job", "ok", "sha", "interrupted", "error", "deferred",
                        "reason", "failing", "logs"}
    assert out["ok"] is True and out["sha"] == sha and not out["interrupted"]
    wt = SN.worktree_path(cfg, PROJECT)
    logs = wt.parent / f"{wt.name}.logs" / "cadence-tui"
    assert out["logs"] and all(p.startswith(str(logs)) for p in out["logs"])
    row = _row(cfg, "tui")
    assert row["forced"] is False and row["last_ok"] is True and row["last_green_sha"] == sha
    assert "inflight" not in row
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["job"] == "tui" and ev["data"]["ok"] is True
    assert ev["data"]["reason"] == "forced" and "failing" not in ev["data"]
    assert "flaky" not in ev["data"] and not FL.path(cfg).exists()
    assert RM.read(cfg, PROJECT) is None or not RM.read(cfg, PROJECT).get("open")


def test_prepare_failure_does_not_clear_forced(cw, monkeypatch):
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")

    def boom(*a):
        raise git.GitError(["git", "fetch"], 1, "offline")
    monkeypatch.setattr(SN, "_prepare_worktree", boom)
    with pytest.raises(git.GitError):
        CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"])
    assert _row(cfg, "tui")["forced"] is True and "inflight" not in _row(cfg, "tui")


def test_red_run_opens_a_cadence_episode_with_failing_ids(cw):
    cfg = cw["cfg"]
    _commit(cw["root"], "broken.txt", "x\n", "break")
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is False and out["deferred"] is False
    rec = RM.read(cfg, PROJECT)
    assert rec["open"] and rec["source"] == "cadence:tui" and rec["first_red_sha"] == out["sha"]
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["ok"] is False and "failing" in ev["data"]
    (red,) = _events(cfg, "red_main")
    assert red["data"]["source"] == "cadence:tui" and red["data"]["opened"] is True
    assert not SN.state_path(cfg, PROJECT).exists()


# ---- SPEC-0654: flaky reds ------------------------------------------------------------------

FLAKY_ID = "tests/a.py::t1"
PY_FAIL = (f"echo 'FAILED {FLAKY_ID} - boom'; "
           "echo '=== 1 failed, 2 passed in 0.10s ==='; exit 1")
PY_PASS = "echo '=== 1 passed in 0.01s ==='; exit 0"


def _scripted(tmp_path, behaviours):
    """A two-retry pytest job whose Nth call runs `behaviours[N-1]`. Returns the job and a
    function giving the number of calls made. The script lives outside the worktree."""
    d = tmp_path / "scripted"
    d.mkdir()
    for i, snippet in enumerate(behaviours, 1):
        (d / f"beh.{i}").write_text(snippet + "\n")
    script, cnt = d / "run.sh", d / "cnt"
    script.write_text(f'n=$(cat "{cnt}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{cnt}"\n'
                      f'sh "{d}/beh.$n"\n')
    job = {"name": "tui", "cmd": f"sh {script}", "retry_cmd": f"sh {script} {{failing}}",
           "timeout_s": 30, "retries": 2, "results": {"format": "pytest"}}
    return job, lambda: int(cnt.read_text())


def _run_scripted(cw, job, **kw):
    cw["pcfg"]["cadence"] = [job]
    return CAD.run(cw["cfg"], PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW, **kw)


def _record(cfg):
    return json.loads(FL.path(cfg).read_text())["projects"][PROJECT]


def test_flaky_run_is_green_recorded_and_opens_no_episode(cw, tmp_path):
    cfg = cw["cfg"]
    job, calls = _scripted(tmp_path, [PY_FAIL, PY_PASS, PY_PASS])
    out = _run_scripted(cw, job)
    assert out["ok"] is True and out["failing"] == [] and calls() == 3
    (log,) = out["logs"]
    side = json.loads(Path(log).with_suffix(".json").read_text())
    assert [a["kind"] for a in side["attempts"]] == ["full", "targeted", "full"]
    assert not (RM.read(cfg, PROJECT) or {}).get("open") and _events(cfg, "red_main") == []
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["ok"] is True and ev["data"]["flaky"] == [FLAKY_ID]
    entry = _record(cfg)[FLAKY_ID]
    assert entry["count"] == 1 and entry["sources"] == {"rerun": 1}
    assert entry["campaigns"] == [CAD.campaign_id(PROJECT, "tui")]


def test_full_rerun_red_opens_an_episode(cw, tmp_path):
    cfg = cw["cfg"]
    job, calls = _scripted(tmp_path, [PY_FAIL, PY_PASS, PY_FAIL])
    out = _run_scripted(cw, job)
    assert out["ok"] is False and out["failing"] == [FLAKY_ID] and calls() == 3
    assert RM.read(cfg, PROJECT)["open"]
    (ev,) = _events(cfg, "cadence")
    assert "flaky" not in ev["data"] and not FL.path(cfg).exists()


def test_targeted_rerun_red_opens_an_episode_without_a_full_rerun(cw, tmp_path):
    cfg = cw["cfg"]
    job, calls = _scripted(tmp_path, [PY_FAIL, PY_FAIL, PY_PASS])
    out = _run_scripted(cw, job)
    assert out["ok"] is False and calls() == 2
    assert RM.read(cfg, PROJECT)["open"] and not FL.path(cfg).exists()


def test_remote_flaky_result_is_recorded(cw, monkeypatch):
    cfg = cw["cfg"]
    _worker(monkeypatch)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _slot("box"))

    def detached(worker, pcfg, state, c, seq, logs, stop=None, durable=None):
        res = G.GateResult(name="tui", required=True, ok=True, exit_code=0, timed_out=False,
                           duration_s=1.0, log="001-tui.log", tail="",
                           flaky=(FLAKY_ID, FLAKY_ID))
        return G.GateRun(seq=seq, ok=True, results=(res,), started_at="", duration_s=1.0,
                         worker=worker)
    monkeypatch.setattr(RG, "run_detached", detached)
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is True
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["flaky"] == [FLAKY_ID]
    entry = _record(cfg)[FLAKY_ID]
    assert entry["count"] == 1 and entry["sources"] == {"rerun": 1}


def test_flaky_record_write_failure_keeps_the_run_green(cw, tmp_path, monkeypatch):
    cfg = cw["cfg"]

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(FL, "record", boom)
    job, _ = _scripted(tmp_path, [PY_FAIL, PY_PASS, PY_PASS])
    out = _run_scripted(cw, job)
    assert out["ok"] is True
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["flaky"] == [FLAKY_ID]
    assert any("disk full" in json.dumps(r) for r in Q.read_journal(cfg))


def test_stop_between_attempts_is_interrupted(cw, tmp_path, monkeypatch):
    cfg = cw["cfg"]
    job, calls = _scripted(tmp_path, [PY_FAIL, PY_PASS, PY_PASS])
    stop = threading.Event()
    real = G.run_gate

    def stop_after(*a, **k):
        r = real(*a, **k)
        stop.set()
        return r
    monkeypatch.setattr(G, "run_gate", stop_after)
    out = _run_scripted(cw, job, stop=stop)
    assert out["interrupted"] is True and out["ok"] is None and calls() == 1
    assert not (RM.read(cfg, PROJECT) or {}).get("open") and not FL.path(cfg).exists()
    assert _events(cfg, "cadence") == []


def _slot(pool, interrupted=False):
    @contextlib.contextmanager
    def acquire(cfg, owner, **kw):
        acquire.calls.append((owner, kw))
        yield SimpleNamespace(pool=pool, interrupted=interrupted)
    acquire.calls = []
    return acquire


def _worker(monkeypatch):
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, *a, **k: [("box", 6)])
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)


def test_remote_run_uses_the_one_gate_config_and_the_job_id(cw, monkeypatch):
    cfg = cw["cfg"]
    _worker(monkeypatch)
    refusals = []
    monkeypatch.setattr(RG, "header_refusal",
                        lambda pc, st, c, seq: refusals.append((st["id"],
                                                                [g["name"] for g in pc["gates"]])))
    acq = _slot("box")
    monkeypatch.setattr(gate_slots, "acquire", acq)
    calls = []

    def detached(worker, pcfg, state, c, seq, logs, stop=None, durable=None):
        calls.append((worker, [g["name"] for g in pcfg["gates"]], state["id"], str(logs), stop))
        res = G.GateResult(name="tui", required=True, ok=True, exit_code=0, timed_out=False,
                           duration_s=1.0, log="001-tui.log", tail="")
        return G.GateRun(seq=seq, ok=True, results=(res,), started_at="", duration_s=1.0,
                         worker=worker)
    monkeypatch.setattr(RG, "run_detached", detached)
    local = []
    monkeypatch.setattr(G, "run_gate_with_retries", lambda *a, **k: local.append(a))
    stop = threading.Event()
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], stop=stop, now=NOW)
    assert out["ok"] is True and local == []
    cid = CAD.campaign_id(PROJECT, "tui")
    assert cid == "sentinel-demo-tui"
    # _placement's check, then the second one with the job's campaign id
    assert refusals[0][1] == ["tui"] and refusals[-1] == (cid, ["tui"])
    assert acq.calls[0][0] == cid and acq.calls[0][1]["stop"] is stop
    assert acq.calls[0][1]["pools"] == [("box", 6)]
    assert calls[0][:3] == ("box", ["tui"], cid) and calls[0][3].endswith("cadence-tui")


def test_campaign_id_with_a_space_is_header_safe():
    from nightwright.agentic import worker as W
    cid = CAD.campaign_id("my proj", "tui")
    assert cid == "sentinel-my_proj-tui" and W.KEY_RE.match(cid)


def test_header_refusal_runs_locally(cw, monkeypatch):
    cfg = cw["cfg"]
    _worker(monkeypatch)
    seen = []
    monkeypatch.setattr(RG, "header_refusal",
                        lambda pc, st, c, seq: None if st["id"].startswith("sentinel-demo") and
                        not st["id"].endswith("-tui") else "bad header")
    monkeypatch.setattr(gate_slots, "acquire",
                        lambda c, o, **kw: seen.append(kw) or _slot(None)(c, o, **kw))
    monkeypatch.setattr(RG, "run_detached", lambda *a, **k: pytest.fail("not remote"))
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is True and seen[0]["pools"] is None


def test_remote_failure_is_a_failed_run_and_never_local(cw, monkeypatch):
    cfg = cw["cfg"]
    _worker(monkeypatch)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _slot("box"))

    def boom(*a, **k):
        raise RG.RemoteFailure("transport", "ssh died")
    monkeypatch.setattr(RG, "run_detached", boom)
    local = []
    monkeypatch.setattr(G, "run_gate_with_retries", lambda *a, **k: local.append(a))
    hooks = []
    monkeypatch.setattr(RM, "on_red", lambda *a, **k: hooks.append("red"))
    monkeypatch.setattr(RM, "on_green", lambda *a, **k: hooks.append("green"))
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is None and "ssh died" in out["error"] and local == [] and hooks == []
    assert _row(cfg, "tui")["last_ok"] is None and _row(cfg, "tui")["last_error"]
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["ok"] is None and "ssh died" in ev["data"]["error"]


def test_interrupt_in_the_slot_wait_restores_forced(cw, monkeypatch):
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")
    monkeypatch.setattr(gate_slots, "acquire", _slot(None, interrupted=True))
    hooks = []
    monkeypatch.setattr(RM, "on_red", lambda *a, **k: hooks.append("red"))
    monkeypatch.setattr(RM, "on_green", lambda *a, **k: hooks.append("green"))
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["interrupted"] is True and out["ok"] is None and hooks == []
    row = _row(cfg, "tui")
    assert row["forced"] is True and row["last_run_at"] is None and "inflight" not in row
    assert _events(cfg, "cadence") == []


def test_a_stop_during_the_gate_is_an_interrupt(cw, monkeypatch):
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")
    _worker(monkeypatch)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _slot("box"))
    monkeypatch.setattr(RG, "run_detached", lambda *a, **k: None)   # stopped mid-run
    hooks = []
    monkeypatch.setattr(RM, "on_red", lambda *a, **k: hooks.append("red"))
    monkeypatch.setattr(RM, "on_green", lambda *a, **k: hooks.append("green"))
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["interrupted"] is True and hooks == [] and _row(cfg, "tui")["forced"] is True
    assert _events(cfg, "cadence") == []


def test_an_exception_after_begin_finishes_failed_without_hooks(cw, monkeypatch):
    cfg = cw["cfg"]

    def boom(*a, **k):
        raise RuntimeError("gate runner exploded")
    monkeypatch.setattr(G, "run_gate_with_retries", boom)
    hooks = []
    monkeypatch.setattr(RM, "on_red", lambda *a, **k: hooks.append("red"))
    monkeypatch.setattr(RM, "on_green", lambda *a, **k: hooks.append("green"))
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is None and "exploded" in out["error"] and hooks == []
    assert _row(cfg, "tui")["last_ok"] is None and "inflight" not in _row(cfg, "tui")


# ---- the runner scan -----------------------------------------------------------------------

@pytest.fixture
def scan(cw, monkeypatch):
    started = []
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda cfg: [])
    monkeypatch.setattr(CAD, "run", lambda cfg, p, job, **kw: started.append(
        (p, job, kw.get("reason"))) or {"project": p, "job": job, "ok": True, "sha": "s",
                                        "interrupted": False, "error": None,
                                        "deferred": False})
    ctx = SimpleNamespace(cfg=cw["cfg"], stop=threading.Event(),
                          hold_config=lambda project, error: False)    # not stale
    pool = Q.StepPool()
    yield cw, ctx, pool, started
    pool.shutdown()


def _tick(ctx, pool, busy=()):
    got = Q._sentinel_step(ctx, pool, list(busy))
    if pool.sentinel is not None:
        pool.sentinel[1].exception()
    return got


def _set_rows(cfg, **rows):
    CAD.ensure(cfg, PROJECT, project_cfg={"cadence": [{"name": n} for n in rows]}, now=NOW)
    doc = json.loads(CAD.state_path(cfg, PROJECT).read_text())
    for n, kw in rows.items():
        doc["jobs"][n].update(kw)
    CAD.state_path(cfg, PROJECT).write_text(json.dumps(doc))


def test_scan_seeds_rows_and_starts_nothing_until_due(scan, monkeypatch):
    cw, ctx, pool, started = scan
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    assert _tick(ctx, pool) is None and started == []
    doc = json.loads(CAD.state_path(cw["cfg"], PROJECT).read_text())
    assert set(doc["jobs"]) == {"tui", "perf"}
    seeded = doc["jobs"]["perf"]["seeded_at"]
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + 25 * H)
    assert _tick(ctx, pool) == PROJECT
    assert started == [(PROJECT, "tui", "hours")], "both due by hours: list order on a tie"
    assert json.loads(CAD.state_path(cw["cfg"], PROJECT).read_text())["jobs"]["perf"][
        "seeded_at"] == seeded, "seeded_at is set once"


def test_forced_beats_an_older_due_job_and_oldest_due_wins(scan, monkeypatch):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + 100 * H)
    old = dt.datetime.fromtimestamp(NOW - 50 * H, dt.timezone.utc).isoformat()
    newer = dt.datetime.fromtimestamp(NOW, dt.timezone.utc).isoformat()
    _set_rows(cfg, tui={"last_run_at": newer, "last_run_sha": "a"},
              perf={"last_run_at": old, "last_run_sha": "a"})
    assert _tick(ctx, pool) == PROJECT and started[-1][1] == "perf", "oldest due"
    _set_rows(cfg, tui={"last_run_at": newer, "last_run_sha": "a"},
              perf={"last_run_at": old, "last_run_sha": "a"})
    CAD.force(cfg, PROJECT, "tui")
    assert _tick(ctx, pool) == PROJECT and started[-1] == (PROJECT, "tui", "forced")


def test_forced_runs_inside_retry_and_on_a_green_unchanged_sha(scan, monkeypatch):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    sha = git.rev_parse(cw["root"])
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    just = dt.datetime.fromtimestamp(NOW - 5, dt.timezone.utc).isoformat()
    _set_rows(cfg, tui={"last_run_at": just, "last_run_sha": sha, "last_ok": True},
              perf={"last_run_at": just, "last_run_sha": sha, "last_ok": False})
    assert _tick(ctx, pool) is None
    CAD.force(cfg, PROJECT, "tui")
    assert _tick(ctx, pool) == PROJECT and started == [(PROJECT, "tui", "forced")]


def test_one_in_flight_no_scan_and_harvest_journals_cadence_done(scan, monkeypatch):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")
    gate = threading.Event()
    monkeypatch.setattr(CAD, "run", lambda cfg, p, job, **kw: gate.wait(5) and {
        "ok": False, "sha": "s", "interrupted": False, "error": None, "deferred": True})
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    assert len(pool.sentinel) == 3 and pool.sentinel[2] == "tui"
    (fl,) = Q._waiting_on(cfg, pool)
    assert fl["campaign"] == "sentinel-demo-tui" and fl["kind"] == "cadence"
    CAD.force(cfg, PROJECT, "perf")
    assert Q._sentinel_step(ctx, pool, []) is None, "a future in flight: no scan"
    gate.set()
    pool.sentinel[1].result()
    Q._sentinel_step(ctx, pool, [])
    done = _journal(cfg, "cadence_done")
    assert done and done[0]["job"] == "tui" and done[0]["ok"] is False
    assert done[0]["deferred"] is True
    assert _journal(cfg, "sentinel_done") == []
    # the faked run never clears `forced`, so the harvesting tick starts tui again
    assert [r["job"] for r in _journal(cfg, "cadence_started")][:1] == ["tui"]


def test_exception_in_run_journals_cadence_failed_only(scan, monkeypatch):
    cw, ctx, pool, started = scan
    CAD.force(cw["cfg"], PROJECT, "tui")

    def busy(*a, **k):
        raise SN.Busy("held")
    monkeypatch.setattr(CAD, "run", busy)
    assert _tick(ctx, pool) == PROJECT
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [])
    Q._sentinel_step(ctx, pool, [])
    assert [r["job"] for r in _journal(cw["cfg"], "cadence_failed")] == ["tui"]
    assert _journal(cw["cfg"], "cadence_done") == []
    assert _journal(cw["cfg"], "sentinel_failed") == []


def test_campaigns_first_and_running_projects_skipped(scan):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")
    assert _tick(ctx, pool, [{"id": "G1", "state": "GATING"}]) is None
    with SN.run_lock(cfg, PROJECT):
        assert _tick(ctx, pool) is None
    ctx.stop.set()
    assert _tick(ctx, pool) is None
    ctx.stop.clear()
    assert _tick(ctx, pool) == PROJECT and started == [(PROJECT, "tui", "forced")]


def test_a_crash_left_inflight_is_consumed_before_due(scan, monkeypatch):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    sha = git.rev_parse(cw["root"])
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    _set_rows(cfg, tui={"inflight": {"merges": 0, "paths": [], "sha": sha, "forced": False},
                        "merges_since": 12})
    assert _tick(ctx, pool) is None, "the crash counts as a failed run at the base: RETRY_S"
    row = _row(cfg, "tui")
    assert "inflight" not in row and row["last_ok"] is None and row["last_run_sha"] == sha


def test_load_failure_journalled_once_and_skipped(scan, monkeypatch):
    cw, ctx, pool, started = scan

    def bad(c, p):
        raise ValueError("bad yaml at cadence[0]")
    monkeypatch.setattr(P, "project_config", bad)
    for _ in range(3):
        assert _tick(ctx, pool) is None
    rows = _journal(cw["cfg"], "cadence_failed")
    assert len(rows) == 1 and "bad yaml" in rows[0]["error"]


def test_a_cadence_project_skips_the_sentinel_clock(cw, monkeypatch):
    cfg = cw["cfg"]
    cfg["agentic"]["sentinel"] = {"interval_hours": 6}
    cw["pcfg"]["gates"] = [{"name": "full", "cmd": "true", "when": "close", "required": True,
                            "timeout_s": 30}]
    monkeypatch.setattr(SN, "projects", lambda c: [PROJECT])
    monkeypatch.setattr(Q, "registered_projects", lambda c: [])
    clock = []
    monkeypatch.setattr(SN, "time_due", lambda *a, **k: clock.append(a) or True)
    sentinel = []
    monkeypatch.setattr(SN, "run", lambda *a, **k: sentinel.append(a) or {"ok": True})
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event())
    pool = Q.StepPool()
    assert _tick(ctx, pool) is None and clock == [] and sentinel == []
    # a reuse-suspect trigger (SPEC-0359) still starts a sentinel run, without NW_ALL_TIERS
    SN._write(SN.state_path(cfg, PROJECT), {**SN.empty_state(), "reuses_since_green": 3})
    cw["pcfg"]["sentinel"] = {"enabled": True, "after_reuses": 3, "max_age_s": 86400}
    assert _tick(ctx, pool) == PROJECT and len(sentinel) == 1
    pool.shutdown()
    state = {"id": f"sentinel-{PROJECT}", "project": PROJECT,
             "repo": {"worktree": str(cw["root"])}}
    (cw["root"] / ".nw" / "project.yaml").write_text(
        (cw["root"] / ".nw" / "project.yaml").read_text()
        + "cadence:\n  - {name: tui, cmd: 'true', every_hours: 24}\n")
    assert G.all_tiers_env(cfg, state, header=True) == {}


def test_red_main_step_visits_a_cadence_project_without_sentinel_state(cw, monkeypatch):
    cfg = cw["cfg"]
    monkeypatch.setattr(Q, "registered_projects", lambda c: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda c: [])
    _commit(cw["root"], "broken.txt", "x\n", "break")
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert out["ok"] is False and RM.read(cfg, PROJECT)["open"]
    acts = []
    monkeypatch.setattr(Q, "_red_act", lambda ctx, pool, report, project, pcfg, red, action,
                        why, own: acts.append((project, action)))
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event(), progress=lambda: None,
                          hold_config=lambda project, error: False)    # not stale
    Q._red_main_step(ctx, Q.StepPool(), Q.TickReport(), own=True)
    assert acts == [(PROJECT, "open_fixforward")]
    # a project whose config fails to load is skipped
    monkeypatch.setattr(P, "project_config", lambda c, p: (_ for _ in ()).throw(ValueError("x")))
    acts.clear()
    Q._red_main_step(ctx, Q.StepPool(), Q.TickReport(), own=True)
    assert acts == []


# ---- CLI -------------------------------------------------------------------------------------

def _cli(cfg, monkeypatch, args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    return CliRunner().invoke(cli, args)


def test_cli_cadence_run_forces_with_and_without_a_runner(cw, monkeypatch):
    from nightwright.agentic import lease as L
    cfg = cw["cfg"]
    monkeypatch.setattr(L, "is_held", lambda c: False)
    r = _cli(cfg, monkeypatch, ["gate", "cadence", "run", "perf", "--project", PROJECT])
    assert r.exit_code == 0, r.output
    assert "no runner is up" in r.output and _row(cfg, "perf")["forced"] is True
    monkeypatch.setattr(L, "is_held", lambda c: True)
    r = _cli(cfg, monkeypatch, ["gate", "cadence", "run", "tui", "--project", PROJECT])
    assert r.exit_code == 0 and "queued" in r.output and _row(cfg, "tui")["forced"] is True
    r = _cli(cfg, monkeypatch, ["gate", "cadence", "run", "nope", "--project", PROJECT])
    assert r.exit_code == 2 and "no cadence job" in r.output
    monkeypatch.setattr(P, "find_project_for_cwd", lambda c, cwd=None: PROJECT)
    r = _cli(cfg, monkeypatch, ["gate", "cadence", "run", "perf"])
    assert r.exit_code == 0, r.output


def test_cli_status_running_column(cw, monkeypatch):
    cfg = cw["cfg"]
    CAD.ensure(cfg, PROJECT, project_cfg=cw["pcfg"])
    r = _cli(cfg, monkeypatch, ["gate", "cadence", "status", "--project", PROJECT, "--json"])
    assert {j["running"] for j in json.loads(r.output)["jobs"]} == {"no"}
    with SN.run_lock(cfg, PROJECT):
        r = _cli(cfg, monkeypatch, ["gate", "cadence", "status", "--project", PROJECT, "--json"])
    assert {j["running"] for j in json.loads(r.output)["jobs"]} == {"yes"}


# ---- SPEC-0633: red-waited class, force during a run, the cut -------------------------------

@pytest.mark.parametrize("source,enabled,expected", [
    (None, True, "bulk"), ("cadence:tui", True, "campaign"), ("cadence:perf", True, "bulk"),
    ("sentinel", True, "bulk"), ("cadence:tui", False, "bulk")])
def test_remote_header_class_per_cadence_source(cw, monkeypatch, source, enabled, expected):
    cfg = cw["cfg"]
    if source:
        RM.on_red(cfg, PROJECT, git.rev_parse(cw["root"]), ["t::a"], root=str(cw["root"]),
                  source=source)
    cfg["agentic"]["red_main"] = {"enabled": enabled}
    _worker(monkeypatch)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _slot("box"))
    classes = []

    def detached(worker, pcfg, state, c, seq, logs, stop=None, durable=None):
        head = RG._header(pcfg, state, c, seq, "j", "repo-000000000000", "0" * 40, "0" * 40,
                          [], 0)
        classes.append(head["payload"]["job_class"])
        return G.GateRun(seq=seq, ok=True, results=(), started_at="", duration_s=1.0,
                         worker=worker)
    monkeypatch.setattr(RG, "run_detached", detached)
    CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert classes == [expected]


def test_force_during_a_run_yields_one_follow_up_even_when_interrupted(cw):
    cfg, pcfg = cw["cfg"], cw["pcfg"]
    sha = git.rev_parse(cw["root"])
    pcfg["cadence"] = [_job("tui", every_n_merges=10)]
    CAD.ensure(cfg, PROJECT, project_cfg=pcfg, now=NOW)
    for end in ("finish", "abort"):
        CAD.begin(cfg, PROJECT, "tui", sha, now=NOW)
        CAD.force(cfg, PROJECT, "tui", now=NOW)
        CAD.force(cfg, PROJECT, "tui", now=NOW)
        if end == "finish":
            CAD.finish(cfg, PROJECT, "tui", True, sha, now=NOW)
        else:
            CAD.abort(cfg, PROJECT, "tui", now=NOW)
        assert _row(cfg, "tui")["forced"] is True
        assert CAD.pick(cfg, PROJECT, project_cfg=pcfg, base_sha=sha, now=NOW) \
            == ("tui", "forced")
        CAD.begin(cfg, PROJECT, "tui", sha, now=NOW)
        CAD.finish(cfg, PROJECT, "tui", True, sha, now=NOW)
        assert CAD.pick(cfg, PROJECT, project_cfg=pcfg, base_sha=sha, now=NOW) is None


def test_cut_local_cadence_run_keeps_forced_and_counters(cw, monkeypatch, tmp_path):
    cfg, pcfg = cw["cfg"], cw["pcfg"]
    started = tmp_path / "started"
    pcfg["cadence"] = [{"name": "tui", "cmd": f"echo x >> {started}; sleep 60",
                        "timeout_s": 90, "retries": 2, "every_n_merges": 10}]
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda cfg: [])
    CAD.force(cfg, PROJECT, "tui")
    before = _row(cfg, "tui")
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event())
    pool = Q.StepPool()
    try:
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        assert waits.until(started.exists)
        pool.sentinel_cut.set()
        out = pool.sentinel[1].result(timeout=20)
    finally:
        ctx.stop.set()
        pool.end(timeout=5)
    assert out["interrupted"] is True
    assert len(started.read_text().splitlines()) == 1
    row = _row(cfg, "tui")
    assert row["forced"] is True and "inflight" not in row
    assert row["merges_since"] == before["merges_since"]
    assert row.get("last_run_at") == before.get("last_run_at")


def test_cut_reaches_a_remote_cadence_run_started_by_the_scan(cw, monkeypatch):
    cfg, pcfg = cw["cfg"], cw["pcfg"]
    pcfg["cadence"] = [_job("tui", every_n_merges=10)]
    _worker(monkeypatch)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _slot("box"))
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda cfg: [])
    entered = threading.Event()

    def detached(worker, pc, state, c, seq, logs,
                 stop=None, durable=None):      # a job pending in Slurm
        entered.set()
        stopped = waits.until(stop.is_set, timeout=10)
        return G.GateRun(seq=seq, ok=False, results=(), started_at="", duration_s=1.0,
                         worker=worker, interrupted=stopped)
    monkeypatch.setattr(RG, "run_detached", detached)
    CAD.ensure(cfg, PROJECT, project_cfg=pcfg)
    CAD.record_merge(cfg, PROJECT, git.rev_parse(cw["root"]), ["a.txt"], project_cfg=pcfg)
    CAD.force(cfg, PROJECT, "tui")
    before = _row(cfg, "tui")
    assert before["merges_since"] == 1
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event())
    pool = Q.StepPool()
    try:
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        assert waits.until(entered.is_set)
        pool.sentinel_cut.set()
        out = pool.sentinel[1].result(timeout=30)
    finally:
        ctx.stop.set()
        pool.end(timeout=5)
    assert out["interrupted"] is True
    row = _row(cfg, "tui")
    assert row["forced"] is True and "inflight" not in row
    assert row["merges_since"] == 1 and row.get("last_run_at") == before.get("last_run_at")


# ---- SPEC-0679: the manual sentinel run ends a cadence red ----------------------------------

def _open_red(cw, source="cadence:tui"):
    return RM.on_red(cw["cfg"], PROJECT, git.rev_parse(cw["root"]), ["t::a"],
                     root=str(cw["root"]), source=source)


def _manual(cw, monkeypatch, *extra):
    return _cli(cw["cfg"], monkeypatch,
                ["queue", "sentinel", "run", "--project", PROJECT, *extra])


def _no_job(monkeypatch):
    ran = []
    monkeypatch.setattr(CAD, "run_held", lambda *a, **k: ran.append(a))
    return ran


@pytest.mark.parametrize("as_json", [False, True])
def test_manual_run_green_job_closes_a_cadence_episode(cw, monkeypatch, as_json):
    cfg = cw["cfg"]
    _open_red(cw)
    RM.escalate(cfg, PROJECT, "stuck")
    assert len(ESC.list_all(cfg, "open")) == 1
    r = _manual(cw, monkeypatch, *(["--json"] if as_json else []))
    assert r.exit_code == 0, r.output
    sha = git.rev_parse(cw["root"])
    assert not RM.read(cfg, PROJECT)["open"] and ESC.list_all(cfg, "open") == []
    (cleared,) = _events(cfg, "red_main_cleared")
    assert cleared["data"]["source"] == "cadence:tui" and cleared["data"]["sha"] == sha
    (ev,) = _events(cfg, "cadence")
    assert ev["data"]["reason"] == "manual" and ev["data"]["ok"] is True
    if as_json:
        out = json.loads(r.output)
        assert out["schema"] == "nw.queue.sentinel.v1" and out["red_episode"] is None
        job = out["episode_job"]
        assert set(job) == {"episode", "job", "ok", "sha", "interrupted", "error", "failing",
                            "logs"}
        assert (job["episode"], job["job"], job["ok"], job["sha"]) == (1, "tui", True, sha)
        assert job["logs"] and job["interrupted"] is False and job["error"] is None
    else:
        assert ("cadence job tui (episode 1): green, episode closed; held merges are released"
                in r.output), r.output


@pytest.mark.parametrize("case", ["red", "remote", "prepare", "unconfigured"])
def test_manual_run_job_not_green_keeps_the_episode(cw, monkeypatch, case):
    cfg = cw["cfg"]
    name = "gone" if case == "unconfigured" else "tui"
    _open_red(cw, f"cadence:{name}")
    if case == "red":
        cw["pcfg"]["cadence"][0] = _job("tui", cmd="false")
        want = "red, episode stays open: tui"
    elif case == "remote":
        _worker(monkeypatch)
        monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
        monkeypatch.setattr(gate_slots, "acquire", _slot("box"))

        def detached(worker, pcfg, state, c, seq, logs, stop=None, durable=None):
            if pcfg["gates"][0]["name"] == "tui":
                raise RG.RemoteFailure("transport", "ssh died")
            # SPEC-0847: a run with no gate result is not green
            green = G.GateResult("g0", True, True, 0, False, 1.0, "g0.log", "")
            return G.GateRun(seq=seq, ok=True, results=(green,), started_at="", duration_s=1.0,
                             worker=worker)
        monkeypatch.setattr(RG, "run_detached", detached)
        want = "not finished, episode stays open: remote cadence run on box failed"
    elif case == "prepare":
        real, calls = SN._prepare_worktree, []

        def second_fails(*a):
            calls.append(a)
            if len(calls) > 1:
                raise git.GitError(["git", "fetch"], 1, "offline")
            return real(*a)
        monkeypatch.setattr(SN, "_prepare_worktree", second_fails)
        want = "not finished, episode stays open: GitError"
    else:
        want = f"not configured, episode stays open; nw queue sentinel clear --project {PROJECT}"
    r = _manual(cw, monkeypatch)
    assert r.exit_code == 1, r.output
    assert f"sentinel {PROJECT} at " in r.output and ": green" in r.output
    assert f"cadence job {name} (episode 1): {want}" in r.output, r.output
    assert "is open (source" not in r.output and "held merges" not in r.output
    rec = RM.read(cfg, PROJECT)
    assert rec["open"] and rec["episode"] == 1 and _events(cfg, "red_main_cleared") == []


def test_manual_run_job_that_cannot_start_reports_empty_values(cw, monkeypatch):
    _open_red(cw, "cadence:gone")
    r = _manual(cw, monkeypatch, "--json")
    assert r.exit_code == 1, r.output
    out = json.loads(r.output)
    job = out["episode_job"]
    assert out["ok"] is True and out["red_episode"] == {"episode": 1, "source": "cadence:gone"}
    assert job["ok"] is None and job["sha"] is None and job["interrupted"] is False
    assert job["failing"] == [] and job["logs"] == [] and "no cadence job" in job["error"]


def test_manual_run_red_close_gates_green_job(cw, monkeypatch):
    cfg = cw["cfg"]
    _open_red(cw)
    cw["pcfg"]["gates"][0]["cmd"] = "false"
    r = _manual(cw, monkeypatch)
    assert r.exit_code == 1, r.output
    rec = RM.read(cfg, PROJECT)
    assert rec["open"] and rec["episode"] == 2 and rec["source"] == "sentinel"
    assert "cadence job tui (episode 1): green, episode closed" in r.output
    assert "red episode 2 is open (source sentinel)" in r.output
    assert "held merges" not in r.output


def test_manual_run_names_the_promoted_episode_and_does_not_run_it(cw, monkeypatch):
    cfg = cw["cfg"]
    _open_red(cw)
    _open_red(cw, "cadence:perf")               # deferred behind tui
    r = _manual(cw, monkeypatch)
    assert r.exit_code == 1, r.output
    assert "cadence job tui (episode 1): green, episode closed" in r.output
    assert "red episode 2 is open (source cadence:perf)" in r.output
    assert "held merges" not in r.output
    assert [e["data"]["job"] for e in _events(cfg, "cadence")] == ["tui"]
    assert _row(cfg, "perf")["forced"] is True and _row(cfg, "perf")["last_run_at"] is None


@pytest.mark.parametrize("source", ["cadence:tui", "sentinel"])
def test_manual_run_failed_close_write_keeps_the_episode(cw, monkeypatch, source):
    cfg = cw["cfg"]
    _open_red(cw, source)
    real = RM.on_green

    def failing_write(c, p, sha, **kw):
        if kw["source"] == source:
            raise OSError("disk full")
        return real(c, p, sha, **kw)
    monkeypatch.setattr(RM, "on_green", failing_write)
    r = _manual(cw, monkeypatch)
    assert r.exit_code == 1, r.output
    assert RM.read(cfg, PROJECT)["open"]
    assert any("disk full" in str(x.get("error")) for x in _journal(cfg, "red_main_failed"))
    if source == "sentinel":
        assert "cadence job" not in r.output
        assert "red episode 1 is open (source sentinel)" in r.output
    else:
        assert ("cadence job tui (episode 1): green, but the episode stays open; see the "
                "red_main_failed journal entry") in r.output, r.output


@pytest.mark.parametrize("pending", [False, True])
def test_manual_run_sentinel_episode(cw, monkeypatch, pending):
    cfg = cw["cfg"]
    _open_red(cw, "sentinel")
    if pending:
        _open_red(cw)                           # deferred behind the sentinel episode
    r = _manual(cw, monkeypatch, "--json")
    assert r.exit_code == 0, r.output
    out = json.loads(r.output)
    assert out["red_episode"] is None and not RM.read(cfg, PROJECT)["open"]
    if pending:
        job = out["episode_job"]
        assert (job["episode"], job["job"], job["ok"]) == (2, "tui", True)
        assert len(_events(cfg, "red_main_cleared")) == 2
    else:
        assert out["episode_job"] is None and _events(cfg, "cadence") == []


def test_manual_run_interrupted_close_run_runs_no_job(cw, monkeypatch):
    cfg = cw["cfg"]
    _open_red(cw)
    ran = _no_job(monkeypatch)
    monkeypatch.setattr(gate_slots, "acquire", _slot(None, interrupted=True))
    r = _manual(cw, monkeypatch)
    assert r.exit_code == 1 and ran == [], r.output
    assert "red episode 1 is open (source cadence:tui)" in r.output


def test_manual_run_with_red_main_off_runs_no_job(cw, monkeypatch):
    cfg = cw["cfg"]
    _open_red(cw)
    cfg["agentic"]["red_main"] = {"enabled": False}
    ran = _no_job(monkeypatch)
    r = _manual(cw, monkeypatch, "--json")
    assert r.exit_code == 0 and ran == [], r.output
    out = json.loads(r.output)
    assert out["episode_job"] is None and out["red_episode"] is None


def test_sentinel_run_without_confirm_or_with_stop_set_runs_no_job(cw, monkeypatch):
    cfg = cw["cfg"]
    _open_red(cw)
    ran = _no_job(monkeypatch)
    out = SN.run(cfg, PROJECT, project_cfg=cw["pcfg"])           # the runner's call
    assert out["ok"] is True and "episode_job" not in out and "red_episode" not in out
    stop = threading.Event()
    out = SN.run(cfg, PROJECT, project_cfg=cw["pcfg"], stop=stop, confirm_episode=True,
                 _hooks={"before_settle": stop.set})
    assert out["episode_job"] is None and ran == []
    assert out["red_episode"] == {"episode": 1, "source": "cadence:tui"}


@pytest.mark.parametrize("as_json", [False, True])
def test_manual_run_interrupted_job_keeps_the_episode(cw, monkeypatch, as_json):
    cfg = cw["cfg"]
    _open_red(cw)
    slots = iter([_slot(None), _slot(None, interrupted=True)])   # close run, then the job
    monkeypatch.setattr(gate_slots, "acquire", lambda *a, **k: next(slots)(*a, **k))
    r = _manual(cw, monkeypatch, *(["--json"] if as_json else []))
    assert r.exit_code == 1, r.output
    if as_json:
        out = json.loads(r.output)
        assert out["ok"] is True and out["episode_job"]["interrupted"] is True
        assert out["episode_job"]["ok"] is None
    else:
        assert ("cadence job tui (episode 1): not finished, episode stays open: interrupted"
                in r.output), r.output
    assert RM.read(cfg, PROJECT)["open"] and "inflight" not in _row(cfg, "tui")


def test_manual_run_passes_stop_and_cut_to_the_job(cw, monkeypatch):
    from nightwright.agentic import scoped_signals as SS
    cfg = cw["cfg"]
    _open_red(cw)
    made, got = [], []
    real = SS.stop_on_signals

    @contextlib.contextmanager
    def capture():
        with real() as stop:
            made.append(stop)
            yield stop

    def job(*a, **k):
        got.append(k)
        return {"ok": False, "sha": "s", "interrupted": False, "error": None, "failing": [],
                "logs": []}
    monkeypatch.setattr(SS, "stop_on_signals", capture)
    monkeypatch.setattr(CAD, "run_held", job)
    _manual(cw, monkeypatch)
    (stop,) = made                              # the CLI's one event serves as both
    assert got[0]["stop"] is stop and got[0]["cut"] is stop
    stop, cut = threading.Event(), threading.Event()            # distinct: not swapped
    SN.run(cfg, PROJECT, project_cfg=cw["pcfg"], stop=stop, cut=cut, confirm_episode=True)
    assert got[1]["stop"] is stop and got[1]["cut"] is cut


def test_help_and_conduct_rows_describe_the_cadence_job(cw, monkeypatch):
    r = _cli(cw["cfg"], monkeypatch, ["queue", "sentinel", "run", "--help"])
    assert r.exit_code == 0, r.output
    text = " ".join(r.output.split())                           # click wraps the help
    assert "When a red episode opened by a cadence job is open, also run that job" in text
    skill = Path(__file__).resolve().parent.parent / "skills" / "nw-conduct" / "SKILL.md"
    rows = skill.read_text(encoding="utf-8").splitlines()
    for rule in ("`red_main_fix_opened`, `red_main_cleared`", "`close_held`"):
        (row,) = [x for x in rows if x.startswith(f"| {rule} |")]
        assert "a green run of the episode's source" in row, rule
        assert "`nw queue sentinel run --project <P>`" in row, rule


def test_manual_run_holds_one_lock_across_both_runs(cw, monkeypatch):
    cfg = cw["cfg"]
    _open_red(cw)
    log, running = [], []
    real_lock, real_job, real_gate = SN.run_lock, CAD.run_held, G.run_gate_with_retries

    @contextlib.contextmanager
    def counted(*a, **k):
        with real_lock(*a, **k):                # a Busy attempt is not an acquisition
            log.append("acquire")
            try:
                yield
            finally:
                log.append("release")

    def job(*a, **k):
        log.append("job")
        out = real_job(*a, **k)
        log.append("job done")
        return out

    def gate(spec, *a, **k):
        if spec["name"] == "tui":
            running.append(SN.running(cfg, PROJECT))
        return real_gate(spec, *a, **k)
    monkeypatch.setattr(SN, "run_lock", counted)
    monkeypatch.setattr(CAD, "run_held", job)
    monkeypatch.setattr(G, "run_gate_with_retries", gate)
    r = _manual(cw, monkeypatch)
    assert r.exit_code == 0, r.output
    assert log == ["acquire", "job", "job done", "release"] and running == [True]


# ---- SPEC-0680: a job a red episode waits on is not starved --------------------------------

def _open_episode(cw, job):
    RM.on_red(cw["cfg"], PROJECT, git.rev_parse(cw["root"]), ["t::a"], root=str(cw["root"]),
              source=f"cadence:{job}")


def _waiter(cfg):
    marker = gate_slots.slots_dir(cfg) / "waiting-X.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"campaign": "X", "pid": os.getpid(), "since": "now"}))


def _at(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()


def test_awaited_job_starts_past_waiters_and_an_earlier_forced_job(scan):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    CAD.force(cfg, PROJECT, "tui")
    CAD.force(cfg, PROJECT, "perf")
    _waiter(cfg)
    assert _tick(ctx, pool) is None                         # no open episode
    _open_episode(cw, "perf")
    cfg["agentic"]["red_main"] = {"enabled": False}
    assert _tick(ctx, pool, [{"id": "G1", "state": "GATING"}]) is None and started == []
    cfg["agentic"]["red_main"] = {"enabled": True}
    assert _tick(ctx, pool, [{"id": "G1", "state": "GATING"}]) == PROJECT
    assert started == [(PROJECT, "perf", "forced")]
    (ev,) = _journal(cfg, "cadence_started")
    assert ev["awaited"] is True
    assert CAD.pick(cfg, PROJECT, project_cfg=cw["pcfg"], only="perf")[0] == "perf"


@pytest.mark.parametrize("moved", [False, True])
def test_a_failed_awaited_job_is_retried_after_five_minutes(scan, monkeypatch, moved):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    sha = "a" * 40 if moved else git.rev_parse(cw["root"])
    head = git.rev_parse(cw["root"])
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    _set_rows(cfg, tui={"last_run_at": _at(NOW - 100), "last_run_sha": sha, "last_ok": None,
                        "merges_since": 12, "seeded_at": _at(NOW - 100 * H)})
    _open_episode(cw, "tui")
    assert _tick(ctx, pool) is None and started == []
    row = next(r for r in CAD.status_rows(cfg, PROJECT, project_cfg=cw["pcfg"], base_sha=head,
                                          now=NOW) if r["name"] == "tui")
    assert row["due"] is None
    assert CAD._ts(row["next"].removeprefix("at ")) == NOW - 100 + SN.AWAITED_RETRY_S
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + 201)
    assert _tick(ctx, pool) == PROJECT and started == [(PROJECT, "tui", "retry")]
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    CAD.force(cfg, PROJECT, "tui")                          # a fix merge: at once
    assert _tick(ctx, pool) == PROJECT and started[-1] == (PROJECT, "tui", "forced")


def test_a_crash_left_awaited_job_waits_five_minutes_from_the_reconcile(scan, monkeypatch):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    sha = git.rev_parse(cw["root"])
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    _set_rows(cfg, tui={"inflight": {"merges": 0, "paths": [], "sha": sha, "forced": True}})
    _open_episode(cw, "tui")
    _waiter(cfg)
    assert _tick(ctx, pool) is None
    row = _row(cfg, "tui")
    assert "inflight" not in row and row["last_ok"] is None and row["last_run_at"]
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + 299)
    assert _tick(ctx, pool) is None and started == []
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + 301)
    assert _tick(ctx, pool) == PROJECT and started == [(PROJECT, "tui", "retry")]


def test_a_routine_job_of_the_same_project_is_cut_for_the_awaited_one(cw, monkeypatch,
                                                                      tmp_path):
    cfg, pcfg = cw["cfg"], cw["pcfg"]
    started = tmp_path / "started"
    pcfg["cadence"] = [{"name": "tui", "cmd": f"echo x >> {started}; sleep 60",
                        "timeout_s": 90, "every_n_merges": 10},
                       _job("perf", every_n_merges=10)]
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda cfg: [])
    CAD.force(cfg, PROJECT, "tui")
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event())
    pool = Q.StepPool()
    try:
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        assert waits.until(started.exists)
        _open_episode(cw, "perf")
        CAD.force(cfg, PROJECT, "perf")
        CAD.force(cfg, PROJECT, "tui")          # due but for its `inflight`
        before = CAD.state_path(cfg, PROJECT).read_bytes()
        assert Q._awaited_start(ctx, pool)[:2] == (PROJECT, "perf")
        assert CAD.awaited_due(cfg, PROJECT, "tui", project_cfg=pcfg, base_sha="x") is None
        assert CAD.state_path(cfg, PROJECT).read_bytes() == before
        assert "inflight" in _row(cfg, "tui")
        assert Q._sentinel_step(ctx, pool, []) is None
        assert pool.sentinel[1].result(timeout=20)["interrupted"] is True
        (cut,) = _journal(cfg, "sentinel_cut")
        assert (cut["job"], cut["for_project"], cut["for_job"]) == ("tui", PROJECT, "perf")
        assert _row(cfg, "tui")["forced"] is True and "inflight" not in _row(cfg, "tui")
        assert Q._sentinel_step(ctx, pool, []) == PROJECT and pool.sentinel[2] == "perf"
        assert pool.sentinel[1].result(timeout=30)["ok"] is True
    finally:
        ctx.stop.set()
        pool.end(timeout=5)


def test_an_awaited_job_that_fails_to_prepare_is_recorded_and_held(cw, monkeypatch):
    cfg, pcfg = cw["cfg"], cw["pcfg"]
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda cfg: [])
    clock = time.time                   # the run stamps its row from the real clock

    def boom(*a):
        raise git.GitError(["git", "fetch"], 1, "offline")
    monkeypatch.setattr(SN, "_prepare_worktree", boom)
    _open_episode(cw, "tui")
    CAD.force(cfg, PROJECT, "tui")
    stopped = threading.Event()
    stopped.set()
    with pytest.raises(git.GitError):
        CAD.run(cfg, PROJECT, "tui", project_cfg=pcfg, stop=stopped)
    assert _row(cfg, "tui")["forced"] is True and _row(cfg, "tui")["last_run_at"] is None

    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event())
    pool = Q.StepPool()
    gate = threading.Event()
    try:
        assert _tick(ctx, pool) == PROJECT
        row = _row(cfg, "tui")
        assert row["forced"] is False and row["last_ok"] is None and "offline" in row["last_error"]
        assert row["last_run_at"] and row["last_run_sha"] is None
        assert _tick(ctx, pool) is None
        cut = pool.sentinel_cut = threading.Event()
        pool.sentinel = ("aaa", pool.submit(gate.wait))     # a routine flight
        assert Q._sentinel_step(ctx, pool, []) is None and not cut.is_set()
        monkeypatch.setattr(CAD.time, "time", lambda: clock() + 301)
        assert Q._sentinel_step(ctx, pool, []) is None and cut.is_set()
    finally:
        gate.set()
        pool.shutdown()


@pytest.mark.parametrize("source,priority", [(None, None), ("tui", 1), ("perf", None)])
def test_cadence_slot_priority(cw, monkeypatch, source, priority):
    if source:
        _open_episode(cw, source)
    acq = _slot(None, interrupted=True)
    monkeypatch.setattr(gate_slots, "acquire", acq)
    CAD.run(cw["cfg"], PROJECT, "tui", project_cfg=cw["pcfg"], now=NOW)
    assert acq.calls[-1][1]["priority"] == priority


def test_a_routine_flight_holding_the_lock_is_cut_for_the_same_projects_sentinel(
        cw, monkeypatch, tmp_path):
    cfg, pcfg = cw["cfg"], cw["pcfg"]
    started = tmp_path / "started"
    pcfg["cadence"] = [{"name": "tui", "cmd": f"echo x >> {started}; sleep 60",
                        "timeout_s": 90, "every_n_merges": 10}]
    pcfg["sentinel"] = {"enabled": True, "after_reuses": 3, "max_age_s": 86400}
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    sentinel = []
    monkeypatch.setattr(SN, "run", lambda cfg, p, **kw: sentinel.append(p) or {"ok": True})
    CAD.force(cfg, PROJECT, "tui")
    ctx = SimpleNamespace(cfg=cfg, stop=threading.Event())
    pool = Q.StepPool()
    try:
        assert Q._sentinel_step(ctx, pool, []) == PROJECT and pool.sentinel[2] == "tui"
        assert waits.until(started.exists) and SN.running(cfg, PROJECT)
        SN._write(SN.state_path(cfg, PROJECT), {**SN.empty_state(), "reuses_since_green": 3})
        RM.on_red(cfg, PROJECT, git.rev_parse(cw["root"]), ["t::a"], root=str(cw["root"]))
        assert Q._sentinel_step(ctx, pool, []) is None
        assert pool.sentinel[1].result(timeout=20)["interrupted"] is True
        (cut,) = _journal(cfg, "sentinel_cut")
        assert (cut["job"], cut["for_project"], cut["for_job"]) == ("tui", PROJECT, None)
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        pool.sentinel[1].result()
        assert sentinel == [PROJECT]
    finally:
        ctx.stop.set()
        pool.end(timeout=5)


def test_a_red_awaited_job_still_waits_the_hour_at_an_unmoved_base(scan, monkeypatch):
    cw, ctx, pool, started = scan
    cfg = cw["cfg"]
    monkeypatch.setattr(CAD.time, "time", lambda: NOW)
    _set_rows(cfg, tui={"last_run_at": _at(NOW), "last_run_sha": git.rev_parse(cw["root"]),
                        "last_ok": False})
    _open_episode(cw, "tui")
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + SN.AWAITED_RETRY_S + 1)
    assert _tick(ctx, pool) is None and started == []
    monkeypatch.setattr(CAD.time, "time", lambda: NOW + SN.RETRY_S + 1)
    assert _tick(ctx, pool) == PROJECT and started == [(PROJECT, "tui", "retry")]


def test_an_unwritable_state_keeps_the_preparation_error(cw, monkeypatch):
    cfg = cw["cfg"]

    def boom(*a):
        raise git.GitError(["git", "fetch"], 1, "offline")

    def unwritable(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(SN, "_prepare_worktree", boom)
    monkeypatch.setattr(CAD, "fail_unstarted", unwritable)
    _open_episode(cw, "tui")
    with pytest.raises(git.GitError):
        CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"])
    (row,) = _journal(cfg, "cadence_unreadable")
    assert "disk full" in row["error"]


# ---- SPEC-0686: the start time of a re-check -----------------------------------------------

@pytest.mark.parametrize("ending", ["green", "red", "interrupt", "failure", "raise", "detached"])
def test_a_recheck_run_records_its_start_and_removes_it_unless_detached(cw, monkeypatch, ending):
    cfg = cw["cfg"]
    sha = git.rev_parse(cw["root"])
    _open_red(cw)
    RM.record_merge(cfg, {"id": "FIX-1", "project": PROJECT, "kind": "fixforward"}, sha,
                    project_cfg=cw["pcfg"])
    assert RM.status(cfg, PROJECT)["recheck"] == {"job": "tui", "sha": None, "started_at": None}
    during = []

    def result():
        during.append(RM.status(cfg, PROJECT)["recheck"])
        if ending == "failure":
            raise RG.RemoteFailure("run", "boom")
        if ending == "raise":
            raise RuntimeError("boom")
        if ending == "detached":
            raise RG.Detached()
        ok = ending == "green"
        return G.GateResult(name="tui", required=True, ok=ok, exit_code=0 if ok else 1,
                            timed_out=False, duration_s=1.0, log="001-tui.log", tail="",
                            interrupted=ending == "interrupt")

    if ending in ("failure", "detached"):
        _worker(monkeypatch)
        monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
        monkeypatch.setattr(gate_slots, "acquire", _slot("box"))
        monkeypatch.setattr(RG, "run_detached", lambda *a, **k: result())
    else:
        monkeypatch.setattr(G, "run_gate_with_retries", lambda *a, **k: result())
    if ending == "detached":
        with pytest.raises(RG.Detached):
            CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"])
    else:
        CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"])
    (seen,) = during
    assert seen["job"] == "tui" and seen["sha"] == sha and seen["started_at"]
    rec = RM.read(cfg, PROJECT)
    assert ("recheck" in rec) is (ending == "detached")
    if ending in ("green", "red"):
        assert RM.recheck(rec) is None
    else:
        assert RM.recheck(rec)["started_at"] == (seen["started_at"] if ending == "detached"
                                                 else None)


def _recheck_started(cw):
    """An open cadence:tui episode with a fix merged at HEAD and a re-check recorded as started."""
    cfg = cw["cfg"]
    sha = git.rev_parse(cw["root"])
    _open_red(cw)
    RM.record_merge(cfg, {"id": "FIX-1", "project": PROJECT, "kind": "fixforward"}, sha,
                    project_cfg=cw["pcfg"])
    RM.recheck_started(cfg, PROJECT, "cadence:tui", sha, "2026-11-09T12:01:00+00:00",
                       root=str(cw["root"]))
    assert "recheck" in RM.read(cfg, PROJECT)
    return sha


@pytest.mark.parametrize("ending", ["failure", "interrupt"])
def test_an_adopted_recheck_run_removes_its_start_time(cw, monkeypatch, tmp_path, ending):
    cfg = cw["cfg"]
    sha = _recheck_started(cw)
    rec = {"campaign": CAD.campaign_id(PROJECT, "tui"), "job_id": "j1", "worker": "box",
           "project": PROJECT, "job": "tui", "sha": sha, "seq_or_run": 1, "reason": None,
           "logs_dir": str(tmp_path / "logs"), "gate_defs": [P.cadence_gate(_job("tui"))],
           "started_at": "2026-11-09T12:01:00+00:00"}

    def adopted(*a, **k):
        if ending == "failure":
            raise RG.RemoteFailure("lost", "gone")
        return G.GateRun(1, False, (), "", 0.0, interrupted=True)
    monkeypatch.setattr(RG, "adopt_standalone", adopted)
    out = CAD.adopt(cfg, rec)
    assert out["ok"] is None and out["interrupted"] is (ending == "interrupt")
    red = RM.read(cfg, PROJECT)
    assert red["open"] and "recheck" not in red


def test_a_stale_red_run_is_not_reported_as_deferred(cw, monkeypatch):
    """The merge closes the episode while the run of older code is still going, and a later
    episode of another source is the record by the time it ends red."""
    cfg, root = cw["cfg"], cw["root"]
    old = git.rev_parse(root)
    _open_red(cw)

    def run(gate, *a, **k):
        merged = _commit(root, "fix.txt", "fixed\n", "fix")
        green = G.GateResult(name="tui", required=True, ok=True, exit_code=0, timed_out=False,
                             duration_s=1.0, log="gates/001-tui.log", tail="", cmd=gate["cmd"])
        got = RM.record_merge(
            cfg, {"id": "FIX-1", "project": PROJECT, "kind": "fixforward"}, merged,
            gate_run=G.GateRun(1, True, (green,), "", 1.0, head=merged), project_cfg=cw["pcfg"])
        assert got["closed"], got
        RM.on_red(cfg, PROJECT, merged, ["t::b"], root=str(root))
        RM.clear(cfg, PROJECT)
        return G.GateResult(name="tui", required=True, ok=False, exit_code=1, timed_out=False,
                            duration_s=1.0, log="001-tui.log", tail="")
    monkeypatch.setattr(G, "run_gate_with_retries", run)
    out = CAD.run(cfg, PROJECT, "tui", project_cfg=cw["pcfg"])
    assert out["sha"] == old and out["ok"] is False and out["deferred"] is False
    rec = RM.read(cfg, PROJECT)
    assert not rec["open"] and rec["source"] == "sentinel"
    assert [r["sha"] for r in _journal(cfg, "red_stale")] == [old]


# ---- SPEC-0708: a commit made outside the queue gets the red job re-run ---------------------

def test_an_outside_commit_during_a_red_episode_runs_the_job_once_per_newest_tip(cw, monkeypatch,
                                                                                tmp_path):
    cfg, pcfg, root = cw["cfg"], cw["pcfg"], cw["root"]
    shas, go = tmp_path / "shas", tmp_path / "go"
    pcfg["cadence"] = [{"name": "tui", "timeout_s": 90, "every_n_merges": 100, "cmd":
                        f"git rev-parse HEAD >> {shas}; "
                        f"while [ ! -e {go} ]; do sleep 0.05; done; false"}]
    monkeypatch.setattr(Q, "registered_projects", lambda cfg: [PROJECT])
    monkeypatch.setattr(SN, "projects", lambda cfg: [])

    def commit(msg):
        git.git(root, "commit", "-q", "--allow-empty", "-m", msg)
        return git.rev_parse(root)
    tested = git.rev_parse(root)
    _set_rows(cfg, tui={"last_run_at": _at(CAD.time.time()), "last_run_sha": tested,
                        "last_ok": False})
    ctx, pool = SimpleNamespace(cfg=cfg, stop=threading.Event()), Q.StepPool()
    try:
        commit("no episode: the job keeps its schedule")
        assert Q._sentinel_step(ctx, pool, []) is None
        RM.on_red(cfg, PROJECT, tested, ["t::a"], root=str(root), source="cadence:tui")
        first = git.rev_parse(root)
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        assert waits.until(shas.exists)
        commit("two more")
        newest = commit("while it runs")
        assert Q._sentinel_step(ctx, pool, []) is None, "one at a time"
        go.touch()
        pool.sentinel[1].result(timeout=30)
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        pool.sentinel[1].result(timeout=30)
        assert Q._sentinel_step(ctx, pool, []) is None, "red at the tip: the hour's retry"
        assert list(dict.fromkeys(shas.read_text().split())) == [first, newest]
        reasons = [r.get("reason") for r in _journal(cfg, "cadence_started")]
        assert reasons == ["base_moved"] * 2
    finally:
        ctx.stop.set()
        go.touch()
        pool.end(timeout=5)
