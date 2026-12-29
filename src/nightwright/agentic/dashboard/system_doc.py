"""SPEC-0903: `GET /api/system`, the `nw.dashboard.system.v1` document of the last 48 hours: the
system timeline's periods as lane marks with what each held up, every wait of every project and
this machine's samples. Times are epoch seconds. Cached beside the snapshot cache as the roadmap
is, built off the request thread. Read-only: it syncs nothing and stores no project color. Not
imported by any queue-side module."""
from __future__ import annotations

import bisect
import datetime as dt
import hashlib
import json
import time

from ... import project_colors, worknames
from .. import history as H
from .. import machine_history as MH
from .. import store
from .. import system_timeline as ST
from .. import waits as WT
from . import roadmap as ROAD
from .snapshot import Loading, SnapshotCache, _Refresh

SCHEMA = "nw.dashboard.system.v1"
HOURS = 48
MACHINE_BUCKET_S = 600
_SLOT_OR_MERGE = ("campaign_slot", "gate_slot", "merge_held")
_LOW = {"low_disk": "low disk", "low_memory": "low memory", "low_temp": "low temporary space"}


def _clock(t: dt.datetime, now: dt.datetime) -> str:
    t = t.astimezone()
    text = f"{t.hour % 12 or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"
    return text if t.date() == now.astimezone().date() else f"{t:%a} {text}"


def _held(waits: list, explains, a: dt.datetime, b: dt.datetime) -> list:
    """`[item, seconds, largest cause]` of the waits between `a` and `b`, most first."""
    found: dict = {}
    for x, y, cause, detail, project, item in waits:
        took = (min(y, b) - max(x, a)).total_seconds()
        if took > 0 and explains(cause, detail, project):
            causes = found.setdefault(item, {})
            causes[cause] = causes.get(cause, 0.0) + took
    return [[item, round(sum(c.values()), 3), max(c, key=c.get)]
            for item, c in sorted(found.items(), key=lambda x: (-sum(x[1].values()), x[0]))]


def _words(rec: dict, end, now) -> tuple | None:
    """`(lane, title, note, list)` of one record; None for one that makes no mark."""
    kind, what, why = rec["kind"], rec["what"], rec.get("why")
    machine, project = rec.get("machine"), rec.get("project")
    if kind == "backend":
        backend = str(rec.get("backend") or "agent").capitalize()
        return ("limit", f"{backend} usage limit: {why}",
                "still in force" if end is None else f"reset {_clock(end, now)}",
                "none" if str(why).startswith("model limit") else "held")
    if kind == "main":
        held = rec.get("held")
        note = None if held is None else "merges were held" if held else "other merges went on"
        return "main", f"{project}: main was failing", note, "held"
    if kind == "machine" and what != "up":
        return "mach", f"{machine}: {what}", why, "held"
    if kind == "resource":
        if what == "oom_kill":
            return "mach", f"{machine}: memory kill" if machine else "Memory kill", why, "none"
        listed = "during" if what in ("low_disk", "low_memory") else "held"
        return "mach", f"{machine}: {_LOW.get(what, what)}", why, listed
    if kind == "settings":
        title = "Settings could not be loaded" if what == "invalid" else "Settings changed"
        return "set", f"{title} for {project}" if project else title, why, "none"
    return None                                     # `slots`, `usage`, a machine that is up


def _restarts(records: list) -> list:
    """`(records, start, end)` per restart: what drains and stops before one `up` is one."""
    runner = [r for r in records if r["kind"] == "runner"]
    ups = [H._parse_ts(r["start"]) for r in runner if r["what"] == "up"]
    groups: dict = {}
    for rec in runner:
        if rec["what"] in ("draining", "stopped"):
            # its own end, when it has one, is where the next record took over
            at = H._parse_ts(rec.get("end")) or H._parse_ts(rec["start"])
            groups.setdefault(bisect.bisect_left(ups, at), []).append(rec)
    return [(group, H._parse_ts(group[0]["start"]),
             ups[i] if i < len(ups) else H._parse_ts(group[-1].get("end")))
            for i, group in groups.items()]


def _marks(records: list, waits: list, since: dt.datetime, now: dt.datetime) -> list:
    records = sorted(records, key=lambda r: H._parse_ts(r["start"]))
    found = [([r], H._parse_ts(r["start"]), H._parse_ts(r.get("end")))
             for r in records if r["kind"] != "runner"]
    out = []
    for group, start, end in sorted(found + _restarts(records), key=lambda x: x[1]):
        stop, rec = end or now, group[0]
        if not (start < now and stop > since or stop == start and since <= start <= now):
            continue
        if rec["kind"] == "runner":
            stopped = [r for r in group if r["what"] == "stopped"]
            why = "to load its new version" if any(r.get("why") == "code changed" for r in group) \
                else (stopped[-1] if stopped else rec).get("why")
            words = "restart", "nw restarted", why, "held"
        else:
            words = _words(rec, end, now)
        if words is None:
            continue
        lane, title, note, listed = words
        explains = None if listed == "none" else \
            (lambda c, d, p: c in _SLOT_OR_MERGE) if listed == "during" else ST._explains(rec)
        a, b = max(start, since), min(stop, now)
        out.append({"id": rec["id"], "lane": lane, "title": title, "note": note,
                    "start": start.timestamp(), "end": None if end is None else end.timestamp(),
                    "list": listed if explains else "none",
                    "held": _held(waits, explains, a, b) if explains else [],
                    "machine": rec.get("machine"), "backend": rec.get("backend")})
    return out


def _machine(cfg, since: dt.datetime, now: dt.datetime) -> list:
    """`[time, lowest free memory MB, highest busy share of the processor, most agents, most test
    runs]` per 10 minutes that has samples."""
    buckets: dict = {}
    for row in MH.read(cfg):
        at = H._parse_ts(row["at"])
        if since <= at <= now:
            key = int(at.timestamp() // MACHINE_BUCKET_S) * MACHINE_BUCKET_S
            buckets.setdefault(key, []).append(row)

    def pick(values, fn):
        values = [v for v in values if v is not None]
        return fn(values) if values else None

    return [[at,
             pick((r.get("mem_available_mb") for r in rows), min),
             pick(((r.get("peak") or {}).get("cpu_busy", r.get("cpu_busy")) for r in rows), max),
             pick((r.get("agents") for r in rows), max),
             pick((r.get("tests") for r in rows), max)]
            for at, rows in sorted(buckets.items())]


def _name(namer, cid: str) -> str:
    names = namer.campaign(cid)
    return worknames.work_name(names, fallback=str(names.get("label") or cid))


def _gaps(cfg, namer, gaps: list) -> list:
    """SPEC-0909: one text per item with a gap, by its work name, and one for all other gaps.
    A campaign's gap is `<campaign>: <what>`; the raw text names files and runs."""
    names, other = set(), False
    for gap in gaps:
        cid = gap.split(": ", 1)[0]
        if store.campaign_state(cfg, cid) is None:
            other = True
        else:
            names.add(_name(namer, cid))
    out = [f"times of {name} are incomplete" for name in sorted(names)]
    return out + ["parts of the system's history are incomplete"] if other else out


def _items(cfg, namer, projects: dict) -> dict:
    """`{campaign: {name, title, project, color}}` for `{campaign: project}`."""
    from .. import queue as Q
    colors = project_colors.slots(cfg, sorted(set(projects.values())), save=False)
    out = {}
    for cid, project in projects.items():
        try:
            title = Q._spec_title(store.read_state(cfg, cid)) or ""
        except Exception:                                   # noqa: BLE001 - one title
            title = ""
        out[cid] = {"name": _name(namer, cid),
                    "title": title, "project": project, "color": colors[project]}
    return out


def build(cfg, now=None) -> dict:
    now = H._aware(now or dt.datetime.now().astimezone())
    since = now - dt.timedelta(hours=HOURS)
    records, gaps = ST.periods(cfg, now=now)
    rows, wait_gaps = WT.window_segments(cfg, since=since, now=now)
    waits = [(s["start"], min(s["end"], now), s["cause"], s["detail"], row["project"],
              row["campaign"])
             for row in rows for s in row["segments"] if s["kind"] == "wait" and s["start"] < now]
    namer = worknames.Namer(cfg)
    return {"schema": SCHEMA, "since": since.timestamp(), "until": now.timestamp(),
            "waits": [[item, a.timestamp(), b.timestamp(), cause]
                      for a, b, cause, _, _, item in waits],
            "items": _items(cfg, namer, {w[5]: w[4] for w in waits}),
            "periods": _marks(records, waits, since, now),
            "machine": _machine(cfg, since, now),
            "gaps": _gaps(cfg, namer, [*gaps, *wait_gaps])}


def _cached_build(cfg) -> ROAD.Roadmap:
    doc = build(cfg)
    body = json.dumps(doc).encode("utf-8")
    return ROAD.Roadmap(doc, body, hashlib.sha256(body).hexdigest()[:16])


class _SystemCache(ROAD._RoadmapCache):
    def peek(self, wait_s: float | None = None):
        """The first build never runs on the request: `Loading` until it is done, then its error
        once, after which the next request tries again."""
        with self._refresh_lock:
            if self._current() is None:
                job = self._refresh
                if job is not None and not job.thread.is_alive() and job.error is not None:
                    self._refresh = None
                    raise job.error
                if job is None or not job.thread.is_alive():
                    self._refresh = _Refresh(self)
                raise Loading("building the first document")
        return super().peek(wait_s)


def beside(cfg, cache) -> SnapshotCache:
    """The one system cache of a snapshot cache, as `roadmap.beside`; no copy is held on disk."""
    found = getattr(cache, "system", None)
    if found is None:
        found = cache.system = _SystemCache(
            cfg, clock=getattr(cache, "clock", time.monotonic), builder=_cached_build,
            refresh_s=getattr(cache, "_refresh_s", getattr(cache, "refresh_s", None)),
            max_stale_s=getattr(cache, "_max_stale_s", getattr(cache, "max_stale_s", None)))
    return found
