"""SPEC-0359 §4-5: the full-suite sentinel on the base branch and its `gate_reuse.json` state."""
import contextlib
import datetime as dt
import json
import os
import signal
import threading
import time
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import waits

from test_agentic_close import _commit, _git_env, _pcfg, world  # noqa: F401
from test_agentic_close_reuse import _declined, rw  # noqa: F401
from nightwright.agentic import cadence as CAD
from nightwright.agentic import close as CL
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import gate_slots
from nightwright.agentic import gates as G
from nightwright.agentic import gitops as git
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import sentinel as SN
from nightwright.agentic import store
from nightwright.cli import cli

pytestmark = pytest.mark.fast

PROJECT = "demo"
SCFG = {"enabled": True, "after_reuses": 3, "max_age_s": 86400}
NOW = dt.datetime(2026, 11, 1, 12, 0, tzinfo=dt.timezone.utc).timestamp()


def _iso(offset_s):
    return dt.datetime.fromtimestamp(NOW + offset_s, dt.timezone.utc).isoformat()


def _st(**kw):
    return {**SN.empty_state(), **kw}


# ---- due / overdue -------------------------------------------------------------------------

def test_due_by_count_and_age():
    assert not SN.is_due(_st(), SCFG, NOW)
    assert not SN.is_due(_st(reuses_since_green=2, last_green_at=_iso(-60)), SCFG, NOW)
    assert SN.is_due(_st(reuses_since_green=3, last_green_at=_iso(-60)), SCFG, NOW)
    assert SN.is_due(_st(reuses_since_green=1, last_green_at=_iso(-86401)), SCFG, NOW)
    assert not SN.is_due(_st(reuses_since_green=0, last_green_at=_iso(-10 * 86400)), SCFG, NOW)
    # an unknown last_green_at counts as older than max_age_s
    assert SN.is_due(_st(reuses_since_green=1), SCFG, NOW)


def test_overdue_by_due_since_and_by_disabled():
    assert not SN.is_overdue(_st(reuses_since_green=3, due_since=_iso(-3600)), SCFG, NOW)
    assert SN.is_overdue(_st(reuses_since_green=3, due_since=_iso(-86401)), SCFG, NOW)
    off = {**SCFG, "enabled": False}
    assert not SN.is_overdue(_st(reuses_since_green=2), off, NOW)
    assert SN.is_overdue(_st(reuses_since_green=3), off, NOW)


def test_due_since_set_when_due_first_holds_and_cleared_on_green(world):
    cfg, root = world["cfg"], world["root"]
    pcfg = {"sentinel": SCFG}
    SN._write(SN.state_path(cfg, PROJECT), _st(last_green_at=_iso(-60)))
    for i in range(3):
        SN.record_merge(cfg, PROJECT, f"c{i}", f"{i:040x}", root=root, project_cfg=pcfg,
                        now=NOW)
        due_since = SN.read(cfg, PROJECT, project_cfg=pcfg, now=NOW)["due_since"]
        assert (due_since is None) == (i < 2), (i, due_since)
    st = SN.read(cfg, PROJECT, project_cfg=pcfg, now=NOW)
    assert st["due_since"] == SN._iso(NOW)
    sha = git.rev_parse(root)
    SN._write(SN.state_path(cfg, PROJECT), {**st, "suspects": [
        {"campaign": "c0", "merge_sha": sha}]})
    SN.settle(cfg, PROJECT, sha, True, root=root, project_cfg=pcfg, now=NOW + 5)
    st = SN.read(cfg, PROJECT, project_cfg=pcfg)
    assert st["due_since"] is None and st["suspects"] == [] and st["reuses_since_green"] == 0
    assert st["last_green_sha"] == sha and st["force_full_close"] is False


def test_check_due_marks_due_since_and_respects_enabled(world):
    cfg = world["cfg"]
    SN._write(SN.state_path(cfg, PROJECT), _st(reuses_since_green=1, last_green_at=_iso(-60)))
    assert not SN.check_due(cfg, PROJECT, project_cfg={"sentinel": SCFG}, now=NOW)
    assert SN.read(cfg, PROJECT)["due_since"] is None
    assert SN.check_due(cfg, PROJECT, project_cfg={"sentinel": SCFG}, now=NOW + 86400)
    assert SN.read(cfg, PROJECT)["due_since"] == SN._iso(NOW + 86400)
    assert not SN.check_due(cfg, PROJECT, project_cfg={"sentinel": {**SCFG, "enabled": False}},
                            now=NOW + 86400)


# ---- runs ----------------------------------------------------------------------------------

@pytest.fixture
def sw(world, monkeypatch):
    """`world` with a close config, `_root` set and escalation notifications off and the SPEC-0420
    red-main machinery off (the legacy escalate-per-sha path, AC9)."""
    # SPEC-0847: the runner's candidates are every registered project too; only `demo` here
    monkeypatch.setattr("nightwright.rules.registered_projects", lambda cfg: [])
    world["cfg"]["agentic"] = {"escalations": {"notify": "none"}, "red_main": {"enabled": False}}
    pcfg = _pcfg(world)
    pcfg["_root"] = str(world["root"])
    pcfg["gates"] = [
        {"name": "loop", "cmd": "false", "when": "loop", "required": True, "timeout_s": 30},
        {"name": "full", "cmd": "test ! -f broken.txt", "when": "close", "required": True,
         "timeout_s": 30, "paths": ["nothing/**"]},
    ]
    return {**world, "pcfg": pcfg}


def _sentinel_events(cfg):
    return [e for e in E.read_since(cfg, 0, types=["sentinel"]) if e["project"] == PROJECT]


def _merge_on_main(sw, name):
    return _commit(sw["root"], name, f"{name}\n", f"merge {name}")


def test_green_run_settles_only_ancestors_merge_during_run_survives(sw):
    cfg, root = sw["cfg"], sw["root"]
    first = _merge_on_main(sw, "a.txt")
    SN.record_merge(cfg, PROJECT, "c-a", first, root=root, project_cfg=sw["pcfg"])
    late = {}

    def merge_during_run(x):
        assert x == first
        late["sha"] = _merge_on_main(sw, "b.txt")       # lands after the reset to X
        SN.record_merge(cfg, PROJECT, "c-b", late["sha"], root=root, project_cfg=sw["pcfg"])

    out = SN.run(cfg, PROJECT, project_cfg=sw["pcfg"], _hooks={"after_reset": merge_during_run})
    assert out["ok"] and out["sha"] == first and not out["interrupted"]
    assert [r["name"] for r in out["results"]] == ["full"], "close gates only, no paths skip"
    assert out["suspects"] == [{"campaign": "c-a", "merge_sha": first}]
    st = SN.read(cfg, PROJECT)
    assert st["suspects"] == [{"campaign": "c-b", "merge_sha": late["sha"]}]
    assert st["reuses_since_green"] == 1
    assert st["last_green_sha"] == first and st["force_full_close"] is False
    assert st["due_since"] is None, "one survivor after a fresh green is not due yet"
    (ev,) = _sentinel_events(cfg)
    assert ev["data"] == {"project": PROJECT, "ok": True, "sha": first,
                          "suspects": [{"campaign": "c-a", "merge_sha": first}]}
    wt = SN.worktree_path(cfg, PROJECT)
    assert git.rev_parse(wt) == first and git.current_branch(wt) is None


def test_red_run_flags_escalates_names_only_ancestors(sw):
    cfg, root = sw["cfg"], sw["root"]
    first = _merge_on_main(sw, "broken.txt")
    SN.record_merge(cfg, PROJECT, "c-a", first, root=root, project_cfg=sw["pcfg"])
    late = {}

    def merge_during_run(x):
        late["sha"] = _merge_on_main(sw, "b.txt")
        SN.record_merge(cfg, PROJECT, "c-b", late["sha"], root=root, project_cfg=sw["pcfg"])

    out = SN.run(cfg, PROJECT, project_cfg=sw["pcfg"], _hooks={"after_reset": merge_during_run})
    assert not out["ok"] and out["failing"] == ["full"]
    assert out["suspects"] == [{"campaign": "c-a", "merge_sha": first}]
    st = SN.read(cfg, PROJECT)
    assert st["force_full_close"] is True
    assert [s["campaign"] for s in st["suspects"]] == ["c-a", "c-b"], "unchanged on red"
    (ev,) = _sentinel_events(cfg)
    assert ev["data"]["ok"] is False and ev["data"]["failing"] == ["full"]
    assert ev["data"]["suspects"] == [{"campaign": "c-a", "merge_sha": first}]
    (esc,) = ESC.list_all(cfg, "open")
    assert "c-a" in esc["question"] and "c-b" not in esc["question"]
    assert esc["project"] == PROJECT and esc["campaign"] is None
    assert any(first in f for f in esc["facts"])
    assert "force_full_close" in SN.reuse_blocker(cfg, PROJECT)


def test_red_sentinel_makes_the_next_close_decline_with_r1(rw):
    rw["cfg"]["agentic"] = {"escalations": {"notify": "none"}, "red_main": {"enabled": False}}
    SN.settle(rw["cfg"], PROJECT, git.rev_parse(rw["root"]), False, ["t::x"],
              root=str(rw["root"]))
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R1" and "force_full_close" in detail and rw["marker"].exists()


def test_deleted_after_red_restores_force_full_close(rw):
    rw["cfg"]["agentic"] = {"escalations": {"notify": "none"}, "red_main": {"enabled": False}}
    SN.settle(rw["cfg"], PROJECT, git.rev_parse(rw["root"]), False, ["t::x"],
              root=str(rw["root"]))
    SN.state_path(rw["cfg"], PROJECT).unlink()
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert _declined(out)[0] == "R1"
    assert json.loads(SN.state_path(rw["cfg"], PROJECT).read_text())["force_full_close"] is True


def test_deleted_without_sentinel_history_rebuilt_from_events(world):
    cfg = world["cfg"]
    cid = world["state"]["id"]
    store.write_state(cfg, cid, dict(world["state"], state="MERGED"))
    store.append_event(cfg, cid, "close", {"mode": "merge", "merged_sha": "d" * 40,
                                           "reused": ["pytest"]})
    store.append_event(cfg, cid, "close", {"mode": "merge", "merged_sha": "e" * 40})
    st = SN.read(cfg, PROJECT, root=world["root"])
    assert st["suspects"] == [{"campaign": cid, "merge_sha": "d" * 40}]
    assert st["reuses_since_green"] == 1 and st["last_green_at"] is None
    assert st["force_full_close"] is True, "reused merges but no sentinel ever ran"
    assert SN.is_due(st, SCFG) and st["due_since"] is not None
    assert SN.state_path(cfg, PROJECT).is_file()


def test_rebuild_after_green_drops_contained_merges(sw):
    cfg, root = sw["cfg"], str(sw["root"])
    first = _merge_on_main(sw, "a.txt")
    cid = sw["state"]["id"]
    store.write_state(cfg, cid, dict(sw["state"], state="MERGED"))
    store.append_event(cfg, cid, "close", {"mode": "merge", "merged_sha": first,
                                           "reused": ["pytest"]})
    SN.settle(cfg, PROJECT, first, True, root=root)
    SN.state_path(cfg, PROJECT).unlink()
    st = SN.read(cfg, PROJECT, root=root)
    assert st["suspects"] == [] and st["force_full_close"] is False
    assert st["last_green_sha"] == first


def test_corrupt_file_declines_until_a_sentinel_rewrites_it(sw):
    cfg = sw["cfg"]
    path = SN.state_path(cfg, PROJECT)
    path.parent.mkdir(parents=True)
    path.write_text("{nope")
    assert SN.reuse_blocker(cfg, PROJECT) == SN.UNREADABLE
    assert SN.record_merge(cfg, PROJECT, "c", "f" * 40) is None
    assert path.read_text() == "{nope", "left in place"
    out = SN.run(cfg, PROJECT, project_cfg=sw["pcfg"])
    assert out["ok"]
    assert SN.reuse_blocker(cfg, PROJECT) is None
    assert json.loads(path.read_text())["last_green_sha"] == out["sha"]


def test_interrupted_run_settles_nothing(sw):
    cfg = sw["cfg"]
    stop = threading.Event()
    stop.set()
    out = SN.run(cfg, PROJECT, project_cfg=sw["pcfg"], stop=stop)
    assert out["interrupted"] and _sentinel_events(cfg) == []


# ---- scheduling ----------------------------------------------------------------------------

def _due(cfg):
    SN._write(SN.state_path(cfg, PROJECT), _st(reuses_since_green=3))


@pytest.fixture
def sched(sw, monkeypatch):
    started = []
    monkeypatch.setattr(P, "project_config", lambda cfg, p: sw["pcfg"])
    monkeypatch.setattr(SN, "run", lambda cfg, p, **kw: started.append(p) or {"ok": True})
    ctx = SimpleNamespace(cfg=sw["cfg"], stop=threading.Event())
    return sw, ctx, started


def test_scheduled_when_due_and_no_slot_waiter(sched):
    sw, ctx, started = sched
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, []) is None          # nothing recorded: not due
    _due(sw["cfg"])
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    pool.sentinel[1].result()
    assert started == [PROJECT]
    assert Q._sentinel_step(ctx, pool, []) == PROJECT        # harvested, still due: again
    pool.shutdown()


def test_not_scheduled_while_a_campaign_waits_for_a_slot(sched):
    sw, ctx, started = sched
    _due(sw["cfg"])
    marker = gate_slots.slots_dir(sw["cfg"]) / "waiting-X.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"campaign": "X", "pid": os.getpid(), "since": "now"}))
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, []) is None
    marker.unlink()
    assert Q._sentinel_step(ctx, pool, [{"id": "G1", "state": "GATING"}]) is None
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    pool.sentinel[1].result()
    pool.shutdown()


def test_not_scheduled_when_disabled(sched):
    sw, ctx, started = sched
    sw["pcfg"]["sentinel"] = {**SCFG, "enabled": False}
    _due(sw["cfg"])
    assert Q._sentinel_step(ctx, Q.StepPool(), []) is None


# ---- CLI -----------------------------------------------------------------------------------

def _cli(cfg, monkeypatch, args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    return CliRunner().invoke(cli, args)


def test_cli_run_and_clear(sw, monkeypatch):
    cfg = sw["cfg"]
    monkeypatch.setattr(P, "project_config", lambda c, p: sw["pcfg"])
    _merge_on_main(sw, "broken.txt")
    r = _cli(cfg, monkeypatch, ["queue", "sentinel", "run", "--project", PROJECT, "--json"])
    assert r.exit_code == 1, r.output
    out = json.loads(r.output)
    assert out["schema"] == "nw.queue.sentinel.v1" and out["ok"] is False
    assert out["state"]["force_full_close"] is True
    r = _cli(cfg, monkeypatch, ["queue", "sentinel", "clear", "--project", PROJECT])
    assert r.exit_code == 0 and "cleared" in r.output
    assert SN.read(cfg, PROJECT)["force_full_close"] is False
    git.git(sw["root"], "rm", "-q", "broken.txt")
    git.git(sw["root"], "commit", "-q", "-m", "fix")
    r = _cli(cfg, monkeypatch, ["queue", "sentinel", "run", "--project", PROJECT])
    assert r.exit_code == 0 and "green" in r.output, r.output


def test_drain_sees_a_running_sentinel():
    pool = Q.StepPool()
    assert not Q._sentinel_busy(pool)
    gate = threading.Event()
    pool.sentinel = (PROJECT, pool.submit(gate.wait))
    assert Q._sentinel_busy(pool)
    gate.set()
    pool.sentinel[1].result()
    assert not Q._sentinel_busy(pool)
    pool.shutdown()


# ---- retry backoff, run lock, setup marker (review loop 2) ---------------------------------

def _wait_done(pool):
    pool.sentinel[1].result()


@pytest.fixture
def real_sched(sw, monkeypatch):
    """The runner's sentinel step with the real `SN.run`."""
    monkeypatch.setattr(P, "project_config", lambda cfg, p: sw["pcfg"])
    ctx = SimpleNamespace(cfg=sw["cfg"], stop=threading.Event())
    pool = Q.StepPool()
    yield sw, ctx, pool
    pool.shutdown()


def test_red_sentinel_not_resubmitted_at_the_same_sha_and_escalates_once(real_sched,
                                                                         monkeypatch):
    sw, ctx, pool = real_sched
    cfg = sw["cfg"]
    red = _merge_on_main(sw, "broken.txt")
    _due(cfg)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    _wait_done(pool)
    assert Q._sentinel_step(ctx, pool, []) is None, "red at an unmoved base: no rerun"
    assert Q._sentinel_step(ctx, pool, []) is None
    assert len(_sentinel_events(cfg)) == 1 and len(ESC.list_all(cfg, "open")) == 1
    assert "red at" in SN.backoff(cfg, PROJECT, red)
    # past the retry interval the same sha runs again, red again, but escalates no more
    monkeypatch.setattr(SN, "RETRY_S", 0)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    _wait_done(pool)
    assert len(_sentinel_events(cfg)) == 2 and len(ESC.list_all(cfg, "open")) == 1
    # a cleared red is not undone at the same sha, whatever the age
    SN.clear(cfg, PROJECT)
    assert Q._sentinel_step(ctx, pool, []) is None
    assert SN.read(cfg, PROJECT)["force_full_close"] is False
    assert len(_sentinel_events(cfg)) == 2
    # the base moves (a fix): due again, it runs and goes green
    git.git(sw["root"], "rm", "-q", "broken.txt")
    git.git(sw["root"], "commit", "-q", "-m", "fix")
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    _wait_done(pool)
    assert _sentinel_events(cfg)[-1]["data"]["ok"] is True
    assert Q._sentinel_step(ctx, pool, []) is None
    assert len(ESC.list_all(cfg, "open")) == 1


def test_green_at_the_same_sha_is_not_rerun_and_settles_only_ancestors(real_sched):
    """Green removes only suspects that are X or its ancestors (section 5). A suspect git does
    not know stays silently (git cannot say); one git knows but that is not on the base
    (a rewritten base) stays too and is named on the event as `orphans`."""
    sw, ctx, pool = real_sched
    cfg, root = sw["cfg"], sw["root"]
    first = _merge_on_main(sw, "a.txt")
    SN.record_merge(cfg, PROJECT, "c-a", first, root=root, project_cfg=sw["pcfg"])
    unknown = f"{10:040x}"
    side = git.git(root, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "off main").stdout.strip()
    SN.record_merge(cfg, PROJECT, "c-unknown", unknown, root=root, project_cfg=sw["pcfg"])
    SN.record_merge(cfg, PROJECT, "c-side", side, root=root, project_cfg=sw["pcfg"])
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    _wait_done(pool)
    st = SN.read(cfg, PROJECT)
    assert st["suspects"] == [{"campaign": "c-unknown", "merge_sha": unknown},
                              {"campaign": "c-side", "merge_sha": side}]
    assert st["reuses_since_green"] == 2 and st["force_full_close"] is False
    ev = _sentinel_events(cfg)[-1]["data"]
    assert ev["suspects"] == [{"campaign": "c-a", "merge_sha": first}]
    assert ev["orphans"] == [{"campaign": "c-side", "merge_sha": side}]
    assert "dropped" not in ev
    # even if something keeps it due, a green base sha is not rerun until the base moves
    _due(cfg)
    assert Q._sentinel_step(ctx, pool, []) is None
    assert "already green" in SN.backoff(cfg, PROJECT, first)
    assert SN.backoff(cfg, PROJECT, "0" * 40) is None


def _git_failing(monkeypatch, *verbs):
    real = git.git

    def flaky(repo, *args, **kw):
        if args and args[0] in verbs:
            raise git.GitError(["git", *args], -1, "timed out after 60s")
        return real(repo, *args, **kw)
    monkeypatch.setattr(git, "git", flaky)


def test_a_git_failure_keeps_the_suspect_and_settle_still_finishes(sw, monkeypatch):
    cfg, root = sw["cfg"], sw["root"]
    first = _merge_on_main(sw, "a.txt")
    later = _merge_on_main(sw, "b.txt")
    SN.record_merge(cfg, PROJECT, "c-a", first, root=root, project_cfg=sw["pcfg"])
    SN.record_merge(cfg, PROJECT, "c-b", later, root=root, project_cfg=sw["pcfg"])
    _git_failing(monkeypatch, "merge-base", "rev-parse", "cat-file")
    settled = SN.settle(cfg, PROJECT, later, True, root=root, project_cfg=sw["pcfg"],
                        base="main")
    assert settled == [{"campaign": "c-b", "merge_sha": later}], "the tested sha itself"
    st = SN.read(cfg, PROJECT)
    assert st["suspects"] == [{"campaign": "c-a", "merge_sha": first}], "kept, not dropped"
    assert st["reuses_since_green"] == 1 and st["last_green_sha"] == later
    (ev,) = _sentinel_events(cfg)
    assert ev["data"]["ok"] is True and "orphans" not in ev["data"]
    assert SN._orphans(root, "main", st["suspects"]) == []


def test_an_unresolvable_base_never_leaves_the_tick(real_sched, monkeypatch):
    """A due project whose `merge.base` no longer resolves (renamed branch, re-cloned repo):
    the runner's tick journals `sentinel_failed` once and goes on; no run is started."""
    sw, ctx, pool = real_sched
    cfg = sw["cfg"]
    sw["pcfg"]["merge"] = {**sw["pcfg"]["merge"], "base": "renamed-away"}
    _due(cfg)
    runs = []
    monkeypatch.setattr(SN, "run", lambda *a, **k: runs.append(a) or {})
    for _ in range(3):
        assert Q._sentinel_step(ctx, pool, []) is None
    assert runs == [] and pool.sentinel is None
    failed = [r for r in Q.read_journal(cfg) if r.get("kind") == "sentinel_failed"]
    assert len(failed) == 1 and failed[0]["project"] == PROJECT
    assert "renamed-away" in failed[0]["error"]
    # the same through a whole tick of the run loop (the step runs only with a pool)
    Q.tick(cfg, pool=pool, stop=ctx.stop)
    assert runs == []


def test_any_sentinel_error_is_journaled_not_raised_by_the_tick(real_sched, monkeypatch):
    sw, ctx, pool = real_sched

    def boom(cfg):
        raise RuntimeError("state dir exploded")
    monkeypatch.setattr(SN, "projects", boom)
    Q.tick(sw["cfg"], pool=pool, stop=ctx.stop)
    failed = [r for r in Q.read_journal(sw["cfg"]) if r.get("kind") == "sentinel_failed"]
    assert failed and "state dir exploded" in failed[-1]["error"]


def test_sigint_to_the_cli_run_kills_a_local_gate(sw, monkeypatch, tmp_path):
    """SPEC-0634: the CLI passes its stop as `cut` too."""
    started = tmp_path / "started"
    sw["pcfg"]["gates"] = [{"name": "full", "cmd": f"touch {started}; sleep 600",
                            "when": "close", "required": True, "timeout_s": 900}]
    monkeypatch.setattr(P, "project_config", lambda *a, **k: sw["pcfg"])
    t = threading.Thread(target=lambda: waits.until(started.exists)
                         and os.kill(os.getpid(), signal.SIGINT), daemon=True)
    t.start()
    r = _cli(sw["cfg"], monkeypatch, ["queue", "sentinel", "run", "--project", PROJECT])
    waits.join(t)
    assert "interrupted" in r.output, r.output


@pytest.mark.parametrize("stopped", [True, False])
def test_an_error_in_a_stopped_run_is_not_recorded_as_failed(sw, monkeypatch, stopped):
    """SPEC-0634: a terminal's SIGINT fails the run's git children too."""
    noted, stop = [], threading.Event()
    if stopped:
        stop.set()

    def died(*a, **k):
        raise OSError("git died of SIGINT")
    monkeypatch.setattr(SN, "_run_locked", died)
    monkeypatch.setattr(SN, "_note_run", lambda *a, **k: noted.append(k))
    with pytest.raises(OSError):
        SN.run(sw["cfg"], PROJECT, project_cfg=sw["pcfg"], stop=stop)
    assert bool(noted) is not stopped


def test_cli_run_and_clear_report_git_errors_cleanly(sw, monkeypatch):
    cfg = sw["cfg"]
    sw["pcfg"]["merge"] = {**sw["pcfg"]["merge"], "base": "renamed-away"}
    monkeypatch.setattr(P, "project_config", lambda c, p: sw["pcfg"])
    r = _cli(cfg, monkeypatch, ["queue", "sentinel", "run", "--project", PROJECT])
    assert r.exit_code == 1 and "Error:" in r.output, r.output
    assert r.exception is None or isinstance(r.exception, SystemExit), r.exception
    _git_failing(monkeypatch, "merge-base", "rev-parse", "cat-file")
    r = _cli(cfg, monkeypatch, ["queue", "sentinel", "clear", "--project", PROJECT])
    assert r.exception is None or isinstance(r.exception, SystemExit), r.exception


def test_exception_backs_off_and_a_failed_setup_is_rerun(real_sched, tmp_path):
    sw, ctx, pool = real_sched
    cfg = sw["cfg"]
    flag, ran = tmp_path / "setup-may-pass", tmp_path / "setup-ran"
    sw["pcfg"]["worktrees"] = {"setup": [f"test -f {flag}", f"touch {ran}"]}
    _due(cfg)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    with pytest.raises(git.GitError):
        _wait_done(pool)
    assert Q._sentinel_step(ctx, pool, []) is None, "harvested; a failure backs off"
    last = SN.last_run(cfg, PROJECT)
    assert last["ok"] is None and "exited 1" in last["error"]
    assert "failed at" in SN.backoff(cfg, PROJECT, last["sha"])
    assert not ran.exists()
    flag.touch()
    out = SN.run(cfg, PROJECT, project_cfg=sw["pcfg"])     # the worktree exists: setup reruns
    assert out["ok"] and ran.exists()
    ran.unlink()
    assert SN.run(cfg, PROJECT, project_cfg=sw["pcfg"])["ok"]
    assert not ran.exists(), "a finished setup is not repeated"


def test_concurrent_cli_run_is_refused_while_the_runner_run_holds_the_lock(real_sched,
                                                                           monkeypatch):
    sw, ctx, pool = real_sched
    cfg = sw["cfg"]
    at_gate, release = threading.Event(), threading.Event()

    def hold(_sha):
        at_gate.set()
        assert release.wait(waits.WAIT_S)

    _due(cfg)
    t = threading.Thread(target=lambda: SN.run(cfg, PROJECT, project_cfg=sw["pcfg"],
                                               _hooks={"after_reset": hold}))
    t.start()
    try:
        assert at_gate.wait(waits.WAIT_S)
        assert SN.running(cfg, PROJECT)
        (SN.worktree_path(cfg, PROJECT) / "suite-output.tmp").write_text("x")
        r = _cli(cfg, monkeypatch, ["queue", "sentinel", "run", "--project", PROJECT])
        assert r.exit_code == 1 and "already in progress" in r.output, r.output
        assert (SN.worktree_path(cfg, PROJECT) / "suite-output.tmp").exists(), "not cleaned"
        assert Q._sentinel_step(ctx, pool, []) is None, "the runner skips a locked project"
        assert pool.sentinel is None
    finally:
        release.set()
        waits.join(t)
    assert not SN.running(cfg, PROJECT)
    assert len(_sentinel_events(cfg)) == 1


def test_drain_waiting_on_lists_a_running_sentinel(sw):
    pool = Q.StepPool()
    assert Q._waiting_on(sw["cfg"], pool) == []
    gate = threading.Event()
    pool.sentinel = (PROJECT, pool.submit(gate.wait))
    (w,) = Q._waiting_on(sw["cfg"], pool)
    assert w["kind"] == "sentinel" and w["campaign"] == f"sentinel-{PROJECT}"
    assert w["timeout_s"]
    gate.set()
    pool.sentinel[1].result()
    pool.shutdown()


# ---- SPEC-0379: the clock trigger and worker placement ------------------------------------------

def _icfg(hours=..., **extra):
    sec = {} if hours is ... else {"interval_hours": hours}
    return {"agentic": {"sentinel": sec, **extra}}


@pytest.mark.parametrize("raw,hours", [(..., 24.0), (True, 24.0), (6, 6.0), (1.5, 1.5), ("12", 12.0),
                                       (0, 0.0), (False, 0.0), (None, 0.0), (-3, 0.0)])
def test_interval_hours_default_and_disable_values(raw, hours):
    assert SN.interval_hours(_icfg(raw)) == hours
    assert SN.DEFAULT_INTERVAL_HOURS == 24.0


def test_interval_hours_rejects_a_non_number():
    with pytest.raises(ValueError, match="interval_hours"):
        SN.interval_hours(_icfg("often"))
    assert SN.interval_hours({}) == 24.0                      # no agentic section at all


def _time_due(world, hours=..., *, base="b" * 40, now=NOW, pcfg=None, **st):
    cfg = {**world["cfg"], **_icfg(hours)}
    SN._write(SN.state_path(cfg, PROJECT), _st(**st))
    return SN.time_due(cfg, PROJECT, base, project_cfg=pcfg or {"sentinel": SCFG}, now=now)


def test_time_due_when_the_base_moved_and_the_last_green_is_older_than_the_interval(world):
    old = dict(last_green_sha="a" * 40, last_green_at=_iso(-25 * 3600))
    assert _time_due(world, **old)                                        # 25h > 24h default
    assert not _time_due(world, last_green_sha="a" * 40, last_green_at=_iso(-23 * 3600))  # not yet
    assert _time_due(world, last_green_sha="a" * 40)                      # never timestamped
    assert _time_due(world)                                               # never green at all


def test_time_due_not_when_the_base_is_the_last_green_sha(world):
    assert not _time_due(world, last_green_sha="b" * 40, last_green_at=_iso(-30 * 86400))


@pytest.mark.parametrize("off", [0, False, None, -1])
def test_time_due_disabled_by_the_interval(world, off):
    assert not _time_due(world, off, last_green_sha="a" * 40, last_green_at=_iso(-30 * 86400))


def test_time_due_disabled_with_the_project_sentinel(world):
    assert not _time_due(world, pcfg={"sentinel": {**SCFG, "enabled": False}},
                         last_green_sha="a" * 40, last_green_at=_iso(-30 * 86400))


def test_time_due_follows_an_interval_change(world):
    st = dict(last_green_sha="a" * 40, last_green_at=_iso(-7 * 3600))
    assert _time_due(world, 6, **st)
    assert not _time_due(world, 12, **st)
    assert _time_due(world, 0.5, **st)


def test_time_due_on_an_unreadable_state(world):
    cfg = world["cfg"]
    path = SN.state_path(cfg, PROJECT)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{nope")
    assert SN.time_due(cfg, PROJECT, "b" * 40, project_cfg={"sentinel": SCFG}, now=NOW)


def _stale_green(sw, sha="a" * 40):
    SN._write(SN.state_path(sw["cfg"], PROJECT),
              _st(last_green_sha=sha, last_green_at=_iso(-30 * 86400)))


def test_clock_trigger_schedules_a_run_on_a_moved_base(sched):
    sw, ctx, started = sched
    _stale_green(sw)                                     # not due by count, due on the clock
    assert not SN.check_due(sw["cfg"], PROJECT, project_cfg=sw["pcfg"])
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    pool.sentinel[1].result()
    assert started == [PROJECT]
    pool.shutdown()


def test_clock_trigger_off_unmoved_base_or_no_close_gates(sched):
    sw, ctx, started = sched
    _stale_green(sw, git.rev_parse(sw["root"]))          # green at the current base
    assert Q._sentinel_step(ctx, Q.StepPool(), []) is None
    _stale_green(sw)
    sw["cfg"]["agentic"]["sentinel"] = {"interval_hours": 0}
    assert Q._sentinel_step(ctx, Q.StepPool(), []) is None
    sw["cfg"]["agentic"]["sentinel"] = {"interval_hours": 6}
    sw["pcfg"]["gates"] = [g for g in sw["pcfg"]["gates"] if g.get("when") != "close"]
    assert Q._sentinel_step(ctx, Q.StepPool(), []) is None
    assert started == []


def test_placement_prefers_worker_pools_and_never_local_while_one_is_placeable(sw, monkeypatch):
    from nightwright.agentic import remote_gates as RG
    from nightwright.agentic import workers as WK
    wt = SN.worktree_path(sw["cfg"], PROJECT)
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, *a, **k: [("box", 6)])
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    pools, repool, state = SN._placement(sw["cfg"], PROJECT, sw["pcfg"], wt, 1)
    assert pools == [("box", 6)] and repool() == [("box", 6)]
    assert state["id"] == f"sentinel-{PROJECT}" and state["spec_id"] is None
    assert state["id"].startswith("sentinel-")           # affected_tests.py: full suite
    assert state["repo"] == {"worktree": str(wt), "base": SN._base(sw["pcfg"])}
    monkeypatch.setattr(RG, "ineligible", lambda *a: {"reason": "untracked"})
    assert SN._placement(sw["cfg"], PROJECT, sw["pcfg"], wt, 1)[:2] == (None, None)
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, *a, **k: [(WK.LOCAL, 2)])
    assert SN._placement(sw["cfg"], PROJECT, sw["pcfg"], wt, 1)[:2] == (None, None)


def _fake_slot(pool):
    import contextlib

    @contextlib.contextmanager
    def acquire(cfg, owner, **kw):
        acquire.kw = kw
        yield SimpleNamespace(pool=pool, interrupted=False)
    return acquire


def test_run_on_a_worker_slot_runs_the_close_gates_there(sw, monkeypatch):
    from nightwright.agentic import gates as G
    from nightwright.agentic import remote_gates as RG
    from nightwright.agentic import workers as WK
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, *a, **k: [("box", 6)])
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    acq = _fake_slot("box")
    monkeypatch.setattr(gate_slots, "acquire", acq)
    calls = []

    def detached(worker, pcfg, state, cfg, seq, gates_dir, stop=None, durable=None):
        calls.append((worker, [g["name"] for g in pcfg["gates"]], state["id"]))
        res = G.GateResult(name="full", required=True, ok=True, exit_code=0, timed_out=False,
                           duration_s=1.0, log="001-full.log", tail="")
        return G.GateRun(seq=seq, ok=True, results=(res,), started_at="", duration_s=1.0,
                         worker=worker)
    monkeypatch.setattr(RG, "run_detached", detached)
    out = SN.run(sw["cfg"], PROJECT, project_cfg=sw["pcfg"])
    assert out["ok"] and calls == [("box", ["full"], f"sentinel-{PROJECT}")]
    assert acq.kw["pools"] == [("box", 6)] and acq.kw["repool"] is not None
    assert SN.read(sw["cfg"], PROJECT)["last_green_sha"] == out["sha"]


def test_remote_transport_failure_is_a_failed_run_not_a_local_fallback(sw, monkeypatch):
    from nightwright.agentic import remote_gates as RG
    from nightwright.agentic import workers as WK
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, *a, **k: [("box", 6)])
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _fake_slot("box"))

    def boom(*a, **k):
        raise RG.RemoteFailure("transport", "ssh died")
    monkeypatch.setattr(RG, "run_detached", boom)
    ran_local = []
    monkeypatch.setattr(SN.G, "run_gate_with_retries", lambda *a, **k: ran_local.append(a))
    with pytest.raises(RuntimeError, match="remote sentinel on box failed"):
        SN.run(sw["cfg"], PROJECT, project_cfg=sw["pcfg"])
    assert ran_local == []


# ---- SPEC-0420: a red settle opens a red episode and never escalates ------------------------

def test_red_settle_opens_an_episode_and_never_escalates(world, monkeypatch):
    from nightwright.agentic import redmain as RM
    cfg, root = world["cfg"], world["root"]
    cfg["agentic"] = {"escalations": {"notify": "none"}}         # red_main on (the default)

    def boom(*a, **k):
        raise AssertionError("plan_escalate must not be called on a red sentinel")
    monkeypatch.setattr(ESC, "plan_escalate", boom)
    sha = git.rev_parse(root)
    for _ in range(2):                                   # same sha twice: still no escalation
        SN.settle(cfg, PROJECT, sha, False, ["t.py::test_x"], root=str(root))
    rec = RM.read(cfg, PROJECT)
    assert rec["open"] and rec["episode"] == 1 and rec["runs"] == 2
    assert ESC.list_all(cfg) == []
    assert len(E.read_since(cfg, 0, types=["red_main"])) == 1
    SN.settle(cfg, PROJECT, sha, True, root=str(root))
    assert not RM.is_red(cfg, PROJECT)


# ---- SPEC-0633: red-waited class, one follow-up, the cut ------------------------------------

def _red_main_on(sw):
    sw["cfg"]["agentic"]["red_main"] = {"enabled": True}


@pytest.mark.parametrize("episode,enabled,expected", [
    (None, True, "bulk"), ("sentinel", True, "campaign"), ("cadence:tui", True, "bulk"),
    ("sentinel", False, "bulk")])
def test_remote_header_class_follows_the_open_episode(sw, monkeypatch, episode, enabled,
                                                      expected):
    from nightwright.agentic import gates as G
    from nightwright.agentic import redmain as RM
    from nightwright.agentic import remote_gates as RG
    from nightwright.agentic import workers as WK
    cfg = sw["cfg"]
    _red_main_on(sw)
    if episode:
        RM.on_red(cfg, PROJECT, git.rev_parse(sw["root"]), ["t::a"], root=str(sw["root"]),
                  source=episode)
    cfg["agentic"]["red_main"] = {"enabled": enabled}
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, *a, **k: [("box", 6)])
    monkeypatch.setattr(RG, "ineligible", lambda *a: None)
    monkeypatch.setattr(RG, "header_refusal", lambda *a: None)
    monkeypatch.setattr(gate_slots, "acquire", _fake_slot("box"))
    classes = []

    def detached(worker, pcfg, state, cfg, seq, gates_dir, stop=None, durable=None):
        head = RG._header(pcfg, state, cfg, seq, "j", "repo-000000000000", "0" * 40, "0" * 40,
                          [], 0)
        classes.append(head["payload"]["job_class"])
        return G.GateRun(seq=seq, ok=True, results=(), started_at="", duration_s=1.0,
                         worker=worker)
    monkeypatch.setattr(RG, "run_detached", detached)
    SN.run(cfg, PROJECT, project_cfg=sw["pcfg"])
    assert classes == [expected]


def _wait_gate(tmp_path, name, **kw):
    """A close gate that marks `<name>.started`, then waits for `<name>.go`."""
    started, go = tmp_path / f"{name}.started", tmp_path / f"{name}.go"
    cmd = f"echo x >> {started}; while test ! -f {go}; do sleep 0.05; done; {kw.pop('then', 'true')}"
    return {"name": name, "cmd": cmd, "when": "close", "required": True, "timeout_s": 60,
            **kw}, started, go


def test_merges_during_a_run_give_one_follow_up(real_sched, tmp_path):
    sw, ctx, pool = real_sched
    cfg, root = sw["cfg"], sw["root"]
    gate, started, go = _wait_gate(tmp_path, "full")
    sw["pcfg"]["gates"] = [gate]
    _due(cfg)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    assert waits.until(started.exists)
    first = pool.sentinel[1]
    for i in range(3):
        SN.record_merge(cfg, PROJECT, f"c{i}", _merge_on_main(sw, f"m{i}.txt"), root=root,
                        project_cfg=sw["pcfg"])
        assert Q._sentinel_step(ctx, pool, []) is None and pool.sentinel[1] is first
    assert not first.done()                                  # not stopped by the merges
    go.touch()
    assert first.result()["interrupted"] is False
    assert Q._sentinel_step(ctx, pool, []) == PROJECT        # one follow-up
    assert pool.sentinel[1].result()["ok"]
    assert Q._sentinel_step(ctx, pool, []) is None and pool.sentinel is None
    assert len(started.read_text().splitlines()) == 2


def test_fix_merged_during_a_red_run_gets_one_follow_up(real_sched, tmp_path):
    from nightwright.agentic import redmain as RM
    sw, ctx, pool = real_sched
    cfg, root = sw["cfg"], sw["root"]
    _red_main_on(sw)
    _merge_on_main(sw, "broken.txt")
    gate, started, go = _wait_gate(tmp_path, "full", then="test ! -f broken.txt")
    sw["pcfg"]["gates"] = [gate]
    RM.on_red(cfg, PROJECT, git.rev_parse(root), ["t::a"], root=str(root))
    _due(cfg)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    assert waits.until(started.exists)
    git.git(root, "rm", "-q", "broken.txt")
    git.git(root, "commit", "-q", "-m", "fix")
    rec = RM.read(cfg, PROJECT)
    rec["fixes"] = [{"campaign": "F1", "kind": "fixforward", "outcome": "merged",
                     "merged_sha": git.rev_parse(root)}]
    RM._save(cfg, PROJECT, rec)
    RM.set_due(cfg, PROJECT, "fix merged (F1)")
    go.touch()
    assert pool.sentinel[1].result()["ok"] is False
    assert RM.due_reason(cfg, PROJECT) == "fix merged (F1)"
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    assert pool.sentinel[1].result()["ok"] is True
    assert not RM.read(cfg, PROJECT)["open"]


def test_cut_kills_a_running_local_gate_only(real_sched, tmp_path):
    from nightwright.agentic import gates as G
    sw, ctx, pool = real_sched
    cfg = sw["cfg"]
    slow, started, _go = _wait_gate(tmp_path, "slow", retries=2)
    second, second_started, _ = _wait_gate(tmp_path, "second")
    other, other_started, other_go = _wait_gate(tmp_path, "other")
    sw["pcfg"]["gates"] = [slow, second]
    survivor = pool.submit(G.run_gate, other, tmp_path, {}, tmp_path / "o" / "001-other.log", {})
    try:
        _due(cfg)
        before = SN.read(cfg, PROJECT)
        assert Q._sentinel_step(ctx, pool, []) == PROJECT
        assert waits.until(started.exists) and waits.until(other_started.exists)
        pool.sentinel_cut.set()
        out = pool.sentinel[1].result(timeout=20)
        assert out["interrupted"] is True and [r["name"] for r in out["results"]] == ["slow"]
        assert len(started.read_text().splitlines()) == 1 and not second_started.exists()
        assert not survivor.done()
        assert [g["name"] for g in G.live_deadlines()] == ["other"]
        after = SN.read(cfg, PROJECT)
        assert after["reuses_since_green"] == before["reuses_since_green"]
        assert after["last_green_sha"] == before["last_green_sha"]
        assert SN.last_run(cfg, PROJECT) is None
    finally:
        other_go.touch()
    assert survivor.result(timeout=30).ok


def test_cut_during_worktree_setup_starts_no_gate(real_sched, tmp_path):
    sw, ctx, pool = real_sched
    cfg = sw["cfg"]
    setup, started, go = _wait_gate(tmp_path, "setup")
    gate, gate_started, _ = _wait_gate(tmp_path, "full")
    sw["pcfg"]["worktrees"] = {"setup": [setup["cmd"]]}
    sw["pcfg"]["gates"] = [gate]
    _due(cfg)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    assert waits.until(started.exists)
    pool.sentinel_cut.set()
    go.touch()
    assert pool.sentinel[1].result(timeout=30)["interrupted"] is True
    assert not gate_started.exists()


# ---- SPEC-0680: a run a red episode waits on is not starved --------------------------------

def _open_episode(sw, project=PROJECT, source="sentinel"):
    from nightwright.agentic import redmain as RM
    _red_main_on(sw)
    RM.on_red(sw["cfg"], project, git.rev_parse(sw["root"]), ["t::a"], root=str(sw["root"]),
              source=source)


def _waiter(cfg):
    marker = gate_slots.slots_dir(cfg) / "waiting-X.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"campaign": "X", "pid": os.getpid(), "since": "now"}))


def _jrows(cfg, kind):
    return [r for r in Q.read_journal(cfg) if r.get("kind") == kind]


GATING = [{"id": "G1", "state": "GATING"}]


@pytest.mark.parametrize("busy,waiter", [([], True), (GATING, False)])
def test_awaited_sentinel_starts_past_waiting_campaigns(sched, busy, waiter):
    sw, ctx, started = sched
    _due(sw["cfg"])
    if waiter:
        _waiter(sw["cfg"])
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, busy) is None            # no open episode
    _open_episode(sw)
    assert Q._sentinel_step(ctx, pool, busy) == PROJECT
    pool.sentinel[1].result()
    assert started == [PROJECT]
    (ev,) = _jrows(sw["cfg"], "sentinel_started")
    assert ev["awaited"] is True
    pool.shutdown()


def test_awaited_sentinel_starts_before_a_due_routine_run(sched, monkeypatch):
    sw, ctx, started = sched
    _due(sw["cfg"])
    monkeypatch.setattr(SN, "projects", lambda cfg: ["aaa", PROJECT])     # "aaa": due on the clock
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, []) == "aaa"
    pool.sentinel[1].result()
    _open_episode(sw)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    pool.sentinel[1].result()
    first, second = _jrows(sw["cfg"], "sentinel_started")
    assert "awaited" not in first and second["awaited"] is True
    pool.shutdown()


def test_a_routine_flight_is_cut_for_an_awaited_sentinel(sched, monkeypatch):
    sw, ctx, started = sched
    cfg = sw["cfg"]
    _due(cfg)

    def run(cfg, project, *, stop=None, **kw):
        started.append(project)
        cut = project == "aaa" and waits.until(stop.is_set)
        return {"ok": not cut, "interrupted": cut}
    monkeypatch.setattr(SN, "run", run)
    monkeypatch.setattr(SN, "projects", lambda cfg: ["aaa", PROJECT])
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, []) == "aaa"
    _waiter(cfg)
    _open_episode(sw)
    assert Q._sentinel_step(ctx, pool, []) is None
    assert pool.sentinel[1].result()["interrupted"] is True
    (cut,) = _jrows(cfg, "sentinel_cut")
    assert (cut["project"], cut["job"], cut["for_project"], cut["for_job"]) \
        == ("aaa", None, PROJECT, None)
    assert Q._sentinel_step(ctx, pool, []) == PROJECT
    pool.sentinel[1].result()
    assert started == ["aaa", PROJECT]
    pool.shutdown()


@pytest.mark.parametrize("case", ["awaited", "awaited_cadence", "adopted", "not_due",
                                  "backed_off", "locked", "disabled", None])
def test_which_flights_are_cut(sched, case):
    import contextlib
    sw, ctx, started = sched
    cfg = sw["cfg"]
    _due(cfg)
    _open_episode(sw)
    if case == "awaited":
        _open_episode(sw, "aaa")
    if case == "awaited_cadence":
        _open_episode(sw, "aaa", source="cadence:tui")
    if case == "not_due":
        SN._write(SN.state_path(cfg, PROJECT), _st())
        cfg["agentic"]["sentinel"] = {"interval_hours": 0}
    if case == "backed_off":
        SN._note_run(cfg, PROJECT, sha=git.rev_parse(sw["root"]), ok=False)
    if case == "disabled":
        cfg["agentic"]["red_main"] = {"enabled": False}
    gate = threading.Event()
    pool = Q.StepPool()
    job = ("tui",) if case == "awaited_cadence" else ()       # a cadence flight is a 3-tuple
    pool.sentinel = ("aaa", pool.submit(gate.wait), *job)
    cut = threading.Event()
    pool.sentinel_cut = None if case == "adopted" else cut
    lock = SN.run_lock(cfg, PROJECT) if case == "locked" else contextlib.nullcontext()
    try:
        with lock:
            assert Q._sentinel_step(ctx, pool, []) is None
        assert cut.is_set() == (case is None)
        assert len(_jrows(cfg, "sentinel_cut")) == (case is None)
        assert started == []
    finally:
        gate.set()
        pool.shutdown()


def test_red_main_disabled_leaves_the_start_order(sched):
    sw, ctx, started = sched
    _due(sw["cfg"])
    _waiter(sw["cfg"])
    _open_episode(sw)
    sw["cfg"]["agentic"]["red_main"] = {"enabled": False}
    assert Q._sentinel_step(ctx, Q.StepPool(), []) is None and started == []


@pytest.mark.parametrize("ok,sha,base,held", [
    (None, "a" * 40, "a" * 40, True),       # raised, unmoved base
    (None, None, "a" * 40, True),           # raised before the sha was known
    (None, "a" * 40, "b" * 40, False),      # moved base: at once
    (False, "a" * 40, "a" * 40, None),      # red: the hour
    (True, "a" * 40, "a" * 40, None)])      # green: until the base moves
def test_awaited_backoff(world, ok, sha, base, held):
    cfg = world["cfg"]
    SN._note_run(cfg, PROJECT, sha=sha, ok=ok, now=NOW)
    early = SN.backoff(cfg, PROJECT, base, now=NOW + 299, awaited=True)
    late = SN.backoff(cfg, PROJECT, base, now=NOW + 301, awaited=True)
    if held is None:
        assert early == SN.backoff(cfg, PROJECT, base, now=NOW + 299) and early
        assert late == SN.backoff(cfg, PROJECT, base, now=NOW + 301) and late
    else:
        assert bool(early) is held and late is None
        if held:
            assert SN._iso(NOW + SN.AWAITED_RETRY_S) in early
            assert SN.backoff(cfg, PROJECT, base, now=NOW + 301)        # not awaited: the hour


def test_awaited_backoff_without_a_record(world):
    assert SN.backoff(world["cfg"], PROJECT, "a" * 40, now=NOW, awaited=True) is None


@pytest.mark.parametrize("episode,priority", [(False, None), (True, 1)])
def test_sentinel_slot_priority(sw, monkeypatch, episode, priority):
    if episode:
        _open_episode(sw)
    acq = _fake_slot(None)
    monkeypatch.setattr(gate_slots, "acquire", acq)
    SN.run(sw["cfg"], PROJECT, project_cfg=sw["pcfg"])
    assert acq.kw["priority"] == priority


@pytest.mark.parametrize("age,starts", [(240, False), (301, True)])
def test_the_runner_retries_a_raised_awaited_sentinel_after_five_minutes(sched, age, starts):
    sw, ctx, started = sched
    cfg = sw["cfg"]
    _due(cfg)
    _open_episode(sw)
    SN._note_run(cfg, PROJECT, sha=git.rev_parse(sw["root"]), ok=None, now=time.time() - age)
    pool = Q.StepPool()
    assert Q._sentinel_step(ctx, pool, []) == (PROJECT if starts else None)
    pool.shutdown()
    assert started == ([PROJECT] if starts else [])


# ---- SPEC-0686: the start time of a re-check -----------------------------------------------

def _recheck_world(sw, monkeypatch, source):
    """red_main on, an open episode of `source` with a fix merged at HEAD."""
    cfg = sw["cfg"]
    cfg["agentic"] = {"escalations": {"notify": "none"}}
    pcfg = {**sw["pcfg"], "cadence": [{"name": "tui", "cmd": "true", "every_n_merges": 1}]}
    monkeypatch.setattr(P, "project_config", lambda c, p: pcfg)
    sha = git.rev_parse(sw["root"])
    RM.on_red(cfg, PROJECT, sha, ["t::a"], root=str(sw["root"]), source=source)
    RM.record_merge(cfg, {"id": "FIX-1", "project": PROJECT, "kind": "fixforward"}, sha,
                    project_cfg=pcfg)
    return cfg, pcfg, sha


def _gate_result(monkeypatch, ending, during, cfg):
    def run(gate, *a, **k):
        during.append(RM.status(cfg, PROJECT)["recheck"])
        if ending == "raise":
            raise RuntimeError("boom")
        ok = ending == "green"
        return G.GateResult(name=gate["name"], required=True, ok=ok, exit_code=0 if ok else 1,
                            timed_out=False, duration_s=1.0, log="001-x.log", tail="",
                            interrupted=ending == "interrupt")
    monkeypatch.setattr(G, "run_gate_with_retries", run)


@pytest.mark.parametrize("ending", ["green", "red", "interrupt", "failure", "raise", "detached"])
def test_a_sentinel_recheck_records_its_start_and_removes_it_unless_detached(sw, monkeypatch,
                                                                             ending):
    cfg, pcfg, sha = _recheck_world(sw, monkeypatch, RM.SENTINEL)
    during = []
    _gate_result(monkeypatch, ending, during, cfg)
    if ending in ("failure", "detached"):
        monkeypatch.setattr(SN, "_placement", lambda *a: ([("box", 6)], None, {"id": "s"}))

        @contextlib.contextmanager
        def acquire(cfg, owner, **kw):
            yield SimpleNamespace(pool="box", interrupted=False)

        def detached(*a, **k):
            during.append(RM.status(cfg, PROJECT)["recheck"])
            if ending == "detached":
                raise RG.Detached()
            raise RG.RemoteFailure("run", "boom")
        monkeypatch.setattr(gate_slots, "acquire", acquire)
        monkeypatch.setattr(RG, "run_detached", detached)
    if ending in ("failure", "raise", "detached"):
        with pytest.raises((RuntimeError, RG.Detached)):
            SN.run(cfg, PROJECT, project_cfg=pcfg)
    else:
        SN.run(cfg, PROJECT, project_cfg=pcfg)
    (seen,) = during
    assert seen["job"] == "sentinel" and seen["sha"] == sha and seen["started_at"]
    rec = RM.read(cfg, PROJECT)
    assert ("recheck" in rec) is (ending == "detached")
    if ending in ("green", "red"):
        assert RM.recheck(rec) is None


@pytest.mark.parametrize("ending", ["interrupt", "raise"])
def test_a_confirm_episode_job_run_removes_its_start_time(sw, monkeypatch, ending):
    cfg, pcfg, sha = _recheck_world(sw, monkeypatch, "cadence:tui")
    during = []

    def run(gate, *a, **k):
        if gate["name"] == "tui":
            during.append(RM.status(cfg, PROJECT)["recheck"])
            if ending == "raise":
                raise RuntimeError("boom")
        return G.GateResult(name=gate["name"], required=True, ok=True, exit_code=0,
                            timed_out=False, duration_s=1.0, log="001-x.log", tail="",
                            interrupted=ending == "interrupt" and gate["name"] == "tui")
    monkeypatch.setattr(G, "run_gate_with_retries", run)
    out = SN.run(cfg, PROJECT, project_cfg=pcfg, confirm_episode=True)
    assert out["episode_job"]["ok"] is None
    assert during[0]["started_at"] and during[0]["sha"] == sha
    rec = RM.read(cfg, PROJECT)
    assert rec["open"] and "recheck" not in rec


@pytest.mark.parametrize("ending", ["failure", "interrupt"])
def test_an_adopted_sentinel_recheck_removes_its_start_time(sw, monkeypatch, tmp_path, ending):
    cfg, pcfg, sha = _recheck_world(sw, monkeypatch, RM.SENTINEL)
    at = "2026-11-09T12:01:00+00:00"
    RM.recheck_started(cfg, PROJECT, RM.SENTINEL, sha, at, root=str(sw["root"]))
    assert "recheck" in RM.read(cfg, PROJECT)
    rec = {"campaign": SN.run_id(PROJECT), "job_id": "j1", "worker": "box", "project": PROJECT,
           "job": None, "sha": sha, "seq_or_run": 1, "reason": None,
           "logs_dir": str(tmp_path / "logs"), "gate_defs": pcfg["gates"], "started_at": at}

    def adopted(*a, **k):
        if ending == "failure":
            raise RG.RemoteFailure("lost", "gone")
        return G.GateRun(1, False, (), "", 0.0, interrupted=True)
    monkeypatch.setattr(RG, "adopt_standalone", adopted)
    out = SN.adopt(cfg, rec)
    assert not out["ok"] and out["interrupted"] is (ending == "interrupt")
    red = RM.read(cfg, PROJECT)
    assert red["open"] and "recheck" not in red


@pytest.mark.parametrize("source", [RM.SENTINEL, "cadence:tui"])
def test_a_run_refused_as_busy_keeps_the_running_recheck_start_time(sw, monkeypatch, source):
    cfg, pcfg, sha = _recheck_world(sw, monkeypatch, source)
    at = "2026-11-09T12:01:00+00:00"
    RM.recheck_started(cfg, PROJECT, source, sha, at, root=str(sw["root"]))
    with SN.run_lock(cfg, PROJECT):                     # the run that wrote it is still going
        with pytest.raises(SN.Busy):
            if source == RM.SENTINEL:
                SN.run(cfg, PROJECT, project_cfg=pcfg)
            else:
                CAD.run(cfg, PROJECT, "tui", project_cfg=pcfg)
    assert RM.read(cfg, PROJECT)["recheck"] == {"sha": sha, "started_at": at}


@pytest.mark.parametrize("cadence", [False, True])
def test_an_outside_commit_during_a_red_episode_makes_the_sentinel_due(sched, cadence):
    """SPEC-0708: once for the new tip, also for a project whose cadence jobs own the clock."""
    from nightwright.agentic import redmain as RM
    sw, ctx, started = sched
    cfg = sw["cfg"]
    if cadence:
        sw["pcfg"]["cadence"] = [{"name": "tui", "cmd": "true", "every_n_merges": 100}]
    SN._write(SN.state_path(cfg, PROJECT), {**SN.empty_state(), "last_green_at": SN._iso(None)})
    pool = Q.StepPool()
    _open_episode(sw)
    assert Q._sentinel_step(ctx, pool, GATING) is None, "red at the tip itself"
    git.git(sw["root"], "commit", "-q", "--allow-empty", "-m", "outside the queue")
    assert Q._sentinel_step(ctx, pool, GATING) == PROJECT
    pool.sentinel[1].result()
    RM.on_red(cfg, PROJECT, git.rev_parse(sw["root"]), ["t::a"], root=str(sw["root"]))
    assert Q._sentinel_step(ctx, pool, GATING) is None and started == [PROJECT]
