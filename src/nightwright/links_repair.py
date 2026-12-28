"""SPEC-0683: fill the links old records lack (`nw links repair`) and put them back
(`nw links restore`).

A link is filled only when every source that names a value agrees; a spec gets `none` only when no
source names anything; a record a live campaign is working on is never written. The plan reads
through `identity.Index` and writes nothing."""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import locale
import os
import re
import stat
import tempfile
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

from . import org as ORG
from . import org_write as OW
from .identity import UNKNOWN, Index, _campaign_kind, _canon
from .rules import INTERNAL_PROJECT
from .spec_links import NONE, is_none, link_value, raw_value
from .spec_scope import idea_namespace
from .specmeta import sections
from .specs import (_as_date, _bullet_items, _git_checkout, _idea_created, _pick_idea,
                    parse_breakdown_existing)

REPAIR_SCHEMA = "nw.links.repair.v1"
BACKUP_SCHEMA = "nw.links.backup.v1"
ONLY = ("internal", "outbox", "ideas", "campaigns")
CAMPAIGN_COUNTS = ("both", "spec", "idea", "none", "conflict")
# the older Breakdown form, `SPEC-0005 — …`: the item starts with the child's id
_ITEM_SPEC_RE = re.compile(r"^[\s*_`\[]*([A-Z][A-Z0-9]*-\d{4})(?!\d)")
_EMPTY_VALUES = (b"", b'""', b"''", b"null", b"~")


def _campaign_time(state):
    """The campaign's creation time as a naive local datetime, or None."""
    try:
        at = dt.datetime.fromisoformat(str(state.get("created_at")))
    except ValueError:
        return None
    return at.astimezone().replace(tzinfo=None) if at.tzinfo else at


def _add(found, value, source):
    found.setdefault(value, [])
    if source not in found[value]:
        found[value].append(source)


class Plan:
    """The repair plan: `changes`, `skipped` and `summary`, plus what `apply` needs to write."""

    def __init__(self, cfg, *, only=ONLY, include_checkouts=False, cwd=None):
        from .agentic import queue as Q

        self.cfg, self.only, self.include_checkouts = cfg, set(only), include_checkouts
        self.index = index = Index(cfg)
        self.changes, self.ops, self.skipped = [], [], []
        self.campaign_counts = dict.fromkeys(CAMPAIGN_COUNTS, 0)
        self.unreadable = list(index.unreadable_sources)
        if not index.ideas:
            self.unreadable.append("org files: no idea was loaded")
        self.terminal = Q.TERMINAL_STATES

        self.of_spec = defaultdict(list)            # spec key -> its campaigns
        live, worktrees = [], set()
        for st in index.campaigns:
            self.of_spec[st.get("project") or INTERNAL_PROJECT, st.get("spec_id")].append(st)
            if st.get("state") not in self.terminal:
                live.append(st)
            repo = st.get("repo") or {}
            if repo.get("worktree") and repo.get("worktree") != repo.get("root"):
                worktrees.add(Path(repo["worktree"]).resolve())
        here = _git_checkout(Path(cwd) if cwd else Path.cwd())
        self.worktrees = worktrees - ({here[0]} if here else set())
        self.live_specs = {(st.get("project") or INTERNAL_PROJECT, st.get("spec_id"))
                           for st in live if st.get("spec_id")}
        self.live_ids = {_canon(iid) for st in live if (iid := (st.get("idea") or {}).get("id"))}
        self.live_tasks = set()
        for key in self.live_specs:
            if key in index.specs:
                self.live_tasks.update(map(id, index.claimants.get(key, [])))
                if (task := index.spec_idea[key][1]) is not None:
                    self.live_tasks.add(id(task))

        self.spec_ideas = {}                        # spec key -> the idea heading(s) it has
        self.rejected = defaultdict(list)           # spec key -> (id, headings) failing the date rule
        self.planned_source = {}                    # spec key -> planned `source_idea`
        self.planned_campaign = {}                  # campaign id -> planned idea id
        self.planned_project = {}                   # id(heading) -> planned `:PROJECT:`
        self._source_ideas()
        self._campaign_ideas()
        self._projects()
        self._epics()

    # ---- bookkeeping ------------------------------------------------------------------------

    def _selected(self, kind) -> bool:
        group = {"checkout": "outbox", "idea": "ideas", "campaign": "campaigns"}.get(kind, kind)
        return group in self.only

    def _skip(self, kind, project, ident, field, reason, candidates=()):
        if self._selected(kind):
            self.skipped.append({"kind": kind, "project": project, "id": ident, "field": field,
                                 "reason": reason, "candidates": list(candidates)})

    def _change(self, kind, project, ident, path, field, value, sources, op=None):
        if self._selected(kind):
            change = {"kind": kind, "project": project, "id": ident,
                      "path": os.path.realpath(path), "field": field, "value": value,
                      "sources": sources}
            self.changes.append(change)
            self.ops.append((change, op))

    def _spec_copy(self, key, copy, field, value, sources, reason=None, candidates=()):
        """Plan `field` of one spec file, or say why it is not written."""
        kind = "checkout" if copy.where == "worktree" else copy.where
        project, sid = key
        candidates = candidates or ([value] if value else [])
        resolved = Path(copy.path).resolve()
        if key in self.live_specs or self.index.specs[key].branch_only \
                or any(resolved.is_relative_to(w) for w in self.worktrees):
            self._skip(kind, project, sid, field, "live_campaign", candidates)
        elif kind == "checkout" and not self.include_checkouts:
            self._skip(kind, project, sid, field, "foreign_checkout", candidates)
        elif reason:
            self._skip(kind, project, sid, field, reason, candidates)
        elif not copy.fm:                           # no front matter to add a line to
            self._skip(kind, project, sid, field, "unexpressible", candidates)
        else:
            self._change(kind, project, sid, copy.path, field, value, sources)

    def _idea_live(self, task) -> bool:
        return id(task) in self.live_tasks or _canon(task.id) in self.live_ids

    def _idea_target(self, task, field, value, sources, reason=None, candidates=()):
        iid = _canon(task.id)
        project = self.planned_project.get(id(task)) or \
            link_value(task.properties, "PROJECT") or UNKNOWN
        candidates = candidates or ([value] if value else [])
        if self._idea_live(task):
            self._skip("idea", project, iid, field, "live_campaign", candidates)
        elif reason:
            self._skip("idea", project, iid, field, reason, candidates)
        else:
            self._change("idea", project, iid, task.file, field, value, sources, op=task)

    def _pick(self, iid, created):
        """The heading a spec created `created` means by `iid`, or None (SPEC-0267)."""
        carriers = self.index.ideas.get(_canon(iid), [])
        return _pick_idea(carriers, created)[0] if carriers else None

    # ---- step 1: spec `source_idea` ---------------------------------------------------------

    def _idea_sources(self, key, spec):
        """`(value -> sources, value -> heading)` naming the spec's idea; fills `rejected`."""
        index, created = self.index, _as_date(spec.fm.get("created"))
        found, heads = {}, {}

        def offer(iid, task, source):
            iid = _canon(iid)
            if task is None:
                self.rejected[key].append((iid, index.ideas.get(iid, [])))
            else:
                heads[iid] = task
                _add(found, iid, source)

        for copy in spec.copies:
            if is_none(copy.fm, "source_idea"):
                _add(found, NONE, f"source_idea in {copy.path}")
            elif named := link_value(copy.fm, "source_idea"):
                offer(named, self._pick(named, created), f"source_idea in {copy.path}")
        for task in index.claimants.get(key, []):
            iid = _canon(task.id)
            if self._pick(iid, created) is task:
                offer(iid, task, f":SPEC: of {iid}")
            else:
                self.rejected[key].append((iid, [task]))
        for st in self.of_spec.get(key, []):
            if iid := (st.get("idea") or {}).get("id"):
                task, at = self._pick(iid, created), _campaign_time(st)
                if task is not None and (at is None or _idea_created(task) > at):
                    task = None
                offer(iid, task, f"idea.id of campaign {st.get('id')}")
        req = link_value(spec.fm, "source_request")
        if req and not link_value(spec.fm, "source_idea") and (cands := index.by_req.get(req)) \
                and _pick_idea(cands, created)[0] is None:
            self.rejected[key] += [(_canon(t.id), [t]) for t in cands]
        return found, heads

    def _source_ideas(self):
        for key, spec in self.index.specs.items():
            found, heads = self._idea_sources(key, spec)
            resolved = self.index.spec_idea[key][1]
            self.spec_ideas[key] = [resolved] if resolved is not None else list(heads.values())
            targets = [c for c in spec.copies if not raw_value(c.fm, "source_idea")]
            if not targets or raw_value(spec.fm, "source_request"):
                continue
            value, sources, reason = None, [], None
            if len(found) > 1:
                reason = "conflict"
            elif found:
                [(value, sources)] = found.items()
            elif self.rejected.get(key):
                reason = "reused_id"
            else:
                value, sources = NONE, ["no record names an idea"]
            if value:
                self.planned_source[key] = value
            candidates = sorted(found) or sorted({iid for iid, _ in self.rejected.get(key, [])})
            for copy in targets:
                self._spec_copy(key, copy, "source_idea", value, sources, reason,
                                candidates if reason else ())

    # ---- step 2: campaign ideas, then `:PROJECT:` -------------------------------------------

    def _campaign_ideas(self):
        for st in self.index.campaigns:
            if _campaign_kind(st) != "work" or not st.get("spec_id") \
                    or (st.get("idea") or {}).get("id"):
                continue
            cid, project = st.get("id"), st.get("project") or INTERNAL_PROJECT
            if st.get("state") not in self.terminal:
                self._skip("campaign", project, cid, "idea.id", "live_campaign")
                continue
            self._campaign_idea(st, cid, project, (project, st.get("spec_id")))

    def _campaign_idea(self, st, cid, project, key):
        index, spec = self.index, self.index.specs.get(key)
        from_spec, from_idea, heads, rejected = {}, {}, {}, []
        misnamed = False                # the spec's own `source_idea` fails the date rule
        if spec is not None:
            created = _as_date(spec.fm.get("created"))
            for task in index.claimants.get(key, []):
                iid = _canon(task.id)
                if self._pick(iid, created) is task:
                    heads[iid] = task
                    _add(from_idea, iid, f":SPEC: of {iid}")
                else:
                    rejected.append(iid)
            named = [(raw_value(c.fm, "source_idea"), f"source_idea of {key[1]}")
                     for c in spec.copies]
            planned = self.planned_source.get(key)
            if planned and planned not in from_idea:    # else it only repeats the `:SPEC:` claim
                named.append((planned, f"planned source_idea of {key[1]}"))
            for raw, source in named:
                if raw.lower() == NONE:
                    _add(from_spec, NONE, source)
                elif raw:
                    task = self._pick(raw, created)
                    if task is None:
                        misnamed = True
                        rejected.append(_canon(raw))
                    else:
                        heads[_canon(raw)] = task
                        _add(from_spec, _canon(raw), source)
            req = link_value(spec.fm, "source_request")
            if req and not link_value(spec.fm, "source_idea") and (cands := index.by_req.get(req)):
                task = _pick_idea(cands, created)[0]
                if task is None:
                    rejected += [_canon(t.id) for t in cands]
                else:
                    heads[_canon(task.id)] = task
                    _add(from_spec, _canon(task.id), f"source_request of {key[1]}")
        values = sorted({*from_spec, *from_idea})
        ids = [v for v in values if v != NONE]
        reason, count = None, "none"
        if misnamed:
            reason = "reused_id"
        elif ids and len(values) > 1:
            reason, count = "conflict", "conflict"
        elif not ids:
            reason = "reused_id" if rejected else "no_source"
        if self._selected("campaign"):
            if reason is None:
                count = ("both" if ids[0] in from_spec and ids[0] in from_idea
                         else "spec" if ids[0] in from_spec else "idea")
            self.campaign_counts[count] += 1
        if reason:
            self._skip("campaign", project, cid, "idea.id", reason,
                       values or sorted(set(rejected)))
            return
        iid = ids[0]
        self.planned_campaign[cid] = iid
        path = self._state_path(cid)
        self._change("campaign", project, cid, path, "idea.id", iid,
                     from_spec.get(iid, []) + from_idea.get(iid, []), op=heads[iid])

    def _state_path(self, cid):
        from .agentic import store
        return store.campaign_dir(self.cfg, cid) / "state.json"

    def _projects(self):
        index = self.index
        specs_of = defaultdict(set)                 # id(heading) -> spec keys
        for key, tasks in self.spec_ideas.items():
            if len(tasks) == 1 and (index.spec_idea[key][1] is not None
                                    or self.planned_source.get(key)):
                specs_of[id(tasks[0])].add(key)
        campaigns_of = defaultdict(list)            # idea id -> campaigns
        for st in index.campaigns:
            iid = (st.get("idea") or {}).get("id") or self.planned_campaign.get(st.get("id"))
            if iid:
                campaigns_of[_canon(iid)].append(st)
        for iid, carriers in index.ideas.items():
            for task in carriers:
                if raw_value(task.properties, "PROJECT"):
                    continue
                found, rejected = {}, False
                for key in sorted({*index.idea_specs.get(id(task), ()), *specs_of[id(task)]}):
                    _add(found, key[0], f"spec {key[1]}")
                for st in campaigns_of.get(iid, []):
                    at = _campaign_time(st)
                    valid = [t for t in carriers
                             if at and _idea_created(t) and _idea_created(t) <= at]
                    if not valid:
                        rejected = True
                    elif _pick_idea(valid, at.date())[0] is task:
                        _add(found, st.get("project") or INTERNAL_PROJECT,
                             f"campaign {st.get('id')}")
                if len(found) == 1:
                    [(value, sources)] = found.items()
                    if self._selected("idea") and not self._idea_live(task):
                        self.planned_project[id(task)] = value
                    self._idea_target(task, ":PROJECT:", value, sources)
                else:
                    reason = "conflict" if found else "reused_id" if rejected else "no_source"
                    self._idea_target(task, ":PROJECT:", None, [], reason, sorted(found))

    # ---- step 3: epic groups ----------------------------------------------------------------

    def _breakdowns(self):
        """What the epics' Breakdown lines record: by idea heading and by child spec."""
        index = self.index
        self.listed_idea = defaultdict(list)        # id(heading) -> epic keys
        self.listed_spec = defaultdict(list)        # child key -> epic keys
        self.listed_blocked = set()                 # id(heading) named only past the date rule
        self.listed_ids = set()                     # every idea id any line names
        for key, spec in index.specs.items():
            if not index._is_epic(key):
                continue
            text = sections(spec.body or "").get("Breakdown / sub-specs", "")
            for item in _bullet_items(text):
                if iid := parse_breakdown_existing(item):
                    iid = _canon(iid)
                    self.listed_ids.add(iid)
                    task = self._pick(iid, _as_date(spec.fm.get("created")))
                    if task is None:
                        self.listed_blocked.update(map(id, index.ideas.get(iid, [])))
                    elif key not in self.listed_idea[id(task)]:
                        self.listed_idea[id(task)].append(key)
                if m := _ITEM_SPEC_RE.match(item):
                    child = index._find_key(m.group(1), key[0])
                    if child and child != key and key not in self.listed_spec[child]:
                        self.listed_spec[child].append(key)

    def _groups(self):
        """`(spec keys, idea headings)`: an idea with all its non-epic specs, or a lone spec.
        Ideas that share a spec (a `source_idea` conflict) are decided together."""
        parent: dict = {}

        def root(node):
            while parent.setdefault(node, node) != node:
                parent[node] = node = parent[parent[node]]
            return node

        tasks = {}
        for carriers in self.index.ideas.values():
            for task in carriers:
                tasks["idea", id(task)] = task
                root(("idea", id(task)))
        for key in self.index.specs:
            if not self.index._is_epic(key):
                root(("spec", key))
                for task in self.spec_ideas[key]:
                    parent[root(("idea", id(task)))] = root(("spec", key))
        groups = defaultdict(lambda: ([], []))
        for node in list(parent):
            kind, ident = node
            if kind == "spec":
                groups[root(node)][0].append(ident)
            else:
                groups[root(node)][1].append(tasks[node])
        return groups.values()

    def _home(self, task) -> str:
        return self.planned_project.get(id(task)) or idea_namespace(task)

    def _parent_ref(self, spec, raw):
        tasks = self.spec_ideas[spec.key]
        home = self._home(tasks[0]) if spec.outbox and tasks else spec.project
        listing = self.index._breakdowns_of(tasks[0]) if spec.outbox and tasks else ()
        ref = self.index._epic_ref(raw, home, "parent", idea_rule=spec.outbox, listing=listing)
        return ref["project"], ref["value"]

    def _idea_ref(self, task, raw):
        ref = self.index._epic_ref(raw, self._home(task), ":EPIC:", idea_rule=True,
                                   listing=self.index._breakdowns_of(task))
        return ref["project"], ref["value"]

    def _rejected_names_epic(self, key) -> bool:
        """An idea of this spec that fails the date rule records an epic."""
        return any(iid in self.listed_ids
                   or any(raw_value(t.properties, "EPIC") or id(t) in self.listed_idea
                          for t in carriers)
                   for iid, carriers in self.rejected.get(key, []))

    def _epics(self):
        self._breakdowns()
        for keys, tasks in self._groups():
            self._epic_group([self.index.specs[k] for k in keys], tasks)

    def _epic_group(self, specs, tasks):
        found, blocked = {}, False
        for spec in specs:
            for copy in spec.copies:
                if raw := raw_value(copy.fm, "parent"):
                    _add(found, self._parent_ref(spec, raw), f"parent of {spec.id}")
            for epic in self.listed_spec.get(spec.key, []):
                _add(found, epic, f"Breakdown of {epic[1]} lists {spec.id}")
            blocked = blocked or self._rejected_names_epic(spec.key)
        for task in tasks:
            iid = _canon(task.id)
            if raw := raw_value(task.properties, "EPIC"):
                _add(found, self._idea_ref(task, raw), f":EPIC: of {iid}")
            for epic in self.listed_idea.get(id(task), []):
                _add(found, epic, f"Breakdown of {epic[1]} lists {iid}")
            blocked = blocked or id(task) in self.listed_blocked

        pair = next(iter(found)) if len(found) == 1 else None
        sources = found.get(pair, [])
        candidates = sorted({value for _project, value in found})
        reason = "conflict" if len(found) > 1 else "reused_id" if blocked and not found else None
        for spec in specs:
            for copy in spec.copies:
                if raw_value(copy.fm, "parent"):
                    continue
                value, why, by = None, reason, sources
                if not why and pair is None:
                    value, by = NONE, ["no record names an epic"]
                elif not why:
                    value = pair[1]
                    if value != NONE and not (self._parent_ref(spec, value) == pair
                                              and self.index._is_epic(pair)):
                        why = "unexpressible"
                self._spec_copy(spec.key, copy, "parent", value, by, why,
                                candidates if why else ())
        for task in tasks:
            if raw_value(task.properties, "EPIC"):
                continue
            why, value = reason, None
            if not why and pair is None:
                why = "no_source"
            elif not why and pair[1] == NONE:
                continue                            # only a recorded `none`: left as is
            elif not why:
                value = pair[1]
                if not (self._idea_ref(task, value) == pair and self.index._is_epic(pair)):
                    why = "unexpressible"
            self._idea_target(task, ":EPIC:", value, sources, why, candidates if why else ())

    # ---- output -----------------------------------------------------------------------------

    def document(self) -> dict:
        def counts(rows):
            out: dict = {}
            for row in rows:
                by_field = out.setdefault(row["kind"], {})
                by_field[row["field"]] = by_field.get(row["field"], 0) + 1
            return out

        return {"schema": REPAIR_SCHEMA, "changes": self.changes, "skipped": self.skipped,
                "summary": {"changes": counts(self.changes), "skipped": counts(self.skipped),
                            "campaign_idea": self.campaign_counts},
                "unreadable": self.unreadable}


# ---- writing --------------------------------------------------------------------------------

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _replace(path: Path, data: bytes, *, mode=None):
    """Atomically replace `path` with `data`, keeping its permission bits."""
    if mode is None and path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".nw-links-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class _Backup:
    """`<data_dir>/link-repair/<UTC timestamp>/`, created by the first file recorded."""

    def __init__(self, cfg):
        self.cfg, self.dir, self.entries = cfg, None, []

    def _make(self):
        base = Path(self.cfg["data_dir"]) / "link-repair"
        base.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        for n in range(1, 1000):
            path = base / (stamp if n == 1 else f"{stamp}-{n}")
            try:
                path.mkdir()
                return path
            except FileExistsError:
                continue
        raise OSError(f"cannot create a backup directory under {base}")

    def record(self, kind, path: Path, before: bytes, after: bytes):
        """The copy and the manifest entry are on disk before the caller replaces `path`."""
        self.dir = self.dir or self._make()
        copy = f"{len(self.entries) + 1:05d}-{path.name}"
        _replace(self.dir / copy, before)
        self.entries.append({"kind": kind, "path": str(path), "copy": copy,
                             "before": _sha(before), "after": _sha(after)})
        manifest = {"schema": BACKUP_SCHEMA, "files": self.entries}
        _replace(self.dir / "manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())


def add_keys(data: bytes, values: dict) -> bytes:
    """`data` with each `key: value` added to its front matter (or an empty line of that key
    replaced); every other byte unchanged. ValueError when it cannot be done."""
    lines = data.splitlines(keepends=True)
    if not lines or lines[0].rstrip() != b"---":
        raise ValueError("no front matter")
    close = next((i for i in range(1, len(lines)) if lines[i].rstrip() == b"---"), None)
    if close is None:
        raise ValueError("unterminated front matter")
    eol = b"\r\n" if lines[0].endswith(b"\r\n") else b"\n"
    for key, value in values.items():
        new = f"{key}: {value}".encode() + eol
        prefix = f"{key}:".encode()
        at = next((i for i in range(1, close) if lines[i].startswith(prefix)), None)
        if at is None:
            lines.insert(close, new)
            close += 1
        elif lines[at][len(prefix):].strip() in _EMPTY_VALUES:
            lines[at] = new
        else:
            raise ValueError(f"`{key}` already has a value; the file changed since the plan")
    return b"".join(lines)


def _task_of(cfg, head):
    """The heading of the plan, re-read from disk now."""
    hits = [t for t in ORG.find_tasks_by_id(cfg, head.id)
            if os.path.realpath(t.file) == os.path.realpath(head.file)
            and _idea_created(t) == _idea_created(head)]
    if len(hits) != 1:
        raise ValueError(f"{head.id} changed since the plan ({len(hits)} matches in {head.file})")
    return hits[0]


def _write_idea(cfg, backup, change, head):
    name = change["field"].strip(":")
    with OW.org_write_lock(cfg):
        OW.refuse_in_persona_run()
        task = _task_of(cfg, head)
        if raw_value(task.properties, name):
            raise ValueError(f"{change['field']} already has a value; the file changed")
        path = Path(os.path.realpath(task.file))
        before = path.read_bytes()
        # what `set_property` is about to write, for the manifest
        with open(path) as fh:
            lines = fh.read().splitlines(keepends=True)
        idx = OW._locate_headline(task, lines)
        stars = OW._HEADLINE_RE.match(lines[idx].rstrip("\n")).group(1)
        OW._inject_property(lines, idx, stars, name, change["value"])
        backup.record("idea", path, before,
                      "".join(lines).encode(locale.getpreferredencoding(False)))
        task = dataclasses.replace(task, file=str(path))
        mode = stat.S_IMODE(path.stat().st_mode)
        OW.set_property(cfg, task, name, change["value"], touch=False)
        os.chmod(path, mode)


def _write_campaign(cfg, backup, change, head):
    from .agentic import queue as Q, store

    with store.item_lock(cfg, change["id"]):
        path = Path(change["path"])
        before = path.read_bytes()
        state = json.loads(before.decode("utf-8"))
        idea = state.get("idea") or {}
        if state.get("state") not in Q.TERMINAL_STATES or idea.get("id"):
            raise ValueError("the campaign changed since the plan")
        state["idea"] = {**idea, "id": change["value"], "heading": _task_of(cfg, head).heading}
        # not `store.write_state`: it stamps `updated_at`
        after = (json.dumps(state, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        backup.record("campaign", path, before, after)
        _replace(path, after)


def apply(plan) -> tuple[Path | None, list[dict]]:
    """Write the plan's changes: `(backup directory or None, failures)`."""
    cfg, backup, failed = plan.cfg, _Backup(plan.cfg), []
    specs = defaultdict(list)                       # path -> its changes
    ideas, campaigns = [], []
    for change, op in plan.ops:
        if change["kind"] == "idea":
            ideas.append((change, op))
        elif change["kind"] == "campaign":
            campaigns.append((change, op))
        else:
            specs[change["path"]].append(change)

    def fail(change, error):
        failed.append({"id": change["id"], "path": change["path"], "field": change["field"],
                       "error": str(error)})

    for name, changes in specs.items():
        try:
            path = Path(name)
            before = path.read_bytes()
            after = add_keys(before, {c["field"]: c["value"] for c in changes})
            backup.record("spec", path, before, after)
            _replace(path, after)
        except (OSError, ValueError) as e:
            for change in changes:
                fail(change, e)
    for write, rows in ((_write_idea, ideas), (_write_campaign, campaigns)):
        for change, op in rows:
            try:
                write(cfg, backup, change, op)
            except (OSError, ValueError, KeyError) as e:
                fail(change, e)
    return backup.dir, failed


# ---- restore --------------------------------------------------------------------------------

def _lock_of(cfg, entry):
    if entry["kind"] == "idea":
        return OW.org_write_lock(cfg)
    if entry["kind"] == "campaign":
        from .agentic import store
        return store.item_lock(cfg, Path(entry["path"]).parent.name)
    return nullcontext()


def _chained(entries) -> bool:
    """No one else edited the file between the repair's writes to it: each write started from what
    the one before left (its `after`, or its `before` when that write never reached the disk)."""
    return all(b["before"] in (a["after"], a["before"]) for a, b in zip(entries, entries[1:]))


def restore(cfg, backup_dir, *, write=False) -> dict:
    """Put back every file of a backup that nobody edited since: `{restore, edited}`, the paths
    (to be) restored and those left alone. ValueError for a directory that is not a backup."""
    backup_dir = Path(backup_dir)
    try:
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{backup_dir}: cannot read manifest.json: {e}") from e
    if not isinstance(manifest, dict) or manifest.get("schema") != BACKUP_SCHEMA:
        raise ValueError(f"{backup_dir}: not an {BACKUP_SCHEMA} backup")
    by_path = defaultdict(list)                     # a file written twice has two entries
    for entry in manifest["files"]:
        by_path[entry["path"]].append(entry)
    out: dict = {"restore": [], "edited": []}
    for name, entries in by_path.items():
        first, path = entries[0], Path(name)
        with _lock_of(cfg, first):
            try:
                current = _sha(path.read_bytes())
                if current == first["before"]:
                    out["restore"].append(name)
                    continue
                if current not in {e["after"] for e in entries} or not _chained(entries):
                    out["edited"].append(name)
                    continue
                before = (backup_dir / first["copy"]).read_bytes()
                if _sha(before) != first["before"]:
                    raise ValueError(f"{first['copy']}: the backup copy is damaged")
                if write:
                    if first["kind"] == "idea":
                        OW.refuse_in_persona_run()
                    _replace(path, before)
                out["restore"].append(name)
            except OSError:
                out["edited"].append(name)
    return out
