"""SPEC-0886: how often a shared file made a repair needed in the project's past campaigns, and
what the repair cost. What a merged campaign did is read once, from its ledger and the base's
commits, into `<data_dir>/agentic/ordering_history.json`: a derived cache, rebuilt when damaged."""
from __future__ import annotations

import json
import statistics
import time
from bisect import bisect_left
from datetime import datetime
from pathlib import Path

from . import gitops as git
from . import ordering as O
from . import store

SCHEMA = "nw.queue.order_history.v1"
WINDOW_S = 60 * 86400
#: a campaign whose commits are not on the local base yet is read again for this long
SETTLE_S = 86400
_TYPES = ("transition", "rebase_resolved", "finding", "park", "run.end")
_CONFLICT_TITLES = ("rebase conflict", "conflict resolver did not resolve")


def cache_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / "agentic" / "ordering_history.json"


def load(cfg) -> dict:
    """`{campaign id: row}` of the cache; empty when it is missing or damaged."""
    try:
        doc = json.loads(cache_path(cfg).read_text(encoding="utf-8"))
        if doc["schema"] != SCHEMA:
            return {}
        return {cid: row for cid, row in doc["campaigns"].items()
                if {"project", "start", "merged", "files", "conflicts", "repairs"} <= set(row)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}


def _ts(event: dict) -> float:
    return datetime.fromisoformat(str(event["ts"]).replace("Z", "+00:00")).timestamp()


def _parked_files(event: dict) -> list:
    """The files of a `rebase_conflict` park: its list, else the one in `detail` (older events)."""
    if event.get("conflicts"):
        return [str(p) for p in event["conflicts"]]
    _head, found, tail = str(event.get("detail") or "").partition("conflicts: ")
    if not found:
        return []
    lines = tail.split(" (resolver:")[0].splitlines()
    return [p.strip().rstrip(")") for p in (lines[0] if lines else "").split(", ") if p.strip()]


def read_events(events: list) -> dict:
    """`start`, `merged`, `conflicts` `[(ts, files)]` and `repairs` `[(ts, seconds)]` of one
    campaign's ledger."""
    start = merged = parked = None
    conflicts, repairs = [], []
    for ev in events:
        kind = ev.get("type")
        if kind == "transition":
            to = ev.get("to")
            if to == "IMPLEMENTING" and start is None:
                start = _ts(ev)
            elif to == "MERGED":
                merged = _ts(ev)
            if to == "PARKED" and ev.get("reason") == "rebase_conflict":
                parked = _ts(ev) if parked is None else parked
            elif to != "PARKED" and parked is not None:
                repairs.append([parked, _ts(ev) - parked])
                parked = None
        elif kind == "rebase_resolved":
            conflicts.append([_ts(ev), list(ev.get("conflicts") or [])])
        elif kind == "finding":
            if ev.get("gate") == "rebase" and str(ev.get("title") or "").startswith(
                    _CONFLICT_TITLES):
                conflicts.append([_ts(ev), list(ev.get("files") or [])])
        elif kind == "park":
            if "rebase_conflict" in (ev.get("reason"), ev.get("escalated_from")):
                conflicts.append([_ts(ev), _parked_files(ev)])
        elif kind == "run.end" and ev.get("persona") == "conflict_resolver":
            repairs.append([_ts(ev), float(ev.get("duration_s") or 0.0)])
    return {"start": start, "merged": merged, "conflicts": conflicts, "repairs": repairs}


def _commit_files(root: str, base: str) -> dict:
    """`{campaign id: paths}` of the base's non-merge `nw(<id>)` commits."""
    out = git.git(root, "-c", "core.quotepath=false", "log", "--no-merges", "--no-renames",
                  "--basic-regexp", "--grep=^nw(", "--format=%x01%s", "--name-only", base, "--").stdout
    found: dict = {}
    for block in out.split("\x01")[1:]:
        subject, *paths = block.split("\n")
        if subject.startswith("nw(") and ")" in subject:
            found.setdefault(subject[3:subject.index(")")], set()).update(p for p in paths if p)
    return found


def _base_in(root: str, *wanted) -> str:
    """The first of `wanted` that names a commit in `root`: a project's base need not exist in
    every repo its campaigns used. The first one when none does, so that `git log` says why."""
    for base in wanted:
        if base and git.git(root, "rev-parse", "--verify", "-q", f"{base}^{{commit}}",
                            check=False).returncode == 0:
            return base
    return next(base for base in wanted if base)


def update(cfg, states: dict, bases: dict, *, now=None, progress=None, problems=None) -> dict:
    """The cache with every `MERGED` campaign of `states` in the projects of `bases`
    (`{project: base or None}`) read. A state's `_project` names its project when it has none.
    A campaign whose ledger or repo cannot be read is left out, to be tried again, and named in
    `problems`; so is a cache that cannot be written."""
    now = time.time() if now is None else now
    progress = progress or (lambda: None)
    rows = load(cfg)
    logs: dict = {}                       # (root, base) -> commits, or why they are unread
    failed: dict = {}                     # why -> campaign ids
    changed = False
    for cid, state in states.items():
        project = state.get("_project") or state.get("project")
        if state.get("state") != "MERGED" or project not in bases or cid in rows:
            continue
        progress()
        try:
            read = read_events(store.read_ledger(cfg, cid, types=_TYPES))
            files: set = set()
            repo = state.get("repo") or {}
            root = repo.get("root")
            recent = read["merged"] is not None and now - read["merged"] < WINDOW_S
            if recent and root and Path(root).is_dir():
                base = bases[project] or repo.get("base") or "main"
                if (root, base) not in logs:
                    try:
                        found = _base_in(str(root), base, repo.get("base"), "main")
                        logs[(root, base)] = _commit_files(str(root), found)
                    except Exception as e:          # noqa: BLE001 — one try for each repo
                        logs[(root, base)] = e
                if isinstance(logs[(root, base)], Exception):
                    raise logs[(root, base)]
                files = logs[(root, base)].get(cid, set())
                if not files and now - read["merged"] < SETTLE_S:
                    continue
        except Exception as e:                      # noqa: BLE001 — the others are still read
            failed.setdefault(f"{type(e).__name__}: {e}", []).append(cid)
            continue
        rows[cid] = {"project": project, **read, "files": sorted(files)}
        changed = True
    if problems is not None:
        for why, ids in failed.items():
            more = f" and {len(ids) - 1} more" if len(ids) > 1 else ""
            problems.append(f"past conflicts unread for {ids[0]}{more}: {why}")
    if changed:
        path = cache_path(cfg)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            store._atomic_write(path, json.dumps({"schema": SCHEMA, "campaigns": rows}) + "\n")
        except OSError as e:
            if problems is not None:
                problems.append(f"past conflicts not cached: {e}")
    return rows


def conflict_after(row: dict, since: float, files) -> bool:
    return any(ts >= since and set(files) & set(paths) for ts, paths in row["conflicts"])


def repair_after(row: dict, since: float) -> float:
    return sum(seconds for ts, seconds in row["repairs"] if ts >= since)


def summarize(rows: dict, project: str, generated=(), *, now=None) -> dict:
    """`{"files": {path: {samples, conflicts, repair_s}}, "typical_s"}` of the project's
    campaigns merged in the window. A sample is a pair (A, B) where A merged while B was in
    flight and the path is the only one both changed."""
    now = time.time() if now is None else now
    mine = sorted(
        ((r, {p for p in r["files"] if not O._excluded(p, generated)}) for r in rows.values()
         if r["project"] == project and r["start"] is not None and r["merged"] is not None
         and now - r["merged"] <= WINDOW_S and r["files"]),
        key=lambda pair: pair[0]["merged"])
    merged = [r["merged"] for r, _files in mine]
    counts: dict = {}
    repairs: dict = {}
    for b, theirs in mine:
        for a, files in mine[bisect_left(merged, b["start"]):bisect_left(merged, b["merged"])]:
            common = files & theirs
            if a is b or len(common) != 1:
                continue
            path = next(iter(common))
            row = counts.setdefault(path, {"samples": 0, "conflicts": 0})
            row["samples"] += 1
            if conflict_after(b, a["merged"], common):
                row["conflicts"] += 1
                repairs.setdefault(path, []).append(repair_after(b, a["merged"]))
    for path, row in counts.items():
        row["repair_s"] = statistics.median(repairs[path]) if path in repairs else 0
    took = [r["merged"] - r["start"] for r, _files in mine]
    return {"files": counts, "typical_s": statistics.median(took) if took else None}
