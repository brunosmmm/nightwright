"""SPEC-0890: a worker job samples its box while it runs.

The process that does the job's work (`worker run-job`, or the local executor's `gate-job`) runs
one `Sampler` thread. Jobs on one box share the box's files (`machine_history.box_sample`), so
they give one row per interval between them, and each job's `done` frame carries the rows the
coordinator does not hold yet.

SPEC-0907: the box goes on being sampled between jobs. `ensure_idle` leaves one idle sampler
(`python -m nightwright.agentic.worker_samples`, in a session of its own) per host and data
directory; it holds `machine-sampler-<host>.lock`. Nothing here lists processes, a sample starts
none, and nothing here fails a job."""
from __future__ import annotations

import datetime as dt
import fcntl
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import nightwright

from .. import buildid
from . import history as H
from . import machine_history as MH
from . import runproc
from . import store

WAKE_S = 5.0
ROWS_MAX = 1000
AFTER_ROWS_MAX = 5000               # SPEC-0907: rows of a `done` frame after `machine_after`
AFTER_HOSTS_MAX = MH.HELD_HOSTS_MAX
_JOIN_S = 10.0
IDLE_S = 120.0
IDLE_KEEP = dt.timedelta(days=14)   # without a job, the idle sampler ends
OFF_ENV = "NW_IDLE_SAMPLES"
MODULE = "nightwright.agentic.worker_samples"
_LOCK_TRIES, _LOCK_RETRY_S = 5, 0.05


def host_name() -> str:
    """This host's name, safe in a file name."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", socket.gethostname()) or "localhost"


def lock_path(cfg, host: str) -> Path:
    """Held by the host's idle sampler; its time is the last job's, its text the slot limit."""
    return store.agentic_dir(cfg) / f"machine-sampler-{host}.lock"


def counts(cfg, executor: str, slots: int) -> dict:
    """`{agents, tests}`: the persona and gate jobs whose job process runs on this host. Under
    `local` the tests are the held gate slots below `slots`; Slurm takes no slot, so there they
    are the running gate jobs of this host. SPEC-0907: `busy` is there when any job process of
    this host is alive, or a claimed job has none yet and its `job.lock` is held."""
    from . import gate_slots
    from . import worker as W
    from . import worker_job as WJ
    me = socket.gethostname()
    found = {"persona": 0, "gate": 0}
    busy = False
    jd = W.jobs_dir(cfg)
    for job in jd.iterdir() if jd.is_dir() else []:
        if (job / "result.json").exists():
            continue                            # finished: not worth reading
        proc = runproc.read_json(job / "proc.json") or {}
        if not proc and WJ._lock_held(job):
            busy = True                         # `submit` still reads the bundle, or `gate-job`
        if proc.get("host") != me or not WJ._pid_alive(proc):
            continue
        busy = True
        kind = (runproc.read_json(job / "job.json") or {}).get("kind")
        if kind in found:
            found[kind] += 1
    tests = found["gate"] if executor == "slurm" else \
        sum(1 for h in gate_slots.held(cfg, None) if h["slot"] < slots)
    return {"agents": found["persona"], "tests": tests, **({"busy": True} if busy else {})}


def _after(payload: dict) -> dict | None:
    """`payload.machine_after` as `{host: time}`; None when it is absent or not usable (an older
    coordinator), which gives the frame SPEC-0890 gives."""
    given = payload.get("machine_after")
    if not isinstance(given, dict) or len(given) > AFTER_HOSTS_MAX:
        return None
    out = {host: H._parse_ts(at) if isinstance(at, str) else None for host, at in given.items()}
    return None if None in out.values() else out


class Sampler:
    def __init__(self, cfg, executor: str, payload: dict):
        from . import gate_slots
        self.cfg, self.executor, self.host = cfg, executor, host_name()
        self.slots = payload.get("host_slots") or gate_slots.settings(cfg)["slots"]
        self.after = _after(payload)
        self.since = dt.datetime.now().astimezone().replace(microsecond=0)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="nw-samples")
        self._thread.start()

    def tick(self) -> None:
        try:
            MH.mark_job(self.cfg, self.host)    # SPEC-0907: no idle row over this time
            MH.box_sample(self.cfg, self.host,
                          lambda: counts(self.cfg, self.executor, self.slots),
                          dt.datetime.now().astimezone())
        except Exception:                       # noqa: BLE001 — never fails a job
            pass

    def _run(self) -> None:
        while True:                             # at least once, however short the job
            self.tick()
            if self._stop.wait(WAKE_S):
                return

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(_JOIN_S)
        try:
            MH.mark_job(self.cfg, self.host)
        except Exception:                       # noqa: BLE001 — never fails a job
            pass

    def rows(self) -> list:
        """Stop sampling; the rows of the `done` frame. With `machine_after`, the rows newer
        than the named time, of this host and of each host that has an idle sampler's lock file,
        the newest `AFTER_ROWS_MAX`. Without it, this host's rows since the job started, the
        newest `ROWS_MAX`."""
        try:
            self.stop()
            if self.after is None:
                return [r for r in MH.read(self.cfg, MH.named_path(self.cfg, self.host))
                        if H._parse_ts(r["at"]) >= self.since][-ROWS_MAX:]
            locks = store.agentic_dir(self.cfg).glob("machine-sampler-*.lock")
            hosts = {self.host} | {p.name.removeprefix("machine-sampler-").removesuffix(".lock")
                                   for p in locks}
            found = []
            for host in sorted(hosts):
                after = self.after.get(host)
                found += [r for r in MH.read(self.cfg, MH.named_path(self.cfg, host))
                          if after is None or H._parse_ts(r["at"]) > after]
            found.sort(key=lambda r: H._parse_ts(r["at"]))
            return found[-AFTER_ROWS_MAX:]
        except Exception:                       # noqa: BLE001 — never fails a job
            return []


def start(cfg, executor: str, payload: dict) -> Sampler | None:
    """A running `Sampler`, or None when it cannot be had."""
    try:
        return Sampler(cfg, executor, payload)
    except Exception:                           # noqa: BLE001 — never fails a job
        return None


# ---- SPEC-0907: the idle sampler -------------------------------------------------------------

def ensure_idle(cfg, slots: int | None, *, keep: bool = False) -> None:
    """A job came to this host: say so in the idle sampler's lock file, with the job's slot
    limit (None: the host's own; with `keep`, a persona job, the value already there stays),
    and start the sampler when nobody holds the file. Never raises."""
    try:
        if os.environ.get(OFF_ENV) == "0":
            return
        from . import gate_slots
        host = host_name()
        MH.mark_job(cfg, host)                  # the claim and spool are job time too
        fd = os.open(lock_path(cfg, host), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            os.utime(fd)
            if not (keep and os.fstat(fd).st_size):
                data = str(slots or gate_slots.settings(cfg)["slots"]).encode("ascii")
                os.pwrite(fd, data, 0)
                os.ftruncate(fd, len(data))
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return                          # one runs
        finally:
            os.close(fd)                        # drops the probe's flock
        _spawn(cfg)
    except Exception:                           # noqa: BLE001 — never fails a job
        pass


def _spawn(cfg) -> None:
    env = {**os.environ, "NW_DATA_DIR": str(cfg["data_dir"])}
    if cfg.get("config_dir"):
        env["NW_CONFIG_DIR"] = str(cfg["config_dir"])
    subprocess.Popen([sys.executable, "-m", MODULE], env=env, cwd="/",
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _hold(path: Path) -> int | None:
    """The lock file, flocked for this process's life; None when it is gone or another sampler
    holds it. Tried a few times: a job's probe holds it for a moment."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return None
    for _ in range(_LOCK_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            time.sleep(_LOCK_RETRY_S)
    os.close(fd)
    return None


def _stamp() -> tuple:
    """What the installed files look like, by `stat` alone: the build id is only worked out
    again (which may run git) when this differs."""
    found = []
    for directory, subdirs, files in os.walk(Path(nightwright.__file__).parent):
        subdirs[:] = [d for d in subdirs if d != "__pycache__"]
        for name in files:
            path = os.path.join(directory, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            found.append((path, st.st_mtime_ns, st.st_size, st.st_ino))
    return tuple(sorted(found))


class _Idle:
    """The idle sampler's state between wakes; `fd` holds its lock file."""

    def __init__(self, cfg, host: str, fd: int):
        self.cfg, self.host, self.fd = cfg, host, fd
        self.stamp, self.build = _stamp(), buildid.local()

    def _changed(self) -> bool:
        """Whether another build is installed now. Not asked while a worker update runs."""
        from . import worker as W
        if (W.worker_dir(self.cfg) / "updating").exists():
            return False
        stamp = _stamp()
        if stamp == self.stamp:
            return False
        build = buildid.local()
        self.stamp = stamp
        return build != self.build

    def _slots(self) -> int:
        from . import gate_slots
        try:
            return int(os.pread(self.fd, 32, 0))
        except ValueError:
            return gate_slots.settings(self.cfg)["slots"]

    def wake(self, now: dt.datetime) -> str | None:
        """One wake: why the sampler ends (`gone`: no data directory, `removed`: no lock file,
        `expired`: no job for 14 days, `changed`: other code is installed), else None after
        sampling the box."""
        if not Path(self.cfg["data_dir"]).is_dir():
            return "gone"
        held = os.fstat(self.fd)
        try:
            if os.stat(lock_path(self.cfg, self.host)).st_ino != held.st_ino:
                return "removed"
        except OSError:
            return "removed"
        if now.timestamp() - held.st_mtime > IDLE_KEEP.total_seconds():
            return "expired"
        try:
            if self._changed():
                return "changed"
        except Exception:                       # noqa: BLE001 — half an install: ask again
            pass
        try:
            from . import executors as EX
            executor, slots = EX.configured(self.cfg), self._slots()
            MH.box_sample(self.cfg, self.host, lambda: counts(self.cfg, executor, slots), now)
        except Exception:                       # noqa: BLE001 — a failed sample ends nothing
            pass
        return None


def idle(cfg, *, clock=None, wake_s: float = IDLE_S, stop: threading.Event | None = None) -> str:
    """Sample this host's box every `wake_s` until there is a reason to end (`_Idle.wake`), and
    return it: also `held` (another sampler runs) and `stopped` (`stop` was set)."""
    clock = clock or (lambda: dt.datetime.now().astimezone())
    stop = stop or threading.Event()
    host = host_name()
    fd = _hold(lock_path(cfg, host))
    if fd is None:
        return "held"
    try:
        state = _Idle(cfg, host, fd)
        while True:
            why = state.wake(clock())
            if why:
                return why
            if stop.wait(wake_s):
                return "stopped"
    finally:
        os.close(fd)                            # drops the flock


def main() -> int:
    from ..config import load_config
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    # half a second over: a wake a hair early would miss a row that is 120 s apart under pressure
    if idle(load_config(), wake_s=IDLE_S + 0.5) == "changed":
        try:
            os.execv(sys.executable, [sys.executable, "-m", MODULE])
        except OSError:
            return 1                            # the next job starts another
    return 0


if __name__ == "__main__":
    sys.exit(main())
