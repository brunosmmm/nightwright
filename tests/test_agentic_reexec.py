"""SPEC-0194: the runner follows merged code (re-exec between ticks, lease handed over) and a
bad project config parks as `config_invalid`, then recovers by itself."""
import contextlib
import datetime as dt
import io
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

from rich.console import Console

import waits
from test_agentic_e2e import (_git, _write, added, impl_done, make_cfg, make_repo, review,
                              run_cli, script)
from nightwright.agentic import events as E
from nightwright.agentic import gate_slots
from nightwright.agentic.cli_queue import _queue_table
from nightwright.agentic import lease as L
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import sentinel as SN
from nightwright.agentic import store as S
import pytest

pytestmark = pytest.mark.fast


def _code_repo(tmp_path):
    root = tmp_path / "wtcode"
    (root / "src" / "nightwright").mkdir(parents=True)
    _git(root.parent, "init", "-q", "-b", "main", str(root))
    _write(root, "src/nightwright/x.py", "A = 1\n")
    _write(root, "docs/notes.md", "n\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _commit(root, rel, text, msg):
    _write(root, rel, text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", msg)
    return _git(root, "rev-parse", "HEAD")


def test_code_changes_ignores_docs_and_reports_code(tmp_path):
    root = _code_repo(tmp_path)
    start = _git(root, "rev-parse", "HEAD")
    assert Q.code_changes(root, start) == (start, [])
    docs = _commit(root, "docs/notes.md", "m\n", "docs")
    assert Q.code_changes(root, start) == (docs, [])
    code = _commit(root, "src/nightwright/x.py", "A = 2\n", "code")
    assert Q.code_changes(root, start) == (code, ["src/nightwright/x.py"])


def _loop_with_commits(tmp_path, monkeypatch, commits):
    """Run the loop with re-exec on a scratch code repo; `commits[i]` (rel, text) lands right
    after tick i+1. Returns (cfg, root, exec_calls)."""
    root = _code_repo(tmp_path)
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    real_tick = Q.tick
    n = {"ticks": 0}

    def tick(*a, **k):
        report = real_tick(*a, **k)
        if n["ticks"] < len(commits):
            rel, text = commits[n["ticks"]]
            _commit(root, rel, text, f"c{n['ticks']}")
        n["ticks"] += 1
        return report

    calls = []
    monkeypatch.setattr(Q, "tick", tick)
    monkeypatch.setattr(Q, "_EXEC", lambda exe, argv, env: calls.append((exe, argv, env)))
    Q.run(cfg, max_ticks=len(commits) + 2, poll_interval_s=0, reexec=True, code_root=root)
    return cfg, root, calls


def test_loop_reexecs_on_code_change_and_keeps_the_lease(tmp_path, monkeypatch):
    cfg, root, calls = _loop_with_commits(tmp_path, monkeypatch,
                                          [("docs/notes.md", "x\n"), ("src/nightwright/x.py", "A = 3\n")])
    assert len(calls) == 1
    exe, argv, env = calls[0]
    assert exe == sys.executable and argv[0] == sys.executable
    assert L.HANDOVER_ENV in env
    stop = Q.read_journal(cfg)[-1]
    assert stop["kind"] == "stop" and stop["reason"] == "code_changed" and stop["ticks"] == 2
    assert stop["paths"] == ["src/nightwright/x.py"] and stop["to_sha"] == _git(root, "rev-parse", "HEAD")
    assert L.is_held(cfg)                       # handed over, not released
    os.environ[L.HANDOVER_ENV] = env[L.HANDOVER_ENV]
    lease = L.acquire(cfg, ["nw", "queue", "run"])   # the re-executed image adopts it
    try:
        assert L.read_lease(cfg)["pid"] == os.getpid() and "restarted_at" in L.read_lease(cfg)
        assert L.HANDOVER_ENV not in os.environ
    finally:
        lease.release()
    assert not L.is_held(cfg)


def test_docs_only_commits_do_not_restart(tmp_path, monkeypatch):
    cfg, root, calls = _loop_with_commits(tmp_path, monkeypatch, [("docs/notes.md", "y\n")])
    assert calls == []
    assert Q.read_journal(cfg)[-1]["reason"] == "max_ticks"
    assert not L.is_held(cfg)



def test_diff_failure_counts_as_code_change(tmp_path, monkeypatch):
    """SPEC-0262: HEAD moved and `git diff` failed: the runner drains and re-execs (paths
    unknown) instead of moving `code_sha` past the merge and running stale code."""
    from nightwright.agentic import codewatch as CW
    monkeypatch.setattr(CW, "_changed_paths", lambda *a: None)
    cfg, root, calls = _loop_with_commits(tmp_path, monkeypatch, [("src/nightwright/x.py", "A = 4\n")])
    head = _git(root, "rev-parse", "HEAD")
    draining, = [r for r in Q.read_journal(cfg) if r["kind"] == "draining"]
    assert draining["diff_failed"] is True and draining["to_sha"] == head
    assert draining["paths"] == []
    assert len(calls) == 1
    stop = Q.read_journal(cfg)[-1]
    assert stop["reason"] == "code_changed" and stop["to_sha"] == head
    assert stop["diff_failed"] is True

def test_reexec_off_by_default(tmp_path, monkeypatch):
    root = _code_repo(tmp_path)
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    calls = []
    monkeypatch.setattr(Q, "_EXEC", lambda *a: calls.append(a))
    real_tick = Q.tick
    n = iter(range(100))
    monkeypatch.setattr(Q, "tick", lambda *a, **k: (
        _commit(root, "src/nightwright/x.py", f"B = {next(n)}\n", "c"), real_tick(*a, **k))[1])
    start_sha = _git(root, "rev-parse", "HEAD")
    Q.run(cfg, max_ticks=2, poll_interval_s=0, code_root=root)
    # SPEC-0375 records the started code_sha even with re-exec off (stale-code line); off means
    # no re-exec and no tracking of later commits, so it stays the sha the runner started on
    assert calls == [] and Q.read_journal(cfg)[0].get("code_sha") == start_sha


def test_real_execve_adopts_the_lease(tmp_path):
    """A real exec: the first image takes the lease and hands it over; the second adopts it
    while a third process sees the lease held throughout and cannot take it."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({k: v for k, v in cfg.items() if not k.startswith("_")}))
    prog = tmp_path / "prog.py"
    prog.write_text(textwrap.dedent(f"""
        import json, os, sys
        from nightwright.agentic import lease as L
        cfg = json.load(open({str(cfg_path)!r}))
        if sys.argv[1] == "first":
            lease = L.acquire(cfg, ["first"])
            env = {{**os.environ, **lease.handover()}}
            os.execve(sys.executable, [sys.executable, sys.argv[0], "second"], env)
        lease = L.acquire(cfg, ["second"])
        try:
            L.acquire(cfg, ["intruder"])
            print("INTRUDER GOT IT")
        except ValueError:
            pass
        print(json.dumps({{"pid": os.getpid(), "lease_pid": L.read_lease(cfg)["pid"],
                          "argv": L.read_lease(cfg)["argv"]}}))
        lease.release()
    """))
    r = subprocess.run([sys.executable, str(prog), "first"], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert "INTRUDER" not in r.stdout
    assert out["pid"] == out["lease_pid"] and out["argv"] == ["second"]
    assert not L.is_held(cfg)


# ---- config_invalid -----------------------------------------------------------------------------

def _break_config(repo):
    p = repo / ".nw" / "project.yaml"
    good = p.read_text()
    p.write_text(good + "bogus_key: 1\n")
    return lambda: p.write_text(good)


def test_bad_config_at_open_parks_config_invalid_then_recovers(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done(), review()]))
    cid = added(cfg, monkeypatch)
    fix = _break_config(repo)
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "config_invalid"
    assert st["park"]["resume_to"] == "QUEUED" and "bogus_key" in st["park"]["detail"]
    Q.tick(cfg)                                          # still broken: stays parked
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    fix()
    report = Q.tick(cfg)
    assert any(r["reason"] == "config_recovered" for r in report.steps)
    st = S.read_state(cfg, cid)
    assert st["park"] is None and st["state"] in ("QUEUED", "OPENING", "IMPLEMENTING")
    r = run_cli(cfg, monkeypatch, ["queue", "run", "--until-idle"])
    assert r.exit_code == 0, r.output
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", (st.get("park"), r.output)


def test_bad_config_mid_campaign_resumes_where_it_was(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()]))
    cid = added(cfg, monkeypatch)
    Q.tick(cfg)                                          # admit + open → IMPLEMENTING
    assert S.read_state(cfg, cid)["state"] == "IMPLEMENTING"
    fix = _break_config(repo)
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["park"]["reason"] == "config_invalid" and st["park"]["resume_to"] == "IMPLEMENTING"
    fix()
    Q.tick(cfg)
    st = S.read_state(cfg, cid)
    assert st["park"] is None and st["state"] != "PARKED"
    reasons = [e["reason"] for e in S.read_ledger(cfg, cid, types=["transition"])]
    assert "config_recovered" in reasons


def test_recovery_waits_for_a_free_slot(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, [impl_done()]))
    cid = added(cfg, monkeypatch)
    S.write_state(cfg, cid, dict(S.read_state(cfg, cid), state="PARKED", park={
        "reason": "config_invalid", "detail": "x", "resume_to": "IMPLEMENTING"}))
    monkeypatch.setattr(Q, "slots_for", lambda cfg, profile_name=None: 0)
    Q.tick(cfg)
    st = S.read_state(cfg, cid)                          # no slot: started work WAITs (SPEC-0200)
    assert st["state"] == "WAITING" and st["park"] is None
    assert st["waiting"]["resume_to"] == "IMPLEMENTING"


# ---- SPEC-0633: the re-exec waits for the sentinel / cadence run in flight -----------------

def _held_loop(tmp_path, monkeypatch, *, on_held, red=False, job=None, episode=None):
    """The loop with a run planted on `pool.sentinel`, wired as `_sentinel_step` wires one, and
    a code change right after tick 1. The run ends on `release` or when its stop is set.
    `on_held(seen, release)` runs after every `_exec_held` decision. `red` stubs `waits_on`;
    with `episode` (a source) the real one reads an open episode of that source instead.
    Returns `seen`."""
    root = _code_repo(tmp_path)
    cfg = make_cfg(tmp_path, make_repo(tmp_path), script(tmp_path, []))
    release = threading.Event()
    seen = {"cfg": cfg, "held": [], "execs": []}
    real_tick, real_held = Q.tick, Q._exec_held

    def body(stop):
        while not release.is_set() and not stop.is_set():
            stop.wait(0.02)
        return {"ok": True, "sha": "s", "interrupted": stop.is_set()}

    def tick(*a, **k):
        report = real_tick(*a, **k)
        if "fut" not in seen:
            pool = k["pool"]
            seen["cut"] = pool.sentinel_cut = threading.Event()
            seen["fut"] = pool.submit(body, Q._RunStop(k["stop"], seen["cut"]))
            pool.sentinel = ("demo", seen["fut"]) if job is None else ("demo", seen["fut"], job)
            _commit(root, "src/nightwright/x.py", "A = 9\n", "code")
            if episode:             # after tick 1: every later tick drains, no red-main step
                Q.RM.on_red(cfg, "demo", "a" * 40, ["t::a"], source=episode)
        return report

    def held(cfg, pool, drain_started):
        busy = not seen["fut"].done()
        out = real_held(cfg, pool, drain_started)
        seen["held"].append({"age": time.monotonic() - drain_started, "held": out, "busy": busy,
                             "cut": seen["cut"].is_set()})
        on_held(seen, release)
        return out

    monkeypatch.setattr(Q, "tick", tick)
    monkeypatch.setattr(Q, "_exec_held", held)
    if not episode:
        monkeypatch.setattr(Q.RM, "waits_on", lambda cfg, project, source: red)
    monkeypatch.setattr(Q, "_EXEC", lambda *a: seen["execs"].append(seen["fut"].done()))
    try:
        Q.run(cfg, max_ticks=3000, poll_interval_s=0, reexec=True, code_root=root)
    finally:
        release.set()
    seen["journal"] = Q.read_journal(cfg)
    return seen


def _kinds(seen, *kinds):
    return [r for r in seen["journal"] if r["kind"] in kinds]


def _release_after(age):
    def on_held(seen, release):
        if len(seen["held"]) >= 5 and seen["held"][-1]["age"] >= age:
            release.set()
    return on_held


def test_reexec_waits_for_a_red_waited_run_past_the_bound(tmp_path, monkeypatch):
    assert Q.REEXEC_ROUTINE_WAIT_S == 1800
    monkeypatch.setattr(Q, "REEXEC_ROUTINE_WAIT_S", 0.05)
    seen = _held_loop(tmp_path, monkeypatch, red=True, on_held=_release_after(0.4))
    assert seen["execs"] == [True]                          # once, after the run finished
    assert not seen["cut"].is_set() and seen["fut"].result()["interrupted"] is False
    held, = _kinds(seen, "reexec_held")
    assert held["project"] == "demo" and held["red_waits"] is True
    assert [r["kind"] for r in _kinds(seen, "reexec_held", "sentinel_done", "sentinel_cut",
                                      "stop")] == ["reexec_held", "sentinel_done", "stop"]


@pytest.mark.parametrize("episode,job,red", [
    ("sentinel", None, True), ("cadence:tui", "tui", True),
    ("cadence:perf", "tui", False), ("cadence:tui", None, False), ("sentinel", "tui", False)])
def test_only_the_run_of_the_open_episodes_source_outlasts_the_bound(tmp_path, monkeypatch,
                                                                     episode, job, red):
    monkeypatch.setattr(Q, "REEXEC_ROUTINE_WAIT_S", 0.05)
    seen = _held_loop(tmp_path, monkeypatch, episode=episode, job=job,
                      on_held=_release_after(0.4))
    assert seen["execs"] == [True]
    assert seen["cut"].is_set() is not red
    assert seen["fut"].result()["interrupted"] is not red
    held, = _kinds(seen, "reexec_held")
    assert held["red_waits"] is red


def test_reexec_waits_for_a_routine_run_that_finishes_in_time(tmp_path, monkeypatch):
    seen = _held_loop(tmp_path, monkeypatch, red=False, on_held=_release_after(0))
    assert seen["execs"] == [True] and not seen["cut"].is_set()
    assert all(h["held"] for h in seen["held"] if h["busy"] and not seen["cut"].is_set())
    assert seen["held"][0]["held"] is True
    held, = _kinds(seen, "reexec_held")
    assert held["red_waits"] is False and not _kinds(seen, "sentinel_cut")
    done, = _kinds(seen, "sentinel_done")
    assert done["interrupted"] is False


def test_reexec_cuts_a_routine_run_after_the_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(Q, "REEXEC_ROUTINE_WAIT_S", 0.3)
    seen = _held_loop(tmp_path, monkeypatch, red=False, job="tui", on_held=lambda *a: None)
    assert seen["execs"] == [True]
    assert not any(h["cut"] for h in seen["held"] if h["age"] < 0.3)
    assert seen["cut"].is_set() and seen["fut"].result()["interrupted"] is True
    cut, = _kinds(seen, "sentinel_cut")
    assert cut["project"] == "demo" and cut["job"] == "tui"
    assert [r["kind"] for r in _kinds(seen, "reexec_held", "sentinel_cut", "cadence_done",
                                      "stop")] == ["reexec_held", "sentinel_cut",
                                                   "cadence_done", "stop"]


def test_signal_during_a_held_reexec_stops_without_exec(tmp_path, monkeypatch):
    def on_held(seen, release):
        if len(seen["held"]) == 3:
            os.kill(os.getpid(), signal.SIGTERM)

    seen = _held_loop(tmp_path, monkeypatch, red=True, on_held=on_held)
    assert seen["execs"] == [] and seen["fut"].result(timeout=10)["interrupted"] is True
    stop = seen["journal"][-1]
    assert stop["kind"] == "stop" and stop["reason"] == "signal"
    assert not L.is_held(seen["cfg"])


# ---- SPEC-0655: an attached run holds nothing; one waiting for its slot is cut at once ------

@pytest.mark.parametrize("red", [False, True])
@pytest.mark.parametrize("job", [None, "tui"])
def test_an_attached_remote_run_does_not_hold_the_exec(tmp_path, monkeypatch, job, red):
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg")}
    monkeypatch.setattr(Q.RM, "waits_on", lambda *a: red)
    monkeypatch.setitem(RG._ATTACHED, SN.run_id("demo", job), threading.Event())
    pool, release = Q.StepPool(), threading.Event()
    fut = pool.submit(release.wait)
    pool.sentinel = ("demo", fut) if job is None else ("demo", fut, job)
    cut = pool.sentinel_cut = threading.Event()
    try:
        assert Q._exec_held(cfg, pool, time.monotonic() - Q.REEXEC_ROUTINE_WAIT_S - 1) is False
        assert not cut.is_set() and not Q.read_journal(cfg)
    finally:
        release.set()
        pool.end(timeout=5.0)


@pytest.mark.parametrize("red", [False, True])
def test_a_remote_run_waiting_for_its_slot_is_cut_at_once(tmp_path, monkeypatch, red):
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg")}
    monkeypatch.setattr(Q.RM, "waits_on", lambda *a: red)
    pool, cut, submitted = Q.StepPool(), threading.Event(), []
    stop = Q._RunStop(threading.Event(), cut)

    def run():                                  # the slot part of `SN.run` / `CAD.run`
        SN.slot_waiting(cut, True)
        with gate_slots.acquire(cfg, "sentinel-demo", stop=stop, pools=[("box", 1)]) as hold:
            SN.slot_waiting(cut, False)
            if not hold.interrupted:
                submitted.append(True)

    with gate_slots.acquire(cfg, "other", pools=[("box", 1)]):
        fut = pool.submit(run)
        pool.sentinel, pool.sentinel_cut = ("demo", fut), cut
        assert waits.until(lambda: getattr(cut, "slot_wait", False))
        try:
            assert Q._exec_held(cfg, pool, time.monotonic()) is True
            assert cut.is_set()
            fut.result(timeout=waits.WAIT_S)
            assert not submitted
        finally:
            cut.set()
            pool.end(timeout=5.0)
    assert [r["kind"] for r in Q.read_journal(cfg)] == ["reexec_held", "sentinel_cut"]


# ---- SPEC-0678: gates, spec writers and spec reviews start while an older step holds the exec --

_PERSONAS = {"implement": "implementer", "resolve": "resolver", "write_spec": "spec_writer",
             "spec_review": "spec_reviewer"}
_STATES = {"gate": "GATING", "close": "CLOSING", "resolve": "CLOSING", "write_spec": "SPEC_WRITING",
           "spec_review": "SPEC_REVIEW", "finalize_split": "SPEC_WRITING",
           "implement": "IMPLEMENTING"}


class _Detachable:
    detachable = True


class _Drain:
    """A real `StepPool` and real ticks over planted campaigns: `plan[cid]` is the step kind the
    tick plans for `cid`, and every step worker is a stub held on the campaign's event."""

    def __init__(self, tmp_path, monkeypatch):
        self.repo = make_repo(tmp_path)
        self.cfg = make_cfg(tmp_path, self.repo, script(tmp_path, []), profile={"slots": 20})
        self.cfg["agentic"].setdefault("gates", {})["slots"] = 4
        self.plan, self.events, self.began = {}, {}, []
        self.ended: set = set()
        self.runner = None
        self.pool = Q.StepPool()
        self.report = None
        monkeypatch.setattr(Q, "plan_step", self._plan_step)
        monkeypatch.setattr(Q._Ctx, "project",
                            lambda ctx, st: {"_root": str(self.repo), "gates": []})
        monkeypatch.setattr(Q, "_prepare_run", lambda ctx, st, persona, step=None: (
            "001-" + str(persona), SimpleNamespace(timeout_s=60, run_dir=None), 0.0))
        monkeypatch.setattr(Q, "_spec_review_precheck", lambda ctx, st, step: None)
        monkeypatch.setattr(Q.PG.Gate, "admit", lambda gate, st, step: step)
        monkeypatch.setattr(Q.PG.Gate, "backend_fault", lambda *a, **k: None)
        monkeypatch.setattr(Q, "_hold_local_backend_before_prepare", lambda *a: False)
        for name in ("_do_gate", "_do_prepare_close", "_do_resolve", "_do_write_spec",
                     "_do_spec_review", "_do_finalize_split", "_do_persona"):
            monkeypatch.setattr(Q, name, self._worker)
        monkeypatch.setattr(Q, "_apply", lambda ctx, st, res: {"campaign": st["id"]})

    def add(self, cid, kind, *, project="demo"):
        state = {
            "id": cid, "project": project, "kind": "spec", "spec_id": cid,
            "state": _STATES[kind], "created_at": S.now_iso(), "counters": {}, "cost": {},
            "repo": {"root": str(self.repo / cid)}, "spec": {}}
        if kind == "resolve":                       # SPEC-0772: what makes CLOSING a Claude state
            state["closing"] = {"resolve": {"conflicts": ["a"]}}
        if kind in Q.AGENT_STEP_KINDS:              # SPEC-0772: an agent step needs a grant
            state["slot"] = {"since": S.now_iso()}
        S.write_state(self.cfg, cid, state)
        self.plan[cid] = kind
        self.events[cid] = threading.Event()

    def _plan_step(self, state, *a, **k):
        kind = self.plan.get(state["id"])
        return Q.Step(kind, persona=_PERSONAS.get(kind)) if kind else Q.Step("none")

    def _worker(self, ctx, st, *a):
        cid = st["id"]
        self.began.append(cid)
        assert self.events[cid].wait(waits.WAIT_S), f"never released {cid}"
        self.ended.add(cid)
        return Q.StepResult(cid, Q.Step("none"), st["state"])

    def tick(self, draining=True):
        self.report = Q.tick(self.cfg, pool=self.pool, draining=draining,
                             runner=self.runner)
        return sorted(r["campaign"] for r in self.report.started)

    def finish(self, *cids):
        """Release the steps of `cids` and plan nothing more for them."""
        for cid in cids:
            self.plan.pop(cid, None)
            self.events[cid].set()
        assert waits.until(lambda: all(f.done() for cid in cids if cid in self.pool.flights
                                       for _s, f, _h in self.pool.flights[cid].tasks))

    def begin(self, cid, kind):
        """Start `kind` for `cid` before the drain, then record the restart set."""
        self.add(cid, kind)
        assert self.tick(draining=False) == [cid]
        return self.pool.mark_restart_set()

    def close(self):
        for ev in self.events.values():
            ev.set()
        self.pool.end(timeout=5.0)


@pytest.fixture
def drain(tmp_path, monkeypatch):
    d = _Drain(tmp_path, monkeypatch)
    yield d
    d.close()


def test_drain_window_starts_gate_write_spec_and_spec_review_while_close_runs(drain):
    assert drain.begin("C-close", "close") == [{"campaign": "C-close", "kind": "close"}]
    drain.add("C-gate", "gate", project="other")
    drain.add("C-write", "write_spec")
    drain.add("C-review", "spec_review")
    assert drain.tick() == ["C-gate", "C-review", "C-write"]
    assert drain.report.restart_deferred == []


@pytest.mark.parametrize("kind", ["resolve", "gate", "write_spec", "spec_review",
                                  "finalize_split"])
def test_drain_window_opens_for_resolve_local_gate_and_spec_review(drain, kind):
    assert drain.begin("C-old", kind) == [{"campaign": "C-old", "kind": kind}]
    drain.add("C-new", "write_spec")
    assert drain.tick() == ["C-new"]


def test_drain_window_closes_when_restart_set_ends(drain):
    drain.begin("C-close", "close")
    drain.add("C-gate", "gate")
    assert drain.tick() == ["C-gate"]
    assert [c for c, _f in drain.pool.restart_set] == ["C-close"]     # AC5: never joins
    drain.finish("C-close")
    later = {"C-gate2": "gate", "C-write": "write_spec", "C-review": "spec_review"}
    for cid, kind in later.items():
        drain.add(cid, kind)
    assert drain.tick() == []
    assert sorted(drain.report.restart_deferred) == sorted(later)
    assert "C-gate" in drain.pool.flights and drain.pool.restart_set == []


def test_drain_window_not_reopened_by_a_gate_back_from_remote(drain, monkeypatch):
    drain.begin("C-old", "gate")                        # still submitting at drain start
    monkeypatch.setitem(RG._ATTACHED, "C-old", threading.Event())
    drain.add("C-write", "write_spec")
    assert drain.tick() == []                           # attached: nothing holds the exec
    monkeypatch.delitem(RG._ATTACHED, "C-old")          # it falls back to local
    assert drain.tick() == [] and drain.report.restart_deferred == ["C-write"]


def test_drain_no_spec_review_after_window_shuts(drain, monkeypatch):
    prechecks = []
    monkeypatch.setattr(Q, "_spec_review_precheck", lambda *a: prechecks.append(a))
    drain.begin("C-close", "close")
    drain.add("C-gate", "gate")
    drain.add("C-write", "write_spec")
    assert drain.tick() == ["C-gate", "C-write"]
    drain.finish("C-close", "C-write")
    drain.add("C-write", "spec_review")                 # the written spec now wants a review
    assert drain.tick() == []
    assert drain.report.restart_deferred == ["C-write"]
    assert "C-gate" in drain.pool.flights and prechecks == []


def test_drain_window_stays_shut_for_cadence_run_and_attached_gate(drain, monkeypatch):
    drain.runner = _Detachable()
    drain.add("C-impl", "implement")
    drain.add("C-att", "gate")
    assert drain.tick(draining=False) == ["C-att", "C-impl"]
    monkeypatch.setitem(RG._ATTACHED, "C-att", threading.Event())
    release = threading.Event()
    drain.pool.sentinel = ("demo", drain.pool.submit(release.wait), "tui")
    try:
        assert drain.pool.mark_restart_set() == []
        for cid, kind in {"C-gate": "gate", "C-review": "spec_review"}.items():
            drain.add(cid, kind)
        assert drain.tick() == []
        assert sorted(drain.report.restart_deferred) == ["C-gate", "C-review"]
    finally:
        release.set()


def test_a_spec_writer_neither_holds_the_restart_nor_waits_for_it(drain):
    """SPEC-0771: it starts in a drain, window or not, and the exec leaves it running."""
    drain.runner = _Detachable()
    assert drain.begin("C-write", "write_spec") == []
    (_step, _fut, hooks), = drain.pool.flights["C-write"].tasks
    assert drain.pool.try_detach_all() is None              # still starting: seconds
    drain.add("C-write2", "write_spec")
    drain.add("C-review", "spec_review")
    assert drain.tick() == ["C-write2"] and drain.report.restart_deferred == ["C-review"]
    hooks.spawned()
    drain.pool.flights["C-write2"].tasks[0][2].spawned()
    assert sorted(d["campaign"] for d in drain.pool.try_detach_all()) == ["C-write", "C-write2"]


@pytest.mark.parametrize("detachable", [False, True])
def test_drain_window_keeps_close_and_finalize_split_deferred(drain, detachable):
    """SPEC-0750: a resolver starts like any persona run when the runner is detachable."""
    if detachable:
        drain.runner = _Detachable()
    drain.begin("C-close", "close")
    held = {"C-close2": "close", "C-split": "finalize_split"}
    personas = {"C-impl": "implement", "C-resolve": "resolve"}
    for cid, kind in {**held, **personas}.items():
        drain.add(cid, kind)
    assert drain.tick() == (sorted(personas) if detachable else [])
    assert sorted(drain.report.restart_deferred) == sorted(
        held if detachable else [*held, *personas])


def test_a_running_resolver_is_not_in_the_restart_set(drain):
    """SPEC-0750: with nothing else in flight, a merge execs at once."""
    drain.runner = _Detachable()
    assert drain.begin("C-resolve", "resolve") == []
    (_step, _fut, hooks), = drain.pool.flights["C-resolve"].tasks
    assert drain.pool.try_detach_all() is None              # still starting: seconds
    hooks.spawned()
    drain.add("C-close", "close")
    assert drain.tick() == [] and drain.report.restart_deferred == ["C-close"]
    assert [d["campaign"] for d in drain.pool.try_detach_all()] == ["C-resolve"]


def test_a_close_behind_a_running_one_waits_for_it_not_for_the_restart(drain):
    """SPEC-0750: closes of one repository run one at a time, with or without a drain."""
    drain.begin("C-close", "close")
    for cid in ("C-same", "C-other"):
        drain.add(cid, "close")
    st = S.read_state(drain.cfg, "C-same")
    st["repo"]["root"] = S.read_state(drain.cfg, "C-close")["repo"]["root"]
    S.write_state(drain.cfg, "C-same", st)
    assert drain.tick() == []
    assert drain.report.restart_deferred == ["C-other"]
    waited = {c: [(e["cause"], e["detail"]) for e in S.read_ledger(drain.cfg, c, types=["wait"])]
              for c in ("C-same", "C-other")}
    assert waited == {"C-same": [("merge_held", "close_train")],
                      "C-other": [("runner_restart", "draining")]}
    drain.finish("C-close")
    assert drain.tick() == []                               # nothing runs now: the restart
    assert sorted(drain.report.restart_deferred) == ["C-other", "C-same"]


def test_an_adopted_run_is_attached_to_during_a_backoff(drain, monkeypatch, tmp_path):
    """SPEC-0750: `_gated_runner` holds a fresh run, never one that is already launched."""
    monkeypatch.setattr(Q.PG, "backoff_until", lambda cfg: 1.0)
    ctx = SimpleNamespace(cfg=drain.cfg, runner=_Detachable())
    req = SimpleNamespace(persona="conflict_resolver", run_dir=tmp_path)
    assert isinstance(Q._gated_runner(ctx, req), Q.RPS.HeldRunner)
    (tmp_path / "proc.json").write_text("{}")
    assert Q._gated_runner(ctx, req) is ctx.runner


@pytest.mark.parametrize("case", ["free", "full", "flight", "flight_holds_slot", "second",
                                  "waiter", "regating_close"])
def test_drain_window_gate_needs_free_slot(drain, monkeypatch, case):
    drain.cfg["agentic"]["gates"]["slots"] = 2 if case == "flight_holds_slot" else 1
    if case == "regating_close":                    # the running close counts as a gate
        monkeypatch.setattr(Q, "_close_regates", lambda st, pcfg: True)
    drain.begin("C-close", "close")
    if case in ("flight", "flight_holds_slot"):
        drain.begin("C-running", "gate")
        drain.pool.mark_restart_set()
    drain.add("C-gate", "gate")
    drain.add("C-write", "write_spec")
    if case == "second":
        drain.add("C-gate2", "gate")
    if case == "waiter":
        real = gate_slots.occupancy
        monkeypatch.setattr(gate_slots, "occupancy",
                            lambda cfg: {**real(cfg), "waiting": [{"campaign": "x"}]})
    holder = {"full": "other", "flight_holds_slot": "C-running"}.get(case)
    with (gate_slots.acquire(drain.cfg, holder) if holder else contextlib.nullcontext()):
        started = drain.tick()
    gates = [c for c in started if c.startswith("C-gate")]
    # `flight_holds_slot`: the running flight's held row counts once, so one of 2 slots is free
    assert len(gates) == (1 if case in ("free", "second", "flight_holds_slot") else 0)
    assert "C-write" in started                     # never held by the gate slots
    n = 2 if case == "second" else 1
    assert len(drain.report.restart_deferred) == n - len(gates)


@pytest.mark.parametrize("case,local,box,held,starts", [
    ("free", 1, 1, 0, True),                # the only local slot is taken: not this side's
    ("one_of_two_held", 1, 2, 1, True),     # the capacity is the worker's, not the local one
    ("held", 3, 1, 1, False),
    ("flight", 3, 1, 0, False),             # a remote gate flight with no held row yet
])
def test_drain_window_remote_gate_needs_free_worker_slot(drain, monkeypatch, case, local, box,
                                                         held, starts):
    drain.cfg["agentic"]["gates"]["slots"] = local
    monkeypatch.setattr(Q, "_gate_side", lambda ctx, st, kind, pcfg=None:
                        "remote" if kind == "gate" else "local")
    monkeypatch.setattr(Q.workers, "gate_pools",
                        lambda cfg, now=None: [(Q.workers.LOCAL, 4), ("box", box)])
    real = gate_slots.occupancy
    rows = [{"campaign": f"other-{i}"} for i in range(held)]
    monkeypatch.setattr(gate_slots, "occupancy", lambda cfg: {
        **real(cfg), "workers": {"box": {"slots": box, "held": rows}}})
    drain.begin("C-close", "close")
    if case == "flight":
        drain.begin("C-running", "gate")
        drain.pool.mark_restart_set()
    drain.add("C-gate", "gate")
    full_local = gate_slots.acquire(drain.cfg, "other") if local == 1 \
        else contextlib.nullcontext()
    with full_local:
        started = drain.tick()
    assert started == (["C-gate"] if starts else [])
    assert drain.report.restart_deferred == ([] if starts else ["C-gate"])


def _committing_tick(monkeypatch, root, drain, after):
    """`Q.run`'s ticks use the fixture's runner; `after(n, report, pool)` runs after tick n."""
    real_tick = Q.tick
    n = iter(range(1, 100000))

    def tick(*a, **k):
        report = real_tick(*a, **k)
        after(next(n), report, k["pool"])
        return report

    monkeypatch.setattr(Q, "tick", tick)


def test_drain_waits_for_window_steps_then_execs(drain, monkeypatch, tmp_path):
    root = _code_repo(tmp_path)
    window = {"C-gate": "gate", "C-write": "write_spec", "C-review": "spec_review"}
    drain.add("C-close", "close")
    seen = {"execs": [], "lease": [], "sets": []}
    release = list(window)

    def after(n, report, pool):
        started = sorted(r["campaign"] for r in report.started)
        if n == 1:
            assert started == ["C-close"]
            _commit(root, "src/nightwright/x.py", "A = 9\n", "code")
            for cid, kind in window.items():
                drain.add(cid, kind)
        elif n == 2:
            assert started == sorted(window)
            _commit(root, "src/nightwright/x.py", "A = 10\n", "code again")     # AC5
        elif n == 3:
            seen["sets"].append([c for c, _f in pool.restart_set])
            assert set(window) <= set(pool.flights)            # still running beside the close
            seen["during"] = L.read_lease(drain.cfg)["draining"]
            drain.add("C-late", "gate")
            drain.finish("C-close")
        elif n > 4:
            lease = L.read_lease(drain.cfg)["draining"]
            seen["lease"].append(lease)
            seen["sets"].append([c for c, _f in pool.restart_set])
            assert started == [] and not seen["execs"]
            if release and n % 2:
                drain.finish(release.pop())

    _committing_tick(monkeypatch, root, drain, after)
    monkeypatch.setattr(Q, "_EXEC", lambda *a: seen["execs"].append(set(drain.ended)))
    Q.run(drain.cfg, max_ticks=500, poll_interval_s=0, reexec=True, code_root=root)
    assert seen["execs"] == [{"C-close", *window}]
    row, = seen["during"]["blockers"]                       # SPEC-0873: with its expected end
    assert row == {"campaign": "C-close", "kind": "close", "until": row["until"]} and row["until"]
    assert seen["sets"][0] == ["C-close"] and all(s == [] for s in seen["sets"][1:])
    assert any(d["deferred"] == ["C-late"] and d["blockers"] for d in seen["lease"])
    draining, = [r for r in Q.read_journal(drain.cfg) if r["kind"] == "draining"]
    assert draining["restart_set"] == [{"campaign": "C-close", "kind": "close"}]
    assert Q.read_journal(drain.cfg)[-1]["reason"] == "code_changed"


def test_drain_window_stop_signal_no_exec(drain, monkeypatch, tmp_path):
    root = _code_repo(tmp_path)
    drain.add("C-close", "close")
    ended, execs = [], []

    def after(n, report, pool):
        if n == 1:
            _commit(root, "src/nightwright/x.py", "A = 9\n", "code")
            drain.add("C-gate", "gate")
        elif n == 2:
            assert [r["campaign"] for r in report.started] == ["C-gate"]
            os.kill(os.getpid(), signal.SIGTERM)

    def terminate():
        ended.append(sorted(drain.pool.flights) or True)
        drain.finish("C-close", "C-gate")

    _committing_tick(monkeypatch, root, drain, after)
    monkeypatch.setattr(Q, "_terminate_children", terminate)
    monkeypatch.setattr(Q, "_EXEC", lambda *a: execs.append(a))
    Q.run(drain.cfg, max_ticks=500, poll_interval_s=0, reexec=True, code_root=root)
    assert execs == [] and len(ended) == 1 and drain.ended == {"C-close", "C-gate"}
    stop = Q.read_journal(drain.cfg)[-1]
    assert stop["kind"] == "stop" and stop["reason"] == "signal"
    assert not L.is_held(drain.cfg)


def test_restart_wait_in_queue_list(drain, monkeypatch):
    drain.add("C-wait", "write_spec")
    drain.add("C-free", "implement")
    text = "waiting for the runner restart, blocked by the close of C-close"

    def rows():
        payload = Q.queue_payload(drain.cfg)
        return payload, {i["campaign"]: i.get("restart_wait") for i in payload["items"]}

    assert rows()[1] == {"C-wait": None, "C-free": None}
    lease = L.acquire(drain.cfg, ["t"])
    try:
        assert rows()[1] == {"C-wait": None, "C-free": None}
        info = {"reason": "code_changed", "since": S.now_iso(), "waiting_on": [],
                "blockers": [{"campaign": "C-close", "kind": "close"}], "deferred": ["C-wait"]}
        lease.update_info(draining=info)
        payload, got = rows()
        assert got == {"C-wait": text, "C-free": None}
        out = io.StringIO()
        Console(file=out, width=300).print(_queue_table(payload, width=300))
        assert f"⧗ {text}" in out.getvalue()
        lease.update_info(draining={**info, "reason": "signal"})
        assert rows()[1]["C-wait"] is None
    finally:
        lease.release()
    assert rows()[1]["C-wait"] is None

    assert Q.restart_wait_text([]) == "waiting for the runner restart"
    assert Q.restart_wait_text([{"campaign": "A", "kind": "close"},
                                {"campaign": "B", "kind": "gate"}]) == \
        "waiting for the runner restart, blocked by the close of A, the gate of B"
    pool, release = drain.pool, threading.Event()
    try:
        for job, want in ((None, "the sentinel run of demo"), ("tui", "the cadence run of demo (tui)")):
            fut = pool.submit(release.wait)
            pool.sentinel = ("demo", fut) if job is None else ("demo", fut, job)
            assert Q.restart_wait_text(Q._restart_blockers(pool)).endswith(f"blocked by {want}")
            with monkeypatch.context() as m:        # attached to its remote job: holds nothing
                m.setitem(RG._ATTACHED, SN.run_id("demo", job), threading.Event())
                assert Q._restart_blockers(pool) == []
    finally:
        release.set()


def test_runner_draining_event_carries_restart_wait(tmp_path):
    cfg = make_cfg(tmp_path, make_repo(tmp_path), script(tmp_path, []))
    lease = L.acquire(cfg, ["t"])
    try:
        since = dt.datetime.now().astimezone() - dt.timedelta(seconds=600)
        lease.update_info(draining={
            "reason": "code_changed", "since": since.isoformat(timespec="seconds"),
            "waiting_on": [], "blockers": [{"campaign": "C-close", "kind": "close"}],
            "deferred": ["C-wait"]})
        data, = [c[3] for c in E.watchdog_checks(cfg) if c[1] == "runner_draining"]
    finally:
        lease.release()
    assert data["restart_wait"] == \
        "waiting for the runner restart, blocked by the close of C-close"
    assert data["deferred"] == ["C-wait"]
    E.validate("runner_draining", data)


# ---- SPEC-0851: a stale runner holds a config it cannot load, and does not park it ----------

PROJECT = "Meta-Tools"


def _stale_pool(tmp_path, rel="src/nightwright/x.py"):
    """A pool whose runner started before one later commit of `rel` (None: HEAD unchanged)."""
    root = _code_repo(tmp_path)
    pool = Q.StepPool()
    pool.watch_root, pool.code_sha = root, _git(root, "rev-parse", "HEAD")
    if rel:
        _commit(root, rel, "A = 2\n", "newer")
    return pool


def _queued(tmp_path, monkeypatch, entries=(), **cfg_kw):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, list(entries)), **cfg_kw)
    return repo, cfg, added(cfg, monkeypatch)


def _plant(cfg, cid, **fields):
    state = dict(S.read_state(cfg, cid), **fields)
    S.write_state(cfg, cid, state)
    return S.read_state(cfg, cid)


def _clone(cfg, cid, new_id, **fields):
    state = dict(S.read_state(cfg, cid), id=new_id, **fields)
    S.create_campaign(cfg, state)
    return new_id


def _records(cfg, kind):
    return [r for r in Q.read_journal(cfg) if r["kind"] == kind]


def _events(cfg, cid, *types):
    return S.read_ledger(cfg, cid, types=list(types))


def test_a_stale_runner_holds_a_queued_campaign(tmp_path, monkeypatch):
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    pool = _stale_pool(tmp_path)
    _break_config(repo)
    for _ in range(2):
        report = Q.tick(cfg, pool=pool)
        assert report.admitted == 0 and report.steps == [] and report.idle is False
    st = S.read_state(cfg, cid)
    assert st["state"] == "QUEUED" and not st.get("park")
    assert not _events(cfg, cid, "park", "transition", "run.start")
    held, = _records(cfg, "config_stale_hold")
    assert held["project"] == PROJECT and "bogus_key" in held["error"]
    assert held["to_sha"] == _git(pool.watch_root, "rev-parse", "HEAD")


def test_a_stale_runner_holds_on_an_unreadable_config(tmp_path, monkeypatch):
    _repo, cfg, cid = _queued(tmp_path, monkeypatch)
    pool = _stale_pool(tmp_path)

    def unreadable(cfg, project):
        raise PermissionError("project.yaml: permission denied")

    monkeypatch.setattr(Q.P, "project_config", unreadable)
    Q.tick(cfg, pool=pool)
    st = S.read_state(cfg, cid)
    assert st["state"] == "QUEUED" and not st.get("park")
    held, = _records(cfg, "config_stale_hold")
    assert "permission denied" in held["error"]


def test_a_newer_head_journals_the_hold_again(tmp_path, monkeypatch):
    repo, cfg, _cid = _queued(tmp_path, monkeypatch)
    pool = _stale_pool(tmp_path)
    _break_config(repo)
    Q.tick(cfg, pool=pool)
    head = _commit(pool.watch_root, "src/nightwright/x.py", "A = 3\n", "newer still")
    Q.tick(cfg, pool=pool)
    Q.tick(cfg, pool=pool)
    assert [r["to_sha"] for r in _records(cfg, "config_stale_hold")][1:] == [head]


@pytest.mark.parametrize("fields", [
    {},                                                          # IMPLEMENTING, holds its slot
    {"slot": None},                                              # IMPLEMENTING, needs a slot
    {"state": "WAITING", "slot": None, "waiting": {"resume_to": "IMPLEMENTING"}},
])
def test_a_stale_runner_leaves_a_started_campaign_as_it_is(tmp_path, monkeypatch, fields):
    repo, cfg, cid = _queued(tmp_path, monkeypatch, [impl_done()])
    Q.tick(cfg)                                          # admit + open → IMPLEMENTING
    before = S.read_state(cfg, cid)
    assert before["state"] == "IMPLEMENTING"
    if fields:
        state = dict(before, **fields)
        if state.get("slot") is None:
            state.pop("slot", None)
        S.write_state(cfg, cid, state)
        before = S.read_state(cfg, cid)
    n = len(_events(cfg, cid, "park", "transition", "run.start"))
    pool = _stale_pool(tmp_path)
    _break_config(repo)
    for _ in range(2):
        report = Q.tick(cfg, pool=pool)
        assert report.steps == [] and report.started == []
    st = S.read_state(cfg, cid)
    for key in ("state", "park", "counters", "slot", "slot_wait", "waiting", "cost"):
        assert st.get(key) == before.get(key), key
    assert len(_events(cfg, cid, "park", "transition", "run.start")) == n
    assert len(_records(cfg, "config_stale_hold")) == 1


def test_a_held_campaign_is_not_expired_or_queued_behind_a_close(tmp_path, monkeypatch):
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    marker = {"entered_at": "2000-01-01T00:00:00+00:00"}
    _plant(cfg, cid, state="GATING", gate_exclusive=marker)
    for other in ("C-close-1", "C-close-2"):
        _clone(cfg, cid, other, state="CLOSING", gate_exclusive=None)
    pool = _stale_pool(tmp_path)
    _break_config(repo)
    report = Q.tick(cfg, pool=pool)
    assert report.steps == [] and report.started == []
    assert S.read_state(cfg, cid)["gate_exclusive"] == marker
    for other in ("C-close-1", "C-close-2"):
        assert not (S.read_state(cfg, other).get("closing") or {}).get("queued_behind")


@pytest.mark.parametrize("stale", [True, False])
def test_a_held_park_is_not_auto_resumed_or_given_up(tmp_path, monkeypatch, stale):
    from nightwright.agentic import park_apply as PA
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    cfg["agentic"]["conductor"] = {"auto": {"enabled": False}}
    park = {"reason": "gate_timeout", "detail": "x", "resume_to": "GATING",
            "auto": {"rule": "gate_timeout"}}
    _plant(cfg, cid, state="PARKED", park=park)
    seen = []
    monkeypatch.setattr(PA, "auto_apply", lambda cfg, flying=(): seen.append(set(flying)))
    pool = _stale_pool(tmp_path, "src/nightwright/x.py" if stale else None)
    _break_config(repo)
    Q.tick(cfg, pool=pool)
    assert (S.read_state(cfg, cid)["park"].get("auto") == park["auto"]) is stale
    assert seen == [{cid} if stale else set()]


@pytest.mark.parametrize("from_state,kind,want", [
    ("OPENING", "open", "QUEUED"),
    ("IMPLEMENTING", "open", "IMPLEMENTING"),
    ("CLOSING", "update", "CLOSING"),
])
def test_a_config_error_applied_while_stale_parks_nothing(tmp_path, monkeypatch, from_state,
                                                          kind, want):
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    st = _plant(cfg, cid, state=from_state, counters={"loop": 1})
    pool = _stale_pool(tmp_path)
    _break_config(repo)
    decisions = []
    monkeypatch.setattr(Q, "_record_queue_decision", lambda *a, **k: decisions.append(a))
    row = Q._apply(Q._Ctx(cfg, pool=pool), st, Q.StepResult(
        cid, Q.Step(kind), from_state, error="bogus_key", config_error=True,
        events_before=[("note", {"text": "kept", "author": "queue"})]))
    after = S.read_state(cfg, cid)
    assert after["state"] == want and row["to"] == want and row["reason"] == "config_stale"
    assert not after.get("park") and after["counters"] == st["counters"]
    assert not _events(cfg, cid, "park") and decisions == []
    assert [e["text"] for e in _events(cfg, cid, "note")][-1] == "kept"
    moved = [(e["to"], e["reason"]) for e in _events(cfg, cid, "transition")
             if e["reason"] == "config_stale"]
    assert moved == ([("QUEUED", "config_stale")] if want != from_state else [])


@pytest.mark.parametrize("error,pool_rel,detail", [
    ("bogus_key", None, "project config: bogus_key"),                  # not stale
    ("profile: unknown", "src/nightwright/x.py", "profile: unknown"),  # not a config load
])
def test_apply_still_parks_config_invalid(tmp_path, monkeypatch, error, pool_rel, detail):
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    st = _plant(cfg, cid, state="IMPLEMENTING")
    pool = _stale_pool(tmp_path, pool_rel)
    _break_config(repo)
    Q._apply(Q._Ctx(cfg, pool=pool), st, Q.StepResult(
        cid, Q.Step("open"), "IMPLEMENTING", error=error, config_error=True))
    park = S.read_state(cfg, cid)["park"]
    assert park["reason"] == "config_invalid" and park["detail"] == detail


@pytest.mark.parametrize("reviewers", [
    ["conformance_reviewer"], ["conformance_reviewer", "test_reviewer"]])
@pytest.mark.parametrize("stale", [True, False])
def test_a_review_fanout_config_error_while_stale_parks_nothing(tmp_path, monkeypatch, stale,
                                                                reviewers):
    repo, cfg, cid = _queued(tmp_path, monkeypatch, profile={"reviewers": reviewers})
    st = _plant(cfg, cid, state="REVIEWING", counters={})
    pool = _stale_pool(tmp_path, "src/nightwright/x.py" if stale else None)
    _break_config(repo)
    step = Q.Step("review", personas=tuple(reviewers))
    results = [Q.StepResult(cid, Q.Step("review", persona=p, personas=tuple(reviewers)),
                            "REVIEWING", error="bogus_key", config_error=True)
               for p in reviewers]
    row = Q._apply(Q._Ctx(cfg, pool=pool), st,
                   Q.StepResult(cid, step, "REVIEWING", reviews=results))
    after = S.read_state(cfg, cid)
    if not stale:
        assert after["park"]["reason"] == "config_invalid"
        return
    assert after["state"] == "REVIEWING" and not after.get("park")
    assert row["reason"] == "config_stale" and not after["counters"].get("review_retries")
    assert not after["counters"].get("review_retries_by_persona")
    assert not _events(cfg, cid, "park", "transition")[1:]


def test_a_held_project_does_not_delay_another(tmp_path, monkeypatch):
    repo, cfg, cid = _queued(tmp_path, monkeypatch, profile={"slots": 1})
    (tmp_path / "second").mkdir()
    other_repo = make_repo(tmp_path / "second")
    cfg["outbox_targets"] = {"other": {"repo_path": str(other_repo)}}
    repo_row = dict(S.read_state(cfg, cid)["repo"], root=str(other_repo),
                    worktree=str(tmp_path / "second" / "wt"))
    other = _clone(cfg, cid, "IDEA-901-20261228-aaaa", project="other", repo=repo_row)
    pool = _stale_pool(tmp_path)
    _break_config(repo)
    Q.tick(cfg, pool=pool)
    assert S.read_state(cfg, other)["state"] == "IMPLEMENTING"
    assert S.read_state(cfg, cid)["state"] == "QUEUED"
    report = Q.tick(cfg, pool=pool, admit=True)
    pool.wait_all()
    assert cid not in (report.blocked or {}).get("ready", [])      # it waits for no slot
    pool.end(timeout=5.0)
    assert [r["project"] for r in _records(cfg, "config_stale_hold")] == [PROJECT]


def _sentinel_setup(tmp_path, monkeypatch, stale, source=None):
    repo, cfg, _cid = _queued(tmp_path, monkeypatch)
    state = SN.state_path(cfg, PROJECT)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("{}")
    if source:
        Q.RM.on_red(cfg, PROJECT, "a" * 40, ["t::a"], source=source)
    pool = _stale_pool(tmp_path, "src/nightwright/x.py" if stale else None)
    _break_config(repo)
    return cfg, pool, Q._Ctx(cfg, pool=pool)


@pytest.mark.parametrize("stale", [True, False])
@pytest.mark.parametrize("path,source,failed", [
    ("sentinel", None, "sentinel_failed"),
    ("cadence", None, "cadence_failed"),
    ("awaited_cadence", "cadence:tui", "cadence_failed"),
    ("red_main", None, "red_main_failed"),
])
def test_a_held_project_journals_no_load_failure(tmp_path, monkeypatch, stale, path, source,
                                                 failed):
    cfg, pool, ctx = _sentinel_setup(tmp_path, monkeypatch, stale, source)
    for _ in range(2):
        if path == "sentinel":
            assert Q._sentinel_due(ctx, pool, PROJECT) is None
        elif path == "cadence":
            assert Q._cadence_scan(ctx, pool) is None
        elif path == "awaited_cadence":
            assert Q._awaited_start(ctx, pool) is None
        else:
            Q._red_main_step(ctx, pool, Q.TickReport(), own=False)
    assert len(_records(cfg, failed)) == (0 if stale else 1)
    assert len(_records(cfg, "config_stale_hold")) == (1 if stale else 0)


@pytest.mark.parametrize("case", ["unchanged_head", "docs_only", "no_reexec"])
def test_a_runner_that_is_not_stale_parks_and_recovers(tmp_path, monkeypatch, case):
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    pool = _stale_pool(tmp_path, {"unchanged_head": None, "docs_only": "docs/notes.md",
                                  "no_reexec": "src/nightwright/x.py"}[case])
    if case == "no_reexec":
        pool.watch_root = None
    fix = _break_config(repo)
    Q.tick(cfg, pool=pool)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "config_invalid"
    assert not _records(cfg, "config_stale_hold")
    fix()
    report = Q.tick(cfg, pool=pool)
    assert any(r["reason"] == "config_recovered" for r in report.steps)
    assert not S.read_state(cfg, cid)["park"]


def test_a_failed_diff_counts_as_stale(tmp_path, monkeypatch):
    from nightwright.agentic import codewatch as CW
    repo, cfg, cid = _queued(tmp_path, monkeypatch)
    pool = _stale_pool(tmp_path, "docs/notes.md")
    monkeypatch.setattr(CW, "_changed_paths", lambda *a: None)
    _break_config(repo)
    Q.tick(cfg, pool=pool)
    assert S.read_state(cfg, cid)["state"] == "QUEUED"
    assert len(_records(cfg, "config_stale_hold")) == 1


def test_a_profile_error_parks_while_stale(tmp_path, monkeypatch):
    _repo, cfg, cid = _queued(tmp_path, monkeypatch, [impl_done()])
    Q.tick(cfg)
    _plant(cfg, cid, profile="no-such-profile")
    Q.tick(cfg, pool=_stale_pool(tmp_path))
    park = S.read_state(cfg, cid)["park"]
    assert park["reason"] == "config_invalid" and park["detail"].startswith("profile: ")


def test_loop_reexecs_on_a_merge_that_adds_a_config_key_without_parking(tmp_path, monkeypatch):
    repo, cfg, cid = _queued(tmp_path, monkeypatch, [impl_done()])
    root = _code_repo(tmp_path)
    real_tick, fix, calls = Q.tick, [], []

    def tick(*a, **k):
        if not fix:                              # one merge: the new key and the code for it
            fix.append(_break_config(repo))
            _commit(root, "src/nightwright/x.py", "A = 9\n", "code")
        return real_tick(*a, **k)

    monkeypatch.setattr(Q, "tick", tick)
    monkeypatch.setattr(Q, "_EXEC", lambda *a: calls.append(a))
    Q.run(cfg, max_ticks=5, poll_interval_s=0, reexec=True, code_root=root)
    assert len(calls) == 1
    st = S.read_state(cfg, cid)
    assert st["state"] == "QUEUED" and not st.get("park")
    assert not _events(cfg, cid, "park")
    assert len(_records(cfg, "config_stale_hold")) == 1
    fix[0]()                                     # the new image can load it
    real_tick(cfg)
    assert S.read_state(cfg, cid)["state"] == "IMPLEMENTING"
