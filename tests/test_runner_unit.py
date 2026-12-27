"""SPEC-0483: nw-runner.service — rendering, systemctl delegation, the foreground refusal."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.cli import cli
from nightwright.agentic import escalations as ESC
from nightwright.agentic import lease as L
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import restart as RS
from nightwright.agentic import runner_unit as RU

pytestmark = pytest.mark.fast


def _cfg(tmp_path):
    return {"data_dir": str(tmp_path / "d"), "agentic": {"poll_interval_s": 0.01}}


def _install(text="[Unit]\n"):
    RU.unit_path().parent.mkdir(parents=True, exist_ok=True)
    RU.unit_path().write_text(text)


class FakeSystemctl:
    """`systemctl --user …`: `start` takes the lease in-process, `stop` releases it."""

    def __init__(self, cfg, active="active"):
        self.cfg, self.calls, self.lease, self.state = cfg, [], None, active

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        verb = argv[2]
        out = ""
        if verb == "start":
            self.lease = L.acquire(self.cfg, ["nw", "queue", "run"])
            self.state = "active"
        elif verb == "stop":
            if self.lease:
                self.lease.release()
            self.state = "inactive"
        elif verb == "show":
            out = f"LoadState=loaded\nActiveState={self.state}\nNRestarts=5\nResult=start-limit-hit\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


def _never(*a, **k):
    pytest.fail("spawned or signalled a runner outside the unit")


def test_render_unit_has_supervision_and_no_credentials(monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "secret-value")
    monkeypatch.setenv("GNUPGHOME", "/home/x/.gnupg")
    monkeypatch.delenv("PASSWORD_STORE_DIR", raising=False)
    env = RU.unit_env({**os.environ, "PATH": "/w/.venv/bin:/home/x/.local/bin"})
    text = RU.render_unit(nw_bin="/opt/nw", env=env)
    for line in ("ExecStart=/opt/nw queue run", "Restart=always", "KillMode=process",
                 "OOMPolicy=continue",
                 "OnFailure=nw-runner-failed.service", f"StartLimitBurst={RU.START_LIMIT_BURST}",
                 "Environment=NW_RUNNER_UNIT=nw-runner.service", "WantedBy=default.target",
                 "Environment=GNUPGHOME=/home/x/.gnupg", "StandardOutput=journal"):
        assert line in text.splitlines(), line
    path = next(ln for ln in text.splitlines() if ln.startswith("Environment=PATH="))
    assert "/usr/bin" in path and "/home/x/.local/bin" in path and ".venv" not in path
    assert "EnvironmentFile" not in text and "secret-value" not in text
    assert "CURSOR_API_KEY" not in text and "PASSWORD_STORE_DIR" not in text
    failed = RU.render_failed_unit(nw_bin="/opt/nw", env=env)
    assert "ExecStart=/opt/nw queue unit-failed --unit nw-runner.service" in failed
    assert "Type=oneshot" in failed


def test_systemd_analyze_verifies_the_rendered_units(tmp_path):
    exe = shutil.which("systemd-analyze")
    if not exe or not os.environ.get("XDG_RUNTIME_DIR"):
        pytest.skip("no systemd-analyze or no user session (XDG_RUNTIME_DIR) on this host")
    nw = tmp_path / "nw"
    nw.write_text("#!/bin/sh\n")
    nw.chmod(0o755)
    env = RU.unit_env()
    # the update's own command (SPEC-0767): a warning on the real template would fail every update
    RU._verify({RU.UNIT_NAME: RU.render_unit(nw_bin=str(nw), env=env),
                RU.FAILED_UNIT_NAME: RU.render_failed_unit(nw_bin=str(nw), env=env)}, None)


def test_detach_delegates_to_systemctl_start(tmp_path):
    cfg = _cfg(tmp_path)
    _install()
    sc = FakeSystemctl(cfg, active="inactive")
    try:
        d = Q.detach_runner(cfg, ["nw", "queue", "run", "--detach"], tmp_path / "log",
                            popen=_never, systemctl_run=sc)
        assert d["pid"] == os.getpid() and d["unit"] == "nw-runner.service"
        assert sc.calls == [["systemctl", "--user", "start", "nw-runner.service"]]
    finally:
        sc.lease and sc.lease.release()


def test_stop_delegates_to_systemctl_stop(tmp_path):
    cfg = _cfg(tmp_path)
    _install()
    sc = FakeSystemctl(cfg)
    sc.lease = L.acquire(cfg, ["nw", "queue", "run"])
    out = Q.stop_runner(cfg, timeout_s=5, kill=_never, systemctl_run=sc)
    assert out["stopped"] is True and not L.is_held(cfg)
    assert ["systemctl", "--user", "stop", "--no-block", "nw-runner.service"] in sc.calls


def test_stop_without_unit_still_signals(tmp_path):
    cfg = _cfg(tmp_path)
    lease = L.acquire(cfg, ["nw", "queue", "run"])
    sent = []

    def kill(pid, sig):
        sent.append((pid, sig))
        lease.release()
    assert Q.stop_runner(cfg, timeout_s=5, kill=kill)["stopped"] is True
    assert sent and sent[0][0] == os.getpid()


def test_restart_start_phase_uses_the_unit(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _install()
    sc = FakeSystemctl(cfg, active="inactive")
    real = Q.detach_runner
    monkeypatch.setattr(Q, "detach_runner",
                        lambda *a, **k: real(*a, **{**k, "systemctl_run": sc}))
    plan = {"command": {"argv": ["nw", "queue", "run"], "env_source": "proc"},
            "log": str(tmp_path / "log")}
    try:
        RS._start(cfg, plan, env={"CURSOR_API_KEY": "x"}, popen=_never,
                  clock=__import__("time").monotonic, timeout_s=5)
        assert plan["start"]["started"] and plan["command"]["env_used"] == "unit"
        assert ["systemctl", "--user", "start", "nw-runner.service"] in sc.calls
    finally:
        sc.lease and sc.lease.release()


def test_foreground_run_refuses_while_the_unit_is_active(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _install()
    monkeypatch.setattr(RU, "active", lambda run=None: True)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    r = CliRunner().invoke(cli, ["queue", "run", "--once"])
    assert r.exit_code == 1 and "nw-runner.service" in r.output
    assert "systemctl --user restart nw-runner.service" in r.output
    assert RU.foreground_refusal() is not None
    monkeypatch.setenv(RU.UNIT_ENV, "nw-runner.service")      # the unit's own process
    assert RU.foreground_refusal() is None
    monkeypatch.delenv(RU.UNIT_ENV)
    RU.unit_path().unlink()
    assert RU.foreground_refusal() is None


def test_unit_failed_escalates_once(tmp_path):
    cfg = _cfg(tmp_path)
    sc = FakeSystemctl(cfg, active="failed")
    rec = RU.escalate_failed(cfg, run=sc)
    assert rec and rec["kind"] == "runner_unit_failed"
    assert "result: start-limit-hit" in rec["facts"]
    assert RU.escalate_failed(cfg, run=sc) is None
    assert len([r for r in ESC.list_all(cfg, "open") if r["kind"] == "runner_unit_failed"]) == 1
    assert "started 5 times within 15 minutes" in rec["question"]


def _states(*states):
    """A `systemctl show` that answers each (ActiveState, Result) in turn, the last one forever."""
    left = list(states)

    def run(argv, **kw):
        state, result = left.pop(0) if len(left) > 1 else left[0]
        return subprocess.CompletedProcess(
            argv, 0, f"LoadState=loaded\nActiveState={state}\nNRestarts=1\nResult={result}\n", "")
    return run


def test_unit_failed_only_records_a_runner_that_comes_back(tmp_path):
    """SPEC-0721: systemd runs the OnFailure hook while the restart is still pending."""
    cfg = _cfg(tmp_path)
    run = _states(("activating", "oom-kill"), ("activating", "oom-kill"), ("active", "success"))
    assert RU.escalate_failed(cfg, run=run, sleep=lambda s: None) is None
    assert ESC.list_all(cfg, "open") == []
    recs = [json.loads(ln) for ln in Q.runner_journal_path(cfg).read_text().splitlines()]
    assert [(r["kind"], r["result"], r["state"]) for r in recs] == [
        ("runner_unit_restarted", "oom-kill", "active")]


def test_unit_failed_escalates_when_the_pending_restart_is_the_last(tmp_path):
    cfg = _cfg(tmp_path)
    run = _states(("activating", "exit-code"), ("failed", "start-limit-hit"))
    rec = RU.escalate_failed(cfg, run=run, sleep=lambda s: None)
    assert "started 5 times within 15 minutes" in rec["question"]


def test_unit_failed_names_another_cause_and_an_unreachable_systemd(tmp_path):
    rec = RU.escalate_failed(_cfg(tmp_path / "a"), run=_states(("failed", "resources")))
    assert "failed (resources)" in rec["question"] and "15 minutes" not in rec["question"]

    def gone(argv, **kw):
        raise OSError("no systemctl")
    rec = RU.escalate_failed(_cfg(tmp_path / "b"), run=gone)
    assert "cannot be asked" in rec["question"]


def test_install_dry_run_prints_both_units(tmp_path, monkeypatch):
    nw = tmp_path / "nw"
    nw.write_text("#!/bin/sh\n")
    nw.chmod(0o755)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: _cfg(tmp_path))
    r = CliRunner().invoke(cli, ["queue", "install", "--dry-run", "--nw-bin", str(nw)])
    assert r.exit_code == 0, r.output
    assert f"ExecStart={nw} queue run" in r.output and "nw-runner-failed.service" in r.output
    assert "systemctl --user enable --now nw-runner.service" in r.output
    assert not RU.installed()                                  # dry run wrote nothing


def test_install_refuses_while_a_stray_runner_holds_the_lease(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    nw = tmp_path / "nw"
    nw.write_text("#!/bin/sh\n")
    nw.chmod(0o755)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(RU, "show", lambda run=None: None)
    monkeypatch.setattr(RU, "systemctl", _never)
    lease = L.acquire(cfg, ["nw", "queue", "run"])
    try:
        r = CliRunner().invoke(cli, ["queue", "install", "--nw-bin", str(nw)])
    finally:
        lease.release()
    if shutil.which("systemctl"):
        assert r.exit_code == 1 and "nw queue stop --yes" in r.output, r.output
    assert not RU.installed()


# ---- SPEC-0767: the runner updates its own installed unit ---------------------------------------

NW = "/opt/nw"
ENV = {"PATH": "/home/x/.local/bin:/usr/local/bin:/usr/bin:/bin", "GNUPGHOME": "/home/x/.gnupg"}


class UnitSystemd:
    """`run` for `sync_installed`: `show` names `main_pid`; `fail` is the verb that exits 1."""

    def __init__(self, main_pid=None, fail=None, on_restart=None):
        self.main_pid, self.fail, self.on_restart = main_pid or os.getpid(), fail, on_restart
        self.calls, self.argvs = [], []

    def __call__(self, argv, **kw):
        verb = "verify" if argv[0] == "systemd-analyze" else argv[2]
        self.calls.append(verb)
        self.argvs.append(argv)
        out = ""
        if verb == "show":
            out = f"LoadState=loaded\nActiveState=active\nMainPID={self.main_pid}\n"
        elif verb == "restart" and self.on_restart:
            self.on_restart()
        code = 1 if verb == self.fail else 0
        return subprocess.CompletedProcess(argv, code, out, f"{verb} broke\n" if code else "")


def _old(text):
    """The unit as installed before SPEC-0721."""
    return text.replace("OOMPolicy=continue\n", "")


def _installed_units(main=None, failed=None, nw=NW, env=ENV):
    """Write both units (rendered unless given; `failed=False` leaves it missing)."""
    main = RU.render_unit(nw_bin=nw, env=env) if main is None else main
    _install(main)
    path = RU.unit_path(RU.FAILED_UNIT_NAME)
    if failed is not False:
        path.write_text(RU.render_failed_unit(nw_bin=nw, env=env) if failed is None else failed)
    return RU.unit_path(), path


def _records(cfg, prefix="runner_unit"):
    path = Q.runner_journal_path(cfg)
    lines = path.read_text().splitlines() if path.exists() else []
    return [r for r in map(json.loads, lines) if r["kind"].startswith(prefix)]


def _mail(cfg, addr):
    return M.read_inbox(cfg, addr)


@pytest.fixture
def unit_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv(RU.UNIT_ENV, "nw-runner.service")
    return {**_cfg(tmp_path), "config_dir": str(tmp_path / "c")}


def test_sync_installs_a_changed_unit_and_restarts(unit_cfg):
    new = RU.render_unit(nw_bin=NW, env=ENV)
    main, failed = _installed_units(main=_old(new))
    sc = UnitSystemd()
    assert RU.sync_installed(unit_cfg, run=sc) is True
    assert main.read_text() == new
    assert Path(f"{main}.prev").read_text() == _old(new)
    assert not Path(f"{failed}.prev").exists()
    assert sc.calls == ["show", "verify", "daemon-reload", "reset-failed", "restart"]
    assert "--recursive-errors=no" in sc.argvs[1]
    assert sc.argvs[-1] == ["systemctl", "--user", "restart", "--no-block", "nw-runner.service"]
    [rec] = _records(unit_cfg)
    assert rec["kind"] == "runner_unit_updated" and rec["files"] == ["nw-runner.service"]
    assert rec["lines"] == ["+OOMPolicy=continue"]
    assert _mail(unit_cfg, "conductor") == [] and ESC.list_all(unit_cfg) == []


@pytest.mark.parametrize("missing", [False, True])
def test_sync_reloads_a_failed_unit_without_a_restart(unit_cfg, missing):
    want = RU.render_failed_unit(nw_bin=NW, env=ENV)
    stale = want.replace("Type=oneshot", "Type=simple")
    _, failed = _installed_units(failed=False if missing else stale)
    sc = UnitSystemd()
    assert RU.sync_installed(unit_cfg, run=sc) is False
    assert failed.read_text() == want
    assert sc.calls == ["show", "verify", "daemon-reload"]
    assert Path(f"{failed}.prev").exists() is not missing
    assert _records(unit_cfg)[0]["files"] == ["nw-runner-failed.service"]


def test_sync_leaves_equal_units_alone_whatever_its_own_environment(unit_cfg, monkeypatch):
    main, failed = _installed_units()
    before = (main.stat().st_mtime_ns, failed.stat().st_mtime_ns)
    monkeypatch.setenv("PATH", "/somewhere/else")
    monkeypatch.setenv("PASSWORD_STORE_DIR", "/new/store")
    monkeypatch.setenv("VIRTUAL_ENV", "/home/x/.local")        # a prefix of an installed entry
    sc = UnitSystemd()
    assert RU.sync_installed(unit_cfg, run=sc) is False
    assert sc.calls == ["show"] and _records(unit_cfg) == []
    assert (main.stat().st_mtime_ns, failed.stat().st_mtime_ns) == before


def test_sync_keeps_the_installed_values_and_the_second_start_changes_nothing(unit_cfg):
    nw = '/opt/my tools/n"w%$'
    env = {"PATH": "/a b:/c%d:/e$f:/usr/local/bin:/usr/bin:/bin",
           "NW_CONFIG_DIR": "/cfg 'q' $$ %%", "NW_DATA_DIR": "/d\\ x;y",
           "GNUPGHOME": '/g"pg', "PASSWORD_STORE_DIR": "/p$HOME"}
    new = RU.render_unit(nw_bin=nw, env=env)
    assert RU.installed_values(new) == (nw, env)
    main, _ = _installed_units(main=_old(new), nw=nw, env=env)
    assert RU.sync_installed(unit_cfg, run=UnitSystemd()) is True
    assert main.read_text() == new
    sc = UnitSystemd()
    assert RU.sync_installed(unit_cfg, run=sc) is False and sc.calls == ["show"]


def test_sync_applies_a_base_path_change_to_the_installed_path(unit_cfg, monkeypatch):
    main, _ = _installed_units()
    monkeypatch.setattr(RU, "BASE_PATH", (*RU.BASE_PATH, "/opt/extra/bin"))
    assert RU.sync_installed(unit_cfg, run=UnitSystemd()) is True
    env = {**ENV, "PATH": ENV["PATH"] + ":/opt/extra/bin"}
    assert main.read_text() == RU.render_unit(nw_bin=NW, env=env)


@pytest.mark.parametrize("change", ["added", "removed"])
def test_sync_takes_fixed_environment_lines_from_the_template(unit_cfg, monkeypatch, change):
    plain = RU.render_unit(nw_bin=NW, env=ENV)
    extra = plain.replace("Environment=PYTHONUNBUFFERED=1\n",
                          "Environment=PYTHONUNBUFFERED=1\nEnvironment=X=1\n")
    main, _ = _installed_units(main=plain if change == "added" else extra)
    if change == "added":
        real = RU.render_unit
        monkeypatch.setattr(RU, "render_unit", lambda **kw: real(**kw).replace(
            "Environment=PYTHONUNBUFFERED=1\n",
            "Environment=PYTHONUNBUFFERED=1\nEnvironment=X=1\n"))
    assert RU.sync_installed(unit_cfg, run=UnitSystemd()) is True
    assert main.read_text() == (extra if change == "added" else plain)
    assert _records(unit_cfg)[0]["kind"] == "runner_unit_updated"


@pytest.mark.parametrize("why", ["pid", "env", "no unit", "hand-written"])
def test_sync_refuses(unit_cfg, monkeypatch, why):
    old = _old(RU.render_unit(nw_bin=NW, env=ENV))
    if why == "hand-written":
        old = "# mine\n" + old
    if why != "no unit":
        _installed_units(main=old, failed=False)
    if why == "env":
        monkeypatch.delenv(RU.UNIT_ENV)
    sc = UnitSystemd(main_pid=1 if why == "pid" else None)
    assert RU.sync_installed(unit_cfg, run=sc) is False
    assert not set(sc.calls) - {"show"}
    if why != "no unit":
        assert RU.unit_path().read_text() == old
    assert not RU.unit_path(RU.FAILED_UNIT_NAME).exists()
    assert [r["kind"] for r in _records(unit_cfg)] == (
        ["runner_unit_foreign"] if why == "hand-written" else [])


def test_sync_judges_a_hand_written_failed_unit_on_its_own(unit_cfg):
    new = RU.render_unit(nw_bin=NW, env=ENV)
    main, failed = _installed_units(main=_old(new), failed="[Unit]\n# mine\n")
    assert RU.sync_installed(unit_cfg, run=UnitSystemd()) is True
    assert main.read_text() == new and failed.read_text() == "[Unit]\n# mine\n"
    assert [r["kind"] for r in _records(unit_cfg)] == ["runner_unit_foreign",
                                                      "runner_unit_updated"]


def _inject(step, monkeypatch):
    """Make `step` fail; returns the fake `run`."""
    if step == "read":
        real = Path.read_bytes

        def read_bytes(self):
            if self.name == "nw-runner-failed.service":
                raise PermissionError("cannot read")
            return real(self)
        monkeypatch.setattr(Path, "read_bytes", read_bytes)
    elif step == "round trip":
        real_render = RU.render_unit                      # every pass changes the nw path again
        monkeypatch.setattr(RU, "render_unit",
                            lambda *, nw_bin, env: real_render(nw_bin=nw_bin + "x", env=env))
    elif step == "write":
        real_write = RU._write

        def write(path, text):
            # the second file's new text: the first one is already rewritten and must go back
            if path.name == "nw-runner-failed.service":
                raise OSError("disk full")
            real_write(path, text)
        monkeypatch.setattr(RU, "_write", write)
    return UnitSystemd(fail=step if step in ("verify", "daemon-reload", "restart") else None)


# one attempt's calls; once a unit was rewritten it ends with a reload of the restored texts
FAILURE_CALLS = {
    "read": ["show"],
    "round trip": ["show"],
    "verify": ["show", "verify"],
    "write": ["show", "verify", "daemon-reload"],
    "daemon-reload": ["show", "verify", "daemon-reload", "daemon-reload"],
    "restart": ["show", "verify", "daemon-reload", "reset-failed", "restart", "daemon-reload"],
}


@pytest.mark.parametrize("step", list(FAILURE_CALLS))
def test_sync_failure_keeps_the_old_units_and_mails_the_conductor_once(unit_cfg, monkeypatch,
                                                                       step):
    old_main = _old(RU.render_unit(nw_bin=NW, env=ENV))
    old_failed = RU.render_failed_unit(nw_bin=NW, env=ENV).replace("oneshot", "simple")
    main, failed = _installed_units(main=old_main, failed=old_failed)
    sent = []
    monkeypatch.setattr(ESC, "notify", lambda *a, **k: sent.append(a))
    with monkeypatch.context() as broken:
        sc = _inject(step, broken)
        for _ in range(2):                                 # the second start retries
            assert RU.sync_installed(unit_cfg, run=sc) is False
    assert sc.calls == FAILURE_CALLS[step] * 2
    assert main.read_text() == old_main and failed.read_text() == old_failed
    assert [(r["kind"], r["step"]) for r in _records(unit_cfg)] == [
        ("runner_unit_update_failed", step)] * 2
    [mail] = _mail(unit_cfg, "conductor")
    assert mail["kind"] == "info" and mail["from"] == "conductor"
    assert mail["text"].startswith("Runner unit update failed") and f"`{step}`" in mail["text"]
    assert ("Do not run `nw queue install`" in mail["text"]) is (step in ("round trip", "verify"))
    assert ("nw queue restart" in mail["text"]) is (step not in ("round trip", "verify"))
    assert ESC.list_all(unit_cfg) == [] and _mail(unit_cfg, "human") == [] and sent == []
    assert RU._notice_path(unit_cfg).exists()
    assert RU.sync_installed(unit_cfg, run=UnitSystemd()) is True
    assert not RU._notice_path(unit_cfg).exists()


def test_sync_mails_again_for_another_step_or_other_new_texts(unit_cfg):
    old = _old(RU.render_unit(nw_bin=NW, env=ENV))
    _installed_units(main=old)

    def mails(step):
        assert RU.sync_installed(unit_cfg, run=UnitSystemd(fail=step)) is False
        return len(_mail(unit_cfg, "conductor"))
    assert mails("verify") == 1
    assert mails("daemon-reload") == 2                       # another step, the same texts
    assert mails("daemon-reload") == 2
    _installed_units(main=_old(RU.render_unit(nw_bin="/new/nw", env=ENV)), nw="/new/nw")
    assert mails("daemon-reload") == 3                       # the same step, other new texts


def test_sync_removes_a_new_failed_unit_when_the_reload_fails(unit_cfg):
    _, failed = _installed_units(failed=False)
    assert RU.sync_installed(unit_cfg, run=UnitSystemd(fail="daemon-reload")) is False
    assert not failed.exists()


def test_sync_skips_verify_without_the_binary_and_survives_a_hang(unit_cfg):
    new = RU.render_unit(nw_bin=NW, env=ENV)
    main, _ = _installed_units(main=_old(new))

    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)
    assert RU.sync_installed(unit_cfg, run=hang) is False and main.read_text() == _old(new)
    sc = UnitSystemd()

    def no_analyze(argv, **kw):
        if argv[0] == "systemd-analyze":
            raise FileNotFoundError(argv[0])
        return sc(argv, **kw)
    assert RU.sync_installed(unit_cfg, run=no_analyze) is True and main.read_text() == new


def test_sync_sends_again_after_a_failed_send(unit_cfg, monkeypatch):
    _installed_units(main=_old(RU.render_unit(nw_bin=NW, env=ENV)))
    with monkeypatch.context() as broken:
        broken.setattr(M, "send", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
        assert RU.sync_installed(unit_cfg, run=UnitSystemd(fail="verify")) is False
    assert not RU._notice_path(unit_cfg).exists()
    assert _records(unit_cfg)[-1]["kind"] == "runner_unit_notice_failed"
    assert RU.sync_installed(unit_cfg, run=UnitSystemd(fail="verify")) is False
    assert len(_mail(unit_cfg, "conductor")) == 1


def _run_queue(cfg, monkeypatch, sc, **kw):
    """`queue.run` with the unit check going to `sc`; returns the ticks asked for."""
    real, ticked = RU.sync_installed, []
    monkeypatch.setattr(RU, "sync_installed", lambda c: real(c, run=sc))

    def tick(*a, **k):
        ticked.append(list(sc.calls))
        os.kill(os.getpid(), signal.SIGTERM)
        return Q.TickReport()
    monkeypatch.setattr(Q, "tick", tick)
    Q.run(cfg, poll_interval_s=0.01, **kw)
    return ticked


def test_queue_run_stops_for_the_restart_before_any_tick(unit_cfg, monkeypatch):
    _installed_units(main=_old(RU.render_unit(nw_bin=NW, env=ENV)))
    # like systemd's, the SIGTERM arrives after `restart --no-block` has returned
    term = threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM))
    sc = UnitSystemd(on_restart=term.start)
    try:
        assert _run_queue(unit_cfg, monkeypatch, sc) == []
    finally:
        term.cancel()                                   # never outlives queue.run's handler
    assert "restart" in sc.calls
    assert [r["reason"] for r in _records(unit_cfg, "stop")] == ["signal"]
    assert _records(unit_cfg, "runner_unit_restart_missed") == []


def test_queue_run_goes_on_when_the_restart_never_comes(unit_cfg, monkeypatch):
    _installed_units(main=_old(RU.render_unit(nw_bin=NW, env=ENV)))
    monkeypatch.setattr(RU, "RESTART_WAIT_S", 0.05)
    sc = UnitSystemd()
    [calls] = _run_queue(unit_cfg, monkeypatch, sc)
    assert "restart" in calls                              # checked before the first tick
    assert len(_records(unit_cfg, "runner_unit_restart_missed")) == 1


@pytest.mark.parametrize("kw", [{"once": True}, {"max_ticks": 1}])
def test_queue_run_leaves_the_unit_alone_outside_the_long_lived_loop(unit_cfg, monkeypatch, kw):
    old = _old(RU.render_unit(nw_bin=NW, env=ENV))
    main, _ = _installed_units(main=old)
    sc = UnitSystemd()
    assert len(_run_queue(unit_cfg, monkeypatch, sc, **kw)) == 1
    assert sc.calls == [] and main.read_text() == old


def test_conductor_skill_has_the_runner_unit_rule():
    text = (Path(__file__).resolve().parent.parent / "skills" / "nw-conduct"
            / "SKILL.md").read_text(encoding="utf-8")
    row = next(ln for ln in text.splitlines() if ln.startswith("| `message.runner_unit` |"))
    assert "starts `Runner unit update failed`" in row
    assert "do not run `nw queue install`" in row and "`nw queue restart`" in row
    assert "**Upgrade steps are never put to the human.**" in text
