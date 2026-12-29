"""SPEC-0890: a worker job samples its box while it runs.

The process that does the job's work (`worker run-job`, or the local executor's `gate-job`) runs
one `Sampler` thread. Jobs on one box share the box's files (`machine_history.box_sample`), so
they give one row per interval between them, and each job's `done` frame carries the rows taken
since it started. Nothing here starts a process or lists processes, and nothing here fails a
job."""
from __future__ import annotations

import datetime as dt
import re
import socket
import threading

from . import history as H
from . import machine_history as MH
from . import runproc

WAKE_S = 5.0
ROWS_MAX = 1000
_JOIN_S = 10.0


def host_name() -> str:
    """This host's name, safe in a file name."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", socket.gethostname()) or "localhost"


def counts(cfg, executor: str, slots: int) -> dict:
    """`{agents, tests}`: the persona and gate jobs whose job process runs on this host. Under
    `local` the tests are the held gate slots below `slots`; Slurm takes no slot, so there they
    are the running gate jobs of this host."""
    from . import gate_slots
    from . import worker as W
    from . import worker_job as WJ
    me = socket.gethostname()
    found = {"persona": 0, "gate": 0}
    jd = W.jobs_dir(cfg)
    for job in jd.iterdir() if jd.is_dir() else []:
        if (job / "result.json").exists():
            continue                            # finished: not worth reading
        proc = runproc.read_json(job / "proc.json") or {}
        if proc.get("host") != me or not WJ._pid_alive(proc):
            continue
        kind = (runproc.read_json(job / "job.json") or {}).get("kind")
        if kind in found:
            found[kind] += 1
    tests = found["gate"] if executor == "slurm" else \
        sum(1 for h in gate_slots.held(cfg, None) if h["slot"] < slots)
    return {"agents": found["persona"], "tests": tests}


class Sampler:
    def __init__(self, cfg, executor: str, payload: dict):
        from . import gate_slots
        self.cfg, self.executor, self.host = cfg, executor, host_name()
        self.slots = payload.get("host_slots") or gate_slots.settings(cfg)["slots"]
        self.since = dt.datetime.now().astimezone().replace(microsecond=0)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="nw-samples")
        self._thread.start()

    def tick(self) -> None:
        try:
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

    def rows(self) -> list:
        """Stop sampling; this host's rows taken since the job started, the newest
        `ROWS_MAX`."""
        try:
            self.stop()
            return [r for r in MH.read(self.cfg, MH.named_path(self.cfg, self.host))
                    if H._parse_ts(r["at"]) >= self.since][-ROWS_MAX:]
        except Exception:                       # noqa: BLE001 — never fails a job
            return []


def start(cfg, executor: str, payload: dict) -> Sampler | None:
    """A running `Sampler`, or None when it cannot be had."""
    try:
        return Sampler(cfg, executor, payload)
    except Exception:                           # noqa: BLE001 — never fails a job
        return None
