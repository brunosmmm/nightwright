"""SPEC-0884: the runner's light history of the whole machine.

`<agentic>/machine-samples.jsonl` (`nw.machine.v1`), beside the system timeline and written under
its lock: one row per sample, merged by age into 5-minute and hourly rows, capped in size.

SPEC-0890: a worker box keeps `machine-samples-<host>.jsonl` while jobs run on it
(`box_sample`), and the coordinator keeps what their `done` frames bring back in
`machine-samples-<worker>.jsonl` (`keep_rows`).

SPEC-0907: an idle sampler goes on between jobs. A row whose whole interval had no nw job on the
box carries `idle`; `machine-job-<host>`'s time says when a job last ran there (`mark_job`).

SPEC-0964: under Slurm the idle sampler also asks `sinfo` about all nodes (`node_sample`) and
keeps a `nw.slurm_node.v1` row per node without an nw job in `slurm-nodes.jsonl`; the coordinator
keeps what `done` frames bring back in `slurm-nodes-<worker>.jsonl` (`keep_node_rows`)."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import math
import os
import resource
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
HELD_HOSTS_MAX = 64                 # SPEC-0907: hosts of one worker named in `machine_after`
NODE_SCHEMA = "nw.slurm_node.v1"    # SPEC-0964
NODE_S = 600
NODE_MERGES = ((dt.timedelta(hours=24), 3600),)
HELD_NODES = "slurm:nodes"          # in `held`; no host name can hold a `:`
_SINFO = ("-N", "-h", "-o", "%N|%n|%T|%O|%c|%C|%e|%m")
_GONE_SUFFIXES = ("*", "~", "#", "%")           # not answering, powered down or powering
_GONE_STATES = ("down", "unknown", "future")


def path(cfg) -> Path:
    return store.agentic_dir(cfg) / "machine-samples.jsonl"


def named_path(cfg, name: str) -> Path:
    """The samples of a box, by its host name, or of a worker, by its registry name."""
    return store.agentic_dir(cfg) / f"machine-samples-{name}.jsonl"


def job_mark(cfg, host: str) -> Path:
    return store.agentic_dir(cfg) / f"machine-job-{host}"


def mark_job(cfg, host: str) -> None:
    """SPEC-0907: a job runs on this host now."""
    mark = job_mark(cfg, host)
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.touch()
    now = time.time()                       # finer than the clock the kernel stamps files with
    os.utime(mark, (now, now))


def _job_since(cfg, host: str, since: dt.datetime) -> bool:
    """Whether a job ran on this host at or after `since`."""
    try:
        return job_mark(cfg, host).stat().st_mtime >= since.timestamp()
    except FileNotFoundError:
        return False
    except OSError:
        return True                         # unknown: not idle


def read(cfg, file: Path | None = None) -> list:
    """The rows, oldest first; a torn or foreign line is skipped."""
    try:
        text = (file or path(cfg)).read_text(encoding="utf-8", errors="replace")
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


def sample(cfg, state: dict, given, now: dt.datetime, *, file: Path | None = None,
           host: str | None = None, began: float | None = None) -> dict | None:
    """Append a row when one is due: 30 s after the last, 120 s under pressure. `state` is the
    timeline's state file, which keeps the counters. `given` is `{agents, tests}`, or a callable
    that gives it, asked only for a row that is due. Returns the row."""
    last = H._parse_ts(state.get("machine_at"))
    elapsed = (now - last).total_seconds() if last else None
    if elapsed is not None and 0 <= elapsed < SAMPLE_S:
        return None
    began = time.thread_time() if began is None else began
    if elapsed is not None and 0 <= elapsed < SAMPLE_PRESSED_S and RSM.pressed():
        return None
    got = RSM.machine_sample(state.get("machine_readings"), elapsed)
    if got is None:
        return None
    values, readings, rebooted = got
    span = elapsed if elapsed and 0 < elapsed <= GAP_S and not rebooted else 0
    state["machine_at"], state["machine_readings"] = now.isoformat(), readings
    if callable(given):
        given = given()
    row = {"schema": SCHEMA, "at": now.isoformat(timespec="seconds"), "span_s": round(span, 1),
           "n": 1, **values, "agents": given.get("agents"), "tests": _tests(cfg, given),
           **({"host": host} if host else {}),
           **({"idle": True} if given.get("idle") else {})}
    thinned = H._parse_ts(state.get("thinned_at"))
    if thinned is None or (now - thinned).total_seconds() >= THIN_S:
        thin(cfg, now, file)
        state["thinned_at"] = now.isoformat()
    row["cost_ms"] = round((time.thread_time() - began) * 1000, 3)
    _append(cfg, row, now, file)
    return row


def _boot_id() -> str | None:
    """The kernel's id of this boot; None when it cannot be read."""
    try:
        return Path(RSM.PROC, "sys/kernel/random/boot_id").read_text().strip() or None
    except (OSError, ValueError):
        return None


def box_sample(cfg, host: str, given, now: dt.datetime) -> dict | None:
    """SPEC-0890: a row of this worker box when one is due, however many jobs ask: the state
    file is held under a non-blocking `flock` and says when the last row was taken."""
    began = time.thread_time()
    directory = store.agentic_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / f"machine-state-{host}.json", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None                     # another job is sampling
        try:
            state = json.loads(os.pread(fd, 1 << 16, 0) or b"{}")
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            state = {}
        last = H._parse_ts(state.get("machine_at"))
        if last and (now - last).total_seconds() > GAP_S:   # idle since: no share over that
            state.pop("machine_readings", None)
        boot = _boot_id()
        if boot:                                        # SPEC-0963: the counters started again
            if state.get("boot_id") not in (None, boot):
                state.pop("machine_readings", None)
            state["boot_id"] = boot

        def counted():
            got = given() if callable(given) else given
            # SPEC-0907: the counts say this instant; the shares cover all since `last`
            # a `last` ahead of `now` (the clock went back) bounds no interval
            idle = (last is not None and last <= now and got.get("agents") == 0 and got.get("tests") == 0
                    and not got.get("busy") and not _job_since(cfg, host, last))
            return {**got, "idle": idle}

        row = sample(cfg, state, counted, now, file=named_path(cfg, host), host=host,
                     began=began)
        if row:
            data = json.dumps(state).encode("utf-8")
            os.pwrite(fd, data, 0)
            os.ftruncate(fd, len(data))
        return row
    finally:
        os.close(fd)                        # drops the flock


def _number(v) -> bool:
    return v is None or isinstance(v, (int, float)) and not isinstance(v, bool)


def _valid(row) -> bool:
    """Whether a row from a `done` frame can be stored and summed."""
    if not isinstance(row, dict) or not isinstance(row.get("host"), str):
        return False
    at, peak = H._parse_ts(row.get("at")), row.get("peak", {})
    return (at is not None and isinstance(peak, dict)
            and all(map(_number, peak.values()))
            and all(_number(row.get(k)) for k in
                    ("span_s", "n", "mem_available_mb", "agents", "tests", "cost_ms", *SHARES)))


def held(cfg, worker: str) -> dict:
    """SPEC-0907: `{host: at}`, the newest row held for each host of a worker (the
    `HELD_HOSTS_MAX` hosts heard from last). SPEC-0964: with node rows held, `HELD_NODES` names
    the newest of them and takes one of those places."""
    newest: dict = {}
    for row in read(cfg, named_path(cfg, worker)):
        host, at = row.get("host"), H._parse_ts(row["at"])
        if isinstance(host, str) and (host not in newest or at > newest[host][0]):
            newest[host] = (at, row["at"])
    nodes = read(cfg, node_path(cfg, worker))
    limit = HELD_HOSTS_MAX - 1 if nodes else HELD_HOSTS_MAX
    last = sorted(newest, key=lambda h: newest[h][0], reverse=True)[:limit]
    out = {host: newest[host][1] for host in sorted(last)}
    if nodes:
        held_to = max(nodes, key=_until)
        out[HELD_NODES] = held_to.get("until") or held_to["at"]
    return out


def keep_rows(cfg, worker: str, rows, *, now: dt.datetime | None = None) -> None:
    """SPEC-0890: add the rows of a worker's `done` frame that are not held yet, by `host` and
    `at`, to that worker's file, under the timeline lock. Never raises."""
    try:
        rows = [r for r in rows if _valid(r)] if isinstance(rows, list) else []
        if not rows:
            return
        from . import system_timeline as ST
        now = H._aware(now or dt.datetime.now().astimezone())
        file = named_path(cfg, worker)
        with ST._lock(cfg):
            have = read(cfg, file)
            seen = {(r.get("host"), r["at"]) for r in have}
            merged = {(r.get("host"), width, int(H._parse_ts(r["at"]).timestamp() // width))
                      for r in have if (r.get("n") or 1) > 1 for _, width in MERGES}
            new = []
            for row in rows:
                at = H._parse_ts(row["at"])
                width = next((w for older, w in MERGES if now - at > older), None)
                if (row["host"], row["at"]) in seen or width \
                        and (row["host"], width, int(at.timestamp() // width)) in merged:
                    continue                # held, alone or inside a merged row
                seen.add((row["host"], row["at"]))
                new.append({**row, "worker": worker})
            if new:
                thin(cfg, now, file, have + new)
    except Exception:                       # noqa: BLE001 — never fails a gate or a run
        pass


def _append(cfg, row: dict | list, now: dt.datetime, file: Path | None = None,
            thinned=None) -> None:
    rows = row if isinstance(row, list) else [row]
    data = "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8")
    fd = os.open(file or path(cfg), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            data = b"\n" + data             # never glue a row to a torn last line
        os.write(fd, data)
    finally:
        os.close(fd)
    if size + len(data) > MAX_BYTES:
        (thinned or thin)(cfg, now, file)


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
    if all(r.get("idle") is True for r in rows):
        out["idle"] = True
    out.update({k: rows[0][k] for k in ("host", "worker") if k in rows[0]})
    return out


def thin(cfg, now: dt.datetime, file: Path | None = None, rows: list | None = None,
         merges: tuple = MERGES, merge=_merge) -> None:
    """Merge rows by age, rows of one host (or node) only with each other, drop those over 90
    days, and cap the file, oldest rows first. `rows`, when given, replace what the file holds."""
    rows = read(cfg, file) if rows is None else rows
    rows = sorted(rows, key=lambda r: H._parse_ts(r["at"]))
    if not rows:
        return
    groups: dict = {}
    for i, row in enumerate(rows):
        at = H._parse_ts(row["at"])
        age = now - at
        if age > KEEP:
            continue
        width = next((w for older, w in merges if age > older), None)
        key = (width, int(at.timestamp() // width), row.get("host"), row.get("node"),
               row.get("worker")) if width else (None, i)
        groups.setdefault(key, []).append(row)
    lines = [json.dumps(merge(g)) + "\n" for g in groups.values()]
    size = sum(map(len, lines))
    first = 0
    if size > MAX_BYTES:
        while size > TARGET_BYTES and first < len(lines):
            size -= len(lines[first])
            first += 1
    _atomic_write(file or path(cfg), "".join(lines[first:]), encoding="utf-8")


# ---- SPEC-0964: the other nodes of a Slurm cluster ----------------------------------------------

def node_path(cfg, worker: str | None = None) -> Path:
    """This data directory's node rows, or those kept of a worker."""
    name = f"slurm-nodes-{worker}.jsonl" if worker else "slurm-nodes.jsonl"
    return store.agentic_dir(cfg) / name


def _until(row: dict) -> dt.datetime:
    """The time of the last sample in a node row: `until` of a merged one, else `at`."""
    return H._parse_ts(row.get("until")) or H._parse_ts(row["at"])


def _same_host(name: str, node: str) -> bool:
    """Whether `name` is the node name `node`, alone or followed by a domain."""
    return name == node or name.startswith(node + ".")


def _busy_hosts(cfg, since: dt.datetime) -> list:
    """The hosts whose job mark is not older than `since`."""
    found = []
    for mark in store.agentic_dir(cfg).glob("machine-job-*"):
        host = mark.name.removeprefix("machine-job-")
        if _job_since(cfg, host, since):
            found.append(host)
    return found


def _int(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _sinfo_rows(text: str) -> list:
    """`(names, row)` of each node `sinfo` lists with a numeric load and in a state whose figures
    are current, once however many partitions it is in."""
    out, seen = [], set()
    for line in text.splitlines():
        fields = [f.strip() for f in line.split("|")]
        if len(fields) != 8:
            continue
        node, hostname, state, load, cpus, cpu_states, free, total = fields
        low = state.lower()
        if not node or node in seen or low.endswith(_GONE_SUFFIXES) \
                or low.startswith(_GONE_STATES):
            continue
        try:
            load = float(load)
        except ValueError:
            continue
        if not math.isfinite(load):
            continue
        seen.add(node)
        out.append(((node, hostname), {
            "node": node, "state": state, "load": load, "cpus": _int(cpus),
            "alloc_cpus": _int(cpu_states.split("/")[0]), "mem_free_mb": _int(free),
            "mem_mb": _int(total)}))
    return out


def _cpu_s() -> float:
    """CPU time of this thread and of the children waited for."""
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.thread_time() + child.ru_utime + child.ru_stime


def node_sample(cfg, host: str, now: dt.datetime) -> list:
    """When one is due (`NODE_S` after the last asking, failed or not): ask `sinfo` for all nodes
    and append a row for each node but `host` on which no nw job ran since it was asked before.
    The state file is held under a non-blocking `flock`. Returns the rows."""
    began = _cpu_s()
    directory = store.agentic_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory / "slurm-nodes-state.json", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return []                       # another host's sampler is asking
        try:
            state = json.loads(os.pread(fd, 1 << 16, 0) or b"{}")
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            state = {}
        last = H._parse_ts(state.get("asked_at"))
        if last and 0 <= (now - last).total_seconds() < NODE_S:
            return []

        def keep():
            data = json.dumps(state).encode("utf-8")
            os.pwrite(fd, data, 0)
            os.ftruncate(fd, len(data))
        state["asked_at"] = now.isoformat()
        keep()                              # before the call: a failed one counts too
        file = node_path(cfg)
        thinned = H._parse_ts(state.get("thinned_at"))
        if thinned is None or (now - thinned).total_seconds() >= THIN_S:
            _thin_nodes(cfg, now, file)
            state["thinned_at"] = now.isoformat()
            keep()
        from . import executor_slurm as ES
        try:
            p = ES._run(ES.settings(cfg), "sinfo", *_SINFO)
        except (ES.SlurmUnavailable, ValueError):      # ValueError: output that is not text
            return []
        if p.returncode or last is None or last > now:
            return []                       # nothing to say which nodes had a job
        busy = [host, *_busy_hosts(cfg, last)]
        at = now.isoformat(timespec="seconds")
        rows = [{"schema": NODE_SCHEMA, "at": at, **row, "n": 1, "cost_ms": 0}
                for names, row in _sinfo_rows(p.stdout)
                if not any(_same_host(h, n) for h in busy for n in names if n)]
        if rows:
            rows[0]["cost_ms"] = round((_cpu_s() - began) * 1000, 3)
            _append(cfg, rows, now, file, _thin_nodes)
        return rows
    finally:
        os.close(fd)                        # drops the flock


def _merge_nodes(rows: list) -> dict:
    """One row for the rows of one node: the mean load with its maximum under `peak`, the most
    allocated CPUs, the lowest free memory, the summed count and cost, the last of the rest and,
    under `until`, the time of the last sample."""
    if len(rows) == 1:
        return rows[0]
    n = sum(r.get("n") or 1 for r in rows)

    def pick(key, fn):
        values = [r[key] for r in rows if r.get(key) is not None]
        return fn(values) if values else None
    newest = max(rows, key=_until)
    return {**rows[-1], "at": rows[0]["at"], "until": newest.get("until") or newest["at"],
            "load": round(sum(r["load"] * (r.get("n") or 1) for r in rows) / n, 4),
            "peak": {"load": max((r.get("peak") or {}).get("load", r["load"]) for r in rows)},
            "alloc_cpus": pick("alloc_cpus", max), "mem_free_mb": pick("mem_free_mb", min),
            "n": n, "cost_ms": round(sum(r.get("cost_ms") or 0 for r in rows), 3)}


def _thin_nodes(cfg, now: dt.datetime, file: Path, rows: list | None = None) -> None:
    thin(cfg, now, file, rows, NODE_MERGES, _merge_nodes)


def _valid_node(row) -> bool:
    """Whether a node row from a `done` frame can be stored and summed."""
    if not isinstance(row, dict) or not isinstance(row.get("node"), str):
        return False
    peak, until = row.get("peak", {}), row.get("until")
    return (H._parse_ts(row.get("at")) is not None
            and (until is None or H._parse_ts(until) is not None)
            and row.get("load") is not None
            and isinstance(peak, dict) and all(map(_number, peak.values()))
            and all(_number(row.get(k)) for k in
                    ("load", "cpus", "alloc_cpus", "mem_free_mb", "mem_mb", "n", "cost_ms")))


def keep_node_rows(cfg, worker: str, rows, *, now: dt.datetime | None = None) -> None:
    """Add the node rows of a worker's `done` frame that are not held yet, by `node` and `at`
    (or inside a merged row), to that worker's file, under the timeline lock. A merged row that
    reaches later than what is held of its node and hour takes the place of the held rows it
    covers. Never raises."""
    try:
        rows = [r for r in rows if _valid_node(r)] if isinstance(rows, list) else []
        if not rows:
            return
        from . import system_timeline as ST
        now = H._aware(now or dt.datetime.now().astimezone())
        file = node_path(cfg, worker)
        width = NODE_MERGES[0][1]

        def hour(row):
            return row["node"], int(H._parse_ts(row["at"]).timestamp() // width)
        with ST._lock(cfg):
            held_rows: dict = {}                    # by node and hour
            for r in read(cfg, file):
                if _valid_node(r):
                    held_rows.setdefault(hour(r), []).append(r)
            added = False
            for row in rows:
                have = held_rows.setdefault(hour(row), [])
                at = H._parse_ts(row["at"])
                if (row.get("n") or 1) > 1:         # merged by the worker
                    until = _until(row)
                    if have and until <= max(map(_until, have)):
                        continue
                    have[:] = [r for r in have
                               if not (at <= H._parse_ts(r["at"]) and _until(r) <= until)]
                elif any(r["at"] == row["at"] or (r.get("n") or 1) > 1 and at <= _until(r)
                         for r in have):
                    continue
                have.append({**row, "worker": worker})
                added = True
            if added:
                _thin_nodes(cfg, now, file, [r for have in held_rows.values() for r in have])
    except Exception:                       # noqa: BLE001 — never fails a gate or a run
        pass


def _nodes(rows: list) -> dict:
    """`{node: {rows, cpus, load: {mean, peak}, alloc_cpus, mem_free_mb}}` of node rows."""
    found: dict = {}
    for r in rows:
        found.setdefault(r["node"], []).append(r)
    out = {}
    for node in sorted(found):
        m = _merge_nodes(found[node])
        peak = (m.get("peak") or {}).get("load", m["load"])
        out[node] = {"rows": len(found[node]), "cpus": m.get("cpus"),
                     "load": {"mean": m["load"], "peak": peak},
                     "alloc_cpus": m.get("alloc_cpus"), "mem_free_mb": m.get("mem_free_mb")}
    return out


def summary(cfg, *, since: dt.datetime, until: dt.datetime) -> tuple:
    """`(machine, monitor)` of the window, for the timeline's report."""
    return _summed([r for r in read(cfg) if since <= H._parse_ts(r["at"]) <= until])


def workers(cfg, *, since: dt.datetime, until: dt.datetime) -> dict:
    """SPEC-0890: `{worker: {rows, machine, monitor, idle, nodes}}` of each worker with rows in
    the window. SPEC-0907: `idle` is `{rows, machine}` over the rows marked idle, or None.
    SPEC-0964: `nodes` is `_nodes` of its node rows, or None; their cost is in `monitor`."""
    found: dict = {}
    for file in store.agentic_dir(cfg).glob("machine-samples-*.jsonl"):
        for r in read(cfg, file):
            if isinstance(r.get("worker"), str) and since <= H._parse_ts(r["at"]) <= until:
                found.setdefault(r["worker"], []).append(r)
    nodes: dict = {}
    for file in store.agentic_dir(cfg).glob("slurm-nodes-*.jsonl"):
        for r in read(cfg, file):
            if isinstance(r.get("worker"), str) and _valid_node(r) \
                    and since <= H._parse_ts(r["at"]) <= until:
                nodes.setdefault(r["worker"], []).append(r)
    out = {}
    for name in sorted(found.keys() | nodes.keys()):
        rows, others = found.get(name, []), nodes.get(name, [])
        machine, monitor = _summed(rows)
        if others:
            cpu = monitor["cpu_s"] + sum(r.get("cost_ms") or 0 for r in others) / 1000
            monitor = {**monitor, "cpu_s": round(cpu, 6),
                       "share": cpu / monitor["span_s"] if monitor["span_s"] else None}
        quiet = [r for r in rows if r.get("idle") is True]
        out[name] = {"rows": len(rows), "machine": machine, "monitor": monitor,
                     "idle": {"rows": len(quiet), "machine": _summed(quiet)[0]}
                     if quiet else None,
                     "nodes": _nodes(others) if others else None}
    return out


def _summed(rows: list) -> tuple:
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
