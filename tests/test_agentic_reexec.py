"""SPEC-0194: the runner follows merged code (re-exec between ticks, lease handed over) and a
bad project config parks as `config_invalid`, then recovers by itself."""
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time

import waits
from test_agentic_e2e import (_git, _write, added, impl_done, make_cfg, make_repo, review,
                              run_cli, script)
from nightwright.agentic import gate_slots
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
