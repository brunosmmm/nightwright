"""SPEC-0701: the order register: what a person asked for, its parts, whether each is live and
who owns it. It reads campaigns, specs and ideas and writes only `<agentic>/orders.json`: it
changes no campaign, gate, hold, cap, wait or priority.

A *node* names one thing an order can hold: `spec:<project>:<id>`, `idea:<id>`,
`branch:<project>:<branch>` (a merge request) or `camp:<campaign id>`. An order keeps the nodes
that joined it (`members`, the first is its root) and every node reached from them (`nodes`)."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from pathlib import Path

import yaml

from .. import specs as SP
from ..rules import INTERNAL_PROJECT, registered_projects
from ..spec_links import link_value, split_ref
from .. import specmeta as SM
from ..specmeta import open_remainders, parse_remainders, sections, split_frontmatter
from . import events as E
from . import gitops as G
from . import project as P
from . import queue as Q
from . import split_parts as SPL
from . import store
from .dashboard import lifecycle as LC

SCHEMA = "nw.orders.v1"
STATUS_SCHEMA = "nw.order.status.v1"
EVALUATE_EVERY_S = 60                   # SPEC-0739
EPIC_OPEN = ("accepted", "in-progress")
EPIC_CLOSED = ("superseded", "rejected")
_DASHBOARD_DIR = "src/nightwright/agentic/dashboard"
_NO_PRODUCT = ("docs/specs/", "docs/reviews/", "docs/LEDGER.md")

log = logging.getLogger("orders")
_spec_cache: dict = {}          # path -> (mtime_ns, size, id, front matter, body)
_git_cache: dict = {}           # (question, root, sha) -> answer; only definite answers


def enabled(cfg) -> bool:
    """`agentic.orders.enabled` (default true). Its neighbour `agentic.orders.file_repeats`
    (default true, SPEC-0742, `repeats.py`) switches the repeated-failure and doubled-stage bugs,
    independently of this one."""
    raw = (cfg.get("agentic") or {}).get("orders")
    return not (isinstance(raw, dict) and raw.get("enabled") is False)


# ---- register ------------------------------------------------------------------------------------

def path(cfg) -> Path:
    return store.agentic_dir(cfg) / "orders.json"


def _lock(cfg):
    store.agentic_dir(cfg).mkdir(parents=True, exist_ok=True)
    return store._flocked(store.agentic_dir(cfg) / "orders.lock")


def load(cfg) -> dict | None:
    """The register, or None before the first refresh. ValueError when it cannot be read: it is
    never silently replaced, since `drop` decisions live only there."""
    try:
        text = path(cfg).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    doc = json.loads(text)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise ValueError(f"{path(cfg)}: not a {SCHEMA} register")
    return doc


def _save(cfg, doc: dict) -> None:
    p = path(cfg)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


# ---- the world an order is computed from ---------------------------------------------------------

def _node(*parts) -> str:
    return ":".join(str(p) for p in parts)


def _spec_node(project, sid) -> str:
    return _node("spec", project, Q._canon_id(sid))


def _idea_node(iid) -> str:
    return _node("idea", Q._canon_id(iid))


def _read_spec(p: Path):
    try:
        st = p.stat()
        hit = _spec_cache.get(p)
        if hit and hit[:2] == (st.st_mtime_ns, st.st_size):
            return hit[2:]
        fm, body = split_frontmatter(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError, RecursionError):
        return None
    if not (isinstance(fm, dict) and fm.get("id")):
        return None
    out = (Q._canon_id(fm["id"]), fm, body)
    _spec_cache[p] = (st.st_mtime_ns, st.st_size, *out)
    return out


class _World:
    """Specs, campaigns and ideas, read once per refresh."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.specs, self.spec_paths, self.roots = {}, {}, {}
        for project in registered_projects(cfg):
            try:
                if project == INTERNAL_PROJECT:
                    specs_dir = SP._specs_dir(cfg)
                else:
                    specs_dir = Path(P.project_config(cfg, project)["_root"]) / "docs" / "specs"
            except (ValueError, OSError):
                continue                                     # not a project the queue serves
            found = self.specs.setdefault(project, {})
            for p in sorted(Path(specs_dir).glob("[0-9]*.md")):
                if p.name.endswith(".contract.md") or not (got := _read_spec(p)):
                    continue
                found[got[0]] = (got[1], got[2])
                self.spec_paths[project, got[0]] = p
        self.by_idea, self.children = {}, {}
        for project, found in self.specs.items():
            for sid, (fm, _) in found.items():
                if idea := link_value(fm, "source_idea"):
                    self.by_idea.setdefault(Q._canon_id(idea), []).append((project, sid))
                if parent := link_value(fm, "parent"):
                    named, epic_id = split_ref(parent)     # SPEC-0807: maybe another repo's
                    self.children.setdefault((named or project, Q._canon_id(epic_id)),
                                             []).append((project, sid))
        self.campaigns = sorted(store.list_campaigns(cfg, include_terminal=True), key=_age_key)
        self.by_spec, self.by_idea_camp, self.by_origin, self.by_node = {}, {}, {}, {}
        for st in self.campaigns:
            if sid := _spec_id(st):
                self.by_spec.setdefault((_project(st), sid), []).append(st)
            if iid := Q._idea_id_of(st):
                self.by_idea_camp.setdefault(Q._canon_id(iid), []).append(st)
            if origin := st.get("split_origin"):
                self.by_origin.setdefault(str(origin), []).append(st)
            self.by_node.setdefault(_own_node(st), []).append(st)
        self._ideas = None
        self.done_commits = {}      # (root, base, folder) -> `_done_commits`, for one refresh
        self.set_aside = set()      # SPEC-0762: the folded or closed ideas this refresh met

    def aside(self, iid) -> tuple[bool, str | None]:
        """`(set aside, node of the work it went into)` of idea `iid`: it was folded or closed. One
        whose `:FOLDED_INTO:` chain comes back to an idea has no target."""
        task = self.ideas().get(iid)
        if task is None:
            return False, None
        target = None
        if not self._folds_in_a_circle(iid):
            end, _ = SPL.folded(self.ideas().get, iid, task)
            into = Q._canon_id((task.properties.get("FOLDED_INTO") or "").strip())
            if end != iid:
                target = _idea_node(end)
            elif into.startswith("SPEC-"):
                target = _spec_node(task.properties.get("PROJECT") or INTERNAL_PROJECT, into)
        if target is None and not SPL.closed(task):
            return False, None
        self.set_aside.add(iid)
        return True, target

    def _folds_in_a_circle(self, iid) -> bool:
        seen = set()
        while (task := self.ideas().get(iid)) is not None:
            if iid in seen:
                return True
            seen.add(iid)
            iid = Q._canon_id((task.properties.get("FOLDED_INTO") or "").strip())
        return False

    def dead_spec(self, project, sid) -> bool:
        """A reserved spec id nobody will build: no file, every campaign abandoned and every idea
        they name set aside."""
        campaigns = self.by_spec.get((project, sid), [])
        if sid in self.specs.get(project, {}) or \
                any(s.get("state") != "ABANDONED" for s in campaigns):
            return False
        ideas = [Q._canon_id(i) for s in campaigns if (i := Q._idea_id_of(s))]
        return bool(ideas) and all([self.aside(i)[0] for i in ideas])

    def ideas(self) -> dict:
        if self._ideas is None:
            self._ideas = {Q._canon_id(t.properties.get("ID") or t.id): t
                           for t in Q._ideas(self.cfg)}
        return self._ideas

    def title(self, iid):
        task = self.ideas().get(iid)
        return task.heading if task is not None else None

    def marked_idea(self, project, markers: set) -> str | None:
        """SPEC-0760: the idea of `project` whose `:REMAINDER:` marker is one of `markers`."""
        return next((iid for iid, t in self.ideas().items()
                     if t.properties.get("REMAINDER") in markers
                     and (t.properties.get("PROJECT") or INTERNAL_PROJECT).casefold()
                     == str(project).casefold()), None)

    def root(self, project):
        if project not in self.roots:
            try:
                self.roots[project] = P.project_root(self.cfg, project)
            except (ValueError, OSError):
                self.roots[project] = None
        return self.roots[project]

    def is_dashboard(self, project) -> bool:
        root = self.root(project)
        return root is not None and (root / _DASHBOARD_DIR).is_dir()


def _project(st: dict) -> str:
    return st.get("project") or INTERNAL_PROJECT


def _age_key(st: dict) -> tuple:
    """Oldest first. `created_at` has whole seconds: in one, a finished campaign sorts first."""
    return (st.get("created_at") or "", st.get("state") not in store.TERMINAL_STATES,
            st.get("id") or "")


def _spec_id(st: dict) -> str | None:
    spec = st.get("spec") if isinstance(st.get("spec"), dict) else {}
    sid = st.get("spec_id") or spec.get("id")
    return Q._canon_id(sid) if sid else None


def _own_node(st: dict) -> str:
    """The most specific node of a campaign."""
    if sid := _spec_id(st):
        return _spec_node(_project(st), sid)
    if iid := Q._idea_id_of(st):
        return _idea_node(iid)
    branch = (st.get("merge") or {}).get("branch")
    if branch:
        return _node("branch", _project(st), branch)
    return _node("camp", st.get("id"))


def _keys(world: _World, st: dict) -> list[str]:
    """What a campaign can be joined by: itself, its spec, idea and split origin."""
    keys = [_own_node(st)]
    if iid := Q._idea_id_of(st):
        keys.append(_idea_node(iid))
    if origin := st.get("split_origin"):
        keys.append(_node("camp", origin))
        keys += [_own_node(o) for o in world.campaigns if o.get("id") == origin]
    keys.append(_node("camp", st.get("id")))
    return list(dict.fromkeys(keys))


# ---- live ----------------------------------------------------------------------------------------

def _cached(key, ask):
    if key not in _git_cache:
        got = ask()
        if got is None:
            return None
        _git_cache[key] = got
    return _git_cache[key]


def _newest(what, root, commit, ask):
    """`ask()` for `commit`, kept in place of the answer for the commit before it."""
    key = what, str(root)
    held = _git_cache.get(key)
    if held is None or held[0] != commit:
        got = ask()
        if got is None:
            return None
        held = _git_cache[key] = commit, got
    return held[1]


def _pr_before(root, close: dict, branch) -> tuple[str, str]:
    """`(before, after)` of a PR's own change. `target_sha` is the base at push time, and others
    may have landed before the merge. A merge commit or squash is read against its first parent;
    a rebase merge keeps the branch's commits, so it starts below the last one of them. A merge
    commit not fetched yet is read from the pushed branch."""
    sha, target = close["merged_sha"], close.get("target_sha")
    own = set()
    if target and branch:
        r = G.git(root, "log", "--format=%s", f"{target}..{branch}", check=False)
        own = set(r.stdout.splitlines()) if r.returncode == 0 else set()
    if not own:
        return f"{sha}^1", sha
    r = G.git(root, "log", "--first-parent", f"-n{len(own)}", "--format=%P%x09%s", sha,
              check=False)
    if r.returncode != 0:
        return target, branch
    count = 0
    for line in r.stdout.splitlines():
        parents, _, subject = line.partition("\t")
        if len(parents.split()) != 1 or subject not in own:
            break
        count += 1
    return f"{sha}~{max(count, 1)}", sha


def _merged_paths(root, close: dict, branch=None) -> list[str] | None:
    """What a merge brought to the base; None when git cannot say. A local merge is fast-forward
    only, so the merged commit's first parent is just the branch's previous commit: the range
    starts at `target_sha`, the base it fast-forwarded from. A PR merge is `_pr_before`'s."""
    sha = close["merged_sha"]
    pr = close.get("mode") in ("pr", "draft-pr")
    target = close.get("target_sha")

    def ask():
        before, after = (_pr_before(root, close, branch) if pr
                         else (target or f"{sha}^1", sha))
        r = G.git(root, "diff", "--name-only", "--no-renames", before, after, check=False)
        return r.stdout.splitlines() if r.returncode == 0 else None
    return None if root is None else _cached(("paths", str(root), target, sha, pr), ask)


def _commit_time(root, sha):
    def ask():
        r = G.git(root, "show", "-s", "--format=%cI", sha, check=False)
        return r.stdout.strip() or None if r.returncode == 0 else None
    return None if root is None else _cached(("time", str(root), sha), ask)


def _contains(root, sha, code) -> bool:
    """`sha` is `code` or before it. The commits of the newest `code` are listed once (SPEC-0764)."""
    def ask():
        r = G.git(root, "rev-list", code, check=False)
        return frozenset(r.stdout.split()) if r.returncode == 0 else None
    known = _newest("commits", root, code, ask)
    return bool(known and sha in known) or G.is_ancestor(root, sha, code)


def _done_commits(root, base, folder) -> dict:
    """`{path: (sha, time)}` of the newest commit on `base` that brought `status: done` to each spec
    in `folder`: one look at the history for all of them, repeated when `base` moves (SPEC-0764)."""
    tip = G.git(root, "rev-parse", "--verify", "-q", base, check=False).stdout.strip()
    if not tip:
        return {}

    def ask():
        r = G.git(root, "-c", "core.quotePath=false", "log", "--first-parent",
                  "--diff-merges=first-parent", "--no-renames", "--name-only", "--format=%x00%H %cI",
                  "-G", "^status: *done", tip, "--", folder, check=False)
        if r.returncode != 0:
            return None
        found = {}
        for entry in r.stdout.split("\0")[1:]:
            head, *paths = [line for line in entry.splitlines() if line]
            for path in paths:
                found.setdefault(path, tuple(head.split()))
        return found
    return _newest(f"done:{folder}", root, tip, ask) or {}


def _done_commit(world: _World, project, sid) -> tuple[str, str] | None:
    """`(sha, time)` of the commit that brought the spec's `status: done` to the base branch."""
    root, spec = world.root(project), world.spec_paths.get((project, sid))
    if root is None or spec is None:
        return None
    try:
        rel = spec.resolve().relative_to(root).as_posix()
        conf = P.project_config(world.cfg, project)
    except (ValueError, OSError):
        return None
    base = (conf.get("merge") or {}).get("base") or conf.get("base") or "main"
    folder = str(Path(rel).parent)
    key = str(root), base, folder
    if key not in world.done_commits:
        world.done_commits[key] = _done_commits(root, base, folder)
    return world.done_commits[key].get(rel)


def _after(a, b) -> bool:
    """ISO time `a` is later than `b`; False when either is missing or unreadable."""
    try:
        return dt.datetime.fromisoformat(str(a)).astimezone() > \
            dt.datetime.fromisoformat(str(b)).astimezone()
    except (ValueError, TypeError):
        return False


def _branch(st: dict) -> str | None:
    return (st.get("repo") or {}).get("branch")


def _close_time(cfg, st: dict):
    """When the campaign's `close` event was written: a local merge records no `merged_at`."""
    events = store.read_ledger(cfg, st["id"], types=["close"])
    return events[-1].get("ts") if events else None


def _served(world: _World, project, st: dict, sid=None) -> bool:
    """Whether the merge of campaign `st` ({} when none is known) is live. Only the dashboard's
    project needs the running server."""
    if not world.is_dashboard(project):
        return True
    close = st.get("close") or {}
    root, sha = world.root(project), close.get("merged_sha")
    if sha:
        changed = _merged_paths(root, close, _branch(st))
        if changed is not None and not any(p.startswith("src/") for p in changed):
            return True
    rec = LC.read_server_record(world.cfg)
    if not LC.record_live(rec):
        return False
    if sha and rec.get("code_sha"):
        return _contains(root, sha, rec["code_sha"])
    if sha:
        merged_at = close.get("merged_at") or _close_time(world.cfg, st) or _commit_time(root, sha)
    else:
        done, code = _done_commit(world, project, sid), rec.get("code_sha")
        if done and code:
            # SPEC-0763: the server restarts only for code, so it serves a spec closed later too
            # when no code came in between
            if _contains(root, done[0], code):
                return True
            changed = _merged_paths(root, {"merged_sha": done[0], "target_sha": code})
            return changed is not None and not any(p.startswith("src/") for p in changed)
        merged_at = done[1] if done else None
    return _after(rec.get("started_at"), merged_at)


# ---- parts ---------------------------------------------------------------------------------------

def _abandoned_by(cfg, cid) -> str | None:
    for ev in reversed(store.read_ledger(cfg, cid)):
        if ev.get("type") == "close" and ev.get("mode") == "abandoned":
            return ev.get("by")
    return None


def _merged_product(world: _World, st: dict) -> bool:
    """A `MERGED` campaign with a merged commit that changed more than specs."""
    close = st.get("close") or {}
    if st.get("state") != "MERGED" or not close.get("merged_sha"):
        return False
    if st.get("kind") == "merge":                            # the request itself was the order
        return True
    changed = _merged_paths(world.root(_project(st)), close, _branch(st))
    return not changed or any(not p.startswith(_NO_PRODUCT) for p in changed)


def _part(world: _World, node: str, campaigns: list, *, project=None, spec=None, idea=None,
          title=None) -> dict:
    """One part and its state. `campaigns` are oldest first."""
    live = [s for s in campaigns if s.get("state") != "ABANDONED"]
    camp = live[-1] if live else None
    if camp is not None and camp.get("state") == "MERGED" and not _merged_product(world, camp):
        camp = None                                          # spec written or reviewed only
    name = title if node.startswith("unfiled:") else node.split(":", 1)[1]
    part = {"id": spec or idea or name, "node": node, "project": project,
            "spec": spec, "idea": idea, "title": title,
            "campaign": camp.get("id") if camp else None, "abandoned_by": None}
    if campaigns and not live:
        part["abandoned_by"] = _abandoned_by(world.cfg, campaigns[-1]["id"])
    fm = world.specs.get(project, {}).get(spec, ({}, ""))[0]
    if str(fm.get("status") or "") == "done":
        merged = [s for s in campaigns if _merged_product(world, s)]
        served = _served(world, project, merged[-1] if merged else {}, spec)
        part["state"] = "live" if served else "merged"
    elif camp is None:
        part["state"] = "not_queued" if spec or idea or campaigns else "unfiled"
    elif camp.get("state") == "MERGED":
        served = _served(world, _project(camp), camp)
        part["state"] = "live" if served else "merged"
    else:
        state = camp.get("state")
        part["state"] = ("queued" if state in ("QUEUED", "WAITING")
                         else "parked" if state == "PARKED" else "active")
    return part


def _breakdown(body: str):
    """`(node kind, ref, line)` of each unticked *Breakdown / sub-specs* line."""
    text = sections(body).get("Breakdown / sub-specs", "")
    for line in SP._merge_wrapped_lines(text):
        head = line.strip()
        if not head.startswith("- [ ]"):
            continue
        item = head[len("- [ ]"):].strip()
        if item.startswith(("dropped:", "deferred:")):
            continue
        if iid := SP.parse_breakdown_existing(item):
            yield "idea", iid, item
            continue
        ref = re.search(r"\b(SPEC-\d{4}|IDEA-\d+)\b", item.split(" — ")[0])
        if ref:
            yield ref[1].split("-")[0].lower(), ref[1], item
        else:
            yield "unfiled", None, item


def _expand(world: _World, members: list, lines: dict | None = None) \
        -> tuple[list[dict], list[str]]:
    """`(parts, nodes)` reached from `members`. SPEC-0760: `lines` collects the unfiled lines
    met, for `nw order file`; a line whose idea is filed is that idea."""
    todo, nodes, parts, unfiled = list(members), {}, {}, {}
    joins = {}                              # join an order by these; they are not expanded

    def add_unfiled(project, sid, title, entry=None, siblings=(), breakdown=False):
        key = " ".join(title.split()).casefold()
        node = _node("unfiled", project, sid, key)
        fm = world.specs.get(project, {}).get(sid, ({}, ""))[0]
        where = entry and SM.remainder_notes(entry)["project"] or project
        iid = world.marked_idea(where, {f"{s} {key}"
                                        for s in (sid, *SM._id_list(fm.get("supersedes")))})
        if lines is not None:
            lines[node] = {"key": key, "title": title, "project": project, "spec": sid,
                           "entry": entry, "entries": list(siblings), "idea": iid,
                           "breakdown": breakdown}
        if iid:
            todo.append(_idea_node(iid))
        else:
            unfiled[key] = _part(world, node, [], project=project, title=title)

    while todo:
        node = todo.pop(0)
        if node in nodes:
            continue
        nodes[node] = None
        kind, _, rest = node.partition(":")
        if kind == "spec":
            project, sid = rest.split(":", 1)
            found = world.specs.get(project, {})
            fm, body = found.get(sid, ({}, ""))
            status = str(fm.get("status") or "")
            campaigns = world.by_spec.get((project, sid), [])
            if idea := link_value(fm, "source_idea"):
                joins[_idea_node(idea)] = None
            splits = [s for s in campaigns
                      if s.get("kind") == "split" and s.get("state") == "MERGED"]
            for st in campaigns:
                todo += [_own_node(c) for c in world.by_origin.get(str(st.get("id")), [])]
            if world.dead_spec(project, sid):
                todo += [_idea_node(i) for s in campaigns if (i := Q._idea_id_of(s))]
                continue
            for st in splits:
                todo += [_spec_node(project, p["spec_id"])
                         for p in (st.get("split") or {}).get("parts") or [] if p.get("spec_id")]
            epic = str(fm.get("kind") or "") == "epic"
            entries, problems = parse_remainders(body or "")
            todo += [_spec_node(project, e["ref"]) if e["kind"] == "spec" else _idea_node(e["ref"])
                     for e in entries if e["kind"] in ("spec", "idea")]
            if epic or entries or problems:
                for owner, line in open_remainders(sid, found):
                    got, _ = parse_remainders(f"## Split remainders\n\n{line}\n")
                    if not got:
                        add_unfiled(project, owner, line.lstrip("- "))
                    elif got[0]["kind"] == "unfiled":
                        section = parse_remainders(found.get(owner, ({}, ""))[1] or "")[0]
                        add_unfiled(project, owner, got[0]["title"], got[0], section)
            if epic:
                todo += [_spec_node(*c) for c in world.children.get((project, sid), [])]
                items = list(_breakdown(body))
                plain = [{"kind": "unfiled", "ref": None, "title": item, "scope": item}
                         for what, _, item in items if what == "unfiled"]
                for what, ref, item in items:
                    if what == "idea":
                        todo.append(_idea_node(ref))
                    elif what == "spec":
                        todo.append(_spec_node(project, ref))
                    else:
                        entry = next(e for e in plain if e["title"] == item)
                        add_unfiled(project, sid, item, entry, plain, breakdown=True)
            elif status == "superseded":
                todo += [_spec_node(project, s) for s, (f, _) in found.items()
                         if sid in _ids(f.get("supersedes"))]
                todo += [_spec_node(project, s) for s in _ids(fm.get("superseded_by"))]
            elif status != "rejected" and not splits:
                iid = link_value(fm, "source_idea")
                pool = list(campaigns)
                # with none of its own, the spec is judged by the idea's spec-less campaign
                if iid and not any(s.get("state") != "ABANDONED" for s in pool):
                    pool += [s for s in world.by_idea_camp.get(Q._canon_id(iid), [])
                             if not _spec_id(s)]
                    pool.sort(key=_age_key)
                parts[node] = _part(world, node, pool, project=project, spec=sid,
                                    idea=Q._canon_id(iid) if iid else None,
                                    title=fm.get("title") and str(fm["title"]))
        elif kind == "idea":
            aside, target = world.aside(rest)
            if target:
                todo.append(target)
            campaigns = world.by_idea_camp.get(rest, [])
            specs = list(world.by_idea.get(rest, []))
            specs += [(_project(s), _spec_id(s)) for s in campaigns if _spec_id(s)]
            # a set-aside idea keeps its own parts only for work that runs, landed or is written
            work = not aside or rest in world.by_idea or any(
                s.get("state") not in store.TERMINAL_STATES or _merged_product(world, s)
                for s in campaigns)
            left_out = [s for s in specs if not work or world.dead_spec(*s)]
            specs = [s for s in specs if s not in left_out]
            joins.update((_spec_node(p, s), None) for p, s in left_out)
            if aside or not specs:          # split children stay, whatever is left out
                for st in campaigns + [c for s in left_out for c in world.by_spec.get(s, [])]:
                    todo += [_own_node(c) for c in world.by_origin.get(str(st.get("id")), [])]
            if specs:
                todo += [_spec_node(p, s) for p, s in specs]
                continue
            if not work:
                continue
            project = _project(campaigns[-1]) if campaigns else None
            parts[node] = _part(world, node, campaigns, project=project, idea=rest,
                                title=world.title(rest))
        else:                                                # a merge request or a lone campaign
            campaigns = world.by_node.get(node, [])
            if kind == "camp" and not campaigns:             # a split origin: only a join key
                continue
            project = _project(campaigns[-1]) if campaigns else None
            parts[node] = _part(world, node, campaigns, project=project,
                                title=Q.campaign_label(campaigns[-1]) if campaigns else None)
    return list(parts.values()) + list(unfiled.values()), list({**nodes, **joins})


def _ids(value) -> list[str]:
    values = value if isinstance(value, (list, tuple)) else [value]
    return [Q._canon_id(v) for v in values if v]


# ---- orders --------------------------------------------------------------------------------------

def _is_open(order: dict) -> bool:
    return not order.get("live_at") and not order.get("dropped")


def _order(ref, project, source, members, now, why) -> dict:
    return {"ref": ref, "project": project, "source": source, "opened_at": now, "why": why,
            "live_at": None, "dropped": None, "members": list(members), "nodes": list(members),
            "parts": [], "seen": []}


def _recompute(world: _World, order: dict) -> None:
    order["parts"], order["nodes"] = _expand(world, order["members"])


def _is_live(order: dict) -> bool:
    return bool(order["parts"]) and all(p["state"] == "live" for p in order["parts"])


def _close_empty(world: _World, order: dict, now) -> None:
    """SPEC-0762: an order with no part left because its ideas were folded or closed is closed; an
    epic's is not."""
    if not _is_open(order) or order["source"] == "epic" or order["parts"]:
        return
    for node in order["nodes"]:
        kind, _, iid = node.partition(":")
        if kind == "idea" and iid in world.set_aside:
            order["dropped"] = {"by": "queue", "at": now,
                                "why": f"no part left: {iid} folded or closed"}
            return


def _find(orders: list, keys) -> dict | None:
    """The order holding any of `keys`: an open one before a closed one, an epic's first."""
    hits = [o for o in orders if set(o["nodes"]) & set(keys)]
    hits.sort(key=lambda o: (not _is_open(o), o["source"] != "epic"))
    return hits[0] if hits else None


def _join(world: _World, order: dict, keys: list) -> None:
    # an idea the order knows only as a way to join is not expanded: joining it makes it a member
    new = [k for k in keys if k not in order["members"]
           and (k.startswith("idea:") or k not in order["nodes"])]
    if new:
        order["members"] += new
        _recompute(world, order)


def _reopen(world: _World, order: dict) -> None:
    order["live_at"] = order["dropped"] = None
    _recompute(world, order)        # a closed order keeps the parts it had when it closed


def _campaign_order(world: _World, st: dict, now) -> dict:
    iid, sid = Q._idea_id_of(st), _spec_id(st)
    ref = Q._canon_id(iid) if iid else sid or st["id"]
    keys = _keys(world, st)
    # a split origin is only a way to join: a new order holds the campaign's own work
    members = [k for k in keys if k == _own_node(st) or k == (_idea_node(iid) if iid else None)]
    if iid:
        members.sort(key=lambda k: not k.startswith("idea:"))
    order = _order(ref, _project(st), "for_human", members, now,
                   (st.get("ordered") or {}).get("why"))
    _recompute(world, order)
    return order


def _open_epics(world: _World, doc: dict, now) -> None:
    for project, found in world.specs.items():
        for sid, (fm, _) in found.items():
            if str(fm.get("kind") or "") != "epic":
                continue
            node, status = _spec_node(project, sid), str(fm.get("status") or "")
            held = [o for o in doc["orders"] if o["source"] == "epic" and o["ref"] == sid
                    and o["project"] == project]
            if status in EPIC_CLOSED:
                for o in held:
                    if _is_open(o):
                        o["dropped"] = {"by": "queue", "at": now, "why": f"epic {status}"}
            elif status in EPIC_OPEN and not held:
                order = _order(sid, project, "epic", [node], now, "accepted epic")
                _recompute(world, order)
                if not _is_live(order):
                    taken = [o for o in doc["orders"] if node in o["members"]]
                    if not taken:
                        doc["orders"].append(order)
                    elif taken[0]["source"] != "epic":       # a manual add of the epic itself
                        taken[0].update(ref=sid, source="epic")


def _open_campaigns(world: _World, doc: dict, now, first: bool) -> None:
    for st in world.campaigns:
        rec = st.get("ordered")
        if not isinstance(rec, dict):
            continue
        stamp = str(rec.get("at"))
        if stamp in doc["ignored"]:
            continue
        keys = _keys(world, st)
        order = _find(doc["orders"], keys)
        if order is None:
            order = _campaign_order(world, st, now)
            if first and _is_live(order):
                doc["ignored"].append(stamp)
                continue
            doc["orders"].append(order)
        elif _is_open(order):
            _join(world, order, [k for k in keys if not k.startswith("camp:")])
        elif stamp not in order["seen"]:                     # a new command on a closed order
            _reopen(world, order)
            _join(world, order, [k for k in keys if not k.startswith("camp:")])
        if stamp not in order["seen"]:
            order["seen"].append(stamp)


def part_keys(parts: list) -> list[str]:
    """SPEC-0739: what a part's lateness state is kept under, in `parts` order: its idea, else
    spec, else node. Parts that share an idea are keyed by spec, else node."""
    ideas = [p["idea"] for p in parts]
    return [p["idea"] if p["idea"] and ideas.count(p["idea"]) == 1
            else p["spec"] or p["node"] for p in parts]


def adopt_part_state(state: dict, parts: list, keys: list) -> None:
    """When parts come to share an idea, the lowest spec id takes over what the idea had."""
    for idea in {p["idea"] for p in parts if p["idea"]} & set(state):
        sharing = sorted((p["spec"] or "~", k) for p, k in zip(parts, keys) if p["idea"] == idea)
        if len(sharing) > 1:
            state.setdefault(sharing[0][1], state.pop(idea))


def _fold(world: _World, doc: dict) -> None:
    """An open order whose root became a part of an open epic order moves into it."""
    for order in [o for o in doc["orders"] if o["source"] != "epic" and _is_open(o)]:
        for epic in doc["orders"]:
            if (epic["source"] == "epic" and _is_open(epic)
                    and order["members"][0] in epic["nodes"]):
                _join(world, epic, order["members"])
                epic["seen"] += [s for s in order["seen"] if s not in epic["seen"]]
                if state := order.get("late_state"):
                    for key, rec in state.items():
                        epic.setdefault("late_state", {}).setdefault(key, rec)
                if order.get("late_told"):                  # SPEC-0760: one line per episode
                    epic.setdefault("late_told", order["late_told"])
                doc["orders"].remove(order)
                break


def _refresh(cfg, now) -> tuple[_World, dict]:
    """Under the register lock. Returns the world it read and the saved register."""
    doc = load(cfg)
    first = doc is None
    doc = doc or {"schema": SCHEMA, "installed_at": now, "ignored": [], "orders": []}
    world = _World(cfg)
    for order in doc["orders"]:
        if _is_open(order):
            _recompute(world, order)
    _open_epics(world, doc, now)
    _open_campaigns(world, doc, now, first)
    _fold(world, doc)
    for order in doc["orders"]:
        _close_empty(world, order, now)
        if _is_open(order) and _is_live(order):
            order["live_at"] = now
    _save(cfg, doc)
    return world, doc


def refresh(cfg, now=None) -> dict | None:
    """Open orders, recompute the parts of the open ones and close the live ones. None, and
    nothing written, when tracking is off."""
    if not enabled(cfg):
        return None
    with _lock(cfg), Q.read_once(reuse_parsed=True):
        return _refresh(cfg, now or store.now_iso())[1]


def raise_due(cfg, now=None) -> list[dict]:
    """SPEC-0739: refresh, judge how late every open order's parts are, append the events and
    return them. Nothing when tracking is off or the last evaluation is under 60 s old;
    `EventsLocked` when the events lock stays held, and then nothing is recorded. It takes
    the orders lock, then the events lock: never call it under the events lock."""
    return _raise_due(cfg, now) or []


def _raise_due(cfg, now=None) -> list[dict] | None:
    """`raise_due`; None when it did not refresh."""
    if not enabled(cfg):
        return None
    from . import order_actions as OA
    from . import order_late as OL
    now = store.now_iso(now) if isinstance(now, dt.datetime) else now or store.now_iso()
    at = dt.datetime.fromisoformat(now).astimezone()
    due: list = []
    recorded: list = []

    def emit(type_, data, records=(), **envelope):
        due.append((type_, {"data": data, "by": "queue", **envelope}))
        recorded.append(records)

    with _lock(cfg), Q.read_once(reuse_parsed=True):
        last = (load(cfg) or {}).get("evaluated_at")
        if last:
            age = (at - dt.datetime.fromisoformat(last).astimezone()).total_seconds()
            if 0 <= age < EVALUATE_EVERY_S:
                return None
        world, doc = _refresh(cfg, now)
        OL.evaluate(cfg, world, doc, at, emit)
        # before the save, and all or none: with the events lock held nothing is recorded, so the
        # next look raises them
        out = E.append_all(cfg, due)
        for event, records in zip(out, recorded):
            for record in records:
                record["event"] = event["id"]
        lines = OA.due_lines(doc, out, at)          # SPEC-0760: its flags are saved with it
        doc["evaluated_at"] = now
        _save(cfg, doc)
    OA.send_lines(cfg, lines)                       # outside the orders lock; at most once
    return out


def tick(cfg) -> None:
    """`raise_due`, which refreshes, or else `refresh`, for the runner: a failure is logged and never
    breaks the tick."""
    try:
        if _raise_due(cfg) is None:
            refresh(cfg)
    except (Exception, SystemExit):                          # noqa: BLE001
        log.exception("order refresh failed")


# ---- commands ------------------------------------------------------------------------------------

def _resolve_ref(world: _World, ref: str, project=None) -> tuple[list, str, str]:
    """`(keys, ref, project)` of an idea, spec or campaign id: the keys are what it can be joined
    by, its own node first."""
    cid = ref.strip()
    for st in world.campaigns:
        if st.get("id") == cid:
            iid = Q._idea_id_of(st)
            own = _own_node(st)
            keys = [own] + [k for k in _keys(world, st) if k != own and not k.startswith("camp:")]
            return keys, Q._canon_id(iid) if iid else _spec_id(st) or cid, _project(st)
    rid = Q._canon_id(cid)
    if rid in world.ideas() or rid in world.by_idea:
        task = world.ideas().get(rid)
        owner = task.properties.get("PROJECT") if task is not None else None
        return [_idea_node(rid)], rid, project or owner or INTERNAL_PROJECT
    hits = [p for p, found in world.specs.items() if rid in found and project in (None, p)]
    if len(hits) > 1:
        raise ValueError(f"{rid} exists in {', '.join(hits)}; pass --project")
    if not hits:
        raise ValueError(f"no idea, spec or campaign {cid!r}")
    idea = link_value(world.specs[hits[0]][rid][0], "source_idea")
    return [_spec_node(hits[0], rid)] + ([_idea_node(idea)] if idea else []), rid, hits[0]


def _off() -> ValueError:
    return ValueError("order tracking is off (agentic.orders.enabled: false)")


def add(cfg, ref, why, *, project=None, now=None) -> dict:
    """Open an order for `ref`, join the open one that holds it, or reopen a closed one."""
    if not enabled(cfg):
        raise _off()
    now = now or store.now_iso()
    with _lock(cfg), Q.read_once(reuse_parsed=True):
        world, doc = _refresh(cfg, now)
        keys, rid, where = _resolve_ref(world, ref, project)
        node = keys[0]
        order = _find(doc["orders"], keys)
        action = "opened"
        if order is not None:
            action = "joined" if _is_open(order) else "reopened"
            if action == "reopened":
                _reopen(world, order)
            _join(world, order, keys)
        else:
            order = _order(rid, where, "manual", [node], now, why)
            _recompute(world, order)
            if str(world.specs.get(where, {}).get(rid, ({},))[0].get("kind") or "") == "epic":
                order["source"] = "epic"
            doc["orders"].append(order)
        order["confirmed"], order["unconfirmed"] = True, False   # SPEC-0739
        _close_empty(world, order, now)
        if _is_live(order):
            order["live_at"] = now
        _save(cfg, doc)
    return {"action": action, "order": order}


def _matching(doc: dict, ref: str, project=None) -> list[dict]:
    """Orders named `ref`, else the orders holding it; open ones when any is open."""
    rid = Q._canon_id(ref)
    orders = [o for o in doc["orders"] if project in (None, o["project"])]
    hits = [o for o in orders if o["ref"] == rid] or [
        o for o in orders
        if any(rid in (p["id"], p["spec"], p["idea"], p["campaign"]) for p in o["parts"])
        or any(n.split(":")[-1] == rid for n in o["nodes"])]
    return [o for o in hits if _is_open(o)] or hits


def drop(cfg, ref, why, *, by="human", project=None, now=None) -> dict:
    """Close an order the human no longer wants. A part's id is refused, naming its order: a
    dropped order is not reopened automatically."""
    if not enabled(cfg):
        raise _off()
    now = now or store.now_iso()
    with _lock(cfg), Q.read_once(reuse_parsed=True):
        _, doc = _refresh(cfg, now)
        hits = [o for o in _matching(doc, ref, project) if _is_open(o)]
        if not hits:
            raise ValueError(f"no open order {ref!r}")
        if len(hits) > 1:
            raise ValueError(f"{ref} names {len(hits)} orders; pass --project or the order's ref")
        if hits[0]["ref"] != Q._canon_id(ref):
            raise ValueError(f"{ref} is a part of order {hits[0]['ref']}; to drop the whole order: "
                             f"nw order drop {hits[0]['ref']}")
        hits[0]["dropped"] = {"by": by, "at": now, "why": why}
        _save(cfg, doc)
    return hits[0]


def owner(cfg, project) -> str:
    """The project's armed steward, else the conductor; computed when read."""
    steward = f"steward:{project}"
    if E.reader_holder(cfg, f"mailbox:{steward}") is not None:
        return steward
    return "conductor"


def _late_view(rec: dict) -> dict | None:
    """A part's `late` with the event, last action and `owns_until` of its lateness
    (SPEC-0760)."""
    from . import order_late as OL
    late = rec.get("late")
    if not late:
        return late
    record = OL.record_of(rec, OL._key(late["reason"], late["subject"])) or {}
    last = (record.get("actions") or [None])[-1]
    return {**late, "event": record.get("event"),
            "action": last and {k: last[k] for k in ("action", "by", "at")},
            "owns_until": record.get("owns_until")}


def status(cfg, ref=None, *, project=None, now=None) -> dict:
    """The `nw.order.status.v1` document: the open orders, or those `ref` finds."""
    on = enabled(cfg)
    now = now or store.now_iso()
    doc = (refresh(cfg, now) if on else load(cfg)) or {"orders": []}
    if ref:
        orders = _matching(doc, ref, project)
        if not orders:
            raise ValueError(f"no order holds {ref!r}")
    else:
        orders = [o for o in doc["orders"] if _is_open(o) and project in (None, o["project"])]
    rows = []
    for o in orders:
        age = (dt.datetime.fromisoformat(now) - dt.datetime.fromisoformat(o["opened_at"]))
        state, keys = dict(o.get("late_state") or {}), part_keys(o["parts"])
        adopt_part_state(state, o["parts"], keys)
        parts = []
        for key, p in zip(keys, o["parts"]):
            rec = state.get(key) or {}
            parts.append({**{k: v for k, v in p.items() if k != "node"},
                          "late": None if p["state"] == "live" or o["live_at"] or o["dropped"]
                          else _late_view(rec),
                          "first_forecast": rec.get("first_forecast")})
        rows.append({**{k: o[k] for k in ("ref", "project", "source", "opened_at", "why",
                                          "live_at", "dropped")},
                     "owner": owner(cfg, o["project"]), "age_s": max(0, int(age.total_seconds())),
                     "unconfirmed": bool(o.get("unconfirmed")), "parts": parts})
    return {"schema": STATUS_SCHEMA, "tracking": on, "orders": rows}
