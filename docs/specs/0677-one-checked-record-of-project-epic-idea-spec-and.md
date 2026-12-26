---
id: SPEC-0677
title: "One resolver for project, epic, idea, spec and waits, with a check for broken links"
short_title: "Identity resolver and links check"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [cli, specs, ideas]
kind: feature
parent: SPEC-0676
source_idea: IDEA-1673
---

## Context

The links between project, epic, idea and spec are optional, and each reader resolves them its own
way. Measured 2026-12-26:

- `docs/specs/spec.schema.json` has no project field, and `source_idea` and `parent` are optional.
  114 of 654 internal specs name no idea.
- A spec number is not unique: SPEC-0001 to 0003 exist in more than one project.
- `agentic/roadmap_view.py` reads an epic's members from the child's `parent` only, so SPEC-0651
  shows 0 of 0 finished. Its `_unmet` follows `after` entries only of kind `spec`, matches needs
  inside one project, and reads internal specs only.
- Ideas already record prerequisites (`:AFTER:`, SPEC-0562) and an epic (`:EPIC:`, SPEC-0307), but
  the roadmap reads neither for an unqueued idea (23 open ideas have `:AFTER:`, 119 have `:EPIC:`).

This is the first part of the first child of [SPEC-0676](./0676-work-identity.md). The other parts
of IDEA-1673 are listed under *Split remainders* and need this one, except the branch lookup.

## Goals / Non-goals

**Goals**
- One resolver answers project, epic, idea, spec, waits and kind for any piece of work.
- A decided absence (`none`) can be recorded and differs from a missing link.
- Every broken link can be listed.

**Non-goals**
- Setting links at creation or refusing without them (`nw spec new`, `nw spec reserve`,
  `nw queue add`, spec writing) and enforcing them in `spec_lint`.
- An `identity` object in any JSON document.
- Finding a spec that lives only on a campaign branch with `nw spec status`.
- Changing old records (IDEA-1674).
- Any screen, page or terminal layout (IDEA-1669, IDEA-1675). The roadmap's progress counts, rows,
  `needs` and `children` keep their present values and meaning.
- A new mechanism for prerequisites or epics on ideas.

## Decision

Add one resolver, `src/nightwright/identity.py`, keyed by (project, id). It reads the links that
already exist. Unknown values are explicit: `"none"` (decided) or `"not recorded"` (missing). The
literal `none` becomes valid in the link fields, and the read-only `nw links check` lists every
broken link.

## Design

### The record

```
{"project": str, "kind": "work" | "merge" | "repair",
 "epic": str, "epic_project": str, "idea_id": str, "spec_id": str,
 "waits": "none" | "not recorded" | [{"ref", "ref_kind": "spec"|"idea"|"campaign",
           "project", "idea_id", "spec_id", "met": true|false|null}],
 "conflicts": [{"field", "values": [{"value", "project", "source"}]}]}
```

No top-level string field is null, empty or absent. `conflicts` is `[]` when there is none. In a
wait entry every key is present, `met` is null only when the ref does not resolve, and `project`,
`idea_id` and `spec_id` read `"none"` when the target has none and `"not recorded"` when unknown.

- **kind**: `merge` for merge campaigns, `repair` for `redmain.RED_KINDS` (fix-forward and
  revert), else `work`. A `split` campaign with no spec and no idea is `merge`. Merge and repair
  records read `"none"` for epic, idea and spec; their waits follow the common rule below.
- **project**: a spec's project is where its file lives (internal directory = Meta-Tools, outbox
  folder, or the project's `docs/specs`). No front matter key is added. A campaign without a spec
  uses its `project`; an unqueued idea uses `:PROJECT:`, else `"not recorded"`.
  `spec_scope.idea_project` and ownership rules do not change.
- **idea_id**: the spec's `source_idea`; for a `source_request` spec, the idea whose `:REQ:` matches;
  else the single idea whose `:SPEC:` names the spec. Every match passes the SPEC-0267 date rule
  (`specs._pick_idea`), so a reused id is never linked. A `source_idea` that resolves to nothing or
  fails the rule reads `"not recorded"`.
- **spec_id**: `"none"` for an idea with no spec yet; `"not recorded"` for a `:SPEC:` that resolves
  to nothing. An idea with several specs gives one record per spec, and each campaign shows its own.

### Epic

The sources are the spec's `parent`, any epic Breakdown line `existing IDEA-NNN`
(`specs.parse_breakdown_existing`) naming its idea, and the idea's `:EPIC:`. An epic spec with no
`parent` and no other source reads `"none"`.

- Sources that are absent are ignored. Two different (project, id) values conflict. An explicit
  `none` against an id from another source also conflicts. A conflict sets `epic` and
  `epic_project` to `"conflict"` and lists each value and its source in `conflicts`.
- A bare `SPEC-NNNN` in `parent` or a Breakdown resolves in the file's own project. In `:EPIC:`,
  and in the `parent` of an outbox spec (which is copied from `:EPIC:`), it resolves in the idea's
  project if that project has the epic, else in Meta-Tools. `PROJ-NNNN` resolves to its own project.
- `epic_project` is the resolved epic's project. When `epic` is `"none"` or `"not recorded"`,
  `epic_project` reads the same. An id that names no known epic reads `"not recorded"`.

**Members.** `epic_members(project, id)` returns one `{record, state}` per spec, or one per idea
with no spec, whose sources name that epic (a conflicting item is listed under each epic named).
Unseeded Breakdown lines are not members. `state` is `finished` for a spec with status `done`, or
for an idea with no spec in state `PROMOTED`; `dropped` for a `rejected` or `superseded` spec or a
`DROPPED` idea with no spec; else `open`.

### Waits

The waits are the union of the spec's `depends_on`, the live campaign's `after` and the idea's
`:AFTER:`, queued or not. Listed refs are kept even if another source says none. With no refs,
`depends_on: []` or `:AFTER: none` reads `"none"`. Any record with no `depends_on` key, no campaign
`after` entry and no `:AFTER:` reads `"not recorded"`.

A bare `SPEC-NNNN` ref resolves in the waiting item's project only (SPEC-0327). Idea ids,
`PROJ-NNNN` ids and campaign ids resolve across projects. An unresolvable ref stays listed with
`met: null`. For a resolved ref, `met` is true when:

- **spec**: the spec is delivered by the rule `queue.dependency_met` applies;
- **idea**: `queue.after_met` holds for an idea entry, evaluated with the target idea's project;
- **campaign**: the campaign is `MERGED`.

### Loading

`identity.Index(cfg)` loads once per command: internal specs, outbox specs, each configured
project's `docs/specs`, live campaigns' specs, campaign states and idea headings. It reads idea
headings with the fast parser now in `roadmap_view._idea_heads` (moved here and extended with ID
and `:CREATED:`), not `load_tasks`. A project's repo copy of a spec wins over its outbox copy. It
offers `of_spec(project, id)`, `of_idea(id)` (a list), `of_campaign(state)` and `epic_members`. An
unreadable source makes the affected values `"not recorded"`; it never raises.

Idea ids in records are local output only (SPEC-0535); no commit, branch or PR title code reads
them.

### The literal `none`

- `parent: none` and `source_idea: none` are valid front matter (`spec.schema.json`: `parent`
  accepts `none`; `SCHEMA.md` documents it). `:EPIC: none` is valid on an idea, and
  `nw idea epic IDEA --set none` writes it without an unknown-epic warning.
- `nw idea after IDEA --none` writes `:AFTER: none` and excludes `--add`, `--set`, `--remove` and
  `--clear`; a later `--add` replaces it.
- A dependency-free module `src/nightwright/spec_links.py` holds `link_value(mapping, key)`, which
  returns None for absent or `none`. Every reader that treats `source_idea`, `parent` or `:EPIC:`
  as an id uses it (including `specmeta`, `spec_lint`, `roadmap_view` and its `_PLAIN_FIELDS`,
  `queue`, `specs`, `export`, `report`, `followups`, the TUI and `spec_write`), so `none` never
  groups unrelated specs as siblings. `spec_write` compares both sides through it, so
  `parent: none` and an absent key match. Only the resolver tells the two apart.

### `nw links check`

`nw links check [--project NAME] [--json] [--strict]` is read-only. It lists broken links over all
projects' specs and open ideas, each with project, id and source:

| Code | Condition |
|---|---|
| `missing_project`, `missing_idea`, `missing_epic` | the field reads `"not recorded"` and no code below explains it |
| `unresolved_idea`, `unresolved_epic`, `unresolved_spec`, `unresolved_wait` | a recorded ref names nothing |
| `reused_id_mismatch` | an idea id match fails the date rule |
| `conflicting_epic` | the epic conflict above, or one idea listed by two epics' Breakdowns |

A `conflicting_epic` finding names the fix (set `parent` or `:EPIC:`, or remove the Breakdown
line). Waits that read `"not recorded"` are not broken links; the summary counts them. JSON is
`nw.links.v1`. Exit 0, or 1 with `--strict` and any finding.

## Alternatives considered

- **A `project` key in spec front matter**: the file's location already decides it, and a second
  copy could disagree.
- **The id wins over an explicit `none`**: hides that one of the two records is wrong.
- **One spec for all of IDEA-1673**: too large for one campaign, and its lint and queue changes
  carry their own risk.

## Acceptance criteria

- [x] For work, merge and repair campaigns, specs and unqueued ideas, no top-level string field is
      null, empty or absent, `conflicts` is `[]` when there is none, and every wait entry has all
      its keys, with `met` null only for an unresolved ref.
- [x] Missing links read `"not recorded"` and decided absences `"none"`, and `none` in `parent`,
      `source_idea`, `:EPIC:` and `:AFTER:` (written by `nw idea after --none`) is never treated as
      an id by any reader.
- [x] Specs and epics that share a number in two projects resolve separately, a bare `:EPIC:` id
      follows the stated rule, and a reused idea id is not linked.
- [x] Two different epic ids, or `none` against an id, give `"conflict"` with each source named.
- [x] The SPEC-0651 fixture yields 10 members: 6 finished, and 4 open with the waits in the Test
      plan.
- [x] Waits on specs, ideas and campaigns resolve across projects and for unqueued ideas and specs
      of other projects, with `met` as defined for each ref kind.
- [x] `nw links check` reports each listed code, writes nothing, and honors `--project`, `--json`
      and `--strict`.
- [x] The index loads once per command without `load_tasks`, and an unreadable source yields
      `"not recorded"` instead of an error.

## Test plan

- **Automated tests** (new files, each with the module-level marker `pytestmark = pytest.mark.fast`):
  - `tests/test_identity.py`: each kind, each missing link and `none`; `depends_on` absent and `[]`;
    two projects sharing a spec number and an epic number; the date rule; several specs per idea;
    conflicts, with one case each for `parent: none` against `:EPIC:`, `parent: none` against a
    Breakdown line, `:EPIC: none` against `parent` and `:EPIC: none` against a Breakdown line; `met`
    for each ref kind; load-once and unreadable sources; the two fixtures below; the `none` readers
    and `nw idea after --none`; a source guard that fails on a direct read of `source_idea` or
    `parent` as an id outside `spec_links.py`.
  - `tests/test_links_check.py`: every code, `--project`, `--json`, `--strict`, no files written.
- **SPEC-0651 fixture** (temporary store). The epic's Breakdown has seven `existing IDEA-NNN` lines
  (961, 761, 1173, 1631, 1630, 1217, 1337) and two unseeded lines.

  | Member | Source | State | Waits |
  |---|---|---|---|
  | SPEC-0665 / IDEA-961 (`done`) | Breakdown | finished | not checked |
  | SPEC-0666 / IDEA-761 (`done`) | Breakdown | finished | not checked |
  | SPEC-0668 / IDEA-1173 (`done`) | Breakdown | finished | not checked |
  | SPEC-0669 / IDEA-1631 (`done`) | Breakdown | finished | not checked |
  | SPEC-0664 / IDEA-1635 (`done`) | `parent` | finished | not checked |
  | SPEC-0671 / IDEA-1636 (`done`) | `parent` | finished | not checked |
  | SPEC-0655 / IDEA-1630 (`accepted`) | Breakdown | open | `"not recorded"` |
  | IDEA-1132, no spec | `:EPIC:` | open | IDEA-1630, unmet |
  | IDEA-1217, no spec | Breakdown | open | IDEA-1630, unmet |
  | IDEA-1337, no spec | Breakdown | open | IDEA-1630, unmet |

  The fixture records links that the live data lacks on 2026-12-26 (the two `parent` keys, the
  `:EPIC:` and the three `:AFTER:`); adding them to live data is IDEA-1674.
- **Cross-project fixture:** boardwright outbox spec BOARDWRIGHT-0002 with `source_idea: IDEA-1608`,
  not queued, where IDEA-1608 has `:AFTER:` naming a Meta-Tools idea; the record's project is
  boardwright and the wait resolves to Meta-Tools.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** run `nw links check` on the real store and confirm the output is
  plausible against the counts in Context.
- **Regression guard:** the existing roadmap, queue and spec tests pass at the queue's gates.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_identity.py tests/test_links_check.py`: 40 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests, including the existing roadmap, queue and spec tests, were left to the
  queue's gates.
- Manual: `nw links check` on the real store (about 5 s, 1423 items): 1198 findings:
  `missing_epic` 938, `reused_id_mismatch` 130, `missing_idea` 118, `missing_project` 8,
  `conflicting_epic` 2, `unresolved_spec` 2; 895 items have no recorded waits. `missing_idea` is
  close to the 114 specs in Context. A sample of the mismatches is real: the specs predate the
  `:CREATED:` of the idea that now holds their `source_idea` id.
  A later run reads 1200: the 2 added `unresolved_wait` are other live campaigns' specs that
  depend on SPEC-0655, which is on main but not in this branch's `docs/specs`.

### As shipped (2026-12-26)

- A repo copy of a spec wins over the outbox copy key by key: keys it lacks stay from the outbox
  copy, because the nw-native export drops `source_idea`.
- A project's `spec_dir` from `outbox_targets` is scanned besides `docs/specs`.
- `queue.after_met` takes an optional `idea_task` lookup, so idea waits never call `load_tasks`.
- A `PROJ-NNNN` spec wait is also met by a `MERGED` campaign of that spec, as the queue treats
  outbound dependencies. A spec ref with no file reads `met: null`, even with a merged campaign.
- A Breakdown line naming an id that several ideas carry links the one the date rule picks against
  the epic's `created`.
- `spec_links` also has `is_none` and `raw_value`. `tools/spec_lint.py` loads it by path, and a
  copy of the linter outside the checkout imports it from the package.
- `nw idea after IDEA --remove` on `:AFTER: none` leaves it unchanged.
- A `:SPEC:` claim counts only when the spec has no `source_idea` of its own (named or `none`);
  such a claimant reads `spec_id` `"not recorded"` and `nw links check` checks its own links.
- A spec that exists only in a live campaign's worktree meets a wait once its campaign is `MERGED`.
- A campaign wait entry takes `idea_id` and `spec_id` from the target's spec, else its idea.
- A bare `:SPEC:` resolves to the internal spec when that spec names the idea as `source_idea`,
  even if the idea's `:PROJECT:` is another one (SPEC-0327).
- `epic_members` does not also list an idea whose `:SPEC:` claims a spec already counted.
- An unreadable repo copy of a spec does not replace the outbox copy.
- With `--project`, the `items` and `waits_not_recorded` summary counts stay global, and
  `missing_project` findings (project `"not recorded"`) are filtered out.
- The source guard is in `tests/test_identity.py` (marked `tree_guard`) with an allow-list for
  writes and for `parent` keys that are not front matter.

## Rollout / migration

Land the resolver, `spec_links.py` with its readers, and `nw links check`. No stored record is
rewritten; old gaps read `"not recorded"` until IDEA-1674 repairs them.

## Split remainders

- Links set at creation and enforced by the lint — `nw spec new`, `nw spec reserve`, `nw queue add`,
  spec writing, templates and skill text, `spec_lint` and `nw spec lint` rules (missing and
  conflicting links in new or changed specs; old ones warn), and the close-step exception.
  On `nw queue add`, an idea's epic is written with `--set-epic ID` or `--no-epic`; the existing
  `--epic ID` (queue an epic's children) keeps its meaning, each item it expands to is checked like
  any other, and `--set-epic` with `--epic` is refused. Items created before the ship date queue
  with a warning. A spec counts as changed only if it differs from the base after the close step's
  normalization (`close._normalize_spec`: `status`, `updated`, checkbox ticks, `### Test record`,
  `### As shipped`, `## Clock Log`), also ignoring `superseded_by`, `short_title`, `size` and `tone`;
  the rule lives in `spec_links.py`, shared by linter and close step, and each case is tested.
  Spec writing accepts the addition of an absent `parent` or `source_idea` key in amend mode. In
  split mode each part carries `parent` (the original's, else `none`) and `source_idea` (the
  original's, else `none` when it has no `source_request`). The close step accepts the same addition.
- Identity in machine documents — the record as a nested `identity` object in the snapshot,
  backlog, escalation, spec review, campaign and roadmap documents (existing keys unchanged),
  `members` on roadmap epic rows, one index per document, and a test that a request-sourced
  campaign's commits, branch and PR title carry no idea id.
- Spec status finds a spec on a campaign branch — `nw spec status` looks in live campaign worktrees
  and `nw/*` branches of the same project, reports `branch` and `campaign`, and refuses `--set`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
