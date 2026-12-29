"""SPEC-0829: suggest what to queue when the system is idle. Candidates from the unqueued backlog
are ranked by plain facts; the long-running runner, once idle, has a read-only agent compare one at
a time with the base (`suggest_check.py`) under a daily limit. Nothing is queued, closed or hidden
without a person. Review follow-up ideas are offered only as groups on the same files
(SPEC-0840, `suggest_cleanup.py`).

`<data_dir>/queue_suggestions.json` holds the checks, hides, spend and idle clock; every write is
guarded by `queue_suggestions.lock`. `queue_suggestions_call.lock` is held, without waiting, for a
whole check."""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from .. import explore as EX
from .. import idea_origin as IO
from .. import specmeta as SM
from .. import specs as SP
from . import followups as FU
from . import metered as M
from . import ordering_facts as F
from . import persona_gate as PG
from . import queue as Q
from . import runner as R
from . import store
from . import suggest_check as C
from . import suggest_cleanup as CL
from . import usage_limits as UL
from .events import temp_pressure, temp_why

SCHEMA = "nw.queue.suggest.v1"
STORE_SCHEMA = "nw.queue.suggest_store.v1"
STORE = "queue_suggestions.json"
LOCK = "queue_suggestions.lock"
CALL_LOCK = "queue_suggestions_call.lock"
DEFAULTS = {"model": "sonnet", "daily_usd": 2.0, "call_usd": 0.5, "projects": {}}
RUNNERS = ("claude", "fake")

IDLE_AFTER_S = 600
UNWATCHED_S = 300
SEEN_EVERY_S = 60               # how often a running clock is written again
START_EVERY_S = 60
RECENT_DAYS = 30
HIDE_DAYS = 14
MAX_SHOWN, MAX_PER_PROJECT = 5, 3

IDEA_STATES = ("IDEA", "INCUBATE")
CLOSED_IDEA = ("DONE", "DROPPED", "RESEARCHED")
SIZES = ("xs", "s", "m", "l", "xl")
LEFT_OUT = ("post-merge check", "review follow-up")
FAILING = ("failed post-merge check", "repeated-failure bug")

_ID_RE = re.compile(r"\b(?:(?i:IDEA-\d+|SPEC-\d{4})|[A-Z][A-Z0-9]*-\d{4})\b")
_SPLIT_FROM_RE = re.compile(r"Split from ([A-Z][A-Z0-9]*-\d{4})")
_CREATED_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T][^\d\]>]*\d{2}:\d{2})?")
_PATHISH_RE = re.compile(r"/|\.[A-Za-z0-9]{1,8}$")

_last_start: dict = {}          # data dir -> monotonic time of the last thread
_threads: dict = {}             # data dir -> that thread
_tick_errors: dict = {}         # data dir -> the last error a tick journaled


class StoreError(ValueError):
    """The store cannot be parsed. It is never overwritten."""


# ---- settings ---------------------------------------------------------------------------------

def settings_for(cfg) -> tuple[dict, list[str]]:
    """`(settings, problems)` of `agentic.suggest`, from the user config only. `settings["check"]`
    is False when a value is invalid; an invalid value is replaced by its default."""
    agentic = (cfg or {}).get("agentic")
    raw = agentic.get("suggest") if isinstance(agentic, dict) else None
    name = "agentic.suggest"
    out = {**DEFAULTS, "projects": {}, "check": True}
    if raw is None:
        return out, []
    if not isinstance(raw, dict):
        out["check"] = False
        return out, [f"{name}: {raw!r} is not a mapping; checking is off"]

    def number(value):
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value))

    problems = []

    def bad(key, value, what):
        problems.append(f"{name}.{key}: {value!r} is not {what}; checking is off")

    for key, what, ok in (
            ("model", "a model name", lambda v: isinstance(v, str) and bool(v.strip())),
            ("daily_usd", "an amount of 0 or more", lambda v: number(v) and v >= 0),
            ("call_usd", "an amount over 0", lambda v: number(v) and v > 0)):
        if key in raw:
            if ok(raw[key]):
                out[key] = raw[key]
            else:
                bad(key, raw[key], what)
    projects = raw.get("projects", {})
    if not isinstance(projects, dict):
        bad("projects", projects, "a mapping of project to on or off")
    else:
        for project, value in projects.items():
            word = {True: "on", False: "off"}.get(value) if isinstance(value, bool) else value
            if word in ("on", "off"):
                out["projects"][str(project)] = word
            else:
                bad(f"projects.{project}", value, "on or off")
    out["check"] = not problems
    return out, problems


def _runner(cfg, project: str) -> tuple[str | None, str | None]:
    """`(runner kind, None)` of a project checks can run for, else `(None, problem)`."""
    try:
        kind = R.resolve_runner(cfg, project=project)
    except ValueError as e:
        return None, f"{project}: {e}; it is not checked"
    if kind not in RUNNERS:
        return None, f"{project}: checks run only with the runner claude, not {kind}"
    return kind, None


# ---- the store --------------------------------------------------------------------------------

def _empty() -> dict:
    return {"schema": STORE_SCHEMA, "checks": {}, "hidden": {},
            "spend": {"date": "", "usd": 0.0}, "idle": {"since": None, "seen_at": None}}


def store_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / STORE


def load(cfg) -> dict:
    """The store, an empty one when there is no file; StoreError when it cannot be parsed."""
    path = store_path(cfg)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(doc, dict) and doc.get("schema") == STORE_SCHEMA
                and all(isinstance(doc.get(k), dict)
                        for k in ("checks", "hidden", "spend", "idle"))
                and isinstance(doc["spend"].get("usd"), (int, float))):
            raise ValueError(f"not an {STORE_SCHEMA} store")
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError, RecursionError) as e:
        raise StoreError(f"work suggestion store unreadable: {path}: {e}") from None
    return doc


def _save(cfg, doc: dict) -> None:
    store._atomic_write(store_path(cfg), json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


# ---- idle -------------------------------------------------------------------------------------

def _now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def _time(value) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def busy_why(cfg) -> str | None:
    """Why the system is busy, None when it is free (SPEC-0829 §4)."""
    listed = store.list_campaigns(cfg)
    if not Q.slot_counts(cfg, listed)["free"]:
        return "no campaign slot is free"
    if any(st.get("state") == "WAITING" for st in listed):
        return "a campaign is waiting for a slot"
    pressure = temp_pressure(cfg)                   # SPEC-0887: it wins over a usage limit
    if pressure:
        return (f"the queue is paused: temporary space is low ({temp_why(pressure)} in "
                f"{pressure['path']})")
    if PG.usage_until(cfg) is not None:
        return "the queue is paused: a usage limit holds it"
    by_id = {st["id"]: st for st in listed}
    for row in Q.backlog_view(cfg, campaigns=listed):
        st = by_id.get(row["campaign"])
        if (row["ready"] and st and not st.get("park_requested") and not Q.hold_of(st)
                and not Q.held_by_project_cap(cfg, st, listed)):
            return f"{row['campaign']} can be admitted"
    return None


def tick_clock(idle: dict, free: bool, now: dt.datetime) -> dict:
    """The idle clock after a tick: `since` is set at the first free tick, cleared on a busy one
    and restarted when no runner watched for more than 5 minutes."""
    seen, since = _time(idle.get("seen_at")), _time(idle.get("since"))
    if not free:
        since = None
    elif since is None or seen is None or (now - seen).total_seconds() > UNWATCHED_S:
        since = now
    return {"since": since.isoformat(timespec="seconds") if since else None,
            "seen_at": now.isoformat(timespec="seconds")}


def idle_state(idle: dict, why: str | None, now: dt.datetime) -> dict:
    """`{idle, since, why}` from the stored clock and why the system is busy now."""
    seen, since = _time(idle.get("seen_at")), _time(idle.get("since"))
    if seen is None or (now - seen).total_seconds() > UNWATCHED_S:
        return {"idle": False, "since": None, "why": "no runner is watching"}
    if why is None and since is None:
        why = "the runner has not seen it free yet"
    if why is None and (now - since).total_seconds() < IDLE_AFTER_S:
        why = "free for less than 10 minutes"
    return {"idle": why is None, "since": idle.get("since"), "why": why}


# ---- candidates -------------------------------------------------------------------------------

def spec_index(cfg) -> dict:
    """`{spec id: {fm, body, status, idea, project}}`, internal and outbound."""
    paths = []
    try:
        specs_dir = SP._specs_dir(cfg)
        if specs_dir.exists():
            paths += [(p, Q.INTERNAL_PROJECT) for p in sorted(specs_dir.glob("[0-9]*.md"))]
    except (ValueError, OSError):
        pass
    try:
        paths += [(s["path"], s["project"]) for s in SP._outbound_specs(cfg)]
    except (ValueError, OSError):
        pass
    out, carriers = {}, _idea_carriers(cfg)
    for path, project in paths:
        try:
            fm, body = SM.split_frontmatter(path.read_text(encoding="utf-8"))
        except Exception:                       # noqa: BLE001 — a broken spec is not indexed
            continue
        if isinstance(fm, dict) and fm.get("id"):
            sid, idea = str(fm["id"]), SM.link_value(fm, "source_idea")
            # SPEC-0895: a number that now belongs to another idea is not this spec's source
            if (held := carriers.get(idea)) \
                    and SP.source_of(held, sid, fm, project) is not _newest(held):
                idea = ""
            out[sid] = {"fm": fm, "body": body, "project": project,
                        "status": str(fm.get("status") or ""), "idea": idea}
    return out


def _idea_carriers(cfg) -> dict:
    """`{idea id: [every idea with that number]}`."""
    out: dict = {}
    for task in Q._ideas(cfg):
        out.setdefault((task.properties.get("ID") or "").strip() or task.id, []).append(task)
    return out


def _newest(carriers: list):
    """The carrier with the newest `:CREATED:`, the first one read of equals."""
    return max(carriers, key=lambda t: SP._idea_created(t) or dt.datetime.min)


def _idea_index(cfg) -> dict:
    return {iid: _newest(held) for iid, held in _idea_carriers(cfg).items()}


def remainder_lines(specs: dict) -> list[dict]:
    """The unfiled and idea lines of every spec's `## Split remainders`."""
    out = []
    for sid, spec in specs.items():
        entries = SM.parse_remainders(spec["body"])[0]
        siblings = SM.remainder_siblings(entries)
        for entry in entries:
            if entry["kind"] not in ("unfiled", "idea"):
                continue
            note = SM._note(entry["scope"], "needs")
            out.append({"spec": sid, "ref": entry["ref"], "title": entry["title"],
                        "noted": note is not None,
                        "needs": [sid] if note is None else _note_needs(note, sid, siblings)})
    return out


def _note_needs(note, holder: str | None, siblings: dict) -> list:
    """The ids a `needs:` note names. None stands for a need that cannot be met yet: an unclosed
    note, or another line of the section that names no idea."""
    if note is False:
        return [None]
    out = []
    for ref in (note or "").split(";"):
        key = SM._title_key(ref)
        if not key or key == "none":
            continue
        ids = [i.upper() for i in _ID_RE.findall(ref)]
        if ids:
            out += ids
        elif key in siblings:
            out.append(siblings[key]["ref"])
        elif holder:
            out.append(holder)
    return out


def _done(ref: str, specs: dict, ideas: dict) -> bool:
    if not ref.startswith("IDEA-"):
        return (specs.get(ref) or {}).get("status") == "done"
    task = ideas.get(ref)
    if task is not None and task.state == "DONE":
        return True
    linked = [s["status"] for s in specs.values() if s["idea"] == ref]
    return bool(linked) and all(status == "done" for status in linked)


def needs_blocked(iid: str, summary: str, specs: dict, ideas: dict, lines: list) -> bool:
    """A `needs:` note in the idea's summary, or on a remainder line naming it, is not done."""
    needs = []
    note = SM._note(summary, "needs")
    if note is not None:
        split = _SPLIT_FROM_RE.search(summary)
        holder = split.group(1) if split else None
        body = (specs.get(holder) or {}).get("body") or ""
        siblings = SM.remainder_siblings(SM.parse_remainders(body)[0])
        needs += _note_needs(note, holder, siblings)
    for line in lines:
        if line["ref"] == iid and line["noted"]:
            needs += line["needs"]
    return any(need is None or not _done(need, specs, ideas) for need in needs)


def suggested_projects(settings: dict, campaigns: list, now: dt.datetime) -> set[str]:
    """Projects with a campaign updated in the last 30 days or switched `on`, less the `off`."""
    after = now - dt.timedelta(days=RECENT_DAYS)
    recent = {st.get("project") or Q.INTERNAL_PROJECT for st in campaigns
              if (when := _time(st.get("updated_at"))) is not None and when >= after}
    words = settings["projects"]
    return ((recent | {p for p, v in words.items() if v == "on"})
            - {p for p, v in words.items() if v == "off"})


def _unblocks(ids: set, specs: dict, ideas: dict, lines: list, live: list) -> int:
    waiters = set()
    for sid, spec in specs.items():
        if spec["status"] not in SM.DECIDED_CHILD and ids & set(
                Q._deps_list(spec["fm"].get("depends_on"))):
            waiters.add(sid)
    for st in live:
        if ids & {entry["ref"] for entry in Q.after_entries(st)}:
            waiters.add(st.get("spec_id") or Q._idea_id_of(st) or st["id"])
    for line in lines:
        if ids & set(line["needs"]) and not (line["ref"] and _done(line["ref"], specs, ideas)):
            waiters.add(line["ref"] or f"{line['spec']}:{line['title']}")
    return len(waiters - ids)


def _open_epics(specs: dict, ideas: dict, lines: list) -> dict:
    """`{epic id: its unfinished children, ideas and remainder lines}` of the open epics."""
    out = {}
    for epic, spec in specs.items():
        if str(spec["fm"].get("kind") or "") != "epic" or spec["status"] in SM.DECIDED_CHILD:
            continue
        family = {epic} | {sid for sid, s in specs.items()
                           if SM.link_value(s["fm"], "parent") == epic}
        members = {sid for sid in family - {epic}
                   if specs[sid]["status"] not in SM.DECIDED_CHILD}
        covered = {specs[sid]["idea"] for sid in family if specs[sid]["idea"]}
        refs = [iid for iid, task in ideas.items() if task.epic == epic]
        refs += [line["ref"] for line in lines if line["spec"] in family and line["ref"]]
        for iid in refs:
            task = ideas.get(iid)
            if (task is not None and iid not in covered and task.state not in CLOSED_IDEA
                    and (task.properties.get("SPEC") or "").strip() not in family):
                members.add(iid)
        members |= {f"{line['spec']}:{line['title']}" for line in lines
                    if line["spec"] in family and not line["ref"]}
        out[epic] = members
    return out


def _finishes(epics: dict, ids: set) -> str | None:
    """The first open epic whose unfinished members are all among `ids`."""
    return next((e for e, members in sorted(epics.items()) if members and members <= ids), None)


def candidates(cfg, settings: dict, now: dt.datetime) -> list[dict]:
    """The candidates of SPEC-0829 §5 and the clean-up groups of SPEC-0840, each with its ranking
    facts."""
    specs, ideas = spec_index(cfg), _idea_index(cfg)
    lines = remainder_lines(specs)
    campaigns = store.list_campaigns(cfg, include_terminal=True)
    live = [st for st in campaigns if st.get("state") not in store.TERMINAL_STATES]
    allowed = suggested_projects(settings, campaigns, now)
    spec_campaigns = {str(st["spec_id"]) for st in campaigns if st.get("spec_id")}
    folded = {s["idea"] for s in specs.values() if s["status"] == "accepted" and s["idea"]}
    rows = Q.unqueued_view(cfg, statuses=("accepted",), idea_states=IDEA_STATES)["items"]
    questions = EX.open_question_counts(cfg, list(ideas.values()))
    epics = _open_epics(specs, ideas, lines)
    out, members = [], []
    for row in rows:
        # SPEC-0849: a row with no project is not work to suggest, with or without a default
        if row.get("previous_campaign") or not row["project"] \
                or row["project"] not in allowed or any(
                r["code"] == "deps-unmet" for r in row["reasons"]):
            continue
        if row["kind"] == "idea":
            spec_id, iid, task = None, row["id"], ideas.get(row["id"])
            if task is None or iid in folded or (
                    task.properties.get("SPEC") or "").strip() in spec_campaigns:
                continue
            spec, title, body = None, task.heading, ""
        else:
            spec_id, spec = row["id"], specs.get(row["id"])
            if spec is None:
                continue
            iid = spec["idea"]
            task = ideas.get(iid) if iid else None
            if task is not None and task.state in CLOSED_IDEA:
                continue
            title, body = str(row.get("title") or ""), spec["body"]
        summary = EX.idea_summary_text(cfg, task) if task is not None else ""
        heading = task.heading if task is not None else title
        if task is not None:                                            # SPEC-0857
            kind = FU.follow_up_kind(task.properties.get(IO.PROPERTY), heading)
        else:                                       # no idea entry: the stored title decides
            kind = FU.follow_up_kind(IO.from_heading(title), title)
        member = kind == "review follow-up"         # never a candidate on its own
        if kind in LEFT_OUT and not member:
            continue
        if task is not None and (questions.get(id(task))
                                 or needs_blocked(iid, summary, specs, ideas, lines)):
            continue
        fm = spec["fm"] if spec else {}
        props = task.properties if task is not None else {}
        ids = {i for i in (spec_id, iid) if i}
        created = _CREATED_RE.search(str(fm.get("created") or props.get("CREATED") or ""))
        if member:
            paths = CL.finding_paths(summary)
            if paths and spec is None and not (props.get("SPEC") or "").strip():
                members.append({"id": iid, "project": row["project"], "heading": heading,
                                "summary": summary, "specs": CL.heading_specs(heading),
                                "paths": paths, "priority": task.priority,
                                "created": created.group(0) if created else "9999"})
            continue
        is_bug = "bug" in (str(props.get("KIND") or "").lower(), str(fm.get("kind") or ""))
        out.append({
            "key": row["id"], "spec_id": spec_id, "idea_id": iid, "project": row["project"],
            "heading": heading,                         # SPEC-0885: the idea's title
            "title": title, "summary": summary, "body": body,
            "bug": 0 if kind in FAILING else 1 if is_bug else 2,
            "failing": kind if kind in FAILING else None,
            "unblocks": _unblocks(ids, specs, ideas, lines, live),
            "epic": _finishes(epics, ids), "kind": "idea" if spec_id is None else "spec",
            "priority": task.priority if task is not None else None,
            "size": str(fm.get("size") or "").lower() or None,
            "created": created.group(0) if created else "9999"})
    for group in CL.candidates(members):
        ids = {m["id"] for m in group["members"]}
        out.append({**group, "unblocks": _unblocks(ids, specs, ideas, lines, live),
                    "epic": _finishes(epics, ids)})
    return out


# ---- checks, ranking and limits ---------------------------------------------------------------

def text_key(cand: dict) -> str:
    parts = ([cand["title"], [[m["id"], m["heading"], m["summary"]] for m in cand["members"]]]
             if "members" in cand else [cand["title"], cand["summary"], cand["body"]])
    blob = json.dumps(parts, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()


def blobs_of(cand: dict, base: C.Base, files=()) -> dict:
    """`{path: blob id or "absent"}` of every path named in the candidate's text or in `files`;
    of a clean-up group, its members' paths and `files`."""
    if "members" in cand:
        named = set(cand["paths"])
    else:
        text = "\n".join((cand["title"], cand["summary"], cand["body"]))
        named = {p for p in F._written_paths(text) if p in base.tree or _PATHISH_RE.search(p)}
    named |= {str(f).removeprefix("./") for f in files}
    return {p: base.tree.get(p, "absent") for p in sorted(named) if p}


def fresh(check: dict | None, cand: dict, base: C.Base | None) -> bool:
    return bool(base is not None and check and check.get("verdict")
                and check.get("text") == text_key(cand)
                and all(base.tree.get(p, "absent") == blob
                        for p, blob in (check.get("blobs") or {}).items()))


def hidden(entry: dict | None, cand: dict, today: str) -> bool:
    if not entry:
        return False
    if entry.get("until"):
        return today < entry["until"]
    return entry.get("text") == text_key(cand)


def _size(cand: dict) -> tuple[str, str | None]:
    """`(size, source)`: the spec's, else the check's estimate, else `m`."""
    if cand["size"] in SIZES:
        return cand["size"], "spec"
    estimate = (cand.get("check") or {}).get("size")
    return (estimate, "estimate") if estimate in SIZES else ("m", None)


def rank_key(cand: dict) -> tuple:
    return (cand["bug"], -cand["unblocks"], not cand["epic"],
            {"A": 0, "B": 1, "C": 2}.get(cand["priority"], 3), SIZES.index(_size(cand)[0]),
            cand["created"], cand["key"])


def reasons(cand: dict) -> list[str]:
    out = []
    if cand["bug"] == 0:
        out.append(cand["failing"])
    elif cand["bug"] == 1:
        out.append("bug")
    if cand["unblocks"]:
        out.append(f"unblocks {cand['unblocks']}")
    if cand["epic"]:
        out.append(f"finishes epic {cand['epic']}")
    if cand["priority"] in ("A", "B", "C"):
        out.append(f"priority {cand['priority']}")
    size, source = _size(cand)
    if source:
        out.append(f"size {size}" + (" (estimate)" if source == "estimate" else ""))
    return out


def _bases(cfg, cands: list) -> tuple[dict, list[str]]:
    bases, problems = {}, []
    for project in sorted({c["project"] for c in cands}):
        try:
            base = C.base_for(cfg, project)
            base.tree
            bases[project] = base
        except Exception as e:                  # noqa: BLE001 — no repository: not checked
            problems.append(f"{project}: no resolvable repository, not checked: {e}")
    return bases, problems


def ranked(cands: list, doc: dict, bases: dict, today: str) -> list[dict]:
    """`cands` in rank order, each with its fresh `check` or None and its `hidden` flag."""
    out = []
    for cand in cands:
        check = doc["checks"].get(cand["key"])
        base = bases.get(cand["project"])
        out.append({**cand, "check": check if fresh(check, cand, base) else None,
                    "hidden": hidden(doc["hidden"].get(cand["key"]), cand, today)})
    return sorted(out, key=rank_key)


def _listable(cand: dict) -> bool:
    return bool(cand["check"]) and cand["check"]["verdict"] not in ("unclear", "outdated",
                                                                   CL.TOO_FEW)


def shown(rows: list) -> list[dict]:
    """The listed entries of `ranked` rows: at most five, at most three per project. The best
    listable clean-up always has a place (SPEC-0840): leftovers are newer than the backlog."""
    out, per = [], Counter()
    for cand in rows:
        if len(out) >= MAX_SHOWN:
            break
        if not cand["hidden"] and _listable(cand) and per[cand["project"]] < MAX_PER_PROJECT:
            per[cand["project"]] += 1
            out.append(cand)
    best = next((c for c in rows if "members" in c and not c["hidden"] and _listable(c)), None)
    if best is not None and best not in out:
        same = [c for c in out if c["project"] == best["project"]]
        if len(same) >= MAX_PER_PROJECT:
            out.remove(same[-1])
        elif len(out) >= MAX_SHOWN:
            out.pop()
        out = sorted([*out, best], key=rank_key)
    return out


_listed = shown                          # `view` has a `shown` of its own (SPEC-0870)


def _checkable(cand: dict, doc: dict, bases: dict, today: str) -> bool:
    """Unchecked, with a repository, and not failed today."""
    return (not cand["check"] and cand["project"] in bases
            and (doc["checks"].get(cand["key"]) or {}).get("failed") != today)


def next_to_check(rows: list, doc: dict, bases: dict, today: str) -> dict | None:
    """The first unchecked candidate in rank order that could still enter the shown list; else,
    while no clean-up is listable, the first unchecked one (SPEC-0840: it has its own place)."""
    total, per = 0, Counter()
    for cand in rows:
        if total >= MAX_SHOWN:
            break
        project = cand["project"]
        if cand["hidden"] or per[project] >= MAX_PER_PROJECT:
            continue
        if _listable(cand):
            total += 1
            per[project] += 1
        elif _checkable(cand, doc, bases, today):
            return cand
    groups = [c for c in rows if "members" in c and not c["hidden"]]
    if any(_listable(c) for c in groups):
        return None
    return next((c for c in groups if _checkable(c, doc, bases, today)), None)


# ---- the command's view -----------------------------------------------------------------------

def _facts(cand: dict, kind: str) -> dict:
    """The keys SPEC-0870 §1 added to every entry."""
    size, source = _size(cand)
    created = cand.get("created")
    return {"kind": kind, "idea_id": cand.get("idea_id"), "spec_id": cand.get("spec_id"),
            "size": size, "size_source": source,
            "created": None if created == "9999" else created, "built_by": []}


def _cleanup_entry(cand: dict) -> dict:
    check = cand["check"]
    counts = Counter(m["verdict"] for m in check["members"])
    return {**_facts(cand, "cleanup"),
            "key": cand["key"], "project": cand["project"], "title": cand["title"],
            "action": "cleanup", "verdict": check["verdict"], "reasons": reasons(cand),
            "evidence": ", ".join(f"{counts[v]} {v}" for v in C.VERDICTS if counts[v]),
            "command": f"nw queue suggest cleanup {cand['key']}", "note": None,
            "path": cand["path"],
            "members": [{k: m[k] for k in ("id", "verdict", "evidence", "built_by")}
                        for m in check["members"]]}


def _entry(cand: dict) -> dict:
    if "members" in cand:
        return _cleanup_entry(cand)
    check = cand["check"]
    close = check["verdict"] == "already_built"
    note = None
    command = f"nw queue add {cand['key']}"
    if close:
        ref = check["built_by"][0]
        command = (f"nw idea close {cand['idea_id']} --as drop --reason \"already built: {ref}\""
                   if cand["idea_id"] else None)
        if cand["spec_id"]:
            note = (f"set the status of {cand['spec_id']} by hand (done, superseded or rejected)"
                    + (": closing the idea does not change it" if command else
                       f"; already built: {ref}"))
    return {**_facts(cand, cand["kind"]), "built_by": list(check["built_by"]) if close else [],
            "key": cand["key"], "project": cand["project"], "title": cand["title"],
            "action": "close" if close else "work", "verdict": check["verdict"],
            "reasons": reasons(cand), "evidence": check["evidence"], "command": command,
            "note": note}


def _verdict(cand: dict) -> str | None:
    return cand["check"]["verdict"] if cand["check"] else None


def cleanup_group(cfg, key: str, now=None) -> dict:
    """The clean-up candidate `key` with its fresh, listable check, hidden or past the limits
    included (SPEC-0840 §4). ValueError says why there is none."""
    now = now or _now()
    settings, _problems = settings_for(cfg)
    with Q.read_once():
        found = [c for c in candidates(cfg, settings, now)
                 if "members" in c and c["key"].lower() == key.lower()]
        if not found:
            raise ValueError(f"{key} is not a clean-up candidate")
        doc = load(cfg)
        bases, problems = _bases(cfg, found)
        cand = ranked(found, doc, bases, now.date().isoformat())[0]
    if cand["check"] is None:
        why = problems[0] if problems else "the runner checks it when the system is idle"
        raise ValueError(f"{key} has no fresh check: {why}")
    if not _listable(cand):
        raise ValueError(f"{key}: fewer than two of its members are still wanted or partly built")
    return cand


def current_entry(cfg, key: str, now=None) -> dict:
    """The entry of candidate `key` with its fresh, listable check, past the limits included, for a
    write that must check it again (SPEC-0870). ValueError says why there is none."""
    now = now or _now()
    settings, _problems = settings_for(cfg)
    with Q.read_once():
        found = [c for c in candidates(cfg, settings, now) if c["key"].lower() == key.lower()]
        if not found:
            raise ValueError(f"{key} is not a candidate for a suggestion")
        bases, _ = _bases(cfg, found)
        cand = ranked(found, load(cfg), bases, now.date().isoformat())[0]
    if cand["hidden"] or not _listable(cand):
        raise ValueError(f"{key} is no longer suggested: it has no fresh check or is hidden")
    return _entry(cand)


def view(cfg, project=None, now=None, *, shown: Callable[[str], bool] | None = None) -> dict:
    """`nw.queue.suggest.v1`: no model call, no write. A candidate whose project `shown` rejects
    is dropped before ranking and the limits (SPEC-0870)."""
    now = now or _now()
    with Q.read_once():
        settings, problems = settings_for(cfg)
        try:
            doc = load(cfg)
        except StoreError as e:
            doc = _empty()
            problems.append(f"{e}; checking is stopped")
        idle = idle_state(doc["idle"], busy_why(cfg), now)
        cands = candidates(cfg, settings, now)
        if project:
            campaigns = store.list_campaigns(cfg, include_terminal=True)
            if settings["projects"].get(project) == "off":
                problems.append(f"{project} is not suggested for: switched off in "
                                "agentic.suggest.projects")
            elif project not in suggested_projects(settings, campaigns, now):
                problems.append(f"{project} is not suggested for: no queue work in the last "
                                f"{RECENT_DAYS} days and not switched on")
            cands = [c for c in cands if c["project"] == project]
        if shown is not None:
            cands = [c for c in cands if shown(c["project"])]
        bases, found = _bases(cfg, cands)
        problems += found
        problems += [p for _kind, p in (_runner(cfg, name) for name in sorted(bases)) if p]
        rows = ranked(cands, doc, bases, now.date().isoformat())
    open_rows = [c for c in rows if not c["hidden"]]
    return {"schema": SCHEMA, "idle": idle,
            "suggestions": [_entry(c) for c in _listed(rows)],
            "counts": {"unchecked": sum(not c["check"] for c in open_rows),
                       "unclear": sum(_verdict(c) in ("unclear", "outdated") for c in open_rows),
                       "too_few": sum(_verdict(c) == CL.TOO_FEW for c in open_rows),
                       "hidden": len(rows) - len(open_rows)},
            "problems": problems}


# ---- hiding -----------------------------------------------------------------------------------

def hide(cfg, key: str, *, by: str, never: bool = False, now=None) -> dict:
    """Hide a candidate for 14 days, or with `never` until its text changes. ValueError for a key
    that is no candidate or an unreadable store."""
    now = now or _now()
    settings, _problems = settings_for(cfg)
    with Q.read_once():
        cand = next((c for c in candidates(cfg, settings, now)
                     if c["key"].lower() == key.lower()), None)
    if cand is None:
        raise ValueError(f"{key} is not a candidate for a suggestion")
    entry = {"by": by, "at": now.isoformat(timespec="seconds"),
             "until": None if never else (now.date() + dt.timedelta(days=HIDE_DAYS)).isoformat(),
             "text": text_key(cand) if never else None}
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        doc["hidden"][cand["key"]] = entry
        _save(cfg, doc)
    return {"key": cand["key"], **entry}


def unhide(cfg, key: str) -> str:
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        found = next((k for k in doc["hidden"] if k.lower() == key.lower()), None)
        if found is None:
            raise ValueError(f"{key} is not hidden")
        del doc["hidden"][found]
        _save(cfg, doc)
    return found


# ---- checking ---------------------------------------------------------------------------------

def check(cfg, settings: dict, kind: str, cand: dict, base: C.Base, now=None) -> dict:
    """One check of `cand`, stored and journaled. `status` is `ok`, `failed` (no verdict stored;
    not tried again today) or `limit` (no call: it would pass `daily_usd`)."""
    now = now or _now()
    today = now.date().isoformat()
    out = {"candidate": cand["key"], "project": cand["project"], "verdict": None,
           "cost_usd": None, "status": "limit", "error": None}
    req, cost = None, None
    try:
        cwd = C.checkout(cfg, base)
        run_id = f"{today}-{os.getpid()}-{secrets.token_hex(4)}"
        asked = CL if "members" in cand else C
        req = C.request(cfg, settings, Path(cfg["data_dir"]) / C.RUNS / run_id, cwd,
                        asked.prompt_for(cand, C.commit_subjects(base)), asked.ANSWER)
    except Exception as e:                      # noqa: BLE001 — no call was made
        out["error"] = f"{type(e).__name__}: {e}"
    if req is not None and not M.reserve(cfg, LOCK, load, _save, settings["call_usd"],
                                         settings["daily_usd"], today):
        return out
    stored = {"failed": today}
    if req is not None:
        try:
            req = dataclasses.replace(                  # SPEC-0867: what `select_runner` runs
                req, backend=os.environ.get("NW_AGENTIC_RUNNER") or kind)
            result = R.select_runner(cfg, runner=kind).run(req)
            cost = result.cost_usd
            UL.note_run(cfg, result)
            if result.timed_out or result.is_error or not result.verdict_ok:
                why = ("timed out" if result.timed_out else "failed" if result.is_error
                       else "returned an answer that does not match the schema")
                raise ValueError(f"the check {why} (see {req.run_dir})")
            answer = (CL.judge(result.verdict, base, cand["members"]) if "members" in cand
                      else C.judge(result.verdict, base, cand["spec_id"]))
            stored = {**answer, "text": text_key(cand), "at": now.isoformat(timespec="seconds"),
                      "blobs": blobs_of(cand, base, answer["files"])}
        except Exception as e:                  # noqa: BLE001 — a failed check stores no verdict
            out["error"] = f"{type(e).__name__}: {e}"
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        if req is not None:
            M.settle(doc, settings["call_usd"], cost, today)
        doc["checks"][cand["key"]] = stored
        _save(cfg, doc)
    out.update(verdict=stored.get("verdict"), cost_usd=cost,
               status="failed" if out["error"] else "ok")
    Q.journal(cfg, "suggest_check", **out)
    if stored.get("verdict"):                           # SPEC-0885: written on the idea
        from . import idea_care as IC
        IC.note_check(cfg, cand, stored, base, run=req.run_dir.name, model=settings["model"])
    return out


def sort_one(cfg, settings: dict, kind: str, cand: dict, now=None) -> dict:
    """SPEC-0896: one sort run of the idea `cand`, in an empty folder; `idea_sort` reads the
    answer. `status` is `ok`, `failed` (not tried again today) or `limit` (no call, or a usage
    limit stopped it: not counted, not stored)."""
    from . import idea_sort as IS
    now = now or _now()
    today = now.date().isoformat()
    out = {"candidate": cand["idea_id"], "project": cand["project"], "cost_usd": None,
           "status": "limit", "error": None}
    req, cost, limited = None, None, False
    try:
        prompt, shown = IS.ask(cfg, cand)
        run_id = f"{today}-{os.getpid()}-{secrets.token_hex(4)}"
        run_dir = Path(cfg["data_dir"]) / C.RUNS / run_id
        (run_dir / "empty").mkdir(parents=True, exist_ok=True)
        req = C.request(cfg, settings, run_dir, run_dir / "empty", prompt, IS.ANSWER)
        req = dataclasses.replace(req, system_append=IS.SYSTEM,
                                  backend=os.environ.get("NW_AGENTIC_RUNNER") or kind)
    except Exception as e:                      # noqa: BLE001 — no call was made
        out["error"] = f"{type(e).__name__}: {e}"
    if req is not None and not M.reserve(cfg, LOCK, load, _save, settings["call_usd"],
                                         settings["daily_usd"], today):
        return out
    if req is not None:
        try:
            result = R.select_runner(cfg, runner=kind).run(req)
            cost = result.cost_usd
            UL.note_run(cfg, result)
            limited = result.is_error and bool(
                PG._is_claude_limit(result) or UL.model_of(UL._message(result)[0]))
            if not limited:
                if result.timed_out or result.is_error or not result.verdict_ok:
                    why = ("timed out" if result.timed_out else "failed" if result.is_error
                           else "returned an answer that does not match the schema")
                    raise ValueError(f"the sort run {why} (see {req.run_dir})")
                values, why = IS.judge(result.verdict, shown)
                IS.note(cfg, cand, values, why, shown, run=req.run_dir.name,
                        model=settings["model"])
        except Exception as e:                  # noqa: BLE001 — a failed run proposes nothing
            out["error"] = f"{type(e).__name__}: {e}"
    if req is not None:
        with M.flock(cfg, LOCK):
            doc = load(cfg)
            M.settle(doc, settings["call_usd"], cost, today)
            _save(cfg, doc)
    out["cost_usd"] = cost
    if not limited:
        out["status"] = "failed" if out["error"] else "ok"
        if out["error"]:
            IS.failed(cfg, cand["idea_id"], today)
    Q.journal(cfg, "suggest_sort", **out)
    return out


def check_next(cfg, now=None) -> dict | None:
    """Gather the candidates and check the first that could enter the list; None when there is
    nothing to check or the system is busy again."""
    now = now or _now()
    today = now.date().isoformat()
    with Q.read_once():
        settings, _problems = settings_for(cfg)
        doc = load(cfg)
        cands = candidates(cfg, settings, now)
        bases, _found = _bases(cfg, cands)
        kinds = {p: _runner(cfg, p)[0] for p in bases}
        bases = {p: base for p, base in bases.items() if kinds[p]}
        cand = next_to_check(ranked(cands, doc, bases, today), doc, bases, today)
        care = None
        if cand is None:                                # SPEC-0885: nothing of its own
            from . import idea_care as IC
            try:
                care = IC.next_candidate(cfg, cands, doc["checks"], now)
            except Exception as e:                      # noqa: BLE001
                Q.journal(cfg, "idea_care_failed", error=f"{type(e).__name__}: {e}")
    if (cand is None and care is None) or busy_why(cfg) is not None:
        return None
    if care is None:
        return check(cfg, settings, kinds[cand["project"]], cand, bases[cand["project"]], now)
    cand, base, kind = care
    if cand.get("sort"):
        result = sort_one(cfg, settings, kind, cand, now)
        if result["status"] != "limit":
            IC.count_sort(cfg, today)
        return result
    result = check(cfg, settings, kind, cand, base, now)
    if result["status"] != "limit":
        IC.count_check(cfg, today)
    return result


def _background(cfg, lock: int) -> None:
    try:
        check_next(cfg)
    except Exception as e:                      # noqa: BLE001 — never let it cost the runner
        Q.journal(cfg, "suggest_failed", error=f"{type(e).__name__}: {e}")
    finally:
        M.release(lock)


def _watch(cfg, now: dt.datetime) -> dict:
    """Update the idle clock; returns the store."""
    why = busy_why(cfg)
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        idle = tick_clock(doc["idle"], why is None, now)
        seen = _time(doc["idle"].get("seen_at"))
        if (idle["since"] != doc["idle"].get("since") or seen is None
                or (now - seen).total_seconds() >= SEEN_EVERY_S):
            doc["idle"] = idle
            _save(cfg, doc)
    return {**doc, "idle_state": idle_state(idle, why, now)}


def on_tick(cfg, pool, now=None) -> threading.Thread | None:
    """The long-running runner's tick: keep the idle clock and, when idle and the limit allows,
    start one check in a daemon thread, at most one a minute. Never raises."""
    lock = None
    try:
        if not pool.runner_since:               # a one-shot tick would not outlive the check
            return None
        now = now or _now()
        doc = _watch(cfg, now)
        if not doc["idle_state"]["idle"]:
            return None
        settings, _problems = settings_for(cfg)
        if not settings["check"] or (M.spent(doc, now.date().isoformat())
                                     + settings["call_usd"] > settings["daily_usd"]):
            return None
        data = str(cfg["data_dir"])
        running = _threads.get(data)
        if (running is not None and running.is_alive()) or (
                time.monotonic() - _last_start.get(data, -math.inf) < START_EVERY_S):
            return None
        lock = M.acquire(cfg, CALL_LOCK, wait=False)
        if lock is None:
            return None
        thread = threading.Thread(target=_background, args=(cfg, lock), daemon=True,
                                  name="nw-suggest")
        thread.start()
        lock = None                             # the thread's now
        _last_start[data], _threads[data] = time.monotonic(), thread
        return thread
    except Exception as e:                      # noqa: BLE001 — never let it cost the tick
        error = f"{type(e).__name__}: {e}"
        if _tick_errors.get(str(cfg.get("data_dir"))) != error:     # once, not every tick
            _tick_errors[str(cfg.get("data_dir"))] = error
            Q.journal(cfg, "suggest_failed", error=error)
        return None
    finally:
        if lock is not None:
            M.release(lock)
