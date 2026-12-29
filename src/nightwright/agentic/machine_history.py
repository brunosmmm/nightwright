"""SPEC-0884: the runner's light history of the whole machine.

`<agentic>/machine-samples.jsonl` (`nw.machine.v1`), beside the system timeline and written under
its lock: one row per sample, merged by age into 5-minute and hourly rows, capped in size."""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from pathlib import Path

from ..export import _atomic_write
from . import resource_meter as RSM
from . import store
from . import history as H

SCHEMA = "nw.machine.v1"
SAMPLE_S, SAMPLE_PRESSED_S = 30, 120
GAP_S = 300                         # past this the time since the last sample is not spanned
MERGES = ((dt.timedelta(days=7), 3600), (dt.timedelta(hours=24), 300))   # older than, row width
KEEP = dt.timedelta(days=90)
THIN_S = 3600
MAX_BYTES = 5 * 1024 * 1024
TARGET_BYTES = 4 * 1024 * 1024
SHARES = ("cpu_busy", "cpu_stall", "mem_stall", "io_stall")


def path(cfg) -> Path:
    return store.agentic_dir(cfg) / "machine-samples.jsonl"


def read(cfg) -> list:
    """The rows, oldest first; a torn or foreign line is skipped."""
    try:
        text = path(cfg).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and H._parse_ts(row.get("at")):
            out.append(row)
    return out


def _tests(cfg, given: dict) -> int | None:
    if given.get("tests") is not None:
        return given["tests"]
    from . import gate_slots
    try:
        return len(gate_slots.held(cfg, None))
    except OSError:
        return None


def sample(cfg, state: dict, given: dict, now: dt.datetime) -> dict | None:
    """Append a row when one is due: 30 s after the last, 120 s under pressure. `state` is the
    timeline's state file, which keeps the counters. Returns the row."""
    last = H._parse_ts(state.get("machine_at"))
    elapsed = (now - last).total_seconds() if last else None
    if elapsed is not None and 0 <= elapsed < SAMPLE_S:
        return None
    began = time.thread_time()
    if elapsed is not None and 0 <= elapsed < SAMPLE_PRESSED_S and RSM.pressed():
        return None
    got = RSM.machine_sample(state.get("machine_readings"), elapsed)
    if got is None:
        return None
    values, readings, rebooted = got
    span = elapsed if elapsed and 0 < elapsed <= GAP_S and not rebooted else 0
    state["machine_at"], state["machine_readings"] = now.isoformat(), readings
    row = {"schema": SCHEMA, "at": now.isoformat(timespec="seconds"), "span_s": round(span, 1),
           "n": 1, **values, "agents": given.get("agents"), "tests": _tests(cfg, given)}
    thinned = H._parse_ts(state.get("thinned_at"))
    if thinned is None or (now - thinned).total_seconds() >= THIN_S:
        thin(cfg, now)
        state["thinned_at"] = now.isoformat()
    row["cost_ms"] = round((time.thread_time() - began) * 1000, 3)
    _append(cfg, row, now)
    return row


def _append(cfg, row: dict, now: dt.datetime) -> None:
    data = (json.dumps(row) + "\n").encode("utf-8")
    fd = os.open(path(cfg), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data             # never glue a row to a torn last line
        os.write(fd, data)
    finally:
        os.close(fd)
    if size + len(data) > MAX_BYTES:
        thin(cfg, now)


def _merge(rows: list) -> dict:
    """One row for `rows`: the lowest memory, the most agents and tests, the summed cost, span
    and count, the mean of each share and its maximum under `peak`."""
    if len(rows) == 1:
        return rows[0]
    out = {"schema": SCHEMA, "at": rows[0]["at"],
           "span_s": round(sum(r.get("span_s") or 0 for r in rows), 1),
           "n": sum(r.get("n") or 1 for r in rows)}
    for key, pick in (("mem_available_mb", min), ("agents", max), ("tests", max)):
        values = [r[key] for r in rows if r.get(key) is not None]
        out[key] = pick(values) if values else None
    peak = {}
    for key in SHARES:
        have = [r for r in rows if r.get(key) is not None]
        if have:
            out[key] = round(sum(r[key] * (r.get("n") or 1) for r in have)
                             / sum(r.get("n") or 1 for r in have), 4)
            peak[key] = max((r.get("peak") or {}).get(key, r[key]) for r in have)
    out["peak"] = peak
    out["cost_ms"] = round(sum(r.get("cost_ms") or 0 for r in rows), 3)
    return out


def thin(cfg, now: dt.datetime) -> None:
    """Merge rows by age, drop those over 90 days, and cap the file, oldest rows first."""
    rows = read(cfg)
    if not rows:
        return
    groups: dict = {}
    for i, row in enumerate(rows):
        at = H._parse_ts(row["at"])
        age = now - at
        if age > KEEP:
            continue
        width = next((w for older, w in MERGES if age > older), None)
        key = (width, int(at.timestamp() // width)) if width else (None, i)
        groups.setdefault(key, []).append(row)
    lines = [json.dumps(_merge(g)) + "\n" for g in groups.values()]
    size = sum(map(len, lines))
    first = 0
    if size > MAX_BYTES:
        while size > TARGET_BYTES and first < len(lines):
            size -= len(lines[first])
            first += 1
    _atomic_write(path(cfg), "".join(lines[first:]), encoding="utf-8")


def summary(cfg, *, since: dt.datetime, until: dt.datetime) -> tuple:
    """`(machine, monitor)` of the window, for the timeline's report."""
    rows = [r for r in read(cfg) if since <= H._parse_ts(r["at"]) <= until]

    def pick(key, fn):
        values = [r[key] for r in rows if r.get(key) is not None]
        return fn(values) if values else None

    def share(key):
        have = [r for r in rows if r.get(key) is not None]
        if not have:
            return None
        n = sum(r.get("n") or 1 for r in have)
        return {"mean": round(sum(r[key] * (r.get("n") or 1) for r in have) / n, 4),
                "peak": max((r.get("peak") or {}).get(key, r[key]) for r in have)}

    spanned = [r for r in rows if r.get("span_s")]
    cpu = sum(r.get("cost_ms") or 0 for r in spanned) / 1000
    span = sum(r["span_s"] for r in spanned)
    machine = {"rows": len(rows), "mem_available_mb": pick("mem_available_mb", min),
               **{key: share(key) for key in SHARES},
               "agents": pick("agents", max), "tests": pick("tests", max)}
    monitor = {"cpu_s": round(cpu, 6), "span_s": round(span, 1),
               "share": cpu / span if span else None}
    return machine, monitor
