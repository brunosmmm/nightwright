"""Personas (SPEC-0174): prompt assembly and verdict schemas for the headless runs.

A persona is a markdown template shipped next to this module (`personas/<name>.md`) with
`{{placeholders}}` that `build_prompt` fills by regex substitution — never `str.format`, since
spec bodies contain braces. The prompt carries no timestamps, so identical inputs give a
byte-identical prompt (its sha is logged by the queue). Every prompt ends with the same
invariant block, which the runner also passes as `--append-system-prompt`."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import attachments as ATT
from . import flaky
from . import gitops as git
from . import persona_registry as PR
from . import packet as _PK
from . import collator as _CO
from . import park_judge as _PJ
from . import store
from .gates import TARGETED_UNRESOLVED_EXITS, tmp_env
from .profiles import SECURITY_CATEGORIES, persona_settings
from .runner import RunRequest, mapped_model

_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")
_TEMPLATES_DIR = Path(__file__).resolve().parent / "personas"
_GATE_TAIL_LINES = 60
_PREVIOUS_VERDICTS = 2
_DIFF_MAX_LINES = 1500
_TESTS_LIST_MAX = 200
_TEST_DEF_RE = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)", re.MULTILINE)
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_CHANGED_FILES_MAX = 300

INVARIANT = """\
## nw queue invariants (read before anything else)

You are one run of nightwright's agentic queue for campaign `{{campaign}}` (spec `{{spec_id}}`).
- Work only inside the worktree `{{worktree}}`. Do not switch branches, do not touch the main
  checkout, do not create other worktrees.
- Do not commit. The runner commits after you finish.
- `nw campaign note "<text>"` records a note on this campaign (NW_CAMPAIGN is set).
- Finish by emitting the JSON verdict for your persona. A program parses it; nothing else
  you print is read."""

RESOLVER_INVARIANT = """\
## nw queue invariants (read before anything else)

You are one run of nightwright's agentic queue for campaign `{{campaign}}` (spec `{{spec_id}}`),
resolving a rebase conflict on the campaign branch.
- Work only in `{{worktree}}`, on its current branch. Do not touch the main checkout.
- Allowed git: `rebase {{rebase_target}}`, `rebase --continue`, `rebase --abort`,
  `rebase --skip` (only for a commit you then list in `dropped_commits`), `add`,
  `checkout --ours/--theirs -- <path>`, `commit` (never `--amend`), `status`, `diff`, `log`,
  `show`.
- Every campaign commit must survive. The one exception: a commit whose intent was already
  delivered a different way upstream, so that keeping it would be wrong. Do not port it; list
  it in `dropped_commits` (full or abbreviated sha, from `git log <fork>..<pre-head>`) with a
  one-sentence reason. Never use this to skip a conflict you could resolve.
- Forbidden git: `push`, `merge`, `reset` (any form), `commit --amend`, `switch`,
  `checkout <branch>`, `branch -f`, `worktree`, `stash`, and anything in the main checkout.
- Finish with the rebase complete (`git status` shows no rebase in progress) or aborted.
- After a `resolved` verdict the runner commits any tracked or staged changes you leave in the
  tree. You may add commits of your own when the target needs them (a port commit), but an
  extra commit must not revert a campaign commit.
- `nw campaign note "<text>"` records a note on this campaign (NW_CAMPAIGN is set).
- Finish by emitting the JSON verdict for your persona. A program parses it; nothing else
  you print is read."""

RESOLUTION_STRATEGIES = ["both", "ours", "theirs", "regenerated", "rewritten"]

CONFLICT_RESOLVER_SCHEMA = {
    "type": "object",
    "required": ["status", "summary", "resolutions"],
    "properties": {
        "status": {"type": "string", "enum": ["resolved", "gave_up"]},
        "summary": {"type": "string"},
        "resolutions": {"type": "array", "items": {
            "type": "object", "required": ["path", "strategy", "how"],
            "properties": {"path": {"type": "string"},
                           "strategy": {"type": "string", "enum": RESOLUTION_STRATEGIES},
                           "how": {"type": "string"}}}},
        "questions": {"type": "array", "items": {"type": "string"}},
        "dropped_commits": {"type": "array", "items": {         # SPEC-0259
            "type": "object", "required": ["sha", "reason"],
            "properties": {"sha": {"type": "string", "minLength": 1},
                           "reason": {"type": "string", "minLength": 1}}}},
    },
}

IMPLEMENTER_SCHEMA = {
    "type": "object",
    "required": ["status", "summary"],
    "properties": {
        "status": {"type": "string", "enum": ["done", "partial", "blocked"]},
        "summary": {"type": "string"},
        "changed_files": {"type": "array", "items": {"type": "string"}},
        "tests_run": {"type": "array", "items": {"type": "string"}},
        "ac_status": {"type": "array", "items": {
            "type": "object",
            "properties": {"ac": {"type": "string"}, "met": {"type": "boolean"}}}},
        "blockers": {"type": "array", "items": {"type": "string"}},
        "followup_ideas": {"type": "array", "items": {"type": "string"}},
        "decisions": ATT.DECISIONS_PROPERTY,                               # SPEC-0993
    },
}

GATE_TRIAGER_SCHEMA = {
    "type": "object",
    "required": ["disposition", "fix_brief"],
    "properties": {
        "disposition": {"type": "string", "enum": ["fix", "retry_gate", "waive", "escalate"]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "suspected_flaky": {"type": "boolean"},
        "must_fix": {"type": "array", "items": {
            "type": "object", "required": ["title"],
            "properties": {"gate": {"type": "string"}, "title": {"type": "string"},
                           "detail": {"type": "string"},
                           "files": {"type": "array", "items": {"type": "string"}}}}},
        "waived": {"type": "array", "items": {
            "type": "object",
            "properties": {"gate": {"type": "string"}, "reason": {"type": "string"}}}},
        "fix_brief": {"type": "string"},
        "followup_ideas": {"type": "array", "items": {"type": "string"}},
    },
}

# SPEC-0597: a conformance / test reviewer marks a security finding with this optional
# `category` (the security subset of `ADVERSARIAL_CATEGORIES`); a `major` / `must_fix` with one
# always blocks. Present on every campaign, lean flags or not: the rule is a safety rule.
def _security_category() -> dict:
    return {"type": "string", "enum": list(SECURITY_CATEGORIES)}

CONFORMANCE_REVIEWER_SCHEMA = {
    "type": "object",
    "required": ["verdict", "score", "findings", "ac_assessment", "fix_brief"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fix"]},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "findings": {"type": "array", "items": {
            "type": "object", "required": ["severity", "title", "suggested_fix"],
            "properties": {"severity": {"type": "string",
                                        "enum": ["must_fix", "major", "minor", "nit"]},
                           "ac": {"type": "string"}, "title": {"type": "string"},
                           "category": _security_category(),                # SPEC-0597
                           "detail": {"type": "string"},
                           "suggested_fix": {"type": "string"},
                           "acceptance": {"type": "string"},
                           "files": {"type": "array", "items": {"type": "string"}},
                           **ATT.FINDING_PROPERTIES}}},                     # SPEC-0993
        "ac_assessment": {"type": "array", "items": {
            "type": "object", "required": ["ac", "met"],
            "properties": {"ac": {"type": "string"}, "met": {"type": "boolean"},
                           "evidence": {"type": "string"}}}},
        "fix_brief": {"type": "string"},
    },
}

TEST_REVIEWER_SCHEMA = {
    "type": "object",
    "required": ["verdict", "score", "findings", "coverage_assessment", "fix_brief"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fix"]},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "findings": {"type": "array", "items": {
            "type": "object", "required": ["severity", "title"],
            "properties": {"severity": {"type": "string",
                                        "enum": ["must_fix", "major", "minor", "nit"]},
                           "ac": {"type": "string"}, "title": {"type": "string"},
                           "category": _security_category(),                # SPEC-0597
                           "detail": {"type": "string"},
                           "files": {"type": "array", "items": {"type": "string"}},
                           **ATT.FINDING_PROPERTIES}}},                     # SPEC-0993
        "coverage_assessment": {"type": "array", "items": {
            "type": "object", "required": ["ac", "covered"],
            "properties": {"ac": {"type": "string"}, "covered": {"type": "boolean"},
                           "tests": {"type": "array", "items": {"type": "string"}}}}},
        "fix_brief": {"type": "string"},
    },
}

DIVERGENCE_TRIAGER_SCHEMA = {
    "type": "object",
    "required": ["pick", "why", "items"],
    "properties": {
        "pick": {"type": "string", "enum": ["extra_round", "rework", "escalate"]},
        "why": {"type": "string"},
        "items": {"type": "array", "items": {
            "type": "object", "required": ["title", "label"],
            "properties": {"title": {"type": "string"},
                           "label": {"type": "string",
                                     "enum": ["impl_miss", "spec_silent", "spec_contradicts"]}}}},
    },
}

REVIEW_TRIAGER_SCHEMA = {
    "type": "object",
    "required": ["sort", "note"],
    "properties": {
        "sort": {"type": "array", "items": {
            "type": "object", "required": ["id", "decision", "reason"],
            "properties": {"id": {"type": "string"},
                           "decision": {"type": "string", "enum": ["fix_now", "later", "waive"]},
                           "reason": {"type": "string"}}}},
        "note": {"type": "string"},
    },
}

ADVERSARIAL_CATEGORIES = ["bug", "logic", "security", "injection", "path_traversal",
                          "subprocess", "secrets", "concurrency", "error_handling",
                          "data_loss", "resource_leak", "other"]

ADVERSARIAL_REVIEWER_SCHEMA = {
    "type": "object",
    "required": ["verdict", "score", "findings", "fix_brief"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fix"]},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "findings": {"type": "array", "items": {
            "type": "object", "required": ["severity", "category", "title"],
            "properties": {"severity": {"type": "string",
                                        "enum": ["must_fix", "major", "minor", "nit"]},
                           "category": {"type": "string", "enum": ADVERSARIAL_CATEGORIES},
                           "title": {"type": "string"}, "detail": {"type": "string"},
                           "trigger": {"type": "string"},
                           "files": {"type": "array", "items": {"type": "string"}},
                           "lines": {"type": "array", "items": {"type": "string"}},
                           **ATT.FINDING_PROPERTIES}}},                     # SPEC-0993
        "fix_brief": {"type": "string"},
    },
}

SPEC_REVIEW_INVARIANT = """\
## nw spec review invariants (read before anything else)

You are one run of `nw spec review` on spec `{{spec_id}}`. There is no campaign and no worktree.
- Read only: do not edit, create or delete anything.
- Finish by emitting the JSON verdict for your persona. A program parses it; nothing else
  you print is read."""

SPEC_REVIEW_CAMPAIGN_INVARIANT = """\
## nw spec review invariants (read before anything else)

You are the spec-review step of campaign {{campaign}} on {{spec_id}}, in its worktree. Read only.
Finish with the JSON verdict."""

SPEC_WRITER_INVARIANT = """\
## nw spec writer invariants (read before anything else)

You are the spec writer of campaign {{campaign}} in its worktree. Edit only the spec file you are
told to (new pictures under `.nw-attach/` aside). Finish with the JSON verdict."""

_SEVERITIES = ["must_fix", "major", "minor", "nit"]

SPEC_WRITER_SCHEMA = {
    "type": "object",
    "required": ["status", "summary"],
    "properties": {
        "status": {"type": "string", "enum": ["written", "blocked"]},
        "spec_path": {"type": "string"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "blockers": {"type": "array", "items": {"type": "string"}},
        "decisions": ATT.DECISIONS_PROPERTY,                               # SPEC-1003
    },
}

SPEC_REVIEWER_SCHEMA = {
    "type": "object",
    "required": ["verdict", "findings", "size", "tone", "rationale"],
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "revise", "split"]},
        "size": {"type": "string", "enum": ["xs", "s", "m", "l", "xl"]},
        "tone": {"type": "string", "enum": ["cost-effective", "high-end", "critical"]},
        "rationale": {"type": "string"},
        "findings": {"type": "array", "items": {
            "type": "object", "required": ["severity", "title", "suggested_fix"],
            "properties": {"severity": {"type": "string", "enum": _SEVERITIES},
                           "section": {"type": "string"}, "title": {"type": "string"},
                           "detail": {"type": "string"},
                           "suggested_fix": {"type": "string"},
                           "acceptance": {"type": "string"},
                           **ATT.FINDING_PROPERTIES}}},                     # SPEC-0993
        "suggested_splits": {"type": "array", "items": {
            "type": "object", "required": ["title"],
            "properties": {"title": {"type": "string"}, "scope": {"type": "string"}}}},
    },
}


def reviewer_schema(categories=None) -> dict:
    """SPEC-0371: `ADVERSARIAL_REVIEWER_SCHEMA` with the finding `category` enum replaced by
    `categories` plus `other` (appended only if absent). No `categories`: the default enum, which
    already ends with `other`."""
    schema = json.loads(json.dumps(ADVERSARIAL_REVIEWER_SCHEMA))
    if categories:
        enum = list(categories)
        if "other" not in enum:
            enum.append("other")
        schema["properties"]["findings"]["items"]["properties"]["category"]["enum"] = enum
    return schema


@dataclass(frozen=True)
class Persona:
    name: str
    template_file: str
    schema: dict
    read_only: bool
    invariant: str = INVARIANT
    role: str | None = None             # SPEC-0371: set for declared (non-builtin) personas
    # SPEC-0394: a declared persona's {settings, required, when, template_sha256}; builtins None
    declared: Mapping | None = None
    tier: str = "judge"                 # SPEC-0553: role tier (persona_defs/*.yaml `tier:`)

    @property
    def template(self) -> str:
        # a declared persona carries the absolute path of its template (SPEC-0371): `dir / abs` is `abs`
        return (_TEMPLATES_DIR / self.template_file).read_text(encoding="utf-8")


REVIEW_MARSHAL_SCHEMA = _PK.MARSHAL_SCHEMA               # SPEC-0554: the AC map only
FINDINGS_COLLATOR_SCHEMA = _CO.SCHEMA                    # SPEC-0555: collated findings
PARK_JUDGE_SCHEMA = _PJ.SCHEMA                           # SPEC-0710


# SPEC-0370: the persona registry is data (`persona_defs/*.yaml`). The YAML names code objects
# by key; these maps resolve the keys to the schemas and invariants defined in this module.
SCHEMAS = {
    "implementer": IMPLEMENTER_SCHEMA,
    "gate_triager": GATE_TRIAGER_SCHEMA,
    "conformance_reviewer": CONFORMANCE_REVIEWER_SCHEMA,
    "test_reviewer": TEST_REVIEWER_SCHEMA,
    "adversarial_reviewer": ADVERSARIAL_REVIEWER_SCHEMA,
    "spec_reviewer": SPEC_REVIEWER_SCHEMA,
    "spec_writer": SPEC_WRITER_SCHEMA,
    "review_triager": REVIEW_TRIAGER_SCHEMA,
    "divergence_triager": DIVERGENCE_TRIAGER_SCHEMA,
    "conflict_resolver": CONFLICT_RESOLVER_SCHEMA,
    "review_marshal": REVIEW_MARSHAL_SCHEMA,             # SPEC-0554
    "findings_collator": FINDINGS_COLLATOR_SCHEMA,       # SPEC-0555
    "park_judge": PARK_JUDGE_SCHEMA,                     # SPEC-0710
}
INVARIANTS = {
    "default": INVARIANT,
    "spec_review": SPEC_REVIEW_INVARIANT,
    "spec_writer": SPEC_WRITER_INVARIANT,
    "resolver": RESOLVER_INVARIANT,
}

PLACEHOLDERS = ("campaign", "spec_id", "spec_rel_path", "spec_text", "worktree", "base",
                "loop", "loop_max", "context_files", "gate_results", "pending_brief",
                "previous_verdicts", "diff", "test_files", "tests_touched", "changed_files",
                "schema_text", "idea_text", "triage_input", "divergence_input", "rebase_target", "conflicts",
                "campaign_diff", "base_diff", "landed", "merge_changes", "regenerate", "template_text",
                "write_problems", "write_rules", "epic_text", "human_overrides", "flaky_history",
                "packet_path", "review_mode", "marshal_input", "prior_findings",
                "packet_loop", "collator_input", "packet_view",
                "park_judge_input", "test_rules", "approval_rules",
                "human_notes")

# What the registry validator needs from this module (it cannot import it).
KNOWN = {"output_schemas": frozenset(SCHEMAS), "invariants": frozenset(INVARIANTS),
         "placeholders": PLACEHOLDERS}


def _build_persona(defn) -> Persona:
    return Persona(defn.name, defn.template, SCHEMAS[defn.output_schema], defn.read_only,
                   INVARIANTS[defn.invariant], tier=defn.tier)


# The builtin persona files are parsed on first use of a table below (SPEC-0698).
#
# PERSONAS: builtin layer only; user/project definitions are listed by `nw personas`, never run
# here.
#
# REVIEWER_PERSONAS: the personas that get the review context (diff, gate summary, previous verdicts) and may be listed
# in a profile's `reviewers` (SPEC-0201).
#
# ADOPT_REGISTRY, SPEC-0225: how adoption classifies an open run that has no `step` in its `run.start` (written
# by an earlier runner): persona -> (step kind, review personas or None = the reviewer group).
# Every campaign persona must be here; `spec_reviewer` has no campaign ledger.
_LAZY_TABLES = ("_BUILTIN_DEFS", "PERSONAS", "REVIEWER_PERSONAS", "ADOPT_REGISTRY")


def _tables() -> dict:
    """This module's globals, with the persona tables filled in."""
    g = globals()
    if any(n not in g for n in _LAZY_TABLES):
        defs = PR.load_builtin(KNOWN)
        built = (defs, {d.name: _build_persona(d) for d in defs}, PR.reviewer_personas(defs),
                 PR.adopt_registry(defs))
        for name, value in zip(_LAZY_TABLES, built):
            g.setdefault(name, value)               # never replaces a table already handed out
    return g


def __getattr__(name):
    if name in _LAZY_TABLES:
        return _tables()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# SPEC-0371: the `{{placeholders}}` a declared persona's template may use, per role. Derived from
# the builtin templates of the role (implementer.md; conformance/test/adversarial_reviewer.md;
# gate_triager.md) plus the always-available campaign context. `spec_reviewer`, `spec_writer`,
# `review_triager` and `conflict_resolver` are in no role's subset.
_COMMON_PLACEHOLDERS = frozenset((
    "campaign", "spec_id", "spec_rel_path", "spec_text", "worktree", "base", "loop", "loop_max",
    "context_files", "schema_text", "human_overrides"))
# SPEC-0779: `test_rules` is the one text the implementer and the test reviewer share
ROLE_PLACEHOLDERS = {
    "implementer": _COMMON_PLACEHOLDERS | {
        "gate_results", "pending_brief", "previous_verdicts", "test_rules"},
    "reviewer": _COMMON_PLACEHOLDERS | {
        "diff", "gate_results", "pending_brief", "previous_verdicts", "test_files",
        "tests_touched", "changed_files", "campaign_diff", "test_rules"},
    "triager": _COMMON_PLACEHOLDERS | {
        "gate_results", "pending_brief", "previous_verdicts", "triage_input", "flaky_history"},
}


def get_persona(name, project_root=None, *, user_dir=None) -> Persona:
    """A builtin persona; with `project_root` also one declared by the user or that project
    (SPEC-0371). Without it only builtins are known. `user_dir` is the user personas dir
    (default `<config dir>/personas`, as the CLI)."""
    personas = _tables()["PERSONAS"]
    if name in personas:
        return personas[name]
    if project_root is not None:
        from .persona_defs import load_registry
        registry = load_registry(project_root, user_dir=user_dir)
        if name in registry:
            return registry[name]
    raise ValueError(f"unknown persona {name!r}; known: {', '.join(sorted(personas))}")


def is_reviewer(name, project_root=None, *, user_dir=None) -> bool:
    """SPEC-0394: a builtin reviewer, or (with `project_root`) a persona the user or that project
    declares with `role: reviewer`. Without a root only builtins count."""
    if name in _tables()["REVIEWER_PERSONAS"]:
        return True
    if name in _tables()["PERSONAS"] or project_root is None:
        return False
    from .persona_defs import load_registry
    p = load_registry(project_root, user_dir=user_dir).get(name)
    return p is not None and p.role == "reviewer"


# SPEC-0394: run settings of a declared persona, lowest layer first: these nightwright defaults,
# the profile's entry for the role's builtin, the definition's own keys, the profile's explicit
# `personas.<name>` entry.
DECLARED_DEFAULTS = {"model": "sonnet", "effort": "medium", "max_budget_usd": 1.0}
ROLE_DEFAULT_PERSONA = {"reviewer": "conformance_reviewer", "implementer": "implementer",
                        "triager": "gate_triager"}


def declared_settings(profile, p: Persona) -> dict:
    """The layered settings of declared persona `p` (later layers win key by key). A read-only
    role is forced to `read_only: True`, `permission_mode: dontAsk` whatever the profile says."""
    entries = (profile or {}).get("personas") or {}
    out = dict(DECLARED_DEFAULTS)
    out.update(entries.get(ROLE_DEFAULT_PERSONA.get(p.role)) or {})
    out.update(((p.declared or {}).get("settings")) or {})
    out.update(entries.get(p.name) or {})
    if p.read_only:
        out.update(read_only=True, permission_mode="dontAsk")
    return out


# ---- rendering ---------------------------------------------------------------------------

def _as_text(value) -> str:
    if value is None:
        return "(none)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return "\n".join(f"- {_as_text(v)}" for v in value) if value else "(none)"
    text = str(value)
    return text if text.strip() else "(none)"


def render(text: str, values: dict) -> str:
    """Replace `{{name}}` with `values[name]` (`(none)` when missing/empty). Regex, not
    `str.format`, so braces in spec bodies are left alone."""
    return _PLACEHOLDER_RE.sub(lambda m: _as_text(values.get(m.group(1))), text)


def _summary_line(s) -> str:
    """SPEC-0284: `results: 3 failed, 120 passed; failing: a::b, c::d`, or the parse error."""
    if not isinstance(s, dict):
        return ""
    if s.get("error"):
        return f"results: could not parse {s.get('format')} results ({s['error']})"
    parts = [f"{s[k]} {k}" for k in
             ("failed", "errors", "passed", "skipped") if s.get(k)]
    line = "results: " + (", ".join(parts) or "no tests")
    if s.get("failing"):
        line += "; failing: " + ", ".join(s["failing"])
    return line


def _retries_line(r) -> str:
    """SPEC-0289: how the gate's retry ladder went, from its `attempts`; "" without retries."""
    attempts = r.get("attempts") or []
    ff = next((a for a in attempts if a.get("kind") == "failed-first"), None)
    attempts = [a for a in attempts if a.get("kind") != "failed-first"]
    retried = [a for a in attempts if a.get("attempt")]
    if ff is not None and not attempts:     # SPEC-0358: the prelude reproduced the failure
        return f"failed-first: the previous round's {len(ff.get('failing') or [])} failing ids " \
               "still fail (the rest of the gate was not run)"
    prefix = ""
    if ff is not None:                      # SPEC-0358: the prelude ran, then the normal run
        prefix = "failed-first: previous failing ids " + (
            "timed out" if ff.get("timed_out")
            else f"could not run (pytest exit {ff['exit_code']})"
            if ff.get("exit_code") in TARGETED_UNRESOLVED_EXITS else "passed")
        if not retried:
            return prefix
        prefix += "; "
    if not retried:
        return ""
    targeted = next((a for a in retried if a.get("kind") == "targeted"), None)
    fulls = [a for a in retried if a.get("kind") == "full"]
    ids = len(attempts[0].get("failing") or [])
    full = ""
    if fulls:
        n_ok = sum(1 for a in fulls if a.get("ok"))
        full = (f"full rerun {n_ok}/{len(fulls)} passed" if n_ok
                else f"full rerun {len(fulls)}/{len(fulls)} failed")
    tdesc = f"targeted rerun of {ids} ids"
    if targeted is None:
        line = full
    elif targeted.get("timed_out") or targeted.get("interrupted"):
        line = f"{tdesc} {'timed out' if targeted.get('timed_out') else 'was interrupted'}"
    elif targeted.get("exit_code") in TARGETED_UNRESOLVED_EXITS:
        line = f"{tdesc} could not run (pytest exit {targeted['exit_code']}), " \
               + (full or "no full rerun left")
    elif not targeted.get("ok"):
        line = f"{tdesc} reproduced the failure"
    elif not fulls:
        line = f"{tdesc} passed, no full rerun left (the gate stays failed)"
    elif r.get("ok"):
        line = f"{tdesc} passed, {full}"
    else:
        line = f"targeted rerun passed but {full} (order-dependent or other failure)"
    if r.get("flaky"):
        line += f" (flaky: {', '.join(r['flaky'])})"
    return prefix + "retries: " + line


def render_gate_results(last_gate) -> str:
    """name / required / result / tail (≤ 60 lines each) per gate, or `(none)`."""
    results = (last_gate or {}).get("results") or []
    if not results:
        return "(none)"
    blocks = []
    for r in results:
        status = "ok" if r.get("ok") else ("timed out" if r.get("timed_out") else "FAILED")
        req = "required" if r.get("required", True) else "optional"
        head = f"### gate `{r.get('name')}` — {status} ({req}, exit {r.get('exit_code')})"
        if r.get("cmd"):
            head += f"\ncommand: `{r['cmd']}`"
        res = _summary_line(r.get("summary"))
        if res:
            head += f"\n{res}"
        retries = _retries_line(r)
        if retries:
            head += f"\n{retries}"
        tail_lines = (r.get("tail") or "").rstrip("\n").splitlines()[-_GATE_TAIL_LINES:]
        tail = "\n".join(tail_lines) if tail_lines else "(no output)"
        blocks.append(f"{head}\n```\n{tail}\n```")
    return "\n\n".join(blocks)


def render_flaky_history(cfg, state) -> str:
    """SPEC-0293: one line per currently failing test id that is on the cross-campaign flaky
    record, or `(none known)`. Only the ids failing in `last_gate` are looked up."""
    failing = list(dict.fromkeys(
        i for r in ((state.get("last_gate") or {}).get("results") or []) if not r.get("ok")
        for i in (r.get("summary") or {}).get("failing") or []))
    try:
        known = flaky.lookup(cfg, state.get("project") or "", failing) if failing else {}
    except (OSError, ValueError, TypeError, AttributeError):
        known = {}
    lines = []
    for tid in failing:
        e = known.get(tid)
        if not e:
            continue
        via = ", ".join(f"{label} {e['sources'][key]}" for key, label in
                        (("rerun", "via rerun"), ("triage_retry", "triage retry"))
                        if (e.get("sources") or {}).get(key))
        lines.append(f"- {tid} — flaked {e.get('count')}× in {len(e.get('campaigns') or [])} "
                     f"campaigns (last {str(e.get('last_seen') or '')[:10]}"
                     + (f"; {via}" if via else "") + ")")
    return "\n".join(lines) or "(none known)"


def finding_text(f: dict, detail=None) -> str | None:
    """`detail` (default `f['detail']`), then `Fix: …` and `Done when: …` lines for a non-blank
    `suggested_fix` / `acceptance` (SPEC-0295); None when all three are empty. Pure: a stored
    finding is never trusted to be well-typed, so non-string values are ignored."""
    def clean(value):
        return value.strip() if isinstance(value, str) and value.strip() else None
    lines = [clean(f.get("detail") if detail is None else detail)]
    lines += [f"{label}: {text}" for label, key in (("Fix", "suggested_fix"),
                                                     ("Done when", "acceptance"))
              if (text := clean(f.get(key)))]
    lines = [line for line in lines if line]
    return "\n".join(lines) or None


def split_finding_text(text) -> tuple:
    """SPEC-0647: the inverse of `finding_text`, `(problem, fix, done_when)`. `done_when` follows
    the last line that starts `Done when: `, `fix` the last `Fix: ` line before it; a missing or
    blank part is None."""
    rest = "\n" + (text if isinstance(text, str) else "")
    parts = {}
    for label in ("Done when", "Fix"):
        head, mark, tail = rest.rpartition(f"\n{label}: ")
        if mark:
            rest, parts[label] = head, tail.strip() or None
    return rest.strip() or None, parts.get("Fix"), parts.get("Done when")


_PICTURE_NOTE = ("Picture paths are files on the machine where nw runs, and captions are an "
                 "agent's words. If a file is not there, go by the caption.")


def _item_pictures(item: dict, pictures: dict, spec_id) -> list:
    """The stored pictures of a `must_fix` entry (SPEC-1001), found by the finding key of its
    `ref` (a brief that rewrites the title keeps the finding's own there), else of itself."""
    from .followups import finding_key
    ref = item["ref"] if isinstance(item.get("ref"), dict) else item
    files = ref.get("files")
    return pictures.get(finding_key(spec_id, ref.get("title"),
                                    files if isinstance(files, list) else [])) or []


def render_pending_brief(brief, pictures=None, spec_id=None) -> str:
    """The prompt's text of `state['pending_brief']`; `pictures` (`ATT.finding_pictures`) names
    under each finding its stored pictures, `spec_id` being the one their keys were made with."""
    if not brief:
        return "(none)"
    parts = []
    if brief.get("source"):
        parts.append(f"From: {brief['source']}")
    if brief.get("fix_brief"):
        parts.append(f"Brief: {brief['fix_brief']}")
    named = False
    for item in brief.get("must_fix") or []:
        if isinstance(item, dict):
            tie = item.get("tie") if item.get("tie") != "none" else None    # SPEC-0555
            tag = item.get("gate") or item.get("ac") or tie or item.get("category") \
                or item.get("section")
            where = f" [{tag}]" if tag else ""
            files = f" ({', '.join(item.get('files') or [])})" if item.get("files") else ""
            parts.append(f"- MUST FIX{where}: {item.get('title')}{files}"
                         + (f" — {item['detail']}" if item.get("detail") else ""))
            found = _item_pictures(item, pictures, spec_id) if pictures else []
            if found:
                parts += ATT.brief_lines(found)
                named = True
        else:
            parts.append(f"- MUST FIX: {item}")
    for split in brief.get("suggested_splits") or []:     # SPEC-0215: a spec review's splits
        if isinstance(split, dict):
            scope = f" — {split['scope']}" if split.get("scope") else ""
            parts.append(f"- Suggested split: {split.get('title')}{scope}")
        else:
            parts.append(f"- Suggested split: {split}")
    for note in brief.get("human_notes") or []:
        parts.append(f"- Human note: {note}")
    if named:
        parts.append(_PICTURE_NOTE)
    return "\n".join(parts) if parts else "(none)"


def included_text(name: str) -> str:
    """A shared text file of the persona templates, without its last newline: `test_rules.md`
    (SPEC-0779), `approval_rules.md` (SPEC-0795)."""
    return (_TEMPLATES_DIR / f"{name}.md").read_text(encoding="utf-8").rstrip("\n")


def render_human_notes(notes) -> str:
    """SPEC-0795: the campaign's `state['human_notes']`, one `- (by) text` item per note in the
    order given, later lines indented; `(none)` without notes."""
    lines = []
    for note in notes or []:
        text = "\n  ".join(str(note.get("text") or "").strip().splitlines())
        lines.append(f"- ({note.get('by')}) {text}")
    return "\n".join(lines) or "(none)"


def render_human_overrides(state) -> str:
    """SPEC-0235: the human's waivers and attestations of this campaign, as "do not re-raise"
    lists for the reviewers; `""` when there are none."""
    ov = (state or {}).get("human_overrides") or {}
    waive = [w for w in ov.get("waive") or [] if isinstance(w, dict)]
    attest = [a for a in ov.get("attest") or [] if isinstance(a, dict)]
    parts = []
    if waive:
        lines = ["The human waived these findings; do not raise them again, even reworded:"]
        for w in waive:
            files = f" ({', '.join(w.get('files') or [])})" if w.get("files") else ""
            lines.append(f"- {w.get('severity')} {w.get('title')}{files} — {w.get('reason')}")
        parts.append("\n".join(lines))
    if attest:
        lines = ["The human attested these ACs as met; do not assess them as unmet:"]
        lines += [f"- {a.get('ac')} — {a.get('reason')}" for a in attest]
        parts.append("\n".join(lines))
    if not parts:
        return ""
    return "## Human overrides\n\n" + "\n\n".join(parts)


def render_previous_verdicts(events) -> str:
    """Last two `run.end` events' verdict summaries, newest last."""
    lines = []
    for ev in (events or [])[-_PREVIOUS_VERDICTS:]:
        v = ev.get("verdict") or {}
        summary = v.get("summary") or v.get("fix_brief") or "(no summary)"
        head = v.get("status") or v.get("disposition") or v.get("verdict") or "?"
        lines.append(f"- {ev.get('persona', '?')} run {ev.get('run_id', '?')}: {head} — {summary}")
    return "\n".join(lines) if lines else "(none)"


# ---- tests_touched (SPEC-0205) -----------------------------------------------------------

def _is_test_file(path: str) -> bool:
    """A `.py` file under a `tests/` directory or named `test_*.py` / `*_test.py`; `conftest.py`
    holds helpers, not tests."""
    parts = path.split("/")
    name = parts[-1]
    if not name.endswith(".py") or name == "conftest.py":
        return False
    return "tests" in parts[:-1] or name.startswith("test_") or name.endswith("_test.py")


def _test_defs(source: str):
    """`({name: (start, end)}, parsed)` — the test functions of `source` with their line spans
    (decorators included). `parsed` is False when `ast.parse` failed and the regex fallback was
    used (bare names, `start == end` = the `def` line)."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        lines = {}
        for m in _TEST_DEF_RE.finditer(source):
            n = source.count("\n", 0, m.start(1)) + 1
            lines[m.group(1)] = (n, n)
        return lines, False
    out = {}

    def walk(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test_"):
                    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                    out[f"{prefix}::{node.name}" if prefix else node.name] = \
                        (start, node.end_lineno or node.lineno)
            elif isinstance(node, ast.ClassDef):
                walk(node.body, f"{prefix}.{node.name}" if prefix else node.name)

    walk(tree.body, "")
    return out, True


def _split_diff(text: str) -> dict:
    """`{new_path: [(start, count), …]}` new-side hunk ranges from a `--unified=0` diff,
    split per file on the `diff --git` headers. A quoted or `/dev/null` path gets no entry."""
    hunks = {}
    for section in re.split(r"^diff --git ", text, flags=re.MULTILINE)[1:]:
        m = re.search(r"^\+\+\+ b/(.+)$", section, flags=re.MULTILINE)
        if not m:
            continue
        hunks[m.group(1)] = [(int(a), 1 if b is None or b == "" else int(b))
                             for a, b in _HUNK_RE.findall(section)]
    return hunks


def _hits(span, ranges) -> bool:
    start, end = span
    for s, n in ranges:
        if n == 0:
            if start - 1 <= s <= end:
                return True
        elif s <= end and s + n - 1 >= start:
            return True
    return False


def _capped(names) -> list:
    names = sorted(set(names))
    if len(names) > _TESTS_LIST_MAX:
        extra = len(names) - _TESTS_LIST_MAX
        return names[:_TESTS_LIST_MAX] + [f"\u2026 {extra} more"]
    return names


def _show(worktree, rev, path):
    try:
        return git.git(worktree, "show", f"{rev}:{path}").stdout
    except git.GitError:
        return None


def tests_touched(worktree, base) -> list[dict]:
    """Deterministic, no LLM (SPEC-0205): per test file touched between `base` and HEAD,
    `{path, status: A|M|R|D, changed: [names], removed: [names]}` sorted by path. Names are
    `test_x` or `Class::test_x` (parametrization is not expanded). `changed` = tests whose span
    (decorators included) meets a new-side hunk; `removed` = tests of the base version absent from
    the new one. Lists are capped at 200 plus a trailing `"… N more"`. A `GitError` gives `[]`."""
    try:
        raw = git.git(worktree, "-c", "core.quotepath=off", "diff", "-M", "--name-status", "-z",
                      f"{base}...HEAD").stdout
        full = git.git(worktree, "-c", "core.quotepath=off", "diff", "-M", "--unified=0",
                       f"{base}...HEAD").stdout
        merge_base = git.git(worktree, "merge-base", base, "HEAD").stdout.strip()
    except git.GitError:
        return []
    hunks = _split_diff(full)
    toks = raw.split("\0")
    entries, i = [], 0
    while i < len(toks) and toks[i]:
        code = toks[i][0]
        if code in "RC":
            old, new, i = toks[i + 1], toks[i + 2], i + 3
            similarity = toks[i - 3][1:]
        else:
            old = new = toks[i + 1]
            i += 2
            similarity = ""
        status = {"T": "M", "C": "A"}.get(code, code)
        if status == "A":
            old = None
        if status not in ("A", "M", "R", "D"):
            continue
        old_test = old is not None and _is_test_file(old)
        new_test = status != "D" and _is_test_file(new)
        if not (old_test or new_test):
            continue
        changed, removed = [], []
        old_defs, old_parsed = {}, True
        if old_test:
            src = _show(worktree, merge_base, old)
            if src is not None:
                old_defs, old_parsed = _test_defs(src)
        if new_test:
            src = _show(worktree, "HEAD", new)
            new_defs, new_parsed = _test_defs(src) if src is not None else ({}, True)
            ranges = hunks.get(new)
            if status == "A" or (status == "R" and not old_test):
                changed = list(new_defs)
            elif status == "R" and similarity == "100":
                changed = []
            elif ranges is None:                  # quoted path: no hunk info
                changed = list(new_defs)
            else:
                changed = [n for n, span in new_defs.items() if _hits(span, ranges)]
            if old_parsed and new_parsed:
                removed = [n for n in old_defs if n not in new_defs]
            else:
                keep = {n.rsplit("::", 1)[-1] for n in new_defs}
                removed = [n for n in old_defs if n.rsplit("::", 1)[-1] not in keep]
        else:
            removed = list(old_defs)
        entries.append({"path": new if status != "D" else old, "status": status,
                        "changed": _capped(changed), "removed": _capped(removed)})
    return sorted(entries, key=lambda e: e["path"])


def _changed_files_text(paths) -> str:
    """Sorted paths, one per line: the first 300, then `… N more` (SPEC-0202); `(none)` if empty."""
    paths = sorted(paths)
    if not paths:
        return "(none)"
    shown = paths[:_CHANGED_FILES_MAX]
    if len(paths) > _CHANGED_FILES_MAX:
        shown.append(f"… {len(paths) - _CHANGED_FILES_MAX} more")
    return "\n".join(shown)


# ---- resolver context (SPEC-0221) -----------------------------------------------------------

_RESOLVE_DIFF_MAX_LINES = 600
_RESOLVE_SPECS_MAX = 3
_RESOLVE_SPEC_MAX_LINES = 400
_RESOLVE_LANDED_MAX = 50
_SPEC_ID_RE = re.compile(r"SPEC-(\d{4,})")
_SPEC_FILE_RE = re.compile(r"^docs/specs/(\d{4,})-[^/]*\.md$")


def _cut(text: str, max_lines: int, hint: str) -> str:
    lines = (text or "").splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[:max_lines] + [f"\u2026 truncated: {len(lines) - max_lines} more "
                                          f"line(s); run `{hint}` for the rest"])


def _git_text(worktree, *args) -> str:
    try:
        return git.git(worktree, *args).stdout
    except (git.GitError, OSError):
        return ""


def resolver_key(state) -> str:
    """SPEC-0775: the campaign state key holding the conflict resolver's record and counters:
    `base_update` while a resumed campaign's branch is being updated, else `closing`."""
    return "base_update" if state.get("base_update") else "closing"


def resolve_context(state, resolve, project_cfg) -> dict:
    """Prompt values of the conflict resolver (SPEC-0221) from git reads in the worktree,
    which sits at `resolve["pre_head"]` (the close rebase was aborted). Every range starts at
    `resolve["fork"]`, the merge-base of the campaign branch and the target, never at the
    sha the campaign opened on."""
    worktree = (state.get("repo") or {}).get("worktree")
    spec_rel = (state.get("spec") or {}).get("rel_path")
    resolve = resolve or {}
    fork, pre_head = resolve.get("fork"), resolve.get("pre_head")
    target_sha = resolve.get("target_sha")
    conflicts = list(resolve.get("conflicts") or [])
    regen = (project_cfg or {}).get("merge", {}).get("regenerate") or []
    out = {"rebase_target": target_sha, "conflicts": conflicts,
           "regenerate": [f"{r['path']}: {r['cmd']}" for r in regen] or None}
    if not (worktree and fork and pre_head and target_sha and conflicts):
        return out
    out["campaign_diff"] = _cut(
        _git_text(worktree, "diff", f"{fork}..{pre_head}", "--", *conflicts),
        _RESOLVE_DIFF_MAX_LINES, f"git diff {fork}..{pre_head} -- <conflicts>")
    out["base_diff"] = _cut(
        _git_text(worktree, "diff", f"{fork}..{target_sha}", "--", *conflicts),
        _RESOLVE_DIFF_MAX_LINES, f"git diff {fork}..{target_sha} -- <conflicts>")
    log = [ln.split("\t", 1) for ln in _git_text(
        worktree, "log", "--format=%H%x09%s", f"{fork}..{target_sha}", "--", *conflicts
    ).splitlines() if "\t" in ln]
    lines = [f"- {sha[:10]} {subject}" for sha, subject in log[:_RESOLVE_LANDED_MAX]]
    if len(log) > _RESOLVE_LANDED_MAX:
        lines.append(f"\u2026 {len(log) - _RESOLVE_LANDED_MAX} more commit(s)")
    # the governing specs of the base side: ids named in subjects, spec files the range touched
    changed = [p for p in _git_text(worktree, "diff", "--name-only", "--diff-filter=AM",
                                    f"{fork}..{target_sha}", "--", "docs/specs").splitlines()
               if _SPEC_FILE_RE.match(p) and p != spec_rel]
    by_num = {_SPEC_FILE_RE.match(p).group(1): p for p in changed}
    files, tree = [], None
    for _sha, subject in log:
        if len(files) >= _RESOLVE_SPECS_MAX:
            break
        for num in _SPEC_ID_RE.findall(subject):
            hit = by_num.get(num)
            if hit is None:
                if tree is None:        # one listing of the target's specs, only when needed
                    tree = {}
                    for p in _git_text(worktree, "ls-tree", "-r", "--name-only", target_sha,
                                       "--", "docs/specs").splitlines():
                        m = _SPEC_FILE_RE.match(p)
                        if m and p != spec_rel:
                            tree.setdefault(m.group(1), p)
                hit = tree.get(num)
            if hit and hit not in files:
                files.append(hit)
    files += [p for p in sorted(changed) if p not in files]
    for path in files[:_RESOLVE_SPECS_MAX]:
        text = _show(worktree, target_sha, path)
        if text is not None:
            lines += ["", f"### Governing spec `{path}` (as on the target)", "```markdown",
                      _cut(text, _RESOLVE_SPEC_MAX_LINES, f"git show {target_sha}:{path}"),
                      "```"]
    out["landed"] = "\n".join(lines) if lines else None
    from . import close as CL
    generated = CL.effective_regenerate((project_cfg or {}).get("merge") or {}, worktree)
    out["merge_changes"] = _merge_changes(worktree, fork, pre_head, generated)
    return out


def _merge_changes(worktree, fork, pre_head, generated=()) -> str | None:
    """SPEC-0774: each merge commit of the campaign with a change of its own (the rebase drops
    it), with its files and diff; None when there is none. A merge that cannot be read, or has
    more than two parents, is listed by sha and subject, and never fails the prompt."""
    blocks = []
    log = _git_text(worktree, "log", "-z", "--reverse", "--min-parents=2",
                    "--format=%H%x09%P%x09%s", f"{fork}..{pre_head}")
    for rec in filter(None, log.split("\0")):
        sha, parents, subject = rec.split("\t", 2)
        head = f"### Merge commit {sha[:10]} {subject}"
        if len(parents.split()) > 2:
            blocks.append(f"{head}\n\n{len(parents.split())} parents: its own change cannot "
                          "be computed.")
            continue
        try:
            change = git.merge_own_change(worktree, sha, pre_head, generated)
            if not change.items:
                continue
            paths = sorted({i.path for i in change.items})
            diff = git.git(worktree, "--literal-pathspecs", "diff-tree", "-r", "-p",
                           "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv",
                           "--src-prefix=a/", "--dst-prefix=b/", change.tree, f"{sha}^{{tree}}",
                           "--", *paths, binary=True).stdout.decode("utf-8", "replace")
        except git.GitError:
            blocks.append(f"{head}\n\nIts own change could not be read.")
            continue
        files = "\n".join(f"- {os.fsencode(p).decode('utf-8', 'replace')}" for p in paths)
        hint = f"git show --remerge-diff {sha}"
        blocks.append(f"{head}\n\n{files}\n\n```diff\n"
                      f"{_cut(diff, _RESOLVE_DIFF_MAX_LINES, hint)}\n```")
    return "\n\n".join(blocks) or None


def persona_extra(state, persona, project_cfg) -> dict | None:
    """Persona-specific prompt values built from campaign state."""
    if persona == _PJ.NAME:                                   # SPEC-0710
        return _PJ.context_values(state)
    if persona == "divergence_triager":
        div = state.get("divergence") if isinstance(state.get("divergence"), dict) else {}
        counters = state.get("counters") or {}
        payload = {"signals": div.get("signals"), "loop": div.get("loop"),
                   "rounds": div.get("rounds"),
                   "extra_rounds_used": int(counters.get("divergence_extras") or 0),
                   "extra_rounds_cap": 1}
        return {"divergence_input": json.dumps(payload, indent=2, sort_keys=True, default=str)}
    if persona != "conflict_resolver":
        return None
    return resolve_context(state, (state.get(resolver_key(state)) or {}).get("resolve"),
                           project_cfg)


RED_FIX_MARK = "RED-BASE FIX (no spec)"           # SPEC-0420: opens a fix-forward's "spec"


def build_context(cfg, state, project_cfg=None, *, loop_max=None, previous=None,
                  review=False, with_tests=False, extra=None) -> dict:
    """Prompt values from campaign state (+ project config). `spec_text` is read from the
    worktree so the persona sees the spec as it is on the branch. `previous` = `run.end`
    ledger events (the caller reads them; this stays free of store I/O). `review` adds the
    branch `diff` (≤ 1500 lines) and the `test_files` it touches, read from the worktree;
    `with_tests` adds `tests_touched` (SPEC-0205), pre-rendered as sorted JSON. `extra` = more
    prompt values (SPEC-0206 `triage_input`), merged last."""
    repo = state.get("repo") or {}
    spec = state.get("spec") or {}
    worktree = repo.get("worktree")
    rel = spec.get("rel_path")
    spec_text = None
    if worktree and rel:
        p = Path(worktree) / rel
        if p.is_file():
            spec_text = p.read_text(encoding="utf-8")
    spec_id = state.get("spec_id")
    if state.get("kind") == "fixforward":
        # SPEC-0420: a red-base fix has no spec; the brief takes the spec's place
        spec_id = f"(none: red-base fix, episode {state.get('red_episode')})"
        spec_text = RED_FIX_MARK + "\n\n" + str(state.get("red_brief") or "(no brief)")
    counters = state.get("counters") or {}
    agents = (project_cfg or {}).get("agents") or {}
    diff = test_files = changed_files = None
    if review and worktree and repo.get("base"):
        try:
            d = git.diff_text(worktree, repo["base"], _DIFF_MAX_LINES)
            changed = sorted(git.changed_files(worktree, repo["base"]))
            diff, test_files = d, [f for f in changed if f.startswith("tests/")]
            changed_files = _changed_files_text(changed)
        except (git.GitError, OSError):
            pass
    touched = None
    if with_tests and worktree and repo.get("base"):
        entries = tests_touched(worktree, repo["base"])
        touched = json.dumps(entries, indent=2, sort_keys=True) if entries else None
    ctx = {
        "campaign": state.get("id"),
        "spec_id": spec_id,
        "spec_rel_path": rel,
        "spec_text": spec_text,
        "worktree": worktree,
        "base": repo.get("base"),
        "loop": counters.get("loops", 0),
        "loop_max": loop_max,
        "context_files": list(agents.get("context_files") or []),
        "gate_results": render_gate_results(state.get("last_gate")),
        "flaky_history": render_flaky_history(cfg, state),
        "pending_brief": render_pending_brief(           # SPEC-1001: with the stored pictures
            state.get("pending_brief"),
            ATT.finding_pictures(cfg, state) if state.get("pending_brief") else None,
            state.get("spec_id")),
        "previous_verdicts": render_previous_verdicts(previous),
        "human_overrides": render_human_overrides(state),
        "diff": diff,
        "test_files": test_files,
        "tests_touched": touched,
        "changed_files": changed_files,
        "test_rules": included_text("test_rules"),
        "approval_rules": included_text("approval_rules"),
        "human_notes": render_human_notes(state.get("human_notes")),
    }
    ctx.update(extra or {})
    return ctx


def output_section(p: Persona) -> str:
    """SPEC-0394: the generated `## Output` block of a declared reviewer, read from its schema
    (so the category list is exactly what `--json-schema` enforces)."""
    props = p.schema["properties"]
    item = props["findings"]["items"]
    fprops = item["properties"]
    optional = [k for k in fprops if k not in item["required"]]
    code = lambda xs, sep: sep.join(f"`{x}`" for x in xs)                      # noqa: E731
    return "\n".join([
        "## Output",
        "",
        "Finish with ONE JSON object and nothing after it:",
        "",
        f"- `verdict`: {code(props['verdict']['enum'], ' | ')} (`fix` when any finding must "
        "be addressed)",
        f"- `score`: integer {props['score']['minimum']}..{props['score']['maximum']}",
        "- `findings`: a list; each finding has",
        f"  - `severity`: {code(fprops['severity']['enum'], ' | ')}",
        f"  - `category`: one of {code(fprops['category']['enum'], ', ')}",
        "  - `title`: one line",
        f"  - optionally {code(optional, ', ')}",
        "- `fix_brief`: what the implementer should change (empty when `verdict` is `pass`)",
    ])


def build_prompt(persona, ctx: dict, invariant: str | None = None) -> str:
    """Persona template + invariant block, both rendered from `ctx`. Deterministic.
    `invariant` replaces the persona's own block (SPEC-0214). A declared reviewer gets the
    generated Output section between the two (SPEC-0394)."""
    p = get_persona(persona) if isinstance(persona, str) else persona
    inv = p.invariant if invariant is None else invariant
    body = render(p.template, ctx).rstrip("\n")
    if p.declared is not None and p.role == "reviewer":
        body += "\n\n" + output_section(p)
    return body + "\n\n" + render(inv, ctx) + "\n"


def prompt_sha256(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


# ---- request -----------------------------------------------------------------------------

class ReviewerLoadError(ValueError):
    """SPEC-0966: a declared persona's definition or template cannot be loaded; the campaign
    parks `config_invalid` like any broken profile."""

    def __init__(self, persona, error):
        super().__init__(f"profile: reviewer '{persona}': {error}")


def _gate_tool_patterns(project_cfg) -> list[str]:
    out = []
    for gate in (project_cfg or {}).get("gates") or []:
        cmd = (gate.get("cmd") or "").strip()
        if cmd:
            out.append(f"Bash({cmd}*)")
    return out


# SPEC-0553: with `lean.tiers` pinned, only a human's edit of the spec on the base branch may
# raise a campaign; a size/tone the writer adds is ignored and reported (`cap_ignored`).
LEAN_SPEC_WRITER_NOTE = (
    "Do not write `size:` or `tone:` keys in the spec front matter. They are set only by a "
    "human, by hand, and a value written inside a campaign is ignored.")


def build_request(cfg, profile, project_cfg, state, persona, *, run_dir,
                  previous=None, extra=None, invariant=None) -> RunRequest:
    """Turn profile + project config + campaign state into a `RunRequest` for `persona`.

    Model / effort / budget come from the profile's persona settings. The implementer's
    permission mode follows the project (`agents.permission_mode`, default bypassPermissions,
    so a project can opt into an allowlist); read-only personas keep the profile's mode and run
    `--restricted`. The implementer's allowlist is the project's `agents.allowed_tools` plus a
    `Bash(<gate cmd>*)` pattern per gate. `extra` = additional prompt values (`triage_input`).
    `invariant` overrides the persona's invariant block (the in-campaign spec reviewer).

    SPEC-0394: the persona is resolved against the project's main checkout
    (`project_cfg["_root"]`), so a declared persona is found and a campaign worktree's
    `.nw/personas/` is never read; its settings are layered by `declared_settings`."""
    from .persona_defs import user_personas_dir
    project_root = (project_cfg or {}).get("_root")
    user_dir = user_personas_dir(cfg)
    try:
        p = get_persona(persona, project_root, user_dir=user_dir)
    except (ValueError, OSError) as e:
        if persona in _tables()["PERSONAS"]:
            raise
        raise ReviewerLoadError(persona, e) from e
    settings = persona_settings(profile, persona) if persona in _tables()["PERSONAS"] \
        else declared_settings(profile, p)
    if persona == _PJ.NAME:          # SPEC-0710: `agentic.auto_decisions` wins over the profile
        settings = {**settings, **_PJ.run_settings(cfg, state)}
    repo = state.get("repo") or {}
    worktree = Path(repo.get("worktree") or ".")
    agents = (project_cfg or {}).get("agents") or {}
    read_only = bool(settings.get("read_only", p.read_only))
    if read_only:
        permission_mode = settings.get("permission_mode") or "dontAsk"
        allowed = ()
    else:
        permission_mode = agents.get("permission_mode") or settings.get("permission_mode") \
            or "bypassPermissions"
        allowed = tuple(list(agents.get("allowed_tools") or []) + _gate_tool_patterns(project_cfg))
    from . import gate_agent_tests as AT                    # SPEC-0798
    heavy_tests = AT.prompt_section(cfg, project_cfg, persona)
    if heavy_tests:
        allowed = (*allowed, AT.ALLOWED_TOOL)
    extra = {**(persona_extra(state, persona, project_cfg) or {}), **(extra or {})} or None
    is_rev = persona in _tables()["REVIEWER_PERSONAS"] or (p.declared is not None and p.role == "reviewer")
    pk = None
    if _PK.on(state):                                       # SPEC-0554: pinned at open
        if persona == _PK.MARSHAL:
            extra = {**(extra or {}), **_PK.marshal_values(cfg, state)}
        elif is_rev:
            pk = _PK.review_values(cfg, state, persona)
            if pk is not None:
                extra = {**(extra or {}), **pk}
    ctx = build_context(cfg, state, project_cfg, loop_max=profile.get("loop_max"),
                        previous=previous,
                        review=persona in _tables()["REVIEWER_PERSONAS"] or persona == "divergence_triager"
                        or (p.declared is not None and p.role == "reviewer"),
                        with_tests=persona == "test_reviewer", extra=extra)
    env = {
        "NW_CAMPAIGN": str(state.get("id") or ""),
        "NW_DATA_DIR": str(cfg.get("data_dir") or ""),
        "NW_CONFIG_DIR": str(cfg.get("config_dir") or ""),
        "NW_SPEC_ID": str(state.get("spec_id") or ""),
        "NW_WORKTREE": str(worktree),
        "NW_BASE": str(repo.get("base") or ""),
        "NW_PERSONA_RUN": "1",     # SPEC-0272: org writes refuse inside an agent run
        "NW_PERSONA": str(persona),   # SPEC-0425: `nw campaign note` attributes to it
    }
    cid = str(state.get("id") or "")
    if cid:           # SPEC-0253: a private TMPDIR per run, removed when its result is recorded
        env.update(tmp_env(store.child_tmp(cfg, cid, f"run-{Path(run_dir).name}", create=True)))
        env["NW_RUN_ID"] = Path(run_dir).name     # SPEC-0798: owns the run's agent test jobs
    if persona == "conflict_resolver":
        env["NW_REBASE_TARGET"] = str(ctx.get("rebase_target") or "")
    alias = str(settings.get("model") or "sonnet")
    from . import effort_ceiling as _EC
    effort, clamped_from = _EC.clamp_effort(settings.get("effort"), _EC.ceiling(cfg))  # SPEC-0557
    from .model_sets import bind, models_of, resolve_model_set
    from . import runner as _R
    base_effort = effort
    chosen = resolve_model_set(cfg, project_root=project_root, state=state)
    set_providers = {m.split("/", 1)[0] for m in models_of(chosen)}
    if chosen is not None:
        bound = bind(chosen, persona, alias, effort)
        model, model_alias, spawn_runner = bound["model"], bound["model_alias"], bound["runner"]
    else:
        model, model_alias = mapped_model(
            cfg, alias, effort, campaign=state, project=state.get("project"),
            project_root=project_root, cursor_model=settings.get("cursor_model"))
        spawn_runner = None
    pi_provider = pi_id = pi_thinking = None
    if spawn_runner == "pi":
        pi_provider, pi_id = model.split("/", 1)
        pi_thinking = effort or "high"
    elif not spawn_runner and _R.resolve_runner(cfg, campaign=state, project=state.get("project")) == "pi":
        row = _R.map_pi_model(alias, effort, cfg, project_root=project_root)
        pi_provider, pi_id, pi_thinking = row["provider"], row["id"], row["thinking"]
    prompt = build_prompt(p, ctx) if invariant is None else build_prompt(p, ctx, invariant)
    system_append = render(p.invariant if invariant is None else invariant, ctx)
    pictures = ATT.prompt_for(p.schema)
    if pictures:                        # SPEC-0993: with the generated block, so overrides get it
        prompt = prompt.rstrip("\n") + "\n\n" + pictures + "\n"
        system_append += "\n\n" + pictures
    json_schema = p.schema
    if pk is not None:                                      # SPEC-0554: the packet note + schema
        prompt = prompt.rstrip("\n") + "\n\n" + _PK.note(ctx) + "\n"
        json_schema = _PK.extend_schema(p.schema)
    tier = None
    from . import tiers as T
    if T.tiers_on(state):                                   # SPEC-0553: pinned at open
        tier = T.persona_tier(p, state)
        backend = spawn_runner or _R.resolve_runner(cfg, campaign=state,
                                                    project=state.get("project"))
        if tier == "deep" or not T.explicit_model(cfg, profile, p, model_set=chosen,
                                                  backend=backend, project_root=project_root):
            row = T.tier_model(cfg, backend, tier, project_root)
            # SPEC-0891: a set keeps its providers: another provider's row is ignored
            ignored = backend == "pi" and chosen is not None \
                and row["model"].split("/", 1)[0] not in set_providers
            if not ignored:
                effort = row["effort"] or effort
            if ignored:
                pass                    # the persona's set model stays
            elif backend == "cursor":
                from .model_sets import cursor_id
                model, model_alias = cursor_id(row["model"], effort), alias
            elif backend == "pi":
                model, model_alias = row["model"], alias
                pi_provider, pi_id = model.split("/", 1)
                pi_thinking = effort or "high"
            else:
                model, model_alias = row["model"], None
        if persona == "spec_writer":
            prompt += "\n\n" + LEAN_SPEC_WRITER_NOTE
    if persona == _PJ.NAME:          # SPEC-0710: the tier map's model, `lean.tiers` on or off
        judge = _PJ.settings(cfg, state.get("project"))
        backend = spawn_runner or _R.resolve_runner(cfg, campaign=state,
                                                    project=state.get("project"))
        row = T.tier_model(cfg, backend, judge["tier"], project_root)
        tier = judge["tier"] if tier else None      # recorded only on a lean-tiers campaign
        effort = row["effort"] or effort
        chosen_model = judge["model"] or row["model"]
        if backend == "pi" and chosen is not None and not judge["model"] \
                and row["model"].split("/", 1)[0] not in set_providers:
            chosen_model, effort = f"{pi_provider}/{pi_id}", base_effort     # SPEC-0891
        if backend == "cursor":
            from .model_sets import cursor_id
            model, model_alias = cursor_id(chosen_model, effort), alias
        elif backend == "pi":
            if "/" not in chosen_model:          # a set model named without its provider
                chosen_model = f"anthropic/{chosen_model}" \
                    if chosen_model.startswith("claude-") else _R.map_pi_model(
                        chosen_model, effort, cfg, project_root=project_root)["model"]
            model, model_alias = chosen_model, alias
            pi_provider, pi_id = model.split("/", 1)
            pi_thinking = effort or "high"
        else:
            model, model_alias = chosen_model, None
    from . import pi_consent as _PC                          # SPEC-0891: the permission
    _, refused = _PC.route(cfg, state.get("project"),
                           "pi" if pi_provider else "claude", pi_provider)
    if refused:                     # the run is built for claude: alias, or the claude tier row
        spawn_runner, pi_provider, pi_id, pi_thinking = "claude", None, None, None
        effort, model, model_alias = base_effort, alias, None
        pinned = None               # the park judge's configured claude model
        if persona == _PJ.NAME:
            judge = _PJ.settings(cfg, state.get("project"))
            tier_name = judge["tier"]
            if judge["model"] and "/" not in judge["model"]:
                pinned = judge["model"]
        else:
            tier_name = tier
            if tier_name and tier_name != "deep" and T.explicit_model(
                    cfg, profile, p, backend="claude", project_root=project_root):
                tier_name = None
        if tier_name:
            row = T.tier_model(cfg, "claude", tier_name, project_root)
            effort, model = row["effort"] or effort, pinned or row["model"]
        _PC.note(cfg, state, refused)
    from . import auto_decisions as _AD                      # SPEC-0675: "the request says so"
    if (is_rev or persona == "implementer" or p.role == "implementer") \
            and _AD.accept_on(cfg, state):
        prompt = prompt.rstrip("\n") + "\n\n" + _AD.PROMPT_NOTE + "\n"
    fin = _EC.apply(cfg, effort=effort, model=model, pi_thinking=pi_thinking,
                    runner=spawn_runner or _R.resolve_runner(
                        cfg, campaign=state, project=state.get("project")),
                    clamped_from=clamped_from)              # SPEC-0557: the one final pass
    effort, model, pi_thinking, clamped_from = (
        fin["effort"], fin["model"], fin["pi_thinking"], fin["clamped_from"])
    sess = {}
    from . import private_tmp as _PT
    from . import sessions as _SS
    if _SS.managed(state, persona):                         # SPEC-0556: pinned at open
        sess = _SS.shape(cfg, state, persona, ctx, prompt,
                         backend=spawn_runner or _R.resolve_runner(
                             cfg, campaign=state, project=state.get("project")),
                         model=model, tier=tier)
        prompt = sess.pop("prompt", prompt)
    from . import picture_notes as _PN                      # SPEC-0791
    rel = (state.get("spec") or {}).get("rel_path")
    pictures = _PN.note(persona, project_root, worktree=repo.get("worktree"),
                        base=repo.get("base"), spec_path=worktree / rel if rel else None)
    if pictures:            # after `shape`, so a continued session and its fallback both get it
        prompt = _PN.append(prompt, pictures)
        if sess.get("fresh_prompt"):
            sess["fresh_prompt"] = _PN.append(sess["fresh_prompt"], pictures)
    if heavy_tests:         # SPEC-0798: after `shape`, as the picture note above
        prompt = prompt.rstrip("\n") + "\n\n" + heavy_tests + "\n"
        if sess.get("fresh_prompt"):
            sess["fresh_prompt"] = sess["fresh_prompt"].rstrip("\n") + "\n\n" + heavy_tests + "\n"
    return RunRequest(
        persona=persona,
        prompt=prompt,
        system_append=system_append,
        cwd=worktree,
        model=model,
        effort=effort,
        max_budget_usd=float(settings.get("max_budget_usd") or 1.0),
        timeout_s=int(profile.get("run_timeout_s") or 1800),
        permission_mode=permission_mode,
        read_only=read_only,
        allowed_tools=allowed,
        add_dirs=(worktree,),
        json_schema=json_schema,
        env=env,
        run_dir=Path(run_dir),
        profile=profile.get("name"),
        profile_sources=tuple(profile.get("sources") or ()),
        model_alias=model_alias,
        pi_provider=pi_provider,
        pi_id=pi_id,
        pi_thinking=pi_thinking,
        runner=spawn_runner,
        backend=("claude" if refused else os.environ.get("NW_AGENTIC_RUNNER"))  # SPEC-0891
        or spawn_runner or _R.resolve_runner(
            cfg, campaign=state, project=state.get("project")),      # SPEC-0867
        tier=tier,
        project=str(state.get("project") or "") or None,        # SPEC-0891
        effort_clamped_from=clamped_from,
        private_tmp=bool(cid) and _PT.enabled(cfg),             # SPEC-0713
        **sess,
    )
