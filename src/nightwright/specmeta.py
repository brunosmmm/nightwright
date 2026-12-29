"""Tiny, dependency-light spec-markdown parsing: split YAML frontmatter from the body, and
map `## Heading` -> section text. Lives in the package (not tools/spec_lint.py) so the
installed `nw` never has to reach into the repo's dev tooling — which pulls in dev-only deps
like jsonschema — at runtime. `tools/spec_lint.py` keeps its own copies to stay standalone."""
import os
import pickle
import re
import time
from functools import lru_cache
from pathlib import Path

import yaml

from . import fileindex
from .spec_links import link_value
from .yamlio import c_loader_safe as _c_loader_safe  # noqa: F401
from .yamlio import safe_load as load_yaml

# an epic child is delivered, and it is decided when delivered or rejected (SPEC-0644)
DELIVERED_CHILD = frozenset({"done", "superseded"})
DECIDED_CHILD = DELIVERED_CHILD | {"rejected"}

# `## Split remainders` lines (SPEC-0665)
_SEP = " — "
_SPEC_REF_RE = re.compile(r"SPEC-\d{4}")
_IDEA_REF_RE = re.compile(r"IDEA-\d+")
_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_CACHE_MAX_CHARS = 65536
_PLACEHOLDER_RES = (
    (re.compile(r"^<The chosen approach"), "a line starting '<The chosen approach'"),
    (re.compile(r"^\s*-\s*…\s*$"), "a bullet that is only '- …'"),
    (re.compile(r"<option>"), "'<option>'"),
    (re.compile(r'^\s*#\s*milestone:\s*"M\?'), "a '# milestone: \"M?' comment line"),
)


def split_frontmatter(text):
    """(frontmatter_dict_or_None, body). A file without a `---`-delimited block -> (None, text)."""
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return None, text
    front = m.group(1)
    if len(front) > _CACHE_MAX_CHARS:
        return load_yaml(front), m.group(2)
    return pickle.loads(_parsed(front)), m.group(2)


@lru_cache(maxsize=4096)
def _parsed(front: str) -> bytes:
    """One parse per distinct frontmatter text per process (SPEC-0687). Keyed by the text
    itself, so it cannot go stale; pickled so each caller gets a private copy. Errors are not
    cached: they raise again on the next call."""
    return pickle.dumps(load_yaml(front), pickle.HIGHEST_PROTOCOL)


# ---- per-process spec repository (SPEC-0696) ------------------------------------------------

# A file or directory changed this recently is read again on the next call: two writes within one
# timestamp tick could otherwise leave a stale entry (as SPEC-0652 does for org files).
_MIN_AGE_NS = 100_000_000
_SPECS: dict = {}       # path -> (stat signature, pickled frontmatter, body, parent id)
_LISTINGS: dict = {}    # directory -> (stat signature, spec paths, {number: first path})


def _signature(st):
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino, st.st_dev)


def _spec_entry(path):
    key = os.fspath(path)
    started = time.time_ns()
    st = os.stat(key)
    sig = _signature(st)
    hit = _SPECS.get(key)
    if hit is None or hit[0] != sig:
        index_sig = fileindex.signature(st)
        stored = fileindex.get("spec", key, "", index_sig)          # SPEC-0700
        if stored is not None:
            fm, body = stored
        else:
            with open(key, encoding="utf-8") as f:
                fm, body = split_frontmatter(f.read())
        hit = (sig, pickle.dumps(fm, pickle.HIGHEST_PROTOCOL), body,
               link_value(fm, "parent") if isinstance(fm, dict) else None)
        if started - st.st_mtime_ns >= _MIN_AGE_NS:
            _SPECS[key] = hit
            if stored is None and _signature(os.stat(key)) == sig:
                fileindex.put("spec", key, "", index_sig, [fm, body])
        else:
            _SPECS.pop(key, None)
    return hit


def read_spec(path):
    """`split_frontmatter` of a spec file, read and parsed again only when its stat signature
    changes. Each caller gets a private frontmatter. Raises as reading and parsing do; errors are
    not cached."""
    hit = _spec_entry(path)
    return pickle.loads(hit[1]), hit[2]


def spec_parent(path):
    """The id a spec file's `parent:` names, or None. Same cache and errors as `read_spec`."""
    return _spec_entry(path)[3]


def _listing(specs_dir):
    key = os.fspath(specs_dir)
    started = time.time_ns()
    try:
        st = os.stat(key)
        sig = _signature(st)
        hit = _LISTINGS.get(key)
        if hit is not None and hit[0] == sig:
            return hit
        names = os.listdir(key)
    except OSError:
        return (None, (), {})
    paths = tuple(sorted(Path(key) / n for n in names
                         if n[0] in "0123456789" and n.endswith(".md")))
    by_number = {}
    for path in paths:
        number, dash, _ = path.name.partition("-")
        if dash:
            by_number.setdefault(number, path)
    hit = (sig, paths, by_number)
    if started - st.st_mtime_ns >= _MIN_AGE_NS:
        _LISTINGS[key] = hit
    return hit


def list_specs(specs_dir):
    """The sorted `[0-9]*.md` paths of `specs_dir` (none when it cannot be listed), listed again
    only when the directory changes."""
    return _listing(specs_dir)[1]


def spec_by_number(specs_dir, number):
    """The first `<number>-*.md` of `specs_dir`, or None."""
    return _listing(specs_dir)[2].get(number)


def sections(body):
    """Map '## Heading' -> section text (until the next '## ')."""
    out, cur, buf = {}, None, []
    for line in body.splitlines():
        h = line.startswith("##") and re.match(r"^##\s+(.*?)\s*$", line)
        if h:
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur, buf = h.group(1), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def epic_tally(statuses) -> dict:
    """Counts over an epic's child statuses (SPEC-0644): `total`, `delivered`, `rejected`,
    `undecided`, and `all_rejected`."""
    statuses = [str(s or "").lower() for s in statuses]
    delivered = sum(s in DELIVERED_CHILD for s in statuses)
    rejected = statuses.count("rejected")
    return {"total": len(statuses), "delivered": delivered, "rejected": rejected,
            "undecided": sum(s not in DECIDED_CHILD for s in statuses),
            "all_rejected": bool(statuses) and rejected == len(statuses)}


def _remainder_blocks(text):
    """The section's `[is bullet, line]` blocks; an indented line continues the one above."""
    blocks = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if line[0].isspace() and blocks:
            blocks[-1][1] += " " + line.strip()
        else:
            blocks.append([line.startswith("- "), line.strip()])
    return blocks


def _parse_remainder(line):
    """The entry of one bullet, or a string saying what is wrong with it."""
    def entry(kind, ref=None, title=None, scope=None, reason=None):
        return {"kind": kind, "ref": ref, "title": title, "scope": scope, "reason": reason,
                "line": line}

    text = line[2:].strip()
    if text.startswith("dropped:"):
        reason, sep, title = text[len("dropped:"):].rpartition(_SEP)
        if not (sep and reason.strip() and title.strip()):
            return "expected `dropped: REASON — TITLE`"
        return entry("dropped", title=title.strip(), reason=reason.strip())
    if text.startswith("deferred:"):
        ref, _, reason = text[len("deferred:"):].strip().partition(_SEP)
        if not (_IDEA_REF_RE.fullmatch(ref.strip()) and reason.strip()):
            return "expected `deferred: IDEA-NNN — REASON`"
        return entry("deferred", ref=ref.strip(), reason=reason.strip())
    head, _, rest = text.partition(_SEP)
    head, rest = head.strip(), rest.strip()
    if _SPEC_REF_RE.fullmatch(head):
        if not rest or _SEP in rest:
            return "expected `SPEC-NNNN — TITLE`"
        return entry("spec", ref=head, title=rest)
    if _IDEA_REF_RE.fullmatch(head):
        title, _, scope = rest.partition(_SEP)
        if not (title.strip() and scope.strip()):
            return "expected `IDEA-NNN — TITLE — SCOPE`"
        return entry("idea", ref=head, title=title.strip(), scope=scope.strip())
    if not (head and rest):
        return "expected `TITLE — SCOPE`"
    return entry("unfiled", title=head, scope=rest)


def _title_key(title):
    return " ".join(title.split()).casefold()


def parse_remainders(body):
    """`(entries, problems)` of a spec body's `## Split remainders` section (SPEC-0665). An entry
    is `{kind, ref, title, scope, reason, line}`, a problem `{line, problem}`. A body without the
    section has neither."""
    text = sections(body).get("Split remainders")
    if text is None:
        return [], []
    blocks = _remainder_blocks(text)
    if blocks == [[False, "None."]]:
        return [], []
    if not blocks:
        return [], [{"line": "(empty section)", "problem": "the section is empty; write `None.`"}]
    entries, problems, titles = [], [], set()
    for bullet, line in blocks:
        got = _parse_remainder(line) if bullet else "expected `None.` or a `- ` bullet"
        if isinstance(got, dict) and got["title"]:
            key = _title_key(got["title"])
            if key in titles:
                got = "a second line with this title"
            titles.add(key)
        if isinstance(got, str):
            problems.append({"line": line, "problem": got})
        else:
            entries.append(got)
    return entries, problems


_NOTE_OPEN_RE = re.compile(r"\((?:needs|project):", re.IGNORECASE)


def _note(scope, name):
    """The text of the `(name: …)` note of `scope` (parentheses inside it balanced), None without
    one, False when it is not closed. A note quoted in inline code is not one."""
    text = _INLINE_CODE_RE.sub(
        lambda m: "" if _NOTE_OPEN_RE.search(m.group(0)) else m.group(0), scope or "")
    start = re.search(rf"\({name}:", text, re.IGNORECASE)
    if not start:
        return None
    depth = 1
    for i in range(start.end(), len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if not depth:
            return text[start.end():i].strip()
    return False


def _need_refs(entry, siblings):
    """`(needs, problem)` of one entry, without the cycle check. `siblings` maps the title key of
    every unfiled or idea line to its entry. A sibling is named by its title."""
    note = _note(entry.get("scope"), "needs")
    if note is None:
        return ["this"], None
    if note is False:
        return [], "the `needs` note is not closed"
    own = _title_key(entry["title"])
    for key, other in siblings.items():
        if ";" in other["title"] and key in _title_key(note):
            return [], f"a title containing `;` cannot be named in a needs note: {other['title']}"
    needs, unknown, none = [], [], False
    for ref in (r.strip() for r in note.split(";")):
        if not ref:
            continue
        key = _title_key(ref)
        if key == "this":
            needs.append("this")
        elif key == "none":
            none = True
        elif _IDEA_REF_RE.fullmatch(ref.upper()) or _SPEC_REF_RE.fullmatch(ref.upper()):
            needs.append(ref.upper())
        elif key in siblings and key != own:
            needs.append(siblings[key]["title"])
        else:
            unknown.append(ref)
    if unknown:
        return needs, "the needs note names nothing known: " + "; ".join(unknown)
    if none and needs:
        return needs, "`none` cannot be mixed with another need"
    if not none and not needs:
        return needs, "the needs note is empty"
    return needs, None


def sibling_needs(needs, siblings):
    """The title keys of the sibling lines among `needs` (by title, or by a sibling's idea id)."""
    by_ref = {e["ref"]: key for key, e in siblings.items() if e.get("ref")}
    out = []
    for need in needs:
        key = by_ref.get(need) or _title_key(need)
        if key in siblings and key not in out:
            out.append(key)
    return out


def remainder_siblings(entries):
    """`{title key: entry}` of the lines a `needs` note may name (SPEC-0702)."""
    return {_title_key(e["title"]): e for e in entries if e["kind"] in ("unfiled", "idea")}


def remainder_notes(entry, entries=()):
    """`{project, needs, problem}` of an unfiled or idea line (SPEC-0702). `needs` lists `this`,
    `IDEA-NNN`, `SPEC-NNNN` and titles of other lines of `entries`, the line's section; `[]` is
    `none`. No note is `this`."""
    siblings = remainder_siblings(entries)
    needs, problem = _need_refs(entry, siblings)
    if not problem:
        own = _title_key(entry["title"])
        todo, seen = sibling_needs(needs, siblings), set()
        while todo:
            key = todo.pop()
            if key == own:
                problem = "the needs note is part of a sibling cycle"
                break
            if key not in seen:
                seen.add(key)
                todo += sibling_needs(_need_refs(siblings[key], siblings)[0], siblings)
    return {"project": _note(entry.get("scope"), "project") or None, "needs": needs,
            "problem": problem}


def _id_list(value):
    values = value if isinstance(value, (list, tuple)) else [value]
    return [str(v).strip() for v in values if v]


def open_remainders(spec_id, specs, body_of=None):
    """The unaccounted `(spec id, line)` pairs of `spec_id` and its `parent:` children, rejected
    ones included, and of every spec their lines lead to (SPEC-0665). `specs` maps id to
    `(front matter, body)`; `body_of(id)` supplies a body the map does not carry."""
    successors, by_idea, children = {}, {}, []
    for sid, entry in specs.items():
        fm = entry[0]
        for old in _id_list(fm.get("supersedes")):
            successors.setdefault(old, set()).add(sid)
        successors.setdefault(sid, set()).update(_id_list(fm.get("superseded_by")))
        if idea := link_value(fm, "source_idea"):
            by_idea.setdefault(idea.upper(), []).append(sid)
        if link_value(fm, "parent") == spec_id:
            children.append(sid)
    parsed = {}

    def parse(sid):
        if sid not in parsed:
            body = body_of(sid) if body_of else specs[sid][1]
            parsed[sid] = parse_remainders(body or "")
        return parsed[sid]

    def status(sid):
        return str(specs[sid][0].get("status") or "").lower() if sid in specs else ""

    def settled(sid, above=frozenset()):
        if sid in above or status(sid) not in DECIDED_CHILD:
            return False
        return status(sid) != "superseded" or all(
            settled(n, above | {sid}) for n in successors.get(sid, ()))

    def later(sid):
        """The successors of a superseded spec, through successors superseded in turn."""
        found, todo = set(), [sid]
        while todo:
            cur = todo.pop()
            if status(cur) == "superseded":
                new = successors.get(cur, set()) - found
                found |= new
                todo.extend(new)
        return found

    def carried(sid):
        """The references, titles and malformed lines that successors of `sid` hold."""
        refs, titles, lines = set(), set(), set()
        for nxt in later(sid):
            if nxt == sid or nxt not in specs or sid in later(nxt):
                continue
            entries, problems = parse(nxt)
            refs.update(e["ref"] for e in entries if e["ref"])
            titles.update(_title_key(e["title"]) for e in entries if e["title"])
            lines.update(p["line"] for p in problems)
        return refs, titles, lines

    todo, seen, out = [spec_id] + sorted(children), set(), []
    while todo:
        sid = todo.pop(0)
        if sid in seen or sid not in specs:
            continue
        seen.add(sid)
        if status(sid) == "superseded":
            todo.extend(sorted(successors.get(sid, ())))
        refs, titles, lines = carried(sid)
        entries, problems = parse(sid)
        found = [p["line"] for p in problems if p["line"] not in lines]
        for e in entries:
            kind, ref = e["kind"], e["ref"]
            if ref in refs or (e["title"] and _title_key(e["title"]) in titles):
                continue
            targets = [ref] if kind == "spec" else by_idea.get(ref, []) if kind == "idea" else []
            todo.extend(sorted(targets))
            if kind == "unfiled" or (kind in ("spec", "idea")
                                     and not (targets and all(map(settled, targets)))):
                found.append(e["line"])
        out.extend((sid, line) for line in dict.fromkeys(found))
    return out


def read_spec_map(paths) -> dict:
    """`{id: (front matter, body)}` of the spec files among `paths`, as `open_remainders` takes
    it; a file that cannot be read or has no id is left out."""
    out = {}
    for path in paths:
        try:
            fm, body = read_spec(path)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if isinstance(fm, dict) and fm.get("id"):
            out[str(fm["id"])] = (fm, body)
    return out


def first_placeholder(text):
    """(line number, description) of the first leftover template placeholder in a spec file,
    or None. Fenced code blocks and inline code spans are ignored, so a spec may talk about
    the placeholders it forbids. Same rule as `tools/spec_lint.py` (a test keeps them equal)."""
    fenced = False
    for n, line in enumerate(text.splitlines(), 1):
        if _FENCE_LINE_RE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        line = _INLINE_CODE_RE.sub("", line)
        for rx, what in _PLACEHOLDER_RES:
            if rx.search(line):
                return n, what
    return None


# A finished spec may keep the template prompts of these sections (SPEC-0854).
_PROMPTS_KEPT = frozenset({"Clock Log", "Definition of done"})
_PROMPT_RE = re.compile(r"<[A-Z](?=.* ).*>", re.S)
_EMPTY_TASK_RE = re.compile(r"^\s*-\s*\[[ xX]\]\s*…\s*$")
# The templates' Open questions prompt: a bullet that starts in lowercase (feature and epic).
_OPEN_PROMPT_RE = re.compile(r"^\s*-\s*<resolve (?:these )?before ")


def unfinished(text):
    """(line number, description) of the first sign that a spec file still is the template, or
    None (SPEC-0854): what `first_placeholder` finds, a paragraph that is a template prompt
    (outside `Clock Log` and `Definition of done`), a template's `- <resolve … before …>` open
    question, or an empty `- [ ] …` acceptance criterion. Fenced blocks are ignored."""
    hits = [hit] if (hit := first_placeholder(text)) else []
    fenced, section = False, None
    para = []                       # [(line number, stripped line)]

    def close():
        joined = "\n".join(line for _, line in para)
        if para and section not in _PROMPTS_KEPT and _PROMPT_RE.fullmatch(joined):
            hits.append((para[0][0], "a template prompt '<…>'"))
        para.clear()

    for n, line in enumerate(text.splitlines(), 1):
        if _FENCE_LINE_RE.match(line):
            close()
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = re.match(r"^(#{1,6})\s+(.*?)\s*$", line)
        if heading or not line.strip():
            close()
            if heading and len(heading.group(1)) == 2:
                section = heading.group(2)
            continue
        if section == "Acceptance criteria" and _EMPTY_TASK_RE.match(line):
            hits.append((n, "an empty acceptance criterion '- [ ] …'"))
        if _OPEN_PROMPT_RE.match(line):
            hits.append((n, "a template prompt '<…>'"))
        para.append((n, line.strip()))
    close()
    return min(hits) if hits else None
