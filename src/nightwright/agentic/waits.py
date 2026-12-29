"""Where campaign time goes: working against waiting, waiting split by cause (SPEC-0664).

`CAUSES` is the only list of causes. `segments` is pure and cuts a campaign's lifetime into
contiguous work and wait pieces; the tick's `wait` ledger events (`record`) say why, and for time
without one the cause is derived from the ledger, the runner journal and the queue events
(`load_evidence`). A usage limit's periods (SPEC-0872) turn the causes a limit explains into
`usage_limit`; the tick and the derived reading use the same helpers for that. The CLI and the dashboard snapshot both read this computation."""

from __future__ import annotations

import datetime as dt
import os
import re
import threading
from dataclasses import dataclass, field
from typing import NamedTuple

from . import gate_slots, readcache, store
from . import history as H

CAUSES = {
    "dependency": "dependency",
    "campaign_slot": "no free campaign slot",
    "gate_slot": "no free gate slot",
    "runner_restart": "runner restart",
    "merge_held": "merge held",
    "parked": "parked",
    "usage_limit": "usage limit",           # SPEC-0872: the detail is the backend
    "between_steps": "between steps",
    "not_recorded": "not recorded",
    "temp_space": "low temporary space",    # SPEC-0887
    "other": "other",
}

# `journey.waiting_for` kind -> cause
KIND_CAUSE = {
    "dependency": "dependency",
    "campaign_slot": "campaign_slot",
    "gate_slot": "gate_slot",
    "close_train": "merge_held",
    "red_base": "merge_held",
}

_DEDUPE_TYPES = ("wait", "transition", "run.start", "gate", "gate_waiting")


def blockers_detail(blocked_by) -> str | None:
    """The `detail` of a `dependency` wait: the blocking ids, sorted, comma-joined."""
    return ",".join(sorted(str(b) for b in blocked_by or [])) or None


# ---- usage limits (SPEC-0872) ---------------------------------------------------------------

# the personas of a state whose step is an agent run; REVIEWING and OPENING are chosen below
_STATE_PERSONAS = {"SPEC_WRITING": "spec_writer", "SPEC_REVIEW": "spec_reviewer",
                   "IMPLEMENTING": "implementer", "TRIAGING": "gate_triager",
                   "DIVERGENCE_TRIAGE": "divergence_triager", "CLOSING": "conflict_resolver"}


def normalize(cause, detail) -> tuple:
    """Old `other` details that are causes of their own now."""
    if (cause, detail) == ("other", "temp_pressure"):       # SPEC-0887
        return "temp_space", None
    if cause == "other" and detail in ("between_steps", "not_recorded"):
        return detail, None
    return cause, detail


def replaced(cause, detail) -> bool:
    """Whether a usage limit explains this wait; every other cause is kept."""
    return cause in ("campaign_slot", "between_steps", "not_recorded") \
        or (cause == "other" and detail in ("rate_limited", "persona_cap"))


class Period(NamedTuple):
    start: dt.datetime
    end: dt.datetime                  # `until` while the period has no `end`
    backend: str
    reset_at: dt.datetime | None


def limit_periods(records) -> tuple:
    """The `Period`s of `usage_limits.read_periods` records; a limit of one model is none."""
    out = []
    for rec in records:
        start = H._parse_ts(rec.get("start"))
        end = H._parse_ts(rec.get("end") or rec.get("until"))
        if rec.get("kind") != "model" and rec.get("backend") and start and end:
            out.append(Period(start, end, str(rec["backend"]), H._parse_ts(rec.get("reset_at"))))
    return tuple(out)


_PERIODS: dict = {}     # path -> ((size, mtime_ns, inode), periods)


def load_periods(cfg) -> tuple:
    """The limit periods, read again only when the file changes; the same object while equal."""
    from . import usage_limits as UL
    path = UL.periods_path(cfg)
    with _PARSED_LOCK:
        try:
            st = path.stat()
        except OSError:
            return ()
        key = (st.st_size, st.st_mtime_ns, st.st_ino)
        hit = _PERIODS.get(str(path))
        if not hit or hit[0] != key:
            value = limit_periods(UL.read_periods(cfg))
            hit = _PERIODS[str(path)] = (key, hit[1] if hit and hit[1] == value else value)
        return hit[1]


def holding_period(periods, at, backends=None) -> Period | None:
    """Of the periods holding at `at` (of `backends`; None: any), the one that ends last."""
    return max((p for p in periods if p.start <= at < p.end
                and (backends is None or p.backend in backends)),
               key=lambda p: p.end, default=None)


def limit_of(ledger: list, periods, now) -> tuple | None:
    """SPEC-0902: `(backend, until)` while the wait in force in `ledger` has cause `usage_limit`
    and a period of that backend holds at `now`; `until` is the period's reset time, else its
    end."""
    wait = in_force(ledger) or {}
    if wait.get("cause") != "usage_limit":
        return None
    period = holding_period(periods, now, {wait.get("detail")})
    return (wait["detail"], period.reset_at or period.end) if period else None


def limit_hold(cfg, cid, now) -> tuple | None:
    """SPEC-0902: `limit_of` for campaign `cid`. Anything that cannot be read gives None, so
    the alert is delivered."""
    try:
        return limit_of(store.read_ledger(cfg, cid), load_periods(cfg), now) if cid else None
    except Exception:                                   # noqa: BLE001
        return None


def step_state(state: dict) -> str | None:
    """The state whose step is next: what a WAITING campaign resumes to, OPENING when queued."""
    name = state.get("state")
    if name == "WAITING":
        return (state.get("waiting") or {}).get("resume_to") or "IMPLEMENTING"
    return "OPENING" if name == "QUEUED" else name


def step_personas(state: dict, profile) -> tuple:
    """The personas of the next step of `state`; () when it is no agent run. Pure."""
    from .profiles import reviewers_of
    from .queue import has_no_spec, needs_claude
    name = step_state(state)
    if not needs_claude({**state, "state": name}):
        return ()
    if name == "REVIEWING":
        return tuple(reviewers_of(profile, state))
    if name == "OPENING":
        return ("spec_writer" if has_no_spec(state) else "implementer",)
    persona = _STATE_PERSONAS.get(name)
    return (persona,) if persona else ()


def next_backends(cfg, state: dict) -> set:
    """The backends of the next step's personas as configured now. A persona `spawn_backend`
    raises for counts as not limited. Never raises."""
    from . import backend_preflight, profiles
    out: set = set()
    try:
        profile = profiles.resolve_profile(
            cfg, state.get("profile"), project_root=(state.get("repo") or {}).get("root"))
        personas = step_personas(state, profile)
    except Exception:                                       # noqa: BLE001
        return out
    for persona in personas:
        try:
            out.add(backend_preflight.spawn_backend(cfg, state, persona)[0])
        except Exception:                                   # noqa: BLE001
            pass
    return out


def limit_label(backend, periods, now) -> str:
    """The one wording of a usage limit, with the reset time while it holds and is ahead."""
    now = H._aware(now)
    text = f"usage limit ({backend})"
    period = holding_period(periods, now, {backend})
    if period and period.reset_at and period.reset_at > now:
        at = period.reset_at.astimezone()
        day = "" if at.date() == now.astimezone().date() else f"{at:%a} "
        text += f", until {day}{at.hour % 12 or 12}:{at.minute:02d} {'pm' if at.hour >= 12 else 'am'}"
    return text


def limit_labels(backends, periods, now) -> dict:
    return {b: limit_label(b, periods, now) for b in sorted(backends)}


# ---- recording ------------------------------------------------------------------------------

def record(cfg, cid, cause, detail=None, runner_since=None) -> None:
    """Append a `wait` ledger event when `(cause, detail)` differs from the one in force: the last
    `wait` after the latest transition, `run.start`, `gate` and `gate_waiting` entry, and not
    older than the running runner's start (`runner_since`). Never raises."""
    try:
        if not store.campaign_dir(cfg, cid).is_dir():
            return
        with store.item_lock(cfg, cid):
            last = in_force(store.read_ledger(cfg, cid, types=_DEDUPE_TYPES))
            if last and (last.get("cause"), last.get("detail")) == (cause, detail):
                since, at = H._parse_ts(runner_since), H._parse_ts(last.get("ts"))
                if not (since and at and at < since):
                    return
            store.append_event(cfg, cid, "wait", {"cause": cause, "detail": detail})
    except Exception as e:                                  # noqa: BLE001 - never into the tick
        try:
            from .queue import journal
            journal(cfg, "wait_record_failed", campaign=cid, error=f"{type(e).__name__}: {e}")
        except Exception:                                   # noqa: BLE001
            pass


def in_force(ledger: list) -> dict | None:
    """The `wait` entry nothing in the ledger has ended yet, else None."""
    last = None
    for ev in ledger:
        if ev.get("type") in _DEDUPE_TYPES:
            last = ev if ev["type"] == "wait" else None
    return last


# ---- work -----------------------------------------------------------------------------------

def work_spans(ledger, runs, leaf_of_persona, start, end, now) -> list:
    """`(leaf or None, start, end)` per agent run and gate, clipped to the window."""
    moves = sorted(filter(None, (H._parse_ts(e.get("ts")) for e in ledger
                                 if e.get("type") == "transition")))
    spans = []
    for run in runs:
        began = H._parse_ts(run.get("started_at"))
        if not began:
            continue
        moved = next((t for t in moves if t > began), None)
        duration = run.get("duration_s")
        if run.get("status") == "running":
            ended = moved or now      # a dead runner's run must not absorb later idle time
        elif duration is not None:
            ended = began + dt.timedelta(seconds=duration)
        else:
            ended = moved
        spans.append((leaf_of_persona.get(run.get("persona")), began, ended))
    for began, took in _gates(ledger):
        spans.append(("gate_run", began, began + took))
    return [(leaf, max(a, start), min(b, end)) for leaf, a, b in spans
            if b and min(b, end) > max(a, start)]


def _gates(ledger):
    """`(started, duration)` of each recorded gate run."""
    for event in ledger:
        duration = event.get("duration_s")
        if event.get("type") != "gate" or not isinstance(duration, (int, float)):
            continue
        took = dt.timedelta(seconds=max(0, duration))
        began = H._parse_ts(event.get("started_at"))
        if not began:                 # the event is appended when the gate ends
            stamp = H._parse_ts(event.get("ts"))
            began = stamp - took if stamp else None
        if began:
            yield began, took


def _slot_waits(ledger):
    """`(start, end)` of the slot wait of each recorded gate run (SPEC-0745): the seconds before it
    started that it waited for a gate slot or, on the worker, for Slurm to start its job."""
    ran = [e for e in ledger if e.get("type") == "gate"
           and isinstance(e.get("duration_s"), (int, float))]
    for event in ran:
        waited = event.get("slot_wait_s")
        if not isinstance(waited, (int, float)) or waited <= 0:
            continue
        for began, _ in _gates([event]):
            start = began - dt.timedelta(seconds=waited)
            # the wait began after the campaign's last step before this gate
            earlier = [t for e in ledger if e.get("type") in ("transition", "run.start")
                       and (t := H._parse_ts(e.get("ts"))) and start < t <= began]
            yield max([start, *earlier]), began


# ---- evidence -------------------------------------------------------------------------------

@dataclass
class Evidence:
    drains: list = field(default_factory=list)      # (start, end or None, "draining"|"restarting")
    stops: list = field(default_factory=list)       # (start, end or None)
    admissions: list = field(default_factory=list)  # (ts, ready campaign ids)
    red: dict = field(default_factory=dict)         # project -> [(start, end or None, episode)]
    holding: dict = field(default_factory=dict)     # campaign id -> live gate hold
    gaps: list = field(default_factory=list)
    periods: tuple = ()          # SPEC-0872: the usage limit `Period`s
    backends: object = None      # state -> the backends of its next step as configured now


_PARSED: dict = {}      # path -> ((size, mtime_ns, inode), parsed)
_PARSED_LOCK = threading.Lock()                 # the dashboard builds on several threads
_EVIDENCE_VERSION = 3   # SPEC-0697: bump when an extract below changes
_JOURNAL_KINDS = ("draining", "start", "stop", "crash", "restart", "admission_blocked")
_JOURNAL_FIELDS = ("ts", "kind", "pid", "reason", "phase", "old_pid", "ready")
_EVENT_KEYS = ("ts", "type", "from", "to", "reason", "waited_s", "slot_wait_s", "cause", "detail", "episode",
               "duration_s", "started_at", "run_id", "persona", "model", "effort", "cost_usd",
               "max_budget_usd", "verdict", "exit_code", "timed_out", "interrupted", "is_error")
_RUN_KEYS = ("persona", "started_at", "duration_s", "status", "backend")   # what `segments` reads
_RUN_EVENTS = ("run.start", "run.end", "transition")             # what run rows are made from


def _new_journal() -> dict:
    return {"rows": [], "n": 0, "held": None, "bad": []}


def _journal_row(data: dict, row: dict) -> None:
    """Keep what `_parse_journal` needs: the lifecycle rows, and before each `start` the time of
    the row ahead of it (`runner_downs` dates a silent restart by it)."""
    data["n"] += 1
    if not H._parse_ts(row.get("ts")):              # worded as `runner_downs` words it
        data["bad"].append(f"runner.jsonl: line {data['n']} timestamp malformed")
        return
    kind = row.get("kind")
    if kind not in _JOURNAL_KINDS:
        data["held"] = row["ts"]
        return
    if kind == "start" and data["held"] is not None:
        data["rows"].append({"ts": data["held"]})
    data["held"] = None
    data["rows"].append({k: row[k] for k in _JOURNAL_FIELDS if k in row})


def _new_events() -> list:
    return []


def _event_row(data: list, row: dict) -> None:
    if row.get("type") in ("red_main", "red_main_cleared"):
        kept = {k: row[k] for k in ("type", "project", "data", "ts") if k in row}
        if isinstance(kept.get("data"), dict):
            kept["data"] = {"episode": kept["data"].get("episode")}
        data.append(kept)


def _journal_extract(cfg, path, name, new_data, fold) -> tuple[list, list]:
    """`(rows, gaps)` of a journal: the kept extract of the lines already seen plus the new ones.
    `gaps` are the unparsable lines, then the malformed timestamps."""
    cache = readcache.cache_file(cfg, name.partition(".")[0], _EVIDENCE_VERSION, path)
    try:
        entry, changed, _ = readcache.fold_jsonl(
            path, name, readcache.load(cache).get("journal"), new_data, fold)
    except OSError:
        return [], [f"{name}: missing"]
    if changed:
        readcache.save(cache, {"journal": entry})
    data = entry["data"]
    rows, bad = (data["rows"], data["bad"]) if isinstance(data, dict) else (data, [])
    return [(0, row) for row in rows], [*entry["gaps"], *bad]


def _cached(cfg, path, name, new_data, fold, parse, empty, gaps):
    """`parse(rows, gaps)` of the JSONL file at `path`, cached by its size, mtime and inode; only
    the lines appended since any earlier run are read. The value stays the same object while it is
    equal (SPEC-0705): `row_fields` keeps a closed campaign's fields by it."""
    with _PARSED_LOCK:
        try:
            st = path.stat()
            key = (st.st_size, st.st_mtime_ns, st.st_ino)
        except OSError:
            key = None
        hit = _PARSED.get(str(path))
        if key is None or not hit or hit[0] != key:
            own: list = []
            try:
                rows, own = _journal_extract(cfg, path, name, new_data, fold)
                value = parse(rows, own)
            except Exception as e:                          # noqa: BLE001 - a gap, not an error
                value = empty
                own.append(f"{name}: {type(e).__name__}: {e}")
            if key is None:
                own = own or [f"{name}: missing"]
            if hit and hit[1][0] == value:
                value = hit[1][0]
            hit = _PARSED[str(path)] = (key, (value, own))
        value, own = hit[1]
        gaps.extend(own)
        return value


def _parse_journal(rows, gaps) -> tuple:
    drains, stops, admissions, draining = [], [], [], None
    stopped, restarted = {}, set()          # runner pid -> its last stop; `nw queue restart` stops
    for _, row in rows:
        kind, stamp = row.get("kind"), H._parse_ts(row.get("ts"))
        if not stamp:
            continue
        if kind == "draining":
            draining = draining or stamp
        elif kind in ("start", "stop", "crash") and draining:
            drains.append((draining, stamp, "draining"))
            draining = None
        if kind == "stop":
            stopped[row.get("pid")] = stamp
        elif kind == "restart" and row.get("phase") == "done" and row.get("old_pid") in stopped:
            restarted.add(stopped.pop(row["old_pid"]))
        elif kind == "admission_blocked":
            admissions.append((stamp, frozenset(map(str, row.get("ready") or []))))
    if draining:
        drains.append((draining, None, "draining"))
    for down, up, kind, reason in H.runner_downs(rows, gaps):
        # between the old and the new process: a code change, `nw queue restart`, or a silent one
        if kind is None or (kind == "stop" and reason == "code_changed") or down in restarted:
            drains.append((down, up, "restarting"))
        else:
            stops.append((down, up))
    return drains, stops, admissions


def _parse_events(rows, gaps) -> dict:
    opened, out = {}, {}
    for _, row in rows:
        type_, data = row.get("type"), row.get("data") or {}
        if type_ not in ("red_main", "red_main_cleared"):
            continue
        key, stamp = (row.get("project"), data.get("episode")), H._parse_ts(row.get("ts"))
        if not stamp:
            continue
        if type_ == "red_main":
            opened.setdefault(key, stamp)
        elif key in opened:
            out.setdefault(key[0], []).append((opened.pop(key), stamp, key[1]))
    for (project, episode), stamp in opened.items():
        out.setdefault(project, []).append((stamp, None, episode))
    return out


def load_evidence(cfg, campaigns=None, *, live=True) -> Evidence:
    """What `segments` derives causes from, read once per command or snapshot build. `live` adds
    the open campaigns' gate holds (only when computing up to now). Never raises."""
    out = Evidence()
    root = store.agentic_dir(cfg)
    out.drains, out.stops, out.admissions = _cached(
        cfg, root / "runner.jsonl", "runner.jsonl", _new_journal, _journal_row,
        _parse_journal, ([], [], []), out.gaps)
    out.red = _cached(cfg, root / "events.jsonl", "events.jsonl", _new_events, _event_row,
                      _parse_events, {}, out.gaps)
    known: dict = {}

    def backends(state):
        key = (state.get("id"), step_state(state))
        if key not in known:
            known[key] = next_backends(cfg, state)
        return known[key]

    try:
        out.periods, out.backends = load_periods(cfg), backends
    except Exception as e:                                  # noqa: BLE001
        out.gaps.append(f"usage limits: {type(e).__name__}: {e}")
    if live:
        try:
            for st in campaigns if campaigns is not None else store.list_campaigns(cfg):
                if st.get("state") in store.TERMINAL_STATES:
                    continue
                hold = gate_slots.holding(cfg, st["id"])
                if hold:
                    out.holding[st["id"]] = hold
        except Exception as e:                              # noqa: BLE001
            out.gaps.append(f"gate slots: {type(e).__name__}: {e}")
    return out


# ---- segments -------------------------------------------------------------------------------

def segments(state, ledger, runs, evidence, now) -> list:
    """`[{start, end, kind, cause, detail, state}]`, contiguous from the campaign's creation to
    its close, else to `now`. Pure; `start`/`end` are aware datetimes."""
    from .queue import ACTIVE_STATES, needs_claude
    now = H._aware(now)
    cid, final = state.get("id"), state.get("state")
    terminal = final in store.TERMINAL_STATES
    start, end = H.visit_bounds(state, ledger, now)
    visits = H.phase_visits(state, ledger, start, end or now)
    if not end:
        end = visits[-1].end if visits else start
    end = max(start, end)

    spans = [(a, b) for _, a, b in work_spans(ledger, runs, {}, start, end, now)]
    gate_starts = [began for began, _ in _gates(ledger)]
    hold = None if terminal else evidence.holding.get(cid)
    held_since = H._parse_ts((hold or {}).get("since"))
    if held_since:           # a running gate has no record yet
        gate_starts.append(held_since)
        if end > max(start, held_since):
            spans.append((max(start, held_since), end))
    covered = []
    for a, b in sorted(spans):
        if covered and a <= covered[-1][1]:
            covered[-1] = (covered[-1][0], max(covered[-1][1], b))
        else:
            covered.append((a, b))

    moves = [(i, e, H._parse_ts(e.get("ts"))) for i, e in enumerate(ledger)]
    run_starts = [t for _, e, t in moves if t and e.get("type") == "run.start"]
    ends = gate_starts + run_starts + [t for _, e, t in moves
                                       if t and e.get("type") == "transition"]
    slot_waits = [(a, b) for a, b in _slot_waits(ledger) if b > a]
    covers = []                                             # gate_waiting: (start, end)
    for _, e, t in moves:
        waited = e.get("waited_s")
        if t and e.get("type") == "gate_waiting" and isinstance(waited, (int, float)):
            a = t - dt.timedelta(seconds=max(0, waited))
            covers.append((a, min((x for x in ends if x >= t), default=end)))

    def during(rows):                       # this lifetime's intervals; an open one ends here
        return [(a, b or end, *rest) for a, b, *rest in rows if a < end and (b or end) > start]

    drains, stops = during(evidence.drains), during(evidence.stops)
    halts = [a for a, _, part in drains if part == "restarting"] + [a for a, _ in stops]
    waits = []                                              # (start, end, cause, detail)
    for i, e, t in moves:
        if not t or e.get("type") != "wait" or e.get("cause") not in CAUSES:
            continue
        stop = end
        for later in ledger[i + 1:]:
            at = H._parse_ts(later.get("ts"))
            if at and later.get("type") in ("wait", "transition", "run.start"):
                stop = min(stop, at)
                break
        stop = min([stop] + [x for x in gate_starts + halts + [a for a, _ in covers + slot_waits] if x >= t])
        waits.append((t, stop, e.get("cause"), e.get("detail")))

    episodes = {e.get("episode") for e in ledger if e.get("type") == "close_held"}
    red = [x for x in during(evidence.red.get(state.get("project"), [])) if x[2] in episodes]
    blockers = (state.get("backlog") or {}).get("blocked_by") if final == "QUEUED" else None
    queued_behind = final == "CLOSING" and (state.get("closing") or {}).get("queued_behind")

    admitted = {}                    # visit index -> first admission_blocked that lists it ready
    for n, v in enumerate(visits):
        if v.state == "QUEUED":
            admitted[n] = min((t for t, ready in evidence.admissions
                               if cid in ready and v.start <= t < v.end), default=None)

    cuts = {start, end}
    for group in ([(v.start, v.end) for v in visits], covered, slot_waits, covers, waits, red,
                  drains, stops, evidence.periods):
        for item in group:
            cuts.update((item[0], item[1]))
    cuts.update(t for t in admitted.values() if t)
    cuts = sorted(t for t in cuts if start <= t <= end)

    def inside(intervals, at):
        return next((x for x in intervals if x[0] <= at < x[1]), None)

    def cause_of(at, n, st):
        if st == "PARKED":
            entry = next((e for _, e, t in reversed(moves) if t and t <= at
                          and e.get("type") == "transition" and e.get("to") == "PARKED"), {})
            return "parked", entry.get("reason") or (state.get("park") or {}).get("reason")
        if inside(slot_waits, at):          # a gate was already waiting to start
            return "gate_slot", None
        w = inside(waits, at)
        if w:
            return w[2], w[3]
        if st == "WAITING":
            return "campaign_slot", None
        if st == "CLOSING":
            if inside(red, at):
                return "merge_held", "red_base"
            if queued_behind and n == len(visits) - 1:
                return "merge_held", "close_train"
        if inside(covers, at):
            return "gate_slot", None
        if st in ACTIVE_STATES and (d := inside(drains, at)):
            return "runner_restart", d[2]
        if st == "QUEUED":
            if blockers:
                return "dependency", blockers_detail(blockers)
            if admitted.get(n) and at >= admitted[n]:
                return "campaign_slot", None
            return "other", "not_recorded"
        return "other", "runner_not_running" if inside(stops, at) else "between_steps"

    began = [(t, run.get("backend")) for run in runs
             if (t := H._parse_ts(run.get("started_at")))]

    def runs_in(n, since):
        v = visits[n]
        return [backend for t, backend in began if max(since, v.start) <= t < v.end]

    def limited(at, n):
        """The backend whose limit holds the step after the moment `at` of visit `n`."""
        if n < 0 or not holding_period(evidence.periods, at):
            return None
        v = visits[n]
        step = {**state, "state": v.state}
        if v.state == "WAITING" and n + 1 < len(visits):
            step["waiting"] = {"resume_to": visits[n + 1].state}
        if v.state in ("WAITING", "QUEUED"):
            found = next((r for m in range(n + 1, len(visits)) if (r := runs_in(m, at))), [])
        else:
            found = runs_in(n, at)
        if v.state == "CLOSING":        # a past one counts only with a run later in it
            current = n == len(visits) - 1 and final == "CLOSING"
            if not found and not (current and (state.get("closing") or {}).get("resolve")):
                return None
            step["closing"] = {"resolve": True}
        elif not needs_claude({**step, "state": step_state(step)}):
            return None
        backends = {backend for backend in found if backend}
        if not backends and evidence.backends:
            backends = evidence.backends(step)
        period = holding_period(evidence.periods, at, backends)
        return period.backend if period else None

    out: list = []
    for a, b in zip(cuts, cuts[1:]):
        n = next((i for i, v in enumerate(visits) if v.start <= a < v.end), len(visits) - 1)
        st = visits[n].state if n >= 0 else final
        if inside(covered, a):
            kind, cause, detail = "work", None, None
        else:
            kind, (cause, detail) = "wait", normalize(*cause_of(a, n, st))
            if replaced(cause, detail) and (backend := limited(a, n)):
                cause, detail = "usage_limit", backend
        last = out[-1] if out else None
        if last and (last["kind"], last["cause"], last["detail"]) == (kind, cause, detail):
            last["end"], last["state"] = b, st
        else:
            out.append({"start": a, "end": b, "kind": kind, "cause": cause, "detail": detail,
                        "state": st})
    return out


# ---- totals and reports ---------------------------------------------------------------------

def _clip(segs, since=None, until=None):
    for s in segs:
        a = max(s["start"], since) if since else s["start"]
        b = min(s["end"], until) if until else s["end"]
        if b > a:
            yield {**s, "start": a, "end": b}


def _sum(rows) -> dict:
    causes = {c: round(sum(r["causes"][c] for r in rows), 3) for c in CAUSES}
    limits: dict = {}            # SPEC-0872: `causes.usage_limit` split by backend
    for r in rows:
        for backend, s in r["limits"].items():
            limits[backend] = limits.get(backend, 0.0) + s
    return {"work_s": round(sum(r["work_s"] for r in rows), 3),
            "wait_s": round(sum(causes.values()), 3), "parked_s": causes["parked"],
            "causes": causes, "limits": {b: round(s, 3) for b, s in sorted(limits.items())}}


def totals(segs, since=None, until=None) -> dict:
    """`{work_s, wait_s, parked_s, causes, limits}` of `segs` clipped to the period."""
    causes, work, limits = dict.fromkeys(CAUSES, 0.0), 0.0, {}
    for s in _clip(segs, since, until):
        took = (s["end"] - s["start"]).total_seconds()
        if s["kind"] == "work":
            work += took
        else:
            causes[s["cause"]] += took
            if s["cause"] == "usage_limit":
                backend = str(s["detail"])
                limits[backend] = limits.get(backend, 0.0) + took
    return _sum([{"work_s": work, "causes": causes, "limits": limits}])


def _iso(t) -> str | None:
    return t.astimezone().isoformat(timespec="seconds") if t else None


def parse_when(text, now) -> dt.datetime | None:
    """An ISO date or timestamp, or an age such as `24h` or `7d`; ValueError otherwise."""
    if not text:
        return None
    m = re.fullmatch(r"(\d+)([smhdw])", text.strip())
    if m:
        unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[m[2]]
        try:
            return H._aware(now) - dt.timedelta(**{unit: int(m[1])})
        except OverflowError:
            raise ValueError(f"age out of range: {text!r}") from None
    try:
        return dt.datetime.fromisoformat(text.strip()).astimezone()
    except ValueError:
        raise ValueError(f"not a date, timestamp or age: {text!r}") from None


def _ledger_row(data: dict, row: dict) -> None:
    kept = {k: row[k] for k in _EVENT_KEYS if k in row}
    if isinstance(kept.get("verdict"), dict):
        kept["verdict"] = {}                        # only its type matters to the run rows
    data["events"].append(kept)


def _new_ledger() -> dict:
    return {"events": []}


def _runs_signature(cfg, cid) -> list | None:
    """The identity of every run record file, or None when `runs/` cannot be listed."""
    try:
        with os.scandir(store.runs_dir(cfg, cid)) as entries:
            found = sorted((e.name, e.path) for e in entries if e.is_dir())
    except FileNotFoundError:
        return []
    except OSError:
        return None
    return [[name, readcache.signature(os.path.join(path, "run.json")),
             readcache.signature(os.path.join(path, "result.json"))] for name, path in found]


def _evidence_file(cfg, cid):
    return readcache.cache_file(cfg, "campaign", _EVIDENCE_VERSION, store.campaign_dir(cfg, cid))


def _read(cfg, cid, now, state=None) -> tuple:
    """`(state, ledger, runs, gaps)`. SPEC-0697: ledger events and run rows are cut down to what
    `segments` reads and kept per campaign; only appended ledger lines and changed run records
    are read again. `state`: a listed state, which may be slim, when the caller has it."""
    state = store.read_state(cfg, cid) if state is None else state
    path = store.campaign_dir(cfg, cid) / "ledger.jsonl"
    cache = _evidence_file(cfg, cid)
    doc = readcache.load(cache)
    try:
        entry, changed, rebuilt = readcache.fold_jsonl(
            path, "ledger", doc.get("ledger"), _new_ledger, _ledger_row)
    except FileNotFoundError:
        ledger, gaps = [], ["ledger: missing"]
        runs, gaps = H.campaign_run_rows(cfg, cid, state, ledger, now=now, gaps=gaps)
        return state, ledger, runs, gaps
    ledger = entry["data"]["events"]
    sig = _runs_signature(cfg, cid)
    key = [state.get("state"), sum(e.get("type") in _RUN_EVENTS for e in ledger), sig]
    kept = None if rebuilt else doc.get("runs")
    if not (sig is not None and isinstance(kept, dict) and kept.get("key") == key):
        rows, run_gaps = H.campaign_run_rows(cfg, cid, state, ledger, now=now)
        kept = {"key": key, "rows": [{k: r[k] for k in _RUN_KEYS} for r in rows],
                "gaps": run_gaps}
        changed = True
    if changed:
        readcache.save(cache, {"ledger": entry, "runs": kept})
    return state, ledger, kept["rows"], sorted(set(entry["gaps"]) | set(kept["gaps"]))


def prune(cfg, campaign_ids) -> None:
    """Drop the kept evidence of campaigns that are gone."""
    wanted = {p.name for p in (_evidence_file(cfg, cid) for cid in campaign_ids) if p}
    if not cfg.get("cache_dir"):
        return
    source = str(store.campaigns_dir(cfg))
    marker = readcache.cache_file(cfg, "campaign-list", _EVIDENCE_VERSION, source)
    before = readcache.load(marker).get("files")
    if isinstance(before, list):
        for name in set(before) - wanted:
            try:
                (marker.parent / str(name)).unlink()
            except OSError:
                pass
    if sorted(wanted) != before:
        readcache.save(marker, {"files": sorted(wanted)})


def _current(state, segs) -> dict | None:
    if state.get("state") in store.TERMINAL_STATES or not segs:
        return None
    last = segs[-1]
    return {"kind": last["kind"], "cause": last["cause"], "detail": last["detail"],
            "since": _iso(last["start"])}


def campaign_report(cfg, cid, *, since=None, until=None, now=None, evidence=None,
                    state=None) -> dict:
    """The `nw.waits.v1` document of one campaign."""
    now = H._aware(now or dt.datetime.now().astimezone())
    state, ledger, runs, gaps = _read(cfg, cid, now, state)
    if evidence is None:
        evidence = load_evidence(cfg, [state], live=until is None)
    segs = segments(state, ledger, runs, evidence, now)
    total, current = totals(segs, since, until), _current(state, segs)
    named = set(total["limits"])
    if current and current["cause"] == "usage_limit":
        named.add(current["detail"])
        current["label"] = limit_label(current["detail"], evidence.periods, now)
    return {"schema": "nw.waits.v1", "campaign": cid, "project": state.get("project"),
            "since": _iso(since), "until": _iso(until), "totals": total,
            "current": current, "limit_labels": limit_labels(named, evidence.periods, now),
            "segments": [{**s, "start": _iso(s["start"]), "end": _iso(s["end"])}
                         for s in _clip(segs, since, until)],
            "gaps": list(dict.fromkeys([*gaps, *evidence.gaps]))}


def project_report(cfg, project, *, since=None, until=None, now=None) -> dict:
    """The `nw.waits.project.v1` document: every campaign, open or closed, with time in the
    period (the last 7 days by default). Totals are campaign-seconds."""
    now = H._aware(now or dt.datetime.now().astimezone())
    since = since or (until or now) - dt.timedelta(days=7)
    states = store.list_campaigns(cfg, include_terminal=True, project=project, slim=True)
    evidence = load_evidence(cfg, states, live=until is None)
    rows, gaps = [], list(evidence.gaps)
    for st in states:
        closed = st.get("state") in store.TERMINAL_STATES and H._parse_ts(st.get("updated_at"))
        if closed and closed < since:       # `updated_at` is never before the close
            continue
        try:
            doc = campaign_report(cfg, st["id"], since=since, until=until, now=now,
                                  evidence=evidence, state=st)
        except Exception as e:                              # noqa: BLE001 - one campaign
            gaps.append(f"{st['id']}: {type(e).__name__}: {e}")
            continue
        gaps += [f"{st['id']}: {g}" for g in doc["gaps"] if g not in evidence.gaps]
        if not (doc["totals"]["work_s"] or doc["totals"]["wait_s"]):
            continue
        rows.append({"campaign": st["id"], "spec_id": st.get("spec_id"),
                     "state": st.get("state"), "totals": doc["totals"],
                     "current": doc["current"]})
    total = _sum([r["totals"] for r in rows])
    return {"schema": "nw.waits.project.v1", "project": project, "since": _iso(since),
            "until": _iso(until), "totals": total,
            "limit_labels": limit_labels(total["limits"], evidence.periods, now),
            "campaigns": rows, "gaps": gaps}


def window_segments(cfg, *, since=None, until=None, now=None) -> tuple:
    """`(rows, gaps)`: every campaign of every project with time in the period, as
    `{campaign, project, segments}` clipped to it (SPEC-0880). The reading of `campaign_report`."""
    now = H._aware(now or dt.datetime.now().astimezone())
    states = store.list_campaigns(cfg, include_terminal=True)
    evidence = load_evidence(cfg, states, live=until is None)
    rows, gaps = [], list(evidence.gaps)
    for st in states:
        closed = st.get("state") in store.TERMINAL_STATES and H._parse_ts(st.get("updated_at"))
        if closed and since and closed < since:
            continue
        try:
            state, ledger, runs, own = _read(cfg, st["id"], now)
            segs = list(_clip(segments(state, ledger, runs, evidence, now), since, until))
        except Exception as e:                              # noqa: BLE001 - one campaign
            gaps.append(f"{st['id']}: {type(e).__name__}: {e}")
            continue
        gaps += [f"{st['id']}: {g}" for g in own]
        if segs:
            rows.append({"campaign": st["id"], "segments": segs,
                         "project": state.get("project") or store.INTERNAL_PROJECT})
    return rows, gaps


# ---- dashboard rows -------------------------------------------------------------------------

_ROWS: dict = {}      # campaign dir -> (signature, (state, ledger, runs))
# campaign dir -> (signature, (drains, stops, admissions, red, periods), (state, segments)): closed
# campaigns only, whose segments move with those alone (SPEC-0705)
_CLOSED: dict = {}


def _campaign_segments(cfg, cid, evidence, now) -> tuple:
    """`(state, segments)` of one campaign, for `row_fields` and `today`."""
    key = str(store.campaign_dir(cfg, cid))
    sig = H.campaign_signature(cfg, cid)
    # `_cached` keeps an equal value as the same object
    source = (evidence.drains, evidence.stops, evidence.admissions, evidence.red,
              evidence.periods)
    done = _CLOSED.get(key)
    if done and done[0] == sig and all(a is b for a, b in zip(done[1], source)):
        return done[2]
    hit = _ROWS.get(key)
    if not hit or hit[0] != sig:
        state, ledger = store.read_state(cfg, cid), store.shared_ledger(cfg, cid)
        runs = H.campaign_run_rows(cfg, cid, state, ledger, now=now)[0]
        hit = _ROWS[key] = (sig, (state, ledger, runs))
    state, ledger, runs = hit[1]
    out = state, segments(state, ledger, runs, evidence, now)
    if state.get("state") in store.TERMINAL_STATES \
            and H.visit_bounds(state, ledger, H._aware(now))[1]:        # it does not end at `now`
        _CLOSED[key] = (sig, source, out)
    return out


def row_fields(cfg, cid, evidence, now) -> dict:
    """`{wait_now, wait_totals, work_since}` of one dashboard row; all None when it cannot be
    computed. The totals stop where the open segment starts, so they change only when a segment
    ends; `work_since` is where an open work segment started."""
    try:
        state, segs = _campaign_segments(cfg, cid, evidence, now)
        current, wait_now, work_since = _current(state, segs), None, None
        if current and current["kind"] == "wait":
            label = limit_label(current["detail"], evidence.periods, now) \
                if current["cause"] == "usage_limit" else CAUSES[current["cause"]]
            wait_now = {"cause": current["cause"], "label": label,
                        "detail": current["detail"], "since": current["since"],
                        "waited_s": int((segs[-1]["end"] - segs[-1]["start"]).total_seconds())}
        elif current:
            work_since = current["since"]
        return {"wait_now": wait_now, "wait_totals": totals(segs[:-1] if current else segs),
                "work_since": work_since}
    except Exception:                                       # noqa: BLE001 - one row
        return {"wait_now": None, "wait_totals": None, "work_since": None}


def today(cfg, evidence, now) -> dict:
    """Each project's time of the current local day, up to the whole minute (SPEC-0794):
    `held_s` is the waiting that is neither parked nor `dependency`, which is `turn_s`. Every
    open campaign counts and every campaign closed today; one that cannot be computed does not."""
    now = H._aware(now)
    local = now.astimezone()
    day = dt.datetime.combine(local.date(), dt.time()).astimezone()
    until = local.replace(second=0, microsecond=0)
    found: dict = {}
    for st in store.list_campaigns(cfg, include_terminal=True):
        closed = st.get("state") in store.TERMINAL_STATES and H._parse_ts(st.get("updated_at"))
        if closed and closed < day:         # `updated_at` is never before the close
            continue
        try:
            row = totals(_campaign_segments(cfg, st["id"], evidence, now)[1], day, until)
        except Exception:                                   # noqa: BLE001 - one campaign
            continue
        found.setdefault(st.get("project") or store.INTERNAL_PROJECT, []).append(row)
    projects = []
    for project in sorted(found):
        total = _sum(found[project])
        causes = {c: v for c, v in total["causes"].items() if c not in ("parked", "dependency")}
        row = {"project": project, "work_s": total["work_s"],
               "held_s": round(sum(causes.values()), 3),
               "turn_s": total["causes"]["dependency"], "causes": causes,
               "limits": total["limits"]}
        if row["work_s"] or row["held_s"] or row["turn_s"]:
            projects.append(row)
    named = {b for row in projects for b in row["limits"]}
    named |= {p.backend for p in evidence.periods if p.start <= now < p.end}
    return {"day_start": _iso(day), "until": _iso(until), "projects": projects,
            "limit_labels": limit_labels(named, evidence.periods, now)}
