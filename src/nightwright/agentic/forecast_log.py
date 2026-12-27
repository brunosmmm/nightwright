"""Forecast records, their reasons and their accuracy (SPEC-0740).

The runner computes `forecast.build` on a daemon thread and, on a later tick, writes `forecast`
ledger events and `<data_dir>/forecast/latest.json`. The dashboard documents only read that file;
`nw queue forecast --accuracy` compares each `start` record with the landing time."""
from __future__ import annotations

import datetime as dt
import json
import statistics
import threading
import time
from pathlib import Path

from ..export import _atomic_write
from . import forecast as FC
from . import history as H
from . import order_hand as OH
from . import queue as Q
from . import store
from . import waits as WT

LATEST_SCHEMA = "nw.forecast.latest.v1"
ACCURACY_SCHEMA = "nw.forecast.accuracy.v1"

INTERVAL_S = 300        # a computation at least this often
MIN_GAP_S = 60          # and no sooner than this after the last one when states changed
STALE_S = 900           # an older latest file has no forecasts; a later `start` is `seen`
TOL_S = 900             # the smallest midpoint move that is a change
WINDOW = 30             # accuracy rows per project

_IDLE = ("QUEUED", "PARKED")
_FIELDS = ("low", "high", "no_time")


def latest_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / "forecast" / "latest.json"


def _now(now=None):
    return H._aware(now or dt.datetime.now().astimezone())


def _failed(cfg, e, **fields) -> None:
    Q.journal(cfg, "forecast_record_failed", error=f"{type(e).__name__}: {e}", **fields)


# ---- the recorder ---------------------------------------------------------------------------

def compute(cfg) -> tuple:
    """`(now, forecasts with facts, accuracy document)`. Writes nothing but the samples cache."""
    now = _now()
    forecasts = FC.build(cfg, now, facts=True)
    return now, forecasts, accuracy(cfg, now=now)


class Recorder:
    """Kept on the runner's `StepPool`. One computation at a time, on its own daemon thread, so
    no tick, restart or shutdown waits for it."""

    def __init__(self, clock=time.monotonic, compute=compute):
        self.clock, self.compute = clock, compute
        self.thread: threading.Thread | None = None
        self._box: dict = {}
        self._started = None            # clock of the last start
        self._states: frozenset = frozenset()
        self._places: dict = {}         # SPEC-0802: each queued campaign's place

    def tick(self, cfg) -> None:
        """Write a finished computation, then start the next one when it is due."""
        try:
            self._finish(cfg)
        except Exception as e:                      # noqa: BLE001 - never into the tick
            _failed(cfg, e)
        self._start(cfg)

    def _finish(self, cfg) -> None:
        if self.thread is None or self.thread.is_alive():
            return
        box, self.thread, self._box = self._box, None, {}
        if "error" in box:
            raise box["error"]
        if "result" in box:
            write(cfg, *box["result"])

    def _start(self, cfg) -> None:
        if self.thread is not None:
            return
        listed = store.list_campaigns(cfg)
        states = frozenset((s.get("id"), s.get("state")) for s in listed)
        places = {s.get("id"): (p["band"], p["seq"]) if (p := OH.place_of(s)) else None
                  for s in listed if s.get("state") == "QUEUED"}
        at = self.clock()
        if self._started is not None:
            since = at - self._started
            replaced = any(c in self._places and self._places[c] != p for c, p in places.items())
            if not (replaced or since >= INTERVAL_S
                    or (states != self._states and since >= MIN_GAP_S)):
                return
        box, compute_ = {}, self.compute

        def run():
            try:
                box["result"] = compute_(cfg)
            except Exception as e:                  # noqa: BLE001 - journaled by the next tick
                box["error"] = e

        thread = threading.Thread(target=run, name="nw-forecast", daemon=True)
        thread.start()
        self.thread, self._box = thread, box
        self._started, self._states, self._places = at, states, places


def write(cfg, now, forecasts: dict, accuracy_doc: dict) -> None:
    """The ledger events of one computation, then the latest file."""
    for cid, forecast in forecasts.items():
        try:
            record(cfg, cid, forecast, now)
        except Exception as e:                      # noqa: BLE001 - one campaign
            _failed(cfg, e, campaign=cid)
    write_latest(cfg, now, forecasts, accuracy_doc)


def record(cfg, cid, forecast: dict, now) -> str | None:
    """Append the `forecast` event `forecast` calls for; its moment, None when nothing is."""
    no_time = forecast["no_time"]
    if no_time and no_time["reason"] == "runner_not_running":
        return None
    if not store.campaign_dir(cfg, cid).is_dir():
        return None
    with store.item_lock(cfg, cid):
        state = store.read_state(cfg, cid).get("state")
        if state != forecast["facts"]["state"] or state in store.TERMINAL_STATES:
            return None                             # it moved since the computation
        moment, reasons = _moment(state, store.read_ledger(cfg, cid), forecast, now)
        if moment:
            store.append_event(cfg, cid, "forecast", {
                "moment": moment, **{k: forecast[k] for k in _FIELDS},
                "reasons": reasons, "facts": forecast["facts"]}, by="tick")
    return moment


def _moment(state, ledger, forecast, now) -> tuple[str | None, list]:
    records = [e for e in ledger if e.get("type") == "forecast"]
    if state not in _IDLE and not any(e.get("moment") == "start" for e in records):
        left = _left_queue(ledger)
        if left and H._seconds(left, now) <= STALE_S:
            return "start", []
    if not records:
        return ("queued" if state == "QUEUED" else "seen"), []
    reasons = changes(records[-1], forecast)
    return ("change" if reasons else None), reasons


def _left_queue(ledger):
    """When the campaign left the queue; a park while still queued is not leaving it."""
    moves = [e for e in ledger if e.get("type") == "transition"]
    if any(e.get("from") == "QUEUED" for e in moves):
        ev = next((e for e in moves
                   if e.get("from") in _IDLE and e.get("to") not in _IDLE), None)
    else:
        ev = ledger[0] if ledger else None
    return H._parse_ts(ev.get("ts")) if ev else None


# ---- what is a change -----------------------------------------------------------------------

def _why(code: str, text: str) -> dict:
    return {"code": code, "text": text}


def _span(forecast) -> tuple[float, float]:
    low, high = (H._parse_ts(forecast[k]).timestamp() for k in ("low", "high"))
    return low, high


def changes(old: dict, new: dict) -> list[dict]:
    """The `{code, text}` reasons `new` differs from the recorded `old`; empty: no change."""
    was, why = old.get("no_time"), new.get("no_time")
    if why and not was:
        return [_why("estimate_lost", f"estimate lost: {why['text']}")]
    if was and not why:
        return [_why("estimate_appeared", f"estimate appeared, no longer: {was['text']}")]
    if was:
        if was["reason"] == why["reason"]:
            return []
        return [_why("no_time_changed", f"no estimate: {was['text']}, now: {why['text']}")]
    (old_low, old_high), (low, high) = _span(old), _span(new)
    moved = (low + high) / 2 - (old_low + old_high) / 2
    if abs(moved) <= max(TOL_S, (old_high - old_low) / 4):
        return []
    a, b = old.get("facts") or {}, new["facts"]
    out = _causes(a, b)
    if not out:
        out.append(_why("ran_longer", "ran longer than expected") if moved > 0
                   else _why("ran_faster", "ran faster than expected"))
        if a.get("history") != b.get("history"):
            out.append(_why("new_history", "compared with newer delivered campaigns"))
    return out


def _causes(a: dict, b: dict) -> list[dict]:
    """The reasons the recorded facts `a` and the new facts `b` name, in their order."""
    out = []
    before, visits = a.get("visits") or {}, b.get("visits") or {}
    back = [s for s, n in visits.items() if before.get(s) and n > before[s]]
    if back:
        out.append(_why("sent_back", f"sent back to {', '.join(back)}"))
    if b.get("state") == "WAITING":
        out.append(_why("waiting", "now waiting"))
    elif a.get("state") in ("WAITING", "PARKED") and b.get("state") != "PARKED":
        out.append(_why("resumed", "resumed"))
    if bool(a.get("main_red")) != bool(b.get("main_red")):
        out.append(_why("main_red", "main branch turned red") if b.get("main_red")
                   else _why("main_green", "main branch is green again"))
    had, has = a.get("waits_for") or {}, b.get("waits_for") or {}
    if set(had) != set(has):
        out.append(_why("blockers_changed", f"now waits for {', '.join(sorted(has))}" if has
                        else "no longer waits for another campaign"))
    else:
        late = [c for c in sorted(has) if had[c] and has[c] and abs(
            (H._parse_ts(has[c]) - H._parse_ts(had[c])).total_seconds()) > TOL_S]
        if late:
            out.append(_why("blocker_moved", f"blocker {', '.join(late)} moved"))
    if a.get("ahead") != b.get("ahead"):
        out.append(_why("queue_order", "the queue ahead of it changed"))
    if a.get("slots") != b.get("slots"):
        out.append(_why("slots_changed",
                        f"campaign slots {a.get('slots')} → {b.get('slots')}"))
    return out


# ---- the latest file ------------------------------------------------------------------------

def write_latest(cfg, now, forecasts: dict, accuracy_doc: dict) -> None:
    rows = {}
    for cid, forecast in forecasts.items():
        try:
            changed = FC.last_change(store.read_ledger(cfg, cid, types=("forecast",)))
        except Exception:                           # noqa: BLE001 - one campaign
            changed = None
        rows[cid] = {**{k: forecast[k] for k in (*_FIELDS, "main_red", "samples")},
                     "changed": changed}
    _atomic_write(latest_path(cfg), json.dumps({
        "schema": LATEST_SCHEMA, "generated_at": WT._iso(now), "campaigns": rows,
        "accuracy": {k: accuracy_doc[k] for k in ("summary", "projects")}}) + "\n")


def latest(cfg, now=None) -> dict:
    """`{generated_at, stale, campaigns, accuracy}` of the latest file, for the web documents."""
    try:
        doc = json.loads(latest_path(cfg).read_text(encoding="utf-8"))
        if doc["schema"] != LATEST_SCHEMA:
            raise ValueError("schema")
        at = H._parse_ts(doc["generated_at"])
        if at is None:
            raise ValueError("generated_at")
        stale = H._seconds(at, _now(now)) > STALE_S
        return {"generated_at": doc["generated_at"], "stale": stale,
                "campaigns": {} if stale else dict(doc["campaigns"]),
                "accuracy": doc["accuracy"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"generated_at": None, "stale": True, "campaigns": {}, "accuracy": None}


# ---- accuracy -------------------------------------------------------------------------------

def _outcome(row) -> tuple[str, float] | None:
    """`(within | early | late, landing minus midpoint)`; None for a row without a time."""
    if row["no_time"] or not row["low"] or not row["high"]:
        return None
    low, high = _span(row)
    done = H._parse_ts(row["finished_at"]).timestamp()
    word = "early" if done < low else "late" if done > high else "within"
    return word, done - (low + high) / 2


def summarize(rows: list) -> dict:
    found = [o for o in map(_outcome, rows) if o]
    errors = [e for _, e in found]
    return {"compared": len(found),
            **{word: sum(w == word for w, _ in found) for word in ("within", "early", "late")},
            "median_error_s": round(statistics.median(errors)) if errors else None,
            "median_abs_error_s": round(statistics.median(map(abs, errors))) if errors else None,
            "no_estimate": len(rows) - len(found)}


def accuracy(cfg, project=None, now=None) -> dict:
    """The `nw.forecast.accuracy.v1` document over the newest `WINDOW` rows of each project.
    No simulation and no ledger write."""
    now = _now(now)
    states = store.list_campaigns(cfg, include_terminal=True)
    live = [s for s in states if s.get("state") not in store.TERMINAL_STATES]
    closed = [s for s in states if s.get("state") in store.TERMINAL_STATES]
    found = FC.load_accuracy(cfg, closed, WT.load_evidence(cfg, live), now)

    def newest(rows):
        return sorted(rows, key=lambda r: H._time_key(r["finished_at"]), reverse=True)

    by_project: dict = {}
    for row in newest({**r, "campaign": cid} for cid, r in found.items()):
        if project is None or row["project"] == project:
            by_project.setdefault(row["project"], []).append(row)
    by_project = {p: by_project[p][:WINDOW] for p in sorted(by_project)}
    rows = newest(r for group in by_project.values() for r in group)
    return {"schema": ACCURACY_SCHEMA, "project": project, "generated_at": WT._iso(now),
            "summary": summarize(rows),
            "projects": {p: summarize(group) for p, group in by_project.items()},
            "campaigns": rows}


def _took(seconds) -> str:
    if seconds is None:
        return "-"
    minutes = round(abs(seconds) / 60)
    text = f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"
    return f"-{text}" if seconds < 0 and minutes else text


def _summary_text(name: str, s: dict) -> str:
    return (f"{name}: {s['compared']} compared, {s['within']} within, {s['early']} early, "
            f"{s['late']} late, median error {_took(s['median_error_s'])}, median absolute error "
            f"{_took(s['median_abs_error_s'])}, {s['no_estimate']} without an estimate")


def accuracy_lines(doc: dict) -> list[str]:
    """`nw queue forecast --accuracy` without `--json`."""
    if not doc["campaigns"]:
        return ["no delivered campaign has a start forecast yet"]
    out = [_summary_text("all projects", doc["summary"])]
    out += [_summary_text(p, s) for p, s in doc["projects"].items()]
    for row in doc["campaigns"]:
        outcome = _outcome(row)
        if outcome is None:
            continue
        landed = H._parse_ts(row["finished_at"]).astimezone().strftime("%m-%d %H:%M")
        spread = FC.range_text({**row, "no_time": None}).removeprefix("lands ")
        out.append(f"{row['campaign']}  forecast {spread}  landed {landed}  {outcome[0]}")
    return out
