"""Gate result parsing (SPEC-0284): counts and failing test ids from a gate's own output.

A gate opts in with `results:` in `.nw/project.yaml`: `{format: pytest}` reads the gate log,
`{format: junit, path: <file>}` reads a JUnit XML file relative to the gate's cwd. The summary
is `{format, passed, failed, errors, skipped, failing}`; a parser that cannot read its input
yields `{format, error}` and never changes whether the gate passed.

`failure_lines` (SPEC-0784) names what failed in the log of a gate that names no tests."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

FORMATS = ("pytest", "junit")
MAX_FAILING = 50
MAX_JUNIT_BYTES = 20 * 1024 * 1024

_SUMMARY_RE = re.compile(r"^=*\s*(?P<body>.*?) in \d+(?:\.\d+)?s(?: \(\d+:\d+:\d+\))?\s*=*$")
_COUNT_RE = re.compile(r"(\d+) (passed|failed|errors?|skipped)")
_FAILING_RE = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.M)

MAX_NAME_CHARS = 300
MAX_LINE_CHARS = 2000       # a log line is cut here before it is matched: output has no bound
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-_])")
# SPEC-0784: the closed list of line forms that name a failure; `name` is what is kept.
# `_ID_FORM` names a test id or a path, the one form whose ` - ` starts a message.
_ID_FORM = re.compile(
    r"^(?:FAIL|FAILED|ERROR)\s+(?P<name>(?=\S*(?:/|::)|\S*\.[A-Za-z]{1,4}(?!\S))\S.*)$")
_FAILURE_FORMS = (_ID_FORM, *(re.compile(p) for p in (
    r"^(?:--- )?FAIL:\s+(?P<name>\S.*)$",
    r"^ERROR: (?P<name>[\w.<>]+ \([\w<>]+(?:\.[\w<>]+)+\)(?: [\[(].*)?)$",
    r"^test (?P<name>.+?) \.\.\. FAILED$",
    r"^● (?P<name>.+ › .+)$",
)))
_TSC_RE = re.compile(r"^(?P<file>\S.*?)(?:\(\d+,\d+\): |:\d+:\d+ - )error (?P<rest>TS\d+: .*)$")
# one runner timing: `(5 ms)`, `(0.00s)`, `0.12s`. A bare whole number (`waits 5s`) is a title's.
_DURATION_RE = re.compile(r" (?:\(\d+(?:\.\d+)? ?m?s\)|\d+\.\d+m?s)$")


def _without_message(name: str) -> str:
    """`name` less its ` - <message>` suffix: one that follows the first token directly, or any
    when that token is a `::` id."""
    head, sep, _ = name.partition(" - ")
    first = head.split(" ", 1)[0]
    return head if sep and (head == first or "::" in first) else name


def _failure_name(line: str) -> str | None:
    m = _TSC_RE.match(line)
    if m:
        return f"{m.group('file')} error {m.group('rest')}"
    for form in _FAILURE_FORMS:
        m = form.match(line)
        if m:
            name = " ".join(m.group("name").split())
            if form is _ID_FORM:
                name = _without_message(name)
            return _DURATION_RE.sub("", name)
    return None


def failure_lines(log_path, root) -> list[str]:
    """SPEC-0784: the sorted distinct names (at most `MAX_FAILING`) of the failed tests, test
    files and compile errors the log names, without what differs between two runs of one fault
    (color codes, the worktree `root`, durations, tsc positions). [] for an unreadable log."""
    roots = {str(root).rstrip("/")}
    try:
        roots.add(str(Path(root).resolve()).rstrip("/"))
    except (OSError, RuntimeError):
        pass
    # the longest first: one spelling of the root may hold the other
    prefixes = sorted((r + "/" for r in roots if r), key=len, reverse=True)
    names = set()
    try:
        with open(log_path, encoding="utf-8", errors="replace") as log:
            for line in log:
                name = _failure_name(_ANSI_RE.sub("", line).strip()[:MAX_LINE_CHARS])
                if name is None:
                    continue
                for prefix in prefixes:
                    name = name.replace(prefix, "")
                name = " ".join(name.split())[:MAX_NAME_CHARS]
                if name:
                    names.add(name)
    except OSError:
        return []
    return sorted(names)[:MAX_FAILING]


def _summary(fmt: str, passed: int, failed: int, errors: int, skipped: int,
             failing: list[str]) -> dict:
    return {"format": fmt, "passed": passed, "failed": failed, "errors": errors,
            "skipped": skipped, "failing": failing[:MAX_FAILING]}


def parse_pytest(text: str) -> dict:
    """Counts from the last pytest summary line (`=== 1 failed, 2 passed in 0.1s ===` or the
    `-q` form); failing ids from the `FAILED`/`ERROR` lines of the short test summary."""
    body = None
    for line in text.splitlines():
        m = _SUMMARY_RE.match(line.strip())
        if m and _COUNT_RE.search(m.group("body")):
            body = m.group("body")
    if body is None:
        raise ValueError("no pytest summary line")
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    for n, word in _COUNT_RE.findall(body):
        counts["errors" if word.startswith("error") else word] += int(n)
    failing = list(dict.fromkeys(_FAILING_RE.findall(text)))
    return _summary("pytest", counts["passed"], counts["failed"], counts["errors"],
                    counts["skipped"], failing)


def parse_junit(path, not_before_ns: int | None = None) -> dict:
    """Counts from the `<testcase>` elements of a JUnit XML file (`testsuite` or
    `testsuites` root); failing ids are `classname::name`. A file last modified before
    `not_before_ns` is a leftover of an earlier run and is refused."""
    p = Path(path)
    if not_before_ns is not None and p.stat().st_mtime_ns < not_before_ns:
        raise ValueError("junit file was not written by this run (stale)")
    if p.stat().st_size > MAX_JUNIT_BYTES:
        raise ValueError(f"junit file larger than {MAX_JUNIT_BYTES // (1024 * 1024)} MB")
    root = ET.parse(p).getroot()
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError(f"not a junit file: root element <{root.tag}>")
    passed = failed = errors = skipped = 0
    failing: list[str] = []
    for case in root.iter("testcase"):
        tid = "::".join(x for x in (case.get("classname"), case.get("name")) if x)
        if case.find("failure") is not None:
            failed += 1
            failing.append(tid)
        elif case.find("error") is not None:
            errors += 1
            failing.append(tid)
        elif case.find("skipped") is not None:
            skipped += 1
        else:
            passed += 1
    return _summary("junit", passed, failed, errors, skipped,
                    list(dict.fromkeys(failing)))


def parse(results_cfg, log_path, cwd, not_before_ns: int | None = None) -> dict | None:
    """Summary for one gate, `{format, error}` when it cannot be read, None without `results`."""
    if not results_cfg:
        return None
    fmt = results_cfg.get("format")
    try:
        if fmt == "pytest":
            return parse_pytest(Path(log_path).read_text(encoding="utf-8", errors="replace"))
        if fmt == "junit":
            return parse_junit(Path(cwd) / results_cfg["path"], not_before_ns)
        raise ValueError(f"unknown results format {fmt!r}")
    except Exception as e:      # a parser must never change whether the gate passed
        return {"format": fmt, "error": str(e) or type(e).__name__}
