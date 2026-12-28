"""Post-hoc Definition-of-Done verification of specs (SPEC-0117; outbound ids SPEC-0850).

Mechanical checks only — never mutates status or checkboxes. Agents still attest judgment
items (AC actually true, tests executed, body matches shipped) via the `nw-verify` skill.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import postmerge as PM
from . import spec_children
from .spec_links import link_value
from .specmeta import (DECIDED_CHILD, epic_tally, open_remainders, read_spec_map, sections,
                       split_frontmatter)
from .specs import _find_spec, _is_outbound_spec_id, _specs_dir, resolve_spec_path

_CHECKED = re.compile(r"^- \[[xX]\]", re.M)
_UNCHECKED = re.compile(r"^- \[[ ]\]", re.M)
_PLACEHOLDER = re.compile(r"^<[^>]+>$")


def _checkbox_counts(text: str) -> tuple[int, int]:
    """(unchecked, total) for markdown task bullets."""
    text = text or ""
    unchecked = len(_UNCHECKED.findall(text))
    checked = len(_CHECKED.findall(text))
    return unchecked, unchecked + checked


def _child_frontmatters(specs_dir: Path, parent_id: str) -> list[dict]:
    children = []
    if not specs_dir.is_dir():
        return children
    for path in sorted(specs_dir.glob("[0-9]*.md")):
        try:
            fm, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not fm:
            continue
        if link_value(fm, "parent") == parent_id:
            children.append(fm)
    return children


def _check(name: str, status: str, detail: str) -> dict:
    return {"name": name, "status": status, "detail": detail}


def verify_spec(cfg, spec_id: str) -> dict:
    """Return the nw.spec.verify.v1 audit of `spec_id`.

    An outbound id (SPEC-0850) audits the copy at the outbox spec's `target_spec_path`, the one
    campaigns update, or the outbox copy when that file does not exist. Raises ValueError for a
    missing spec. Resolves the path, then delegates to `verify_spec_file` (SPEC-0175 factoring)
    so the same checks run on a spec inside a campaign worktree.
    """
    if _is_outbound_spec_id(spec_id):
        path = resolve_spec_path(cfg, spec_id)
        fm, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        target = (fm or {}).get("target_spec_path")
        if target and Path(target).is_file():
            path = Path(target)
        return verify_spec_file(path, specs_dir=path.parent, spec_id=spec_id, cfg=cfg)

    from .spec_scope import foreign_scope_path   # SPEC-0327: ids are per project
    hit = foreign_scope_path(cfg, spec_id)
    if hit:
        return verify_spec_file(hit[0], specs_dir=hit[0].parent, spec_id=spec_id, cfg=cfg)
    specs_dir = Path(_specs_dir(cfg))
    path = _find_spec(specs_dir, spec_id)
    return verify_spec_file(path, specs_dir=specs_dir, spec_id=spec_id, cfg=cfg)


def verify_spec_copy(path, spec_id: str, cfg=None) -> dict:
    """`nw spec verify <id> --file` (SPEC-0637): audit that copy, with its directory as
    `specs_dir`, never the registered one. Raises ValueError when the file is missing or its front
    matter `id` is another."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"spec file not found: {path}")
    try:
        fm, _ = split_frontmatter(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: unreadable front matter: {e}")
    found = (fm or {}).get("id")
    if str(found) != spec_id:
        raise ValueError(f"{path} is {found or 'no id'}, not {spec_id}")
    return verify_spec_file(path, specs_dir=path.parent, spec_id=spec_id, cfg=cfg)


def verify_spec_file(path, *, specs_dir=None, spec_id: str | None = None, cfg=None) -> dict:
    """The mechanical DoD audit for one spec file (SPEC-0175): same checks and payload as
    `verify_spec`, computed from a path — e.g. a spec inside a campaign worktree, or an
    outbound portable file. Epic-children checks need `specs_dir`; without it they are
    skipped. With `cfg`, they also count the epic's children and open remainders in other
    projects' repos (SPEC-0819). Raises ValueError when the file is missing."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"spec file not found: {path}")
    specs_dir = Path(specs_dir) if specs_dir else None
    text = path.read_text(encoding="utf-8")
    fm, body = split_frontmatter(text)
    fm = fm or {}
    secs = sections(body or "")
    kind = str(fm.get("kind") or "feature").lower()
    status = str(fm.get("status") or "").lower()
    checks: list[dict] = []

    if status:
        checks.append(_check("status", "pass", f"status={status}"))
    else:
        checks.append(_check("status", "fail", "frontmatter status missing"))

    ac = secs.get("Acceptance criteria", "") or ""
    ac_unchecked, ac_total = _checkbox_counts(ac)
    # SPEC-0675: a criterion with a pending or failed post-merge check is counted apart
    post = PM.audit(body or "")
    deferred = sum(c["top"] for c in post["excused"])
    ac_unchecked -= deferred
    apart = f", {deferred} post-merge not checked" if deferred else ""
    if kind == "epic":
        if ac_total == 0 and not ac.strip():
            checks.append(_check(
                "acceptance", "skip",
                "epic may use Breakdown / sub-specs instead of AC checkboxes"))
        elif ac_unchecked and status in ("done", "in-progress"):
            checks.append(_check(
                "acceptance", "fail",
                f"{ac_unchecked}/{ac_total} Acceptance criteria unchecked"))
        else:
            checks.append(_check(
                "acceptance", "pass",
                f"{ac_total - deferred - ac_unchecked}/{ac_total} AC checked{apart}"
                if ac_total else "AC section present"))
    else:
        if not ac.strip():
            checks.append(_check("acceptance", "fail", "missing Acceptance criteria section"))
        elif ac_total == 0:
            checks.append(_check(
                "acceptance", "warn",
                "Acceptance criteria has no checkbox bullets"))
        elif ac_unchecked and status in ("done", "in-progress"):
            checks.append(_check(
                "acceptance", "fail",
                f"{ac_unchecked}/{ac_total} Acceptance criteria unchecked"))
        else:
            checks.append(_check(
                "acceptance", "pass",
                f"{ac_total - deferred - ac_unchecked}/{ac_total} AC checked{apart}"))

    if post["problems"]:
        checks.append(_check("postmerge", "fail", "; ".join(post["problems"])))
    elif post["pending"] or post["failed"]:
        checks.append(_check("postmerge", "warn", "; ".join(
            f"{state}: {', '.join(post[state])}"
            for state in ("pending", "failed") if post[state])))

    tp = (secs.get("Test plan", "") or "").strip()
    if not tp:
        checks.append(_check("test_plan", "fail", "missing or empty Test plan"))
    elif _PLACEHOLDER.match(tp.splitlines()[0].strip()):
        checks.append(_check("test_plan", "fail", "Test plan still a template placeholder"))
    elif "N/A" in tp[:80] and kind == "feature":
        checks.append(_check(
            "test_plan", "warn",
            "Test plan is N/A — confirm policy/spike exemption"))
    else:
        checks.append(_check("test_plan", "pass", "Test plan section present"))

    oq = (secs.get("Open questions", "") or "").strip()
    if not oq or oq.lower().startswith("(none"):
        checks.append(_check("open_questions", "pass", "Open questions clear"))
    elif _UNCHECKED.search(oq) or re.search(r"(?im)^-\s+(?!\[)", oq):
        checks.append(_check(
            "open_questions", "warn",
            "Open questions section still has bullets — resolve before done"))
    else:
        checks.append(_check("open_questions", "pass", "Open questions present but no open boxes"))

    if kind == "epic" and specs_dir is None:
        checks.append(_check("epic_children", "skip", "no specs_dir given for children lookup"))
        checks.append(_check("epic_breakdown", "skip", "no specs_dir given for children lookup"))
        checks.append(_check("epic_remainders", "skip", "no specs_dir given for children lookup"))
    elif kind == "epic":
        epic_id = str(fm.get("id") or spec_id or "")
        project = repos = None
        if cfg is not None:                          # SPEC-0819: other repos count too
            project = spec_children.project_of(cfg, specs_dir)
            if project is not None:
                repos = spec_children.OtherRepos.load(cfg, project)
        children = [(c.get("id"), c.get("status"))
                    for c in _child_frontmatters(specs_dir, epic_id)]
        if repos:
            children += [(f"{name}/{sid}", far.get("status"))
                         for name, sid, far in repos.children(epic_id)]
        incomplete = [
            f"{child}={child_status}"
            for child, child_status in children
            if str(child_status or "").lower() not in DECIDED_CHILD
        ]
        tally = epic_tally(child_status for _, child_status in children)
        if not children:
            checks.append(_check(
                "epic_children", "warn",
                "epic has no parent: children on disk"))
        elif incomplete:
            checks.append(_check(
                "epic_children", "fail" if status == "done" else "warn",
                f"unfinished children: {', '.join(incomplete)}"))
        elif tally["all_rejected"]:
            checks.append(_check(
                "epic_children", "fail" if status == "done" else "warn",
                "every child was rejected"))
        else:
            checks.append(_check(
                "epic_children", "pass",
                f"{tally['total']} children decided ({tally['delivered']} delivered, "
                f"{tally['rejected']} rejected)"))

        bd = secs.get("Breakdown / sub-specs", "") or ""
        bd_unchecked, bd_total = _checkbox_counts(bd)
        if bd_total and bd_unchecked and status == "done":
            checks.append(_check(
                "epic_breakdown", "fail",
                f"{bd_unchecked}/{bd_total} Breakdown boxes unchecked"))
        elif bd_total and bd_unchecked:
            checks.append(_check(
                "epic_breakdown", "warn",
                f"{bd_unchecked}/{bd_total} Breakdown boxes unchecked"))
        elif bd_total:
            checks.append(_check(
                "epic_breakdown", "pass",
                f"{bd_total} Breakdown boxes checked or none open"))
        else:
            checks.append(_check(
                "epic_breakdown", "skip",
                "no Breakdown checkboxes"))

        specs = read_spec_map(sorted(specs_dir.glob("[0-9]*.md")))
        specs[epic_id] = (fm, body or "")           # the file being verified wins
        pairs = open_remainders(epic_id, specs)
        if repos:
            pairs += repos.remainders(epic_id)
        if pairs:
            checks.append(_check(
                "epic_remainders", "fail" if status == "done" else "warn",
                "open remainders: " + "; ".join(f"{sid}: {line}" for sid, line in pairs)))
        else:
            checks.append(_check("epic_remainders", "pass", "no open remainders"))

        if cfg is not None and project is None:
            checks.append(_check(
                "epic_repos", "warn",
                f"other repos not looked at: {specs_dir} is no registered "
                "project's spec directory"))
        elif repos and repos.unreadable:
            checks.append(_check(
                "epic_repos", "warn",
                f"could not read: {', '.join(sorted(repos.unreadable))}"))
    else:
        checks.append(_check("epic_children", "skip", "not an epic"))
        checks.append(_check("epic_breakdown", "skip", "not an epic"))
        checks.append(_check("epic_remainders", "skip", "not an epic"))

    failed = [c for c in checks if c["status"] == "fail"]
    judgment = [
        "Every Acceptance criterion is actually true (not merely checked).",
        "Test plan executed: automated tests written/passing; manual steps done and noted.",
        "No regressions: full pre-existing suite still passes (uv run pytest).",
        "Spec body reflects what shipped (Decision/Design not stale).",
        "docs/LEDGER.md regenerated; python3 tools/spec_lint.py exits 0.",
    ]
    if kind == "epic":
        judgment.append(
            "All child specs are done, superseded or rejected, and not all rejected "
            "(linter also gates epic done).")

    return {
        "schema": "nw.spec.verify.v1",
        "id": fm.get("id") or spec_id or path.stem,
        "path": str(path),
        "kind": kind,
        "status": status,
        "ok": not failed,
        "checks": checks,
        "judgment": judgment,
    }
