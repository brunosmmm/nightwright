"""SPEC-0847: the daily check of every project's main."""
import ast
import datetime as dt
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from test_agentic_close import _commit, _git, _git_env, _pcfg, _project_yaml, world  # noqa: F401
from test_git_net import install_fake_ssh
from test_redmain_localize import _merged
from nightwright.agentic import cadence as CAD
from nightwright.agentic import close as CL
from nightwright.agentic import gates as G
from nightwright.agentic import git_net as GN
from nightwright.agentic import gitops as git
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import schemas as SC
from nightwright.agentic import sentinel as SN
from nightwright.cli import cli

pytestmark = pytest.mark.fast

PROJECT = "demo"
H = 3600.0
NOW = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc).timestamp()


@pytest.fixture
def clock(monkeypatch):
    """The sentinel's and red-main's clock: `clock.t`, settable."""
    c = SimpleNamespace(t=NOW)
    monkeypatch.setattr(SN, "_now", lambda now: c.t if now is None else float(now))
    monkeypatch.setattr(CAD.time, "time", lambda: c.t)
    monkeypatch.setattr(RM, "_now", lambda now: c.t if now is None else float(now))
    monkeypatch.setattr(RM, "_iso", lambda now: SN._iso(now))
    return c


@pytest.fixture
def env(world, clock, monkeypatch):
    cfg, root = world["cfg"], world["root"]
    projects = {PROJECT: root}

    def project_root(_cfg, project):
        if project not in projects:
            raise ValueError(f"no repo for {project}")
        return projects[project]

    def project_config(_cfg, project):
        r = project_root(_cfg, project)
        pcfg = P.load_project_config(r / ".nw" / "project.yaml")
        return {**pcfg, "_root": str(r), "project": project}

    monkeypatch.setattr(P, "project_root", project_root)
    monkeypatch.setattr(P, "project_config", project_config)
    monkeypatch.setattr("nightwright.rules.registered_projects", lambda _c: sorted(projects))
    monkeypatch.setattr(Q, "registered_projects", lambda _c: sorted(projects))
    ctx = SimpleNamespace(cfg=cfg, stop=__import__("threading").Event(),
                          hold_config=lambda project, error: False)    # not stale (SPEC-0851)
    return SimpleNamespace(cfg=cfg, root=root, projects=projects, ctx=ctx, clock=clock,
                           world=world, pool=Q.StepPool())


def _yaml(env, gates=("true",), policy="merge", tail="", **kw):
    (env.root / ".nw" / "project.yaml").write_text(_project_yaml(gates, policy, **kw) + tail)
    _git(env.root, "commit", "-q", "-am", f"cfg {gates} {policy}", "--allow-empty")
    return P.project_config(env.cfg, PROJECT)


def _head(repo, ref="HEAD"):
    return git.rev_parse(repo, ref)


def _new_commit(env, name="x.txt", text="1\n"):
    return _commit(env.root, name, text, f"change {name} {text}")


def _tick(env, pool=None):
    """One sentinel step, then wait for what it started and harvest it."""
    pool = pool or env.pool
    started = Q._sentinel_step(env.ctx, pool, [])
    for fl in (pool.fetch, pool.sentinel):
        if fl is not None:
            fl[1].exception(timeout=60)
    Q._sentinel_harvest(env.cfg, pool)
    return started


def _last(env):
    return SN.last_run(env.cfg, PROJECT)


# ---- candidates and the runner ----------------------------------------------------------------

def test_a_project_with_no_state_is_run_and_recorded(env):
    assert SN.projects(env.cfg) == []
    assert _tick(env) == PROJECT
    assert _last(env)["result"] == {"sha": _head(env.root), "at": SN._iso(NOW), "ok": True}


def test_broken_projects_do_not_stop_the_others(env, tmp_path):
    bad = tmp_path / "bad"
    (bad / ".nw").mkdir(parents=True)
    (bad / ".nw" / "project.yaml").write_text(": not yaml [")
    env.projects["aaa"] = bad
    env.projects["gone"] = tmp_path / "nowhere"
    assert "gone" not in SN.candidates(env.cfg)
    assert _tick(env) == PROJECT
    _tick(env)
    assert [r["project"] for r in Q.read_journal(env.cfg)
            if r["kind"] == "sentinel_failed"] == ["aaa"], "once per reason"


def test_candidates_order_oldest_attempt_or_result_first(env, tmp_path):
    for name in ("b", "c", "d"):
        env.projects[name] = env.root
    SN._note_run(env.cfg, "b", sha="1" * 40, ok=True, now=NOW)
    SN._note_run(env.cfg, "c", sha=None, ok=None, now=NOW - 10)     # an unfinished attempt
    SN.write_main_check(env.cfg, "d", "2" * 40, now=NOW - 100)
    assert SN.candidates(env.cfg) == [PROJECT, "d", "c", "b"]


# ---- the due rule -----------------------------------------------------------------------------

@pytest.mark.parametrize("record", ["sentinel", "old_file", "green", "merge"])
def test_due_by_each_record(env, record):
    pcfg, sha = _yaml(env), "1" * 40
    if record == "sentinel":
        SN._note_run(env.cfg, PROJECT, sha=sha, ok=False, now=NOW)
    elif record == "old_file":
        SN._write_last(env.cfg, PROJECT, {"sha": sha, "at": SN._iso(NOW), "ok": True})
    elif record == "green":
        SN._write(SN.state_path(env.cfg, PROJECT),
                  {**SN.empty_state(), "last_green_sha": sha, "last_green_at": SN._iso(NOW)})
    else:
        SN.write_main_check(env.cfg, PROJECT, sha, now=NOW)

    def due(base, hours):
        return SN.time_due(env.cfg, PROJECT, base, project_cfg=pcfg, now=NOW + hours * H)
    assert not due(sha, 48)
    assert not due("2" * 40, 23)
    assert due("2" * 40, 24)


def test_due_with_an_older_record_at_the_tip_is_not_due(env):
    pcfg = _yaml(env)
    SN.write_main_check(env.cfg, PROJECT, "1" * 40, now=NOW - 48 * H)
    SN._note_run(env.cfg, PROJECT, sha="2" * 40, ok=True, now=NOW - 30 * H)
    assert not SN.time_due(env.cfg, PROJECT, "1" * 40, project_cfg=pcfg)
    assert SN.time_due(env.cfg, PROJECT, "3" * 40, project_cfg=pcfg)


@pytest.mark.parametrize("stored,hours", [({}, 24.0), ({"interval_hours": 6}, 6.0),
                                          ({"interval_hours": 0}, 0.0),
                                          ({"interval_hours": False}, 0.0),
                                          ({"interval_hours": None}, 0.0)])
def test_interval(env, stored, hours):
    env.cfg["agentic"] = {"sentinel": stored}
    assert SN.interval_hours(env.cfg) == hours
    assert SN.time_due(env.cfg, PROJECT, "1" * 40, project_cfg=_yaml(env)) is bool(hours)


def test_interval_off_starts_no_daily_run(env):
    env.cfg["agentic"] = {"sentinel": {"interval_hours": 0}}
    assert _tick(env) is None and _last(env) is None


CADENCE = "cadence:\n  - {name: nightly, cmd: 'false', every_hours: 1000}\n"


@pytest.mark.parametrize("tail", [CADENCE, "sentinel: {enabled: false}\n"])
def test_cadence_or_disabled_gets_no_daily_run(env, tail):
    _yaml(env, tail=tail)
    assert _tick(env) is None
    assert _last(env) is None


def test_disabled_gets_no_automatic_run_of_a_red_episode(env):
    pcfg = _yaml(env, gates=("false",))
    SN.run(env.cfg, PROJECT, project_cfg=pcfg)
    _yaml(env, gates=("false",), tail="sentinel: {enabled: false}\n")   # also moves the base
    assert _tick(env) is None


# ---- set up -----------------------------------------------------------------------------------

@pytest.mark.parametrize("gates", [(), (("true", False),)])
def test_not_set_up_runs_and_records_nothing(env, gates):
    pcfg = _yaml(env, gates=gates) if gates else {
        **P.project_config(env.cfg, PROJECT), "gates": []}
    assert not SN.set_up(pcfg)
    out = SN.run(env.cfg, PROJECT, project_cfg=pcfg)
    assert out["ok"] is None and out["not_set_up"] is True
    assert _last(env) is None and not SN.state_path(env.cfg, PROJECT).exists()


def test_not_set_up_starts_nothing_in_the_runner_even_when_due(env):
    _yaml(env, gates=(("true", False),))
    RM.set_due(env.cfg, PROJECT, "re-check")
    assert _tick(env) is None and _last(env) is None


@pytest.mark.parametrize("as_json", [False, True])
def test_not_set_up_command(env, monkeypatch, as_json):
    _yaml(env, gates=(("true", False),))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: env.cfg)
    res = CliRunner().invoke(cli, ["queue", "sentinel", "run", "--project", PROJECT]
                             + (["--json"] if as_json else []))
    assert res.exit_code == 1, res.output
    if as_json:
        doc = json.loads(res.output)
        assert doc["ok"] is None and doc["not_set_up"] is True
    else:
        assert f"sentinel {PROJECT}: not set up (no required close gate)" in res.output
    assert _last(env) is None


def test_no_gate_result_is_neither_green_nor_red(env, tmp_path):
    out = SN._outcome(env.cfg, PROJECT, _yaml(env), env.root, _head(env.root), [], False,
                      tmp_path, None, {})
    assert out["ok"] is None and not SN.state_path(env.cfg, PROJECT).exists()


# ---- a merge counts ---------------------------------------------------------------------------

def test_a_close_writes_the_merge_record_and_no_daily_run_follows(env):
    pcfg = _pcfg(env.world, gates=("true", ("true", False)))
    out = CL.close_campaign(env.cfg, env.world["state"], pcfg)
    assert out.next_state == "MERGED"
    rec = json.loads(SN.main_check_path(env.cfg, PROJECT).read_text())
    assert rec["sha"] == _head(env.root, "main") and rec["at"]
    assert not SN.time_due(env.cfg, PROJECT, rec["sha"], project_cfg=pcfg, now=NOW + 999 * H)


def _gate_run(*results, head="m", reused=(), interrupted=False):
    return SimpleNamespace(
        head=head, reused=reused, interrupted=interrupted,
        results=[SimpleNamespace(name=n, ok=ok, interrupted=False) for n, ok in results])


@pytest.mark.parametrize("run", [
    None,
    _gate_run(("g0", True), ("g1", True), reused=("g2",)),
    _gate_run(("g0", True)),                                   # g1 skipped by paths
    _gate_run(("g0", True), ("g1", False)),                    # an optional gate failed
    _gate_run(("g0", True), ("g1", True), head="other"),
    _gate_run(("g0", True), ("g1", True), interrupted=True),
])
def test_no_merge_record_unless_every_close_gate_passed(env, run):
    pcfg, events = _yaml(env, gates=("true", ("true", False))), []
    CL._record_main_check(env.cfg, {"project": PROJECT}, pcfg, "m", run, events)
    assert not SN.main_check_path(env.cfg, PROJECT).exists() and not events


def test_merge_record_needs_a_required_gate_and_a_write_error_is_minor(env, monkeypatch):
    state, run = {"project": PROJECT}, _gate_run(("g0", True))
    CL._record_main_check(env.cfg, state, _yaml(env, gates=(("true", False),)), "m", run, [])
    assert not SN.main_check_path(env.cfg, PROJECT).exists()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(SN, "write_main_check", boom)
    events = []
    CL._record_main_check(env.cfg, state, _yaml(env), "m", run, events)
    assert [(t, e["severity"]) for t, e in events] == [("finding", "minor")]


# ---- pull-request projects --------------------------------------------------------------------

def _push(env, tmp_path, name):
    """A commit on the remote main that the local branch lacks."""
    other = tmp_path / f"other-{name}"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)],
                   check=True)
    sha = _commit(other, name, "r\n", f"remote {name}")
    _git(other, "push", "-q", "origin", "main")
    return sha


@pytest.mark.parametrize("policy", ["pr", "draft-pr"])
def test_pr_project_tests_the_remote_base(env, tmp_path, policy):
    _yaml(env, policy=policy)
    local, remote = _head(env.root, "main"), _push(env, tmp_path, "r.txt")
    assert _tick(env) is None, "not fetched yet: nothing is due"
    assert _tick(env) == PROJECT
    assert _last(env)["sha"] == remote
    assert _head(env.root, "main") == local


def test_pr_project_failed_fetch_records_nothing(env, monkeypatch):
    _yaml(env, policy="pr")
    _git(env.root, "remote", "set-url", "origin", str(env.root / "nope"))
    local = _head(env.root, "main")
    assert _tick(env) is None
    assert _tick(env) is None
    assert _last(env) is None and _head(env.root, "main") == local
    env.clock.t += SN.FETCH_S + 1                       # a second attempt, the same reason
    _tick(env)
    _tick(env)
    lines = [e for e in Q.read_journal(env.cfg) if e["kind"] == "sentinel_failed"]
    assert len(lines) == 1 and "fetch failed" in lines[0]["error"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: env.cfg)
    res = CliRunner().invoke(cli, ["queue", "sentinel", "run", "--project", PROJECT])
    assert res.exit_code != 0 and _last(env) is None


def test_pr_project_red_episode_sees_a_pushed_commit_within_an_hour(env, tmp_path):
    _yaml(env, policy="pr", gates=("test ! -f bad",))
    _git(env.root, "push", "-q", "origin", "main")
    _commit(env.root, "bad", "x\n", "red")
    _git(env.root, "push", "-q", "origin", "main")
    red = _head(env.root)
    _tick(env)
    assert _tick(env) == PROJECT and _last(env)["sha"] == red
    fix = _push(env, tmp_path, "fix.txt")
    env.clock.t += SN.FETCH_S + 1
    for _ in range(3):
        _tick(env)
    assert _last(env)["sha"] == fix


def test_pr_project_red_with_a_diverged_local_branch_is_not_awaiting_refresh(env):
    pcfg = _yaml(env, policy="pr", gates=("false",))
    _git(env.root, "push", "-q", "origin", "main")
    _new_commit(env)                                    # local only
    SN.fetch(env.cfg, PROJECT, pcfg)
    out = SN.run(env.cfg, PROJECT, project_cfg=pcfg)
    assert out["sha"] == _head(env.root, "origin/main") != _head(env.root, "main")
    rec = RM.read(env.cfg, PROJECT)
    assert rec["open"] and not rec.get("awaiting_refresh")


def test_fetch_wanted(env):
    pcfg = _yaml(env, policy="pr")

    def wanted(hours):
        return SN.fetch_wanted(env.cfg, PROJECT, pcfg, now=NOW + hours * H)
    assert not SN.fetch_wanted(env.cfg, PROJECT, _yaml(env), now=NOW)     # not a pr project
    pcfg = _yaml(env, policy="pr")
    assert wanted(0), "no result yet"
    SN._note_run(env.cfg, PROJECT, sha="1" * 40, ok=True, now=NOW)
    assert not wanted(23) and wanted(24)
    RM.set_due(env.cfg, PROJECT, "re-check")
    assert wanted(2)
    RM.path(env.cfg, PROJECT).unlink()
    SN._note_run(env.cfg, PROJECT, sha="2" * 40, ok=False, now=NOW)
    assert wanted(1.5), "the retry's time has come"
    SN.fetch(env.cfg, PROJECT, pcfg, now=NOW + 2 * H)
    assert not wanted(2.5), "at most one fetch an hour"
    assert SN.fetched(env.cfg, PROJECT, pcfg, now=NOW + 2.5 * H)
    assert not SN.fetched(env.cfg, PROJECT, pcfg, now=NOW + 3.5 * H)


# ---- one retry --------------------------------------------------------------------------------

def test_red_count(env):
    def note(sha, ok, at):
        SN._note_run(env.cfg, PROJECT, sha=sha, ok=ok, now=at)
        r = _last(env)
        return r["red_tries"], r["red_sha"], (r["result"] or {}).get("sha")
    assert note("a", False, NOW) == (1, "a", "a")
    assert note("a", False, NOW) == (2, "a", "a")
    assert note("b", None, NOW + H) == (2, "a", "a")
    assert _last(env)["result"]["at"] == SN._iso(NOW)
    assert note("b", False, NOW) == (1, "b", "b")
    assert note("c", True, NOW) == (0, None, "c")
    # the limit is on the red commit only, awaited or not, whatever the last run was
    SN._note_run(env.cfg, PROJECT, sha="a", ok=False, now=NOW)
    SN._note_run(env.cfg, PROJECT, sha="a", ok=False, now=NOW)
    for awaited in (False, True):
        why = SN.backoff(env.cfg, PROJECT, "a", now=NOW + 99 * H, awaited=awaited)
        assert why == "red twice at a; waiting for the base to move"
        assert SN.backoff(env.cfg, PROJECT, "b", now=NOW, awaited=awaited) is None
    SN._note_run(env.cfg, PROJECT, sha="a", ok=None, now=NOW)
    assert "red twice" in SN.backoff(env.cfg, PROJECT, "a", now=NOW + 99 * H)


def _starts(env, hours):
    """Ticks spread over `hours`; the number of sentinel runs the runner started."""
    n = 0
    for _ in range(hours):
        n += _tick(env) is not None
        env.clock.t += H + 1
    return n


@pytest.mark.parametrize("interval,red_main", [(24, False), (0, False), (24, True)])
def test_the_runner_runs_a_red_commit_exactly_twice(env, interval, red_main):
    env.cfg["agentic"] = {"sentinel": {"interval_hours": interval},
                          "red_main": {"enabled": red_main}}
    pcfg = _yaml(env, gates=("false",))
    if not interval:                       # the clock is off: the first run is a manual one
        SN.run(env.cfg, PROJECT, project_cfg=pcfg)
        env.clock.t += H + 1
    assert _starts(env, 60) == (2 if interval else 1)
    assert _last(env)["red_tries"] == 2
    SN.run(env.cfg, PROJECT, project_cfg=pcfg)          # a manual run ignores the limit
    assert _last(env)["red_tries"] == 3
    _new_commit(env)
    env.clock.t += 25 * H
    if interval:
        assert _tick(env) == PROJECT and _last(env)["red_tries"] == 1


def test_an_unfinished_run_at_a_new_commit_keeps_the_retry_and_the_wait(env):
    pcfg = _yaml(env, gates=("false",))
    red = _head(env.root)
    SN._note_run(env.cfg, PROJECT, sha=red, ok=False, now=NOW)
    new = _new_commit(env)
    SN._note_run(env.cfg, PROJECT, sha=new, ok=None, now=NOW + 24 * H)
    assert SN.time_due(env.cfg, PROJECT, new, project_cfg=pcfg, now=NOW + 24 * H)
    assert not SN.time_due(env.cfg, PROJECT, new, project_cfg=pcfg, now=NOW + 23 * H)
    assert SN.backoff(env.cfg, PROJECT, new, now=NOW + 24 * H + 60).startswith("failed")
    assert SN.backoff(env.cfg, PROJECT, new, now=NOW + 26 * H) is None
    assert _last(env)["red_tries"] == 1 and _last(env)["red_sha"] == red


def _promoted(env, source, sha):
    """An open episode of `source` at `sha`, awaiting refresh, as `_promote` leaves it."""
    other = RM.SENTINEL if source != RM.SENTINEL else "cadence:other"
    RM.on_red(env.cfg, PROJECT, sha, ["x"], root=env.root, base="main", source=other)
    RM.on_red(env.cfg, PROJECT, sha, ["y"], root=env.root, base="main", source=source,
              gates=["g0"])
    env.clock.t += 60
    RM.on_green(env.cfg, PROJECT, sha, source=other, root=env.root)
    rec = RM.read(env.cfg, PROJECT)
    assert rec["source"] == source and rec["awaiting_refresh"] and rec["gates"] == ["g0"]


def test_a_promoted_sentinel_episode_gets_one_confirming_run(env):
    _yaml(env, gates=("false",))
    sha = _head(env.root)
    for _ in range(2):
        SN._note_run(env.cfg, PROJECT, sha=sha, ok=False)
    env.clock.t += 60
    _promoted(env, RM.SENTINEL, sha)
    assert SN.confirm_due(env.cfg, PROJECT, sha)
    env.clock.t += 60
    assert _tick(env) == PROJECT
    assert not SN.confirm_due(env.cfg, PROJECT, sha)
    assert _starts(env, 30) == 0


def test_a_promoted_cadence_episode_gets_one_confirming_run(env):
    pcfg = _yaml(env, tail=CADENCE)
    sha = _head(env.root)
    for _ in range(2):
        CAD.run(env.cfg, PROJECT, "nightly", project_cfg=pcfg)
    RM.path(env.cfg, PROJECT).unlink()                  # the runs opened their own episode
    env.clock.t += 60
    _promoted(env, "cadence:nightly", sha)
    row = CAD._read_doc(CAD.state_path(env.cfg, PROJECT))["jobs"]["nightly"]
    assert row["red_tries"] == 2
    assert CAD._confirm(env.cfg, PROJECT, "nightly", row, sha)
    doc = CAD._read_doc(CAD.state_path(env.cfg, PROJECT))
    doc["jobs"]["nightly"]["forced"] = False            # without `_promote`'s force
    CAD._write(env.cfg, PROJECT, doc)
    hit = CAD.pick(env.cfg, PROJECT, project_cfg=pcfg, base_sha=sha)
    assert hit == ("nightly", "confirm")
    CAD.run(env.cfg, PROJECT, "nightly", project_cfg=pcfg)
    env.clock.t += 2000 * H
    assert CAD.pick(env.cfg, PROJECT, project_cfg=pcfg, base_sha=sha) is None
    assert CAD.awaited_due(env.cfg, PROJECT, "nightly", project_cfg=pcfg, base_sha=sha) is None


def test_cadence_row_limit(env):
    job, row = {"name": "j", "every_hours": 1}, CAD.initial_row(NOW)
    CAD._consume(row, None, False, "a", NOW)
    assert CAD.due(job, row, "a", NOW + 2 * H) == "retry"
    CAD._consume(row, "crashed", None, "a", NOW)
    assert row["red_tries"] == 1
    CAD._consume(row, None, False, "a", NOW)
    assert CAD.due(job, row, "a", NOW + 99 * H) is None
    assert CAD._due_awaited(job, row, "a", NOW + 99 * H) is None
    assert CAD.due(job, row, "b", NOW + 99 * H) == "hours"
    assert CAD.due(job, {**row, "forced": True}, "a", NOW) == "forced"
    CAD._consume(row, None, True, "b", NOW)
    assert (row["red_tries"], row["red_sha"]) == (0, None)


# ---- finding the breaking merge ---------------------------------------------------------------

def _episode(env, gates, failing, results="", yaml_gates=("sh check.sh",)):
    pcfg = _yaml(env, gates=yaml_gates)
    if results:
        pcfg["gates"][0]["results"] = {"format": results}
    base = _commit(env.root, "check.sh", "test ! -f broken\n", "check")
    merges = []
    for i, name in enumerate(("one", "broken", "three")):
        target = _head(env.root)
        merges.append({"campaign": f"c{i}", "target_sha": target,
                       "merged_sha": _new_commit(env, name, f"{i}\n")})
    rec = {**RM._blank(), "episode": 1, "open": True, "source": "sentinel", "gates": gates,
           "failing": failing, "merges": merges, "last_green_sha": base}
    RM._save(env.cfg, PROJECT, rec)
    return pcfg


def test_localize_with_a_shell_gate(env):
    pcfg = _episode(env, ["g0"], ["g0"])
    out = RM.localize(env.cfg, PROJECT, root=env.root, project_cfg=pcfg)
    assert out["culprit"]["campaign"] == "c1", out


@pytest.mark.parametrize("gates,why", [([], "no failing gate to probe"),
                                       (["gone"], "probe failed: gate gone")])
def test_localize_without_a_usable_gate_names_nobody(env, gates, why):
    pcfg = _episode(env, gates, ["gone"])
    out = RM.localize(env.cfg, PROJECT, root=env.root, project_cfg=pcfg)
    assert out["culprit"] is None and out["why"].startswith(why)


@pytest.mark.parametrize("gates", [["g0"], []])
def test_a_pytest_episode_keeps_the_pytest_probe(env, monkeypatch, gates):
    pcfg = _episode(env, gates, ["t.py::test_x"], results="pytest")
    seen = []
    monkeypatch.setattr(RM, "_probe", lambda wt, ids, *a: seen.append(ids)
                        or not (wt / "broken").exists())
    monkeypatch.setattr(RM, "_run_probe", lambda *a: pytest.fail("gate probe"))
    out = RM.localize(env.cfg, PROJECT, root=env.root, project_cfg=pcfg)
    assert out["culprit"]["campaign"] == "c1" and seen[0] == ["t.py::test_x"]


def test_later_red_adds_its_gate_names(env):
    sha = _head(env.root)
    RM.on_red(env.cfg, PROJECT, sha, ["a"], root=env.root, base="main", gates=["g0"])
    RM.on_red(env.cfg, PROJECT, sha, ["b"], root=env.root, base="main", gates=["g1", "g0"])
    assert RM.read(env.cfg, PROJECT)["gates"] == ["g0", "g1"]


# ---- the runner's day, and the edges ----------------------------------------------------------

def test_the_runner_waits_a_day_and_for_a_moved_base(env):
    assert _tick(env) == PROJECT
    env.clock.t += 48 * H
    assert _tick(env) is None, "unmoved"
    env.clock.t = NOW + 23 * H
    _new_commit(env)
    assert _tick(env) is None, "young"
    env.clock.t = NOW + 24 * H
    assert _tick(env) == PROJECT
    assert _tick(env) is None and _last(env)["sha"] == _head(env.root)


def test_manual_runs_of_a_pr_project_fetch_first(env, tmp_path, monkeypatch):
    _yaml(env, policy="pr", tail=CADENCE)
    remote = _push(env, tmp_path, "r.txt")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: env.cfg)
    res = CliRunner().invoke(cli, ["queue", "sentinel", "run", "--project", PROJECT])
    assert res.exit_code == 0 and _last(env)["sha"] == remote, res.output
    _git(env.root, "remote", "set-url", "origin", str(env.root / "nope"))
    res = CliRunner().invoke(cli, ["gate", "cadence", "run", "nightly", "--project", PROJECT])
    assert res.exit_code == 2 and "nope" in res.output, res.output
    row = (CAD._read_doc(CAD.state_path(env.cfg, PROJECT)) or {"jobs": {}})["jobs"]
    assert not row.get("nightly", {}).get("forced")


def test_pr_cadence_job_waits_for_a_fetch_and_runs_the_remote(env, tmp_path):
    _yaml(env, policy="pr", tail="cadence:\n  - {name: nightly, cmd: 'true', every_hours: 1}\n")
    remote = _push(env, tmp_path, "r.txt")
    CAD.force(env.cfg, PROJECT, "nightly")
    assert _tick(env) is None, "not fetched yet"
    assert _tick(env) == PROJECT
    row = CAD._read_doc(CAD.state_path(env.cfg, PROJECT))["jobs"]["nightly"]
    assert row["last_run_sha"] == remote


def test_fetch_wanted_for_cadence_and_never_without_a_possible_run(env):
    pcfg = _yaml(env, policy="pr", tail=CADENCE)
    CAD.record_green(env.cfg, PROJECT, "nightly", "1" * 40, now=NOW)

    def wanted(cfg_, hours):
        return SN.fetch_wanted(env.cfg, PROJECT, cfg_, now=NOW + hours * H)
    assert not wanted(pcfg, 2) and wanted(pcfg, 1001)
    RM.on_red(env.cfg, PROJECT, "1" * 40, ["x"], source="cadence:nightly")
    assert wanted(pcfg, 2), "a red episode waits on the job"
    RM.path(env.cfg, PROJECT).unlink()
    assert not wanted(_yaml(env, policy="pr", gates=(("true", False),)), 99)
    assert not wanted(_yaml(env, policy="pr", tail="sentinel: {enabled: false}\n"), 99)


def test_one_fetch_at_a_time(env):
    _yaml(env, policy="pr")
    env.pool.fetch = ("other", SimpleNamespace(done=lambda: False))
    env.pool.submit = lambda *a: pytest.fail("a second fetch")
    Q._fetch_step(env.ctx, env.pool)
    assert env.pool.fetch[0] == "other"


def test_a_cadence_episode_is_probed_with_the_job_command(env):
    pcfg = _yaml(env, tail="cadence:\n  - {name: nightly, cmd: 'sh j.sh', every_hours: 1}\n")
    rec = {"source": "cadence:nightly", "gates": ["nightly"], "failing": ["nightly"]}
    assert [g["cmd"] for g in RM._gate_probes(env.cfg, PROJECT, rec, pcfg)] == ["sh j.sh"]


@pytest.mark.parametrize("case", ["ok", "transport", "interrupted", "empty"])
def test_the_gate_probe_on_a_worker(env, monkeypatch, case):
    from contextlib import nullcontext
    from nightwright.agentic import gate_slots
    from nightwright.agentic import remote_gates as RG
    pcfg = _episode(env, ["g0"], ["g0"])
    monkeypatch.setattr(SN, "_placement", lambda c, p, pc, wt, seq: (
        [("box", 1)], None, {"id": "x", "project": p, "repo": {"worktree": str(wt)}}))
    monkeypatch.setattr(SN, "_wait_args", lambda *a: (None, None))
    monkeypatch.setattr(gate_slots, "acquire", lambda *a, **k: nullcontext(
        SimpleNamespace(pool="box", interrupted=False)))

    def detached(worker, one, state, cfg, seq, logs, stop=None, durable=None):
        if case == "transport":
            raise RG.RemoteFailure("transport", "ssh died")
        ok = not (SN.worktree_path(env.cfg, PROJECT) / "broken").exists()
        results = [] if case == "empty" else [SimpleNamespace(ok=ok, interrupted=False)]
        return SimpleNamespace(results=results, interrupted=case == "interrupted")
    monkeypatch.setattr(RG, "run_detached", detached)
    out = RM.localize(env.cfg, PROJECT, root=env.root, project_cfg=pcfg)
    if case == "ok":
        assert out["culprit"]["campaign"] == "c1"
    elif case == "interrupted":
        assert out["culprit"] is None and out["retry"] is True
    else:
        assert out["culprit"] is None and out["why"].startswith("probe failed:")


# ---- the journal records the daily check makes routine ----------------------------------------

def test_every_sentinel_and_red_main_writer_matches_the_record_schema():
    prefixes = ("sentinel_", "cadence_", "red_main_", "red_stale", "reexec_held")
    seen = set()
    for path in Path(SC.__file__).parent.parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and len(node.args) > 1
                    and getattr(node.func, "id", getattr(node.func, "attr", None)) == "journal"
                    and isinstance(node.args[1], ast.Constant)
                    and str(node.args[1].value).startswith(prefixes)):
                continue
            kind = node.args[1].value
            seen.add(kind)
            assert kind in SC.RUNNER_KINDS, f"{path.name}:{node.lineno} {kind}"
            missing = set(SC.RUNNER_KINDS[kind]) - {k.arg for k in node.keywords}
            assert not missing, f"{path.name}:{node.lineno} {kind} lacks {missing}"
    assert {"sentinel_started", "sentinel_done", "cadence_done", "red_main_fix_merged"} <= seen


def test_a_red_daily_check_journals_valid_records(env):
    _yaml(env, gates=("false",))
    _tick(env)
    _tick(env)
    records = Q.read_journal(env.cfg)
    assert {"sentinel_started", "sentinel_done", "sentinel_deferred"} \
        <= {r["kind"] for r in records}
    assert [p for r in records for p in SC.runner_problems(r)] == []


# ---- the gate names a real red run records ----------------------------------------------------

def test_a_red_run_records_the_failed_gates_and_localize_uses_them(env):
    pcfg = _yaml(env, gates=("sh check.sh", "true", ("false", False)))
    _commit(env.root, "check.sh", "test ! -f broken\n", "check")
    assert SN.run(env.cfg, PROJECT, project_cfg=pcfg)["ok"] is True
    for i, name in enumerate(("one", "broken", "three")):
        target = _head(env.root)
        _merged(env.cfg, f"c{i}", target, _new_commit(env, name, f"{i}\n"))
    assert SN.run(env.cfg, PROJECT, project_cfg=pcfg)["ok"] is False
    rec = RM.read(env.cfg, PROJECT)
    assert rec["gates"] == ["g0"], "only the failing required gate"
    assert [m["campaign"] for m in rec["merges"]] == ["c0", "c1", "c2"]
    out = RM.localize(env.cfg, PROJECT, root=env.root, project_cfg=pcfg)
    assert out["culprit"]["campaign"] == "c1", out


def test_a_red_cadence_run_records_its_job_as_the_gate(env):
    pcfg = _yaml(env, tail=CADENCE)
    assert CAD.run(env.cfg, PROJECT, "nightly", project_cfg=pcfg)["ok"] is False
    assert RM.read(env.cfg, PROJECT)["gates"] == ["nightly"]


def test_gate_names_survive_a_deferred_red(env):
    sha = _head(env.root)
    for source, gate in ((RM.SENTINEL, "g0"), ("cadence:a", "a"), ("cadence:b", "b")):
        RM.on_red(env.cfg, PROJECT, sha, [gate], root=env.root, base="main", source=source,
                  gates=[gate])
    RM.on_green(env.cfg, PROJECT, sha, root=env.root)
    rec = RM.read(env.cfg, PROJECT)
    assert rec["source"] == "cadence:a" and rec["gates"] == ["a"]
    assert rec["deferred_reds"]["cadence:b"]["gates"] == ["b"]


@pytest.mark.parametrize("how", ["run", "adopt"])
def test_pr_cadence_red_with_a_diverged_local_branch_is_not_awaiting_refresh(env, tmp_path,
                                                                             monkeypatch, how):
    pcfg = _yaml(env, policy="pr", tail=CADENCE)
    _git(env.root, "push", "-q", "origin", "main")
    _new_commit(env)                                    # local only
    SN.fetch(env.cfg, PROJECT, pcfg)
    remote = _head(env.root, "origin/main")
    assert remote != _head(env.root, "main")
    if how == "run":
        out = CAD.run(env.cfg, PROJECT, "nightly", project_cfg=pcfg)
    else:
        red = G.GateResult("nightly", True, False, 1, False, 1.0, "001-nightly.log", "")
        monkeypatch.setattr(RG, "adopt_standalone",
                            lambda *a, **k: G.GateRun(1, False, (red,), "", 1.0))
        out = CAD.adopt(env.cfg, {
            "campaign": CAD.campaign_id(PROJECT, "nightly"), "job_id": "j1", "worker": "box",
            "project": PROJECT, "job": "nightly", "sha": remote, "seq_or_run": 1,
            "reason": None, "logs_dir": str(tmp_path / "logs"),
            "gate_defs": [P.cadence_gate(pcfg["cadence"][0])], "started_at": SN._iso(NOW)})
    assert out["sha"] == remote and out["ok"] is False
    rec = RM.read(env.cfg, PROJECT)
    assert rec["open"] and not rec.get("awaiting_refresh")


# ---- the probe with test ids ------------------------------------------------------------------

@pytest.mark.parametrize("gates,yaml_gates,results", [
    (["g0"], ("sh check.sh",), ""),                            # not a pytest gate
    (["g0", "g1"], ("sh check.sh", "true"), "pytest"),         # one of two is not
])
def test_test_ids_with_a_gate_that_is_not_pytest_use_the_gate_probe(env, monkeypatch, gates,
                                                                    yaml_gates, results):
    pcfg = _episode(env, gates, ["t.py::test_x"], results, yaml_gates)
    monkeypatch.setattr(RM, "_probe", lambda *a: pytest.fail("pytest probe"))
    out = RM.localize(env.cfg, PROJECT, root=env.root, project_cfg=pcfg)
    assert out["culprit"]["campaign"] == "c1", out


# ---- not set up, with a cadence episode open --------------------------------------------------

@pytest.mark.parametrize("as_json", [False, True])
def test_not_set_up_still_runs_the_job_of_an_open_cadence_episode(env, monkeypatch, as_json):
    _yaml(env, gates=(("true", False),), tail=CADENCE)
    RM.on_red(env.cfg, PROJECT, _head(env.root), ["nightly"], root=env.root, base="main",
              source="cadence:nightly", gates=["nightly"])
    monkeypatch.setattr("nightwright.cli.load_config", lambda: env.cfg)
    res = CliRunner().invoke(cli, ["queue", "sentinel", "run", "--project", PROJECT]
                             + (["--json"] if as_json else []))
    assert res.exit_code == 1, res.output
    row = CAD._read_doc(CAD.state_path(env.cfg, PROJECT))["jobs"]["nightly"]
    assert row["last_run_sha"] == _head(env.root) and row["last_ok"] is False, "the job ran"
    assert _last(env) is None, "no sentinel run"
    if as_json:
        doc = json.loads(res.output)
        assert doc["not_set_up"] is True and doc["ok"] is None
        assert (doc["episode_job"]["job"], doc["episode_job"]["ok"]) == ("nightly", False)
    else:
        lines = res.output.splitlines()
        assert lines[0] == f"sentinel {PROJECT}: not set up (no required close gate)"
        assert "cadence job nightly (episode 1): red, episode stays open: nightly" in res.output


# ---- a confirming run that did not finish -----------------------------------------------------

def test_an_unfinished_confirming_sentinel_run_waits_before_the_next(env):
    wait = SN.AWAITED_RETRY_S
    for ok in (False, False, None):
        SN._note_run(env.cfg, PROJECT, sha="a", ok=ok, now=NOW)

    def why(after):
        return SN.backoff(env.cfg, PROJECT, "a", now=NOW + after, awaited=True, confirm=True)
    assert why(wait - 1).startswith("failed at a; retry after")
    assert why(wait) is None


def test_an_unfinished_confirming_cadence_run_waits_before_the_next(env):
    wait, job, row = SN.AWAITED_RETRY_S, {"name": "j"}, CAD.initial_row(NOW)
    for ok in (False, False, None):
        CAD._consume(row, None, ok, "a", NOW)
    assert CAD._due_awaited(job, row, "a", NOW + wait - 1, confirm=True) is None
    assert CAD._due_awaited(job, row, "a", NOW + wait, confirm=True) == "confirm"


# ---- SPEC-0859: a refused sign-in --------------------------------------------------------

def _ssh_project(env, tmp_path, monkeypatch, tail=""):
    """A pull-request project whose remote is an SSH URL the fake `ssh` answers."""
    pcfg = _yaml(env, policy="pr", tail=tail)
    _git(env.root, "push", "-q", "origin", "main")
    fake = install_fake_ssh(tmp_path, monkeypatch)
    _git(env.root, "remote", "set-url", "origin", f"git@github.com:{tmp_path / 'origin.git'}")
    return pcfg, fake


def _kinds(env, kind):
    return [r for r in Q.read_journal(env.cfg) if r["kind"] == kind]


def test_a_refused_fetch_is_not_repeated_on_a_timer(env, tmp_path, monkeypatch):
    _, fake = _ssh_project(env, tmp_path, monkeypatch)
    for _ in range(5):
        _tick(env)
        env.clock.t += 30 * SN.FETCH_S
    assert len(fake.contacts()) == 1 and _last(env) is None
    assert len(_kinds(env, "git_signin_failed")) == 1 and _kinds(env, "sentinel_failed") == []


def test_a_network_failure_is_retried_after_an_hour(env, tmp_path, monkeypatch):
    _, fake = _ssh_project(env, tmp_path, monkeypatch)
    fake.set("refuse", "ssh: Could not resolve hostname github.com")
    for hours in (0, 0.5, 1.1):
        env.clock.t = NOW + hours * H
        _tick(env)
        _tick(env)
    assert len(fake.contacts()) == 2


def test_a_changed_remote_is_fetched_again_by_the_next_tick(env, tmp_path, monkeypatch):
    pcfg, fake = _ssh_project(env, tmp_path, monkeypatch)
    _tick(env)
    _tick(env)
    fake.set("ok")
    _git(env.root, "remote", "set-url", "origin", f"git@github.com:{tmp_path}//origin.git")
    assert SN.fetch_wanted(env.cfg, PROJECT, pcfg, now=NOW)    # no hour to wait
    assert GN.record(env.cfg, env.root, "origin")              # asking removes nothing
    _tick(env)
    assert len(fake.contacts()) == 2 and GN.record(env.cfg, env.root, "origin") is None


def test_what_the_human_fetched_is_checked_with_no_fetch_by_nw(env, tmp_path, monkeypatch):
    pcfg, fake = _ssh_project(env, tmp_path, monkeypatch)
    _tick(env)
    _tick(env)
    assert not SN.fetched(env.cfg, PROJECT, pcfg)
    pushed = _push(env, tmp_path, "human.txt")
    fake.set("ok")
    _git(env.root, "fetch", "-q", "origin")                     # the human
    fake.set("refuse")
    contacts = len(fake.contacts())
    env.clock.t += 30 * SN.FETCH_S                             # evidence does not expire
    for _ in range(3):
        _tick(env)
    assert _last(env)["sha"] == pushed and len(fake.contacts()) == contacts
    at = _last(env)["at"]
    env.clock.t += 30 * SN.FETCH_S
    for _ in range(3):
        _tick(env)
    assert _last(env)["at"] == at                              # not checked again


@pytest.mark.parametrize("args", [["queue", "sentinel", "run"], ["gate", "cadence", "run",
                                                                 "nightly"]])
def test_the_manual_commands_fetch_in_the_foreground(env, tmp_path, monkeypatch, args):
    """Through the real `SN.fetch`: the agent is used, ssh may ask, the refusal is lifted."""
    pcfg, fake = _ssh_project(env, tmp_path, monkeypatch, tail=CADENCE)
    with pytest.raises(GN.SignInBlocked):
        SN.fetch(env.cfg, PROJECT, pcfg)                        # the runner's, refused
    assert GN.record(env.cfg, env.root, "origin")
    fake.set("ok")
    before = len(fake.contacts())
    monkeypatch.setattr("nightwright.cli.load_config", lambda: env.cfg)
    res = CliRunner().invoke(cli, [*args, "--project", PROJECT])
    assert "could not sign in" not in res.output, res.output
    [call] = fake.contacts()[before:]
    assert call["env"]["SSH_AUTH_SOCK"] == "/run/agent.sock"
    assert "BatchMode=yes" not in call["args"] and "IdentityAgent=none" not in call["args"]
    assert GN.record(env.cfg, env.root, "origin") is None
