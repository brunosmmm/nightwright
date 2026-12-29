"""`nw.dashboard.roadmap.v1` (SPEC-0632): every unfinished internal spec and every live campaign,
grouped by what can start and what blocks it, each waiting row nested under one blocker. Read-only
but for `roadmap_map`'s project color slots (SPEC-0681); admission and delivery are `queue`'s own
rules. Each row's `action` (SPEC-0637) says what the
dashboard may offer on it. Queue side: never imports the dashboard."""
from __future__ import annotations

import datetime as dt

import logging
import os
import re
from pathlib import Path

import yaml

from .. import org as ORG
from .. import specs as SP
from ..identity import file_idea_heads
from ..rules import INTERNAL_PROJECT, project_shown
from ..spec_children import OtherRepos
from ..spec_links import link_value, split_ref
from ..spec_scope import campaign_spec_path, idea_namespace, idea_project, owns_idea
from ..specmeta import (
    DECIDED_CHILD, epic_tally, open_remainders, read_spec, sections, split_frontmatter)
from . import followups as FU
from . import forecast as FC
from . import forecast_log as FLOG
from . import mailbox as MB
from . import queue as Q
from . import spec_write as SW
from . import store

log = logging.getLogger(__name__)

SCHEMA = "nw.dashboard.roadmap.v1"
UNFINISHED = ("draft", "proposed", "accepted", "in-progress")
CLOSED = tuple(sorted(DECIDED_CHILD))                      # a spec in one of these is not listed
SECTIONS = (("running", "Running"), ("parked", "Parked"), ("queued", "Queued"),
            ("can_start", "Can start"), ("unattended", "Started but nobody working on it"),
            ("stopped", "Stopped earlier"), ("needs_acceptance", "Needs acceptance"),
            ("blocked", "Blocked"), ("to_close", "Projects to close"),
            ("open_projects", "Open projects"))
_NOTES = {"ABANDONED": "campaign abandoned", "MERGED": "campaign merged",
          "HANDED_OFF": "campaign handed off"}
_UNREADABLE_NOTE = "unreadable front matter"
CLOSE_REQUEST = "Check and close "          # how a close request starts, written and matched
_CLOSE_RE = re.compile(re.escape(CLOSE_REQUEST) + r"([A-Z]+-\d+):")
ANSWER_MAX = 500
# a backtick fence's info string holds no backtick (CommonMark): such a line is inline code
_FENCE_RE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})(.*)$")
_BOX_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\[([ xX~-])\]")    # `~` / `-`: partly done
_BLOCK_RE = re.compile(r"^---\n(.*?)\n---\n", re.S)
_ID = r"[A-Z]+-\d+"
_LINK = rf"(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)?{_ID}|none"        # SPEC-0677, SPEC-0807
_PLAIN_FIELDS = {key: re.compile(rf"[ \t]+({value})[ \t]*") for key, value in
                 (("id", _ID), ("status", r"[a-z-]+"), ("parent", _LINK), ("source_idea", _LINK),
                  ("superseded_by", _ID),
                  ("supersedes", rf'\[(?:"?{_ID}"?(?:,[ \t]*"?{_ID}"?)*)?\]'))}
UNREADABLE = "_unreadable"                                  # marks `_salvage`d front matter
_SALVAGE_RE = re.compile(r"^(id|title|status|kind|parent|source_idea):[ \t]*(.*?)[ \t]*$", re.M)
# where `short_title` cuts a title: these, or a hyphen with spaces round it (SPEC-0638)
_CUT_RE = re.compile(r"[:;,(\[\u2014\u2013]|\s-\s")


def ticked_not_closed(body: str) -> bool:
    """At least one checkbox and none unticked; fenced code blocks are ignored."""
    fence, boxes = None, 0
    for line in body.splitlines():
        m = _FENCE_RE.match(line)
        if fence:
            if m and m.group(1).startswith(fence) and not m.group(2).strip():
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        box = _BOX_RE.match(line)
        if box:
            if box.group(1) not in "xX":
                return False
            boxes += 1
    return boxes > 0


def _closed_fields(text: str) -> dict | None:
    """The id, status and links (`_PLAIN_FIELDS`) of a finished spec written as plain lines, the
    common case; None otherwise. Full YAML over every finished spec would cost most of the
    build."""
    block = _BLOCK_RE.match(text)
    if not block:
        return None
    fields = {}
    for key, pattern in _PLAIN_FIELDS.items():
        lines = re.findall(rf"^{key}:(.*)$", block.group(1), re.M)
        if not lines and key not in ("id", "status"):
            continue
        value = pattern.fullmatch(lines[0]) if len(lines) == 1 else None
        if not value:
            return None
        fields[key] = value.group(1)
        if key == "supersedes":
            fields[key] = re.findall(_ID, fields[key])
    return fields if fields["status"] in CLOSED else None


def _salvage(path: Path, text: str) -> dict:
    """What a spec whose front matter does not parse still says in plain lines, so that it stays
    listed and counted in its epic instead of vanishing."""
    block = _BLOCK_RE.match(text)
    got = {k: v.strip("\"'") for k, v in _SALVAGE_RE.findall(block.group(1) if block else "")}
    if not re.fullmatch(r"[A-Z]+-\d+", got.get("id", "")):
        got["id"] = f"SPEC-{path.name[:4]}"
    return {**got, "title": got.get("title") or path.stem, "status": got.get("status") or "?",
            UNREADABLE: True}


def _read_spec(path: Path) -> tuple[dict, str]:
    """One spec file's `(front matter, body)`, from the file index while it is unchanged
    (SPEC-0697). One that does not parse carries the fields `_closed_fields` reads when it is
    finished, else what `_salvage` finds."""
    try:
        fm, body = read_spec(path)
        if isinstance(fm, dict) and fm.get("id"):
            return fm, body
    except (OSError, ValueError, yaml.YAMLError, RecursionError, MemoryError):
        pass
    text, body = "", ""
    try:
        text = path.read_text(encoding="utf-8")
        fm = _closed_fields(text)
        fm, body = (fm, text) if fm else split_frontmatter(text)
    except (OSError, ValueError, yaml.YAMLError, RecursionError, MemoryError):
        fm = None
    if not (isinstance(fm, dict) and fm.get("id")):
        fm, body = _salvage(path, text), ""
    return fm, body


def _read_specs(specs_dir, paths: dict | None = None) -> dict:
    """`{id: (front matter, body)}` of every spec file, each as `_read_spec` reads it. `paths` is
    filled with each spec's file."""
    out = {}
    for path in sorted(Path(specs_dir).glob("[0-9]*.md")):
        if path.name.endswith(".contract.md"):
            continue
        fm, body = _read_spec(path)
        out[str(fm["id"])] = (fm, body)
        if paths is not None:
            paths[str(fm["id"])] = path
    return out


class _LazySpecs:
    """`_read_specs`, for the ids asked for: each is read on first use and kept (SPEC-0735)."""

    def __init__(self, specs_dir):
        self._dir, self._read = Path(specs_dir), {}

    def get(self, sid: str, default=None):
        if sid not in self._read:
            self._read[sid] = None
            if number := re.fullmatch(r"SPEC-(\d+)", sid):
                for path in sorted(self._dir.glob(f"{number[1]}-*.md")):
                    if path.name.endswith(".contract.md"):
                        continue
                    fm, body = _read_spec(path)
                    if str(fm["id"]) == sid:
                        self._read[sid] = (fm, body)
        return self._read[sid] or default

    def __getitem__(self, sid: str):
        if found := self.get(sid):
            return found
        raise KeyError(sid)


def _dep_ids(fm: dict) -> list[str]:
    ids = Q._readiness_dep_ids(fm)
    if ids is None:                     # invalid list: admission blocks it, so show what it says
        raw = fm.get("depends_on")
        ids = [str(d) for d in (raw if isinstance(raw, list) else [raw])]
    return ids


def _delivered(cfg, specs_dir, specs: dict, dep: str, spec_id: str, project: str) -> bool:
    """Delivery for a spec with no queued campaign, as `unqueued_view` decides it."""
    known = specs.get(dep, ({},))[0]
    # an internal spec already read; `superseded` needs its whole front matter and replacements
    if known and not known.get(UNREADABLE) and str(known.get("status") or "") != "superseded":
        return Q.dependency_met(specs_dir, dep, known, {spec_id})[0]
    if (Q._dep_campaign(cfg, dep, project) or {}).get("state") == "MERGED":
        return True
    try:
        fm = Q._read_frontmatter_text(Q._find_dep_spec(specs_dir, dep))
    except (OSError, ValueError, SystemExit):
        return False
    return fm is not None and Q.dependency_met(specs_dir, dep, fm, {spec_id})[0]


def _unmet(cfg, specs_dir, specs: dict, row: dict, st: dict | None) -> list[str]:
    """The undelivered dependency ids of one row: `depends_on` (the list admission reads for a
    queued campaign) and the unmet `after` specs of its live campaign."""
    queued = bool(st) and st.get("state") == "QUEUED"
    fm = specs[row["id"]][0] if row["spec_status"] else None       # a listed spec's row
    deps = _dep_ids(fm) if fm is not None else list(Q._spec_meta(st)["depends_on"])
    if queued:
        admission = Q._graph_deps(st)
        deps = deps if admission is None else admission
    by_campaign = (bool(st) and (queued or fm is None)
                   and bool((st.get("spec") or {}).get("rel_path"))
                   and bool((st.get("repo") or {}).get("root")))
    out = []
    for dep in map(str, deps):
        if by_campaign:
            met = Q._dep_blocker(cfg, st, dep, st.get("spec_id")) is None
        else:
            met = _delivered(cfg, specs_dir, specs, dep, row["id"], row["project"])
        if not met and dep not in out:
            out.append(dep)
    for entry in (Q.live_after(cfg, st) if st else ()):
        if entry["kind"] == "spec" and entry["ref"] not in out and not Q.after_met(cfg, st, entry)[0]:
            out.append(entry["ref"])
    return out


def _newest(sts: list) -> dict:
    return max(sts, key=lambda s: (s.get("created_at") or "", s.get("id") or ""))


def _short_title(title: str | None, own=None) -> str | None:
    """The spec's `short_title`, else the title up to its first cut; None without a title."""
    if own:
        return str(own)
    if not title:
        return None
    return _CUT_RE.split(title, maxsplit=1)[0].strip() or title


def _started(row: dict) -> bool:
    state = row["state"]
    busy = bool(state) and state not in store.TERMINAL_STATES and state not in ("QUEUED", "WAITING")
    return row["spec_status"] == "in-progress" or busy


def _progress(kids: list) -> dict:
    """An epic's bar over `[(status, started)]` of its direct children; superseded and rejected
    ones are left out of it, the rejected ones counted apart."""
    rejected = sum(s == "rejected" for s, _ in kids)
    kids = [(s, b) for s, b in kids if s not in ("superseded", "rejected")]
    finished = sum(s == "done" for s, _ in kids)
    started = sum(s != "done" and b for s, b in kids)
    return {"finished": finished, "started": started,
            "not_started": len(kids) - finished - started, "total": len(kids),
            "rejected": rejected}


def _row(rid: str, **fields) -> dict:
    return {"id": rid, "title": None, "spec_status": None, "kind": "feature",
            "project": INTERNAL_PROJECT, "campaign": None, "state": None, "park_reason": None,
            "blocked_by": [], "after": [], "also_needs": [], "cycle": [], "frees": 0,
            "ticked_not_closed": False, "parts": None, "note": None, "hold": None,
            "key": None, "needs": [], "frees_ids": [], "parent": None, "children": [],
            "action": None, "short_title": None, "section": None, "started": False,
            "progress": None, **fields}


def _campaign_fields(cfg, st: dict, backlog: dict) -> tuple[dict, dict]:
    """The row fields a live campaign gives, and its `row_view`."""
    rv = Q.row_view(cfg, st, backlog.get(st.get("id")))
    return ({"campaign": st.get("id"), "state": st.get("state"),
             "park_reason": rv["park_reason"], "blocked_by": rv["blocked_by"],
             "after": rv.get("after") or [], "hold": Q.hold_line(st)}, rv)


def _open_ideas(cfg) -> int | None:
    """The open ideas of the shown projects and of none (SPEC-0861) over the org corpus; None
    when the ideas file (or another org source) is missing or cannot be read, never a false 0."""
    path = cfg.get("org_ideas_file")
    if not path and not cfg.get("org_files"):
        return None
    todo, done = ORG._split_keywords(cfg.get("org_idea_keywords") or [])
    states, count = {*todo, *done}, 0
    for entry in cfg.get("org_files") or []:    # a missing path would read as an empty glob
        entry = os.path.expanduser(str(entry))
        if not any(c in entry for c in "*?[") and not os.path.exists(entry):
            return None
    try:
        if path:
            file_idea_heads(os.path.expanduser(str(path)), states)      # can be read
        for source in ORG._iter_org_paths(cfg):
            count += sum(1 for t in file_idea_heads(source, states)
                         if Q.idea_is_open(t) and project_shown(cfg, idea_project(t)))
    except (OSError, ValueError):
        return None
    return count


def _listed(sid: str, fm: dict) -> bool:
    """Whether the roadmap lists the spec: unfinished, and not the meta-spec."""
    status = str(fm.get("status") or "")
    # an unreadable status may be unfinished: list it unless it clearly says closed
    unfinished = status not in CLOSED if fm.get(UNREADABLE) else status in UNFINISHED
    return unfinished and sid != "SPEC-0000"


def _claims(listed: dict) -> dict:
    """`{idea id: the listed specs that name it as `source_idea`}`."""
    claims: dict = {}
    for sid, fm in listed.items():
        if idea := link_value(fm, "source_idea"):
            claims.setdefault(Q._canon_id(idea), []).append(sid)
    return claims


def _owner(st: dict, listed: dict, claims: dict) -> str | None:
    """The listed spec a campaign belongs to: its `spec_id`, else the only spec claiming its
    idea."""
    if (st.get("project") or INTERNAL_PROJECT) != INTERNAL_PROJECT:
        return None
    if st.get("spec_id"):
        return st["spec_id"] if st["spec_id"] in listed else None
    idea = Q._idea_id_of(st)
    hits = claims.get(Q._canon_id(idea), []) if idea else []
    return hits[0] if len(hits) == 1 else None


def _spec_row(sid: str, fm: dict, body: str, group: list) -> tuple[dict, dict | None]:
    """A listed spec's row from its file and its campaigns, and the live one, without what
    `_campaign_fields` adds."""
    row = _row(sid, title=fm.get("title") and str(fm["title"]),
               spec_status=str(fm["status"]), kind=str(fm.get("kind") or "feature"),
               ticked_not_closed=ticked_not_closed(body))
    alive = [s for s in group if s.get("state") not in store.TERMINAL_STATES]
    st = Q._pick_campaign(alive) if alive else None
    if st:
        row.update(campaign=st.get("id"), state=st.get("state"))
    elif group:
        last = _newest(group)
        row.update(campaign=last.get("id"), state=last.get("state"),
                   note=_NOTES.get(last.get("state")))
    if fm.get(UNREADABLE):
        row["note"] = _UNREADABLE_NOTE
    return row, st


def add_row(cfg, spec_id: str) -> dict | None:
    """SPEC-0735: the row of one listed spec, or None when the build would not list it, with the
    fields the add check reads (`row_blocker`); the others keep their `_row` defaults. Reads that
    spec and what its dependencies need, not the roadmap. Raises ValueError as `build` does."""
    specs_dir = SP._specs_dir(cfg)
    specs = _LazySpecs(specs_dir)
    fm, body = specs.get(spec_id, ({}, ""))
    if not fm or not _listed(spec_id, fm):
        return None
    listed = {spec_id: fm}
    campaigns = store.list_campaigns(cfg, include_terminal=True, slim=True)
    claims = _claims(listed)
    # another spec may claim the same idea, which only reading every spec tells
    if any(not st.get("spec_id") and _owner(st, listed, claims) for st in campaigns):
        claims = _claims({sid: f for sid, (f, _) in _read_specs(specs_dir).items()
                          if _listed(sid, f)})
    row, live = _spec_row(spec_id, fm, body,
                          [st for st in campaigns if _owner(st, listed, claims) == spec_id])
    if not live:                                # a live campaign is refused before `needs`
        row["needs"] = _unmet(cfg, specs_dir, specs, row, None)
    return row


def _collect(cfg, specs_dir, specs: dict, campaigns: list) -> tuple[dict, dict, dict]:
    """`(rows, live, newest)` keyed by row key: a listed spec's id, else the campaign id."""
    listed = {sid: fm for sid, (fm, _) in specs.items() if _listed(sid, fm)}
    claims = _claims(listed)
    groups: dict = {sid: [] for sid in listed}
    loose = []
    for st in campaigns:
        sid = _owner(st, listed, claims)
        if sid:
            groups[sid].append(st)
        elif st.get("state") not in store.TERMINAL_STATES:
            loose.append(st)

    backlog = {b["campaign"]: b for b in Q.backlog_view(cfg)}
    rows, live, newest = {}, {}, {}
    for sid, group in groups.items():
        fm, body = specs[sid]
        row, st = _spec_row(sid, fm, body, group)
        row["short_title"] = _short_title(row["title"], fm.get("short_title"))
        if st:
            live[sid] = st
            row.update(_campaign_fields(cfg, st, backlog)[0])
        if group:
            newest[sid] = _newest(group).get("state")
        rows[sid] = row
    for st in loose:
        key = str(st.get("id"))
        live[key] = st
        fields, rv = _campaign_fields(cfg, st, backlog)
        rows[key] = _row(Q.campaign_label(st), title=rv["title"],
                         short_title=_short_title(rv["title"]), kind=st.get("kind") or "spec",
                         project=st.get("project") or INTERNAL_PROJECT, **fields)
    return rows, live, newest


def _finished(cfg, idx) -> int:
    """SPEC-0861: the finished specs of every shown project, one per `(project, id)`; one that is
    `done` only on a live branch is not finished."""
    return sum(str(spec.fm.get("status") or "") in ("done", "shipped") and not spec.branch_only
               and project_shown(cfg, spec.project) for spec in idx.specs.values())


def _frees(rows: dict, deps_of: dict, spec_keys: set) -> None:
    """Which listed specs wait on each row, directly or through other rows, each once."""
    waiters: dict = {}
    for key, deps in deps_of.items():
        for dep in deps:
            waiters.setdefault(dep, []).append(key)
    for key, row in rows.items():
        seen, todo = {key}, [key]
        while todo:
            for w in waiters.get(todo.pop(), ()):
                if w not in seen:
                    seen.add(w)
                    todo.append(w)
        row["frees_ids"] = sorted((seen - {key}) & spec_keys)
        row["frees"] = len(row["frees_ids"])


def _keys(rows: dict, live: dict, spec_keys: set) -> None:
    """Each row's identity across refreshes: `<project>/<spec id>`, or the campaign id of a loose
    campaign with no spec id or one another loose campaign of its project has too."""
    loose: dict = {}
    for key, st in live.items():
        if key not in spec_keys and st.get("spec_id"):
            loose.setdefault((rows[key]["project"], str(st["spec_id"])), []).append(key)
    for key, row in rows.items():
        row["key"] = f"{row['project']}/{key}" if key in spec_keys else key
    for (project, sid), group in loose.items():
        if len(group) == 1:
            rows[group[0]]["key"] = f"{project}/{sid}"


def _epic_title(cfg, specs_dir, specs: dict, project: str, epic_id: str) -> str | None:
    """The title of the epic `epic_id` of `project`; None when it cannot be read. A finished
    epic of this repo that does not parse may lack its title (`_closed_fields`)."""
    local = project == INTERNAL_PROJECT
    fm = specs.get(epic_id, ({},))[0] if local else {}
    if "title" not in fm and (epic_id in specs or not local):
        try:
            directory = specs_dir if local else SW._repo_specs(cfg, project)[0]
            fm = Q._read_frontmatter_text(Q._find_dep_spec(Path(directory), epic_id)) or {}
        except (OSError, ValueError, TypeError, SystemExit, yaml.YAMLError, RecursionError,
                MemoryError):
            fm = {}
    return str(fm["title"]) if fm.get("title") else None


def _parents(specs_dir, specs: dict, rows: dict, spec_keys: set, cfg=None,
             live: dict | None = None) -> None:
    """`parent`: the epic each listed spec names, and the epic in another repo that the spec of a
    campaign without a listed one names (SPEC-0807). `project` is set for another repo only."""
    titles: dict = {}

    def put(key, project, epic_id):
        here = rows[key]["project"]
        if (project, epic_id) not in titles:
            titles[project, epic_id] = _epic_title(cfg, specs_dir, specs, project, epic_id)
        other = {"project": project} if project != here else {}
        rows[key].update(parent={"id": epic_id, "title": titles[project, epic_id], **other})

    for sid in spec_keys:
        parent = link_value(specs[sid][0], "parent")
        if parent:
            named, epic_id = split_ref(parent)
            put(sid, named or INTERNAL_PROJECT, epic_id)
    for key, st in (live or {}).items():
        if key in spec_keys:
            continue
        try:
            fm = Q._read_frontmatter_text(campaign_spec_path(cfg, st)) or {}
        except (OSError, ValueError, KeyError, TypeError, SystemExit, yaml.YAMLError,
                RecursionError, MemoryError):
            continue
        named, epic_id = split_ref(link_value(fm, "parent"))
        if named and named != rows[key]["project"]:
            put(key, named, epic_id)


def _unbuilt_ideas(cfg, epic_id: str, body: str, specs: dict,
                   repos: OtherRepos) -> list[str]:
    """The ids of the epic's unfinished ideas, by `:EPIC:` or by a Breakdown line (SPEC-0737).
    An automatic review follow-up is no part of the epic's plan; an idea whose spec is decided
    is finished. The spec is the one of the idea's own project (SPEC-0819)."""
    text = sections(body).get("Breakdown / sub-specs") or ""
    named = {SP.parse_breakdown_existing(item) for item in SP._bullet_items(text)}

    def status_of(task):
        spec = str(task.properties.get("SPEC") or "").strip()
        if not spec:
            return ""
        project = idea_namespace(task)
        if project in repos.own or owns_idea(cfg, task):
            return str((specs.get(spec) or ({},))[0].get("status") or "")
        return repos.status(project, spec)

    ids = {str(t.properties.get("ID") or t.id).upper() for t in Q._ideas(cfg)
           if t.state in ("IDEA", "INCUBATE", "SPECCED") and not FU.is_follow_up(t.properties.get("ORIGIN"))
           and (link_value(t.properties, "EPIC") == epic_id
                or str(t.properties.get("ID") or t.id).upper() in named)
           and status_of(t) not in DECIDED_CHILD}
    return sorted(ids, key=lambda i: (len(i), i))


def _section(row: dict, st: dict | None, newest: str | None, blocked: bool,
             parts: dict | None) -> str:
    """The first section of the spec's table that takes a top-level row."""
    if st:
        state = st.get("state")
        if state == "PARKED":
            return "parked"
        return "queued" if state in ("QUEUED", "WAITING") else "running"
    if blocked:
        return "blocked"
    if row["kind"] == "epic":
        return "to_close" if parts and parts["closable"] else "open_projects"
    if newest == "ABANDONED":
        return "stopped"
    if row["spec_status"] == "in-progress":
        return "unattended"
    if row["spec_status"] == "accepted":
        # a delivered or PR-open campaign must not read as "can start"
        return "unattended" if newest in ("MERGED", "HANDED_OFF") else "can_start"
    return "needs_acceptance"


def row_blocker(row: dict, kind: str) -> str | None:
    """Every check of `action_blocker` that the row alone answers, before `queue.plan_add`."""
    sid = row["id"]
    if row["spec_status"] is None or row["project"] != INTERNAL_PROJECT:    # a loose campaign
        return f"{sid} is not an internal spec"
    if row["note"] == _UNREADABLE_NOTE:
        return f"{sid} has unreadable front matter"
    if row["state"] and row["state"] not in store.TERMINAL_STATES:
        return f"{sid} has a live campaign {row['campaign']} ({row['state']})"
    epic, parts = row["kind"] == "epic", row["parts"]
    closable = bool(parts and parts["closable"]) if epic else row["ticked_not_closed"]
    if kind == "close":
        if closable:
            return None
        if not epic:
            return f"{sid} is not fully ticked and open"
        # every part rejected: parts exist and none of them is delivered or still undecided
        if parts and parts["total"] and parts["rejected"] == parts["total"]:
            return f"every part of {sid} was rejected"
        if parts and parts["open_scope"]:
            return f"{sid} has {parts['open_scope']} open remainders"
        if parts and parts.get("open_ideas"):
            return f"{sid} has ideas that are not built: {', '.join(parts['open_ideas'])}"
        return f"{sid} has unfinished parts or none"
    if epic:
        return f"{sid} is an epic: its parts are queued, not the epic"
    if row["spec_status"] != "accepted":
        return f"{sid} is {row['spec_status']}, not accepted"
    if row["state"] in ("MERGED", "HANDED_OFF"):
        return f"{sid} already has a {row['state']} campaign {row['campaign']}"
    if row["needs"]:
        return f"{sid} still needs {', '.join(row['needs'])}"
    if row["cycle"]:
        return f"{sid} is in a dependency cycle with {', '.join(row['cycle'])}"
    if closable:
        return f"{sid} is fully ticked: check and close it instead of building it again"
    return None


def action_blocker(cfg, row: dict, kind: str, *, links_index=None) -> str | None:
    """Why the row does not allow `kind` (`add` or `close`), in words for the human; None when it
    does (SPEC-0637). The view asks here; the dashboard's routes ask `row_blocker` and call
    `queue.plan_add` themselves (SPEC-0735). Writes nothing."""
    why = row_blocker(row, kind)
    if why is None and kind == "add":
        try:
            Q.plan_add(cfg, row["id"], links_index=links_index)
        except (Exception, SystemExit) as e:    # noqa: BLE001 - "not allowed", never a failed build
            return str(e) or type(e).__name__
    return why


def close_requests(cfg) -> dict:
    """`{spec id: (the newest close request, the conductor's answer to it or None)}`, read from
    the mailbox: there is no other record of a request (SPEC-0637)."""
    newest = {}
    for m in MB.read_inbox(cfg, "conductor"):           # append-only: a later line is newer
        if m.get("from") == "human" and m.get("kind") == "request" and not m.get("campaign"):
            found = _CLOSE_RE.match(str(m.get("text") or ""))
            if found:
                newest[found.group(1)] = m
    answers = {str(m.get("re")): m for m in MB.read_inbox(cfg, "human")
               if m.get("kind") == "answer" and m.get("from") == "conductor"}
    return {sid: (m, answers.get(str(m.get("id")))) for sid, m in newest.items()}


def _actions(cfg, rows) -> None:
    from .. import identity as ID
    links = ID.LinksIndex(cfg)                          # SPEC-0730: at most one per build
    requests = None
    for row in rows:
        if action_blocker(cfg, row, "close") is None:
            if requests is None:                        # the inboxes, at most once per build
                requests = close_requests(cfg)
            sent, answer = requests.get(row["id"], (None, None))
            row["action"] = {
                "kind": "close",
                "requested_at": sent.get("ts") if sent and not answer else None,
                "answer": {"at": answer.get("ts"),
                           "text": " ".join(str(answer.get("text") or "").split())[:ANSWER_MAX]}
                if answer else None}
        elif action_blocker(cfg, row, "add", links_index=links) is None:
            row["action"] = {"kind": "add"}


def build(cfg, *, with_map: bool = True, save_colors: bool = True) -> dict:
    """The roadmap document. Raises ValueError without an internal specs directory. `with_map`
    adds the `projects`, `map` and `ideas` keys (SPEC-0681); a caller that reads only `summary`
    and `sections` leaves them out, and so does a map that fails to build. Without `save_colors`
    the build writes no color slot."""
    with Q.read_once(reuse_parsed=True):
        return _build(cfg, with_map, save_colors)


def _build(cfg, with_map: bool = True, save_colors: bool = True) -> dict:
    specs_dir = SP._specs_dir(cfg)
    paths: dict = {}
    specs = _read_specs(specs_dir, paths)

    def body_of(sid):
        """A spec that does not parse has no body; the whole file's `## ` sections serve."""
        fm, body = specs[sid]
        if not fm.get(UNREADABLE):
            return body
        try:
            return paths[sid].read_text(encoding="utf-8")
        except (OSError, ValueError):
            return ""
    campaigns = store.list_campaigns(cfg, include_terminal=True, slim=True)
    rows, live, newest = _collect(cfg, specs_dir, specs, campaigns)
    if not project_shown(cfg, INTERNAL_PROJECT):    # SPEC-0861: only its rows with live work
        rows = {k: row for k, row in rows.items()
                if k in live or row["project"] != INTERNAL_PROJECT}
    spec_keys = {k for k in rows if k in specs}

    index: dict = {(INTERNAL_PROJECT, k): k for k in spec_keys}
    by_spec: dict = {}
    for key, st in live.items():
        if key not in spec_keys and st.get("spec_id"):
            by_spec.setdefault((rows[key]["project"], str(st["spec_id"])), []).append(st)
    for where, group in by_spec.items():
        index.setdefault(where, str(Q._pick_campaign(group)["id"]))

    unmet = {key: _unmet(cfg, specs_dir, specs, row, live.get(key)) for key, row in rows.items()}
    at = {key: {d: index.get((rows[key]["project"], d)) for d in deps}
          for key, deps in unmet.items()}
    deps_of = {key: [k for k in found.values() if k] for key, found in at.items()}
    cycle_of = {k: set(c) for c in Q._cycles(sorted(rows), deps_of) for k in c}
    _frees(rows, deps_of, spec_keys)
    _keys(rows, live, spec_keys)
    _parents(specs_dir, specs, rows, spec_keys, cfg, live)

    def order(key):
        return -rows[key]["frees"], rows[key]["id"], key

    top = []
    children: dict = {}
    for key, row in rows.items():
        row["needs"] = list(unmet[key])
        state = (live.get(key) or {}).get("state")
        held = state == "PARKED" or state in Q.ACTIVE_STATES       # never nested
        cycle = cycle_of.get(key)
        parent = None
        if cycle:
            row["cycle"] = sorted(rows[k]["id"] for k in cycle if k != key) or [row["id"]]
        elif not held and deps_of[key]:
            parent = min(deps_of[key], key=order)
        row["also_needs"] = [d for d, k in at[key].items()
                             if (k is None or k != parent)
                             and not (cycle and not held and k in cycle)]
        if parent:
            children.setdefault(parent, []).append(key)
        else:
            top.append(key)

    for row in rows.values():
        row["started"] = _started(row)
    parts = {}
    epics = [sid for sid in spec_keys if rows[sid]["kind"] == "epic"]
    repos = OtherRepos.load(cfg, INTERNAL_PROJECT) if epics else None      # SPEC-0819
    for sid in epics:
        kids = [(str(fm.get("status") or ""), k in spec_keys and rows[k]["started"])
                for k, (fm, _) in specs.items() if link_value(fm, "parent") == sid]
        for project, child, far in repos.children(sid):
            status = str(far.get("status") or "")
            live_row = rows.get(index.get((project, child)))
            kids.append((status, status == "in-progress"
                         or bool(live_row and live_row["started"])))
        tally = epic_tally(s for s, _ in kids)
        open_scope = len(open_remainders(sid, specs, body_of)) + len(repos.remainders(sid))
        parts[sid] = rows[sid]["parts"] = {
            "finished": tally["delivered"], "rejected": tally["rejected"],
            "total": tally["total"], "open_scope": open_scope,
            "closable": bool(tally["total"]) and not tally["undecided"]
            and not tally["all_rejected"] and not open_scope}
        if parts[sid]["closable"] and (
                ids := _unbuilt_ideas(cfg, sid, body_of(sid), specs, repos)):
            parts[sid].update(closable=False, open_ideas=ids)       # SPEC-0737
        rows[sid]["progress"] = _progress(kids)

    _actions(cfg, rows.values())                        # after `needs`, `cycle` and `parts`
    for parent, kids in children.items():
        rows[parent]["children"] = [rows[k] for k in sorted(kids, key=order)]
    for key, row in rows.items():                       # nested rows too: the page words them
        unreadable = key in spec_keys and specs[key][0].get(UNREADABLE)
        blocked = bool(unmet[key]) or key in cycle_of or bool(unreadable)   # admission blocks it
        row["section"] = _section(row, live.get(key), newest.get(key), blocked, parts.get(key))
    found: dict = {}
    for key in sorted(top, key=order):
        found.setdefault(rows[key]["section"], []).append(rows[key])

    forecast = FLOG.latest(cfg, dt.datetime.now().astimezone())   # SPEC-0740: read only
    for key, row in rows.items():                       # nested rows too
        if key in live:
            row["forecast"] = forecast["campaigns"].get(row["campaign"])
    states = [s.get("state") for s in campaigns]
    from .. import identity as ID
    try:                                        # one for the count and the map (SPEC-0861)
        idx = ID.Index(cfg, breakdowns=with_map)
    except (Exception, SystemExit):             # noqa: BLE001 - the sections still serve
        log.warning("the roadmap's spec index could not be built", exc_info=True)
        idx = None
    doc = {
        "schema": SCHEMA,
        "summary": {
            "running": sum(s in Q.ACTIVE_STATES for s in states),
            "parked": states.count("PARKED"),
            "queued": states.count("QUEUED") + states.count("WAITING"),
            "slots": Q.slot_counts(cfg, campaigns),
            "finished": _finished(cfg, idx) if idx else None,
            "ideas": _open_ideas(cfg),
        },
        "sections": [{"key": k, "title": t, "rows": found[k]} for k, t in SECTIONS if k in found],
        "forecast": {k: forecast[k] for k in ("generated_at", "stale", "accuracy")},
    }
    if with_map:
        from . import roadmap_map                       # it imports this module
        try:
            doc.update(roadmap_map.build(cfg, rows, save_colors, idx))
        except (Exception, SystemExit):                 # noqa: BLE001 - the sections still serve
            log.warning("the roadmap map could not be built", exc_info=True)
    return doc


def _text_row(row: dict, nested: bool, forecasts: dict, name=None) -> str:
    live = row["state"] and row["state"] not in store.TERMINAL_STATES
    bits = [name(row) if name else row["id"], row["title"] or "—",
            str(row["state"] if live else row["spec_status"])]
    if not name and row["project"] != INTERNAL_PROJECT:
        bits.append(row["project"])
    if row["frees"]:
        bits.append(f"Frees {row['frees']}")
    if row["also_needs"]:
        bits.append("also needs " + ", ".join(row["also_needs"]))
    if nested and row["state"] in ("QUEUED", "WAITING"):
        bits.append("queued")
    if row["cycle"]:
        bits.append("cycle with " + ", ".join(row["cycle"]))
    if row["park_reason"]:
        bits.append(f"parked: {row['park_reason']}")
    if row["hold"]:
        bits.append(row["hold"])
    if row["blocked_by"]:
        bits.append("blocked: " + "; ".join(row["blocked_by"]))
    if row["ticked_not_closed"]:
        bits.append("ticked, not closed")
    if row["parts"]:
        words = f"{row['parts']['finished']}/{row['parts']['total']} parts finished"
        if row["parts"]["rejected"]:
            words += f", {row['parts']['rejected']} rejected"
        bits.append(words)
    if row["note"]:
        bits.append(row["note"])
    if live and row["campaign"] in forecasts:
        bits.append(FC.range_text(forecasts[row["campaign"]]))
    return "  ".join(" ".join(str(b).split()) for b in bits)     # one row, one line


def text_lines(doc: dict, forecasts: dict | None = None, name=None) -> list[str]:
    """`nw queue roadmap` without `--json`; titles are never cut. `forecasts` (`forecast.build`,
    SPEC-0671) adds each live row's landing range. `name(row)` gives a row's project and both
    numbers (SPEC-0676); without it a row starts with its id."""
    s = doc["summary"]
    queued = f"{s['queued']} queued" if s["queued"] else "nothing queued"
    out = [f"{s['running']} running · {s['slots']['free']} free slots · {queued}"]
    for section in doc["sections"]:
        out += ["", section["title"]]
        stack = [(r, 1) for r in reversed(section["rows"])]
        while stack:
            row, depth = stack.pop()
            out.append("  " * depth + _text_row(row, depth > 1, forecasts or {}, name))
            stack += [(c, depth + 1) for c in reversed(row["children"])]
    ideas = "unknown" if s["ideas"] is None else s["ideas"]
    finished = "unknown" if s["finished"] is None else s["finished"]
    return out + ["", f"{finished} finished · open ideas: {ideas}"]
