"""SPEC-0713: a persona run's writes to a literal /tmp path land in its own temp folder. The
mount target is a temp folder here, never the host's /tmp; the bwrap tests use the real program."""
import dataclasses
import json
import os
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

from test_agentic_runproc import (child_pid, fake_claude, mkreq, pid_alive, release,  # noqa: F401
                                  start_thread)
from nightwright.agentic import disk_clean as DC
from nightwright.agentic import events as E
from nightwright.agentic import local_memory as LM
from nightwright.agentic import private_tmp as PT
from nightwright.agentic import runner as R
from nightwright.agentic import runproc as RP
from nightwright.agentic import store as S
from nightwright.agentic import workers as WK
from waits import join, until

pytestmark = pytest.mark.fast

_LAUNCH_INFO = PT.launch_info                   # conftest replaces it for every test


def _bwrap_works() -> bool:
    try:
        return subprocess.run(["bwrap", "--dev-bind", "/", "/", "true"], timeout=20,
                              capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


needs_bwrap = pytest.mark.skipif(not _bwrap_works(), reason="bwrap does not work on this host")


@pytest.fixture
def target(tmp_path, monkeypatch):
    mnt = tmp_path / "shared-tmp"
    mnt.mkdir()
    monkeypatch.setattr(PT, "TARGET", str(mnt))
    monkeypatch.setattr(PT, "launch_info", _LAUNCH_INFO)
    return mnt


def _cfg(tmp_path, **private_tmp):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {"lease_ttl_s": 120, "private_tmp": private_tmp}, "outbox_targets": {},
            "specs_dir": str(tmp_path)}


def _req(tmp_path, name="001-implementer", *, private_tmp=True, **env):
    own = tmp_path / "c" / "tmp" / f"run-{name}"
    own.mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "agentic").mkdir(parents=True, exist_ok=True)
    req = mkreq(tmp_path, name, TMPDIR=str(own), NW_DATA_DIR=str(tmp_path / "data"), **env)
    return dataclasses.replace(req, private_tmp=private_tmp), own


def _doc(req):
    return json.loads((req.run_dir / PT.MARKER).read_text())


def _exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


# ---- settings, arguments, skip reasons ------------------------------------------------------

@pytest.mark.parametrize("raw,on", [(None, True), ({}, True), ({"enabled": True}, True),
                                    ({"enabled": "no"}, True), ("x", True),
                                    ({"enabled": False}, False)])
def test_enabled_unless_set_to_false(raw, on):
    assert PT.enabled({"agentic": {"private_tmp": raw}}) is on


def test_launch_info_takes_the_folder_from_the_run_env(target):
    assert PT.launch_info({}) is None
    info = PT.launch_info({"TMPDIR": "/d/run-1", "NW_DATA_DIR": "/data"})
    ssh_dir = str(target / WK.tmp_ssh_dir({"data_dir": "/data"}).name)
    assert info == {"dir": "/d/run-1", "target": str(target), "ssh_dir": ssh_dir,
                    "marker": "/data/agentic/private-tmp.json"}


def test_bind_backs_are_existing_paths_under_the_target(target, tmp_path):
    ssh = target / f"nw-ssh-{os.getuid()}-ab"
    for d in (ssh, target / ".X11-unix", target / "agent", target / f"nw-ssh-{os.getuid()}-other"):
        d.mkdir()
    env = {"SSH_AUTH_SOCK": str(target / "agent"), "XAUTHORITY": str(target / "gone"),
           "XDG_RUNTIME_DIR": str(tmp_path),
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={target}/agent,guid=1"}
    binds = PT.bind_backs(env, str(target), str(ssh))
    assert binds == [str(target / ".X11-unix"), str(ssh), str(target / "agent")]
    args = PT.bwrap_args("bwrap", {"dir": "/own", "target": str(target)}, binds)
    assert args[:7] == ["bwrap", "--dev-bind", "/", "/", "--bind", "/own", str(target)]
    assert args[7:10] == ["--bind", binds[0], binds[0]]


@pytest.mark.parametrize("which", ["cwd", "run_dir", "NW_DATA_DIR", "NW_WORKTREE", "arg"])
def test_a_run_that_lives_under_the_target_is_not_wrapped(target, tmp_path, which):
    under = target / "x"
    under.mkdir()
    own = tmp_path / "own"
    own.mkdir()
    env = {"PATH": "/usr/bin:/bin"}
    if which.startswith("NW_"):
        env[which] = str(under)
    argv = ["true", "--add-dir", str(under)] if which == "arg" else ["true"]
    wrapped, doc = PT.wrap(argv, env, str(under if which == "cwd" else tmp_path),
                           under if which == "run_dir" else tmp_path,
                           {"dir": str(own), "target": str(target), "marker": None})
    assert wrapped is None and doc["scope"] == "run" and str(under) in doc["why"]


def test_exit_status_maps_signal_deaths_but_not_ambiguous_codes():
    assert PT.exit_status(137) == -9 and PT.exit_status(139) == -11
    assert [PT.exit_status(n) for n in (0, 1, 127, 128, 129, 130, 143, 255)] == \
        [0, 1, 127, 128, 129, 130, 143, 255]


# ---- ssh copies -----------------------------------------------------------------------------

class _FakeWrapped:
    def __init__(self, bad):
        self.bad, self.copies = [str(b) for b in bad], {}

    def check(self, argv, env, cwd):
        left = [b for b in self.bad if b not in self.copies]
        return (255, f"Bad owner or permissions on {left[0]}") if left else (0, "")


def test_ssh_copies_every_rejected_file_or_gives_the_reason(tmp_path):
    a, b = tmp_path / "a.conf", tmp_path / "b.conf"
    a.write_text("A")
    b.write_text("B")
    ok = tmp_path / "ssh"
    _exe(ok, "#!/bin/sh\nexit 0\n")
    w = _FakeWrapped([a, b])
    assert PT._check_ssh(w, str(ok), {}, str(tmp_path)) is None
    assert w.copies == {str(a): b"A", str(b): b"B"}
    w = _FakeWrapped([tmp_path / "unreadable"])
    assert "ssh does not work inside" in PT._check_ssh(w, str(ok), {}, str(tmp_path))
    broken = tmp_path / "ssh2"
    _exe(broken, "#!/bin/sh\nexit 255\n")               # fails outside too: not the mount's fault
    assert PT._check_ssh(_FakeWrapped([tmp_path / "gone"]), str(broken), {}, str(tmp_path)) is None


# ---- the host marker and its event ----------------------------------------------------------

def test_host_problem_is_one_event_until_a_wrapped_run_clears_it(tmp_path):
    cfg = _cfg(tmp_path)
    S.agentic_dir(cfg).mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir()
    info = {"marker": str(S.agentic_dir(cfg) / PT.MARKER)}
    off = {"active": False, "why": "bwrap is not installed", "scope": "host"}

    def events():
        return [e for e in E.sync(cfg) if e["type"] == "private_tmp_off"]

    PT.record(run, info, {**off, "scope": "run"}, "t")
    assert PT.problem(cfg) is None and events() == []
    PT.record(run, info, off, "t")
    (ev,) = events()
    assert ev["data"] == {"why": "bwrap is not installed", "run": str(run)}
    PT.record(run, info, off, "t2")
    assert events() == []
    assert PT.problem(_cfg(tmp_path, enabled=False)) is None
    PT.record(run, info, {"active": True, "why": None, "scope": None}, "t3")
    assert PT.problem(cfg) is None and events() == []
    PT.record(run, info, off, "t4")
    assert len(events()) == 1


def test_record_survives_an_unwritable_folder(tmp_path):
    PT.record(tmp_path / "gone", {"marker": None}, {"active": True, "scope": None}, "t")


# ---- through the runner ---------------------------------------------------------------------

@needs_bwrap
def test_literal_path_lands_in_the_run_folder_and_goes_with_it(tmp_path, target):
    lit = target / "s0521" / "f"
    req, own = _req(tmp_path, FAKE_CLAUDE_EDITS=json.dumps([{"path": str(lit), "write": "x"}]),
                    FAKE_CLAUDE_RECORD=str(tmp_path / "rec.json"))
    res = R.ClaudeRunner().run(req)
    assert _doc(req) == {"active": True, "why": None, "scope": None}
    assert res.verdict == {"status": "done", "summary": "implemented"}
    assert json.loads((tmp_path / "rec.json").read_text())["stdin"].startswith("do it")
    assert (own / "s0521" / "f").read_text() == "x" and list(target.iterdir()) == []
    cfg = _cfg(tmp_path)
    cid = "SPEC-0900-20261226-aaaa"
    S.create_campaign(cfg, {"id": cid, "spec_id": "SPEC-0900", "project": "p", "profile": "lean",
                            "state": "IMPLEMENTING", "repo": {}, "cost": {}})
    moved = S.campaign_dir(cfg, cid) / "tmp"
    shutil.move(own.parent, moved)
    S.clear_campaign_tmp(cfg, cid)
    assert not moved.exists() and target.is_dir()


@needs_bwrap
def test_exit_code_is_passed_through(tmp_path, target):
    req, _ = _req(tmp_path, FAKE_CLAUDE_RC="7")
    try:
        R.ClaudeRunner().run(req)
    except R.RunnerError:
        pass
    assert _doc(req)["active"] is True
    assert RP.read_json(req.run_dir / "exit.json")["exit_code"] == 7


@needs_bwrap
@pytest.mark.parametrize("stop", [False, True])
def test_a_wrapped_run_is_inside_its_memory_scope(tmp_path, target, monkeypatch, stop):
    """SPEC-0721 around SPEC-0713, with the real systemd: the folder, the limit, the exit code and
    the stop all work together."""
    monkeypatch.delenv(LM.OFF_ENV, raising=False)
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)
    monkeypatch.setattr(LM, "_probed", {})
    if not LM.usable():
        pytest.skip("no systemd user manager with a memory controller")
    lit = target / "f"
    req, own = _req(tmp_path, FAKE_CLAUDE_EDITS=json.dumps([{"path": str(lit), "write": "x"}]),
                    **({"FAKE_CLAUDE_SLEEP_S": "120", "FAKE_CLAUDE_TERM_EXIT": "5"} if stop
                       else {"FAKE_CLAUDE_RC": "7"}))
    seen = []

    def go(r, hooks=None):
        try:
            return R.ClaudeRunner(memory_limit={"ram_mb": 300, "swap_mb": 64}).run(r)
        except R.RunnerError as e:
            return e
    if stop:
        t, _ = start_thread(type("X", (), {"run": staticmethod(go)}), req)
        pid = child_pid(req)
        assert until(lambda: _handles_term(pid))
        seen.append(Path(f"/proc/{pid}/cgroup").read_text())
        group = RP.read_json(req.run_dir / "child.json")
        RP.terminate_run(req.run_dir)
        join(t)
        assert until(lambda: not pid_alive(pid)) and not RP.group_alive(group)
        assert "nw-local-" in seen[0]
    else:
        go(req)
        assert (own / "f").read_text() == "x"
    assert _doc(req)["active"] is True and list(target.iterdir()) == []
    assert RP.read_json(req.run_dir / "exit.json")["exit_code"] == (5 if stop else 7)


@needs_bwrap
@pytest.mark.parametrize("env,code", [({"FAKE_CLAUDE_TERM_EXIT": "5"}, 5),
                                      ({"FAKE_CLAUDE_STUBBORN": "1"}, None)])
def test_stop_gives_the_agent_its_grace_and_leaves_no_process(tmp_path, target, env, code):
    req, _ = _req(tmp_path, FAKE_CLAUDE_SLEEP_S="120", **env)

    def quiet_run(r, hooks=None):
        try:
            return R.ClaudeRunner().run(r)
        except R.RunnerError as e:
            return e
    t, _ = start_thread(type("X", (), {"run": staticmethod(quiet_run)}), req)
    pid = child_pid(req)
    group = RP.read_json(req.run_dir / "child.json")
    assert os.getpgid(pid) == group["pgid"] and pid != group["pid"]      # bwrap leads the group
    # the signal handler of the fake is installed just after its pid file is written
    assert until(lambda: _handles_term(pid))
    RP.terminate_run(req.run_dir)
    join(t)
    done = RP.read_json(req.run_dir / "exit.json")
    assert done["killed_by"] == "signal"
    if code is not None:
        assert done["exit_code"] == code
    assert until(lambda: not pid_alive(pid)) and not RP.group_alive(group)


def _handles_term(pid):
    fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text()
                  .splitlines() if ":" in line)
    masks = int(fields["SigCgt"], 16) | int(fields["SigIgn"], 16)
    return bool(masks & (1 << (signal.SIGTERM - 1)))


def test_without_bwrap_the_run_starts_as_before(tmp_path, target, monkeypatch):
    real = PT.shutil.which
    bindir = tmp_path / "bin"
    for name in ("env", "python3"):                 # a PATH that has everything but bwrap
        (bindir / name).symlink_to(real(name))
    lit = target / "f"
    req, _ = _req(tmp_path, PATH=str(bindir),
                  FAKE_CLAUDE_EDITS=json.dumps([{"path": str(lit), "write": "x"}]))
    assert R.ClaudeRunner().run(req).verdict["status"] == "done"
    assert lit.read_text() == "x"
    assert _doc(req) == {"active": False, "why": "bwrap is not installed", "scope": "host"}
    assert PT.problem(_cfg(tmp_path))["why"] == "bwrap is not installed"


def test_a_failing_bwrap_falls_back(tmp_path, target):
    _exe(tmp_path / "bin" / "bwrap", "#!/bin/sh\necho 'No permissions' >&2\nexit 1\n")
    req, _ = _req(tmp_path)
    assert R.ClaudeRunner().run(req).verdict["status"] == "done"
    assert _doc(req)["scope"] == "host" and "No permissions" in _doc(req)["why"]


def test_switched_off_nothing_is_probed_or_recorded(tmp_path, target):
    req, _ = _req(tmp_path, private_tmp=False)
    assert R.ClaudeRunner().run(req).verdict["status"] == "done"
    assert "private_tmp" not in json.loads((req.run_dir / "launch.json").read_text())
    assert not (req.run_dir / PT.MARKER).exists() and PT.problem(_cfg(tmp_path)) is None


@needs_bwrap
def test_ssh_config_reads_the_same_inside(tmp_path):
    ssh = shutil.which("ssh")
    if not ssh:
        pytest.skip("no ssh")
    own, mnt = tmp_path / "own", tmp_path / "mnt"
    own.mkdir()
    mnt.mkdir()
    env, cmd = dict(os.environ), [ssh, "-G", "localhost"]
    outside = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if outside.returncode:
        pytest.skip("ssh -G does not work on this host")
    wrapped, doc = PT.wrap(["true"], env, str(tmp_path), tmp_path,
                           {"dir": str(own), "target": str(mnt), "marker": None})
    assert wrapped, doc
    p = wrapped.popen(cmd, env=env, cwd=str(tmp_path), stdout=subprocess.PIPE, text=True)
    assert p.communicate(timeout=60)[0] == outside.stdout and p.returncode == 0


# ---- a killed spec review's folder ----------------------------------------------------------

def test_sweep_removes_the_tmp_of_a_dead_old_review_only(tmp_path):
    cfg = _cfg(tmp_path)
    root = S.agentic_dir(cfg) / "spec-reviews"
    old = time.time() - 2 * 86400
    for name in ("dead", "young", "live"):
        (root / name / "tmp").mkdir(parents=True)
        (root / name / "tmp" / "f").write_text("x")
        (root / name / "review.json").write_text("{}")
    me = {"pid": os.getpid(), "pgid": os.getpgid(0), "start_ticks": RP.start_ticks(os.getpid())}
    (root / "live" / "child.json").write_text(json.dumps(me))
    os.utime(root / "dead", (old, old))
    os.utime(root / "live", (old, old))
    DC.sweep(cfg, force=True)
    assert not (root / "dead" / "tmp").exists() and (root / "dead" / "review.json").exists()
    assert (root / "young" / "tmp" / "f").exists()
    assert (root / "live" / "tmp" / "f").exists()
