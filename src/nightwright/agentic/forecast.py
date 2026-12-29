"""When each queued and running campaign will land (SPEC-0671).

Each campaign's remaining time is taken from the stage times of past delivered campaigns;
`simulate` then plays the queue forward with the real slot order, dependencies and slot count,
once with low and once with high durations, which gives the range. Nothing in the queue is
written; the only file written is the cache of past stage times and accuracy rows.
`forecast_log` records the results (SPEC-0740)."""
from __future__ import annotations

import datetime as dt
import json
import math
from collections import Counter
from pathlib import Path

from ..export import _atomic_write
from . import history as H
from . import lease as L
from . import queue as Q
from . import redmain as RM
from . import store
from . import waits as WT

SCHEMA = "nw.forecast.v1"
SAMPLES_SCHEMA = "nw.forecast.samples.v3"

STAGE_STATES = {
    "spec": ("OPENING", "SPEC_WRITING", "SPEC_REVIEW"),
    "build": ("IMPLEMENTING", "TRIAGING"),
    "tests": ("GATING",),
    "review": ("REVIEWING", "DIVERGENCE_TRIAGE"),
    "close": ("CLOSING",),
}
STAGES = tuple(STAGE_STATES)
# SPEC-0872: the agent stages that can lie ahead of a step, each with the state naming its personas
LATER_AGENT_STAGES = {"build": "IMPLEMENTING", "review": "REVIEWING"}
STAGE_OF = {state: stage for stage, states in STAGE_STATES.items() for state in states}

SPEC_KINDS = (None, "implement", "spec", "idea")    # a spec campaign's `kind` is `implement`
QUANTILES = (0.2, 0.8)                              # the low and the high run
WINDOW = 30
MIN_SAMPLES = 5
MIN_CONDITIONAL = 3
ROUND_S = 300


def _project(st: dict) -> str:
    return st.get("project") or store.INTERNAL_PROJECT


def quantile(values, q) -> float:
    """Linearly interpolated quantile of a non-empty sequence."""
    values = sorted(values)
    at = q * (len(values) - 1)
    i = math.floor(at)
    j = min(i + 1, len(values) - 1)
    return values[i] + (values[j] - values[i]) * (at - i)


# ---- stage times ----------------------------------------------------------------------------

def _excluded(seg: dict) -> bool:
    """A wait no stage time includes: parks are not predicted, the simulation adds the rest."""
    return seg["kind"] == "wait" and (
        seg["cause"] in ("parked", "dependency", "campaign_slot", "usage_limit")
        or (seg["cause"] == "merge_held" and seg["detail"] == "red_base"))


def stage_visits(visits, segs) -> list[dict]:
    """`[{stage, s, writing_s}]`, one per stage visit: a maximal run of state visits of one
    stage, `WAITING` and `PARKED` ignored. `s` is the counted time."""
    skip = [(s["start"], s["end"]) for s in segs if _excluded(s)]
    out, joined = [], False
    for v in visits:
        if v.state in ("WAITING", "PARKED"):
            continue
        stage = STAGE_OF.get(v.state)
        if stage is None:
            joined = False
            continue
        took = H._seconds(v.start, v.end) - sum(
            H._seconds(max(a, v.start), min(b, v.end)) for a, b in skip)
        if not (joined and out[-1]["stage"] == stage):
            out.append({"stage": stage, "s": 0.0, "writing_s": 0.0})
            joined = True
        out[-1]["s"] += took
        if v.state == "SPEC_WRITING":
            out[-1]["writing_s"] += took
    return out


def campaign_stages(state, ledger, runs, evidence, now) -> tuple[list, bool]:
    """`(stage visits, has a SPEC_WRITING visit)` of one campaign."""
    start, end = H.visit_bounds(state, ledger, now)
    visits = H.phase_visits(state, ledger, start, end or now)
    segs = WT.segments(state, ledger, runs, evidence, now)
    return stage_visits(visits, segs), any(v.state == "SPEC_WRITING" for v in visits)


def _sample(cfg, st, evidence, now) -> tuple[bool, dict | None, dict | None]:
    """`(read, sample, accuracy row)` of one closed campaign; `read` is False when its ledger
    cannot be. A red-base fix has a row but no sample (SPEC-0740)."""
    cid, kind = st["id"], st.get("kind")
    if st.get("state") not in ("MERGED", "HANDED_OFF") \
            or (kind not in SPEC_KINDS and kind not in RM.RED_KINDS):
        return True, None, None
    try:
        state, ledger, runs, gaps = WT._read(cfg, cid, now)
        if "ledger: missing" in gaps:
            return False, None, None
        _, finished = H.visit_bounds(state, ledger, now)
        row = _accuracy_row(state, store.read_ledger(cfg, cid, types=("forecast",)), finished)
        if kind not in SPEC_KINDS:
            return True, None, row
        own, wrote = campaign_stages(state, ledger, runs, evidence, now)
    except Exception:                                   # noqa: BLE001 - one campaign
        return False, None, None
    stages: dict = {}
    for v in own:
        total = stages.setdefault(v["stage"], {"s": 0.0, "visits": 0})
        total["s"] += v["s"]
        total["visits"] += 1
        if v["stage"] == "spec":
            total["writing_s"] = total.get("writing_s", 0.0) + v["writing_s"]
    return True, {"project": _project(state), "finished_at": WT._iso(finished),
                  "had_spec": wrote, "stages": stages}, row


def _accuracy_row(state, records, finished) -> dict | None:
    """The `start` forecast beside the landing time; None without a `start` record."""
    start = next((e for e in records if e.get("moment") == "start"), None)
    if start is None or not finished:
        return None
    return {"project": _project(state), "finished_at": WT._iso(finished),
            "recorded_at": start.get("ts"), "low": start.get("low"), "high": start.get("high"),
            "no_time": (start.get("no_time") or {}).get("reason")}


def samples_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / "forecast" / "samples.json"


def _load_cache(path: Path) -> tuple[dict, dict]:
    """The cached `({campaign: sample or None}, {campaign: accuracy row or None})`; empty when
    missing or not usable."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc["schema"] != SAMPLES_SCHEMA:
            return {}, {}
        entries, accuracy = dict(doc["campaigns"]), dict(doc["accuracy"])
        for s in entries.values():
            if s is None:
                continue
            s["project"], s["finished_at"], s["had_spec"]
            for row in s["stages"].values():
                float(row["s"]), int(row["visits"])
        for r in accuracy.values():
            if r is not None:
                r["project"], r["finished_at"], r["recorded_at"], r["low"], r["high"], r["no_time"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, {}
    return entries, accuracy


def _journals_read(cfg, evidence) -> bool:
    """False when a journal that exists could not be read, so waits derived from it are missing.
    A bad line in one is permanent and does not count."""
    return not any(gap.startswith(f"{name}: ") and not gap.startswith(f"{name}: line ")
                   and (store.agentic_dir(cfg) / name).exists()
                   for name in ("runner.jsonl", "events.jsonl") for gap in evidence.gaps)


def load_samples(cfg, closed, evidence, now, keep=True) -> list[dict]:
    """The samples of the `closed` campaigns, from the cache where it has them. `keep` writes the
    ones computed here into the cache."""
    return _load(cfg, closed, evidence, now, keep)[0]


def load_accuracy(cfg, closed, evidence, now) -> dict:
    """`{campaign: row}` of the `closed` campaigns with a `start` record (SPEC-0740)."""
    return _load(cfg, closed, evidence, now)[1]


def _load(cfg, closed, evidence, now, keep=True) -> tuple[list, dict]:
    path = samples_path(cfg)
    cache, accuracy = _load_cache(path)
    added = False
    for st in closed:
        cid = st["id"]
        if cid in cache:
            continue
        read, sample, row = _sample(cfg, st, evidence, now)
        if read:
            cache[cid], accuracy[cid], added = sample, row, True
    if keep and added and _journals_read(cfg, evidence):   # never keep partial evidence
        try:
            _atomic_write(path, json.dumps({"schema": SAMPLES_SCHEMA, "campaigns": cache,
                                            "accuracy": accuracy}) + "\n")
        except OSError:
            pass                                        # computed again next time
    return ([cache[st["id"]] for st in closed if cache.get(st["id"])],
            {st["id"]: accuracy[st["id"]] for st in closed if accuracy.get(st["id"])})


def select(samples, project, writes) -> list[dict]:
    """The newest `WINDOW` samples of `project` (None: all) a campaign may be compared with."""
    rows = [s for s in samples if (project is None or s["project"] == project)
            and (s["had_spec"] or not writes)]
    rows.sort(key=lambda s: H._time_key(s["finished_at"]), reverse=True)
    return rows[:WINDOW]


# ---- remaining time -------------------------------------------------------------------------

def position(st: dict, own: list, wrote: bool, proposed: bool = False) -> dict:
    """Where a campaign is: `{stage, v, first, visited, spec, writes}`. `stage` is None when
    queued; `spec` says what of a sample's `spec` stage lies ahead: `full`, `review` (all but
    the writing) or `drop`."""
    state = st.get("state")
    target = state
    if state == "WAITING":
        target = (st.get("waiting") or {}).get("resume_to") or "IMPLEMENTING"
    writes = bool(Q.has_no_spec(st) or wrote or target == "SPEC_WRITING")
    stage = None if state == "QUEUED" else STAGE_OF.get(target)
    spec = "full" if writes else "drop"
    if not writes and (target == "SPEC_REVIEW" or (proposed and target in ("QUEUED", "OPENING"))):
        spec = "review"
    v, first = 0.0, True
    if stage:
        entered = sum(x["stage"] == stage for x in own)
        if own and own[-1]["stage"] == stage:
            v, first = own[-1]["s"], entered == 1
        else:
            first = entered == 0
    return {"stage": stage, "v": v, "first": first, "writes": writes, "spec": spec,
            "visited": {x["stage"] for x in own}}


def _stage_time(sample, stage, spec) -> tuple[float, int]:
    row = sample["stages"].get(stage)
    if not row or (stage == "spec" and spec == "drop"):
        return 0.0, 0
    took = row["s"]
    if stage == "spec" and spec == "review":
        took = max(0.0, took - row.get("writing_s", 0.0))
    return took, row["visits"]


def _later(stage) -> tuple:
    return STAGES if stage is None else STAGES[STAGES.index(stage) + 1:]


def remaining(sample, pos) -> tuple[float, float] | None:
    """`(remaining seconds, its close part)` of one sample; None when it cannot be used."""
    stage, total, close = pos["stage"], 0.0, 0.0
    if stage and not (stage == "spec" and pos["spec"] == "drop"):
        took, visits = _stage_time(sample, stage, pos["spec"])
        if not pos["first"]:
            if not visits:
                return None
            took /= visits
        total = took - pos["v"]
        if total <= 0:
            return None
        if stage == "close":
            close = total
    for later in _later(stage):
        took = _later_time(sample, later, pos)
        total += took
        if later == "close":
            close = took
    return total, close


def _later_time(sample, later, pos) -> float:
    took, visits = _stage_time(sample, later, pos["spec"])
    if pos["stage"] and later in pos["visited"]:
        return took / visits if visits else 0.0
    return took


def estimate(samples, project, pos) -> tuple[tuple | None, str | None, int]:
    """`(((total, close) low, (total, close) high), no-time reason, usable samples)`."""
    rows = select(samples, project, pos["writes"])
    if len(rows) < MIN_SAMPLES:
        return None, "too_little_history", len(rows)
    usable = [r for r in (remaining(s, pos) for s in rows) if r is not None]
    if len(usable) < MIN_CONDITIONAL:
        return None, "beyond_history", len(usable)
    values = tuple(tuple(quantile(column, q) for column in zip(*usable)) for q in QUANTILES)
    return values, None, len(usable)


def occupancy(samples, pos) -> tuple | None:
    """How long a campaign with no time of its own holds its slot; None: no end."""
    values, reason, _ = estimate(samples, None, pos)
    if values or reason == "too_little_history":
        return values
    rows, later = select(samples, None, pos["writes"]), _later(pos["stage"])
    total = quantile([sum(_stage_time(s, x, pos["spec"])[0] for x in later) for s in rows], 0.5)
    close = 0.0
    if "close" in later:
        close = quantile([_stage_time(s, "close", pos["spec"])[0] for s in rows], 0.5)
    return (total, close), (total, close)


# ---- the simulation -------------------------------------------------------------------------

def simulate(jobs, slots, side) -> dict:
    """Pure: `{campaign: seconds from now until it ends}` of every job that starts, `inf` for one
    that never ends. A job is `{st, after, take, took, floor}`: `take` is `running` (holds a slot
    when `queue.needs_claude`), `waiting` or `queued` (take one in `queue.slot_order`) or None
    (neither); `after` the campaigns it waits for; `took` the `(low, high)` durations (None: no
    end); `floor` the `(low, high)` earliest ends; `hold` the seconds before which the duration
    does not start (SPEC-0872); `side` picks low (0) or high (1)."""
    def end_of(job, at):
        if job["took"] is None:
            return math.inf
        return max(max(at, job.get("hold") or 0.0) + job["took"][side],
                   (job.get("floor") or (0.0, 0.0))[side])

    by_id = {j["st"]["id"]: j for j in jobs}
    ends, running, free = {}, {}, int(slots)        # running: id -> holds a slot
    for job in jobs:
        if job["take"] == "running":
            cid, holds = job["st"]["id"], Q.needs_claude(job["st"])
            ends[cid], running[cid] = end_of(job, 0.0), holds
            free -= holds
    pending = Q.slot_order([j["st"] for j in jobs if j["take"] == "waiting"],
                           [j["st"] for j in jobs if j["take"] == "queued"])
    pending = [by_id[st["id"]] for st in pending]
    now, finished = 0.0, set()
    while True:
        for job in list(pending):
            if not job["after"] <= finished:
                continue
            st = job["st"]
            if st.get("state") in ("QUEUED", "WAITING"):    # the state it goes to when taken
                to = (st.get("waiting") or {}).get("resume_to") if st.get("state") == "WAITING" \
                    else "OPENING"
                holds = Q.needs_claude({**st, "state": to or "IMPLEMENTING", "closing": None})
            else:
                holds = Q.needs_claude(st)          # SPEC-0772: it waits in its own state
            if holds and free <= 0:
                continue
            ends[st["id"]], running[st["id"]] = end_of(job, now), holds
            free -= holds
            pending.remove(job)
        now = min((ends[c] for c in running), default=math.inf)
        if math.isinf(now):
            return ends
        for cid in [c for c in running if ends[c] <= now]:
            free += running.pop(cid)
            finished.add(cid)


def red_since(cfg, project: str, now):
    """When `project`'s open red-base episode began, None without one. The red-base record says
    so, not the events journal: a clear can be missing from the journal."""
    record = RM.read(cfg, project)
    if not record or not record.get("open") or record.get("fixed_since"):   # holds no merge
        return None
    return H._parse_ts(record.get("opened_at")) or now


def red_wait(red: dict, project: str, since, now):
    """Seconds from `now` until `project`'s main is green, `(low, high)`; None without an open
    red-base episode (`since` None), False when too few of the past episodes in `red` lasted
    this long."""
    if since is None:
        return None
    elapsed = H._seconds(since, now)

    def longer(rows):
        return [H._seconds(a, b) for a, b, _ in rows if b and H._seconds(a, b) > elapsed]

    past = longer(red.get(project, []))
    if len(past) < MIN_CONDITIONAL:
        past = longer([row for rows in red.values() for row in rows])
    if len(past) < MIN_CONDITIONAL:
        return False
    return tuple(quantile(past, q) - elapsed for q in QUANTILES)


def blockers(cfg, st: dict, live: list) -> tuple[set, str | None]:
    """`(campaigns a queued one waits for, the first blocker no campaign stands for)`."""
    ready, blocked_by = Q.backlog_readiness(cfg, st)
    if ready:
        return set(), None
    peers = [s for s in live if s["id"] != st["id"] and _project(s) == _project(st)]
    after: set = set()
    for text in blocked_by or ["not ready"]:
        refs = Q.waiting_on_ids([text])
        if not refs:
            return set(), str(text)
        for ref in refs:
            hits = [s for s in peers if ref in (s["id"], s.get("spec_id"))
                    or (Q._idea_id_of(s) and Q._canon_id(Q._idea_id_of(s)) == Q._canon_id(ref))]
            if not hits:
                return set(), ref
            after.add(Q._pick_campaign(hits)["id"])
    return after, None


def _proposed(st: dict) -> bool:
    if st.get("state") not in ("QUEUED", "OPENING", "WAITING") \
            or not (st.get("spec") or {}).get("rel_path"):
        return False
    return str((Q._admission_frontmatter(st) or {}).get("status") or "") == "proposed"


def _no(reason: str, text: str) -> dict:
    return {"reason": reason, "text": text}


def _job(cfg, st, live, samples, evidence, now) -> dict:
    """One campaign's simulation input, its `no_time` of its own and its `samples` count."""
    state, kind = st.get("state"), st.get("kind")
    job = {"st": st, "after": set(), "take": None, "took": None, "floor": None,
           "close": None, "no_time": None, "samples": 0,
           "stage": None, "visits": {}, "history": None}
    if state == "PARKED":
        job["no_time"] = _no("parked", "parked")
        return job
    if state in ("QUEUED", "WAITING") and st.get("park_requested"):
        job["no_time"] = _no("held", "held")
        return job
    job["take"] = {"QUEUED": "queued", "WAITING": "waiting"}.get(state, "running")
    if st.get("slot_wait"):                                 # SPEC-0772
        job["take"] = "waiting"
    broken = False
    try:
        _, ledger, runs, _ = WT._read(cfg, st["id"], now)
        own, wrote = campaign_stages(st, ledger, runs, evidence, now)
    except Exception:                                   # noqa: BLE001 - one campaign
        own, wrote, broken = [], False, True
    pos = position(st, own, wrote, _proposed(st))
    rows = select(samples, _project(st), pos["writes"])
    job["stage"], job["visits"] = pos["stage"], dict(Counter(x["stage"] for x in own))
    job["history"] = rows[0]["finished_at"] if rows else None
    unknown = None
    if state == "QUEUED":
        job["after"], unknown = blockers(cfg, st, live)
        if unknown:
            job["take"] = None
    job["pos"] = pos
    values, reason, job["samples"] = estimate(samples, _project(st), pos)
    why = None
    if kind not in SPEC_KINDS and kind not in RM.RED_KINDS:
        why = _no("kind_not_forecast", f"{kind} campaigns are not forecast")
        job["samples"] = 0
    elif unknown:
        why = _no("blocker_not_scheduled", f"blocker not scheduled: {unknown}")
    elif broken:
        why = _no("ledger_unreadable", "its ledger cannot be read")
    elif reason == "too_little_history":
        why = _no(reason, f"too little history: {job['samples']} past campaigns, "
                          f"{MIN_SAMPLES} needed")
    elif reason:
        why = _no(reason, "it has run longer than past campaigns")
    job["no_time"] = why
    if why and why["reason"] in ("kind_not_forecast", "ledger_unreadable"):
        values = None                                   # no time of its own: occupancy
    values = values or occupancy(samples, pos)
    if values:
        job["took"] = tuple(total for total, _ in values)
        job["close"] = tuple(close for _, close in values)
    return job


def _hold_for_limit(job, samples, evidence, now) -> None:
    """SPEC-0872: no agent step of a limited backend starts before the reset. A next step that is
    an agent run sets `hold`, the earliest start of the remaining time. A later agent stage of a
    limited backend (the next step being no agent run, or another backend's) raises `floor` to the
    reset plus the sample time of the agent stages from that one on."""
    st, pos = job["st"], job.get("pos")
    if pos is None or not evidence.backends or not WT.holding_period(evidence.periods, now):
        return

    def until_reset(backends):
        period = WT.holding_period(evidence.periods, now, backends)
        return max(0.0, ((period.reset_at or period.end) - now).total_seconds()) if period else None

    if Q.needs_claude({**st, "state": WT.step_state(st)}):
        job["hold"] = until_reset(evidence.backends(st)) or 0.0
    if st.get("kind") in Q.NO_CLAUDE_KINDS:
        return
    later = [stage for stage in _later(pos["stage"]) if stage in LATER_AGENT_STAGES]
    waits = [until_reset(evidence.backends({**st, "state": LATER_AGENT_STAGES[stage]}))
             for stage in later]
    if all(wait is None for wait in waits):
        return
    # all samples, not only those usable for `pos`: a later stage's time does not depend on it
    rows = select(samples, _project(st), pos["writes"])
    if len(rows) < MIN_CONDITIONAL:
        rows = select(samples, None, pos["writes"])
    floor = job["floor"] or (0.0, 0.0)
    for n, wait in enumerate(waits):
        if wait is None:
            continue
        ahead = [sum(_later_time(s, stage, pos) for stage in later[n:]) for s in rows]
        floor = tuple(max(f, wait + (quantile(ahead, q) if ahead else 0.0))
                      for f, q in zip(floor, QUANTILES))
    job["floor"] = floor


def _rounded(now, offset, up) -> str:
    at = (now.timestamp() + offset) / ROUND_S
    at = (math.ceil(at) if up else math.floor(at)) * ROUND_S
    return WT._iso(dt.datetime.fromtimestamp(at, dt.timezone.utc))


def jobs(cfg, now=None, keep_samples=True, *, states=None, progress=None,
         limits=False) -> list[dict]:
    """The simulation jobs (see `simulate`) of all live campaigns, with their `no_time`, `samples`
    and `main_red`. Without `keep_samples` the sample cache is read and not written (SPEC-0749).
    `states`: all campaigns, when the caller has read them. `progress` is called after each
    campaign (SPEC-0313). Only `limits` holds the agent steps of a limited backend until the
    reset (SPEC-0872)."""
    now = H._aware(now or dt.datetime.now().astimezone())
    if states is None:
        states = store.list_campaigns(cfg, include_terminal=True, slim=True)
    live = [s for s in states if s.get("state") not in store.TERMINAL_STATES]
    closed = [s for s in states if s.get("state") in store.TERMINAL_STATES]
    evidence = WT.load_evidence(cfg, live)
    samples = load_samples(cfg, closed, evidence, now, keep=keep_samples)
    with Q.read_once():
        out = []
        for st in live:
            out.append(_job(cfg, st, live, samples, evidence, now))
            if progress:
                progress()

    red = {p: red_wait(evidence.red, p, red_since(cfg, p, now), now)
           for p in {_project(s) for s in live}}
    for job in out:
        wait = red[_project(job["st"])]
        job["main_red"] = wait is not None and not Q._fixes_red_base(job["st"])
        if not job["main_red"]:
            continue
        if wait is False:
            job["no_time"] = job["no_time"] or _no(
                "main_red_beyond_history", "main is red longer than past episodes")
        elif job["close"] is not None:
            job["floor"] = tuple(w + c for w, c in zip(wait, job["close"]))
    if limits:
        for job in out:
            _hold_for_limit(job, samples, evidence, now)
    return out


def build(cfg, now=None, facts=False) -> dict:
    """`{campaign: {low, high, no_time, samples, main_red}}` of all non-terminal campaigns. With
    `facts` each also has the `facts` it rested on (SPEC-0740)."""
    now = H._aware(now or dt.datetime.now().astimezone())
    states = store.list_campaigns(cfg, include_terminal=True, slim=True)
    WT.prune(cfg, [s["id"] for s in states if s.get("id")])
    built = jobs(cfg, now, states=states, limits=True)

    lease = L.lease_status(cfg)
    if not lease["held"] or lease["stale"]:
        for job in built:
            if (job["no_time"] or {}).get("reason") not in ("parked", "held"):
                job["no_time"] = _no("runner_not_running", "no runner is running")

    low, high = (simulate(built, Q.slots_for(cfg), side) for side in (0, 1))
    by_id = {j["st"]["id"]: j for j in built}
    changed = True
    while changed:                                  # a blocker without a time gives none
        changed = False
        for job in built:
            stuck = sorted(c for c in job["after"] if by_id[c]["no_time"])
            if stuck and not job["no_time"]:
                job["no_time"] = _no("blocker_no_time",
                                     f"blocked by {stuck[0]}, which has no estimate")
                changed = True

    out = {}
    for job in built:
        cid, no_time = job["st"]["id"], job["no_time"]
        ends = [run.get(cid, math.inf) for run in (low, high)]
        if not no_time and any(math.isinf(e) for e in ends):
            # a blocker that never ends here (no slot of its own, or a cycle) is the cause
            stuck = sorted(c for c in job["after"] if math.isinf(low.get(c, math.inf)))
            no_time = (_no("blocker_no_time", f"blocked by {stuck[0]}, which has no estimate")
                       if stuck else _no("no_slot", "no campaign slot frees for it"))
        if no_time and no_time["reason"] == "blocker_no_time":     # SPEC-0777
            no_time = {**no_time, "parked": _behind_parked(by_id, cid)}
        out[cid] = {"low": None if no_time else _rounded(now, min(ends), False),
                    "high": None if no_time else _rounded(now, max(ends), True),
                    "no_time": no_time, "samples": job["samples"], "main_red": job["main_red"]}
    if facts:
        _add_facts(out, built, Q.slots_for(cfg))
    return out


def _behind_parked(by_id: dict, cid: str) -> bool:
    """Whether a parked campaign is reachable from `cid` through the jobs' `after` sets."""
    seen, todo = {cid}, [cid]
    while todo:
        for blocker in by_id[todo.pop()]["after"] - seen:
            if (by_id[blocker]["no_time"] or {}).get("reason") == "parked":
                return True
            seen.add(blocker)
            todo.append(blocker)
    return False


def _add_facts(out: dict, jobs: list, slots) -> None:
    order = [st["id"] for st in Q.slot_order([j["st"] for j in jobs if j["take"] == "waiting"],
                                             [j["st"] for j in jobs if j["take"] == "queued"])]
    for job in jobs:
        cid = job["st"]["id"]
        out[cid]["facts"] = {
            "state": job["st"].get("state"), "stage": job["stage"], "visits": job["visits"],
            "waits_for": {c: out[c]["high"] for c in sorted(job["after"])},
            "ahead": order[:order.index(cid)] if cid in order else [],
            "slots": slots, "main_red": job["main_red"], "history": job["history"]}


def last_change(records: list) -> dict | None:
    """`{at, reasons}` of the newest `change` among a campaign's `forecast` records."""
    ev = next((e for e in reversed(records) if e.get("moment") == "change"), None)
    return {"at": ev.get("ts"), "reasons": ev.get("reasons") or []} if ev else None


# ---- reports --------------------------------------------------------------------------------

def report(cfg, project=None, now=None) -> dict:
    """The `nw.forecast.v1` document, earliest first and those without a time last. `project`
    filters the rows; the simulation always covers all projects."""
    now = H._aware(now or dt.datetime.now().astimezone())
    forecasts = build(cfg, now)
    states = [s for s in store.list_campaigns(cfg, project=project) if s["id"] in forecasts]
    evidence = WT.load_evidence(cfg, states)
    rows = []
    for st in states:
        try:
            current = WT.campaign_report(cfg, st["id"], now=now, evidence=evidence)["current"]
        except Exception:                               # noqa: BLE001 - one campaign
            current = None
        rows.append({"campaign": st["id"], "project": _project(st), "spec_id": st.get("spec_id"),
                     "state": st.get("state"), "current": current,
                     "forecast": forecasts[st["id"]],
                     "changed": last_change(
                         store.read_ledger(cfg, st["id"], types=("forecast",)))})
    rows.sort(key=lambda r: (r["forecast"]["low"] is None,
                             H._time_key(r["forecast"]["low"]), r["campaign"]))
    return {"schema": SCHEMA, "project": project, "generated_at": WT._iso(now),
            "campaigns": rows}


def range_text(forecast: dict) -> str:
    """The range in local time, else `no estimate (<reason>)`."""
    if forecast["no_time"]:
        return f"no estimate ({forecast['no_time']['text']})"
    low, high = (dt.datetime.fromisoformat(forecast[k]).astimezone() for k in ("low", "high"))
    until = high.strftime("%H:%M" if high.date() == low.date() else "%m-%d %H:%M")
    return f"lands {low.strftime('%m-%d %H:%M')} – {until}"


def text_lines(doc: dict) -> list[str]:
    """`nw queue forecast` without `--json`, one line per campaign."""
    from .. import worknames as WN
    out = []
    for row in doc["campaigns"]:
        bits = [row["campaign"], WN.name_of(row), str(row["state"]),
                range_text(row["forecast"])]
        current = row["current"]
        if current and current["kind"] == "wait":
            bits.append(f"waiting: {current.get('label') or WT.CAUSES[current['cause']]}")
        if row["forecast"]["main_red"]:
            bits.append("main branch red")
        if row.get("changed"):
            at = dt.datetime.fromisoformat(row["changed"]["at"]).astimezone()
            why = "; ".join(r["text"] for r in row["changed"]["reasons"])
            bits.append(f"changed {at.strftime('%H:%M')}: {why}")
        out.append("  ".join(" ".join(str(b).split()) for b in bits))
    return out or ["no queued or running campaign"]
