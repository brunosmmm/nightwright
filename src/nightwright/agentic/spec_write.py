"""The spec writer's deterministic half (SPEC-0215): what nightwright checks, regenerates, rolls back
and commits around a `spec_writer` run. The persona edits one file in the campaign worktree;
everything here is plain git and file inspection, so a bad write never reaches the branch.

`queue.py` wires these into the SPEC_WRITING step: `_prepare_run` (main thread) calls
`snapshot` / `epic_context` / `write_rules`; the worker thread calls `validate_spec_change`,
`regenerate`, `commit_staged` or `rollback`."""
from __future__ import annotations

import datetime as dt
import json
import os
import posixpath
import re
from pathlib import Path

from .. import pictures
from ..spec_links import KEYS, NONE, is_none, link_value, raw_value, split_ref
from ..specmeta import first_placeholder, parse_remainders, sections, split_frontmatter
from . import gitops as git
from . import gitrefs

# Headings a written spec must carry (the linter's own list is longer; the rest is caught by
# the project's gates at GATING, not by a writer retry).
REQUIRED_HEADINGS = ("Context", "Goals / Non-goals", "Decision", "Design", "Acceptance criteria",
                     "Test plan", "Split remainders")
# SPEC-0746: the writer's rule for left-out scope, said in every mode
_REMAINDERS_RULE = (
    "`## Split remainders` is required: every part of the idea that the spec leaves out is a line "
    "there, not only a Non-goals bullet (`None.` when nothing is left out); things that are not "
    "part of the idea stay in Non-goals; never write a `dropped:` or `deferred:` line of your own "
    "and never remove a tracked line.")
_HUMAN_KINDS = ("dropped", "deferred")          # lines only a human writes
_OPEN_BOX_RE = re.compile(r"^\s*- \[ \]", re.M)


def spec_id_of(number) -> str:
    return f"SPEC-{int(number):04d}"


# ---- worktree inspection -------------------------------------------------------------------

def untracked(worktree) -> list:
    """Untracked, non-ignored files (every file, never a bare directory), sorted."""
    out = git.git(worktree, "ls-files", "--others", "--exclude-standard", "-z").stdout
    return sorted(p for p in out.split("\0") if p)


def tracked_dirty(worktree) -> bool:
    """Staged or unstaged changes to tracked files."""
    return bool(git.git(worktree, "status", "--porcelain", "--untracked-files=no").stdout.strip())


def changed_paths(worktree, head_before, untracked_before) -> dict:
    """`{path: A|M|D}` of everything the run changed since `head_before`: the tracked diff
    (committed or not, renames split) plus the untracked files that were not there before."""
    raw = git.git(worktree, "-c", "core.quotepath=off", "diff", "--no-renames", "--name-status",
                  "-z", head_before).stdout.split("\0")
    out = {}
    i = 0
    while i + 1 < len(raw) and raw[i]:
        out[raw[i + 1]] = raw[i][0] if raw[i][0] in "AMD" else "M"
        i += 2
    # what the writer committed: a file committed and then deleted (or reverted) in the working
    # tree is absent from the diff above but still sits in HEAD
    raw = []                              # HEAD has not moved: nothing was committed (SPEC-0987)
    if gitrefs.known(worktree, "HEAD") != head_before:
        raw = git.git(worktree, "-c", "core.quotepath=off", "diff", "--no-renames",
                      "--name-status", "-z", head_before, "HEAD").stdout.split("\0")
    i = 0
    while i + 1 < len(raw) and raw[i]:
        out.setdefault(raw[i + 1], "M" if (Path(worktree) / raw[i + 1]).exists() else "D")
        i += 2
    before = set(untracked_before or ())
    for p in untracked(worktree):
        if p not in before:
            out.setdefault(p, "A")
    return out


def _flat(text) -> str:
    return " ".join(str(text).split())


def _title_key(title) -> str:
    return _flat(title).casefold()


def _remainders(text) -> tuple:
    """`parse_remainders` of a whole spec text (the front matter is skipped, never parsed)."""
    return parse_remainders(_FM_BLOCK_RE.sub("", text, count=1))


def _baseline_remainders(worktree, rel) -> list:
    """SPEC-0746: the `## Split remainders` lines of `rel` at `HEAD`; a line that does not parse
    has the kind `malformed`."""
    entries, problems = _remainders(git.git(worktree, "show", f"HEAD:{rel}").stdout)
    out = [{k: e[k] for k in ("kind", "ref", "title", "line")} for e in entries]
    return out + [{"kind": "malformed", "ref": None, "title": None, "line": p["line"]}
                  for p in problems if p["line"] not in ("(empty section)", "None.")]


def snapshot(worktree, *, mode, number, path, original=None, brief=None) -> dict:
    """The `state.spec_write` record taken before the writer runs. `untracked_before` is
    filled by the caller (first attempt only). `split` (SPEC-0290) is validated like `write`
    against `expected_fm`, which the caller adds. `amend` (SPEC-0279) also keeps `fm_before`, the
    spec's front matter at `HEAD`, which the amend may only touch in `updated` (and add an
    absent link key to, SPEC-0707). `remainders_before` (SPEC-0746) are the split remainder lines
    at `HEAD` of the spec, or of `original` in split mode; `suggested_splits` counts the splits
    the pending `brief` of a revise suggests."""
    base = {"revise": path, "amend": path, "split": original}.get(mode)
    sw = {"mode": mode, "number": int(number), "path": path, "must_depend_on": [],
          "head_before": git.rev_parse(worktree), "untracked_before": untracked(worktree),
          "refused_links": _refused_links(worktree),
          "remainders_before": _baseline_remainders(worktree, base) if base else [],
          "suggested_splits": (len((brief or {}).get("suggested_splits") or [])
                               if mode == "revise" else 0)}
    if mode == "amend":
        text = git.git(worktree, "show", f"HEAD:{path}").stdout
        fm, _ = split_frontmatter(text)
        sw["fm_before"] = _normalize(fm or {})
    return sw


# ---- validation ----------------------------------------------------------------------------

def _normalize(o):
    """YAML parses unquoted dates to date objects; JSON Schema wants ISO strings (the linter's
    `_normalize`)."""
    if isinstance(o, dict):
        return {k: _normalize(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_normalize(v) for v in o]
    if isinstance(o, (dt.date, dt.datetime)):
        return o.isoformat()
    return o


def _read_schema(worktree):
    """The repo's `docs/specs/spec.schema.json`; OSError or ValueError when unreadable."""
    schema_file = Path(worktree) / "docs" / "specs" / "spec.schema.json"
    return json.loads(schema_file.read_text(encoding="utf-8"))


def _refused_links(worktree) -> dict:
    """SPEC-0707: the link lines the repo's schema cannot hold, so they are neither required nor
    asked for: `keys` it does not know, and keys whose `none` it rejects."""
    try:
        schema = _read_schema(worktree)
        props = schema.get("properties") or {}
        closed = schema.get("additionalProperties") is False
        return {"keys": [k for k in KEYS if closed and k not in props],
                "none": [k for k in KEYS if k in props and not (
                    NONE in props[k].get("enum", [NONE])
                    and re.search(props[k].get("pattern", ""), NONE))]}
    except (OSError, ValueError, AttributeError, TypeError, re.error):
        return {}


def _asks(spec_write, key, value) -> bool:
    """Whether the line `key: value` can be required of a spec in this repo (`_refused_links`)."""
    refused = (spec_write or {}).get("refused_links") or {}
    return (key not in refused.get("keys", ())
            and not (value == NONE and key in refused.get("none", ())))


def _link_text(mapping, key) -> str:
    """`raw_value` with any spelling of `none` as `none`; "" when the line is missing."""
    return NONE if is_none(mapping, key) else raw_value(mapping, key)


def _schema_problems(worktree, fm) -> list:
    """Front matter against the repo's `docs/specs/spec.schema.json` (every violation). jsonschema
    is a dev-only dependency: without it, or without the schema file, only the explicit checks
    in `_front_matter_problems` apply."""
    try:
        import jsonschema
        schema = _read_schema(worktree)
    except (ImportError, OSError, ValueError):
        return []
    cls = jsonschema.validators.validator_for(schema)
    errors = sorted(cls(schema).iter_errors(_normalize(fm)), key=lambda e: list(e.absolute_path))
    return [f"front matter: {'.'.join(str(x) for x in e.absolute_path) or '(root)'}: {e.message}"
            for e in errors]


def _must_depend(entries) -> list:
    """SPEC-0423: `must_depend_on` as `[(spec_id, prerequisite)]`; an entry is a spec id or a
    `{"spec_id", "ref"}` dict (the prerequisite it came from)."""
    out = []
    for e in entries or ():
        if isinstance(e, dict):
            out.append((str(e.get("spec_id")), str(e.get("ref") or e.get("spec_id"))))
        else:
            out.append((str(e), str(e)))
    return out


def _parent_of(spec_write, idea) -> str:
    """SPEC-0807: the `parent` value of the idea's epic: the one recorded for the run
    (`<Project>/<id>` for another repo), else the idea's `:EPIC:`."""
    return raw_value(spec_write, "parent") or raw_value(idea, "epic")


def _front_matter_problems(fm, spec_id, idea, must_depend_on=(), spec_write=None) -> list:
    out = []
    if fm.get("id") != spec_id:
        out.append(f"front matter: id must be {spec_id}, got {fm.get('id')!r}")
    if fm.get("status") != "proposed":
        out.append(f"front matter: status must be proposed, got {fm.get('status')!r}")
    own = (spec_write or {}).get("own_links")    # SPEC-0818: a spec campaign's revision
    if own is not None:
        out += [f"front matter: {k} must stay {v or 'absent'}, got {fm.get(k)!r}"
                for k, v in own.items() if raw_value(fm, k) != v]
    else:
        if (idea or {}).get("request_only"):                # SPEC-0541: no org idea behind it
            if "source_idea" in fm:                         # SPEC-0707: `none` included
                out.append("front matter: source_idea must be absent (the campaign comes from a "
                           f"request alone), got {fm.get('source_idea')!r}")
        else:
            want = (idea or {}).get("id") or ""
            if _asks(spec_write, "source_idea", want) and _link_text(fm, "source_idea") != want:
                out.append(f"front matter: source_idea must be {want!r}, "
                           f"got {fm.get('source_idea')!r}")
        req = (idea or {}).get("source_request")
        if req:
            if fm.get("source_request") != req:
                out.append(f"front matter: source_request must be {req!r}, "
                           f"got {fm.get('source_request')!r}")
        elif "source_request" in fm:
            out.append("front matter: source_request must be absent (the idea has no :REQ:), "
                       f"got {fm.get('source_request')!r}")
    if own is None:
        if fm.get("owner") != "user":
            out.append(f"front matter: owner must be user, got {fm.get('owner')!r}")
        if fm.get("kind", "feature") != "feature":
            out.append(f"front matter: kind must be absent or feature, got {fm.get('kind')!r}")
        epic = _parent_of(spec_write, idea)
        if epic and _link_text(fm, "parent") != epic:
            out.append(f"front matter: parent must be {epic} (the idea's :EPIC:), "
                       f"got {fm.get('parent')!r}")
        elif not epic and _link_text(fm, "parent") != NONE and (
                _asks(spec_write, "parent", NONE) or link_value(fm, "parent")):
            out.append(f"front matter: parent must be {NONE} (the idea has no :EPIC:), "
                       f"got {fm.get('parent')!r}")
    deps = fm.get("depends_on") or []
    deps = {str(d) for d in ([deps] if isinstance(deps, str) else deps)}
    for sid, ref in _must_depend(must_depend_on):          # SPEC-0423: the `after` prerequisites
        if sid not in deps:
            out.append(f"front matter: depends_on must include {sid} (prerequisite {ref})")
    return out


def _amend_links(fm_before, idea, parent=None) -> dict:
    """SPEC-0707: `{key: value}` of the link lines an amend may add to a spec that lacks them; a
    key with no value here may not be added."""
    idea = idea or {}
    if idea.get("unknown"):             # which idea is unsettled: neither an id nor `none`
        return {}
    local = None if idea.get("request_only") else idea.get("id")
    out = {"source_idea": local or NONE,
           "parent": (parent or idea.get("epic") or "").strip() or NONE}
    if not local and raw_value(fm_before, "source_request"):
        out.pop("source_idea")
    return {k: v for k, v in out.items() if not raw_value(fm_before, k)}


def _amend_idea(spec_write, idea):
    """The idea an amend's link lines come from: the one the queue resolved for the spec
    (`spec_write["link_idea"]`), else the campaign's."""
    return (spec_write or {}).get("link_idea", idea)


def _amend_problems(fm_before, fm, idea=None, parent=None) -> list:
    """SPEC-0279: an amend leaves every front-matter key as it was, except `updated`, and may add
    an absent link key with its expected value (SPEC-0707)."""
    before, after = _normalize(fm_before or {}), _normalize(fm)
    may_add = _amend_links(before, idea, parent)
    out = []
    for k in sorted(set(before) | set(after) - {"updated"}):
        if k == "updated":
            continue
        if k not in after:
            out.append(f"front matter: {k} was removed (an amend may change only `updated`)")
        elif k in KEYS and not raw_value(before, k) and raw_value(after, k):
            if k not in may_add:
                why = ("its value is not known for this spec" if (idea or {}).get("unknown")
                       else "a spec with `source_request` and no local idea has no such line")
                out.append(f"front matter: {k} was added ({why})")
            elif _link_text(after, k) != may_add[k]:
                out.append(f"front matter: {k} was added as {after[k]!r}; it must be "
                           f"{may_add[k]!r}")
        elif k not in before:
            out.append(f"front matter: {k} was added (an amend may change only `updated`)")
        elif before[k] != after[k]:
            out.append(f"front matter: {k} was changed from {before[k]!r} to {after[k]!r} "
                       "(an amend may change only `updated`)")
    return out


def _split_links(spec_write, worktree=None) -> dict:
    """The link lines a split part carries, `{key: value}`; a `source_idea` of None means the part
    has no such line. An `expected_fm` recorded before SPEC-0707 lacks them."""
    efm = spec_write.get("expected_fm") or spec_write
    sp = spec_write.get("split") or {}
    idea = raw_value(efm, "source_idea") or None
    if not idea and "source_request" not in efm:
        idea = link_value(sp, "source_idea")
        if not idea and not (worktree and _original_has_request(worktree, sp.get("original"))):
            idea = NONE
    return {"source_idea": idea, "parent": _link_text(efm, "parent") or NONE}


def _original_has_request(worktree, spec_id) -> bool:
    number = str(spec_id or "").rpartition("-")[2]
    for f in (Path(worktree) / "docs" / "specs").glob(f"{number}-*.md"):
        try:
            return bool(raw_value(split_frontmatter(f.read_text(encoding="utf-8"))[0],
                                  "source_request"))
        except Exception:       # noqa: BLE001 - an unreadable original says nothing
            return False
    return False


def _split_problems(fm, expected, spec_write=None, worktree=None) -> list:
    """SPEC-0290: a split part carries the exact wiring `_prepare_spec_write` recorded in
    `spec_write["expected_fm"]` (`id`, `status`, `kind`, `supersedes`, `parent`, `depends_on`,
    and the links of SPEC-0707)."""
    out = []
    for k in ("id", "status", "kind"):
        if fm.get(k) != expected[k]:
            out.append(f"front matter: {k} must be {expected[k]!r}, got {fm.get(k)!r}")
    for k in ("supersedes", "depends_on"):
        got = fm.get(k) or []
        got = [got] if isinstance(got, str) else list(got)
        if got != list(expected[k]):
            out.append(f"front matter: {k} must be {list(expected[k])!r}, got {fm.get(k)!r}")
    links = _split_links({**(spec_write or {}), "expected_fm": expected}, worktree)
    for k, want in links.items():
        if want is None:
            if k in fm:
                out.append(f"front matter: {k} must be absent, got {fm.get(k)!r}")
        elif _link_text(fm, k) != want and (_asks(spec_write, k, want) or raw_value(fm, k)):
            out.append(f"front matter: {k} must be {want!r}, got {fm.get(k)!r}")
    req = expected.get("source_request")
    if req and fm.get("source_request") != req:
        out.append(f"front matter: source_request must be {req!r}, "
                   f"got {fm.get('source_request')!r}")
    return out


def _remainder_problems(body, fm, spec_id, idea, spec_write) -> list:
    """SPEC-0746: the `## Split remainders` rules a writer run must keep. A record without
    `remainders_before` checks the grammar only."""
    entries, problems = parse_remainders(body)
    out = [f"split remainders: {p['problem']}: {p['line']}" for p in problems]
    sw = spec_write or {}
    before = sw.get("remainders_before")
    if before is None:
        return out
    mode = sw.get("mode")
    have = {_flat(b["line"]) for b in before}
    lines = {_flat(e["line"]) for e in entries}
    titles = {_title_key(b["title"]) for b in before if b["title"]}
    refs = {b["ref"] for b in before if b["ref"]}
    here = {_title_key(e["title"]) for e in entries if e["title"]}
    named = {(e["kind"], e["ref"]) for e in entries}
    own = {str(r).upper() for r in (
        spec_id, (sw.get("split") or {}).get("original"), link_value(fm, "source_idea"),
        (idea or {}).get("id"), (_amend_idea(sw, idea) or {}).get("id")) if r}

    def kept(b) -> bool:
        if b["kind"] in _HUMAN_KINDS:
            return _flat(b["line"]) in lines
        if b["kind"] == "unfiled":
            return _title_key(b["title"]) in here
        return (b["kind"], b["ref"]) in named

    for e in entries:
        if _flat(e["line"]) in have:
            continue
        if e["kind"] in _HUMAN_KINDS:
            out.append("split remainders: only a human writes `dropped:` or `deferred:`: "
                       f"{e['line']}")
        elif e["kind"] in ("spec", "idea") and e["ref"] in own:
            out.append(f"split remainders: {e['ref']} is this spec, its original or its idea, "
                       f"not left-out scope: {e['line']}")
    part = (sw.get("split") or {}).get("k") if mode == "split" else None
    if mode in ("revise", "amend") or part == 1:
        # a malformed line cannot be kept as it is; an unfiled one may go from a revise or amend
        skip = ("malformed",) if part else ("malformed", "unfiled")
        out += [f"split remainders: a line of the original must stay: {b['line']}"
                for b in before if b["kind"] not in skip and not kept(b)]
    elif part:
        for e in entries:
            if (_flat(e["line"]) in have if e["kind"] in _HUMAN_KINDS
                    else _title_key(e["title"]) in titles or e["ref"] in refs):
                out.append(f"split remainders: part 1 carries the original's lines, not part "
                           f"{part}: {e['line']}")
    splits = sw.get("suggested_splits") or 0
    if mode == "revise" and splits >= 2:
        new = [e for e in entries if e["kind"] not in _HUMAN_KINDS
               and _title_key(e["title"]) not in titles and e["ref"] not in refs]
        if len(new) < splits - 1:
            listed = "; ".join(e["title"] for e in new) or "none"
            out.append(f"split remainders: the review suggested {splits} splits, so at least "
                       f"{splits - 1} new lines are needed, got {len(new)} ({listed})")
    return out


def gone_remainders(spec_write, text) -> list:
    """SPEC-0746: `[{title, line}]` of the unfiled (or malformed) lines that a revise or amend
    removed: no line of `text` has the title (or holds the malformed line's text)."""
    if spec_write.get("mode") not in ("revise", "amend"):
        return []
    entries, problems = _remainders(text)
    titles = {_title_key(e["title"]) for e in entries if e["title"]}
    lines = [_flat(x["line"]) for x in (*entries, *problems)]
    out = []
    for b in spec_write.get("remainders_before") or []:
        if b["kind"] == "unfiled" and _title_key(b["title"]) not in titles:
            out.append({"title": b["title"], "line": b["line"]})
        elif b["kind"] == "malformed" and not any(_flat(b["line"]) in x for x in lines):
            out.append({"title": b["line"], "line": b["line"]})
    return out


def _content_problems(worktree, text, spec_id, idea, spec_write=None) -> list:
    try:
        fm, body = split_frontmatter(text)
    except Exception as e:                      # yaml.YAMLError and friends
        return [f"front matter: not valid YAML ({e})"]
    if not isinstance(fm, dict):
        return ["front matter: missing (a spec starts with a --- block)"]
    if (spec_write or {}).get("mode") == "amend":
        out = _schema_problems(worktree, fm) + _amend_problems(
            spec_write.get("fm_before"), fm, _amend_idea(spec_write, idea),
            raw_value(spec_write, "parent"))
    elif (spec_write or {}).get("mode") == "split":
        out = _schema_problems(worktree, fm) + _split_problems(
            fm, spec_write["expected_fm"], spec_write, worktree)
    else:
        out = _schema_problems(worktree, fm) + _front_matter_problems(
            fm, spec_id, idea, (spec_write or {}).get("must_depend_on") or (), spec_write)
    secs = sections(body)
    for h in REQUIRED_HEADINGS:
        if h not in secs:
            out.append(f"body: missing section '## {h}'")
    out += _remainder_problems(body, fm, spec_id, idea, spec_write)
    if "Acceptance criteria" in secs and not _OPEN_BOX_RE.search(secs["Acceptance criteria"]):
        out.append("body: '## Acceptance criteria' has no '- [ ]' item")
    hit = first_placeholder(text)
    if hit:
        out.append(f"body: line {hit[0]} is a template placeholder: {hit[1]}")
    out += pictures.read(text)[1]                               # SPEC-0787
    return out


def validate_spec_change(worktree, spec_write, idea) -> list:
    """Problems with what the writer left in `worktree` (empty = valid). Runs before any
    regeneration, so any changed path other than the spec file is a problem, generated files
    included. Edits to pre-existing untracked or ignored files are not detected."""
    worktree = Path(worktree)
    path, mode = spec_write["path"], spec_write["mode"]
    spec_id = spec_id_of(spec_write["number"])
    out = []
    if git.git(worktree, "merge-base", "--is-ancestor", spec_write["head_before"], "HEAD",
               check=False).returncode != 0:
        out.append("HEAD no longer descends from the commit the run started at "
                   "(the writer rewrote history)")
    changed = changed_paths(worktree, spec_write["head_before"], spec_write.get("untracked_before"))
    for p, st in sorted(changed.items()):
        if p == path:
            if st == "D":
                out.append(f"{path} was deleted")
        elif st == "D":
            out.append(f"{p} was deleted (only {path} may change)")
        else:
            out.append(f"{p} was changed (only {path} may change)")
    if path not in changed:
        out.append(f"no change made to {path}" if mode in ("revise", "amend")
                   else f"{path} was not created")
    f = worktree / path
    if changed.get(path) != "D" and path in changed and f.is_file():
        out += _content_problems(worktree, f.read_text(encoding="utf-8"), spec_id, idea,
                                 spec_write)
    return out


def verdict_problems(rr, spec_write) -> list:
    """Run-level problems: an error, a timeout, an unparseable verdict, or a `spec_path` that
    isn't the spec file."""
    if rr.timed_out:
        return ["the spec writer run timed out"]
    if rr.is_error or rr.exit_code != 0:
        return [f"the spec writer run failed (exit {rr.exit_code})"]
    if not rr.verdict_ok or not isinstance(rr.verdict, dict):
        return ["the spec writer returned no parseable verdict"]
    got = str(rr.verdict.get("spec_path") or "").strip()
    norm = posixpath.normpath(got) if got else ""
    if norm != spec_write["path"]:
        return [f"verdict spec_path {got!r} is not {spec_write['path']}"]
    return []


# ---- generated files, rollback, commit -----------------------------------------------------

def regenerate(worktree, entries, spec_write) -> tuple:
    """Run every project `merge.regenerate` command in order (`sh -c`, SPEC-0191's timeout).
    Returns `(problems, generated)`: a failing command or a changed path that is neither the
    spec file nor a declared `path` is a problem; `generated` = the declared paths that
    changed."""
    problems = []
    for e in entries or []:
        try:
            r = git._run(["sh", "-c", e["cmd"]], cwd=str(worktree), check=False,
                         timeout=git._DEFAULT_TIMEOUT)
        except git.GitError as err:
            problems.append(f"regenerate {e['path']}: {err.tail}")
            continue
        if r.returncode != 0:
            tail = git._tail((r.stdout or "") + (r.stderr or ""))
            problems.append(f"regenerate {e['path']} exited {r.returncode}: {tail}")
    declared = {e["path"] for e in entries or []}
    changed = changed_paths(worktree, spec_write["head_before"], spec_write.get("untracked_before"))
    for p in sorted(changed):
        if p != spec_write["path"] and p not in declared:
            problems.append(f"{p} was changed by regeneration but is not a declared generated path")
    return problems, sorted(p for p in changed if p in declared and p != spec_write["path"])


def rollback(worktree, spec_write) -> None:
    """Back to `head_before`; untracked files the run created are removed (recomputed now, so
    those a failing regenerate command made are included), worktree setup output stays."""
    created = [p for p in untracked(worktree)
               if p not in set(spec_write.get("untracked_before") or ())]
    git.git(worktree, "reset", "--hard", spec_write["head_before"])
    if created:
        git.git(worktree, "clean", "-f", "-d", "--", *created)


_FM_BLOCK_RE = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def supersede(worktree, original_rel, superseded_by) -> bool:
    """SPEC-0290: mark the original spec `superseded` by `superseded_by` and bump `updated`,
    rewriting only those front-matter lines (the body and every other key stay byte for byte).
    Idempotent: False when the file already says so. ValueError when it has no front matter."""
    path = Path(worktree) / original_rel
    text = path.read_text(encoding="utf-8")
    m = _FM_BLOCK_RE.match(text)
    if not m:
        raise ValueError(f"{original_rel}: no front matter")
    fm = split_frontmatter(text)[0] or {}
    today = dt.date.today().isoformat()
    if fm.get("status") == "superseded" and fm.get("superseded_by") == superseded_by:
        return False
    out, seen, in_old_by = [], set(), False
    for ln in m.group(1).split("\n"):
        key = ln.split(":", 1)[0] if re.match(r"[A-Za-z_]+:", ln) else None
        if in_old_by and key is None and re.match(r"\s|-", ln):
            continue                            # a block-list `superseded_by:` value line
        in_old_by = key == "superseded_by"
        if key == "status":
            out += ["status: superseded", f"superseded_by: {superseded_by}"]
        elif key == "updated":
            out.append(f"updated: {today}")
        elif key != "superseded_by":
            out.append(ln)
        seen.add(key)
    if "status" not in seen:
        raise ValueError(f"{original_rel}: no `status` in the front matter")
    if "updated" not in seen:
        out.append(f"updated: {today}")
    path.write_text("---\n" + "\n".join(out) + "\n---\n" + text[m.end():], encoding="utf-8")
    return True


def commit_staged(worktree, paths, message) -> str | None:
    """Stage exactly `paths` and commit; None when nothing changed against HEAD (the writer
    committed the file itself and regeneration changed nothing)."""
    git.git(worktree, "add", "--", *paths)
    if git.git(worktree, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return None
    git.git(worktree, "commit", "-q", "-m", message)
    return git.rev_parse(worktree)


# ---- prompt pieces -------------------------------------------------------------------------

def _repo_specs(cfg, project) -> tuple:
    """`(directory, readable)` of a project's specs; `(None, True)` for one without a repo."""
    from ..rules import INTERNAL_PROJECT, resolve_research_context
    from ..spec_scope import SPEC_DIR_REL
    from ..specs import _specs_dir
    try:
        if project == INTERNAL_PROJECT:
            directory = Path(_specs_dir(cfg))
        else:
            ctx = resolve_research_context(cfg, project)
            if not ctx.get("root"):
                return None, True
            directory = Path(ctx["root"]) / (ctx.get("spec_dir") or SPEC_DIR_REL)
            if not Path(ctx["root"]).is_dir():
                return directory, False
        if directory.exists():
            os.listdir(directory)
    except (OSError, ValueError, KeyError):
        return "unknown directory", False
    return directory, True


def _looked_in(cfg, index, project, here, sid, broken) -> list:
    """SPEC-0807: `<project> (<directory>)` for every repo a missing epic was looked for in."""
    from ..rules import INTERNAL_PROJECT
    number = sid.rpartition("-")[2]
    out = []
    for name in dict.fromkeys((project, INTERNAL_PROJECT, *index.registered)):
        if name == project:
            directory, readable = here, not broken
        else:
            directory, readable = _repo_specs(cfg, name)
            readable = readable and not any(
                s.startswith(f"project {name}:")
                or (Path(s).parent == Path(str(directory)) and Path(s).name.startswith(number))
                for s in index.unreadable_sources)
        if directory is not None:
            out.append(f"{name} ({directory}){'' if readable else ' unreadable'}")
    if "project registry" in index.unreadable_sources:
        out.append("(the project registry is unreadable)")
    return out


def find_epic(cfg, worktree, project, epic, task=None) -> tuple:
    """SPEC-0807: what the `:EPIC:` of an idea of `project` means: `(parent value, epic file)`,
    the value `<Project>/<id>` when the epic is in another repo. `project`'s specs are read from
    the worktree, the others' from their checkouts; `task` is the idea, for the Breakdown lines
    that name it. ValueError when there is no epic, or two, to use."""
    from .. import identity as ID
    index = ID.Index(cfg, breakdowns=False)
    here = Path(worktree) / "docs" / "specs"
    sid = ID._canon(epic)
    main = {k: index.specs.pop(k) for k in list(index.specs)
            if k[0] == project and k[1].startswith("SPEC-")}
    broken = False
    for f in sorted(here.glob("[0-9]*.md")):
        try:
            fm, body = split_frontmatter(f.read_text(encoding="utf-8"))
        except Exception:       # noqa: BLE001 - reported below when it may be the epic
            broken = broken or f.name.startswith(sid.rpartition("-")[2])
            continue
        if isinstance(fm, dict) and fm.get("id"):
            key = project, str(fm["id"])
            index.specs[key] = ID._Spec(*key, fm, body, f)
    listing = ID._listing_epics(index, task) if task is not None else []
    found = ID.resolve_epic(index, sid, project, listing)
    if len(found) > 1:
        names = " and ".join(f"{p}/{sid} ({index.specs[p, sid].path})" for p in found)
        raise ValueError(f":EPIC: {sid} is ambiguous: the Breakdowns of {names} both name the "
                         "idea; remove the line from one")
    old = main.get((project, sid))
    if (not any(e.id == sid for e in listing) and not index._is_epic((project, sid))
            and old is not None and old.fm.get("kind") == "epic"):
        # never another repo's epic in place of the project's own
        where, then = (("only on a live campaign's branch", "merge it, update this branch")
                       if old.branch_only else (f"in {project}'s main checkout", "update the branch"))
        raise ValueError(f":EPIC: {sid} is {where} ({old.path}) but not in the campaign's "
                         f"worktree: {then}, then resume")
    if not found:
        other = "".join(f"; {p}'s {s} is not kind: epic" for p, s in index.specs
                        if s == sid and not index._is_epic((p, s)))
        looked = ", ".join(_looked_in(cfg, index, project, here, sid, broken))
        raise ValueError(f":EPIC: {sid} not found in {looked}{other}")
    owner = found[0]
    value = sid if owner == project else f"{owner}/{sid}"
    return value, index.specs[owner, sid].path


def check_parent_schema(worktree, value) -> None:
    """SPEC-0807: ValueError when the repo's schema cannot hold the qualified `parent` `value`."""
    if not split_ref(value)[0]:
        return
    try:
        rule = _read_schema(worktree)["properties"][KEYS[1]]        # the `parent` rule
        ok = value in rule.get("enum", [value]) and re.search(rule.get("pattern", ""), value)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, re.error):
        return
    if not ok:
        schema = Path(worktree) / "docs" / "specs" / "spec.schema.json"
        raise ValueError(f"`parent: {value}` is rejected by {schema}: widen its `parent` "
                         "pattern, then resume")


def epic_context(worktree, epic, path=None) -> str:
    """The parent epic's text and its existing children's titles. `epic` is the `parent` value;
    a qualified one (SPEC-0807) names another repo, where `path` is the epic's file. ValueError
    when no spec with that id and `kind: epic` exists."""
    project, sid = split_ref(epic)
    here = Path(worktree) / "docs" / "specs"
    home = Path(path).parent if project else here
    epic_text, children = None, {}
    repos = [(home, sid)] + ([(here, epic)] if project else [])
    for directory, parent in repos:
        files = set(directory.glob("[0-9]*.md"))
        if project and directory == home:
            files.add(Path(path))
        for f in sorted(files):
            try:
                text = f.read_text(encoding="utf-8")
                fm, _ = split_frontmatter(text)
            except Exception:
                continue
            if not isinstance(fm, dict):
                continue
            if directory == home and fm.get("id") == sid and fm.get("kind") == "epic":
                epic_text = (fm.get("title"), text)
            elif link_value(fm, "parent") == parent:
                children[f] = f"- {fm.get('id')}: {fm.get('title')}"
    if epic_text is None:
        raise ValueError(f":EPIC: {epic} not found in {home}")
    where = (f" That epic is in the project {project}, another repository; keep the project in "
             "the value." if project else "")
    return (f"## Parent epic {epic}: {epic_text[0]}\n\n"
            f"This idea is a child of the epic {epic}: the spec's front matter must carry "
            f"`parent: {epic}`.{where}\n\nSpecs already under this epic:\n"
            + ("\n".join(children.values()) if children else "(none yet)")
            + f"\n\nThe epic's text:\n\n{epic_text[1]}")


def write_problems_text(brief) -> str:
    problems = (brief or {}).get("write_problems") or []
    if not problems:
        return "No earlier attempt of yours was rejected."
    return ("Your last attempt was rejected. Fix every problem:\n"
            + "\n".join(f"- {p}" for p in problems))


def _link_rules(spec_write, links) -> list:
    """The "`key: value`" items of `links` this repo's schema can hold."""
    return [f"`{k}: {v}`" for k, v in links.items() if v and _asks(spec_write, k, v)]


def write_rules(mode, spec_write, idea, brief) -> str:
    path = spec_write["path"]
    epic = _parent_of(spec_write, idea)
    if mode == "write":
        request_only = bool((idea or {}).get("request_only"))
        fm = [f"`id: {spec_id_of(spec_write['number'])}`", "`status: proposed`",
              "`owner: user`", "`kind: feature`", "`title`", "`created` (today, YYYY-MM-DD)"]
        source = [] if request_only else _link_rules(
            spec_write, {"source_idea": (idea or {}).get("id")})
        fm[2:2] = source
        req = (idea or {}).get("source_request")
        if req:
            fm.insert(2 + len(source), f"`source_request: {req}`")
        fm += _link_rules(spec_write, {"parent": epic or NONE})
        must = _must_depend(spec_write.get("must_depend_on"))
        if must:                                            # SPEC-0423
            fm.append("`depends_on` must include: " + ", ".join(
                f"{sid} (prerequisite {ref})" if sid != ref else sid for sid, ref in must))
        summary_note = ""
        if request_only:                                    # SPEC-0541
            summary_note = (
                " The front matter has no `source_idea` key. The Context section is the public "
                "summary in the idea JSON `summary` field, which is the only input: no private "
                "log or open questions exist.")
        elif req:
            summary_note = (
                " The Context section is the public summary in the idea JSON `summary` field "
                "for that request, the text other people have seen; the private log and open "
                "questions stay available for the rest of the spec and are not a replacement "
                "for that summary."
            )
        else:
            summary_note = " The front matter has no `source_request` key."
        return (f"Write mode: create exactly `{path}`, following the template. Its front matter "
                f"carries {', '.join(fm)} and no keys the schema does not know.{summary_note} "
                f"Required sections: {', '.join(REQUIRED_HEADINGS)} (and Definition of done). "
                f"{_REMAINDERS_RULE}")
    if mode == "split":
        sp = spec_write["split"]
        efm = spec_write["expected_fm"]
        fm = [f"`id: {efm['id']}`", f"`status: {efm['status']}`", f"`kind: {efm['kind']}`",
              "`owner: user`", "`title`", "`created` (today, YYYY-MM-DD)",
              f"`supersedes: {json.dumps(efm['supersedes'])}`",
              f"`depends_on: {json.dumps(efm['depends_on'])}`"]
        links = _split_links(spec_write)
        if efm.get("source_request"):
            fm.append(f"`source_request: {efm['source_request']}`")
        fm += _link_rules(spec_write, links)
        if not raw_value(links, "source_idea"):
            fm.append("no `source_idea` key")
        others = "\n".join(f"- part {i}: {o['title']} — {o['scope']}"
                           for i, o in enumerate(sp["parts"], 1) if i != sp["k"])
        carry = ("Copy every line of the original's `## Split remainders` section into this part."
                 if sp["k"] == 1 else
                 "Copy no line of the original's `## Split remainders` section (part 1 carries them).")
        return (f"Split mode: create exactly `{path}`: part {sp['k']} of {sp['n']} of the spec "
                f"{sp['original']}, which is being replaced by its parts. Your scope: "
                f"{sp['parts'][sp['k'] - 1]['scope']}\nThe other parts of the split get no "
                "`## Split remainders` line, and each is listed under Non-goals as \"part of the "
                f"split of {sp['original']}\":\n{others}\nCarry over only this part's Context, "
                "Design, acceptance criteria and Test plan items from the original spec text, "
                f"following the template. Its front matter carries exactly {', '.join(fm)} and no "
                "keys the schema does not know. Required sections: "
                f"{', '.join(REQUIRED_HEADINGS)} (and Definition of done). {carry} "
                f"{_REMAINDERS_RULE}")
    if mode == "amend":
        add = _link_rules(spec_write, _amend_links(
            spec_write.get("fm_before"), _amend_idea(spec_write, idea),
            raw_value(spec_write, "parent")))
        allowed = (f" You may add the absent {' and '.join(add)} (and nothing else besides "
                   "`updated`)." if add else "")
        return (f"Amend mode: edit only `{path}`; leave every existing front-matter key and value "
                f"unchanged except `updated`.{allowed} Address every finding in the brief. "
                f"{_REMAINDERS_RULE}")
    request_only = bool((idea or {}).get("request_only"))   # SPEC-0541
    kept = "`source_request`" if request_only else "`source_idea`"
    rules = (f"Revise mode: edit only `{path}`; keep its id, {kept} and "
             "`status: proposed`; address every must_fix and major finding in the brief. "
             f"{_REMAINDERS_RULE}")
    links = {"parent": epic or NONE}
    if request_only:
        rules += " The front matter has no `source_idea` line."
    else:
        links = {"source_idea": (idea or {}).get("id"), **links}
    lines = _link_rules(spec_write, links)
    if lines:
        rules += f" Keep or add {' and '.join(lines)}."
    if (idea or {}).get("source_request") and not request_only:
        rules += " Keep `source_request` when the idea has one."
    splits = len((brief or {}).get("suggested_splits") or [])
    if splits:
        least = f" (at least {splits - 1} new lines)" if splits >= 2 else ""
        rules += (" The review suggests splitting: narrow the spec to the first suggested split "
                  "(or the one a human note names) and add one `## Split remainders` line for each "
                  f"other suggested split{least}. These suggested splits have no spec yet, so they "
                  "are not siblings.")
    return rules
