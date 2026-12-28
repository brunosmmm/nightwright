"""SPEC-0788: a project's system map (`docs/specs/map/`) and its check.

One `_map.yaml` says which files the map is about (`covers`); every other `*.yaml` file is one
part, store or outside thing, and `owns` the files its patterns match; `_records.yaml` (SPEC-0808)
lists the kinds of stored records and is no entry. `check` fails only on what
an item caused, against the merge base. Stdlib and PyYAML only (`yamlio` when importable), so
`tools/spec_lint.py` can load it by path."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml

try:
    from nightwright.yamlio import safe_load
except ImportError:                                      # loaded by path, outside the package
    safe_load = yaml.safe_load

MAP_DIR = "docs/specs/map"
MAP_FILE = "_map.yaml"
RECORDS_FILE = "_records.yaml"                           # SPEC-0808: what is stored
BIG = 400                                                # lines: an unplaced new file that fails
KINDS = ("part", "store", "outside")
SYSTEM = "system"                                        # the view of the whole system in `rows`
ACROSS = 4                                               # places in a row of `rows`
_MAP_KEYS = ("title", "covers", "pictures", "rows", "quiet")
_ENTRY_KEYS = ("name", "does", "in", "kind", "uses", "owns")
_RECORDS_KEYS = ("title", "says", "records", "links", "rows")
_RECORD_KEYS = ("name", "where", "fields")
RECORDS_MAX, RECORD_LINKS_MAX, FIELDS_MAX = 24, 40, 6


def pattern_re(pattern: str):
    """One map pattern as a regex over a repo-relative POSIX path: the syntax of a gate's `paths`
    (`project._glob_re`; a test keeps them equal), but always anchored at the repo root."""
    pat = pattern.lstrip("/")
    if pat.endswith("/"):
        pat += "**"
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _matcher(patterns):
    regexes = [pattern_re(p) for p in patterns]
    return lambda path: any(r.match(path) for r in regexes)


# ---- reading -------------------------------------------------------------------------------

def _text(value, limit) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= limit


def _patterns(value):
    """`(usable patterns, whether all of `value` was usable)`."""
    if not isinstance(value, list):
        return [], False
    good = [p for p in value if isinstance(p, str) and p.strip()]
    return good, len(good) == len(value)


def _mapping(data: bytes):
    """`(mapping, None)`, or `(None, why it is not one)`."""
    try:
        doc = safe_load(data.decode("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError, ValueError, RecursionError) as e:
        return None, f"not valid YAML ({' '.join(str(e).split())})"
    if not isinstance(doc, dict):
        return None, "not a mapping of keys to values"
    return doc, None


def _rows(value, named, inner, bad):
    """SPEC-0805: `rows` as `{view: [[name or ""]]}`; what cannot be used is reported."""
    if value is None:
        return {}
    shape = "'rows' must map a view to a list of rows, each a list of names and ~"
    if not isinstance(value, dict):
        bad(shape)
        return {}
    out = {}
    for view, rows in value.items():
        if view != SYSTEM and view not in named:
            bad(f"'rows' view '{view}' names no entry")
            continue
        if not isinstance(rows, list):
            bad(shape)
            continue
        out[view], seen = [], set()
        for row in rows:
            if not isinstance(row, list):
                bad(shape)
                continue
            if len(row) > ACROSS:
                bad(f"'rows' of '{view}': a row has more than {ACROSS} places")
            places = []
            for name in row[:ACROSS]:
                if name is not None and not isinstance(name, str):
                    bad(shape)
                    name = None
                elif name and name not in named:
                    bad(f"'rows' of '{view}' names no entry: '{name}'")
                    name = None
                elif name in seen:
                    bad(f"'rows' of '{view}' names '{name}' twice")
                    name = None
                if name:
                    seen.add(name)
                places.append(name or "")
            out[view].append(places)
    # a view of an entry with nothing inside it is never shown
    return {view: rows for view, rows in out.items() if view == SYSTEM or view in inner}


def _quiet(value, named, bad):
    """SPEC-0805: `quiet` as `[[from, to]]`, each one of the `uses` of `from`."""
    if value is None:
        return []
    shape = "'quiet' must be a list of pairs of names"
    if not isinstance(value, list):
        bad(shape)
        return []
    out = []
    for pair in value:
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(n, str) for n in pair)):
            bad(shape)
        elif pair[0] not in named or pair[1] not in named[pair[0]]["uses"]:
            bad(f"'quiet' pair '{pair[0]}', '{pair[1]}' matches no `uses`")
        else:
            out.append(list(pair))
    return out


def _records(data: bytes, bad):
    """SPEC-0808: `_records.yaml` as `{title, says, records, links, rows}`, holding only what could
    be used, or None with no usable record; what cannot be used is reported."""
    doc, why = _mapping(data)
    if why:
        bad(why)
        return None

    def unknown(found, keys, where=""):
        for key in found:
            if key not in keys:
                bad(f"{where}unknown key '{key}' (allowed: {', '.join(keys)})")

    def text(found, key, limit, where=""):
        value = found.get(key)
        if value is None:
            return None
        if _text(value, limit):
            return value
        bad(f"{where}'{key}' must be 1 to {limit} characters")
        return None

    def listed(value, limit, what):
        if value is None:
            return []
        if not isinstance(value, list):
            bad(f"{what} must be a list")
            return []
        if len(value) > limit:
            bad(f"{what} has more than {limit} entries")
        return value[:limit]

    unknown(doc, _RECORDS_KEYS)
    title, says = text(doc, "title", 70), text(doc, "says", 120)
    records, named = [], set()
    found = listed(doc.get("records"), RECORDS_MAX, "'records'")
    if not found:
        bad(f"'records' is required: 1 to {RECORDS_MAX} records")
    for n, item in enumerate(found, 1):
        if not isinstance(item, dict):
            bad(f"record {n} is not a mapping of keys to values")
            continue
        at = f"record {n}: "
        unknown(item, _RECORD_KEYS, at)
        name = item.get("name")
        if not _text(name, 40):
            bad(f"{at}'name' is required: 1 to 40 characters")
            continue
        if name in named:
            bad(f"{at}duplicate name '{name}'")
            continue
        named.add(name)
        fields = []
        for field in listed(item.get("fields"), FIELDS_MAX, f"{at}'fields'"):
            if _text(field, 60):
                fields.append(field)
            else:
                bad(f"{at}each of 'fields' must be 1 to 60 characters of text")
        records.append({"name": name, "where": text(item, "where", 60, at), "fields": fields})

    links = []
    for n, link in enumerate(listed(doc.get("links"), RECORD_LINKS_MAX, "'links'"), 1):
        at = f"link {n}: "
        if not (isinstance(link, list) and len(link) in (2, 3)
                and all(isinstance(end, str) for end in link[:2])):
            bad(f"{at}must be [from, to] or [from, to, label]")
            continue
        start, end, label = link[0], link[1], link[2] if len(link) == 3 else ""
        missing = [x for x in (start, end) if x not in named]
        if missing:
            bad(f"{at}names no record: '{missing[0]}'")
            continue
        if start == end:
            bad(f"{at}'{start}' is linked to itself")
            continue
        if not (isinstance(label, str) and len(label) <= 40 and len(label.split()) <= 4):
            bad(f"{at}the label must be at most 4 words and 40 characters")
            label = ""
        links.append([start, end, label])

    rows, seen = [], set()
    shape = "'rows' must be a list of rows, each a list of names and ~"
    given = [] if doc.get("rows") is None else doc["rows"]
    if not isinstance(given, list):
        bad(shape)
        given = []
    for row in given:
        if not isinstance(row, list):
            bad(shape)
            continue
        if len(row) > ACROSS:
            bad(f"'rows': a row has more than {ACROSS} places")
        places = []
        for name in row[:ACROSS]:
            if name is not None and not (isinstance(name, str) and name in named):
                bad(f"'rows' names no record: '{name}'")
                name = None
            elif name in seen:
                bad(f"'rows' names '{name}' twice")
                name = None
            if name:
                seen.add(name)
            places.append(name or "")
        rows.append(places)
    if not records:
        return None
    return {"title": title, "says": says, "records": records, "links": links, "rows": rows}


def _parse(files):
    """The map in `files`, `{file name: bytes}` of the `*.yaml` files of the map folder."""
    title, covers, entries, problems = None, [], [], []
    drawing = {}                                         # `rows` and `quiet`, read after the entries

    def bad(name, message):
        problems.append(f"{MAP_DIR}/{name}: {message}")

    def unknown(name, doc, keys):
        for key in doc:
            if key not in keys:
                bad(name, f"unknown key '{key}' (allowed: {', '.join(keys)})")

    if MAP_FILE not in files:
        bad(MAP_FILE, "missing; it lists what the map covers")
    else:
        doc, why = _mapping(files[MAP_FILE])
        if why:
            bad(MAP_FILE, why)
        else:
            unknown(MAP_FILE, doc, _MAP_KEYS)
            drawing = doc
            title = doc.get("title")
            if title is not None and not isinstance(title, str):
                bad(MAP_FILE, "'title' must be text")
                title = None
            if "pictures" in doc and not isinstance(doc["pictures"], bool):
                bad(MAP_FILE, "'pictures' must be true or false")
            covers, whole = _patterns(doc.get("covers"))
            if not covers or not whole:
                bad(MAP_FILE, "'covers' must be a non-empty list of patterns")

    for name in sorted(files):
        if name in (MAP_FILE, RECORDS_FILE):
            continue
        doc, why = _mapping(files[name])
        if why:
            bad(name, why)
            continue
        unknown(name, doc, _ENTRY_KEYS)
        entry = {"file": name, "name": None, "does": None, "in": None, "kind": "part",
                 "uses": {}, "owns": []}
        for key, limit in (("name", 40), ("does", 80)):
            if _text(doc.get(key), limit):
                entry[key] = doc[key]
            else:
                bad(name, f"'{key}' is required: 1 to {limit} characters")
        if doc.get("kind") is not None:
            if doc["kind"] in KINDS:
                entry["kind"] = doc["kind"]
            else:
                bad(name, f"'kind' must be one of {', '.join(KINDS)}")
        if doc.get("in") is not None:
            if isinstance(doc["in"], str):
                entry["in"] = doc["in"]
            else:
                bad(name, "'in' must be the name of an entry")
        uses = doc.get("uses")
        if uses is not None:
            if not isinstance(uses, dict):
                bad(name, "'uses' must map an entry's name to a label")
            else:
                for other, label in uses.items():
                    if not isinstance(other, str) or not isinstance(label, str):
                        bad(name, f"'uses' entry '{other}' needs a name and a label (may be \"\")")
                        continue
                    if len(label.split()) > 4:
                        bad(name, f"the label of '{other}' has more than 4 words")
                    entry["uses"][other] = label
        if doc.get("owns") is not None:
            entry["owns"], whole = _patterns(doc["owns"])
            if not whole:
                bad(name, "'owns' must be a list of patterns")
        entries.append(entry)

    named = {}
    for e in entries:
        if e["name"] is None:
            continue
        if e["name"] in named:
            bad(e["file"], f"duplicate name '{e['name']}' (also in {named[e['name']]['file']})")
        else:
            named[e["name"]] = e
    inner = {e["in"] for e in entries if e["in"] is not None}
    for e in entries:
        if e["in"] is not None:
            if e["in"] not in named:
                bad(e["file"], f"'in' names no entry: '{e['in']}'")
            elif named[e["in"]]["in"] is not None:
                bad(e["file"], f"'in' names '{e['in']}', which is itself inside another part "
                               "(one level only)")
        for other in e["uses"]:
            if other not in named:
                bad(e["file"], f"'uses' names no entry: '{other}'")
        if e["kind"] == "part" and not e["owns"] and e["name"] not in inner:
            bad(e["file"], "a part needs 'owns', or other entries 'in' it")
    rows = _rows(drawing.get("rows"), named, inner, lambda m: bad(MAP_FILE, m))
    quiet = _quiet(drawing.get("quiet"), named, lambda m: bad(MAP_FILE, m))
    records = None
    if RECORDS_FILE in files:
        records = _records(files[RECORDS_FILE], lambda m: bad(RECORDS_FILE, m))
    return {"title": title, "covers": covers, "entries": entries, "rows": rows, "quiet": quiet,
            "records": records, "problems": problems}


def _map_files(root):
    folder = Path(root) / MAP_DIR
    if not folder.is_dir():
        return {}
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*.yaml")) if p.is_file()}


def load_map(root):
    """The project's map (`title`, `covers`, `entries`, `rows`, `quiet`, `records`, `problems`), or
    None when it has none."""
    files = _map_files(root)
    return _parse(files) if files else None


def pictures_on(root) -> bool:
    """SPEC-0793: whether the project has a `_map.yaml` whose `pictures` is absent or `true`.
    Never raises: a missing or unreadable map is off, and so is any other value."""
    if not root:
        return False
    try:
        data = (Path(root) / MAP_DIR / MAP_FILE).read_bytes()
    except OSError:
        return False
    doc, _why = _mapping(data)
    return doc is not None and doc.get("pictures", True) is True


# ---- files and base ------------------------------------------------------------------------

def _git(root, *args, data=None):
    """The stdout of `git` run at `root`, or None when it is missing or fails."""
    try:
        run = subprocess.run(["git", "-C", str(root), *args], capture_output=True, input=data)
    except OSError:
        return None
    return run.stdout if run.returncode == 0 else None


def _paths(out):
    return [os.fsdecode(p) for p in out.split(b"\0") if p]


def _current_files(root):
    """Tracked and untracked files, without ignored and deleted ones; None without a repository."""
    listed = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    deleted = _git(root, "ls-files", "-z", "--deleted")
    if listed is None or deleted is None:
        return None
    return sorted(p for p in set(_paths(listed)) - set(_paths(deleted))
                  if not p.endswith("/") and not os.path.isdir(os.path.join(root, p)))


def _resolves(root, ref) -> bool:
    return _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options",
                f"{ref}^{{commit}}") is not None


def _merge_base(root, base=None):
    """`(commit, None)` or `(None, why there is none)`. The refs are `base`; else `$NW_BASE` when
    it resolves; else whichever of origin/HEAD, origin/main and main resolve."""
    if shutil.which("git") is None:
        return None, "git is missing"
    if _git(root, "rev-parse", "--is-inside-work-tree") is None:
        return None, "not a git repository"
    env = os.environ.get("NW_BASE")
    if base:
        refs, label = [base] if _resolves(root, base) else [], base
    elif env and _resolves(root, env):
        refs, label = [env], env
    else:
        refs = [r for r in ("origin/HEAD", "origin/main", "main") if _resolves(root, r)]
        label = "origin/HEAD, origin/main or main"
    out = _git(root, "merge-base", "HEAD", *refs) if refs else None
    if out is None:
        return None, f"no merge base with {label}"
    return out.decode().strip(), None


def _base_tree(root, commit):
    """`(files at `commit`, {map file name: bytes})`, or None when it cannot be read."""
    out = _git(root, "ls-tree", "-r", "-z", "--name-only", commit)
    if out is None:
        return None
    files = _paths(out)
    names = [p[len(MAP_DIR) + 1:] for p in files
             if p.startswith(MAP_DIR + "/") and p.endswith(".yaml")]
    names = [n for n in names if "/" not in n]
    maps = {}
    for name in names:
        blob = _git(root, "cat-file", "blob", f"{commit}:./{MAP_DIR}/{name}")
        if blob is None:
            return None
        maps[name] = blob
    return files, maps


def _map_differs(root, commit) -> bool:
    """Whether any file in the map folder differs from `commit`, untracked ones included."""
    return (_git(root, "diff", "--quiet", commit, "--", MAP_DIR) is None
            or bool(_git(root, "ls-files", "--others", "--exclude-standard", "--", MAP_DIR)))


def line_count(root, path):
    """The number of lines of a file, or None for a binary (or unreadable) one."""
    full = os.path.join(root, path)
    if os.path.islink(full):
        return None
    try:
        data = Path(full).read_bytes()
    except OSError:
        return None
    if b"\0" in data:
        return None
    return data.count(b"\n") + bool(data and not data.endswith(b"\n"))


def _unplaced(doc, files):
    covered = _matcher(doc["covers"])
    placed = _matcher([p for e in doc["entries"] for p in e["owns"]])
    return [p for p in files if covered(p) and not placed(p)]


def unplaced(root):
    """`[(path, lines)]` for every file under `covers` that no entry owns (`lines` None: binary).
    Empty without a map or a repository."""
    doc = load_map(root)
    files = _current_files(root) if doc else None
    if files is None:
        return []
    return [(p, line_count(root, p)) for p in _unplaced(doc, files)]


# ---- the check -----------------------------------------------------------------------------

def _folders(path):
    """The folders holding `path`, topmost first."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[:i + 1]) for i in range(len(parts))]


def check(root, base=None):
    """`{"errors": [...], "warnings": [...], "unplaced": [(path, lines)]}`, `unplaced` holding the
    files the item added that no entry owns. All empty without a map."""
    errors, warnings, added = [], [], []
    result = {"errors": errors, "warnings": warnings, "unplaced": added}
    doc = load_map(root)
    if doc is None:
        return result
    commit, why = _merge_base(root, base)
    if base and commit is None:
        errors.append(f"--base {base}: {why}")
        return result
    old = _base_tree(root, commit) if commit else None
    files = _current_files(root)
    if commit and (old is None or files is None):
        why, old = "the files cannot be read", None

    if old is None or _map_differs(root, commit):
        errors.extend(doc["problems"])
    else:
        warnings.extend(doc["problems"])
    if old is None or files is None:
        warnings.append(f"files not checked ({why})")
        return result

    old_files, old_maps = old
    before = _parse(old_maps) if old_maps else {"entries": []}
    listed = {(e["name"], p) for e in before["entries"] for p in e["owns"]}
    for e in doc["entries"]:
        for pattern in e["owns"]:
            match = pattern_re(pattern).match
            if any(match(p) for p in files):
                continue
            line = f"{MAP_DIR}/{e['file']}: pattern '{pattern}' matches no file"
            if any(match(p) for p in old_files) or (e["name"], pattern) not in listed:
                errors.append(f"{line}; correct or remove the pattern")
            else:
                warnings.append(line)

    known = set(old_files)
    new = [p for p in _unplaced(doc, files) if p not in known]
    added.extend((p, line_count(root, p)) for p in new)
    covered = _matcher(doc["covers"])
    placed = _matcher([p for e in doc["entries"] for p in e["owns"]])
    old_folders = {d for p in old_files for d in _folders(p)}
    holding_placed = {d for p in files if placed(p) for d in _folders(p)}
    folders = []
    for path in files:
        if not covered(path):
            continue
        for folder in _folders(path):
            if folder not in old_folders and folder not in holding_placed:
                if folder not in folders:
                    folders.append(folder)
                break
    how = f"add it to a part's `owns` in {MAP_DIR}/, or add a part file there"
    errors.extend(f"new folder {d}/ is in no part of the map; {how}" for d in folders)
    for path, lines in added:
        if lines is not None and lines >= BIG and not any(path.startswith(d + "/")
                                                          for d in folders):
            errors.append(f"new file {path} ({lines} lines) is in no part of the map; {how}")
    return result


def repo_root(path="."):
    """The top of the repository holding `path`, or `path` itself outside one."""
    out = _git(path, "rev-parse", "--show-toplevel")
    return Path(os.fsdecode(out.rstrip(b"\n"))) if out else Path(path)


def run(root, base=None, full=False, echo=print) -> int:
    """The check as `tools/system_map.py`, `nw spec map` and `spec_lint` print it; errors last,
    so a log tail holds them. `full` lists every unplaced file. Returns the exit code."""
    if load_map(root) is None:
        return 0
    result = check(root, base)
    for line in result["warnings"]:
        echo(f"system map: warning: {line}")
    for path, lines in result["unplaced"]:
        if lines is None or lines < BIG:
            echo(f"system map: not placed yet: {path}")
    if full:
        rest = unplaced(root)
        echo(f"system map: {len(rest)} unplaced file(s)")
        for path, lines in rest:
            echo(f"  {'binary' if lines is None else lines:>6}  {path}")
    errors = result["errors"]
    if not errors:
        echo("system map: OK")
        return 0
    echo(f"system map: {len(errors)} error(s):")
    for line in errors:
        echo(f"  - {line}")
    return 1
