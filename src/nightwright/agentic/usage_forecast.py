"""SPEC-0900: whether a run is expected to fit under its backend's usage limits.

`<agentic>/usage-runs.jsonl` keeps the cost and duration of every finished run. A persona's
estimate is their 80th percentile, and a window's rate (points per dollar) is learned from the
windows that ended (`rates` in `usage-levels.json`). `Fit` is one dispatch gate's forecast; the
held periods (`holds` in `usage-levels.json`) are what the views and the timeline show. Both
files are written under `usage-levels.lock`. A failure is journalled: it never fails a run and
holds nothing."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from ..export import _atomic_write
from . import persona_gate as PG
from . import store
from . import usage_levels as ULV

MAX_LINES = 4000                # past this the run file is cut to `KEEP_LINES` per persona
KEEP_LINES = 200                # also how many of a persona's newest lines an estimate reads
MIN_VALUES = 10                 # fewer recorded values: the default
DEFAULTS = {"implementer": (1.45, 960), "spec_writer": (0.70, 180),
            "conflict_resolver": (0.70, 820)}           # (cost USD, duration s)
OTHER_DEFAULT = (0.65, 180)
RATE = {"five_hour": 1.2, "seven_day": 0.09}            # points of the window per dollar
RATE_OBSERVATIONS = {"five_hour": 5, "seven_day": 1}    # how many make a learned rate
MIN_RISE = {"five_hour": 20, "seven_day": 10}           # points an observed window rose by
MIN_COST_USD = 10
KEEP_RATES = 20
KEEP_PERIODS = 200
CEILING = 99                    # percent
MIN_LEFT_S = 60                 # the least a live run is expected to run on


def runs_path(cfg) -> Path:
    return store.agentic_dir(cfg) / "usage-runs.jsonl"


def hold_on(cfg) -> bool:
    """`agentic.usage_hold`, on by default; an invalid value (rejected by
    `validate_runner_cfg`) reads as on."""
    return ((cfg or {}).get("agentic") or {}).get("usage_hold") is not False


# ---- recorded runs ----------------------------------------------------------------------------

def _rows(lines) -> list[dict]:
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("backend"), str) \
                and isinstance(row.get("persona"), str) \
                and (ULV._number(row.get("cost_usd")) or 0) > 0:
            out.append(row)
    return out


def _lines(cfg) -> list[str]:
    try:
        return runs_path(cfg).read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []


def read_runs(cfg) -> list[dict]:
    return _rows(_lines(cfg))


def _newest(rows: list[dict]) -> list[dict]:
    """The newest `KEEP_LINES` rows per backend and persona, in file order."""
    seen: dict = {}
    out = []
    for row in reversed(rows):
        key = (row["backend"], row["persona"])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= KEEP_LINES:
            out.append(row)
    return out[::-1]


def note_run(cfg, req, result, now=None) -> None:
    """Add the line of a finished run, once per `(campaign, run_id)`. A run without cost, an
    interrupted one and one cut by a usage limit add none. Never raises."""
    try:
        cost = ULV._number(result.cost_usd)
        if not cost or cost < 0 or result.interrupted or PG.is_usage_exhausted(result):
            return
        run_dir = Path(req.run_dir)
        if run_dir.parent.name == "runs" \
                and run_dir.parent.parent.parent == store.campaigns_dir(cfg):
            campaign, run_id = run_dir.parent.parent.name, run_dir.name
        else:                                       # a run outside a campaign
            campaign, run_id = None, str(run_dir)
        row = {"at": PG._now_epoch(now), "campaign": campaign, "run_id": run_id,
               "persona": req.persona, "backend": result.backend or "claude", "cost_usd": cost,
               "duration_s": result.duration_s or None}
        line = json.dumps(row, sort_keys=True)
        with ULV._lock(cfg):
            lines = _lines(cfg)
            rows = _rows(lines)
            if any(r.get("campaign") == campaign and r.get("run_id") == run_id for r in rows):
                return
            if len(lines) >= MAX_LINES:
                kept = [json.dumps(r, sort_keys=True) for r in _newest(rows + [row])]
                _atomic_write(runs_path(cfg), "\n".join(kept) + "\n", encoding="utf-8")
                return
            fd = os.open(runs_path(cfg), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                size = os.fstat(fd).st_size
                if size and os.pread(fd, 1, size - 1) != b"\n":     # a line cut by a crash
                    line = "\n" + line
                os.write(fd, (line + "\n").encode())
            finally:
                os.close(fd)
    except Exception as e:                          # noqa: BLE001 - never fails a run
        ULV._journal(cfg, e)


# ---- estimates --------------------------------------------------------------------------------

def percentile_80(values: list) -> float:
    """The 80th percentile, nearest rank."""
    ordered = sorted(values)
    return ordered[math.ceil(len(ordered) * 4 / 5) - 1]


def estimate(rows: list[dict], backend: str, persona: str) -> tuple[float, float]:
    """`(cost USD, duration s)` a run of `persona` on `backend` is expected to take."""
    mine = [r for r in rows if r["backend"] == backend and r["persona"] == persona][-KEEP_LINES:]
    out = []
    for key, default in zip(("cost_usd", "duration_s"), DEFAULTS.get(persona, OTHER_DEFAULT)):
        values = [v for r in mine if (v := ULV._number(r.get(key))) is not None and v > 0]
        out.append(percentile_80(values) if len(values) >= MIN_VALUES else default)
    return out[0], out[1]


def rate(rates: dict, backend: str, window: str) -> float:
    """Points of `window` per dollar: learned, kept between half and twice the default."""
    default = RATE[window]
    values = [v for v in rates.get(f"{backend}:{window}") or [] if ULV._number(v) is not None]
    if len(values) < RATE_OBSERVATIONS[window]:
        return default
    return min(max(percentile_80(values), default / 2), default * 2)


def observe(cfg, doc: dict, closed: list) -> None:
    """Keep what each replaced window `(backend, window, record)` cost per point, in `doc`
    (the levels document, under its lock). Never raises."""
    try:
        rows = read_runs(cfg) if closed else []
        for backend, window, rec in closed:
            if window not in RATE or rec.get("first_percent") is None \
                    or rec.get("percent") is None:
                continue
            rise = rec["percent"] - rec["first_percent"]
            cost = sum(r["cost_usd"] for r in rows
                       if r["backend"] == backend
                       and rec["first_at"] <= (ULV._number(r.get("at")) or 0)
                       <= rec["reported_at"])
            if rise < MIN_RISE[window] or cost < MIN_COST_USD:
                continue
            key = f"{backend}:{window}"
            doc["rates"][key] = [*(doc["rates"].get(key) or []), rise / cost][-KEEP_RATES:]
    except Exception as e:                          # noqa: BLE001
        ULV._journal(cfg, e)


# ---- the fit ----------------------------------------------------------------------------------

class Fit:
    """One gate's forecast. The levels, rates, recorded runs and live runs are read at the
    first question; `admitted` collects what it let through."""

    def __init__(self, cfg, campaign_ids, now: float):
        self.cfg, self.ids, self.now = cfg, list(campaign_ids), now
        self.admitted: dict = {}                    # campaign -> [(backend, persona)]
        self._read = False

    def _load(self) -> None:
        if self._read:
            return
        self.windows: dict = {}
        for backend, window, rec in ULV.records(self.cfg):
            # SPEC-0899 keeps other windows too, some without a percent or a reset time: only
            # a window with a rate and both can be foretold
            if window in RATE and rec["percent"] is not None and rec["reset_at"] is not None:
                self.windows.setdefault(backend, {})[window] = rec
        self.live: list = []                        # (backend, persona, started)
        if self.windows:
            self.rows = read_runs(self.cfg)
            self.rates = ULV.load(self.cfg)["rates"]
            self.live = [(self._run_backend(cid, rid, persona), persona, started)
                         for cid, rid, persona, started
                         in PG.live_runs(self.cfg, self.ids, self.now)]
        self._read = True

    def _run_backend(self, cid, rid, persona) -> str:
        """From the run folder; a remote run has no `request.json` here until it ends, so the
        backend configured for it stands in."""
        run_dir = store.runs_dir(self.cfg, str(cid)) / str(rid)
        if (run_dir / "request.json").is_file():
            return ULV._backend(run_dir)
        try:
            from . import backend_preflight as BP
            return BP.spawn_backend(self.cfg, store.read_state(self.cfg, cid), persona)[0]
        except Exception:                           # noqa: BLE001
            return "claude"

    def _points(self, backend, window, rec, persona, ran: float | None = None) -> float:
        """What one run is expected to add to `window` before its reset; `ran` is how long a
        live one has run."""
        cost, duration = estimate(self.rows, backend, persona)
        points = cost * rate(self.rates, backend, window)
        left = rec["reset_at"] - self.now
        if left <= 0:                               # the window has reset: all of it counts
            return points
        if ran is not None:
            duration = max(duration - ran, MIN_LEFT_S)
        return points * min(1.0, left / duration)

    def admit(self, state: dict, persona: str) -> tuple[str, str] | None:
        """None when a run of `persona` for `state` fits (it then counts for the next ones),
        else the `(backend, window)` with the least room."""
        if not hold_on(self.cfg):
            return None
        self._load()
        if not self.windows:
            return None
        from . import backend_preflight as BP
        backend = BP.spawn_backend(self.cfg, state, persona)[0]
        windows = self.windows.get(backend)
        if not windows or any(rec.get("overage") for rec in windows.values()):
            return None
        live = [r for r in self.live if r[0] == backend]
        admitted = [p for runs in self.admitted.values() for b, p in runs if b == backend]
        room = {}
        for window, rec in windows.items():
            total = 0.0 if rec["reset_at"] <= self.now else rec["percent"]
            total += sum(self._points(backend, window, rec, p,
                                      max(0.0, self.now - (started or self.now)))
                         for _, p, started in live)
            total += sum(self._points(backend, window, rec, p) for p in [*admitted, persona])
            room[window] = CEILING - total
        full = [w for w in room if round(room[w], 6) < 0]
        # the probe: with only the weekly window full, one run brings a new level
        probe = full == ["seven_day"] and not live and not admitted \
            and self.now - windows["seven_day"]["reported_at"] > ULV.OLD_S
        if full and not probe:
            return backend, min(full, key=room.get)
        self.admitted.setdefault(state["id"], []).append((backend, persona))
        return None

    def release(self, cid: str) -> None:
        """Give back what a campaign's step, which will not run, was counted with."""
        self.admitted.pop(cid, None)


# ---- held periods -----------------------------------------------------------------------------

def _current(period: dict, now_e: float) -> bool:
    seen = PG._epoch(period.get("seen_at"))
    return period.get("end") is None and seen is not None and now_e - seen <= PG.HOLDS_FRESH_S


def current_holds(cfg, now=None) -> dict:
    """`{(backend, window): campaigns held}` of the current periods: open, and seen by a tick
    within `HOLDS_FRESH_S`."""
    now_e = PG._now_epoch(now)
    return {(p.get("backend"), p.get("window")): p.get("held") or 0
            for p in ULV.load(cfg)["holds"] if isinstance(p, dict) and _current(p, now_e)}


def note_holds(cfg, held: dict, now_e: float) -> None:
    """Keep the periods of one tick: `held` is `{(backend, window): campaign ids}`. Never
    raises."""
    try:
        if not held and not ULV.levels_path(cfg).exists():
            return
        with ULV._lock(cfg):
            doc = ULV.load(cfg)
            before = json.dumps(doc, sort_keys=True)
            at, opened = PG._iso(now_e), set(held)
            periods = [dict(p) for p in doc["holds"] if isinstance(p, dict)]
            for p in periods:
                if p.get("end") is not None:
                    continue
                key = (p.get("backend"), p.get("window"))
                if not _current(p, now_e):          # a runner stopped while holding
                    p["end"] = p.get("seen_at")
                elif key not in held:
                    p["end"] = at
                else:
                    opened.discard(key)
                    p.update(seen_at=at, held=len(held[key]),
                             campaigns=sorted(set(p.get("campaigns") or []) | held[key]))
            for backend, window in sorted(opened):
                periods.append({"id": f"usage-held:{backend}:{window}:{at}", "backend": backend,
                                "window": window, "start": at, "seen_at": at, "end": None,
                                "held": len(held[(backend, window)]),
                                "campaigns": sorted(held[(backend, window)])})
            doc["holds"] = periods[-KEEP_PERIODS:]
            ULV._save(cfg, doc, before)
    except Exception as e:                          # noqa: BLE001 - never fails a tick
        ULV._journal(cfg, e)
