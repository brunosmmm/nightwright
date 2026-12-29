"""SPEC-0884: what a run and this machine use, read from kernel files. Fake cgroup and `/proc`
directories, except the `real` tests, which start scopes in the user's systemd manager (skipped
without one and cgroup v2) and never allocate more than 300 MB."""
import datetime as dt
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner
from crontab_stub import Crontab
from waits import join, until

from nightwright.agentic import data_usage as DU
from nightwright.agentic import executor_slurm as ES
from nightwright.agentic import gate_cgroup as GC
from nightwright.agentic import gate_resources as GR
from nightwright.agentic import gate_stats as GS
from nightwright.agentic import gates as G
from nightwright.agentic import local_memory as LM
from nightwright.agentic import machine_history as MH
from nightwright.agentic import oom_notes
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import resource_meter as RSM
from nightwright.agentic import runner as R
from nightwright.agentic import runproc as RP
from nightwright.agentic import runs as RN
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import worker_samples as WS
from nightwright.cli import cli

pytestmark = pytest.mark.fast

MIB = 2**20
NOW = dt.datetime(2026, 12, 29, 12, 0).astimezone()


def pressure(avg60=0.0, total=0):
    return (f"some avg10=0.00 avg60={avg60:.2f} avg300=0.00 total={total}\n"
            f"full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")


def cgroup(d, *, peak=200 * MIB, usec=3_500_000, read=10 * MIB, written=4 * MIB,
           stall=1_500_000, kills=0, omit=()):
    d.mkdir(parents=True, exist_ok=True)
    files = {"memory.peak": f"{peak}\n", "cpu.stat": f"usage_usec {usec}\nuser_usec 1\n",
             "io.stat": f"8:0 rbytes={read} wbytes={written} rios=1 wios=1\n",
             "memory.events": f"low 0\noom 0\noom_kill {kills}\n",
             "cpu.pressure": pressure(total=stall), "memory.pressure": pressure(total=2 * stall),
             "io.pressure": pressure(total=3 * stall)}
    for name, text in files.items():
        (d / name).unlink(missing_ok=True)
        if name not in omit:
            (d / name).write_text(text)
    return d


FULL = {"max_rss_mb": 200.0, "cpu_s": 3.5, "disk_read_mb": 10.0, "disk_write_mb": 4.0,
        "stall_s": {"cpu": 1.5, "memory": 3.0, "io": 4.5}, "oom_kills": 0}


def machine(proc, *, available=4096, busy=100, idle=900, stall=0, avg=(0, 0, 0), omit=()):
    (proc / "pressure").mkdir(parents=True, exist_ok=True)
    files = {"meminfo": f"MemTotal: 16000000 kB\nMemAvailable: {available * 1024} kB\n",
             "stat": f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0 1 1 1 1\n",
             **{f"pressure/{n}": pressure(a, stall)
                for n, a in zip(("cpu", "memory", "io"), avg)}}
    for name, text in files.items():
        (proc / name).unlink(missing_ok=True)
        if name not in omit:
            (proc / name).write_text(text)
    return proc


@pytest.fixture
def proc(tmp_path, monkeypatch):
    monkeypatch.setattr(RSM, "PROC", str(machine(tmp_path / "proc")))
    return tmp_path / "proc"


@pytest.fixture(autouse=True)
def _outside_a_slurm_job(monkeypatch):
    """The gates run this file on a worker inside a Slurm job, where a gate is measured on the
    job's own cgroup (SPEC-0514); a test that needs a job sets `SLURM_JOB_ID` itself."""
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv(LM.OFF_ENV, raising=False)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    monkeypatch.setattr(LM, "_probed", {})


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "data" / "agentic").mkdir(parents=True)
    return {"data_dir": str(tmp_path / "data"), "cache_dir": str(tmp_path / "cache"),
            "agentic": {}}


def request(tmp_path, name="run", **kw):
    run_dir = tmp_path / "c" / "runs" / name
    run_dir.mkdir(parents=True, exist_ok=True)
    return R.RunRequest(persona="implementer", prompt="p", cwd=tmp_path, run_dir=run_dir,
                        model="m", system_append="", effort=None, max_budget_usd=1.0, timeout_s=60,
                        permission_mode="default", read_only=False, allowed_tools=(), add_dirs=(),
                        json_schema=None, env={}, **kw)


# ---- the readers ---------------------------------------------------------------------------------

def test_every_key_is_read(tmp_path):
    assert RSM.read_cgroup(cgroup(tmp_path / "g")) == FULL


@pytest.mark.parametrize("name,gone", [
    ("memory.peak", ["max_rss_mb"]), ("cpu.stat", ["cpu_s"]),
    ("io.stat", ["disk_read_mb", "disk_write_mb"]), ("memory.events", ["oom_kills"])])
def test_a_missing_file_leaves_only_its_key_out(tmp_path, name, gone):
    got = RSM.read_cgroup(cgroup(tmp_path / "g", omit=(name,)))
    assert got == {k: v for k, v in FULL.items() if k not in gone}


def test_missing_pressure_files(tmp_path):
    got = RSM.read_cgroup(cgroup(tmp_path / "g", omit=("io.pressure",)))
    assert got["stall_s"] == {"cpu": 1.5, "memory": 3.0}
    assert RSM.read_cgroup(tmp_path / "nothing") == {}


def test_a_stacked_disk_counts_once(tmp_path):
    d = cgroup(tmp_path / "g")
    (d / "io.stat").write_text(f"8:0 rbytes={MIB} wbytes={MIB}\n253:0 rbytes={MIB} wbytes={MIB}\n")
    (tmp_path / "block" / "253:0" / "slaves" / "sda").mkdir(parents=True)
    (tmp_path / "block" / "8:0" / "slaves").mkdir(parents=True)
    got = RSM.read_cgroup(d, sys_block=tmp_path / "block")
    assert (got["disk_read_mb"], got["disk_write_mb"]) == (1.0, 1.0)


def test_the_scope_directory(tmp_path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "cgroup").write_text("0::/user.slice/app.slice/u.scope\n")
    root = tmp_path / "root"
    assert RSM.scope_dir(7, "u.scope", proc=tmp_path, root=root) == \
        root / "user.slice/app.slice/u.scope"
    # not yet in its scope: the unit under the user manager's app.slice, when it is there
    assert RSM.scope_dir(7, "v.scope", proc=tmp_path, root=root) is None
    uid = os.getuid()
    d = root / f"user.slice/user-{uid}.slice/user@{uid}.service/app.slice/v.scope"
    d.mkdir(parents=True)
    assert RSM.scope_dir(7, "v.scope", proc=tmp_path, root=root) == d


# ---- the run meter -------------------------------------------------------------------------------

def readings(tmp_path, monkeypatch, until):
    """The times a meter ticked every half second reads at."""
    now, at = [0.0], []
    monkeypatch.setattr(RSM, "scope_dir", lambda pid, unit: tmp_path)
    monkeypatch.setattr(RSM, "read_cgroup", lambda d: at.append(now[0]) or {})
    meter = RSM.RunMeter("u.scope", 1, clock=lambda: now[0])
    while now[0] <= until:
        meter.tick()
        now[0] += 0.5
    return at


@pytest.mark.parametrize("avg,times", [
    ((0, 0, 0), [0.5, 1.0, 2.0, 7.0, 12.0, 17.0, 22.0]),
    ((49.9, 9.9, 39.9), [0.5, 1.0, 2.0, 7.0, 12.0, 17.0, 22.0]),
    ((50, 0, 0), [0.5, 1.0, 2.0, 22.0]), ((0, 10, 0), [0.5, 1.0, 2.0, 22.0]),
    ((0, 0, 40), [0.5, 1.0, 2.0, 22.0])])
def test_the_reading_intervals_and_pressure_thresholds(tmp_path, monkeypatch, proc, avg, times):
    machine(proc, avg=avg)
    assert readings(tmp_path, monkeypatch, 22.0) == times


def test_the_last_good_reading_is_kept(tmp_path, monkeypatch, proc):
    d = cgroup(tmp_path / "g")
    monkeypatch.setattr(RSM, "scope_dir", lambda pid, unit: d)
    meter = RSM.RunMeter("u.scope", 1)
    meter.read()
    for f in d.iterdir():                       # systemd removed the empty scope
        f.unlink()
    got = meter.finish(2.0)
    assert got.pop("monitor_cpu_ms") >= 0
    assert got == {**FULL, "wall_s": 2.0, "rss_scope": "local_scope"}


def test_nothing_read_is_no_usage_and_a_failing_reader_never_raises(tmp_path, monkeypatch, proc):
    monkeypatch.setattr(RSM, "scope_dir", lambda pid, unit: None)
    assert RSM.RunMeter("u.scope", 1).finish(1.0) is None

    def boom(*a):
        raise RuntimeError("meter")
    monkeypatch.setattr(RSM, "scope_dir", boom)
    monkeypatch.setattr(RSM, "pressed", boom)
    meter = RSM.RunMeter("u.scope", 1, clock=iter([0.0, 1, 2, 3, 4]).__next__)
    for _ in range(4):
        meter.tick()
    assert meter.finish(1.0) is None


def test_no_subprocess_and_no_listing_of_proc(tmp_path, monkeypatch, cfg, proc):
    d = cgroup(tmp_path / "g")

    def forbidden(*a, **k):
        raise AssertionError("not allowed")
    for name in ("Popen", "run"):
        monkeypatch.setattr(subprocess, name, forbidden)
    real_scandir = os.scandir
    listed = []
    monkeypatch.setattr(os, "scandir", lambda p=".": listed.append(str(p)) or real_scandir(p))
    monkeypatch.setattr(os, "listdir", forbidden)
    monkeypatch.setattr(RSM, "scope_dir", lambda pid, unit: d)
    meter = RSM.RunMeter("u.scope", 1)
    meter.read()
    assert MH.sample(cfg, {}, {"tests": 0}, NOW)["n"] == 1
    assert meter.used == FULL
    assert not [p for p in listed if p.startswith((str(proc), "/proc"))]


# ---- a persona run -------------------------------------------------------------------------------

@pytest.mark.parametrize("where", ["local", "off", "worker", "slurm", "worker-slurm", "off-slurm"])
def test_what_the_launcher_asks_to_measure(on, tmp_path, monkeypatch, where):
    class Stop(Exception):
        pass

    def popen(*a, **k):
        raise Stop
    monkeypatch.setattr(R.subprocess, "Popen", popen)
    monkeypatch.setattr(GC, "job_cgroup", lambda: Path("/cg/job_1") if "slurm" in where else None)
    if "slurm" in where:
        monkeypatch.setenv("SLURM_JOB_ID", "1")
    if where.startswith("off"):
        monkeypatch.setenv(LM.OFF_ENV, "1")
    req = request(tmp_path)

    def go():
        with pytest.raises(Stop):
            R.ClaudeRunner().run(req)
    if where.startswith("worker"):
        R.child_base_context({"PATH": os.environ["PATH"]}).run(go)
    else:
        go()
    launch = json.loads((req.run_dir / "launch.json").read_text())
    assert launch.get("measure") == {"local": True, "off": None, "worker": None,
                                     "slurm": {"cgroup": "/cg/job_1"},
                                     "worker-slurm": {"cgroup": "/cg/job_1"},
                                     "off-slurm": None}[where]


def wrapper_run(tmp_path, launch, script):
    """The real run wrapper over `script`; -> its `exit.json`."""
    req = request(tmp_path)
    (req.run_dir / "request.json").write_text(json.dumps({"timeout_s": 60}))
    (req.run_dir / "prompt.md").write_text("p")
    (req.run_dir / "launch.json").write_text(json.dumps(
        {"argv": [sys.executable, "-c", script], "cwd": str(tmp_path), "env": {}, **launch}))
    old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    try:
        assert RP.main([str(req.run_dir)]) == 0
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)
    return req, json.loads((req.run_dir / "exit.json").read_text())


def fake_scope(monkeypatch, directory, asked, said=None):
    def wrap(command, lim, env, *, policy, meter=False):
        asked.append((lim, policy, meter))
        return command, "u.scope"

    def oom_error(unit, lim):
        asked.append(("oom_error", unit, lim))
        return said
    monkeypatch.setattr(LM, "wrap", wrap)
    monkeypatch.setattr(LM, "oom_error", oom_error)
    monkeypatch.setattr(LM, "oom_logged", lambda unit, lim: None)
    monkeypatch.setattr(RSM, "scope_dir", lambda pid, unit: directory)


def test_a_run_ends_with_its_usage_in_run_json_run_end_and_campaign_runs(
        tmp_path, monkeypatch, proc, cfg):
    asked = []
    fake_scope(monkeypatch, cgroup(tmp_path / "g"), asked)
    req, ex = wrapper_run(tmp_path, {"measure": True}, "pass")
    assert asked == [(None, "continue", True)]          # a scope without a limit
    used = ex["resources"]["used"]
    assert {k: used[k] for k in FULL} == FULL and used["rss_scope"] == "local_scope"
    assert "limit" not in ex["resources"] and "oom" not in ex["resources"]
    result = R.collect(req)
    assert result.resources == ex["resources"]
    assert json.loads((req.run_dir / "run.json").read_text())["resources"] == ex["resources"]
    state = {"project": "P", "cost": {}}
    etype, payload = Q._record_run(state, "implementer", "001-implementer", result, 1.0)[0]
    assert etype == "run.end"
    assert (payload["persona"], payload["project"], payload["backend"], payload["model"]) == \
        ("implementer", "P", "claude", "m")
    assert payload["resources"] == ex["resources"]
    row = RN._record("c", "001-implementer", None, payload, None)
    assert row["resources"] == ex["resources"]
    from nightwright.agentic import cli_campaign as CC
    assert CC._memory_text(row) == "200 MB" and CC._cpu_text(row) == "4s"
    assert "disk 10 MB read, 4 MB written" in CC._used_text(row)


def test_a_sigkilled_run_without_a_limit_says_the_machine_ran_out(tmp_path, monkeypatch, proc):
    asked = []
    fake_scope(monkeypatch, None, asked, said="out of memory: killed because the machine ran out")
    _, ex = wrapper_run(tmp_path, {"measure": True},
                        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    assert ex["killed_by"] == "external"
    assert ex["resources"] == {"used": {"oom_kills": 1},
                               "oom": "out of memory: killed because the machine ran out"}
    assert asked[-1] == ("oom_error", "u.scope", None)


def test_an_unmeasured_or_failing_meter_run_ends_as_before(tmp_path, monkeypatch, proc):
    asked = []
    fake_scope(monkeypatch, None, asked)

    def boom(*a, **k):
        raise RuntimeError("meter")
    monkeypatch.setattr(RSM.RunMeter, "finish", boom)
    _, ex = wrapper_run(tmp_path, {"measure": True}, "pass")
    assert ex["exit_code"] == 0 and "resources" not in ex


def test_a_job_persona_run_is_read_from_the_job_cgroup(tmp_path, monkeypatch, proc):
    d = cgroup(tmp_path / "job")
    # the run grows the job's disk counter by 6 MB
    script = f"open({str(d / 'io.stat')!r}, 'w').write('8:0 rbytes={16 * MIB} wbytes={4 * MIB}\\n')"
    _, ex = wrapper_run(tmp_path, {"measure": {"cgroup": str(d)}}, script)
    used = ex["resources"]["used"]
    assert (used["disk_read_mb"], used["disk_write_mb"], used["oom_kills"]) == (6.0, 0.0, 0)
    assert used["cpu_s"] == 0.0 and used["rss_scope"].startswith("job_cgroup")


@pytest.mark.parametrize("gone,key", [("memory.peak", "max_rss_mb"), ("cpu.stat", "cpu_s")])
def test_a_job_persona_run_missing_a_file_leaves_only_its_key_out(
        tmp_path, monkeypatch, proc, gone, key):
    d = cgroup(tmp_path / "job", omit=(gone,))
    script = f"open({str(d / 'io.stat')!r}, 'w').write('8:0 rbytes={16 * MIB} wbytes={4 * MIB}\\n')"
    _, ex = wrapper_run(tmp_path, {"measure": {"cgroup": str(d)}}, script)
    used = ex["resources"]["used"]
    assert key not in used and {"max_rss_mb", "cpu_s"} - {key} <= set(used)
    assert (used["disk_read_mb"], used["disk_write_mb"], used["oom_kills"]) == (6.0, 0.0, 0)
    assert used["stall_s"] == {"cpu": 0.0, "memory": 0.0, "io": 0.0}
    assert used["rss_scope"] == "job_cgroup_cumulative" and used["wall_s"] >= 0


def test_a_job_persona_run_with_nothing_to_read_records_none(tmp_path, monkeypatch, proc):
    _, ex = wrapper_run(tmp_path, {"measure": {"cgroup": str(tmp_path / "empty")}}, "pass")
    assert ex["exit_code"] == 0 and "resources" not in ex


def test_a_kill_that_systemd_only_logged_is_recorded(tmp_path, monkeypatch, proc):
    asked = []
    fake_scope(monkeypatch, None, asked)                    # `oom_error` sees nothing
    monkeypatch.setattr(LM, "oom_logged", lambda unit, lim: "out of memory: logged")
    _, ex = wrapper_run(tmp_path, {"measure": True},
                        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    assert ex["resources"] == {"used": {"oom_kills": 1}, "oom": "out of memory: logged"}


def test_a_server_persona_returns_its_usage_to_the_coordinator():
    used = {"used": {"cpu_s": 2.0}}
    rr = R.RunResult(exit_code=0, timed_out=False, interrupted=False, duration_s=1.0,
                     is_error=False, cost_usd=None, resources=used)
    assert RPS._result_doc(rr)["resources"] == used
    assert "resources" not in RPS._result_doc(replace(rr, resources=None))


def test_the_coordinator_keeps_a_server_persona_usage(tmp_path, monkeypatch, cfg):
    used = {"used": {"cpu_s": 2.0}}
    req = request(tmp_path)

    class Remote:
        worker = {"name": "box"}
    Remote.cfg = cfg
    Remote.state = {"repo": {"worktree": str(tmp_path)}}
    monkeypatch.setattr(RPS.RJ, "read", lambda cfg, job: None)
    monkeypatch.setattr(RPS.RJ, "update", lambda *a, **k: None)
    monkeypatch.setattr(RPS.RJ, "path", lambda cfg, job: tmp_path / "gone.json")
    got = RPS._finish(Remote(), req, None, {"job_id": "j", "read_only": True},
                      {"result": {"exit_code": 0, "is_error": False, "resources": used}})
    assert got.resources == used
    assert json.loads((req.run_dir / "run.json").read_text())["resources"] == used


# ---- local gates ---------------------------------------------------------------------------------

def gate(tmp_path, cmd="true", **kw):
    g = {"name": "g", "cmd": cmd, "timeout_s": 60, LM.METER_KEY: True, **kw}
    return G.run_gate_with_retries(g, tmp_path, {}, tmp_path / "001-g.log", {})


def test_a_local_gate_records_the_scope_beside_wait4(tmp_path, monkeypatch, proc):
    asked = []
    fake_scope(monkeypatch, cgroup(tmp_path / "g", peak=9000 * MIB, usec=900_000_000), asked)
    result = gate(tmp_path)
    used = result.resources["used"]
    assert (used["scope_peak_mb"], used["scope_cpu_s"]) == (9000.0, 900.0)
    assert (used["disk_read_mb"], used["disk_write_mb"], used["oom_kills"]) == (10.0, 4.0, 0)
    assert used["stall_s"] == {"cpu": 1.5, "memory": 3.0, "io": 4.5}
    assert used["rss_scope"] == "max_process"
    assert used["max_rss_mb"] < 9000 and used["cpu_s"] < 900
    assert "limit" not in result.resources
    assert asked[0] == (None, "kill", True)        # no limit, still a scope to read
    row = {"project": "P", "gate": "g", "request": GR.gate_request({}), "slurm_state": None,
           **{k: used[k] for k in ("wall_s", "cpu_s", "max_rss_mb", "rss_scope")}}
    got = GS.summarize([row] * 8)[0]                # what the size suggestions read
    assert got["max_rss_mb"]["p95"] < 9000 and got["rss_scope"] == "max_process"
    assert got["suggested"]["mem_exact"] is False


def test_attempts_add_up_and_keep_the_peak():
    a = {"cpu_s": 1.0, "max_rss_mb": 10.0, "rss_scope": "max_process", "wall_s": 1.0,
         "scope_peak_mb": 50.0, "scope_cpu_s": 1.5, "disk_read_mb": 1.0, "disk_write_mb": 2.0,
         "oom_kills": 1, "stall_s": {"cpu": 1.0}}
    b = {**a, "max_rss_mb": 7.0, "scope_peak_mb": 20.0, "stall_s": {"cpu": 2.0, "io": 1.0}}
    got = G.merge_used([a, b])
    assert got == {"cpu_s": 2.0, "max_rss_mb": 10.0, "rss_scope": "max_process", "wall_s": 2.0,
                   "scope_peak_mb": 50.0, "scope_cpu_s": 3.0, "disk_read_mb": 2.0,
                   "disk_write_mb": 4.0, "oom_kills": 2, "stall_s": {"cpu": 3.0, "io": 1.0}}
    bare = {"cpu_s": 1.0, "max_rss_mb": 1.0, "rss_scope": "max_process", "wall_s": 1.0}
    assert set(G.merge_used([bare, bare])) == set(bare)


def test_a_sigkilled_gate_without_a_limit_is_not_an_infra_oom(tmp_path, monkeypatch, proc):
    asked = []
    fake_scope(monkeypatch, None, asked, said="out of memory: killed because the machine ran out")
    result = gate(tmp_path, "kill -9 $$")
    assert result.infra is None and not result.ok
    assert "limit" not in result.resources
    assert result.resources["oom"] == "out of memory: killed because the machine ran out"
    assert result.tail.endswith("the machine ran out")
    assert ("oom_error", "u.scope", None) in asked


def test_without_a_user_manager_nothing_is_measured(tmp_path, monkeypatch, on, proc):
    monkeypatch.setattr(LM, "usable", lambda env=None: False)
    _, ex = wrapper_run(tmp_path, {"measure": True}, "pass")
    assert ex["exit_code"] == 0 and "resources" not in ex
    result = gate(tmp_path)
    assert result.ok and "scope_peak_mb" not in result.resources["used"]


def test_a_failing_reader_never_fails_a_gate(tmp_path, monkeypatch, proc):
    fake_scope(monkeypatch, tmp_path, [])

    def boom(*a, **k):
        raise RuntimeError("meter")
    monkeypatch.setattr(RSM, "read_cgroup", boom)
    result = gate(tmp_path)
    assert result.ok and "scope_peak_mb" not in result.resources["used"]


def test_a_run_that_nw_killed_is_not_asked_about_memory(tmp_path, monkeypatch, proc):
    asked = []
    fake_scope(monkeypatch, None, asked, said="out of memory")
    req = request(tmp_path)
    real_main = RP.main

    def short(argv):
        (req.run_dir / "request.json").write_text(json.dumps({"timeout_s": 0.2}))
        return real_main(argv)
    monkeypatch.setattr(RP, "main", short)
    _, ex = wrapper_run(tmp_path, {"measure": True}, "import time; time.sleep(30)")
    assert ex["timed_out"] and "resources" not in ex
    assert not [a for a in asked if a[0] == "oom_error"]


def test_only_a_gate_of_this_machine_is_marked(on, monkeypatch):
    assert LM.limited({}, {"agentic": {"local_memory_max": "off"}}) == {LM.METER_KEY: True}
    monkeypatch.setenv("SLURM_JOB_ID", "1")
    assert LM.limited({}, {}) == {}
    monkeypatch.delenv("SLURM_JOB_ID")
    monkeypatch.setenv(LM.OFF_ENV, "1")
    assert LM.limited({}, {}) == {}


def test_an_unmarked_gate_gets_no_scope(tmp_path, monkeypatch, on):
    monkeypatch.setattr(LM, "usable", lambda env=None: pytest.fail("a worker's gate"))
    result = G.run_gate_with_retries({"name": "g", "cmd": "true", "timeout_s": 60}, tmp_path, {},
                                     tmp_path / "001-g.log", {})
    assert result.ok and "scope_peak_mb" not in result.resources["used"]


def test_oom_error_without_a_limit(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv[2])
        return subprocess.CompletedProcess(
            argv, 0, f"ActiveState=failed\nResult=oom-kill\nMemoryPeak={2 * 1024 * MIB}\n", "")
    monkeypatch.setattr(LM, "_binary", lambda name: name)
    monkeypatch.setattr(LM.subprocess, "run", run)
    said = LM.oom_error("u.scope", None)
    assert said == "out of memory: killed because the machine ran out, at 2.0 GB"
    assert calls == ["show", "reset-failed"]


@pytest.mark.parametrize("out,lim,said", [
    ("u.scope: The kernel OOM killer killed some processes in this unit.", None,
     "out of memory: ended by the kernel's OOM killer"),
    ("u.scope: The kernel OOM killer killed some processes in this unit.",
     {"ram_mb": 1024, "swap_mb": 256}, "out of memory: ended by the kernel's OOM killer, under "
     "its limit (1.0 GB of RAM plus 0.2 GB of swap, agentic.local_memory_max)"),
    ("Started u.scope - nightwright local run.", None, None), ("", None, None)])
def test_the_logged_oom_kill(monkeypatch, out, lim, said):
    monkeypatch.setattr(LM, "_binary", lambda name: name)
    monkeypatch.setattr(LM.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, out, ""))
    assert LM.oom_logged("u.scope", lim, wait_s=0) == said


def test_no_journal_is_no_logged_kill(monkeypatch):
    monkeypatch.setattr(LM, "_binary", lambda name: None)
    assert LM.oom_logged("u.scope", None) is None

    def broken(*a, **k):
        raise OSError("gone")
    monkeypatch.setattr(LM, "_binary", lambda name: name)
    monkeypatch.setattr(LM.subprocess, "run", broken)
    assert LM.oom_logged("u.scope", None) is None


# ---- the server's job meter ----------------------------------------------------------------------

def test_the_job_meter_adds_disk_stall_and_kills(tmp_path):
    d = cgroup(tmp_path / "job")
    meter = GC.Meter(d)
    meter.begin()
    cgroup(d, usec=5_500_000, read=12 * MIB, written=9 * MIB, stall=2_000_000, kills=2)
    got = meter.end(3.0)
    assert got["cpu_s"] == 2.0 and got["max_rss_mb"] >= 0
    assert (got["disk_read_mb"], got["disk_write_mb"], got["oom_kills"]) == (2.0, 5.0, 2)
    assert got["stall_s"] == {"cpu": 0.5, "memory": 1.0, "io": 1.5}


def test_unreadable_files_never_fail_the_job_meter(tmp_path):
    gone = ("io.stat", "memory.events", "cpu.pressure")
    d = cgroup(tmp_path / "job", omit=gone)
    for name in gone:
        (d / name).mkdir()                      # there, and every read of it fails
    meter = GC.Meter(d)
    meter.begin()
    got = meter.end(3.0)
    assert got["cpu_s"] == 0.0 and set(got["stall_s"]) == {"memory", "io"}
    assert not {"disk_read_mb", "disk_write_mb", "oom_kills"} & set(got)


# ---- the machine ---------------------------------------------------------------------------------

def take(cfg, state, seconds, **given):
    return MH.sample(cfg, state, {"agents": 2, "tests": 1, **given},
                     NOW + dt.timedelta(seconds=seconds))


def test_the_machine_sample_and_its_shares(cfg, proc):
    state = {}
    first = take(cfg, state, 0)
    assert (first["span_s"], first["mem_available_mb"], first["agents"], first["tests"]) == \
        (0, 4096, 2, 1)
    assert "cpu_busy" not in first and "cpu_stall" not in first
    machine(proc, busy=400, idle=1200, stall=4_000_000)
    assert take(cfg, state, 29) is None
    row = take(cfg, state, 40)
    assert row["span_s"] == 40 and row["cpu_busy"] == 0.5
    assert row["cpu_stall"] == row["mem_stall"] == row["io_stall"] == 0.1
    assert row["cost_ms"] >= 0 and row["schema"] == "nw.machine.v1"
    machine(proc, busy=1, idle=1, stall=1)          # a reboot
    after = take(cfg, state, 80)
    assert after["span_s"] == 0 and "cpu_busy" not in after and "io_stall" not in after
    assert take(cfg, state, 500)["span_s"] == 0     # a gap over 300 s
    assert [r["at"] for r in MH.read(cfg)][0] == NOW.isoformat(timespec="seconds")


def test_under_pressure_the_sample_comes_every_120_seconds(cfg, proc):
    state = {}
    take(cfg, state, 0)
    machine(proc, avg=(0, 10, 0))
    assert take(cfg, state, 119) is None
    assert take(cfg, state, 120)["span_s"] == 120


def test_missing_machine_files(cfg, proc):
    machine(proc, omit=("meminfo",))
    assert take(cfg, {}, 0) is None and not MH.path(cfg).exists()
    machine(proc, omit=("stat", "pressure/io"))
    state = {}
    take(cfg, state, 0)
    row = take(cfg, state, 30)
    assert "cpu_busy" not in row and "io_stall" not in row and row["cpu_stall"] == 0


def row(age, **kw):
    return {"schema": MH.SCHEMA, "at": (NOW - age).isoformat(timespec="seconds"), "span_s": 30,
            "n": 1, "mem_available_mb": 100, "cpu_busy": 0.2, "agents": 1, "tests": 0,
            "cost_ms": 1.0, **kw}


def test_samples_merge_by_age_and_the_old_go(cfg):
    day, hour = dt.timedelta(days=1), dt.timedelta(hours=1)
    pair = lambda age: [row(age + dt.timedelta(seconds=30), mem_available_mb=50, cpu_busy=0.6,
                            agents=3), row(age)]
    old = [row(91 * day), *pair(8 * day - dt.timedelta(minutes=20)), *pair(2 * day - dt.timedelta(minutes=1)), *pair(hour)]
    MH.path(cfg).write_text("".join(json.dumps(r) + "\n" for r in old))
    MH.thin(cfg, NOW)
    got = MH.read(cfg)
    assert [r["n"] for r in got] == [2, 2, 1, 1]
    merged = got[0]
    assert (merged["mem_available_mb"], merged["agents"], merged["cpu_busy"], merged["peak"],
            merged["span_s"], merged["cost_ms"]) == (50, 3, 0.4, {"cpu_busy": 0.6}, 60, 2.0)
    MH.thin(cfg, NOW)
    assert MH.read(cfg) == got


def test_sampling_merges_and_expires_rows_once_an_hour(cfg, proc):
    day, minute = dt.timedelta(days=1), dt.timedelta(minutes=1)

    def seed(*ages):
        kept = MH.path(cfg).read_text() if MH.path(cfg).exists() else ""
        MH.path(cfg).write_text("".join(json.dumps(row(a)) + "\n" for a in ages) + kept)

    def counts():
        return [r["n"] for r in MH.read(cfg)]

    state = {}
    seed(91 * day, 2 * day - minute, 2 * day - minute * 1.5)
    take(cfg, state, 0)
    assert counts() == [2, 1]                   # merged, the oldest gone, then the new row
    assert state["thinned_at"] == NOW.isoformat()
    seed(3 * day - minute, 3 * day - minute * 1.5)
    take(cfg, state, 3570)
    assert counts() == [1, 1, 2, 1, 1]          # within the hour: not thinned again
    take(cfg, state, 3600)
    assert counts() == [2, 2, 1, 1, 1]
    assert state["thinned_at"] == (NOW + dt.timedelta(seconds=3600)).isoformat()


def test_the_file_is_capped_oldest_first(cfg, monkeypatch, proc):
    monkeypatch.setattr(MH, "MAX_BYTES", 3000)
    monkeypatch.setattr(MH, "TARGET_BYTES", 2000)
    state = {}
    for i in range(60):
        take(cfg, state, 30 * i)
    assert MH.path(cfg).stat().st_size <= 3000
    assert MH.read(cfg)[-1]["at"] == (NOW + dt.timedelta(seconds=30 * 59)).isoformat()


def test_a_torn_line_is_skipped_and_not_glued_to(cfg, proc):
    MH.path(cfg).write_text('{"at": "2026-')
    take(cfg, {"thinned_at": NOW.isoformat()}, 0)
    assert [r["n"] for r in MH.read(cfg)] == [1]


# ---- kills ---------------------------------------------------------------------------------------

def kills(cfg):
    return [r for r in Q.read_journal(cfg) if r["kind"] == "oom_kill"]


def test_the_kill_row_of_a_run_and_a_gate(cfg, monkeypatch):
    monkeypatch.setattr(S, "read_state", lambda cfg, cid: {"project": "P"})
    oom_notes.note(cfg, "c", "run.end", {"persona": "implementer", "run_id": "001-implementer",
                                         "resources": {"used": {"oom_kills": 0}}})
    assert not kills(cfg)
    oom_notes.note(cfg, "c", "run.end", {"persona": "implementer", "run_id": "001-implementer",
                                         "resources": {"oom": "out of memory: self"}})
    oom_notes.note(cfg, "c", "gate", {"results": [
        {"name": "ok", "log": "gates/001-ok.log", "resources": {"used": {}}},
        {"name": "t", "log": "gates/002-t.log", "infra": "oom", "tail": "x\nout of memory: y"},
        {"name": "u", "log": "gates/003-u.log", "worker": "w1",
         "resources": {"used": {"oom_kills": 3}}}]})
    got = [(r["campaign"], r["project"], r["machine"], r["what"], r["run_id"], r["count"],
            r["message"]) for r in kills(cfg)]
    assert got == [
        ("c", "P", "local", "persona implementer", "001-implementer", 1, "out of memory: self"),
        ("c", "P", "local", "gate t", "002-t.json", 1, "out of memory: y"),
        ("c", "P", "w1", "gate u", "003-u.json", 3, None)]


def test_a_persona_kill_in_the_ledger_is_journalled(cfg, monkeypatch):
    cid = "SPEC-0001-20261229-bbbb"
    S.campaign_dir(cfg, cid).mkdir(parents=True)
    monkeypatch.setattr(S, "read_state", lambda cfg, c: {"project": "P"})
    S.append_event(cfg, cid, "run.end", SC.with_defaults("run.end", {
        "persona": "implementer", "run_id": "001-implementer",
        "resources": {"oom": "out of memory: self"}}))
    assert [(r["what"], r["run_id"], r["count"]) for r in kills(cfg)] == [
        ("persona implementer", "001-implementer", 1)]


def test_the_ledger_write_journals_the_kill_and_survives_a_failing_note(cfg, monkeypatch):
    cid = "SPEC-0001-20261229-aaaa"
    S.campaign_dir(cfg, cid).mkdir(parents=True)
    monkeypatch.setattr(S, "read_state", lambda cfg, c: {"project": "P"})
    monkeypatch.setattr(S.SC, "ledger_problems", lambda rec: [])
    payload = {"results": [{"name": "t", "infra": "oom"}]}
    S.append_event(cfg, cid, "gate", payload)
    assert [r["what"] for r in kills(cfg)] == ["gate t"]
    monkeypatch.setattr(Q, "journal", lambda *a, **k: 1 / 0)
    assert S.append_event(cfg, cid, "gate", payload)["type"] == "gate"


# ---- the real kernel -----------------------------------------------------------------------------

@pytest.fixture
def real(on):
    if not (Path("/sys/fs/cgroup/cgroup.controllers").is_file() and LM.usable()):
        pytest.skip("no systemd user manager with cgroup v2")


# holds 60 MB, takes 0.8 s of cpu however long a loaded machine needs for it, then waits to be read
BUSY = ("import time\nb = bytearray(b'x') * (60 << 20)\n"
        "while time.process_time() < 0.8:\n    pass\ntime.sleep(1.0)\n")


@pytest.fixture
def often(monkeypatch):
    """Readings every 0.2 s, under pressure too; the intervals themselves are tested above."""
    monkeypatch.setattr(RSM, "FIRST_READS", (0.2,))
    monkeypatch.setattr(RSM, "READ_S", 0.2)
    monkeypatch.setattr(RSM, "READ_PRESSED_S", 0.2)


@pytest.mark.parametrize("limit", [{"ram_mb": 300, "swap_mb": 64}, None])
def test_real_run_is_read_from_its_own_scope(real, often, tmp_path, limit):
    _, ex = wrapper_run(tmp_path, {"measure": True,
                                   **({"memory_limit": limit} if limit else {})}, BUSY)
    used = ex["resources"]["used"]
    assert used["rss_scope"] == "local_scope"
    assert 60 <= used["max_rss_mb"] < 200 and used["cpu_s"] >= 0.5
    assert ex["resources"].get("limit") == limit


def failed_units() -> str:
    return subprocess.run(["systemctl", "--user", "list-units", "--state=failed", "--plain",
                           "--no-legend", "nw-local-*"], capture_output=True, text=True
                          ).stdout.strip()


def test_real_gate_without_a_limit_is_measured_and_a_kill_leaves_no_failed_unit(
        real, often, tmp_path):
    result = gate(tmp_path, f"{sys.executable} -c \"{BUSY}\"")
    assert result.ok and result.resources["used"]["scope_peak_mb"] >= 60
    killed = gate(tmp_path, "kill -9 $$")
    assert not killed.ok and killed.infra is None and "limit" not in killed.resources
    assert failed_units() == ""


def test_real_sigkilled_run_without_a_limit(real, tmp_path):
    _, ex = wrapper_run(tmp_path, {"measure": True},
                        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    assert ex["killed_by"] == "external" and not ex.get("error")
    assert not (ex.get("resources") or {}).get("oom")
    assert failed_units() == ""


def test_real_monitor_stays_within_its_budget(real, cfg, capsys, monkeypatch):
    """Four scopes and the sampler at their normal intervals: under 0.1 percent of one cpu."""
    # the pressure files are still read, at their cost, but a loaded machine does not slow the
    # sampler: the normal interval is the dearer one and the one budgeted
    pressed = RSM.pressed
    monkeypatch.setattr(RSM, "pressed", lambda proc=None: pressed(proc) and False)
    scopes = []
    try:
        for _ in range(4):
            argv, unit = LM.wrap(["sleep", "30"], None, os.environ, policy="kill", meter=True)
            scopes.append((subprocess.Popen(argv), unit))
        meters = [RSM.RunMeter(u, p.pid) for p, u in scopes]
        end = time.monotonic() + 5
        while any(m.dir is None for m in meters) and time.monotonic() < end:
            for m in meters:
                m.read()
        assert all(m.used for m in meters)
        began = time.thread_time()
        for _ in range(100):
            for m in meters:
                m.read()
                RSM.pressed()
        run_s = (time.thread_time() - began) / 100
        state, spent = {}, 0.0
        for i in range(100):
            began = time.thread_time()
            assert take(cfg, state, 30 * i)
            spent += time.thread_time() - began
    finally:
        for p, _ in scopes:
            p.kill()
            p.wait()
    share = run_s / RSM.READ_S + spent / 100 / MH.SAMPLE_S
    with capsys.disabled():
        print(f"\nmonitor share of one cpu: {share:.6%} (four runs {run_s * 1000:.3f} ms, "
              f"sample {spent * 10:.3f} ms)")
    assert share < 0.001


def test_real_agent_killed_at_its_limit_is_recorded(real, tmp_path):
    """The agent itself is what the kernel kills, so its scope goes with it. Skipped where the
    journal cannot be read."""
    probe = subprocess.run(["journalctl", "--quiet", "--no-pager", "-n", "1",
                            "--user-unit=init.scope"], capture_output=True, text=True)
    if not probe.stdout.strip():
        pytest.skip("the user journal cannot be read")
    eat = ("import time\nb = []\nfor _ in range(30):\n"
           "    b.append(bytearray(b'x') * (10 << 20))\n    time.sleep(0.01)\n")
    _, ex = wrapper_run(tmp_path, {"measure": True,
                                   "memory_limit": {"ram_mb": 100, "swap_mb": 0}}, eat)
    assert ex["killed_by"] == "external"
    assert ex["resources"]["used"]["oom_kills"] >= 1, ex["resources"]
    assert failed_units() == ""


# ---- SPEC-0890: a worker box ---------------------------------------------------------------------

def box(cfg, host="node1"):
    return MH.read(cfg, MH.named_path(cfg, host))


def after(seconds):
    return NOW + dt.timedelta(seconds=seconds)


GIVEN = {"agents": 1, "tests": 2}


def test_jobs_sharing_a_box_give_one_row_per_interval(cfg, proc):
    asked = []
    given = lambda: asked.append(1) or GIVEN            # noqa: E731
    for second in (0, 1, 29, 30, 31, 59, 60):           # two jobs, waking in turn
        for _job in range(2):
            MH.box_sample(cfg, "node1", given, after(second))
    rows = box(cfg)
    assert [r["at"] for r in rows] == [after(s).isoformat() for s in (0, 30, 60)]
    assert len(asked) == 3                              # counted only for a due row
    assert {(r["host"], r["agents"], r["tests"], r["mem_available_mb"]) for r in rows} == \
        {("node1", 1, 2, 4096)}
    assert [r["span_s"] for r in rows] == [0, 30, 30]


def test_a_box_under_pressure_is_sampled_every_two_minutes(cfg, proc):
    machine(proc, avg=(90, 0, 0))
    for second in (0, 30, 90, 119, 120):
        MH.box_sample(cfg, "node1", GIVEN, after(second))
    assert [r["at"] for r in box(cfg)] == [after(s).isoformat() for s in (0, 120)]


def test_a_reading_older_than_300_s_is_dropped(cfg, proc):
    MH.box_sample(cfg, "node1", GIVEN, after(0))
    machine(proc, busy=500, idle=1300, stall=9_000_000)
    MH.box_sample(cfg, "node1", GIVEN, after(300))
    machine(proc, busy=900, idle=1700, stall=18_000_000)
    MH.box_sample(cfg, "node1", GIVEN, after(601))
    _, kept, idle = box(cfg)
    assert kept["span_s"] == 300 and kept["cpu_busy"] == 0.5 and "io_stall" in kept
    assert idle["span_s"] == 0 and idle["mem_available_mb"] == 4096
    assert not set(MH.SHARES) & set(idle)


def test_a_held_state_file_skips_the_sample(cfg, proc):
    directory = S.agentic_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / "machine-state-node1.json", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert MH.box_sample(cfg, "node1", GIVEN, NOW) is None
    assert MH.box_sample(cfg, "node1", GIVEN, NOW)["host"] == "node1"
    (directory / "machine-state-node1.json").write_text("torn{")
    assert MH.box_sample(cfg, "node1", GIVEN, after(30))["span_s"] == 0


def frame_row(second, host="node1", **kw):
    return {"schema": MH.SCHEMA, "at": after(second).isoformat(timespec="seconds"),
            "host": host, "span_s": 30, "n": 1, "mem_available_mb": 100, "agents": 0,
            "tests": 1, "cpu_busy": 0.5, "cost_ms": 1.0, **kw}


def test_the_coordinator_keeps_each_row_once(cfg):
    rows = [frame_row(0), frame_row(0, "node2"), frame_row(30)]
    MH.keep_rows(cfg, "box", rows, now=NOW)
    MH.keep_rows(cfg, "box", rows + [frame_row(60)], now=NOW)
    got = MH.read(cfg, MH.named_path(cfg, "box"))
    assert [(r["host"], r["at"]) for r in got] == [
        (r["host"], r["at"]) for r in (rows[0], rows[1], rows[2], frame_row(60))]
    assert {r["worker"] for r in got} == {"box"} and MH.read(cfg) == []


@pytest.mark.parametrize("rows", [None, [], "rows", {}, [1, {}],
                                  [frame_row(0, at="nonsense")], [frame_row(0, host=None)],
                                  [frame_row(0, mem_available_mb="lots")],
                                  [frame_row(0, peak=[1])]])
def test_a_frame_without_usable_rows_changes_nothing(cfg, rows):
    MH.keep_rows(cfg, "box", rows, now=NOW)
    assert not MH.named_path(cfg, "box").exists()


def test_kept_rows_merge_by_age_and_hosts_stay_apart(cfg):
    day = 86400
    old = [frame_row(-2 * day + s, host, cpu_busy=b, worker="box")
           for s, b in ((0, 0.2), (30, 0.4)) for host in ("node1", "node2")]
    MH.keep_rows(cfg, "box", old, now=NOW)
    got = MH.read(cfg, MH.named_path(cfg, "box"))
    assert [(r["host"], r["worker"], r["n"], r["cpu_busy"]) for r in got] == [
        ("node1", "box", 2, 0.3), ("node2", "box", 2, 0.3)]
    MH.keep_rows(cfg, "box", old, now=NOW)              # replayed: held inside merged rows
    assert MH.read(cfg, MH.named_path(cfg, "box")) == got


def test_the_kept_file_stays_under_its_cap(cfg, monkeypatch):
    monkeypatch.setattr(MH, "MAX_BYTES", 4000)
    monkeypatch.setattr(MH, "TARGET_BYTES", 3000)
    MH.keep_rows(cfg, "box", [frame_row(-s) for s in range(100)], now=NOW)
    file = MH.named_path(cfg, "box")
    assert file.stat().st_size <= 3000
    assert MH.read(cfg, file)[-1]["at"] == frame_row(0)["at"]       # the oldest went


def test_a_box_sample_starts_nothing_and_lists_no_process(cfg, proc, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("not allowed")
    for name in ("Popen", "run"):
        monkeypatch.setattr(subprocess, name, forbidden)
    real_scandir, listed = os.scandir, []
    monkeypatch.setattr(os, "scandir", lambda p=".": listed.append(str(p)) or real_scandir(p))
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p=".": listed.append(str(p)) or real_listdir(p))
    row = MH.box_sample(cfg, "node1", lambda: WS.counts(cfg, "local", 2), NOW)
    assert row["tests"] == 0
    assert not [p for p in listed if p.startswith((str(proc), "/proc"))]


def test_the_sampling_thread_keeps_waking_until_it_is_stopped(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(WS, "WAKE_S", 0.01)
    monkeypatch.setattr(MH, "box_sample", lambda *a: calls.append(a))
    sampler = WS.start(cfg, "local", {})
    try:
        assert until(lambda: len(calls) >= 4)
    finally:
        sampler.stop()
    taken = len(calls)
    time.sleep(0.1)                                     # ten wake-ups, were it still running
    assert len(calls) == taken and not sampler._thread.is_alive()


@pytest.mark.parametrize("payload,tests", [({"host_slots": 1}, 1), ({"host_slots": 4}, 3), ({}, 2)])
def test_the_coordinators_slot_limit_counts_before_the_hosts(cfg, proc, payload, tests):
    from nightwright.agentic import gate_slots
    cfg = {**cfg, "agentic": {"gates": {"slots": 2}}}
    fds = [gate_slots._lock_slot(cfg, None, n) for n in range(3)]
    try:
        (row,) = WS.start(cfg, "local", payload).rows()
    finally:
        for fd in fds:
            os.close(fd)
    assert row["tests"] == tests


def test_real_sampling_thread_is_within_its_budget(cfg, monkeypatch):
    """The thread's `tick()` for 100 due samples, each counting this box's jobs, and the
    wake-ups between them (6 per 30 s row), in cpu time."""
    if not Path("/proc/meminfo").exists():
        pytest.skip("no /proc")
    monkeypatch.setattr(RSM, "PROC", "/proc")
    sampler = WS.start(cfg, "local", {})
    sampler.stop()
    start = dt.datetime.now().astimezone() + dt.timedelta(hours=1)
    now = [start]                           # the thread's clock, stepped a wake-up at a time
    monkeypatch.setattr(WS, "dt", SimpleNamespace(
        datetime=SimpleNamespace(now=lambda: now[0]), timedelta=dt.timedelta))
    before = len(box(cfg, sampler.host))
    began = time.thread_time()
    for wake in range(600):                 # 100 rows of 6 wake-ups
        now[0] = start + dt.timedelta(seconds=wake * WS.WAKE_S)
        sampler.tick()
    share = (time.thread_time() - began) / (600 * WS.WAKE_S)
    rows = len(box(cfg, sampler.host)) - before
    print(f"sampling thread: {share:.6%} of one cpu over {rows} rows")
    assert rows >= 25 and share < 0.001


# ---- SPEC-0907: a box between jobs ----------------------------------------------------------------

def quiet(cfg, host="node1"):
    return [r.get("idle", False) for r in box(cfg, host)]


def marked(cfg, second, host="node1"):
    """A job ran on the box at `after(second)`."""
    MH.mark_job(cfg, host)
    stamp = after(second).timestamp()
    os.utime(MH.job_mark(cfg, host), (stamp, stamp))


NOBODY = {"agents": 0, "tests": 0}


def sampler_lock(cfg, text="2", *, host=None, age=None):
    path = WS.lock_path(cfg, host or WS.host_name())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if age is not None:
        stamp = (NOW - age).timestamp()
        os.utime(path, (stamp, stamp))
    return path


def idle_loop(cfg, seconds, proc=None):
    """`WS.idle` over the given clock: one wake per entry, then it is stopped. With `proc`, the
    machine's counters grow with the clock."""
    stop, times = threading.Event(), list(seconds)

    def clock():
        second = times.pop(0)
        if proc:
            machine(proc, busy=100 + second, idle=900 + second, stall=second * 100_000)
        if not times:
            stop.set()
        return after(second)
    return WS.idle(cfg, clock=clock, wake_s=0, stop=stop)


def test_the_idle_loop_gives_idle_rows_with_spans_and_zero_counts(cfg, proc):
    sampler_lock(cfg)
    assert idle_loop(cfg, [0, 120, 240], proc) == "stopped"
    rows = box(cfg, WS.host_name())
    assert [r["span_s"] for r in rows] == [0, 120, 120]
    assert {(r["agents"], r["tests"], r["mem_available_mb"]) for r in rows} == {(0, 0, 4096)}
    assert all("cost_ms" in r for r in rows)
    assert [(r["cpu_busy"], r["cpu_stall"], r["mem_stall"], r["io_stall"]) for r in rows[1:]] \
        == [(0.5, 0.1, 0.1, 0.1)] * 2
    assert quiet(cfg, WS.host_name()) == [False, True, True]    # nothing before the first


def test_the_idle_sampler_shares_the_interval_with_a_jobs_sampler(cfg, proc):
    sampler_lock(cfg)
    host = WS.host_name()
    MH.box_sample(cfg, host, {"agents": 1, "tests": 0}, after(0))
    idle_loop(cfg, [10])                                        # not due: a job just sampled
    idle_loop(cfg, [120])
    MH.box_sample(cfg, host, {"agents": 1, "tests": 0}, after(130))
    assert [r["at"] for r in box(cfg, host)] == [after(s).isoformat() for s in (0, 120)]


def test_no_idle_row_while_a_job_holds_no_slot_or_just_after_it(cfg, proc):
    """A `gate-job` in checkout: both counts are 0, its sampler touches the mark."""
    MH.box_sample(cfg, "node1", NOBODY, after(0))
    MH.box_sample(cfg, "node1", NOBODY, after(120))             # idle
    marked(cfg, 150)                                            # checkout, or waiting
    MH.box_sample(cfg, "node1", NOBODY, after(160))
    marked(cfg, 200)                                            # it ends
    MH.box_sample(cfg, "node1", NOBODY, after(280))             # the first row after it
    MH.box_sample(cfg, "node1", NOBODY, after(400))
    marked(cfg, 450)                                            # a job between two samples
    MH.box_sample(cfg, "node1", NOBODY, after(520))
    MH.box_sample(cfg, "node1", NOBODY, after(640))
    assert quiet(cfg) == [False, True, False, False, True, False, True]


@pytest.mark.parametrize("given", [{"agents": 1, "tests": 0}, {"agents": 0, "tests": 1},
                                   {"agents": 0, "tests": 0, "busy": True},
                                   {"agents": None, "tests": 0}])
def test_a_row_with_a_job_counted_or_alive_is_not_idle(cfg, proc, given):
    MH.box_sample(cfg, "node1", NOBODY, after(0))
    MH.box_sample(cfg, "node1", given, after(120))
    assert quiet(cfg) == [False, False]


def test_a_clock_set_back_gives_no_idle_row(cfg, proc):
    MH.box_sample(cfg, "node1", NOBODY, after(120))
    MH.box_sample(cfg, "node1", NOBODY, after(0))
    assert quiet(cfg) == [False, False]


def test_a_mark_that_cannot_be_read_gives_no_idle_row(cfg, proc, monkeypatch):
    MH.box_sample(cfg, "node1", NOBODY, after(0))
    monkeypatch.setattr(MH, "job_mark", lambda cfg, host: Path("/proc/self/mem/x"))
    MH.box_sample(cfg, "node1", NOBODY, after(120))
    assert quiet(cfg) == [False, False]


def test_a_jobs_sampler_marks_its_start_its_wakes_and_its_stop(cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(WS, "WAKE_S", 0.01)
    monkeypatch.setattr(MH, "mark_job", lambda cfg, host: seen.append("mark"))
    monkeypatch.setattr(MH, "box_sample", lambda *a: seen.append("sample"))
    sampler = WS.start(cfg, "local", {})
    try:
        assert until(lambda: seen.count("sample") >= 3)
    finally:
        sampler.stop()
    assert seen[:4] == ["mark", "sample", "mark", "sample"] and seen[-1] == "mark"


def test_the_mark_has_the_time_of_now(cfg):
    before = time.time()
    MH.mark_job(cfg, "node1")
    assert before - 0.001 <= MH.job_mark(cfg, "node1").stat().st_mtime <= time.time() + 0.001


def test_a_merged_row_is_idle_only_when_all_of_its_rows_are(cfg):
    day = 86400
    rows = [frame_row(-2 * day + s, host, worker="box", **({"idle": True} if idle else {}))
            for host, pair in (("node1", (True, True)), ("node2", (True, False)))
            for s, idle in zip((0, 30), pair)]
    MH.keep_rows(cfg, "box", rows, now=NOW)
    got = MH.read(cfg, MH.named_path(cfg, "box"))
    assert [(r["host"], r["n"], r.get("idle")) for r in got] == [
        ("node1", 2, True), ("node2", 2, None)]


@pytest.mark.parametrize("payload,tests", [("1", 1), ("4", 3), ("", 2), ("lots", 2)])
def test_the_idle_sampler_counts_under_the_lock_files_slot_limit(cfg, proc, payload, tests):
    from nightwright.agentic import gate_slots
    cfg = {**cfg, "agentic": {"gates": {"slots": 2}}}
    sampler_lock(cfg, payload)
    fds = [gate_slots._lock_slot(cfg, None, n) for n in range(3)]
    try:
        idle_loop(cfg, [0])
    finally:
        for fd in fds:
            os.close(fd)
    (row,) = box(cfg, WS.host_name())
    assert row["tests"] == tests


@pytest.fixture
def held_lock(cfg):
    """The idle sampler's state over a held lock file, the job 14 days before `NOW` at most."""
    Path(cfg["data_dir"]).mkdir(parents=True, exist_ok=True)
    sampler_lock(cfg, age=dt.timedelta(0))
    fd = WS._hold(WS.lock_path(cfg, WS.host_name()))
    yield WS._Idle(cfg, WS.host_name(), fd)
    os.close(fd)


def test_the_idle_sampler_goes_on_however_long_no_job_comes(cfg, proc):
    """SPEC-0963: the last job was more than 14 days ago, by the lock file and by the clock."""
    sampler_lock(cfg, age=dt.timedelta(days=15))
    stop, wakes = threading.Event(), []

    def clock():
        wakes.append(1)
        if len(wakes) == 3:
            stop.set()
        return after(len(wakes) * 40 * 86400)
    assert WS.idle(cfg, clock=clock, wake_s=0, stop=stop) == "stopped"
    assert len(box(cfg, WS.host_name())) >= 1 and len(wakes) == 3


@pytest.mark.parametrize("how", ["removed", "replaced"])
def test_the_idle_sampler_ends_when_its_lock_file_is_gone(cfg, proc, held_lock, how):
    path = WS.lock_path(cfg, WS.host_name())
    other = path.with_name("other")
    other.write_text("2")
    os.replace(other, path) if how == "replaced" else path.unlink()
    assert held_lock.wake(NOW) == "removed"
    assert box(cfg, WS.host_name()) == []


def test_the_idle_sampler_ends_when_the_data_directory_is_gone(cfg, proc, held_lock):
    shutil.rmtree(cfg["data_dir"])
    assert held_lock.wake(NOW) == "gone"
    assert not Path(cfg["data_dir"]).exists()


def test_the_idle_sampler_ends_when_another_build_is_installed(cfg, proc, held_lock,
                                                               monkeypatch):
    asked = []
    monkeypatch.setattr(WS.buildid, "local", lambda: asked.append(1) or "b1:new")
    assert held_lock.wake(after(0)) is None and asked == []         # no file changed
    monkeypatch.setattr(WS, "_stamp", lambda: ("touched",))
    marker = S.agentic_dir(cfg) / "worker" / "updating"
    marker.parent.mkdir(parents=True)
    marker.touch()
    assert held_lock.wake(after(120)) is None and asked == []       # mid-update
    marker.unlink()
    assert held_lock.wake(after(240)) == "changed"


def test_touched_files_of_the_same_build_end_nothing(cfg, proc, held_lock, monkeypatch):
    asked = []
    monkeypatch.setattr(WS.buildid, "local", lambda: asked.append(1) or held_lock.build)
    monkeypatch.setattr(WS, "_stamp", lambda: ("touched",))
    assert held_lock.wake(after(0)) is None and held_lock.wake(after(120)) is None
    assert asked == [1]


def test_a_failed_sample_or_build_check_does_not_end_the_sampler(cfg, held_lock, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(MH, "box_sample", boom)
    monkeypatch.setattr(WS, "_stamp", boom)
    assert held_lock.wake(NOW) is None


def test_only_one_idle_sampler_holds_a_host(cfg, held_lock):
    assert WS.idle(cfg) == "held"


def test_a_jobs_probe_of_the_lock_does_not_end_a_new_sampler(cfg, monkeypatch):
    path, waits = sampler_lock(cfg), []
    with open(path) as probe:
        fcntl.flock(probe, fcntl.LOCK_SH)

        def release(seconds):                   # the probe ends while the sampler waits
            waits.append(seconds)
            fcntl.flock(probe, fcntl.LOCK_UN)
        monkeypatch.setattr(WS.time, "sleep", release)
        fd = WS._hold(path)
    assert fd is not None and len(waits) == 1
    os.close(fd)


def test_an_idle_sampler_without_a_lock_file_starts_nothing(cfg):
    assert WS.idle(cfg) == "held"
    assert not WS.lock_path(cfg, WS.host_name()).exists()


@pytest.mark.parametrize("why,fails,code,ran", [("changed", False, 0, 1), ("changed", True, 1, 1),
                                                ("gone", False, 0, 0)])
def test_changed_code_replaces_the_sampler_with_a_new_process_of_it(monkeypatch, why, fails,
                                                                    code, ran):
    calls = []

    def execv(*a):
        calls.append(a)
        if fails:
            raise OSError("no interpreter")
    every = []
    monkeypatch.setattr(WS, "idle", lambda cfg, **kw: every.append(kw["wake_s"]) or why)
    monkeypatch.setattr(os, "execv", execv)
    monkeypatch.setattr(WS.signal, "signal", lambda *a: None)
    assert WS.main() == code
    assert calls == [(sys.executable, [sys.executable, "-m", WS.MODULE])] * ran
    assert every == [pytest.approx(120, abs=1)]


@pytest.fixture
def spawned(monkeypatch):
    calls = []
    monkeypatch.delenv(WS.OFF_ENV, raising=False)
    monkeypatch.setattr(WS, "_spawn", lambda cfg: calls.append(1))
    return calls


def test_ensure_idle_writes_the_slot_limit_and_refreshes_the_lock(cfg, spawned):
    cfg = {**cfg, "agentic": {"gates": {"slots": 3}}}
    path = WS.lock_path(cfg, WS.host_name())
    WS.ensure_idle(cfg, None, keep=True)                # a persona job comes first
    assert path.read_text() == "3"
    WS.ensure_idle(cfg, 12)
    os.utime(path, (0, 0))
    before = time.time()
    WS.ensure_idle(cfg, None, keep=True)
    assert path.read_text() == "12" and path.stat().st_mtime >= before - 1
    WS.ensure_idle(cfg, None)                           # a gate job without `host_slots`
    assert path.read_text() == "3" and len(spawned) == 4
    assert MH.job_mark(cfg, WS.host_name()).exists()


def test_ensure_idle_starts_none_beside_a_running_one(cfg, spawned, held_lock):
    WS.ensure_idle(cfg, 5)
    assert spawned == []
    assert WS.lock_path(cfg, WS.host_name()).read_text() == "5"


def test_ensure_idle_does_nothing_when_off(cfg, spawned, monkeypatch):
    monkeypatch.setenv(WS.OFF_ENV, "0")
    WS.ensure_idle(cfg, 2)
    assert spawned == [] and not WS.lock_path(cfg, WS.host_name()).exists()


def test_a_sampler_that_cannot_start_raises_nothing(cfg, spawned, monkeypatch):
    def boom(cfg):
        raise OSError("no fork")
    monkeypatch.setattr(WS, "_spawn", boom)
    WS.ensure_idle(cfg, 2)
    WS.ensure_idle({"data_dir": "/proc/nope"}, 2)


def test_held_is_the_newest_row_of_each_host(cfg, monkeypatch):
    assert MH.held(cfg, "box") == {}
    MH.keep_rows(cfg, "box", [frame_row(60), frame_row(0), frame_row(30, "node2")], now=NOW)
    MH.keep_rows(cfg, "other", [frame_row(90)], now=NOW)
    assert MH.held(cfg, "box") == {"node1": frame_row(60)["at"], "node2": frame_row(30)["at"]}
    monkeypatch.setattr(MH, "HELD_HOSTS_MAX", 1)
    assert MH.held(cfg, "box") == {"node1": frame_row(60)["at"]}    # the newest heard from


def test_the_idle_sample_starts_nothing_and_lists_no_process(cfg, proc, held_lock, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("not allowed")
    for name in ("Popen", "run"):
        monkeypatch.setattr(subprocess, name, forbidden)
    real_scandir, listed = os.scandir, []
    monkeypatch.setattr(os, "scandir", lambda p=".": listed.append(str(p)) or real_scandir(p))
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p=".": listed.append(str(p)) or real_listdir(p))
    failed = []
    monkeypatch.setattr(MH, "box_sample",
                        lambda *a, _real=MH.box_sample: failed.append(_real(*a)))
    assert held_lock.wake(NOW) is None
    assert failed[0]["tests"] == 0                      # a row was taken
    assert not [p for p in listed if p.startswith((str(proc), "/proc"))]


def test_real_idle_sample_is_within_its_budget(cfg, held_lock, monkeypatch):
    """100 due wakes of the idle sampler, in cpu time, against the 120 s between them."""
    if not Path("/proc/meminfo").exists():
        pytest.skip("no /proc")
    monkeypatch.setattr(RSM, "PROC", "/proc")
    start = dt.datetime.now().astimezone()
    began = time.thread_time()
    for wake in range(100):
        assert held_lock.wake(start + dt.timedelta(seconds=wake * WS.IDLE_S)) is None
    share = (time.thread_time() - began) / (100 * WS.IDLE_S)
    rows = len(box(cfg, WS.host_name()))
    print(f"idle sampler: {share:.6%} of one cpu over {rows} rows")
    assert rows >= 95 and share < 0.001                 # fewer only under pressure


@pytest.mark.parametrize("why", ["gone", "removed", "changed"])
def test_the_idle_loop_ends_with_the_reason_a_wake_gives(cfg, proc, monkeypatch, why):
    path = sampler_lock(cfg, age=dt.timedelta(0))
    stop, wakes = threading.Event(), []

    def clock():                                # the second wake finds the reason
        wakes.append(1)
        if len(wakes) == 4:
            stop.set()                          # an ignored reason ends here, not never
        if len(wakes) < 2:
            return after(0)
        if why == "gone":
            shutil.rmtree(cfg["data_dir"])
        elif why == "removed":
            path.unlink(missing_ok=True)
        elif why == "changed":
            monkeypatch.setattr(WS, "_stamp", lambda: ("touched",))
            monkeypatch.setattr(WS.buildid, "local", lambda: "b1:new")
        return after(120)
    assert WS.idle(cfg, clock=clock, wake_s=0, stop=stop) == why
    assert len(wakes) == 2


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A small package in place of the installed one."""
    pkg = tmp_path / "pkg"
    (pkg / "sub").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "sub" / "a.py").write_text("one")
    monkeypatch.setattr(WS.nightwright, "__file__", str(pkg / "__init__.py"))
    return pkg


def test_the_stamp_changes_with_the_installed_files(package):
    a, seen = package / "sub" / "a.py", [WS._stamp()]
    assert WS._stamp() == seen[0]

    def differs():
        seen.append(WS._stamp())
        return seen[-1] != seen[-2]
    st = a.stat()
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))    # modified, same size
    assert differs()
    st = a.stat()
    a.write_text("longer")                                          # same time, other size
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert differs()
    st, other = a.stat(), package / "other"
    other.write_text("LONGER")                                      # replaced: same size and time
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(other, a)
    assert differs()
    (package / "new.py").write_text("")
    assert differs()
    (package / "new.py").unlink()
    assert differs()


def test_the_stamp_ignores_compiled_files(package):
    before = WS._stamp()
    for d in (package / "__pycache__", package / "sub" / "__pycache__"):
        d.mkdir()
        (d / "a.cpython-312.pyc").write_bytes(b"x")
    assert WS._stamp() == before


def test_an_installed_file_that_changes_ends_the_sampler(cfg, proc, package):
    sampler_lock(cfg, age=dt.timedelta(0))
    fd = WS._hold(WS.lock_path(cfg, WS.host_name()))
    try:
        state = WS._Idle(cfg, WS.host_name(), fd)
        assert state.wake(after(0)) is None
        (package / "sub" / "a.py").write_text("another version")
        assert state.wake(after(120)) == "changed"
    finally:
        os.close(fd)


def test_the_idle_wake_counts_by_the_configured_executor(cfg, proc):
    """Under Slurm the tests are this host's gate jobs; no slot is held."""
    job_dir = S.agentic_dir(cfg) / "worker" / "jobs" / "g"
    job_dir.mkdir(parents=True)
    (job_dir / "job.json").write_text(json.dumps({"kind": "gate"}))
    (job_dir / "proc.json").write_text(json.dumps(
        {"pid": os.getpid(), "start_ticks": RP.start_ticks(os.getpid()),
         "host": socket.gethostname()}))
    sampler_lock(cfg, age=dt.timedelta(0))
    fd = WS._hold(WS.lock_path(cfg, WS.host_name()))
    try:
        for second, executor in ((0, "local"), (120, "slurm")):
            slurm = {**cfg, "agentic": {"workers": {"executor": executor}}}
            assert WS._Idle(slurm, WS.host_name(), fd).wake(after(second)) is None
    finally:
        os.close(fd)
    assert [r["tests"] for r in box(cfg, WS.host_name())] == [0, 1]


@pytest.mark.parametrize("config_dir", [None, "/etc/nw-box"])
def test_the_sampler_is_spawned_detached_with_the_jobs_directories(monkeypatch, config_dir):
    seen = []
    monkeypatch.setenv("NW_DATA_DIR", "/elsewhere")
    monkeypatch.setenv("NW_CONFIG_DIR", "/inherited")
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: seen.append((argv, kw)))
    WS._spawn({"data_dir": "/data/nw", "config_dir": config_dir})
    ((argv, kw),) = seen
    assert argv == [sys.executable, "-m", WS.MODULE]
    assert (kw["env"]["NW_DATA_DIR"], kw["env"]["NW_CONFIG_DIR"]) == \
        ("/data/nw", config_dir or "/inherited")
    assert kw["start_new_session"] and kw["cwd"] == "/" and "pass_fds" not in kw
    assert {kw["stdin"], kw["stdout"], kw["stderr"]} == {subprocess.DEVNULL}


# ---- SPEC-0963: the restart line ----------------------------------------------------------------

@pytest.fixture
def crontab(tmp_path, monkeypatch):
    return Crontab(tmp_path, monkeypatch)


def restart_outcome(cfg) -> str:
    return WS.restart_path(cfg, WS.host_name()).read_text()


def wanted(cfg) -> str:
    return (f"@reboot cd / && NW_DATA_DIR={cfg['data_dir']} {sys.executable} -m {WS.MODULE} "
            f"--start >/dev/null 2>&1 # nightwright idle samples {cfg['data_dir']}")


USERS = b"SHELL=/bin/fish\nPATH=/opt\n# a note  \n\n5 * * * * echo \xff\t50\\% \n"


@pytest.mark.parametrize("before", [None, b"", USERS], ids=["missing", "empty", "filled"])
def test_the_restart_line_is_put_first_and_written_once(cfg, spawned, crontab, before):
    if before is not None:
        crontab.put(before)
    WS.ensure_idle(cfg, 2)
    assert crontab.text() == wanted(cfg).encode() + b"\n" + (before or b"")
    assert restart_outcome(cfg) == "cron" and crontab.calls() == ["-l C", "- C"]
    WS.ensure_idle(cfg, 2)
    assert crontab.writes() == 1 and spawned == [1, 1]
    assert WS.idle_restart(cfg) == "cron"


def test_a_stale_restart_line_is_replaced_and_no_other_line(cfg, spawned, crontab):
    mark = f"# nightwright idle samples {cfg['data_dir']}"
    other = "@reboot /old/python # nightwright idle samples /another/data"
    commented = f"#@reboot /old/python {mark}"
    crontab.put(f"MAILTO=a\n@reboot /old/python {mark}\n{other}\n{commented}\n"
                f"@reboot /older {mark}\n".encode())
    WS.ensure_idle(cfg, 2)
    assert crontab.lines() == [wanted(cfg), "MAILTO=a", other, commented]


def test_a_table_without_a_last_line_break_gets_one(cfg, spawned, crontab):
    crontab.put(b"1 2 3 4 5 true")
    WS.ensure_idle(cfg, 2)
    assert crontab.text() == wanted(cfg).encode() + b"\n1 2 3 4 5 true\n"


def test_the_restart_line_quotes_its_paths_and_escapes_percent(tmp_path, spawned, crontab,
                                                               monkeypatch):
    data, config = tmp_path / "a dir 100%", tmp_path / "it's"
    cfg = {"data_dir": str(data), "config_dir": str(config)}
    monkeypatch.setattr(sys, "executable", "/opt/py 3/python")
    line = WS.restart_line(cfg).decode()
    assert "%" not in line.replace("\\%", "")
    command, mark = line.removeprefix("@reboot ").replace("\\%", "%").split(" # ")
    assert mark == f"nightwright idle samples {data}"
    words = shlex.split(command)
    assert words[:7] == ["cd", "/", "&&", f"NW_DATA_DIR={data}", f"NW_CONFIG_DIR={config}",
                         "/opt/py 3/python", "-m"]
    assert words[7:9] == [WS.MODULE, "--start"]
    WS.ensure_idle(cfg, 2)
    WS.ensure_idle(cfg, 2)
    assert crontab.lines() == [line] and crontab.writes() == 1


@pytest.mark.parametrize("key", ["data_dir", "config_dir", "python"])
def test_a_path_with_a_line_break_gives_no_line(tmp_path, spawned, crontab, monkeypatch, key):
    cfg = {"data_dir": str(tmp_path / ("a\nb" if key == "data_dir" else "d"))}
    if key == "config_dir":
        cfg["config_dir"] = str(tmp_path / "c\rd")
    if key == "python":
        monkeypatch.setattr(sys, "executable", "/opt/py\n/python")
    assert WS.restart_line(cfg) is None
    WS.ensure_idle(cfg, 2)
    assert crontab.calls() == [] and restart_outcome(cfg) == "refused" and spawned == [1]


@pytest.mark.parametrize("snippet", [
    'echo "you are not allowed to use this program" >&2; exit 1',
    'if [ "$1" = - ]; then exit 1; fi',
    'exec sleep 30'], ids=["list", "write", "hangs"])
def test_a_crontab_that_fails_or_hangs_is_not_written_and_the_sampler_starts(
        cfg, spawned, crontab, monkeypatch, snippet):
    monkeypatch.setattr(WS, "CRONTAB_TIMEOUT_S", 0.5)
    crontab.put(b"MAILTO=a\n")
    crontab.mode(snippet)
    began = time.monotonic()
    WS.ensure_idle(cfg, 2)
    assert time.monotonic() - began < 20
    assert crontab.text() == b"MAILTO=a\n" and restart_outcome(cfg) == "refused"
    assert spawned == [1] and WS.idle_restart(cfg) == "refused"


@pytest.mark.parametrize("named", ["", "/nowhere/crontab"])
def test_without_a_crontab_command_nothing_is_written(cfg, spawned, monkeypatch, named):
    monkeypatch.setenv(WS.CRONTAB_ENV, named)
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: ran.append(a))
    WS.ensure_idle(cfg, 2)
    assert ran == [] and spawned == [1]
    assert not WS.restart_path(cfg, WS.host_name()).exists()
    assert WS.idle_restart(cfg) == "no_crontab" and WS.idle_off(cfg)


def test_the_crontab_command_is_the_one_on_path_unless_one_is_named(monkeypatch):
    monkeypatch.delenv(WS.CRONTAB_ENV)
    monkeypatch.setattr(WS.shutil, "which", lambda name: f"/found/{name}")
    assert WS.crontab_command() == "/found/crontab"


def test_turned_off_removes_the_line_and_the_lock_file(cfg, spawned, crontab, monkeypatch):
    crontab.put(b"MAILTO=a\n")
    WS.ensure_idle(cfg, 2)
    monkeypatch.setenv(WS.OFF_ENV, "0")
    assert WS.idle_restart(cfg) == "off"
    WS.ensure_idle(cfg, 2)
    assert crontab.text() == b"MAILTO=a\n" and spawned == [1]
    assert not WS.lock_path(cfg, WS.host_name()).exists()
    monkeypatch.delenv(WS.OFF_ENV)
    assert WS.idle_restart(cfg) == "not_yet"
    WS.ensure_idle(cfg, 2)                              # a later job puts both back
    assert crontab.lines() == [wanted(cfg), "MAILTO=a"]
    assert WS.lock_path(cfg, WS.host_name()).exists()


def test_turned_off_on_a_box_without_the_line_leaves_the_crontab_alone(cfg, crontab,
                                                                       monkeypatch):
    monkeypatch.setenv(WS.OFF_ENV, "0")
    lock = sampler_lock(cfg)
    WS.ensure_idle(cfg, 2)
    assert crontab.calls() == [] and not lock.exists()


def test_idle_off_removes_both_and_keeps_the_rows(cfg, spawned, crontab):
    WS.ensure_idle(cfg, 2)
    file = MH.named_path(cfg, WS.host_name())
    file.write_text("kept\n")
    assert WS.idle_off(cfg) and WS.idle_off(cfg)        # the second finds nothing to do
    assert crontab.text() == b"" and crontab.writes() == 2
    assert not WS.lock_path(cfg, WS.host_name()).exists() and file.read_text() == "kept\n"


def test_idle_off_says_when_the_line_stays_and_still_removes_the_lock(cfg, spawned, crontab):
    WS.ensure_idle(cfg, 2)
    crontab.mode('if [ "$1" = - ]; then exit 1; fi')
    assert not WS.idle_off(cfg)
    assert not WS.lock_path(cfg, WS.host_name()).exists() and crontab.lines() == [wanted(cfg)]


def test_the_worker_idle_off_command_fails_when_it_could_not(cfg, spawned, crontab, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    WS.ensure_idle(cfg, 2)
    crontab.mode('exit 1')
    failed = CliRunner().invoke(cli, ["worker", "idle-off"])
    assert failed.exit_code == 1 and "could not end idle sampling" in failed.output
    (crontab.dir / "mode").unlink()
    done = CliRunner().invoke(cli, ["worker", "idle-off"])
    assert done.exit_code == 0, done.output
    assert crontab.text() == b""


def test_whether_a_box_restarts_its_sampler_is_read_without_running_or_writing(
        cfg, crontab, monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError("not allowed")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.delenv(WS.OFF_ENV)
    assert WS.idle_restart(cfg) == "not_yet"
    path = WS.restart_path(cfg, WS.host_name())
    assert not path.exists()
    for text, said in (("cron", "cron"), ("refused", "refused"), ("", "not_yet"),
                       ("torn", "not_yet")):
        path.write_text(text)
        assert WS.idle_restart(cfg) == said


def test_start_starts_a_sampler_only_beside_a_lock_file(cfg, spawned, monkeypatch):
    monkeypatch.setattr("nightwright.config.load_config", lambda: cfg)
    monkeypatch.setattr(WS, "idle", lambda *a, **kw: pytest.fail("--start samples nothing"))
    assert WS.main(["--start"]) == 0 and spawned == []
    sampler_lock(cfg)
    assert WS.main(["--start"]) == 0 and spawned == [1]


@pytest.mark.parametrize("then,shares", [("boot-b\n", False), ("boot-a\n", True), (None, True)],
                         ids=["another", "same", "unreadable"])
def test_no_share_is_worked_out_over_a_restart(cfg, proc, then, shares):
    boot = proc / "sys" / "kernel" / "random" / "boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-a\n")
    MH.box_sample(cfg, "node1", GIVEN, after(0))
    if then is None:
        boot.unlink()
    else:
        boot.write_text(then)
    machine(proc, busy=500, idle=1300, stall=9_000_000)     # counters that did not go back
    MH.box_sample(cfg, "node1", GIVEN, after(60))
    _, row = box(cfg)
    assert ("cpu_busy" in row) is shares and ("io_stall" in row) is shares
    machine(proc, busy=900, idle=1700, stall=18_000_000)
    MH.box_sample(cfg, "node1", GIVEN, after(120))
    assert box(cfg)[-1]["cpu_busy"] == 0.5                  # the next row has shares again


def test_no_test_sees_a_real_crontab_unless_it_names_a_stand_in():
    assert os.environ[WS.CRONTAB_ENV] == "" and WS.crontab_command() is None


def test_the_crontab_is_read_and_written_only_under_the_hosts_lock(cfg, spawned, crontab):
    path = WS.restart_path(cfg, WS.host_name())
    with open(path, "a") as other:                      # another job is at the crontab
        fcntl.flock(other, fcntl.LOCK_EX)
        job = threading.Thread(target=WS.ensure_idle, args=(cfg, 2))
        job.start()
        job.join(0.5)
        assert job.is_alive() and crontab.calls() == []
        fcntl.flock(other, fcntl.LOCK_UN)
    job.join(30)
    assert not job.is_alive() and crontab.lines() == [wanted(cfg)] and spawned == [1]


def test_idle_off_says_when_the_lock_file_stays(cfg, crontab):
    WS.lock_path(cfg, WS.host_name()).mkdir(parents=True)   # cannot be unlinked
    assert not WS.idle_off(cfg)


# ---- SPEC-0969: the boot unit --------------------------------------------------------------------

@pytest.fixture
def linger(tmp_path, monkeypatch):
    """This user lingers, by a linger directory of the test's own."""
    d = tmp_path / "linger"
    d.mkdir()
    (d / LM.user_name()).touch()
    monkeypatch.setenv(WS.LINGER_ENV, str(d))
    return d


def unit_files(cfg) -> tuple:
    digest = hashlib.sha256(os.fsencode(str(cfg["data_dir"]))).hexdigest()[:12]
    base = Path(os.environ["NW_SYSTEMD_USER_DIR"])
    name = f"nw-idle-samples-{digest}.service"
    return base / name, base / "default.target.wants" / name


def no_unit(cfg) -> bool:
    return not any(os.path.lexists(p) for p in unit_files(cfg))


@pytest.mark.parametrize("cron", ["working", "missing", "failing"])
def test_a_job_on_a_lingering_box_leaves_the_unit_and_its_link(cfg, spawned, crontab, linger,
                                                               monkeypatch, cron):
    if cron == "missing":
        monkeypatch.setenv(WS.CRONTAB_ENV, "")
    elif cron == "failing":
        crontab.mode("exit 1")
    WS.ensure_idle(cfg, 2)
    unit, link = unit_files(cfg)
    assert unit.read_text() == (
        f"# Generated by nightwright: idle samples of {cfg['data_dir']}\n"
        "[Unit]\nDescription=nightwright idle samples\n"
        "[Service]\nType=simple\nWorkingDirectory=/\n"
        f'Environment="NW_DATA_DIR={cfg["data_dir"]}"\n'
        f'ExecStart="{sys.executable}" -m {WS.MODULE}\n'
        "[Install]\nWantedBy=default.target\n")
    assert os.readlink(link) == f"../{unit.name}" and link.resolve() == unit.resolve()
    assert list(unit.parent.glob("*.service")) == [unit] and spawned == [1]
    first = (unit.stat().st_ino, link.lstat().st_ino)
    WS.ensure_idle(cfg, 2)
    assert (unit.stat().st_ino, link.lstat().st_ino) == first
    assert sorted(p.name for p in unit.parent.rglob("*")) == \
        sorted(["default.target.wants", unit.name, unit.name])     # no temporary left


@pytest.mark.parametrize("stale", ["text", "other_link", "plain_file"])
def test_a_unit_or_link_that_no_longer_matches_is_replaced(cfg, spawned, linger, stale):
    WS.ensure_idle(cfg, 2)
    unit, link = unit_files(cfg)
    text = unit.read_bytes()
    if stale == "text":
        unit.write_text("[Service]\nExecStart=/old/python\n")
    else:
        link.unlink()
        if stale == "other_link":
            link.symlink_to("../gone.service")
        else:
            link.write_text("x")
    WS.ensure_idle(cfg, 2)
    assert unit.read_bytes() == text and os.readlink(link) == f"../{unit.name}"


def test_no_unit_is_written_for_a_user_who_does_not_linger(cfg, spawned, linger, monkeypatch):
    (linger / LM.user_name()).unlink()
    WS.ensure_idle(cfg, 2)
    assert no_unit(cfg) and spawned == [1]
    (linger / LM.user_name()).touch()
    monkeypatch.setattr(LM, "user_name", lambda: None)
    WS.ensure_idle(cfg, 2)
    assert no_unit(cfg)


def test_the_linger_directory_is_logins_unless_one_is_named(monkeypatch, tmp_path):
    (tmp_path / LM.user_name()).touch()
    monkeypatch.setattr(LM, "LINGER_DIR", str(tmp_path))
    assert os.environ[WS.LINGER_ENV] == "" and not WS.lingers()     # every test's default
    monkeypatch.delenv(WS.LINGER_ENV)
    assert WS.lingers()


@pytest.mark.parametrize("key,bad", [("data_dir", "a\nb"), ("config_dir", "c\rd"),
                                     ("python", "p\nq"), ("python", "p$q"),
                                     ("python", 'p"q'), ("python", "p\\q")])
def test_a_path_the_unit_cannot_hold_gives_no_unit(tmp_path, spawned, linger, monkeypatch, key,
                                                   bad):
    cfg = {"data_dir": str(tmp_path / (bad if key == "data_dir" else "d"))}
    if key == "config_dir":
        cfg["config_dir"] = str(tmp_path / bad)
    if key == "python":
        monkeypatch.setattr(sys, "executable", f"/opt/{bad}/python")
    assert WS.unit_text(cfg) is None
    WS.ensure_idle(cfg, 2)
    assert no_unit(cfg) and spawned == [1]


def test_the_units_values_are_escaped(monkeypatch):
    monkeypatch.setattr(sys, "executable", "/opt/py 100%/python")
    text = WS.unit_text({"data_dir": '/a $b "c" 5%\\d', "config_dir": "/etc/nw"}).decode()
    assert 'Environment="NW_DATA_DIR=/a $b \\"c\\" 5%%\\\\d"\n' in text
    assert 'Environment="NW_CONFIG_DIR=/etc/nw"\n' in text
    assert f'ExecStart="/opt/py 100%%/python" -m {WS.MODULE}\n' in text


def test_a_unit_that_cannot_be_written_leaves_the_line_and_the_sampler(cfg, spawned, crontab,
                                                                       linger, tmp_path,
                                                                       monkeypatch):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("NW_SYSTEMD_USER_DIR", str(tmp_path / "file" / "units"))
    WS.ensure_idle(cfg, 2)
    assert crontab.lines() == [wanted(cfg)] and spawned == [1]
    assert WS.idle_restart(cfg) == "cron"
    assert WS.idle_off(cfg)                             # nothing there to remove


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="no systemd-analyze")
def test_systemd_accepts_the_unit_of_a_path_with_a_space_percent_and_quote(tmp_path, spawned,
                                                                           linger):
    cfg = {"data_dir": str(tmp_path / 'a dir 100% "x"')}
    WS.ensure_idle(cfg, 2)
    unit, _ = unit_files(cfg)
    (tmp_path / "run").mkdir(mode=0o700)
    got = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True,
                         text=True, timeout=60,
                         env={**os.environ, "XDG_RUNTIME_DIR": str(tmp_path / "run")})
    said = [ln for ln in (got.stdout + got.stderr).splitlines() if unit.name in ln]
    assert got.returncode == 0 and said == [], got.stderr


@pytest.mark.parametrize("off", ["env", "idle_off"])
def test_turning_it_off_removes_the_unit_and_its_link(cfg, spawned, linger, monkeypatch, off):
    WS.ensure_idle(cfg, 2)
    (linger / LM.user_name()).unlink()                  # removed also without lingering
    if off == "env":
        monkeypatch.setenv(WS.OFF_ENV, "0")
        WS.ensure_idle(cfg, 2)
    else:
        assert WS.idle_off(cfg) and WS.idle_off(cfg)
    assert no_unit(cfg)


@pytest.mark.parametrize("stuck", ["unit", "link"])
def test_idle_off_fails_when_a_unit_file_stays_and_removes_the_rest(cfg, spawned, crontab,
                                                                    linger, monkeypatch, stuck):
    WS.ensure_idle(cfg, 2)
    unit, link = unit_files(cfg)
    path = unit if stuck == "unit" else link
    path.unlink()
    path.mkdir()                                        # cannot be unlinked
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    got = CliRunner().invoke(cli, ["worker", "idle-off"])
    assert got.exit_code == 1 and "could not end idle sampling" in got.output
    assert not os.path.lexists(link if stuck == "unit" else unit)
    assert crontab.text() == b"" and not WS.lock_path(cfg, WS.host_name()).exists()


def test_a_failing_crontab_does_not_keep_idle_off_from_removing_the_unit(cfg, spawned, crontab,
                                                                         linger):
    WS.ensure_idle(cfg, 2)
    crontab.mode("exit 1")
    assert not WS.idle_off(cfg) and no_unit(cfg)


def test_idle_restart_says_unit_only_where_the_unit_is_the_way(cfg, spawned, crontab, linger,
                                                               monkeypatch):
    crontab.mode("exit 1")
    WS.ensure_idle(cfg, 2)
    path = WS.restart_path(cfg, WS.host_name())
    unit, link = unit_files(cfg)

    def forbidden(*a, **kw):
        raise AssertionError("not allowed")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    before = sorted(p.name for p in unit.parent.rglob("*")), path.read_text()
    assert WS.idle_restart(cfg) == "unit"                       # refused, but a unit
    assert (sorted(p.name for p in unit.parent.rglob("*")), path.read_text()) == before
    path.write_text("cron")
    assert WS.idle_restart(cfg) == "cron"
    with monkeypatch.context() as m:
        m.setenv(WS.OFF_ENV, "0")
        assert WS.idle_restart(cfg) == "off"
        m.delenv(WS.OFF_ENV)
        m.setenv(WS.CRONTAB_ENV, "")
        assert WS.idle_restart(cfg) == "unit"           # an old `cron` counts for nothing
    path.write_text("refused")
    with monkeypatch.context() as m:
        m.setenv(WS.CRONTAB_ENV, "")
        assert WS.idle_restart(cfg) == "unit"
        (linger / LM.user_name()).unlink()
        assert WS.idle_restart(cfg) == "no_crontab"
        (linger / LM.user_name()).touch()
        unit.unlink()
        assert WS.idle_restart(cfg) == "no_crontab"
    assert WS.idle_restart(cfg) == "refused"
    unit.write_text("x")
    link.unlink()
    assert WS.idle_restart(cfg) == "refused"


# ---- SPEC-0964: the other nodes of a Slurm cluster -------------------------------------------------

def sinfo_line(node, *, hostname=None, state="idle", load="0.50", cpus=16, alloc=0, free=1000,
               total=64000):
    return f"{node}|{hostname or node}|{state}|{load}|{cpus}|{alloc}/{cpus - alloc}/0/{cpus}|" \
           f"{free}|{total}"


@pytest.fixture
def sinfo(monkeypatch):
    """A stubbed Slurm CLI: `.lines` is what it lists, `.fail` an exception or an exit code."""
    box = SimpleNamespace(lines=[sinfo_line("n1")], fail=None, calls=[])

    def run(sett, name, *args, **kw):
        box.calls.append((name, *args))
        if isinstance(box.fail, BaseException):
            raise box.fail
        return subprocess.CompletedProcess([name], box.fail or 0, "\n".join(box.lines) + "\n", "")
    monkeypatch.setattr(ES, "_run", run)
    return box


def node_rows(cfg):
    return MH.read(cfg, MH.node_path(cfg))


def ask(cfg, *seconds, host="login"):
    return [MH.node_sample(cfg, host, after(s)) for s in seconds]


def test_sinfo_is_asked_once_per_600_seconds_and_data_directory(cfg, sinfo):
    ask(cfg, 0, 120, 599)
    ask(cfg, 300, host="other-login")               # one state file for the directory
    assert len(sinfo.calls) == 1
    ask(cfg, 600)
    assert sinfo.calls == [("sinfo", "-N", "-h", "-o", "%N|%n|%T|%O|%c|%C|%e|%m")] * 2


@pytest.mark.parametrize("fail", [ES.SlurmUnavailable("sinfo: timed out"), 1])
def test_a_failed_call_also_counts_for_the_interval(cfg, sinfo, fail):
    ask(cfg, 0)
    sinfo.fail = fail
    assert ask(cfg, 600, 720, 1199) == [[], [], []] and len(sinfo.calls) == 2
    sinfo.fail = None
    (got,) = ask(cfg, 1200)
    assert [r["node"] for r in got] == ["n1"] and len(sinfo.calls) == 3


@pytest.mark.parametrize("executor,calls", [("slurm", 1), ("local", 0), (None, 0)])
def test_the_idle_sampler_asks_slurm_only_under_slurm(cfg, proc, sinfo, executor, calls):
    sampler_lock(cfg, age=dt.timedelta(0))
    fd = WS._hold(WS.lock_path(cfg, WS.host_name()))
    try:
        given = {**cfg, "agentic": {"workers": {"executor": executor}}}
        assert WS._Idle(given, WS.host_name(), fd).wake(NOW) is None
    finally:
        os.close(fd)
    assert len(sinfo.calls) == calls
    assert len(box(cfg, WS.host_name())) == 1       # the box is sampled either way


def test_a_locked_or_broken_state_file(cfg, sinfo):
    state = S.agentic_dir(cfg) / "slurm-nodes-state.json"
    state.write_text("")
    with open(state) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert ask(cfg, 0) == [[]] and sinfo.calls == []
    for text in ("not json", "[1]", '{"asked_at": 5}'):
        state.write_text(text)
        assert ask(cfg, 0) == [[]]                  # asked, with nothing to compare with
    assert len(sinfo.calls) == 3


def test_a_node_row_holds_what_sinfo_says_once_per_node(cfg, sinfo):
    sinfo.lines = [sinfo_line("n1", state="mixed", load="3.25", alloc=4, free=1200),
                   sinfo_line("n1", state="mixed", load="3.25", alloc=4, free=1200),  # 2nd partition
                   sinfo_line("n2", cpus=8, free="N/A")]
    ask(cfg, 0)
    assert node_rows(cfg) == []                     # nothing to compare with
    ask(cfg, 600)
    one, two = node_rows(cfg)
    assert one.pop("cost_ms") > 0 and two["cost_ms"] == 0
    assert one == {"schema": "nw.slurm_node.v1", "at": after(600).isoformat(timespec="seconds"),
                   "node": "n1", "state": "mixed", "load": 3.25, "cpus": 16, "alloc_cpus": 4,
                   "mem_free_mb": 1200, "mem_mb": 64000, "n": 1}
    assert (two["node"], two["cpus"], two["mem_free_mb"], two["at"]) == ("n2", 8, None, one["at"])
    assert MH.read(cfg) == [] and box(cfg, "login") == []       # apart from machine samples


@pytest.mark.parametrize("state", ["idle*", "idle~", "idle#", "idle%", "down", "DOWN*",
                                   "drained*", "down$", "unknown", "future"])
def test_a_node_whose_figures_are_old_is_left_out(cfg, sinfo, state):
    sinfo.lines = [sinfo_line("gone", state=state), sinfo_line("n1", state="drained")]
    ask(cfg, 0, 600)
    assert [r["node"] for r in node_rows(cfg)] == ["n1"]


@pytest.mark.parametrize("load", ["N/A", "", "nan", "inf"])
def test_a_node_without_a_numeric_load_is_left_out(cfg, sinfo, load):
    sinfo.lines = [sinfo_line("gone", load=load), sinfo_line("n1")]
    ask(cfg, 0, 600)
    assert [r["node"] for r in node_rows(cfg)] == ["n1"]


@pytest.mark.parametrize("host,name,hostname", [
    ("login", "login", "x"), ("login", "x", "login"), ("login.site.org", "login", "x"),
    ("login.site.org", "x", "login")])
def test_the_samplers_own_host_is_left_out(cfg, sinfo, host, name, hostname):
    sinfo.lines = [sinfo_line(name, hostname=hostname), sinfo_line("n1")]
    ask(cfg, 0, 600, host=host)
    assert [r["node"] for r in node_rows(cfg)] == ["n1"]


@pytest.mark.parametrize("mark,second,left_out", [
    ("gpu1", 100, True), ("gpu1.site.org", 100, True),          # node name, with a domain
    ("gpu1-host", 100, True), ("gpu1-host.site.org", 100, True),    # node host name
    ("gpu1", 0, True),                                          # not older than the last asking
    ("gpu1", -1, False),                                        # older
    ("gpu10", 100, False), ("gpu", 100, False)])
def test_a_node_with_a_job_since_the_last_asking_is_left_out(cfg, sinfo, mark, second, left_out):
    sinfo.lines = [sinfo_line("gpu1", hostname="gpu1-host"), sinfo_line("n2")]
    ask(cfg, 0)
    marked(cfg, second, host=mark)
    ask(cfg, 600)
    assert [r["node"] for r in node_rows(cfg)] == (["n2"] if left_out else ["gpu1", "n2"])


def test_the_job_mark_counts_from_the_previous_call_only(cfg, sinfo):
    ask(cfg, 0)
    marked(cfg, 100, host="n1")
    assert ask(cfg, 600) == [[]]
    assert [r["node"] for r in ask(cfg, 1200)[0]] == ["n1"]


def test_an_unreadable_job_mark_leaves_the_node_out(cfg, sinfo, monkeypatch):
    ask(cfg, 0)
    MH.mark_job(cfg, "n1")
    monkeypatch.setattr(MH, "job_mark", lambda cfg, host: Path("/proc/self/mem/x"))
    assert ask(cfg, 600) == [[]]


def test_a_clock_set_back_writes_no_node_row_once(cfg, sinfo):
    ask(cfg, 1200)
    assert ask(cfg, 0) == [[]] and len(sinfo.calls) == 2
    assert [r["node"] for r in ask(cfg, 600)[0]] == ["n1"]


@pytest.mark.parametrize("fail,lines", [
    (ES.SlurmUnavailable("sinfo: not found"), []), (2, [sinfo_line("n1")]),
    (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), []),
    (None, []), (None, ["sinfo: error: something", "n1|n1|idle", "|||||||"])])
def test_a_sinfo_that_fails_or_cannot_be_read_adds_no_row(cfg, sinfo, fail, lines):
    ask(cfg, 0)
    sinfo.fail, sinfo.lines = fail, lines
    assert ask(cfg, 600) == [[]] and node_rows(cfg) == []


@pytest.mark.parametrize("script", [None, "sleep 30", "printf '\\377\\376'", "exit 1"])
def test_a_missing_slow_or_broken_sinfo_ends_nothing(cfg, proc, tmp_path, script):
    """The real CLI call: its timeout, a missing program, bytes that are not text."""
    bin_ = tmp_path / "slurm-bin"
    bin_.mkdir()
    if script:
        (bin_ / "sinfo").write_text(f"#!/bin/sh\n{script}\n")
        (bin_ / "sinfo").chmod(0o755)
    cfg = {**cfg, "agentic": {"workers": {"executor": "slurm"},
                              "slurm": {"bin_dir": str(bin_), "call_timeout_s": 0.3}}}
    sampler_lock(cfg, age=dt.timedelta(0))
    fd = WS._hold(WS.lock_path(cfg, WS.host_name()))
    try:
        state = WS._Idle(cfg, WS.host_name(), fd)
        began = time.monotonic()
        assert state.wake(after(0)) is None and state.wake(after(600)) is None
        assert time.monotonic() - began < 20
    finally:
        os.close(fd)
    assert node_rows(cfg) == [] and len(box(cfg, WS.host_name())) == 2
    state = json.loads((S.agentic_dir(cfg) / "slurm-nodes-state.json").read_text())
    assert state["asked_at"] == after(600).isoformat()


def node_row(second, node="n1", load=1.0, **kw):
    return {"schema": MH.NODE_SCHEMA, "at": after(second).isoformat(timespec="seconds"),
            "node": node, "state": "idle", "load": load, "cpus": 16, "alloc_cpus": 0,
            "mem_free_mb": 1000, "mem_mb": 64000, "n": 1, "cost_ms": 1.0, **kw}


def write_node_rows(cfg, rows):
    MH.node_path(cfg).write_text("".join(json.dumps(r) + "\n" for r in rows))


HOUR = -30 * 3600                       # an hour's start, more than 24 hours before `NOW`


def test_old_node_rows_merge_per_node_and_hour(cfg, sinfo):
    write_node_rows(cfg, [
        node_row(-91 * 86400), node_row(HOUR, load=1.0, alloc_cpus=2, mem_free_mb=900),
        node_row(HOUR, "n2"), node_row(HOUR + 600, load=4.0, state="mixed", mem_free_mb=100),
        node_row(HOUR + 3600, load=2.0), node_row(-3600), node_row(-3000)])
    ask(cfg, 0)                                                 # thins, hourly
    got = node_rows(cfg)
    assert [(r["node"], r["n"]) for r in got] == [("n1", 2), ("n2", 1), ("n1", 1), ("n1", 1),
                                                  ("n1", 1)]
    merged = got[0]
    assert (merged["at"], merged["until"]) == (node_row(HOUR)["at"], node_row(HOUR + 600)["at"])
    assert (merged["load"], merged["peak"], merged["state"]) == (2.5, {"load": 4.0}, "mixed")
    assert (merged["alloc_cpus"], merged["mem_free_mb"], merged["cost_ms"]) == (2, 100, 2.0)


def test_node_rows_are_thinned_hourly(cfg, sinfo):
    ask(cfg, 0)
    write_node_rows(cfg, [node_row(-91 * 86400)])
    ask(cfg, 600)
    assert len(node_rows(cfg)) == 2             # not yet: the old row is still there
    ask(cfg, 3600)
    assert node_row(-91 * 86400)["at"] not in [r["at"] for r in node_rows(cfg)]


def test_the_node_file_stays_under_its_cap(cfg, sinfo, monkeypatch):
    monkeypatch.setattr(MH, "MAX_BYTES", 2000)
    monkeypatch.setattr(MH, "TARGET_BYTES", 1500)
    ask(cfg, *range(0, 600 * 20, 600))
    file = MH.node_path(cfg)
    assert file.stat().st_size <= 2000
    assert node_rows(cfg)[-1]["at"] == after(600 * 19).isoformat(timespec="seconds")
    MH.keep_node_rows(cfg, "box", [node_row(-s) for s in range(100)], now=NOW)
    kept = MH.node_path(cfg, "box")
    assert kept.stat().st_size <= 1500 and MH.read(cfg, kept)[-1]["at"] == node_row(0)["at"]


def test_a_due_sample_of_64_nodes_is_within_its_budget(cfg, sinfo):
    sinfo.lines = [sinfo_line(f"node{i:02d}") for i in range(64)]
    ask(cfg, 0)
    began = time.thread_time()
    (got,) = ask(cfg, 600)
    used = time.thread_time() - began
    assert len(got) == 64 and used < 0.001 * MH.NODE_S


def test_the_coordinator_keeps_each_node_row_once(cfg):
    rows = [node_row(0), node_row(0, "n2"), node_row(600)]
    MH.keep_node_rows(cfg, "box", rows, now=NOW)
    MH.keep_node_rows(cfg, "box", rows + [node_row(1200)], now=NOW)
    got = MH.read(cfg, MH.node_path(cfg, "box"))
    assert [(r["node"], r["at"], r["worker"]) for r in got] == [
        (r["node"], r["at"], "box") for r in rows + [node_row(1200)]]
    assert MH.read(cfg, MH.named_path(cfg, "box")) == []


def test_kept_node_rows_replayed_inside_a_merged_hour_add_nothing_and_later_ones_join(cfg):
    first = [node_row(HOUR, load=1.0), node_row(HOUR + 600, load=3.0)]
    MH.keep_node_rows(cfg, "box", first, now=NOW)
    file = MH.node_path(cfg, "box")
    (merged,) = MH.read(cfg, file)
    MH.keep_node_rows(cfg, "box", first, now=NOW)
    assert MH.read(cfg, file) == [merged]
    MH.keep_node_rows(cfg, "box", [node_row(HOUR + 1200, load=5.0)], now=NOW)  # a later frame
    (got,) = MH.read(cfg, file)
    assert (got["n"], got["load"], got["peak"]) == (3, 3.0, {"load": 5.0})
    assert MH.held(cfg, "box") == {"slurm:nodes": after(HOUR + 1200).isoformat()}


@pytest.mark.parametrize("rows", [
    None, [], "rows", [1], [node_row(0, at="nonsense")], [node_row(0, node=None)],
    [node_row(0, load=None)], [node_row(0, load="high")], [node_row(0, mem_free_mb="lots")],
    [node_row(0, peak=[1])], [node_row(0, until="then")]])
def test_a_frame_without_usable_node_rows_changes_nothing(cfg, rows):
    MH.keep_node_rows(cfg, "box", rows, now=NOW)
    assert not MH.node_path(cfg, "box").exists()


def test_keeping_node_rows_never_raises(cfg, monkeypatch):
    def boom(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(MH, "thin", boom)
    MH.keep_node_rows(cfg, "box", [node_row(0)], now=NOW)


def test_held_names_the_newest_node_row_within_64_entries(cfg):
    MH.keep_rows(cfg, "box", [frame_row(i, f"h{i:02d}") for i in range(70)], now=NOW)
    assert len(MH.held(cfg, "box")) == 64
    MH.keep_node_rows(cfg, "box", [node_row(30), node_row(600)], now=NOW)
    got = MH.held(cfg, "box")
    assert len(got) == 64 and got.pop("slurm:nodes") == after(600).isoformat()
    assert set(got) == {f"h{i:02d}" for i in range(7, 70)}
    assert len(WS._after({"machine_after": MH.held(cfg, "box")})) == 64


def frame_nodes(cfg, held):
    sampler = WS.start(cfg, "slurm", {} if held is None else {"machine_after": held})
    sampler.stop()
    return [(r["node"], r["at"]) for r in sampler.node_rows()]


def test_the_frames_node_rows_are_those_not_held_in_whole_samples(cfg, monkeypatch):
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    assert frame_nodes(cfg, {}) == []                               # no node file
    rows = [node_row(s, n) for s in (1200, 0, 600) for n in ("a", "b")]
    write_node_rows(cfg, rows)
    every = [(n, node_row(s)["at"]) for s in (0, 600, 1200) for n in ("a", "b")]
    assert frame_nodes(cfg, {}) == every                            # oldest first
    assert frame_nodes(cfg, {"slurm:nodes": after(600).isoformat()}) == every[4:]
    assert frame_nodes(cfg, {"slurm:nodes": after(1200).isoformat()}) == []
    assert frame_nodes(cfg, None) == []                             # an older coordinator
    for limit, sent in ((6, 6), (5, 4), (4, 4), (3, 2), (1, 2)):    # at least one sample
        monkeypatch.setattr(WS, "NODE_ROWS_MAX", limit)
        assert frame_nodes(cfg, {}) == every[:sent]
    assert frame_nodes(cfg, {"slurm:nodes": after(0).isoformat()}) == every[2:4]    # the rest


def test_the_node_files_are_counted_with_the_timeline():
    for name in ("slurm-nodes.jsonl", "slurm-nodes-box.jsonl", "slurm-nodes-state.json"):
        assert DU.classify((name,)) == "system-timeline"


def test_an_error_in_the_node_sample_or_node_rows_ends_nothing(cfg, proc, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("boom")
    sampler_lock(cfg, age=dt.timedelta(0))
    fd = WS._hold(WS.lock_path(cfg, WS.host_name()))
    monkeypatch.setattr(MH, "node_sample", boom)
    try:
        given = {**cfg, "agentic": {"workers": {"executor": "slurm"}}}
        assert WS._Idle(given, WS.host_name(), fd).wake(NOW) is None
    finally:
        os.close(fd)
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    sampler = WS.start(cfg, "slurm", {"machine_after": {}})
    monkeypatch.setattr(MH, "read", boom)
    sampler.stop()
    assert sampler.node_rows() == [] and WS.NODE_ROWS_MAX == 5000


def test_a_foreign_row_in_a_kept_node_file_is_not_summed(cfg):
    file = MH.node_path(cfg, "box")
    good = node_row(0, worker="box")
    file.write_text("".join(json.dumps(r) + "\n" for r in (
        good, {**good, "load": None}, {**good, "node": 5}, {**good, "worker": None})) + "torn")
    got = MH.workers(cfg, since=after(-60), until=after(60))
    assert got["box"]["nodes"]["n1"]["rows"] == 1


def deliver(cfg, *, now=NOW) -> list:
    """One job's frame of node rows, as this data directory would send it to a coordinator that
    keeps them under `box`."""
    sampler = WS.start(cfg, "slurm", {"machine_after": MH.held(cfg, "box")})
    sampler.stop()
    rows = sampler.node_rows()
    MH.keep_node_rows(cfg, "box", rows, now=now)
    return rows


def kept_rows(cfg) -> list:
    return MH.read(cfg, MH.node_path(cfg, "box"))


@pytest.mark.parametrize("first_now", [after(HOUR + 1800), NOW],
                         ids=["held-raw", "held-merged"])
def test_an_hour_the_worker_merged_after_a_part_was_sent_arrives_whole(cfg, monkeypatch,
                                                                      first_now):
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    early = [node_row(HOUR + s) for s in (0, 600, 1200)]
    write_node_rows(cfg, early)
    assert deliver(cfg, now=first_now) == early
    write_node_rows(cfg, early + [node_row(HOUR + 1800, load=9.0), node_row(HOUR + 2400),
                                  node_row(HOUR + 3000)])
    MH._thin_nodes(cfg, NOW, MH.node_path(cfg))             # more than 24 hours later
    (merged,) = node_rows(cfg)
    assert (merged["at"], merged["until"]) == (early[0]["at"], node_row(HOUR + 3000)["at"])
    assert deliver(cfg) == [merged]
    (got,) = kept_rows(cfg)
    assert (got["n"], got["peak"], got["cost_ms"]) == (6, {"load": 9.0}, 6.0)
    assert (got["at"], got["until"], got["load"]) == (merged["at"], merged["until"], merged["load"])
    assert deliver(cfg) == []
    MH.keep_node_rows(cfg, "box", [merged], now=NOW)        # replayed
    MH.keep_node_rows(cfg, "box", early, now=NOW)
    assert kept_rows(cfg) == [got]


def test_a_merged_row_replaces_only_the_held_rows_it_covers(cfg):
    """The worker no longer has the hour's first sample: the held one stays."""
    MH.keep_node_rows(cfg, "box", [node_row(HOUR), node_row(HOUR + 600)], now=after(HOUR + 900))
    MH.keep_node_rows(cfg, "box", [node_row(HOUR + 600, n=2, cost_ms=2.0,
                                            until=node_row(HOUR + 1200)["at"])], now=NOW)
    (got,) = kept_rows(cfg)
    assert (got["n"], got["cost_ms"]) == (3, 3.0)
    assert (got["at"], got["until"]) == (node_row(HOUR)["at"], node_row(HOUR + 1200)["at"])


@pytest.mark.parametrize("b_last", [2400, 3000, 3300])
def test_merged_rows_over_one_frames_limit_all_arrive(cfg, monkeypatch, b_last):
    """Node `a`'s merged row starts first; `b`'s ends before, with or after it."""
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    monkeypatch.setattr(WS, "NODE_ROWS_MAX", 1)
    write_node_rows(cfg, [node_row(HOUR, "a"), node_row(HOUR + 3000, "a"),
                          node_row(HOUR + 600, "b"), node_row(HOUR + b_last, "b")])
    MH._thin_nodes(cfg, NOW, MH.node_path(cfg))
    assert len(node_rows(cfg)) == 2
    for _ in range(3):
        deliver(cfg)
    assert sorted((r["node"], r["n"]) for r in kept_rows(cfg)) == [("a", 2), ("b", 2)]
    assert deliver(cfg) == []


def test_a_node_rows_cost_includes_the_sinfo_childs_cpu_time(cfg, sinfo, monkeypatch):
    child = SimpleNamespace(ru_utime=5.0, ru_stime=1.0)

    def getrusage(who):
        assert who == MH.resource.RUSAGE_CHILDREN
        return SimpleNamespace(**vars(child))
    stub = ES._run

    def run(*a, **kw):                          # the call's child uses 3 s of cpu
        child.ru_utime += 2.0
        child.ru_stime += 1.0
        return stub(*a, **kw)
    ask(cfg, 0)
    monkeypatch.setattr(MH.resource, "getrusage", getrusage)
    monkeypatch.setattr(ES, "_run", run)
    ((row,),) = ask(cfg, 600)
    assert 3000 <= row["cost_ms"] < 3500


# ---- SPEC-0972: idle-on, and whether the restart line ran ----------------------------------------

def lock_state(cfg) -> tuple:
    path = WS.lock_path(cfg, WS.host_name())
    return path.stat().st_mtime_ns, path.read_bytes()


def idle_on_command(cfg, monkeypatch) -> None:
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    got = CliRunner().invoke(cli, ["worker", "idle-on"])
    assert got.exit_code == 0, got.output


def test_idle_on_starts_one_sampler_beside_a_lock_file_nobody_holds(cfg, spawned, crontab,
                                                                    monkeypatch):
    sampler_lock(cfg, age=dt.timedelta(days=2))
    before = lock_state(cfg)
    idle_on_command(cfg, monkeypatch)
    assert spawned == [1] and lock_state(cfg) == before
    assert crontab.calls() == [] and not MH.read(cfg, MH.named_path(cfg, WS.host_name()))


def test_idle_on_starts_none_beside_a_running_sampler(cfg, spawned, held_lock, monkeypatch):
    before = lock_state(cfg)
    idle_on_command(cfg, monkeypatch)
    assert spawned == [] and lock_state(cfg) == before


def test_idle_on_without_a_lock_file_starts_nothing_and_creates_none(cfg, spawned, monkeypatch):
    idle_on_command(cfg, monkeypatch)
    assert spawned == [] and not WS.lock_path(cfg, WS.host_name()).exists()


def test_idle_on_does_nothing_with_the_sampler_off(cfg, spawned, monkeypatch):
    sampler_lock(cfg)
    before = lock_state(cfg)
    monkeypatch.setenv(WS.OFF_ENV, "0")
    idle_on_command(cfg, monkeypatch)
    assert spawned == [] and lock_state(cfg) == before


def test_idle_on_exits_0_when_the_sampler_cannot_be_started(cfg, spawned, monkeypatch):
    sampler_lock(cfg)

    def fails(cfg):
        raise OSError("no processes")
    monkeypatch.setattr(WS, "_spawn", fails)
    idle_on_command(cfg, monkeypatch)


@pytest.fixture
def bootproc(tmp_path, monkeypatch):
    """A `/proc` of the test's own: `bootproc(boot, uptime)` is what it reads now; None: no file."""
    root = tmp_path / "boxproc"
    (root / "sys" / "kernel" / "random").mkdir(parents=True)
    monkeypatch.setenv(WS.PROC_ENV, str(root))

    def now(boot="boot-a", uptime=1000.0):
        for path, text in ((root / "sys" / "kernel" / "random" / "boot_id", boot),
                           (root / "uptime", None if uptime is None else f"{uptime} 1.0")):
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(f"{text}\n")
    now()
    return now


def booted(cfg) -> dict | None:
    path = WS.boot_path(cfg, WS.host_name())
    return json.loads(path.read_text()) if path.exists() else None


def start_line(cfg, monkeypatch) -> None:
    """What the crontab line runs."""
    monkeypatch.setattr("nightwright.config.load_config", lambda: cfg)
    assert WS.main(["--start"]) == 0


def test_the_boot_file_follows_the_restart_line(cfg, spawned, crontab, bootproc, monkeypatch):
    path = WS.boot_path(cfg, WS.host_name())
    assert path == S.agentic_dir(cfg) / f"machine-boot-{WS.host_name()}"
    WS.ensure_idle(cfg, 2)                                  # the first write
    assert booted(cfg) == {"line": "boot-a", "ran": None}
    bootproc("boot-b")
    WS.ensure_idle(cfg, 2)                                  # the line is there already
    assert booted(cfg) == {"line": "boot-a", "ran": None}
    start_line(cfg, monkeypatch)
    assert booted(cfg) == {"line": "boot-a", "ran": "boot-b"}
    bootproc("boot-c")
    crontab.put(b"MAILTO=x\n")                             # the user took the line out
    WS.ensure_idle(cfg, 2)
    assert booted(cfg) == {"line": "boot-c", "ran": None}
    assert WS.idle_off(cfg) and booted(cfg) is None


def test_a_line_that_was_there_without_a_boot_file_is_given_this_boot(cfg, spawned, crontab, bootproc):
    WS.ensure_idle(cfg, 2)
    WS.boot_path(cfg, WS.host_name()).unlink()              # a line an older nw wrote
    bootproc("boot-b")
    WS.ensure_idle(cfg, 2)
    assert booted(cfg) == {"line": "boot-b"} and crontab.writes() == 1


def test_a_refused_line_or_an_unreadable_boot_id_leaves_no_boot_file(cfg, spawned, crontab, bootproc):
    crontab.mode("exit 1")
    WS.ensure_idle(cfg, 2)
    assert booted(cfg) is None
    (crontab.dir / "mode").unlink()
    bootproc(boot=None)
    WS.ensure_idle(cfg, 2)
    assert restart_outcome(cfg) == "cron" and booted(cfg) is None


def test_a_line_that_could_not_be_taken_out_keeps_its_boot_file(cfg, spawned, crontab, bootproc):
    WS.ensure_idle(cfg, 2)
    crontab.mode("exit 1")
    assert not WS.idle_off(cfg)
    assert booted(cfg) == {"line": "boot-a", "ran": None}


def test_start_without_a_restart_line_of_nws_records_nothing(cfg, spawned, bootproc, monkeypatch):
    start_line(cfg, monkeypatch)
    assert booted(cfg) is None and not WS.restart_path(cfg, WS.host_name()).exists()


@pytest.mark.parametrize("boot,uptime,ran,said", [
    ("boot-b", 1000.0, False, "cron_missed"),
    ("boot-b", 300.0, False, "cron_missed"),
    ("boot-b", 299.9, False, "cron"),               # cron may not have run it yet
    ("boot-b", 1000.0, True, "cron"),               # it ran in this boot
    ("boot-a", 1000.0, False, "cron"),              # written in this boot
    (None, 1000.0, False, "cron"),                  # nothing is judged
    ("boot-b", None, False, "cron"),
    ("boot-b", "soon", False, "cron"),
], ids=["missed", "at-300s", "early", "ran", "written", "no-boot-id", "no-uptime", "bad-uptime"])
def test_idle_restart_says_when_the_last_restart_did_not_run_the_line(
        cfg, spawned, crontab, bootproc, monkeypatch, boot, uptime, ran, said):
    WS.ensure_idle(cfg, 2)
    bootproc("boot-b")
    if ran:
        start_line(cfg, monkeypatch)
    bootproc(boot, uptime)
    before = booted(cfg), restart_outcome(cfg), crontab.calls()

    def forbidden(*a, **kw):
        raise AssertionError("not allowed")
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    assert WS.idle_restart(cfg) == said
    assert (booted(cfg), restart_outcome(cfg), crontab.calls()) == before


@pytest.mark.parametrize("text", [None, "", "torn", "[1]", "{}"],
                         ids=["missing", "empty", "torn", "list", "no-line"])
def test_a_boot_file_that_cannot_be_read_judges_nothing(cfg, spawned, crontab, bootproc, text):
    WS.ensure_idle(cfg, 2)
    path = WS.boot_path(cfg, WS.host_name())
    path.unlink()
    if text is not None:
        path.write_text(text)
    bootproc("boot-b")
    assert WS.idle_restart(cfg) == "cron"


def test_a_missed_line_with_a_boot_unit_is_unit(cfg, spawned, crontab, bootproc, linger, monkeypatch):
    WS.ensure_idle(cfg, 2)
    bootproc("boot-b")
    assert WS.idle_restart(cfg) == "unit"
    (linger / LM.user_name()).unlink()
    assert WS.idle_restart(cfg) == "cron_missed"
    with monkeypatch.context() as m:
        m.setenv(WS.CRONTAB_ENV, "")                        # no `crontab` any more
        assert WS.idle_restart(cfg) == "no_crontab"


def test_a_boot_file_that_cannot_be_written_fails_neither_the_job_nor_the_start(
        cfg, spawned, crontab, bootproc, monkeypatch):
    path = WS.boot_path(cfg, WS.host_name())
    path.mkdir(parents=True)
    WS.ensure_idle(cfg, 2)
    assert restart_outcome(cfg) == "cron" and spawned == [1]
    start_line(cfg, monkeypatch)
    assert spawned == [1, 1] and WS.idle_restart(cfg) == "cron"


def test_start_records_its_boot_only_under_the_hosts_lock(cfg, spawned, crontab, bootproc,
                                                          monkeypatch):
    WS.ensure_idle(cfg, 2)
    bootproc("boot-b")
    monkeypatch.setattr("nightwright.config.load_config", lambda: cfg)
    thread = threading.Thread(target=WS.main, args=(["--start"],))
    with open(WS.restart_path(cfg, WS.host_name())) as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        thread.start()
        thread.join(0.3)
        assert thread.is_alive() and booted(cfg)["ran"] is None
    join(thread)
    assert booted(cfg) == {"line": "boot-a", "ran": "boot-b"}


def test_the_boot_is_read_from_proc_unless_a_directory_is_named(monkeypatch):
    real = Path("/proc/sys/kernel/random/boot_id")
    if not real.exists():
        pytest.skip("no /proc")
    monkeypatch.delenv(WS.PROC_ENV, raising=False)
    assert WS._boot_id() == real.read_text().strip() and WS._uptime_s() > 0


def test_a_line_that_ran_after_an_earlier_restart_but_not_the_last_one_is_missed(
        cfg, spawned, crontab, bootproc, monkeypatch):
    WS.ensure_idle(cfg, 2)                                  # written in boot-a
    bootproc("boot-b")
    start_line(cfg, monkeypatch)                            # cron ran it
    assert WS.idle_restart(cfg) == "cron"
    bootproc("boot-c")                                      # and after this restart it did not
    assert WS.idle_restart(cfg) == "cron_missed"


def test_a_stale_line_of_nws_that_is_replaced_counts_as_written_anew(cfg, spawned, crontab,
                                                                    bootproc, monkeypatch):
    WS.ensure_idle(cfg, 2)
    bootproc("boot-b")
    start_line(cfg, monkeypatch)
    crontab.put(b"@reboot /old/python --start " + WS._mark(cfg) + b"\n")
    bootproc("boot-c")
    assert WS.idle_restart(cfg) == "cron_missed"
    WS.ensure_idle(cfg, 2)
    assert crontab.lines() == [wanted(cfg)]
    assert booted(cfg) == {"line": "boot-c", "ran": None}
    assert WS.idle_restart(cfg) == "cron"
