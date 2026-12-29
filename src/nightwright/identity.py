"""SPEC-0677: one resolver for a piece of work's project, epic, idea, spec, waits and kind.

`Index(cfg)` loads internal, outbox, project and live-campaign specs, campaign states and idea
headings once per command and answers from memory, keyed by (project, id). Unknown values are
explicit: `"none"` (decided) or `"not recorded"` (missing). It only reads, and an unreadable
source never raises. Idea ids in records are local output only (SPEC-0535)."""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import logging
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import yaml

from . import fileindex
from . import org as ORG
from .org_write import PERSONA_ENV, _normalize_selector, parse_after_refs
from .rules import INTERNAL_PROJECT, registered_projects, resolve_research_context
from .spec_links import NONE, is_none, link_value, raw_value, split_ref
from .spec_links import breakdown_ideas, id_key
from .spec_scope import SPEC_DIR_REL, campaign_spec_path, idea_namespace, idea_project
from .specmeta import read_spec, sections
from .specs import (_as_date, _bullet_items, _idea_created, _idea_predates_spec, _pick_idea,
                    _specs_dir, outbox_dir, parse_breakdown_existing)

log = logging.getLogger(__name__)

UNKNOWN = "not recorded"
CONFLICT = "conflict"
LINKS_SCHEMA = "nw.links.v1"
_BLOCK_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.S)
_INTERNAL_NAME_RE = re.compile(r"^(\d{4})-.*\.md$")
_OUTBOUND_NAME_RE = re.compile(r"^([A-Z][A-Z0-9]*-\d{4})-.*\.md$")
_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*-\d+$")
_IDEA_RE = re.compile(r"^IDEA-\d+$")
_PART_RE = re.compile(r"split-off part ([A-Z][A-Z0-9]*-\d+)")        # in a `queue.after_whys` text
_STARS_RE = re.compile(r"^\*+[ \t]")
_HEADING_RE = re.compile(r"^\*+[ \t]+([^\s*]+)(?=\s|$)")
_PRIORITY_RE = re.compile(r"^\[#[A-Z0-9]\]\s*")
_TAGS_RE = re.compile(r"(?:^|[ \t]+):[\w@#%:]+:$")
_PROPERTY_RE = re.compile(r"^:([^:\s]+):\s*(.*)$")
_DEFAULT_IDEA_KEYWORDS = ("IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED", "SHIPPED",
                          "DROPPED")
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def file_idea_heads(path, states: set) -> list:
    """`idea_heads` of the org file at `path`, from the file index while it is unchanged."""
    rows = fileindex.cached(
        "heads", path, json.dumps(sorted(states)),
        lambda: [[h.state, h.id, h.title, h.properties] for h in idea_heads(
            Path(path).read_text(encoding="utf-8"), states)])
    return [SimpleNamespace(state=state, id=iid, title=title, heading=title,
                            properties=dict(properties))                # SPEC-0845: `heading`
            for state, iid, title, properties in rows]


def idea_heads(text: str, states: set):
    """The idea headings of one org file as `.state` / `.id` / `.title` (the heading text without
    priority cookie and tags) / `.properties` (`:ID:`, `:CREATED:` and the rest of the drawer). orgparse takes ~10 s over the real corpus; this takes
    milliseconds."""
    head, drawer = None, False
    for line in text.splitlines():
        if _STARS_RE.match(line):
            m = _HEADING_RE.match(line)
            if head:
                yield head
            head = (SimpleNamespace(state=m.group(1), id=None, properties={},
                                    title=_TAGS_RE.sub("", _PRIORITY_RE.sub(
                                        "", line[m.end():].strip())).strip())
                    if m and m.group(1) in states else None)
            drawer = False
        elif head:
            word = line.strip()
            if word.upper() == ":PROPERTIES:":
                drawer = True
            elif word.upper() == ":END:":
                drawer = False
            elif drawer and (prop := _PROPERTY_RE.match(word)):
                key = prop.group(1).upper()
                head.properties[key] = prop.group(2)
                if key == "ID":
                    head.id = prop.group(2).strip()
    if head:
        yield head


def _canon(raw) -> str:
    """Upper-cased, idea ids padded like selectors; anything that is not an id is only stripped."""
    value = str(raw or "").strip()
    return _normalize_selector(value.upper()) if _ID_RE.match(value) else value


_SPEC_READS: dict = {}          # path -> ((mtime_ns, size, inode), (front matter, body))
_FLAT = (str, int, float, bool, type(None), datetime.date)          # immutable front matter values


def _read_spec(path: Path):
    """`_parse_spec`, kept until the file's signature moves (SPEC-0705); a failed read is not
    kept. Callers get their own copy of the front matter."""
    try:
        st = os.stat(path)
    except OSError:
        return _parse_spec(path)
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _SPEC_READS.get(str(path))
    if hit is None or hit[0] != sig:
        fm, body = _parse_spec(path)
        if fm == {} and not body:
            return fm, body
        hit = _SPEC_READS[str(path)] = (sig, (fm, body))
    fm = hit[1][0]
    if isinstance(fm, dict):            # only containers need a copy (SPEC-0724: hundreds of specs)
        fm = {k: v if type(v) in _FLAT else copy.deepcopy(v) for k, v in fm.items()}
    return fm, hit[1][1]


def _parse_spec(path: Path):
    """`(front matter, body)`; `(None, text)` without a front matter block, `({}, "")` when the
    file cannot be read or parsed."""
    try:
        fm, body = read_spec(path)
        if isinstance(fm, dict):
            return fm, body
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        pass
    try:                                # no front matter, or one only this loader takes
        text = path.read_text(encoding="utf-8")
        m = _BLOCK_RE.match(text)
        if not m:
            return None, text
        fm = yaml.load(m.group(1), Loader=_LOADER)
        return (fm if isinstance(fm, dict) else {}), m.group(2)
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return {}, ""


def _newest(ideas):
    """The idea an id means today, when several headings carry it."""
    return max(ideas, key=lambda t: (_idea_created(t) is not None, _idea_created(t) or 0))


def _record(*, project=UNKNOWN, kind="work", epic=UNKNOWN, epic_project=UNKNOWN, idea_id=UNKNOWN,
            spec_id=UNKNOWN, waits=UNKNOWN, conflicts=()):
    return {"project": project, "kind": kind, "epic": epic, "epic_project": epic_project,
            "idea_id": idea_id, "spec_id": spec_id, "waits": waits, "conflicts": list(conflicts)}


def _given(value):
    """`value`, or None when it names nothing: empty, or one of a record's own unknown values."""
    return None if value in (None, "", NONE, UNKNOWN, CONFLICT) else value


def _campaign_kind(state) -> str:
    from .agentic import redmain as RM
    kind = state.get("kind")
    if kind == "merge" or (kind == "split" and not state.get("spec_id")
                           and not (state.get("idea") or {}).get("id")):
        return "merge"
    return "repair" if kind in RM.RED_KINDS else "work"


@dataclass(frozen=True)
class _Copy:
    path: Path
    fm: dict                    # this file's own front matter; {} without a usable one
    where: str                  # internal | outbox | checkout | worktree


@dataclass(eq=False)
class _Spec:
    project: str
    id: str
    fm: dict
    body: str
    path: Path
    outbox: bool = False        # its `parent` was copied from `:EPIC:`
    branch_only: bool = False   # only in a live campaign's worktree: not delivered until merged
    copies: tuple = ()          # every file read for it, as `_Copy` (SPEC-0683 repairs each)

    @property
    def key(self):
        return self.project, self.id


class Index:
    def __init__(self, cfg, *, breakdowns: bool = True):
        """`breakdowns=False` (SPEC-0724): skip the epics' breakdown links, for a caller that
        reads only `ideas`, `specs_of`, `_is_epic` and the epic sources of a few ideas."""
        self.cfg = cfg
        self._all_breakdowns = breakdowns
        self.specs: dict = {}                       # (project, id) -> _Spec
        self.campaigns: list = []                   # newest first
        self.ideas: dict = defaultdict(list)        # id -> headings (several after an id reuse)
        self.unreadable = False
        self.map_unreadable = False                 # as `unreadable`, less what only repair minds
        self.unreadable_sources: list = []          # which ones, for `nw links repair`
        self._met: dict = {}
        self._memo: dict = {}                       # the `queue.read_once` view behind `_met`
        self._epics_named: dict = {}                # (spec key, id(heading)) -> epics (SPEC-0705)
        self._load_specs()
        self._load_campaigns()
        self._load_ideas()
        self.by_sid: dict = defaultdict(list)       # id -> projects holding it
        for project, sid in self.specs:
            self.by_sid[sid].append(project)
        self._link_ideas()
        self.breakdowns = defaultdict(list)         # id(heading) -> epic specs naming it
        self._listed = {}                           # id(heading) -> heading
        self.unlisted = {}                          # (epic key, idea id naming no idea) -> epic
        if breakdowns:
            self._link_breakdowns()

    # ---- loading ----------------------------------------------------------------------------

    def _flag(self, source, *, repair_only=False):
        """A source could not be read; `repair_only`: the display link map tolerates it."""
        self.unreadable = True
        self.map_unreadable = self.map_unreadable or not repair_only
        if str(source) not in self.unreadable_sources:
            self.unreadable_sources.append(str(source))

    def _read(self, path):
        """`_read_spec`, flagging a file that cannot be read or parsed."""
        fm, body = _read_spec(path)
        if fm == {} and not body:
            self._flag(path)
        return fm, body

    def _add(self, project, sid, path, fm, body, *, where="checkout"):
        old = self.specs.get((project, sid))
        outbox = where == "outbox"
        if old is not None and not fm and not body:
            return                      # an unreadable repo copy does not replace the outbox one
        copies = (*old.copies, _Copy(path, fm, where)) if old else (_Copy(path, fm, where),)
        if old is not None:             # the repo copy wins; keys it does not carry stay
            fm, outbox = {**old.fm, **fm}, old.outbox
        self.specs[(project, sid)] = _Spec(project, sid, fm, body, path, outbox, copies=copies)

    def _scan(self, directory, pattern="*.md"):
        try:
            if Path(directory).exists():
                os.listdir(directory)       # `glob` swallows a permission error
            return [p for p in sorted(Path(directory).glob(pattern))
                    if not p.name.endswith(".contract.md")]
        except OSError:
            self._flag(directory)
            return []

    def _load_specs(self):
        try:
            internal = _specs_dir(self.cfg)
        except ValueError:
            internal = None
            self._flag("internal specs directory")
        if internal and not Path(internal).is_dir():
            self._flag(internal, repair_only=True)
        for path in self._scan(internal) if internal else []:
            if m := _INTERNAL_NAME_RE.match(path.name):
                fm, body = self._read(path)
                self._add(INTERNAL_PROJECT, f"SPEC-{m.group(1)}", path, fm or {}, body,
                          where="internal")
        try:
            outbox = outbox_dir(self.cfg)
        except (KeyError, TypeError):
            outbox = None
        for sub in Path(outbox).glob("*/") if outbox else []:
            try:                                    # `glob` skips an unreadable project silently
                if sub.is_dir():
                    os.listdir(sub)
            except OSError:
                self._flag(sub, repair_only=True)
        for path in self._scan(outbox, "*/*.md") if outbox else []:
            if m := _OUTBOUND_NAME_RE.match(path.name):
                fm, body = self._read(path)
                self._add(path.parent.name, m.group(1), path, fm or {}, body, where="outbox")
        try:
            self.registered = registered_projects(self.cfg)
        except (OSError, ValueError, KeyError, yaml.YAMLError):
            self.registered = []
            self._flag("project registry")
        for project in self.registered:
            if project != INTERNAL_PROJECT:
                self._load_project(project, internal)

    def _load_project(self, project, internal):
        try:
            ctx = resolve_research_context(self.cfg, project)
        except (OSError, ValueError, KeyError):
            self._flag(f"project {project}: context", repair_only=True)
            return
        if not ctx.get("root"):
            return
        if not Path(ctx["root"]).is_dir():
            self._flag(f"project {project}: root {ctx['root']}", repair_only=True)
            return
        for rel in dict.fromkeys((SPEC_DIR_REL, ctx.get("spec_dir") or SPEC_DIR_REL)):
            directory = Path(ctx["root"]) / rel
            if internal and directory.resolve() == Path(internal).resolve():
                continue
            for path in self._scan(directory):
                numbered = _INTERNAL_NAME_RE.match(path.name)
                outbound = _OUTBOUND_NAME_RE.match(path.name)
                if not (numbered or outbound):
                    continue
                fm, body = self._read(path)
                if fm is not None:          # no front matter: not a spec of this system
                    sid = outbound.group(1) if outbound else f"SPEC-{numbered.group(1)}"
                    self._add(project, sid, path, fm, body)

    def _load_campaigns(self):
        from .agentic import queue as Q, store
        try:
            self.campaigns = self._list_campaigns(store)
        except (OSError, ValueError, KeyError):
            self._flag("campaign states")
        self._check_states(store)
        for st in self.campaigns:                   # a spec that is only on a live branch
            key = st.get("project") or INTERNAL_PROJECT, st.get("spec_id")
            if st.get("state") in Q.TERMINAL_STATES or not key[1] or key in self.specs:
                continue
            try:
                path = campaign_spec_path(self.cfg, st)
            except (OSError, ValueError):
                continue
            fm, body = self._read(path)
            self._add(*key, path, fm or {}, body, where="worktree")
            worktree = (st.get("repo") or {}).get("worktree")
            self.specs[key].branch_only = bool(worktree) and path.is_relative_to(worktree)

    def _list_campaigns(self, store):
        return store.list_campaigns(self.cfg, include_terminal=True, slim=True)

    def _check_states(self, store):
        """`list_campaigns` drops a corrupt `state.json` silently; flag it."""
        loaded = {st.get("id") for st in self.campaigns}
        try:
            paths = list(store.campaigns_dir(self.cfg).glob("*/state.json"))
        except (OSError, ValueError, KeyError):
            return self._flag("campaign states")
        for path in paths:
            if path.parent.name not in loaded:
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    self._flag(path, repair_only=True)

    def _load_ideas(self):
        todo, done = ORG._split_keywords(list(self.cfg.get("org_idea_keywords")
                                              or _DEFAULT_IDEA_KEYWORDS))
        states, self.closed = {*todo, *done}, set(done)
        try:
            paths = list(ORG._iter_org_paths(self.cfg))
        except OSError:
            paths = []
            self._flag("org files")
        for path in paths:
            try:
                heads = file_idea_heads(path, states)
            except (OSError, ValueError):
                self._flag(path)
                continue
            for head in heads:
                if head.id:
                    head.file = str(path)
                    self.ideas[_canon(head.id)].append(head)

    def projects(self) -> set:
        """Every project that is registered, holds a spec or is named by an idea or campaign."""
        named = (link_value(t.properties, "PROJECT") for t in self._all_ideas())
        return {*self.registered, *(p for p, _ in self.specs), *filter(None, named),
                *(st.get("project") or INTERNAL_PROJECT for st in self.campaigns)}

    # ---- links ------------------------------------------------------------------------------

    def _all_ideas(self):
        return (t for carriers in self.ideas.values() for t in carriers)

    def _find_key(self, sid, project):
        """The key of spec `sid` seen from `project`: a bare `SPEC-NNNN` resolves there only
        (SPEC-0327), a `PROJ-NNNN` id across projects."""
        if (project, sid) in self.specs:
            return project, sid
        owners = self.by_sid.get(sid) or []
        if sid.startswith("SPEC-") or not owners:
            return None
        return owners[0], sid

    def _idea_spec_key(self, task):
        """The key the idea's `:SPEC:` names, or None."""
        value = link_value(task.properties, "SPEC")
        if not value:
            return None
        sid = _canon(value.split()[0])
        # SPEC-0327: an idea with a foreign `:PROJECT:` is wt's when wt's spec names it back
        own = self.specs.get((INTERNAL_PROJECT, sid)) if sid.startswith("SPEC-") else None
        if own is not None and _canon(link_value(own.fm, "source_idea")) == _canon(task.id) \
                and _idea_predates_spec(task, _as_date(own.fm.get("created")))[0]:
            return own.key
        return self._find_key(sid, idea_namespace(task))

    def _claimed(self, task):
        """The key of the spec the idea's `:SPEC:` validly claims (date rule), or None."""
        key = self._idea_spec_key(task)
        if key and _idea_predates_spec(task, _as_date(self.specs[key].fm.get("created")))[0]:
            return key
        return None

    def specs_of(self, task) -> list:
        """The spec keys of an idea, a claim on another idea's spec included."""
        keys = self.idea_specs.get(id(task))
        if keys:
            return keys
        claimed = self._claimed(task)
        return [claimed] if claimed else []

    def _spec_idea(self, spec, by_req, by_spec):
        """`(idea_id, idea heading or None, why)`; `why` says why the id is `not recorded`."""
        fm, created = spec.fm, _as_date(spec.fm.get("created"))
        if is_none(fm, "source_idea"):
            return NONE, None, None
        named = link_value(fm, "source_idea")
        req = link_value(fm, "source_request")
        cands = self.ideas.get(_canon(named), []) if named else by_req.get(req, []) if req else []
        if cands:
            task, bad = _pick_idea(cands, created)
            if task is not None:
                return _canon(task.id), task, None
            return UNKNOWN, None, "mismatch" if bad[0] == "flag-mismatch" else "unresolved"
        if named:
            return UNKNOWN, None, "unresolved"
        claimants = by_spec.get(spec.key, [])
        valid = [t for t in claimants if _idea_predates_spec(t, created)[0]]
        if len(valid) == 1:
            return _canon(valid[0].id), valid[0], None
        return UNKNOWN, None, "mismatch" if claimants and not valid else "missing"

    def _link_ideas(self):
        by_req, by_spec = defaultdict(list), defaultdict(list)
        for task in self._all_ideas():
            if req := link_value(task.properties, "REQ"):
                by_req[req].append(task)
            if key := self._idea_spec_key(task):
                by_spec[key].append(task)
        self.claimants, self.by_req = by_spec, by_req   # also read by `nw links repair`
        self.spec_idea = {key: self._spec_idea(spec, by_req, by_spec)
                          for key, spec in self.specs.items()}
        self.idea_specs = defaultdict(list)         # id(heading) -> spec keys
        for key, (_iid, task, _why) in self.spec_idea.items():
            if task is not None:
                self.idea_specs[id(task)].append(key)
        for key, claimants in by_spec.items():
            if self.spec_idea[key][2] != "missing":
                continue                # the spec's own `source_idea` wins over a `:SPEC:` claim
            created = _as_date(self.specs[key].fm.get("created"))
            for task in claimants:
                if key not in self.idea_specs[id(task)] \
                        and _idea_predates_spec(task, created)[0]:
                    self.idea_specs[id(task)].append(key)

    def _is_epic(self, key):
        return key in self.specs and self.specs[key].fm.get("kind") == "epic"

    def _link_breakdowns(self):
        for spec in self.specs.values():
            if not self._is_epic(spec.key):
                continue
            text = sections(spec.body or "").get("Breakdown / sub-specs", "")
            for item in _bullet_items(text):
                iid = parse_breakdown_existing(item)
                if iid and not self.ideas.get(_canon(iid)):
                    self.unlisted[spec.key, _canon(iid)] = spec
                for task in self._carriers_for(spec, iid):
                    if spec not in self.breakdowns[id(task)]:
                        self.breakdowns[id(task)].append(spec)
                        self._listed[id(task)] = task

    def _carriers_for(self, epic, iid) -> list:
        """The heading a Breakdown line of `epic` means by `iid`, as a list; [] for none."""
        carriers = self.ideas.get(_canon(iid), []) if iid else []
        if len(carriers) > 1:
            picked = _pick_idea(carriers, _as_date(epic.fm.get("created")))[0]
            carriers = [picked] if picked is not None else []
        return carriers

    def _breakdowns_of(self, task) -> list:
        """The epic specs whose Breakdown names `task`. Without `_link_breakdowns` only the epics
        whose text holds its id are parsed (SPEC-0730)."""
        if self._all_breakdowns:
            return self.breakdowns.get(id(task), [])
        iid = _canon(task.id)
        if not _IDEA_RE.match(iid):
            return []
        # upper-cased text and a literal prefix: `re.I` costs 0.1 s over the epics (SPEC-0724)
        mention = re.compile(rf"IDEA-0*{int(iid[5:])}\b")
        out = []
        for spec in self.specs.values():
            body = spec.body or ""
            if not self._is_epic(spec.key) or not mention.search(body.upper()):
                continue
            text = sections(body).get("Breakdown / sub-specs", "")
            named = (parse_breakdown_existing(item) for item in _bullet_items(text))
            if any(n and _canon(n) == iid for n in named) \
                    and any(t is task for t in self._carriers_for(spec, iid)):
                out.append(spec)
        return out

    # ---- epic -------------------------------------------------------------------------------

    def _epic_ref(self, raw, project, source, *, idea_rule, listing=()):
        """`listing` (SPEC-0807): the epics whose Breakdown names the idea, for `idea_rule`."""
        if str(raw).strip().lower() == NONE:
            return {"value": NONE, "project": NONE, "source": source}
        named, sid = split_ref(raw)
        if named:                                   # SPEC-0807: as written, no fallback
            return {"value": sid, "project": named, "source": source}
        sid = _canon(sid)
        if sid.startswith("SPEC-"):
            if idea_rule:
                found = resolve_epic(self, sid, project, listing)
                # two that name the idea: their Breakdown sources report the conflict
                project = found[0] if found else INTERNAL_PROJECT
        else:
            owners = self.by_sid.get(sid) or []
            project = project if project in owners else owners[0] if owners else UNKNOWN
        return {"value": sid, "project": project, "source": source}

    def _epic_sources(self, spec, task):
        out = []
        listing = self._breakdowns_of(task) if task is not None else []
        if spec is not None and raw_value(spec.fm, "parent"):
            home = idea_namespace(task) if spec.outbox and task is not None else spec.project
            out.append(self._epic_ref(raw_value(spec.fm, "parent"), home, "parent",
                                      idea_rule=spec.outbox, listing=listing))
        if task is not None:
            out += [{"value": e.id, "project": e.project, "source": f"breakdown {e.id}"}
                    for e in listing]
            if epic := raw_value(task.properties, "EPIC"):
                out.append(self._epic_ref(epic, idea_namespace(task), ":EPIC:", idea_rule=True,
                                          listing=listing))
        return out

    def _epic(self, sources, *, is_epic_spec=False) -> dict:
        found = {(s["project"], s["value"]) for s in sources}
        if not found:
            value = NONE if is_epic_spec else UNKNOWN
            return {"epic": value, "epic_project": value}
        if len(found) > 1:
            return {"epic": CONFLICT, "epic_project": CONFLICT,
                    "conflicts": [{"field": "epic", "values": sources}]}
        project, value = found.pop()
        if value == NONE:
            return {"epic": NONE, "epic_project": NONE}
        if not self._is_epic((project, value)):
            return {"epic": UNKNOWN, "epic_project": UNKNOWN}
        return {"epic": value, "epic_project": project}

    # ---- waits ------------------------------------------------------------------------------

    def _spec_met(self, spec) -> bool:
        from .agentic import queue as Q
        if spec.branch_only:            # its `done` is the branch's, not the base's
            return self._merged(spec)
        try:
            if Q.dependency_met(spec.path.parent, spec.id, spec.fm, set())[0]:
                return True
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
            return False
        # an outbound PR (SPEC-0347)
        return not spec.id.startswith("SPEC-") and self._merged(spec)

    def _merged(self, spec) -> bool:
        """The newest campaign of the spec is `MERGED`."""
        hits = [st for st in self.campaigns if st.get("spec_id") == spec.id
                and (st.get("project") or INTERNAL_PROJECT) == spec.project]
        return bool(hits) and hits[0].get("state") == "MERGED"

    def _idea_met(self, task, waiter=None) -> tuple[bool, list]:
        """`(met, ids of the split-off parts that are not built)` (SPEC-0744). The parts can
        depend on the `waiter`, the `(idea id, spec id)` that waits: a part does not wait for its
        siblings."""
        from .agentic import queue as Q, store
        project, key = idea_namespace(task), self._idea_spec_key(task)
        try:
            if key and not self.specs[key].branch_only:
                directory = self.specs[key].path.parent
            elif project == INTERNAL_PROJECT:
                directory = Path(_specs_dir(self.cfg))
            else:
                root = resolve_research_context(self.cfg, project).get("root")
                directory = (Path(root) / SPEC_DIR_REL if root
                             else outbox_dir(self.cfg) / project)
            # `after_met` looks for specs next to the waiter's own spec file
            state = {"project": project,
                     "spec": {"rel_path": str(directory.resolve() / "waiter.md")}}
            if waiter:
                state.update(idea={"id": waiter[0]}, spec_id=waiter[1])
            if not self._memo:              # what this index read, for the queue's own rules
                self._memo.update({"reuse parsed": True, "ideas": list(self._all_ideas()),
                                   ("campaigns", str(store.campaigns_dir(self.cfg))):
                                   self.campaigns})
            with Q.read_once(memo=self._memo):
                whys = Q.after_whys(self.cfg, state, {"ref": _canon(task.id), "kind": "idea"},
                                    idea_task=lambda _cfg, _id: task)
            parts = [m[1] for m in map(_PART_RE.search, whys) if m]
            return not whys, parts
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
            return False, []

    def _idea_spec_id(self, task) -> str:
        keys = self.idea_specs.get(id(task)) or []
        if keys:
            named = self._idea_spec_key(task)
            return (named if named in keys else keys[-1])[1]
        return UNKNOWN if link_value(task.properties, "SPEC") else NONE

    def _wait(self, raw, kind, project, waiter=None) -> dict:
        ref = _canon(raw)
        kind = kind or ("idea" if _IDEA_RE.match(ref) else
                        "spec" if _ID_RE.match(ref) else "campaign")
        entry = {"ref": ref, "ref_kind": kind, "project": UNKNOWN, "idea_id": UNKNOWN,
                 "spec_id": UNKNOWN, "met": None}
        if kind == "spec":
            key = self._find_key(ref, project)
            if key:
                if ("spec", key) not in self._met:
                    self._met["spec", key] = self._spec_met(self.specs[key])
                entry.update(project=key[0], spec_id=key[1], idea_id=self.spec_idea[key][0],
                             met=self._met["spec", key])
        elif kind == "idea":
            carriers = self.ideas.get(ref)
            if carriers:
                task = _newest(carriers)
                if ("idea", ref) not in self._met:
                    self._met["idea", ref] = self._idea_met(task)
                met, parts = self._met["idea", ref]
                if parts:
                    if ("idea", ref, waiter) not in self._met:
                        self._met["idea", ref, waiter] = self._idea_met(task, waiter)
                    met, parts = self._met["idea", ref, waiter]
                    if parts:
                        entry["open_parts"] = parts
                entry.update(project=idea_project(task) or UNKNOWN,
                             idea_id=ref, spec_id=self._idea_spec_id(task),
                             met=met)
        else:
            st = next((s for s in self.campaigns if s.get("id") == ref), None)
            if st is not None:
                idea_id, spec_id = self._campaign_ids(st)
                entry.update(project=st.get("project") or INTERNAL_PROJECT, idea_id=idea_id,
                             spec_id=spec_id, met=st.get("state") == "MERGED")
        return entry

    def _waits(self, project, *, spec=None, task=None, states=()):
        from .agentic import queue as Q
        refs, decided_none, out, raw = [], False, {}, None
        try:
            if spec is not None and "depends_on" in spec.fm:
                deps = spec.fm["depends_on"]
                decided_none = deps == []
                refs += [(d, None) for d in (deps if isinstance(deps, list) else [deps]) if d]
            for st in states:
                refs += [(e["ref"], e.get("kind")) for e in Q.after_entries(st)]
            if task is not None:
                decided_none = decided_none or is_none(task.properties, "AFTER")
                refs += [(r, None) for r in parse_after_refs(task.properties.get("AFTER"))]
            own = next(iter(states), {})
            waiter = (_canon(task.id) if task is not None else (own.get("idea") or {}).get("id"),
                      spec.id if spec is not None else own.get("spec_id"))
            for raw, kind in refs:
                entry = self._wait(raw, kind, project, waiter)
                out.setdefault((entry["ref_kind"], entry["project"], entry["ref"]), entry)
        except (Exception, SystemExit) as e:    # noqa: BLE001 - SPEC-0845: costs only `waits`
            st = next(iter(states), {})
            ids = (st.get("id"), spec.id if spec is not None else st.get("spec_id"),
                   task.id if task is not None else (st.get("idea") or {}).get("id"))
            log.warning("waits of %s not recorded%s: %s: %s", " ".join(str(i) for i in ids if i),
                        f" (waiting on {raw})" if raw else "", type(e).__name__, e)
            return UNKNOWN
        return list(out.values()) or (NONE if decided_none else UNKNOWN)

    def _campaign_ids(self, st) -> tuple[str, str]:
        """`(idea_id, spec_id)` of a campaign, without its waits (they can lead back to it)."""
        if _campaign_kind(st) != "work":
            return NONE, NONE
        spec_id, iid = st.get("spec_id"), (st.get("idea") or {}).get("id")
        key = st.get("project") or INTERNAL_PROJECT, spec_id
        if key in self.specs:
            return self.spec_idea[key][0], spec_id
        carriers = self.ideas.get(_canon(iid)) if iid else None
        idea_id = _canon(iid) if carriers else UNKNOWN
        if spec_id:
            return idea_id, UNKNOWN
        # no spec of its own: `none`, unless the idea's `:SPEC:` names nothing
        unresolved = carriers and self._idea_spec_id(_newest(carriers)) == UNKNOWN
        return idea_id, UNKNOWN if unresolved else NONE

    # ---- records ----------------------------------------------------------------------------

    def _live(self, match):
        from .agentic import queue as Q
        return [st for st in self.campaigns
                if st.get("state") not in Q.TERMINAL_STATES and match(st)]

    def _spec_record(self, spec, *, states=None, asking=None) -> dict:
        """`asking`: the idea that claims the spec, when the spec itself settles on no idea."""
        idea_id, task, _why = self.spec_idea[spec.key]
        if asking is not None and asking is not task:
            idea_id, task = _canon(asking.id), asking
        if states is None:
            states = self._live(lambda st: st.get("spec_id") == spec.id
                                and (st.get("project") or INTERNAL_PROJECT) == spec.project)
        return _record(project=spec.project, idea_id=idea_id, spec_id=spec.id,
                       waits=self._waits(spec.project, spec=spec, task=task, states=states),
                       **self._epic(self._epic_sources(spec, task),
                                    is_epic_spec=spec.fm.get("kind") == "epic"))

    def _idea_record(self, task, *, states=None) -> dict:
        """The record of an idea that has no spec of its own to show."""
        iid = _canon(task.id)
        if states is None:
            states = self._live(lambda st: st.get("kind") == "idea"
                                and _canon((st.get("idea") or {}).get("id")) == iid)
        return _record(project=idea_project(task) or UNKNOWN, idea_id=iid,
                       spec_id=UNKNOWN if link_value(task.properties, "SPEC") else NONE,
                       waits=self._waits(idea_namespace(task), task=task, states=states),
                       **self._epic(self._epic_sources(None, task)))

    def of_spec(self, project, spec_id) -> dict:
        spec = self.specs.get((project, _canon(spec_id)))
        return self._spec_record(spec) if spec else _record(project=project or UNKNOWN)

    def of_idea(self, idea_id) -> list[dict]:
        """One record per spec of the idea, else one for the idea; [] for an unknown id."""
        carriers = self.ideas.get(_canon(idea_id))
        if not carriers:
            return [_record(idea_id=_canon(idea_id))] if self.unreadable else []
        task = _newest(carriers)
        records = [self._spec_record(self.specs[k], asking=task)
                   for k in self.idea_specs.get(id(task)) or []]
        return records or [self._idea_record(task)]

    def of_campaign(self, state) -> dict:
        spec_id = state.get("spec_id")
        iid = (state.get("idea") or {}).get("id")
        project = state.get("project") or INTERNAL_PROJECT
        kind = _campaign_kind(state)
        if kind != "work":
            return _record(project=project, kind=kind, epic=NONE, epic_project=NONE, idea_id=NONE,
                           spec_id=NONE, waits=self._waits(project, states=[state]))
        spec = self.specs.get((project, spec_id))
        if spec is not None:
            return self._spec_record(spec, states=[state])
        carriers = self.ideas.get(_canon(iid)) if iid else None
        if carriers:
            record = self._idea_record(_newest(carriers), states=[state])
        else:
            record = _record(waits=self._waits(project, states=[state]))
        record.update(project=project, spec_id=self._campaign_ids(state)[1])
        return record

    def of_item(self, *, campaign=None, project=None, spec_id=None, idea_id=None,
                spec_path=None) -> dict | None:
        """SPEC-0729: the record of one object of a machine document, from the ids it carries: a
        loaded campaign, else the spec, else the idea. None when no id is set."""
        campaign, project, spec_id, idea_id = map(_given, (campaign, project, spec_id, idea_id))
        if campaign:
            st = next((s for s in self.campaigns if s.get("id") == campaign), None)
            if st is not None:
                return self.of_campaign(st)
        if spec_id:
            sid = _canon(spec_id)
            owners = self.by_sid.get(sid) or []
            there = None
            if _given(spec_path):
                path = Path(spec_path).resolve()
                there = next((p for p in owners if any(
                    c.path.resolve() == path for c in self.specs[p, sid].copies)), None)
            if there is None:
                there = owners[0] if project not in owners and len(owners) == 1 else project
            return {**self.of_spec(there, sid), "spec_id": sid}
        if idea_id:
            records = self.of_idea(idea_id)
            return records[0] if records else _record(idea_id=_canon(idea_id))
        return None

    def _read_once(self):
        """One read of each dependency spec file and campaign list over a bulk call."""
        from .agentic import queue as Q
        return Q.read_once(reuse_parsed=True)

    def epic_members(self, project, epic_id) -> list[dict]:
        """`[{record, state}]` for each spec, and each idea with no spec, naming the epic."""
        with self._read_once():
            return self._members(project, epic_id)

    def _members(self, project, epic_id) -> list[dict]:
        target = (project, _canon(epic_id))

        def names(spec, task):
            key = (spec.key if spec is not None else None, id(task))
            if key not in self._epics_named:
                self._epics_named[key] = {(s["project"], s["value"])
                                          for s in self._epic_sources(spec, task)}
            return target in self._epics_named[key]

        out, listed = [], set()
        for key, spec in self.specs.items():
            if names(spec, self.spec_idea[key][1]):
                status = str(spec.fm.get("status") or "")
                state = ("open" if spec.branch_only else          # not delivered until merged
                         "finished" if status == "done" else
                         "dropped" if status in ("rejected", "superseded") else "open")
                out.append({"record": self._spec_record(spec), "state": state})
                listed.add(key)
        for task in self._all_ideas():
            if not self.idea_specs.get(id(task)) and names(None, task) \
                    and self._claimed(task) not in listed:      # its work is already counted
                state = {"PROMOTED": "finished", "DROPPED": "dropped",
                         "RESEARCHED": "dropped"}.get(task.state, "open")
                out.append({"record": self._idea_record(task), "state": state})
        return out

    # ---- broken links -----------------------------------------------------------------------

    def check(self) -> dict:
        """The `nw.links.v1` document: every broken link over all specs, open ideas, campaigns
        and epic Breakdown lines."""
        with self._read_once():
            return self._check()

    def _check_campaign(self, st, add):
        """The spec and idea a campaign names. A live one reserves its spec number before the
        file exists, so a missing spec counts only once the campaign has ended."""
        from .agentic import queue as Q, store
        project = st.get("project") or INTERNAL_PROJECT
        state, spec_id, idea = st.get("state"), st.get("spec_id"), st.get("idea") or {}
        source = store.campaign_dir(self.cfg, st.get("id") or "") / "state.json"
        if state in Q.TERMINAL_STATES and spec_id \
                and self._find_key(_canon(spec_id), project) is None:
            root = (st.get("repo") or {}).get("root")
            rel = (st.get("spec") or {}).get("rel_path")
            # an absent checkout reports nothing; `os.path` never raises
            if root and os.path.isdir(root) \
                    and not (rel and os.path.isfile(os.path.join(root, rel))):
                add("unresolved_campaign_spec", project, st.get("id"), source,
                    f"{state}: spec_id {spec_id} names no spec")
        iid = idea.get("id")                        # SPEC-0541: a `REQ-` id is no org idea
        if iid and not idea.get("request_only") and not self.ideas.get(_canon(iid)):
            add("unresolved_campaign_idea", project, st.get("id"), source,
                f"{state}: idea {iid} names no idea")

    def _check(self) -> dict:
        findings, items, waits_unknown = [], 0, 0

        def add(code, project, ident, source, detail=""):
            findings.append({"code": code, "project": project, "id": ident,
                             "source": str(source), "detail": detail})

        def common(rec, ident, source, sources):
            if rec["project"] == UNKNOWN:
                add("missing_project", rec["project"], ident, source)
            if rec["epic"] == CONFLICT:
                named = ", ".join(f"{s['source']} = {s['value']} ({s['project']})"
                                  for s in sources)
                add("conflicting_epic", rec["project"], ident, source,
                    f"{named}; set `parent` or `:EPIC:`, or remove the Breakdown line")
            elif rec["epic"] == UNKNOWN:
                if sources:
                    add("unresolved_epic", rec["project"], ident, sources[0]["source"],
                        f"{sources[0]['value']} names no known epic")
                elif rec["project"] in (INTERNAL_PROJECT, UNKNOWN):
                    # SPEC-0850: only nightwright's own work needs an epic
                    add("missing_epic", rec["project"], ident, source)
            for wait in rec["waits"] if isinstance(rec["waits"], list) else []:
                if wait["met"] is None:
                    add("unresolved_wait", rec["project"], ident, source,
                        f"{wait['ref']} names nothing")

        for key, spec in self.specs.items():
            rec, (_iid, task, why) = self._spec_record(spec), self.spec_idea[key]
            items += 1
            waits_unknown += rec["waits"] == UNKNOWN
            common(rec, spec.id, spec.path, self._epic_sources(spec, task))
            if rec["idea_id"] == UNKNOWN:
                code = {"mismatch": "reused_id_mismatch", "unresolved": "unresolved_idea"}.get(
                    why, "missing_idea")
                add(code, spec.project, spec.id, spec.path,
                    link_value(spec.fm, "source_idea") or "")
        for task in self._all_ideas():
            if task.state in self.closed:
                continue
            iid, keys = _canon(task.id), self.idea_specs.get(id(task)) or []
            project = link_value(task.properties, "PROJECT") or UNKNOWN
            named = link_value(task.properties, "SPEC")
            if named and (key := self._idea_spec_key(task)) is None:
                if not any(k[1] == _canon(named.split()[0]) for k in keys):
                    add("unresolved_spec", project, iid, task.file, f":SPEC: {named}")
            elif named and key not in keys and not _idea_predates_spec(
                    task, _as_date(self.specs[key].fm.get("created")))[0]:
                add("reused_id_mismatch", project, iid, task.file, f":SPEC: {named}")
            if keys:
                continue                    # its specs' records carry its links
            rec = self._idea_record(task)
            items += 1
            waits_unknown += rec["waits"] == UNKNOWN
            common(rec, iid, task.file, self._epic_sources(None, task))
        reported = {(f["project"], f["id"]) for f in findings if f["code"] == "conflicting_epic"}
        for ident, epics in self.breakdowns.items():
            task = self._listed.get(ident)
            if len(epics) < 2 or task is None:
                continue
            project = link_value(task.properties, "PROJECT") or UNKNOWN
            ids = {(project, _canon(task.id)), *self.idea_specs.get(ident, ())}
            if not ids & reported:
                add("conflicting_epic", project, _canon(task.id), task.file,
                    f"listed by {', '.join(e.id for e in epics)}; remove the Breakdown line")
        for st in self.campaigns:
            self._check_campaign(st, add)
        for (_key, iid), epic in self.unlisted.items():
            add("unresolved_breakdown", epic.project, epic.id, epic.path,
                f"Breakdown names {iid}, which is no idea")
        return {"schema": LINKS_SCHEMA, "findings": findings,
                "summary": {"items": items, "findings": len(findings),
                            "waits_not_recorded": waits_unknown}}


# ---- records on machine documents (SPEC-0729) ---------------------------------------------

_ASK_KEYS = ("campaign", "project", "spec_id", "idea_id", "spec_path")      # `of_item`'s


def records_for(cfg, asks: list) -> list | None:
    """`of_item` for each of one document's `asks` (its keyword arguments; None asks nothing),
    through one `Index`, built for the first that names something. A record that fails is None,
    with a warning naming its ids (SPEC-0845). None, with one warning, when the index fails."""
    from .agentic import queue as Q
    try:
        with Q.read_once(reuse_parsed=True):
            index, out = None, []
            for ask in asks:
                record = None
                if ask and any(_given(ask.get(k)) for k in ("campaign", "spec_id", "idea_id")):
                    index = index or Index(cfg)
                    try:
                        record = index.of_item(**ask)
                    except (Exception, SystemExit) as e:    # noqa: BLE001 - costs only this one
                        ids = {k: ask[k] for k in ("campaign", "spec_id", "idea_id")
                               if _given(ask.get(k))}
                        log.warning("identity record unavailable for %s: %s: %s",
                                    " ".join(f"{k}={v}" for k, v in ids.items()),
                                    type(e).__name__, e)
                out.append(record)
            return out
    except (Exception, SystemExit) as e:            # noqa: BLE001 - never fails a document
        log.warning("identity records unavailable: %s: %s", type(e).__name__, e)
        return None


def with_identity(cfg, objs: list, asks: list | None = None) -> list:
    """Copies of `objs` with `identity` added, for output only; `asks` defaults to each object's
    own ids. An object that names no piece of work, and every one after a failure, is as given."""
    if asks is None:
        asks = [{k: o.get(k) for k in _ASK_KEYS} for o in objs]
    records = records_for(cfg, asks)
    if records is None:
        return objs
    return [{**o, "identity": r} if r else o for o, r in zip(objs, records)]


# ---- links for display (SPEC-0682) ----------------------------------------------------------

_LINKS_CACHE_SCHEMA = "nw.identitylinks.v2"
_LINKS_MEMO: dict = {}                              # data dir -> (signature, map)


class _Sources(Index):
    """The files `Index` reads for links, listed without parsing any of them."""

    def __init__(self, cfg):
        self.cfg, self.specs, self.campaigns = cfg, {}, []
        self.unreadable, self.map_unreadable = False, False
        self.unreadable_sources, self.paths = [], []
        self._load_specs()
        self._load_campaigns()

    def _read(self, path):
        self.paths.append(Path(path))
        return None, ""

    def _list_campaigns(self, store):
        return store.list_campaigns(self.cfg)       # only live ones add a file (SPEC-0696)

    def _check_states(self, store):
        """The flags of `Index` are no part of the signature."""


def _links_signature(cfg) -> str:
    paths = [*_Sources(cfg).paths, *(Path(p) for p in ORG._iter_org_paths(cfg))]
    seen = [_LINKS_CACHE_SCHEMA, list(cfg.get("org_idea_keywords") or [])]
    for path in sorted({str(p) for p in paths}):
        try:
            st = os.stat(path)
            seen.append([path, st.st_mtime_ns, st.st_size])
        except OSError:
            seen.append([path, None, None])
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()


def _iso(value):
    return value.isoformat() if value else None


def _carrier(properties) -> str:
    """What tells apart the headings that carry one reused idea id: the raw `:CREATED:`."""
    return str(properties.get("CREATED") or "").strip()


def _idea_links(index, task) -> dict:
    """One idea heading's entry in the link map; `pick` is the spec a wait on it names."""
    named = (link_value(task.properties, "SPEC") or "").split()
    stamp = _idea_created(task)
    keys = index.idea_specs.get(id(task)) or []
    own = index._idea_spec_key(task)
    return {"project": link_value(task.properties, "PROJECT"),
            "spec": _canon(named[0]) if named else None,
            "created": _iso(stamp.date() if stamp else None),
            "specs": [list(k) for k in keys],
            "pick": list(own if own in keys else keys[-1]) if keys else None}


def _build_links(cfg) -> dict:
    index = Index(cfg)
    specs = {f"{key[0]}\t{key[1]}": {"idea_id": idea_id, "why": why or "",
                                     "created": _iso(_as_date(index.specs[key].fm.get("created")))}
             for key, (idea_id, _task, why) in index.spec_idea.items()}
    ideas = {}
    for iid, carriers in index.ideas.items():
        newest = _newest(carriers)
        ideas[iid] = {**_idea_links(index, newest), "carrier": _carrier(newest.properties),
                      "older": {_carrier(t.properties): _idea_links(index, t)
                                for t in carriers if t is not newest}}
    return {"specs": specs, "ideas": ideas, "unreadable": index.map_unreadable}


def _holds(links, known) -> bool:
    if isinstance(known, str):
        return _canon(known) in links["ideas"]
    project, spec_id = known
    return f"{project or INTERNAL_PROJECT}\t{_canon(spec_id)}" in links["specs"]


# ---- unmerged specs, for names only (SPEC-0753) -------------------------------------------------

_UNMERGED_CACHE_SCHEMA = "nw.identityunmerged.v1"
_UNMERGED_MEMO: dict = {}                           # data dir -> (signature, overlay)
_NOTE_IDEA_RE = re.compile(r"(?<![\w-])IDEA-\d+(?![\w-])", re.I)     # not a campaign id's prefix


def _spec_dirs(cfg) -> list:
    """`(project, directory)` of the spec directories `Index` reads for the internal and each
    registered project, listing and reading no spec file."""
    out, internal = [], None
    try:
        internal = Path(_specs_dir(cfg))
        out.append((INTERNAL_PROJECT, internal))
    except ValueError:
        pass
    try:
        projects = registered_projects(cfg)
    except (OSError, ValueError, KeyError, yaml.YAMLError):
        projects = []
    for project in projects:
        if project == INTERNAL_PROJECT:
            continue
        try:
            ctx = resolve_research_context(cfg, project)
        except (OSError, ValueError, KeyError):
            continue
        if not ctx.get("root") or not Path(ctx["root"]).is_dir():
            continue
        for rel in dict.fromkeys((SPEC_DIR_REL, ctx.get("spec_dir") or SPEC_DIR_REL)):
            directory = Path(ctx["root"]) / rel
            if not internal or directory.resolve() != internal.resolve():
                out.append((project, directory))
    return out


def _reserved_idea(record) -> str | None:
    """The idea a reservation names: its `idea` field, else the one `IDEA-n` in its note."""
    if record.get("idea"):
        return _canon(record["idea"])
    named = {_canon(m) for m in _NOTE_IDEA_RE.findall(str(record.get("note") or ""))}
    return named.pop() if len(named) == 1 else None


def _build_unmerged(cfg, dirs) -> dict:
    """`{idea id: [[project, spec_id, date, source]]}` over `dirs`, branch specs before
    reservations, the highest number first; each `(project, spec_id)` once."""
    from . import spec_numbers as SN
    branch, reserved = {}, {}                       # (project, spec_id) -> (idea id, date)
    for project, directory, head, heads in dirs:
        try:
            for sid, fm in SN.unmerged_specs(directory, head, heads):
                if named := link_value(fm, "source_idea"):
                    branch.setdefault((project, sid),
                                      (_canon(named), _iso(_as_date(fm.get("created")))))
            for record in SN.peek_reservations(cfg, directory):
                iid = None if record.get("campaign") else _reserved_idea(record)
                if iid and record.get("id"):
                    reserved.setdefault((project, _canon(record["id"])),
                                        (iid, _iso(_as_date(record.get("at")))))
        except (OSError, ValueError):
            continue                                # this directory adds nothing
    out: dict = {}
    for source, found in (("branch", branch), ("reservation", reserved)):
        for key in sorted(found, key=lambda k: (-int(k[1].rsplit("-", 1)[-1]), k)):
            if source == "branch" or key not in branch:
                iid, date = found[key]
                out.setdefault(iid, []).append([*key, date, source])
    return out


def _unmerged(cfg) -> dict:
    """The overlay of unmerged specs by idea id, cached in `<data_dir>/cache/identity-unmerged.json`
    under its own signature, so a commit or a reservation never rebuilds the link map. {} on any
    failure."""
    try:
        from . import spec_numbers as SN
        from .agentic import store
        data_dir = Path(cfg["data_dir"])

        def has_state(campaign):
            return (store.campaigns_dir(cfg) / campaign / "state.json").is_file()

        dirs = []
        for project, directory in _spec_dirs(cfg):
            try:
                head, heads = SN.unmerged_heads(directory, has_state=has_state)
            except (OSError, ValueError):
                head, heads = None, []
            dirs.append((project, str(directory), head, heads))
        try:
            st = os.stat(data_dir / "spec-reservations.json")
            reservations = [st.st_mtime_ns, st.st_size, st.st_ino]
        except OSError:
            reservations = None
        signature = hashlib.sha256(json.dumps(
            [_UNMERGED_CACHE_SCHEMA, dirs, reservations]).encode()).hexdigest()
        memo = _UNMERGED_MEMO.get(str(data_dir))
        if memo and memo[0] == signature:
            return memo[1]
        cache = data_dir / "cache" / "identity-unmerged.json"
        overlay = None
        try:
            doc = json.loads(cache.read_text(encoding="utf-8"))
            if doc["signature"] == signature:
                overlay = doc["ideas"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if overlay is None:
            overlay = _build_unmerged(cfg, dirs)
            if os.environ.get(PERSONA_ENV) != "1":      # SPEC-0272: a persona run only reads
                tmp = cache.with_name(f"{cache.name}.{os.getpid()}.tmp")
                try:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_text(json.dumps({"signature": signature, "ideas": overlay}),
                                   encoding="utf-8")
                    os.replace(tmp, cache)
                except OSError:
                    pass
        _UNMERGED_MEMO[str(data_dir)] = signature, overlay
        return overlay
    except Exception:                               # noqa: BLE001 - a name never fails a surface
        return {}


def _with_unmerged(cfg, links, known=None) -> dict:
    """A copy of `links` with the `unmerged` overlay; `links` itself for a `known` spec, or idea
    that has a number under every heading (no git command then)."""
    if known is not None:
        if not isinstance(known, str):
            return links
        idea = links["ideas"][_canon(known)]
        if all(h["specs"] or h["spec"] for h in (idea, *idea["older"].values())):
            return links
    return {**links, "unmerged": _unmerged(cfg)}


def _unmerged_of(links, iid, idea) -> list:
    """`(project, spec_id)` of the unmerged specs of `idea`, one heading of `iid`: branch specs,
    else reservations. A candidate goes to the newest heading created on or before its date."""
    if idea["specs"] or idea["spec"]:
        return []
    entry = links["ideas"][iid]
    headings = [(entry["created"], entry["carrier"], entry),
                *((h["created"], carrier, h) for carrier, h in entry["older"].items())]
    found = []
    for project, sid, date, source in links.get("unmerged", {}).get(iid, []):
        if f"{project}\t{sid}" in links["specs"] or not date:     # the checkout wins
            continue
        valid = [h for h in headings if h[0] and h[0] <= date]
        if valid and max(valid, key=lambda h: h[:2])[2] is idea:
            found.append((source, project, sid))
    branch = [c for c in found if c[0] == "branch"]
    return [(project, sid) for _, project, sid in branch or found]


def last_link_map(cfg) -> dict | None:
    """The link map this process built or read last, without looking at any file (SPEC-0755)."""
    memo = _LINKS_MEMO.get(str(Path(cfg["data_dir"])))
    return None if memo is None else {**memo[1], "unmerged": {}}


def link_map(cfg, *, known=None) -> dict:
    """SPEC-0682: the links `Index` finds, cached in `<data_dir>/cache/identity-links.json` and
    rebuilt only when a file they come from changes. `specs` is keyed `project\\tSPEC-ID`, `ideas`
    by idea id. A failed read yields an empty, `unreadable` map, never an error.

    SPEC-0693: when `known` (a `(project, spec_id)` pair or an idea id) is in the cached map, that
    map is returned without the signature check: a message must not wait for a rebuild.

    SPEC-0753: the returned map also has `unmerged` (see `_with_unmerged`)."""
    try:
        data_dir = Path(cfg["data_dir"])
        cache = data_dir / "cache" / "identity-links.json"
        if known is not None:
            memo = _LINKS_MEMO.get(str(data_dir))
            if memo and _holds(memo[1], known):
                return _with_unmerged(cfg, memo[1], known)
            try:
                doc = json.loads(cache.read_text(encoding="utf-8"))
                links = {k: doc[k] for k in ("specs", "ideas", "unreadable")}
                if _holds(links, known):
                    return _with_unmerged(cfg, links, known)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        signature = _links_signature(cfg)
        memo = _LINKS_MEMO.get(str(data_dir))
        if memo and memo[0] == signature:
            return _with_unmerged(cfg, memo[1])
        links, fresh = None, True
        try:
            doc = json.loads(cache.read_text(encoding="utf-8"))
            if doc["signature"] == signature:
                links, fresh = {k: doc[k] for k in ("specs", "ideas", "unreadable")}, False
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if links is None:
            # the JSON file has one slot; checkouts with other specs find their own here (SPEC-0700)
            where = str(cfg.get("specs_dir") or _specs_dir(cfg)), str(data_dir)
            links = fileindex.get("links", *where, signature)
            fresh = links is None
            if fresh:
                links = _build_links(cfg)
                fileindex.put("links", *where, signature, links)
        if fresh and os.environ.get(PERSONA_ENV) != "1":   # SPEC-0272: a persona run only reads
            tmp = cache.with_name(f"{cache.name}.{os.getpid()}.tmp")
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps({"signature": signature, **links}), encoding="utf-8")
                os.replace(tmp, cache)
            except OSError:
                pass                                # an unwritable cache is ignored
        _LINKS_MEMO[str(data_dir)] = signature, links
        return _with_unmerged(cfg, links)
    except Exception:                               # noqa: BLE001 - a name never fails a surface
        return {"specs": {}, "ideas": {}, "unreadable": True}


def _names(project, idea_id, spec_id, kind="work") -> dict:
    return {"project": project, "kind": kind, "idea_id": idea_id, "spec_id": spec_id}


def names_of_campaign(links, state) -> dict:
    """`Index.of_campaign`'s project, kind, idea and spec, with two display rules of its own:
    a spec the state or the idea's `:SPEC:` names is shown even with no file, and the state's
    idea fills in for a spec that names none (`missing` only, date rule). With no spec at all,
    the idea's first unmerged one is shown and marked `unmerged` (SPEC-0753)."""
    project = state.get("project") or INTERNAL_PROJECT
    kind = _campaign_kind(state)
    if kind != "work":
        return _names(project, NONE, NONE, kind)
    spec_id = state.get("spec_id")
    iid = (state.get("idea") or {}).get("id")
    iid = _canon(iid) if iid else None
    idea = links["ideas"].get(iid) if iid else None
    spec = links["specs"].get(f"{project}\t{spec_id}")
    if spec is not None:
        idea_id = spec["idea_id"]
        if (spec["why"] == "missing" and idea and idea["created"] and spec["created"]
                and idea["created"] <= spec["created"]):            # ISO dates sort as dates
            idea_id = iid
        return _names(project, idea_id, spec_id)
    if not spec_id:
        if idea and (found := _unmerged_of(links, iid, idea)):
            return {**_names(project, iid, found[0][1]), "unmerged": True}
        unresolved = idea and not idea["specs"] and idea["spec"]
        spec_id = idea["spec"] if unresolved else NONE
    return _names(project, iid if idea else UNKNOWN, spec_id)


def names_of_spec(links, project, spec_id) -> dict:
    """The names of one spec; an id with no file is still shown."""
    sid = _canon(spec_id)
    spec = links["specs"].get(f"{project}\t{sid}")
    return _names(project or UNKNOWN, spec["idea_id"] if spec else UNKNOWN, sid or UNKNOWN)


def names_of_idea(links, idea_id, created=None) -> list[dict]:
    """One entry per spec of the idea, else one for the idea; [] for an unknown id. `created`
    is the `:CREATED:` of the heading being named: a reused id's older heading keeps its own.
    An idea with no spec and no `:SPEC:` lists its unmerged specs, marked `unmerged`."""
    iid = _canon(idea_id)
    idea = links["ideas"].get(iid)
    if idea is None:
        return []
    if created is not None:
        key = str(created).strip()
        if key != idea["carrier"]:
            idea = idea["older"].get(key, idea)
    if found := _unmerged_of(links, iid, idea):
        return [{**_names(project, iid, sid), "unmerged": True} for project, sid in found]
    return ([_names(project, iid, sid) for project, sid in idea["specs"]]
            or [_names(idea["project"] or UNKNOWN, iid, idea["spec"] or NONE)])


def unmerged_ids(links, idea_id, created=None) -> list[str]:
    """SPEC-0754: the ids of the unmerged specs `names_of_idea` names the idea by, highest
    number first; [] when it names it otherwise."""
    return [n["spec_id"] for n in names_of_idea(links, idea_id, created) if n.get("unmerged")]


def names_of_wait(links, idea_id) -> dict | None:
    """The names of an idea something waits on: the one spec the resolver's wait record takes
    (`Index._idea_spec_id`), else as `names_of_idea`; None for an unknown id."""
    iid = _canon(idea_id)
    idea = links["ideas"].get(iid) or {}
    if pick := idea.get("pick"):                    # the record's project is the idea's own
        return _names(idea["project"] or pick[0], iid, pick[1])
    found = names_of_idea(links, iid)
    return found[0] if found else None


# ---- links at creation (SPEC-0730) --------------------------------------------------------------

class LinksIndex:
    """One `Index` for a batch or a roadmap build, made when a check first needs it."""

    def __init__(self, cfg):
        self.cfg, self._index = cfg, None

    def get(self) -> Index:
        if self._index is None:
            self._index = Index(self.cfg, breakdowns=False)
        return self._index


def resolve_epic(index, sid, project, listing=()) -> list:
    """SPEC-0807: the projects whose epic a bare `:EPIC:` `sid` means, for an idea of `project`:
    the epics of that id in `listing` (those whose Breakdown names the idea; several is
    ambiguous), else `project`'s own, else the internal project's, else none."""
    named = list(dict.fromkeys(e.project for e in listing if e.id == sid))
    if named:
        return named
    return next(([p] for p in (project, INTERNAL_PROJECT) if index._is_epic((p, sid))), [])


def _listing_epics(index, task) -> list:
    """The epic specs whose Breakdown names the idea `task` (a heading read outside `index`)."""
    carriers = index.ideas.get(_canon(task.id)) or []
    created = task.properties.get("CREATED")
    head = next((t for t in carriers if t.properties.get("CREATED") == created), None)
    return index._breakdowns_of(head) if head is not None else []


def idea_epic_sources(index, task, epic) -> list:
    """The epic sources of an idea whose `:EPIC:` is, or is about to be, `epic` ("" for none)."""
    listing = _listing_epics(index, task)
    out = [{"value": e.id, "project": e.project, "source": f"breakdown {e.id}"} for e in listing]
    if epic:
        out.append(index._epic_ref(epic, idea_namespace(task), ":EPIC:", idea_rule=True,
                                   listing=listing))
    return out


def spec_epic_sources(index, project, spec_id, path, fm, *, outbound=False) -> list:
    """The epic sources of one spec, its links read from `fm` (the front matter of `path`)."""
    spec = _Spec(project, _canon(spec_id), fm, "", path, outbox=outbound)
    _iid, task, _why = index._spec_idea(spec, index.by_req, index.claimants)
    return index._epic_sources(spec, task)


def epic_fault(index, sources) -> str:
    """What is wrong with `sources`, in words: they disagree, or one names no epic. "" if fine."""
    out = []
    if len({(s["project"], s["value"]) for s in sources}) > 1:
        out.append("conflicting epics (" + ", ".join(
            s["source"] if s["source"].startswith("breakdown ") else f"{s['source']} {s['value']}"
            for s in sources) + ")")
    out += [f"an unknown epic ({s['source']} {s['value']})" for s in sources
            if s["value"] != NONE and not index._is_epic((s["project"], s["value"]))]
    return " and ".join(out)


def naming_epics(index, idea_id, project, *, outbound=False) -> list:
    """SPEC-0738: the ids of the epics of one set (`project`'s specs, or its outbox directory) whose
    Breakdown names `idea_id`, read as the linters read them: by id string, not by which heading
    `_carriers_for` picks. Only epics whose text holds the id are parsed."""
    iid = _canon(idea_id)
    if not _IDEA_RE.match(iid):
        return []
    mention = re.compile(rf"IDEA-0*{int(iid[5:])}\b")
    return sorted(s.id for s in index.specs.values()
                  if s.project == project and s.outbox == outbound and index._is_epic(s.key)
                  and mention.search((s.body or "").upper())
                  and id_key(iid) in breakdown_ideas(s.body))


def breakdown_epic(index, task, project, *, outbound=False) -> str | None:
    """The `parent` for a spec of an idea with no `:EPIC:`: the one epic whose Breakdown names it,
    if that id means the same epic in the spec's `project`. An `outbound` spec resolves it as the
    idea does."""
    epics = _listing_epics(index, task)
    if len(epics) != 1:
        return None
    epic = epics[0]
    if outbound:
        same = index._epic_ref(epic.id, idea_namespace(task), "", idea_rule=True)["project"] \
            == epic.project
    else:
        same = epic.project == project and not epic.outbox
    return epic.id if same else None
