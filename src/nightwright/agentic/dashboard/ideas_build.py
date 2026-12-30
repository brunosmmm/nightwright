"""The ideas documents (SPEC-0715): every idea's list row, full detail and search text, built at
once from the code the terminal's ideas tab uses (`ideas_board`, `idea_desk`) and the identity
resolver (SPEC-0677). This module computes no bucket, status, run or link itself.

It runs in its own `spawn` process (`ideas.spawn_build`), so the server's threads never wait on
its interpreter lock, and writes one file in `agentic/dashboard/`; no org, spec or campaign file
is written."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
import time
from pathlib import Path

from ... import fileindex, project_colors
from ... import idea_origin as IO
from ... import ideas_board as B
from ... import pictures, system_map
from ...idea_desk import _dedupe_idea_tasks, idea_facts
from ...ideas_queue import idea_key
from ...identity import CONFLICT, NONE, UNKNOWN, Index
from ...org import load_tasks
from ...org_markup import from_org_body
from ...report import _idea_freshness_key
from ...rules import project_shown
from ...workflow import one_other_repos
from . import livecfg
from .ideas import BUILD_SCHEMA, DETAIL_SCHEMA, LIST_SCHEMA, MAP_SCHEMA, map_roots

log = logging.getLogger(__name__)

_SENTINEL_KEYS = {B.ALL: "all", B.NO_PROJECT: "none"}
UNPLACED_MAX = 200                  # the unplaced files a map document lists
_EXPLICIT = ("workstream", "handed_off", "explored_at", "folded_into", "superseded_by",
             "close_reason")


def _known(value):
    """`value` with every absent or empty string as `"none"`."""
    if isinstance(value, dict):
        return {k: _known(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_known(v) for v in value]
    return NONE if value is None or value == "" else value


def _stamp(value) -> str:
    return value.isoformat() if value is not None else UNKNOWN


def _epic(records) -> str:
    named = {(r["epic_project"], r["epic"]) for r in records if r["epic"] not in (NONE, UNKNOWN)}
    if len(named) > 1 or any(r["epic"] == CONFLICT for r in records):
        return CONFLICT
    if named:
        return named.pop()[1]
    return UNKNOWN if not records or any(r["epic"] == UNKNOWN for r in records) else NONE


def _epic_project(records, epic) -> str:
    """The project of the epic `_epic` named, else `"none"`."""
    if epic in (NONE, UNKNOWN, CONFLICT):
        return NONE
    return next((r["epic_project"] for r in records if r["epic"] == epic), NONE)


def _waits(records) -> list[dict]:
    """The waits of all of an idea's records, each once."""
    out = {}
    for record in records:
        for w in record["waits"] if isinstance(record["waits"], list) else []:
            out.setdefault((w["ref_kind"], w["project"], w["ref"]), w)
    return list(out.values())


def _prerequisites(records):
    waits = _waits(records)
    if waits:
        return [{"ref": w["ref"], "ref_kind": w["ref_kind"], "project": w["project"],
                 "met": UNKNOWN if w["met"] is None else w["met"]} for w in waits]
    return UNKNOWN if not records or any(r["waits"] == UNKNOWN for r in records) else NONE


def _waited_on_by(records: dict, titles: dict) -> dict:
    """`{idea id: [{id, title, ref}]}`: the waits for an idea or one of its specs, inverted."""
    by_number: dict = {}
    by_spec: dict = {}
    for iid, recs in records.items():
        by_number.setdefault(idea_key(iid) or iid, []).append(iid)
        for r in recs:
            if r["spec_id"] not in (NONE, UNKNOWN):
                by_spec.setdefault((r["project"], r["spec_id"]), []).append(iid)
    out: dict = {}
    for waiter, recs in records.items():
        for w in _waits(recs):
            if w["ref_kind"] == "idea":
                targets = by_number.get(idea_key(w["ref"]), [])
            elif w["ref_kind"] == "spec":
                targets = [*by_spec.get((w["project"], w["spec_id"]), []),
                           *by_number.get(idea_key(w["idea_id"]), [])]
            else:
                continue
            for target in dict.fromkeys(targets):
                if target != waiter:
                    out.setdefault(target, []).append(
                        {"id": waiter, "title": titles[waiter], "ref": w["ref"]})
    return out


def _spec(item):
    link = item.link
    if link is None:
        return item.spec_text
    return {"id": link.id, "status": link.status, "via": link.via or NONE}


def _waiting_on(prerequisites) -> str:
    listed = prerequisites if isinstance(prerequisites, list) else []
    return next((p["ref"] for p in listed if p["met"] is False), NONE)


def _records(index, iid) -> list:
    """`of_idea`, [] as for an unknown id when it fails: one bad record costs only its idea's
    (SPEC-0845)."""
    try:
        return index.of_idea(iid)
    except (Exception, SystemExit) as e:        # noqa: BLE001 - the page still serves
        log.warning("identity records of %s unavailable: %s: %s", iid, type(e).__name__, e)
        return []


_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _care_lists(cfg) -> dict | None:
    """SPEC-0894: what `nw idea care` lists as closed, asked and (SPEC-0898) proposed, by idea id;
    None when it cannot be read. Reads afresh, so it is called before the board is loaded."""
    from .. import idea_care as IC
    from .. import idea_sort as IS
    try:
        found = IC.view(cfg)
        lists = {key: {e["idea"]: e for e in found[key]} for key in ("closed", "asks")}
        proposed: dict = {}
        for p in sorted(found["proposals"], key=lambda p: IS.KINDS.index(p["kind"])):
            proposed.setdefault(p["idea"], []).append(
                {"kind": p["kind"], "value": p["value"], "title": p["value_title"],
                 "why": p["why"], "date": p["date"]})
        return {**lists, "proposals": proposed}
    except (Exception, SystemExit) as e:        # noqa: BLE001 - the page still serves
        log.warning("dashboard idea care unavailable: %s: %s", type(e).__name__, e)
        return None


def _care(cfg, task, lists) -> dict | str:
    """SPEC-0894 §1: what nw closed, asks, last checked and (SPEC-0898) proposes on one idea,
    else `"none"`."""
    from .. import idea_care as IC
    if lists is None:
        return NONE
    props = task.properties
    iid = (props.get("ID") or "").strip()
    closed = ask = checked = None
    seen = (props.get("NW_CHECKED") or "").split()          # date, class in words, commit
    if len(seen) >= 3 and _DAY.match(seen[0]):
        checked = {"date": seen[0], "class": " ".join(seen[1:-1])}
    entry = lists["closed"].get(iid)
    if entry and IC.closes(cfg, task.state) and _DAY.match(entry["date"]):
        reason = (props.get("CLOSE_REASON") or "").strip()
        closed = {"date": entry["date"], "text": reason if reason.startswith("Closed by nw on ")
                  else f"Closed by nw on {entry['date']} ({entry['by']}): {entry['evidence']}"}
    entry = lists["asks"].get(iid)
    if entry and not IC.closes(cfg, task.state):
        marked = (props.get("NW_CARE") or "").split(" | ")
        date = checked["date"] if checked else marked[2] if len(marked) > 2 else ""
        ask = {"date": date if _DAY.match(date) else NONE,
               "class": IC.ask_class(entry["class"]), "evidence": entry["evidence"] or NONE}
    proposals = lists["proposals"].get(iid, [])
    if closed is ask is checked is None and not proposals:
        return NONE
    return {"closed": closed, "ask": ask, "checked": checked, "proposals": proposals}


def _care_activity(activity, rows, built) -> list:
    """SPEC-0894 §2: the feed with nw's closes, questions and checks, newest first and cut to the
    board's limit. `built` is `{idea id: day of its `built` entry}`. A day's closes and questions
    lead it and its counted checks end it."""
    added, replaced, checked = [], set(), {}
    for row in rows:
        care = row["care"] if isinstance(row["care"], dict) else {}
        closed, ask, seen = care.get("closed"), care.get("ask"), care.get("checked")
        if closed and built.get(row["id"]) != closed["date"]:
            replaced.add((row["id"], closed["date"]))
            added.append((2, {"when": closed["date"], "kind": "nw-closed", "id": row["id"],
                              "text": "closed by nw"}))
        proposals = care.get("proposals") or []
        asked = [a["date"] for a in [ask, *proposals] if a and a["date"] != NONE]
        if asked:                                   # SPEC-0898: one line per idea
            added.append((2, {"when": max(asked), "kind": "nw-asks", "id": row["id"],
                              "text": "nw asks"}))
        if seen and not closed and not ask and not proposals:
            key = (seen["date"], row["project"])
            checked[key] = checked.get(key, 0) + 1
    for (day, project), count in sorted(checked.items()):
        added.append((0, {"when": day, "kind": "nw-checked", "id": NONE, "project": project,
                          "count": count, "text": f"nw checked {count} "
                          f"{'idea' if count == 1 else 'ideas'}; nothing closed or asked"}))
    ranked = [(1, a) for a in activity
              if not (a["kind"] == "updated" and (a["id"], a["when"][:10]) in replaced)]
    # stable: the entries of one day and rank keep their order
    ranked = sorted([*ranked, *added], key=lambda r: (r[1]["when"][:10], r[0]), reverse=True)
    return [a for _rank, a in ranked[:B.ACTIVITY_LIMIT]]


def _row(board, item, records, facts, care=NONE) -> dict:
    row, prerequisites, epic = item.row, _prerequisites(records), _epic(records)
    return {
        "id": item.id,
        "title": row.heading or NONE,
        "project": row.project or B.NO_PROJECT_LABEL,
        "epic": epic,
        "epic_project": _epic_project(records, epic),
        "state": row.state or UNKNOWN,
        "kind": row.kind,
        "origin": (item.task.properties.get(IO.PROPERTY) or "").strip() or NONE,    # SPEC-0864
        "tags": sorted(item.task.tags),
        "priority": row.priority or NONE,
        "bucket": item.bucket,
        "spec": _spec(item),
        "rollup": {"built": item.rollup[0], "total": item.rollup[1]} if item.rollup else NONE,
        "open_questions": row.open_questions,
        "clock_open": row.clock_open,
        "created": _stamp(item.created),
        "updated": _stamp(item.updated),
        "after": ([p["ref"] for p in prerequisites] if isinstance(prerequisites, list)
                  else prerequisites),
        "runs": [{"id": r.id, "state": r.state or UNKNOWN, "day": r.day or UNKNOWN,
                  "reason": r.park_reason or NONE, "resume_to": r.resume_to or NONE}
                 for r in board.campaigns_for(item.id)],
        "explored": facts.get("explored") or 0,
        "waiting_on": _waiting_on(prerequisites),
        "care": care,
    }


def _question(q) -> dict:
    out = {"text": q.get("text") or NONE, "priority": q.get("priority") or NONE}
    if q.get("body"):
        out["rationale"] = q["body"]
    return out


def _picture(item, summary) -> dict | None:
    """SPEC-0787: the content of the linked spec's `nw-picture` block, else of the idea's sketch.
    A broken spec block gives nothing rather than the sketch."""
    info = item.link.info if item.link else None
    if info is not None and info.path is not None and info.status != "rejected":
        try:
            content, problems = pictures.read(info.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return None
        if content is not None:
            stage = "built" if info.status in ("done", "shipped") else "planned"
            return {"source": "spec", "stage": stage, **content}
        if problems:
            return None
    content, _ = pictures.read(from_org_body(summary))
    return content and {"source": "sketch", "stage": "sketch", **content}


def _postmerge_check(cfg, item) -> list[dict]:
    """SPEC-0827: the check facts of a check idea, found by its `:ORIGIN:` (SPEC-0857)."""
    from .. import postcheck as PC
    from .. import store
    origin = IO.parse(item.task.properties.get(IO.PROPERTY))
    if not origin or origin.cls != IO.POSTMERGE_CHECK:
        return []
    try:
        return PC.view(cfg, store.read_state(cfg, origin.ref), origin.key)
    except Exception:                       # noqa: BLE001 - no such campaign: no lines
        return []


def _detail(row, item, facts, records, waited_on_by, cfg=None) -> dict:
    questions = facts.get("question_items") or []
    resolved = [q for q in questions if q.get("state") == "resolved"]
    doc = {"schema": DETAIL_SCHEMA, **row}
    if item.link is not None:
        info = item.link.info
        doc["spec"] = {**row["spec"], "title": (info.title if info else "") or UNKNOWN,
                       "outbound": bool(info and info.outbound),
                       "exported": bool(info and info.exported)}
    doc["built_at"] = item.built_at.isoformat() if item.built_at is not None else NONE
    doc.update({key: facts.get(key) or NONE for key in _EXPLICIT})
    doc.update({
        "summary": facts.get("summary") or NONE,
        "open_questions": [_question(q) for q in questions if q.get("state") != "resolved"],
        "resolved_questions": [_question(q) for q in resolved],
        "log": facts["log_entries"],
        "clocked_hours": float(facts.get("clocked_hours") or 0.0),
        "next": facts["next"] or NONE,
        "research": _known(facts.get("research") or NONE),
        "extensions": _known(facts.get("extensions") or []),
        "prerequisites": _prerequisites(records),
        "waited_on_by": waited_on_by,
    })
    picture = _picture(item, facts.get("summary") or "")
    if picture:
        doc["picture"] = picture
    checks = _postmerge_check(cfg, item) if cfg else []
    if checks:
        doc["postmerge_check"] = checks
    return doc


def _attachments(cfg, details) -> None:
    """SPEC-1000: `attachments` in the detail document of each idea with stored records: those of
    its project that name the idea, its linked spec or that spec's successor, and every
    `attached` record that names the idea, whatever its project (SPEC-1002)."""
    from .. import attachments as ATT
    from .campaign import _cleaned, clean
    try:
        stored = ATT.records(cfg)
        by_idea, by_spec = {}, {}           # `(project, id)`: positions in `stored`
        attached = {}                       # id: positions of the `attached` records
        for n, rec in enumerate(stored):
            idea, spec = idea_key(rec.get("idea")), str(rec.get("spec") or "").lower()
            if idea:
                by_idea.setdefault((rec.get("project"), idea), []).append(n)
                if rec.get("owner") == "attached":
                    attached.setdefault(idea, []).append(n)
            if spec:
                by_spec.setdefault((rec.get("project"), spec), []).append(n)
        for iid, detail in details.items():
            project, link = detail["project"], detail["spec"]
            mine = set(by_idea.get((project, idea_key(iid)), ()))
            mine.update(attached.get(idea_key(iid), ()))
            # a `foreign` or `?` link's id may be another spec of this repo
            if isinstance(link, dict) and link["status"] not in ("foreign", "?"):
                for sid in (link["id"], link["via"]):
                    if sid != NONE:
                        mine.update(by_spec.get((project, sid.lower()), ()))
            found = ATT.grouped(stored[n] for n in sorted(mine))
            if found is not None:
                detail["attachments"] = _cleaned(found)
    except Exception as e:                          # noqa: BLE001 - the page still serves
        log.warning("dashboard stored pictures unavailable: %s: %s", type(e).__name__, e)
        for detail in details.values():
            detail["attachments"] = {"error": clean(f"{type(e).__name__}: {e}")}


def _projects(board) -> list[dict]:
    scores = {s.key: s for s in board.scoreboard}
    return [{"key": _SENTINEL_KEYS.get(e.key, e.key), "label": e.label,
             "sentinel": e.key in _SENTINEL_KEYS, "open": e.open, "in_flight": e.in_flight,
             "built": e.built, "dropped": e.dropped, "new_recent": scores[e.key].new_recent,
             "built_recent": scores[e.key].built_recent} for e in board.rail]


def _project_slots(cfg, rows) -> dict:
    """`{project: 1..8}`, as `identity_doc.annotate`; `{}` when the colors cannot be had."""
    names = sorted({r["project"] for r in rows} - {B.NO_PROJECT_LABEL})
    try:
        slots = project_colors.slots(cfg, names) if names else {}
        return {p: n + 1 for p, n in slots.items()}
    except Exception as e:                          # noqa: BLE001 - colors never fail a build
        log.warning("dashboard project colors unavailable: %s: %s", type(e).__name__, e)
        return {}


def _owned_file(owns) -> str:
    """The file a map entry is, when its one `owns` pattern ends in a plain name."""
    last = owns[0].split("/")[-1] if len(owns) == 1 else ""
    return last if last and "*" not in last and "?" not in last else NONE


def _built_time(stamp) -> float:
    try:
        return dt.datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return float("-inf")


def _data_doc(project, found):
    """SPEC-0808: the stored data of a map document, `NONE` without a usable list."""
    if found is None:
        return NONE
    return {"title": found["title"] or f"{project}: what is stored", "says": found["says"] or NONE,
            "records": [{"name": r["name"], "where": r["where"] or NONE, "fields": r["fields"]}
                        for r in found["records"]],
            "links": found["links"], "rows": found["rows"]}


def _map_doc(project, found, unplaced, rows, details) -> dict:
    """SPEC-0800: the map document of one project. `rows` are the list's, in its order."""
    entries: dict = {}
    for entry in found["entries"]:
        if entry["name"] is not None:
            entries.setdefault(entry["name"], entry)
    # one level only: an `in` naming itself, no entry or an inner entry counts as none
    parents = {name: e["in"] if e["in"] != name and e["in"] in entries
               and entries[e["in"]]["in"] is None else NONE for name, e in entries.items()}
    live = [r for r in rows if r["project"] == project and r["bucket"] != "dropped"]
    parts = {r["id"]: details[r["id"]].get("picture", {}).get("part") for r in live}

    def ideas(name):
        held = {name, *(n for n, parent in parents.items() if parent == name)}
        named = [r for r in live if parts[r["id"]] in held]
        built = sorted((r for r in named if r["bucket"] == "built"), reverse=True,
                       key=lambda r: _built_time(details[r["id"]]["built_at"]))
        return [r["id"] for r in built + [r for r in named if r["bucket"] != "built"]]

    largest = sorted(unplaced, key=lambda f: (f[1] is None, -(f[1] or 0), f[0]))[:UNPLACED_MAX]
    return {
        "schema": MAP_SCHEMA, "project": project,
        "title": found["title"] or f"{project}: the system map",
        "entries": [{"name": name, "does": e["does"] or NONE, "in": parents[name],
                     "kind": e["kind"],
                     "uses": {k: v for k, v in e["uses"].items() if k in entries and k != name},
                     "file": _owned_file(e["owns"]), "ideas": ideas(name)}
                    for name, e in entries.items()],
        "rows": found.get("rows", {}), "quiet": found.get("quiet", []),
        "data": _data_doc(project, found.get("records")),
        "unplaced": {"total": len(unplaced),
                     "files": [{"path": p, "lines": NONE if n is None else n} for p, n in largest]},
        "problems": found["problems"],
    }


def _maps(cfg, rows, details) -> dict:
    """`{project: map document}`; a project whose root or map cannot be read is left out."""
    def failed(project, e):
        log.warning("dashboard system map of %s left out: %s: %s", project, type(e).__name__, e)

    out = {}
    for project, root in map_roots(cfg, failed):
        if not project_shown(cfg, project):                     # SPEC-0861
            continue
        try:
            found = system_map.load_map(root)
            if found is not None:
                out[project] = _map_doc(project, found, system_map.unplaced(root), rows, details)
        except Exception as e:                      # noqa: BLE001 - a map never fails a build
            failed(project, e)
    return out


def _facts(cfg, task) -> dict:
    """`idea_facts`. An org file written during the build moves its ideas (the read then raises
    `drift`), so a moved idea is found again."""
    for _ in range(3):
        try:
            return idea_facts(cfg, task)
        except ValueError:
            iid = task.properties["ID"]
            found = _dedupe_idea_tasks(cfg, [t for t in load_tasks(cfg)
                                             if t.is_idea and t.properties.get("ID") == iid])
            if not found:
                raise
            task = found[0]
    return idea_facts(cfg, task)


def _unlist(details: dict, listed: set) -> None:
    """SPEC-0861: no idea's page holds back an unlisted idea; a wait for one is marked
    `hidden`, so the reader links it instead of saying it was not found."""
    hidden = {idea_key(iid) or iid for iid in details if iid not in listed}
    for detail in details.values():
        detail["waited_on_by"] = [w for w in detail["waited_on_by"] if w["id"] in listed]
        waits = detail["prerequisites"]
        for w in waits if isinstance(waits, list) else []:
            if w["ref_kind"] == "idea" and (idea_key(w["ref"]) or w["ref"]) in hidden:
                w["hidden"] = True


@one_other_repos()                              # SPEC-0819: for every idea's next hint
def build(cfg) -> dict:
    """The `nw.dashboard.ideas.build.v1` document: the list, the details and search texts by id."""
    if cfg.get("cache_dir"):
        fileindex.use(cfg["cache_dir"])         # SPEC-0700; `cache_dir` also serves SPEC-0652
    care = _care_lists(cfg)
    board = B.load_board(cfg)
    index = Index(cfg)
    items = [i for i in board.items if (i.task.properties or {}).get("ID")]
    with index._read_once():
        records = {i.id: _records(index, i.id) for i in items}
    waited = _waited_on_by(records, {i.id: i.row.heading or NONE for i in items})
    ideas, details, search = [], {}, {}
    # SPEC-0780: the terminal's order, the all-projects buckets one after another
    ordered = [i for _, bucket in board.buckets(B.ALL, show_dropped=True) for i in bucket
               if (i.task.properties or {}).get("ID")]
    for item in ordered:
        facts = _facts(cfg, item.task)
        row = _row(board, item, records[item.id], facts, _care(cfg, item.task, care))
        ideas.append(row)
        details[item.id] = _detail(row, item, facts, records[item.id], waited.get(item.id, []),
                                   cfg)
        search[item.id] = {"key": list(_idea_freshness_key(item.task)),
                           "heading": item.task.heading or "", "summary": facts["summary"],
                           "questions": facts["questions"], "log": facts["log"]}
    # SPEC-0861: a project that is not shown leaves the list and every count; each of its ideas
    # keeps its details, so its own page still opens from a direct link
    shown = B.build_board([(i.row, i.task) for i in board.items
                           if project_shown(cfg, i.row.project)],
                          board.specs, now=dt.datetime.now(tz=cfg.get("_tz")))
    listed = {i.id for i in shown.items}
    _attachments(cfg, details)
    _unlist(details, listed)
    ideas = [r for r in ideas if r["id"] in listed]
    search = {iid: s for iid, s in search.items() if iid in listed}
    maps = _maps(cfg, ideas, details)
    built_at = dt.datetime.now().astimezone(cfg.get("_tz")).isoformat(timespec="seconds")
    built = {i.id: i.built_at.date().isoformat() for i in shown.items
             if i.bucket == B.BUILT and i.built_at is not None}
    activity = [{"when": a.when.isoformat(), "kind": a.kind,
                 "id": a.item.id if (a.item.task.properties or {}).get("ID") else NONE,
                 "text": a.text} for a in shown.activity]
    listing = {
        "schema": LIST_SCHEMA, "built_at": built_at, "ideas": ideas, "projects": _projects(shown),
        "activity": _care_activity(activity, ideas, built),
        "unaddressable": sum(not (i.task.properties or {}).get("ID") for i in shown.items),
        "specs": {sid: {"title": info.title or UNKNOWN, "status": info.status or UNKNOWN,
                        "kind": info.kind or UNKNOWN} for sid, info in board.specs.items()},
        "project_slots": _project_slots(cfg, ideas),
        "maps": {p: {"title": d["title"], "parts": [e["name"] for e in d["entries"]]}
                 for p, d in maps.items()},
    }
    stamp = cfg.get(livecfg.STAMP)              # SPEC-0871: which settings built the file
    return {"schema": BUILD_SCHEMA, "built_at": built_at, "saved_at": time.time(),
            "list": listing, "details": details, "search": search, "maps": maps,
            **({} if stamp is None else {"stamp": stamp})}


def write(cfg, path) -> None:
    """Build and replace `path` atomically, mode 0600."""
    data = json.dumps(build(cfg))
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def child(cfg, path, conn, nice: int = 0) -> None:
    """The build process: send None, or what failed, over `conn`."""
    try:
        if nice:
            with contextlib.suppress(OSError):  # then at the inherited priority
                os.nice(nice)
        write(cfg, path)
        fileindex.flush()                       # a `multiprocessing` child runs no `atexit`
        conn.send(None)
    except BaseException as e:                  # noqa: BLE001 - the parent reports it
        conn.send(f"{type(e).__name__}: {e}")
    finally:
        conn.close()
