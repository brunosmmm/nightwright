"""SPEC-0893 / SPEC-0899: how much of each usage limit is used.

Claude's stream says it in `rate_limit_event` lines; the Cursor and Pi wrappers copy what their
SDK tells them into `provider_limits` lines. `<agentic>/usage-levels.json` (`nw.usage.v1`,
written under `usage-levels.lock`) keeps the latest level per `backend:window`, the points of the
last 24 hours for the pace, and the read offset of each followed stream. Only reads streams nw
already has: no model call or request is made. Reading never fails a run or a tick; a failure is
journalled. Nothing here holds or changes a run; `usage_forecast` (SPEC-0900) reads the levels to
do that, and keeps its `holds` and `rates` in the same file."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import math
import os
import re
from pathlib import Path

from ..export import _atomic_write
from . import store

SCHEMA = "nw.usage.v1"
WINDOWS = ("five_hour", "seven_day")            # the windows Claude reports
LIMIT_NAMES = {"five_hour": "5-hour limit", "seven_day": "weekly limit", "rate_limit": "rate limit",
               "primary": "primary limit", "secondary": "secondary limit"}
MINUTES = {"five_hour": 300, "seven_day": 10080}
BACKENDS = ("claude", "cursor", "pi/chatgpt", "pi/claude")          # the order they are shown in
LABELS = {"claude": "Claude", "cursor": "Cursor", "pi/chatgpt": "Pi (ChatGPT)",
          "pi/claude": "Pi (Claude)"}
OLD_S = 3600                    # a report older than this says `as of`
KEEP_S = 24 * 3600              # how long the pace points are kept
POINT_S = 60                    # one point per this long
PACE = {"five_hour": (30 * 60, 10 * 60),        # (look back, shortest span)
        "seven_day": (24 * 3600, 2 * 3600)}
ADVICE_LEAD_S = 10 * 60         # reached this long before the reset, more slots do not help
SHORT_RESET_S = 5 * 60          # a Cursor reset sooner than this is a per-minute limit
SAME_RESET_S = 120              # a computed reset this near the stored one is the same window
_EVENT = b'"rate_limit_event"'
_PROVIDER = b'"provider_limits"'


def _minutes(window: str) -> int | None:
    """The window's length, None when it is unknown."""
    if window in MINUTES:
        return MINUTES[window]
    m = re.fullmatch(r"([1-9][0-9]{0,8})m", window)
    return int(m[1]) if m else None


def limit_name(window: str) -> str:
    if window in LIMIT_NAMES:
        return LIMIT_NAMES[window]
    n = _minutes(window)
    return f"{n // 60}-hour limit" if n % 60 == 0 else f"{n}-minute limit"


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
    """`{schema, levels, offsets, holds, rates}`; empty when the file is missing or unreadable."""
    try:
        doc = json.loads(levels_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    doc = doc if isinstance(doc, dict) else {}
    return {"schema": SCHEMA,
            "levels": doc["levels"] if isinstance(doc.get("levels"), dict) else {},
            "offsets": doc["offsets"] if isinstance(doc.get("offsets"), dict) else {},
            "holds": doc["holds"] if isinstance(doc.get("holds"), list) else [],
            "rates": doc["rates"] if isinstance(doc.get("rates"), dict) else {}}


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


def _reported(value) -> float | None:
    """A provider's number, as a number or as text; None when it is not one or is negative."""
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    n = _number(value)
    return None if n is None or n < 0 else n


def _epoch(value) -> float | None:
    n = _reported(value)
    return n if n is not None and 0 < n < 1e11 else None


def _report(backend: str, window: str, percent, reset, at: float, *, computed=False,
            status=None, overage=False) -> list[dict]:
    """One provider report, `[]` when it has neither a percent nor a reset time."""
    if percent is not None:
        percent = round(percent, 2) if math.isfinite(percent) and 0 <= percent < 1e11 else None
    if reset is not None and not 0 < reset < 1e11:
        reset = None
    if percent is None and reset is None:
        return []
    return [{"backend": backend, "window": window, "percent": percent, "reset_at": reset,
             "computed": computed and reset is not None, "status": status, "at": at,
             "overage": overage}]


def _pi_claude(headers: dict, at: float) -> list[dict]:
    prefix, out = "anthropic-ratelimit-unified-", []
    over = str(headers.get(prefix + "overage-status") or "").startswith("allowed")
    for short, window in (("5h", "five_hour"), ("7d", "seven_day")):
        status = headers.get(f"{prefix}{short}-status")
        used = _reported(headers.get(f"{prefix}{short}-utilization"))
        percent = 100.0 if status == "rejected" else None if used is None else used * 100
        out += _report("pi/claude", window, percent, _epoch(headers.get(f"{prefix}{short}-reset")),
                       at, status=status, overage=over)
    return out


def _codex(slot: str, fields: dict, at: float) -> list[dict]:
    """`fields` are one of Codex's two windows, keyed as its stream event keys them."""
    minutes = _reported(fields.get("window_minutes"))
    n = int(minutes) if minutes is not None and 1 <= minutes < 1e9 else None
    window = slot if n is None else next((w for w, m in MINUTES.items() if m == n), f"{n}m")
    reset, computed = _epoch(fields.get("reset_at")), False
    if reset is None and (after := _reported(fields.get("reset_after_seconds"))) is not None:
        reset, computed = at + after, True
    return _report("pi/chatgpt", window, _reported(fields.get("used_percent")), reset, at,
                   computed=computed)


def _cursor(error: dict, at: float) -> list[dict]:
    limit, left = _reported(error.get("limit")), _reported(error.get("remaining"))
    percent = (limit - left) / limit * 100 if limit and left is not None else None
    reset, computed = _epoch(error.get("reset")), False
    after = error.get("retry_after")
    if isinstance(after, str):                  # the SDK's duration text: "3600s"
        after = after.strip().removesuffix("s")
    if reset is None and (after := _reported(after)) is not None:
        reset, computed = at + after, True
    if reset is not None and reset - at < SHORT_RESET_S:
        return []
    return _report("cursor", "rate_limit", percent, reset, at, computed=computed)


def _provider(row: dict, at: float) -> list[dict]:
    """A `provider_limits` line. The backend comes from what was reported; `x-ratelimit-*` and
    `retry-after` headers give no level."""
    if row.get("backend") == "cursor":
        error = row.get("error")
        return _cursor(error, at) if isinstance(error, dict) else []
    if row.get("backend") != "pi":
        return []
    out = []
    headers, event = row.get("headers"), row.get("event")
    if isinstance(headers, dict):
        headers = {str(k).lower(): v for k, v in headers.items()}
        out += _pi_claude(headers, at)
        for slot in ("primary", "secondary"):
            out += _codex(slot, {name.replace("-", "_"): headers.get(f"x-codex-{slot}-{name}")
                                 for name in ("used-percent", "window-minutes", "reset-at",
                                              "reset-after-seconds")}, at)
    if isinstance(event, dict):
        for slot in ("primary", "secondary"):
            if isinstance(event.get(slot), dict):
                out += _codex(slot, event[slot], at)
    return out


def parse_line(line: bytes, mtime: float) -> list[dict]:
    """The reports of one stream line, `[]` for any other line or a bad one. `mtime` stands in
    for a missing `written_at`. A report without a `backend` is the run's own."""
    if _EVENT not in line and _PROVIDER not in line:
        return []
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return []
    if not isinstance(row, dict):
        return []
    at = _when(row.get("written_at"))
    if row.get("type") == "provider_limits":
        return _provider(row, mtime if at is None else at)
    if row.get("type") != "rate_limit_event":
        return []
    info = row.get("rate_limit_info")
    if not isinstance(info, dict):
        return []
    windows = info.get("unifiedWindows")
    if not isinstance(windows, dict):
        name = info.get("rateLimitType")
        windows = {name: info} if isinstance(name, str) else {}
    over = info.get("isUsingOverage") is True \
        or str(info.get("overageStatus") or "").startswith("allowed")
    out, when = [], mtime if at is None else at
    missing = [name for name in WINDOWS if name not in windows] \
        if windows is info.get("unifiedWindows") else []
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
                    "at": when, "overage": over})
    if out:                                     # SPEC-0911: a report names every running window
        out += [{"window": name, "gone": True, "at": when} for name in missing]
    return out


def _gone(rec: dict) -> bool:
    """A later report no longer named this window (SPEC-0911): its level is out of date."""
    gone = _number(rec.get("gone_at"))
    return gone is not None and gone > (_number(rec.get("reported_at")) or 0)


def _apply(levels: dict, backend: str, report: dict) -> dict | None:
    """Keep `report`: the newest one wins, a new reset time starts a new window. A level without
    a reset time starts again after `KEEP_S` without a report. Returns the record of the window
    it took the place of."""
    key = f"{backend}:{report['window']}"
    old, at = levels.get(key), report["at"]
    if report.get("gone"):                      # SPEC-0911: kept, but not current from `at` on
        if old is not None and at > old.get("reported_at", 0):
            levels[key] = {**old, "gone_at": max(at, old.get("gone_at") or 0)}
        return
    reset = report["reset_at"]
    percent = report["percent"]
    latest = {"percent": percent, "status": report["status"], "reported_at": at,
              "overage": report["overage"]}
    if old is not None and report.get("computed") and _number(old.get("reset_at")) is not None \
            and abs(old["reset_at"] - reset) <= SAME_RESET_S:
        reset = old["reset_at"]
    if old is None or old.get("reset_at") != reset or (_gone(old) and at > old["gone_at"]) \
            or (reset is None and at - old.get("reported_at", 0) >= KEEP_S):
        if old is not None and at < old.get("reported_at", 0):
            return                              # an older window, read late
        levels[key] = {**latest, "reset_at": reset, "first_at": at, "first_percent": percent,
                       "points": [] if percent is None else [[at, percent]]}
        if old is not None and _gone(old):      # a report from before it was gone, read late
            levels[key]["gone_at"] = old["gone_at"]
        return old
    if reset is None and old.get("reported_at", 0) - at >= KEEP_S:
        return                                  # a run of the level before this one, read late
    rec = dict(old)
    if at >= rec["reported_at"]:
        rec.update(latest)
    if reset is not None:                       # without one, `first_at` names the record
        if at < rec["first_at"]:
            rec["first_percent"] = percent
        rec["first_at"] = min(rec["first_at"], at)
    points = {int(t // POINT_S): [t, p] for t, p in rec["points"]}
    slot = int(at // POINT_S)
    if percent is not None and (slot not in points or at >= points[slot][0]):
        points[slot] = [at, percent]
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


def _read(levels: dict, run_dir: Path, offset: int = 0, *, whole: bool = False,
          closed: list | None = None) -> int:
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
            if "backend" in report:
                _apply(levels, report["backend"], report)
                continue
            backend = backend or _backend(run_dir)
            old = _apply(levels, backend, report)
            if old is not None and closed is not None:
                closed.append((backend, report["window"], old))
    return offset + end


def _save(cfg, doc: dict, before: str) -> None:
    text = json.dumps(doc, sort_keys=True)
    if text != before:
        _atomic_write(levels_path(cfg), text, encoding="utf-8")


def _observe(cfg, doc: dict, closed: list) -> None:
    """SPEC-0900: learn from the windows that ended (never raises)."""
    if closed:
        from . import usage_forecast as UF      # late: it imports this module
        UF.observe(cfg, doc, closed)


def note_run(cfg, run_dir) -> None:
    """Read a finished run's stream. Never raises."""
    try:
        run_dir = Path(run_dir)
        if not (run_dir / "stream.jsonl").is_file():
            return
        with _lock(cfg):
            doc = load(cfg)
            before = json.dumps(doc, sort_keys=True)
            closed: list = []
            _read(doc["levels"], run_dir, whole=True, closed=closed)
            _observe(cfg, doc, closed)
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
            old, offsets, closed = doc["offsets"], {}, []
            for run_dir in run_dirs:
                key = str(run_dir)
                offset = old.get(key)
                offset = offset if isinstance(offset, int) and offset >= 0 else 0
                try:
                    offset = _read(doc["levels"], run_dir, offset, closed=closed)
                except Exception as e:          # noqa: BLE001
                    _journal(cfg, e)
                if offset:
                    offsets[key] = offset
            doc["offsets"] = offsets
            _observe(cfg, doc, closed)
            _save(cfg, doc, before)
    except Exception as e:                      # noqa: BLE001 - never fails a tick
        _journal(cfg, e)


# ---- showing it -------------------------------------------------------------------------------

def _order(entry) -> tuple:
    backend, window = entry[0], entry[1]
    minutes = _minutes(window)
    return (BACKENDS.index(backend) if backend in BACKENDS else len(BACKENDS), backend,
            math.inf if minutes is None else minutes, window)


def _valid(rec: dict) -> bool:
    """The times are numbers a date can be made of; a percent or a reset time may be null, not
    both."""
    def ok(key):
        n = _number(rec.get(key))
        return n is not None and 0 <= n < 1e11

    return all(map(ok, ("reported_at", "first_at"))) \
        and all(k in rec and (rec[k] is None or ok(k)) for k in ("percent", "reset_at")) \
        and (rec["percent"] is not None or rec["reset_at"] is not None)


def records(cfg, now=None) -> list[tuple[str, str, dict]]:
    """`(backend, window, record)` of every kept level, in the order they are shown. Skipped: a
    record that cannot be read or holds a number no date can be made of, one without a reset
    time whose latest report is `KEEP_S` old, and one a later report no longer named."""
    now_e = (now or dt.datetime.now().astimezone()).timestamp()
    out = []
    for key, rec in load(cfg)["levels"].items():
        backend, _, window = key.rpartition(":")
        if backend and (window in LIMIT_NAMES or _minutes(window) is not None) \
                and isinstance(rec, dict) and _valid(rec) and not _gone(rec) \
                and (rec["reset_at"] is not None or now_e - rec["reported_at"] < KEEP_S):
            out.append((backend, window, rec))
    return sorted(out, key=_order)


def _clock(at: dt.datetime) -> str:
    return f"{at.hour % 12 or 12}:{at.minute:02d} {'pm' if at.hour >= 12 else 'am'}"


def _day_clock(at: dt.datetime) -> str:
    return f"{at:%b} {at.day}, {_clock(at)}"


def _reached(pace: str, rec: dict, now_e: float) -> float | None:
    """The epoch the limit is reached at the pace of the recent points; None with too few points
    or no rise."""
    back, span = PACE[pace]
    points = [p for p in rec.get("points") or [] if p[0] >= now_e - back]
    if len(points) < 2:
        return None
    (t0, p0), (t1, p1) = points[0], points[-1]
    if t1 - t0 < span or p1 <= p0:
        return None
    return t1 + max(0.0, 100 - p1) * (t1 - t0) / (p1 - p0)


def view(cfg, now=None) -> list[dict]:
    """The levels whose window has not reset (`records` has the rest of the rule), with their words, in the configured time zone."""
    now = (now or dt.datetime.now().astimezone()).astimezone(cfg.get("_tz"))
    now_e, out = now.timestamp(), []
    from . import usage_forecast as UF          # late: it imports this module
    holds = UF.current_holds(cfg, now_e)

    def local(epoch):
        return dt.datetime.fromtimestamp(epoch, now.tzinfo)

    for backend, window, rec in records(cfg, now):
        reset_e = rec["reset_at"]
        if reset_e is not None and reset_e <= now_e:
            continue
        percent = None if rec["percent"] is None else int(rec["percent"])
        reset = None if reset_e is None else local(reset_e)
        reported = local(rec["reported_at"])
        minutes = _minutes(window)
        short_window = minutes is not None and minutes <= 24 * 60
        resets = None if reset is None else _clock(reset) if short_window else _day_clock(reset)
        as_of = None
        if now_e - rec["reported_at"] > OLD_S:
            as_of = "as of " + (_clock(reported) if reported.date() == now.date()
                                else _day_clock(reported))
        label = LABELS.get(backend) or backend.capitalize()
        limit = limit_name(window)
        if percent is None:
            text = f"{label} {limit} resets {resets}"
            short = f"{limit} resets {resets}"
        else:
            text = f"{label} {percent} percent of the {limit}" \
                + (f", resets {resets}" if resets else "")
            if window == "five_hour":
                short = f"{percent}% of 5-hour" + (f", resets {resets}" if resets else "")
            elif window == "seven_day":
                short = f"week {percent}%"
            else:
                short = f"{percent}% of {limit}"
        pace, advice, reached_at = None, None, None
        if percent is not None and rec["percent"] >= 100:
            pace = "Limit reached"
        elif percent is not None and reset is not None and minutes is not None \
                and (reached := _reached("five_hour" if short_window else "seven_day",
                                         rec, now_e)) is not None:
            if reached >= reset_e:
                pace = "At this pace not reached before the reset"
            else:
                reached_at = local(reached)
                day = reached_at.date() == now.date() or short_window
                pace = f"At this pace reached at " \
                       f"{_clock(reached_at) if day else _day_clock(reached_at)}"
                if reset_e - reached >= ADVICE_LEAD_S and not rec.get("overage") \
                        and backend != "cursor":
                    advice = (f"More {label} runs would not get more done: at this pace its "
                              f"{limit} is reached before it resets."
                              if backend.startswith("pi/") else
                              f"More slots would not get more done: at this pace the {limit} "
                              f"is reached before it resets.")
        if held := holds.get((backend, window)):        # SPEC-0900
            advice = (f"{held} step{'' if held == 1 else 's'} held: not expected to fit under "
                      f"the {limit}, which resets {resets}. More slots would not start the held "
                      f"steps sooner.")
        out.append({
            "backend": backend, "label": label, "window": window, "percent": percent,
            "reset_at": reset and reset.isoformat(timespec="seconds"),
            "reported_at": reported.isoformat(timespec="seconds"),
            "reached_at": reached_at and reached_at.isoformat(timespec="seconds"),
            "text": text + (f", {as_of}" if as_of else ""), "pace": pace, "advice": advice,
            # the dashboard's status strip
            "short": short, "as_of": as_of})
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
