"""SPEC-0677: the one reader of the link fields (`source_idea`, `parent`, `:EPIC:`).

The literal `none` records a decided absence. Every reader that treats a link field as an id goes
through `link_value`; only `nightwright.identity` tells `none` from a missing link.

SPEC-0738: also the link conflicts both linters and the queue report, with the Breakdown reader and
the spec normalization they rest on. Only the standard library and `yaml` are imported, never the
package: `tools/spec_lint.py` loads this file by path. The front matter splitter and the post-merge
module are passed in."""
import re

import yaml

NONE = "none"
KEYS = ("source_idea", "parent")
# SPEC-0726, SPEC-0730: `nw queue add`, `nw spec new` and `nw spec reserve` refuse a missing or
# conflicting link on an item created on or after this day; an older or undated one passes with a
# warning. Read at call time (tests move it).
LINKS_REQUIRED_FROM = "2026-12-28"


def raw_value(mapping, key) -> str:
    """The stripped text of a link field, `none` included; "" when absent."""
    return str((mapping or {}).get(key) or "").strip()


def is_none(mapping, key) -> bool:
    """The absence was decided: the value is the literal `none`."""
    return raw_value(mapping, key).lower() == NONE


# SPEC-0807: `<Project>/<id>`, a `parent` in another project's repo. `spec.schema.json` holds the
# same form.
_QUALIFIED_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Z][A-Z0-9]*-[0-9]{4})")


def split_ref(value) -> tuple:
    """`(project, id)` of a qualified value, else `(None, value)`."""
    text = str(value or "").strip()
    m = _QUALIFIED_RE.fullmatch(text)
    return (m.group(1), m.group(2)) if m else (None, text)


def link_value(mapping, key) -> str | None:
    """The stripped value of a link field, or None when it is absent or `none`."""
    value = raw_value(mapping, key)
    return None if not value or value.lower() == NONE else value


def missing_link_keys(mapping) -> list:
    """SPEC-0707: the required link keys a spec lacks (line absent or value empty). `source_idea`
    is not required beside a `source_request`, nor `parent` on an epic."""
    exempt = {"source_idea": bool(raw_value(mapping, "source_request")),
              "parent": raw_value(mapping, "kind") == "epic"}
    return [k for k in KEYS if not exempt[k] and not raw_value(mapping, k)]


def missing_link_message(key) -> str:
    return f"missing '{key}' (write `{key}: {NONE}` to record that there is none)"


# ---- Breakdown bullets --------------------------------------------------------------------------

_BULLET_RE = re.compile(r"^\s*-\s*(?:\[[ xX]\]\s*)?(.+?)\s*$")
_BULLET_START_RE = re.compile(r"^\s*-\s")
_H2_RE = re.compile(r"^##\s+(.*?)\s*$")


def merge_wrapped_lines(text):
    """Collapse a hand-wrapped bullet list into one logical line per bullet: a non-blank line
    that doesn't itself start a new bullet (`- …`) is a wrapped continuation of the previous
    line, joined with a space rather than silently dropped (bug found in real specs — e.g.
    EXAMPLE-0030's Goals section wraps `- Every batch … and the\n  consumer PR fan-in row …`
    across two physical lines; same shape as export_schemes.canonical._merge_wrapped_lines,
    duplicated there to keep export_schemes decoupled). Blank lines reset continuation (they
    mark a paragraph break)."""
    out = []
    for raw in (text or "").splitlines():
        stripped = raw.strip()
        if not stripped:
            out.append("")
            continue
        if _BULLET_START_RE.match(raw) or not out or not out[-1]:
            out.append(stripped)
        else:
            out[-1] = f"{out[-1]} {stripped}"
    return out


def bullet_items(section_text):
    """Bullet lines of a '## Section' body, checkbox/markup stripped, in order."""
    items = []
    for line in merge_wrapped_lines(section_text):
        m = _BULLET_RE.match(line)
        if m:
            items.append(m.group(1))
    return items


# SPEC-0576: `existing IDEA-NNN` (optionally `existing idea IDEA-NNN` / ``existing `IDEA-NNN` ``)
# names an idea already captured, in any org file; the bullet then seeds nothing. SPEC-0586:
# `existing` must be a standalone word: `pre-existing` / `non-existing` / `preexisting` don't match.
_EXISTING_IDEA_RE = re.compile(r"(?<![\w-])existing\s+(?:idea\s+)?`?(IDEA-\d+)\b", re.IGNORECASE)


def parse_breakdown_existing(item: str) -> str | None:
    """SPEC-0576: the upper-cased id of the first `existing IDEA-NNN` in a Breakdown bullet
    (any case; optional `idea` word and backticks), else None. A bare mention of an id
    (`supersedes IDEA-12`) is not a match, nor is a hyphen- or word-joined `existing`
    (`pre-existing IDEA-12`, SPEC-0586)."""
    m = _EXISTING_IDEA_RE.search(item or "")
    return m.group(1).upper() if m else None


# ---- conflicting links (SPEC-0738) --------------------------------------------------------------

_ID_PARTS_RE = re.compile(r"([A-Z0-9]+)-0*(\d+)")


def id_key(raw) -> str:
    """An id without case or zero padding, for comparison."""
    value = str(raw or "").strip().upper()
    m = _ID_PARTS_RE.fullmatch(value)
    return f"{m.group(1)}-{m.group(2)}" if m else value


def breakdown_ideas(body) -> set:
    """The `id_key`s of the ideas the Breakdown of an epic's `body` names."""
    inside, lines = False, []
    for line in (body or "").splitlines():
        h = _H2_RE.match(line)
        if h:
            inside = h.group(1) == "Breakdown / sub-specs"
            if inside:
                lines = []
        elif inside:
            lines.append(line)
    named = map(parse_breakdown_existing, bullet_items("\n".join(lines)))
    return {id_key(n) for n in named if n}


def link_conflicts(specs) -> list:
    """The conflicting links among `specs`, the `(file, front matter, body)` of one set (a
    repository's `docs/specs/`, or one outbox project directory). A finding is
    `{child, files, message}`: `files` are those involved, the one to report it on first, and
    `child` is the spec whose `parent` differs, or None for two epics naming one idea."""
    specs = [s for s in specs if isinstance(s[1], dict)]
    named: dict = {}                                    # idea key -> [(epic id, file)]
    for file, fm, body in specs:
        if raw_value(fm, "kind") == "epic":
            for idea in breakdown_ideas(body):
                named.setdefault(idea, []).append((raw_value(fm, "id") or file, file))

    def listed(epics):
        return " and ".join(f"{epic} ({file})" for epic, file in epics)

    out = []
    for idea, epics in sorted(named.items()):
        if len(epics) > 1:
            label = "IDEA-" + idea.partition("-")[2].zfill(3)
            out.append({"child": None, "files": [file for _, file in epics],
                        "message": f"{label} is named by the Breakdowns of {listed(epics)}: "
                                   "remove the Breakdown line from all but one"})
    for file, fm, _body in specs:
        source, parent = link_value(fm, "source_idea"), raw_value(fm, "parent")
        if raw_value(fm, "kind") == "epic" or not source or not parent:
            continue
        others = [e for e in named.get(id_key(source), ()) if id_key(e[0]) != id_key(parent)]
        if others:
            out.append({"child": file, "files": [file, *(f for _, f in others)],
                        "message": f"`parent: {parent}` conflicts with the Breakdown of "
                                   f"{listed(others)}, which names {source}: correct `parent:` "
                                   "or remove the Breakdown line"})
    return out


# ---- what an implementer may change (SPEC-0186; moved here by SPEC-0738) ------------------------

_ALLOWED_SUBSECTION_RE = re.compile(r"^###\s+(Test record|As shipped)\b", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s")
_TICK_RE = re.compile(r"^(\s*[-*]\s+)\[[xX]\]")


def normalize_spec(text: str, split_frontmatter, postmerge, *, drop: tuple = ()) -> str:
    """The spec with every change an implementer is allowed to make erased: frontmatter
    `status` / `updated`, checkbox ticks, `### Test record` / `### As shipped` subsections and
    the `## Clock Log` section. Two specs normalize equal ⇔ no governing text changed.
    `drop` names more frontmatter keys to ignore (a renumbered spec's `id`). `postmerge` is
    `nightwright.postmerge`, or None in a tree without it."""
    fm, body = split_frontmatter(text)
    if fm is None:
        fm, body = {}, text
    skip = {"status", "updated", *drop}
    fm = {k: v for k, v in fm.items() if k not in skip}
    out = ["---", yaml.safe_dump(fm, sort_keys=True, default_flow_style=False).strip(), "---"]
    skip_level = None          # heading level whose section we are skipping
    lines = body.splitlines()
    # SPEC-0675: the queue's post-merge lines, and a section holding nothing else
    section = postmerge.section_indexes(lines, postmerge.HEADING) if postmerge else []
    queued = {i for i in section if postmerge.parse_line(lines[i])}
    if queued and all(i in queued or not lines[i].strip() for i in section[1:]):
        queued.add(section[0])
    for i, line in enumerate(lines):
        if i in queued:
            continue
        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            if skip_level is not None and level <= skip_level:
                skip_level = None
            if skip_level is None:
                if level == 3 and _ALLOWED_SUBSECTION_RE.match(line):
                    skip_level = 3
                    continue
                if level == 2 and line.strip().lower() == "## clock log":
                    skip_level = 2
                    continue
        if skip_level is not None:
            continue
        out.append(_TICK_RE.sub(r"\1[ ]", line).rstrip())
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def unstamp(text: str, stamped) -> str:
    """SPEC-0702: `text` with the ids the close step itself wrote on `## Split remainders` lines
    removed. `stamped` holds `(idea id, title)`; only exactly `ID — title` is undone."""
    lines, inside = text.split("\n"), False
    for i, line in enumerate(lines):
        if line.startswith("## "):
            inside = line.strip() == "## Split remainders"
        if not inside:
            continue
        for idea_id, title in stamped:
            prefix = f"- {idea_id} — "
            if not line.startswith(prefix):
                continue
            rest = line[len(prefix):].strip()
            head = rest.split(" — ")[0].removesuffix(" —").strip()
            whole = " — " in rest or rest.endswith(" —")
            if head == title or (not whole and head and title.startswith(head)):
                lines[i] = "- " + line[len(prefix):]
    return "\n".join(lines)
