"""SPEC-0867: a kept record of every usage limit.

`<agentic>/usage-limits.jsonl`: append-only, one whole record per line, the last line per `id`
wins; one period per backend, kind (and model) and stretch of time. It is written where the queue
notes a usage wall (`persona_gate.note_usage`) and after each persona run (`note_run`: a limit of
one model, and the first successful run afterwards). `tick` builds past periods once and closes
those no run closed. Recording never fails a step or a tick; a failure is journalled. Nothing
here changes what the usage pause holds.

SPEC-0878: a file built by the first backfill, which guessed backends from the wording, is
rebuilt once; SPEC-0882 rebuilds once more, to read dated resets. A file starting with the
`_MARKER` line needs no rebuild."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

from . import cursor_map as CM
from . import persona_gate as PG
from . import store

EXTEND_S = 1800         # a cut this long after `until` still belongs to the period
_FAMILY_RE = re.compile(r"opus|sonnet|haiku|fable")
_MARKER = {"rebuild": 2}        # the first line; it has no `id`, so it is no period


def periods_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "usage-limits.jsonl"


def read_periods(cfg) -> list[dict]:
    """The periods in the order they were first written; unreadable lines are skipped."""
    try:
        text = periods_path(cfg).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: dict = {}
    for line in text.splitlines():
        try:
            rec = json.loads(line)
            out[rec["id"]] = rec
        except (ValueError, TypeError, KeyError):
            continue
    return list(out.values())


def covering(cfg, reader: str, role: str, now: dt.datetime) -> dt.datetime | None:
    """SPEC-0874: the end of the latest open period that covers `reader`'s session: its backend
    (the newest session row's, else claude) and, for a model limit, `role`'s model. None when no
    period does."""
    ends = []
    for period in _periods_of(cfg, reader, role):
        until = PG._epoch(period.get("until"))
        if period.get("end") is not None or until is None or until <= now.timestamp():
            continue
        ends.append(until)
    return dt.datetime.fromtimestamp(max(ends), now.tzinfo) if ends else None


def _periods_of(cfg, reader: str, role: str) -> list[dict]:
    """The periods that concern `reader`'s session: its backend (the newest session row's, else
    claude) and, for a model limit, `role`'s model."""
    from . import conductor_cost as CC
    from . import launch as LA
    rows = CC.sessions(cfg, reader)
    backend = (rows[-1].get("runner") if rows else None) or "claude"
    model = str(LA.settings(cfg, role)["model"]).lower()
    return [p for p in read_periods(cfg) if p.get("backend") == backend
            and not (p.get("kind") == "model" and str(p.get("model")) not in model)]


def last_reset(cfg, reader: str, role: str, now: dt.datetime) -> dt.datetime | None:
    """SPEC-0881: the latest reset not after `now` of a live period that covered `reader`'s
    session (`end` when set, else `until` once passed), else None."""
    resets = []
    for period in _periods_of(cfg, reader, role):
        if period.get("source") != "live":
            continue
        end = period.get("end")
        at = PG._epoch(period.get("until") if end is None else end)
        if at is not None and at <= now.timestamp():
            resets.append(at)
    return dt.datetime.fromtimestamp(max(resets), now.tzinfo) if resets else None


def clock_words(when, now: dt.datetime) -> str:
    """`when` (an ISO string or a datetime) as local `HH:MM`, with the date when it is not
    today; `?` when unreadable."""
    try:
        at = dt.datetime.fromisoformat(when) if isinstance(when, str) else when
        at = at.astimezone(now.tzinfo)
    except (TypeError, ValueError, AttributeError):
        return "?"
    return at.strftime("%H:%M" if at.date() == now.date() else "%Y-%m-%d %H:%M")


# ---- what a run says --------------------------------------------------------------------------

def run_identity(result) -> tuple[str | None, str | None]:
    """`(campaign, run)` from the run folder, the parent of `raw_path`; campaign None for a run
    of no campaign."""
    raw = getattr(result, "raw_path", None)
    if raw is None:
        return None, None
    d = Path(raw).parent
    return (d.parent.parent.name if d.parent.name == "runs" else None), d.name


def _record(result) -> dict:
    """The run's `run.json`, {} when there is none."""
    raw = getattr(result, "raw_path", None)
    return {} if raw is None else PG._read_json(Path(raw).parent / "run.json")


def _message(result) -> tuple[str, dict]:
    obj = PG._raw_result(getattr(result, "raw_path", None)) or {}
    msg = obj.get("result") if isinstance(obj.get("result"), str) else \
        str(getattr(result, "result_text", "") or "")
    return msg.strip(), obj


def kind_of(text: str) -> str:
    """The kind of an account limit's message; `unknown` when it does not say."""
    low = text.lower()
    if "weekly" in low:
        return "weekly"
    if re.search(r"\b5[- ]hour\b|session limit", low):
        return "five_hour"
    if re.search(r"out of usage|\bcredits?\b|feature_unavailable", low):
        return "credits"
    return "unknown"


def model_of(message: str) -> str | None:
    """The model family when `message` is the limit of one model (SPEC-0756), else None."""
    low = message.strip().lower()
    if "\n" in low or len(low) > PG.LIMIT_MESSAGE_MAX or "rate limit" in low \
            or low.startswith("api error"):
        return None
    found = PG._MODEL_LIMIT_RE.search(low)
    return _FAMILY_RE.match(found.group(0)).group(0) if found else None


def _backend_of_wording(text: str) -> str:
    return "claude" if PG._CLAUDE_LIMIT_RE.search(text) else "cursor"


def _cursor_ids(cfg) -> set[str]:
    """The model ids of the cursor map's aliases and the non-Claude ids of the SDK catalog."""
    ids = {str(k) for k in CM.load_sdk_models() if k != "default"}
    try:
        ids.update(CM._flatten(CM.load_cursor_map(cfg))[1].values())
    except Exception:                           # noqa: BLE001 — the catalog still tells
        pass
    return {i.lower() for i in ids if not i.lower().startswith("claude-")}


def _backend_of_run(cfg, record: dict, text: str) -> str:
    """The recorded backend, else what the recorded model says, else what the wording says."""
    if record.get("backend"):
        return record["backend"]
    model = str(record.get("model") or "").strip().lower()
    if _FAMILY_RE.fullmatch(model) or model.startswith("claude-"):
        return "claude"
    if model and (model.startswith(("grok-", "composer-"))
                  or any(model == i or model.startswith(i + "-") for i in _cursor_ids(cfg))):
        return "cursor"
    return _backend_of_wording(text)


def _cut_time(rec: dict, now: float) -> float:
    start, took = PG._epoch(rec.get("started_at")), rec.get("duration_s")
    if start is None or not isinstance(took, (int, float)):
        return now
    return min(now, start + took)


# ---- writing ----------------------------------------------------------------------------------

def _failed(cfg, where: str, e: Exception) -> None:
    from .queue import journal
    journal(cfg, "usage_limit_record_failed", where=where, error=f"{type(e).__name__}: {e}"[:500])


def _append(cfg, period: dict) -> None:
    path = periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(period) + "\n").encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            line = b"\n" + line            # never glue a record to a torn last line
        os.write(fd, line)
    finally:
        os.close(fd)


def _event(period: dict, *, ended: bool) -> tuple[str, dict]:
    data = {k: period.get(k) for k in ("backend", "kind", "model", "reset_at", "until")}
    if not ended:
        return "usage_limit_started", data
    data.update({k: period.get(k) for k in ("start", "end", "resumed_at", "recovery")},
                runs_cut=len(period.get("cut_runs") or []))
    return "usage_limit_ended", data


def _emit(cfg, events: list) -> None:
    from . import events as EV
    for etype, data in events:
        try:
            EV.append(cfg, etype, by="queue", data=data)
        except Exception as e:                  # noqa: BLE001 — recording never fails a step
            _failed(cfg, etype, e)


def recovery(cfg, period: dict, upto: float) -> list[dict]:
    """What brought the work back between `start` and `upto`: resumes of cut campaigns, runner
    starts after a stop or crash, and the first successful run. Resumes are read from the
    campaigns' ledgers (the source of the `resumed` events, which are projected only later)."""
    from .queue import read_journal
    start = PG._epoch(period.get("start"))
    cut = {r.get("campaign") for r in period.get("cut_runs") or [] if r.get("campaign")}
    out = []

    def add(ts, by, what, campaign=None):
        at = PG._epoch(ts)
        if at is not None and start <= at <= upto:
            out.append({"ts": ts, "by": by, "what": what, "campaign": campaign})

    for cid in sorted(cut):
        for ev in store.read_ledger(cfg, cid, types=["resume"]):
            by = ev.get("by")
            by = "runner" if by in ("queue", "tick", "nw", "runner") else \
                "conductor" if by == "conductor" else "human"
            add(ev.get("ts"), by, "resumed", cid)
    last = None
    for row in read_journal(cfg):
        if row.get("kind") not in ("start", "stop", "crash"):
            continue
        # a start after a start is a runner that died silently; a code reload is no recovery
        if row["kind"] == "start" and last is not None \
                and not (last["kind"] == "stop" and last.get("reason") == "code_changed"):
            add(row.get("ts"), "runner", "restarted")
        last = row
    if period.get("resumed_at"):
        out.append({"ts": period["resumed_at"], "by": "runner", "what": "work_resumed",
                    "campaign": None})
    return sorted(out, key=lambda r: PG._epoch(r["ts"]))


def _set_recovery(cfg, period: dict, upto: float) -> None:
    try:
        period["recovery"] = recovery(cfg, period, upto)
    except Exception as e:                      # noqa: BLE001 — the period is written anyway
        _failed(cfg, "recovery", e)


def _close(cfg, period: dict, now: float, events: list, resumed: float | None = None) -> None:
    until = PG._epoch(period["until"])
    if resumed is not None:
        period["resumed_at"] = PG._iso(resumed)
    period["end"] = PG._iso(until if resumed is None else min(until, resumed))
    _set_recovery(cfg, period, now if resumed is None else resumed)
    _append(cfg, period)
    if period["source"] == "live":              # a backfilled period never wakes a follower
        events.append(_event(period, ended=True))


def _new_period(backend, kind, model, at: float, source: str) -> dict:
    stamp = PG._iso(at)
    return {"id": ":".join(x for x in (backend, kind, model, stamp) if x), "backend": backend,
            "kind": kind, "model": model, "start": stamp, "last_cut": stamp, "reset_at": None,
            "until": stamp, "end": None, "resumed_at": None, "cut_runs": [], "recovery": [],
            "source": source}


def _add_cut(period: dict, campaign, run, at: float, reset: float | None, until: float) -> None:
    period["cut_runs"].append({"campaign": campaign, "run": run})
    period["start"] = PG._iso(min(PG._epoch(period["start"]), at))
    period["last_cut"] = PG._iso(max(PG._epoch(period["last_cut"]), at))
    period["until"] = PG._iso(max(PG._epoch(period["until"]), until))
    if reset is not None:
        period["reset_at"] = PG._iso(reset)


def note_cut(cfg, *, campaign, run, backend: str, kind: str, model: str | None, at: float,
             reset: float | None, until: float, now: float) -> None:
    """Fold one cut run into its backend's period (a run already listed is left alone)."""
    events: list = []
    try:
        with PG._rate_lock(cfg):
            _backfill_locked(cfg, now)          # before the first line of its own
            periods = read_periods(cfg)
            key = {"campaign": campaign, "run": run}
            if any(key in p.get("cut_runs", []) for p in periods):
                return
            period = next((p for p in reversed(periods) if p.get("end") is None
                           and (p["backend"], p["kind"], p.get("model")) == (backend, kind, model)),
                          None)
            if period is not None and at > PG._epoch(period["until"]) + EXTEND_S:
                _close(cfg, period, now, events)
                period = None
            fresh = period is None
            if fresh:
                period = _new_period(backend, kind, model, at, "live")
            _add_cut(period, campaign, run, at, reset, until)
            _append(cfg, period)
            if fresh:
                events.append(_event(period, ended=False))
    finally:
        _emit(cfg, events)                      # what was written, also when a later write fails


def note_wall(cfg, result, now: float, until: float, *, campaign=None, run=None) -> None:
    """A run cut by an account limit, for which a pause until `until` was taken. A dated reset
    holds the period until itself (SPEC-0882), past the pause. Never raises."""
    if result is None:
        return
    try:
        found_campaign, found_run = run_identity(result)
        campaign, run = campaign or found_campaign, run or found_run
        if run is None:
            return
        msg, obj = _message(result)
        text = "\n".join([msg, str(getattr(result, "result_text", "") or ""),
                          str(obj.get("error_message") or "")])
        if obj.get("cost_error") == "feature_unavailable" and not str(obj.get("result") or ""):
            text += "\nfeature_unavailable"
        rec = _record(result)
        at = _cut_time(rec, now)
        dated = PG.dated_reset(PG._limit_message(result, obj), at)
        if dated is not None:
            until = max(until, dated + PG.RESET_MARGIN_S)
        note_cut(cfg, campaign=campaign, run=run,
                 backend=_backend_of_run(cfg, rec, text), kind=kind_of(text),
                 model=None, at=at, reset=PG.named_reset(msg, at), until=until, now=now)
    except Exception as e:                      # noqa: BLE001 — recording never fails a step
        _failed(cfg, "cut", e)


def note_run(cfg, result, *, campaign=None, started: float | None = None, now=None) -> None:
    """After any persona run: a limit of one model is a cut; a success resumes the periods of its
    backend (and model) whose last cut it started after. Never raises."""
    if result is None or getattr(result, "interrupted", False):
        return
    try:
        now_e = PG._now_epoch(now)
        rec = _record(result)
        if result.is_error:
            msg, _ = _message(result)
            model = None if getattr(result, "timed_out", False) else model_of(msg)
            found_campaign, run = run_identity(result)
            if model is None or run is None:
                return
            at = _cut_time(rec, now_e)
            reset = PG.named_reset(msg, at)
            note_cut(cfg, campaign=campaign or found_campaign, run=run,
                     backend=rec.get("backend") or "claude", kind="model", model=model, at=at,
                     reset=reset, until=reset or at + PG.USAGE_PAUSE_S, now=now_e)
        elif int(result.exit_code or 0) == 0:
            begun = PG._epoch(rec.get("started_at"))
            _note_resume(cfg, rec.get("backend"), str(rec.get("model") or "").lower(),
                         started if begun is None else begun, now_e)
    except Exception as e:                      # noqa: BLE001
        _failed(cfg, "run", e)


def _resumes(period: dict, backend: str, model: str, started: float) -> bool:
    # a closed backfilled period stays without a resume: old successful runs name no backend
    waiting = period.get("end") is None or (period.get("resumed_at") is None
                                            and period.get("source") == "live")
    return waiting and period["backend"] == backend and started > PG._epoch(period["last_cut"]) \
        and (period["kind"] != "model" or period["model"] in model)


def _note_resume(cfg, backend, model: str, started: float | None, now: float) -> None:
    if backend is None or started is None or not periods_path(cfg).exists():
        return
    events: list = []
    try:
        with PG._rate_lock(cfg):
            for period in read_periods(cfg):
                if not _resumes(period, backend, model, started):
                    continue
                if period.get("end") is None:
                    _close(cfg, period, now, events, resumed=started)
                    continue
                period["resumed_at"] = PG._iso(started)     # closed without a run: no second event
                _set_recovery(cfg, period, started)
                _append(cfg, period)
    finally:
        _emit(cfg, events)


def tick(cfg, now=None) -> None:
    """Build the past periods when there is no file yet (or rebuild an old one, once), and close
    those 30 minutes past `until`.
    Never raises."""
    events: list = []
    try:
        now_e = PG._now_epoch(now)
        with PG._rate_lock(cfg):
            _backfill_locked(cfg, now_e)
            for period in read_periods(cfg):
                if period.get("end") is None and now_e > PG._epoch(period["until"]) + EXTEND_S:
                    _close(cfg, period, now_e, events)
    except Exception as e:                      # noqa: BLE001 — recording never fails a tick
        _failed(cfg, "tick", e)
    _emit(cfg, events)                          # the periods already closed


# ---- backfill and rebuild (once) -----------------------------------------------------------------------

def _old_failures(cfg) -> list[tuple]:
    """`(at, backend, kind, model, campaign, run, reset)` of each `run_failed` event with the
    wording of an account or model limit."""
    from . import events as EV
    out = []
    for ev in EV.read_since(cfg, 0, types=["run_failed"]):
        data = ev.get("data") or {}
        at, msg = PG._epoch(ev.get("ts")), str(data.get("error") or "").strip()
        run = data.get("run_id")
        if at is None or run is None or data.get("timed_out"):
            continue
        low = msg.lower()
        model = model_of(msg)
        if model is None and not (PG._USAGE_RE.search(low) or (
                PG._ACCOUNT_LIMIT_RE.search(low) and "\n" not in msg
                and len(msg) <= PG.LIMIT_MESSAGE_MAX)):
            continue
        cid = ev.get("campaign")
        record = PG._read_json(store.runs_dir(cfg, cid) / str(run) / "run.json") if cid else {}
        out.append((at, "claude" if model else _backend_of_run(cfg, record, msg),
                    "model" if model else kind_of(msg), model, cid, str(run),
                    PG.named_reset(msg, at)))
    return sorted(out, key=lambda f: f[0])


def _old_waits(cfg) -> list[tuple]:
    """`(start, end)` of the ledgers' `rate_limited` waits."""
    out = []
    for st in store.list_campaigns(cfg, include_terminal=True):     # most have finished since
        begun = None
        for ev in store.read_ledger(cfg, st["id"], types=["wait", "transition", "run.start"]):
            at = PG._epoch(ev.get("ts"))
            if at is None:
                continue
            if begun is not None:
                out.append((begun, at))
            begun = at if ev["type"] == "wait" and ev.get("detail") == "rate_limited" else None
        if begun is not None:
            out.append((begun, begun))
    return sorted(out)


def _group_until(period: dict, waits: list) -> float:
    """The reset time, else the end of the last `rate_limited` wait overlapping the group, else
    the last cut plus the pause."""
    reset = PG._epoch(period.get("reset_at"))
    if reset is not None:
        return reset
    start, last = PG._epoch(period["start"]), PG._epoch(period["last_cut"])
    reach, end = last + PG.USAGE_PAUSE_S, None
    for a, b in waits:
        if a <= reach and b >= start:
            reach, end = max(reach, b), b if end is None else max(end, b)
    return last + PG.USAGE_PAUSE_S if end is None else max(end, last)


def _past_periods(cfg, now: float, skip: list) -> list[dict]:
    """The periods of the past from what is already recorded, without the cut runs in `skip`."""
    waits = _old_waits(cfg)
    periods, current = [], {}
    for at, backend, kind, model, campaign, run, reset in _old_failures(cfg):
        key, cut = (backend, kind, model), {"campaign": campaign, "run": run}
        if cut in skip or any(cut in p["cut_runs"] for p in periods):
            continue
        period = current.get(key)
        if period is None or at > PG._epoch(period["until"]) + EXTEND_S:
            period = current[key] = _new_period(backend, kind, model, at, "backfill")
            periods.append(period)
        _add_cut(period, campaign, run, at, reset, at)
        period["until"] = PG._iso(_group_until(period, waits))
    for period in periods:
        until = PG._epoch(period["until"])
        if now > until + EXTEND_S:
            period["end"] = period["until"]
            _set_recovery(cfg, period, until + EXTEND_S)    # when a tick would have closed it
    return periods


def _write(cfg, periods: list) -> None:
    from ..export import _atomic_write
    path = periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, "".join(json.dumps(p) + "\n" for p in [_MARKER, *periods]))


def _marked(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.readline().strip() == json.dumps(_MARKER).encode()


def _rebuild(cfg, now: float) -> None:
    """Compute the backfilled periods again and copy the live ones; the old file is kept."""
    path = periods_path(cfg)
    kept = path.with_name(f"{path.name}.before-rebuild-{_MARKER['rebuild']}")
    if not kept.exists():
        part = path.with_name(kept.name + ".part")      # never a half copy under the kept name
        shutil.copyfile(path, part)
        os.replace(part, kept)
    old = read_periods(cfg)
    live = [p for p in old if p.get("source") == "live"]
    past = [p for p in old if p.get("source") != "live"]
    rebuilt = _past_periods(cfg, now, [c for p in live for c in p.get("cut_runs") or []])
    listed = [c for p in live + rebuilt for c in p.get("cut_runs") or []]
    gone = [p for p in past if not any(c in listed for c in p.get("cut_runs") or [])]
    for was in past:
        if not was.get("resumed_at") or not was.get("cut_runs"):
            continue
        for period in rebuilt:
            if period["backend"] == was["backend"] and was["cut_runs"][-1] in period["cut_runs"]:
                resumed = PG._epoch(was["resumed_at"])
                period["resumed_at"] = was["resumed_at"]
                period["end"] = PG._iso(min(PG._epoch(period["until"]), resumed))
                _set_recovery(cfg, period, resumed)
    periods = {p["id"]: p for p in gone + rebuilt + live}       # a live one wins its id
    _write(cfg, sorted(periods.values(), key=lambda p: PG._epoch(p["start"])))


def _backfill_locked(cfg, now: float) -> None:
    """Write the file from what is already recorded, once (also when empty), and rebuild once a
    file without the marker. A failed rebuild is journalled and leaves the file. No events."""
    path = periods_path(cfg)
    if not path.exists():
        _write(cfg, _past_periods(cfg, now, []))
        return
    try:
        if not _marked(path):
            _rebuild(cfg, now)
    except Exception as e:                      # noqa: BLE001 — the caller still records
        _failed(cfg, "rebuild", e)
