"""Persona dispatch gate, rate-limit backoff and campaign affinity (SPEC-0345).

- **Dispatch gate.** Every campaign persona step (`GATED_KINDS`; the campaign's spec review is
  not one) passes it in the tick before SPEC-0344's eligibility check. A closed gate leaves the
  step pending (retried on a later tick); nothing falls back to local. It is closed while the
  account's rate-limit backoff runs (`rate-limit.json` `until` in the future) and, with
  `agentic.workers.max_personas` set, when the live campaign persona runs (local and remote)
  leave no room; a reviewer fan-out then dispatches only as many members as fit.
- **Rate limit.** A run whose claude result is an API rate-limit error (`is_rate_limit`) starts
  a backoff episode (60 s, doubled per episode up to 900 s); one `rate_limited` queue event per
  episode. A success from a run started after `until` resets the next episode to 60 s.
- **Holds.** The tick records which campaigns the gate held (`persona-holds.json`, stamped
  `at` on every tick with a hold); the stuck detectors skip them, and only them, while the
  stamp is fresh (`HOLDS_FRESH_S`), and `nw queue list` / `status` shows `held_by`.
- **Usage forecast.** SPEC-0900: a step, the spec review included, is also held when it is not
  expected to fit under its backend's usage limits (`usage_forecast.Fit`), with or without a
  cap; a reviewer fan-out is trimmed to the reviewers that fit.
- **Affinity.** `state.remote_affinity` (+ `remote_affinity_at`): the worker the campaign's first
  remote persona run went to. Persona runs and gate runs prefer it while it is not full and not
  failing; a `worker_job_lost` for the campaign on it clears it."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from . import store

GATED_KINDS = frozenset({"implement", "triage", "review", "write_spec", "resolve", "divergence", "judge"})
UNGATED_PERSONAS = frozenset({"spec_reviewer"})          # counted by neither cap nor backoff
FIRST_BACKOFF_S = 60
MAX_BACKOFF_S = 900
# the detectors stop skipping a `persona_cap` hold older than this: a live count inflated by a
# run that never ends (no `run.end`, a persona job record never final) would hold it forever
CAP_MUTE_MAX_S = 7200
# the holds file is the last tick's: a runner ticks every `poll_interval_s` (20 s by default)
# and rewrites it (`at`) on each tick with a hold, so holds not rewritten for this long are
# from a runner that stopped ticking, and the detectors stop skipping them (`read_holds`)
HOLDS_FRESH_S = 600
# a `worker_job_lost` keeps that worker failing for the campaign for at most this long: without
# a bound, one loss before any affinity (or with no other worker to move the affinity to) would
# keep the campaign's persona runs off the worker for the rest of its life
LOSS_FAILING_S = 1800

# whole-token rate-limit markers of an API error message (`events.RATE_LIMIT_MARKERS`)
_RATE_RE = re.compile(r"\b429\b|\b529\b|\brate[ _]limit|\boverloaded\b")
# an account usage/session/weekly limit (its own handling, never the backoff), in the wordings
# the claude CLI uses: "Claude AI usage limit reached|<epoch>", "5-hour limit reached ∙ resets
# 3am", "You've hit your limit · resets 3am", "Opus weekly limit reached". A bare "limit
# reached" or "resets in 30s" is not one: an API rate-limit message says those too, and so is
# "hit your rate limit" / "hit your request limit" (only "hit your [usage|…] limit" is)
_ACCOUNT_LIMIT_RE = re.compile(r"usage[_ ]limit|session limit|weekly limit|\b\d+[- ]hour limit\b"
                               r"|\bhit your (?:(?:usage|session|weekly|daily|monthly|opus"
                               r"|sonnet|\d+[- ]hour) )?limit\b"
                               r"|\bresets (?:at )?\d{1,2}(?::\d\d)?\s*[ap]\.?m\b")
# SPEC-0468: a Cursor account wall ("You're out of usage", "You've hit your usage limit")
# or an error result whose only signal is `feature_unavailable`. Not a rate-limit episode.
_USAGE_RE = re.compile(r"out of usage|usage[_ ]limit|hit your usage limit|feature_unavailable")
USAGE_PAUSE_S = 900
# SPEC-0756: a claude limit of one model leaves the others usable, so it never pauses the host
_MODEL_LIMIT_RE = re.compile(r"\b(?:opus|sonnet|haiku|fable)\b[^\n]{0,20}\blimit\b")
# "resets 5:20am (America/New_York)", "resets at 3 pm"; "limit reached|<epoch>"
_RESET_CLOCK_RE = re.compile(r"\bresets (?:at )?(\d{1,2})(?::(\d\d))?\s*([ap])\.?m\b\.?"
                             r"(?:\s*\(([\w+/-]+)\))?", re.IGNORECASE)
_RESET_EPOCH_RE = re.compile(r"limit reached\|(\d{10})\b", re.IGNORECASE)
# "resets Nov 9, 12am (America/New_York)", "resets on January 2": a weekly limit (SPEC-0882)
_RESET_DATE_RE = re.compile(
    r"\bresets (?:(?:on|at) )?"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?) (\d{1,2})\b"
    r"(?:(?:,\s*|\s+at\s+|\s+)(\d{1,2})(?::(\d\d))?\s*([ap])\.?m\b\.?)?"
    r"(?:\s*\(([\w+/-]+)\))?", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# what only the claude CLI says; "hit your usage limit" is Cursor's too
_CLAUDE_LIMIT_RE = re.compile(r"claude|\bresets\b|\b(?:session|weekly|\d+[- ]hour) limit\b",
                              re.IGNORECASE)
# "resets in 5 days" (Cursor); the provider rounds the count (SPEC-0878)
_RESET_DAYS_RE = re.compile(r"\bresets in ([1-9]\d{0,2}) days?\b", re.IGNORECASE)
RESET_MARGIN_S = 60                 # the account may open a moment after the time it names
MAX_RESET_WAIT_S = 6 * 3600         # the longest one pause taken from a named reset
MAX_DATED_RESET_S = 32 * 86400      # a date further ahead is one that has just passed
LIMIT_MESSAGE_MAX = 300             # the CLI's limit message is one short line, not a report


# ---- config -----------------------------------------------------------------------------------

def check_max_personas(value) -> int | None:
    """`agentic.workers.max_personas`: None or an int >= 1, else ValueError."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"agentic.workers.max_personas must be an int >= 1 or null, "
                         f"got {value!r}")
    return value


def max_personas(cfg) -> int | None:
    """The configured cap; an invalid value (rejected by `validate_runner_cfg`) reads as none."""
    raw = ((cfg or {}).get("agentic") or {}).get("workers")
    try:
        return check_max_personas(raw.get("max_personas") if isinstance(raw, dict) else None)
    except ValueError:
        return None


# ---- small helpers ----------------------------------------------------------------------------

def _iso(epoch_s: float) -> str:
    return dt.datetime.fromtimestamp(epoch_s).astimezone().isoformat(timespec="seconds")


def _epoch(ts) -> float | None:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    try:
        d = dt.datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.astimezone()
    return d.timestamp()


def _now_epoch(now) -> float:
    if now is None:
        return time.time()
    if isinstance(now, dt.datetime):
        return now.timestamp()
    return float(now)


def _write_json(path: Path, doc: dict) -> None:
    from ..export import _atomic_write
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(doc, indent=2) + "\n")


def _read_json(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# ---- rate limit -------------------------------------------------------------------------------

def rate_limit_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "rate-limit.json"


@contextmanager
def _rate_lock(cfg):
    p = store.agentic_dir(cfg) / "rate-limit.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read_rate_limit(cfg) -> dict:
    """`{until, backoff_s, reset}` (`until` ISO or None)."""
    doc = _read_json(rate_limit_path(cfg))
    b = doc.get("backoff_s")
    ok = isinstance(b, (int, float)) and not isinstance(b, bool) and b > 0
    return {"until": doc.get("until"), "backoff_s": int(b) if ok else None,
            "reset": doc.get("reset") is True}


def backoff_until(cfg, now=None) -> float | None:
    """The backoff's end (epoch) while it runs, else None."""
    until = _epoch(read_rate_limit(cfg).get("until"))
    return until if until is not None and _now_epoch(now) < until else None


def usage_path(cfg) -> Path:
    """SPEC-0468: host-wide pause while the Cursor account is out of usage."""
    return store.agentic_dir(cfg) / "usage-pause.json"


def usage_until(cfg, now=None) -> float | None:
    """The usage pause's end (epoch) while it holds, else None."""
    until = _epoch(_read_json(usage_path(cfg)).get("until"))
    return until if until is not None and _now_epoch(now) < until else None


def note_usage(cfg, now=None, result=None, spec_review: bool = False, *, campaign=None,
               run=None) -> None:
    """Start or refresh a pause until the reset the failed run's message names, else of
    `USAGE_PAUSE_S`. A later end is left alone. The pause also holds spec reviews when it is the
    claude account's, or a spec review ran into it (SPEC-0756). The cut run is kept in the
    usage limit's period (SPEC-0867; `campaign` and `run` default to the run folder's)."""
    now_e = _now_epoch(now)
    until = reset_at(result, now_e) or now_e + USAGE_PAUSE_S
    _write_pause(cfg, now_e, until, result, spec_review)
    from . import usage_limits as UL
    UL.note_wall(cfg, result, now_e, until, campaign=campaign, run=run)


def _write_pause(cfg, now_e: float, until: float, result, spec_review: bool) -> None:
    with _rate_lock(cfg):
        doc = _read_json(usage_path(cfg))
        current = _epoch(doc.get("until"))
        running = current is not None and current > now_e
        every = spec_review or _is_claude_limit(result) or (running and doc.get("every") is True)
        if current is not None and current >= until:
            if not every or doc.get("every") is True:
                return
            until = current
        _write_json(usage_path(cfg), {"until": _iso(until), "reason": "usage_exhausted",
                                      **({"every": True} if every else {})})


def _is_claude_limit(result) -> bool:
    if result is None:
        return False
    msg = _limit_message(result, _raw_result(getattr(result, "raw_path", None)) or {})
    return bool(_CLAUDE_LIMIT_RE.search(msg))


def _limit_message(result, obj: dict) -> str:
    """The message of a run that ended on an account limit in the claude CLI's wording
    (SPEC-0756), else "". One short line, never of a timed-out run: an agent's own text may
    talk about limits."""
    msg = obj.get("result") if isinstance(obj.get("result"), str) else \
        str(getattr(result, "result_text", "") or "")
    msg, low = msg.strip(), msg.strip().lower()
    if getattr(result, "timed_out", False) or "\n" in msg or len(msg) > LIMIT_MESSAGE_MAX \
            or not _ACCOUNT_LIMIT_RE.search(low) or _MODEL_LIMIT_RE.search(low):
        return ""
    return msg


def reset_at(result, now=None) -> float | None:
    """When to try again after the account limit that ended the run (epoch): its reset with
    `RESET_MARGIN_S`. A dated reset further out than `MAX_RESET_WAIT_S` is cut to that
    (SPEC-0882); any other form then gives None, as does a message that names no time. A clock
    time is the next one, in the zone the message names, else the local one."""
    if result is None:
        return None
    msg, now_e = _limit_message(result, _raw_result(getattr(result, "raw_path", None)) or {}), \
        _now_epoch(now)
    at = named_reset(msg, now_e)
    if at is None:
        return None
    if at == dated_reset(msg, now_e):
        return min(at + RESET_MARGIN_S, now_e + MAX_RESET_WAIT_S)
    return at + RESET_MARGIN_S if now_e < at + RESET_MARGIN_S <= now_e + MAX_RESET_WAIT_S else None


def dated_reset(msg: str, now_e: float) -> float | None:
    """The reset (epoch) a message names by month and day (SPEC-0882): the next such date after
    `now_e` (less `RESET_MARGIN_S`), at the start of the day when it names no clock time. None
    for a date or time that does not exist, an unknown zone, or more than `MAX_DATED_RESET_S`
    ahead."""
    found = _RESET_DATE_RE.search(msg)
    if not found:
        return None
    month, day, hour, minute, half, zone_name = found.groups()
    if hour is not None and not (1 <= int(hour) <= 12 and int(minute or 0) <= 59):
        return None
    clock = (0, 0) if hour is None else \
        (int(hour) % 12 + (12 if half.lower() == "p" else 0), int(minute or 0))
    try:
        zone = ZoneInfo(zone_name) if zone_name else None
        year = dt.datetime.fromtimestamp(now_e, tz=zone).year
        date = (_MONTHS.index(month[:3].lower()) + 1, int(day), *clock)
        at = dt.datetime(year, *date, tzinfo=zone).timestamp()
        if at + RESET_MARGIN_S <= now_e:
            at = dt.datetime(year + 1, *date, tzinfo=zone).timestamp()
    except (ValueError, OSError, KeyError):     # KeyError: ZoneInfoNotFoundError
        return None
    return at if at - now_e <= MAX_DATED_RESET_S else None


def named_reset(msg: str, now_e: float) -> float | None:
    """The reset time (epoch) a limit message names, None when it names none. An epoch comes
    first, then a date (`dated_reset`), a clock time, the next one after `now_e` (less
    `RESET_MARGIN_S`), and "in N days", counted from `now_e`."""
    epoch, clock = _RESET_EPOCH_RE.search(msg), _RESET_CLOCK_RE.search(msg)
    if epoch:
        at = float(epoch.group(1))
    elif (dated := dated_reset(msg, now_e)) is not None:
        at = dated
    elif clock:
        hour, minute = int(clock.group(1)), int(clock.group(2) or 0)
        if not 1 <= hour <= 12 or minute > 59:
            return None
        try:
            zone = ZoneInfo(clock.group(4)) if clock.group(4) else None
        except (ValueError, OSError, KeyError):     # KeyError: ZoneInfoNotFoundError
            return None
        here = dt.datetime.fromtimestamp(now_e, tz=zone)
        day = here.replace(hour=hour % 12 + (12 if clock.group(3).lower() == "p" else 0),
                           minute=minute, second=0, microsecond=0)
        at = day.timestamp()
        if at + RESET_MARGIN_S <= now_e:
            at = (day + dt.timedelta(days=1)).timestamp()
    elif days := _RESET_DAYS_RE.search(msg):
        at = now_e + int(days.group(1)) * 86400
    else:
        return None
    return at


def is_usage_exhausted(result) -> bool:
    """An error result that is an account usage wall, not a bad verdict (SPEC-0468).

    Reads `result_text` and, when present, the raw result's `error_message` / empty
    `result` plus `cost_error: feature_unavailable`. A successful run is never one,
    even when its cost fetch reports `feature_unavailable`. SPEC-0756: the claude CLI's
    wordings ("You've hit your 5-hour limit") count too, but not a limit of one model."""
    if result is None or not getattr(result, "is_error", False) \
            or getattr(result, "interrupted", False):
        return False
    parts = [str(getattr(result, "result_text", "") or "")]
    obj = _raw_result(getattr(result, "raw_path", None)) or {}
    parts.append(str(obj.get("error_message") or ""))
    parts.append(str(obj.get("result") or "") if isinstance(obj.get("result"), str) else "")
    blob = "\n".join(parts).lower()
    if obj.get("cost_error") == "feature_unavailable" and not str(obj.get("result") or "").strip():
        return True
    if _MODEL_LIMIT_RE.search(blob) and len(blob) <= LIMIT_MESSAGE_MAX:
        return False
    return bool(_USAGE_RE.search(blob) or _limit_message(result, obj))


def _raw_result(raw_path) -> dict | None:
    if raw_path is None:
        return None
    from . import runner as R
    try:
        text = Path(raw_path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    obj = R._loads_lenient(text)
    if not isinstance(obj, dict) or obj.get("type") not in (None, "result"):
        obj = R._last_result_event(text)
    return obj if isinstance(obj, dict) else None


def is_rate_limit(result) -> bool:
    """The run failed with an API rate-limit error: an error result whose `api_error_status` is
    429/529, or (no status recorded) whose result message is an `API Error` naming 429, 529, a
    rate limit or an overload as whole tokens. Only the API error message counts, never the
    transcript or test output; an account usage/session/weekly limit never counts, whatever its
    status (the claude CLI reports one with status 429)."""
    if result is None or not getattr(result, "is_error", False) \
            or getattr(result, "interrupted", False):
        return False
    obj = _raw_result(getattr(result, "raw_path", None)) or {}
    msg = obj.get("result") if isinstance(obj.get("result"), str) else \
        str(getattr(result, "result_text", "") or "")
    low = msg.strip().lower()
    if _ACCOUNT_LIMIT_RE.search(low):
        return False
    status = obj.get("api_error_status")
    if isinstance(status, int) and not isinstance(status, bool):
        return status in (429, 529)
    if not low.startswith("api error"):
        return False
    return bool(_RATE_RE.search(low.splitlines()[0] if low else ""))


def note_run(cfg, result, started: float | None, *, campaign=None, now=None) -> str | None:
    """Fold one finished campaign persona run into the backoff (under `rate-limit.lock`).
    Returns `rate_limited` when it started an episode, `reset` when it reset `backoff_s`,
    else None. `started` is the run's start (epoch), None when unknown (an adopted run)."""
    if result is None or getattr(result, "interrupted", False):
        return None
    limited = is_rate_limit(result)
    ok = not result.is_error and int(result.exit_code or 0) == 0
    if not limited and not ok:
        return None
    t = _now_epoch(now)
    with _rate_lock(cfg):
        cur = read_rate_limit(cfg)
        until = _epoch(cur.get("until"))
        if limited:
            if until is not None and t < until:
                return None                     # same episode: no doubling, no event
            prev = cur.get("backoff_s")
            backoff = FIRST_BACKOFF_S if prev is None or cur.get("reset") \
                else min(prev * 2, MAX_BACKOFF_S)
            doc = {"until": _iso(t + backoff), "backoff_s": backoff}
            _write_json(rate_limit_path(cfg), doc)
            from . import events as EV
            st = None
            if campaign:
                try:
                    st = store.read_state(cfg, campaign)
                except (ValueError, OSError):
                    st = None
            EV.append(cfg, "rate_limited", campaign=campaign,
                      spec_id=(st or {}).get("spec_id"), project=(st or {}).get("project"),
                      by="queue", data=dict(doc))
            return "rate_limited"
        if cur.get("backoff_s") is None or cur.get("reset") or started is None \
                or until is None or started <= until:
            return None
        _write_json(rate_limit_path(cfg), {"until": cur.get("until"),
                                           "backoff_s": FIRST_BACKOFF_S, "reset": True})
        return "reset"


# ---- the cap: live campaign persona runs ------------------------------------------------------

def _ttl_s(cfg) -> float:
    from . import remote_jobs as RJ
    return RJ.settings(cfg)["worker_ttl_s"]


def live_persona_runs(cfg, campaign_ids, now=None) -> int:
    """The runs of `live_runs` the cap counts: all but the spec reviews."""
    return sum(1 for r in live_runs(cfg, campaign_ids, now) if r[2] not in UNGATED_PERSONAS)


def live_runs(cfg, campaign_ids, now=None) -> list[tuple]:
    """`(campaign, run_id, persona, started)` of the live campaign persona runs: the open runs
    (`run.start` without `run.end`) of the given campaigns plus the live `kind: persona` remote
    job records, each `(campaign, run_id)` once. `started` is an epoch, None when unknown. A run
    or record past its deadline is not listed, so one that never gets its `run.end` or final
    state (a coordinator crash, a worker unregistered mid-job) cannot hold a cap slot forever:
    an open run's deadline is its start plus its `timeout_s` (absent: the longest job timeout)
    plus the worker TTL, a remote record's is its `deadline_at` (absent: `submitted_at` plus the
    longest job timeout plus the TTL). By then the run is killed by its timeout or the job is
    lost. A persona job lost to the run's local re-run (a `worker_job_lost` naming its `run_id`)
    restarts the run's clock at the loss: the re-run gets a full timeout of its own."""
    from . import remote_gates as RG
    from . import remote_jobs as RJ
    t, ttl = _now_epoch(now), _ttl_s(cfg)
    seen: dict = {}
    for cid in campaign_ids:
        starts, ended, restarted = {}, set(), {}
        for ev in store.read_ledger(cfg, cid, types=["run.start", "run.end", "worker_job_lost"]):
            if ev["type"] == "run.start":
                starts[ev.get("run_id")] = ev
            elif ev["type"] == "run.end":
                ended.add(ev.get("run_id"))
            elif ev.get("run_id") is not None:
                restarted[ev["run_id"]] = ev.get("ts")
        for rid, ev in starts.items():
            if rid in ended:
                continue
            t0, limit = _epoch(ev.get("ts")), ev.get("timeout_s")
            lost = _epoch(restarted.get(rid))
            if t0 is not None and lost is not None:
                t0 = max(t0, lost)
            if not isinstance(limit, (int, float)) or isinstance(limit, bool) or limit <= 0:
                limit = RG.MAX_JOB_TIMEOUT_S
            if t0 is None or t <= t0 + limit + ttl:
                seen[(cid, rid)] = (ev.get("persona"), t0)
    for rec in RJ.live(cfg):
        if rec.get("kind") != "persona":
            continue
        deadline = RJ.epoch(rec.get("deadline_at"))
        if deadline is None:
            sub = RJ.epoch(rec.get("submitted_at"))
            deadline = None if sub is None else sub + RG.MAX_JOB_TIMEOUT_S + ttl
        if deadline is None or t <= deadline:
            seen.setdefault((rec.get("campaign"), rec.get("run_id") or rec.get("job_id")),
                            (rec.get("persona"),
                             RJ.epoch(rec.get("started_at") or rec.get("submitted_at"))))
    return [(*key, *value) for key, value in seen.items()]


class Gate:
    """One tick's dispatch gate. `admit(state, step)` returns the step to dispatch (a fan-out
    possibly trimmed to the room left, its other members in `step.held`), or None when the gate
    holds it; `flush()` writes the tick's holds."""

    def __init__(self, cfg, campaign_ids, now=None):
        self.cfg, self.ids = cfg, list(campaign_ids)
        self.now = _now_epoch(now)
        self.until = backoff_until(cfg, self.now)
        self.usage_until = usage_until(cfg, self.now)
        self.cap = max_personas(cfg)
        self._live = None
        self.taken = 0
        self.holds: dict = {}
        self._backend: dict = {}               # SPEC-0484/0486: (kind, providers) -> error | None
        self._slot_reservations: dict = {}     # (campaign, persona) -> worker slot probe hold
        self._admit_units: dict[str, int] = {}   # campaign -> persona-cap units charged at admit
        self._fit_arg = None                     # SPEC-0900: `usage_forecast.Fit`, when asked

    def backend_fault(self, state: dict, personas=(), *, remote_ok: bool = True,
                      step=None) -> str | None:
        """The preflight error of the backend these steps run on, when no persona worker could
        take them instead; else None. Cached per tick under `(kind, tuple(providers))`."""
        from . import backend_preflight as BP
        from . import pi_map as PM
        checks: list[tuple[str, list[str]]] = []
        known: dict[str, str] = {}      # SPEC-0891: persona -> its refused model / dead sign-in
        if personas:
            for persona in personas:
                try:
                    kind, providers = BP.spawn_backend(self.cfg, state, persona)
                except (ValueError, OSError):
                    continue
                if kind in ("cursor", "pi"):
                    checks.append((kind, list(providers or ())))
                if kind == "pi":             # SPEC-0891: a known refused model holds the step
                    hit = BP.cached_model_fault(self.cfg, state, persona)
                    if hit:
                        BP.note_fault(self.cfg, "pi", hit, where="gate")
                        known[persona] = hit
        else:
            try:
                from .runner import resolve_runner
                kind = resolve_runner(self.cfg, campaign=state, project=state.get("project"))
            except (ValueError, TypeError, KeyError, OSError):
                return None
            if kind == "cursor":
                checks.append((kind, []))
            elif kind == "pi":
                try:
                    from . import pi_consent            # SPEC-0891: never for a refused one
                    providers = [p for p in PM.probe_providers(self.cfg, campaigns=[state])
                                 if pi_consent.permitted(self.cfg, state.get("project"), p)]
                    if providers:
                        checks.append((kind, providers))
                except (ValueError, OSError):      # e.g. an unknown model set
                    return None
        fault = next(iter(known.values()), None)    # a worker may still take the step
        for kind, providers in checks:
            key = (kind, tuple(providers or ()))
            if key not in self._backend:
                try:
                    self._backend[key] = BP.check(
                        kind, providers=providers if kind == "pi" else None)
                except Exception:              # noqa: BLE001
                    self._backend[key] = f"{kind} backend preflight failed"
                if self._backend[key] is not None:
                    BP.note_fault(self.cfg, kind, self._backend[key], where="gate")
            if self._backend[key] is not None and fault is None:
                fault = self._backend[key]
        if fault is None:
            return None
        if remote_ok:
            try:
                from . import remote_personas as RPS
                if step is not None and step.kind == "review" and step.personas:
                    failing = []
                    for persona in step.personas:
                        try:
                            pk, providers = BP.spawn_backend(self.cfg, state, persona)
                        except (ValueError, OSError):
                            continue
                        key = (pk, tuple(providers or ()))
                        if persona in known or (
                                pk in ("cursor", "pi") and self._backend.get(key) is not None):
                            failing.append(persona)
                    if failing:
                        staged: dict = {}
                        try:
                            for persona in failing:
                                req = RPS._probe_request(self.cfg, state, persona, step.kind)
                                if req is None or not RPS.can_dispatch(
                                        self.cfg, state, step.kind, req,
                                        reservations=staged):
                                    RPS.release_reservations(staged)
                                    return fault
                        except Exception:
                            RPS.release_reservations(staged)
                            raise
                        self._slot_reservations.update(staged)
                        return None
                if step is None:
                    # Step-less call: the spec's bare escape — any persona worker lifts it.
                    if RPS.persona_workers(self.cfg, state):
                        return None
                elif RPS.can_dispatch_step(
                        self.cfg, state, step, reservations=self._slot_reservations):
                    return None
            except Exception:                  # noqa: BLE001
                pass
        return fault

    def release_admit_charge(self, cid: str) -> None:
        """Return persona-cap units admit charged when prepare will not run the step (SPEC-0486),
        and the step's points of the usage forecast."""
        if self._fit_arg is not None:
            self._fit_arg.release(cid)
        units = self._admit_units.pop(cid, 0)
        if units:
            self.taken = max(0, self.taken - units)

    def release_campaign_reservations(self, cid: str, personas=()) -> None:
        """Drop probe slot holds for this campaign when admit or prepare will not run the step."""
        from . import remote_personas as RPS
        if personas:
            keys = {(cid, p) for p in personas}
        else:
            keys = {k for k in self._slot_reservations if k[0] == cid}
        staged = {k: self._slot_reservations.pop(k) for k in list(self._slot_reservations)
                  if k in keys}
        RPS.release_reservations(staged)

    def live(self) -> int:
        if self._live is None:
            self._live = live_persona_runs(self.cfg, self.ids, self.now)
        return self._live

    def _hold(self, cid, why: str, waiting=(), **where) -> None:
        self.holds[cid] = {"held_by": why, **({"waiting": list(waiting)} if waiting else {}),
                           **where}

    def _fit(self, state: dict, persona: str) -> tuple | None:
        """SPEC-0900: the `(backend, window)` that holds a run of `persona`, None when it fits.
        A failing forecast is journalled and holds nothing."""
        try:
            from . import usage_forecast as UF      # late: it imports this module
            if self._fit_arg is None:
                self._fit_arg = UF.Fit(self.cfg, self.ids, self.now)
            return self._fit_arg.admit(state, persona)
        except Exception as e:                      # noqa: BLE001
            from . import usage_levels as ULV
            ULV._journal(self.cfg, e)
            return None

    def usage_holds(self, state: dict) -> bool:
        """Hold a step outside `GATED_KINDS` (the spec review) while the account is out of
        usage (SPEC-0756), or when its review is not expected to fit (SPEC-0900)."""
        if self.usage_until is not None \
                and _read_json(usage_path(self.cfg)).get("every") is True:
            self._hold(state["id"], "usage_pause")
            return True
        full = self._fit(state, "spec_reviewer")
        if full is not None:
            self._hold(state["id"], "usage_forecast", backend=full[0], window=full[1])
        return full is not None

    def admit(self, state: dict, step):
        from dataclasses import replace
        cid = state["id"]
        if self.usage_until is not None:
            self._hold(cid, "usage_pause")
            return None
        if self.until is not None:
            self._hold(cid, "rate_limit")
            return None
        step_personas = tuple(step.personas or ()) if step.kind == "review" else (
            (step.persona,) if step.persona else ())
        remote_ok = step.kind not in ("write_spec", "resolve")
        if self.backend_fault(state, step_personas, remote_ok=remote_ok, step=step) is not None:
            self._hold(cid, "backend_unavailable")
            return None
        personas = step_personas if step.kind == "review" else ()
        room, capped = None, ()
        if self.cap is not None:
            room = self.cap - self.live() - self.taken
            if room <= 0:
                self.release_campaign_reservations(cid, step_personas)
                self._hold(cid, "persona_cap", personas)
                return None
            if len(personas) > room:
                self.release_campaign_reservations(cid, personas[room:])
                personas, capped = personas[:room], personas[room:]
        # SPEC-0900: then the forecast, a fan-out reviewer by reviewer in profile order
        fits, full = [], {}
        for persona in personas or step_personas:
            where = self._fit(state, persona)
            if where is None:
                fits.append(persona)
            else:
                full[persona] = where
        if full:
            self.release_campaign_reservations(cid, tuple(full))
            backend, window = next(iter(full.values()))
            waiting = tuple(p for p in step_personas if p in full or p in capped)
            self._hold(cid, "usage_forecast", waiting if step.kind == "review" else (),
                       backend=backend, window=window)
            if not fits:
                return None
            step = replace(step, persona=fits[0], personas=tuple(fits), held=waiting,
                           held_why="usage_forecast")
        elif capped:
            step = replace(step, personas=personas, held=capped)
            self._hold(cid, "persona_cap", capped)
        if room is not None:
            units = max(1, len(fits) if personas else 1)
            self.taken += units
            self._admit_units[cid] = units
        return step

    def release_slot_reservations(self) -> None:
        """Close probe slot fds after `dispatch` has adopted them (SPEC-0486)."""
        from . import remote_personas as RPS
        RPS.release_reservations(self._slot_reservations)

    def flush(self) -> None:
        """Write the tick's holds, stamped `at` (the tick's time): rewritten on every tick that
        holds something, so `read_holds` can tell a live runner's holds from a dead one's."""
        from . import usage_forecast as UF
        held: dict = {}                             # SPEC-0900: the held periods
        for cid, h in self.holds.items():
            if h["held_by"] == "usage_forecast":
                held.setdefault((h["backend"], h["window"]), set()).add(cid)
        UF.note_holds(self.cfg, held, self.now)
        p = holds_path(self.cfg)
        old = _read_json(p).get("holds") or {}
        if not self.holds and not old:
            return
        since = store.now_iso()
        holds = {cid: {**h, "since": (old.get(cid) or {}).get("since")
                       if (old.get(cid) or {}).get("held_by") == h["held_by"] else since}
                 for cid, h in self.holds.items()}
        for h in holds.values():
            h["since"] = h["since"] or since
        _write_json(p, {"holds": holds, "at": since} if holds else {"holds": {}})


def holds_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "persona-holds.json"


def read_holds(cfg, now=None) -> dict:
    """The last tick's holds, `{}` when that tick is older than `HOLDS_FRESH_S` (or the file
    has no `at`): a runner that stopped ticking holds nothing, so its last holds never mute
    the detectors."""
    doc = _read_json(holds_path(cfg))
    h, at = doc.get("holds"), _epoch(doc.get("at"))
    if not isinstance(h, dict) or at is None or _now_epoch(now) - at > HOLDS_FRESH_S:
        return {}
    return h


def held_by(cfg, state: dict, now=None, holds=None, *, cap_mute_max_s=None) -> str | None:
    """`rate_limit` while the backoff runs for a campaign the last tick's gate held on it,
    `persona_cap` while the last tick held its step on the cap, else None: only a step the
    gate held is held, never a campaign waiting for another reason. The caller skips
    campaigns with a run in flight. With `cap_mute_max_s` (the detectors), a `persona_cap` hold
    held since longer than that is None, so the detectors report it again."""
    entry = (read_holds(cfg, now) if holds is None else holds).get(state.get("id")) or {}
    if entry.get("held_by") == "usage_pause" and usage_until(cfg, now) is not None:
        return "usage_pause"
    if entry.get("held_by") == "rate_limit" and backoff_until(cfg, now) is not None:
        return "rate_limit"
    if entry.get("held_by") == "backend_unavailable":       # SPEC-0484: the escalation covers it
        return "backend_unavailable"
    if entry.get("held_by") == "usage_forecast":            # SPEC-0900
        return "usage_forecast"
    if entry.get("held_by") == "persona_cap":
        since = _epoch(entry.get("since"))
        if cap_mute_max_s is not None and since is not None \
                and _now_epoch(now) - since > cap_mute_max_s:
            return None
        return "persona_cap"
    return None


# ---- affinity ---------------------------------------------------------------------------------

_AFFINITY_LOCK = threading.Lock()


def _losses(cfg, cid) -> list[dict]:
    try:
        return store.read_ledger(cfg, cid, types=["worker_job_lost"])
    except (ValueError, OSError):
        return []


def lost_since(cfg, state: dict, worker: str, since, *, within=None, now=None) -> bool:
    """A `worker_job_lost` of this campaign on `worker` at or after `since` (any, when None);
    with `within`, only one at most `within` seconds old. An uncharged loss (`charged: false`,
    which older ledgers may hold) is not the worker's fault and never counts."""
    t0 = _epoch(since)
    cutoff = None if within is None else _now_epoch(now) - within
    for ev in _losses(cfg, state.get("id")):
        if ev.get("worker") != worker or ev.get("charged") is False:
            continue
        t = _epoch(ev.get("ts"))
        if cutoff is not None and (t is None or t < cutoff):
            continue
        if t0 is None or (t is not None and t >= t0):
            return True
    return False


def affinity(cfg, state: dict) -> str | None:
    """The campaign's affine worker; None when unset or cleared by a later `worker_job_lost`."""
    name = state.get("remote_affinity")
    if not name:
        return None
    if lost_since(cfg, state, name, state.get("remote_affinity_at")):
        return None
    return name


def failing(cfg, state: dict, w: dict, now=None) -> bool:
    """The worker is disabled, its last `nw workers check` failed, or it lost a job of this
    campaign since the campaign's affinity was last set and within the last `LOSS_FAILING_S`
    (a loss older than that, or one from before any affinity, stops counting then)."""
    return (not w.get("enabled", True) or w.get("check_ok") is False
            or lost_since(cfg, state, w["name"], state.get("remote_affinity_at"),
                          within=LOSS_FAILING_S, now=now))


def order(cfg, state: dict, names: list) -> list:
    """`names` (worker names, registry order; None is the local pool) with the affine worker
    first when present. Never drops a name."""
    aff = affinity(cfg, state)
    if aff is None or aff not in names:
        return list(names)
    return [aff] + [n for n in names if n != aff]


def set_affinity(cfg, state: dict, worker: str) -> bool:
    """Set the campaign's affinity to `worker` when it has none (persona runs only). Mutates the
    snapshot `state` and the stored state; True when it was set. The stored state decides, under
    the item lock: when another dispatch (another snapshot, another process) set a valid
    affinity since `state` was read, that one stays and `state` takes it over."""
    with _AFFINITY_LOCK:
        if affinity(cfg, state) is not None:
            return False
        at = store.now_iso()
        cid = state.get("id")
        if not cid:
            state["remote_affinity"], state["remote_affinity_at"] = worker, at
            return True
        try:
            with store.item_lock(cfg, cid):
                cur = store.read_state(cfg, cid)
                if affinity(cfg, cur) is not None:
                    state["remote_affinity"] = cur["remote_affinity"]
                    state["remote_affinity_at"] = cur.get("remote_affinity_at")
                    return False
                cur["remote_affinity"], cur["remote_affinity_at"] = worker, at
                store.write_state(cfg, cid, cur)
        except (ValueError, OSError):
            return False                          # not stored: the snapshot stays as it was
        state["remote_affinity"], state["remote_affinity_at"] = worker, at
        return True


def clear_affinity(cfg, state: dict, worker: str) -> None:
    """Drop the affinity on `worker` (its job for this campaign was lost)."""
    with _AFFINITY_LOCK:
        if state.get("remote_affinity") != worker:
            return
        state["remote_affinity"] = None
        cid = state.get("id")
        try:
            with store.item_lock(cfg, cid):
                cur = store.read_state(cfg, cid)
                if cur.get("remote_affinity") == worker:
                    cur["remote_affinity"] = None
                    store.write_state(cfg, cid, cur)
        except (ValueError, OSError):
            pass


# ---- cost per worker --------------------------------------------------------------------------

def cost_by_worker(events) -> dict:
    """`{worker|"local": charged USD}` from the campaign's `run.end` events."""
    out: dict = {}
    for ev in events:
        if ev.get("type") != "run.end":
            continue
        key = ev.get("worker") or "local"
        try:
            charged = float(ev.get("charged_usd") if ev.get("charged_usd") is not None
                            else ev.get("cost_usd") or 0.0)
        except (TypeError, ValueError):
            continue
        out[key] = round(out.get(key, 0.0) + charged, 4)
    return out
