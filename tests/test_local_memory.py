"""SPEC-0721: the memory limit of local gates and persona runs. The `real` tests start scopes in
the user's systemd manager (skipped without one) and never allocate more than 300 MB."""
import json
import os
import subprocess
import sys
import time

import pytest

from nightwright.agentic import gates as G
from nightwright.agentic import local_memory as LM
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R

pytestmark = pytest.mark.fast

LIM = {"ram_mb": 100, "swap_mb": 25}
# grows to 300 MB in 10 MB steps
EAT = ("import time\nb = []\nfor _ in range(30):\n    b.append(bytearray(b'x') * (10 << 20))\n"
       "    time.sleep(0.01)\nprint('survived')\n")


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv(LM.OFF_ENV, raising=False)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    monkeypatch.setattr(LM, "_probed", {})


@pytest.fixture
def real(on):
    if not LM.usable():
        pytest.skip("no systemd user manager with a memory controller")


def _cfg(value=None):
    return {"agentic": {} if value is None else {"local_memory_max": value}}


def _gate(cmd, tmp_path, lim=LIM, **kw):
    gate = {"name": "g", "cmd": cmd, "timeout_s": 60, **kw}
    if lim:
        gate[LM.KEY] = lim
    return G.run_gate_with_retries(gate, tmp_path, {}, tmp_path / "001-g.log", {})


def _eat(tmp_path):
    script = tmp_path / "eat.py"
    script.write_text(EAT)
    return f"{sys.executable} {script}"


# ---- the setting ---------------------------------------------------------------------------------

@pytest.mark.parametrize("value,ram", [
    (None, 8000), ("50%", 8000), ("25%", 4000), ("8G", 8192), ("6000M", 6000), ("1M", LM.MIN_MB),
    ("lots", 8000), ("0%", 8000), ("150%", 8000), (8, 8000),       # anything else: the default
])
def test_limit_from_the_setting(on, value, ram):
    assert LM.limit(_cfg(value), total_mb=16000) == {"ram_mb": ram, "swap_mb": ram // 4}


@pytest.mark.parametrize("value", ["off", "none", False])
def test_limit_off(on, value):
    assert LM.limit(_cfg(value), total_mb=16000) is None
    # no limit on the gate, only SPEC-0884's mark: it is still measured
    assert LM.limited({"name": "g"}, _cfg(value)) == {"name": "g", LM.METER_KEY: True}


def test_no_limit_inside_a_slurm_job(on, monkeypatch):
    monkeypatch.setenv("SLURM_JOB_ID", "7")
    assert LM.limit(_cfg("8G")) is None


# ---- the scope -----------------------------------------------------------------------------------

def test_wrap_keeps_the_command_verbatim(monkeypatch):
    monkeypatch.setattr(LM, "usable", lambda env=None: True)
    monkeypatch.setattr(LM, "_binary", lambda name: f"/usr/bin/{name}")
    cmd = ["/bin/sh", "-c", "echo $HOME $$"]
    argv, unit = LM.wrap(cmd, LIM, {}, policy="kill")
    assert argv[argv.index("--") + 1:] == cmd and f"--unit={unit}" in argv
    for a in ("--scope", "--expand-environment=no", "MemoryMax=100M", "MemorySwapMax=25M",
              "OOMPolicy=kill"):
        assert a in argv, a


def test_wrap_of_a_metered_scope_without_a_limit(monkeypatch):
    monkeypatch.setattr(LM, "usable", lambda env=None: True)
    argv, unit = LM.wrap(["x"], None, {}, policy="kill", meter=True)
    assert f"--unit={unit}" in argv and "OOMPolicy=kill" in argv and argv[-1] == "x"
    assert not [a for a in argv if a.startswith(("MemoryMax", "MemorySwapMax"))]
    assert LM.wrap(["x"], None, {}, policy="kill") == (["x"], None)


def test_without_systemd_the_command_runs_plainly(on, monkeypatch, tmp_path):
    monkeypatch.setattr(LM, "_binary", lambda name: None)
    assert LM.wrap(["x"], LIM, {}, policy="kill") == (["x"], None)
    r = _gate("exit 3", tmp_path)
    assert r.exit_code == 3 and r.infra is None and "limit" not in r.resources


def test_a_probe_that_shows_no_limit_means_no_scope(on, monkeypatch):
    """No memory controller: the scope starts, but its `memory.max` is not the limit."""
    monkeypatch.setattr(LM, "_binary", lambda name: "/usr/bin/systemd-run")
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "max\n", "")
    monkeypatch.setattr(LM.subprocess, "run", run)
    assert LM.usable({}) is False and LM.usable({}) is False
    assert len(calls) == 1                              # a failure is kept for a minute


# ---- who gets a limit ----------------------------------------------------------------------------

@pytest.mark.parametrize("on_worker", [False, True])
def test_only_a_local_persona_run_gets_the_limit(tmp_path, monkeypatch, on_worker):
    req = R.RunRequest(persona="implementer", prompt="p", cwd=tmp_path, run_dir=tmp_path / "run",
                       model="m", system_append="", effort=None, max_budget_usd=1.0, timeout_s=60,
                       permission_mode="default", read_only=False, allowed_tools=(), add_dirs=(),
                       json_schema=None, env={})
    (tmp_path / "run").mkdir()

    class Stop(Exception):
        pass

    def popen(*a, **k):
        raise Stop
    monkeypatch.setattr(R.subprocess, "Popen", popen)
    runner = R.ClaudeRunner(memory_limit=LIM)

    def go():
        with pytest.raises(Stop):
            runner.run(req)
    if on_worker:
        R.child_base_context({"PATH": os.environ["PATH"]}).run(go)
    else:
        go()
    launch = json.loads((tmp_path / "run" / "launch.json").read_text())
    assert launch.get("memory_limit") == (None if on_worker else LIM)


def test_select_runner_reads_the_setting(on, monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    for kind in ("claude", "cursor", "pi"):
        assert R.select_runner(_cfg("8G"), kind).memory_limit["ram_mb"] == 8192
        assert R.select_runner(_cfg("off"), kind).memory_limit is None


def test_the_local_gate_run_limits_its_gates(on, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(LM, "wrap",
                        lambda cmd, lim, env, policy: asked.append((lim, policy)) or (cmd, None))
    cfg = {"data_dir": str(tmp_path / "d"), "agentic": {"local_memory_max": "100M"}}
    st = {"id": "SPEC-0001-20261227-aaaa", "project": "P", "spec_id": "SPEC-0001",
          "repo": {"worktree": str(tmp_path), "base": "main"}}
    gates = [{"name": "a", "cmd": "true"}, {"name": "b", "cmd": "true"}]
    assert G.run_all({"gates": gates}, st, cfg, seq=1).ok
    assert asked == [(LIM, "kill")] * 2


# ---- a killed gate -------------------------------------------------------------------------------

@pytest.fixture
def fake_scope(monkeypatch):
    """A scope that is none: the command runs plainly, and systemd says `error` about it."""
    said = {"error": "out of memory: killed at the local memory limit"}
    monkeypatch.setattr(LM, "wrap", lambda cmd, lim, env, policy: (cmd, "x.scope"))
    monkeypatch.setattr(LM, "oom_error", lambda unit, lim, **kw: said["error"])
    return said


def test_a_killed_gate_is_out_of_memory_and_not_retried(fake_scope, tmp_path):
    r = _gate("echo hi; kill -9 $$", tmp_path, retries=2)
    assert (r.ok, r.exit_code, r.infra, r.attempts) == (False, -9, "oom", ())
    assert r.tail == "hi\n" + fake_scope["error"]
    assert r.resources["limit"] == LIM
    side = json.loads((tmp_path / "001-g.json").read_text())
    assert side["error"] == fake_scope["error"]


def test_a_retry_that_runs_out_of_memory_is_not_a_test_failure(fake_scope, tmp_path, monkeypatch):
    ends = iter([None, fake_scope["error"]])            # the first attempt fails on its own
    monkeypatch.setattr(LM, "oom_error", lambda unit, lim, **kw: next(ends))
    r = _gate("test -e again && kill -9 $$; touch again; exit 1", tmp_path, retries=1)
    assert len(r.attempts) == 2 and r.infra == "oom"


def test_an_ordinary_exit_code_does_not_hide_the_kill(fake_scope, tmp_path):
    """SPEC-0982: systemd says the scope was killed for memory; the command exited first."""
    r = _gate("echo hi; exit 1", tmp_path, retries=2)
    assert (r.exit_code, r.infra, r.attempts) == (1, "oom", ())
    assert (tmp_path / "001-g.log").read_text() == f"hi\n{fake_scope['error']}\n"


def test_other_ends_are_not_out_of_memory(fake_scope, tmp_path):
    assert _gate("exit 0", tmp_path).infra is None
    fake_scope["error"] = None                          # a SIGKILL from somebody else
    assert _gate("kill -9 $$", tmp_path).infra is None
    assert _gate("exit 1", tmp_path).infra is None


def test_the_queue_regates_once_then_parks_naming_the_local_limit():
    res = {"name": "test", "ok": False, "required": True, "infra": "oom",
           "resources": {"limit": {"ram_mb": 8192, "swap_mb": 2048}}}
    st = {"last_gate": {"results": [res]}, "counters": {}}
    assert Q.decide_gate_infra(st).reason == "gate_oom_regate"
    step = Q.decide_gate_infra({**st, "counters": {"oom_retries": 1}}, 4096)
    assert (step.kind, step.reason, step.resume_to) == ("park", "gate_oom", "GATING")
    assert "8.0 GB of RAM plus 2.0 GB of swap" in step.detail
    assert "agentic.local_memory_max" in step.detail and "resources.mem" not in step.detail


# ---- against the real systemd --------------------------------------------------------------------

def test_real_gate_over_its_limit_dies_alone(real, tmp_path):
    r = _gate(f"{_eat(tmp_path)}; echo went on", tmp_path)
    assert r.infra == "oom" and not r.ok, r
    assert "went on" not in r.tail and "survived" not in r.tail
    assert "killed at the local memory limit (0.1 GB of RAM" in r.tail


def test_real_gate_under_its_limit_is_unchanged(real, tmp_path):
    r = _gate('X=1; echo "$X $$ $PPID"; ps -o pgid= -p $$; exit 3', tmp_path)
    x, pid, ppid, pgid = r.tail.split()
    assert (r.exit_code, r.infra, x) == (3, None, "1")
    assert int(ppid) == os.getpid() and pgid == pid     # systemd-run is gone, the group is ours
    assert r.resources["used"]["max_rss_mb"] and r.resources["limit"] == LIM


def test_real_timeout_kills_the_whole_scope(real, tmp_path):
    t0 = time.monotonic()
    r = _gate("sleep 300 & echo $!; wait", tmp_path, timeout_s=1)
    assert r.timed_out and r.infra is None and time.monotonic() - t0 < 60
    with pytest.raises(ProcessLookupError):
        os.kill(int(r.tail.split()[0]), 0)


def test_real_agent_survives_the_kill_of_its_command(real, tmp_path):
    """The wrapper's own entry point, with a stand-in agent that starts the runaway."""
    run = tmp_path / "run"
    run.mkdir()
    (run / "prompt.md").write_text("p")
    (run / "request.json").write_text(json.dumps({"timeout_s": 60}))
    (run / "launch.json").write_text(json.dumps({
        "argv": ["/bin/sh", "-c", f"{_eat(tmp_path)}; echo child $?"], "cwd": str(tmp_path),
        "env": {}, "memory_limit": LIM}))
    subprocess.run([sys.executable, "-m", "nightwright.agentic.runproc", str(run)], check=True,
                   timeout=120)
    assert (run / "result.json").read_text().split() == ["child", "137"]
    ex = json.loads((run / "exit.json").read_text())
    assert ex["exit_code"] == 0 and ex["killed_by"] is None
