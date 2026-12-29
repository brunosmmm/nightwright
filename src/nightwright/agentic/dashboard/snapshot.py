"""`nw.dashboard.v1` (SPEC-0401): one document with everything the remote dashboard shows,
built only from the existing read-only payload builders, plus the stat-only `watermark` and the
lazy shared `SnapshotCache` the server (a later sibling spec) serves from.

Never calls `events.sync`, `events.follow`, `read_since(cfg, 0)`, `conduct_status`,
`store.write_state`, a mailbox write or any queue mutation (SPEC-0400 invariant 1)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
import time

from ... import worknames
from ...render import warn
from ...rules import develops_nw, project_shown
from ...workflow import first_step
from .. import dry_projects as DRY
from .. import escalations as ESC
from .. import events as E
from .. import gate_slots as GS
from .. import lease as L
from .. import store
from .. import tmp_space as TS
from .. import usage_limits as UL
from . import livecfg
from . import inbox as IB
from . import settings
from . import work_suggestions as WS
from .lastdoc import MAX_AGE_S

SCHEMA = "nw.dashboard.v1"
TOP_KEYS = ("schema", "generated_at", "rev", "health", "totals", "slots", "gate_pools",
            "active", "needs_you", "conductor_handling", "waiting", "backlog", "delivered",
            "recent_events", "inbox", "flow_definition", "gate_slots", "spec_reviews", "main", "project_slots",
            "forecast", "waits_today", "ordering", "first_step", "work", "usage", "dry", "tuning")
RECENT_TYPES = ("merged", "handed_off", "abandoned", "run_failed", "parked", "resumed",
                "escalation", "escalation_answered", "escalation_withdrawn", "runner_dead",
                "lease_stale", "cost_warning", "worker_failed")
RECENT_N = 20
RECENT_WINDOW = 256 * 1024
BACKLOG_TOP = 5
STEWARD_KEEP_S = 24 * 3600      # SPEC-0661: an unheld steward is listed while its cursor is younger
# Keys `dashboard_payload` derives from "now" without the `_age_s` suffix: they move with the
# clock alone, so `rev` ignores them like the `*_age_s` keys (As shipped, SPEC-0401).
NOW_RELATIVE_KEYS = frozenset({"age_s", "elapsed_s", "held_s", "waiting_s", "waited_s"})
# The runner's liveness stamps and loop counters in `health.runner.lease` (lease.lease_status):
# a live runner rewrites them on every heartbeat and tick, so `rev` ignores them too. `held`,
# `pid`, `stale`, `draining`, `busy`, `in_flight` and the rest still count.
LEASE_CLOCK_KEYS = frozenset({"heartbeat_at", "tick_at", "slot_freed_at", "busy_ended_at",
                              "slots_full_at", "progress_at", "last_tick_s", "ticks"})
_CAMPAIGN_FILES = ("state.json", "ledger.jsonl")


# ---- watermark ---------------------------------------------------------------------------

def _stat(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def campaigns_signature(cfg) -> tuple:
    """Sorted (campaign_id, file_name, size, mtime_ns) of each campaign's `state.json` and
    `ledger.jsonl`; `stat()` calls only. A missing file counts as None."""
    d = store.campaigns_dir(cfg)
    out = []
    try:
        dirs = [p for p in d.iterdir() if p.is_dir()] if d.is_dir() else []
    except OSError:
        dirs = []
    for c in dirs:
        for name in _CAMPAIGN_FILES:
            s = _stat(c / name)
            out.append((c.name, name, *(s or (None, None))))
    return tuple(sorted(out, key=lambda r: (r[0], r[1])))


def _tree_signature(d) -> tuple:
    """Sorted (relative name, size, mtime_ns) of the files in `d` and its direct subdirs."""
    out = []
    try:
        entries = list(d.iterdir()) if d.is_dir() else []
    except OSError:
        entries = []
    for p in entries:
        try:
            subs = list(p.iterdir()) if p.is_dir() else [p]
        except OSError:
            subs = []
        for f in subs:
            s = _stat(f)
            if s is not None:
                out.append((str(f.relative_to(d)), *s))
    return tuple(sorted(out))


def _pid_of(path):
    """The pid in a `.pid` file (a bare int) or a JSON record's `pid`; None when unreadable
    (missing, or not UTF-8: a torn write or a stray binary file must not fail the watermark)."""
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if raw.isdigit():
        return int(raw)
    try:
        rec = json.loads(raw)
    except ValueError:
        return None
    return rec.get("pid") if isinstance(rec, dict) else None


def liveness_signature(cfg) -> tuple:
    """Sorted (file name, pid, alive) for every process the snapshot reports as live: the
    lease's runner, each follower's `.pid`, each gate-slot holder and waiter and the herdr
    watcher. A process that dies writes nothing, so its pid's liveness is what moves. Reads
    those small files and calls `kill(pid, 0)`; never takes a lock and never writes."""
    from .. import herdr_autowatch as AW
    paths = [L.lease_path(cfg), AW.state_path(cfg)]
    cur = E.cursors_dir(cfg)
    paths += sorted(cur.glob("*.pid")) if cur.is_dir() else []
    gs = GS.slots_dir(cfg)
    if gs.is_dir():
        paths += sorted(gs.glob("*.lock")) + sorted(gs.glob("waiting-*.json")) \
            + sorted(gs.glob("w-*/*.lock"))
    root = store.agentic_dir(cfg)
    out = []
    for p in paths:
        pid = _pid_of(p) if p.is_file() else None
        if pid is not None:
            name = str(p.relative_to(root)) if p.is_relative_to(root) else str(p)
            out.append((name, str(pid), GS._pid_alive(pid)))
    return tuple(sorted(out))


def watermark(cfg) -> tuple:
    """Cheap change signal (Decision 3): the event projection, the escalation records, the
    lease file and the campaign records. A ledger append moves it before any follower syncs
    `events.jsonl`. It also covers what `health` and `gate_pools` show (As shipped): the
    follower cursors, the gate-slot files, the mailbox inboxes, the herdr watch state and the
    liveness of every process those name, and (SPEC-0846) what `main` reads of each project. A live runner's heartbeat moves the lease mtime, so
    the cache then rebuilds once per `refresh_s`; `rev` ignores the runner's clock stamps
    (`LEASE_CLOCK_KEYS`), so it stays stable when nothing else changed."""
    from .. import forecast_log as FLOG
    from .. import herdr_autowatch as AW
    from .. import mailbox as M
    from .. import main_state as MS
    from .. import order_hand as OH
    from .. import ordering_store as OS
    from .. import redmain as RM
    from .. import spec_review as SR
    from .. import usage_levels as ULV
    lease = _stat(L.lease_path(cfg))
    return (_stat(E.events_path(cfg)), ESC.signature(cfg),
            lease[1] if lease else None, campaigns_signature(cfg),
            (_tree_signature(E.cursors_dir(cfg)), _tree_signature(GS.slots_dir(cfg)),
             _tree_signature(M.mailbox_dir(cfg)), _stat(AW.state_path(cfg)),
             liveness_signature(cfg)),
            tuple((p.parent.name, _stat(p)) for p in
                  sorted((store.agentic_dir(cfg) / "projects").glob(f"*/{RM.FILE}"))),
            _stat(SR.journal_path(cfg)), _stat(FLOG.latest_path(cfg)),
            _stat(OS.record_path(cfg)), _stat(OH.moves_path(cfg)), MS.signature(cfg),
            WS.signature(cfg), ULV.signature(cfg), _stat(DRY.store_path(cfg)), *livecfg.mark(cfg))


# ---- rev ---------------------------------------------------------------------------------

def _strip(obj):
    if isinstance(obj, dict):
        # a gate progress `{percent, estimated: true}` is elapsed time over the previous
        # gate's duration (gate_progress.estimate): clock-derived, so its percent is dropped.
        # A live (`estimated: false`) percent is real progress and counts.
        est = obj.get("estimated") is True and "percent" in obj
        return {k: _strip(v) for k, v in obj.items()
                if not (isinstance(k, str) and (k.endswith("_age_s") or k in NOW_RELATIVE_KEYS
                                                or (est and k == "percent")))}
    if isinstance(obj, (list, tuple)):
        return [_strip(v) for v in obj]
    return obj


def compute_rev(doc: dict) -> str:
    """First 16 hex chars of the sha256 of the canonical JSON of `doc` without `generated_at`,
    `rev`, every age key at any depth and the runner's clock stamps (`LEASE_CLOCK_KEYS` of
    `health.runner.lease`) and `waits_today.until`: an age- or tick-only rebuild keeps the same
    rev. The day's seconds count, so while they grow the clock moves it once a minute."""
    body = _strip({k: v for k, v in doc.items() if k not in ("generated_at", "rev")})
    lease = ((body.get("health") or {}).get("runner") or {}).get("lease") \
        if isinstance((body.get("health") or {}).get("runner"), dict) else None
    if isinstance(lease, dict):
        body["health"]["runner"]["lease"] = {k: v for k, v in lease.items()
                                             if k not in LEASE_CLOCK_KEYS}
    if isinstance(body.get("waits_today"), dict):   # SPEC-0794: moves every minute
        body["waits_today"] = {k: v for k, v in body["waits_today"].items() if k != "until"}
    if isinstance(body.get("forecast"), dict):      # SPEC-0740: moves with each computation
        body["forecast"] = {k: v for k, v in body["forecast"].items() if k != "generated_at"}
    runner = (body.get("health") or {}).get("runner")
    if isinstance(runner, dict):                    # SPEC-0661: moves on every heartbeat
        runner.pop("last_heartbeat_at", None)
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---- recent events -----------------------------------------------------------------------

def _summary(ev: dict) -> str:
    label = ev.get("label") or ev.get("spec_id") or ev.get("campaign") or "-"
    data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
    tail = data.get("reason") or data.get("state")
    return f"{ev.get('type')} {label}" + (f" {tail}" if tail else "")


def _tail_events(cfg) -> list[dict]:
    """The parsed event records in the last 256 KiB of `events.jsonl`, in file order. Never
    reads before `size - 256 KiB`. The line cut by the seek is told apart from a whole line
    that happens to start there by parsing: a cut line is not a whole event record."""
    path = E.events_path(cfg)
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            start = max(0, size - RECENT_WINDOW)
            f.seek(start)
            raw = f.read()
    except OSError:
        return []
    out = []
    for i, line in enumerate(raw.split(b"\n")):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        if i == 0 and start > 0 and not (ev.get("schema") == E.SCHEMA
                                         and isinstance(ev.get("id"), int)):
            continue                                   # a cut first line that still parsed
        out.append(ev)
    return out


def _recent(tail: list[dict], n: int = RECENT_N) -> list[dict]:
    keep = set(RECENT_TYPES)
    out = [{"id": ev.get("id"), "ts": ev.get("ts"), "type": ev.get("type"),
            "campaign": ev.get("campaign"), "spec_id": ev.get("spec_id"),
            "project": ev.get("project"), "by": ev.get("by"), "summary": _summary(ev)}
           for ev in tail if ev.get("type") in keep]
    return out[-n:] if n > 0 else []


def recent_events(cfg, n: int = RECENT_N) -> list[dict]:
    """The last `n` events of `RECENT_TYPES` from the tail (last 256 KiB) of `events.jsonl`,
    in file order. Never reads the whole log."""
    return _recent(_tail_events(cfg), n)


def _last_id(tail: list[dict]):
    ids = [ev["id"] for ev in tail if isinstance(ev.get("id"), int)]
    return max(ids) if ids else None


# ---- build -------------------------------------------------------------------------------

def _error(e: BaseException) -> dict:
    return {"error": f"{type(e).__name__}: {e}"}


def _safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as e:                          # noqa: BLE001 - one section, not the doc
        return _error(e)


def _failed(v) -> bool:
    return isinstance(v, dict) and set(v) == {"error"}


def _conductor(cfg, rows, now=None) -> dict:
    """The conductor follower: its `followers` row (already probed), else one lock probe
    when it has a lock but no cursor yet."""
    row = next((r for r in rows if r.get("reader") == "conductor"), None) \
        if not _failed(rows) else None
    pid = row.get("pid") if row is not None else E.reader_holder(cfg, "conductor")
    return {"pid": pid, "lag": (row or {}).get("lag"),
            "cursor_age_s": (row or {}).get("cursor_age_s"),
            "absence": _safe(E.conductor_absence, cfg, now)}              # SPEC-0874


def _stewards(cfg, rows, now) -> list[dict]:
    if _failed(rows):
        return rows
    out = [{"address": r["reader"][len("mailbox:"):], "pid": r.get("pid"), "lag": r.get("lag")}
           for r in rows if r.get("kind") == "mailbox"
           and (r.get("held") or (r.get("cursor_age_s") is not None
                                  and r["cursor_age_s"] < STEWARD_KEEP_S))]
    for row in out:                          # SPEC-0874: a covered steward with no follower
        if not row["pid"] and row["address"].startswith("steward:"):
            until = UL.covering(cfg, row["address"], "steward", now)
            if until:
                row["until"] = store.now_iso(until)
    return out


def _main_red(cfg) -> dict:
    """SPEC-0661: the open red-main episodes, one per project; SPEC-0846: `projects`, the state
    of every project's main. SPEC-0861: a project listings do not show is left out of both."""
    from .. import main_state as MS
    from .. import redmain as RM
    out = []
    for p in sorted((store.agentic_dir(cfg) / "projects").glob(f"*/{RM.FILE}")):
        rec = RM.read(cfg, p.parent.name)
        if not rec or not rec.get("open"):
            continue
        fixes = [f.get("campaign") for f in rec.get("fixes") or [] if not f.get("outcome")]
        out.append({"project": p.parent.name, "opened_at": rec.get("opened_at"),
                    "fix_campaign": fixes[-1] if fixes else None,
                    "failing": list(rec.get("failing") or []),
                    "recheck": RM.recheck(rec),             # SPEC-0686
                    "nobody": RM.nobody_working(cfg, p.parent.name, rec)})     # SPEC-0856
    return {"red": [r for r in out if project_shown(cfg, r["project"])],
            "projects": [r for r in MS.statuses(cfg) if project_shown(cfg, r["project"])]}


def _dry(cfg) -> list[dict]:
    """SPEC-0901: the idle projects the human was told about, of those listings show."""
    return [r for r in DRY.section(cfg) if project_shown(cfg, r["project"])]


def _runner_ran(cfg) -> bool | None:
    """SPEC-0869: whether a runner ever ran here: a lease file, or a `start` record in the
    journal (a clean stop removes the lease). None when the journal cannot be read, which the
    page takes as before."""
    from .. import queue as Q
    if L.lease_path(cfg).exists():
        return True
    try:
        with Q.runner_journal_path(cfg).open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"start"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("kind") == "start":
                    return True
    except FileNotFoundError:
        pass
    except OSError:
        return None
    return False


def _runner_command(lease) -> str:
    """SPEC-0869: what starts the runner, or restarts a hung one, on this install."""
    from .. import runner_unit as RU
    if not (lease or {}).get("held"):
        return "nw queue run --detach"          # goes through systemd when the unit is installed
    if RU.installed():
        return f"systemctl --user restart {RU.UNIT_NAME}"
    return "nw queue restart --yes"


UPDATE_ROWS_NAMED = 2               # SPEC-0971: then "and N more"


def _update_row(cfg, row) -> str:
    """SPEC-0971: `the <kind words> of <item>` for one row the restart waits for. A sentinel or
    cadence row has no campaign: it is named by the `campaign` value it carries."""
    from .. import queue as Q
    kind, name = row.get("kind"), row.get("campaign")
    if kind not in ("sentinel", "cadence"):
        names = worknames.message_names(cfg, campaign=name)
        name = worknames.work_name(
            names, fallback=str(names.get("label") or names.get("kind") or name))
    return f"the {Q.RESTART_KIND_WORDS.get(kind, kind)} of {name}"


def _update(cfg, draining, runner_code, now) -> dict | None:
    """SPEC-0971: the pending restart onto new code, `{late, line}`, else None."""
    drain = draining if draining and draining.get("reason") == "code_changed" else None
    if drain is None:
        if not (runner_code or {}).get("stale"):
            return None
        return {"late": False,
                "line": "Update pending: the restart has not begun; time unknown."}
    until = drain.get("until")
    end = dt.datetime.fromisoformat(until).astimezone() if until else None
    late = end is not None and end <= now
    rows = drain.get("blockers") or drain.get("waiting_on") or []
    if not rows:
        return {"late": late, "line": "Update pending: waits for nothing in flight; time unknown."}
    named = ", ".join(_update_row(cfg, r) for r in rows[:UPDATE_ROWS_NAMED])
    if len(rows) > UPDATE_ROWS_NAMED:
        named += f" and {len(rows) - UPDATE_ROWS_NAMED} more"
    if late:
        when = f"late, was expected {end:%H:%M}"
    elif end is not None and all(r.get("until") for r in rows):
        when = f"expected {end:%H:%M}"
    else:
        when = "time unknown"
    return {"late": late, "line": f"Update pending: waits for {named}; {when}."}


def _spec_reviews(dp) -> list[dict]:
    """A running row carries no duration, so `rev` does not move with the clock."""
    return [{**r, "duration_s": None} if r.get("status") == "running" else r
            for r in dp.get("spec_reviews") or []]


def _herdr_watch(cfg):
    from ..cli_conduct import _herdr_watch_status
    return _herdr_watch_status(cfg)


def _dp_section(dp, fn):
    """A section derived from `dashboard_payload`: its error when the payload failed."""
    return dp if _failed(dp) else _safe(fn, dp)


def _ordering(cfg) -> dict:
    """SPEC-0799: the open queue order suggestions whose target is queued, and (SPEC-0809) the
    listed changes of the automatic mode, newest first, read from the order record. Computes no
    ordering, takes no lock and writes nothing."""
    from .. import ordering as O
    from .. import ordering_facts as OF
    from .. import ordering_store as OS
    from .. import queue as Q
    rec = OS.load(cfg)
    found = sorted(((rid, e) for rid, e in rec["entries"].items()
                    if e["status"] == "open" and e.get("kind") == "suggestion"),
                   key=lambda x: (str(x[1].get("first_seen") or ""), x[0]))
    listed = OS.listed_changes(cfg, rec)
    if not found and not listed:
        return {"suggestions": [], "changes": []}
    states = OF.ref_states(cfg)
    campaigns = OF.ref_entries(cfg, states)

    def work(ref, cid) -> dict:
        out = {"ref": ref}
        if cid:
            st = states[cid]
            out.update(campaign=cid, title=Q._spec_title(st) or Q.campaign_label(st))
        return out

    def waited(ref, project, target) -> dict:
        return work(ref, O.resolve(campaigns, ref, project, target))

    rows = []
    for rid, entry in found:
        result = entry["result"]
        target = result.get("target")
        if (states.get(target) or {}).get("state") != "QUEUED":
            continue
        ((edit, args),) = result["edit"].items()
        other = None
        if edit in OS.WAIT_EDITS:
            other = waited(args["ref"], result["project"], target)
        estimate = result.get("estimate")
        rows.append({"id": rid, "project": result["project"], "edit": edit,
                     "reason": result["reason"], "priority": args.get("priority"),
                     "keeps": list(args["add"]) if edit == "drop_wait" else [],
                     "saved_s": estimate["before_s"] - estimate["after_s"] if estimate else None,
                     "locked": bool(result.get("locked")),
                     "target": work(target, target), "other": other})
    changes = [{**{k: c.get(k) for k in ("id", "project", "edit", "reason", "at", "from", "to",
                                         "added")},
                "target": work(c["campaign"], c["campaign"]),
                "other": (waited(c["other"], c.get("project"), c["campaign"])
                          if c.get("other") else None)}
               for c in listed]
    return {"suggestions": rows, "changes": changes}


def _require_data_dir(cfg) -> None:
    """The build itself cannot run without a config naming an existing data dir: raise, so
    `nw dashboard snapshot` exits 1 instead of printing a document of error sections."""
    root = cfg.get("data_dir") if isinstance(cfg, dict) else None
    if not root:
        raise ValueError("no data_dir in the config")
    if not store.agentic_dir(cfg).parent.is_dir():
        raise FileNotFoundError(f"data dir {root} does not exist")


def build(cfg, now=None) -> dict:
    """One `nw.dashboard.v1` document. A builder that raises turns its section into
    `{"error": "<Type>: <message>"}`; the rest still builds."""
    from .. import queue as Q
    _require_data_dir(cfg)
    # one org parse (SPEC-0656), one listing of the campaigns and one resolve per profile
    # (SPEC-0705) for the whole document
    with Q.read_once(reuse_parsed=True):
        return _build(cfg, now or dt.datetime.now().astimezone())


def _build(cfg, now) -> dict:
    from .. import flow as FL
    from .. import forecast_log as FLOG
    from .. import order_hand as OH
    from .. import queue as Q
    from .. import usage_levels as ULV
    from . import flowcards as FC
    from . import identity_doc as ID
    from .. import waits as WT
    dp = _safe(Q.dashboard_payload, cfg, now=now, recent=None)
    tail = _safe(_tail_events, cfg)
    # events lag from the tail's last id (ids are contiguous), never a read of the whole log
    last_id = None if _failed(tail) else _last_id(tail)
    rows = _safe(E.followers, cfg, now=now, last_id=last_id, lag_from_last_id=True)

    def runner(dp):
        lease = dp.get("lease")
        return {"lease": lease, "runner_code": dp.get("runner_code"),
                "draining": (lease or {}).get("draining"),
                "update": _update(cfg, (lease or {}).get("draining"), dp.get("runner_code"), now),
                "ran": _runner_ran(cfg), "command": _runner_command(lease),      # SPEC-0869
                "last_heartbeat_at": (L.read_lease(cfg) or {}).get("heartbeat_at")}

    forecast = FLOG.latest(cfg, now)        # SPEC-0740: read only, computes nothing

    def with_forecast(rows_):
        return [{**row, "forecast": forecast["campaigns"].get(row.get("campaign"))}
                for row in rows_]

    def backlog(dp):
        rows_ = with_waits(dp.get("backlog") or [])        # the home page draws every row
        return {"count": len(rows_), "top": rows_[:BACKLOG_TOP], "rows": rows_,
                "moves": OH.listed_moves(cfg)}                      # SPEC-0802

    # SPEC-0610: the card sections' rows with their flow overlay; the inbox keeps `dp`'s rows
    cards = dp if _failed(dp) else _safe(FC.decorate, cfg, dp)
    cards = dp if _failed(cards) else cards

    evidence = _safe(WT.load_evidence, cfg)     # SPEC-0664: once per build

    def with_waits(rows_):
        out = []
        for row in with_forecast(rows_):
            empty = {"wait_now": None, "wait_totals": None, "work_since": None}
            out.append({**row, **(empty if _failed(evidence)
                                  else WT.row_fields(cfg, row.get("campaign"), evidence, now))})
        return out

    doc = {
        "schema": SCHEMA, "generated_at": now.astimezone(dt.timezone.utc).isoformat(
            timespec="seconds"), "rev": None,
        "health": {"develops_nw": develops_nw(cfg),                  # SPEC-0861
                   "config": livecfg.state(cfg),                     # SPEC-0871
                   "runner": _dp_section(dp, runner),
                   "conductor": _safe(_conductor, cfg, rows, now),
                   "stewards": _safe(_stewards, cfg, rows, now),
                   "herdr_watch": _safe(_herdr_watch, cfg),
                   "temp": _safe(_temp, cfg, now)},          # SPEC-0887
        "totals": _dp_section(dp, lambda d: d["totals"]),
        "slots": _dp_section(dp, lambda d: d["slots"]),
        "gate_pools": _dp_section(dp, lambda d: d["gate_pools"]),
        "active": _dp_section(cards, lambda d: with_waits(d["active"])),
        "needs_you": _dp_section(cards, lambda d: with_waits(d["needs_you"])),
        "conductor_handling": _dp_section(cards, lambda d: with_waits(d["conductor_handling"])),
        "waiting": _dp_section(cards, lambda d: with_waits(d["waiting"])),
        "backlog": _dp_section(dp, backlog),
        "delivered": _dp_section(cards, lambda d: with_waits(d["delivered"])),
        "recent_events": tail if _failed(tail) else _safe(_recent, tail),
        # SPEC-0403: the full inbox, from the `needs_you` rows already computed
        "inbox": IB.build_inbox(cfg, _dp_section(dp, lambda d: d["needs_you"])),
        "flow_definition": _safe(FL.compact_definition),
        "gate_slots": _dp_section(dp, lambda d: d.get("gate_slots")),
        "spec_reviews": _dp_section(dp, _spec_reviews),
        "main": _safe(_main_red, cfg),
        "forecast": {k: forecast[k] for k in ("generated_at", "stale", "accuracy")},
        "waits_today": evidence if _failed(evidence) else _safe(WT.today, cfg, evidence, now),
        "ordering": _safe(_ordering, cfg),
        "first_step": _safe(first_step, cfg),       # SPEC-0869
        "work": _safe(WS.section, cfg),                              # SPEC-0870
        "usage": _safe(ULV.view, cfg, now),                          # SPEC-0893
        "dry": _safe(_dry, cfg),                                     # SPEC-0901
        "tuning": _safe(_tuning, cfg, now),                          # SPEC-0974
    }
    doc = ID.annotate(cfg, doc)                     # SPEC-0692
    doc["rev"] = compute_rev(doc)
    return doc


def _tuning(cfg, now=None) -> dict:
    """SPEC-0974: the setting advice as the store has it; computes and writes nothing."""
    from .. import tuning_store as TUS
    return TUS.view(cfg, now)


def _temp(cfg, now=None) -> dict | None:
    """SPEC-0887: None without temp pressure, else the live `temp_pressure` result, `free` in
    words, and `largest` and `removed` from a pause note under 10 minutes old. The folders are
    never measured here."""
    pressure = E.temp_pressure(cfg)
    if not pressure:
        return None
    note = TS.read_note(cfg) or {}
    if TS.note_age_s(note.get("at"), now) >= 600 or note.get("path") != pressure["path"]:
        note = {}
    return {**pressure, "free": E.temp_why(pressure), "largest": note.get("largest") or [],
            "removed": note.get("removed")}


# ---- cache -------------------------------------------------------------------------------

def serving_cache(cfg) -> "SnapshotCache":
    """The server's cache: it keeps its last document on disk (SPEC-0705)."""
    from .lastdoc import LastDoc
    return SnapshotCache(cfg, last=LastDoc(cfg, "snapshot", SCHEMA))


PEEK_WAIT_S = 1.0                           # what a request waits for a refresh (SPEC-0659)
PEEK_SOON_S = 0.1                           # the same with a recent document at hand (SPEC-0755)
HOLD_MIN_S = 60                             # SPEC-0673: the floor of the hold limit
HELD_PREFIX = "held-"                       # SPEC-0716: the `rev` of a marked document


class Loading(Exception):
    """There is no document yet and `warm()` is building it (SPEC-0663), or the one there is is
    over `MAX_AGE_S` old, too old to serve even marked (SPEC-0673, SPEC-0716)."""


class SnapshotCache:
    """Lazy and shared (Decision 4): no thread, no work without `get()` or `warm()`. A `get()` checks the
    watermark at most once per `refresh_s` and rebuilds only when it moved or the snapshot is
    older than `max_stale_s`. One lock, one builder: until a first snapshot exists, concurrent
    callers wait for that single build; later, callers that find a build running get the
    previous snapshot at once (SPEC-0656). Callers share the returned dict and must not mutate
    it. One over the hold limit is only handed out as a copy marked `held`, and one over
    `MAX_AGE_S` not at all (SPEC-0716). One built under other settings than `cfg` now holds is
    never handed out (SPEC-0871)."""

    def __init__(self, cfg, clock=time.monotonic, builder=build, *, refresh_s=None,
                 max_stale_s=None, watermark_fn=watermark, wall=time.time, last=None):
        self.cfg = cfg
        self.clock = clock
        self.wall = wall
        self.builder = builder
        self.watermark_fn = watermark_fn
        self._refresh_s = refresh_s         # None: read from `cfg` each time (SPEC-0871)
        self._max_stale_s = max_stale_s
        self.live = None                    # SPEC-0871: the server's `livecfg.LiveConfig`
        self._restored_stamp = None
        self.builds = 0
        self.watermark_checks = 0
        self._lock = threading.Lock()
        # `(document, clock(), wall(), settings stamp)` at the end of its build: one value, so a
        # reader never judges one build's document by another's time (SPEC-0716)
        self._built = None
        self._marked = None                 # `(a _built, its marked copy)`
        self._wm = None
        self._last_check = None
        self._expired = False
        self._wrote = False                 # a dashboard write expired it, and no `get()` ran since
        self._refresh_lock = threading.Lock()
        self._refresh = None                # the running `peek()` refresh, if any
        self.roadmap = None                 # SPEC-0635: expired with this cache
        self.ideas = None                   # SPEC-0715: likewise
        self.system = None                  # SPEC-0903: likewise
        self._warming = False               # SPEC-0663: `warm()` still owes this cache a build
        self.last = last                    # SPEC-0705: a `lastdoc.LastDoc`, only in the server
        self._restored = None               # its document, served until the first build ends

    @property
    def refresh_s(self):
        return settings(self.cfg)["refresh_s"] if self._refresh_s is None else self._refresh_s

    @refresh_s.setter
    def refresh_s(self, value):
        self._refresh_s = value

    @property
    def max_stale_s(self):
        if self._max_stale_s is None:
            return settings(self.cfg)["max_stale_s"]
        return self._max_stale_s

    @max_stale_s.setter
    def max_stale_s(self, value):
        self._max_stale_s = value

    def _stamp(self):
        return self.cfg.get(livecfg.STAMP)

    def _current(self):
        """`_built`; None without one, or when other settings built it."""
        built = self._built
        return None if built is None or built[3] != self._stamp() else built

    @property
    def _cached(self):
        """The document of the last build under these settings, unmarked, or None."""
        built = self._current()
        return None if built is None else built[0]

    def _watermark(self, view=None):
        """The watermark, or a fresh sentinel when it raises: an unreadable state counts as a
        move (rebuild at most once per `refresh_s`) and never fails `get()`."""
        try:
            return self.watermark_fn(self.cfg if view is None else view)
        except Exception:                           # noqa: BLE001 - keep serving the cache
            return object()

    def _build(self, t, wm=None, view=None) -> None:
        # the watermark is taken before the build: a change during it is seen at the next
        # check. It is stored only with the snapshot it describes, so a builder that raises
        # leaves the old pair and the next check still sees the move.
        # one view for the watermark, the build and the stamp (SPEC-0871)
        view = livecfg.view(self.cfg) if view is None else view
        wm = self._watermark(view) if wm is None else wm
        stamp = view.get(livecfg.STAMP)
        doc = livecfg.stamped(self.builder(view), stamp)
        # age counts from the end of the build: a build slower than `max_stale_s` must not be
        # expired on arrival, or every waiting request rebuilds in turn and none is served
        end = self.clock()
        self._wm, self._built = wm, (doc, end, self.wall(), stamp)
        self.builds += 1
        self._last_check = end
        self._restored = None
        self.save_last(force=False)

    def save_last(self, *, force: bool = True) -> None:
        """Keep the current document for the next server process (SPEC-0705)."""
        built = self._built
        if self.last is not None and built is not None:
            value, stamp = built[0], built[3]       # its own stamp, whatever `cfg` holds now
            doc = value if isinstance(value, dict) else value.doc
            self.last.save(doc, doc["rev"] if isinstance(value, dict) else value.rev, force=force,
                           stamp=stamp)

    def _restore(self, doc: dict):
        """What `peek()` returns for the saved document."""
        return doc

    def _age(self, at: float, wall_at: float) -> float:
        """Seconds since `(clock(), wall())`. The wall clock counts a suspend, which the
        monotonic one does not."""
        return max(self.clock() - at, self.wall() - wall_at)

    def _hold_limit(self) -> float:
        return max(HOLD_MIN_S, 2 * self.max_stale_s)

    def _over_limit(self, built) -> bool:
        return self._age(built[1], built[2]) > self._hold_limit()

    def _mark(self, doc: dict, saved_at: float) -> dict:
        """The copy of a document that is served as old (SPEC-0716): no build produces its
        `rev`, so nothing takes it for the current one."""
        return {**doc, "held": True, "saved_at": saved_at,
                "rev": f"{HELD_PREFIX}{int(saved_at)}-{doc['rev']}"}

    def _servable(self, built):
        """What may be handed out of one build: the document up to the hold limit, its marked
        copy up to `MAX_AGE_S`, and then nothing (None)."""
        if not self._over_limit(built):
            return built[0]
        if self._age(built[1], built[2]) > MAX_AGE_S:
            return None
        memo = self._marked
        if memo is None or memo[0] is not built:
            memo = self._marked = (built, livecfg.stamped(self._mark(built[0], built[2]),
                                                          built[3]))
        return memo[1]

    def held(self):
        """What an open stream is told before `get()` (SPEC-0716); never builds or waits. The
        marked copy of a document over the hold limit, None without one or within the limit;
        `Loading` when it is over `MAX_AGE_S` old."""
        built = self._current()
        if built is None:
            return None
        doc = self._servable(built)
        if doc is None:
            raise Loading("the document is over a day old")
        return None if doc is built[0] else doc

    def expire(self, wrote: bool = False) -> None:
        """SPEC-0434: the next `get()` checks the watermark now (after a dashboard write).
        Never waits for a running build; the first `get()` after that build checks.
        `wrote`: a person changed something and the page asks for the result, so `peek()` waits
        for it; the stream's own expiry on every tick is not that (SPEC-0755)."""
        self._wrote = self._wrote or wrote
        self._expired = True
        if self.roadmap is not None:
            self.roadmap.expire(wrote)
        if self.ideas is not None:
            self.ideas.expire()
        if self.system is not None:
            self.system.expire(wrote)

    def get(self) -> dict:
        built = self._current()
        if built is None:
            self._lock.acquire()
        elif not self._lock.acquire(blocking=False):
            doc = self._servable(built)                 # someone else is rebuilding
            if doc is not None:
                return doc
            self._lock.acquire()                        # over a day old: wait for that build
        try:
            t = self.clock()
            built = self._current()
            if built is None:
                self._expired = False
                self.watermark_checks += 1
                self._build(t)
            elif t - built[1] >= self.max_stale_s or self._over_limit(built):
                self._expired = False
                self._build(t)
            elif self._expired or t - self._last_check >= self.refresh_s:
                self._expired = False
                self._last_check = t
                self.watermark_checks += 1
                view = livecfg.view(self.cfg)
                wm = self._watermark(view)
                if wm != self._wm:
                    self._build(t, wm, view)
            built = self._current()
            if built is None:
                raise Loading("the settings changed during the build")
            return built[0]
        finally:
            self._lock.release()

    def warm(self, after=None) -> None:
        """Build this cache, then its `roadmap` cache, on one thread (SPEC-0663). Both are marked
        warming before it returns; each stops when its own attempt ends. The thread then calls
        `after`, when given (SPEC-0797)."""
        caches = [c for c in (self, self.roadmap) if c is not None]
        for cache in caches:
            if cache.last is not None and cache._cached is None:
                stamp = cache._stamp()
                doc = cache.last.load(stamp)
                cache._restored = None if doc is None \
                    else livecfg.stamped(cache._restore(doc), stamp)
                cache._restored_stamp = stamp
            cache._warming = True

        def report(e):
            try:
                warn(f"nw serve: dashboard warm-up failed: {type(e).__name__}: {e}")
            except (Exception, SystemExit):             # noqa: BLE001 - a dead stderr (Rich
                pass                                    # exits on it) must not end the warm-up

        def run():
            for cache in caches:
                try:
                    cache.get()
                except (Exception, SystemExit) as e:    # noqa: BLE001 - the next still builds
                    report(e)
                finally:
                    cache._warming = False
            if after is not None:
                try:
                    after()
                except (Exception, SystemExit) as e:    # noqa: BLE001 - reported, nothing more
                    report(e)

        threading.Thread(target=run, daemon=True, name="nw-dashboard-warm").start()

    def _due(self) -> bool:
        t = self.clock()
        return (self._expired or t - self._built[1] >= self.max_stale_s
                or t - self._last_check >= self.refresh_s)

    def peek(self, wait_s: float | None = None):
        """`get()` for a request (SPEC-0659): a refresh that is due runs on its own thread, and
        the caller waits at most `wait_s` for it before taking the previous snapshot: by default
        `PEEK_WAIT_S` after a dashboard write, whose result the page asks for, and else only
        `PEEK_SOON_S`, since the document at hand is seconds old (SPEC-0755). A quick
        refresh is therefore as fresh as `get()`, and one that fails within the wait raises.
        Only the first snapshot is waited for in full, and not while `warm()` is building it:
        that returns the last server's document, marked `restored` (SPEC-0705), or without one
        raises `Loading` at once (SPEC-0663). A snapshot over the hold limit is returned only
        marked `held`, and over `MAX_AGE_S` not at all (SPEC-0716): then `Loading` while it is
        being refreshed. A refresh that keeps failing raises its error (SPEC-0673). After a
        settings change it waits `PEEK_WAIT_S` for the new build, then raises `Loading`
        (SPEC-0871)."""
        if self._current() is None:
            if self._warming:
                restored = self._restored
                if restored is not None and self._restored_stamp == self._stamp():
                    return restored
                raise Loading("building the first document")
            if self._built is None:
                return self.get()
        with self._refresh_lock:
            job = self._refresh
            if job is None or not job.thread.is_alive():
                built = self._current()
                if built is not None and not (self._over_limit(built) or self._due()):
                    return built[0]
                # an error older than the last successful build, or than the hold limit, says
                # nothing about now
                prior = None
                if job and job.error is not None and job.builds == self.builds \
                        and self._age(*job.ended) <= self._hold_limit():
                    prior = job.error
                wrote, self._wrote = self._wrote, False
                job = self._refresh = _Refresh(self, prior)
                job.wrote = wrote
            if wait_s is None:
                built = self._current()
                wait_s = PEEK_WAIT_S if job.wrote or self._wrote or built is None \
                    or self._over_limit(built) else PEEK_SOON_S
        job.thread.join(wait_s)
        if job.error is not None and not job.thread.is_alive():
            raise job.error
        built = self._current()
        if built is None:
            raise Loading("the settings changed")
        if not self._over_limit(built):
            return built[0]
        if job.prior is not None:   # a builder that keeps failing must not pass as updating
            raise job.prior
        doc = self._servable(built)
        if doc is None:
            raise Loading("refreshing an old document")
        return doc


class _Refresh:
    """One `get()` on a daemon thread; `error` is what it raised and `ended` the cache's
    `(clock(), wall())` then, `prior` what the refresh before it raised, `builds` the cache's
    build count when it started."""

    def __init__(self, cache, prior=None):
        self.error, self.prior, self.builds = None, prior, cache.builds
        self.ended = None
        self.wrote = False                  # it was started by a dashboard write
        self.thread = threading.Thread(target=self._run, args=(cache,), daemon=True,
                                       name="nw-dashboard-refresh")
        self.thread.start()

    def _run(self, cache):
        try:
            cache.get()
        except (Exception, SystemExit) as e:        # noqa: BLE001 - the waiting request raises it
            # a SystemExit (as `warm()` expects) is raised as an error the request handles
            self.ended = (cache.clock(), cache.wall())      # before `error`: read together
            self.error = e if isinstance(e, Exception) else RuntimeError(f"the build exited: {e}")
