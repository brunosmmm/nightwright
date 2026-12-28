"""SPEC-0857: where a generated idea came from, in its `:ORIGIN:` property.

The nw code that creates a post-merge check idea, a failed-check bug or a review leftover sets the
value; what nw decides about such an idea follows it, not the markers in its title. No `:ORIGIN:`,
or a value that does not parse, is the class `none`. `backfill` gives the ideas filed before this
their value from those markers, once."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

from . import org as ORG
from . import org_write as OW
from .org_write import org_writer                     # bare name: the lock guard test reads it

PROPERTY = "ORIGIN"
POSTMERGE_CHECK = "postmerge-check"
CHECK_FAILED = "check-failed"
REVIEW_LEFTOVER = "review-leftover"
NONE = "none"
DONE_FILE = "idea-origin-backfill.done"

_CHECK_RE = re.compile(r"(postmerge-check|check-failed) (\S+) (AC\d+)")
_LEFTOVER_RE = re.compile(r"review-leftover (\S+)")
_HEADING_CHECK_RE = re.compile(r"\[(postmerge|checkfail) (\S+) (AC\d+)\]$")
_HEADING_LEFTOVER_RE = re.compile(r"^(?:nw|wt)fug?:(\S+)")      # nwfu:, nwfug:, wtfu:, wtfug:


class Origin(NamedTuple):
    cls: str
    ref: str                    # a check: the campaign; a leftover: what follows its marker's colon
    key: str | None = None      # a check: the criterion


def postmerge_check(campaign, key) -> str:
    return f"{POSTMERGE_CHECK} {campaign} {key}"


def check_failed(campaign, key) -> str:
    return f"{CHECK_FAILED} {campaign} {key}"


def review_leftover(token) -> str:
    """`token`: the campaign id or `legacy-SPEC-NNNN` of a group, or a single's finding key."""
    return f"{REVIEW_LEFTOVER} {token}"


def parse(value) -> Origin | None:
    value = str(value or "").strip()
    if m := _CHECK_RE.fullmatch(value):
        return Origin(m.group(1), m.group(2), m.group(3))
    if m := _LEFTOVER_RE.fullmatch(value):
        return Origin(REVIEW_LEFTOVER, m.group(1))
    return None


def class_of(value) -> str:
    origin = parse(value)
    return origin.cls if origin else NONE


def from_heading(heading) -> str | None:
    """The value the title markers of `heading` stand for, else None. Only `backfill` and the two
    fallbacks for a campaign's stored title read a heading this way."""
    heading = str(heading or "").rstrip()
    if m := _HEADING_CHECK_RE.search(heading):
        make = postmerge_check if m.group(1) == "postmerge" else check_failed
        return make(m.group(2), m.group(3))
    m = _HEADING_LEFTOVER_RE.match(heading)
    return review_leftover(m.group(1)) if m else None


# ---- the one-time backfill ---------------------------------------------------------------------

def done_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / DONE_FILE


def done(cfg) -> bool:
    """True once `backfill` has run; a config with no data dir has not run it."""
    return bool(cfg.get("data_dir")) and done_path(cfg).exists()


def backfill(cfg) -> int | None:
    """Give every idea that has a marker in its heading and no `:ORIGIN:` its value, in the ideas
    file, the rotated ideas files and the archive. Returns how many it marked, None when it had
    already run. Raises on a failure, leaving no done file."""
    return None if done(cfg) else _backfill(cfg)


@org_writer
def _backfill(cfg) -> int | None:
    target = done_path(cfg)
    if target.exists():                                 # another process got the lock first
        return None
    marked = sum(_mark_file(cfg, path) for path in _idea_files(cfg))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"marked {marked}\n", encoding="utf-8")
    return marked


def _idea_files(cfg) -> list[str]:
    path = os.path.expanduser(cfg["org_ideas_file"])
    folder = os.path.dirname(path) or "."
    base = os.path.splitext(os.path.basename(path))[0]
    rotated = re.compile(rf"{re.escape(base)}-\d{{8}}(-\d+)?\.org")      # maybe_rotate_ideas_file
    names = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    found = [path, *(os.path.join(folder, n) for n in names if rotated.fullmatch(n)),
             OW.ideas_archive_path(cfg)]
    return [p for p in dict.fromkeys(found) if os.path.isfile(p)]


@org_writer
def _mark_file(cfg, path) -> int:
    """One write of `path` that adds only the property (`:UPDATED:` stays). An entry is addressed
    by the line of its heading, so a duplicated `:ID:` stops nothing."""
    todos, dones = ORG._split_keywords(cfg.get("org_idea_keywords") or [     # as `find_marker`
        "IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED", "SHIPPED", "DROPPED"])
    ideas = frozenset(todos) | frozenset(dones)
    marks = [(t.line - 1, value) for t in ORG._parse_file(path, todos, dones, ideas)
             if t.is_idea and not t.properties.get(PROPERTY)
             and (value := from_heading(t.heading))]
    if not marks:
        return 0
    with open(path) as f:
        lines = re.split(r"(?<=\n)", f.read())          # cut at `\n` only, as orgparse counts
    for idx, value in sorted(marks, reverse=True):      # bottom up: an insert shifts what follows
        m = OW._HEADLINE_RE.match(lines[idx].rstrip("\n"))
        if not m:
            raise ValueError(f"line {idx + 1} in {path} is not a headline: {lines[idx]!r}")
        OW._inject_property(lines, idx, m.group(1), PROPERTY, value)
    OW._atomic_backup_write(cfg, path, "".join(lines))
    return len(marks)
