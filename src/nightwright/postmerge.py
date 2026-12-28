"""Post-merge acceptance criteria (SPEC-0675): the one parser of the `(post-merge)` marker and
the `## Post-merge checks` section, shared by `nw`, `tools/spec_lint.py` (which loads this file
by path) and the close step. Standard library only, so that loading it needs no install.

`AC<n>` is the 1-based position of a task bullet in Acceptance criteria. Fenced code blocks are
never read, so a spec may show the forms it describes."""
import fnmatch
import hashlib
import re
import shlex

HEADING = "Post-merge checks"
MARKER = "(post-merge)"

_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_H2_RE = re.compile(r"^##\s+(.*?)\s*$")
_HEADING_RE = re.compile(r"^#{1,2}\s")
_BOX_RE = re.compile(r"^(\s*)-\s+\[([ xX])\]\s*(.*)$")
_PENDING_RE = re.compile(r"- (AC[1-9]\d*) — pending — (\S+) — (\S.*)")
_RESULT_RE = re.compile(r"- (AC[1-9]\d*) — (passed|failed) (\d{4}-\d{2}-\d{2}) — (\S+) — "
                        r"(\S.*?) — evidence: (\S.*)")
_AC_LINE_RE = re.compile(r"- AC\d")


def one_line(text) -> str:
    return " ".join(str(text or "").split())


def section_indexes(lines, title) -> list[int]:
    """Indexes of the lines of the `## title` section(s), the heading first; fenced lines are
    skipped."""
    out, inside, fence = [], False, False
    for i, line in enumerate(lines):
        if _FENCE_RE.match(line):
            fence = not fence
            continue
        if fence:
            continue
        if _HEADING_RE.match(line):
            h = _H2_RE.match(line)
            inside = bool(h) and h.group(1) == title
        if inside:
            out.append(i)
    return out


def parse_line(line) -> dict | None:
    """The entry of one section line in either of its two forms, else None."""
    line = line.rstrip()
    m = _PENDING_RE.fullmatch(line)
    if m:
        key, campaign, how = m.groups()
        return {"key": key, "state": "pending", "date": None, "campaign": campaign, "how": how,
                "evidence": None, "line": line}
    m = _RESULT_RE.fullmatch(line)
    if m:
        key, state, date, campaign, how, evidence = m.groups()
        return {"key": key, "state": state, "date": date, "campaign": campaign, "how": how,
                "evidence": evidence, "line": line}
    return None


def render_line(key, campaign, how, *, state="pending", date=None, evidence=None) -> str:
    when = f"{state} {date}" if date else state
    tail = f" — evidence: {one_line(evidence)}" if date else ""
    return f"- {key} — {when} — {campaign} — {one_line(how)}{tail}"


def ac_lines(body) -> list[str]:
    """The `- AC<n>` lines of the Post-merge checks section, right-stripped."""
    lines = (body or "").splitlines()
    return [lines[i].rstrip() for i in section_indexes(lines, HEADING)
            if _AC_LINE_RE.match(lines[i])]


def entries(body) -> list[dict]:
    return [e for e in map(parse_line, ac_lines(body)) if e]


def criteria(body) -> list[dict]:
    """The task bullets of Acceptance criteria, numbered; a bullet takes its indented
    continuation lines."""
    lines = (body or "").splitlines()
    out, cur, fence = [], None, False
    for i in section_indexes(lines, "Acceptance criteria"):
        line = lines[i]
        fenced = fence or bool(_FENCE_RE.match(line))
        if _FENCE_RE.match(line):
            fence = not fence
        box = None if fenced else _BOX_RE.match(line)
        if box:
            indent, tick, rest = box.groups()
            cur = {"n": len(out) + 1, "key": f"AC{len(out) + 1}", "ticked": tick != " ",
                   "top": not indent, "indent": len(indent), "index": i, "parts": [rest],
                   "raw": [f"{indent}- [ ] {rest}".rstrip()]}
            out.append(cur)
        elif cur and line.strip() and len(line) - len(line.lstrip()) > cur["indent"]:
            cur["parts"].append(line)
            cur["raw"].append(line.rstrip())
        else:
            cur = None
    for c in out:
        text = one_line(" ".join(c.pop("parts")))
        c["text"] = text
        c["marked"] = text.startswith(MARKER)
        check = re.search(r"\bCheck:(.*)$", text)
        c["how"] = check.group(1).strip() if check else ""
        c["sha256"] = hashlib.sha256("\n".join(c.pop("raw")).encode("utf-8")).hexdigest()
    return out


# ---- command checks (SPEC-0858) ------------------------------------------------------------------

COMMAND_PREFIX = "command `"
# the commands a check may run (SPEC-0827); both the agent's rules and `command_problem` use them
COMMANDS = ("git log", "git show", "git diff", "git status", "git merge-base",
            "nw campaign show", "nw campaign list", "nw campaign export --stdout",
            "nw queue list", "nw queue events", "nw idea show", "nw idea list", "nw spec lint",
            "nw workers list", "nw doctor", "journalctl --user", "systemctl --user status")
# `nw idea list` is no subcommand: a direct run would be refused as an idea capture and exit 1
COMMAND_FORM = tuple(c for c in COMMANDS if c != "nw idea list")
PYTEST_RULES = ("Bash(uv run pytest tests/*)", "Bash(uv run pytest -q tests/*)")
ALLOWED = ("Read", "Grep", "Glob", *(f"Bash({c}:*)" for c in COMMANDS), *PYTEST_RULES)
# the flags of those commands that write or delete files or journals; a deny rule wins
DENIED = tuple(f"Bash({c})" for c in (
    "git *--output*", "journalctl *--vac*", "journalctl *--rot*", "uv run pytest *--junit*",
    "uv run pytest *--basetemp*", "uv run pytest *--log-file*", "journalctl *--cursor-*",
    "uv run pytest *--debug*", "uv run pytest *--pastebin*", "uv run pytest *log_file=*",
    "uv run pytest *cache_dir=*"))
# The long options a direct run refuses, by program, so that an abbreviation is refused too
_REFUSED = {
    "git": ("--output", "--ext-diff"),
    "journalctl": ("--vacuum-size", "--vacuum-time", "--vacuum-files", "--rotate", "--flush",
                   "--sync", "--relinquish-var", "--smart-relinquish-var", "--setup-keys",
                   "--update-catalog", "--cursor-file", "--follow"),
    "nw": ("--for", "--ack", "--follow", "--out"),
    "uv": ("--junit-xml", "--junitxml", "--junit-prefix", "--basetemp", "--log-file", "--debug",
           "--pastebin"),
}
# short options, also inside a cluster (`-fn`) or with the value attached (`-o/tmp/x`)
_REFUSED_SHORT = {"journalctl": re.compile(r"-[abeklmqrxIN]*f"), "nw": re.compile(r"-o")}
_SHELL_WORDS = frozenset({"|", "||", "&&", ";", "&", "<", ">", ">>", "2>&1"})
_COMMAND_RE = re.compile(r"command `(?P<command>[^`]*)` expects (?:exit (?P<exit>[0-9]+)"
                         r"|output contains `(?P<contains>[^`]+)`"
                         r"|value `(?P<path>[^`]+)` equals `(?P<value>[^`]+)`)\.?")
_FORMS = ("command `<command line>` expects exit <N> | output contains `<text>` "
          "| value `<path>` equals `<value>`")


def parse_command(how) -> dict | None:
    """None for a `Check:` text of the agent form; else `{command, kind, arg, value}` with
    `kind` one of `exit`, `contains`, `value`, or `{problem}` for a malformed one."""
    how = how or ""
    if not how.startswith(COMMAND_PREFIX):
        return None
    m = _COMMAND_RE.fullmatch(how)
    if m is None or "— evidence:" in how or not m["command"].strip():
        return {"problem": f"malformed command check; the forms are {_FORMS}"}
    got = {"command": m["command"], "value": m["value"]}
    if m["exit"] is not None:
        if len(m["exit"]) > 3 or int(m["exit"]) > 125:
            return {"problem": "malformed command check: the exit code must be 0 to 125"}
        return {**got, "kind": "exit", "arg": int(m["exit"])}
    if m["contains"] is not None:
        return {**got, "kind": "contains", "arg": m["contains"]}
    if not all(m["path"].split(".")):
        return {"problem": f"malformed command check: the path {m['path']!r} has an empty part"}
    return {**got, "kind": "value", "arg": m["path"]}


def command_problem(command) -> str | None:
    """Why `command` may not run without an agent, else None."""
    try:
        words = shlex.split(command or "")
    except ValueError as e:
        return f"the command cannot be split into words: {e}"
    listed = any(words[:len(c)] == c for c in (name.split() for name in COMMAND_FORM))
    pytest = words[:3] == ["uv", "run", "pytest"]
    if pytest:
        rest = words[4:] if words[3:4] == ["-q"] else words[3:]
        listed = bool(rest) and rest[0].startswith("tests/")
        if any(".." in w for w in words):
            return "`..` is not allowed in a pytest run"
    if not listed:
        return "the command is not on the built-in list"
    shell = next((w for w in words if w in _SHELL_WORDS), None)
    if shell:
        return f"`{shell}` is a shell operator, and the command runs without a shell"
    joined = " ".join(words)
    if any(fnmatch.fnmatchcase(joined, rule[len("Bash("):-1]) for rule in DENIED):
        return "the command has a refused option"
    short = _REFUSED_SHORT.get(words[0])
    for word in words[1:]:
        name = word.split("=", 1)[0]
        if len(name) > 2 and name.startswith("--"):
            if any(full.startswith(name) for full in _REFUSED.get(words[0], ())):
                return f"the option `{name}` is refused"
        elif short and short.match(word):
            return f"the option `{word}` is refused"
    return None


def command_check_problem(how) -> str | None:
    """Why the command check `how` is malformed or refused; None for a valid one and for the
    agent form."""
    got = parse_command(how)
    if got is None:
        return None
    if "problem" in got:
        return got["problem"]
    why = command_problem(got["command"])
    return why and f"refused command check: {why}"


def command_check_problems(body) -> list[str]:
    """The problems of the command checks of the unticked `(post-merge)` criteria."""
    return [f"{c['key']}: {why}" for c in criteria(body)
            if c["marked"] and not c["ticked"] and (why := command_check_problem(c["how"]))]


def audit(body) -> dict:
    """`problems` (strings), the `pending` and `failed` keys, and `excused`: the unticked marked
    criteria that a pending or failed line stands for."""
    crit = {c["key"]: c for c in criteria(body)}
    problems = [f"{c['key']}: {MARKER} criterion has no `Check:` text"
                for c in crit.values() if c["marked"] and not c["how"]]
    problems += command_check_problems(body)
    state = {"pending": [], "failed": [], "passed": []}
    excused = {}
    for line in ac_lines(body):
        e = parse_line(line)
        if e is None:
            problems.append(f"post-merge line matches neither form: {line}")
            continue
        c = crit.get(e["key"])
        if c is None or not c["marked"]:
            problems.append(f"{e['key']}: post-merge line names no {MARKER} criterion")
            continue
        state[e["state"]].append(e["key"])
        if e["state"] == "passed" and not c["ticked"]:
            problems.append(f"{e['key']}: passed line but the box is not ticked")
        elif e["state"] != "passed" and c["ticked"]:
            problems.append(f"{e['key']}: {e['state']} line but the box is ticked")
        elif e["state"] != "passed":
            excused[e["key"]] = c
    return {"problems": problems, "pending": state["pending"], "failed": state["failed"],
            "excused": list(excused.values())}


_GATED_SECTIONS = ("Goals", "Decision", "Design", "Acceptance criteria", "Test plan", "Rollout",
                   "Open questions")
_SPEC_ID_RE = re.compile(r"\bSPEC-\d{4}\b")
_CHECK_WORDS_RE = re.compile(r"\bpost-merge\s+checks?\b", re.I)
_GATE_RE = re.compile(r"\b(only\s+(after|once|when|if)|not\s+(before|until))\b"
                      r"|\b(after|once|when|until)\b.*\bpass(es|ed)?\b", re.I)
_ITEM_RE = re.compile(r"^\s*([-*+]|\d+\.)\s|^\s*\|")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _sentences(body):
    """The sentences of the sections that say what the work does, outside code fences."""
    blocks, cur, inside, fence = [], [], False, False
    for line in (body or "").splitlines():
        if _FENCE_RE.match(line):
            fence, line = not fence, ""
        elif fence:
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            h = _H2_RE.match(line)
            inside = bool(h) and h.group(1).startswith(_GATED_SECTIONS)
        if heading or not line.strip() or _ITEM_RE.match(line):
            blocks.append(cur)                  # a paragraph or a list item ends here
            cur = []
        if inside and not heading and line.strip():
            cur.append(line)
    for block in [*blocks, cur]:
        if block:
            yield from _SENTENCE_RE.split(one_line(" ".join(block)))


def gating_mentions(body, open_checks) -> list[tuple[str, str, str]]:
    """SPEC-0818: `(spec id, AC key, sentence)` for each sentence that makes something depend on
    an open post-merge check. `open_checks` maps each other spec's id to its `AC<n>` keys with a
    `pending` or `failed` line."""
    out = []
    for sentence in _sentences(body):
        if not _GATE_RE.search(sentence):
            continue
        for spec_id in dict.fromkeys(_SPEC_ID_RE.findall(sentence)):
            keys = open_checks.get(spec_id) or ()
            named = [k for k in keys if re.search(rf"\b{k}\b", sentence)]
            if not named and _CHECK_WORDS_RE.search(sentence):
                named = list(keys)
            out += [(spec_id, k, sentence) for k in sorted(named)]
    return out


def open_dod_boxes(text) -> list[str]:
    """The labels of the unticked boxes of a Definition of done section's text."""
    return [m.group(3) for m in map(_BOX_RE.match, (text or "").splitlines())
            if m and m.group(2) == " "]


def status_suffix(body) -> str:
    """The ledger's ` (pending post-merge: AC13)`, or the empty string."""
    got = entries(body)
    out = []
    for state in ("pending", "failed"):
        keys = [e["key"] for e in got if e["state"] == state]
        if keys:
            out.append(f"{state} post-merge: {', '.join(keys)}")
    return f" ({'; '.join(out)})" if out else ""


def rewrite_section(text, drop, add) -> str:
    """`text` without the section lines in `drop` and with the lines `add` at the end of the
    section, which is placed before `## Definition of done` (else at the end) when absent and
    removed when nothing is left in it."""
    lines = text.split("\n")
    inside = section_indexes(lines, HEADING)
    gone = {i for i in inside if lines[i].rstrip() in drop}
    keep = [i for i in inside[1:] if i not in gone and lines[i].strip()]
    if inside and not keep and not add:
        gone.update(inside)
    elif inside and add and keep:
        lines[keep[-1]] = "\n".join([lines[keep[-1]], *add])
    elif inside and add:                        # nothing but the heading is left
        gone.update(inside[1:])
        lines[inside[0]] = "\n".join([lines[inside[0]], "", *add, ""])
    out = [line for i, line in enumerate(lines) if i not in gone]
    if not inside and add:
        block = [f"## {HEADING}", "", *add]
        dod = section_indexes(out, "Definition of done")
        if dod:
            out[dod[0]:dod[0]] = [*block, ""]
        else:
            while out and not out[-1].strip():
                out.pop()
            out += ["", *block, ""]
    return "\n".join(out)


def record_result(text, key, *, passed, date, evidence) -> str:
    """The spec `text` with the result of `key`'s pending or failed line recorded. `passed` ticks
    the criterion, and the Definition of done "Acceptance criteria" box once nothing is left
    open. ValueError when there is no such line, no evidence, or `key` no longer names a marked
    criterion."""
    if not one_line(evidence):
        raise ValueError("evidence must not be empty")
    lines = text.split("\n")
    hits = [i for i in section_indexes(lines, HEADING)
            if (e := parse_line(lines[i])) and e["key"] == key and e["state"] != "passed"]
    crit = next((c for c in criteria(text) if c["key"] == key), None)
    if not hits or crit is None:
        raise ValueError(f"no pending or failed post-merge line for {key}")
    if not crit["marked"]:                  # the criteria were renumbered under the line
        raise ValueError(f"{key} is not a {MARKER} criterion")
    e = parse_line(lines[hits[-1]])
    lines[hits[-1]] = render_line(key, e["campaign"], e["how"],
                                  state="passed" if passed else "failed", date=date,
                                  evidence=evidence)
    if passed:
        lines[crit["index"]] = lines[crit["index"]].replace("[ ]", "[x]", 1)
        body = "\n".join(lines)
        if all(c["ticked"] for c in criteria(body)) \
                and not any(x["state"] != "passed" for x in entries(body)):
            for i in section_indexes(lines, "Definition of done"):
                m = _BOX_RE.match(lines[i])
                if m and m.group(3).startswith("Acceptance criteria"):
                    lines[i] = lines[i].replace("[ ]", "[x]", 1)
    return "\n".join(lines)
