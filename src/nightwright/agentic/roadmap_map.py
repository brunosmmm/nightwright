"""SPEC-0681: the `projects`, `map` and `ideas` keys of `nw.dashboard.roadmap.v1`: every project's
unfinished items, their unmet waits, their epics and the open ideas, all resolved through one
`identity.Index`. Idea ids and titles here are local output only (SPEC-0535). Queue side: never
imports the dashboard. The one write is `project_colors`'."""
from __future__ import annotations

import logging
import re

from .. import identity as ID
from .. import project_colors
from ..explore import explored_count
from ..rules import project_shown
from ..spec_links import link_value
from ..spec_scope import idea_project
from . import followups as FU
from . import project as P
from . import queue as Q
from . import roadmap_view as RV
from . import store

log = logging.getLogger(__name__)

IDEA_CLOSED = ("PROMOTED", "EXPORTED", "SHIPPED", "DROPPED", "RESEARCHED")
SPEC_DROPPED = ("rejected", "superseded")
TITLE_MAX = 160


class _Map:
    """A piece of work is keyed `("spec", project, spec id)`, `("idea", idea id)` or
    `("campaign", campaign id)`: a spec or an idea and its campaigns are one piece."""

    def __init__(self, cfg, idx: ID.Index):
        self.cfg, self.idx = cfg, idx
        self.status: dict = {}                  # (project, sid) -> (status, front matter)
        for key, spec in idx.specs.items():
            fm = spec.fm
            if not fm:                          # unreadable: listed unless clearly closed
                try:
                    text = spec.path.read_text(encoding="utf-8")
                except (OSError, ValueError):
                    text = ""
                fm = {**RV._salvage(spec.path, text), **fm}
            self.status[key] = str(fm.get("status") or ""), fm
        self.unfinished = {key for key, (status, fm) in self.status.items()
                           if key[1] != "SPEC-0000"
                           and (idx.specs[key].branch_only           # its `done` is not merged
                                or (status not in RV.CLOSED if fm.get(RV.UNREADABLE)
                                    else status in RV.UNFINISHED))}
        self.tasks = {iid: ID._newest(carriers) for iid, carriers in idx.ideas.items()}
        self.open_ideas = {iid: t for iid, t in self.tasks.items()
                           if t.state not in IDEA_CLOSED and not self.specs_of(t)}
        self.claimers: dict = {}                # spec key -> the ideas that claim it
        for task in idx._all_ideas():
            for key in self.specs_of(task):
                self.claimers.setdefault(key, []).append(task)
        self.campaigns: dict = {}               # piece -> every campaign of it, newest first
        for st in idx.campaigns:
            self.campaigns.setdefault(self.piece_of(st), []).append(st)
        self.live = {}                          # piece -> its live campaigns
        for piece, group in self.campaigns.items():
            if alive := [s for s in group if s.get("state") not in store.TERMINAL_STATES]:
                self.live[piece] = alive
        # ideas with a live idea campaign, one that already names its new spec included
        self.live_ideas = {ID._canon((st.get("idea") or {}).get("id"))
                           for group in self.live.values() for st in group
                           if st.get("kind") == "idea"}
        self._loads: dict = {}                  # project -> its config loads
        self.resolved: dict = {}                # piece -> its records, set by `_items`
        self.pieces: dict = {}                  # `map.items` key -> piece
        self._members: dict = {}                # (project, epic id) -> its members, None: failed

    def shown(self, piece, records: list) -> bool:
        """SPEC-0861: a piece of a project that is not shown is on the map only for its live
        campaign."""
        if piece in self.live or piece[0] == "idea" and piece[1] in self.live_ideas:
            return True
        return project_shown(self.cfg, piece[1] if piece[0] == "spec" else records[0]["project"])

    def specs_of(self, task) -> list:
        return self.idx.specs_of(task)

    def members(self, project, sid) -> list[dict] | None:
        """The epic's members, None when the lookup fails: logged once (SPEC-0845)."""
        if (project, sid) not in self._members:
            try:
                self._members[project, sid] = self.idx.epic_members(project, sid)
            except (Exception, SystemExit) as e:    # noqa: BLE001 - costs only this epic's
                log.warning("members of epic %s/%s unavailable: %s: %s", project, sid,
                            type(e).__name__, e)
                self._members[project, sid] = None
        return self._members[project, sid]

    def _config_loads(self, project) -> bool:
        if project not in self._loads:
            try:
                P.project_config(self.cfg, project)
                self._loads[project] = True
            except (Exception, SystemExit):     # any failure: admission would refuse it too
                self._loads[project] = False
        return self._loads[project]

    def action(self, iid) -> dict:
        """SPEC-0712: `{"action": …}` for an idea that may be offered `Add to queue`, else {}.
        Cheap facts only; admission is checked when the preview is asked for."""
        task = self.open_ideas.get(iid)         # open ideas have no spec
        if (task is None or not Q._IDEA_ID_RE.match(iid) or not Q.idea_is_open(task)
                or ("idea", iid) in self.live or iid in self.live_ideas):
            return {}
        try:
            project = Q.idea_queue_project(self.cfg, task)
        except ValueError:                      # an unregistered `default_project`
            return {}
        if not project or not self._config_loads(project):     # SPEC-0849: no project, no add
            return {}
        return {"action": {"kind": "add", "idea": iid}}

    def piece_of(self, st) -> tuple:
        project = st.get("project") or ID.INTERNAL_PROJECT
        if ID._campaign_kind(st) == "work":
            if st.get("spec_id"):
                return "spec", project, ID._canon(st["spec_id"])
            if iid := ID._canon((st.get("idea") or {}).get("id")):
                task = self.tasks.get(iid)
                keys = [k for k in (self.specs_of(task) if task else []) if k in self.unfinished]
                return ("spec", *keys[0]) if len(keys) == 1 else ("idea", iid)
        return "campaign", str(st.get("id"))

    def records(self, piece) -> list[dict]:
        """The resolver's records of one piece; together they hold all its waits. When that fails,
        one record with every field `not recorded` (SPEC-0845)."""
        try:
            return self._records(piece)
        except (Exception, SystemExit) as e:        # noqa: BLE001 - costs only this piece's
            log.warning("identity records of %s unavailable: %s: %s", " ".join(piece),
                        type(e).__name__, e)
            return [ID._record()]

    def _records(self, piece) -> list[dict]:
        idx, live = self.idx, self.live.get(piece, [])
        if piece[0] == "spec" and piece[1:] in self.unfinished:
            spec = idx.specs[piece[1:]]
            own = idx.spec_idea[spec.key][1]
            return [idx._spec_record(spec, states=live),
                    *(idx._spec_record(spec, states=[], asking=t)
                      for t in self.claimers.get(spec.key, [])
                      if t is not own and t.state not in IDEA_CLOSED)]
        if piece[0] == "idea" and piece[1] in self.open_ideas:
            return [idx._idea_record(self.open_ideas[piece[1]], states=live)]
        return [idx.of_campaign(st) for st in live]

    def targets(self, wait: dict, candidates: set) -> tuple[list, str]:
        """The pieces an unmet wait points at, else `([], why)`. Any piece that can be on the map
        is in `candidates`, work that is there only through its live campaign included."""
        if wait["met"] is None:
            return [], "not found"
        if wait["ref_kind"] == "spec":
            key = wait["project"], wait["spec_id"]
            if ("spec", *key) in candidates:
                return [("spec", *key)], ""
            dropped = self.status[key][0] in SPEC_DROPPED
        elif wait["ref_kind"] == "idea":
            task = self.tasks[wait["ref"]]
            keys = self.specs_of(task)
            found = [("spec", *k) for k in keys if ("spec", *k) in candidates]
            if not found and ("idea", wait["ref"]) in candidates:
                found = [("idea", wait["ref"])]
            if not found:       # SPEC-0744: it is built, parts split off it are not
                for ref in wait.get("open_parts") or ():
                    part = self.tasks.get(ref)
                    keys_of = self.specs_of(part) if part else [(wait["project"], ref)]
                    found += [p for p in [*(("spec", *k) for k in keys_of), ("idea", ref)]
                              if p in candidates and p not in found]
            if found:
                return found, ""
            dropped = task.state == "DROPPED" or bool(keys) and all(
                self.status[k][0] in SPEC_DROPPED for k in keys)
        else:
            piece = next((self.piece_of(s) for s in self.idx.campaigns
                          if s.get("id") == wait["ref"]), None)
            if piece in candidates:
                return [piece], ""
            dropped = False
        return [], "dropped" if dropped else "not on the map"


def _epic_ref(record: dict) -> str:
    if record["epic"] in (ID.NONE, ID.UNKNOWN, ID.CONFLICT):
        return record["epic"]
    return f"{record['epic_project']}/{record['epic']}"


def _titles(title, own, fallback: str) -> dict:
    title = str(title or "") or fallback
    return {"title": title, "short_title": RV._short_title(title, own) or title}


def _is_epic(m: _Map, piece) -> bool:
    return piece[0] == "spec" and m.idx._is_epic(piece[1:])


def _item(m: _Map, piece, records: list, rows: dict, by_campaign: dict) -> dict:
    """One `map.items` entry without its waits, section and `holds`."""
    record, live = records[0], m.live.get(piece)
    st = Q._pick_campaign(live) if live else None
    row = by_campaign.get(st.get("id")) if st else None
    ident, status = piece[-1], None
    if piece[0] == "spec" and piece[1:] in m.unfinished:
        kind, project = "spec", piece[1]
        status, fm = m.status[piece[1:]]
        names = _titles(fm.get("title"), fm.get("short_title"), ident)
        if project == ID.INTERNAL_PROJECT and rows.get(ident, {}).get("spec_status"):
            row = rows[ident]
    elif piece[0] == "idea" and ident in m.open_ideas:
        kind = "idea"
        project = st.get("project") or ID.INTERNAL_PROJECT if st else record["project"]
        names = _titles(m.open_ideas[ident].title[:TITLE_MAX].rstrip(), None, ident)
    else:
        kind, project = "campaign", record["project"]
        title = row["title"] if row else Q.row_view(m.cfg, st, None)["title"]
        names = _titles(title, None, ident)
    state = st.get("state") if st else None
    return {"key": f"{project}/{ident}", "project": project, "id": ident, "kind": kind,
            "idea_id": record["idea_id"], "spec_id": record["spec_id"], **names,
            "epic": _epic_ref(record), "state": state or "none",
            "started": RV._started({"state": state, "spec_status": status}),
            "row": row["key"] if row else "none",
            **(m.action(ident) if kind == "idea" else {})}


def _section(m: _Map, piece, item: dict, blocked: bool, rows: dict) -> str:
    st = Q._pick_campaign(m.live[piece]) if piece in m.live else None
    if item["kind"] == "idea" and not st:
        return "idea"
    status, parts = None, None
    if item["kind"] == "spec":
        status, fm = m.status[piece[1:]]
        blocked = blocked or bool(fm.get(RV.UNREADABLE))        # admission blocks it
        if item["project"] == ID.INTERNAL_PROJECT:
            parts = rows.get(item["id"], {}).get("parts")
    newest = m.campaigns.get(piece)
    return RV._section({"kind": "epic" if _is_epic(m, piece) else "feature",
                        "spec_status": status}, st,
                       RV._newest(newest).get("state") if newest else None, blocked, parts)


def _items(m: _Map, rows: dict) -> list[dict]:
    """`map.items`: the pieces that are on the map, their waits sorted into the three buckets."""
    specs = {("spec", *key) for key in m.unfinished}
    ideas = {("idea", iid) for iid in m.open_ideas}
    candidates = specs | ideas | set(m.live)
    records = m.resolved = {piece: m.records(piece) for piece in candidates}
    # SPEC-0861: before waits are resolved, so that a wait on a hidden piece is `not on the map`
    candidates = {piece for piece in candidates if m.shown(piece, records[piece])}
    ideas &= candidates
    found: dict = {}                            # piece -> [(wait, target pieces, why)]
    joined = set()                              # either end of a wait between two pieces
    for piece, recs in records.items():
        if piece not in candidates:
            continue
        unmet = {(w["ref_kind"], w["project"], w["ref"]): w
                 for r in recs if isinstance(r["waits"], list)
                 for w in r["waits"] if not w["met"]}
        for wait in unmet.values():
            targets, why = m.targets(wait, candidates)
            if piece in targets:                # no item waits on itself
                targets = [t for t in targets if t != piece]
                why = "" if targets else "not on the map"
            found.setdefault(piece, []).append((wait, targets, why))
            for target in targets:
                joined |= {piece, target}
    on_map = set(m.live) | joined
    on_map |= {p for p in specs & candidates if not _is_epic(m, p)}
    # SPEC-0725: an idea that names an unfinished epic is part of it (the resolver names only
    # `kind: epic` specs, so `none`, `not recorded` and `conflict` never match). SPEC-0731: not
    # an automatic review follow-up, which stays in the folded ideas list
    on_map |= {p for p in ideas
               if p in found or (records[p][0]["epic_project"], records[p][0]["epic"]) in m.unfinished
               and not FU.is_follow_up(m.open_ideas[p[1]].properties.get("ORIGIN"))}

    by_campaign = {row["campaign"]: row for row in rows.values() if row["campaign"]}
    items = {p: _item(m, p, records[p], rows, by_campaign) for p in on_map}
    waiters: dict = {}                          # piece -> the pieces that wait on it
    for piece, item in items.items():
        needs, remote, other = set(), set(), set()
        for wait, targets, why in found.get(piece, []):
            ref = wait["ref"] or "?"
            if not targets:
                other.add((ref, why))
            for target in targets:
                waiters.setdefault(target, set()).add(piece)
                there = items[target]
                if there["project"] == item["project"]:
                    needs.add(there["id"])
                else:
                    remote.add((ref, there["project"], there["key"]))
        item["needs"] = sorted(needs)
        item["remote_waits"] = [{"ref": r, "project": p, "key": k} for r, p, k in sorted(remote)]
        item["other_waits"] = [{"ref": r, "why": why} for r, why in sorted(other)]
        item["section"] = _section(m, piece, item, piece in found, rows)
    for piece, item in items.items():
        seen, todo = {piece}, [piece]
        while todo:
            for waiter in waiters.get(todo.pop(), ()):
                if waiter not in seen:
                    seen.add(waiter)
                    todo.append(waiter)
        item["holds"] = len(seen) - 1
    m.pieces = {item["key"]: piece for piece, item in items.items()}
    return sorted(items.values(), key=lambda i: i["key"])


def _epics(m: _Map, items: list, rows: dict) -> list[dict]:
    """`map.epics`: every unfinished epic spec and every epic an item names."""
    named = {tuple(i["epic"].rsplit("/", 1)) for i in items if "/" in i["epic"]}
    named |= {key for key in m.unfinished if m.idx._is_epic(key)}
    out = []
    for project, sid in sorted(named):
        if not (project_shown(m.cfg, project) or ("spec", project, sid) in m.live):
            continue                                    # SPEC-0861: an item may still name it
        states = [member["state"] for member in m.members(project, sid) or []]
        dropped = states.count("dropped")
        left = len(states) - dropped - states.count("finished")
        started = sum(i["started"] for i in items if i["epic"] == f"{project}/{sid}")
        fm = m.status[project, sid][1]
        row = rows.get(sid) if project == ID.INTERNAL_PROJECT else None
        source = link_value(fm, "source_idea") or ""
        out.append({"key": f"{project}/{sid}", "project": project, "id": sid,
                    "idea_id": source if re.fullmatch(r"IDEA-\d+", source) else "none",
                    **_titles(fm.get("title"), fm.get("short_title"), sid),
                    "finished": states.count("finished"), "started": min(started, left),
                    "dropped": dropped,
                    "total": len(states) - dropped,
                    "row": row["key"] if row and row["spec_status"] else "none"})
    return out


def _ideas(m: _Map, items: list) -> list[dict]:
    """`ideas`: the open ideas with no spec that are not items, newest first."""
    listed = {i["id"] for i in items}
    out = []
    for iid, task in m.open_ideas.items():
        if iid in listed or not (project_shown(m.cfg, idea_project(task))
                                 or iid in m.live_ideas):               # SPEC-0861
            continue
        title = task.title[:TITLE_MAX].rstrip() or iid
        updated = (task.properties.get("UPDATED") or "").strip() \
            or (task.properties.get("CREATED") or "").strip()
        out.append({"id": iid, "project": idea_project(task) or ID.UNKNOWN,
                    "title": title,
                    "explored": explored_count(task) >= 1 or task.state == "INCUBATE",
                    "follow_up": FU.is_follow_up(task.properties.get("ORIGIN")),
                    "updated": updated,
                    **m.action(iid)})

    def newest(idea):
        number = idea["id"].rpartition("-")[2]
        return idea["updated"].strip("[]<>"), int(number) if number.isdigit() else 0, idea["id"]

    return sorted(out, key=newest, reverse=True)


def _projects(cfg, items: list, ideas: list, save_colors: bool) -> list[dict]:
    counts: dict = {}

    def entry(name):
        return counts.setdefault(name, {"parked": 0, "running": 0, "queued": 0, "items": 0,
                                        "ideas": 0})

    for item in items:
        tally = entry(item["project"])
        tally["items"] += 1
        if item["section"] in ("parked", "running", "queued"):
            tally[item["section"]] += 1
    for idea in ideas:
        entry(idea["project"])["ideas"] += 1
    slot = project_colors.slots(cfg, [n for n in counts if n != ID.UNKNOWN], save=save_colors)
    order = sorted(counts, key=lambda n: (-counts[n]["parked"], -counts[n]["items"],
                                          -counts[n]["ideas"], n))
    return [{"name": n, "slot": slot.get(n, "none"), **counts[n]} for n in order]


def _unmerged_names(m: _Map, new: list) -> list:
    """SPEC-0754: for each `identity` of an idea with no spec, the assignments that name its
    unmerged one. The resolver's records are copied, never changed."""
    links = ID.link_map(m.cfg)
    out = []
    for entry, key, record in new:
        if key != "identity" or record["kind"] != "work" or record["spec_id"] != ID.NONE:
            continue
        task = m.tasks.get(iid := record["idea_id"])
        created = task.properties.get("CREATED") if task else None
        if found := ID.unmerged_ids(links, iid, created):
            out.append((entry, key, {**record, "spec_id": found[0]}))
            if "spec_id" in entry:              # a map item: the page's identity line reads it
                out.append((entry, "spec_id", found[0]))
    return out


def _identify(m: _Map, doc: dict, rows: dict) -> None:
    """SPEC-0729: `identity` on every item, idea and section row (`rows` holds the nested ones
    too) and `members` on epic rows. A lookup that fails leaves out only that entry's (SPEC-0845)."""
    new = []                                    # (entry, key, value)
    for item in doc["map"]["items"]:
        new.append((item, "identity", m.resolved[m.pieces[item["key"]]][0]))
    for idea in doc["ideas"]:
        new.append((idea, "identity", m.resolved["idea", idea["id"]][0]))
    epics = []                                  # (entry, project, epic id)
    for row in rows.values():
        live = row["state"] and row["state"] not in store.TERMINAL_STATES
        try:
            record = m.idx.of_item(campaign=row["campaign"] if live else None,
                                   project=row["project"],
                                   spec_id=row["id"] if row["spec_status"] else None)
        except (Exception, SystemExit) as e:    # noqa: BLE001 - costs only this row's
            log.warning("identity record of row %s/%s unavailable: %s: %s", row["project"],
                        row["id"], type(e).__name__, e)
            record = None
        if record:
            new.append((row, "identity", record))
        if row["kind"] == "epic":
            epics.append((row, row["project"], row["id"]))
    epics += [(epic, epic["project"], epic["id"]) for epic in doc["map"]["epics"]]
    for entry, project, sid in epics:
        members = m.members(project, sid)
        if members is not None:
            new.append((entry, "members", members))
    new += _unmerged_names(m, new)
    for entry, key, value in new:
        entry[key] = value


def build(cfg, rows: dict, save_colors: bool = True, idx: ID.Index | None = None) -> dict:
    """The added keys; `rows` are `roadmap_view`'s, which `row` points into. Each row also gains
    its `identity` (SPEC-0729). `idx` is the caller's index, with breakdowns."""
    m = _Map(cfg, idx or ID.Index(cfg))
    items = _items(m, rows)
    ideas = _ideas(m, items)
    doc = {"projects": _projects(cfg, items, ideas, save_colors),
           "map": {"items": items, "epics": _epics(m, items, rows)}, "ideas": ideas}
    try:
        _identify(m, doc, rows)
    except (Exception, SystemExit) as e:        # noqa: BLE001 - the map still serves
        log.warning("identity records unavailable: %s: %s", type(e).__name__, e)
    return doc
