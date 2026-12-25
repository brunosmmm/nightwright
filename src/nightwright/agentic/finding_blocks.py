"""SPEC-0657: splits a finding's `problem` and `fix` text into prose and unified diffs, and the
problem's prose into its first sentence and the rest. Pure: text in, plain data out."""
from __future__ import annotations

import re

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_HEADER = re.compile(r"^(diff --git |index [0-9a-f]+\.\.|--- |\+\+\+ |(new|deleted) file mode \d+|(old|new) mode \d+"
                     r"|(dis)?similarity index \d+%|(rename|copy) (from|to) )")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
# a sentence end at least 20 characters in, then white space and a capital or a backtick
_END = re.compile(r"[.!?](?=\s+[A-Z`])")
_LEAD_MIN = 20


def _body(lines, i, old, new, a, b):
    """The rows of the hunk whose body starts at `lines[i]`, and the index after it."""
    rows = []
    while i < len(lines) and (a > 0 or b > 0 or lines[i].startswith("\\")):
        line = lines[i]
        if not line:                                     # empty, and followed by a body line
            j = i
            while j < len(lines) and not lines[j]:
                j += 1
            if j == len(lines) or lines[j][0] not in "+- \\":
                break
            line = " "
        op = line[0]
        if op == "\\":
            i += 1
            continue
        if op not in "+- " or (op != "+" and a <= 0) or (op != "-" and b <= 0):
            break
        rows.append({"op": op, "old": None if op == "+" else old,
                     "new": None if op == "-" else new, "text": line[1:]})
        if op != "+":
            old, a = old + 1, a - 1
        if op != "-":
            new, b = new + 1, b - 1
        i += 1
    return rows, i


def _path(line) -> str | None:
    path = line[4:].split("\t")[0].strip()
    if path == "/dev/null" or not path:
        return None
    return path[2:] if path[:2] in ("a/", "b/") else path


def _file_name(header) -> str | None:
    old = new = None
    for line in header:
        if line.startswith("--- "):
            old = _path(line)
        elif line.startswith("+++ "):
            new = _path(line)
    return new or old


def split(text, only=None) -> list:
    """`text` as ordered `{"type": "prose", "text"}` and `{"type": "diff", "files"}` blocks.
    `only` names the file of a diff whose header names none."""
    lines = str(text or "").split("\n")
    blocks, prose, i = [], [], 0
    fenced = False                                       # inside a diff's code fence

    def flush():
        joined = "\n".join(prose).strip("\n")
        prose.clear()
        if joined.strip():
            blocks.append({"type": "prose", "text": joined})

    while i < len(lines):
        m = _HUNK.match(lines[i])
        if not m:
            prose.append(lines[i])
            i += 1
            continue
        old, a, new, b = (int(m[k]) if m[k] is not None else 1 for k in (1, 2, 3, 4))
        rows, end = _body(lines, i + 1, old, new, a, b)
        if not rows:                                     # a quoted header with no body: prose
            prose.append(lines[i])
            i += 1
            continue
        if lines[i][m.end():].strip():                   # git's function context, shown with the hunk
            rows[0]["context"] = lines[i][m.end():].strip()
        header = []
        while prose and _HEADER.match(prose[-1]):
            header.insert(0, prose.pop())
        opened = bool(prose and _FENCE.match(prose[-1]))
        if opened:
            prose.pop()
        name = _file_name(header)
        if not opened and not any(p.strip() for p in prose):
            prose.clear()                                # blank lines between hunks: the same diff
        if prose:
            fenced = opened
        else:
            fenced = fenced or opened
        if not prose and blocks and blocks[-1]["type"] == "diff":
            files = blocks[-1]["files"]                  # nothing between: the same diff goes on
            if not header:
                name = files[-1]["name"]
        else:
            flush()
            blocks.append({"type": "diff", "files": []})
            files = blocks[-1]["files"]
        name = name or only
        if not files or files[-1]["name"] != name:
            files.append({"name": name, "added": 0, "removed": 0, "hunks": []})
        files[-1]["hunks"].append(rows)
        files[-1]["added"] += sum(r["op"] == "+" for r in rows)
        files[-1]["removed"] += sum(r["op"] == "-" for r in rows)
        i = end
        if fenced and i < len(lines) and _FENCE.match(lines[i]):
            i, fenced = i + 1, False                     # the closing fence
    flush()
    return blocks


def lead_rest(prose) -> tuple:
    """`(first sentence, the remaining prose)`."""
    for m in _END.finditer(prose):
        if m.end() >= _LEAD_MIN:
            return prose[:m.end()].strip(), prose[m.end():].strip()
    return prose.strip(), ""


def blocks(problem, fix, files=()) -> dict:
    """The additive fields of one `flow.findings[]` item."""
    only = files[0] if len(files) == 1 else None
    found = split(problem, only)
    lead, rest = lead_rest("\n\n".join(b["text"].strip() for b in found if b["type"] == "prose"))
    return {"lead": lead, "rest": rest,
            "diffs": [{"files": b["files"]} for b in found if b["type"] == "diff"],
            "fix_blocks": split(fix, only)}
