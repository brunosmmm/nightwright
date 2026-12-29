"""SPEC-0893: how much of each usage limit is used.

Claude's stream says it in `rate_limit_event` lines. `<agentic>/usage-levels.json` (`nw.usage.v1`,
written under `usage-levels.lock`) keeps the latest level per `backend:window`, the points of the
last 24 hours for the pace, and the read offset of each followed stream. Only reads streams nw
already has: no model call or request is made. Reading never fails a run or a tick; a failure is
journalled. Nothing here holds or changes a run."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import math
import os
from pathlib import Path

from ..export import _atomic_write
from . import store

SCHEMA = "nw.usage.v1"
WINDOWS = ("five_hour", "seven_day")            # the order they are shown in
LIMIT_NAMES = {"five_hour": "5-hour limit", "seven_day": "weekly limit"}
OLD_S = 3600                    # a report older than this says `as of`
KEEP_S = 24 * 3600              # how long the pace points are kept
POINT_S = 60                    # one point per this long
PACE = {"five_hour": (30 * 60, 10 * 60),        # (look back, shortest span)
        "seven_day": (24 * 3600, 2 * 3600)}
ADVICE_LEAD_S = 10 * 60         # reached this long before the reset, more slots do not help
_EVENT = b'"rate_limit_event"'


def levels_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "usage-levels.json"


@contextlib.contextmanager
def _lock(cfg):
    path = store.agentic_dir(cfg) / "usage-levels.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                            # drops the flock


def load(cfg) -> dict:
    """`{schema, levels, offsets}`; empty when the file is missing or unreadable."""
    try:
        doc = json.loads(levels_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    doc = doc if isinstance(doc, dict) else {}
    return {"schema": SCHEMA,
            "levels": doc["levels"] if isinstance(doc.get("levels"), dict) else {},
            "offsets": doc["offsets"] if isinstance(doc.get("offsets"), dict) else {}}


def _journal(cfg, error: Exception) -> None:
    try:
        from .queue import journal              # late: it imports the runner
        journal(cfg, "usage_levels_failed", error=f"{type(error).__name__}: {error}"[:500])
    except Exception:                           # noqa: BLE001 - nothing left to report it to
        pass


# ---- reading a stream -------------------------------------------------------------------------

def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _when(value) -> float | None:
    """`written_at` as an epoch, None when it is missing or unreadable."""
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError, OSError):
            return None
    return _number(value)


def parse_line(line: bytes, mtime: float) -> list[dict]:
    """The reports of one stream line, `[]` for any other line or a bad one. `mtime` stands in
    for a missing `written_at`."""
    if _EVENT not in line:
        return []
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return []
    if not isinstance(row, dict) or row.get("type") != "rate_limit_event":
        return []
    info = row.get("rate_limit_info")
    if not isinstance(info, dict):
        return []
    windows = info.get("unifiedWindows")
    if not isinstance(windows, dict):
        name = info.get("rateLimitType")
        windows = {name: info} if isinstance(name, str) else {}
    at = _when(row.get("written_at"))
    over = info.get("isUsingOverage") is True \
        or str(info.get("overageStatus") or "").startswith("allowed")
    out = []
    for name in WINDOWS:
        window = windows.get(name)
        if not isinstance(window, dict):
            continue
        status = window.get("status")
        used, reset = _number(window.get("utilization")), _number(window.get("resetsAt"))
        percent = 100.0 if status == "rejected" else \
            None if used is None or used < 0 else round(used * 100, 2)
        if percent is None or reset is None or not 0 < reset < 1e11:
            continue
        out.append({"window": name, "percent": percent, "reset_at": reset, "status": status,
                    "at": mtime if at is None else at, "overage": over})
    return out


def _apply(levels: dict, backend: str, report: dict) -> None:
    """Keep `report`: the newest one wins, a new reset time starts a new window."""
    key = f"{backend}:{report['window']}"
    old, at = levels.get(key), report["at"]
    latest = {"percent": report["percent"], "status": report["status"], "reported_at": at,
              "overage": report["overage"]}
    if old is None or old.get("reset_at") != report["reset_at"]:
        if old is not None and at < old.get("reported_at", 0):
            return                              # an older window, read late
        levels[key] = {**latest, "reset_at": report["reset_at"], "first_at": at,
                       "points": [[at, report["percent"]]]}
        return
    rec = dict(old)
    if at >= rec["reported_at"]:
        rec.update(latest)
    rec["first_at"] = min(rec["first_at"], at)
    points = {int(t // POINT_S): [t, p] for t, p in rec["points"]}
    slot = int(at // POINT_S)
    if slot not in points or at >= points[slot][0]:
        points[slot] = [at, report["percent"]]
    floor = rec["reported_at"] - KEEP_S
    rec["points"] = sorted(p for p in points.values() if p[0] >= floor)
    levels[key] = rec


def _backend(run_dir: Path) -> str:
    """The backend the run was launched on, as `run.json` names it."""
    try:
        doc = json.loads((run_dir / "request.json").read_text(encoding="utf-8"))
        return str(doc.get("backend") or doc.get("runner")
                   or ("pi" if doc.get("pi_provider") else "claude"))
    except (OSError, ValueError, AttributeError):
        return "claude"


def _read(levels: dict, run_dir: Path, offset: int = 0, *, whole: bool = False) -> int:
    """Apply the reports of `run_dir`'s stream after `offset`; the offset after the last complete
    line. `whole` reads a finished stream, its last line also when no newline ends it."""
    try:
        with open(run_dir / "stream.jsonl", "rb") as f:
            st = os.fstat(f.fileno())
            if st.st_size < offset:             # rewritten: from the start again
                offset = 0
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return offset
    end = len(data) if whole else data.rfind(b"\n") + 1
    backend = None
    for line in data[:end].split(b"\n"):
        for report in parse_line(line, st.st_mtime):
            backend = backend or _backend(run_dir)
            _apply(levels, backend, report)
    return offset + end


def _save(cfg, doc: dict, before: str) -> None:
    text = json.dumps(doc, sort_keys=True)
    if text != before:
        _atomic_write(levels_path(cfg), text, encoding="utf-8")


def note_run(cfg, run_dir) -> None:
    """Read a finished run's stream. Never raises."""
    try:
        run_dir = Path(run_dir)
        if not (run_dir / "stream.jsonl").is_file():
            return
        with _lock(cfg):
            doc = load(cfg)
            before = json.dumps(doc, sort_keys=True)
            _read(doc["levels"], run_dir, whole=True)
            _save(cfg, doc, before)
    except Exception as e:                      # noqa: BLE001 - never fails a run
        _journal(cfg, e)


def follow(cfg, run_dirs) -> None:
    """Read what the live runs in `run_dirs` added since the last call. The offsets of runs no
    longer listed are dropped. Never raises; a stream that fails does not stop the others."""
    try:
        run_dirs = [Path(d) for d in run_dirs]
        if not run_dirs and not levels_path(cfg).exists():
            return
        with _lock(cfg):
            doc = load(cfg)
            before = json.dumps(doc, sort_keys=True)
            old, offsets = doc["offsets"], {}
            for run_dir in run_dirs:
                key = str(run_dir)
                offset = old.get(key)
                offset = offset if isinstance(offset, int) and offset >= 0 else 0
                try:
                    offset = _read(doc["levels"], run_dir, offset)
                except Exception as e:          # noqa: BLE001
                    _journal(cfg, e)
                if offset:
                    offsets[key] = offset
            doc["offsets"] = offsets
            _save(cfg, doc, before)
    except Exception as e:                      # noqa: BLE001 - never fails a tick
        _journal(cfg, e)


# ---- showing it -------------------------------------------------------------------------------

def records(cfg) -> list[tuple[str, str, dict]]:
    """`(backend, window, record)` of every kept level, 5-hour before weekly; a record that
    cannot be read, or holds a number no date can be made of, is skipped."""
    out = []
    for key, rec in load(cfg)["levels"].items():
        backend, _, window = key.rpartition(":")
        if window in WINDOWS and backend and isinstance(rec, dict) \
                and all((n := _number(rec.get(k))) is not None and 0 <= n < 1e11
                        for k in ("percent", "reset_at", "reported_at", "first_at")):
            out.append((backend, window, rec))
    return sorted(out, key=lambda r: (WINDOWS.index(r[1]), r[0]))


def _clock(at: dt.datetime) -> str:
    return f"{at.hour % 12 or 12}:{at.minute:02d} {'pm' if at.hour >= 12 else 'am'}"


def _day_clock(at: dt.datetime) -> str:
    return f"{at:%b} {at.day}, {_clock(at)}"


def _reached(window: str, rec: dict, now_e: float) -> float | None:
    """The epoch the limit is reached at the pace of the recent points; None with too few points
    or no rise."""
    back, span = PACE[window]
    points = [p for p in rec.get("points") or [] if p[0] >= now_e - back]
    if len(points) < 2:
        return None
    (t0, p0), (t1, p1) = points[0], points[-1]
    if t1 - t0 < span or p1 <= p0:
        return None
    return t1 + max(0.0, 100 - p1) * (t1 - t0) / (p1 - p0)


def view(cfg, now=None) -> list[dict]:
    """The levels whose window has not reset, with their words, in the configured time zone."""
    now = (now or dt.datetime.now().astimezone()).astimezone(cfg.get("_tz"))
    now_e, out = now.timestamp(), []

    def local(epoch):
        return dt.datetime.fromtimestamp(epoch, now.tzinfo)

    for backend, window, rec in records(cfg):
        if rec["reset_at"] <= now_e:
            continue
        percent, reset = int(rec["percent"]), local(rec["reset_at"])
        reported = local(rec["reported_at"])
        resets = _clock(reset) if window == "five_hour" else _day_clock(reset)
        as_of = None
        if now_e - rec["reported_at"] > OLD_S:
            as_of = "as of " + (_clock(reported) if reported.date() == now.date()
                                else _day_clock(reported))
        limit = LIMIT_NAMES[window]
        text = f"{backend.capitalize()} {percent} percent of the {limit}, resets {resets}"
        pace, advice, reached_at = None, None, None
        if rec["percent"] >= 100:
            pace = "Limit reached"
        elif (reached := _reached(window, rec, now_e)) is not None:
            if reached >= rec["reset_at"]:
                pace = "At this pace not reached before the reset"
            else:
                reached_at = local(reached)
                day = reached_at.date() == now.date() or window == "five_hour"
                pace = f"At this pace reached at " \
                       f"{_clock(reached_at) if day else _day_clock(reached_at)}"
                if rec["reset_at"] - reached >= ADVICE_LEAD_S and not rec.get("overage"):
                    advice = (f"More slots would not get more done: at this pace the {limit} "
                              f"is reached before it resets.")
        out.append({
            "backend": backend, "window": window, "percent": percent,
            "reset_at": reset.isoformat(timespec="seconds"),
            "reported_at": reported.isoformat(timespec="seconds"),
            "reached_at": reached_at and reached_at.isoformat(timespec="seconds"),
            "text": text + (f", {as_of}" if as_of else ""), "pace": pace, "advice": advice,
            # the dashboard's status strip
            "short": f"{percent}% of 5-hour, resets {resets}" if window == "five_hour"
                     else f"week {percent}%",
            "as_of": as_of})
    return out


def listing(cfg, now=None) -> list[dict]:
    """`view` for the queue's listing: never raises, as much else is built from that payload."""
    try:
        return view(cfg, now)
    except Exception as e:                      # noqa: BLE001
        _journal(cfg, e)
        return []


def signature(cfg, now=None) -> tuple:
    """The part of `snapshot.watermark()` for this section: the file, and the words, which move
    when a report grows old or a reset passes."""
    try:
        st = levels_path(cfg).stat()
    except OSError:
        return ()
    try:
        words = tuple((e["text"], e["pace"], e["advice"]) for e in view(cfg, now))
    except Exception:                           # noqa: BLE001 - the build reports it
        words = None
    return st.st_size, st.st_mtime_ns, words
