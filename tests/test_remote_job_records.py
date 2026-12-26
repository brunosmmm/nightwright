"""SPEC-0341: coordinator re-attach, job records and adoption after a restart. Offline: the
worker is SPEC-0338's loopback (`test_remote_gates.Remote`: a fake `ssh` running
`nw worker ssh-command` against a second data dir), registered with a cached `info` that
lists the `async` feature. The third gate blocks on a `GO` file so a test can cut in mid-job."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from nightwright.agentic import events as EV
from nightwright.agentic import gate_slots as GS
from nightwright.agentic import gates as G
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import store as S
from nightwright.agentic import workers as WK

from test_remote_gates import CID, Remote, World, _commit, _decode, _gate, _script
from test_remote_gates import _short_runtime_dir  # noqa: F401  (autouse fixture)
from waits import WAIT_S, join, until

pytestmark = pytest.mark.remote


@pytest.fixture(autouse=True)
def _outside_a_slurm_job(monkeypatch):
    """The cadence runs these on the worker box inside a Slurm job, where the worker reports
    `lease: none` (SPEC-0513) and measures on the job's cgroup; these tests pin the lease-bearing,
    non-Slurm behaviour, so they run as if outside a job (test_executor_slurm.py covers the rest)."""
    monkeypatch.delenv("SLURM_JOB_ID", raising=False)

ASYNC_INFO = {"protocol": "nw.job.v1", "features": ["async"], "git": "git version 2"}
JOB = RJ.gate_job_id(CID, 1)


def _gate_loop(go, bound_s=2 * WAIT_S):
    """The blocking gate: wait for `go`, but end when its directory is gone or after `bound_s`,
    so a gate orphaned by a dead test does not spin forever."""
    ticks = int(bound_s / 0.05)
    return (f"n=0; while [ ! -f {go} ]; do [ -d {go.parent} ] && [ $n -lt {ticks} ] || exit 1; "
            "n=$((n+1)); sleep 0.05; done; echo three")


class AW(World):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.go = tmp_path / "GO"
        self.project["gates"] = [
            _gate("g1", "echo one"), _gate("g2", "echo two"),
            _gate("g3", _gate_loop(self.go))]

    def release(self):
        self.go.write_text("go\n")


@pytest.fixture
def aw(tmp_path):
    w = AW(tmp_path)
    yield w
    w.release()                                 # never leave a blocked gate behind


@pytest.fixture
def remote(aw):
    r = Remote(aw)
    r.register(info=ASYNC_INFO)
    return r


def _ctx(w, stop=None):
    ctx = Q._Ctx(w.cfg, stop=stop)
    ctx._projects[w.state["project"]] = w.project
    return ctx


def _job_dir(r: Remote, job_id=JOB) -> Path:
    return r.wdata / "agentic" / "worker" / "jobs" / job_id


def _worker_frames(r: Remote, job_id=JOB) -> list[dict]:
    p = _job_dir(r, job_id) / "frames.jsonl"
    return [json.loads(ln) for ln in p.read_text().splitlines()] if p.is_file() else []


def _job_state(r: Remote, job_id=JOB):
    return RG.poll(r.record(), job_id)


def _rec(w, job_id=JOB):
    return RJ.read(w.cfg, job_id)


def _gate_names_frames(r):
    return [f["result"]["name"] for f in _worker_frames(r) if f["type"] == "gate"]


def _files_match_frames(w, r):
    """Every gate file equals the worker's frame payload, byte for byte."""
    expect = {}
    for f in _worker_frames(r):
        if f["type"] == "gate":
            for name, data in f["files"].items():
                expect[name] = _decode(data)
    got = {p.name: p.read_bytes() for p in w.gates_dir.iterdir()}
    assert got == expect


def _uids(w):
    return [e["event_uid"] for e in w.ledger() if "event_uid" in e]


def _gate_step(w, stop=None):
    ctx = _ctx(w, stop)
    st = S.read_state(w.cfg, CID)
    res = Q._do_gate(ctx, st)
    return ctx, st, res


def _gate_and_apply(w):
    ctx, st, res = _gate_step(w)
    row = Q._apply(ctx, st, res)
    return res, row


# ---- store.append_event's event_uid dedupe ---------------------------------------------------

def test_append_event_dedupes_event_uid_only_when_present(aw):
    a = S.append_event(aw.cfg, CID, "note", {"text": "x", "author": "t", "event_uid": "j:1"})
    b = S.append_event(aw.cfg, CID, "note", {"text": "y", "author": "t", "event_uid": "j:1"})
    assert b["seq"] == a["seq"] and len(aw.ledger(["note"])) == 1
    S.append_event(aw.cfg, CID, "note", {"text": "z", "author": "t"})
    S.append_event(aw.cfg, CID, "note", {"text": "z", "author": "t"})
    assert len(aw.ledger(["note"])) == 3
    for i in range(S.EVENT_UID_SCAN):           # pushed out of the scan window: appended again
        S.append_event(aw.cfg, CID, "note", {"text": str(i), "author": "t"})
    S.append_event(aw.cfg, CID, "note", {"text": "x", "author": "t", "event_uid": "j:1"})
    assert _uids(aw) == ["j:1", "j:1"]


def test_gate_loop_ends_when_the_test_is_gone(tmp_path):
    go = tmp_path / "w" / "GO"
    go.parent.mkdir()
    proc = subprocess.Popen(["sh", "-c", _gate_loop(go)], stdout=subprocess.DEVNULL)
    try:
        go.parent.rmdir()
        assert until(lambda: proc.poll() is not None) and proc.returncode == 1
    finally:
        proc.kill()
        proc.wait()
    go.parent.mkdir()                                       # never released: the deadline
    assert subprocess.run(["sh", "-c", _gate_loop(go, 0.1)], timeout=WAIT_S).returncode == 1
    go.write_text("go\n")
    done = subprocess.run(["sh", "-c", _gate_loop(go)], capture_output=True, text=True,
                          timeout=WAIT_S)
    assert (done.returncode, done.stdout) == (0, "three\n")


# ---- the async gate step ---------------------------------------------------------------------

def test_async_run_writes_a_record_and_one_gate_event(aw, remote):
    aw.release()
    res, row = _gate_and_apply(aw)
    run = res.gate_run
    assert run.worker == "box" and run.ok and run.seq == 1 and row["to"] == "REVIEWING"
    assert run.changed == ()                    # SPEC-0368: `_Follow._done` records it too
    rec = _rec(aw)
    assert rec["state"] == "done" and rec["seq_or_run"] == 1 and rec["attempt"] == 1
    assert rec["cursor"] == _worker_frames(remote)[-1]["n"]
    assert RJ.epoch(rec["deadline_at"]) > RJ.epoch(rec["submitted_at"])
    (ev,) = aw.ledger(["gate"])
    assert ev["event_uid"] == f"{JOB}:{rec['cursor']}" and ev["worker"] == "box"
    _files_match_frames(aw, remote)


_DROP_ATTACH_ONCE = """import os, subprocess, sys
flag, k = sys.argv[1], int(sys.argv[2])
if os.path.exists(flag):
    os.execv(sys.argv[3], sys.argv[3:])
open(flag, "w").close()
p = subprocess.Popen(sys.argv[3:], stdout=subprocess.PIPE)
for i, line in enumerate(p.stdout, 1):
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()
    if i >= k:
        os._exit(255)
os._exit(255)
"""


def test_drop_reattaches_without_duplicates(aw, remote, monkeypatch):
    """The SSH connection of `attach` is killed after 3 frames: the step backs off,
    `poll --renew`s and re-attaches after its cursor; nothing is applied twice."""
    tmp = aw.tmp
    (tmp / "dropattach.py").write_text(_DROP_ATTACH_ONCE)
    calls = tmp / "calls"
    ssh = _script(tmp / "ssh-dropattach", (
        f'echo "$*" >> {calls}\n'
        f'case "$*" in *" attach "*) exec {sys.executable} {tmp / "dropattach.py"} '
        f'{tmp / "dropped"} 3 {remote.ssh} "$@";; esac\n'
        f'exec {remote.ssh} "$@"'))
    remote.register(ssh=ssh, info=ASYNC_INFO)
    slept = []
    monkeypatch.setattr(RG, "_sleep", lambda s, stop: slept.append(s) or False)
    aw.release()
    res, row = _gate_and_apply(aw)
    assert res.gate_run.ok and res.gate_run.worker == "box" and row["to"] == "REVIEWING"
    assert slept == [RG.BACKOFF_START_S]
    lines = calls.read_text().splitlines()
    attaches = [ln for ln in lines if " attach " in ln]
    assert len(attaches) == 2 and attaches[1].endswith("--from 3")
    assert any(" poll " in ln and ln.endswith("--renew") for ln in lines)
    assert len(aw.ledger(["gate"])) == 1 and len(set(_uids(aw))) == len(_uids(aw))
    assert [r.name for r in res.gate_run.results] == ["g1", "g2", "g3"]
    _files_match_frames(aw, remote)


_CUT_MID_FRAME = """import json, os, subprocess, sys
flag = sys.argv[1]
if os.path.exists(flag):
    os.execv(sys.argv[2], sys.argv[2:])
open(flag, "w").close()
p = subprocess.Popen(sys.argv[2:], stdout=subprocess.PIPE)
for line in p.stdout:
    frame = json.loads(line)
    if frame["type"] == "gate" and frame["result"]["name"] == "g2":
        sys.stdout.buffer.write(line[:len(line) // 2])      # SSH dies mid-frame
        sys.stdout.buffer.flush()
        os._exit(255)
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()
os._exit(255)
"""


def test_drop_mid_frame_reattaches(aw, remote, monkeypatch):
    """The connection dies partway through a large `gate` frame line: the cut-off bytes at
    EOF are a dropped connection, not a protocol failure. The step re-attaches after the last
    whole frame; no `worker_failed`, no local run."""
    tmp = aw.tmp
    aw.project["gates"][1] = _gate("g2", "head -c 300000 /dev/urandom | base64")
    (tmp / "cutframe.py").write_text(_CUT_MID_FRAME)
    calls = tmp / "calls"
    ssh = _script(tmp / "ssh-cutframe", (
        f'echo "$*" >> {calls}\n'
        f'case "$*" in *" attach "*) exec {sys.executable} {tmp / "cutframe.py"} '
        f'{tmp / "cut"} {remote.ssh} "$@";; esac\n'
        f'exec {remote.ssh} "$@"'))
    remote.register(ssh=ssh, info=ASYNC_INFO)
    slept = []
    monkeypatch.setattr(RG, "_sleep", lambda s, stop: slept.append(s) or False)
    aw.release()
    res, row = _gate_and_apply(aw)
    assert res.gate_run.ok and res.gate_run.worker == "box" and row["to"] == "REVIEWING"
    assert slept == [RG.BACKOFF_START_S]
    g1 = next(f["n"] for f in _worker_frames(remote)
              if f["type"] == "gate" and f["result"]["name"] == "g1")
    g2 = next(f for f in _worker_frames(remote)
              if f["type"] == "gate" and f["result"]["name"] == "g2")
    assert len(json.dumps(g2)) > 300000                     # several pipe / channel writes
    attaches = [ln for ln in calls.read_text().splitlines() if " attach " in ln]
    assert len(attaches) == 2 and attaches[1].endswith(f"--from {g1}")
    assert not aw.ledger(["worker_failed"]) and not aw.ledger(["worker_job_lost"])
    assert len(aw.ledger(["gate"])) == 1 and len(set(_uids(aw))) == len(_uids(aw))
    assert [r.name for r in res.gate_run.results] == ["g1", "g2", "g3"]
    assert _rec(aw)["state"] == "done"
    _files_match_frames(aw, remote)


_STEP = """import json, sys
sys.path.insert(0, {tests!r})
from nightwright.agentic import queue as Q, store as S
cfg, project = json.loads(sys.argv[1]), json.loads(sys.argv[2])
ctx = Q._Ctx(cfg)
ctx._projects[project["project"]] = project
Q._do_gate(ctx, S.read_state(cfg, {cid!r}))
"""


def _step_subprocess(w):
    script = w.tmp / "step.py"
    script.write_text(_STEP.format(tests=str(Path(__file__).parent), cid=CID))
    return subprocess.Popen([sys.executable, str(script), json.dumps(w.cfg),
                             json.dumps(w.project)], start_new_session=True)


def _kill(proc):
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def test_restart_adopts_the_job_under_its_seq(aw, remote):
    proc = _step_subprocess(aw)
    try:
        assert until(lambda: (_rec(aw) or {}).get("state") in ("submitted", "attached")
                     and _gate_names_frames(remote) == ["g1", "g2"]
                     and (aw.gates_dir / "001-g2.log").is_file())
    finally:
        _kill(proc)
    assert _rec(aw)["state"] in RJ.LIVE
    aw.release()
    res, row = _gate_and_apply(aw)
    run = res.gate_run
    assert run.ok and run.worker == "box" and run.job_id == JOB
    (ev,) = aw.ledger(["gate"])
    assert ev["gate_seq"] == _rec(aw)["seq_or_run"] == 1
    assert not list(aw.gates_dir.glob("002-*"))
    assert _rec(aw)["state"] == "done"
    assert [p.name for p in _job_dir(remote).parent.iterdir()] == [JOB]    # nothing re-ran
    jobs = subprocess.run([sys.executable, "-m", "nightwright", "worker", "jobs", "--json"],
                          capture_output=True, text=True, check=True,
                          env={**os.environ, "NW_DATA_DIR": str(remote.wdata),
                               "NW_CONFIG_DIR": str(aw.tmp / "wcfgdir")}).stdout
    assert JOB in jobs and '"done"' in jobs
    # adoption replay: the frames applied before the kill are in the adopted GateRun
    assert [r.name for r in run.results] == ["g1", "g2", "g3"]
    assert len(set(_uids(aw))) == len(_uids(aw))
    _files_match_frames(aw, remote)


def test_restart_before_apply_writes_one_gate_event(aw, remote):
    """The step read `done` and returned, and the runner died before `_apply`: the record
    stays live; the next tick replays the job and writes exactly one `gate` event."""
    aw.release()
    _ctx_, _st, res = _gate_step(aw)            # no `_apply`: the crash between the two
    assert res.gate_run.ok and _rec(aw)["state"] in RJ.LIVE
    assert not aw.ledger(["gate"])
    res2, row = _gate_and_apply(aw)
    assert res2.gate_run.ok and row["to"] == "REVIEWING"
    (ev,) = aw.ledger(["gate"])
    assert ev["event_uid"] == res.gate_run.event_uid == res2.gate_run.event_uid
    assert _rec(aw)["state"] == "done"
    # the same payload applied again (a duplicate replay) is dropped by its event_uid
    S.append_event(aw.cfg, CID, "gate", {**ev, "seq": None})
    assert len(aw.ledger(["gate"])) == 1


def _kill_job_process(r: Remote):
    proc = json.loads((_job_dir(r) / "proc.json").read_text())
    os.kill(proc["pid"], signal.SIGKILL)


def test_lost_job_gives_up_and_runs_locally(aw, remote):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", _gate_step(aw)), daemon=True)
    t.start()
    assert until(lambda: (_job_dir(remote) / "proc.json").is_file()
                 and _gate_names_frames(remote) == ["g1", "g2"])
    _kill_job_process(remote)
    aw.release()
    join(t)
    _ctx_, _st, res = out["r"]
    assert res.gate_run.worker is None and res.gate_run.ok        # the local run
    (lost,) = aw.ledger(["worker_job_lost"])
    assert lost["reason"] == "lost" and lost["job_id"] == JOB and lost["attempt"] == 1
    assert _rec(aw)["state"] == "local"
    EV.sync(aw.cfg)
    stream = [json.loads(ln) for ln in EV.events_path(aw.cfg).read_text().splitlines()]
    (sev,) = [e for e in stream if e.get("type") == "worker_job_lost"]
    assert sev["campaign"] == CID and sev["data"]["reason"] == "lost"


def test_unreachable_backs_off_and_gives_up(aw, remote, monkeypatch):
    calls = aw.tmp / "calls"
    ssh = _script(aw.tmp / "ssh-down", (
        f'echo "$*" >> {calls}\n'
        f'case "$*" in *" attach "*|*" poll "*|*" cancel "*) exit 255;; esac\n'
        f'exec {remote.ssh} "$@"'))
    remote.register(ssh=ssh, info=ASYNC_INFO)
    clock = [RG._now()]
    slept = []

    def fake_sleep(s, stop):
        slept.append(s)
        clock[0] += s
        return False
    monkeypatch.setattr(RG, "_now", lambda: clock[0])
    monkeypatch.setattr(RG, "_sleep", fake_sleep)
    aw.release()
    _ctx_, _st, res = _gate_step(aw)
    assert slept == [2, 4, 8, 16, 32, 60, 60, 60, 60]            # 302 s > worker_ttl_s 300
    lines = calls.read_text().splitlines()
    assert len([ln for ln in lines if " attach " in ln]) == 1
    polls = [ln for ln in lines if " poll " in ln]
    assert len(polls) == len(slept) and all(ln.endswith("--renew") for ln in polls)
    (lost,) = aw.ledger(["worker_job_lost"])
    assert lost["reason"] == "unreachable"
    assert res.gate_run.worker is None and res.gate_run.ok
    assert WK.in_cooldown(remote.record())


def _detached(aw, how):
    """A gate step cut mid-job by a runner exit: `stop` (a signal / `ctx.stop`, with the gates'
    sticky stop SPEC-0229 sets) or `code_changed` (SPEC-0231: the pool detaches every
    detachable task so the runner can exec). Returns the step's result."""
    stop = threading.Event()
    ctx = _ctx(aw, stop)
    st = S.read_state(aw.cfg, CID)
    pool = Q.StepPool()
    fut = pool.submit(Q._do_gate, ctx, st)
    pool.flights[CID] = Q._Flight(st, ctx, tasks=[(Q.Step("gate"), fut, None)])
    try:
        assert until(lambda: _gate_names_frames(remote_of(aw)) == ["g1", "g2"]
                     and (aw.gates_dir / "001-g2.log").is_file())       # applied here too
        if how == "stop":
            G.terminate_all()
            stop.set()
        else:
            assert until(lambda: RG.attached(CID))
            assert pool.try_detach_all() == [{"campaign": CID, "run_ids": []}]
            assert not pool.flights
        res = fut.result(timeout=60)
    finally:
        pool.end(timeout=5.0)
    return ctx, st, res


def test_code_change_waits_for_a_submit_but_not_an_attach(aw, remote, monkeypatch):
    """Before the job is submitted the gate step is in-process work the exec must wait for."""
    gate = threading.Event()
    real = RG._submit

    def slow_submit(*a, **k):
        gate.wait(30)
        return real(*a, **k)
    monkeypatch.setattr(RG, "_submit", slow_submit)
    ctx = _ctx(aw)
    st = S.read_state(aw.cfg, CID)
    pool = Q.StepPool()
    fut = pool.submit(Q._do_gate, ctx, st)
    pool.flights[CID] = Q._Flight(st, ctx, tasks=[(Q.Step("gate"), fut, None)])
    try:
        assert pool.try_detach_all() is None
        gate.set()
        assert until(lambda: RG.attached(CID))
        assert pool.try_detach_all() is not None
        assert fut.result(timeout=60).gate_run.interrupted
    finally:
        aw.release()
        pool.end(timeout=5.0)
    assert _rec(aw)["state"] == "detached"


def remote_of(aw):
    return aw._remote


@pytest.mark.parametrize("how", ["stop", "code_changed"])
def test_runner_exit_detaches_and_next_runner_adopts(aw, remote, how):
    aw._remote = remote
    ctx, st, res = _detached(aw, how)
    assert res.gate_run.interrupted and res.gate_run.job_id == JOB
    if how == "stop":                           # a code-change exit never applies the step
        row = Q._apply(ctx, st, res)
        assert row["reason"] == "interrupted"
    assert not aw.ledger(["gate"])
    assert _rec(aw)["state"] == "detached"
    assert _job_state(remote) == "running"                        # not cancelled
    G.reset()                                   # the next runner
    aw.release()
    res2, row2 = _gate_and_apply(aw)
    assert res2.gate_run.ok and res2.gate_run.worker == "box" and row2["to"] == "REVIEWING"
    assert [r.name for r in res2.gate_run.results] == ["g1", "g2", "g3"]
    assert len(aw.ledger(["gate"])) == 1 and _rec(aw)["state"] == "done"
    assert not aw.ledger(["worker_job_lost"]) and not aw.ledger(["worker_failed"])


def _in_thread(fn):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", fn()), daemon=True)
    t.start()
    return t, out


def test_deadline_gives_up(aw, remote):
    """The job is still running (g3 blocks) when adoption finds its `deadline_at` passed."""
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    RJ.update(aw.cfg, JOB, deadline_at=RJ.iso(RG._now() - 1))
    G.reset()
    t, out = _in_thread(lambda: _gate_and_apply(aw))
    assert until(lambda: aw.ledger(["worker_job_lost"]))
    aw.release()                                # the local fallback runs g3 too
    join(t)
    res2, _row = out["r"]
    (lost,) = aw.ledger(["worker_job_lost"])
    assert lost["reason"] == "deadline" and res2.gate_run.worker is None
    assert _rec(aw)["state"] == "local" and not WK.in_cooldown(remote.record())


def test_late_adoption_of_a_finished_job_replays_it(aw, remote):
    """The runner was down past `deadline_at`, but the worker finished the job: its results
    are replayed, not thrown away."""
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()
    aw.release()
    assert until(lambda: _job_state(remote) == "done")
    RJ.update(aw.cfg, JOB, deadline_at=RJ.iso(RG._now() - 3600))
    res2, row = _gate_and_apply(aw)
    assert res2.gate_run.worker == "box" and res2.gate_run.ok and row["to"] == "REVIEWING"
    assert [r.name for r in res2.gate_run.results] == ["g1", "g2", "g3"]
    assert not aw.ledger(["worker_job_lost"]) and _rec(aw)["state"] == "done"


@pytest.mark.parametrize("ending", ["done", "lost"])
def test_slot_wait_renews_the_lease_and_ends_on_done_or_lost(aw, remote, ending,
                                                             monkeypatch):
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()
    calls = aw.tmp / "calls"
    ssh = _script(aw.tmp / "ssh-log", f'echo "$(date +%s.%N) $*" >> {calls}\n'
                                      f'exec {remote.ssh} "$@"')
    remote.register(ssh=ssh, info=ASYNC_INFO)
    aw.cfg.setdefault("agentic", {})["workers"] = {"job_lease_s": 1.5}    # a poll every 0.5 s
    polled, real_poll = [], RG.poll
    monkeypatch.setattr(RG, "poll", lambda *a, **k: polled.append(time.monotonic())
                        or real_poll(*a, **k))
    with GS.acquire(aw.cfg, "someone-else", pools=[("box", 1)]) as held:
        assert held.pool == "box"
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", _gate_and_apply(aw)),
                             daemon=True)
        t.start()
        assert until(lambda: len(polled) >= 3)
        if ending == "done":
            aw.release()
        else:
            _kill_job_process(remote)
            aw.release()                        # the local fallback runs g3 too
        join(t)                                 # ends while the slot is still held
    res2, _row = out["r"]
    # the watcher computes its next poll after the previous one returned: never sooner than
    # job_lease_s / 3 (the in-process clock, not the shell's process start)
    gaps = [b - a for a, b in zip(polled, polled[1:])]
    assert all(g >= 0.5 for g in gaps[:2]), gaps
    assert all(" poll " not in ln or ln.endswith("--renew")
               for ln in calls.read_text().splitlines())
    if ending == "done":
        assert res2.gate_run.worker == "box" and res2.gate_run.ok
        assert _rec(aw)["state"] == "done" and not aw.ledger(["worker_job_lost"])
    else:
        (lost,) = aw.ledger(["worker_job_lost"])
        assert lost["reason"] == "lost" and res2.gate_run.worker is None


@pytest.mark.parametrize("how", ["abandon", "park"])
def test_abandon_and_park_cancel_the_job(aw, remote, how):
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()
    assert _job_state(remote) == "running"
    if how == "park":
        Q.apply_park(aw.cfg, Q.plan_park(aw.cfg, CID, "testing"))
    else:                                       # parked without a cancel (a deferred park)
        st = S.read_state(aw.cfg, CID)
        st["state"] = "PARKED"
        st["park"] = {"reason": "human", "detail": "t", "resume_to": "GATING"}
        S.write_state(aw.cfg, CID, st)
        assert RJ.live(aw.cfg, CID)
        Q.apply_abandon(aw.cfg, {"campaign": CID, "by": "human"})
        assert S.read_state(aw.cfg, CID)["state"] == "ABANDONED"
    assert _rec(aw)["state"] == "cancelled"
    assert until(lambda: _job_state(remote) == "done")
    done = [f for f in _worker_frames(remote) if f["type"] == "done"]
    assert done and done[-1].get("interrupted") is True
    pid = json.loads((_job_dir(remote) / "proc.json").read_text())["pid"]
    assert until(lambda: not Path(f"/proc/{pid}").exists()
                 or "Z" in Path(f"/proc/{pid}/stat").read_text().split()[2])


# ---- jobs the loop must not adopt (review round 1) ------------------------------------------

def test_close_regate_job_is_never_adopted_by_the_next_gate_step(aw, remote):
    """A close re-gate (tier `close`) on an async worker: `settle_job` closes its record, and
    even one a crash left live is ignored by `live_gate`. The next GATING runs a fresh job under
    a new seq and gets its own results, not the close run's."""
    aw.release()
    st = S.read_state(aw.cfg, CID)
    run = G.run_all(aw.project, st, aw.cfg, seq=G.next_gate_seq(aw.cfg, CID), tier="close")
    assert run.worker == "box" and run.job_id == JOB and run.event_uid
    rec = _rec(aw)
    assert rec["tier"] == "close" and rec["state"] in RJ.LIVE      # a crash before settling
    assert RJ.live_gate(aw.cfg, CID) is None
    assert G.job_payload(run)["event_uid"] == run.event_uid
    res, _row = _gate_and_apply(aw)
    assert res.gate_run.seq == 2 and res.gate_run.job_id == RJ.gate_job_id(CID, 2)
    assert res.gate_run.worker == "box" and res.gate_run.ok
    (ev,) = aw.ledger(["gate"])
    assert ev["gate_seq"] == 2 and ev["event_uid"].startswith(RJ.gate_job_id(CID, 2))
    assert _rec(aw)["state"] in RJ.LIVE                            # untouched by the loop
    assert not aw.ledger(["worker_failed"]) and not aw.ledger(["worker_job_lost"])
    G.settle_job(aw.cfg, CID, run)                                 # what the close step does
    assert _rec(aw)["state"] == "done"


def test_adoption_after_head_moved_cancels_the_old_job(aw, remote):
    """A detached job whose worktree got a new commit since its submit is cancelled, not
    adopted: the gate runs a new job under a new seq, for the current HEAD."""
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()
    rec = _rec(aw)
    assert rec["state"] in RJ.LIVE and rec["head"] == aw.head and rec["tier"] == "loop"
    head = _commit(aw.repo, "c.txt", "c\n")
    aw.release()
    res2, _row = _gate_and_apply(aw)
    run = res2.gate_run
    assert _rec(aw)["state"] == "cancelled"
    assert run.seq == 2 and run.job_id == RJ.gate_job_id(CID, 2) and run.worker == "box"
    assert _rec(aw, RJ.gate_job_id(CID, 2))["head"] == head
    assert _rec(aw, RJ.gate_job_id(CID, 2))["state"] == "done"
    (ev,) = aw.ledger(["gate"])
    assert ev["gate_seq"] == 2
    assert any("submitted for another commit" in n["text"] for n in aw.ledger(["note"]))
    assert not aw.ledger(["worker_failed"]) and not aw.ledger(["worker_job_lost"])


def test_same_head_still_adopts(aw, remote):
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()
    assert RG.adoptable(_rec(aw), aw.repo)
    (aw.repo / "a.txt").write_text("dirty\n")                      # another tree under test
    assert not RG.adoptable(_rec(aw), aw.repo)
    (aw.repo / "a.txt").write_text("a\n")
    assert RG.adoptable(_rec(aw), aw.repo)
    assert not RG.adoptable({**_rec(aw), "tree": None}, aw.repo)


def test_park_before_the_first_frame_then_resume_uses_a_new_seq(aw, remote):
    """A park lands before any gate frame (no `gates/001-*` file): the next gate step
    allocates past the cancelled record's seq, so it never resubmits a job id the worker
    still holds, and runs remotely with no `worker_failed` and no cooldown."""
    go = aw.tmp / "GO1"
    aw.project["gates"][0] = _gate("g1", f"while [ ! -f {go} ]; do sleep 0.05; done; echo one")
    stop = threading.Event()
    ctx = _ctx(aw, stop)
    st = S.read_state(aw.cfg, CID)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("res", Q._do_gate(ctx, st)), daemon=True)
    t.start()
    try:
        assert until(lambda: RG.attached(CID) and _job_state(remote) == "running")
        G.terminate_all()
        stop.set()
        join(t)
    finally:
        go.write_text("go\n")
    Q._apply(ctx, st, out["res"])
    G.reset()
    assert not list(aw.gates_dir.glob("001-*")) and _rec(aw)["state"] in RJ.LIVE
    Q.apply_park(aw.cfg, Q.plan_park(aw.cfg, CID, "testing"))
    assert _rec(aw)["state"] == "cancelled"
    assert G.next_gate_seq(aw.cfg, CID) == 2
    st = S.read_state(aw.cfg, CID)                                  # resume
    st["state"], st["park"] = "GATING", None
    S.write_state(aw.cfg, CID, st)
    aw.release()
    res, _row = _gate_and_apply(aw)
    run = res.gate_run
    assert run.seq == 2 and run.worker == "box" and run.ok
    assert run.job_id == RJ.gate_job_id(CID, 2) and _rec(aw, run.job_id)["state"] == "done"
    assert not aw.ledger(["worker_failed"]) and not WK.in_cooldown(remote.record())


def test_watcher_poll_refreshes_last_seen(aw, remote):
    """While adoption waits for a slot, a successful poll refreshes `last_seen_at`: an old one
    (a restart long after the last frame) cannot cause an instant `unreachable` give-up."""
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()
    stale = RJ.iso(RG._now() - 10 * RJ.DEFAULT_WORKER_TTL_S)
    RJ.update(aw.cfg, JOB, last_seen_at=stale)
    aw.cfg.setdefault("agentic", {})["workers"] = {"job_lease_s": 0.6}
    with GS.acquire(aw.cfg, "someone-else", pools=[("box", 1)]):
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", _gate_and_apply(aw)),
                             daemon=True)
        t.start()
        assert until(lambda: _rec(aw)["last_seen_at"] != stale)
    aw.release()
    join(t)
    assert out["r"][0].gate_run.worker == "box" and not aw.ledger(["worker_job_lost"])


# ---- old workers -----------------------------------------------------------------------------

@pytest.mark.parametrize("info", [None, {"protocol": "nw.job.v1", "git": "git"}])
def test_a_worker_without_async_is_sent_nothing_and_the_gate_runs_locally(aw, info):
    """SPEC-0520: no cooldown, and the run records why."""
    r = Remote(aw)
    calls = aw.tmp / "calls"
    r.register(ssh=_script(aw.tmp / "ssh-log", f'echo "$*" >> {calls}\nexec {r.ssh} "$@"'),
               info=info)
    aw.release()
    res, _row = _gate_and_apply(aw)
    run = res.gate_run
    assert run.worker is None and run.ok and run.job_id is None
    assert "nw workers check box" in run.placement["detail"]
    (ev,) = S.read_ledger(aw.cfg, CID, types=["worker_failed"])
    assert ev["stage"] == "registry" and ev["cooldown"] is False
    assert r.record()["cooldown_until"] is None
    assert not calls.exists()                                   # not one SSH call
    assert not (r.wdata / "agentic" / "worker" / "jobs").exists()
    assert not RJ.jobs_dir(aw.cfg).is_dir() or not list(RJ.jobs_dir(aw.cfg).glob("*.json"))


def test_check_warns_without_async_and_caches_info(aw, monkeypatch):
    r = Remote(aw)
    r.register()
    res = WK.check(aw.cfg, r.record())
    assert res["ok"]
    assert not any("async" in w for w in res["warnings"])      # this checkout's worker has it
    assert RJ.has_async(r.record())                             # cached by the check

    import nightwright.agentic.worker as W
    info = W.info(aw.cfg)
    info.pop("features", None)
    out = {"name": "box", "ok": False, "errors": [], "warnings": [], "info": None}
    real_run = subprocess.run       # SPEC-0367: the local build id still runs `git ls-files`
    monkeypatch.setattr(WK.subprocess, "run", lambda *a, **k: (
        real_run(*a, **k) if a and list(a[0][:1]) == ["git"]
        else subprocess.CompletedProcess(a[0], 0, json.dumps(info), "")))
    WK._check(aw.cfg, WK.normalize(aw.cfg, r.record()), out)
    assert any("lacks the `async` feature" in w for w in out["warnings"])


# ---- review round 2 --------------------------------------------------------------------------

def _logging_ssh(aw, remote):
    """Re-register the worker behind an `ssh` that logs every call to `calls`."""
    calls = aw.tmp / "calls"
    ssh = _script(aw.tmp / "ssh-log", f'echo "$*" >> {calls}\nexec {remote.ssh} "$@"')
    remote.register(ssh=ssh, info=ASYNC_INFO)
    return calls


def _detach_and_reset(aw, remote):
    aw._remote = remote
    ctx, st, res = _detached(aw, "stop")
    Q._apply(ctx, st, res)
    G.reset()


def test_recorded_job_failure_cancels_and_goes_local(aw, remote, monkeypatch):
    """A recorded job that fails another way (here a protocol error on its g2 frame) takes
    SPEC-0338's `worker_failed` path: the job is cancelled on the worker, the record goes
    `local` (never adopted again) and the gates run locally."""
    calls = _logging_ssh(aw, remote)
    real = RG._take_gate

    def bad_g2(frame, *a, **k):
        if frame["result"]["name"] == "g2":
            raise RG.RemoteFailure("protocol", "a bad g2 frame")
        return real(frame, *a, **k)
    monkeypatch.setattr(RG, "_take_gate", bad_g2)
    real_cancel, at_cancel = RG._cancel, []

    def cancel(worker, job_id):                 # the record is final before the slow cancel
        at_cancel.append((_rec(aw)["state"], sorted(p.name for p in aw.gates_dir.glob("001-*"))))
        real_cancel(worker, job_id)
    monkeypatch.setattr(RG, "_cancel", cancel)
    t, out = _in_thread(lambda: _gate_and_apply(aw))
    assert until(lambda: (_rec(aw) or {}).get("state") == "local")
    assert until(lambda: _job_state(remote) == "done")     # cancelled while g3 still blocked
    assert at_cancel == [("local", [])]
    assert [f for f in _worker_frames(remote) if f["type"] == "done"][-1]["interrupted"] is True
    aw.release()
    join(t)
    res, _row = out["r"]
    assert res.gate_run.worker is None and res.gate_run.ok                  # the local run
    (failed,) = aw.ledger(["worker_failed"])
    assert failed["stage"] == "protocol" and failed["job_id"] == JOB
    assert any(" cancel " in ln for ln in calls.read_text().splitlines())
    assert RJ.live_gate(aw.cfg, CID) is None and not aw.ledger(["worker_job_lost"])


def test_submit_failure_after_accept_still_has_a_record(aw, remote, monkeypatch):
    """The worker accepted the job but its reply was lost: the record written before the
    submit lets the step cancel the job instead of leaving an orphan."""
    calls = _logging_ssh(aw, remote)
    real = RG._submit

    def lost_reply(*a, **k):
        assert _rec(aw)["state"] == "submitted"         # the record is there before the upload
        real(*a, **k)
        raise RG.RemoteFailure("upload", "no reply")
    monkeypatch.setattr(RG, "_submit", lost_reply)
    t, out = _in_thread(lambda: _gate_and_apply(aw))
    assert until(lambda: (_rec(aw) or {}).get("state") == "local")
    assert until(lambda: any(" cancel " in ln for ln in calls.read_text().splitlines()))
    assert until(lambda: _job_state(remote) == "done")
    aw.release()
    join(t)
    assert out["r"][0].gate_run.worker is None
    (failed,) = aw.ledger(["worker_failed"])
    assert failed["stage"] == "upload" and failed["job_id"] == JOB


def test_cancel_while_attached_wins(aw, remote):
    """An abandon's cancel lands while the step is attached: the worker's `done` with
    `interrupted: true` comes back as an interrupted run (no fallback), and the step's own
    record writes never turn `cancelled` back into a live state."""
    t, out = _in_thread(lambda: _gate_step(aw))
    assert until(lambda: RG.attached(CID) and _gate_names_frames(remote) == ["g1", "g2"])
    assert RG.cancel_campaign(aw.cfg, CID) == [JOB]
    join(t)
    ctx, st, res = out["r"]
    assert res.gate_run.interrupted and res.gate_run.worker == "box"
    assert _rec(aw)["state"] == "cancelled"
    assert not aw.ledger(["worker_failed"]) and not aw.ledger(["worker_job_lost"])
    RJ.mark_done(aw.cfg, JOB)                   # what `_apply` would do with a `gate` event
    assert _rec(aw)["state"] == "cancelled"
    assert RJ.update(aw.cfg, JOB, state="attached")["state"] == "cancelled"
    assert RJ.update(aw.cfg, JOB, state="local")["state"] == "cancelled"


def test_cancel_during_backoff_is_not_overwritten(aw, remote, monkeypatch):
    """An abandon whose own SSH calls fail marks the record `cancelled` while the step backs
    off: the step stops there, with no give-up, no cooldown and no local run."""
    ssh = _script(aw.tmp / "ssh-down", (
        f'case "$*" in *" attach "*|*" poll "*|*" cancel "*) exit 255;; esac\n'
        f'exec {remote.ssh} "$@"'))
    remote.register(ssh=ssh, info=ASYNC_INFO)
    clock = [RG._now()]
    slept = []

    def fake_sleep(s, stop):
        slept.append(s)
        clock[0] += s
        if len(slept) == 2:
            assert RG.cancel_campaign(aw.cfg, CID) == [JOB]
        return False
    monkeypatch.setattr(RG, "_now", lambda: clock[0])
    monkeypatch.setattr(RG, "_sleep", fake_sleep)
    _ctx_, _st, res = _gate_step(aw)
    assert slept == [2, 4] and res.gate_run.interrupted and res.gate_run.worker == "box"
    assert _rec(aw)["state"] == "cancelled"
    assert not aw.ledger(["worker_job_lost"]) and not aw.ledger(["worker_failed"])
    assert not WK.in_cooldown(remote.record())
    # a give-up racing in later leaves the cancel alone too
    out = RG._give_up(aw.cfg, CID, remote.record(), _rec(aw), 1, "unreachable")
    assert out.run.interrupted and _rec(aw)["state"] == "cancelled"
    assert not aw.ledger(["worker_job_lost"])


@pytest.mark.parametrize("cut", [False, True])
def test_run_and_log_on_an_async_worker_settles_its_record(aw, remote, cut):
    """`nw queue gates` (`run_and_log`): the `gate` event carries the job's `event_uid` and the
    record goes final, so the loop never adopts a debug run; a Ctrl-C cancels its job."""
    st = S.read_state(aw.cfg, CID)
    if not cut:
        aw.release()
        run = G.run_and_log(aw.cfg, st, aw.project, by="human")
        (ev,) = aw.ledger(["gate"])
        assert run.worker == "box" and ev["event_uid"] == run.event_uid
        assert _rec(aw)["state"] == "done"
    else:
        t, out = _in_thread(lambda: G.run_and_log(aw.cfg, st, aw.project, by="human"))
        try:
            assert until(lambda: RG.attached(CID) and _gate_names_frames(remote) == ["g1", "g2"])
            G.terminate_all()                   # what the CLI's Ctrl-C handler does
            join(t)
        finally:
            G.reset()
        assert out["r"].interrupted
        assert _rec(aw)["state"] == "cancelled"
        assert until(lambda: _job_state(remote) == "done")
        assert [f for f in _worker_frames(remote) if f["type"] == "done"][-1]["interrupted"]
    assert RJ.live_gate(aw.cfg, CID) is None and not RJ.live(aw.cfg, CID)


@pytest.mark.parametrize("end", ["ABANDONED", "MERGED"])
def test_tick_cancels_and_prunes_records_of_an_ended_campaign(aw, remote, end):
    """A live record whose campaign ended without its cancel (a state written directly, a
    crash) is cancelled on the next tick; the tick after removes it. A live campaign's
    records are left alone."""
    _detach_and_reset(aw, remote)
    other = RJ.create(aw.cfg, job_id=RJ.gate_job_id("OTHER-1", 1), campaign="OTHER-1",
                      worker="box", attempt=1, seq=1, submitted_at=RG._now(),
                      deadline_at=RG._now() + 60, tier="loop")
    st = S.read_state(aw.cfg, CID)
    st["state"] = end
    S.write_state(aw.cfg, CID, st)
    Q._settle_ended_remote_jobs(aw.cfg, {"FLYING-1"})
    assert _rec(aw)["state"] == "cancelled"
    assert _rec(aw, other["job_id"])["state"] == "cancelled"  # no campaign dir: gone, so ended
    assert until(lambda: _job_state(remote) == "done")
    assert any(f"cancelled remote job {JOB}" in n["text"] for n in aw.ledger(["note"]))
    Q._settle_ended_remote_jobs(aw.cfg, set())
    assert _rec(aw) is None and _rec(aw, other["job_id"]) is None
    assert RJ.campaigns(aw.cfg) == set()


def test_tick_leaves_a_gating_campaigns_record_alone(aw, remote):
    _detach_and_reset(aw, remote)
    Q._settle_ended_remote_jobs(aw.cfg, set())
    assert _rec(aw)["state"] == "detached" and _job_state(remote) == "running"


def test_unregistered_worker_gives_up_without_a_cancel(aw, remote):
    _detach_and_reset(aw, remote)
    worker = remote.record()
    WK.path(aw.cfg).write_text(json.dumps({"schema": WK.SCHEMA, "workers": []}))
    aw.release()
    res, _row = _gate_and_apply(aw)
    (lost,) = aw.ledger(["worker_job_lost"])
    assert lost["reason"] == "unreachable" and res.gate_run.worker is None and res.gate_run.ok
    assert _rec(aw)["state"] == "local"
    assert until(lambda: RG.poll(worker, JOB) == "done")
    done = [f for f in _worker_frames(remote) if f["type"] == "done"][-1]
    assert not done.get("interrupted")                          # nobody sent it a cancel


def test_adoption_does_not_rewrite_files_at_or_below_the_cursor(aw, remote):
    """`cursor` guards file side effects: a file of a frame applied before the restart is not
    written again (a tampered one stays tampered), while its `GateResult` is rebuilt."""
    _detach_and_reset(aw, remote)
    before = sorted(aw.gates_dir.glob("001-g1*")) + sorted(aw.gates_dir.glob("001-g2*"))
    assert before and _rec(aw)["cursor"] >= 3
    for p in before:
        p.write_bytes(b"tampered\n")
    stamps = {p: p.stat().st_mtime_ns for p in before}
    aw.release()
    res, _row = _gate_and_apply(aw)
    assert [r.name for r in res.gate_run.results] == ["g1", "g2", "g3"] and res.gate_run.ok
    assert all(p.read_bytes() == b"tampered\n" and p.stat().st_mtime_ns == stamps[p]
               for p in before)
    assert list(aw.gates_dir.glob("001-g3*"))                   # past the cursor: written


def test_explicit_seq_with_a_record_takes_the_next_attempt_number(aw, remote):
    aw.release()
    _gate_and_apply(aw)
    rec = _rec(aw)
    assert rec["state"] == "done"
    st = S.read_state(aw.cfg, CID)
    run = G.run_all(aw.project, st, aw.cfg, seq=1, tier="loop")
    assert run.seq == 1 and run.worker == "box" and run.ok
    assert run.job_id == f"{CID}-gate-001-a2"
    assert (_job_dir(remote, run.job_id) / "frames.jsonl").is_file()
    assert RJ.read(aw.cfg, rec["job_id"]) == rec                # the record is left in place
    assert RJ.read(aw.cfg, run.job_id)["attempt"] == 2


def test_stale_last_seen_survives_one_failed_attach_at_adoption(aw, remote, monkeypatch):
    """Adopted long after the dead runner's last frame, with a free slot: one failed first
    `attach` backs off and re-attaches; the TTL counts from the adoption."""
    _detach_and_reset(aw, remote)
    RJ.update(aw.cfg, JOB, last_seen_at=RJ.iso(RG._now() - 10 * RJ.DEFAULT_WORKER_TTL_S))
    flag = aw.tmp / "failed-once"
    ssh = _script(aw.tmp / "ssh-flaky", (
        f'case "$*" in *" attach "*) [ -f {flag} ] || {{ touch {flag}; exit 255; }};; esac\n'
        f'exec {remote.ssh} "$@"'))
    remote.register(ssh=ssh, info=ASYNC_INFO)
    monkeypatch.setattr(RG, "_sleep", lambda s, stop: False)
    aw.release()
    res, _row = _gate_and_apply(aw)
    assert flag.is_file() and res.gate_run.worker == "box" and res.gate_run.ok
    assert not aw.ledger(["worker_job_lost"]) and _rec(aw)["state"] == "done"


def test_try_detach_all_waits_for_a_step_that_left_its_attach_loop(monkeypatch):
    """`attached` said yes, but the step left its loop (to give up and fall back) before the
    claim: the exec must wait for it, and the flight is kept."""
    import concurrent.futures as cf
    fut = cf.Future()
    pool = Q.StepPool()
    pool.flights["C-1"] = Q._Flight({"id": "C-1"}, None, tasks=[(Q.Step("gate"), fut, None)])
    monkeypatch.setattr(RG, "attached", lambda cid: True)       # the check, then the step left
    assert pool.try_detach_all() is None and "C-1" in pool.flights
    ev = threading.Event()                                      # an attached step is claimed
    with RG._ATTACHED_LOCK:
        RG._ATTACHED["C-1"] = ev
    assert pool.try_detach_all() == [{"campaign": "C-1", "run_ids": []}] and ev.is_set()
    assert not RG._leave("C-1", threading.Event()) and RG._leave("C-1", ev)


def test_try_detach_all_claims_all_or_none(monkeypatch):
    """Two attached gate steps, one of which left its loop before the claim: nothing is
    claimed (the other keeps attaching, unaware), both flights stay and the exec waits."""
    import concurrent.futures as cf
    pool = Q.StepPool()
    for cid in ("C-1", "C-2"):
        pool.flights[cid] = Q._Flight({"id": cid}, None,
                                      tasks=[(Q.Step("gate"), cf.Future(), None)])
    monkeypatch.setattr(RG, "attached", lambda cid: True)
    ev = threading.Event()
    with RG._ATTACHED_LOCK:
        RG._ATTACHED["C-2"] = ev                # C-1 left; C-2 still attached
    try:
        assert pool.try_detach_all() is None and set(pool.flights) == {"C-1", "C-2"}
        assert not ev.is_set() and RG._ATTACHED.get("C-2") is ev
    finally:
        assert not RG._leave("C-2", ev)


# ---- review round 4 --------------------------------------------------------------------------

def test_give_up_order_is_lost_then_event_then_local(aw, remote, monkeypatch):
    """`_give_up` writes the record `lost` before anything else, then `worker_job_lost`, the
    cancel and the file deletion, and `local` last: a crash in between never adopts a job
    whose files are gone."""
    seen = []
    real_append, real_update, real_cancel = S.append_event, RJ.update, RG._cancel

    def append(cfg, cid, type, payload=None, **kw):
        if type == "worker_job_lost":
            seen.append(("event", _rec(aw)["state"],
                         sorted(p.name for p in aw.gates_dir.glob("001-*"))))
        return real_append(cfg, cid, type, payload, **kw)

    def update(cfg, job_id, **fields):
        if fields.get("state") in ("lost", "local"):
            seen.append((fields["state"], len(aw.ledger(["worker_job_lost"])),
                         sorted(p.name for p in aw.gates_dir.glob("001-*"))))
        return real_update(cfg, job_id, **fields)

    def cancel(worker, job_id):
        seen.append(("cancel", _rec(aw)["state"]))
        real_cancel(worker, job_id)
    monkeypatch.setattr(S, "append_event", append)
    monkeypatch.setattr(RJ, "update", update)
    monkeypatch.setattr(RG, "_cancel", cancel)
    t, out = _in_thread(lambda: _gate_step(aw))
    assert until(lambda: (_job_dir(remote) / "proc.json").is_file()
                 and (aw.gates_dir / "001-g2.log").is_file())
    _kill_job_process(remote)
    aw.release()
    join(t)
    files = sorted(p.name for p in aw.gates_dir.glob("001-*"))
    assert files                                    # the local run's own files, written after
    i = seen.index(next(s for s in seen if s[0] == "lost"))
    lost, event, cancel_, local = seen[i:i + 4]
    assert lost[0] == "lost" and lost[1] == 0 and lost[2]          # nothing else written yet
    assert event[:2] == ("event", "lost")
    assert cancel_ == ("cancel", "lost")
    assert local == ("local", 1, [])                # the event is in, the files are gone
    assert out["r"][2].gate_run.worker is None and out["r"][2].gate_run.ok


class _Crash(BaseException):
    """The coordinator dies (SIGKILL) in the middle of a call."""


def test_crash_during_submit_falls_back_without_blaming_the_worker(aw, remote, monkeypatch):
    """The runner died while `submit` still uploaded: the record is `submitted`, cursor 0,
    with no `accepted_at`, and the worker never heard of the job. Adoption gives up as
    `unaccepted`, with no cooldown, and the gates run locally."""
    def crash(*a, **k):
        assert _rec(aw)["state"] == "submitted"
        raise _Crash()
    monkeypatch.setattr(RG, "_submit", crash)
    with pytest.raises(_Crash):
        _gate_step(aw)
    monkeypatch.undo()
    rec = _rec(aw)
    assert rec["state"] == "submitted" and rec["cursor"] == 0 and not rec.get("accepted_at")
    G.reset()
    aw.release()
    res, _row = _gate_and_apply(aw)
    assert res.gate_run.worker is None and res.gate_run.ok        # the local run
    (lost,) = aw.ledger(["worker_job_lost"])
    assert lost["reason"] == "unaccepted" and lost["job_id"] == JOB
    assert _rec(aw)["state"] == "local" and _rec(aw)["lost_reason"] == "unaccepted"
    assert remote.record()["cooldown_until"] is None and not aw.ledger(["worker_failed"])


def test_an_accepted_job_the_worker_forgot_is_lost(aw, remote):
    """The contrast: once `submit` returned, the record has `accepted_at`, so an `unknown`
    from the worker blames it (`lost`, with a cooldown)."""
    _detach_and_reset(aw, remote)
    assert _rec(aw)["accepted_at"]
    _kill_job_process(remote)
    import shutil
    assert until(lambda: _job_state(remote) in ("lost", "done"))
    shutil.rmtree(_job_dir(remote))             # the worker no longer knows the job
    assert _job_state(remote) == "unknown"
    aw.release()
    res, _row = _gate_and_apply(aw)
    assert res.gate_run.worker is None
    (lost,) = aw.ledger(["worker_job_lost"])
    assert lost["reason"] == "lost" and remote.record()["cooldown_until"] is not None


def test_settle_skips_an_unreadable_state_but_not_a_gone_campaign(aw, remote, monkeypatch):
    """Only a missing campaign dir counts as gone. A state read that fails (EIO, a bad
    `state.json`) leaves the campaign's live job and record alone."""
    _detach_and_reset(aw, remote)
    real = S.read_state

    def eio(cfg, cid):
        if cid == CID:
            raise OSError(5, "Input/output error")
        return real(cfg, cid)
    monkeypatch.setattr(S, "read_state", eio)
    Q._settle_ended_remote_jobs(aw.cfg, set())
    assert _rec(aw)["state"] == "detached" and _job_state(remote) == "running"
    monkeypatch.undo()
    state_json = S.campaign_dir(aw.cfg, CID) / "state.json"
    good = state_json.read_text()
    state_json.write_text("{not json")
    Q._settle_ended_remote_jobs(aw.cfg, set())
    Q._settle_ended_remote_jobs(aw.cfg, set())
    assert _rec(aw)["state"] == "detached" and _job_state(remote) == "running"
    assert RJ.campaigns(aw.cfg) == {CID}
    state_json.write_text(good)


def test_seq_past_999_records_are_visible(aw):
    rec = RJ.create(aw.cfg, job_id=RJ.gate_job_id(CID, 1000), campaign=CID, worker="box",
                    attempt=1, seq=1000, submitted_at=RG._now(),
                    deadline_at=RG._now() + 60, tier="loop")
    assert rec["job_id"] == f"{CID}-gate-1000-a1"
    assert RJ.max_seq(aw.cfg, CID) == 1000 and G.next_gate_seq(aw.cfg, CID) == 1001
    assert RJ.campaigns(aw.cfg) == {CID}
    assert RJ.live_gate(aw.cfg, CID)["job_id"] == rec["job_id"]
    RJ.update(aw.cfg, rec["job_id"], state="cancelled")
    assert RJ.prune(aw.cfg, CID) == [rec["job_id"]]


def test_crash_before_mark_done_then_same_head_retry_regates(aw, remote, monkeypatch):
    """The runner died after `_transition` committed the `gate` event and before `mark_done`.
    A later same-HEAD GATING (triage `retry_gate`) settles that record and re-runs the gates
    under a new seq instead of replaying the old job."""
    aw.release()
    monkeypatch.setattr(RJ, "mark_done", lambda cfg, job_id: None)      # the crash
    res, row = _gate_and_apply(aw)
    monkeypatch.undo()
    assert row["to"] == "REVIEWING" and _rec(aw)["state"] in RJ.LIVE
    st = S.read_state(aw.cfg, CID)
    st["state"] = "GATING"                                              # triage retry_gate
    S.write_state(aw.cfg, CID, st)
    res2, row2 = _gate_and_apply(aw)
    assert res2.gate_run.seq == 2 and res2.gate_run.worker == "box" and res2.gate_run.ok
    assert [e["gate_seq"] for e in aw.ledger(["gate"])] == [1, 2]
    assert _rec(aw)["state"] == "done"
    assert _rec(aw, RJ.gate_job_id(CID, 2))["state"] == "done"


def test_crash_between_ledger_and_state_still_replays(aw, remote):
    """The `gate` event is in the ledger but `state.json` was not written (still GATING, an
    older `last_gate`): the record is adopted and its replayed `gate` event dropped."""
    aw.release()
    _ctx_, _st, res = _gate_step(aw)
    S.append_event(aw.cfg, CID, "gate", G.job_payload(res.gate_run))    # then the crash
    assert not Q._gate_committed(S.read_state(aw.cfg, CID), _rec(aw))
    res2, row = _gate_and_apply(aw)
    assert res2.gate_run.seq == 1 and row["to"] == "REVIEWING"
    assert len(aw.ledger(["gate"])) == 1 and _rec(aw)["state"] == "done"


def test_adoptable_unknown_when_commit_under_test_fails(aw, remote, monkeypatch):
    """SPEC-0368: a real `stash create` failure is unknown (None: do not cancel), where it
    used to be read as HEAD's tree."""
    _detach_and_reset(aw, remote)
    real_run, stash_calls = subprocess.run, []

    def fail_stash_create(argv, *a, **kw):
        # only `stash create` fails; rev-parse and the rest are real, so the pre-SPEC-0368
        # fallback (read the failure as HEAD's tree) would have answered True/False here
        if "stash" in argv and "create" in argv:
            stash_calls.append(argv)
            return subprocess.CompletedProcess(argv, 128, "", "fatal: Unable to create index.lock")
        return real_run(argv, *a, **kw)
    monkeypatch.setattr(RG.subprocess, "run", fail_stash_create)
    assert RG.adoptable(_rec(aw), aw.repo) is None
    assert stash_calls


def test_adoption_defers_on_a_git_failure(aw, remote, monkeypatch):
    """`git` failing while adoption checks the worktree neither cancels the live job nor
    re-gates: the step is deferred and the next tick adopts it. A failure that clears within
    the retries adopts at once."""
    _detach_and_reset(aw, remote)
    monkeypatch.setattr(Q, "_ADOPT_GIT_PAUSE_S", 0.01)
    real, fails = RG.tree_under_test, {"n": 0}

    def flaky(wt):
        if fails["n"] > 0:
            fails["n"] -= 1
            raise RG.RemoteFailure("git", "index.lock: File exists")
        return real(wt)
    monkeypatch.setattr(RG, "tree_under_test", flaky)
    fails["n"] = 10**6
    assert RG.adoptable(_rec(aw), aw.repo) is None
    res, row = _gate_and_apply(aw)
    assert res.gate_run is None and row["to"] == "GATING" and row["reason"] == "adoption_deferred"
    assert _rec(aw)["state"] == "detached" and _job_state(remote) == "running"
    assert S.read_state(aw.cfg, CID)["state"] == "GATING"
    assert not aw.ledger(["gate"]) and not aw.ledger(["worker_job_lost"])
    fails["n"] = Q._ADOPT_GIT_TRIES - 1                     # clears on the last try
    aw.release()
    res, row = _gate_and_apply(aw)
    assert res.gate_run.seq == 1 and res.gate_run.worker == "box" and row["to"] == "REVIEWING"
    assert _rec(aw)["state"] == "done" and len(aw.ledger(["gate"])) == 1


# ---- SPEC-0522: a quiet attach asks `poll`, so a finished job always ends the step ----------

_HANG_BEFORE_DONE = """import json, subprocess, sys, time
p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE)
for line in p.stdout:
    if json.loads(line).get("type") == "done":
        continue                                # the `done` frame never reaches the coordinator
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()
p.wait()
time.sleep(3600)                                # the SSH session stays open, silent
"""


def test_quiet_attach_of_a_finished_job_ends_by_poll(aw, remote, monkeypatch):
    """IDEA-1115: the job finishes on the worker but the attach stream never delivers `done`
    and never closes. After `QUIET_POLL_S` of silence a separate `poll` sees `done`, its frames
    end the step with the full run, and the hung attach is ended; no give-up, no fallback."""
    tmp = aw.tmp
    (tmp / "hangattach.py").write_text(_HANG_BEFORE_DONE)
    calls = tmp / "calls"
    ssh = _script(tmp / "ssh-hangattach", (
        f'echo "$*" >> {calls}\n'
        f'case "$*" in *" attach "*) exec {sys.executable} {tmp / "hangattach.py"} '
        f'{remote.ssh} "$@";; esac\n'
        f'exec {remote.ssh} "$@"'))
    remote.register(ssh=ssh, info=ASYNC_INFO)
    monkeypatch.setattr(RG, "QUIET_POLL_S", 0.5)
    aw.release()
    t0 = time.monotonic()
    res, row = _gate_and_apply(aw)
    assert time.monotonic() - t0 < 60
    run = res.gate_run
    assert run.ok and run.worker == "box" and row["to"] == "REVIEWING"
    assert [r.name for r in run.results] == ["g1", "g2", "g3"]
    lines = calls.read_text().splitlines()
    assert len([ln for ln in lines if " attach " in ln]) == 1
    assert any(" poll " in ln and ln.endswith("--renew") for ln in lines)
    assert not aw.ledger(["worker_failed"]) and not aw.ledger(["worker_job_lost"])
    assert _rec(aw)["state"] == "done" and len(aw.ledger(["gate"])) == 1
    _files_match_frames(aw, remote)


class _FakeJob:
    def __init__(self, cfg, last_seen):
        self.cfg, self.worker, self.job_id, self.seen = cfg, {"name": "box"}, JOB, 4
        self.last_seen, self.fed = last_seen, []

    def feed(self, frame):
        self.fed.append(frame)
        return None


def test_quiet_check_states(aw, monkeypatch):
    """SPEC-0522 `_quiet_check` over a fake `poll`: running stays attached (and counts as the
    worker answering), lost ends as lost, unreachable stays attached until `worker_ttl_s`."""
    clock = [1000.0]
    monkeypatch.setattr(RG, "_now", lambda: clock[0])
    answer = {}
    monkeypatch.setattr(RG, "_call", lambda worker, *args, **kw: answer.get("v"))
    ttl = RJ.settings(aw.cfg)["worker_ttl_s"]

    job = _FakeJob(aw.cfg, last_seen=0.0)
    answer["v"] = (0, [{"type": "status", "job_id": JOB, "state": "running"}], b"")
    assert RG._quiet_check(job) is None and job.last_seen == 1000.0 and job.fed == []

    answer["v"] = (0, [{"type": "status", "job_id": JOB, "state": "lost"}], b"")
    assert RG._quiet_check(job) == ("lost", "lost")
    answer["v"] = (1, [{"type": "status", "job_id": JOB, "state": "unknown"}], b"")
    assert RG._quiet_check(job) == ("lost", "unknown")

    answer["v"] = None                                       # unreachable
    job.last_seen = clock[0] - ttl + 1
    assert RG._quiet_check(job) is None
    job.last_seen = clock[0] - ttl - 1
    assert RG._quiet_check(job) == ("dropped", False)
