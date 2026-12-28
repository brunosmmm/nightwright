"""SPEC-0798: `nw gate test` end to end against a loopback worker: the detached child, the
snapshot bundle, the setup step and the failure output."""
import json
import os
import shutil
import subprocess
import sys

import pytest
import waits
from click.testing import CliRunner
from remote_support import Remote, World, _git
from remote_support import _short_runtime_dir  # noqa: F401 -- autouse

from nightwright.agentic import gate_agent_tests as AT
from nightwright.agentic import gate_jobs as J
from nightwright.agentic import private_tmp as PT
from nightwright.cli import cli

pytestmark = pytest.mark.remote


def _configure(w, setup, **more):
    (w.repo / ".nw").mkdir(exist_ok=True)
    (w.repo / ".nw" / "project.yaml").write_text(json.dumps({
        "schema": "nw.project.v1", "project": "demo",
        "agent_tests": {"heavy": ["sh t.sh"], "setup": setup, **more}}))


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A registered project whose campaign works in a linked worktree (`w.wt`), as a real one
    does; the command finds the project itself."""
    w = World(tmp_path)
    r = Remote(w)
    r.register()
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "config.yaml").write_text(json.dumps({"agentic": w.cfg["agentic"]}))
    _configure(w, ["echo from-setup > setup.out"])
    _git(w.repo, "add", ".nw")
    _git(w.repo, "commit", "-q", "-m", "config")
    w.wt = tmp_path / "worktrees" / "campaign"
    _git(w.repo, "worktree", "add", "-q", "-b", "agent", str(w.wt))
    w.cfg["outbox_targets"] = {"demo": {"repo_path": str(w.repo)}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: w.cfg)
    monkeypatch.setenv("NW_DATA_DIR", w.cfg["data_dir"])
    monkeypatch.setenv("NW_CONFIG_DIR", w.cfg["config_dir"])
    for var in ("NW_CAMPAIGN", "NW_RUN_ID", "NW_BASE", "NW_MAILBOX_ADDR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(w.wt)
    return w


def _test(w, *args):
    return CliRunner().invoke(cli, ["gate", "test", *args, "--block-s", str(waits.WAIT_S)],
                              catch_exceptions=False)


def test_a_dirty_tree_with_an_untracked_failing_test_fails_then_passes(world):
    repo = world.wt
    (repo / "t.sh").write_text("cat setup.out\necho marker-broken\nexit 1\n")     # untracked
    r = _test(world, "--cmd", "sh t.sh")
    assert r.exit_code == 1, r.output
    assert "from-setup\nmarker-broken" in r.output and "test-1: FAIL" in r.output
    assert "setup-1: ok" in r.output
    assert not (repo / "setup.out").exists()                    # nothing ran here
    (repo / "t.sh").write_text("cat setup.out\n")
    r = _test(world, "--cmd", "sh t.sh")
    assert r.exit_code == 0, r.output
    assert "passed on box" in r.output


def test_a_failing_setup_step_runs_no_command_on_the_worker(world):
    _configure(world, ["echo setup-broke; exit 9"])       # read from the registered checkout
    r = _test(world, "--cmd", "echo command-ran-$((1+1))")
    assert r.exit_code == 2, r.output
    assert "setup failed: setup-1" in r.output and "setup-broke" in r.output
    assert "command-ran-2" not in r.output
    assert r.output.rstrip().endswith(AT.RUN_HERE)
    (log,) = (J.job_dir(world.cfg, "GATEJOB-0001") / "gates").glob("*test-1.log")
    assert "command-ran-2" not in log.read_text()


def test_the_second_job_reuses_the_first_jobs_install(world):
    """SPEC-0804: through a real worker process, with its own variables."""
    calls = world.tmp / "installs"
    _configure(world, [], cache={"install": [f"echo x >> {calls}; mkdir deps; cp lock deps/got"],
                                 "key": ["lock"], "toolchain": ["uname -s"], "paths": ["deps"]})
    (world.wt / "lock").write_text("locked-1\n")
    r = _test(world, "--cmd", "cat deps/got; echo dirty > deps/got")
    assert r.exit_code == 0, r.output
    assert "dependencies: installed and saved (" in r.output
    r = _test(world, "--cmd", "grep locked-1 deps/got")           # another job: a new command
    assert r.exit_code == 0, r.output
    assert "dependencies: reused (" in r.output
    assert calls.read_text() == "x\n"


def test_the_second_job_reuses_the_first_jobs_venv(world):
    """SPEC-0806: the script names the first job's checkout until the restore rewrites it."""
    calls = world.tmp / "installs"
    install = (f"echo x >> {calls}; python3 -m venv --without-pip .venv && "
               "printf '#!%s/.venv/bin/python\\nprint(\"from-venv\")\\n' \"$PWD\" "
               "> .venv/bin/hello && chmod +x .venv/bin/hello")
    _configure(world, [], cache={"install": [install], "key": ["lock"], "toolchain": ["uname -s"],
                                 "paths": [".venv"]})
    (world.wt / "lock").write_text("locked-1\n")
    r = _test(world, "--cmd", ".venv/bin/hello")
    assert r.exit_code == 0, r.output
    assert "dependencies: installed and saved (" in r.output
    r = _test(world, "--cmd", ".venv/bin/hello && echo ran-$((1+1))")
    assert r.exit_code == 0, r.output
    assert "dependencies: reused (" in r.output
    assert calls.read_text() == "x\n"


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bwrap is not installed")
def test_the_job_outlives_the_runs_private_folder(world):
    """Started inside the private /tmp wrapper with a short block; the run's folder is then
    removed, and the job still ends with its result."""
    run_tmp = world.tmp / "run-tmp"
    run_tmp.mkdir()
    env = {**os.environ, "TMPDIR": str(run_tmp), "TMP": str(run_tmp), "TEMP": str(run_tmp)}
    probe = subprocess.run([shutil.which("bwrap"), "--dev-bind", "/", "/", "true"],
                           capture_output=True)
    if probe.returncode != 0:
        pytest.skip("bwrap cannot make a namespace here")
    go = world.tmp / "go"
    target = J.build_target(
        world.cfg, project="demo", repo=str(world.repo), worktree=str(world.repo),
        branch="x", commit=AT.snapshot(world.repo), base="main", tier="loop",
        gates=AT.steps([], [f"while [ ! -e {go} ]; do sleep 0.1; done"], timeout_s=60,
                       resources=None)[0])
    rec, _ = J.create(world.cfg, {**target, "kind": J.AGENT_KIND}, "t")
    start = ("import sys; from nightwright.agentic import gate_agent_tests as AT; "
             "AT._spawn({'data_dir': sys.argv[1]}, sys.argv[2], 60.0)")
    mount = world.tmp / "mnt"
    mount.mkdir()
    info = {"dir": str(run_tmp), "target": str(mount)}      # not /tmp: the test lives there
    subprocess.run([*PT.bwrap_args(shutil.which("bwrap"), info, []), sys.executable, "-c",
                    start, world.cfg["data_dir"], rec["id"]], env=env, check=True)
    assert waits.until(lambda: J.read(world.cfg, rec["id"])["status"] == "running")
    shutil.rmtree(run_tmp)
    go.write_text("")
    assert waits.until(lambda: J.read(world.cfg, rec["id"])["status"] in J.FINAL)
    assert J.read(world.cfg, rec["id"])["status"] == "passed"
