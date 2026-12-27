"""The `nw-picture` block (SPEC-0787): find it in Markdown, check it, return its content.

The one reader behind the queue's checks, both linters, the idea Summary writer and the
dashboard's data. Standard library and PyYAML only, so `tools/spec_lint.py` can load it by path.
It never raises on bad input, and it returns author text unchanged (nothing here is HTML).
"""
from __future__ import annotations

import re
from typing import NamedTuple

INFO = "nw-picture"
MAX_BLOCK = 8000

_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^ {0,3}#{2,3}(?:[ \t]+(.*))?$")
_SHIPPED_RE = re.compile(r"As shipped\b", re.IGNORECASE)
_MARKS = ("new", "changed", "removed")
_LOOKS = ("color", "colour", "style", "size", "width", "height", "x", "y", "position", "col",
          "row", "shape", "at")


class _Fence(NamedTuple):
    start: int          # 0-based index of the opening line
    end: int | None     # index of the closing line, None when never closed
    indent: int
    marker: str
    closer: str
    info: str           # first word of the info string
    shipped: bool       # inside an `As shipped` section
    nested: tuple       # indexes of `nw-picture` openers inside another fence


def _opener(line):
    """`(indent, marker, first info word)` when `line` opens a fence (CommonMark), else None."""
    m = _FENCE_RE.match(line)
    if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
        return None
    words = m.group(3).split()
    return len(m.group(1)), m.group(2), words[0] if words else ""


def _fences(lines):
    shipped, i = False, 0
    while i < len(lines):
        heading = _HEADING_RE.match(lines[i])
        if heading:
            shipped = bool(_SHIPPED_RE.match(heading.group(1) or ""))
        found = _opener(lines[i])
        if not found:
            i += 1
            continue
        indent, marker, info = found
        close = re.compile(rf"^ {{0,3}}({marker[0]}{{{len(marker)},}})[ \t]*$")
        end, closer = None, ""
        for j in range(i + 1, len(lines)):
            m = close.match(lines[j])
            if m:
                end, closer = j, m.group(1)
                break
        nested = ()
        if info != INFO:
            body = range(i + 1, len(lines) if end is None else end)
            nested = tuple(k for k in body if (_opener(lines[k]) or ("", "", ""))[2] == INFO)
        yield _Fence(i, end, indent, marker, closer, info, shipped, nested)
        i = len(lines) if end is None else end + 1


# ---- the block's content --------------------------------------------------------------------

def _keys(errors, where, value, allowed):
    for key in value:
        if key not in allowed:
            look = ": the dashboard decides the look" if key in _LOOKS else ""
            errors.append(f"{where}unknown key `{str(key)[:40]}`{look}")


def _text(errors, where, field, value, limit):
    """Whether `value` is a single-line string of 1 to `limit` characters."""
    if not isinstance(value, str) or value.splitlines() not in ([], [value]):
        errors.append(f"{where}`{field}` must be a single-line string")
    elif not value.strip():
        errors.append(f"{where}`{field}` is empty")
    elif len(value) > limit:
        errors.append(f"{where}`{field}` is longer than {limit} characters")
    else:
        return True
    return False


def _required(errors, where, value, field, limit):
    if field not in value:
        errors.append(f"{where}`{field}` is missing")
        return False
    return _text(errors, where, field, value[field], limit)


def _optional(errors, where, value, field, limit):
    if field in value:
        _text(errors, where, field, value[field], limit)


def _mark(errors, where, value):
    if "mark" in value and value["mark"] not in _MARKS:
        errors.append(f"{where}`mark` must be one of {', '.join(_MARKS)}")


def _list(errors, where, value, field, low, high):
    """`value[field]` when it is a list, with a problem for a count outside `low`..`high`."""
    got = value.get(field)
    if not isinstance(got, list):
        errors.append(f"{where}`{field}` must be a list of {low} to {high} entries")
        return []
    if not low <= len(got) <= high:
        errors.append(f"{where}`{field}` has {len(got)} entries; it takes {low} to {high}")
    return got


def _unique(errors, where, names, field):
    for name in sorted({n for n in names if names.count(n) > 1}):
        errors.append(f"{where}the name `{name}` is used twice in `{field}`")


def _items(errors, where, picture, field, low, high, allowed):
    """The names of a `parts` or `records` list, each entry checked."""
    names = []
    for n, item in enumerate(_list(errors, where, picture, field, low, high), 1):
        at = f"{where}{field} entry {n}, "
        if not isinstance(item, dict):
            errors.append(f"{at}it must be a mapping with a `name`")
            continue
        _keys(errors, at, item, allowed)
        if _required(errors, at, item, "name", 40):
            names.append(item["name"])
        _mark(errors, at, item)
        for field_name, limit in (("says", 60), ("file", 120), ("where", 60)):
            if field_name in allowed:
                _optional(errors, at, item, field_name, limit)
        if "fields" in allowed and "fields" in item:
            for entry in _list(errors, at, item, "fields", 0, 6):
                _text(errors, at, "fields", entry, 60)
    _unique(errors, where, names, field)
    return names


def _links(errors, where, picture, names):
    if "links" not in picture:
        return
    for n, link in enumerate(_list(errors, where, picture, "links", 0, 20), 1):
        at = f"{where}links entry {n}, "
        if not isinstance(link, list) or len(link) not in (2, 3):
            errors.append(f"{at}it must be [from, to] or [from, to, label]")
            continue
        ends = [end for end, field in zip(link, ("from", "to"))
                if _text(errors, at, field, end, 40)]
        for end in ends:
            if end not in names:
                errors.append(f"{at}`{end}` names nothing in this picture")
        if len(ends) == 2 and ends[0] == ends[1]:
            errors.append(f"{at}`{ends[0]}` is linked to itself")
        if len(link) == 3 and _text(errors, at, "label", link[2], 40) and len(link[2].split()) > 4:
            errors.append(f"{at}`label` is longer than 4 words")


def _design_change(errors, where, picture):
    _keys(errors, where, picture, ("type", "title", "parts", "links", "inside"))
    _optional(errors, where, picture, "inside", 40)
    names = _items(errors, where, picture, "parts", 3, 10, ("name", "mark", "says", "file"))
    _links(errors, where, picture, names)


def _stored_data(errors, where, picture):
    _keys(errors, where, picture, ("type", "title", "records", "links"))
    names = _items(errors, where, picture, "records", 2, 8, ("name", "where", "fields", "mark"))
    _links(errors, where, picture, names)


def _order_of_events(errors, where, picture):
    _keys(errors, where, picture, ("type", "title", "actors", "steps"))
    actors = []
    for n, actor in enumerate(_list(errors, where, picture, "actors", 2, 4), 1):
        if _text(errors, f"{where}actors entry {n}, ", "name", actor, 40):
            actors.append(actor)
    _unique(errors, where, actors, "actors")
    for n, step in enumerate(_list(errors, where, picture, "steps", 3, 9), 1):
        at = f"{where}steps entry {n}, "
        if not isinstance(step, dict):
            errors.append(f"{at}it must be a mapping")
            continue
        here = "at" in step
        ends = ("at",) if here else ("from", "to")
        _keys(errors, at, step, ("from", "to", "at", "says", "mark"))
        if here and ("from" in step or "to" in step):
            errors.append(f"{at}it takes `at`, or `from` and `to`, not both")
        found = [step[e] for e in ends if _required(errors, at, step, e, 40)]
        for end in found:
            if end not in actors:
                errors.append(f"{at}`{end}` is not an actor of this picture")
        if len(found) == 2 and found[0] == found[1]:
            errors.append(f"{at}`from` and `to` are the same actor")
        _required(errors, at, step, "says", 60)
        _mark(errors, at, step)


_TYPES = {"design change": _design_change, "stored data": _stored_data,
          "order of events": _order_of_events}


def _picture(errors, where, picture):
    if not isinstance(picture, dict):
        errors.append(f"{where}it must be a mapping")
        return
    _required(errors, where, picture, "title", 70)
    kind = picture.get("type")
    check = _TYPES.get(kind) if isinstance(kind, str) else None
    if check is None:
        errors.append(f"{where}`type` must be one of {', '.join(_TYPES)}")
    else:
        check(errors, where, picture)


def _check(body, line):
    """`(content, problems)` of one block's YAML; `line` is the opener's line number."""
    import yaml

    if len(body) > MAX_BLOCK:
        return None, [f"the content is longer than {MAX_BLOCK} characters"]
    try:
        data = yaml.safe_load(body)
    except Exception as e:                  # YAMLError, and ValueError/RecursionError from it
        mark = getattr(e, "problem_mark", None)
        at = f" at line {line + mark.line + 1}" if mark else ""
        why = " ".join(str(getattr(e, "problem", None) or e).split())
        return None, [f"not valid YAML{at} ({why})"]
    if not isinstance(data, dict):
        return None, ["the content must be a mapping with `part`"]
    errors = []
    _keys(errors, "", data, ("part", "picture", "pictures"))
    _required(errors, "", data, "part", 40)
    pictures = []
    if ("picture" in data) == ("pictures" in data):
        errors.append("it takes exactly one of `picture: none` and `pictures`")
    elif "picture" in data:
        if data["picture"] != "none":
            errors.append("`picture` can only be `none`")
    else:
        pictures = _list(errors, "", data, "pictures", 1, 2)
        for n, picture in enumerate(pictures, 1):
            _picture(errors, f"picture {n}, ", picture)
    if errors:
        return None, errors
    return {"part": data["part"], "pictures": pictures}, []


# ---- the public reader ----------------------------------------------------------------------

def read(text) -> tuple:
    """`(content, problems)` of the Markdown `text`.

    `content` is `{"part", "pictures"}` of the effective block (the one under As shipped, else
    the other), or None when there is no block or that one has a problem. `problems` covers all
    blocks, one sentence each."""
    if not isinstance(text, str) or INFO not in text:
        return None, []
    lines = text.splitlines()
    problems, places = [], {False: [], True: []}
    for fence in _fences(lines):
        if fence.info != INFO:
            continue
        number = fence.start + 1
        if fence.end is None:
            content, errors = None, ["the block is never closed"]
        else:
            body = [re.sub(rf"^ {{0,{fence.indent}}}", "", ln)
                    for ln in lines[fence.start + 1:fence.end]]
            content, errors = _check("\n".join(body), number)
        if places[fence.shipped]:
            where = "inside" if fence.shipped else "outside"
            errors = errors + [f"a second block {where} an As shipped section; at most one is "
                               "allowed there"]
        places[fence.shipped].append(content)
        problems += [f"{INFO} block at line {number}: {error}." for error in errors]
    effective = places[True] or places[False]
    return (effective[0] if len(effective) == 1 else None), problems


def _matches(path, file) -> bool:
    """Whether `path` is `file` (a path or a file name) or lies under the folder `file`."""
    return f"/{path}".endswith(f"/{file}") or f"/{file}/" in f"/{path}"


def compare(content, changed, files) -> list:
    """SPEC-0791: where the files and marks of the `design change` pictures in `content` (as
    `read` returns it) disagree with the files that changed, one sentence each. `changed` maps a
    path to `A`, `M` or `D`; `files` lists the project's current files."""
    out = []
    for picture in (content or {}).get("pictures") or []:
        if picture["type"] != "design change":
            continue
        for part in picture["parts"]:
            name, written = part["name"], part.get("file", "")
            file = written.rstrip("/")
            if not file:
                continue
            touched = any(_matches(p, file) for p in changed)
            if not touched and not any(_matches(p, file) for p in files):
                line = f"`{name}`: `{written}` matches no file of the project."
            elif "mark" in part and not touched:
                line = f"`{name}` is marked {part['mark']}, but no changed file matches `{written}`."
            elif "mark" not in part and touched:
                line = f"`{name}` has no mark, but a file matching `{written}` changed."
            else:
                continue
            if line not in out:
                out.append(line)
    return out


def strip(text: str) -> str:
    """`text` without its `nw-picture` blocks; examples inside other fences stay. Of a block that
    is never closed only the opening line goes, so the prose after it is not lost."""
    while text and INFO in text:
        lines = text.splitlines(keepends=True)
        drop = set()
        for fence in _fences([ln.rstrip("\r\n") for ln in lines]):
            if fence.info == INFO:
                drop.update(range(fence.start, (fence.start if fence.end is None
                                                else fence.end) + 1))
        if not drop:
            break
        text = "".join(ln for i, ln in enumerate(lines) if i not in drop)
    return text


def sketch_problems(text: str) -> list:
    """A problem for each `nw-picture` fence in Markdown that the org conversion cannot store as
    written: not opened and closed by exactly three backticks, or inside another fence."""
    if not text or INFO not in text:
        return []
    out = []
    for fence in _fences(text.splitlines()):
        if fence.info == INFO and (fence.marker, fence.closer) != ("```", "```"):
            out.append(f"{INFO} fence at line {fence.start + 1}: a Summary stores it only when "
                       "it is opened and closed by exactly three backticks.")
        out += [f"{INFO} fence at line {k + 1}: a Summary cannot store it inside another fence."
                for k in fence.nested]
    return out
