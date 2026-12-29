"""SPEC-0515, SPEC-0982: did the kernel kill a process of a gate inside a Slurm job for memory?

Slurm's cgroup (v2) enforces the job's `--mem`; the kernel then SIGKILLs one process of the job
and counts it in `memory.events` `oom_kill`. That process is often a child of the gate, and the
gate itself ends with an ordinary exit code, so the exit code does not decide.

The counters are read from the calling process's own cgroup (`/proc/self/cgroup`, the job's
`.../step_batch/user/task_0` under Slurm 26.05) and each ancestor up to the job's own level (the
directory right under `slurmstepd.scope`), where the job's limit sits. `oom_kill` counts
descendants, so its largest value wins. `oom` of `memory.events.local` counts only the times that
directory's own limit was reached, so the sum tells the job's limit from a smaller one a gate set
for itself. Only inside a Slurm job (`SLURM_JOB_ID` set)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC_CGROUP = Path("/proc/self/cgroup")
# a stand-in cgroup tree for the tests (a job process runs in a subprocess there)
ROOT_ENV, PROC_ENV = "NW_CGROUP_ROOT", "NW_PROC_CGROUP"
SLURM_SCOPE = "slurmstepd.scope"
KILLED = (-9, 137)                  # SIGKILL as a subprocess return code / through a shell


def _dirs() -> list[Path]:
    root = Path(os.environ.get(ROOT_ENV) or CGROUP_ROOT)
    try:
        lines = Path(os.environ.get(PROC_ENV) or PROC_CGROUP).read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return []
    rel = next((ln.split(":", 2)[2] for ln in lines if ln.startswith("0::")), None)
    if not rel:
        return []
    parts = [p for p in rel.strip("/").split("/") if p]
    stop = len(parts)
    if SLURM_SCOPE in parts:        # up to the job's own level, never other jobs' ancestors
        stop = min(len(parts), parts.index(SLURM_SCOPE) + 2)
    else:
        return [root.joinpath(*parts)]
    return [root.joinpath(*parts[:i]) for i in range(len(parts), stop - 1, -1)]


def _number(path: Path, key: str) -> int | None:
    """The value of `key` in a cgroup's `key value` file, None when it is not there."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for ln in text.splitlines():
        k, _, val = ln.partition(" ")
        if k == key and val.strip().isdigit():
            return int(val.strip())
    return None


@dataclass(frozen=True)
class Counts:
    """The job's counters at one moment: processes killed, and the times a limit of the job
    itself was reached (None when the kernel does not show it)."""
    kills: int
    limit_hits: int | None


def counts() -> Counts | None:
    """The job cgroup's counters, or None outside a Slurm job or when unreadable."""
    if not os.environ.get("SLURM_JOB_ID"):
        return None
    dirs = _dirs()
    kills = [v for v in (_number(d / "memory.events", "oom_kill") for d in dirs) if v is not None]
    if not kills:
        return None
    hits = [_number(d / "memory.events.local", "oom") for d in dirs]
    return Counts(max(kills), None if None in hits else sum(hits))


def limit_mb() -> int | None:
    """The job's memory limit in MB: the smallest one on the way up to the job's level."""
    found = []
    for d in _dirs():
        try:
            text = (d / "memory.max").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text.isdigit():
            found.append(int(text) // 2**20)
    return min(found) if found else None


def verdict(before: Counts | None, exit_code: int | None, *, shared: bool = False,
            timed_out: bool = False, request_mb: int | None = None) -> tuple[bool, str] | None:
    """What a memory kill since `before` means for a failed gate: `(its own, the log line)`, or
    None when nothing was killed. `shared`: other gates ran in the job at the same time.
    `request_mb` is named when the job's limit cannot be read."""
    after = counts() if before is not None else None
    if after is None or after.kills <= before.kills:
        return None
    mb = limit_mb() or request_mb
    limit = f"its job's memory limit ({mb} MB)" if mb else "its job's memory limit"
    reached = (before.limit_hits is None or after.limit_hits is None
               or after.limit_hits > before.limit_hits)
    ended = "nw stopped it at its timeout" if timed_out else f"exit code {exit_code}"
    if exit_code in KILLED and not timed_out:       # the gate itself was killed
        if reached:
            return True, f"out of memory: the kernel killed this gate at {limit}"
        return True, ("out of memory: the kernel killed this gate because the machine ran out, "
                      f"below {limit}")
    if shared:
        return False, ("memory kill: the kernel killed a process in this job for memory while "
                       "this gate ran beside others; it cannot be told whose it was, so this "
                       f"gate counts as an ordinary failure ({ended}, job limit "
                       f"{f'{mb} MB' if mb else 'unknown'})")
    if not reached:
        return False, (f"memory kill: the kernel killed a process of this gate, but {limit} was "
                       "not reached: a smaller limit set inside the gate was, or the machine "
                       f"ran out; this gate counts as an ordinary failure ({ended})")
    return True, f"out of memory: the kernel killed a process of this gate at {limit}; {ended}"
