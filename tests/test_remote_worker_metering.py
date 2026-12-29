"""SPEC-0890: a worker without Slurm measures its runs and its box, over the loopback worker.

The worker processes get a fake linger directory, runtime directory, cgroup root and
`systemd-run`, put in place by a `sitecustomize` on their `PYTHONPATH`. The `real` test uses the
user's systemd manager instead (skipped without one and cgroup v2)."""
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from nightwright.agentic import data_usage as DU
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

from remote_support import (CID, VERDICT, Remote, _gate, _req, _script, _short_runtime_dir,
                            _world)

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
    assert WS.counts(cfg, executor, 2) == {"agents": agents, "tests": tests}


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
                 "machine-state-node1.json"):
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
