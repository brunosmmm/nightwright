"""SPEC-0866: a restart does not wait for a close's gates on a server; the next runner adopts
the job (real git repository, loopback worker). "A new runner" is a fresh `StepPool`."""
import subprocess
import threading
from types import SimpleNamespace

import pytest
import waits
from remote_support import Remote
from remote_support import _short_runtime_dir  # noqa: F401 -- autouse

import test_agentic_close_inflight as CI
from test_agentic_e2e import _git, run_cli
from nightwright.agentic import close as CL
from nightwright.agentic import gate_slots
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import restart as RS
from nightwright.agentic import store as S

pytestmark = pytest.mark.remote

INFO = {"protocol": "nw.job.v1", "features": ["async"], "git": "git version 2"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A campaign in CLOSING whose close gate runs on the loopback worker and waits."""
    d = tmp_path / "hold"
    monkeypatch.setattr(CI, "_gate_cmd", lambda _d: (
        f"ls feature*.txt >/dev/null || exit 1; echo x >> {d}/runs; "
        f"while [ -e {d}/hold-x ]; do sleep 0.05; done"))
    env = CI.Env(tmp_path, monkeypatch)
    monkeypatch.setattr(RG, "CANCEL_GRACE_S", waits.WAIT_S)
    cid = env.add()
    env.to_closing(cid)
    remote = Remote(SimpleNamespace(tmp=tmp_path, cfg=env.cfg))
    calls = tmp_path / "calls"
    ssh = tmp_path / "ssh-log"
    ssh.write_text(f'#!/bin/sh\necho "$*" >> {calls}\nexec {remote.ssh} "$@"\n')
    ssh.chmod(0o755)
    remote.register(ssh=str(ssh), info=INFO)
    (d / "runs").unlink(missing_ok=True)
    env.hold("x")
    pools = [env.pool]
    b = SimpleNamespace(env=env, cid=cid, d=d, calls=calls, pools=pools,
                        main=env.main_sha())
    yield b
    env.stop.set()
    env.release_all()
    for p in pools:
        p.shutdown()


def submits(b):
    lines = b.calls.read_text().splitlines() if b.calls.exists() else []
    return sum("worker submit" in ln or ln.endswith(" submit") for ln in lines)


def runs(b):
    f = b.d / "runs"
    return len(f.read_text().split()) if f.exists() else 0


def attach(b):
    """A tick that starts (or adopts) the close, up to its attach to the job."""
    b.env.tick()
    assert waits.until(lambda: RG.attached(b.cid) and runs(b) >= 1)


def restart(b):
    """The old runner claims the close and goes; a new pool stands for the new runner."""
    env = b.env
    fut = env.pool.flights[b.cid].tasks[0][1]
    assert env.pool.blocking_tasks() == []
    detached = env.pool.try_detach_all()
    assert [r["campaign"] for r in detached] == [b.cid]
    res = fut.result(timeout=waits.WAIT_S)
    assert res.prepared.outcome.detached
    env.pool = Q.StepPool()
    b.pools.append(env.pool)
    return res


def finish(b):
    b.env.release("x")
    b.env.tick()
    b.env.settle(b.cid)
    b.env.tick()


def record(b):
    return RJ.live_close(b.env.cfg, b.cid)


def job_gates(b):
    return [e for e in S.read_ledger(b.env.cfg, b.cid, types={"gate"})
            if e.get("event_uid")]


def notes(b):
    return " | ".join(e.get("text", "")
                      for e in S.read_ledger(b.env.cfg, b.cid, types={"note"}))


def job_state(b, job_id):
    return (RJ.read(b.env.cfg, job_id) or {}).get("state")


@pytest.mark.parametrize("restarts", [1, 2])
def test_new_runner_adopts_and_merges_once(box, restarts):
    attach(box)
    first = record(box)
    assert first["target_sha"] == box.main and first["bind"] and first["gate_defs"]
    for _ in range(restarts):
        restart(box)
        assert record(box)["job_id"] == first["job_id"]       # not cancelled
        assert box.env.main_sha() == box.main                 # nothing merged
        attach(box)
    finish(box)
    assert box.env.state(box.cid) == "MERGED", notes(box)
    assert submits(box) == 1 and runs(box) == 1
    (gate,) = job_gates(box)
    assert gate["event_uid"].startswith(first["job_id"] + ":")
    assert gate["bound"] and gate["head"] == first["head"]
    _git(box.env.repo, "merge-base", "--is-ancestor", first["head"], "main")
    assert box.env.st(box.cid)["counters"]["close_attempts"] == 1


def test_done_in_hand_after_the_claim_is_not_finished_here(box, monkeypatch):
    real = RG._attach_until_done

    def claimed_late(job, stop):
        run = real(job, stop)
        assert RG.detach_attached(box.cid)
        return run
    monkeypatch.setattr(RG, "_attach_until_done", claimed_late)
    attach(box)
    job_id = record(box)["job_id"]
    finish(box)
    st = box.env.st(box.cid)
    assert st["state"] == "CLOSING" and box.env.main_sha() == box.main
    assert not st["counters"].get("close_attempts") and job_gates(box) == []
    assert job_state(box, job_id) == "detached"
    assert [r["reason"] for r in box.env.rows(box.cid)][-1] == "detached"


def test_slot_wait_is_claimed_without_a_submit_then_adoption_waits_again(box):
    cfg = box.env.cfg
    with gate_slots.acquire(cfg, "other", pools=[("box", 1)]):
        box.env.tick()
        assert waits.until(lambda: RG.attached(box.cid))
        restart(box)
        assert submits(box) == 0 and record(box) is None
    attach(box)                                              # the job starts
    job_id = record(box)["job_id"]
    restart(box)
    with gate_slots.acquire(cfg, "other", pools=[("box", 1)]):
        box.env.tick()                                       # the adoption waits for a slot
        assert waits.until(lambda: RG.attached(box.cid))
        restart(box)
        assert job_state(box, job_id) == "detached"
    attach(box)
    finish(box)
    assert box.env.state(box.cid) == "MERGED" and submits(box) == 1


def change_base(b):
    b.env.move_main("other.txt")


def change_head(b):
    wt = b.env.st(b.cid)["repo"]["worktree"]
    CI._commit(wt, "late.txt", "late\n", "late")


@pytest.mark.parametrize("change,why", [(change_base, "the base moved"),
                                        (change_head, "the branch head changed")])
def test_changed_base_or_head_cancels_and_gates_anew(box, change, why):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    change(box)
    main = box.env.main_sha()
    box.env.tick()
    assert waits.until(lambda: submits(box) == 2 and RG.attached(box.cid))
    assert job_state(box, job_id) == "cancelled" and box.env.main_sha() == main
    finish(box)
    assert box.env.state(box.cid) == "MERGED" and why in notes(box)


def test_changed_tree_is_not_adopted(box, monkeypatch):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    monkeypatch.setattr(RG, "adoptable", lambda rec, wt: False)
    box.env.release("x")
    box.env.tick()
    box.env.settle(box.cid)
    box.env.tick()
    assert submits(box) == 2                    # a merged campaign's records are pruned
    assert f"cancelled remote job {job_id}: the worktree tree changed" in notes(box)


def adopt_after_restart(b):
    b.env.tick()
    b.env.settle(b.cid)
    b.env.tick()


def test_conflicting_base_parks_and_cancels(box):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    box.env.move_main("feature-a.txt")
    main = box.env.main_sha()
    adopt_after_restart(box)
    assert job_state(box, job_id) == "cancelled" and box.env.main_sha() == main
    assert "parked rebase_conflict" in notes(box)


def test_other_exit_before_adoption_cancels(box, monkeypatch):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    monkeypatch.setattr(CL, "spec_dod", lambda *a, **k: (False, {"name": "spec-dod",
                                                                 "tail": "no"}))
    adopt_after_restart(box)
    assert job_state(box, job_id) == "cancelled" and box.env.main_sha() == box.main
    assert "before the gates" in notes(box)


def test_error_before_adoption_cancels(box, monkeypatch):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)

    def boom(*a, **k):
        raise OSError("disk gone")
    monkeypatch.setattr(CL, "_regenerate_after_rebase", boom)
    adopt_after_restart(box)
    assert job_state(box, job_id) == "cancelled" and "disk gone" in notes(box)


def test_unreadable_worktree_defers_and_keeps_the_job(box, monkeypatch):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    with monkeypatch.context() as m:
        m.setattr(RG, "adoptable", lambda rec, wt: None)
        adopt_after_restart(box)
        st = box.env.st(box.cid)
        assert st["state"] == "CLOSING" and not st["counters"].get("close_attempts")
        assert job_state(box, job_id) in RJ.LIVE
    attach(box)
    finish(box)
    assert box.env.state(box.cid) == "MERGED" and submits(box) == 1


def test_red_base_that_arose_holds_in_finish(box, monkeypatch):
    attach(box)
    restart(box)
    seen = []
    real = CL.finish_close

    def spy(*a, **k):
        seen.append(real(*a, **k))
        return seen[-1]
    monkeypatch.setattr(CL, "finish_close", spy)
    monkeypatch.setattr(CL, "close_hold", lambda *a, **k: "red base")
    attach(box)                                  # not held before the gates: adopted
    finish(box)
    assert seen[0].held == "red base" and submits(box) == 1
    assert box.env.main_sha() == box.main and box.env.state(box.cid) == "CLOSING"


def as_merge_request(b, **merge):
    st = b.env.st(b.cid)
    st["kind"], st["merge"] = "merge", merge
    S.write_state(b.env.cfg, b.cid, st)
    return st["repo"]["worktree"]


def add_writes(b, path):
    rec = record(b)
    gates = [{**g, "writes": [path]} for g in rec["gate_defs"]]
    RJ.update(b.env.cfg, rec["job_id"], gate_defs=gates)
    return rec["job_id"]


def test_writes_left_in_our_worktree_do_not_stop_adoption(box):
    attach(box)
    job_id = add_writes(box, "gen.txt")
    restart(box)
    wt = box.env.st(box.cid)["repo"]["worktree"]
    (CI.Path(wt) / "gen.txt").write_text("left by the old run\n")
    attach(box)
    finish(box)
    assert box.env.state(box.cid) == "MERGED", notes(box)
    assert submits(box) == 1 and job_gates(box)[0]["event_uid"].startswith(job_id + ":")
    assert "gen.txt" not in _git(box.env.repo, "ls-tree", "--name-only", "main")


def test_requesters_worktree_is_never_reverted(box):
    attach(box)
    job_id = add_writes(box, "feature-a.txt")
    restart(box)
    wt = CI.Path(as_merge_request(box))
    (wt / "feature-a.txt").write_text("their edit\n")
    adopt_after_restart(box)
    assert (wt / "feature-a.txt").read_text() == "their edit\n"
    assert box.env.st(box.cid)["park"]["reason"] == "worktree_dirty"
    assert job_state(box, job_id) == "cancelled"


def test_merge_request_keeps_commits_since_request(box, monkeypatch):
    as_merge_request(box, own_worktree=True, head_at_request=box.main)
    box.env.move_main("other.txt")               # the first close really rebases
    main = box.env.main_sha()
    attach(box)
    first = record(box)
    assert first["pre_head"] != first["head"] and first["target_sha"] == main
    restart(box)
    seen = []
    real = CL.finish_close
    monkeypatch.setattr(CL, "finish_close",
                        lambda c, s, p, prepared, **k: (seen.append(prepared),
                                                        real(c, s, p, prepared, **k))[1])
    attach(box)
    finish(box)
    want = int(_git(box.env.repo, "rev-list", "--count",
                    f"{box.main}..{first['pre_head']}").strip())
    assert seen[0].pre_head == first["pre_head"] and want > 0
    assert seen[0].commits_since_request == want and submits(box) == 1


def test_restore_writes_keeps_other_paths(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    CI._commit(tmp_path, "gen.txt", "a\n", "a")
    (tmp_path / "gen.txt").write_text("changed\n")
    (tmp_path / "new.gen").write_text("new\n")
    (tmp_path / "staged.gen").write_text("staged\n")
    (tmp_path / "mine.txt").write_text("mine\n")
    subprocess.run(["git", "add", "staged.gen"], cwd=tmp_path, check=True)
    CL._restore_writes(tmp_path, [{"writes": ["gen.txt", "*.gen"]}, {}])
    assert (tmp_path / "gen.txt").read_text() == "a\n"
    assert not (tmp_path / "new.gen").exists() and not (tmp_path / "staged.gen").exists()
    assert (tmp_path / "mine.txt").read_text() == "mine\n"


def test_adopted_close_heads_its_train(box, monkeypatch):
    def st(cid, at):
        return {"id": cid, "state": "CLOSING", "repo": {"worktree": "/w", "base": "main"},
                "closing": {"entered_at": at}}
    states = [st("early", "2026-01-01T00:00:00"), st("adopted", "2026-01-02T00:00:00")]
    monkeypatch.setattr(Q, "_repo_root", lambda s: "/r")
    assert Q.close_train(states, set())["/r"] == ["early", "adopted"]
    assert Q.close_train(states, set(), adopting={"adopted"})["/r"] == ["adopted", "early"]
    monkeypatch.undo()
    attach(box)
    restart(box)
    seen = []
    real = Q.close_train
    monkeypatch.setattr(Q, "close_train",
                        lambda *a: (seen.append(a), real(*a))[1])
    attach(box)
    assert box.cid in seen[-1][3]


@pytest.mark.parametrize("how", ["stop", "sweep"])
def test_stop_leaves_the_job_adoptable(box, how):
    attach(box)
    job_id = record(box)["job_id"]
    fut = box.env.pool.flights[box.cid].tasks[0][1]
    if how == "stop":
        box.env.stop.set()
    else:
        box.env.pool.force_detach_waiting()
    res = fut.result(timeout=waits.WAIT_S)
    assert res.prepared.outcome.detached
    Q._harvest(box.env.pool, Q.TickReport())
    assert job_state(box, job_id) == "detached" and box.env.state(box.cid) == "CLOSING"
    assert not box.env.st(box.cid)["counters"].get("close_attempts")
    box.env.stop = threading.Event()
    box.env.pool = Q.StepPool()
    box.pools.append(box.env.pool)
    attach(box)
    finish(box)
    assert box.env.state(box.cid) == "MERGED" and submits(box) == 1


def test_unbound_merge_job_is_not_adopted(box):
    attach(box)
    job_id = record(box)["job_id"]
    RJ.update(box.env.cfg, job_id, bind=None)
    restart(box)
    box.env.release("x")
    adopt_after_restart(box)
    assert f"cancelled remote job {job_id}: the job is not bound" in notes(box)
    assert submits(box) == 2


def test_gone_worker_is_a_lost_job(box):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    RJ.update(box.env.cfg, job_id, worker="gone")
    box.env.release("x")
    adopt_after_restart(box)
    assert box.env.state(box.cid) == "MERGED", notes(box)
    (lost,) = S.read_ledger(box.env.cfg, box.cid, types={"worker_job_lost"})
    assert lost["job_id"] == job_id and submits(box) == 1


def test_stored_events_are_recorded_once(box, monkeypatch):
    attach(box)
    ev = ["note", {"text": "stored-event", "author": "queue"}]
    RJ.update(box.env.cfg, record(box)["job_id"], events=[ev])
    restart(box)
    monkeypatch.setattr(CL, "_regenerate_after_rebase",
                        lambda wt, regen, events, *a: events.append(tuple(ev)))
    attach(box)
    finish(box)
    assert box.env.state(box.cid) == "MERGED"
    assert notes(box).count("stored-event") == 1


def test_coordinator_close_gates_still_hold_the_restart(box):
    Remote(SimpleNamespace(tmp=box.d.parent, cfg=box.env.cfg)).register(enabled=False,
                                                                         info=INFO)
    box.env.tick()
    assert waits.until(lambda: runs(box) == 1)
    assert not RG.attached(box.cid) and box.env.pool.blocking_tasks()
    assert box.env.pool.try_detach_all() is None


def test_restart_command_does_not_park_it(box):
    st = box.env.st(box.cid)
    assert RS._parks(box.env.cfg, st)
    attach(box)
    assert not RS._parks(box.env.cfg, st)


def test_parked_keeps_the_job_and_a_stranded_one_is_cancelled(box, monkeypatch):
    attach(box)
    job_id = record(box)["job_id"]
    restart(box)
    r = run_cli(box.env.cfg, monkeypatch, ["queue", "park", box.cid, "--reason", "pause", "--yes"])
    assert r.exit_code == 0, r.output
    assert box.env.state(box.cid) == "PARKED"
    Q._settle_ended_remote_jobs(box.env.cfg, set())
    assert job_state(box, job_id) in RJ.LIVE
    RJ.create(box.env.cfg, job_id=f"{box.cid}-gate-090-a1", campaign=box.cid, worker="box",
              attempt=1, seq=90, submitted_at=0, deadline_at=0, tier="close")  # a debug run
    st = box.env.st(box.cid)
    st["state"] = "IMPLEMENTING"
    S.write_state(box.env.cfg, box.cid, st)
    Q._settle_ended_remote_jobs(box.env.cfg, set())
    assert job_state(box, job_id) == "cancelled" and "IMPLEMENTING" in notes(box)
    assert job_state(box, f"{box.cid}-gate-090-a1") in RJ.LIVE


def test_adopting_close_does_not_yield_to_an_exclusive_regate(box, monkeypatch):
    attach(box)
    restart(box)
    monkeypatch.setattr(Q, "_exclusive_held", lambda *a, **k: ["waiting-exclusive"])
    attach(box)                                  # times out if the close is deferred
    finish(box)
    assert box.env.state(box.cid) == "MERGED" and submits(box) == 1


def test_adopting_close_is_not_skipped_for_a_held_answer(box, monkeypatch):
    attach(box)
    restart(box)
    st = box.env.st(box.cid)
    st["closing"] = {**(st.get("closing") or {}), "held_for": "same-key"}
    S.write_state(box.env.cfg, box.cid, st)
    monkeypatch.setattr(CL, "hold_key", lambda *a, **k: "same-key")
    monkeypatch.setattr(CL, "close_hold", lambda *a, **k: "red base")
    assert Q._still_held(box.env.cfg, box.env.st(box.cid), {})
    attach(box)                                  # times out if the close is skipped
    assert submits(box) == 1


def test_park_of_a_followed_close_keeps_the_job_and_merges_nothing(box, monkeypatch):
    attach(box)
    job_id = record(box)["job_id"]
    r = run_cli(box.env.cfg, monkeypatch, ["queue", "park", box.cid, "--reason", "pause",
                                           "--yes"])
    assert r.exit_code == 0, r.output
    assert box.env.state(box.cid) == "PARKED" and RG.attached(box.cid)
    assert job_state(box, job_id) in RJ.LIVE
    finish(box)
    assert box.env.state(box.cid) == "PARKED" and box.env.main_sha() == box.main
    assert job_state(box, job_id) == "done"      # its gates ran to the end
    assert f"cancelled remote job {job_id}" not in notes(box) and submits(box) == 1
