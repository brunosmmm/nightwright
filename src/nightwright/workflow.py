"""Next-step hints for the idea→spec→task workflow (SPEC-0023).

`next_step_for_idea` maps an idea Task (+ optional linked spec frontmatter) to a short
command string humans (and `nw next` / `nw ideas`) can act on. Fail soft: missing/unloadable
specs yield a clear fallback hint, never an exception to the CLI.

SPEC-0033: incomplete linked epics hint `/nw-rework {idea_id}` instead of premature
`nw tasks` / bare generate-after-export.
"""
from __future__ import annotations

import re
import shlex
import threading
from contextlib import contextmanager
from pathlib import Path

from .rules import INTERNAL_PROJECT
from .spec_children import OtherRepos
from .specmeta import (DECIDED_CHILD, epic_tally, list_specs, open_remainders, read_spec,
                       read_spec_map, sections, spec_parent)
from .specs import _find_spec, _specs_dir, outbox_dir

# Idea states that mean "still capturing / incubating" (no promote yet).
_CAPTURE = frozenset({"IDEA", "INCUBATE"})
_AUthxx = frozenset({"draft", "proposed"})
_READY = frozenset({"accepted", "in-progress"})
_DONE = frozenset({"done"})

_UNCHECKED_RE = re.compile(r"^- \[[ ]\]", re.M)
_CHECKED_RE = re.compile(r"^- \[[xX]\]", re.M)


def _is_outbound_id(spec_id: str) -> bool:
    """Outbound ids are PROJ-NNNN (not SPEC-NNNN)."""
    return bool(spec_id) and not str(spec_id).upper().startswith("SPEC-")


def _resolve_spec_path(cfg, spec_id: str) -> Path | None:
    """Internal or outbound spec path for `spec_id`, or None if missing."""
    if not spec_id:
        return None
    try:
        if _is_outbound_id(spec_id):
            root = outbox_dir(cfg)
            matches = sorted(root.glob(f"*/{spec_id}-*.md")) if root.exists() else []
            return matches[0] if matches else None
        return _find_spec(_specs_dir(cfg), spec_id)
    except Exception:
        return None


def _load_spec_fm(cfg, spec_id: str) -> dict | None:
    """Return frontmatter for an internal or outbound spec id, or None if missing/unloadable."""
    path = _resolve_spec_path(cfg, spec_id)
    if path is None:
        return None
    try:
        fm, _ = read_spec(path)
        return fm or {}
    except Exception:
        return None


def _outbound_exported(cfg, outbound_id: str) -> bool:
    """True if any outbox PROVENANCE.md mentions this outbound id (best-effort)."""
    try:
        root = outbox_dir(cfg)
        if not root.exists():
            return False
        for prov in root.glob("*/PROVENANCE.md"):
            if outbound_id in prov.read_text(encoding="utf-8"):
                return True
    except Exception:
        return False
    return False


def _children_among(paths, epic_id):
    """`(path, frontmatter)` of each readable spec among `paths` whose parent is `epic_id`."""
    for path in paths:
        try:
            if spec_parent(path) != epic_id:
                continue
            fm, _ = read_spec(path)
        except Exception:
            continue
        if fm:
            yield path, fm


def _child_specs(cfg, epic_id: str, epic_path: Path) -> list[dict]:
    """Frontmatter dicts for specs with `parent: epic_id` in the epic's namespace."""
    if _is_outbound_id(epic_id):
        paths = sorted(epic_path.parent.glob("*.md"))
    else:
        paths = list_specs(_specs_dir(cfg))
    # the path test comes last: resolving costs a syscall per path component
    return [fm for path, fm in _children_among(paths, epic_id)
            if path.resolve() != epic_path.resolve()]


def _breakdown_checkbox_counts(body: str) -> tuple[int, int]:
    """(unchecked, total) checkbox counts under `## Breakdown / sub-specs`."""
    text = sections(body).get("Breakdown / sub-specs", "") or ""
    unchecked = len(_UNCHECKED_RE.findall(text))
    checked = len(_CHECKED_RE.findall(text))
    return unchecked, unchecked + checked


# SPEC-0819: the other repos read by the current pass of this thread, by epic project
_PASS = threading.local()


@contextmanager
def one_other_repos():
    """One command or dashboard build: `_other_repos` reads each project's other repos at most
    once inside it, and nothing is kept afterwards. SPEC-0869: the campaigns the hints of
    exported ideas read are scanned once too."""
    from .agentic import store

    outer = getattr(_PASS, "repos", None)
    if outer is None:
        _PASS.repos = {}
    try:
        with store.one_listing():
            yield
    finally:
        _PASS.repos = outer


def _other_repos(cfg, project) -> OtherRepos:
    loaded = getattr(_PASS, "repos", None)
    if loaded is None:
        return OtherRepos.load(cfg, project)
    if project not in loaded:
        loaded[project] = OtherRepos.load(cfg, project)
    return loaded[project]


def _epic_needs_extend(cfg, spec_id: str, fm: dict, body: str, path: Path) -> bool:
    """True when a ready/done epic still has open Breakdown work, incomplete children or open
    split remainders; an internal epic's count in other repos too (SPEC-0819)."""
    if str(fm.get("kind") or "").lower() != "epic":
        return False
    status = str(fm.get("status") or "").lower()
    if status not in _READY | _DONE:
        return False
    children = _child_specs(cfg, spec_id, path)
    unchecked, total = _breakdown_checkbox_counts(body)
    if unchecked > 0:
        return True
    statuses = [child.get("status") for child in children]
    if any(str(s or "").lower() not in DECIDED_CHILD for s in statuses):
        return True
    repos = None
    if not _is_outbound_id(spec_id):        # read only now: local facts have not decided it
        repos = _other_repos(cfg, INTERNAL_PROJECT)
        statuses += [far.get("status") for _, _, far in repos.children(spec_id)]
    if total > 0 and not statuses:
        return True
    tally = epic_tally(statuses)
    if tally["undecided"] or tally["all_rejected"]:
        return True
    if repos is None:
        return False
    specs = read_spec_map(list_specs(_specs_dir(cfg)))
    specs[spec_id] = (fm, body)
    return bool(open_remainders(spec_id, specs) or repos.remainders(spec_id))


def next_step_for_idea(cfg, idea) -> str:
    """Return the next recommended command/hint for an idea Task.

    Rules (SPEC-0023 + SPEC-0024 explore gate + SPEC-0033 epic extend):
      - DROPPED → ""
      - no :SPEC:, Summary empty → "nw idea log {id}"
      - no :SPEC:, Summary present → "nw spec new --from-idea {id}"
      - linked spec missing → "spec {id} missing"
      - draft/proposed → "authxx {id} → accepted"
      - incomplete epic (ready/done) → "/nw-rework {idea_id}"
      - PROMOTED (complete / non-epic, internal) → "nw tasks"
      - outbound ready, not exported → "nw spec export {id}"
      - outbound exported / EXPORTED → `exported_hint` / quiet (SPEC-0041/SPEC-0068/SPEC-0869)
      - internal accepted/in-progress → "nw spec generate {id}"
      - done → "nw tasks"
    """
    state = (idea.state or "").upper()
    if state in ("DROPPED", "RESEARCHED", "SHIPPED"):  # terminal closes → no hint
        return ""

    idea_id = idea.properties.get("ID") or idea.id
    spec_id = (idea.properties.get("SPEC") or "").strip()

    handed = (idea.properties.get("HANDED_OFF") or "").strip()        # SPEC-0280
    if handed and state == "SPECCED":
        return (f"PR open ({handed}); after it merges: nw spec reconcile --apply; "
                f"if it was closed: nw queue add {spec_id or '<SPEC>'}")

    if not spec_id:
        if state == "PROMOTED":
            return "nw tasks"
        from .explore import idea_summary_text
        if not idea_summary_text(cfg, idea).strip():
            return f"nw idea log {idea_id}"
        return f"nw spec new --from-idea {idea_id}"

    path = _resolve_spec_path(cfg, spec_id)
    if path is None:
        if state == "PROMOTED":
            return "nw tasks"
        return f"spec {spec_id} missing"

    try:
        fm, body = read_spec(path)
        fm = fm or {}
    except Exception:
        if state == "PROMOTED":
            return "nw tasks"
        return f"spec {spec_id} missing"

    # Incomplete epics before PROMOTED / export / generate short-circuits (SPEC-0033).
    if _epic_needs_extend(cfg, spec_id, fm, body, path):
        return f"/nw-rework {idea_id}"

    # PROMOTED = internal generate path only (SPEC-0041). Outbound uses EXPORTED.
    if state == "PROMOTED":
        return "nw tasks"

    status = str(fm.get("status") or "").lower()

    if status in _AUthxx or status == "":
        return f"authxx {spec_id} → accepted"

    if _is_outbound_id(spec_id):
        if status in _READY | _DONE:
            exported = state == "EXPORTED" or _outbound_exported(cfg, spec_id)
            if not exported:
                return f"nw spec export {spec_id}"
            if status == "done":
                return ""
            return exported_hint(cfg, spec_id, status, idea_id)
        return f"review {spec_id} ({status or '?'})"

    if status in _READY:
        return f"nw spec generate {spec_id}"
    if status in _DONE:
        return "nw tasks"

    return f"review {spec_id} ({status or '?'})"


def exported_hint(cfg, spec_id: str, status: str, idea_id: str | None = None) -> str:
    """SPEC-0869: the next step of an exported outbound spec that is `accepted` or
    `in-progress`, by where the campaigns of this idea or spec stand. Abandoned ones do not
    count."""
    from .agentic import store

    mine = [c for c in store.list_campaigns(cfg, include_terminal=True)
            if c.get("state") != "ABANDONED"
            and (c.get("spec_id") == spec_id or (idea_id and c.get("idea_id") == idea_id))]
    if any(c.get("state") not in store.TERMINAL_STATES for c in mine):
        return "nw queue watch"
    if mine:
        return f"nw spec pull-status {spec_id}"
    if status == "in-progress":
        return f"nw spec pull-status/pull-clock {spec_id}"
    return f"review, commit and push, then nw queue add {spec_id}"


def exported_spec_open(cfg, idea) -> bool:
    """SPEC-0869: the idea's outbound spec is `accepted` or `in-progress`."""
    spec_id = (idea.properties.get("SPEC") or "").strip()
    if not _is_outbound_id(spec_id):
        return False
    return str((_load_spec_fm(cfg, spec_id) or {}).get("status") or "").lower() in _READY


def next_step_after_export(cfg, spec_id: str) -> str:
    """SPEC-0869: what `nw spec export` prints after it: the source idea's next step, else the
    one of the spec alone. "" when there is none."""
    from .org import load_tasks
    from .spec_links import link_value
    from .specs import resolve_selector

    fm = _load_spec_fm(cfg, spec_id) or {}
    source = link_value(fm, "source_idea")
    idea = None
    if source:
        try:
            idea = resolve_selector(cfg, source)
        except ValueError:
            pass
    if idea is None:
        idea = next((t for t in load_tasks(cfg) if t.is_idea
                     and (t.properties.get("SPEC") or "").strip() == spec_id), None)
    if idea is not None:
        return next_step_for_idea(cfg, idea)
    status = str(fm.get("status") or "").lower()
    return exported_hint(cfg, spec_id, status) if status in _READY else ""


def _first(stage: str, text: str, *commands: str) -> dict:
    return {"stage": stage, "text": text, "commands": list(commands)}


def _repo_and_config(cfg, project) -> tuple[bool, bool]:
    """(the project's repo resolves, it has a `.nw/project.yaml`)."""
    from .agentic import project as P
    try:
        root = P.project_root(cfg, project)
        return True, P.config_path(root).is_file()
    except (OSError, ValueError):
        return False, False


@one_other_repos()
def first_step(cfg) -> dict | None:
    """SPEC-0869: the step a new user is at, as `{"stage", "text", "commands"}`; None once a
    campaign of a shown project (SPEC-0861) has ever existed."""
    from .agentic import store
    from .report import collect_next_tasks
    from .rules import project_shown, registered_projects

    shown = [p for p in registered_projects(cfg) if project_shown(cfg, p)]
    if not shown:
        return _first("project", "Register a project", "nw projects add NAME --repo PATH --yes",
                      "nw projects init NAME --yes")
    if any(project_shown(cfg, c.get("project") or INTERNAL_PROJECT)
           for c in store.list_campaigns(cfg, include_terminal=True)):
        return None
    found = {p: _repo_and_config(cfg, p) for p in shown}
    if not any(config for _, config in found.values()):
        # registered but not set up: `nw queue add` would refuse
        name = next((p for p in shown if found[p][0]), None)
        if name is not None:
            return _first("project", "Set up the project",
                          f"nw projects init {shlex.quote(name)} --yes")
        name = shlex.quote(shown[0])
        return _first("project", "Register a project",
                      f"nw projects add {name} --repo PATH --yes",
                      f"nw projects init {name} --yes")
    idea = next((t for t in collect_next_tasks(cfg) if t.project in shown), None)
    if idea is None:
        return _first("idea", "Capture an idea",
                      f'nw idea capture "TITLE" --project {shlex.quote(shown[0])}')
    if (idea.properties.get("SPEC") or "").strip():
        command = next_step_for_idea(cfg, idea)
    else:
        command = f"nw queue add {idea.properties.get('ID') or idea.id}"
    # `queue add` without `--yes` is a dry run
    text = "Queue it (add --yes to write)" if "nw queue add" in command else "Queue it"
    return _first("queue", text, *([command] if command else []))
