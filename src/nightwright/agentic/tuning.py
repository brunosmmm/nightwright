"""SPEC-0974: setting advice, the pure rules.

`Slots` and `Memory` hold the facts `tuning_facts` collects; `advise` gives one finding per setting
and machine, `check` compares an applied change with its promise. Nothing here reads or writes."""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field

from .local_memory import MIN_MB
from .resource_meter import PRESSED

WINDOW = dt.timedelta(days=14)
CHECK_AFTER = dt.timedelta(days=7)
CHECK_FINAL = dt.timedelta(days=28)
MIN_DAYS, MIN_HOURS, MIN_RUNS = 5, 20, 30
WAIT_H = 4.0                        # of slot waiting, or of time held by a usage limit
BAD_EVENTS = 3
PRESSURE_SHARE = 0.10
OWN_KILLS, MACHINE_KILLS = 3, 2
ROOM = 1.25                         # free memory for one more run, over its p95 peak
CPU_P90, MEM_STALL_P95, IO_STALL_P95 = 0.75, 0.05, 0.20
AT_LIMIT = 0.95                     # a peak this close to the limit: killed at its own limit
QUEUED_S = 60                       # SPEC-0979: a job Slurm kept longer than this waited
QUEUED_SHARE, MIN_JOBS = 0.10, 10   # under this share waiting, of at least these jobs
STEP_MB = 500
RAM_CAP = 0.75
_STALLS = (("cpu_stall", "cpu"), ("mem_stall", "memory"), ("io_stall", "io"))
NAMES = {"agent_slots": "agent slots", "test_slots": "test slots", "run_memory": "run memory limit"}


@dataclass
class Run:
    id: str
    kind: str                       # persona | gate
    start: dt.datetime
    end: dt.datetime
    machine: str = "local"
    peak_mb: float | None = None
    limit_mb: int | None = None
    oom_kills: int = 0
    oom: str = ""                   # what nw said about a memory kill
    infra: str | None = None
    timed_out: bool = False
    role: str | None = None
    model: str | None = None
    backend: str | None = None
    cost: float = 0.0
    # SPEC-0979: of a gate run on a worker; None where the event did not say
    queue_s: float | None = None    # the job's wait on the worker (under Slurm, its queue)
    host: str | None = None         # the node it ran on, as sample rows name it
    job: str | None = None          # one for all results of a `gate` event
    job_start: dt.datetime | None = None
    job_end: dt.datetime | None = None


@dataclass
class Slots:
    setting: str                    # agent_slots | test_slots
    machine: str
    current: int
    periods: list = field(default_factory=list)     # (start, end, full, limit) of this pool
    samples: list = field(default_factory=list)     # machine sample rows, `at` a datetime
    waits: list = field(default_factory=list)       # (item, start, end): waits for this kind of slot
    limits: list = field(default_factory=list)      # (start, end) of usage limits and usage holds
    limited: list = field(default_factory=list)     # (item, start, end): held by a limit or hold
    runs: list = field(default_factory=list)        # `Run`s of this kind on this machine
    costs: list = field(default_factory=list)       # `Run`s with a cost, for the limit finding
    limited_backends: dict = field(default_factory=dict)    # backend -> [(start, end)]
    low: list = field(default_factory=list)         # (start, end): low disk or temporary space
    measured: bool = True
    top: int = 16
    slurm: bool = False             # SPEC-0979: rows and jobs are of the nodes Slurm picked


@dataclass
class Memory:
    current: int | None             # MB; None: no limit
    ram_mb: int | None
    runs: list = field(default_factory=list)        # `Run`s on the runner's machine
    machine: str = "local"
    setting: str = "run_memory"


# ---- intervals --------------------------------------------------------------------------------

def union(spans) -> list:
    out: list = []
    for a, b in sorted((a, b) for a, b in spans if b > a):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def intersect(left, right) -> list:
    right = union(right)
    return [(max(a, c), min(b, d)) for a, b in union(left) for c, d in right
            if max(a, c) < min(b, d)]


def subtract(spans, holes) -> list:
    holes, out = union(holes), []
    for a, b in union(spans):
        for c, d in holes:
            if d <= a or c >= b:
                continue
            if c > a:
                out.append((a, c))
            a = d
        if a < b:
            out.append((a, b))
    return out


def seconds(spans) -> float:
    return sum((b - a).total_seconds() for a, b in spans)


def _within(at, spans) -> bool:
    return any(a <= at < b for a, b in spans)


def _covers(sample: dict) -> tuple:
    """The time a sample row speaks for. A row merged by age (`machine_history.thin`, `n` over 1)
    starts at `at`; a single sample ends there, its shares being over the `span_s` before."""
    at, span = sample["at"], dt.timedelta(seconds=sample.get("span_s") or 0)
    return (at, at + span) if (sample.get("n") or 1) > 1 else (at - span, at)


def _touches(sample: dict, spans) -> bool:
    a, b = _covers(sample)
    if a == b:
        return _within(a, spans)
    return any(a < d and c < b for c, d in spans)


def _percentile(values, p) -> float | None:
    """Nearest rank; None without values."""
    have = sorted(v for v in values if v is not None)
    return have[max(math.ceil(p * len(have)) - 1, 0)] if have else None


# ---- facts of one run or sample ---------------------------------------------------------------

def kill_kind(run: Run) -> str | None:
    """`own` (killed at the run's own limit), `machine` (the machine ran out) or None."""
    if not (run.oom or run.oom_kills > 0 or run.infra == "oom"):
        return None
    if "killed at the local memory limit" in run.oom:
        return "own"
    if "machine ran out" in run.oom:
        return "machine"
    if run.limit_mb and run.peak_mb is not None and run.peak_mb >= AT_LIMIT * run.limit_mb:
        return "own"
    return "machine"


def _share(sample: dict, key: str, peak: bool):
    """A share of a row; with `peak`, the highest one of the samples merged into it."""
    top = (sample.get("peak") or {}).get(key) if peak else None
    return sample.get(key) if top is None else top


def pressured(sample: dict, peak: bool = False) -> bool:
    """SPEC-0884's pressure thresholds, on the stall shares of one row."""
    return any((_share(sample, key, peak) or 0.0) >= PRESSED[name] / 100 for key, name in _STALLS)


# ---- slots ------------------------------------------------------------------------------------

def _counted(f: Slots, since, now) -> tuple:
    """`(periods at the current value, full ones, samples inside them)`."""
    at_value = [(max(a, since), min(b, now), full) for a, b, full, limit in f.periods
                if limit == f.current]
    periods = union((a, b) for a, b, _ in at_value)
    full = union((a, b) for a, b, full in at_value if full)
    samples = [s for s in f.samples if _touches(s, periods)]
    return periods, full, samples


def _running(f: Slots) -> str:
    return "agents" if f.setting == "agent_slots" else "tests"


def _had(f: Slots, periods, samples) -> dict:
    return {"days": len({s["at"].date() for s in samples}),
            "hours": seconds(intersect([_covers(s) for s in samples
                                        if (s.get(_running(f)) or 0) > 0], periods)) / 3600}


def _waiting(f: Slots, periods, full) -> tuple:
    """`(seconds of slot waiting, of them with exactly one item waiting, items held up)`."""
    scope = subtract(periods if f.setting == "agent_slots" else full, f.limits)
    by_item: dict = {}
    for item, a, b in f.waits:
        by_item.setdefault(item, []).append((a, b))
    by_item = {i: got for i, spans in by_item.items() if (got := intersect(spans, scope))}
    edges = sorted((t, step) for spans in by_item.values() for a, b in spans
                   for t, step in ((a, 1), (b, -1)))
    any_s = one_s = 0.0
    count, last = 0, None
    for t, step in edges:
        if count > 0:
            any_s += (t - last).total_seconds()
        if count == 1:
            one_s += (t - last).total_seconds()
        count, last = count + step, t
    return any_s, one_s, len(by_item)


def _bad_events(f: Slots, periods, samples) -> tuple:
    """`(memory kills as the machine ran out, runs stopped while it was under pressure)`.
    SPEC-0979: under Slurm both need pressure on the run's own node during its job, and a job
    counts once: its end marks every gate that never reported."""
    kills = stalls = 0
    counted: set = set()            # Slurm jobs that already gave a kill or a stall
    for run in f.runs:
        if f.slurm and run.job in counted:
            continue
        if f.slurm and not (run.host and run.job_start and run.job_end):
            continue
        if not _within(run.job_start if f.slurm else run.start, periods):
            continue
        kill = kill_kind(run) == "machine"
        late = run.timed_out or (f.slurm and run.infra == "slurm_timeout")
        if not (kill or late):
            continue
        if f.slurm:
            during = [s for s in f.samples if s.get("host") == run.host
                      and _touches(s, [(run.job_start, run.job_end)])]
        else:
            during = [s for s in samples if _touches(s, [(run.start, run.end)])]
        if kill and (not f.slurm or any(_mem_stalled(s) for s in during)):
            kills += 1
        elif late and any(pressured(s, peak=True) for s in during):
            stalls += 1
        else:
            continue
        counted.add(run.job)
    return kills, stalls


def _mem_stalled(sample: dict) -> bool:
    return (_share(sample, "mem_stall", True) or 0.0) >= PRESSED["memory"] / 100


def _jobs(f: Slots, full) -> dict:
    """SPEC-0979: `{job: queue_s}` of the jobs that ran, or waited in Slurm, while the pool was
    full."""
    return {r.job: r.queue_s for r in f.runs
            if r.queue_s is not None and r.host and r.job_start and r.job_end
            and intersect([(r.job_start - dt.timedelta(seconds=r.queue_s), r.job_end)], full)}


def _queued(jobs: dict) -> int:
    return sum(wait > QUEUED_S for wait in jobs.values())


def _costliest(f: Slots, periods, since) -> str:
    held = {name: seconds(intersect(spans, periods)) for name, spans in f.limited_backends.items()}
    backend = max(sorted(held), key=held.get, default=None)
    by: dict = {}
    for run in f.costs:
        if run.start >= since and (backend is None or run.backend == backend):
            key = (run.role or "unknown role", run.model or "unknown model")
            by[key] = by.get(key, 0.0) + run.cost
    total = sum(by.values())
    if not total:
        return "no run cost is recorded to say which use costs most"
    (role, model), cost = max(sorted(by.items()), key=lambda kv: kv[1])
    of = f" of {backend}" if backend else ""
    return f"the costliest use{of} is {role} on {model}, {cost / total:.0%} of its run cost"


def slots_finding(f: Slots, now, since=None) -> dict:
    base = {"setting": f.setting, "machine": f.machine, "current": f.current}
    if not f.measured:
        return {**base, "kind": "not_measured", "reason": "not measured on this machine"}
    since = since or now - WINDOW
    periods, full, samples = _counted(f, since, now)
    had = _had(f, periods, samples)
    if had["days"] < MIN_DAYS or had["hours"] < MIN_HOURS:
        return {**base, "kind": "not_enough_data",
                "reason": f"{had['days']} of {MIN_DAYS} days, "
                          f"{int(had['hours'])} of {MIN_HOURS} hours"}
    wait_s, one_s, items = _waiting(f, periods, full)
    kills, stalls = _bad_events(f, periods, samples)
    full_samples = [s for s in samples if _touches(s, full)]
    # on the means: one short spike must not make a whole merged hour count as pressured
    pressed_s = seconds(intersect([_covers(s) for s in full_samples if pressured(s)], full))
    share = pressed_s / seconds(full) if full else 0.0
    free = [s.get("mem_available_mb") for s in full_samples]
    evidence = {
        "window_days": WINDOW.days, "days": had["days"], "items": items,
        "waiting_hours": round(wait_s / 3600, 1),
        "lowest_free_mb": min((v for v in free if v is not None), default=None),
        "cpu_busy_p90": _percentile([s.get("cpu_busy") for s in full_samples], 0.90),
        "pressure_share": round(share, 3), "kills": kills, "stalls": stalls}
    jobs = _jobs(f, full) if f.slurm else {}
    queued = _queued(jobs)
    if f.slurm:
        evidence.update(nodes=len({s.get("host") for s in samples if s.get("host")}),
                        jobs=len(jobs), queued_jobs=queued)
    base["evidence"] = evidence
    weekly = 7 / had["days"]

    def recommend(to, quantity, baseline, gain, reason):
        return {**base, "kind": "recommend", "from": f.current, "to": to, "quantity": quantity,
                "baseline": round(baseline, 3), "gain": round(gain, 3), "reason": reason}

    def no_change(reason):
        return {**base, "kind": "no_change", "reason": reason}

    # 1. fewer slots
    bad = kills + stalls
    if f.current > 1 and (bad >= BAD_EVENTS or share >= PRESSURE_SHARE):
        return recommend(f.current - 1, "bad_events", bad * weekly, bad * weekly,
                         f"{kills} memory kills as the machine ran out, {stalls} stalls under "
                         f"pressure, under pressure {share:.0%} of the time the pool was full")
    # 2. usage limits are the cause
    if f.setting == "agent_slots":
        limited = seconds(intersect([(a, b) for _, a, b in f.limited], periods))
        if limited >= WAIT_H * 3600 and limited >= wait_s:
            held = len({i for i, a, b in f.limited if intersect([(a, b)], periods)})
            return {**base, "kind": "limit",
                    "reason": f"usage limits held {held} items for {limited / 3600:.1f} hours; "
                              f"more slots would only reach the limit sooner; "
                              f"{_costliest(f, periods, since)}"}
    # 3. one more slot
    if wait_s < WAIT_H * 3600:
        return no_change(f"items waited {wait_s / 3600:.1f} hours for a slot, under {WAIT_H:g}")
    if f.current >= f.top:
        return no_change(f"already at the most, {f.top}")
    if bad:
        return no_change(f"items waited, but there were {kills} memory kills and {stalls} stalls")
    if intersect(f.low, periods):
        return no_change("items waited, but the machine ran low on disk or temporary space")
    peak = _percentile([r.peak_mb for r in f.runs if r.start >= since], 0.95)
    if peak is None or not full_samples:
        return {**base, "kind": "not_enough_data",
                "reason": "no peak memory is known for this kind of run" if peak is None
                          else "no machine sample while the pool was full"}
    if f.slurm and len(jobs) < MIN_JOBS:
        return {**base, "kind": "not_enough_data",
                "reason": f"{len(jobs)} of {MIN_JOBS} jobs with a Slurm queue time"}
    room = _percentile(free, 0.05)
    mem = _percentile([_share(s, "mem_stall", True) for s in full_samples], 0.95)
    io = _percentile([_share(s, "io_stall", True) for s in full_samples], 0.95)
    cpu = evidence["cpu_busy_p90"]
    short = [name for name, ok in (
        ("free memory", room is not None and room >= ROOM * peak),
        ("cpu", cpu is not None and cpu < CPU_P90),
        ("memory (stalls)", mem is None or mem < MEM_STALL_P95),
        ("io", io is None or io < IO_STALL_P95),
        (f"Slurm's queue ({queued} of {len(jobs)} jobs waited)",
         not f.slurm or queued < QUEUED_SHARE * len(jobs))) if not ok]
    if short:
        return {**base, "kind": "no_room",
                "reason": f"{items} items waited {wait_s / 3600:.1f} hours, but there is no room: "
                          f"{', '.join(short)}"}
    return recommend(f.current + 1, "waiting_hours", wait_s / 3600 * weekly, one_s / 3600 * weekly,
                     f"{items} items waited {wait_s / 3600:.1f} hours and the machine had room")


# ---- memory -----------------------------------------------------------------------------------

def _up(mb: float) -> int:
    return math.ceil(mb / STEP_MB) * STEP_MB


def memory_finding(f: Memory, now, since=None) -> dict:
    base = {"setting": f.setting, "machine": f.machine, "current": f.current}
    if f.current is None:
        return {**base, "kind": "no_limit", "reason": "no limit set"}
    since = since or now - WINDOW
    at_value = [r for r in f.runs if r.limit_mb == f.current and since <= r.start <= now]
    measured = [r for r in at_value if r.peak_mb is not None]
    if len(measured) < MIN_RUNS:
        return {**base, "kind": "not_enough_data",
                "reason": f"{len(measured)} of {MIN_RUNS} runs"}
    kinds = [kill_kind(r) for r in at_value]
    own, machine = kinds.count("own"), kinds.count("machine")
    days = len({r.start.date() for r in measured})
    p99 = _percentile([r.peak_mb for r in measured], 0.99)
    base["evidence"] = {"window_days": WINDOW.days, "days": days, "runs": len(measured),
                        "own_limit_kills": own, "machine_kills": machine,
                        "peak_p99_mb": round(p99),
                        "items": len({r.id.split(":")[0] for r in at_value if kill_kind(r)})}

    def recommend(to, quantity, count, reason):
        weekly = round(count * 7 / days, 3)
        return {**base, "kind": "recommend", "from": f.current, "to": to, "quantity": quantity,
                "baseline": weekly, "gain": weekly, "reason": reason}

    cap = int(f.ram_mb * RAM_CAP) if f.ram_mb else None
    if own >= OWN_KILLS and machine < MACHINE_KILLS and cap and f.current < cap:
        return recommend(min(_up(f.current * ROOM), cap), "own_kills", own,
                         f"{own} runs were killed at their own limit")
    lower = max(_up(1.5 * p99), MIN_MB)
    if machine >= MACHINE_KILLS and 1.5 * p99 < f.current and lower < f.current:
        return recommend(lower, "machine_kills", machine,
                         f"the machine ran out {machine} times, and runs peak well below the limit")
    return {**base, "kind": "no_change",
            "reason": f"{own} kills at the limit, {machine} as the machine ran out"}


def finding(f, now, since=None) -> dict:
    return (memory_finding if isinstance(f, Memory) else slots_finding)(f, now, since)


# ---- the later check --------------------------------------------------------------------------

def _measure(f, quantity: str, since, now) -> float | None:
    """The quantity of the baseline, per week, over the counted days since `since`; None below the
    minimum."""
    if isinstance(f, Memory):
        if memory_finding(f, now, since)["kind"] == "not_enough_data":
            return None
        at_value = [r for r in f.runs if r.limit_mb == f.current and since <= r.start <= now]
        days = len({r.start.date() for r in at_value if r.peak_mb is not None})
        want = "own" if quantity == "own_kills" else "machine"
        return [kill_kind(r) for r in at_value].count(want) * 7 / days
    periods, full, samples = _counted(f, since, now)
    had = _had(f, periods, samples)
    if had["days"] < MIN_DAYS or had["hours"] < MIN_HOURS:
        return None
    total = _waiting(f, periods, full)[0] / 3600 if quantity == "waiting_hours" \
        else sum(_bad_events(f, periods, samples))
    return total * 7 / had["days"]


def check(record: dict, f, applied_at, now) -> dict | None:
    """`{status, baseline, gain, measured, final}` of an applied record; None before it is due.
    `f` is the facts now: its `current` says whether the setting changed again."""
    out = {"baseline": record["baseline"], "gain": record["gain"], "measured": None}
    if f is None or f.current != record["to"]:
        return {**out, "status": "void", "final": True}
    if now - applied_at < CHECK_AFTER:
        return None
    measured = _measure(f, record["quantity"], applied_at, now)
    if measured is None or not record["gain"]:
        return {**out, "measured": None if measured is None else round(measured, 3),
                "status": "not enough data", "final": now - applied_at >= CHECK_FINAL}
    held = record["baseline"] - measured >= record["gain"] / 2
    if record["quantity"] == "waiting_hours" and getattr(f, "slurm", False):
        # SPEC-0979: a wait that only moved into Slurm's queue is no gain
        jobs = _jobs(f, _counted(f, applied_at, now)[1])
        held = held and not (jobs and _queued(jobs) >= QUEUED_SHARE * len(jobs))
    return {**out, "measured": round(measured, 3), "status": "held" if held else "not held",
            "final": True}


# ---- words ------------------------------------------------------------------------------------

def value(setting: str, v) -> str:
    return f"{v} MB" if setting == "run_memory" else str(v)


def label(row: dict) -> str:
    where = "" if row["machine"] == "local" else f" on {row['machine']}"
    return NAMES[row["setting"]] + where


def gain_text(row: dict) -> str:
    unit = {"waiting_hours": "hours of waiting for a slot",
            "bad_events": "memory kills and stalls",
            "own_kills": "kills at the limit",
            "machine_kills": "kills as the machine ran out"}[row["quantity"]]
    if not row["gain"]:
        return f"no reduction of {unit} is promised"
    return f"expected: {row['gain']:.1f} fewer {unit} per week (now {row['baseline']:.1f})"


def evidence_text(row: dict) -> str:
    e = row.get("evidence") or {}
    parts = [f"last {e.get('window_days')} days ({e.get('days')} with data)"]
    if row["setting"] == "run_memory":
        parts += [f"{e['items']} items had a run killed for memory",
                  f"{e['runs']} runs, peak {e['peak_p99_mb']} MB (99th percentile)",
                  f"{e['own_limit_kills']} kills at the limit, {e['machine_kills']} as the "
                  f"machine ran out"]
    else:
        parts.append(f"{e['items']} items waited {e['waiting_hours']} hours")
        if e.get("lowest_free_mb") is not None:
            parts.append(f"lowest free memory {e['lowest_free_mb']} MB")
        if e.get("cpu_busy_p90") is not None:
            parts.append(f"cpu {e['cpu_busy_p90']:.0%}")
        parts.append(f"under pressure {e['pressure_share']:.0%} of full time")
        parts.append(f"{e['kills']} kills, {e['stalls']} stalls")
        if "nodes" in e:
            parts.append(f"{e['nodes']} node{'' if e['nodes'] == 1 else 's'}")
            parts.append(f"Slurm kept {e['queued_jobs']} of {e['jobs']} jobs waiting")
    return "; ".join(parts)


def recommendation_text(row: dict) -> str:
    return (f"{label(row).capitalize()}: {value(row['setting'], row['from'])} to "
            f"{value(row['setting'], row['to'])}. {row['reason']}; {gain_text(row)}.")


def check_text(c: dict | None) -> str:
    if not c:
        return "checked 7 days after it was applied"
    nums = f"baseline {c['baseline']}, promised reduction {c['gain']}"
    if c.get("measured") is not None:
        nums += f", measured {c['measured']}"
    return f"{c['status']} ({nums})"
