"""SPEC-0890: a worker without Slurm measures its runs and its box, over the loopback worker.

The worker processes get a fake linger directory, runtime directory, cgroup root and
`systemd-run`, put in place by a `sitecustomize` on their `PYTHONPATH`. The `real` test uses the
user's systemd manager instead (skipped without one and cgroup v2)."""
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

import pytest
from click.testing import CliRunner
from crontab_stub import Crontab
from waits import join, until

from nightwright.agentic import data_usage as DU
from nightwright.agentic import events as EV
from nightwright.agentic import executor_slurm as ES
from nightwright.agentic import gates as G
from nightwright.agentic import local_memory as LM
from nightwright.agentic import machine_history as MH
from nightwright.agentic import oom_notes
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import runner as R
from nightwright.agentic import runproc as RP
from nightwright.agentic import store as S
from nightwright.agentic import worker as W
from nightwright.agentic import worker_job as WJ
from nightwright.agentic import worker_samples as WS
from nightwright.agentic import workers as WK
from nightwright.cli import cli

from remote_support import (CID, VERDICT, Remote, _gate, _req, _script, _short_runtime_dir,
                            _world)
from slurm_fake import SlurmFake
from test_gate_infra_outcomes import _frame, _job, _slurm_error

pytestmark = pytest.mark.remote

USER = LM.user_name()

# what `systemd-run` is to these workers: it records argv and env, makes the scope's cgroup
# under the fake root and execs what follows `--`; the probe gets the limit it expects
_SYSTEMD_RUN = f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
command = args[args.index("--") + 1:]
if "memory.max" in command[-1]:
    print({LM.MIN_MB} * 2**20)
    sys.exit(0)
fake = os.path.dirname(os.path.abspath(__file__))
unit = next(a.split("=", 1)[1] for a in args if a.startswith("--unit="))
with open(fake + "/argv.jsonl", "a") as f:
    f.write(json.dumps({{"argv": args, "bus": os.environ.get("XDG_RUNTIME_DIR")}}) + "\\n")
uid = os.getuid()
d = f"{{fake}}/cgroup/user.slice/user-{{uid}}.slice/user@{{uid}}.service/app.slice/{{unit}}"
os.makedirs(d)
for name, text in (("memory.peak", "314572800"), ("cpu.stat", "usage_usec 2500000"),
                   ("io.stat", "259:999 rbytes=10485760 wbytes=4194304"),
                   ("memory.events", "oom_kill " + (open(fake + "/kills").read()
                                     if os.path.exists(fake + "/kills") else "0")),
                   ("cpu.pressure", "some avg10=0 avg60=0 avg300=0 total=1500000")):
    with open(f"{{d}}/{{name}}", "w") as f:
        f.write(text + "\\n")
os.execvp(command[0], command)
"""

USED = {"scope_peak_mb": 300.0, "scope_cpu_s": 2.5, "disk_read_mb": 10.0,
        "disk_write_mb": 4.0, "stall_s": {"cpu": 1.5}, "oom_kills": 0}


class Fake:
    def __init__(self, tmp: Path):
        self.dir = tmp / "fake"
        self.linger, self.bus = self.dir / "linger", self.dir / "run"
        self.linger.mkdir(parents=True)
        (self.linger / USER).touch()
        (self.bus / str(os.getuid())).mkdir(parents=True)
        (self.dir / "argv.jsonl").write_text("")
        p = self.dir / "systemd-run"
        p.write_text(_SYSTEMD_RUN)
        p.chmod(0o755)
        _script(self.dir / "systemctl", "echo ActiveState=inactive")
        _script(self.dir / "journalctl", "exit 0")
        (self.dir / "sitecustomize.py").write_text(
            "from nightwright.agentic import local_memory as LM, resource_meter as RSM\n"
            f"LM.LINGER_DIR = {str(self.linger)!r}\n"
            f"LM.RUNTIME_ROOT = {str(self.bus)!r}\n"
            f"RSM.CGROUP_ROOT = {str(self.dir / 'cgroup')!r}\n"
            # a persona's wrapper gets a bare environment: hand it this file too
            "from nightwright.agentic import runner as R\n"
            "_env = R.wrapper_env\n"
            f"R.wrapper_env = lambda req: {{**_env(req), 'PYTHONPATH': {str(self.dir)!r}}}\n")

    @property
    def runtime_dir(self) -> str:
        return f"{self.bus}/{os.getuid()}"

    def scopes(self) -> list:
        return [json.loads(ln) for ln in (self.dir / "argv.jsonl").read_text().splitlines()]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    f = Fake(tmp_path)
    monkeypatch.delenv(LM.OFF_ENV)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    monkeypatch.setenv("PATH", f"{f.dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
        filter(None, [str(f.dir), os.environ.get("PYTHONPATH")])))
    return f


def remote_gates_run(tmp_path, gates):
    w = _world(tmp_path)
    r = Remote(w)
    r.register()
    project = {"project": "demo", "base": "main", "gates": gates}
    S.child_tmp(w.cfg, CID, "test").mkdir(parents=True, exist_ok=True)
    out = RG.run("box", project, w.state, w.cfg, 1, "test")
    assert out.run is not None, out.failure
    return w, r, out.run


def results(run) -> dict:
    return {g.name: g for g in run.results}


# ---- gates --------------------------------------------------------------------------------------

WHERE = ("worker_wait_s", "worker_host", "worker_started_at", "worker_ended_at")


def test_a_worker_gate_event_says_where_and_when_the_job_ran(tmp_path, fake):
    """SPEC-0979; a local run's event says none of it."""
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "sleep 0.1")])
    payload = G.job_payload(run)
    assert payload["worker_host"] == WS.host_name() and payload["worker"] == "box"
    frames = {f["type"]: f for f in r.frames()}
    assert frames["started"]["host"] == WS.host_name()
    assert (payload["worker_started_at"], payload["worker_ended_at"]) == \
        (frames["started"]["at"], frames["done"]["at"])
    assert payload["worker_wait_s"] == frames["started"]["slot_wait_s"]
    project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
    local = G.job_payload(G.run_all(project, w.state, w.cfg, seq=2, local=True))
    assert local["ok"] and "worker" not in local and not set(WHERE) & set(local)


@pytest.mark.parametrize("state", ["OUT_OF_MEMORY", "TIMEOUT"])
def test_the_event_of_a_job_slurm_ended_says_where_and_when_it_ran(tmp_path, state):
    _cfg, job = _job(tmp_path)
    began, ended = at(0), at(600)
    job.feed(_frame(1, "started", slot_wait_s=42.5, host="n7", at=began))
    payload = G.job_payload(job.feed({**_slurm_error(2, state), "at": ended}))
    assert [payload[k] for k in WHERE] == [42.5, "n7", began, ended]
    assert {r["duration_s"] for r in payload["results"]} == {0.0}


@pytest.mark.parametrize("frames", [
    [{"slot_wait_s": 1.0}],                                     # a worker on an older nw
    [{"slot_wait_s": 1.0, "host": ""}],
    [{"slot_wait_s": 1.0, "host": 7}],
    [],                                                         # ended before it started
    [{"slot_wait_s": 1.0, "host": "n7"}, "attempt"],            # requeued, then never started
])
def test_without_a_named_host_the_event_says_nothing_of_where(tmp_path, frames):
    _cfg, job = _job(tmp_path)
    for n, frame in enumerate(frames, 1):
        job.feed(_frame(n, "attempt", attempt=2) if frame == "attempt"
                 else _frame(n, "started", at=at(0), **frame))
    run = job.feed({**_slurm_error(len(frames) + 1, "TIMEOUT"), "at": at(600)})
    payload = G.job_payload(run)
    assert payload["worker"] == "box" and not set(WHERE) & set(payload)


def test_a_frame_time_that_cannot_be_read_is_left_empty(tmp_path):
    _cfg, job = _job(tmp_path)
    job.feed(_frame(1, "started", slot_wait_s=0.0, host="n7", at="soon"))
    payload = G.job_payload(job.feed(_slurm_error(2, "TIMEOUT")))          # no `at` at all
    assert [payload[k] for k in WHERE] == [0.0, "n7", None, None]


def test_a_worker_gate_records_its_scope_and_the_box_is_sampled(tmp_path, fake):
    envf = tmp_path / "env"
    w, r, run = remote_gates_run(tmp_path, [_gate("env", f"env > {envf}; sleep 0.3")])
    g = results(run)["env"]
    assert g.ok
    used = g.resources["used"]
    assert {k: used[k] for k in USED} == USED
    assert used["rss_scope"] == "max_process" and used["max_rss_mb"] != 300.0
    assert used["cpu_s"] != 2.5
    (scope,) = fake.scopes()
    argv = scope["argv"]
    assert "OOMPolicy=continue" in argv and not any(a.startswith("Memory") for a in argv)
    assert scope["bus"] == fake.runtime_dir
    assert argv[argv.index("--") + 1:][1:3] == ["-u", "XDG_RUNTIME_DIR"]
    assert "XDG_RUNTIME_DIR" not in envf.read_text()
    done = r.frames()[-1]
    assert done["type"] == "done"
    (row, *_) = done["machine"]
    assert row["host"] == WS.host_name() and row["span_s"] == 0
    assert {"mem_available_mb", "agents", "tests", "cost_ms"} <= set(row)
    (kept,) = MH.read(w.cfg, MH.named_path(w.cfg, "box"))
    assert kept == {**row, "worker": "box"}
    assert MH.read(w.cfg) == []


def test_a_kill_counted_in_a_worker_scope_writes_the_queues_row(tmp_path, fake, monkeypatch):
    (fake.dir / "kills").write_text("2")
    w, r, run = remote_gates_run(tmp_path, [_gate("hungry", "sleep 0.1")])
    assert results(run)["hungry"].resources["used"]["oom_kills"] == 2
    seen = []
    monkeypatch.setattr(Q, "journal", lambda cfg, type_, **kw: seen.append((type_, kw)))
    oom_notes.note(w.cfg, CID, "gate.run",
                   {"results": [asdict(g) for g in run.results], "worker": run.worker})
    ((type_, row),) = seen
    assert (type_, row["machine"], row["what"], row["count"]) == ("oom_kill", "box",
                                                                  "gate hungry", 2)


def test_a_sigkilled_worker_gate_is_explained_and_not_infra(tmp_path, fake):
    _script(fake.dir / "journalctl", "echo 'The kernel OOM killer killed some processes'")
    w, r, run = remote_gates_run(tmp_path, [_gate("hungry", "kill -9 $$")])
    g = results(run)["hungry"]
    assert g.resources["oom"].startswith("out of memory") and g.infra is None


@pytest.mark.parametrize("why", ["no_linger", "no_runtime_dir", "slurm_env"])
def test_no_scope_and_the_same_outcome_without_what_it_needs(tmp_path, fake, monkeypatch, why):
    if why == "no_linger":
        (fake.linger / USER).unlink()
    elif why == "no_runtime_dir":
        (fake.bus / str(os.getuid())).rmdir()
    else:
        monkeypatch.setenv("SLURM_JOB_ID", "77")
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "echo hi"),
                                            _gate("bad", "exit 3", required=False)])
    got = results(run)
    assert got["ok"].ok and got["bad"].exit_code == 3 and fake.scopes() == []
    assert not {"scope_peak_mb", "scope_cpu_s"} & set(got["ok"].resources["used"])


def test_a_metered_gate_times_out_as_before(tmp_path, fake):
    w, r, run = remote_gates_run(tmp_path, [_gate("slow", "sleep 30", timeout_s=1)])
    g = results(run)["slow"]
    assert g.timed_out and not g.ok and "oom" not in g.resources
    assert len(fake.scopes()) == 1


def test_a_metered_gate_is_cancelled_as_before(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(LM, "LINGER_DIR", str(fake.linger))
    monkeypatch.setattr(LM, "RUNTIME_ROOT", str(fake.bus))
    stop = threading.Event()
    log = tmp_path / "g.log"
    gate = {**_gate("slow", "echo $$; sleep 30"), LM.METER_KEY: True,
            LM.BUS_KEY: fake.runtime_dir}
    env = {"PATH": os.environ["PATH"]}
    monkeypatch.setattr(G, "_GATE_INHERIT_ENV", type(G._GATE_INHERIT_ENV)("x", default=False))
    threading.Timer(0.5, stop.set).start()
    began = time.monotonic()
    result = G.run_gate(gate, tmp_path, env, log, {}, cut=stop)
    assert result.interrupted and time.monotonic() - began < 20
    assert len(fake.scopes()) == 1
    with pytest.raises(ProcessLookupError):
        os.killpg(int(log.read_text().split()[0]), signal.SIGTERM)


def test_a_local_gate_job_samples_the_box(tmp_path, fake):
    w = _world(tmp_path)
    r = Remote(w)
    bundle = tmp_path / "job.bundle"
    project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
    key, sha, base_sha, have, size = RG.cut({"name": "box", "ssh_argv": [r.ssh], "ssh": "me@box",
                                             "nw": "nw"}, project, w.state, w.cfg, "J-1", bundle)
    h = RG._header(project, w.state, w.cfg, 1, "J-1", key, sha, base_sha, have, size)
    env = {**os.environ, "NW_DATA_DIR": str(r.wdata), "NW_CONFIG_DIR": str(r.wcfgdir),
           "NW_WORKER_FINISH_GC": "0"}          # the SSH allowlist has no `gate-job`
    p = subprocess.run([sys.executable, "-m", "nightwright", "worker", "gate-job"], env=env,
                       capture_output=True,
                       input=json.dumps(h).encode() + b"\n" + bundle.read_bytes())
    frames = [json.loads(ln) for ln in p.stdout.splitlines()]
    assert p.returncode == 0 and frames[-1]["type"] == "done", (p.stdout, p.stderr)
    assert [row["host"] for row in frames[-1]["machine"]] == [WS.host_name()]


def test_a_failing_sampler_fails_nothing(tmp_path, fake):
    (fake.dir / "sitecustomize.py").write_text(
        (fake.dir / "sitecustomize.py").read_text()
        + "from nightwright.agentic import machine_history as MH\n"
          "def boom(*a, **kw): raise RuntimeError('sampler')\n"
          "MH.box_sample = boom\n")
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "echo hi")])
    assert results(run)["ok"].ok and "machine" not in r.frames()[-1]
    assert not MH.named_path(w.cfg, "box").exists()


def test_a_failing_meter_or_store_never_raises(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(LM, "LINGER_DIR", str(fake.linger))
    monkeypatch.setattr(LM, "RUNTIME_ROOT", str(fake.bus))

    def boom(*a, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(LM, "usable", boom)
    assert LM.worker_metering("local") == "no_user_manager"
    cfg = {"data_dir": str(tmp_path / "d")}
    sampler = WS.start(cfg, "local", {})
    monkeypatch.setattr(MH, "read", boom)
    assert sampler.rows() == []
    monkeypatch.setattr(WS.Sampler, "__init__", boom)
    assert WS.start(cfg, "local", {}) is None
    MH.keep_rows(cfg, "box", [{"host": "n", "at": "2026-12-29T12:00:00+00:00"}])


def test_the_bus_is_added_only_for_an_environment_without_it(fake, monkeypatch):
    monkeypatch.setattr(LM, "usable", lambda env: env.get("XDG_RUNTIME_DIR") is not None)
    bare, _ = LM.wrap(["cmd"], None, {}, policy="continue", meter=True, runtime_dir="/r")
    assert bare[bare.index("--") + 1:][1:] == ["-u", "XDG_RUNTIME_DIR", "cmd"]
    own, _ = LM.wrap(["cmd"], None, {"XDG_RUNTIME_DIR": "/mine"}, policy="continue",
                     meter=True, runtime_dir="/r")
    assert own[own.index("--") + 1:] == ["cmd"]
    monkeypatch.setattr(LM, "usable", lambda env: False)
    assert LM.wrap(["cmd"], None, {}, policy="continue", meter=True,
                   runtime_dir="/r") == (["cmd"], None)


def test_a_sigkilled_worker_persona_asks_systemd_over_the_users_bus(monkeypatch):
    asked = []
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(LM, "oom_error", lambda unit, lim, env=None: asked.append(env))
    monkeypatch.setattr(LM, "oom_logged",
                        lambda unit, lim, env=None: asked.append(env) or "out of memory")
    got = RP._resources({"measure": True, "runtime_dir": "/r"}, "u.scope", None, None, 1.0, True)
    assert got == {"used": {"oom_kills": 1}, "oom": "out of memory"}
    assert [env["XDG_RUNTIME_DIR"] for env in asked] == ["/r", "/r"]


def test_a_done_frame_takes_the_newest_rows_since_the_job_started(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    sampler = WS.start(cfg, "local", {})
    sampler.stop()
    file = MH.named_path(cfg, sampler.host)
    stamps = [sampler.since + dt.timedelta(seconds=s) for s in (-60, 30, 60, 90)]
    file.write_text("".join(json.dumps({"host": sampler.host, "at": t.isoformat()}) + "\n"
                            for t in stamps))
    assert [r["at"] for r in sampler.rows()] == [t.isoformat() for t in stamps[1:]]
    monkeypatch.setattr(WS, "ROWS_MAX", 2)
    assert [r["at"] for r in sampler.rows()] == [t.isoformat() for t in stamps[2:]]


# ---- persona runs ------------------------------------------------------------------------------

def persona(w):
    req = _req(w, read_only=True)
    runner = RPS.dispatch(w.cfg, S.read_state(w.cfg, CID), "implement", req)
    assert isinstance(runner, R.RemoteRunner)
    return runner.run(req)


def claude_world(tmp_path, fake, monkeypatch, envf):
    """A campaign and its worker, whose `claude` records its environment in `envf`."""
    result = {"type": "result", "subtype": "success", "is_error": False, "result": "ok",
              "total_cost_usd": 0.0, "structured_output": VERDICT}
    _script(fake.dir / "claude", f"env > {envf}\ncat >/dev/null\necho '{json.dumps(result)}'")
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    w = _world(tmp_path)
    Remote(w).register(kinds=["gate", "persona"])
    return w


def test_a_worker_persona_run_without_lingering_starts_no_scope(tmp_path, fake, monkeypatch):
    (fake.linger / USER).unlink()
    (fake.bus / str(os.getuid())).rmdir()
    w = claude_world(tmp_path, fake, monkeypatch, tmp_path / "penv")
    got = persona(w)
    assert got.worker == "box" and not got.is_error, got.result_text
    assert got.verdict == VERDICT and fake.scopes() == []
    assert not (got.resources or {}).get("used")


def test_a_worker_persona_run_returns_its_usage_and_samples(tmp_path, fake, monkeypatch):
    envf = tmp_path / "penv"
    w = claude_world(tmp_path, fake, monkeypatch, envf)
    got = persona(w)
    assert not got.is_error, got.result_text
    used = got.resources["used"]
    assert (used["max_rss_mb"], used["cpu_s"], used["disk_read_mb"], used["stall_s"]) == \
        (300.0, 2.5, 10.0, {"cpu": 1.5})
    run_json = json.loads((S.runs_dir(w.cfg, CID) / "001-implementer" / "run.json").read_text())
    assert run_json["resources"]["used"] == used
    state = {"project": "demo", "cost": {}}
    etype, payload = Q._record_run(state, "implementer", "001-implementer", got, 1.0)[0]
    assert etype == "run.end" and payload["resources"]["used"] == used
    assert "XDG_RUNTIME_DIR" not in envf.read_text()
    (scope,) = fake.scopes()
    assert "OOMPolicy=continue" in scope["argv"] and scope["bus"] == fake.runtime_dir
    assert not any(a.startswith("Memory") for a in scope["argv"])
    (row,) = MH.read(w.cfg, MH.named_path(w.cfg, "box"))
    assert row["worker"] == "box" and row["agents"] == 1


# ---- what a worker says --------------------------------------------------------------------------

def test_metering_names_the_reason_in_order(fake, monkeypatch):
    monkeypatch.setattr(LM, "LINGER_DIR", str(fake.linger))
    monkeypatch.setattr(LM, "RUNTIME_ROOT", str(fake.bus))
    assert LM.worker_metering("local") == "scope"
    assert LM.worker_metering("slurm") == "slurm"
    (fake.dir / "systemd-run").write_text("#!/bin/sh\nexit 1\n")
    monkeypatch.setattr(LM, "_probed", {})
    assert LM.worker_metering("local") == "no_user_manager"
    (fake.bus / str(os.getuid())).rmdir()
    assert LM.worker_metering("local") == "no_user_manager"
    (fake.linger / USER).unlink()
    assert LM.worker_metering("local") == "no_linger"
    monkeypatch.setenv(LM.OFF_ENV, "1")
    assert LM.worker_metering("local") == "off"
    monkeypatch.setenv("SLURM_JOB_ID", "5")
    assert LM.worker_metering("local") == "slurm"


@pytest.mark.parametrize("executor,metering,said", [
    ("local", "no_linger", "`loginctl enable-linger bob`"),
    ("local", "no_user_manager", "no_user_manager"),
    ("local", "scope", None), ("slurm", "slurm", None), ("local", None, None)])
def test_workers_check_warns_for_a_local_worker_that_cannot_measure(
        tmp_path, monkeypatch, executor, metering, said):
    w = _world(tmp_path)
    info = {**W.info(w.cfg), "executor": executor, "metering": metering, "user": "bob"}
    w_ssh = _script(tmp_path / "info-ssh", f"echo '{json.dumps(info)}'")
    r = Remote(w)
    r.register(ssh=w_ssh)
    monkeypatch.setattr(WK, "_forced_probe", lambda rec: (None, True))
    out = WK.check(w.cfg, r.record())
    mine = [x for x in out["warnings"] if "not measured" in x]
    assert (said is None and not mine) or said in mine[0]
    assert info["metering"] == metering


def test_info_says_how_this_worker_meters(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(LM, "LINGER_DIR", str(fake.linger))
    (fake.linger / USER).unlink()
    got = W.info({"data_dir": str(tmp_path)})
    assert (got["metering"], got["user"]) == ("no_linger", USER)


# ---- counting ------------------------------------------------------------------------------------

def job(cfg, name, kind, *, host=None, pid=None, done=False):
    d = W.jobs_dir(cfg) / name
    d.mkdir(parents=True)
    pid = pid or os.getpid()
    (d / "job.json").write_text(json.dumps({"kind": kind}))
    if host:
        (d / "proc.json").write_text(json.dumps(
            {"pid": pid, "start_ticks": WJ.runproc.start_ticks(pid), "host": host}))
    if done:
        (d / "result.json").write_text("{}")


def test_a_gate_job_without_a_slot_is_counted_as_busy_only(tmp_path):
    import socket
    cfg = {"data_dir": str(tmp_path)}
    assert WS.counts(cfg, "local", 2) == {"agents": 0, "tests": 0}
    job(cfg, "gate-here", "gate", host=socket.gethostname())
    assert WS.counts(cfg, "local", 2) == {"agents": 0, "tests": 0, "busy": True}


@pytest.mark.parametrize("executor,agents,tests", [("slurm", 1, 1), ("local", 1, 0)])
def test_agents_and_tests_are_this_hosts_running_jobs(tmp_path, executor, agents, tests):
    import socket
    cfg, me = {"data_dir": str(tmp_path)}, socket.gethostname()
    job(cfg, "gate-here", "gate", host=me)
    job(cfg, "gate-there", "gate", host="other-node")
    job(cfg, "gate-pending", "gate")
    job(cfg, "gate-done", "gate", host=me, done=True)
    job(cfg, "persona-here", "persona", host=me)
    job(cfg, "persona-there", "persona", host="other-node")
    for kind in ("gate", "persona"):
        gone = subprocess.Popen(["sleep", "30"])        # recorded alive, then it exits
        job(cfg, f"{kind}-exited", kind, host=me, pid=gone.pid)
        gone.kill()
        gone.wait()
        job(cfg, f"{kind}-reused", kind, host=me)       # the pid is now another process's
        record = W.jobs_dir(cfg) / f"{kind}-reused" / "proc.json"
        proc = json.loads(record.read_text())
        record.write_text(json.dumps({**proc, "start_ticks": proc["start_ticks"] + 1}))
    assert WS.counts(cfg, executor, 2) == {"agents": agents, "tests": tests, "busy": True}


def test_local_tests_are_the_held_slots_under_the_limit(tmp_path):
    from nightwright.agentic import gate_slots
    cfg = {"data_dir": str(tmp_path)}
    fds = [gate_slots._lock_slot(cfg, None, n) for n in range(3)]
    try:
        assert WS.counts(cfg, "local", 2)["tests"] == 2
        assert WS.counts(cfg, "local", 4)["tests"] == 3
        assert WS.counts(cfg, "slurm", 4)["tests"] == 0
    finally:
        for fd in fds:
            os.close(fd)


def test_the_new_files_are_counted_with_the_timeline():
    for name in ("machine-samples-box.jsonl", "machine-samples-node1.jsonl",
                 "machine-state-node1.json", "machine-job-node1", "machine-sampler-node1.lock",
                 "machine-restart-node1"):
        assert DU.classify((name,)) == "system-timeline"


# ---- the real kernel -----------------------------------------------------------------------------

@pytest.fixture
def real(tmp_path, monkeypatch):
    """A lingering user is faked; the user manager and cgroups are this machine's."""
    bus = f"/run/user/{os.getuid()}"
    monkeypatch.delenv(LM.OFF_ENV)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    if not (Path("/sys/fs/cgroup/cgroup.controllers").exists() and Path(bus).is_dir()
            and LM.usable(LM.bus_env({"PATH": os.environ["PATH"]}, bus))):
        pytest.skip("no systemd user manager with cgroup v2")
    d = tmp_path / "site"
    d.mkdir()
    (d / USER).touch()
    (d / "sitecustomize.py").write_text(
        "from nightwright.agentic import local_memory as LM\n"
        f"LM.LINGER_DIR = {str(d)!r}\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
        filter(None, [str(d), os.environ.get("PYTHONPATH")])))
    return d


def test_real_gate_and_persona_run_are_read_from_their_scopes(tmp_path, real, monkeypatch):
    work = "head -c 50000000 /dev/zero | tail | wc -c; sleep 1.5"
    (tmp_path / "g").mkdir()
    w, r, run = remote_gates_run(tmp_path / "g", [_gate("work", work)])
    used = results(run)["work"].resources["used"]
    assert used["scope_peak_mb"] > 20 and used["scope_cpu_s"] > 0

    result = {"type": "result", "subtype": "success", "is_error": False, "result": "ok",
              "total_cost_usd": 0.0, "structured_output": VERDICT}
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    _script(bin_ / "claude", f"cat >/dev/null\n{work} >/dev/null\necho '{json.dumps(result)}'")
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    (tmp_path / "p").mkdir()
    w = _world(tmp_path / "p")
    r = Remote(w)
    r.register(kinds=["gate", "persona"])
    got = persona(w)
    assert not got.is_error, got.result_text
    assert got.resources["used"]["max_rss_mb"] > 20 and got.resources["used"]["cpu_s"] > 0


# ---- SPEC-0907: the box between jobs ---------------------------------------------------------------

def samplers_under(tmp: Path) -> list:
    """The pids of the idle samplers whose data directory is under `tmp`."""
    found, under = [], f"NW_DATA_DIR={tmp}/".encode()
    for d in Path("/proc").glob("[0-9]*"):
        try:
            cmd = (d / "cmdline").read_bytes().split(b"\0")
            env = (d / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if WS.MODULE.encode() in cmd and any(e.startswith(under) for e in env):
            found.append(int(d.name))
    return found


@pytest.fixture
def samplers(tmp_path, monkeypatch):
    """Idle samplers on; every one a test started is ended after it."""
    if not Path("/proc/self/environ").exists():
        pytest.skip("no /proc")
    monkeypatch.delenv(WS.OFF_ENV)
    yield lambda: samplers_under(tmp_path)
    for pid in samplers_under(tmp_path):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    until(lambda: not samplers_under(tmp_path))


def held_by_someone(path: Path) -> bool:
    if not path.exists():
        return False
    with open(path) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def gate_job(tmp_path, w, r, job_id, older=False):
    bundle = tmp_path / f"{job_id}.bundle"
    project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
    key, sha, base_sha, have, size = RG.cut({"name": "box", "ssh_argv": [r.ssh], "ssh": "me@box",
                                             "nw": "nw"}, project, w.state, w.cfg, job_id, bundle)
    h = RG._header(project, w.state, w.cfg, 1, job_id, key, sha, base_sha, have, size)
    if older:                                   # a coordinator before SPEC-0907
        del h["payload"]["machine_after"]
    env = {**os.environ, "NW_DATA_DIR": str(r.wdata), "NW_CONFIG_DIR": str(r.wcfgdir),
           "NW_WORKER_FINISH_GC": "0"}
    p = subprocess.run([sys.executable, "-m", "nightwright", "worker", "gate-job"], env=env,
                       capture_output=True,
                       input=json.dumps(h).encode() + b"\n" + bundle.read_bytes())
    frames = [json.loads(ln) for ln in p.stdout.splitlines()]
    assert p.returncode == 0 and frames[-1]["type"] == "done", (p.stdout, p.stderr)
    return frames


def assert_detached(pid: int) -> None:
    assert os.getsid(pid) == pid
    links = {}
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        with contextlib.suppress(OSError):
            links[int(fd.name)] = os.readlink(fd)
    assert [links[n] for n in (0, 1, 2)] == ["/dev/null"] * 3
    assert not [t for t in links.values()
                if t.startswith(("pipe:", "socket:")) or t.endswith("job.lock")]


def test_one_idle_sampler_outlives_a_submitted_job(tmp_path, fake, samplers):
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "true")])
    lock = WS.lock_path(r.wcfg, WS.host_name())
    assert until(lambda: held_by_someone(lock) and len(samplers()) == 1)
    (pid,) = samplers()
    assert_detached(pid)
    stamp = lock.stat().st_mtime_ns
    project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
    assert RG.run("box", project, w.state, w.cfg, 2, "test").run is not None
    assert samplers() == [pid] and lock.stat().st_mtime_ns > stamp
    assert int(lock.read_text()) == r.record()["slots"]


def test_one_idle_sampler_outlives_a_gate_job(tmp_path, fake, samplers):
    w = _world(tmp_path)
    r = Remote(w)
    gate_job(tmp_path, w, r, "J-1")
    lock = WS.lock_path(r.wcfg, WS.host_name())
    assert until(lambda: held_by_someone(lock) and len(samplers()) == 1)
    (pid,) = samplers()
    assert_detached(pid)
    assert int(lock.read_text()) >= 1
    gate_job(tmp_path, w, r, "J-2")
    assert samplers() == [pid]


def test_a_row_taken_while_a_gate_job_is_in_checkout_is_not_idle(tmp_path, fake):
    (fake.dir / "sitecustomize.py").write_text(
        (fake.dir / "sitecustomize.py").read_text()
        + "import datetime as dt, time\n"
          "from nightwright.agentic import machine_history as MH, worker as W\n"
          "from nightwright.agentic import worker_samples as WS\n"
          "WS.WAKE_S = 0.05\n"
          "_checkout = W._checkout\n"
          "def checkout(cfg, *a, **kw):\n"
          "    time.sleep(0.5)\n"
          "    later = dt.datetime.now().astimezone() + dt.timedelta(seconds=130)\n"
          "    MH.box_sample(cfg, WS.host_name(), lambda: WS.counts(cfg, 'local', 2), later)\n"
          "    return _checkout(cfg, *a, **kw)\n"
          "W._checkout = checkout\n")
    w = _world(tmp_path)
    r = Remote(w)
    rows = gate_job(tmp_path, w, r, "J-1")[-1]["machine"]
    first = dt.datetime.fromisoformat(rows[0]["at"])
    during = [x for x in rows
              if dt.datetime.fromisoformat(x["at"]) - first >= dt.timedelta(seconds=100)]
    assert during and during[0]["agents"] == during[0]["tests"] == 0
    assert not any("idle" in x for x in rows)


@pytest.mark.parametrize("how", ["off", "fails"])
def test_without_an_idle_sampler_the_job_ends_as_before(tmp_path, fake, samplers, monkeypatch,
                                                        how):
    if how == "off":
        monkeypatch.setenv(WS.OFF_ENV, "0")
    else:
        (fake.dir / "sitecustomize.py").write_text(
            (fake.dir / "sitecustomize.py").read_text()
            + "from nightwright.agentic import worker_samples as WS\n"
              "def boom(cfg): raise OSError('no fork')\n"
              "WS._spawn = boom\n")
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "echo hi"),
                                            _gate("bad", "exit 3", required=False)])
    got = results(run)
    assert got["ok"].ok and got["bad"].exit_code == 3 and r.frames()[-1]["machine"]
    assert samplers() == []


def test_idle_rows_come_back_with_a_later_job_and_are_kept_once(tmp_path, fake, monkeypatch):
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "true")])
    host, project = WS.host_name(), {"project": "demo", "base": "main",
                                     "gates": [_gate("ok", "true")]}
    box, kept = MH.named_path(r.wcfg, host), MH.named_path(w.cfg, "box")
    newest = dt.datetime.fromisoformat(MH.read(w.cfg, kept)[-1]["at"])

    def while_idle(seconds) -> str:
        at = (newest + dt.timedelta(seconds=seconds)).isoformat()
        with open(box, "a") as f:
            f.write(json.dumps({"schema": MH.SCHEMA, "at": at, "host": host, "span_s": 120,
                                "n": 1, "agents": 0, "tests": 0, "idle": True}) + "\n")
        return at

    def job(seq) -> list:
        assert RG.run("box", project, w.state, w.cfg, seq, "test").run is not None
        return [x["at"] for x in r.frames(seq)[-1]["machine"]]

    def held(at) -> int:
        return [x["at"] for x in MH.read(w.cfg, kept)].count(at)

    first, second = while_idle(120), while_idle(240)
    assert {first, second} <= set(job(2))
    assert held(first) == held(second) == 1
    header = json.loads((r.wdata / "agentic" / "worker" / "jobs" / f"{CID}-gate-002-a1"
                         / "header.json").read_text())
    assert header["payload"]["machine_after"] == {host: newest.isoformat()}
    third = while_idle(360)
    with monkeypatch.context() as lost:                 # a frame that is not delivered
        lost.setattr(MH, "keep_rows", lambda *a, **kw: None)
        sent = job(3)
    assert third in sent and not {first, second} & set(sent) and held(third) == 0
    assert third in job(4)
    assert held(third) == held(first) == 1
    report = MH.workers(w.cfg, since=newest - dt.timedelta(hours=1),
                        until=newest + dt.timedelta(hours=1))
    assert report["box"]["idle"]["rows"] == 3


def test_a_persona_job_keeps_the_slot_limit_and_its_header_names_what_is_held(
        tmp_path, fake, samplers, monkeypatch):
    w = claude_world(tmp_path, fake, monkeypatch, tmp_path / "penv")
    at = (dt.datetime.now().astimezone() - dt.timedelta(hours=1)).isoformat()   # kept 90 days
    MH.keep_rows(w.cfg, "box", [{"host": "n1", "at": at}])
    monkeypatch.setattr(MH, "keep_rows", lambda *a, **kw: None)
    lock = WS.lock_path({"data_dir": str(tmp_path / "w" / "wdata")}, WS.host_name())
    lock.parent.mkdir(parents=True)
    lock.write_text("7")                                    # an earlier gate job's limit
    got = persona(w)
    assert not got.is_error, got.result_text
    assert lock.read_text() == "7"                          # a persona job keeps it
    assert until(lambda: held_by_someone(lock) and len(samplers()) == 1)
    (header,) = (tmp_path).rglob("worker/jobs/*/header.json")
    assert json.loads(header.read_text())["payload"]["machine_after"] == {"n1": at}


T0 = dt.datetime(2026, 1, 1, 12, 0).astimezone()


def at(seconds) -> str:
    return (T0 + dt.timedelta(seconds=seconds)).isoformat()


def box_rows(cfg, host, seconds) -> None:
    file = MH.named_path(cfg, host)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps({"host": host, "at": at(s)}) + "\n" for s in seconds))


def test_a_slurm_job_also_returns_the_rows_of_the_host_that_was_reached(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(WS, "host_name", lambda: "compute")
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    box_rows(cfg, "login", (0, 30, 60))
    box_rows(cfg, "compute", (45,))
    box_rows(cfg, "unsampled", (90,))                       # no sampler's lock file
    WS.lock_path(cfg, "login").write_text("2")
    payload = {"machine_after": {"login": at(0)}}
    got = WS.start(cfg, "slurm", payload).rows()
    assert [(x["host"], x["at"]) for x in got] == [
        ("login", at(30)), ("compute", at(45)), ("login", at(60))]
    monkeypatch.setattr(WS, "AFTER_ROWS_MAX", 2)
    assert [x["at"] for x in WS.start(cfg, "slurm", payload).rows()] == [at(45), at(60)]


@pytest.mark.parametrize("payload", [
    {}, {"machine_after": None}, {"machine_after": []}, {"machine_after": "now"},
    {"machine_after": {"n": 5}}, {"machine_after": {"n": "nonsense"}},
    {"machine_after": {"n": None}},
    {"machine_after": {f"n{i}": at(0) for i in range(65)}}])
def test_without_a_usable_machine_after_the_frame_is_as_before(tmp_path, monkeypatch, payload):
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    sampler = WS.start(cfg, "local", payload)
    sampler.stop()
    since = int((sampler.since - T0).total_seconds())
    box_rows(cfg, sampler.host, (since - 60, since + 30))
    box_rows(cfg, "login", (since + 30,))
    WS.lock_path(cfg, "login").write_text("2")
    assert [(x["host"], x["at"]) for x in sampler.rows()] == [(sampler.host, at(since + 30))]


def test_an_empty_machine_after_of_64_or_fewer_takes_every_row(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(MH, "box_sample", lambda *a: None)
    box_rows(cfg, WS.host_name(), (0, 30))
    for payload in ({"machine_after": {}},
                    {"machine_after": {f"n{i}": at(0) for i in range(64)}}):
        assert [x["at"] for x in WS.start(cfg, "local", payload).rows()] == [at(0), at(30)]


def test_headers_that_differ_only_in_machine_after_are_the_same_job(tmp_path):
    w = _world(tmp_path)

    def header(after, seq=1):
        return RG._header({"gates": []}, w.state, w.cfg, seq, "J-1", "k", "0" * 40, "0" * 40, [],
                          0, machine_after=after)
    one, two = header({}), header({"n1": at(0)})
    assert one["payload"]["machine_after"] == {} != two["payload"]["machine_after"]
    assert WJ.header_digest(one) == WJ.header_digest(two)
    old = {**one, "payload": {k: v for k, v in one["payload"].items() if k != "machine_after"}}
    assert WJ.header_digest(old) == WJ.header_digest(two)       # an older coordinator's
    assert WJ.header_digest(header({}, seq=2)) != WJ.header_digest(one)
    assert two["payload"]["machine_after"] == {"n1": at(0)}     # the digest changes nothing


def test_no_idle_row_while_submit_is_still_reading_the_bundle(tmp_path, monkeypatch):
    """A claimed job has no job process and no mark until its upload is in, however long."""
    w, cfg = _world(tmp_path), {"data_dir": str(tmp_path / "box"), "cache_dir": str(tmp_path)}
    monkeypatch.setattr(W, "admission_refusal", lambda cfg: None)
    host, now = WS.host_name(), dt.datetime.now().astimezone()

    def sample(seconds):
        MH.box_sample(cfg, host, lambda: WS.counts(cfg, "local", 2),
                      now + dt.timedelta(seconds=seconds))
    h = RG._header({"gates": []}, w.state, w.cfg, 1, "J-1", "repo-000000000000", "0" * 40,
                   "0" * 40, [], 10)

    class Upload:
        def readline(self, n):
            return json.dumps(h).encode() + b"\n"

        def read(self, n):
            sample(130)
            sample(260)
            return b""                                      # the upload breaks off

    sample(0)
    out = io.BytesIO()
    assert WJ.submit(cfg, Upload(), out) != 0 and b"stdin ended" in out.getvalue()
    sample(390)                                             # the claim is gone again
    rows = MH.read(cfg, MH.named_path(cfg, host))
    assert [r.get("idle", False) for r in rows] == [False, False, False, True]


# ---- SPEC-0963: the restart line ----------------------------------------------------------------

@pytest.fixture
def crontab(tmp_path, monkeypatch):
    return Crontab(tmp_path, monkeypatch)


def quick_wakes(fake) -> None:
    """The idle samplers a job starts wake every 50 ms, not every 120 s."""
    with open(fake.dir / "sitecustomize.py", "a") as f:
        f.write("import threading\n_wait = threading.Event.wait\n"
                "threading.Event.wait = lambda self, timeout=None: "
                "_wait(self, 0.05 if timeout == 120.5 else timeout)\n")


def restart_lines(crontab) -> list:
    return [ln for ln in crontab.lines() if "# nightwright idle samples " in ln]


def run_as_cron(line: str) -> None:
    """The line's command as cron runs it: `/bin/sh`, and only cron's environment."""
    command = line.removeprefix("@reboot ").replace("\\%", "%")
    env = {"HOME": os.environ["HOME"], "LOGNAME": USER, "PATH": "/usr/bin:/bin",
           "SHELL": "/bin/sh"}
    subprocess.run(["/bin/sh", "-c", command], env=env, cwd="/", check=True, timeout=60)


def one_sampler(cfg, samplers) -> int:
    lock = WS.lock_path(cfg, WS.host_name())
    assert until(lambda: held_by_someone(lock) and len(samplers()) == 1)
    (pid,) = samplers()
    return pid


def end(pid: int, samplers) -> None:
    os.kill(pid, signal.SIGKILL)
    assert until(lambda: pid not in samplers())


@pytest.mark.parametrize("path", ["submit", "gate-job"])
def test_a_job_adds_the_restart_line_once_as_the_first_line(tmp_path, fake, samplers, crontab,
                                                            path):
    crontab.put(b"MAILTO=someone\n0 1 * * * true\n")
    if path == "submit":
        w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    else:
        w = _world(tmp_path)
        r = Remote(w)
        gate_job(tmp_path, w, r, "J-1")
    lines = crontab.lines()
    assert lines[1:] == ["MAILTO=someone", "0 1 * * * true"] and restart_lines(crontab) == lines[:1]
    assert f"NW_DATA_DIR={r.wdata} " in lines[0] and f"NW_CONFIG_DIR={r.wcfgdir} " in lines[0]
    assert sys.executable in lines[0]
    gate_job(tmp_path, w, r, "J-2")
    assert crontab.lines() == lines and crontab.writes() == 1


def test_the_restart_line_starts_one_sampler_whose_rows_reach_the_coordinator(
        tmp_path, fake, samplers, crontab):
    w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    (line,) = restart_lines(crontab)
    end(one_sampler(r.wcfg, samplers), samplers)            # the box restarts
    host = WS.host_name()
    box, kept = MH.named_path(r.wcfg, host), MH.named_path(w.cfg, "box")
    newest = dt.datetime.fromisoformat(MH.read(w.cfg, kept)[-1]["at"])
    (S.agentic_dir(r.wcfg) / f"machine-state-{host}.json").unlink()     # a row is due at once
    assert until(lambda: dt.datetime.now().astimezone().replace(microsecond=0) > newest)
    count = len(MH.read(r.wcfg, box))
    run_as_cron(line)
    pid = one_sampler(r.wcfg, samplers)
    assert_detached(pid)
    run_as_cron(line)                                       # starts no second one
    assert until(lambda: samplers() == [pid])
    assert until(lambda: len(MH.read(r.wcfg, box)) == count + 1)
    taken = MH.read(r.wcfg, box)[-1]["at"]
    project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
    assert RG.run("box", project, w.state, w.cfg, 2, "test").run is not None
    assert [x["at"] for x in MH.read(w.cfg, kept)].count(taken) == 1


def test_a_failing_crontab_leaves_the_jobs_outcome_as_before(tmp_path, fake, samplers, crontab):
    crontab.put(b"MAILTO=someone\n")
    crontab.mode("echo 'not allowed' >&2; exit 1")
    w, r, run = remote_gates_run(tmp_path, [_gate("ok", "echo hi"),
                                            _gate("bad", "exit 3", required=False)])
    got = results(run)
    assert got["ok"].ok and got["bad"].exit_code == 3 and r.frames()[-1]["machine"]
    assert crontab.text() == b"MAILTO=someone\n" and crontab.calls()
    one_sampler(r.wcfg, samplers)


def test_a_job_with_the_sampler_off_removes_the_line_and_ends_the_sampler(
        tmp_path, fake, samplers, crontab, monkeypatch):
    quick_wakes(fake)
    crontab.put(b"MAILTO=someone\n")
    w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    one_sampler(r.wcfg, samplers)
    assert restart_lines(crontab)
    monkeypatch.setenv(WS.OFF_ENV, "0")
    gate_job(tmp_path, w, r, "J-2")
    assert crontab.text() == b"MAILTO=someone\n"
    assert until(lambda: samplers() == [])
    assert not WS.lock_path(r.wcfg, WS.host_name()).exists()


def test_removing_a_worker_removes_its_line_and_ends_its_sampler(tmp_path, fake, samplers,
                                                                 crontab, monkeypatch):
    quick_wakes(fake)
    crontab.put(b"MAILTO=someone\n")
    w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    one_sampler(r.wcfg, samplers)
    box = MH.named_path(r.wcfg, WS.host_name())
    rows = MH.read(r.wcfg, box)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: w.cfg)
    got = CliRunner().invoke(cli, ["workers", "rm", "box"])
    assert got.exit_code == 0 and "box: removed" in got.output, got.output
    assert "warning" not in got.output and WK.load(w.cfg) == []
    assert crontab.text() == b"MAILTO=someone\n"
    assert until(lambda: samplers() == [])
    assert MH.read(r.wcfg, box)[:len(rows)] == rows


@pytest.mark.parametrize("how", ["unreachable", "no_command"])
def test_a_worker_that_cannot_be_told_is_removed_with_the_manual_steps(tmp_path, monkeypatch,
                                                                      how):
    w = _world(tmp_path)
    r = Remote(w)
    old = _script(tmp_path / "ssh-old", "echo \"refused: subcommand 'idle-off' is not allowed\" "
                                        ">&2\nexit 2")
    r.register(ssh=r.variants["unreachable"] if how == "unreachable" else old)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: w.cfg)
    got = CliRunner().invoke(cli, ["workers", "rm", "box"])
    assert got.exit_code == 0 and WK.load(w.cfg) == [], got.output
    said = " ".join(got.output.split())
    for words in ("may go on sampling itself", "`nightwright idle samples` line",
                  "`crontab -e`", "`machine-sampler-*.lock`", "`agentic/`",
                  "`nw-idle-samples-*.service`", "`default.target.wants/` link",
                  "`~/.config/systemd/user/`",
                  "connect: refused" if how == "unreachable" else "not allowed"):
        assert words in said


def test_idle_off_passes_the_ssh_command_check_and_takes_no_arguments():
    assert W.check_ssh_command("nw worker idle-off") == ["idle-off"]
    for bad in ("nw worker idle-off x", "nw worker idle-off --force"):
        with pytest.raises(ValueError):
            W.check_ssh_command(bad)


def test_info_and_check_say_whether_the_box_restarts_its_sampler(tmp_path, fake, samplers,
                                                                 crontab, monkeypatch):
    w = _world(tmp_path)
    r = Remote(w)
    r.register()
    monkeypatch.setattr("nightwright.cli.load_config", lambda: w.cfg)

    def said() -> tuple:
        calls = crontab.calls()
        got = CliRunner().invoke(cli, ["workers", "check", "box", "--json"])
        (res,) = json.loads(got.output)
        assert crontab.calls() == calls                     # `info` runs no `crontab`
        warned = [x for x in res["warnings"]        # SPEC-0972: this worker has `idle-on`
                  if "nothing on the box starts sampling after a restart" in x]
        return res["info"]["idle_restart"], len(warned)

    assert said() == ("not_yet", 0)
    gate_job(tmp_path, w, r, "J-1")
    assert said() == ("cron", 0)
    crontab.mode("exit 1")
    gate_job(tmp_path, w, r, "J-2")
    assert said() == ("refused", 1)
    with monkeypatch.context() as m:
        m.setenv(WS.CRONTAB_ENV, "")
        assert said() == ("no_crontab", 1)
    monkeypatch.setenv(WS.OFF_ENV, "0")
    assert said() == ("off", 0)



# ---- SPEC-0969: the boot unit --------------------------------------------------------------------

@pytest.fixture
def lingering(tmp_path, monkeypatch):
    """The loopback worker's user lingers; where its unit files go."""
    d = tmp_path / "linger"
    d.mkdir()
    (d / USER).touch()
    monkeypatch.setenv(WS.LINGER_ENV, str(d))
    units = tmp_path / "units"
    monkeypatch.setenv("NW_SYSTEMD_USER_DIR", str(units))
    return units


def the_unit(units: Path) -> Path:
    (unit,) = units.glob("nw-idle-samples-*.service")
    assert os.readlink(units / "default.target.wants" / unit.name) == f"../{unit.name}"
    return unit


def boot(unit: Path) -> subprocess.Popen:
    """What the user manager does: the `ExecStart` words, in `WorkingDirectory`, with only the
    `Environment=` values added to a minimal environment."""
    env = {"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin"}
    words = {}
    for line in unit.read_text().splitlines():
        key, _, value = line.partition("=")
        if key == "Environment":
            (pair,) = shlex.split(value)
            env.update([pair.replace("%%", "%").split("=", 1)])
        else:
            words[key] = value
    argv = [w.replace("%%", "%") for w in shlex.split(words["ExecStart"])]
    return subprocess.Popen(argv, env=env, cwd=words["WorkingDirectory"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


@pytest.mark.parametrize("path", ["submit", "gate-job"])
def test_a_job_on_a_lingering_worker_leaves_the_boot_unit(tmp_path, fake, samplers, lingering,
                                                          path):
    if path == "submit":
        w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    else:
        w = _world(tmp_path)
        r = Remote(w)
        gate_job(tmp_path, w, r, "J-1")
    unit = the_unit(lingering)
    text = unit.read_text()
    assert f'Environment="NW_DATA_DIR={r.wdata}"\n' in text
    assert f'Environment="NW_CONFIG_DIR={r.wcfgdir}"\n' in text
    first = unit.stat().st_ino
    gate_job(tmp_path, w, r, "J-2")
    assert the_unit(lingering).stat().st_ino == first


def test_the_boot_unit_is_itself_the_sampler_and_its_rows_reach_the_coordinator(
        tmp_path, fake, samplers, lingering):
    w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    unit = the_unit(lingering)
    end(one_sampler(r.wcfg, samplers), samplers)            # the box restarts
    host = WS.host_name()
    box, kept = MH.named_path(r.wcfg, host), MH.named_path(w.cfg, "box")
    newest = dt.datetime.fromisoformat(MH.read(w.cfg, kept)[-1]["at"])
    (S.agentic_dir(r.wcfg) / f"machine-state-{host}.json").unlink()     # a row is due at once
    assert until(lambda: dt.datetime.now().astimezone().replace(microsecond=0) > newest)
    count = len(MH.read(r.wcfg, box))
    started = boot(unit)
    try:
        assert one_sampler(r.wcfg, samplers) == started.pid     # it holds the lock and stays
        assert until(lambda: len(MH.read(r.wcfg, box)) == count + 1)
        second = boot(unit)                                     # one runs already
        assert second.wait(60) == 0
        assert samplers() == [started.pid] and started.poll() is None
        taken = MH.read(r.wcfg, box)[-1]["at"]
        project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
        assert RG.run("box", project, w.state, w.cfg, 2, "test").run is not None
        assert [x["at"] for x in MH.read(w.cfg, kept)].count(taken) == 1
    finally:
        started.kill()
        started.wait(60)
    assert until(lambda: samplers() == [])
    WS.lock_path(r.wcfg, host).unlink()                         # a host without its lock file
    without = boot(unit)
    assert without.wait(60) == 0 and samplers() == []


@pytest.mark.parametrize("how", ["done", "stuck"])
def test_idle_off_removes_the_workers_boot_unit(tmp_path, fake, samplers, lingering, how):
    w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    unit = the_unit(lingering)
    link = lingering / "default.target.wants" / unit.name
    if how == "stuck":
        unit.unlink()
        unit.mkdir()                                        # cannot be unlinked
    said = WK.idle_off(w.cfg, r.record())
    assert not os.path.lexists(link)
    if how == "stuck":
        assert said.startswith("exit 1:") and "could not end idle sampling" in said
    else:
        assert said is None and not os.path.lexists(unit)


# ---- SPEC-0964: the other nodes of a Slurm cluster -------------------------------------------------

def sinfo_line(node: str) -> str:
    return f"{node}|{node}|idle|1.50|16|0/16/0/16|2000|64000"


@pytest.fixture
def cluster(tmp_path, monkeypatch):
    """A fake Slurm with two nodes, whose submitted jobs a thread runs as they come."""
    f = SlurmFake(tmp_path / "slurm").install(monkeypatch)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    f.nodes(sinfo_line("n1"), sinfo_line("n2"))
    ES.forget()
    stop, ran = threading.Event(), set()

    def run_jobs():
        while not stop.wait(0.05):
            for jid in f.ids():
                if jid not in ran and f.job(jid)["state"] == "PENDING":
                    ran.add(jid)
                    f.run(jid)
    thread = threading.Thread(target=run_jobs, daemon=True)
    thread.start()
    yield f
    stop.set()
    join(thread, 60)
    f.close()
    ES.forget()


def slurm_worker(wcfgdir: Path, wdata: Path) -> dict:
    agentic = {"workers": {"min_free_gb": 0, "abort_free_gb": 0, "executor": "slurm"},
               "slurm": {"cache_s": 0}}
    (wcfgdir / "config.yaml").write_text(json.dumps({"agentic": agentic}))
    return {"data_dir": str(wdata), "config_dir": str(wcfgdir), "agentic": agentic}


def ask_slurm(wcfg, *minutes_ago) -> list:
    """The idle sampler's node samples at these times; the `at` of each that wrote rows."""
    now = dt.datetime.now().astimezone()
    found = [MH.node_sample(wcfg, WS.host_name(), now - dt.timedelta(minutes=m))
             for m in minutes_ago]
    return [rows[0]["at"] for rows in found if rows]


def node_keys(rows) -> list:
    return [(x["node"], x["at"]) for x in rows]


PROJECT = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}


def slurm_world(tmp_path):
    w = _world(tmp_path)
    r = Remote(w)
    wcfg = slurm_worker(r.wcfgdir, r.wdata)
    r.register()
    S.child_tmp(w.cfg, CID, "test").mkdir(parents=True, exist_ok=True)

    def job(seq) -> dict:
        out = RG.run("box", PROJECT, w.state, w.cfg, seq, "test")
        assert out.run is not None and results(out.run)["ok"].ok, out.failure
        done = r.frames(seq)[-1]
        assert done["type"] == "done"
        return done

    def kept() -> list:
        return node_keys(MH.read(w.cfg, MH.node_path(w.cfg, "box")))
    return w, r, wcfg, job, kept


def test_node_rows_come_back_with_a_later_gate_job_and_are_kept_once(tmp_path, cluster,
                                                                     monkeypatch):
    w, r, wcfg, job, kept = slurm_world(tmp_path)
    cluster.fail("sinfo", "slurm_load_node: Unable to contact slurm controller")
    assert ask_slurm(wcfg, 70, 60) == []
    assert "slurm_nodes" not in job(1) and kept() == []         # a failing sinfo: as before
    cluster.heal("sinfo")
    (first,) = ask_slurm(wcfg, 50)
    one = [("n1", first), ("n2", first)]
    assert node_keys(job(2)["slurm_nodes"]) == one and kept() == one
    (second,) = ask_slurm(wcfg, 40)
    two = [("n1", second), ("n2", second)]
    with monkeypatch.context() as lost:                         # a frame that is not delivered
        lost.setattr(MH, "keep_node_rows", lambda *a, **kw: None)
        assert node_keys(job(3)["slurm_nodes"]) == two
    header = json.loads((r.wdata / "agentic" / "worker" / "jobs" / f"{CID}-gate-003-a1"
                         / "header.json").read_text())
    assert header["payload"]["machine_after"]["slurm:nodes"] == first
    assert kept() == one
    assert node_keys(job(4)["slurm_nodes"]) == two and kept() == one + two
    assert "slurm_nodes" not in job(5) and kept() == one + two
    now = dt.datetime.now().astimezone()
    report = MH.workers(w.cfg, since=now - dt.timedelta(hours=2), until=now)
    assert {n: v["rows"] for n, v in report["box"]["nodes"].items()} == {"n1": 2, "n2": 2}


def test_node_rows_over_one_frames_limit_come_with_the_next_job(tmp_path, cluster, monkeypatch):
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "from nightwright.agentic import worker_samples as WS\nWS.NODE_ROWS_MAX = 3\n")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(
        filter(None, [str(site), os.environ.get("PYTHONPATH")])))
    w, r, wcfg, job, kept = slurm_world(tmp_path)
    times = ask_slurm(wcfg, 70, 60, 50, 40)
    assert len(times) == 3
    every = [(n, at_) for at_ in times for n in ("n1", "n2")]
    for seq in (1, 2, 3):                                       # one whole sample each
        assert node_keys(job(seq)["slurm_nodes"]) == every[2 * seq - 2:2 * seq]
        assert kept() == every[:2 * seq]


def test_node_rows_come_back_with_a_persona_job(tmp_path, fake, cluster, monkeypatch):
    w = claude_world(tmp_path, fake, monkeypatch, tmp_path / "penv")
    wcfg = slurm_worker(w.tmp / "wcfgdir", w.tmp / "wdata")
    (at_,) = ask_slurm(wcfg, 20, 10)
    got = persona(w)
    assert got.worker == "box" and not got.is_error, got.result_text
    (frames,) = tmp_path.rglob("worker/jobs/*/frames.jsonl")
    done = json.loads(frames.read_text().splitlines()[-1])
    want = [("n1", at_), ("n2", at_)]
    assert done["type"] == "done" and node_keys(done["slurm_nodes"]) == want
    assert node_keys(MH.read(w.cfg, MH.node_path(w.cfg, "box"))) == want


def test_a_coordinator_without_machine_after_gets_no_node_rows(tmp_path, fake):
    w = _world(tmp_path)
    r = Remote(w)
    cfg = {"data_dir": str(r.wdata)}
    MH.node_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    MH.node_path(cfg).write_text(json.dumps(
        {"node": "n1", "at": dt.datetime.now().astimezone().isoformat(), "load": 1.0}) + "\n")
    assert "slurm_nodes" not in gate_job(tmp_path, w, r, "J-old", older=True)[-1]
    assert node_keys(gate_job(tmp_path, w, r, "J-new")[-1]["slurm_nodes"])[0][0] == "n1"


def test_headers_that_differ_only_in_the_held_node_time_are_the_same_job(tmp_path):
    w = _world(tmp_path)

    def header(after):
        return RG._header({"gates": []}, w.state, w.cfg, 1, "J-1", "k", "0" * 40, "0" * 40, [],
                          0, machine_after=after)
    one, two = header({"slurm:nodes": at(0)}), header({"slurm:nodes": at(600)})
    assert WJ.header_digest(one) == WJ.header_digest(two) == WJ.header_digest(header({}))


# ---- SPEC-0972: the runner starts the sampler of a restarted box ---------------------------------

def idle_on_pass(cfg) -> None:
    """A queue tick's pass, and its calls done."""
    Q._run_worker_idle_on(cfg)
    assert until(lambda: not Q._IDLE_ON_CALLS)


def later(cfg) -> None:
    """As if the runner last asked `IDLE_ON_EVERY_S` ago."""
    jp = str(Q.runner_journal_path(cfg))
    for key in [k for k in Q._IDLE_ON_ASKED if k[0] == jp]:
        Q._IDLE_ON_ASKED[key] -= WK.IDLE_ON_EVERY_S


def test_a_queue_pass_starts_the_sampler_again_and_its_rows_reach_the_coordinator(
        tmp_path, fake, samplers):
    w, r, _ = remote_gates_run(tmp_path, [_gate("ok", "true")])
    end(one_sampler(r.wcfg, samplers), samplers)            # the box restarts
    assert WK.check(w.cfg, r.record())["ok"]                # caches the worker's real `info`
    assert "idle-on" in r.record()["info"]["features"]
    host = WS.host_name()
    box, kept = MH.named_path(r.wcfg, host), MH.named_path(w.cfg, "box")
    newest = dt.datetime.fromisoformat(MH.read(w.cfg, kept)[-1]["at"])
    (S.agentic_dir(r.wcfg) / f"machine-state-{host}.json").unlink()     # a row is due at once
    assert until(lambda: dt.datetime.now().astimezone().replace(microsecond=0) > newest)
    count = len(MH.read(r.wcfg, box))
    idle_on_pass(w.cfg)
    pid = one_sampler(r.wcfg, samplers)
    assert_detached(pid)
    assert until(lambda: len(MH.read(r.wcfg, box)) == count + 1)
    taken = MH.read(r.wcfg, box)[-1]["at"]
    project = {"project": "demo", "base": "main", "gates": [_gate("ok", "true")]}
    assert RG.run("box", project, w.state, w.cfg, 2, "test").run is not None
    assert [x["at"] for x in MH.read(w.cfg, kept)].count(taken) == 1


def test_a_queue_tick_asks_the_worker(tmp_path, monkeypatch):
    w = _world(tmp_path)
    r = Remote(w)
    seen = tmp_path / "asked"
    r.register(ssh=_script(tmp_path / "ssh-log", f'echo "$@" >> {seen}'),
               info={"features": ["idle-on"]})
    Q.tick(w.cfg, admit=False)
    assert until(lambda: not Q._IDLE_ON_CALLS)
    assert seen.read_text().splitlines().count("me@box nw worker idle-on") == 1


def registry(cfg, *records) -> None:
    path = WK.path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": WK.SCHEMA, "workers": list(records)}))


def asked_of(tmp_path, name, **kw) -> dict:
    """A registry record whose ssh logs what it is asked in `asked-<name>`."""
    ssh = _script(tmp_path / f"ssh-{name}", f"echo call >> {tmp_path}/asked-{name}")
    return {"name": name, "ssh": f"me@{name}", "slots": 1, "nw": "nw", "ssh_argv": [ssh],
            "info": {"features": ["async", "idle-on"]}, **kw}


def calls(tmp_path, name) -> int:
    path = tmp_path / f"asked-{name}"
    return len(path.read_text().splitlines()) if path.exists() else 0


def test_a_pass_asks_only_due_workers_once_per_900_s(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    since = dt.datetime.now().astimezone().isoformat()
    names = ["due", "draining", "off", "updating", "older", "unchecked"]
    registry(cfg, asked_of(tmp_path, "due"),
             asked_of(tmp_path, "draining", draining=True),     # not for an update
             asked_of(tmp_path, "off", enabled=False),
             asked_of(tmp_path, "updating", draining=True,
                      update_pending={"reason": "update", "since": since}),
             asked_of(tmp_path, "older", info={"features": ["async", "persona"]}),
             {k: v for k, v in asked_of(tmp_path, "unchecked").items() if k != "info"})

    def asked() -> list:
        return [calls(tmp_path, n) for n in names]

    assert WK.IDLE_ON_EVERY_S == 900
    idle_on_pass(cfg)                                   # a runner that has just started
    assert asked() == [1, 1, 0, 0, 0, 0]
    idle_on_pass(cfg)
    assert asked() == [1, 1, 0, 0, 0, 0]
    jp = str(Q.runner_journal_path(cfg))
    for name in ("due", "draining"):                    # 10 s short of the 900
        Q._IDLE_ON_ASKED[(jp, name)] -= 890
    idle_on_pass(cfg)
    assert asked() == [1, 1, 0, 0, 0, 0]
    later(cfg)
    idle_on_pass(cfg)
    assert asked() == [2, 2, 0, 0, 0, 0]


def test_a_failing_call_is_journaled_once_until_one_succeeds(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    broken = tmp_path / "broken"
    ssh = _script(tmp_path / "ssh-flaky",
                  f"if [ -f {broken} ]; then echo refused >&2; exit 2; fi")
    registry(cfg, asked_of(tmp_path, "box", ssh_argv=[ssh]))
    before = WK.path(cfg).read_bytes()

    def journaled() -> list:
        path = Q.runner_journal_path(cfg)
        lines = path.read_text().splitlines() if path.exists() else []
        return [x for x in map(json.loads, lines) if x["kind"] == "worker_idle_on_failed"]

    def again() -> int:
        later(cfg)
        idle_on_pass(cfg)
        return len(journaled())

    events = EV.read_since(cfg, 0)
    broken.touch()
    idle_on_pass(cfg)
    (entry,) = journaled()
    assert entry["worker"] == "box" and entry["error"] == "exit 2: refused"
    assert again() == 1
    assert WK.path(cfg).read_bytes() == before and EV.read_since(cfg, 0) == events
    broken.unlink()
    assert again() == 1                                 # it succeeds
    broken.touch()
    assert again() == 2


def test_each_failing_worker_is_journaled_once(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    registry(cfg, *[asked_of(tmp_path, name, ssh_argv=[_script(tmp_path / f"ssh-no-{name}",
                                                                "exit 2")])
                    for name in ("one", "two")])
    idle_on_pass(cfg)
    later(cfg)
    idle_on_pass(cfg)
    lines = [json.loads(ln) for ln in Q.runner_journal_path(cfg).read_text().splitlines()]
    assert sorted(x["worker"] for x in lines
                  if x["kind"] == "worker_idle_on_failed") == ["one", "two"]


def test_a_timed_out_call_is_journaled_and_leaves_the_record(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data")}
    monkeypatch.setattr(WK, "IDLE_ON_TIMEOUT_S", 0.3)
    registry(cfg, asked_of(tmp_path, "box",
                           ssh_argv=[_script(tmp_path / "ssh-hangs", "exec sleep 30")]))
    before = WK.path(cfg).read_bytes()
    idle_on_pass(cfg)
    lines = [json.loads(ln) for ln in Q.runner_journal_path(cfg).read_text().splitlines()]
    assert [x["error"] for x in lines if x["kind"] == "worker_idle_on_failed"] == \
        ["ssh timed out after 0.3s"]
    assert WK.path(cfg).read_bytes() == before


def test_a_call_that_raises_is_journaled_as_failed(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "data")}
    registry(cfg, asked_of(tmp_path, "box"))

    def boom(cfg, rec):
        raise RuntimeError("no")
    monkeypatch.setattr(WK, "idle_on", boom)
    idle_on_pass(cfg)                                   # and the call is over
    (entry,) = [json.loads(ln) for ln in Q.runner_journal_path(cfg).read_text().splitlines()]
    assert (entry["kind"], entry["error"]) == ("worker_idle_on_failed", "RuntimeError: no")


def test_a_pass_does_not_wait_and_starts_no_second_call(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    go, seen = tmp_path / "go", tmp_path / "asked-slow"
    ssh = _script(tmp_path / "ssh-waits",
                  f"echo call >> {seen}\nwhile [ ! -f {go} ]; do sleep 0.05; done")
    registry(cfg, asked_of(tmp_path, "slow", ssh_argv=[ssh]))
    key = (str(Q.runner_journal_path(cfg)), "slow")
    try:
        Q._run_worker_idle_on(cfg)
        thread = Q._IDLE_ON_CALLS[key]                  # returned with the call still running
        assert until(lambda: calls(tmp_path, "slow") == 1)
        later(cfg)
        Q._run_worker_idle_on(cfg)
        assert Q._IDLE_ON_CALLS[key] is thread and thread.is_alive()
    finally:
        go.touch()
    assert until(lambda: not Q._IDLE_ON_CALLS)
    assert calls(tmp_path, "slow") == 1


def test_an_unreadable_registry_skips_the_pass(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    WK.path(cfg).parent.mkdir(parents=True)
    WK.path(cfg).write_text("{torn")
    Q._run_worker_idle_on(cfg)
    assert not Q._IDLE_ON_CALLS and not Q.runner_journal_path(cfg).exists()
