"""SPEC-0901: tell the steward, then the human, when one project's queue runs dry. A project is
dry when it had queue work lately, has no live campaign, has work left, no open escalation and no
quiet mark. Calls no model and queues nothing.

`<data_dir>/dry_projects.json` holds the open dry periods and the quiet marks; every write is
guarded by `dry_projects.lock`, held across a whole pass so two runner processes cannot send
twice."""
from __future__ import annotations

import datetime as dt
import json
import math
import shlex
from pathlib import Path

from .. import idea_origin as IO
from .. import specs as SP
from ..rules import projects_payload
from ..specmeta import split_frontmatter
from . import escalations as ESC
from . import events as E
from . import followups as FU
from . import mailbox as MB
from . import metered as M
from . import queue as Q
from . import store
from . import suggest as SG

SCHEMA = "nw.dry.v1"
STORE = "dry_projects.json"
LOCK = "dry_projects.lock"
DEFAULTS = {"after_min": 30, "human_after_min": 30}
EVERY_S = 60
LISTED = 5

_logged: set = set()            # (data dir, problem) already in the runner's journal


class StoreError(ValueError):
    """The store cannot be parsed. It is never overwritten."""


def settings_for(cfg) -> tuple[dict, list[str]]:
    """`(settings, problems)` of `agentic.dry`, from the user config only; an invalid value is
    replaced by its default."""
    agentic = (cfg or {}).get("agentic")
    raw = agentic.get("dry") if isinstance(agentic, dict) else None
    out, problems = dict(DEFAULTS), []
    if raw is None:
        return out, problems
    if not isinstance(raw, dict):
        return out, [f"agentic.dry: {raw!r} is not a mapping; the defaults are used"]
    for key in DEFAULTS:
        if key not in raw:
            continue
        value = raw[key]
        if (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and value >= 0):
            out[key] = value
        else:
            problems.append(f"agentic.dry.{key}: {value!r} is not a number of minutes of 0 or "
                            f"more; {DEFAULTS[key]} is used")
    return out, problems


# ---- the store --------------------------------------------------------------------------------

def store_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / STORE


def load(cfg) -> dict:
    """The store, an empty one when there is no file; StoreError when it cannot be parsed."""
    path = store_path(cfg)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(doc, dict) and doc.get("schema") == SCHEMA
                and all(isinstance(doc.get(k), dict)
                        and all(isinstance(v, dict) for v in doc[k].values())
                        for k in ("periods", "quiet"))
                and all(SG._time(p.get("since")) for p in doc["periods"].values())):
            raise ValueError(f"not an {SCHEMA} store")
    except FileNotFoundError:
        return {"schema": SCHEMA, "evaluated_at": None, "periods": {}, "quiet": {}}
    except (OSError, ValueError, RecursionError) as e:
        raise StoreError(f"dry project store unreadable: {path}: {e}") from None
    return doc


def _save(cfg, doc: dict) -> None:
    store._atomic_write(store_path(cfg), json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


# ---- reading the sources ----------------------------------------------------------------------
# Each raises when a source cannot be read: a partial read must not look like "no work left".

def _project_of(state: dict) -> str:
    return state.get("project") or Q.INTERNAL_PROJECT


def _campaigns(cfg) -> list[dict]:
    root = store.campaigns_dir(cfg)
    present = {p.parent.name for p in root.glob("*/state.json")} if root.is_dir() else set()
    listed = store.list_campaigns(cfg, include_terminal=True)      # skips what it cannot parse
    if unread := present - {st.get("id") for st in listed}:
        raise ValueError(f"campaign state unreadable: {min(unread)}")
    return listed


def _escalations(cfg) -> list[dict]:
    return [ESC.read(cfg, f"ESC-{n:04d}") for n in ESC._ids(cfg)]


def _check_backlog_sources(cfg) -> None:
    """Read what `unqueued_view` would skip in silence: every spec and the ideas."""
    try:
        specs_dir = SP._specs_dir(cfg)
    except (ValueError, OSError):                   # no internal specs dir
        specs_dir = None
    paths = list(specs_dir.glob("[0-9]*.md")) if specs_dir and specs_dir.exists() else []
    paths += [s["path"] for s in SP._outbound_specs(cfg)]
    for path in paths:
        split_frontmatter(path.read_text(encoding="utf-8"))
    Q._ideas(cfg)                                   # kept for `unqueued_view` by `read_once`


def _with_work(cfg, projects: set) -> set:
    """Those of `projects` with an accepted spec or an open idea never queued that is not a
    generated post-merge check or review follow-up. Blocked work counts."""
    _check_backlog_sources(cfg)
    rows = Q.unqueued_view(cfg, statuses=("accepted",), idea_states=SG.IDEA_STATES)["items"]
    found, specs, ideas = set(), None, None
    for row in rows:
        project = row["project"]
        if project not in projects or project in found or row.get("previous_campaign"):
            continue
        if row["kind"] == "idea":
            origin, title = row.get("origin"), row["title"]
        else:
            if specs is None:
                specs, ideas = SG.spec_index(cfg), SG._idea_index(cfg)
            task = ideas.get((specs.get(row["id"]) or {}).get("idea"))
            title = task.heading if task is not None else str(row.get("title") or "")
            origin = (task.properties.get(IO.PROPERTY) if task is not None
                      else IO.from_heading(title))
        if FU.follow_up_kind(origin, title) not in SG.LEFT_OUT:
            found.add(project)
    return found


# ---- the pass ---------------------------------------------------------------------------------

def _periods(cfg, doc: dict, campaigns: list, asking: set, now: dt.datetime) -> dict:
    """The dry periods as of `now`: kept ones, new ones, without those that ended. `asking` are
    the projects with an open escalation."""
    after = now - dt.timedelta(days=SG.RECENT_DAYS)
    recent = {_project_of(st) for st in campaigns
              if (when := SG._time(st.get("updated_at"))) is not None and when >= after}
    busy = {_project_of(st) for st in campaigns if st.get("state") not in store.TERMINAL_STATES}
    wanted = {p for p in recent - busy - set(doc["quiet"])
              if p in doc["periods"] or p not in asking}
    working = _with_work(cfg, wanted) if wanted else set()
    return {p: doc["periods"].get(p) or {"since": store.now_iso(now), "steward_at": None,
                                         "human_at": None, "asked": False, "listening": None}
            for p in sorted(working)}


def _minutes_since(stamp, now: dt.datetime) -> float:
    return (now - SG._time(stamp)).total_seconds() / 60


def _when(stamp) -> str:
    return SG._time(stamp).astimezone().strftime("%Y-%m-%d %H:%M")


def _suggest_command(project: str) -> str:
    return f"nw queue suggest --project {shlex.quote(project)}"


def _steward_text(cfg, project: str, since: str, now: dt.datetime) -> str:
    lines = [f"{project} is idle since {_when(since)}: nothing is queued and there is open work. "
             "Nothing is queued by itself; see nw-steward, When the queue is empty."]
    try:
        entries = SG.view(cfg, project=project, now=now)["suggestions"][:LISTED]
        listed = [f"- {e['key']}  {e['title']}" + (" (close)" if e["action"] == "close" else "")
                  for e in entries]
    except Exception as e:                      # noqa: BLE001 — the mail goes without the list
        _log(cfg, f"{project}: suggestions unavailable: {type(e).__name__}: {e}")
        listed = []
    if listed:
        lines += ["Work suggestions:", *listed]
    lines.append(f"Run: {_suggest_command(project)}")
    return "\n".join(lines)


def _mail_steward(cfg, project: str, period: dict, now: dt.datetime) -> None:
    """Send the steward mail and record it; a project that can have no steward gets none."""
    try:
        address = MB.validate_address(cfg, f"steward:{project}")
    except ValueError:
        listening = False
    else:
        listening = E.reader_holder(cfg, f"mailbox:{address}") is not None
        MB.send(cfg, to=address, frm="conductor", kind="info", needs_reply=False,
                text=_steward_text(cfg, project, period["since"], now))
    period["steward_at"], period["listening"] = store.now_iso(now), listening


def _tell(cfg, doc: dict, project: str, values: dict, asking: set, asked_at: list,
          now: dt.datetime) -> None:
    """Send what is due for one period, saving after each send. `asked_at` are the creation
    times of every escalation of the project, open or not."""
    period = doc["periods"][project]
    steward_at = SG._time(period.get("steward_at"))
    if steward_at and not period.get("asked") and (
            project in asking or any(when >= steward_at for when in asked_at)):
        period["asked"] = True
        _save(cfg, doc)
    if period.get("asked") or project in asking:
        return
    if not steward_at:
        if _minutes_since(period["since"], now) < values["after_min"]:
            return
        _mail_steward(cfg, project, period, now)
        _save(cfg, doc)
    listening = period.get("listening")
    if period.get("human_at") or (listening is not False and _minutes_since(
            period["steward_at"], now) < values["human_after_min"]):
        return
    steward = "A steward was listening" if listening else "No steward was listening"
    MB.send(cfg, to="human", frm="conductor", kind="info", needs_reply=False,
            text=f"{project} is idle since {_when(period['since'])}: nothing is queued and there "
                 f"is open work. {steward}. Run: {_suggest_command(project)}")
    period["human_at"] = store.now_iso(now)
    _save(cfg, doc)


def _pass(cfg, values: dict, now: dt.datetime) -> None:
    doc = load(cfg)
    if not values["after_min"]:                     # off: forget the periods
        if doc["periods"]:
            doc["periods"] = {}
            _save(cfg, doc)
        return
    last = SG._time(doc.get("evaluated_at"))
    if last is not None and 0 <= (now - last).total_seconds() < EVERY_S:
        return
    doc["evaluated_at"] = store.now_iso(now)        # first: a failed read waits a minute too
    _save(cfg, doc)
    with Q.read_once():
        campaigns, records = _campaigns(cfg), _escalations(cfg)
        projects = {st.get("id"): _project_of(st) for st in campaigns}

        def owner(rec):
            return rec.get("project") or projects.get(rec.get("campaign"))

        asking = {owner(r) for r in ESC.open_live(cfg)}
        doc["periods"] = _periods(cfg, doc, campaigns, asking, now)
    _save(cfg, doc)
    for project in doc["periods"]:
        asked_at = [when for r in records
                    if owner(r) == project and (when := SG._time(r.get("created")))]
        try:
            _tell(cfg, doc, project, values, asking, asked_at, now)
        except Exception as e:                  # noqa: BLE001 — retried at the next evaluation
            _log(cfg, f"{project}: {type(e).__name__}: {e}")


def _log(cfg, problem: str) -> None:
    """Into the runner's journal, once per process and problem."""
    key = (str(cfg.get("data_dir")), problem)
    if key not in _logged:
        _logged.add(key)
        Q.journal(cfg, "dry_failed", error=problem)


def on_tick(cfg, now=None) -> None:
    """The runner's tick: at most once a minute, start and end the dry periods and send what is
    due. Never raises."""
    try:
        values, problems = settings_for(cfg)
        for problem in problems:
            _log(cfg, problem)
        with M.flock(cfg, LOCK, wait=False) as held:
            if held:
                _pass(cfg, values, now or SG._now())
    except Exception as e:                      # noqa: BLE001 — never let it cost the tick
        _log(cfg, f"{type(e).__name__}: {e}")


# ---- quiet marks and reading ------------------------------------------------------------------

def _canonical(cfg, project: str, doc: dict) -> str:
    """The project's own spelling: a registered one, or one the queue or the store already
    names. ValueError for any other."""
    name = (project or "").strip()
    known = [p["name"] for p in projects_payload(cfg)["projects"]]
    known += [_project_of(st) for st in store.list_campaigns(cfg, include_terminal=True)]
    known += [*doc["quiet"], *doc["periods"]]
    if name in known:
        return name
    hit = next((n for n in known if n.casefold() == name.casefold()), None)
    if hit is None:
        raise ValueError(f"unknown project {name!r}; known: "
                         f"{', '.join(sorted(set(known))) or '(none)'}")
    return hit


def set_quiet(cfg, project: str, *, by: str, reason: str | None = None, now=None) -> str:
    """Mark `project` quiet and end its dry period; the marked name."""
    now = now or SG._now()
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        name = _canonical(cfg, project, doc)
        doc["quiet"][name] = {"at": store.now_iso(now), "by": by, "reason": reason}
        doc["periods"].pop(name, None)
        _save(cfg, doc)
    return name


def remove_quiet(cfg, project: str) -> tuple[str, bool]:
    """`(name, whether it was marked)`."""
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        name = _canonical(cfg, project, doc)
        marked = doc["quiet"].pop(name, None) is not None
        if marked:
            _save(cfg, doc)
    return name, marked


def section(cfg) -> list[dict]:
    """`[{project, since}]` of the periods the human was told about, longest dry first."""
    doc = load(cfg)
    rows = [{"project": name, "since": period["since"]}
            for name, period in doc["periods"].items()
            if period.get("human_at") and name not in doc["quiet"]]
    return sorted(rows, key=lambda r: (SG._time(r["since"]), r["project"]))
