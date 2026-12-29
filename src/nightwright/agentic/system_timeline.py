"""SPEC-0880: what state the system was in, apart from the work items, and what waited then.

`<agentic>/system-timeline.jsonl`: append-only, one whole record per line, the last line per `id`
wins; a period is appended open and appended again when it ends. It is built from the runner
journal, the red-main events and the usage limit record, plus the runner's samples of what nothing
else records. `sync` reads only what is new (offsets in `system-timeline.state.json`) and writes
under `system-timeline.lock`; `report` joins the periods with campaign waits by time."""
from __future__ import annotations

import bisect
import contextlib
import datetime as dt
import fcntl
import itertools
import json
import os
from pathlib import Path

from ..export import _atomic_write
from . import readcache, store
from . import machine_history as MH
from . import resource_meter as RSM
from . import history as H

SCHEMA = "nw.system.v1"
REPORT_SCHEMA = "nw.system.timeline.v1"
_VERSION = 1                        # bump when the extract of the log changes
SAMPLE_S = 30
STALE_INFO_S = 900                  # a worker's cached `info` older than this is unreadable
MAX_BYTES = 20 * 1024 * 1024
TARGET_BYTES = 15 * 1024 * 1024
KEEP_DAYS = 90
LOW_DISK_BYTES = 5 * 1024 ** 3
LOW_DISK_SHARE = 0.05
LOW_MEMORY_SHARE = 0.10
CLEAR = 1.25                        # a low state ends this far above its threshold
LOCAL = "local"
_SAMPLED = ("machine", "slots", "resource")
_UPDATE_ENDS = ("worker_updated", "worker_update_failed", "worker_update_timeout")
NO_SCOPE = "no project scope: pass --project NAME or --all-projects to list items"


def log_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "system-timeline.jsonl"


def state_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "system-timeline.state.json"


@contextlib.contextmanager
def _lock(cfg):
    path = store.agentic_dir(cfg) / "system-timeline.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                            # drops the flock


def _iso(t: dt.datetime) -> str:
    return t.astimezone().isoformat(timespec="seconds")


def _record(kind: str, what: str, start: str, *, source: str, subject=(), id=None, end=None,
            why=None, machine=None, backend=None, project=None, held=None, in_use=None,
            limit=None, pool=None, scope=None, refs=(), level=None) -> dict:
    return {"schema": SCHEMA, "id": id or ":".join([kind, what, *subject, start]), "kind": kind,
            "what": what, "start": start, "end": end, "why": why, "machine": machine,
            "backend": backend, "project": project, "held": held, "in_use": in_use,
            "limit": limit, "pool": pool, "scope": scope, "refs": list(refs), "source": source,
            "level": level}


# ---- the log ----------------------------------------------------------------------------------

_LOG: dict = {}         # log path -> the `readcache.fold_jsonl` entry of this process


def _log_row(data: dict, row: dict) -> None:
    if isinstance(row.get("id"), str) and H._parse_ts(row.get("start")):
        data[row["id"]] = row


def _records(cfg, *, persist: bool = False) -> tuple[dict, list]:
    """`({id: record}, gaps)` of the log; only lines appended since the last read are parsed.
    `persist` keeps the fold on disk for the next process."""
    path = log_path(cfg)
    cache = readcache.cache_file(cfg, "system-timeline", _VERSION, path)
    entry = _LOG.get(str(path)) or readcache.load(cache).get("log")
    try:
        entry, changed, _ = readcache.fold_jsonl(path, path.name, entry, dict, _log_row)
    except FileNotFoundError:
        return {}, []
    _LOG[str(path)] = entry
    if persist and changed:
        readcache.save(cache, {"log": entry})
    return dict(entry["data"]), list(entry["gaps"])


def _append(cfg, records) -> None:
    path = log_path(cfg)
    data = "".join(json.dumps(r) + "\n" for r in records).encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data            # never glue a record to a torn last line
        while data:
            data = data[os.write(fd, data):]
    finally:
        os.close(fd)


def _compact(cfg, state: dict, now: dt.datetime) -> None:
    """Above `MAX_BYTES`: one line per id, without periods that ended over `KEEP_DAYS` ago; then,
    while above `TARGET_BYTES`, without the oldest ended `slots` records, then the oldest ended
    others. Open periods stay. `state["floor"]` keeps what was dropped from being filled in
    again."""
    path = log_path(cfg)
    try:
        if path.stat().st_size <= MAX_BYTES:
            return
    except OSError:
        return
    cutoff = now - dt.timedelta(days=KEEP_DAYS)
    floor = max(filter(None, (H._parse_ts(state.get("floor")), cutoff)))
    records, _ = _records(cfg)
    lines = {i: json.dumps(r) + "\n" for i, r in records.items()
             if r.get("end") is None or H._parse_ts(r["end"]) >= cutoff}
    size = sum(len(line.encode("utf-8")) for line in lines.values())
    ended = sorted((records[i] for i in lines if records[i].get("end") is not None),
                   key=lambda r: (r.get("kind") != "slots", H._parse_ts(r["end"])))
    for rec in ended:
        if size <= TARGET_BYTES:
            break
        size -= len(lines.pop(rec["id"]).encode("utf-8"))
        if rec.get("kind") != "slots":     # only slots are never read from a journal again
            floor = max(floor, H._parse_ts(rec["end"]))
    _atomic_write(path, "".join(lines.values()), encoding="utf-8")
    state["floor"] = _iso(floor)


# ---- one sync ---------------------------------------------------------------------------------

class _Sync:
    """The log as read (`current`) and what this sync changes (`out`, the last value per id)."""

    def __init__(self, current: dict):
        self.current, self.out = current, {}

    def put(self, rec: dict) -> None:
        self.out[rec["id"]] = rec

    def open(self) -> list:
        return [r for r in {**self.current, **self.out}.values() if r.get("end") is None]

    def end(self, rec: dict, at: str) -> None:
        """End `rec` at `at`, never before its start."""
        if H._parse_ts(at) < H._parse_ts(rec["start"]):
            at = rec["start"]
        self.put({**rec, "end": at})

    def changed(self, floor) -> list:
        """What differs from the log. A closed record is never reopened by a re-read, and one
        ended at or before `floor` (compacted away) is not filled in again."""
        out = []
        for rec_id, rec in self.out.items():
            old = self.current.get(rec_id)
            if rec == old:
                continue
            if old is not None and old.get("end") is not None and rec.get("end") is None:
                continue
            if old is None and floor and rec.get("end") is not None \
                    and H._parse_ts(rec["end"]) <= floor:
                continue
            out.append(rec)
        return out


# ---- the runner journal -----------------------------------------------------------------------

def _is_restart(cfg, row: dict, stamp: dt.datetime) -> bool:
    """A stop that a new runner follows: a code change, or `nw queue restart`."""
    if row.get("kind") != "stop":
        return False
    if row.get("reason") == "code_changed":
        return True
    from . import restart as RS
    plan = RS.read_plan(cfg) or {}
    began = H._parse_ts(plan.get("started_at"))
    if not began or began > stamp:
        return False
    if (plan.get("stop") or {}).get("pid") is not None:
        return plan["stop"]["pid"] == row.get("pid")
    return plan.get("phase") == "stop" and not plan.get("error")


def _end_sampled(sync: _Sync, at: str, before: str) -> None:
    """No runner watched from `at`: the state of what was sampled until `before` is unknown."""
    limit = H._parse_ts(before)
    for rec in sync.open():
        if rec.get("kind") in _SAMPLED and H._parse_ts(rec["start"]) <= limit:
            sync.end(rec, at)


def _last_alive(sync: _Sync, last: str, sampled_at, start: str) -> str:
    """When the runner that a silent restart (`start`) replaced was last seen: the later of its
    last journal row and last sample, as an idle runner samples without journalling. A re-read
    keeps what was written: by then `sampled_at` is a newer runner's."""
    for rec in sync.current.values():
        if rec["kind"] == "runner" and rec["why"] == "silent restart" and rec["end"] == start:
            return rec["start"]
    sampled = H._parse_ts(sampled_at)
    if sampled and H._parse_ts(last) < sampled <= H._parse_ts(start):
        return sampled_at
    return last


def _kill_record(row: dict, ts: str) -> dict:
    """The change record of a memory kill the queue journalled (`oom_notes`)."""
    refs = [str(x) for x in (row.get("campaign"), row.get("run_id")) if x]
    why = f"{row.get('what')} of {row.get('campaign')}"
    if row.get("run_id"):
        why += f" ({row['run_id']})"
    if isinstance(row.get("count"), int) and row["count"] > 1:
        why += f", {row['count']} processes"
    return _record("resource", "oom_kill", ts, end=ts, subject=tuple(refs), source="journal",
                   machine=row.get("machine"), project=row.get("project"), refs=refs, why=why)


def _journal_row(cfg, sync: _Sync, first_sample, sampled_at, data: dict, row: dict) -> None:
    downs = H.RunnerDowns(data.get("downs"))
    stamp = H._parse_ts(row.get("ts"))
    silent = downs.feed(row, stamp)
    data["downs"] = downs.state()
    if not stamp:
        data["bad"] = data.get("bad", 0) + 1
        return
    ts, kind, last = row["ts"], row.get("kind"), data.get("last")
    data["last"] = ts
    older = first_sample is None or stamp < first_sample
    updating = data.setdefault("updating", {})

    def switch(what, at, why, planned=False):
        if data.get("run"):
            sync.end(data["run"], at)
        data["run"] = _record("runner", what, at, source="journal", why=why, machine=LOCAL)
        if planned:                                         # SPEC-0976
            data["run"]["planned"] = True
        sync.put(data["run"])

    def end_updates(at):
        for rec in updating.values():
            sync.end(rec, at)
        updating.clear()

    running = data.get("run") is None or data["run"]["what"] != "stopped"
    if kind == "oom_kill":                          # SPEC-0884
        sync.put(_kill_record(row, ts))
        return
    if kind == "start":
        if silent:
            down = _last_alive(sync, last, sampled_at, ts)
            if older:
                end_updates(down)
            _end_sampled(sync, down, ts)
            switch("stopped", down, "silent restart")
        switch("up", ts, "started")
    elif kind == "draining":
        if data.get("run") is None or data["run"]["what"] == "up":
            switch("draining", ts, "code changed")
    elif kind in ("stop", "crash"):
        restarting = _is_restart(cfg, row, stamp)
        if running:
            why = str(row.get("reason") or "stopped") if kind == "stop" \
                else f"crash: {row.get('error')}"
            switch("stopped", ts, why[:200], planned=restarting)
        if older:                           # after the first sample, the samples say
            end_updates(ts)
        if not restarting:
            _end_sampled(sync, ts, ts)
    elif kind in ("config_reloaded", "config_load_failed"):
        scope = str(row.get("scope") or "user")
        if kind == "config_reloaded":
            what, why = "changed", ", ".join(map(str, row.get("changed") or []))
        else:           # the error's type only: its text can quote a line of the file
            what, why = "invalid", str(row.get("error") or "").split(":", 1)[0]
        sync.put(_record(
            "settings", what, ts, end=ts, subject=(scope,), source="journal", scope=scope,
            project=scope.partition(":")[2] or None, why=why[:500]))
    elif older and kind == "worker_update_started":
        worker = row.get("worker")
        if isinstance(worker, str) and worker not in updating:
            updating[worker] = _record("machine", "updating", ts, subject=(worker,),
                                       source="journal", machine=worker, why="update")
            sync.put(updating[worker])
    elif older and kind in _UPDATE_ENDS and row.get("worker") in updating:
        sync.end(updating.pop(row["worker"]), ts)


# ---- red main and usage limits ----------------------------------------------------------------

def _event_row(sync: _Sync, data: dict, row: dict) -> None:
    kind, info = row.get("type"), row.get("data")
    if kind not in ("red_main", "red_main_cleared") or not isinstance(info, dict) \
            or not H._parse_ts(row.get("ts")):
        return
    project, open_ = row.get("project"), data.setdefault("open", {})
    key = f"main:{project}:{info.get('episode')}"
    if kind == "red_main" and key not in open_:
        refs = sorted({m["campaign"] for m in info.get("merges") or []
                       if isinstance(m, dict) and m.get("campaign")})
        open_[key] = _record("main", "failing", row["ts"], id=key, source="events",
                             project=project, refs=refs,
                             why=f"red at {str(info.get('sha') or '?')[:12]}")
        sync.put(open_[key])
    elif kind == "red_main_cleared" and key in open_:
        sync.end(open_.pop(key), row["ts"])


def _set_held(cfg, sync: _Sync, first: bool) -> None:
    """`held` is the setting when the episode is first written; unknown for one already over at
    the first update."""
    from . import redmain as RM
    sett = RM.settings(cfg)
    held = bool(sett["enabled"] and sett["hold_merges"])
    for rec_id, rec in list(sync.out.items()):
        if rec["source"] != "events":
            continue
        old = sync.current.get(rec_id)
        value = old.get("held") if old else None if first and rec["end"] is not None else held
        sync.out[rec_id] = {**rec, "held": value}


def _usage_limits(cfg, sync: _Sync) -> None:
    from . import usage_limits as UL
    for p in UL.read_periods(cfg):
        if not H._parse_ts(p.get("start")):
            continue
        model = p.get("kind") == "model"
        sync.put(_record(
            "backend", "limited", p["start"], id=str(p["id"]), end=p.get("end"),
            source="usage_limits", backend=p.get("backend"),
            why=f"model limit ({p.get('model')})" if model else f"{p.get('kind')} limit",
            refs=sorted({r["campaign"] for r in p.get("cut_runs") or [] if r.get("campaign")})))


def _usage_levels(cfg, sync: _Sync, now: dt.datetime) -> None:
    """SPEC-0893: one `usage` record per backend, window and reset time, with its latest whole
    percent. It ends at the reset, or when another window of the same limit takes its place.
    SPEC-0899: a level without a reset time is named by when it was first reported, and ends
    `KEEP_S` after its latest report."""
    from . import usage_levels as UV

    def at(epoch):
        return _iso(dt.datetime.fromtimestamp(epoch, dt.timezone.utc))

    now_e, seen = now.timestamp(), {}
    for backend, window, rec in UV.records(cfg, now):
        reset = None if rec["reset_at"] is None else int(rec["reset_at"])
        mark = f"first-{int(rec['first_at'])}" if reset is None else reset
        rec_id = f"usage:{backend}:{window}:{mark}"
        seen[rec_id.rpartition(":")[0]] = (rec_id, at(rec["first_at"]))
        sync.put(_record(
            "usage", "level", at(rec["first_at"]), id=rec_id, source="usage_levels",
            end=at(reset) if reset is not None and reset <= now_e else None, backend=backend,
            why=UV.limit_name(window),
            level=None if rec["percent"] is None else int(rec["percent"])))
    levels = UV.load(cfg)["levels"]
    for rec in sync.open():
        if rec.get("kind") != "usage" or rec.get("what") != "level":
            continue
        key, _, mark = str(rec["id"]).rpartition(":")
        newer = seen.get(key)
        kept = levels.get(key.removeprefix("usage:"))
        reset = None if mark.startswith("first-") else int(mark)
        if reset is not None and reset <= now_e:
            sync.end(rec, at(reset))
        elif newer and newer[0] != rec["id"]:
            sync.end(rec, newer[1])
        elif not newer and isinstance(kept, dict) and UV._gone(kept):       # SPEC-0911
            sync.end(rec, at(kept["gone_at"]))
        elif reset is None and not newer:
            last = kept.get("reported_at") if isinstance(kept, dict) else None
            if isinstance(last, (int, float)) and last + UV.KEEP_S <= now_e:
                sync.end(rec, at(last + UV.KEEP_S))


def _usage_holds(cfg, sync: _Sync, now: dt.datetime) -> None:
    """SPEC-0900: one `usage` / `held` record per held period. An open one no tick has seen for
    `HOLDS_FRESH_S` ends where it was last seen."""
    from . import persona_gate as PG
    from . import usage_levels as UV
    for p in UV.load(cfg)["holds"]:
        start, seen = H._parse_ts(p.get("start")), H._parse_ts(p.get("seen_at"))
        if not start or not seen or p.get("window") not in UV.LIMIT_NAMES:
            continue
        end = p.get("end")
        if end is None and (now - seen).total_seconds() > PG.HOLDS_FRESH_S:
            end = p["seen_at"]
        sync.put(_record(
            "usage", "held", p["start"], id=str(p["id"]), end=end, source="usage_holds",
            backend=p.get("backend"), why=UV.LIMIT_NAMES[p["window"]],
            refs=p.get("campaigns") or []))


# ---- sampling: files and kernel counters only -------------------------------------------------

def _disk(path) -> tuple | None:
    """`(free bytes, total bytes)` of the filesystem of `path`; None when it cannot be read."""
    try:
        vfs = os.statvfs(path)
    except OSError:
        return None
    return vfs.f_bavail * vfs.f_frsize, vfs.f_blocks * vfs.f_frsize


def _memory() -> tuple | None:
    """`(available, total)` of this host from `/proc/meminfo`; None when it cannot be read."""
    from . import worker_capacity as WC
    total, available = WC._meminfo(Path("/proc"))
    return (available, total) if total and available is not None else None


def _disk_level(reading) -> tuple:
    """`(low, clear, why)` of a `(free, total or None)` reading."""
    free, total = reading
    share = free / total if total else None
    # SPEC-0909: the size limit is for a drive much larger than it, or of unknown size
    by_size = share is None or total >= 4 * LOW_DISK_BYTES
    why = f"{free / 1024 ** 3:.1f} GiB free" + ("" if share is None else f" ({share:.0%})")
    return (by_size and free < LOW_DISK_BYTES or share is not None and share < LOW_DISK_SHARE,
            (not by_size or free >= LOW_DISK_BYTES * CLEAR)
            and (share is None or share >= LOW_DISK_SHARE * CLEAR), why)


def _memory_level(reading) -> tuple:
    available, total = reading
    share = available / total
    return share < LOW_MEMORY_SHARE, share >= LOW_MEMORY_SHARE * CLEAR, f"{share:.0%} available"


class _Sample:
    def __init__(self, sync: _Sync, now: dt.datetime):
        self.sync, self.now, self.ts = sync, now, _iso(now)
        self.open = {self.key(r): r for r in sync.open() if r.get("kind") in _SAMPLED}

    @staticmethod
    def key(rec) -> tuple:
        sub = rec["what"] if rec["kind"] == "resource" else rec.get("pool")
        return rec["kind"], sub, rec.get("machine")

    def state(self, rec: dict) -> None:
        """A new record when `what`, `in_use` or `limit` differs from the open one."""
        old = self.open.get(self.key(rec))
        if old and all(old.get(k) == rec[k] for k in ("what", "in_use", "limit")):
            return
        if old:
            self.sync.end(old, self.ts)
        self.sync.put(rec)

    def slots(self, pool: str, machine: str, in_use: int, limit: int) -> None:
        self.state(_record(
            "slots", "full" if in_use >= limit else "free", self.ts, subject=(pool, machine),
            source="sample", pool=pool, machine=machine, in_use=in_use, limit=limit))

    def close(self, key: tuple, at: str | None = None) -> None:
        if key in self.open:
            self.sync.end(self.open[key], at or self.ts)

    def low(self, what: str, machine: str, readings: list, level) -> None:
        """Open on any low reading; end only when every one could be read and is clear."""
        levels = [level(r) for r in readings if r is not None]
        key = ("resource", what, machine)
        why = next((why for low, _, why in levels if low), None)
        if why is not None:
            if key not in self.open:
                self.sync.put(_record("resource", what, self.ts, subject=(machine,),
                                      source="sample", machine=machine, why=why))
        elif levels and len(levels) == len(readings) and all(clear for _, clear, _ in levels):
            self.close(key)


def _machine_state(rec: dict, now) -> tuple:
    from . import workers as WK
    if not rec["enabled"]:
        return "off", "disabled"
    if rec["draining"]:
        return ("updating", "update pending") if WK.update_pending(rec) else ("draining", None)
    if WK.in_cooldown(rec, now):
        return "down", f"cooling down until {rec.get('cooldown_until')}"
    return "up", None


def _sample_worker(sample: _Sample, rec: dict, live: dict) -> None:
    name, now = rec["name"], sample.now
    what, why = _machine_state(rec, now)
    sample.state(_record("machine", what, sample.ts, subject=(name,), source="sample",
                         machine=name, why=why))
    if rec["enabled"]:
        sample.slots("gate", name, live.get(name, 0), rec["slots"])
    else:
        sample.close(("slots", "gate", name))
    info = rec.get("info") if isinstance(rec.get("info"), dict) else {}
    at = H._parse_ts(rec.get("info_at"))
    if at is None:
        return
    if (now - at).total_seconds() > STALE_INFO_S:      # what came after is unknown
        for low in ("low_disk", "low_memory"):
            sample.close(("resource", low, name), _iso(at + dt.timedelta(seconds=STALE_INFO_S)))
        return
    free, total = info.get("free_bytes"), info.get("total_bytes")
    reading = (free, total if isinstance(total, int) else None) if isinstance(free, int) else None
    sample.low("low_disk", name, [reading], _disk_level)
    cap = info.get("capacity") if isinstance(info.get("capacity"), dict) else {}
    total, available = cap.get("mem_total_mb"), cap.get("mem_available_mb")
    reading = (available, total) if isinstance(total, int) and total > 0 \
        and isinstance(available, int) else None
    sample.low("low_memory", name, [reading], _memory_level)


def _sample_temp(cfg, sample: _Sample) -> None:
    """SPEC-0887: open exactly while `temp_pressure` stops new work: no margin to close."""
    from . import events as EV
    key = ("resource", "low_temp", LOCAL)
    try:
        pressure = EV.temp_pressure(cfg)
    except OSError:
        return
    if not pressure:
        sample.close(key)
    elif key not in sample.open:
        sample.sync.put(_record(
            "resource", "low_temp", sample.ts, subject=(LOCAL,), source="sample",
            machine=LOCAL, why=f"{EV.temp_why(pressure)} in {pressure['path']}"))


def _take_sample(cfg, sync: _Sync, given: dict, now: dt.datetime) -> None:
    """One sample. A source that cannot be read opens and closes nothing."""
    from . import gate_slots, workers as WK
    sample = _Sample(sync, now)
    if given.get("occupied") is not None and given.get("slots") is not None:
        sample.slots("campaign", LOCAL, given["occupied"], given["slots"])
    try:
        sample.slots("gate", LOCAL, len(gate_slots.held(cfg, None)),
                     gate_slots.settings(cfg)["slots"])
    except OSError:
        pass
    # the temporary space has its own limit and period (`_sample_temp`)
    sample.low("low_disk", LOCAL, [_disk(cfg["data_dir"])], _disk_level)
    sample.low("low_memory", LOCAL, [_memory()], _memory_level)
    _sample_temp(cfg, sample)
    try:
        records = [WK.normalize(cfg, r) for r in WK.read_strict(cfg)]
        live = WK.draining_jobs(cfg)                    # {worker: its live job records}
    except (OSError, ValueError):
        return
    for rec in records:
        _sample_worker(sample, rec, live)
    names = {LOCAL, *(r["name"] for r in records)}
    for key in sample.open:                             # a worker no longer registered
        if key[2] not in names:
            sample.close(key)


# ---- sync -------------------------------------------------------------------------------------

def _gaps(state: dict) -> list:
    """What the folds could not read."""
    out = [g for key in ("journal", "events") for g in (state.get(key) or {}).get("gaps") or []]
    bad = ((state.get("journal") or {}).get("data") or {}).get("bad")
    return out + ([f"runner.jsonl: {bad} rows with a malformed timestamp"] if bad else [])

def _fold(state: dict, key: str, path: Path, fold, gaps: list) -> None:
    try:
        entry, _, _ = readcache.fold_jsonl(path, path.name, state.get(key), dict, fold)
    except FileNotFoundError:
        return
    except OSError as e:
        gaps.append(f"{path.name}: {type(e).__name__}: {e}")
        return
    state[key] = entry


def sync(cfg, sample: dict | None = None, now: dt.datetime | None = None) -> list:
    """Append what is new in the journals, and with `sample` (the tick's `{occupied, slots}`; only
    the runner passes it) a sample at most every `SAMPLE_S`. The first call fills in the past.
    Returns what could not be read."""
    from . import events as EV
    from . import usage_limits as UL
    now = H._aware(now or dt.datetime.now().astimezone())
    root, gaps = store.agentic_dir(cfg), []
    with _lock(cfg):
        state = readcache.load(state_path(cfg))
        current, _ = _records(cfg, persist=sample is None)    # the reader keeps its fold
        work = _Sync(current)
        first_sample = H._parse_ts(state.get("first_sample")) or min(
            (H._parse_ts(r["start"]) for r in current.values() if r.get("source") == "sample"),
            default=None)
        seen = state.get("sampled_at")          # before this sync samples
        _fold(state, "journal", root / "runner.jsonl",
              lambda data, row: _journal_row(cfg, work, first_sample, seen, data, row), gaps)
        _fold(state, "events", EV.events_path(cfg),
              lambda data, row: _event_row(work, data, row), gaps)
        _set_held(cfg, work, not state.get("synced"))
        state["synced"] = True
        signature = readcache.signature(UL.periods_path(cfg))
        if signature != state.get("limits"):
            _usage_limits(cfg, work)
            state["limits"] = signature
        _usage_levels(cfg, work, now)                   # SPEC-0893
        _usage_holds(cfg, work, now)                    # SPEC-0900
        sampled = H._parse_ts(state.get("sampled_at"))
        if sample is not None and (sampled is None
                                   or (now - sampled).total_seconds() >= SAMPLE_S):
            _take_sample(cfg, work, sample, now)
            state["sampled_at"] = _iso(now)
            state.setdefault("first_sample", _iso(now))
        if sample is not None:                      # SPEC-0884: never fails the sync
            try:
                MH.sample(cfg, state, sample, now)
            except Exception as e:                  # noqa: BLE001
                gaps.append(f"machine sample: {type(e).__name__}: {e}")
        changed = work.changed(H._parse_ts(state.get("floor")))
        if changed:
            _append(cfg, changed)
            _compact(cfg, state, now)
        _atomic_write(state_path(cfg), json.dumps(state), encoding="utf-8")
    return [*gaps, *_gaps(state)]


# ---- the reader -------------------------------------------------------------------------------

def _dead_runner(records: list, state: dict, now: dt.datetime) -> list:
    """No runner holds the lease: what is still open as running or sampled ends at the last
    journal row or sample, and `stopped` shows from there."""
    journal = state.get("journal") or {}
    seen = [t for t in (H._parse_ts((journal.get("data") or {}).get("last")),
                        H._parse_ts(state.get("sampled_at"))) if t]
    stale = [r for r in records if r.get("end") is None and (
        r["kind"] in _SAMPLED or r["kind"] == "runner" and r["what"] != "stopped")]
    if not seen or not stale:
        return records
    at = max(seen)
    ids = {r["id"] for r in stale}
    out = [{**r, "end": _iso(max(at, H._parse_ts(r["start"])))} if r["id"] in ids else r
           for r in records]
    if not any(r["kind"] == "runner" and r["what"] == "stopped" and r.get("end") is None
               for r in records):
        out.append(_record("runner", "stopped", _iso(at), source="journal", machine=LOCAL,
                           why="no runner holds the queue lease"))
    return out


def _explains(rec: dict):
    """`(cause, detail, project) -> bool` for the waits this period explains, or None."""
    kind, what = rec["kind"], rec["what"]
    if kind == "backend" and not str(rec.get("why")).startswith("model limit"):
        return lambda c, d, p: c == "usage_limit" and d == rec.get("backend")
    if kind == "usage" and what == "held":
        return lambda c, d, p: c == "usage_limit" and d == rec.get("backend")
    if kind == "runner" and what in ("draining", "stopped"):
        return lambda c, d, p: c == "runner_restart" or (c, d) == ("other", "runner_not_running")
    if kind == "main":
        return lambda c, d, p: (c, d) == ("merge_held", "red_base") and p == rec.get("project")
    if kind == "slots" and what == "full":
        cause = "campaign_slot" if rec.get("pool") == "campaign" else "gate_slot"
        return lambda c, d, p: c == cause
    if kind == "machine" and what != "up":
        return lambda c, d, p: c == "gate_slot"
    if kind == "resource" and what == "low_temp" and rec.get("machine") == LOCAL:
        return lambda c, d, p: c == "temp_space"
    return None


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 3)


def periods(cfg, *, now) -> tuple[list, list]:
    """`(records, gaps)` as the log holds them, with what a stopped runner left open ended
    (SPEC-0903). It syncs nothing: neither the log nor its state changes."""
    from . import lease as L
    with _lock(cfg):
        found, gaps = _records(cfg, persist=True)
        state = readcache.load(state_path(cfg))
    records = list(found.values())
    gaps += _gaps(state)
    if not L.is_held(cfg):
        records = _dead_runner(records, state, now)
    return records, gaps


def report(cfg, *, since=None, until=None, now=None, scope=None) -> dict:
    """The periods of the window (the last 24 hours by default) with the waiting inside each, the
    window's waiting by cause, and the items of `scope` (a `cli_scope.Scope`; None: none)."""
    from . import waits as WT
    now = H._aware(now or dt.datetime.now().astimezone())
    end = until or now
    since = since or end - dt.timedelta(hours=24)
    records, gaps = periods(cfg, now=now)

    rows, wait_gaps = WT.window_segments(cfg, since=since, until=until, now=now)
    waits = [(s["start"], min(s["end"], end), s["cause"], s["detail"], row["project"],
              row["campaign"])
             for row in rows for s in row["segments"] if s["kind"] == "wait" and s["start"] < end]

    waits.sort(key=lambda w: w[0])
    starts = [w[0] for w in waits]
    reach = list(itertools.accumulate((w[1] for w in waits), max))     # latest end so far
    found = []
    for rec in sorted(records, key=lambda r: H._parse_ts(r["start"])):
        start = H._parse_ts(rec["start"])
        stop = H._parse_ts(rec.get("end")) or now
        change = stop == start and since <= start <= end
        if not (change or start < end and stop > since):
            continue
        a, b, explains = max(start, since), min(stop, end), _explains(rec)
        waiting = cost = 0.0
        for x, y, cause, detail, project, _ in \
                waits[bisect.bisect_right(reach, a):bisect.bisect_left(starts, b)]:
            took = (min(y, b) - max(x, a)).total_seconds()
            if took > 0:
                waiting += took
                if explains and explains(cause, detail, project):
                    cost += took
        found.append({**rec, "waiting_h": _hours(waiting),
                        "cost_h": _hours(cost) if explains else None})

    causes: dict = {}
    items: dict = {}
    for x, y, cause, detail, project, campaign in waits:
        took = (y - x).total_seconds()
        causes[cause] = causes.get(cause, 0.0) + took
        if scope is not None and scope.project in (None, project):
            key = (campaign, project, cause, detail)
            items[key] = items.get(key, 0.0) + took
    machine, monitor = MH.summary(cfg, since=since, until=end)          # SPEC-0884
    return {"schema": REPORT_SCHEMA, "since": _iso(since), "until": _iso(end), "periods": found,
            "machine": machine, "monitor": monitor,
            "workers": MH.workers(cfg, since=since, until=end),         # SPEC-0890
            "causes": {c: _hours(s) for c, s in sorted(causes.items(), key=lambda x: -x[1])},
            "items": [{"campaign": c, "project": p, "cause": cause, "detail": detail,
                       "hours": _hours(s)}
                      for (c, p, cause, detail), s in sorted(items.items(), key=lambda x: -x[1])],
            "note": None if scope is not None else NO_SCOPE,
            "gaps": list(dict.fromkeys([*gaps, *wait_gaps]))}
