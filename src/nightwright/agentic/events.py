"""Queue event stream (SPEC-0181): `<data_dir>/agentic/events.jsonl`, one `nw.event.v1` record
per attention-worthy event, read by followers with per-reader cursors.

Events are **projected from the campaign ledgers** rather than fired from inside the queue: a
follower calls `sync()` which, under `events.lock`, turns ledger entries the stream has not
seen yet into events (exactly once, whoever syncs) and runs the watchdog checks. So the stream
works with any loop version, and the watchdog runs outside the loop's process — a hung loop
cannot report its own hang. Other producers (the mailbox) call `append()` directly.

Watchdog conditions fire once when they appear and again only after they cleared."""
from __future__ import annotations

import copy
import datetime as dt
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .. import jsonl_tail as JT
from .. import paths
from .. import worknames as WN
from ..export import _atomic_write
from . import codewatch as CW
from . import gate_slots
from . import history as H
from . import lease as L
from . import private_tmp as PT
from . import schemas as SC
from . import store
from . import tmp_space as TS

SCHEMA = "nw.event.v1"

# type -> required data keys
EVENT_TYPES = {
    "admitted": (),
    "waiting": ("from",),
    "gate_waiting": ("slots", "held", "waited_s"),                # SPEC-0309
    "worker_failed": ("worker", "stage", "error", "job_id"),      # SPEC-0338
    "worker_job_lost": ("worker", "job_id", "attempt", "reason"),  # SPEC-0341
    "worker_job_retried": ("job_id", "from_worker", "to_worker", "attempt"),  # SPEC-0342
    # SPEC-0342: a queue-wide note (an escalation answer the queue could not carry out)
    "note": ("text",),
    "worker_drained": ("worker",),                                 # SPEC-0343
    "worker_updated": ("worker", "state", "build_id"),             # SPEC-0386
    "worker_update_failed": ("worker", "reason", "error"),         # SPEC-0386
    "rate_limited": ("until", "backoff_s"),                        # SPEC-0345
    "usage_limit_started": ("backend", "kind", "model", "reset_at", "until"),   # SPEC-0867
    "usage_limit_ended": ("backend", "kind", "model", "reset_at", "until", "start", "end",
                          "resumed_at", "runs_cut", "recovery"),
    "parked": ("reason", "detail", "resume_to"),
    "resumed": ("to",),
    "merged": ("merged_sha",),
    "handed_off": ("pr_url",),
    "abandoned": (),
    "run_failed": ("persona", "run_id", "transient", "error"),
    "cost_warning": ("total_usd", "cap_usd"),
    "backlog": ("ready", "blocked_by"),
    "rebase_resolved": ("conflicts",),
    "park_judged": ("cause", "run_id", "choice", "status", "reason", "problems", "topic",
                    "escalation_id"),                              # SPEC-0710
    "judgement_applied": ("choice", "cause", "run_id", "by", "to", "undo"),   # SPEC-0719
    "judgement_undone": ("choice", "cause", "run_id", "by", "manual_step"),
    "runner_dead": ("active", "queued"),
    "lease_stale": ("pid", "heartbeat_age_s"),
    "run_overdue": ("persona", "run_id", "age_s", "timeout_s"),
    "campaign_silent": ("state", "silent_s"),
    "message": ("msg_id", "from", "kind", "text"),
    # SPEC-0888
    "conductor_role_taken": ("term", "session_id", "runner", "host", "previous", "reason"),
    # SPEC-0212
    "conductor_ping": ("blocked", "parked", "stuck", "waiting", "ready_not_admitted", "counts"),
    # SPEC-0485: the conductor cursor left an unacked wake past conductor_unacked_after_s
    "conductor_unresponsive": ("ping_id", "cursor_after", "unacked_s", "follower_pid", "relaunch"),
    "backlog_blocked_long": ("blocked_for_s", "blocked_by"),
    "state_stuck": ("state", "stuck_s"),
    "ready_not_admitted": ("ready_for_s", "active", "slots"),
    # SPEC-0224
    "runner_draining": ("reason", "draining_s", "waiting_on", "ready", "restart_wait",
                        "deferred"),
    # SPEC-0226
    "runner_config_invalid": ("scope", "path", "error"),
    "runner_behind": ("running_sha", "head_sha", "behind_s"),        # SPEC-0902
    # SPEC-0231: synthetic follower line (never appended to events.jsonl)
    "code_changed": ("from_sha", "to_sha", "paths", "skills_changed"),   # + EVENT_OPTIONAL
    # SPEC-0792: synthetic mailbox follower line: it restarted itself on the new code
    "code_reloaded": ("from_sha", "to_sha", "paths", "skills_changed"),  # + EVENT_OPTIONAL
    # SPEC-0222
    "park_undecided": ("reason", "parked_for_s", "owner"),
    "auto_resume_failed": ("rule", "error"),         # SPEC-0302
    "cap_raised": ("from", "to", "ceiling"),          # SPEC-0422
    # SPEC-0228
    "waiting_not_admitted": ("waiting_for_s", "active", "slots"),
    "runner_journal_silent": ("last_journal_ts", "silent_s", "heartbeat_age_s",
                              "last_progress_at", "last_tick_s"),
    # SPEC-0232
    "escalation": ("escalation_id", "question", "options"),
    "escalation_withdrawn": ("escalation_id", "reason"),
    # SPEC-0235
    "escalation_answered": ("escalation_id", "kind", "summary"),   # + EVENT_OPTIONAL
    # SPEC-0425: an eligible escalation went unanswered past its due time
    "escalation_timeout": ("escalation_id", "recommendation", "topic"),
    # SPEC-0253
    "temp_pressure": ("path", "free_mb", "free_inodes", "free_inodes_pct", "thresholds"),
    # SPEC-0887: nw removed folders that its killed processes left
    "temp_removed": ("reason", "count", "mb", "folders"),
    # SPEC-0713: persona runs cannot get a private /tmp on this host
    "private_tmp_off": ("why", "run"),
    # SPEC-0217: the spec phase of an idea campaign
    "spec_written": ("spec_id",),
    "spec_reviewed": ("spec_id", "verdict", "round"),
    "spec_accepted": ("spec_id",),
    # SPEC-0359: a full-suite sentinel run on a project's base (keys: `schemas.EVENT_KEYS`)
    "sentinel": SC.EVENT_KEYS["sentinel"],
    # SPEC-0493: a finished cadence job run on a project's base (keys: `schemas.EVENT_KEYS`)
    "cadence": SC.EVENT_KEYS["cadence"],
    # SPEC-0381: a standalone `nw gate run` job was dispatched or finished
    "gate_job": ("job_id", "status"),
    # SPEC-0512: `nw queue jobs` held / released / topped / bumped / re-classed / requeued /
    # cancelled one of nw's Slurm jobs (held for the conductor's digest, `quiet.RULES`)
    "queue_job_governed": ("job", "verb", "by", "slurm_id"),
    "order_suggested": ("result_id", "rule", "kind", "other", "reason"),   # SPEC-0751
    # SPEC-0420: red-base episodes (queue-owned fix-forward / revert) and held closes
    "red_main": ("episode", "sha", "failing"),
    "red_main_fix_opened": ("campaign", "kind", "attempt"),
    "red_main_cleared": ("episode",),
    "close_held": ("episode", "reason"),
    # SPEC-0424: a conductor or steward session runs a launch that differs from `build_plan`
    "launch_stale": ("reader", "session_id", "recorded_hash", "current_hash", "fix"),
    # SPEC-0300: synthetic follower line (never appended to events.jsonl)
    "conductor_digest": ("first_id", "last_id", "held", "merged"),
    # SPEC-0530: the hub's copy of a host's queue events and the relay's own health events
    "host_event": ("type",),
    "host_unreachable": ("host", "since"),
    "host_reachable": ("host",),
    "host_cursor_reset": ("host",),
    "host_mail_rejected": ("host", "msg_uid", "to", "reason"),    # emitted by the mail spec
    # SPEC-0739: a part of a person's order stopped moving, an order became live, and the epic
    # orders that predate the lateness check
    "order_late": ("order", "part", "reason", "subject", "cause", "idle_s"),
    "order_live": ("order",),
    "orders_unconfirmed": ("orders",),
    # SPEC-0760: what was done about an `order_late`
    "order_action": ("order", "part", "reason", "subject", "late_event", "by", "action",
                     "queue_owns", "ended"),
}

# type -> {optional data key: accepted type(s)}
EVENT_OPTIONAL = {
    "code_changed": {"diff_failed": bool},       # SPEC-0262: HEAD moved, `git diff` failed
    "code_reloaded": {"diff_failed": bool},      # SPEC-0792: the keys of `code_changed`
    # SPEC-0704: who asked, so who may act on it; SPEC-0766: who carries it out
    "escalation_answered": {"askers": list, "carrier": str},
    # SPEC-0713: the user's quota, and the largest entries of a temp folder (a hint only)
    "temp_pressure": {"quota_free_mb": int, "quota_limit_mb": int, "largest": list,
                      "largest_partial": bool},
}

# transient run failures: account limits, overload, network-ish API errors.
# SPEC-0468: Cursor says "out of usage" / "usage limit", not the claude "usage_limit" token.
_TRANSIENT_MARKERS = ("usage_limit", "out of usage", "usage limit", "hit your usage limit",
                      "feature_unavailable", "session limit", "-hour limit", "weekly limit", "rate limit", "429",
                      "overloaded", "529", "api_error", "timed out connecting",
                      "write-back:")        # SPEC-0344: a remote run's failed write-back
# SPEC-0345: the subset that is an account rate limit (`persona_gate.is_rate_limit` matches them
# as whole tokens, in the API error message only)
RATE_LIMIT_MARKERS = ("rate limit", "429", "overloaded", "529")

DEFAULTS = {"poll_s": 2.0, "silent_after_s": 900, "overdue_grace_s": 60,
            "cost_warning_ratio": 0.8,
            # a GATING / CLOSING item runs project gates (and a rebase) in-process; the loop
            # cannot heartbeat meanwhile, so its lease is not stale within this budget; SPEC-0289:
            # a gate's retry ladder runs inside it (a full rerun that would end past it is skipped)
            "gate_budget_s": 3600,
            # SPEC-0212: conductor ping interval and the "too long" thresholds
            "ping_interval_s": 600, "blocked_after_s": 1200, "stuck_after_s": 900,
            "ready_grace_s": 60,
            # SPEC-0224: a drain (the runner waits for in-flight steps before a stop or exec)
            # older than this is reported as `runner_draining`
            "drain_grace_s": 60,
            # SPEC-0231: followers exit with `code_changed` when nightwright's code changes; 0 = off
            "code_check_s": 10,
            # SPEC-0222: a conductor-owned park without a decision note after this is overdue
            "park_decide_s": 300,
            # SPEC-0718: a park question a steward has not answered goes to the human after
            # this (0 = never); the shorter value when queued work waits behind the park
            "steward_answer_s": 600, "steward_answer_waiting_s": 300,
            # SPEC-0792: a live steward whose mailbox nobody follows while its project has
            # campaigns is woken after this (0 = the watch is off) and becomes a dashboard item
            # after the second (0 = no item; a value below the first acts as the first)
            "steward_unfollowed_s": 300, "steward_unfollowed_item_s": 900,
            # SPEC-0228: a WAITING item not resumed although a slot has been free this long;
            # the loop is "silent" after this many poll intervals without a tick or a journal
            # record; an `open` (worktree setup) is a declared long step of this budget
            "waiting_grace_s": 60, "journal_silent_factor": 3, "open_budget_s": 600,
            # SPEC-0485: unacked conductor wake before conductor_unresponsive (0 = off)
            "conductor_unacked_after_s": 1800,
            # SPEC-0253: admission pauses (and `temp_pressure` fires) when the temp or agentic
            # filesystem has less free space / a smaller share of free inodes than this
            "tmp_min_free_mb": 512, "tmp_min_free_inodes_pct": 10}


def settings(cfg) -> dict:
    """`DEFAULTS` overlaid with `agentic.events`. A numeric key whose value is a bool, not a
    number (or numeric string), negative or not finite falls back to its default (SPEC-0248):
    the listing and the dashboard read these too, and must not crash on a bad threshold."""
    out = {**DEFAULTS, **(((cfg.get("agentic") or {}).get("events")) or {})}
    for k, default in DEFAULTS.items():
        if isinstance(default, bool) or not isinstance(default, (int, float)):
            continue
        v = out[k]
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError):
            f = None
        if isinstance(v, bool) or f is None or not math.isfinite(f) or f < 0:
            out[k] = default
        elif isinstance(default, int) and f.is_integer():
            out[k] = int(f)
        else:
            out[k] = f
    if out["tmp_min_free_inodes_pct"] > 100:      # clamping would pause admission forever
        out["tmp_min_free_inodes_pct"] = DEFAULTS["tmp_min_free_inodes_pct"]
    return out


def temp_pressure(cfg) -> dict | None:
    """SPEC-0253: the first checked directory (`$TMPDIR` or `/tmp`, then the agentic dir)
    whose filesystem is short of free space or free inodes, else None. Filesystems are
    de-duplicated by `st_dev`; `path` is the checked directory (`statvfs` gives no mount
    point). A directory that cannot be stat'ed counts as no pressure; so does a filesystem
    without a fixed inode count (`f_files == 0`). SPEC-0713: the user's quota on that
    filesystem counts too, and the smaller figure is reported."""
    sett = settings(cfg)
    seen = set()
    # Not `tempfile.gettempdir()`: it writes a probe file and, when /tmp is out of inodes or
    # space (the very condition checked here), silently falls back to /var/tmp or raises.
    for path in (os.environ.get("TMPDIR") or "/tmp", str(store.agentic_dir(cfg))):
        try:
            probe = Path(path)
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            dev = os.stat(probe).st_dev
            if dev in seen:
                continue
            seen.add(dev)
            vfs = os.statvfs(probe)
        except OSError:
            continue
        free_mb = vfs.f_bavail * vfs.f_frsize / (1024 * 1024)
        free_inodes = vfs.f_ffree
        pct = round(100.0 * free_inodes / vfs.f_files, 2) if vfs.f_files else None
        quota, extra = TS.user_quota(probe), {}
        if quota.get("limit_mb") is not None:
            free_mb = min(free_mb, quota["free_mb"])
            extra = {"quota_free_mb": round(quota["free_mb"]),
                     "quota_limit_mb": round(quota["limit_mb"])}
        if quota.get("limit_inodes"):
            free_inodes = min(free_inodes, quota["free_inodes"]) if vfs.f_files \
                else quota["free_inodes"]
            left = round(100.0 * quota["free_inodes"] / quota["limit_inodes"], 2)
            pct = left if pct is None else min(pct, left)
        if free_mb < sett["tmp_min_free_mb"] or (
                pct is not None and pct < sett["tmp_min_free_inodes_pct"]):
            return {"path": path, "free_mb": round(free_mb), "free_inodes": free_inodes,
                    "free_inodes_pct": pct, **extra,
                    "thresholds": {"tmp_min_free_mb": sett["tmp_min_free_mb"],
                                   "tmp_min_free_inodes_pct": sett["tmp_min_free_inodes_pct"]}}
    return None


def temp_why(pressure: dict) -> str:
    """SPEC-0887: how much is free in a `temp_pressure` result, in words: the space, or the
    inodes when only they are short."""
    limits, pct = pressure.get("thresholds") or {}, pressure.get("free_inodes_pct")
    if pct is not None and pct < limits.get("tmp_min_free_inodes_pct", 0) \
            and pressure["free_mb"] >= limits.get("tmp_min_free_mb", 0):
        return f"{int(pct)}% of inodes free"
    return f"{pressure['free_mb']} MB free"


# ---- paths ------------------------------------------------------------------------------

def events_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "events.jsonl"


def _lock_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "events.lock"


def _projector_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "events.projector.json"


def cursors_dir(cfg) -> Path:
    return store.agentic_dir(cfg) / "cursors"


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)


LOCK_DEADLINE_S = 120.0      # SPEC-0695: how long to wait for `events.lock`; holds are short


class EventsLocked(TimeoutError):
    """`events.lock` stayed held past the deadline (SPEC-0695). An `OSError`, so the producers
    whose events are informational go on without one."""


def _lock_note(fd) -> str:
    """`pid N (command)` as the live holder wrote it into the lock file, else "an unknown
    process" (a holder running older code writes nothing)."""
    try:
        pid, _, command = os.pread(fd, 400, 0).decode("utf-8", "replace").strip().partition(" ")
        if gate_slots._pid_alive(int(pid)):
            return f"pid {pid} ({command})" if command else f"pid {pid}"
    except (OSError, ValueError):
        pass
    return "an unknown process"


def _flock_deadline(fd, path: Path, limit: float, give_up: bool) -> None:
    """Take the flock. Past `limit` seconds raise `EventsLocked`, or without `give_up` name the
    holder on stderr once and go on waiting."""
    end, pause = time.monotonic() + limit, 0.005
    warned = False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= end and not warned:
                held = f"{path} is still held by {_lock_note(fd)} after {limit:g}s"
                if give_up:
                    raise EventsLocked(held) from None
                from ..render import warn
                warn(f"nw: {held}; waiting")
                warned = True
        time.sleep(pause)
        pause = min(pause * 1.5, 0.1)


@contextmanager
def _locked(path: Path, give_up: bool = True):
    """Hold the flock on `path`. The wait for `events.lock` is bounded (SPEC-0695) unless
    `give_up` is false, and its holder is recorded in the file; other lock files are waited for
    as before."""
    path.parent.mkdir(parents=True, exist_ok=True)
    events = path.name == "events.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    held = False
    try:
        if events:
            _flock_deadline(fd, path, LOCK_DEADLINE_S, give_up)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        held = True
        if events:
            _note_holder(fd, f"{os.getpid()} {' '.join(sys.argv[:3])[:200]}\n")
        yield
    finally:
        if held:
            if events:
                _note_holder(fd, "")
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _note_holder(fd, text: str) -> None:
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, text.encode("utf-8", "replace"), 0)
    except OSError:                                 # a full disk: the lock itself still holds
        pass


# ---- append / read ------------------------------------------------------------------------

# Line index of the END of an events log, per process (SPEC-0687, SPEC-0695): the log only grows
# and reaches tens of MB, and ids only rise, so a reader needs the lines after its cursor and no
# more. path -> {sig, begin, end, last, rows, partial}: `rows` holds (start, stop, id, type) for
# the event lines in the bytes [begin, end); `begin` moves toward 0 when a reader asks for older
# ids. `last` is (start, bytes) of the newest complete line, checked before new lines are added.
_INDEX: dict = {}
_INDEX_LOCK = threading.Lock()
# The start of a line as `_append_locked` writes it: enough to index the line without parsing it.
_HEAD = re.compile(rb'\{"schema": "nw\.event\.v1", "id": (\d{1,18}), "ts": "[^"\\]*", '
                   rb'"type": "([A-Za-z0-9_.-]+)", ')


def _event_line(raw: bytes) -> dict | None:
    """The event on one log line, or None when the line is not an event with an integer id."""
    try:
        rec = json.loads(raw.decode("utf-8").strip() or "null")
    except (ValueError, RecursionError):        # includes a line that is not UTF-8
        return None
    return rec if isinstance(rec, dict) and type(rec.get("id")) is int else None


def _lines_before(f, stop: int):
    """`(start, line)` of the complete lines in the bytes before `stop` (a line start), newest
    first, read in growing chunks."""
    pos, line_end, held, step = stop, stop, [], 65536
    while pos > 0:
        size = min(step, pos)
        step = min(step * 2, 1 << 22)
        pos -= size
        f.seek(pos)
        data = f.read(size)
        hi = search = len(data)
        while (i := data.rfind(b"\n", 0, search)) >= 0:
            start = pos + i + 1
            if start < line_end:
                yield start, data[i + 1:hi] + b"".join(reversed(held))
                held = []
                line_end = start
            hi, search = i + 1, i
        held.append(data[:hi])
    if line_end > 0:
        yield 0, b"".join(reversed(held))


def _after_last_newline(f, size: int) -> int:
    pos = size
    while pos > 0:
        step = min(65536, pos)
        pos -= step
        f.seek(pos)
        i = f.read(step).rfind(b"\n")
        if i >= 0:
            return pos + i + 1
    return 0


def _index_forward(hit: dict | None, f, st, sig) -> dict:
    """The index entry brought up to the file's end: new lines are added to a still valid entry;
    a file that shrank, was replaced, or no longer holds the last indexed line at its offset
    starts an empty entry at the end."""
    if hit is not None and hit["sig"][:2] == sig[:2] and st.st_size >= hit["end"]:
        f.seek(hit["last"][0])
        if f.read(len(hit["last"][1])) == hit["last"][1]:
            pos, last, added, partial = hit["end"], hit["last"], [], None
            f.seek(pos)
            for raw in f:
                if not raw.endswith(b"\n"):
                    partial = (pos, raw)            # a line still being written: not kept
                    break
                rec = _event_line(raw)
                if rec is not None:
                    added.append((pos, pos + len(raw), rec["id"], rec.get("type")))
                last = (pos, raw)
                pos += len(raw)
            return {"sig": sig, "begin": hit["begin"], "end": pos, "last": last,
                    "rows": hit["rows"] + added if added else hit["rows"], "partial": partial}
    end = _after_last_newline(f, st.st_size)
    f.seek(end)
    tail = f.read()
    return {"sig": sig, "begin": end, "end": end, "last": (0, b""), "rows": [],
            "partial": (end, tail) if tail else None}


def _index_back(hit: dict, f, after_id: int | None, count: int) -> dict:
    """The entry extended toward the start of the file until it holds every id after `after_id`
    (ids rise by one, so `after_id + 1` is the oldest wanted), or (None) `count` events."""
    def enough(oldest, n) -> bool:
        return bool(n) and (n >= count if after_id is None else oldest[2] <= after_id + 1)
    rows, begin, last = hit["rows"], hit["begin"], hit["last"]
    if begin == 0 or enough(rows[0] if rows else None, len(rows)):
        return hit
    older = []
    for start, raw in _lines_before(f, begin):
        begin = start
        if not last[1]:
            last = (start, raw)
        # the newest event is parsed in full, so a damaged line never gives the last id
        head = _HEAD.match(raw) if (rows or older) and raw.endswith(b"}\n") else None
        if head:
            row = (start, start + len(raw), int(head[1]), head[2].decode("ascii"))
        else:
            rec = _event_line(raw)
            if rec is None:
                continue
            row = (start, start + len(raw), rec["id"], rec.get("type"))
        older.append(row)
        if enough(row, len(rows) + len(older)):
            break
    older.reverse()
    return {**hit, "begin": begin, "last": last, "rows": older + rows}


def _index_rows(path: Path, f, after_id: int | None = None, count: int = 1) -> list:
    """Index rows of the open log `f`, oldest first: at least every event after `after_id`, or
    (None) at least the newest `count`. Reads only lines this process has not seen."""
    st = os.fstat(f.fileno())
    sig = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _INDEX_LOCK:
        hit = _INDEX.get(str(path))
        if hit is None or hit["sig"] != sig:
            hit = _index_forward(hit, f, st, sig)
        hit = _INDEX[str(path)] = _index_back(hit, f, after_id, count)
        rows, partial = hit["rows"], hit["partial"]
    if partial is not None:
        rec = _event_line(partial[1])
        if rec is not None:
            rows = rows + [(partial[0], partial[0] + len(partial[1]), rec["id"], rec.get("type"))]
    return rows


def _last_id(path: Path) -> int:
    if not path.is_file():
        return 0
    with open(path, "rb") as f:
        return max((row[2] for row in _index_rows(path, f)), default=0)


def validate(type_: str, data: dict) -> None:
    if type_ not in EVENT_TYPES:
        raise ValueError(f"unknown event type {type_!r}")
    required = SC.required_keys(type_, data) if type_ in ("sentinel", "cadence") \
        else EVENT_TYPES[type_]
    missing = [k for k in required if k not in (data or {})]
    if missing:
        raise ValueError(f"event {type_!r} missing data keys: {', '.join(missing)}")
    bad = [k for k in EVENT_OPTIONAL.get(type_, {})
           if k in (data or {}) and not isinstance(data[k], EVENT_OPTIONAL[type_][k])]
    if bad:
        raise ValueError(f"event {type_!r} bad optional data keys: {', '.join(bad)}")


def _label(st: dict) -> str:
    """`queue.campaign_label` (SPEC-0233); imported lazily, `queue` imports this module."""
    from .queue import campaign_label
    return campaign_label(st)


def _label_kw(st: dict) -> dict:
    """`{"label": ...}` for a campaign without a spec id (a merge request, SPEC-0233); empty for
    spec campaigns, whose rows keep their shape."""
    return {} if st.get("spec_id") else {"label": _label(st)}


def _append_locked(cfg, type_, *, campaign=None, spec_id=None, project=None, by, data,
                   source=None, label=None, host=None, origin=None, ts=None) -> dict:
    validate(type_, data)
    path = events_path(cfg)
    rec = {"schema": SCHEMA, "id": _last_id(path) + 1, "ts": ts or store.now_iso(), "type": type_,
           "campaign": campaign, "spec_id": spec_id, "project": project, "by": by,
           "data": dict(data or {})}
    if label:
        rec["label"] = label
    if source:
        rec["source"] = source
    if host is not None:                      # SPEC-0530: a relayed or host-scoped event
        rec["host"] = host
        if origin is not None:
            rec["origin"] = origin
    line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = b"\n" + line          # SPEC-0695: never glue an event to a torn last line
        os.write(fd, line)
    finally:
        os.close(fd)
    return rec


def append_all(cfg, events: list[tuple[str, dict]]) -> list[dict]:
    """Append `(type, append's keywords)` events under one lock, or none: `EventsLocked` when it
    stays held. For a caller that tries again later."""
    if not events:
        return []
    with _locked(_lock_path(cfg)):
        return [_append_locked(cfg, type_, **{"campaign": None, "spec_id": None, "project": None,
                                              "by": "nw", "data": {}, **kw})
                for type_, kw in events]


def append(cfg, type_, *, campaign=None, spec_id=None, project=None, by="nw", data=None,
           source=None, host=None, origin=None, ts=None) -> dict:
    """Validate and append one event (flock + O_APPEND + single write; monotonic `id`). Waits for
    the lock without a limit: nothing would retry the event, so giving up would lose it."""
    with _locked(_lock_path(cfg), give_up=False):
        return _append_locked(cfg, type_, campaign=campaign, spec_id=spec_id, project=project,
                              by=by, data=data or {}, source=source, host=host, origin=origin,
                              ts=ts)


def _row_event(f, row) -> dict | None:
    if f.tell() != row[0]:
        f.seek(row[0])
    return _event_line(f.read(row[1] - row[0]))


def read_id(cfg, event_id) -> dict | None:
    """The event with this exact id, or None. Ids only rise, so nothing older is read."""
    if type(event_id) is not int or event_id < 1:
        return None
    path = events_path(cfg)
    if not path.is_file():
        return None
    with open(path, "rb") as f:
        for row in _index_rows(path, f, event_id - 1):
            if row[2] == event_id:
                rec = _row_event(f, row)
                if rec is not None:
                    return rec
    return None


def _events_of_types(path: Path, types) -> list[dict]:
    """Every event line of those types in file order; only those lines are parsed. A line this
    cannot read is skipped."""
    with open(path, "rb") as f:
        found = [_row_event(f, row) for row in _index_rows(path, f, 0) if row[3] in types]
    return [rec for rec in found if rec is not None]


def count_since(cfg, after_id=0) -> int:
    """How many events come after `after_id`, without parsing them."""
    path = events_path(cfg)
    if not path.is_file():
        return 0
    with open(path, "rb") as f:
        return sum(1 for row in _index_rows(path, f, after_id) if row[2] > after_id)


def steward_mail(ev: dict) -> bool:
    """A mirrored message addressed to a steward (SPEC-0863). It is not the conductor's, so
    `follow` leaves it out unless the reader's scope picks it."""
    return ev.get("type") == "message" and \
        str((ev.get("data") or {}).get("to") or "").startswith("steward:")


def read_since(cfg, after_id=0, *, types=None, last=None) -> list[dict]:
    """The events after `after_id`, oldest first; only those of `types` when given. `last` keeps
    the newest `last` of them and (without `types`) reads no older ones."""
    path = events_path(cfg)
    if not path.is_file():
        return []
    wanted = set(types) if types else None
    out = []
    with open(path, "rb") as f:
        if last and not wanted:
            want = last
            while True:
                rows = _index_rows(path, f, None, want)
                more = len(rows) >= want and rows[0][2] > after_id
                out = [rec for row in rows[-want:] if row[2] > after_id
                       and (rec := _row_event(f, row)) is not None]
                if len(out) >= last or not more:
                    return out[-last:]
                want *= 2                       # some lines were damaged: look further back
        for row in _index_rows(path, f, after_id):
            if row[2] <= after_id or (wanted and row[3] not in wanted):
                continue
            rec = _row_event(f, row)
            if rec is not None:
                out.append(rec)
    return out[-last:] if last else out


# ---- projection from ledgers -------------------------------------------------------------

def _is_transient(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _TRANSIENT_MARKERS)


_SPEC_PHASE_EVENTS = ("spec_written", "spec_review", "spec_accepted")


def _project_ledger_event(ev: dict, st: dict, sett: dict, warned: bool):
    """Map one ledger event to (type, data) or None. `warned` = cost warning already sent."""
    t = ev.get("type")
    if t == "transition":
        to, frm = ev.get("to"), ev.get("from")
        if to == "OPENING" and frm == "QUEUED":
            return "admitted", {}
        if to == "WAITING":                                   # SPEC-0200
            return "waiting", {"from": frm}
        if frm == "WAITING":
            return "admitted", {"from": "WAITING", "to": to}
        if to == "MERGED":
            close = st.get("close") or {}
            return "merged", {**{k: close.get(k)
                                 for k in ("merged_sha", "gate_head", "gate_worker")},
                              **({"red_allowed": close["red_allowed"]}       # SPEC-0770
                                 if close.get("red_allowed") else {})}
        if to == "HANDED_OFF":
            return "handed_off", {"pr_url": (st.get("close") or {}).get("pr_url")}
        if to == "ABANDONED":
            return "abandoned", {}
        return None
    if t == "park":
        return "parked", {"reason": ev.get("reason"), "detail": ev.get("detail"),
                          "resume_to": ev.get("resume_to"), "auto": ev.get("auto"),
                          **({"red_main": ev["red_main"]} if ev.get("red_main") else {}),
                          **({"park_request": ev["park_request"]}            # SPEC-0631
                             if ev.get("park_request") else {})}
    if t == "close_held":                                   # SPEC-0420: informational
        return "close_held", {"episode": ev.get("episode"), "reason": ev.get("reason")}
    if t == "cap_raised":                                    # SPEC-0422: informational
        return "cap_raised", {"from": ev.get("from"), "to": ev.get("to"),
                              "ceiling": ev.get("ceiling")}
    if t == "auto_resume_failed":                            # SPEC-0302
        return "auto_resume_failed", {"rule": ev.get("rule"), "error": ev.get("error")}
    if t == "resume":
        return "resumed", {"to": ev.get("to"), "note": ev.get("note")}
    if t == "run.end" and (ev.get("is_error") or ev.get("timed_out")):
        err = ev.get("result_tail") or ("timed out" if ev.get("timed_out") else "error")
        return "run_failed", {"persona": ev.get("persona"), "run_id": ev.get("run_id"),
                              "transient": _is_transient(err), "error": err[-300:],
                              "timed_out": bool(ev.get("timed_out")),
                              **({"worker": ev["worker"]} if ev.get("worker") else {})}
    if t == "cost" and not warned:
        total, cap = ev.get("total_usd"), ev.get("cap_usd")
        if isinstance(total, (int, float)) and isinstance(cap, (int, float)) and cap > 0 \
                and total >= sett["cost_warning_ratio"] * cap:
            return "cost_warning", {"total_usd": total, "cap_usd": cap}
    if t == "gate_waiting":                                 # SPEC-0309
        return "gate_waiting", {"slots": ev.get("slots"), "held": ev.get("held") or [],
                                "waited_s": ev.get("waited_s"),
                                **({"update_wait": ev["update_wait"]}      # SPEC-0812
                                   if ev.get("update_wait") else {})}
    if t == "worker_failed":                                # SPEC-0338: informational
        return "worker_failed", {k: ev.get(k) for k in ("worker", "stage", "error", "job_id")}
    if t == "worker_job_lost":                              # SPEC-0341: informational
        return "worker_job_lost", {k: ev.get(k) for k in ("worker", "job_id", "attempt",
                                                            "reason")}
    if t == "worker_job_retried":                           # SPEC-0342: informational
        return "worker_job_retried", {k: ev.get(k) for k in ("job_id", "from_worker",
                                                               "to_worker", "attempt")}
    if t == "backlog":
        return "backlog", {"ready": ev.get("ready"), "blocked_by": ev.get("blocked_by") or []}
    if t == "park_judged":                                  # SPEC-0710: informational
        return "park_judged", {k: ev.get(k) for k in EVENT_TYPES["park_judged"]}
    if t in ("judgement_applied", "judgement_undone"):      # SPEC-0719: informational
        return t, {k: ev.get(k) for k in EVENT_TYPES[t]}
    if t == "rebase_resolved":                              # SPEC-0221
        return "rebase_resolved", {"conflicts": ev.get("conflicts") or [],
                                   "summary": ev.get("summary")}
    if t in _SPEC_PHASE_EVENTS:                             # SPEC-0217
        spec_id = ev.get("spec_id") or st.get("spec_id")
        if t == "spec_review":
            return "spec_reviewed", {"spec_id": spec_id, "verdict": ev.get("verdict"),
                                     "round": ev.get("round")}
        return t, {"spec_id": spec_id}
    return None


def _load_projector(cfg) -> dict:
    try:
        proj = json.loads(_projector_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        proj = None
    proj = proj if isinstance(proj, dict) else {}
    for key, kind in (("seen", dict), ("warned", list), ("conditions", dict), ("ledgers", dict)):
        if not isinstance(proj.get(key), kind):
            proj[key] = kind()
    if type(proj.get("log_id")) is not int:
        proj["log_id"] = 0
    return proj


def _file_sig(path) -> list | None:
    try:
        return _stat_sig(os.stat(path))
    except OSError:
        return None


def _stat_sig(st) -> list:
    return [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size]


def _read_ledger_new(path, saved) -> tuple[list[dict], dict, bool]:
    """SPEC-0695: `(records, position, restarted)` of a ledger. With the position a previous call
    returned, only the bytes after it are read; a replaced or shorter file, or no position, reads
    from the start (`restarted`). A last line without its newline is returned but not passed, so
    it is seen again. The signature is taken before the read: a later append shows as a change."""
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return [], {"sig": None, "offset": 0, "tail": ""}, True
    with f:
        sig, start = _stat_sig(os.fstat(f.fileno())), 0
        if isinstance(saved, dict) and isinstance(saved.get("sig"), list) and len(saved["sig"]) == 5 \
                and JT.unchanged(f, {"dev": saved["sig"][0], "ino": saved["sig"][1],
                                     "offset": saved.get("offset"), "tail": saved.get("tail")}):
            start = saved["offset"]
        recs, end = [], start
        for rec, end in JT.read_from(f, start):
            recs.append(rec)
        f.seek(end)
        try:
            rec = json.loads(f.read().rpartition(b"\n")[2] or b"null")
        except (ValueError, RecursionError):
            rec = None
        if isinstance(rec, dict):
            recs.append(rec)
        mark = JT.checkpoint(f, end) or {"tail": ""}
    return recs, {"sig": sig, "offset": end, "tail": mark["tail"]}, start == 0


def _logged_since(cfg, after_id: int) -> set:
    """`(campaign, ledger seq)` of the projected events after `after_id`: what a sync that died
    before it saved its state had already appended."""
    path = events_path(cfg)
    if not path.is_file():
        return set()
    if _last_id(path) < after_id:                   # the log was replaced or truncated
        after_id = 0
    out = set()
    with open(path, "rb") as f:
        for row in _index_rows(path, f, after_id):
            if row[2] <= after_id or row[3] == "conductor_ping":
                continue
            rec = _row_event(f, row) or {}
            source = rec.get("source")
            if isinstance(source, dict) and rec.get("host") is None \
                    and isinstance(source.get("ledger_seq"), int):
                out.add((rec.get("campaign"), source["ledger_seq"]))
    return out


def _project(cfg, proj: dict, sett: dict) -> list[dict]:
    out = []
    root = store.campaigns_dir(cfg)
    if not root.is_dir():
        return out
    base = os.fspath(root)
    ledgers, logged = proj.setdefault("ledgers", {}), None
    names = sorted(os.listdir(base))
    for cid in set(ledgers).difference(names):
        del ledgers[cid]
    for cid in names:
        d = os.path.join(base, cid)
        if not os.path.isfile(os.path.join(d, "state.json")):
            continue
        seen = int(proj["seen"].get(cid, 0))
        ledger = os.path.join(d, "ledger.jsonl")
        read = ledgers.get(cid)
        if not isinstance(read, dict) or type(read.get("seq")) is not int or seen < read["seq"]:
            read = None                     # never read, or the projector lost what it had seen
        elif read.get("sig") == _file_sig(ledger):
            continue                        # unchanged since read, all of it projected
        recs, position, restarted = _read_ledger_new(ledger, read)
        position["seq"] = max([0 if restarted else read["seq"],
                               *(int(e.get("seq") or 0) for e in recs)])
        new = [e for e in recs if int(e.get("seq") or 0) > seen]
        if not new:
            ledgers[cid] = position
            continue
        try:
            st = store.read_state(cfg, cid)
        except ValueError:
            continue
        if logged is None:
            logged = _logged_since(cfg, proj["log_id"]) if "log_id" in proj else set()
        ledgers[cid] = position
        for ev in new:
            hit = _project_ledger_event(ev, st, sett, cid in proj["warned"])
            if hit:
                type_, data = hit
                if type_ == "cost_warning":
                    proj["warned"].append(cid)
                if (cid, ev.get("seq")) not in logged:
                    out.append(_append_locked(
                        cfg, type_, campaign=cid, spec_id=st.get("spec_id"),
                        label=_label_kw(st).get("label"), project=st.get("project"),
                        by=ev.get("by") or "tick", data=data, source={"ledger_seq": ev.get("seq")}))
            proj["seen"][cid] = max(int(proj["seen"].get(cid, 0)), int(ev.get("seq") or 0))
    return out


# ---- watchdog ----------------------------------------------------------------------------

def _age_s(ts, now) -> float | None:
    if not ts:
        return None
    try:
        t = dt.datetime.fromisoformat(ts)
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.astimezone()
    return max(0.0, (now - t).total_seconds())


# What the watchdog needs from a campaign's ledger, folded once per new entry (SPEC-0695): a poll
# reads no ledger that did not change. Kept per process and, for the campaigns of the last
# watchdog run, in a disposable cache file. ledger path -> {sig, offset, tail, facts}.
_FACTS: dict = {}
_FACTS_LOADED: set = set()
_FACTS_LOCK = threading.RLock()


def _facts_path(cfg) -> Path:
    """The file name carries the version of the `_fold` output."""
    key = hashlib.sha256(os.path.abspath(store.agentic_dir(cfg)).encode()).hexdigest()[:16]
    return Path(paths.cache_dir()) / f"ledger-facts-v1-{key}.json"


NOT_ACTIVITY = ("wait", "forecast")                # SPEC-0664 / SPEC-0740


def _fold(facts: dict, recs) -> dict:
    """Fold ledger entries in file order. Folding an entry twice changes nothing."""
    for ev in recs:
        t = ev.get("type")
        if t not in NOT_ACTIVITY:
            facts["active"] = {"ts": ev.get("ts")}
        if t == "run.start":
            if ev.get("run_id") not in facts["ended"]:
                ids = [e.get("run_id") for e in facts["open"]]
                if ev.get("run_id") in ids:
                    facts["open"][ids.index(ev.get("run_id"))] = ev
                else:
                    facts["open"].append(ev)
        elif t == "run.end":
            facts["ended"].append(ev.get("run_id"))
            facts["open"] = [e for e in facts["open"] if e.get("run_id") != ev.get("run_id")]
        elif t == "transition":
            facts["entered"][str(ev.get("to"))] = ev.get("ts")
        elif t == "park" or (t == "note" and not ev.get("provenance")):
            facts[t] = {k: ev[k] for k in ("type", "seq", "ts", "text", "author", "by") if k in ev}
        if t in ("run.end", "gate"):
            facts["latest"][t] = ev.get("ts")
    return facts


def _load_facts(cfg) -> None:
    path = _facts_path(cfg)
    if str(path) in _FACTS_LOADED:
        return
    _FACTS_LOADED.add(str(path))
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        blank = _blank_facts()
        for key, entry in doc.items():
            if set(entry) == {"sig", "offset", "tail", "facts"} and all(
                    isinstance(entry["facts"].get(k), type(v)) for k, v in blank.items()):
                _FACTS.setdefault(key, entry)
    except (OSError, ValueError, AttributeError, TypeError):
        pass


def _blank_facts() -> dict:
    return {"open": [], "ended": [], "entered": {}, "latest": {}}


def _save_facts(cfg, cids) -> None:
    """Write the entries of these campaigns when they differ from the file's."""
    with _FACTS_LOCK:
        keys = {str(store._ledger_path(cfg, cid)) for cid in cids}
        base = str(store.campaigns_dir(cfg)) + os.sep
        for key in [k for k in _FACTS if k.startswith(base) and k not in keys]:
            del _FACTS[key]
        text = json.dumps({k: _FACTS[k] for k in sorted(keys) if k in _FACTS})
        path = _facts_path(cfg)
        try:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                _atomic_write(path, text)
        except (OSError, ValueError):
            pass


def _ledger_facts(cfg, cid) -> dict:
    path = str(store._ledger_path(cfg, cid))
    with _FACTS_LOCK:
        _load_facts(cfg)
        hit = _FACTS.get(path)
        if hit is None or hit["sig"] != _file_sig(path):
            recs, position, restarted = _read_ledger_new(path, hit)
            facts = _blank_facts() if restarted else copy.deepcopy(hit["facts"])
            hit = _FACTS[path] = {**position, "facts": _fold(facts, recs)}
        return hit["facts"]


def park_entries(cfg, cid) -> list[dict]:
    """The newest `park` and the newest `note` that is not an edit's provenance (SPEC-0669), as
    ledger entries: what `queue.park_view` decides from."""
    facts = _ledger_facts(cfg, cid)
    return [dict(facts[t]) for t in ("park", "note") if t in facts]


def _open_run(cfg, cid) -> dict | None:
    """The last `run.start` with no later `run.end` for the same run id."""
    runs = _ledger_facts(cfg, cid)["open"]
    return dict(runs[-1]) if runs else None


# ---- ping digest and long-item checks (SPEC-0212) -----------------------------------------------

def _since_state(cfg, st: dict, now) -> float | None:
    """Seconds since the campaign entered its current state (last `transition` into it)."""
    entered = _ledger_facts(cfg, st["id"])["entered"]
    if str(st.get("state")) in entered:
        return _age_s(entered[str(st.get("state"))], now)
    return _age_s(st.get("updated_at") or st.get("created_at"), now)


def blocked_items(cfg, now, sett, *, after=None) -> list[dict]:
    """QUEUED items whose stored readiness is `blocked`, for longer than `after` seconds
    (default `blocked_after_s`)."""
    after = sett["blocked_after_s"] if after is None else after
    out = []
    for st in store.list_campaigns(cfg, state="QUEUED"):
        b = st.get("backlog") or {}
        if b.get("ready") is not False:
            continue
        age = _age_s(b.get("since") or st.get("created_at"), now) or 0
        if age > after:
            out.append({"campaign": st["id"], "spec_id": st.get("spec_id"), **_label_kw(st),
                        "project": st.get("project"), "blocked_by": list(b.get("blocked_by") or []),
                        "blocked_for_s": round(age)})
    return sorted(out, key=lambda r: -r["blocked_for_s"])


_PERSONA_STATES = ("SPEC_WRITING", "IMPLEMENTING", "REVIEWING", "TRIAGING", "DIVERGENCE_TRIAGE")


def _latest_age(cfg, cid, type_, now) -> float | None:
    """Age of the newest ledger event of that type (`run.end` or `gate`), else None."""
    latest = _ledger_facts(cfg, cid)["latest"]
    return _age_s(latest[type_], now) if type_ in latest else None


def waits_in_close_train(st: dict, closing_ids: set) -> bool:
    """SPEC-0314: a CLOSING campaign queued behind a different, live CLOSING head (SPEC-0260;
    SPEC-0287: a stale `queued_behind` does not count)."""
    if st.get("state") != "CLOSING":
        return False
    head = (st.get("closing") or {}).get("queued_behind")
    return bool(head) and head != st.get("id") and head in closing_ids


def stuck_items(cfg, now, sett) -> list[dict]:
    """Active campaigns with no progress for longer than `stuck_after_s` (SPEC-0270). Persona
    states measure idle time (since the latest `run.end`, never while a run is in flight);
    GATING/CLOSING measure time since the latest attempt (entry, `head_since`, `gate` event)
    against `max(stuck_after_s, gate_budget_s)`. `stuck_s` is the clock compared."""
    from .queue import ACTIVE_STATES
    from . import persona_gate as PG
    out = []
    rows = store.list_campaigns(cfg)
    closing_ids = {s["id"] for s in rows if s.get("state") == "CLOSING"}
    holds = PG.read_holds(cfg, now)
    for st in rows:
        if st.get("state") not in ACTIVE_STATES:
            continue
        since_state = _since_state(cfg, st, now)
        if since_state is None:
            continue
        cid, state = st["id"], st["state"]
        run = _open_run(cfg, cid)
        if not run and PG.held_by(cfg, st, now, holds,      # SPEC-0345: held by the gate
                                 cap_mute_max_s=PG.CAP_MUTE_MAX_S):
            continue
        if not run and st.get("slot_wait"):     # SPEC-0772: it waits for a slot
            continue
        limit = sett["stuck_after_s"]
        if state in _PERSONA_STATES:
            if run:                                  # in flight: `run_overdue` owns it
                continue
            clock = since_state
            ended = _latest_age(cfg, cid, "run.end", now)
            if ended is not None:
                clock = min(clock, ended)
            granted = _age_s((st.get("slot") or {}).get("since"), now)     # SPEC-0772
            if granted is not None:
                clock = min(clock, granted)
        elif state in ("GATING", "CLOSING"):
            if run and (_age_s(run.get("ts"), now) or 0) <= float(run.get("timeout_s") or 1800) \
                    + sett["overdue_grace_s"]:
                continue
            if gate_slots.waiting(cfg, cid, now):        # SPEC-0309: blocked for a gate slot
                continue
            closing = (st.get("closing") or {}) if state == "CLOSING" else {}
            # SPEC-0260: waiting in the close train; SPEC-0287: only behind a live CLOSING head
            if waits_in_close_train(st, closing_ids):
                continue
            ages = [since_state, _age_s(closing.get("head_since"), now),
                    _latest_age(cfg, cid, "gate", now)]
            clock = min(a for a in ages if a is not None)
            limit = max(limit, sett["gate_budget_s"])
            # SPEC-0309: a finished slot wait is not stuck time. While the gate runs the wait
            # sits in the live hold (the `gate` entry only lands after `run_all` returns). Once
            # that entry exists it is in `ages`, and its ts is past the wait, so the wait needs
            # no further forgiveness.
            hold = gate_slots.holding(cfg, cid)
            waited = hold.get("waited_s") if hold else None
            if isinstance(waited, (int, float)) and not isinstance(waited, bool) and waited > 0:
                limit += waited
        else:
            if run and (_age_s(run.get("ts"), now) or 0) <= float(run.get("timeout_s") or 1800) \
                    + sett["overdue_grace_s"]:
                continue
            clock = since_state
        if clock <= limit:
            continue
        out.append({"campaign": cid, "spec_id": st.get("spec_id"), **_label_kw(st), "state": state,
                    "stuck_s": round(clock), "in_state_s": round(since_state)})
    return out


def _occupied(rows, lease) -> int:
    """Slots in use (SPEC-0228, SPEC-0772): grant holders plus the runner's agent-run flights,
    the union `_tick` counts as `n_busy`. The watchdog cannot see the pool, so the runner
    publishes `agent_flights`; a parked campaign whose run is still in flight counts. Without
    it (legacy lease, runner down) it is the state rows alone."""
    from .queue import _agent_flights, slot_ids
    return len(slot_ids(rows, _agent_flights(lease)))


def _other_counts(cfg, rows, lease, now) -> dict:
    """SPEC-0772: what the campaigns that hold no slot are doing."""
    from .queue import slot_summary
    summary = slot_summary(cfg, rows, lease=lease, now=now)
    return {k: summary[k] for k in ("testing", "merge_waiting", "slot_waiting")}


def _agent_flights_of(lease) -> set:
    from .queue import _agent_flights
    return _agent_flights(lease)


def _drain_info(lease, now=None) -> dict | None:
    """`{reason, since, draining_s, waiting_on}` of the runner's drain, else None. SPEC-0873:
    with `until`, the latest expected end of a close that holds a restart, when the lease has it."""
    d = lease.get("draining") if lease.get("held") else None
    if not isinstance(d, dict) or not d.get("since"):
        return None
    now = now or dt.datetime.now().astimezone()
    return {"reason": d.get("reason"), "since": d["since"],
            "draining_s": round(_age_s(d["since"], now) or 0),
            "waiting_on": list(d.get("waiting_on") or []),
            **({"until": d["until"]} if "until" in d else {})}


def _slot_free_age(lease, now) -> float | None:
    """Seconds a slot has been free: the age of the runner's `slot_freed_at`, capped at the age
    of `slots_full_at` (its last look with full slots, SPEC-0268), since a slot freed after
    that look, between ticks, cannot be older than it. None without a `slot_freed_at`."""
    freed = _age_s(lease.get("slot_freed_at"), now)
    seen_full = _age_s(lease.get("slots_full_at"), now)
    if freed is None or seen_full is None:
        return freed
    return min(freed, seen_full)


def ready_not_admitted_items(cfg, now, sett) -> list[dict]:
    """Ready backlog items that are not starting although a slot is free, for longer than
    `ready_grace_s`: the age is the younger of the ready age and the free slot (the held lease's
    `slot_freed_at`, SPEC-0268; without one, the ready age alone, so a dead runner still
    alarms). Carries the runner pid, whether its tick has work in flight and the drain info."""
    from .queue import ACTIVE_STATES, held_by_project_cap, slots_for
    rows = store.list_campaigns(cfg)
    active = [r for r in rows if r.get("state") in ACTIVE_STATES]
    slots = slots_for(cfg)
    lease = L.lease_status(cfg, now=now)      # read first: the early return counts its flights
    occupied = _occupied(rows, lease)
    if occupied >= slots:
        return []
    drain = _drain_info(lease, now)
    freed = _slot_free_age(lease, now) if lease.get("held") else None
    busy = any(_open_run(cfg, r["id"]) or r.get("state") in ("GATING", "CLOSING")
               for r in active)
    out = []
    for st in rows:
        b = st.get("backlog") or {}
        if st.get("state") != "QUEUED" or b.get("ready") is not True or st.get("park_requested"):
            continue
        if held_by_project_cap(cfg, st, rows):          # SPEC-0772: not for want of a slot
            continue
        age = _age_s(b.get("since"), now) or 0
        age_eff = age if freed is None else min(age, freed)
        if age_eff > sett["ready_grace_s"]:
            out.append({"campaign": st["id"], "spec_id": st.get("spec_id"), **_label_kw(st),
                        "ready_for_s": round(age), "active": occupied, "slots": slots,
                        **_other_counts(cfg, rows, lease, now),
                        "slot_free_s": round(freed) if freed is not None else None,
                        "runner_pid": lease.get("pid") if lease.get("held") else None,
                        "runner_draining": bool(lease.get("held") and lease.get("draining")),
                        "runner_busy": bool(lease.get("held") and busy),
                        "drain": drain})
    return sorted(out, key=lambda r: -r["ready_for_s"])


def waiting_not_admitted_items(cfg, now, sett) -> list[dict]:
    """WAITING campaigns (SPEC-0228) that were not resumed although a slot has been free, both
    for longer than `waiting_grace_s`: the age is the younger of the wait and the free slot
    (the runner's `slot_freed_at`). Skipped without a held lease or a `slot_freed_at`."""
    from .queue import _wants_slot, slots_for
    lease = L.lease_status(cfg, now=now)
    freed = _slot_free_age(lease, now)
    if not lease.get("held") or freed is None:
        return []
    rows = store.list_campaigns(cfg)
    slots = slots_for(cfg)
    occupied = _occupied(rows, lease)
    if occupied >= slots:
        return []
    drain = _drain_info(lease, now)
    out = []
    flying = _agent_flights_of(lease)
    for st in rows:
        ungranted = _wants_slot(st) and st["id"] not in flying      # SPEC-0772
        if not (st.get("state") == "WAITING" or ungranted) or st.get("park_requested"):
            continue
        w = (st.get("slot_wait") if ungranted else st.get("waiting")) or {}
        waited = _age_s(w.get("since"), now)
        if waited is None or min(waited, freed) <= sett["waiting_grace_s"]:
            continue
        out.append({"campaign": st["id"], "spec_id": st.get("spec_id"),
                    "waiting_since": w.get("since"), "waiting_for_s": round(waited),
                    "slot_free_s": round(freed),
                    "resume_to": st.get("state") if ungranted else w.get("resume_to"),
                    "active": occupied, "slots": slots,
                    **_other_counts(cfg, rows, lease, now), "runner_pid": lease.get("pid"),
                    "drain": drain})
    return sorted(out, key=lambda r: -r["waiting_for_s"])


def runner_silence(cfg, now, sett) -> dict | None:
    """The `runner_journal_silent` data (SPEC-0228), else None: the loop of a live runner has
    not ticked for `journal_silent_factor` poll intervals. Silence runs from the newer of the
    lease's `tick_at`, `progress_at` (SPEC-0313: stamped from inside a tick) and the holder's
    newest journal record (idle ticks are not journaled).
    Quiet while the lease is free or stale, for a runner that predates `tick_at`, and while a
    declared `busy` step is within its budget. One helper for the watchdog and the ping."""
    lease = L.lease_status(cfg, now=now)
    tick_at = lease.get("tick_at")
    if not lease.get("held") or lease.get("stale") or not tick_at:
        return None
    from .queue import journal_tail_for_pid
    rec = journal_tail_for_pid(cfg, lease.get("pid"))
    journal_ts = rec.get("ts") if rec else None
    ended = lease.get("busy_ended_at")       # a step just ended; the tick stamp comes later
    progress_at = lease.get("progress_at")   # SPEC-0313: the loop marks progress inside a tick
    ages = [a for a in (_age_s(tick_at, now), _age_s(journal_ts, now), _age_s(ended, now),
                        _age_s(progress_at, now)) if a is not None]
    if not ages:
        return None
    silent = min(ages)
    interval = float(lease.get("poll_interval_s")
                     or (cfg.get("agentic") or {}).get("poll_interval_s") or 20)
    if silent <= float(sett["journal_silent_factor"]) * interval:
        return None
    busy = lease.get("busy")
    if isinstance(busy, dict):
        age = _age_s(busy.get("since"), now)       # unparseable counts as over budget
        if age is not None and age <= float(busy.get("budget_s") or 0) + sett["overdue_grace_s"]:
            return None
    else:
        busy = None
    return {"pid": lease.get("pid"), "last_journal_ts": journal_ts, "last_tick_at": tick_at,
            "busy_ended_at": ended, "last_progress_at": progress_at,
            "last_tick_s": lease.get("last_tick_s"),
            "silent_s": round(silent), "interval_s": interval,
            "heartbeat_age_s": lease.get("heartbeat_age_s"),
            "draining": _drain_info(lease, now), "busy": busy}


def revise_pending_items(cfg) -> list[dict]:
    """SPEC-0497: specs whose latest review verdict is `revise` and that have no campaign
    (ABANDONED ones do not count): nothing applies the findings and re-queues them, so the
    conductor must. `stale` is true when the spec changed since that review."""
    from . import spec_review as SR
    held = {r.get("spec_id") for r in store.list_campaigns(cfg) if r.get("state") != "ABANDONED"}
    try:
        reviews = SR.all_latest_reviews(cfg)
    except OSError:
        return []
    return [{"spec_id": r["spec_id"], "reviewed_at": r.get("reviewed_at"),
             "stale": not r["matches_current"], "counts": r.get("counts")}
            for r in reviews if r.get("verdict") == "revise"
            and r.get("matches_current") is not None and r["spec_id"] not in held]


FEDERATION_ESCALATE_S = 1800


def federation_rows(cfg, now) -> list[dict]:
    """SPEC-0533: one row per host whose latest health event is `host_unreachable` with an outage
    (`data.since`, else the event `ts`) at least 30 minutes old."""
    from . import decisions as DEC
    last: dict[str, dict] = {}
    try:
        events = _events_of_types(events_path(cfg), ("host_unreachable", "host_reachable"))
    except OSError:
        return []
    for ev in events:
        data = ev.get("data")
        host = data.get("host") if isinstance(data, dict) else None
        if isinstance(host, str):
            last[host] = ev
    rows = []
    for host, ev in last.items():
        if ev["type"] != "host_unreachable":
            continue
        since = DEC.parse_ts(ev["data"].get("since")) or DEC.parse_ts(ev.get("ts"))
        if since is None:
            continue
        age = (now - since).total_seconds()
        if age >= FEDERATION_ESCALATE_S:
            rows.append({"kind": "host_unreachable", "host": host, "since": since.isoformat(),
                         "age_s": int(age)})
    return rows


def ping_digest(cfg, now=None, *, reviews=True) -> dict:
    """The `conductor_ping` payload: what needs the conductor's eyes right now. Without `reviews`
    (SPEC-0695) `revise_pending` is left out: it reads every stored spec review."""
    from .queue import read_once
    with read_once(reuse_parsed=True):                        # SPEC-0697
        return _ping_digest(cfg, now, reviews=reviews)


def _ping_digest(cfg, now, *, reviews) -> dict:
    from .queue import ACTIVE_STATES, park_view
    now = now or dt.datetime.now().astimezone()
    sett = settings(cfg)
    rows = store.list_campaigns(cfg)
    parked, waiting = [], []
    for st in rows:
        if st.get("state") == "PARKED":
            park = st.get("park") or {}
            since = park.get("since")
            view = park_view(cfg, st, now, sett)
            parked.append({"campaign": st["id"], "spec_id": st.get("spec_id"), **_label_kw(st),
                           "reason": park.get("reason"), "detail": park.get("detail"),
                           "since": since, "parked_for_s": round(_age_s(since, now) or 0),
                           "decided": view["decided"], "owner": view["owner"],
                           "overdue": view["overdue"],
                           **({"park_request": park["park_request"]}          # SPEC-0631
                              if park.get("park_request") else {})})
        elif st.get("state") == "WAITING":
            w = st.get("waiting") or {}
            waiting.append({"campaign": st["id"], "spec_id": st.get("spec_id"), **_label_kw(st),
                            "waiting_for_s": round(_age_s(w.get("since"), now) or 0),
                            "resume_to": w.get("resume_to")})
    blocked = blocked_items(cfg, now, sett)
    stuck = stuck_items(cfg, now, sett)
    rna = ready_not_admitted_items(cfg, now, sett)
    wna = waiting_not_admitted_items(cfg, now, sett)
    queued = [r for r in rows if r.get("state") == "QUEUED"]
    ready = sum(1 for r in queued if (r.get("backlog") or {}).get("ready") is True)
    counts = {"active": sum(1 for r in rows if r.get("state") in ACTIVE_STATES),
              "queued": len(queued), "ready": ready,
              "blocked": sum(1 for r in queued if (r.get("backlog") or {}).get("ready") is False),
              "parked": len(parked),
              "needs_you": sum(1 for p in parked if p["owner"] == "human"),
              "undecided_parks": sum(1 for p in parked
                                     if p["owner"] == "conductor" and not p["decided"]),
              "stuck": len(stuck), "waiting": len(waiting),
              "waiting_not_admitted": len(wna)}
    from . import escalations as ESC                          # SPEC-0232
    esc = ESC.digest_rows(cfg, now)
    counts["escalations_open"] = len(esc)
    late = _late_orders(cfg, now)                             # SPEC-0760
    counts["late_unacted"] = len(late)
    return {"late_orders": late, "blocked": blocked, "parked": parked, "stuck": stuck, "waiting": waiting,
            "federation": federation_rows(cfg, now),
            "ready_not_admitted": rna, "waiting_not_admitted": wna, "escalations_open": esc,
            **({"revise_pending": revise_pending_items(cfg)} if reviews else {}),
            "runner": runner_silence(cfg, now, sett), "counts": counts}


PING_IDS_MAX = 50            # SPEC-0695: ids a stored ping lists per kind


def _late_orders(cfg, now) -> list[dict]:
    """SPEC-0760: the latenesses with no action; a failure breaks no ping."""
    try:
        from . import order_actions                 # lazy: it imports this module
        return order_actions.unacted(cfg, now)
    except (Exception, SystemExit):                 # noqa: BLE001
        logging.getLogger("orders").exception("late orders not listed")
        return []


def compact_ping(data: dict) -> dict:
    """A ping as it is stored (SPEC-0695): `revise_pending` and `parked` as counts and at most
    `PING_IDS_MAX` ids instead of full rows; the rest is one `nw` read away. `parked` lists the
    undecided parks of the conductor, the ones a reader acts on, with their ages. `rest` is a
    hash of the ids left out, so a change among them still shows. Accepts both shapes (the log
    holds both); anything unreadable in a hand-edited record is dropped."""
    out = dict(data)
    if isinstance(out.get("late_orders"), list):      # SPEC-0760; `counts` has the number
        out["late_orders"] = out["late_orders"][:PING_IDS_MAX]
    for kind, id_key in (("revise_pending", "spec_id"), ("parked", "campaign")):
        rows = data.get(kind)
        if not isinstance(rows, list):
            if kind in out and not isinstance(rows, dict):
                del out[kind]
            continue
        rows = [r for r in rows if isinstance(r, dict)]
        shown = rows if kind == "revise_pending" else [
            r for r in rows if r.get("owner") == "conductor" and not r.get("decided")]
        ids = [str(r.get(id_key)) for r in shown]
        doc = {"count": len(rows), "ids": ids[:PING_IDS_MAX]}
        if kind == "parked":
            doc["undecided"] = len(ids)
            doc["parked_for_s"] = [r.get("parked_for_s") for r in shown[:PING_IDS_MAX]]
        if len(ids) > PING_IDS_MAX:
            doc["rest"] = hashlib.sha256("\n".join(sorted(ids[PING_IDS_MAX:])).encode()) \
                .hexdigest()[:12]
        out[kind] = doc
    return out


def ping_ids(data: dict, kind: str) -> list[str]:
    """The ids a ping of either shape lists under `revise_pending` or `parked` (undecided parks of
    the conductor), then one `+N more (hash)` item when it lists only the first ones."""
    doc = compact_ping(data).get(kind)
    ids = doc.get("ids") if isinstance(doc, dict) else None
    ids = [str(i) for i in ids] if isinstance(ids, list) else []
    if ids and doc.get("rest"):
        total = doc.get("undecided" if kind == "parked" else "count")
        more = total - len(ids) if isinstance(total, int) else "?"
        ids.append(f"+{more} more ({doc['rest']})")
    return ids


def _ping_due(cfg, proj: dict, now) -> bool | None:
    """Whether a ping is due; None when the clock was never started."""
    interval = float(settings(cfg)["ping_interval_s"])
    if interval <= 0:
        return False
    last = _age_s(proj.get("last_ping"), now)
    return None if last is None else last >= interval


def _ping(cfg, proj: dict, now, digest) -> list[dict]:
    """Append a `conductor_ping` when the interval since the persisted `last_ping` has passed.
    The first ever call only seeds the clock. `digest` was read before the lock; without one
    (the ping became due since) the next sync sends it."""
    now = now or dt.datetime.now().astimezone()
    due = _ping_due(cfg, proj, now)
    if due is None:
        proj["last_ping"] = store.now_iso(now)
    if not due or digest is None:
        return []
    proj["last_ping"] = store.now_iso(now)
    ev = _append_locked(cfg, "conductor_ping", by="watchdog", data=compact_ping(digest))
    proj["last_ping_id"] = ev["id"]
    return [ev]


def _conductor_relaunch(cfg) -> str:
    from . import conductor_cost as CC
    launched = any(r.get("source") == "launch" for r in CC.sessions(cfg, "conductor"))
    return ("nw queue conductor-launch --resume" if launched
            else "nw queue conductor-launch")


def _conductor_waiting(cfg, now, after) -> dict:
    """SPEC-0874: what waits on the conductor whose cursor is `after`."""
    from . import escalations as ESC
    from . import queue as Q
    sett = settings(cfg)
    parks = sorted(st["id"] for st in store.list_campaigns(cfg) if st.get("state") == "PARKED"
                   and Q.park_view(cfg, st, now, sett)["owner"] == "conductor")
    mail = sum(not steward_mail(e) for e in read_since(cfg, after, types=["message"]))
    answers = sorted(r["id"] for r in ESC.list_all(cfg, "answered")
                     if ESC.carrier_of(r) == "conductor" and ESC.unapplied(cfg, r))
    return {"parks": parks, "mail": mail, "answers": answers}


def waiting_count(waiting) -> int:
    waiting = waiting or {}
    return (len(waiting.get("parks") or []) + int(waiting.get("mail") or 0)
            + len(waiting.get("answers") or []))


def something_waits(cfg, now, after) -> bool:
    """SPEC-0874: a campaign that is not terminal, an open escalation, or anything waiting on
    the conductor past its cursor `after`."""
    from . import escalations as ESC
    return bool(store.list_campaigns(cfg) or ESC.list_all(cfg, "open")
                or waiting_count(_conductor_waiting(cfg, now, after)))


def waiting_words(waiting) -> str:
    """What waits on the conductor, for a person."""
    waiting = waiting or {}
    bits = []
    if waiting.get("parks"):
        bits.append("parked " + ", ".join(waiting["parks"]))
    if waiting.get("mail"):
        bits.append(f"{waiting['mail']} unread message(s)")
    if waiting.get("answers"):
        bits.append("answers to apply " + ", ".join(waiting["answers"]))
    return "; ".join(bits) or "nothing"


def absence_text(state, since, until, now=None) -> str:
    """SPEC-0874: an absent conductor in words; `since` and `until` are ISO strings."""
    from . import usage_limits as UL
    now = now or dt.datetime.now().astimezone()
    if state == "out_of_usage":
        return f"conductor out of usage until {UL.clock_words(until, now)}"
    words = "not watching" if state == "not_following" else "unresponsive"
    return f"conductor {words} since {UL.clock_words(since, now)}"


def conductor_episode(cfg) -> dict | None:
    """SPEC-0874: the open absence episode, `{since, after}`, else None."""
    episode = _load_projector(cfg).get("conductor_episode")
    return episode if isinstance(episode, dict) else None


def conductor_absence(cfg, now=None) -> dict | None:
    """SPEC-0874: `{state, since, until, waiting, text}` of an absent conductor, else None.
    Only reads; `sync` opens and closes the episode."""
    from . import conductor_cost as CC
    from . import usage_limits as UL
    now = now or dt.datetime.now().astimezone()
    episode = conductor_episode(cfg)
    held = reader_holder(cfg, "conductor") is not None
    if not episode and (held or not CC.sessions(cfg, "conductor")):
        return None
    until = UL.covering(cfg, "conductor", "conductor", now)
    if until:
        state = "out_of_usage"
    elif episode:
        state = "unresponsive" if held else "not_following"
    else:
        return None
    since = episode.get("since") if episode else None
    until = store.now_iso(until) if until else None
    return {"state": state, "since": since, "until": until,
            "waiting": _conductor_waiting(cfg, now, cursor_get(cfg, "conductor")),
            "text": absence_text(state, since, until, now)}


def _timer_age(proj: dict, key: str, now) -> float | None:
    """The age of the timer `key`; None when it was (re)started now (missing or unreadable)."""
    try:
        age = _age_s(proj.get(key), now) if proj.get(key) else None
    except TypeError:
        age = None
    if age is None:
        proj[key] = store.now_iso(now)
    return age


def _unacked_age(proj: dict, after: int, pending: int, now) -> float | None:
    """SPEC-0485: the age of the unacked-wake timer. An ack of the timed wake restarts it."""
    try:
        timed = int(proj.get("conductor_unacked_pending_id"))
    except (TypeError, ValueError):
        timed = None
    if timed is not None and after >= timed:
        proj["conductor_unacked_since"] = store.now_iso(now)
        proj["conductor_unacked_pending_id"] = pending
        return None
    if timed is None:
        proj["conductor_unacked_pending_id"] = pending
    return _timer_age(proj, "conductor_unacked_since", now)


def _mail_conductor_absent(cfg, data: dict, now) -> None:
    from . import mailbox as M
    waiting = f"Waiting on it: {waiting_words(data['waiting'])}."
    words = absence_text(data["state"], data["since"], data["until"], now)
    stop = (f"stop that session so its follower drops the reader lock, then run: "
            f"{data['relaunch']}")
    if data["state"] == "out_of_usage":
        text = f"{words}. {waiting}"
    elif data["opened_by"] == "unfollowed":
        text = (f"{words}: nobody follows its events. {waiting} In the conductor's terminal, "
                f"arm its watch again (/nw-conduct), or {stop}")
    else:
        pid = data["follower_pid"] if data["follower_pid"] is not None else "down"
        text = (f"conductor has not acked past event {data['cursor_after']} for "
                f"{data['unacked_s']}s (newest ping #{data['ping_id']}, follower {pid}). "
                f"{waiting} In the conductor's terminal, {stop}")
    M.send(cfg, to="human", frm="conductor", kind="info", text=text,
           noticed=["phone", "desktop"])          # the absence alerts on both by itself


_CONDUCTOR_KEYS = ("conductor_unacked_since", "conductor_unacked_pending_id",
                   "conductor_unfollowed_since", "conductor_episode",
                   "conductor_unresponsive_mailed")


def note_conductor_liveness(cfg, proj: dict, now=None) -> list[dict]:
    """SPEC-0485, SPEC-0874: one `conductor_unresponsive` per absence: a delivered wake left
    unacked, or a registered conductor with no follower, past `conductor_unacked_after_s`."""
    out = []
    try:
        from . import conductor_cost as CC
        from . import escalations as ESC
        from . import usage_limits as UL
        now = now or dt.datetime.now().astimezone()
        limit = int(settings(cfg)["conductor_unacked_after_s"])
        with _cursor_lock(cfg, "conductor"):
            doc = _cursor_doc(cfg, "conductor")
            after = _cursor_after(doc)
            raw_pend = doc.get("pending")
            try:
                pending = int(raw_pend) if raw_pend is not None else None
            except (TypeError, ValueError):
                pending = None
        if limit <= 0:
            for k in _CONDUCTOR_KEYS:
                proj.pop(k, None)
            return out
        unacked = pending is not None and pending > after
        unacked_age = None
        if unacked:
            unacked_age = _unacked_age(proj, after, pending, now)
        else:
            proj.pop("conductor_unacked_since", None)
            proj.pop("conductor_unacked_pending_id", None)
        episode = proj.get("conductor_episode")
        episode = episode if isinstance(episode, dict) else None
        held = reader_holder(cfg, "conductor") is not None
        registered = bool(CC.sessions(cfg, "conductor"))
        live = bool((episode or (registered and not held)) and (
            unacked or something_waits(cfg, now, after)))
        unfollowed_age = None
        if registered and not held and live:
            unfollowed_age = _timer_age(proj, "conductor_unfollowed_since", now)
        else:
            proj.pop("conductor_unfollowed_since", None)

        if episode:
            acked = after > int(episode.get("after") or 0)
            if acked or (held and not unacked) or not live:
                proj.pop("conductor_episode", None)
                proj.pop("conductor_unresponsive_mailed", None)
                if acked:                # a new absence needs another whole limit
                    for k in ("conductor_unacked_since", "conductor_unfollowed_since"):
                        if k in proj:
                            proj[k] = store.now_iso(now)
                return out
        ages = {"conductor_unacked_since": unacked_age,
                "conductor_unfollowed_since": unfollowed_age}
        ages = {k: v for k, v in ages.items() if v is not None}
        opening = not episode
        if opening:
            if not any(v >= limit for v in ages.values()):
                return out
            episode = {"since": proj[max(ages, key=ages.get)], "after": after}
        elif proj.get("conductor_unresponsive_mailed"):
            return out

        overdue = unacked_age is not None and unacked_age >= limit
        unacked_s = unacked_age if overdue else _age_s(episode.get("since"), now)
        ping_id = proj.get("last_ping_id") or (pending if overdue else None)
        follower_pid = None
        pid_path = cursors_dir(cfg) / "conductor.pid"
        pid = _recorded_pid(pid_path)
        if pid is not None and gate_slots._pid_alive(pid):
            follower_pid = pid
        until = UL.covering(cfg, "conductor", "conductor", now)
        state = "out_of_usage" if until else "unresponsive" if held else "not_following"
        data = {"ping_id": ping_id, "cursor_after": after, "unacked_s": int(unacked_s or 0),
                "follower_pid": follower_pid, "relaunch": _conductor_relaunch(cfg),
                "state": state, "since": episode.get("since"),
                "until": store.now_iso(until) if until else None,
                "waiting": _conductor_waiting(cfg, now, after)}
        if opening:
            out.append(_append_locked(cfg, "conductor_unresponsive", by="watchdog", data=data))
            proj["conductor_episode"] = episode
        try:
            _mail_conductor_absent(
                cfg, {**data, "opened_by": "unacked" if overdue else "unfollowed"}, now)
        except (OSError, ValueError):
            pass
        else:
            proj["conductor_unresponsive_mailed"] = True
    except Exception:
        logging.getLogger("conductor").exception("conductor liveness failed")
    return out


def watchdog_checks(cfg, now=None, *, save_facts=True) -> list[tuple]:
    """Current problem conditions as `(key, type, campaign, data)`. Pure over the store, the
    ledgers and the runner lease; writes nothing but the ledger facts cache (not even that with
    `save_facts=False`, SPEC-0836)."""
    from .queue import ACTIVE_STATES, park_view, slots_for  # local: queue imports a lot
    now = now or dt.datetime.now().astimezone()
    sett = settings(cfg)
    rows = store.list_campaigns(cfg)
    active = [r for r in rows if r.get("state") in ACTIVE_STATES]
    queued = [r for r in rows if r.get("state") == "QUEUED"]
    closing_ids = {r["id"] for r in rows if r.get("state") == "CLOSING"}
    lease = L.lease_status(cfg, now=now)
    out = []
    running = {}
    from . import persona_gate as PG
    holds = PG.read_holds(cfg, now)
    for r in active:
        run = _open_run(cfg, r["id"])
        if run:
            running[r["id"]] = run
    if (active or queued) and not lease.get("held"):
        out.append(("runner_dead", "runner_dead", None,
                    {"active": len(active), "queued": len(queued)}))
    # A long persona run or gate run blocks the loop's between-tick heartbeat; only call the
    # lease stale when nothing is in flight within its budget.
    if lease.get("stale"):
        in_budget = any((_age_s(run.get("ts"), now) or 0) <= float(run.get("timeout_s") or 1800)
                        + sett["overdue_grace_s"] for run in running.values())
        gating = any(r.get("state") in ("GATING", "CLOSING") and r["id"] not in running
                     and (_age_s(r.get("updated_at"), now) or 0) <= sett["gate_budget_s"]
                     for r in active)
        if not (in_budget or gating):
            out.append((f"lease_stale:{lease.get('pid')}", "lease_stale", None,
                        {"pid": lease.get("pid"), "heartbeat_age_s": lease.get("heartbeat_age_s")}))
    draining = lease.get("draining") if lease.get("held") else None
    if isinstance(draining, dict) and draining.get("since"):
        drained = _age_s(draining["since"], now) or 0
        if drained > float(sett["drain_grace_s"]):
            from .queue import backlog_readiness, read_once, restart_wait_text
            with read_once():                               # SPEC-0663
                ready = sum(1 for q in queued if backlog_readiness(cfg, q)[0])
            out.append((f"runner_draining:{lease.get('pid')}:{draining['since']}",
                        "runner_draining", None,
                        {"reason": draining.get("reason"), "draining_s": round(drained),
                         "waiting_on": list(draining.get("waiting_on") or []),
                         "restart_wait": restart_wait_text(draining.get("blockers")),
                         "deferred": list(draining.get("deferred") or []),
                         "ready": ready, "slots": slots_for(cfg)}))
    for path, entry in sorted((lease.get("config_errors") or {}).items()):     # SPEC-0226
        out.append((f"runner_config_invalid:{path}:{entry.get('mtime_ns')}",
                    "runner_config_invalid", None,
                    {"scope": entry.get("scope"), "path": path, "error": entry.get("error"),
                     "since": entry.get("since")}))
    for r in active:
        cid = r["id"]
        run = running.get(cid)
        if run:
            age = _age_s(run.get("ts"), now) or 0
            limit = float(run.get("timeout_s") or 1800) + sett["overdue_grace_s"]
            if age > limit:
                out.append((f"run_overdue:{cid}:{run.get('run_id')}", "run_overdue", cid,
                            {"persona": run.get("persona"), "run_id": run.get("run_id"),
                             "age_s": round(age), "timeout_s": run.get("timeout_s")}))
            continue
        if waits_in_close_train(r, closing_ids):                              # SPEC-0314
            continue
        if gate_slots.waiting(cfg, cid, now):            # SPEC-0309: blocked for a gate slot
            continue
        if PG.held_by(cfg, r, now, holds,                # SPEC-0345: the dispatch gate holds it
                      cap_mute_max_s=PG.CAP_MUTE_MAX_S):
            continue
        if r.get("slot_wait") and cid not in running:    # SPEC-0772: it waits for a slot
            continue
        last = _ledger_facts(cfg, cid).get("active")
        silent = _age_s(last["ts"], now) if last else _age_s(r.get("updated_at"), now)
        granted = _age_s((r.get("slot") or {}).get("since"), now)        # SPEC-0772
        if granted is not None and silent is not None:
            silent = min(silent, granted)
        if r.get("state") == "CLOSING":              # a campaign that just became head
            head_age = _age_s((r.get("closing") or {}).get("head_since"), now)
            if head_age is not None:
                silent = head_age if silent is None else min(silent, head_age)
        # SPEC-0309: a finished slot wait is not silence; the gate writes no ledger entry until
        # `run_all` returns, so silence starts at the later of the newest entry and the moment
        # the live hold began (a `gate_waiting` entry lands mid-wait, so the wait is not
        # subtracted from the tail's age).
        hold = gate_slots.holding(cfg, cid) if silent is not None else None
        held_s = _age_s(hold.get("since"), now) if hold else None
        if held_s is not None:
            silent = min(silent, held_s)
        if silent is not None and silent > sett["silent_after_s"]:
            out.append((f"campaign_silent:{cid}:{r.get('state')}", "campaign_silent", cid,
                        {"state": r.get("state"), "silent_s": round(silent)}))
    for b in blocked_items(cfg, now, sett):
        out.append((f"backlog_blocked_long:{b['campaign']}", "backlog_blocked_long",
                    b["campaign"], {k: b[k] for k in ("blocked_for_s", "blocked_by")}))
    for s_ in stuck_items(cfg, now, sett):
        out.append((f"state_stuck:{s_['campaign']}:{s_['state']}", "state_stuck", s_["campaign"],
                    {"state": s_["state"], "stuck_s": s_["stuck_s"],
                     "in_state_s": s_["in_state_s"]}))
    for r_ in ready_not_admitted_items(cfg, now, sett):
        out.append((f"ready_not_admitted:{r_['campaign']}", "ready_not_admitted",
                    r_["campaign"], {k: v for k, v in r_.items()
                                     if k not in ("campaign", "spec_id", "label")}))
    for st in rows:
        if st.get("state") != "PARKED":
            continue
        view = park_view(cfg, st, now, sett)
        if view["overdue"]:
            out.append((f"park_undecided:{st['id']}:{view['park_seq']}", "park_undecided",
                        st["id"], {"reason": (st.get("park") or {}).get("reason"),
                                   "parked_for_s": round(view["parked_for_s"]),
                                   "owner": view["owner"]}))
    for w_ in waiting_not_admitted_items(cfg, now, sett):                     # SPEC-0228
        out.append((f"waiting_not_admitted:{w_['campaign']}:{w_['waiting_since']}",
                    "waiting_not_admitted", w_["campaign"],
                    {k: v for k, v in w_.items()
                     if k not in ("campaign", "spec_id", "label", "waiting_since")}))
    silent_ = runner_silence(cfg, now, sett)
    if silent_:
        last = min((t for t in (silent_["last_tick_at"], silent_["last_journal_ts"],
                          silent_["busy_ended_at"], silent_["last_progress_at"]) if t),
                   key=lambda t: _age_s(t, now) or 0)
        out.append((f"runner_journal_silent:{silent_['pid']}:{last}", "runner_journal_silent",
                    None, silent_))
    pressure = temp_pressure(cfg)                                            # SPEC-0253
    if pressure:
        out.append((f"temp_pressure:{pressure['path']}", "temp_pressure", None, pressure))
    no_mount = PT.problem(cfg)                                               # SPEC-0713
    if no_mount:
        out.append(("private_tmp_off", "private_tmp_off", None, no_mount))
    if save_facts:
        _save_facts(cfg, [r["id"] for r in rows])
    return out


def _campaign_sigs(cfg) -> dict:
    root = os.fspath(store.campaigns_dir(cfg))
    try:
        names = os.listdir(root)
    except OSError:
        return {}
    return {cid: _campaign_sig(cfg, cid) for cid in names}


def _campaign_sig(cfg, cid) -> tuple:
    d = os.path.join(os.fspath(store.campaigns_dir(cfg)), cid)
    return _file_sig(os.path.join(d, "state.json")), _file_sig(os.path.join(d, "ledger.jsonl"))


def _lease_sig(cfg, now) -> tuple:
    lease = L.lease_status(cfg, now=now)
    return lease.get("pid"), bool(lease.get("held")), bool(lease.get("stale"))


def _look(cfg, now, seen: dict | None = None) -> dict:
    """The expensive watchdog read, made before the lock (SPEC-0695), with what `_watch` needs to
    tell whether it still holds. A new `temp_pressure` about a temp folder also gets its largest
    entries here (SPEC-0713)."""
    look = {"campaigns": _campaign_sigs(cfg), "lease": _lease_sig(cfg, now),
            "checks": watchdog_checks(cfg, now)}
    for i, (key, type_, cid, data) in enumerate(look["checks"]):
        if type_ == "temp_pressure" and key not in (seen or {}).get("conditions", ()) \
                and data["path"] != str(store.agentic_dir(cfg)):
            look["checks"][i] = (key, type_, cid, {**data, **TS.largest(cfg, data["path"])})
    return look


def _watch(cfg, proj: dict, now, seen: dict, look: dict) -> list[dict]:
    """Fire the conditions of `look` that are new, under the lock. `seen` is the projector state
    from before the look: when another sync has changed the conditions since, this look may be
    the older one and is dropped, or a condition would fire twice. A new condition whose campaign
    (or runner lease) moved after the look waits for the next sync."""
    if (proj["conditions"], proj.get("watch_gen")) != (seen["conditions"], seen.get("watch_gen")):
        return []
    out, current, lease = [], {}, None
    for key, type_, cid, data in look["checks"]:
        if key not in proj["conditions"] and key not in current:
            if cid:
                if _campaign_sig(cfg, cid) != look["campaigns"].get(cid):
                    continue
            else:
                lease = lease or _lease_sig(cfg, now)
                if lease != look["lease"]:
                    continue
            st = {}
            if cid:
                try:
                    st = store.read_state(cfg, cid)
                except ValueError:
                    st = {}
            out.append(_append_locked(cfg, type_, campaign=cid, spec_id=st.get("spec_id"),
                                      label=_label_kw(st).get("label") if st else None,
                                      project=st.get("project"), by="watchdog", data=data))
        current[key] = True
    if current != proj["conditions"]:
        proj["conditions"] = current
        proj["watch_gen"] = int(proj.get("watch_gen") or 0) + 1
    return out


def _save_projector(cfg, proj: dict, before: dict) -> None:
    """Save the state after the appends. An unchanged one only gets a new mtime, which says when
    the stream was last synced."""
    path = _projector_path(cfg)
    if proj == before:
        try:
            os.utime(path)
            return
        except OSError:
            pass
    proj["log_id"] = _last_id(events_path(cfg))
    _atomic_write(path, json.dumps(proj) + "\n")


def _order_events(cfg, now) -> list[dict]:
    """SPEC-0739: late and live orders, also when no runner ticks; a failure breaks no
    follower. A held events lock is raised as `sync` raises it: the next look judges again."""
    try:
        from . import orders                       # lazy: `orders` imports this module
        return orders.raise_due(cfg, now)
    except EventsLocked:
        raise
    except (Exception, SystemExit):                # noqa: BLE001
        logging.getLogger("orders").exception("order lateness failed")
        return []


BEHIND_AFTER_S = 600                               # SPEC-0902
_BEHIND_PATHS = ("src/nightwright/agentic",)


def _behind_look(cfg, now) -> dict | None:
    """SPEC-0902: `{running_sha, head_sha}` while a live, re-executing runner that neither
    drains nor defers runs agentic code that differs from the checkout's HEAD. A diff that fails
    counts as no difference. Never raises."""
    try:
        from . import queue as Q                    # lazy: queue imports a lot
        lease = L.lease_status(cfg, now=now)
        if not lease.get("held") or lease.get("stale") or lease.get("draining"):
            return None
        info = L.read_lease(cfg) or {}
        if info.get("reexec") is not True or info.get("reexec_deferred"):
            return None
        root = Q.code_checkout()
        if root is None:
            return None
        running = info.get("code_sha") or Q._journal_start_sha(cfg, lease.get("pid"))
        head = Q._checkout_head(root) if running else None
        if not head or head == running:
            return None
        key = ("behind", str(root), running, head)
        if key not in Q._CODE_MEMO:
            Q._CODE_MEMO[key] = Q._changed_paths(root, running, head, _BEHIND_PATHS)
        return {"running_sha": running, "head_sha": head} if Q._CODE_MEMO[key] else None
    except Exception:                               # noqa: BLE001 — breaks no follower
        logging.getLogger("conductor").exception("runner_behind check failed")
        return None


def _runner_behind(cfg, proj: dict, now, look: dict | None) -> list[dict]:
    """SPEC-0902: under the lock, raise `runner_behind` once per `running_sha` when `look` has
    held for over `BEHIND_AFTER_S` since it was first seen for that sha."""
    if look is None:
        proj.pop("behind", None)
        return []
    now = now or dt.datetime.now().astimezone()
    seen = proj.get("behind")
    if not isinstance(seen, dict) or seen.get("sha") != look["running_sha"]:
        seen = proj["behind"] = {"sha": look["running_sha"], "since": store.now_iso(now)}
    behind = _age_s(seen.get("since"), now) or 0
    if behind <= BEHIND_AFTER_S or proj.get("behind_reported") == look["running_sha"]:
        return []
    proj["behind_reported"] = look["running_sha"]
    return [_append_locked(cfg, "runner_behind", by="watchdog",
                           data={**look, "behind_s": round(behind)})]


def _runner_may_ping(cfg, proj: dict) -> bool:
    """SPEC-0874: the runner pings only a registered conductor, and while nobody follows only
    once it has read the last ping."""
    from . import conductor_cost as CC
    if not CC.sessions(cfg, "conductor"):
        return False
    if reader_holder(cfg, "conductor") is not None:
        return True
    try:
        last = int(proj.get("last_ping_id") or 0)
    except (TypeError, ValueError):
        last = 0
    return last <= cursor_get(cfg, "conductor")


def sync(cfg, now=None, ping=False, runner=False) -> list[dict]:
    """Project new ledger entries and run the watchdog; exactly once across concurrent
    callers (serialized by `events.lock`). Returns the events appended by this call. The
    watchdog's and the ping's reads happen before the lock is taken (SPEC-0695). Raises
    `EventsLocked` when the lock stays held; nothing is lost, the next sync catches up.
    `runner` (SPEC-0874) is the runner loop's call: what `ping` does, without the pull request
    sweep and with `_runner_may_ping`."""
    ping = ping or runner
    sett = settings(cfg)
    late = _order_events(cfg, now)                 # SPEC-0739: before the events lock
    seen = _load_projector(cfg)
    look = _look(cfg, now, seen)
    behind = _behind_look(cfg, now)
    digest = None
    if ping:
        at_ = now or dt.datetime.now().astimezone()
        if _ping_due(cfg, seen, at_) and (not runner or _runner_may_ping(cfg, seen)):
            digest = ping_digest(cfg, at_)
    with _locked(_lock_path(cfg)):
        proj = _load_projector(cfg)
        before = copy.deepcopy(proj)
        out = _project(cfg, proj, sett)
        out += _watch(cfg, proj, now, seen, look)
        out += _runner_behind(cfg, proj, now, behind)
        if ping:                                  # SPEC-0212: followers, and the runner
            if not runner or _runner_may_ping(cfg, proj):
                out += _ping(cfg, proj, now, digest)
            out += note_conductor_liveness(cfg, proj, now)     # SPEC-0485
        _save_projector(cfg, proj, before)
    if ping:                                      # SPEC-0232: remind outside the events lock
        from . import escalations as ESC
        try:
            ESC.remind_due(cfg, now)
        except Exception:                         # a reminder never breaks the follower
            pass
        ESC.apply_due(cfg, now)                   # SPEC-0766; never raises
        ESC.timeouts_due(cfg, now)                # SPEC-0425; never raises
        try:                                      # SPEC-0424: ask for a relaunch, never kill
            from . import launch as LA
            LA.request_relaunch(cfg, now)
        except Exception:
            pass
        if not runner:                            # it uses the network
            _maybe_sweep_prs(cfg, now)
    return late + out


def _sync_or_wait(cfg) -> bool:
    """A follower's sync: a lock held past the deadline is reported on stderr and tried again on
    the next poll (SPEC-0695)."""
    try:
        sync(cfg, ping=True)
        return True
    except EventsLocked as e:
        from ..render import warn
        warn(f"nw queue events: {e}; retrying")
        return False


def _maybe_sweep_prs(cfg, now=None, budget_s=None) -> list[dict]:
    """SPEC-0283: sweep HANDED_OFF campaigns' PRs at most once per `agentic.pr_sweep.interval_s`
    across all followers (0 disables). The slot is claimed under `pr_sweep.lock` (`last` is
    written there); the sweep itself runs outside it. Returns the sweep's rows, or an `error` row
    for an exception it caught (SPEC-0852; followers ignore it). Never raises."""
    try:
        interval = float(((cfg.get("agentic") or {}).get("pr_sweep") or {}).get("interval_s", 900))
        if interval <= 0:
            return []
        now = now or dt.datetime.now().astimezone()
        path = store.agentic_dir(cfg) / "pr_sweep.json"
        with _locked(store.agentic_dir(cfg) / "pr_sweep.lock"):
            try:
                last = dt.datetime.fromisoformat(json.loads(path.read_text(encoding="utf-8"))["last"])
                if last.tzinfo is None and now.tzinfo is not None:
                    last = last.astimezone()
                if (now - last).total_seconds() < interval:
                    return []
            except (OSError, ValueError, KeyError, TypeError):
                pass                                  # no / unreadable stamp: due
            _atomic_write(path, json.dumps({"last": store.now_iso(now)}) + "\n")
        from . import queue as Q
        budget = {} if budget_s is None else {"budget_s": budget_s}
        return Q.sweep_handed_off(cfg, apply=True, **budget) or []
    except Exception as e:                            # a sweep never breaks the follower
        return [{"campaign": None, "action": "error", "detail": f"{type(e).__name__}: {e}"}]


# ---- cursors and following -----------------------------------------------------------------

def cursor_get(cfg, reader) -> int:
    p = cursors_dir(cfg) / f"{_safe(reader)}.json"
    if p.is_file():
        try:
            return int(json.loads(p.read_text(encoding="utf-8")).get("after", 0))
        except (ValueError, TypeError):
            return 0
    return 0


def cursor_set(cfg, reader, after: int) -> None:
    d = cursors_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    _atomic_write(d / f"{_safe(reader)}.json",
                  json.dumps({"reader": reader, "after": after, "ts": store.now_iso()}) + "\n")


def _cursor_doc(cfg, reader) -> dict:
    p = cursors_dir(cfg) / f"{_safe(reader)}.json"
    if not p.is_file():
        return {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def cursor_pending(cfg, reader) -> int | None:
    """Last wake id printed for this reader and not yet committed (SPEC-0444)."""
    raw = _cursor_doc(cfg, reader).get("pending")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _cursor_lock(cfg, reader):
    d = cursors_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    return _locked(d / f"{_safe(reader)}.cursor.lock")


def _cursor_after(doc) -> int:
    try:
        return int(doc.get("after") or 0)
    except (TypeError, ValueError):
        return 0


def _check_role(cfg, reader) -> None:
    """SPEC-0888: only the role's holder, or a person, writes the conductor's cursor."""
    if reader == "conductor":
        from . import conductor_role as CR
        CR.check(cfg, os.environ, "conductor")


class _RoleLost(Exception):
    pass


def cursor_note_pending(cfg, reader, pending: int) -> None:
    """Record a printed-but-uncommitted wake id. `after` stays where it is.

    A commit that already moved `after` to this id or past it wins: this does not
    put `pending` back, and it does not move `after` backward."""
    with _cursor_lock(cfg, reader):
        _check_role(cfg, reader)
        doc = _cursor_doc(cfg, reader)
        after = _cursor_after(doc)
        if int(pending) <= after:
            return
        doc.update({"reader": reader, "after": after, "pending": int(pending),
                    "ts": store.now_iso()})
        _atomic_write(cursors_dir(cfg) / f"{_safe(reader)}.json", json.dumps(doc) + "\n")


def commit_ack(cfg, reader, ack: int) -> int:
    """Move `after` forward to ``min(ack, last event id)``. Never backward.

    Clears `pending` when that id is at or behind the committed cursor. Does not
    take the reader lock, so a live follower can be acked without exiting
    (SPEC-0481)."""
    with _cursor_lock(cfg, reader):
        _check_role(cfg, reader)
        target = min(int(ack), _last_id(events_path(cfg)))
        doc = _cursor_doc(cfg, reader)
        after = _cursor_after(doc)
        if target > after:
            after = target
        pend = doc.get("pending")
        try:
            if pend is not None and int(pend) <= after:
                doc.pop("pending", None)
        except (TypeError, ValueError):
            doc.pop("pending", None)
        doc.update({"reader": reader, "after": after, "ts": store.now_iso()})
        _atomic_write(cursors_dir(cfg) / f"{_safe(reader)}.json", json.dumps(doc) + "\n")
        return after


# `reader_holder` probes take and drop the lock for microseconds (the TUI, `conduct-status`,
# the dashboard snapshot): a starting follower retries briefly before calling it held.
READER_LOCK_TRIES = 10
READER_LOCK_RETRY_S = 0.02


def _flock_nb_retry(fd) -> bool:
    for attempt in range(READER_LOCK_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if attempt + 1 < READER_LOCK_TRIES:
                time.sleep(READER_LOCK_RETRY_S)
    return False


RESUME_ENV = "NW_FOLLOW_RESUME"       # SPEC-0881: `<reader>:<fd>:<printed id>` over an execv


class Restart(int):
    """`follow`'s result when the caller must re-execute the follower on the new code
    (SPEC-0881): the number of lines printed, the `change`, the last event id printed and the
    reader lock's open descriptor."""

    def __new__(cls, printed, change, printed_through, fd):
        self = super().__new__(cls, printed)
        self.change, self.printed_through, self.fd = change, printed_through, fd
        return self

    def resume_value(self, reader) -> str:
        return f"{reader}:{self.fd}:{self.printed_through}"


def _resumed(value, reader) -> tuple[int | None, int]:
    """`(fd, printed id)` of a `RESUME_ENV` value written for `reader`, else `(None, 0)`."""
    try:
        name, fd, printed = str(value).rsplit(":", 2)       # a reader may hold a `:`
        if name == reader:
            return int(fd), int(printed)
    except ValueError:
        pass
    return None, 0


def _is_file_of(fd, path: Path) -> bool:
    try:
        a, b = os.fstat(fd), os.stat(path)
    except (OSError, OverflowError, ValueError):
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


class _ReaderLock:
    def __init__(self, fd):
        self.fd, self.keep = fd, False      # keep: the descriptor outlives this process image


@contextmanager
def reader_lock(cfg, reader, adopt: int | None = None):
    """Exclusive, non-blocking lock per reader name: one live follower per reader, so one
    conductor (and one steward per project). Raises ValueError naming the holder. A lock busy
    only for a status probe's instant is retried for up to ~0.2 s (SPEC-0401).

    `adopt` (SPEC-0881) is the descriptor a restarted follower inherited: when it is the
    reader's lock file, it is taken over and the lock is never released. Setting `keep` on the
    yielded handle leaves the descriptor open and locked on exit."""
    d = cursors_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{_safe(reader)}.lock"
    if adopt is not None and adopt > 2 and _is_file_of(adopt, path):
        fd = adopt
        os.set_inheritable(fd, False)               # as `os.open` leaves it: not for children
    else:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    if not _flock_nb_retry(fd):                     # on the adopted descriptor: already ours
        os.close(fd)
        holder = (d / f"{_safe(reader)}.pid")
        pid = holder.read_text().strip() if holder.is_file() else "?"
        raise ValueError(f"reader {reader!r} is already followed by pid {pid}")
    handle = _ReaderLock(fd)
    try:
        (d / f"{_safe(reader)}.pid").write_text(str(os.getpid()))
        yield handle
    finally:
        if not handle.keep:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _recorded_pid(pid_file) -> int | None:
    try:
        return int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return None


def reader_holder(cfg, reader) -> int | None:
    """Pid of the live follower for `reader`, or None. A busy lock whose recorded pid is alive
    is that follower's at once; otherwise the holder may be another prober's instant (the TUI,
    `conduct-status`, the dashboard), so the probe retries like `reader_lock` before calling
    it held (SPEC-0401). -1 when held with no readable pid."""
    d = cursors_dir(cfg)
    path = d / f"{_safe(reader)}.lock"
    if not path.exists():
        return None
    pid_file = d / f"{_safe(reader)}.pid"
    fd = os.open(path, os.O_RDWR)
    try:
        for attempt in range(READER_LOCK_TRIES):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pid = _recorded_pid(pid_file)
                if (pid is not None and gate_slots._pid_alive(pid)) \
                        or attempt + 1 == READER_LOCK_TRIES:
                    return -1 if pid is None else pid
                time.sleep(READER_LOCK_RETRY_S)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                return None
        return None                                 # unreachable: the loop always returns
    finally:
        os.close(fd)


def followers(cfg, now=None, *, last_id=None, lag_from_last_id=False) -> list[dict]:
    """One row per reader with a cursor file: kind, live pid (None when its lock is not
    held), cursor, lag (events or inbox messages after the cursor) and cursor age.
    `lag_from_last_id` (SPEC-0401, the dashboard): an events reader's lag is
    `last_id - after` (ids are contiguous; None when `last_id` is None) instead of a
    `read_since` over the log after its cursor."""
    from . import mailbox as M
    now = now or dt.datetime.now().astimezone()
    d = cursors_dir(cfg)
    rows = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or "after" not in rec:     # a cursor always has `after`;
            continue                         # SPEC-0300 digests (legacy path) have none
        reader = rec.get("reader") or p.stem
        try:
            after = int(rec.get("after", 0))
        except (ValueError, TypeError):
            after = 0
        mailbox = reader.startswith("mailbox:")
        if mailbox:
            lag = len(M.read_inbox(cfg, reader[len("mailbox:"):], after))
        elif lag_from_last_id:
            lag = None if last_id is None else max(0, last_id - after)
        else:
            lag = count_since(cfg, after)
        pid = reader_holder(cfg, reader)
        age = _age_s(rec.get("ts"), now)
        rows.append({"reader": reader, "kind": "mailbox" if mailbox else "events",
                     "pid": pid, "held": pid is not None, "after": after,
                     "cursor_ts": rec.get("ts"), "cursor_age_s": None if age is None
                     else int(age), "lag": lag})
    return sorted(rows, key=lambda r: (r["kind"], r["reader"]))


def _limit_words(entry: dict) -> str:
    """SPEC-0902: `claude limit until 05:20: 6 alerts held for 3 campaigns`."""
    until = H._parse_ts(entry.get("until"))
    at = until.astimezone().strftime("%H:%M") if until else "?"
    alerts, cids = entry.get("alerts") or 0, len(entry.get("campaigns") or [])
    return (f"{entry.get('backend')} limit until {at}: {alerts} alert{'s' * (alerts != 1)} held "
            f"for {cids} campaign{'s' * (cids != 1)}")


def summary_line(ev: dict, names=None) -> str:
    """One-line human form (still one line per event, Monitor-friendly). `names` (SPEC-0693) is
    the campaign's names dict, or a function of a campaign id that returns it."""
    return WN.one_line(_summary_text(ev, names))        # SPEC-0876: event text may have breaks


def _summary_text(ev: dict, names) -> str:
    bits = " ".join(f"{k}={v}" for k, v in (ev.get("data") or {}).items()
                    if v not in (None, "", []))
    who = ev.get("campaign") or "-"
    evid = "-" if ev.get("id") is None else ev["id"]
    if ev.get("type") in ("code_changed", "code_reloaded"):
        d = ev.get("data") or {}
        then = "re-arm" if ev["type"] == "code_changed" else "restarted, do not arm another"
        return (f"{ev['type']} {str(d.get('from_sha'))[:7]}..{str(d.get('to_sha'))[:7]} "
                f"skills={','.join(d.get('skills_changed') or []) or '-'}"
                f"{' diff_failed' if d.get('diff_failed') else ''} ({then})")
    if ev.get("type") == "conductor_digest":
        d = ev.get("data") or {}
        limits = "".join(f"; {_limit_words(e)}" for e in d.get("usage_limit") or [])
        if d.get("reconciled"):
            limits = f" reconciled={','.join(d['reconciled'])}{limits}"
        held = " ".join(f"{t}:{n}" for t, n in (d.get("held") or {}).items())
        merged = [(m, WN.resolve(names, m.get("campaign"))) for m in d.get("merged") or []]
        merged = ("; " if names is not None else ",").join(
            WN.plain_name(n) if n else str(m.get("label") or m.get("campaign"))
            for m, n in merged)
        return (f"digest #{d.get('first_id')}..#{d.get('last_id')} held={held or '-'} "
                f"merged={merged or '-'}"
                f"{' ping_items=' + str(len(d['ping_items'])) if d.get('ping_items') else ''}"
                f"{limits}")
    if ev.get("type") == "conductor_unresponsive":
        d = ev.get("data") or {}
        fp = d.get("follower_pid")
        follower = fp if fp is not None else "down"
        state = d.get("state")                       # SPEC-0874; absent in older events
        words = absence_text(state, d.get("since"), d.get("until")) if state else None
        waiting = f" waiting: {waiting_words(d.get('waiting'))}" if state else ""
        if state == "out_of_usage":                  # no "unresponsive", also not as the type
            return f"#{evid} {words}{waiting}"
        head = f"#{evid} conductor_unresponsive" + (f" {words}:" if words else "")
        return (f"{head} unacked_s={d.get('unacked_s')} after={d.get('cursor_after')} "
                f"ping={d.get('ping_id')} follower={follower}{waiting}")
    if ev.get("type") == "conductor_ping":
        d, c = ev.get("data") or {}, (ev.get("data") or {}).get("counts") or {}
        return (f"#{evid} conductor_ping blocked={len(d.get('blocked') or [])} "
                f"parked={c.get('parked', 0)}(undecided {c.get('undecided_parks', 0)}) "
                f"stuck={len(d.get('stuck') or [])} waiting={c.get('waiting', 0)} "
                f"ready_not_admitted={len(d.get('ready_not_admitted') or [])} "
                f"revise_pending={(compact_ping(d).get('revise_pending') or {}).get('count', 0)} "
                f"active={c.get('active', 0)} queued={c.get('queued', 0)}"
                + (f" late_unacted={c['late_unacted']}" if c.get("late_unacted") else ""))
    if found := WN.resolve(names, ev.get("campaign")):
        who = f"{who} ({WN.plain_name(found)})"
    return f"#{evid} {ev['type']} {who} {bits}".strip()


def code_changed_line(reader, change: dict, *, as_json=True, etype="code_changed") -> str:
    """The synthetic `code_changed` line a follower prints before exiting (SPEC-0231). Not an
    event of the stream: `id` is null, nothing is appended to events.jsonl. `etype`
    `code_reloaded` (SPEC-0792) is the same line for a follower that restarts itself."""
    data = {"reader": reader, **change}
    validate(etype, data)
    ev = {"schema": SCHEMA, "id": None, "ts": store.now_iso(), "type": etype,
          "campaign": None, "spec_id": None, "project": None, "by": "follower", "data": data}
    return (json.dumps(ev, ensure_ascii=False) if as_json else summary_line(ev)) + "\n"


def _parent_gone(parent_pid) -> bool:
    return os.getppid() != parent_pid


def _sleep_while_parent(seconds, parent_pid) -> bool:
    """Sleep up to `seconds`. Return True if the parent pid changed."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if _parent_gone(parent_pid):
            return True
        time.sleep(min(0.2, end - time.monotonic()))
    return _parent_gone(parent_pid)


def follow(cfg, reader, *, as_json=True, poll_s=None, types=None, out=None, max_events=None,
           stop=None, from_start=False, code_root=CW.AUTO, code_check_s=None, quiet=False,
           now=None, ack=None, uncommitted=False, replay_s=0, accept=None,
           preflight=None) -> int:
    """Stream events after the reader's cursor forever: sync, print, advance cursor, sleep.
    Holds the reader lock for its lifetime. Returns the number of lines printed. When nightwright's
    code changes (SPEC-0231) it prints one `code_changed` line and returns; `code_root=None`
    turns that watch off. `accept` (SPEC-0863) picks the events of the reader's scope; the
    cursor moves past the others. Without it: every event but `steward_mail`.

    Quiet mode (SPEC-0300; off unless `quiet=True`: `nw queue events --follow` resolves it from
    `agentic.conductor.quiet` for the reader, see `quiet.enabled_for`): events `quiet.classify` holds go into the reader's pending digest instead of
    being printed, and one `conductor_digest` line is printed when the oldest held event is
    older than `digest_interval_s`. A hold saves the digest *before* the cursor advances
    (`Digest.add` ignores a re-read); a due digest is cleared and saved before it is printed,
    or only cleared when it holds nothing but empty pings (`Digest.worth_printing`, SPEC-0317).
    `printed` and `max_events` count delivered lines only. `now` is a clock callable.

    SPEC-0444 / SPEC-0481: `ack` commits the cursor forward (never past the last event,
    never backward) before the loop. `uncommitted` prints each wake line once and does not
    move `after`. It records `pending` and keeps looping, so a park does not end the process
    or drop the reader lock. A later process reprints from `after` until `ack` passes those
    ids. `replay_s` sleeps once before that reprint. This process does not print an id it
    has already printed. The follower still returns on a code change, when its parent pid
    changes, when `stop` asks, and when `max_events` is reached. The reader lock drops then.

    With a `preflight` (SPEC-0881), a code change that is safe to take over prints
    `code_reloaded` instead of `code_changed` and returns a `Restart`; the reader lock stays
    held, and the caller re-executes the follower with `RESUME_ENV` set to
    `Restart.resume_value(reader)`."""
    from . import quiet as QT
    out = out or sys.stdout
    poll = float(poll_s if poll_s is not None else settings(cfg)["poll_s"])
    clock = now or (lambda: dt.datetime.now().astimezone())
    interval = QT.settings(cfg)["digest_interval_s"]
    printed = 0
    # before any child process starts: none may inherit it
    adopt, resumed_through = _resumed(os.environ.pop(RESUME_ENV, ""), reader)
    with reader_lock(cfg, reader, adopt=adopt) as lock:
        role = None
        if reader == "conductor":       # SPEC-0888: claimed only once the lock is ours
            from . import conductor_role as CR
            try:
                role = CR.watch(cfg, os.environ, claim=True)
            except CR.Refused:
                if adopt is None:
                    raise
                out.write(CR.lost_line(CR.read(cfg), as_json=as_json))  # restarted too late
                out.flush()
                return 0

        def role_lost() -> bool:
            """Print the `role_lost` line when the role moved since this follower started."""
            rec = role.lost() if role is not None else None
            if rec is None:
                return False
            out.write(CR.lost_line(rec, as_json=as_json))
            out.flush()
            return True

        def advance(ev_id):
            """`cursor_set`, refused inside the cursor lock once the role moved."""
            with _cursor_lock(cfg, reader):
                if role is not None and role.lost() is not None:
                    raise _RoleLost
                cursor_set(cfg, reader, ev_id)

        try:    # SPEC-0299: learn which Claude Code session this reader belongs to
            from . import conductor_cost
            extra = None
            pid = os.environ.get("CLAUDE_PID") or ""
            if reader == "conductor" and pid.isdigit():     # SPEC-0881: the wake needs it
                extra = {"claude_pid": int(pid),
                         "claude_start_ticks": conductor_cost._start_ticks(int(pid))}
            conductor_cost.record_session(cfg, reader, refresh=extra is not None, extra=extra)
        except Exception:
            pass
        try:    # SPEC-0361: remember the herdr pane this reader lives in (env only)
            from . import conductor_cost
            if conductor_cost.record_herdr_pane(cfg, reader) is None and reader == "conductor":
                # SPEC-0881: never type into the pane of an earlier conductor
                conductor_cost.forget_herdr_pane(cfg, reader)
        except Exception:
            pass
        watcher = CW.Watcher(CW.code_checkout() if code_root is CW.AUTO else code_root,
                             settings(cfg)["code_check_s"] if code_check_s is None
                             else code_check_s)
        _sync_or_wait(cfg)
        if not (cursors_dir(cfg) / f"{_safe(reader)}.json").is_file() and not from_start:
            # a brand-new reader starts at "now": history is for `nw queue events`, not alerts
            try:
                advance(_last_id(events_path(cfg)))
            except _RoleLost:
                role_lost()
                return printed
        replay = False
        # one Digest for the whole run: a failed save (full or read-only disk) then keeps the
        # state in memory, so no hold is lost and no wake or digest line repeats on a re-read
        digest = QT.Digest.load(cfg, reader) if quiet else None
        # a restarted follower (SPEC-0881) is the same watch: its digest is not a replay's
        if quiet and adopt is None and cursor_get(cfg, reader) == 0:
            # SPEC-0324: a replay (`--from-start`, or a corrupt cursor) re-reads events the
            # digest has already seen or printed; start it fresh so no hold is dropped. A
            # digest that never printed (`last_printed_last_id` 0) is a crash-recovery one,
            # and `Digest.add` dedups its re-reads.
            if digest.last_printed_last_id > 0:
                digest.reset()
                digest.save()
                replay = True
        if ack is not None:
            commit_ack(cfg, reader, ack)
        parent_pid = os.getppid()
        namer = None if as_json else WN.Cached(cfg)
        slept_replay = False
        # ids this follower has already printed, also before a restart (SPEC-0481, SPEC-0881)
        printed_through = resumed_through

        def pass_over(ev_id):
            """Move the cursor past a held or filtered event. In uncommitted mode only while no
            printed id is above the cursor (printed in any poll, or before a restart): the
            write would drop `pending` and pass an unacked wake (SPEC-0881)."""
            if not uncommitted:
                advance(ev_id)
                return
            with _cursor_lock(cfg, reader):
                if role is not None and role.lost() is not None:
                    raise _RoleLost
                doc = _cursor_doc(cfg, reader)
                committed = _cursor_after(doc)
                try:
                    pending = int(doc.get("pending") or 0)
                except (TypeError, ValueError):
                    pending = 0
                if ev_id > committed and max(printed_through, pending) <= committed:
                    cursor_set(cfg, reader, ev_id)

        own_session = role and CR.session_of(os.environ)[0]
        try:
            while True:
                if _parent_gone(parent_pid):
                    return printed
                _sync_or_wait(cfg)
                if role_lost():
                    return printed
                if namer is not None:
                    namer.clear()
                after = cursor_get(cfg, reader)
                ctx = QT.Ctx(cfg, reader, now=clock(), digest=digest) if quiet else None
                if quiet:
                    digest.retry_save()
                last_wake = None
                for ev in read_since(cfg, after, types=types):
                    if (role is not None and ev["type"] == CR.EVENT
                            and (ev.get("data") or {}).get("session_id") == own_session):
                        pass_over(ev["id"])     # SPEC-0888: no wake for its own take
                        continue
                    if not (accept(ev) if accept is not None else not steward_mail(ev)):
                        pass_over(ev["id"])
                        continue
                    if resumed_through and ev["id"] <= resumed_through:
                        continue        # printed before the restart: neither printed nor held again
                    if quiet and QT.classify(cfg, ev, ctx) == "hold":
                        if ctx.digest.add(ev, ctx):
                            # recorded before the save: a crash in between re-reads the event and
                            # records it again (at-least-once) rather than losing the hold
                            QT.record_delivery(cfg, reader, ev, "hold")
                            if ev["type"] == "runner_draining":
                                ctx.digest.track_drain(cfg, ev, ctx.lease, ctx.now if replay else None)
                            elif ev["type"] in ("campaign_silent", "state_stuck"):
                                ctx.digest.track_watch(cfg, ev, ctx.now if replay else None,
                                                       QT.limit_alert(ev, ctx))
                            ctx.digest.save()
                        pass_over(ev["id"])
                        continue
                    if uncommitted and printed_through and ev["id"] <= printed_through:
                        continue
                    if uncommitted and not slept_replay:
                        pend = cursor_pending(cfg, reader)
                        if pend is not None and ev["id"] <= pend and replay_s:
                            if _sleep_while_parent(replay_s, parent_pid):
                                return printed
                        slept_replay = True
                    if role_lost():
                        return printed
                    out.write((json.dumps(ev, ensure_ascii=False) if as_json else summary_line(ev, namer))
                              + "\n")
                    out.flush()
                    if quiet:
                        QT.record_delivery(cfg, reader, ev, "wake")
                        if ev["type"] == "conductor_ping":
                            ctx.digest.note_ping_wake(ev, ctx)
                            ctx.digest.save()
                    if uncommitted:
                        last_wake = ev["id"]
                        printed_through = max(printed_through, ev["id"])
                        printed += 1
                        if max_events and printed >= max_events:
                            cursor_note_pending(cfg, reader, last_wake)
                            return printed
                        continue
                    advance(ev["id"])
                    printed_through = max(printed_through, ev["id"])
                    printed += 1
                    if max_events and printed >= max_events:
                        return printed
                if last_wake is not None:
                    cursor_note_pending(cfg, reader, last_wake)
                replay = False
                if role_lost():         # the digest is the new holder's: nothing is drained
                    return printed
                for ev in (ctx.digest.drain_wakes(ctx) + ctx.digest.watch_wakes(ctx) if quiet
                           else ()):
                    # a held drain or silent/stuck campaign that outlived its window; the digest is
                    # saved before the print
                    out.write((json.dumps(ev, ensure_ascii=False) if as_json else summary_line(ev, namer))
                              + "\n")
                    out.flush()
                    QT.record_delivery(cfg, reader, ev, "wake")
                    printed += 1
                    if max_events and printed >= max_events:
                        return printed
                if quiet and ctx.digest.due(clock(), interval):
                    if not ctx.digest.worth_printing:
                        # SPEC-0317: only empty pings were held: no line, no delivery record
                        ctx.digest.clear(keep_limits=True)
                        ctx.digest.save()
                    else:
                        line = ctx.digest.line(as_json=as_json, names=namer, cfg=cfg)
                        ctx.digest.clear()
                        ctx.digest.save()
                        out.write(line)
                        out.flush()
                        QT.record_delivery(cfg, reader, {"id": None, "type": "conductor_digest",
                                                         "campaign": None}, "digest")
                        printed += 1
                        if max_events and printed >= max_events:
                            return printed
                change = watcher.poll(time.monotonic())
                if change:
                    restart = CW.safe_to_restart(change, reader, preflight)
                    etype = "code_reloaded" if restart else "code_changed"
                    # SPEC-0902: a reload that changes no skill asks nothing of the conductor
                    silent = bool(restart and quiet and reader == "conductor"
                                  and not change.get("skills_changed")
                                  and not change.get("diff_failed"))
                    if not silent:
                        out.write(code_changed_line(reader, change, as_json=as_json, etype=etype))
                        out.flush()
                    if quiet:
                        QT.record_delivery(cfg, reader, {"id": None, "type": etype,
                                                         "campaign": None},
                                           "hold" if silent else "wake")
                    if not restart:
                        return printed
                    lock.keep = True
                    return Restart(printed, change, printed_through, lock.fd)
                if stop is not None and stop():
                    return printed
                if _sleep_while_parent(poll, parent_pid):
                    return printed
        except (_RoleLost, ValueError):     # ValueError: `cursor_note_pending` refused
            if role_lost():
                return printed
            raise


def watch(cfg, accept, *, since=None, from_start=False, as_json=True, poll_s=None, types=None,
          out=None, max_events=None, stop=None, code_root=CW.AUTO, code_check_s=None) -> int:
    """SPEC-0863: stream the events `accept` picks, from now, after `since` or from the start.
    Unlike `follow` it has no reader: no cursor, lock, quiet digest or session registration, so
    any number run beside each other. Returns the number of lines printed; ends after the
    `code_changed` line, when the parent process goes, when `stop` asks or at `max_events`."""
    out = out or sys.stdout
    poll = float(poll_s if poll_s is not None else settings(cfg)["poll_s"])
    watcher = CW.Watcher(CW.code_checkout() if code_root is CW.AUTO else code_root,
                         settings(cfg)["code_check_s"] if code_check_s is None else code_check_s)
    parent_pid = os.getppid()
    _sync_or_wait(cfg)
    after = since if since is not None else 0 if from_start else _last_id(events_path(cfg))
    namer = None if as_json else WN.Cached(cfg)
    printed = 0
    while True:
        if _parent_gone(parent_pid):
            return printed
        _sync_or_wait(cfg)
        if namer is not None:
            namer.clear()
        for ev in read_since(cfg, after, types=types):
            after = ev["id"]
            if not accept(ev):
                continue
            out.write((json.dumps(ev, ensure_ascii=False) if as_json else summary_line(ev, namer))
                      + "\n")
            out.flush()
            printed += 1
            if max_events and printed >= max_events:
                return printed
        change = watcher.poll(time.monotonic())
        if change:
            out.write(code_changed_line(None, change, as_json=as_json))
            out.flush()
            return printed
        if stop is not None and stop():
            return printed
        if _sleep_while_parent(poll, parent_pid):
            return printed
