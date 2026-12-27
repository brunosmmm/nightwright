"""Read-only org-mode task model (SPEC-0005). Parses the files/dirs/globs in
`cfg["org_files"]` into a flat list of normalized `Task`s via `orgparse`, honoring per-file
`#+TODO` keyword sets (with `org_todo_keywords` as the fallback for files that declare none),
grouped tags, priorities, `:PROPERTIES:`, and SCHEDULED/DEADLINE/CLOSED. The JIRA `topic_key`
links a task to `nw`'s tracked time; it comes from the headline (via topics.KEY_RE) unless a
`:TOPIC:`/`:JIRA:`/`:REPO:` property overrides it. Nothing here writes org files; the only thing
written is the per-file task cache under `cfg["cache_dir"]` (SPEC-0652)."""
import datetime as dt
import functools
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from bisect import bisect_right
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field, fields, replace
from glob import glob
from pathlib import Path

import orgparse
from orgparse import date as _orgdate
from orgparse import node as _orgnode
from orgparse.node import OrgEnv, parse_comment

from .spec_links import link_value
from . import fileindex, topics
from .topics import KEY_RE

# Property names that override the headline-derived topic key, in precedence order.
_TOPIC_PROPS = ("TOPIC", "JIRA", "REPO")
_EMACSD = os.path.expanduser("~/.emacs.d")

# Org tags allow letters, numbers, `_`, `@`, and `-` (Emacs). orgparse's RE_HEADING_TAGS is
# historically `[\w@:]+` only — hyphenated tags like :session-triage: stay stuck in the
# heading (SPEC-0038). Re-parse with a hyphen-aware cookie at the end of the headline.
def _split_tag_cookie(heading: str, extra: str = ""):
    r"""(text, tag string) exactly as the pattern `(.*?)\s*:([\w@:]+):\s*$` (plus `extra` tag
    characters) splits a one-line heading, or None on no match. In linear time: the pattern
    itself backtracks quadratically, several ms for each long heading."""
    t = heading.rstrip()
    if not t.endswith(":"):
        return None
    chars = "_@:" + extra
    i = len(t)
    while i and (t[i - 1].isalnum() or t[i - 1] in chars):
        i -= 1
    c = t.find(":", i)
    if c < 0 or len(t) - c < 3:
        return None
    return t[:c].rstrip(), t[c + 1:-1]


def _speed_up_orgparse() -> None:
    """Three orgparse hot spots on large files, each with the same answers (SPEC-0687)."""
    if getattr(_orgnode, "_nw_fast", False):
        return
    _orgnode._nw_fast = True
    stamps = getattr(getattr(_orgdate.OrgDate, "list_from_str", None), "__func__", None)

    def parse_heading_tags(heading):
        hit = _split_tag_cookie(heading)
        return (heading, []) if hit is None else (hit[0], hit[1].split(":"))

    def list_from_str(cls, string):
        if "<" not in string and "[" not in string:     # every timestamp opens with one
            return []
        return stamps(cls, string)

    def _find_parent(self):
        # orgparse walks back over every earlier node on each call (quadratic per file).
        nodes = self.env._nodes
        hit = getattr(self.env, "_nw_parents", None)
        if hit is None or hit[0] is not nodes:
            parents, stack = [], []
            for node in nodes:
                while stack and stack[-1].level >= node.level:
                    stack.pop()
                parents.append(stack[-1] if stack else None)
                stack.append(node)
            hit = self.env._nw_parents = (nodes, parents)
        return hit[1][self._index]

    # each only where orgparse still has it (SPEC-0696)
    if hasattr(_orgnode, "parse_heading_tags"):
        _orgnode.parse_heading_tags = parse_heading_tags
    if stamps is not None:
        _orgdate.OrgDate.list_from_str = classmethod(list_from_str)
    if hasattr(_orgnode.OrgBaseNode, "_find_parent"):
        _orgnode.OrgBaseNode._find_parent = _find_parent


_speed_up_orgparse()


_HEADING_RE = re.compile(r"^\*+ ")
_TODO_COMMENTS = frozenset({"TODO", "SEQ_TODO", "TYP_TODO"})

# The disk cache stores a file's tasks only when it was this old when read, so two writes within
# one timestamp tick cannot leave a stale entry (SPEC-0652).
_CACHE_MIN_AGE_NS = 100_000_000
CACHE_DIR_ENV = "NW_ORG_CACHE_DIR"


def _source_hash():
    """Hash of the sources that shape a `Task`, or None when they cannot be read. Taken at import
    so a long-running process never stamps old-parser results with newer sources."""
    try:
        return hashlib.sha256(Path(__file__).read_bytes()
                              + Path(topics.__file__).read_bytes()).hexdigest()
    except OSError:
        return None


_SOURCE_HASH = _source_hash()


@functools.lru_cache(maxsize=None)
def _parser_stamp():
    if _SOURCE_HASH is None:
        return None
    version = fileindex.dist_version("orgparse")
    return f"{_SOURCE_HASH} orgparse {version}" if version else None


@dataclass(frozen=True)
class Task:
    id: str
    heading: str
    state: str | None
    is_done: bool
    tags: frozenset
    priority: str | None
    properties: dict = field(default_factory=dict)
    scheduled: dt.date | None = None
    deadline: dt.date | None = None
    closed: dt.date | None = None
    level: int = 1
    project: str = ""
    file: str = ""
    line: int = 0
    topic_key: str | None = None
    is_idea: bool = False
    epic: str | None = None
    # (start, end) pairs from the headline's :LOGBOOK: CLOCK: entries (SPEC-0061); end is None
    # for a still-open clock. Never touch orgparse's own `.duration` on an open entry — it
    # raises (None - datetime). Compute end - start yourself when end is not None.
    clock: tuple = ()


def _split_keywords(keywords):
    """Split an org-style keyword list (`["TODO", "|", "DONE"]`) into (todos, dones).
    Everything before a `"|"` is active; everything after is done. No `"|"` ⇒ all active."""
    if "|" in keywords:
        i = keywords.index("|")
        return list(keywords[:i]), list(keywords[i + 1:])
    return list(keywords), []


def _own_org_files(cfg):
    """The files nightwright itself rewrites (by atomic rename): the ideas, capture and ideas-archive
    files, those that exist."""
    paths = [cfg.get("org_ideas_file"), cfg.get("org_capture_file"),
             cfg.get("org_ideas_archive_file")]
    if cfg.get("org_ideas_file") and not cfg.get("org_ideas_archive_file"):
        paths.append(os.path.join(os.path.dirname(os.path.expanduser(cfg["org_ideas_file"])),
                                  "ideas-archive.org"))
    return [q for q in (os.path.expanduser(str(x)) for x in paths if x) if os.path.isfile(q)]


_LISTING = threading.local()


@contextmanager
def one_listing():
    """For one read-only view on this thread, expand the org paths once (SPEC-0724). Each file
    is still stat'ed and read as before."""
    outer = getattr(_LISTING, "memo", None)
    _LISTING.memo = {} if outer is None else outer
    try:
        yield
    finally:
        _LISTING.memo = outer


def _iter_org_paths(cfg):
    """`_expand_org_paths`, once per `org_files` inside `one_listing`."""
    memo = getattr(_LISTING, "memo", None)
    if memo is None:
        return _expand_org_paths(cfg)
    key = tuple(str(e) for e in cfg.get("org_files", []) or [])
    if key not in memo:
        memo[key] = _expand_org_paths(cfg)
    return list(memo[key])


def _expand_org_paths(cfg):
    """Expand cfg['org_files'] (files / dirs / globs) into a de-duped, stable list of .org
    paths. Dirs expand to **/*.org; anything under ~/.emacs.d is skipped.

    A directory scan racing an atomic rename in that directory can miss the renamed file (seen
    on btrfs: ~2% of scans while another process rewrites `ideas.org`), so nightwright's own files under
    a configured directory are added by name, never left to the scan."""
    seen = {}
    own = _own_org_files(cfg)
    for entry in cfg.get("org_files", []) or []:
        p = os.path.expanduser(str(entry))
        candidates = []
        if os.path.isdir(p):
            found = [str(x) for x in Path(p).rglob("*.org")]
            real = {os.path.realpath(x) for x in found}
            root = os.path.realpath(p) + os.sep
            found += [q for q in own if q.endswith(".org") and os.path.realpath(q) not in real
                      and os.path.realpath(q).startswith(root)]
            candidates = sorted(found, key=Path)
        elif os.path.isfile(p):
            candidates = [p]
        else:                                       # treat as a glob pattern
            candidates = sorted(glob(p, recursive=True))
        for c in candidates:
            rc = os.path.realpath(c)
            if rc.startswith(_EMACSD + os.sep) or rc == _EMACSD:
                continue
            seen.setdefault(rc, c)
    return list(seen.values())


def org_files_mtime_signature(cfg) -> frozenset:
    """A cheap, comparable snapshot of the org corpus's on-disk state: {(path, mtime_ns), ...}
    for every file `_iter_org_paths` resolves. Two calls compare equal iff nothing changed (an
    edit bumps mtime; an added/removed file changes the set) — used by the TUI to detect
    external edits without re-parsing (SPEC-0128)."""
    out = set()
    for p in _iter_org_paths(cfg):
        try:
            out.add((p, os.stat(p).st_mtime_ns))
        except OSError:
            continue
    return frozenset(out)


def _coerce_date(orgdate):
    """orgparse OrgDate -> datetime.date (or None). .start is a date or datetime."""
    if not orgdate:
        return None
    start = orgdate.start
    if isinstance(start, dt.datetime):
        return start.date()
    return start


def _project(node, props, category):
    """The task's project: a `:PROJECT:` property if present (SPEC-0018), else the ancestor
    level-1 (`category`) heading text, else the file stem."""
    if props and props.get("PROJECT"):
        return props["PROJECT"]
    if category is not None:
        return category
    return Path(node.env.filename).stem


def _topic_key(heading, properties):
    for name in _TOPIC_PROPS:
        if properties.get(name):
            return properties[name]
    m = KEY_RE.search(heading or "")
    return m.group(1) if m else None


def _heading_and_tags(heading, parsed_tags=()) -> tuple[str, frozenset]:
    """Strip a trailing org tag cookie from `heading` and union with orgparse tags.

    Hyphenated tags (e.g. :session-triage:) are included (SPEC-0038); orgparse alone leaves
    them stuck in the heading text.
    """
    heading = heading or ""
    tags = set(parsed_tags or ())
    hit = _split_tag_cookie(heading, "-")
    if hit is not None:
        heading = hit[0]
        tags.update(t for t in hit[1].split(":") if t)
    return heading, frozenset(tags)


def _node_clock(node):
    """(start, end) pairs from `node.clock` (SPEC-0061); end is None for an open clock. Never
    reads orgparse's `.duration` — it raises on an open (end=None) entry."""
    out = []
    for c in getattr(node, "clock", None) or ():
        start = c.start.replace(tzinfo=None) if isinstance(c.start, dt.datetime) else c.start
        end = c.end
        if end is not None:
            end = end.replace(tzinfo=None) if isinstance(end, dt.datetime) else end
        out.append((start, end))
    return tuple(out)


def _node_to_task(node, file, idea_keywords, inherited_tags, category):
    props = dict(node.properties)
    heading, tags = _heading_and_tags(node.heading, inherited_tags)
    state = node.todo
    is_done = bool(state) and state in node.env.done_keys
    task_id = props.get("ID") or f"{file}:{node.linenumber}"
    return Task(
        id=task_id,
        heading=heading,
        state=state,
        is_done=is_done,
        tags=tags,
        priority=node.priority,
        properties=props,
        scheduled=_coerce_date(node.scheduled),
        deadline=_coerce_date(node.deadline),
        closed=_coerce_date(node.closed),
        level=node.level,
        project=_project(node, props, category),
        file=file,
        line=node.linenumber,
        topic_key=_topic_key(heading, props),
        is_idea=bool(state) and state in idea_keywords,
        epic=link_value(props, "EPIC"),
        clock=_node_clock(node),
    )


def _tasks_from_root(root, path, idea_keywords):
    """The `Task`s of a parsed file or subtree, in one pass: a stack of ancestors carries the
    category and the inherited tags, so orgparse is never asked for a parent (its lookup walks
    back through earlier headings, SPEC-0652).

    A node nested under an idea-state headline lives inside an idea's Summary / Open questions /
    Log body (SPEC-0054). Such nodes (stateful question headlines like `*** OPEN …`, Log
    timestamp stamps) are enrichment, never tasks, so they must not leak into
    `nw tasks`/`nw agenda`. The idea headline itself has no idea ancestor and is therefore not
    enrichment."""
    tasks = []
    # (level, level-1 category heading, inherited tags, this node or an ancestor is an idea)
    stack = [(0, None, frozenset(root.shallow_tags), False)]
    for node in root[1:]:                               # root[0] is the file-level node
        level = node.level
        while stack[-1][0] >= level:
            stack.pop()
        _, category, inherited, in_idea = stack[-1]
        tags = inherited.union(node.shallow_tags)
        if not in_idea:
            tasks.append(_node_to_task(node, path, idea_keywords, tags, category))
        stack.append((level, node.heading if level == 1 else category, tags,
                      in_idea or node.todo in idea_keywords))
    return tasks


def _org_lines(text):
    """`text` (read with universal newlines) cut into lines the way `orgparse.load` cuts a file:
    at `\\n` only. `str.splitlines()` would also cut at form feeds, U+2028 and the like, and shift
    `Task.line` against the full load."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _header_lines(lines):
    """The lines that configure a whole file: everything before the first heading, then every
    later `#+TODO`/`#+SEQ_TODO`/`#+TYP_TODO` line (orgparse honors those anywhere)."""
    first = next((i for i, line in enumerate(lines) if _HEADING_RE.match(line)), len(lines))
    header = lines[:first]
    for line in lines[first:]:
        if "#+" in line:
            parsed = parse_comment(line)
            if parsed and parsed[0].upper() in _TODO_COMMENTS:
                header.append(line)
    return header


def _keyword_sets(cfg):
    """(todos, dones, idea keywords) from config."""
    todos, dones = _split_keywords(cfg.get("org_todo_keywords") or ["TODO", "|", "DONE"])
    # Idea vocabulary (SPEC-0012) is global (not per-file, unlike is_done): a task's state
    # being in this set (either side of `|`) marks it as an idea regardless of source file.
    idea_todos, idea_dones = _split_keywords(cfg.get("org_idea_keywords") or [])
    return todos, dones, frozenset(idea_todos) | frozenset(idea_dones)


def find_tasks_by_id(cfg, task_id) -> list[Task]:
    """The tasks whose `:ID:` is `task_id`, without parsing the corpus (SPEC-0652): a text search
    of every org file, then orgparse over only the file's header lines plus each top-level subtree
    that holds a matching `:ID:` line. A file whose disk cache entry is current is answered from
    that entry instead (SPEC-0700)."""
    todos, dones, idea_keywords = _keyword_sets(cfg)
    id_line = re.compile(rf"^\s*:ID:\s*{re.escape(task_id)}\s*$")
    found = []
    cache_dir = _disk_cache_dir(cfg)
    for path in _iter_org_paths(cfg):
        if cache_dir is not None:
            entry, key = _cache_slot(cfg, path, cache_dir, os.stat(path))
            known = _read_cache(entry, key, only_id=task_id)
            if known is not None:
                found.extend(known)
                continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if task_id not in text:
            continue
        lines = _org_lines(text)
        hits = [i for i, line in enumerate(lines) if task_id in line and id_line.match(line)]
        if not hits:
            continue
        header = _header_lines(lines)
        headings = [i for i, line in enumerate(lines) if _HEADING_RE.match(line)]
        tops = [i for i in headings if lines[i].startswith("* ")]
        parsed = set()
        for hit in hits:
            if not headings or hit < headings[0]:       # a file-level :ID: is not a task
                continue
            at = bisect_right(tops, hit)
            start = tops[at - 1] if at else headings[0]
            if start in parsed:
                continue
            parsed.add(start)
            end = tops[at] if at < len(tops) else len(lines)
            env = OrgEnv(todos=todos, dones=dones, filename=path)
            root = orgparse.loadi(header + lines[start:end], filename=path, env=env)
            offset = start - len(header)
            found.extend(replace(t, line=t.line + offset)
                         for t in _tasks_from_root(root, path, idea_keywords) if t.id == task_id)
    return found


# ---- per-file disk cache (SPEC-0652) --------------------------------------------------------

_OPT_STR = (str, type(None))                             # dates are ISO strings on disk
_TASK_TYPES = {
    "id": str, "heading": str, "state": _OPT_STR, "is_done": bool, "tags": list,
    "priority": _OPT_STR, "properties": dict, "scheduled": _OPT_STR, "deadline": _OPT_STR,
    "closed": _OPT_STR, "level": int, "project": str, "file": str, "line": int,
    "topic_key": _OPT_STR, "is_idea": bool, "epic": _OPT_STR, "clock": list,
}


def _disk_cache_dir(cfg):
    """Where `load_tasks` keeps per-file entries, or None (no disk cache)."""
    if not cfg.get("cache_dir") or _parser_stamp() is None:
        return None
    return os.environ.get(CACHE_DIR_ENV) or os.path.join(cfg["cache_dir"], "org-tasks")


def _iso(value):
    return None if value is None else value.isoformat()


def _from_iso(value):
    """Inverse of `_iso`, keeping the type: a datetime's ISO form has a `T`, a date's has not."""
    if value is None:
        return None
    return (dt.datetime if "T" in value else dt.date).fromisoformat(value)


def _encode_task(task):
    record = {f.name: getattr(task, f.name) for f in fields(Task)}
    record["tags"] = sorted(task.tags)
    for name in ("scheduled", "deadline", "closed"):
        record[name] = _iso(record[name])
    record["clock"] = [[_iso(start), _iso(end)] for start, end in task.clock]
    return record


def _decode_task(record):
    """A `Task` from its cache record; raises on any shape or type that is not ours."""
    if record.keys() != _TASK_TYPES.keys() or not all(
            isinstance(record[name], kind) for name, kind in _TASK_TYPES.items()):
        raise ValueError("not a task record")
    record["tags"] = frozenset(record["tags"])
    for name in ("scheduled", "deadline", "closed"):
        record[name] = _from_iso(record[name])
    record["clock"] = tuple((_from_iso(start), _from_iso(end))
                            for start, end in record["clock"])
    return Task(**record)


def _read_cache(entry, key, only_id=None):
    """The entry's tasks when it holds `key`, else None (absent, stale or damaged). With
    `only_id`, only the tasks whose `:ID:` it is."""
    try:
        with open(entry, encoding="utf-8") as f:
            data = json.load(f)
        if data["key"] != key:
            return None
        return [_decode_task(record) for record in data["tasks"]
                if only_id is None or record["properties"].get("ID") == only_id]
    except Exception:           # whatever is wrong with an entry, the file gets parsed again
        return None


def _write_cache(entry, key, tasks):
    """Replace `entry` atomically (mode 0600). Failing to write is not an error."""
    tmp = None
    try:
        os.makedirs(os.path.dirname(entry), exist_ok=True)
        data = json.dumps({"key": key, "tasks": [_encode_task(t) for t in tasks]})
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(entry), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, entry)
        tmp = None
    except Exception:
        pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


_STAMP_VERSIONS = 3     # cache files kept per org file, one per parser stamp


def _cache_entry(cache_dir, real):
    """`<sha of the path>.<sha of the parser stamp>.json`: installs with different parsers keep
    their own entries (SPEC-0696)."""
    stamp = hashlib.sha256(_parser_stamp().encode()).hexdigest()[:12]
    return os.path.join(cache_dir, f"{hashlib.sha256(os.fsencode(real)).hexdigest()}.{stamp}.json")


def _prune_stamps(entry):
    """Keep `entry` and the newest other versions of the same org file. Errors are ignored."""
    directory, name = os.path.split(entry)
    prefix = name.split(".", 1)[0] + "."
    others = []
    try:
        with os.scandir(directory) as found:
            for other in found:
                if (other.name != name and other.name.startswith(prefix)
                        and other.name.endswith(".json")):
                    others.append((other.stat().st_mtime_ns, other.path))
        for _mtime, path in sorted(others, reverse=True)[_STAMP_VERSIONS - 1:]:
            os.unlink(path)
    except OSError:
        pass


def _parse_file(path, todos, dones, idea_keywords):
    # A file's own #+TODO wins; the seeded env is the fallback for files without one.
    env = OrgEnv(todos=todos, dones=dones, filename=path)
    return _tasks_from_root(orgparse.load(path, env=env), path, idea_keywords)


def _cache_slot(cfg, path, cache_dir, st):
    """`(entry path, key)` of the org file at `path` whose stat is `st`."""
    real = os.path.realpath(path)
    key = {"path": real, "configured": path,
           "stat": [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino],
           "todos": list(cfg.get("org_todo_keywords") or ["TODO", "|", "DONE"]),
           "ideas": list(cfg.get("org_idea_keywords") or []), "parser": _parser_stamp()}
    return _cache_entry(cache_dir, real), key


def _file_tasks(cfg, path, cache_dir):
    """One file's tasks, from its disk cache entry when nothing that shapes them changed."""
    todos, dones, idea_keywords = _keyword_sets(cfg)
    if cache_dir is None:
        return _parse_file(path, todos, dones, idea_keywords)
    started = time.time_ns()
    before = os.stat(path)
    entry, key = _cache_slot(cfg, path, cache_dir, before)
    identity = key["stat"]
    cached = _read_cache(entry, key)
    if cached is not None:
        return cached
    tasks = _parse_file(path, todos, dones, idea_keywords)
    after = os.stat(path)
    if ([after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino] == identity
            and started - before.st_mtime_ns >= _CACHE_MIN_AGE_NS):
        _write_cache(entry, key, tasks)
        _prune_stamps(entry)
    return tasks


# Process-local cache keyed by (mtime signature, keyword config) (SPEC-0134). A hit means
# the corpus bytes/paths *and* the TODO/idea vocabularies that shape Task flags are unchanged
# — safe to reuse Task objects. Callers may mutate the returned *list*; we always hand back a
# shallow copy.
_tasks_cache_key = None
_tasks_cache: list | None = None


def invalidate_tasks_cache() -> None:
    """Drop the in-process load_tasks cache (tests / explicit bust). Mtime changes also miss
    naturally. Disk entries stay: each is validated against its file's current stat."""
    global _tasks_cache_key, _tasks_cache
    _tasks_cache_key = None
    _tasks_cache = None


def _load_tasks_cache_key(cfg) -> tuple:
    """Cache identity: on-disk corpus signature + keyword lists that affect Task construction."""
    todos = tuple(cfg.get("org_todo_keywords") or ["TODO", "|", "DONE"])
    ideas = tuple(cfg.get("org_idea_keywords") or [])
    return (org_files_mtime_signature(cfg), todos, ideas)


def load_tasks(cfg):
    """Parse every configured org source into a flat list[Task] (read-only).

    SPEC-0134: results are cached against `_load_tasks_cache_key(cfg)` (mtime signature +
    TODO/idea keywords). Unchanged corpus and vocabulary → no reparse (TUI j/k +
    resolve_selector stay cheap). Any path add/remove, mtime bump, or keyword change → miss
    and reparse, so SPEC-0128 freshness still holds.

    SPEC-0652: behind that in-process cache, a config with a `cache_dir` keeps each file's tasks
    on disk, so a miss (every new process) parses only the files that changed.
    """
    global _tasks_cache_key, _tasks_cache
    key = _load_tasks_cache_key(cfg)
    if _tasks_cache is not None and key == _tasks_cache_key:
        return list(_tasks_cache)

    cache_dir = _disk_cache_dir(cfg)
    tasks = []
    for path in _iter_org_paths(cfg):
        tasks.extend(_file_tasks(cfg, path, cache_dir))
    _tasks_cache_key = _load_tasks_cache_key(cfg)
    _tasks_cache = tasks
    return list(tasks)


def filter_tasks(tasks, *, state=None, tag=None, project=None, priority=None, epic=None,
                 done=None, has_key=None, is_idea=None, workstream=None):
    """Narrow a task list (all criteria AND-compose). `done` filters is_done when not None;
    `has_key` filters on topic_key presence when not None; `is_idea` selects/excludes ideas.
    SPEC-0090: `workstream` matches `:WORKSTREAM:` property exactly."""
    out = tasks
    if state is not None:
        out = [t for t in out if t.state == state]
    if tag is not None:
        out = [t for t in out if tag in t.tags]
    if project is not None:
        out = [t for t in out if t.project == project]
    if epic is not None:                                     # SPEC-0116
        out = [t for t in out if (t.epic or "") == epic]
    if priority is not None:
        out = [t for t in out if t.priority == priority]
    if done is not None:
        out = [t for t in out if t.is_done == done]
    if has_key is not None:
        out = [t for t in out if (t.topic_key is not None) == has_key]
    if is_idea is not None:
        out = [t for t in out if t.is_idea == is_idea]
    if workstream is not None:
        out = [t for t in out if (t.properties.get("WORKSTREAM") or "") == workstream]
    return list(out)


def join_time(tasks, topic_secs):
    """Join tracked time to tasks by topic_key (SPEC-0008). `topic_secs` is
    {base_topic: seconds} (as produced from aggregate.assemble over a scope). A base topic
    matches a task when it equals a task's topic_key, or when its embedded JIRA key does.

    Returns (hours_by_key, key_to_tasks, untracked):
      hours_by_key: {topic_key: seconds} summed over matching base topics;
      key_to_tasks: {topic_key: [Task, ...]} (a key may map to several tasks);
      untracked:    {base_topic: seconds} for tracked topics matching no task.

    Invariant: for a base topic that *is* a task key, its seconds land verbatim in
    hours_by_key[key] — so a key's joined hours equal that key's tracked hours in the scope."""
    key_to_tasks = {}
    for t in tasks:
        if t.topic_key:
            key_to_tasks.setdefault(t.topic_key, []).append(t)
    hours_by_key = defaultdict(float)
    untracked = defaultdict(float)
    for topic, secs in topic_secs.items():
        key = topic if topic in key_to_tasks else None
        if key is None:
            m = KEY_RE.search(topic)
            if m and m.group(1) in key_to_tasks:
                key = m.group(1)
        if key:
            hours_by_key[key] += secs
        else:
            untracked[topic] += secs
    return dict(hours_by_key), key_to_tasks, dict(untracked)
