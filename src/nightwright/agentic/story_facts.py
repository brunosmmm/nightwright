"""SPEC-0970: what went wrong in a period, the automatic decisions and the usage-limit pauses, all
by code from nw's records; no model is asked. It reads only."""
from __future__ import annotations

import datetime as dt

from . import escalations as ESC
from . import events as EV
from . import history as H
from . import store
from . import system_timeline as TL

_EVENTS = ("parked", "abandoned", "red_main_fix_opened")
PLANNED_S = 10 * 60                 # SPEC-0976: a longer planned stop did not finish
_RESOURCE = {"low_temp": (3, "Temporary space ran low <times>."),
             "low_disk": (4, "Disk space ran low <times>."),
             "low_memory": (5, "Memory ran low <times>."),
             "oom_kill": (6, "A run was killed for lack of memory <times>.")}


def _iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat(timespec="seconds")


def _epoch(text) -> float | None:
    at = H._parse_ts(text)
    return at.timestamp() if at else None


def _times(n: int) -> str:
    return {1: "once", 2: "twice"}.get(n, f"{n} times")


def _planned_restart(rec: dict, now: float) -> bool:
    """A drain or stop of a restart nw planned, which is not something that went wrong. A stop
    counts again once it has lasted over `PLANNED_S`; a drain keeps admitting work."""
    if rec.get("why") not in ("code changed", "code_changed") and not rec.get("planned"):
        return False
    if rec.get("what") == "draining":
        return True
    end = _epoch(rec.get("end"))
    return (now if end is None else end) - _epoch(rec.get("start")) <= PLANNED_S


def _sentence(rec: dict, now: float) -> tuple[tuple[int, str], str] | None:
    """`((row of the table, backend or machine), text)` of a timeline record, or None."""
    kind, what = rec.get("kind"), rec.get("what")
    if kind == "backend" and what == "limited":
        name = str(rec.get("backend"))
        shown = "Claude" if name == "claude" else name
        return (0, name), f"The {shown} usage limit stopped work <times>."
    if kind == "usage" and what == "held":
        return (1, ""), "Work was held <times> to save usage."
    if kind == "runner" and what in ("stopped", "draining") and not _planned_restart(rec, now):
        return (2, ""), "nw was not starting new work <times>."
    if kind == "resource" and what in _RESOURCE:
        row, text = _RESOURCE[what]
        return (row, ""), text
    if kind == "machine" and what in ("off", "draining", "down"):
        name = str(rec.get("machine"))
        return (7, name), f"Worker {name} was out of service <times>."
    return None


def _clipped(records: list, start: float, now: float) -> list:
    """`(record, from, to)` of the records that overlap the period; `to` is None while open."""
    out = []
    for rec in records:
        begin, end = _epoch(rec.get("start")), _epoch(rec.get("end"))
        if begin is not None and begin < now and (end is None or end > start):
            out.append((rec, max(begin, start), None if end is None else min(end, now)))
    return out


def _merged(spans) -> list:
    """The spans in order, overlapping or touching ones as one; an end of None is open."""
    out: list = []
    for a, b in sorted(spans, key=lambda s: s[0]):
        if out and (out[-1][1] is None or a <= out[-1][1]):
            if out[-1][1] is not None:
                out[-1][1] = None if b is None else max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _spans(spans: list) -> list:
    return [[_iso(a), None if b is None else _iso(b)] for a, b in spans]


def _record_sentences(found: list, project: str, now: float) -> list[dict]:
    rows: dict = {}
    for rec, a, b in found:
        if rec.get("project") not in (None, "", project) or not (hit := _sentence(rec, now)):
            continue
        rows.setdefault(hit[0], (hit[1], []))[1].append((a, b))
    out = []
    for key, (text, spans) in sorted(rows.items()):
        merged = _merged(spans)
        text = text.replace("<times>", _times(len(merged)))
        if key[0] == 0:
            held = any(b is None for _a, b in merged)
            text += " It still holds." if held else " Work went on by itself."
        out.append({"text": text, "spans": _spans(merged)})
    return out


def _event_sentences(cfg, events: list, project: str, start: float, now: float) -> list[dict]:
    found: dict = {kind: set() for kind in _EVENTS}
    for ev in events:
        at = _epoch(ev.get("ts"))
        if ev.get("project") != project or at is None or not start <= at <= now:
            continue
        # a fix item is named in the event's data
        cid = (ev.get("data") or {}).get("campaign") if ev["type"] == "red_main_fix_opened" \
            else ev.get("campaign")
        if cid:
            found[ev["type"]].add(cid)
    out = []
    if n := len(found["parked"]):
        went = sum(1 for cid in found["parked"]
                   if (st := store.campaign_state(cfg, cid))
                   and st.get("state") not in ("PARKED", "ABANDONED"))
        if n == 1:
            out.append("1 item stopped in the period. "
                       + ("It went on." if went else "It did not go on."))
        else:
            out.append(f"{n} items stopped in the period. "
                       + (f"{went} of them went on." if went else "None of them went on."))
    if n := len(found["abandoned"]):
        out.append("1 item was given up." if n == 1 else f"{n} items were given up.")
    if n := len(found["red_main_fix_opened"]):
        what = "1 fix item was" if n == 1 else f"{n} fix items were"
        out.append(f"The main branch was failing: {what} opened.")
    return [{"text": text, "spans": []} for text in out]


def facts(cfg, periods: dict[str, tuple[float, list[str]]], now: float) -> dict[str, dict]:
    """For `{period: (start epoch, projects)}`, `{period: {pauses, projects: {project: {wrong,
    decided_auto}}}}`. `wrong` is None when the timeline or the events cannot be read."""
    records, events, readable = [], [], True
    try:
        records = TL.periods(cfg, now=dt.datetime.fromtimestamp(now, dt.timezone.utc))[0]
    except Exception:                           # noqa: BLE001 — the rest is still served
        readable = False
    try:
        events = EV.read_since(cfg, types=_EVENTS)
    except Exception:                           # noqa: BLE001
        readable = False
    auto = [(rec.get("project"), at) for rec in ESC.list_all(cfg, "answered")
            if (rec.get("answer") or {}).get("auto")
            and (at := _epoch(rec.get("answered_at"))) is not None]
    out = {}
    for period, (start, projects) in periods.items():
        found = _clipped(records, start, now)
        pauses = _merged((a, now if b is None else b) for rec, a, b in found
                         if rec.get("kind") == "backend" and rec.get("what") == "limited")
        out[period] = {"pauses": _spans(pauses), "projects": {
            project: {
                "wrong": _record_sentences(found, project, now)
                + _event_sentences(cfg, events, project, start, now) if readable else None,
                "decided_auto": sum(1 for name, at in auto
                                    if name == project and start <= at <= now)}
            for project in projects}}
    return out
