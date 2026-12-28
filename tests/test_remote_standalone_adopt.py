"""SPEC-0655: the runner's remote sentinel and cadence runs have a `standalone` job record; a
code-change exec detaches from the job and the next runner adopts it."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import waits
from remote_support import _short_runtime_dir  # noqa: F401 -- autouse
from remote_support import CID, _git
from test_agentic_cadence_run import FLAKY_ID, PY_FAIL, PY_PASS, _scripted
from test_agentic_reexec import _code_repo, _commit
from test_remote_gates_detached import Box

from nightwright.agentic import cadence as CAD
from nightwright.agentic import events as E
from nightwright.agentic import flaky as FL
from nightwright.agentic import gate_slots
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import sentinel as SN
from nightwright.agentic import store
from nightwright.agentic import workers as WK

pytestmark = pytest.mark.remote

KINDS = ["sentinel", "cadence"]


class Runs:
    """A loopback worker and a project `demo` with one close gate and one cadence job `tui`,
    both waiting for `release` and red when `red` exists."""

    def __init__(self, tmp_path, monkeypatch):
        self.box = Box(tmp_path, monkeypatch)
        self.cfg, self.repo = self.box.w.cfg, self.box.w.repo
        shutil.rmtree(store.campaign_dir(self.cfg, CID))        # the runner must not gate it
        self.release, self.red = tmp_path / "go", tmp_path / "red"
        self.started = tmp_path / "started"
        cmd = (f"echo x >> {self.started}; while [ ! -e {self.release} ]; do sleep 0.1; done; "
               f"test ! -e {self.red}")
        gate = {"name": "g", "cmd": cmd, "timeout_s": 3600}
        self.pcfg = {"project": "demo", "base": "main", "_root": str(self.repo),
                     "gates": [gate],
                     "cadence": [{**gate, "name": "tui", "every_hours": 24}]}
        monkeypatch.setattr(P, "project_config", lambda *a, **k: self.pcfg)
        monkeypatch.setattr(P, "project_root", lambda *a: self.repo)
        self.red_calls = []
        monkeypatch.setattr(RM, "on_red", lambda cfg, p, sha, failing, **k:
                            self.red_calls.append(("red", sha, k["source"])) or {})
        monkeypatch.setattr(RM, "on_green", lambda cfg, p, sha, **k:
                            self.red_calls.append(("green", sha, k["source"])))
        monkeypatch.setattr(RM, "source_of", lambda rec: None)
        self.kind = "sentinel"

    @property
    def cid(self):
        return SN.run_id("demo", None if self.kind == "sentinel" else "tui")

    def records(self):
        return RJ.standalone(self.cfg)

    def run(self, **kw):
        kw.setdefault("durable", True)
        if self.kind == "sentinel":
            return SN.run(self.cfg, "demo", project_cfg=self.pcfg, **kw)
        return CAD.run(self.cfg, "demo", "tui", project_cfg=self.pcfg, **kw)

    def adopt(self, stop=None):
        rec, = self.records()
        mod = SN if rec["job"] is None else CAD
        return mod.adopt(self.cfg, rec, stop=stop)

    def thread(self, fn):
        got = {}

        def body():
            try:
                got["out"] = fn()
            except BaseException as e:          # noqa: BLE001
                got["error"] = e
        t = threading.Thread(target=body, daemon=True)
        t.start()
        return t, got

    def running_gate(self):
        return self.started.exists() and RG.attached(self.cid)

    def detach(self):
        """A run that a code change claimed while its job ran; returns the record."""
        t, got = self.thread(self.run)
        waits.until(self.running_gate)
        assert RG.detach_all_attached([self.cid])
        waits.join(t)
        assert isinstance(got["error"], RG.Detached), got
        rec, = self.records()
        return rec

    def finish_on_worker(self, rec):
        self.release.touch()
        worker = self.box.r.record()
        waits.until(lambda: RG.poll(worker, rec["job_id"]) == "done")

    def forget_on_worker(self, rec):
        shutil.rmtree(self.box.r.wdata / "agentic" / "worker" / "jobs" / rec["job_id"])

    def state_events(self):
        kind = "sentinel" if self.kind == "sentinel" else "cadence"
        return E.read_since(self.cfg, 0, types=[kind])

    def row(self):
        return json.loads(CAD.state_path(self.cfg, "demo").read_text())["jobs"]["tui"]


@pytest.fixture
def runs(tmp_path, monkeypatch):
    r = Runs(tmp_path, monkeypatch)
    yield r
    r.release.touch()


def _noted(runs):
    """What an applied outcome leaves behind."""
    return (SN.last_run(runs.cfg, "demo"), runs.state_events(), runs.red_calls)


def test_the_record_exists_before_the_submit_and_only_for_a_durable_remote_run(runs, monkeypatch):
    seen, real = [], RG._submit

    def submit(*a, **k):
        seen.append(runs.records())
        return real(*a, **k)
    monkeypatch.setattr(RG, "_submit", submit)
    runs.release.touch()
    for kind in KINDS:
        runs.kind = kind
        assert runs.run()["ok"] is True
    (s,), (c,) = seen
    for rec, job, reason in ((s, None, None), (c, "tui", None)):
        assert rec["kind"] == "standalone" and rec["project"] == "demo" and rec["job"] == job
        assert rec["campaign"] == SN.run_id("demo", job) and rec["reason"] == reason
        assert rec["sha"] and rec["logs_dir"] and rec["started_at"] and rec["timeout_s"]
        assert rec["seq_or_run"] == 1 and rec["gates"] == [g["name"] for g in rec["gate_defs"]]
        assert not rec.get("accepted_at")
    assert not runs.records()                               # removed with the result
    del seen[:]
    assert runs.run(durable=False)["ok"] is True and seen == [[]]
    WK.path(runs.cfg).unlink()                              # no worker: a local run
    assert runs.run()["ok"] is True and not runs.records()


@pytest.mark.parametrize("raced", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_a_claimed_run_applies_nothing_and_the_adoption_records_it_once(runs, monkeypatch,
                                                                       kind, raced):
    runs.kind = kind
    if raced:                                   # the `done` frame has arrived when claimed
        real = RG._attach_until_done

        def attach(job, stop):
            run = real(job, stop)
            assert run is not None and RG.detach_all_attached([runs.cid])
            return run
        monkeypatch.setattr(RG, "_attach_until_done", attach)
        runs.release.touch()
        with pytest.raises(RG.Detached):
            runs.run()
        monkeypatch.setattr(RG, "_attach_until_done", real)
        rec, = runs.records()
    else:
        rec = runs.detach()
    assert rec["state"] == "detached" and "cancel" not in runs.box.verbs()
    assert _noted(runs) == (None, [], [])
    if kind == "cadence":
        assert "inflight" in runs.row()
    else:
        assert Path(rec["logs_dir"]).is_dir()
    runs.release.touch()
    out = runs.adopt()
    assert out["ok"] is True and not out["interrupted"] and not runs.records()
    assert len(runs.state_events()) == 1 and [c[0] for c in runs.red_calls] == ["green"]
    assert runs.box.verbs().count("submit") == 1 and "cancel" not in runs.box.verbs()
    assert runs.started.read_text() == "x\n"


@pytest.mark.parametrize("end", ["green", "red", "lost"])
@pytest.mark.parametrize("kind", KINDS)
def test_adoption_outcomes(runs, monkeypatch, kind, end):
    runs.kind = kind
    rec = runs.detach()
    sha = rec["sha"]
    if end == "red":
        runs.red.touch()
        _git(runs.repo, "branch", "-f", "main", runs.box.w.head)        # the base moved
        runs.pcfg["gates"] = runs.pcfg["cadence"] = [{"name": "other", "cmd": "true"}]
    runs.finish_on_worker(rec)
    if end == "lost":
        runs.forget_on_worker(rec)
    cfg = runs.cfg
    pool = Q.StepPool()
    try:
        ctx = Q._Ctx(cfg, stop=threading.Event(), runner=None, lease=None)
        assert Q._sentinel_step(ctx, pool, []) == "demo"
        waits.until(pool.sentinel[1].done)
        Q._sentinel_harvest(cfg, pool)
    finally:
        pool.end(timeout=5.0)
    assert not runs.records()
    done, = [r for r in Q.read_journal(cfg) if r["kind"] == f"{kind}_done"]
    ok = {"green": True, "red": False, "lost": None}[end]
    assert done["ok"] is ok and done["sha"] == sha
    source = "sentinel" if kind == "sentinel" else "cadence:tui"
    assert runs.red_calls == ([] if ok is None else [(end, sha, source)])
    if kind == "sentinel":
        assert SN.last_run(cfg, "demo")["ok"] is ok and SN.last_run(cfg, "demo")["sha"] == sha
        assert [e["data"]["ok"] for e in runs.state_events()] == ([] if ok is None else [ok])
    else:
        assert "inflight" not in runs.row()
        assert [e["data"]["ok"] for e in runs.state_events()] == [ok]


@pytest.mark.parametrize("case", ["deadline", "unaccepted", "unregistered", "unloadable",
                                  "reconciled", "cancelled"])
def test_adoption_without_a_result(runs, monkeypatch, case):
    runs.kind = "cadence"
    rec = runs.detach()
    if case == "deadline":
        RJ.update(runs.cfg, rec["job_id"], deadline_at=RJ.iso(time.time() - 5))
    elif case == "unaccepted":
        runs.finish_on_worker(rec)
        runs.forget_on_worker(rec)
        path = RJ.path(runs.cfg, rec["job_id"])
        doc = json.loads(path.read_text())
        doc.pop("accepted_at")
        path.write_text(json.dumps({**doc, "cursor": 0}))
    elif case == "unregistered":
        WK.path(runs.cfg).unlink()
    elif case == "unloadable":
        def boom(*a, **k):
            raise ValueError("bad config")
        monkeypatch.setattr(P, "project_config", boom)
    elif case == "reconciled":
        runs.finish_on_worker(rec)
        runs.forget_on_worker(rec)
        runs.box.r.register(ssh=json.loads(WK.path(runs.cfg).read_text())["workers"][0]
                            ["ssh_argv"][0], draining=True)
        WK._reconcile_worker(runs.cfg, runs.box.r.record(), time.monotonic())
        assert runs.records()[0]["state"] == "lost"
    else:
        RJ.update(runs.cfg, rec["job_id"], state="cancelled")

    if case == "unloadable":
        with pytest.raises(SN.AdoptFailed):
            runs.adopt()
        assert not runs.state_events() and "cancel" in runs.box.verbs()
    else:
        out = runs.adopt()
        interrupted = case in ("unaccepted", "cancelled")
        assert out["ok"] is None and out["interrupted"] is interrupted
        assert len(runs.state_events()) == (0 if interrupted else 1)
        if case != "unregistered":
            assert "cancel" in runs.box.verbs()
    assert not runs.records() and "inflight" not in runs.row() and not runs.red_calls


@pytest.mark.parametrize("kind", KINDS)
def test_a_record_blocks_a_second_run_and_the_runner_adopts_it_first(runs, monkeypatch, kind):
    runs.kind = kind
    rec = runs.detach()
    cfg = runs.cfg
    for state in ("detached", "lost"):
        RJ.update(cfg, rec["job_id"], state=state)
        assert SN.running(cfg, "demo")
        with pytest.raises(SN.Busy, match="re-attaches"):
            runs.run()
    if kind == "cadence":
        CAD.pick(cfg, "demo", project_cfg=runs.pcfg, base_sha=rec["sha"])
        assert "inflight" in runs.row()

    Q._settle_ended_remote_jobs(cfg, set())
    assert [r["job_id"] for r in runs.records()] == [rec["job_id"]]

    monkeypatch.setattr(gate_slots, "occupancy", lambda cfg: {"waiting": ["c1"]})
    hold = threading.Event()
    monkeypatch.setattr(SN if kind == "sentinel" else CAD, "adopt",
                        lambda cfg, rec, stop=None: hold.wait(waits.WAIT_S) and {"ok": True})
    pool = Q.StepPool()
    try:
        ctx = Q._Ctx(cfg, stop=threading.Event(), runner=None, lease=None)
        assert Q._sentinel_step(ctx, pool, [{"state": "GATING", "id": "c1"}]) == "demo"
        assert len(pool.sentinel) == (2 if kind == "sentinel" else 3)
        assert Q._sentinel_step(ctx, pool, []) is None          # one at a time
    finally:
        hold.set()
        pool.end(timeout=5.0)
    assert [r["job_id"] for r in Q.read_journal(cfg)
            if r["kind"] == "sentinel_adopted"][0] == rec["job_id"]


def test_the_record_counts_in_a_worker_drain(runs):
    runs.detach()
    assert WK.draining_jobs(runs.cfg) == {"box": 1}


class _Flight:
    def __init__(self, tasks):
        self.tasks, self.runs = tasks, []

    def done(self):
        return False


@pytest.mark.parametrize("kind", KINDS)
def test_try_detach_all_is_all_or_none_and_the_slot_wait_detaches(runs, kind):
    runs.kind = kind
    pool = Q.StepPool()
    job = None if kind == "sentinel" else "tui"

    def start(fn):
        fut = pool.submit(fn)
        pool.sentinel = ("demo", fut) if job is None else ("demo", fut, job)
        return fut
    try:
        fut = start(runs.run)
        waits.until(runs.running_gate)
        step = type("Step", (), {"kind": "close"})()
        pool.flights["c1"] = _Flight([(step, type("F", (), {"done": lambda s: False})(), None)])
        assert pool.try_detach_all() is None and RG.attached(runs.cid)
        pool.flights.clear()
        assert pool.try_detach_all() == [{"campaign": runs.cid, "run_ids": []}]
        assert pool.sentinel is None
        with pytest.raises(RG.Detached):
            fut.result(timeout=waits.WAIT_S)

        with gate_slots.acquire(runs.cfg, "other", pools=[("box", 1)]):
            rec, = runs.records()
            stop = threading.Event()
            fut = start(lambda: (SN if job is None else CAD).adopt(runs.cfg, rec, stop=stop))
            waits.until(lambda: RG.attached(runs.cid))
            assert pool.try_detach_all() is not None
            with pytest.raises(RG.Detached):
                fut.result(timeout=waits.WAIT_S)
    finally:
        runs.release.touch()
        pool.end(timeout=5.0)
    assert len(runs.records()) == 1 and "cancel" not in runs.box.verbs()


@pytest.mark.parametrize("where", ["attached", "adopt_attached", "slot_wait"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_signal_stop_cancels_and_removes(runs, kind, where):
    runs.kind = kind
    stop = threading.Event()
    if where == "attached":
        t, got = runs.thread(lambda: runs.run(stop=stop))
        waits.until(runs.running_gate)
        stop.set()
        waits.join(t)
    else:
        runs.detach()
        holds = gate_slots.acquire(runs.cfg, "other", pools=[("box", 1)])
        if where == "slot_wait":
            holds.__enter__()
        t, got = runs.thread(lambda: runs.adopt(stop=stop))
        waits.until(lambda: RG.attached(runs.cid))
        stop.set()
        waits.join(t)
        if where == "slot_wait":
            holds.__exit__(None, None, None)
    assert got["out"]["interrupted"] is True, got
    assert not runs.records() and "cancel" in runs.box.verbs() and not runs.state_events()
    if kind == "cadence":
        assert "inflight" not in runs.row()


def test_a_protocol_failure_during_adoption_cancels(runs):
    runs.detach()
    runs.box.register(prelude='case "$*" in *" attach "*) echo garbage; exit 0;; esac\n')
    out = runs.adopt()
    assert out["ok"] is None and "protocol" in out["error"]
    assert not runs.records() and "cancel" in runs.box.verbs()


@pytest.mark.parametrize("kind", KINDS)
def test_a_crash_of_the_runner_loop_leaves_the_job(runs, monkeypatch, tmp_path, kind):
    runs.kind = kind
    cfg = {**runs.cfg}
    def tick(*a, **k):
        pool = k["pool"]
        stop = k["stop"]
        fut = pool.submit(lambda: runs.run(stop=stop))
        pool.sentinel = ("demo", fut) if kind == "sentinel" else ("demo", fut, "tui")
        assert waits.until(runs.running_gate)
        raise RuntimeError("boom")
    monkeypatch.setattr(Q, "tick", tick)
    with pytest.raises(RuntimeError, match="boom"):
        Q.run(cfg, max_ticks=5, poll_interval_s=0.05, reexec=False)
    waits.until(lambda: runs.records()[0]["state"] == "detached")
    assert "cancel" not in runs.box.verbs() and not runs.state_events()


# the runner of the end-to-end test: its patches are applied again by the image it execs
DRIVER = """\
import json, os, signal, sys, zoneinfo
from pathlib import Path
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q

d = json.loads(Path(sys.argv[1]).read_text())
P.project_config = lambda *a, **k: d["pcfg"]
P.project_root = lambda *a: Path(d["pcfg"]["_root"])
Q.registered_projects = lambda cfg: ["demo"]
Q._EXEC = lambda exe, argv, env: os.execve(exe, [exe, __file__, sys.argv[1], "next"], env)

def on_tick(report):
    if any(r["kind"] == "cadence_done" for r in Q.read_journal(d["cfg"])):
        os.kill(os.getpid(), signal.SIGTERM)

Q.run(d["cfg"], max_ticks=2000, poll_interval_s=0.1, reexec=True,
      code_root=Path(d["code"]), on_tick=on_tick)
"""


def test_a_runner_that_execs_during_a_cadence_job_adopts_it(runs, tmp_path):
    runs.kind = "cadence"
    cfg = runs.cfg
    code = _code_repo(tmp_path)
    conf = P.config_path(runs.repo)
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text("project: demo\n")
    CAD.ensure(cfg, "demo", project_cfg=runs.pcfg)
    CAD.force(cfg, "demo", "tui")
    driver, data = tmp_path / "driver.py", tmp_path / "driver.json"
    driver.write_text(DRIVER)
    data.write_text(json.dumps({"cfg": {k: v for k, v in cfg.items() if not k.startswith("_")},
                                "pcfg": runs.pcfg, "code": str(code)}))
    env = {**os.environ, "NW_DATA_DIR": str(cfg["data_dir"]),
           "NW_CONFIG_DIR": str(tmp_path / "driver-cfg"),
           "PYTHONPATH": str(Path(Q.__file__).parents[2])}
    out = (tmp_path / "driver.out").open("w")
    proc = subprocess.Popen([sys.executable, str(driver), str(data)], env=env, stdout=out,
                            stderr=subprocess.STDOUT)
    try:
        def said():
            return (tmp_path / "driver.out").read_text()

        def journal(kind):
            return [r for r in Q.read_journal(cfg) if r["kind"] == kind]
        assert waits.until(runs.started.exists), said()
        _commit(code, "src/nightwright/x.py", "A = 2\n", "code")
        assert waits.until(lambda: journal("sentinel_adopted")), said()
        runs.release.touch()
        assert proc.wait(timeout=waits.WAIT_S) == 0, said()
    finally:
        proc.kill()
        out.close()
    assert runs.box.verbs().count("submit") == 1 and "cancel" not in runs.box.verbs()
    assert len(runs.state_events()) == 1 and len(journal("cadence_done")) == 1
    assert not journal("reexec_held") and not journal("sentinel_cut") and not runs.records()


@pytest.mark.parametrize("kind", KINDS)
def test_a_run_waiting_for_its_slot_is_cut_and_submits_nothing(runs, kind):
    runs.kind = kind
    cut = threading.Event()
    with gate_slots.acquire(runs.cfg, "other", pools=[("box", 1)]):
        t, got = runs.thread(lambda: runs.run(stop=Q._RunStop(threading.Event(), cut), cut=cut))
        assert waits.until(lambda: getattr(cut, "slot_wait", False))
        cut.set()
        waits.join(t)
    assert got["out"]["interrupted"] is True, got
    assert "submit" not in runs.box.verbs() and not runs.records()
    assert SN.last_run(runs.cfg, "demo") is None and not runs.state_events()
    if kind == "cadence":
        assert "inflight" not in runs.row()


def test_the_sentinel_step_starts_a_durable_run(runs, monkeypatch):
    monkeypatch.setattr(SN, "candidates", lambda cfg: ["demo"])
    # SPEC-0847: the reuse trigger is read only of a project that has reuse state
    SN._write(SN.state_path(runs.cfg, "demo"), SN.empty_state())
    monkeypatch.setattr(SN, "check_due", lambda *a, **k: True)
    pool = Q.StepPool()
    try:
        ctx = Q._Ctx(runs.cfg, stop=threading.Event(), runner=None, lease=None)
        assert Q._sentinel_step(ctx, pool, []) == "demo"
        assert waits.until(runs.running_gate)
        rec, = runs.records()
        assert rec["campaign"] == runs.cid and rec["job"] is None
        runs.release.touch()
        assert pool.sentinel[1].result(timeout=waits.WAIT_S)["ok"] is True
    finally:
        runs.release.touch()
        pool.end(timeout=5.0)


@pytest.mark.parametrize("kind", KINDS)
def test_a_run_granted_a_local_slot_is_held_not_cut(runs, monkeypatch, kind):
    runs.kind = kind                            # workers configured, the box's slot taken
    monkeypatch.setattr(WK, "gate_pools", lambda cfg, now=None: [("box", 1), (WK.LOCAL, 1)])
    cut, pool = threading.Event(), Q.StepPool()
    with gate_slots.acquire(runs.cfg, "other", pools=[("box", 1)]):
        try:
            fut = pool.submit(lambda: runs.run(stop=Q._RunStop(threading.Event(), cut), cut=cut))
            pool.sentinel = ("demo", fut) if kind == "sentinel" else ("demo", fut, "tui")
            pool.sentinel_cut = cut
            assert waits.until(runs.started.exists)             # the local gate runs
            assert cut.slot_wait is False
            assert Q._exec_held(runs.cfg, pool, time.monotonic()) is True
            assert not cut.is_set()
            runs.release.touch()
            out = fut.result(timeout=waits.WAIT_S)
        finally:
            runs.release.touch()
            pool.end(timeout=5.0)
    assert out["ok"] is True and not out["interrupted"]
    assert not runs.records() and "submit" not in runs.box.verbs()


# what the fake `ssh` does instead of reaching the worker, and the failure's stage
FAILURES = {
    "ssh": 'case "$*" in *" submit") exit 255;; esac\n',                    # refused submit
    "lost": ('case "$*" in *" attach "*) exit 255;; *" poll "*) '          # given up attached
             'echo \'{"type": "status", "state": "lost"}\'; exit 0;; esac\n'),
}


@pytest.mark.parametrize("stage", sorted(FAILURES))
@pytest.mark.parametrize("kind", KINDS)
def test_a_failed_fresh_run_removes_its_record(runs, kind, stage):
    runs.kind = kind
    runs.box.register(prelude=FAILURES[stage])
    if kind == "sentinel":
        with pytest.raises(RuntimeError, match=rf"\({stage}\)"):
            runs.run()
        last = SN.last_run(runs.cfg, "demo")
        assert last["ok"] is None and f"({stage})" in last["error"]
    else:
        out = runs.run()
        assert out["ok"] is None and f"({stage})" in out["error"]
        event, = runs.state_events()
        assert event["data"]["ok"] is None and "inflight" not in runs.row()
    assert not runs.records() and not runs.red_calls
    assert runs.box.verbs().count("submit") == 1 and "cancel" in runs.box.verbs()


@pytest.mark.parametrize("state", ["submitted", "attached"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_record_of_a_killed_runner_is_adopted_once(runs, kind, state):
    runs.kind = kind
    rec = runs.detach()
    RJ.update(runs.cfg, rec["job_id"], state=state)     # a SIGKILL never says `detached`
    runs.release.touch()
    cfg, pool = runs.cfg, Q.StepPool()
    try:
        ctx = Q._Ctx(cfg, stop=threading.Event(), runner=None, lease=None)
        assert Q._sentinel_step(ctx, pool, []) == "demo"
        assert waits.until(pool.sentinel[1].done)
        Q._sentinel_harvest(cfg, pool)
    finally:
        pool.end(timeout=5.0)
    done, = [r for r in Q.read_journal(cfg) if r["kind"] == f"{kind}_done"]
    assert done["ok"] is True and not runs.records()
    assert len(runs.state_events()) == 1 and [c[0] for c in runs.red_calls] == ["green"]
    assert runs.box.verbs().count("submit") == 1 and "cancel" not in runs.box.verbs()


def test_an_adopted_green_cadence_run_records_its_flaky_ids(runs, tmp_path):
    runs.kind = "cadence"
    first = (f"echo x >> {runs.started}; while [ ! -e {runs.release} ]; do sleep 0.1; done; "
             f"{PY_FAIL}")
    job, calls = _scripted(tmp_path, [first, PY_PASS, PY_PASS])
    runs.pcfg["cadence"] = [{**job, "every_hours": 24, "timeout_s": 3600}]
    rec = runs.detach()
    runs.release.touch()
    out = runs.adopt()
    assert out["ok"] is True and calls() == 3 and not runs.records()
    entry = json.loads(FL.path(runs.cfg).read_text())["projects"]["demo"][FLAKY_ID]
    assert entry["campaigns"] == [CAD.campaign_id("demo", "tui")]
    assert runs.red_calls == [("green", rec["sha"], "cadence:tui")]
    event, = runs.state_events()
    assert event["data"]["ok"] is True and event["data"]["flaky"] == [FLAKY_ID]
