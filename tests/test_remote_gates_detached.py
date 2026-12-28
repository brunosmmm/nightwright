"""SPEC-0634: `run_detached` (`nw gate run`, the sentinel, cadence) submits and re-attaches, so
its job survives a sleeping coordinator; every exit without a result cancels the job."""
import json
import os
import signal
import sys
import threading
import time

import pytest
import waits
from click.testing import CliRunner
from remote_support import CID, Remote, World, _gate, _git, _script
from remote_support import _short_runtime_dir  # noqa: F401 -- autouse

from nightwright.agentic import gates as G
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_gates as RG
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import sentinel as SN
from nightwright.cli import cli

pytestmark = pytest.mark.remote

ASYNC = {"protocol": "nw.job.v1", "features": ["async", "lease:none"], "git": "git version 2"}


# relay up to the first `gate` frame, then die. The orphaned child must not keep the
# coordinator's stderr pipe (a real `ssh` client takes its pipes with it)
DROP = """import os, subprocess, sys
p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
for line in p.stdout:
    sys.stdout.buffer.write(line)
    sys.stdout.buffer.flush()
    if b'"type": "gate"' in line:
        os._exit(255)
"""


class Box:
    """A loopback worker and a two-gate project whose second gate waits for `release`."""

    def __init__(self, tmp_path, monkeypatch, info=ASYNC):
        self.w = World(tmp_path)
        self.r = Remote(self.w)
        self.calls = tmp_path / "calls"
        self.release, self.runs = tmp_path / "release", tmp_path / "runs"
        self.gates_dir = tmp_path / "logs"
        self.w.project["gates"] = [
            _gate("one", "echo one"),
            _gate("two", f"echo x >> {self.runs}; while [ ! -e {self.release} ]; do sleep 0.1; "
                         f"done; echo two", timeout_s=3600)]
        self.register(info=info)
        self.asleep = 0.0               # what the wall clock leads the monotonic one by
        monkeypatch.setattr(RG, "_now", lambda: time.time() + self.asleep)
        monkeypatch.setattr(RJ, "_wall", lambda: time.time() + self.asleep)
        monkeypatch.setattr(RG, "BACKOFF_START_S", 0.1)
        # the best-effort cancel must not time out on a loaded test box
        monkeypatch.setattr(RG, "CANCEL_GRACE_S", waits.WAIT_S)

    def register(self, *, info=ASYNC, prelude=""):
        ssh = _script(self.w.tmp / "ssh-log",
                      f'echo "$*" >> {self.calls}\n{prelude}exec {self.r.ssh} "$@"')
        self.r.register(ssh=ssh, info=info)

    def drop_once(self):
        """The first `gate-job` or `attach` stream dies after it relayed a `gate` frame."""
        flag, drop = self.w.tmp / "dropped", self.w.tmp / "drop_once.py"
        drop.write_text(DROP)
        self.register(prelude=(
            f'case "$*" in *gate-job*|*" attach "*) if [ ! -e {flag} ]; then : > {flag}; '
            f'exec {sys.executable} {drop} {self.r.ssh} "$@"; fi;; esac\n'))

    def run(self, stop=None, **kw):
        return RG.run_detached("box", self.w.project, self.w.state, self.w.cfg, 1,
                               self.gates_dir, stop=stop, **kw)

    def verbs(self):
        lines = self.calls.read_text().splitlines() if self.calls.exists() else []
        return [ln.split()[3] for ln in lines]


def test_a_dropped_connection_and_a_sleep_do_not_cancel_the_job(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch)
    box.drop_once()
    followed = []

    def backoff(seconds, stop):
        # while the job is followed: a code-change exec must find nothing here to detach
        assert not RG._ATTACHED
        assert not list(RJ.jobs_dir(box.w.cfg).glob("*.json"))
        followed.append(seconds)
        box.asleep += RJ.DEFAULT_JOB_LEASE_S + 100 if not box.release.exists() else 0
        box.release.touch()
        time.sleep(seconds)
        return False
    monkeypatch.setattr(RG, "_sleep", backoff)
    run = box.run()
    assert followed and run.ok and not run.interrupted
    assert [r.name for r in run.results] == ["one", "two"]
    assert box.runs.read_text() == "x\n"
    assert box.verbs().count("submit") == 1 and box.verbs().count("attach") >= 2
    assert "gate-job" not in box.verbs() and "cancel" not in box.verbs()
    assert not list(RJ.jobs_dir(box.w.cfg).glob("*.json"))


# ---- path selection -------------------------------------------------------------------------

def test_an_async_ssh_worker_takes_the_submit_path(tmp_path, monkeypatch):
    taken = []
    run = G.GateRun(1, True, (), "", 0.0)
    rec = {"name": "box", "enabled": True, "draining": False, "info": ASYNC}
    monkeypatch.setattr(RG.WK, "load", lambda cfg: [rec])
    monkeypatch.setattr(RG.WK, "placeable", lambda r: True)
    monkeypatch.setattr(RG, "prepare", lambda *a, **k: {})
    monkeypatch.setattr(RG, "_run_standalone", lambda *a: taken.append("standalone") or run)
    assert RG.run_detached("box", {}, {"id": "C-1"}, {}, 1, tmp_path) is run
    assert taken == ["standalone"]


@pytest.mark.parametrize("worker", [{"info": {"features": []}}, {}])
def test_a_standalone_job_for_a_worker_without_async_is_a_transport_failure(tmp_path,
                                                                           monkeypatch, worker):
    """SPEC-0520: nothing is sent, the worker gets no cooldown."""
    sent = []
    rec = {"name": "box", "enabled": True, "draining": False, **worker}
    monkeypatch.setattr(RG.WK, "load", lambda cfg: [rec])
    monkeypatch.setattr(RG.WK, "placeable", lambda r: True)
    monkeypatch.setattr(RG, "prepare", lambda *a, **k: sent.append("prepare"))
    monkeypatch.setattr(RG, "set_cooldown", lambda *a: sent.append("cooldown"))
    with pytest.raises(RG.RemoteFailure) as e:
        RG.run_detached("box", {}, {"id": "C-1"}, {}, 1, tmp_path)
    assert (e.value.stage, e.value.cooldown) == ("registry", False)
    assert "nw workers check box" in e.value.error
    assert sent == []


# ---- every exit without a result cancels ----------------------------------------------------

def _cancelled_on_the_worker(box):
    def done():
        for f in box.r.wdata.glob("agentic/worker/jobs/*/frames.jsonl"):
            return '"interrupted": true' in f.read_text()
        return False
    assert waits.until(done)
    assert "cancel" in box.verbs()


def _gate_two_running(box):
    return box.runs.exists() and (box.gates_dir / "001-one.log").exists()


def test_a_stop_mid_gate_cancels_the_job(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch)
    stop = threading.Event()
    t = threading.Thread(target=lambda: (waits.until(lambda: _gate_two_running(box)),
                                         stop.set()), daemon=True)
    t.start()
    run = box.run(stop=stop)
    waits.join(t)
    assert run.interrupted and not run.ok
    assert [r.name for r in run.results] == ["one"]
    _cancelled_on_the_worker(box)


def test_a_cancel_on_the_worker_ends_the_run_interrupted_without_cooldown(tmp_path, monkeypatch):
    """SPEC-0642: `nw worker cancel` while a gate runs, with no coordinator stop."""
    box = Box(tmp_path, monkeypatch)

    def cancel_on_the_worker():
        assert waits.until(lambda: _gate_two_running(box))
        (job,) = box.r.wdata.glob("agentic/worker/jobs/*")
        RG._cancel(box.r.record(), job.name)
    t = threading.Thread(target=cancel_on_the_worker, daemon=True)
    t.start()
    run = box.run()                             # raises no RemoteFailure
    waits.join(t)
    assert run.interrupted and not run.ok
    assert [r.name for r in run.results] == ["one", "two"]    # `two`: cut by the cancel
    assert box.r.record()["cooldown_until"] is None


def test_a_run_the_worker_cut_short_on_its_own_still_fails_with_cooldown(tmp_path, monkeypatch):
    """SPEC-0642 (`_Job._done`, standalone): an interrupted `done` frame that does not say the
    cancel was asked for (signal, expired lease) blames the worker."""
    box = Box(tmp_path, monkeypatch)
    frame = RG._frame

    def unmarked(line, job_id):
        got = frame(line, job_id)
        got.pop("cancel_requested", None)
        return got
    monkeypatch.setattr(RG, "_frame", unmarked)

    def cut_on_the_worker():
        assert waits.until(lambda: _gate_two_running(box))
        (job,) = box.r.wdata.glob("agentic/worker/jobs/*")
        RG._cancel(box.r.record(), job.name)
    t = threading.Thread(target=cut_on_the_worker, daemon=True)
    t.start()
    with pytest.raises(RG.RemoteFailure) as e:
        box.run()
    waits.join(t)
    assert (e.value.stage, e.value.cooldown) == ("interrupted", True)
    assert box.r.record()["cooldown_until"] is not None


def test_a_stop_cancels_while_an_ssh_master_holds_the_attach_pipes(tmp_path, monkeypatch):
    """A ControlMaster outlives the killed `ssh` client and keeps its stderr: the cancel must
    not wait for it."""
    box = Box(tmp_path, monkeypatch)
    pid = tmp_path / "master.pid"
    box.register(prelude=(f'case "$*" in *" attach "*) if [ ! -e {pid} ]; then '
                          f'setsid sleep 600 </dev/null >/dev/null & echo $! > {pid}; '
                          f'fi;; esac\n'))
    stop = threading.Event()
    out = []
    t = threading.Thread(target=lambda: out.append(box.run(stop=stop)), daemon=True)
    t.start()
    try:
        assert waits.until(lambda: _gate_two_running(box) and pid.exists())
        stop.set()
        waits.join(t)
        assert out[0].interrupted
        _cancelled_on_the_worker(box)
    finally:
        if pid.exists():
            os.kill(int(pid.read_text()), signal.SIGKILL)


def test_a_keyboard_interrupt_cancels_the_job_and_leaves_no_file(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch)

    class Interrupt:
        def is_set(self):
            if _gate_two_running(box):
                raise KeyboardInterrupt
            return False
    with pytest.raises(KeyboardInterrupt):
        box.run(stop=Interrupt())
    _cancelled_on_the_worker(box)
    assert not list(box.gates_dir.glob("001-*"))


@pytest.mark.parametrize("stopped", [False, True])
def test_a_lost_submit_reply_cancels_the_job(tmp_path, monkeypatch, stopped):
    box = Box(tmp_path, monkeypatch)
    stop = threading.Event()
    box.register(prelude=f'case "$*" in *" submit"*) {box.r.ssh} "$@" >/dev/null; exit 255;; esac\n')
    if stopped:                             # a stop during the upload wins over the failure
        submit = RG._submit
        monkeypatch.setattr(RG, "_submit", lambda *a, **k: stop.set() or submit(*a, **k))
        assert box.run(stop=stop).interrupted
        assert not RG.WK.load(box.w.cfg)[0].get("cooldown_until")
    else:
        with pytest.raises(RG.RemoteFailure) as e:
            box.run()
        assert e.value.stage == "ssh"
    _cancelled_on_the_worker(box)
    assert not list(box.gates_dir.glob("001-*"))


def test_a_big_bundle_reaches_a_submit_that_reads_late(tmp_path, monkeypatch):
    """Far more than a pipe buffer is still unsent when the upload loop's first `communicate`
    times out: the retries must go on writing it."""
    box = Box(tmp_path, monkeypatch)
    (box.w.repo / "big.bin").write_bytes(os.urandom(2 << 20))
    _git(box.w.repo, "add", "big.bin")
    _git(box.w.repo, "commit", "-q", "-m", "big")
    box.register(prelude='case "$*" in *" submit"*) sleep 1;; esac\n')
    box.release.touch()
    upload, sent = RG._upload, []
    monkeypatch.setattr(RG, "_upload",
                        lambda argv, data, *a: sent.append(len(data)) or upload(argv, data, *a))
    run = box.run(stop=threading.Event())
    assert run.ok and [r.name for r in run.results] == ["one", "two"]
    assert len(sent) == 1 and sent[0] > 2 << 20
    assert "submit" in box.verbs() and "cancel" not in box.verbs()


def test_a_stop_cuts_a_hung_submit(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch)
    monkeypatch.setattr(RG, "STOP_GRACE_S", 0.3)
    box.register(prelude='case "$*" in *" submit"*) exec sleep 600;; esac\n')
    stop = threading.Event()
    t = threading.Thread(target=lambda: waits.until(lambda: "submit" in box.verbs())
                         and stop.set(), daemon=True)
    t.start()
    began = time.monotonic()
    assert box.run(stop=stop).interrupted
    waits.join(t)
    assert time.monotonic() - began < waits.WAIT_S and "cancel" in box.verbs()


@pytest.mark.parametrize("ago,given_up", [(100, False), (100_000, True), (None, True)])
def test_after_a_sleep_a_job_that_started_unseen_is_timed_from_its_start(tmp_path, monkeypatch,
                                                                         ago, given_up):
    c = {"wall": 1_800_000_000.0}
    monkeypatch.setattr(RG, "_now", lambda: c["wall"])
    monkeypatch.setattr(RJ, "_wall", lambda: c["wall"])
    monkeypatch.setattr(RJ, "_mono", lambda: 1000.0)
    monkeypatch.setattr(RG, "poll", lambda *a, **k: "running")
    cfg = {"data_dir": str(tmp_path)}
    rec = {"job_id": "J", "campaign": "C-1", "lease": "none", "timeout_s": 600,
           "deadline_at": RJ.iso(c["wall"] + 6 * 3600)}
    job = RG._Job(cfg, {"name": "box"}, rec, {}, 1, gates_dir=tmp_path)
    c["wall"] += 7 * 3600                   # asleep
    at = None if ago is None else c["wall"] - ago
    frames = [] if at is None else [{"type": "started", "job_id": "J", "at": RJ.iso(at)}]
    monkeypatch.setattr(RG, "_call", lambda *a, **k: (0, frames, b""))
    assert job.past_deadline() is given_up
    if not given_up:
        ttl = RJ.settings(cfg)["worker_ttl_s"]
        assert job.started and job.deadline == pytest.approx(at + 600 + ttl, abs=1)


def test_an_unreachable_worker_past_the_ttl_is_given_up_and_cancelled(tmp_path, monkeypatch):
    box = Box(tmp_path, monkeypatch)
    box.w.cfg["agentic"]["workers"] = {"worker_ttl_s": 0.5}
    flag = tmp_path / "gone"
    box.register(prelude=(f'case "$*" in *" attach "*|*" poll "*) if [ ! -e {flag} ]; then '
                          f'exit 255; fi;; *" cancel "*) : > {flag};; esac\n'))
    with pytest.raises(RG.RemoteFailure) as e:
        box.run()
    assert e.value.stage == "unreachable" and e.value.cooldown
    _cancelled_on_the_worker(box)
    assert not list(box.gates_dir.glob("001-*"))


@pytest.mark.parametrize("started,stage", [(False, "slurm_pending"), (True, "deadline")])
def test_a_lease_free_job_is_given_up_at_its_own_deadline(tmp_path, monkeypatch, started, stage):
    """Queued in Slurm: `max_pending_s` from the submit. Started: `timeout_s + worker_ttl_s` from
    the start. The real attach and deadline logic decide; `attach` and `poll` are faked."""
    box = Box(tmp_path, monkeypatch)
    max_pending = 1000                      # well under `timeout_s + worker_ttl_s`
    box.w.cfg["agentic"]["slurm"] = {"max_pending_s": max_pending}
    frame = '{"schema":"nw.job.frame.v1","job_id":"%s",'
    frames = [frame + '"type":"slot_wait","n":1,"reason":"Resources"}']
    if started:
        frames.append(frame + '"type":"started","n":2,"slot_wait_s":1}')
    emit = "".join(f"printf '{f}\\n' \"$5\"; " for f in frames)
    flag = tmp_path / "cancelled"           # after the cancel, its `attach` is the real one
    box.register(prelude=(
        f'case "$4" in attach) if [ ! -e {flag} ]; then {emit}exec sleep 600; fi;; '
        f"""poll) echo '{{"type":"status","state":"running"}}'; exit 0;; """
        f'cancel) : > {flag};; esac\n'))
    feed, spans = RG._Job.feed, []

    def fed(job, got):
        out = feed(job, got)
        if got["type"] == ("started" if started else "slot_wait"):
            span = job.timeout_s + RJ.settings(job.cfg)["worker_ttl_s"] if started \
                else max_pending
            assert job.timeout_s > max_pending
            assert job.deadline - RG._now() == pytest.approx(span, abs=60)
            spans.append(span)
            box.asleep += span + 60         # past it
        return out
    monkeypatch.setattr(RG._Job, "feed", fed)
    with pytest.raises(RG.RemoteFailure) as e:
        box.run()
    assert len(spans) == 1
    assert e.value.stage == stage and not e.value.cooldown
    _cancelled_on_the_worker(box)


# ---- waking up with the deadline passed ---------------------------------------------------------

def test_after_a_sleep_an_unreachable_worker_has_until_the_ttl(tmp_path, monkeypatch):
    c = {"wall": 1_800_000_000.0, "mono": 1000.0}
    monkeypatch.setattr(RG, "_now", lambda: c["wall"])
    monkeypatch.setattr(RJ, "_wall", lambda: c["wall"])
    monkeypatch.setattr(RJ, "_mono", lambda: c["mono"])
    polls = []
    monkeypatch.setattr(RG, "poll", lambda *a, **k: polls.append(a))
    cfg = {"data_dir": str(tmp_path)}
    ttl = RJ.settings(cfg)["worker_ttl_s"]
    rec = {"job_id": "J", "campaign": "C-1", "deadline_at": RJ.iso(c["wall"] + 600)}
    job = RG._Job(cfg, {"name": "box"}, rec, {}, 1, gates_dir=tmp_path)
    c["wall"] += 4000                       # asleep
    assert not job.past_deadline()
    assert not job.past_deadline() and len(polls) == 1      # not one ssh per attach turn
    c["wall"] += ttl - 1
    c["mono"] += ttl - 1
    assert not job.past_deadline()
    c["wall"] += 2
    c["mono"] += 2
    assert job.past_deadline()
    awake = RG._Job(cfg, {"name": "box"}, {**rec, "deadline_at": RJ.iso(c["wall"] - 1)}, {}, 1,
                    gates_dir=tmp_path)
    assert awake.past_deadline()            # never slept: given up at once


# ---- the same result as `gate-job` --------------------------------------------------------------

@pytest.mark.parametrize("keep_changed", [True, False])
def test_changed_logs_and_accounting_of_a_standalone_job(tmp_path, monkeypatch, keep_changed):
    """`False` is the sentinel's and cadence's: a gate that writes files fails with `tree`."""
    frame = RG._frame

    def from_slurm(line, job_id):
        got = frame(line, job_id)
        return {**got, "slurm_job_id": 7} if got["type"] == "done" else got
    monkeypatch.setattr(RG, "_frame", from_slurm)
    monkeypatch.setattr(RG, "_poll_status", lambda w, j: {"slurm": {"job_id": 7}})
    box = Box(tmp_path, monkeypatch)
    box.w.project["gates"] = [_gate("w", "echo out; echo new > written.txt"),
                              _gate("red", "echo boom; exit 3")]
    if not keep_changed:
        with pytest.raises(RG.RemoteFailure) as e:
            box.run(keep_changed=False)
        assert (e.value.stage, e.value.cooldown) == ("tree", False)
        assert not list(box.gates_dir.glob("001-*"))
        return
    run = box.run(keep_changed=True)
    assert (run.ok, run.changed, run.interrupted) == (False, ("written.txt",), False)
    assert [(r.name, r.ok, r.exit_code) for r in run.results] == [("w", True, 0),
                                                                  ("red", False, 3)]
    assert [json.loads(p.read_text())["resources"]["slurm"]
            for p in sorted(box.gates_dir.glob("001-*.json"))] == [{"job_id": 7}] * 2


def test_a_standalone_job_accounts_and_reports_infra_without_a_campaign(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(RG, "accounting", lambda cfg, w, j, frame, d, seq, res: seen.append(d))
    cfg = {"data_dir": str(tmp_path)}
    rec = {"job_id": "J", "campaign": "no-such-campaign", "gates": ["g"]}
    gates = {"gates": [{"name": "g", "cmd": "true", "required": True}]}

    def job():
        return RG._Job(cfg, {"name": "box"}, rec, gates, 1, gates_dir=tmp_path, keep_changed=True)
    done = job()
    done.order = []
    assert done.feed({"type": "done", "n": 1, "ok": True, "duration_s": 1.0,
                      "slot_wait_s": 0.0, "changed": ["f"]}).changed == ("f",)
    assert seen == [tmp_path]
    oom = job().feed({"type": "error", "n": 1, "stage": "slurm", "infra": True,
                      "slurm_state": "OUT_OF_MEMORY"})
    assert [(r.name, r.ok, r.infra) for r in oom.results] == [("g", False, "oom")]


# ---- signals -------------------------------------------------------------------------------------

@pytest.fixture
def hup():
    """A harmless previous SIGHUP handler, so a missing one never kills the test process."""
    prev = signal.signal(signal.SIGHUP, lambda *a: None)
    yield
    signal.signal(signal.SIGHUP, prev)


def _sentinel_cli(monkeypatch, run):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: {"data_dir": "/nonexistent"})
    monkeypatch.setattr(P, "project_config", lambda *a, **k: {})
    monkeypatch.setattr(SN, "read", lambda *a, **k: {"reuses_since_green": 0,
                                                     "force_full_close": False})
    monkeypatch.setattr(SN, "run", run)
    return CliRunner().invoke(cli, ["queue", "sentinel", "run", "--project", "demo"],
                              catch_exceptions=False)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_to_the_sentinel_run_cancels_the_worker_job(tmp_path, monkeypatch, hup, sig):
    box = Box(tmp_path, monkeypatch)

    def run(cfg, project, *, project_cfg, stop, cut, confirm_episode):
        assert cut is stop
        t = threading.Thread(target=lambda: (waits.until(lambda: _gate_two_running(box)),
                                             os.kill(os.getpid(), sig)), daemon=True)
        t.start()
        got = box.run(stop=stop)
        waits.join(t)
        return {"interrupted": got.interrupted, "ok": False, "sha": "a" * 40, "results": [],
                "suspects": [], "episode_job": None, "red_episode": None}
    r = _sentinel_cli(monkeypatch, run)
    assert "interrupted" in r.output
    _cancelled_on_the_worker(box)


def test_the_sentinel_run_leaves_an_ignored_sighup_ignored(monkeypatch):
    prev = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    seen = []
    try:
        _sentinel_cli(monkeypatch, lambda *a, **k: seen.append(signal.getsignal(signal.SIGHUP))
                      or {"interrupted": False, "ok": True, "sha": "a" * 40, "results": [],
                          "suspects": [], "episode_job": None, "red_episode": None})
    finally:
        signal.signal(signal.SIGHUP, prev)
    assert seen == [signal.SIG_IGN]


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_to_the_runner_cancels_its_sentinel_job(tmp_path, monkeypatch, hup, sig):
    """The runner launches the sentinel on its own thread; only what says one is due is faked. A
    slow cancel: with no campaign in flight the runner still waits for the run to end."""
    box = Box(tmp_path, monkeypatch)
    box.register(prelude='case "$*" in *" cancel "*) sleep 7;; esac\n')     # past `pool.end`
    cfg = {"data_dir": str(tmp_path / "runner"), "config_dir": str(tmp_path / "runner-cfg")}
    got = []

    def sentinel(cfg_, project, *, project_cfg, stop, cut, durable):
        run = box.run(stop=stop)
        got.append(run)
        return {"project": project, "sha": box.w.base, "ok": False, "results": [],
                "interrupted": run.interrupted, "suspects": [], "failing": []}
    # SPEC-0847: only a project with a required close gate is run, and the reuse trigger is read
    # only of one with reuse state
    pcfg = {"project": "demo", "base": "main", "_root": str(box.w.repo),
            "gates": [{"name": "g", "cmd": "true", "required": True}]}
    monkeypatch.setattr(P, "project_config", lambda *a, **k: pcfg)
    monkeypatch.setattr(SN, "projects", lambda *a: ["demo"])
    monkeypatch.setattr(SN, "candidates", lambda *a: ["demo"])
    SN._write(SN.state_path(cfg, "demo"), SN.empty_state())
    monkeypatch.setattr(SN, "check_due", lambda *a, **k: not got)
    monkeypatch.setattr(SN, "time_due", lambda *a, **k: False)
    monkeypatch.setattr(SN, "running", lambda *a: False)
    monkeypatch.setattr(SN, "backoff", lambda *a, **k: None)
    monkeypatch.setattr(SN, "run", sentinel)
    t = threading.Thread(target=lambda: waits.until(lambda: _gate_two_running(box))
                         and os.kill(os.getpid(), sig), daemon=True)
    t.start()
    Q.run(cfg, max_ticks=600, poll_interval_s=0.1, reexec=False)
    waits.join(t)
    assert [r.interrupted for r in got] == [True]
    _cancelled_on_the_worker(box)


def test_the_runner_leaves_an_ignored_sighup_ignored(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg")}
    prev = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    seen = []
    try:
        Q.run(cfg, max_ticks=1, poll_interval_s=0.05, reexec=False,
              on_tick=lambda r: seen.append(signal.getsignal(signal.SIGHUP)))
    finally:
        signal.signal(signal.SIGHUP, prev)
    assert seen == [signal.SIG_IGN]
