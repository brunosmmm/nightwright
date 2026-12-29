"""Self-cleaning disk sweep (SPEC-0524): bounded retention for the leftovers of finished work.

Three sources grew without bound: finished campaigns' `runs/<n>-<persona>/stream.jsonl` (the
replay log, the bulk of `<agentic>/campaigns`), the full-suite sentinel's `<name>.logs/`, and
standalone gate-job records (SPEC-0381, swept only when someone ran `nw gate run`). The sweep
removes only what is finished and old: terminal campaigns' `tmp/` and replay logs, a killed spec
review's `tmp/` after one day (SPEC-0713), sentinel logs
older than the window (the newest `KEEP_NEWEST_LOGS` files always stay so the `NNN-` sequence
survives), and final gate jobs past `agentic.gate_jobs.retention_days`. Records that audit a
run (`run.json`, `result.json`, `request.json`, `prompt.md`, ledger, state) are never touched, and
neither is any live campaign's state. Settings: `agentic.disk_clean.{enabled,run_days,log_days,interval_s}`.

SPEC-0887: `leftovers` removes what a killed process left and the other removals miss, in live
campaigns too: only a folder inside nw's data folder or with nw's marker, whose owner is shown to
be gone and that no live process uses. A tick under temp pressure runs it (`low_space`), and the
hourly sweep does."""
from __future__ import annotations

import math
import os
import shutil
import stat
import time
from pathlib import Path

from . import gate_jobs as J
from . import runproc as RP
from . import store
from . import tmp_space as TS

DEFAULTS = {"enabled": True, "run_days": 14, "log_days": 14, "interval_s": 3600}
KEEP_NEWEST_LOGS = 40
STAMP = ".disk-clean"
LOW_STAMP = ".disk-clean-low"
LOW_EVERY_S = 300                   # SPEC-0887: the cleanup of a tick under temp pressure
_LISTED = 20                        # folders named in a `temp_removed` event
_MB = 1024 * 1024


def settings(cfg) -> dict:
    """`DEFAULTS` overlaid with `agentic.disk_clean`; a bad value falls back to its default."""
    raw = ((cfg.get("agentic") or {}).get("disk_clean")) or {}
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    if isinstance(raw.get("enabled"), bool):
        out["enabled"] = raw["enabled"]
    for k in ("run_days", "log_days", "interval_s"):
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
            out[k] = v
    return out


def _unlink(p: Path) -> int:
    try:
        n = p.stat().st_size
        p.unlink()
        return n
    except OSError:
        return 0


def _sweep_campaigns(cfg, cutoff: float, out: dict) -> None:
    for st in store.list_campaigns(cfg, include_terminal=True):
        if st.get("state") not in store.TERMINAL_STATES or not st.get("id"):
            continue
        cdir = store.campaign_dir(cfg, st["id"])
        tmp = store.campaign_tmp(cfg, st["id"])
        if tmp.exists() or tmp.is_symlink():
            out["bytes"] += _du(tmp)
            store.clear_campaign_tmp(cfg, st["id"])
            out["tmp_dirs"] += 1
        for f in (cdir / "runs").glob("*/stream.jsonl"):
            try:
                if not f.is_symlink() and f.stat().st_mtime < cutoff:
                    out["bytes"] += _unlink(f)
                    out["streams"] += 1
            except OSError:
                continue


# ---- what a killed process left (SPEC-0713, SPEC-0887) -------------------------------------

def _gone(pid, started) -> bool:
    """Whether the process of a record is shown to be gone; a record without a pid shows nothing."""
    return isinstance(pid, int) and not RP.wrapper_alive(
        {"wrapper_pid": pid, "wrapper_start_ticks": started})


def _dead_runs(cfg):
    """`run-<id>` folders of runs with no `run.end` whose wrapper and child group are gone."""
    for tmp in store.campaigns_dir(cfg).glob("*/tmp/run-*"):
        if tmp.parent.is_symlink():
            continue
        cdir, run_id = tmp.parent.parent, tmp.name[len("run-"):]
        proc = RP.read_json(cdir / "runs" / run_id / "proc.json")
        child = RP.read_json(cdir / "runs" / run_id / "child.json")
        if not (proc and proc.get("wrapper_pid") and child and child.get("pgid")) \
                or RP.wrapper_alive(proc) or RP.group_alive(child):
            continue
        if any(ev.get("run_id") == run_id
               for ev in store.read_ledger(cfg, cdir.name, types=["run.end"])):
            continue                                    # `sweep_campaign_tmp`'s
        yield tmp


def _dead_gates(cfg):
    """`gate-<seq>` folders whose owner record names a gone process, of a campaign with no live
    close job."""
    from . import remote_jobs as RJ
    for tmp in store.campaigns_dir(cfg).glob("*/tmp/gate-*"):
        if tmp.suffix == ".json" or tmp.parent.is_symlink():
            continue
        rec = RP.read_json(tmp.parent / f"{tmp.name}.json")
        if rec and _gone(rec.get("pid"), rec.get("started")) \
                and RJ.live_close(cfg, tmp.parent.parent.name) is None:
            yield tmp


def _dead_reviews(cfg, cutoff: float, low: bool):
    """The `tmp` of a killed spec review. A live run keeps it, and so does one newer than the
    cutoff, unless space is low and its process record shows it is gone."""
    root = store.agentic_dir(cfg) / "spec-reviews"
    if root.is_symlink():
        return
    for run_dir in root.glob("*"):
        try:
            if run_dir.is_symlink():
                continue
            proc = RP.read_json(run_dir / "proc.json")
            if run_dir.stat().st_mtime >= cutoff and not (low and proc and proc.get("wrapper_pid")):
                continue
            if RP.wrapper_alive(proc) or RP.group_alive(RP.read_json(run_dir / "child.json")):
                continue
        except OSError:
            continue
        yield run_dir / "tmp"


def _dead_marked():
    """The marked `nw-*` folders of the temp folder whose maker is gone. The name alone never
    counts: the marker must name this very folder."""
    for folder in Path(os.environ.get("TMPDIR") or "/tmp").glob("nw-*"):
        marker = folder / TS.MARKER
        if marker.is_symlink() or not marker.is_file():
            continue
        rec = RP.read_json(marker)
        if rec and rec.get("schema") == TS.MADE_SCHEMA \
                and rec.get("path") == os.path.realpath(folder) \
                and _gone(rec.get("pid"), rec.get("started")):
            yield folder


def _ours(p: Path) -> bool:
    """A real folder of this user (a link is none)."""
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def leftovers(cfg, *, reason: str, now: float | None = None) -> dict:
    """Remove what killed processes left and emit `temp_removed` (`reason`: `low_space` or
    `sweep`) when something went; `{count, bytes, mb, folders}`. Never raises."""
    now = time.time() if now is None else now
    out = {"count": 0, "bytes": 0, "mb": 0, "folders": []}
    if not settings(cfg)["enabled"]:
        return out
    found = []
    for source in (lambda: _dead_runs(cfg), lambda: _dead_gates(cfg),
                   lambda: _dead_reviews(cfg, now - 86400, reason == "low_space"), _dead_marked):
        try:
            found += [p for p in source() if _ours(p)]
        except Exception:       # one source that cannot be read must not stop the others
            continue
    try:
        users = TS.folder_users(found, skip=TS.own_pids(cfg)) if found else None
        if users is None:       # nothing found, or nobody can say who uses it
            return out
        for p in found:
            if users[0][p]:
                continue
            size = _du(p)
            shutil.rmtree(p, ignore_errors=True)
            if p.exists():
                continue
            if p.name.startswith("gate-"):
                _unlink(p.parent / f"{p.name}.json")
            out["count"] += 1
            out["bytes"] += size
            out["folders"].append({"path": str(p), "mb": round(size / _MB)})
        out["mb"] = round(out["bytes"] / _MB)
        if out["count"]:
            from . import events as EV          # lazy: events imports the queue lazily
            EV.append(cfg, "temp_removed", data={
                "reason": reason, "count": out["count"], "mb": out["mb"],
                "folders": out["folders"][:_LISTED]})
    except Exception:           # a cleanup must never break the runner tick
        pass
    return out


def low_space(cfg, *, now: float | None = None) -> dict | None:
    """The cleanup of a tick that found temp pressure, at most once every `LOW_EVERY_S`;
    its result when something was removed, else None."""
    now = time.time() if now is None else now
    stamp = store.agentic_dir(cfg) / LOW_STAMP
    try:
        if now - stamp.stat().st_mtime < LOW_EVERY_S:
            return None
    except OSError:
        pass
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    except OSError:             # no room for the stamp is no reason to keep the leftovers
        pass
    out = leftovers(cfg, reason="low_space", now=now)
    return out if out["count"] else None


def _du(p: Path) -> int:
    total = 0
    for f in ([p] if p.is_file() else p.rglob("*")):
        try:
            if f.is_file() and not f.is_symlink():
                total += f.stat().st_size
        except OSError:
            pass
    return total


def _sweep_sentinel_logs(cfg, cutoff: float, out: dict) -> None:
    for logs in (store.agentic_dir(cfg) / "sentinel").glob("*.logs"):
        files = []
        for f in logs.iterdir():
            try:
                if f.is_file() and not f.is_symlink():
                    files.append((f.stat().st_mtime, f))
            except OSError:
                pass
        files.sort(key=lambda t: t[0], reverse=True)
        for mtime, f in files[KEEP_NEWEST_LOGS:]:
            if mtime < cutoff:
                out["bytes"] += _unlink(f)
                out["logs"] += 1


def sweep(cfg, *, now: float | None = None, force: bool = False,
          run_days: float | None = None) -> dict:
    """Run one sweep; `{ran, bytes, tmp_dirs, streams, logs, gate_jobs}`. Rate-limited to one
    per `interval_s` (a stamp file in the agentic dir) unless `force`; never raises."""
    now = time.time() if now is None else now
    s = settings(cfg)
    out = {"ran": False, "bytes": 0, "tmp_dirs": 0, "streams": 0, "logs": 0, "gate_jobs": 0}
    if not s["enabled"] and not force:
        return out
    stamp = store.agentic_dir(cfg) / STAMP
    try:
        if not force and now - stamp.stat().st_mtime < s["interval_s"]:
            return out
    except OSError:
        pass
    out["ran"] = True
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
        rd = s["run_days"] if run_days is None else run_days
        _sweep_campaigns(cfg, now - rd * 86400, out)
        left = leftovers(cfg, reason="sweep", now=now)
        out["bytes"] += left["bytes"]
        out["tmp_dirs"] += left["count"]
        _sweep_sentinel_logs(cfg, now - s["log_days"] * 86400, out)
        out["gate_jobs"] = len(J.gc(cfg, now))
    except Exception as e:  # a sweep must never break the runner tick
        out["error"] = f"{type(e).__name__}: {e}"
    return out
