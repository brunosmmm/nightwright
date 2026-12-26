"""Where campaign time goes: working against waiting, waiting split by cause (SPEC-0664).

`CAUSES` is the only list of causes. `segments` is pure and cuts a campaign's lifetime into
contiguous work and wait pieces; the tick's `wait` ledger events (`record`) say why, and for time
without one the cause is derived from the ledger, the runner journal and the queue events
(`load_evidence`). The CLI and the dashboard snapshot both read this computation."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
from dataclasses import dataclass, field

from . import gate_slots, store
from . import history as H

CAUSES = {
    "dependency": "dependency",
    "campaign_slot": "no free campaign slot",
    "gate_slot": "no free gate slot",
    "runner_restart": "runner restart",
    "merge_held": "merge held",
    "parked": "parked",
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


# ---- evidence -------------------------------------------------------------------------------

@dataclass
class Evidence:
    drains: list = field(default_factory=list)      # (start, end or None, "draining"|"restarting")
    stops: list = field(default_factory=list)       # (start, end or None)
    admissions: list = field(default_factory=list)  # (ts, ready campaign ids)
    red: dict = field(default_factory=dict)         # project -> [(start, end or None, episode)]
    holding: dict = field(default_factory=dict)     # campaign id -> live gate hold
    gaps: list = field(default_factory=list)


class _JournalFold:
    """`(drains, stops, admissions)` of `runner.jsonl`."""
    empty: tuple = ([], [], [])
    only = None
    # nine lines in ten; of several in a row only the last one's time matters
    runs_of = b'"kind": "tick"'

    def __init__(self):
        self._draining, self._drains, self._admissions = None, [], []
        self._stopped, self._restarted = {}, set()   # pid -> its last stop; `nw queue restart` stops
        self._downs = H.RunnerDowns()
        self.gaps = self._downs.gaps

    def skip(self) -> None:
        self._downs.skip()

    def feed(self, row) -> None:
        kind, stamp = row.get("kind"), H._parse_ts(row.get("ts"))
        self._downs.feed(row, stamp)
        if not stamp:
            return
        if kind == "draining":
            self._draining = self._draining or stamp
        elif kind in ("start", "stop", "crash") and self._draining:
            self._drains.append((self._draining, stamp, "draining"))
            self._draining = None
        if kind == "stop":
            self._stopped[row.get("pid")] = stamp
        elif kind == "restart" and row.get("phase") == "done" \
                and row.get("old_pid") in self._stopped:
            self._restarted.add(self._stopped.pop(row["old_pid"]))
        elif kind == "admission_blocked":
            self._admissions.append((stamp, frozenset(map(str, row.get("ready") or []))))

    def result(self) -> tuple:
        drains, stops = list(self._drains), []
        if self._draining:
            drains.append((self._draining, None, "draining"))
        for down, up, kind, reason in self._downs.result():
            # between the old and the new process: a code change, `nw queue restart`, or a
            # silent one
            if kind is None or (kind == "stop" and reason == "code_changed") \
                    or down in self._restarted:
                drains.append((down, up, "restarting"))
            else:
                stops.append((down, up))
        return drains, stops, list(self._admissions)


class _EventsFold:
    """`{project: [(start, end or None, episode)]}` of the red mains in `events.jsonl`."""
    empty: dict = {}
    only = b"red_main"          # no other line matters, and the log is tens of MB
    runs_of = None

    def __init__(self):
        self._opened, self._done, self.gaps = {}, {}, []

    def feed(self, row) -> None:
        type_, data = row.get("type"), row.get("data") or {}
        if type_ not in ("red_main", "red_main_cleared"):
            return
        key, stamp = (row.get("project"), data.get("episode")), H._parse_ts(row.get("ts"))
        if not stamp:
            return
        if type_ == "red_main":
            self._opened.setdefault(key, stamp)
        elif key in self._opened:
            self._done.setdefault(key[0], []).append((self._opened.pop(key), stamp, key[1]))

    def result(self) -> dict:
        out = {project: list(rows) for project, rows in self._done.items()}
        for (project, episode), stamp in self._opened.items():
            out.setdefault(project, []).append((stamp, None, episode))
        return out


class _Log:
    """One JSONL log folded as it grows (SPEC-0705): a change reads only the lines added since.
    A file that was replaced, did not grow, or no longer holds the last line read at its offset is
    folded again from the start. `value` stays the same object while it is equal."""

    def __init__(self, name, fold):
        self.name, self.fold_type = name, fold
        self.sig = self.value = None
        self._restart()

    def _restart(self) -> None:
        self.fold, self.gaps = self.fold_type(), []
        self.end, self.line, self.last = 0, 0, (0, b"")

    def read(self, path) -> tuple:
        """`(value, gaps)` now."""
        try:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
                if sig == self.sig:
                    return self.value, self.shown
                if not self._grew(f, sig):
                    self._restart()
                self._lines(f)
                value, gaps = self.fold.result(), [*self.gaps, *self.fold.gaps]
        except OSError:
            sig, value, gaps = None, self.fold_type.empty, [f"{self.name}: missing"]
        except Exception as e:                              # noqa: BLE001 - a gap, not an error
            sig, value = None, self.fold_type.empty
            gaps = [*self.gaps, f"{self.name}: {type(e).__name__}: {e}"]
        if sig is None:
            self._restart()                 # the next read starts over
        if value != self.value or self.value is None:
            self.value = value
        self.sig, self.shown = sig, gaps
        return self.value, gaps

    def _grew(self, f, sig) -> bool:
        if self.sig is None or self.sig[:2] != sig[:2] or sig[2] <= self.sig[2]:
            return False
        start, raw = self.last
        f.seek(start)
        return f.read(len(raw)) == raw

    def _lines(self, f) -> None:
        only, runs_of = self.fold_type.only, self.fold_type.runs_of
        held = None                         # (line number, line) of the newest `runs_of` line
        f.seek(self.end)
        for raw in f:
            if not raw.endswith(b"\n"):                     # a partial last line
                break
            self.last = (self.end, raw)
            self.end += len(raw)
            self.line += 1
            # a line the fold ignores is not parsed when it looks like a whole object
            whole = raw.startswith(b"{") and raw.endswith(b"}\n")
            if only and whole and only not in raw:
                continue
            if runs_of and whole and runs_of in raw:
                if held:
                    self.fold.skip()
                held = (self.line, raw)
                continue
            if held:
                self._feed(*held)
                held = None
            if raw.strip():
                self._feed(self.line, raw)
        if held:
            self._feed(*held)

    def _feed(self, line, raw) -> None:
        try:
            row = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            row = None
        if isinstance(row, dict):
            self.fold.feed(row)
        else:
            self.gaps.append(f"{self.name}: line {line} unparsable")


_LOGS: dict = {}                            # path -> _Log
_LOGS_LOCK = threading.Lock()


def _folded(path, name, fold, gaps):
    """What `fold` makes of the log at `path`; its gaps are added to `gaps`."""
    with _LOGS_LOCK:
        log = _LOGS.get(str(path))
        if log is None:
            log = _LOGS[str(path)] = _Log(name, fold)
        value, own = log.read(path)
        gaps.extend(own)
        return value


def load_evidence(cfg, campaigns=None, *, live=True) -> Evidence:
    """What `segments` derives causes from, read once per command or snapshot build. `live` adds
    the open campaigns' gate holds (only when computing up to now). Never raises."""
    out = Evidence()
    root = store.agentic_dir(cfg)
    out.drains, out.stops, out.admissions = _folded(
        root / "runner.jsonl", "runner.jsonl", _JournalFold, out.gaps)
    out.red = _folded(root / "events.jsonl", "events.jsonl", _EventsFold, out.gaps)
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
    from .queue import ACTIVE_STATES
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
        stop = min([stop] + [x for x in gate_starts + halts + [a for a, _ in covers] if x >= t])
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
    for group in ([(v.start, v.end) for v in visits], covered, covers, waits, red, drains, stops):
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

    out: list = []
    for a, b in zip(cuts, cuts[1:]):
        n = next((i for i, v in enumerate(visits) if v.start <= a < v.end), len(visits) - 1)
        st = visits[n].state if n >= 0 else final
        if inside(covered, a):
            kind, cause, detail = "work", None, None
        else:
            kind, (cause, detail) = "wait", cause_of(a, n, st)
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
    return {"work_s": round(sum(r["work_s"] for r in rows), 3),
            "wait_s": round(sum(causes.values()), 3), "parked_s": causes["parked"],
            "causes": causes}


def totals(segs, since=None, until=None) -> dict:
    """`{work_s, wait_s, parked_s, causes}` of `segs` clipped to the period."""
    causes, work = dict.fromkeys(CAUSES, 0.0), 0.0
    for s in _clip(segs, since, until):
        took = (s["end"] - s["start"]).total_seconds()
        if s["kind"] == "work":
            work += took
        else:
            causes[s["cause"]] += took
    return _sum([{"work_s": work, "causes": causes}])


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


def _read(cfg, cid, now) -> tuple:
    """`(state, ledger, runs, gaps)`."""
    state = store.read_state(cfg, cid)
    ledger, gaps = H.read_ledger_with_gaps(cfg, cid)
    runs, gaps = H.campaign_run_rows(cfg, cid, state, ledger, now=now, gaps=gaps)
    return state, ledger, runs, gaps


def _current(state, segs) -> dict | None:
    if state.get("state") in store.TERMINAL_STATES or not segs:
        return None
    last = segs[-1]
    return {"kind": last["kind"], "cause": last["cause"], "detail": last["detail"],
            "since": _iso(last["start"])}


def campaign_report(cfg, cid, *, since=None, until=None, now=None, evidence=None) -> dict:
    """The `nw.waits.v1` document of one campaign."""
    now = H._aware(now or dt.datetime.now().astimezone())
    state, ledger, runs, gaps = _read(cfg, cid, now)
    if evidence is None:
        evidence = load_evidence(cfg, [state], live=until is None)
    segs = segments(state, ledger, runs, evidence, now)
    return {"schema": "nw.waits.v1", "campaign": cid, "project": state.get("project"),
            "since": _iso(since), "until": _iso(until), "totals": totals(segs, since, until),
            "current": _current(state, segs),
            "segments": [{**s, "start": _iso(s["start"]), "end": _iso(s["end"])}
                         for s in _clip(segs, since, until)],
            "gaps": list(dict.fromkeys([*gaps, *evidence.gaps]))}


def project_report(cfg, project, *, since=None, until=None, now=None) -> dict:
    """The `nw.waits.project.v1` document: every campaign, open or closed, with time in the
    period (the last 7 days by default). Totals are campaign-seconds."""
    now = H._aware(now or dt.datetime.now().astimezone())
    since = since or (until or now) - dt.timedelta(days=7)
    states = store.list_campaigns(cfg, include_terminal=True, project=project)
    evidence = load_evidence(cfg, states, live=until is None)
    rows, gaps = [], list(evidence.gaps)
    for st in states:
        closed = st.get("state") in store.TERMINAL_STATES and H._parse_ts(st.get("updated_at"))
        if closed and closed < since:       # `updated_at` is never before the close
            continue
        try:
            doc = campaign_report(cfg, st["id"], since=since, until=until, now=now,
                                  evidence=evidence)
        except Exception as e:                              # noqa: BLE001 - one campaign
            gaps.append(f"{st['id']}: {type(e).__name__}: {e}")
            continue
        gaps += [f"{st['id']}: {g}" for g in doc["gaps"] if g not in evidence.gaps]
        if not (doc["totals"]["work_s"] or doc["totals"]["wait_s"]):
            continue
        rows.append({"campaign": st["id"], "spec_id": st.get("spec_id"),
                     "state": st.get("state"), "totals": doc["totals"],
                     "current": doc["current"]})
    return {"schema": "nw.waits.project.v1", "project": project, "since": _iso(since),
            "until": _iso(until), "totals": _sum([r["totals"] for r in rows]),
            "campaigns": rows, "gaps": gaps}


# ---- dashboard rows -------------------------------------------------------------------------

_ROWS: dict = {}      # campaign dir -> (signature, (state, ledger, runs))
# campaign dir -> (signature, (drains, stops, admissions, red), fields): closed campaigns only,
# whose fields move with those alone (SPEC-0705)
_CLOSED: dict = {}


def row_fields(cfg, cid, evidence, now) -> dict:
    """`{wait_now, wait_totals}` of one dashboard row; both None when it cannot be computed.
    The totals stop where the open segment starts, so they change only when a segment ends."""
    try:
        key = str(store.campaign_dir(cfg, cid))
        sig = H.campaign_signature(cfg, cid)
        hit = _ROWS.get(key)
        if not hit or hit[0] != sig:
            state, ledger = store.read_state(cfg, cid), store.shared_ledger(cfg, cid)
            runs = H.campaign_run_rows(cfg, cid, state, ledger, now=now)[0]
            hit = _ROWS[key] = (sig, (state, ledger, runs))
        state, ledger, runs = hit[1]
        # `_folded` keeps an equal value as the same object
        source = (evidence.drains, evidence.stops, evidence.admissions, evidence.red)
        done = _CLOSED.get(key)
        if done and done[0] == sig and all(a is b for a, b in zip(done[1], source)):
            return dict(done[2])
        segs = segments(state, ledger, runs, evidence, now)
        current, wait_now = _current(state, segs), None
        if current and current["kind"] == "wait":
            wait_now = {"cause": current["cause"], "label": CAUSES[current["cause"]],
                        "detail": current["detail"], "since": current["since"],
                        "waited_s": int((segs[-1]["end"] - segs[-1]["start"]).total_seconds())}
        out = {"wait_now": wait_now, "wait_totals": totals(segs[:-1] if current else segs)}
        if state.get("state") in store.TERMINAL_STATES \
                and H.visit_bounds(state, ledger, H._aware(now))[1]:    # it does not end at `now`
            _CLOSED[key] = (sig, source, out)
        return dict(out)
    except Exception:                                       # noqa: BLE001 - one row
        return {"wait_now": None, "wait_totals": None}
