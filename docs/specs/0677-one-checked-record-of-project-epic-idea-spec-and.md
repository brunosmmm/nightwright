---
id: SPEC-0677
title: "One checked record of project, epic, idea, spec and waits for every piece of work"
short_title: "One checked record for all work"
status: proposed
owner: user
created: 2026-12-26
milestone: "M9: agentic workflow"
tags: [cli, specs, ideas, dashboard]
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
- `_link_spec_idea` (`src/nightwright/agentic/queue.py`) is best effort and only logs a failure.
- `agentic/roadmap_view.py` reads an epic's members from the child's `parent` only, so SPEC-0651
  shows 0 of 0 finished. Its `_unmet` follows `after` entries only of kind `spec`, matches needs
  inside one project, and reads internal specs only.
- Ideas already record prerequisites (`:AFTER:`, SPEC-0562) and an epic (`:EPIC:`, SPEC-0307), but
  the roadmap reads neither for an unqueued idea (23 open ideas have `:AFTER:`, 119 have `:EPIC:`).

This is the first child of [SPEC-0676](./0676-work-identity.md). The other children need it.

## Goals / Non-goals

**Goals**
- One resolver answers project, epic, idea, spec, waits and kind for any piece of work.
- A missing or conflicting link is refused when it is made, and every existing one is listed.
- Machine documents carry the record, so later screens do not join ids themselves.

**Non-goals**
- Changing old records (IDEA-1674).
- Any screen, page or terminal layout (IDEA-1669, IDEA-1675). The roadmap's progress counts, rows,
  `needs` and `children` keep their present values and meaning.
- A new mechanism for prerequisites or epics on ideas.

## Decision

Add one resolver, `src/nightwright/identity.py`, keyed by (project, id). It reads the links that
already exist. Unknown values are explicit: `"none"` (decided) or `"not recorded"` (missing).
Creation commands set the links or refuse, the linter fails on a broken link in a new or changed
spec, `nw links check` lists every broken link, and JSON documents gain an `identity` object.

## Design

### The record

```
{"project": str, "kind": "work" | "merge" | "repair",
 "epic": str, "idea_id": str, "spec_id": str,
 "waits": "none" | "not recorded" | [{"ref", "ref_kind": "spec"|"idea"|"campaign",
           "project", "idea_id", "spec_id", "met": true|false|null}],
 "conflicts": [{"field", "values": [{"value", "source"}]}]}
```

No field is ever null, empty or absent. `epic` is `"conflict"` when sources disagree, and
`conflicts` names each value and where it was read. An empty `conflicts` list means no conflict.

- **kind**: `merge` for merge campaigns, `repair` for `redmain.RED_KINDS` (fix-forward and
  revert), else `work`. A `split` campaign with no spec and no idea is `merge`. Merge and repair
  records read `"none"` for epic, idea, spec and waits, plus any `after` entries they carry.
- **project**: a spec's project is where its file lives (internal directory = Meta-Tools, outbox
  folder, or the project's `docs/specs`). No front matter key is added. A campaign without a spec
  uses its `project`; an unqueued idea uses `:PROJECT:`, else `"not recorded"`.
  `spec_scope.idea_project` and ownership rules do not change.
- **idea_id**: the spec's `source_idea`; for a `source_request` spec, the idea whose `:REQ:` matches;
  else the single idea whose `:SPEC:` names the spec. Every match passes the SPEC-0267 date rule
  (`specs._pick_idea`), so a reused id is never linked.
- **spec_id**: `"none"` for an idea with no spec yet; `"not recorded"` for a `:SPEC:` that resolves
  to nothing. An idea with several specs gives one record per spec, and each campaign shows its own.
- **epic**: the union of the spec's `parent`, any epic Breakdown line `existing IDEA-NNN`
  (`specs.parse_breakdown_existing`) naming its idea, and the idea's `:EPIC:`. An epic spec with no
  `parent` reads `"none"`.
- **waits**: the union of the spec's `depends_on`, the live campaign's `after` and the idea's
  `:AFTER:`, queued or not. `[]` in `depends_on`, or `:AFTER: none`, reads `"none"`. An idea with no
  `:AFTER:` and no other source reads `"not recorded"`, never `"none"`. A bare `SPEC-NNNN` resolves
  in the waiting item's project only (SPEC-0327); idea ids, `PROJ-NNNN` ids and campaign ids
  resolve across projects. An unresolvable ref stays listed with `met: null`.

`identity.Index(cfg)` loads once per command or document: internal specs, outbox specs, each
configured project's `docs/specs`, live campaigns' specs, campaign states and idea headings. It
reads idea headings with the fast parser now in `roadmap_view._idea_heads` (moved here and extended
with ID and `:CREATED:`), not `load_tasks`. A project's repo copy of a spec wins over its outbox
copy. It offers `of_spec(project, id)`, `of_idea(id)`, `of_campaign(state)` and
`epic_members(project, id)`. An unreadable source makes the affected values `"not recorded"`; it
never fails the document.

### The literal `none`

- `parent: none` and `source_idea: none` are valid front matter (`spec.schema.json`: `parent`
  accepts `none`). `:EPIC: none` is valid on an idea. `nw idea after IDEA --none` writes
  `:AFTER: none` and excludes `--add`, `--set`, `--remove` and `--clear`; a later `--add` replaces it.
- A dependency-free module `src/nightwright/spec_links.py` holds `link_value(mapping, key)`, which
  returns None for absent or `none`, and the repo-only link rules. Every reader of `source_idea`,
  `parent` or `:EPIC:` uses it (including `specmeta`, `spec_lint`, `roadmap_view` and its
  `_PLAIN_FIELDS`, `queue`, `specs`, `export`, `report`, `followups`, the TUI and `spec_write`), so
  `none` is never treated as an id or groups unrelated specs as siblings.

### Creation

- `nw spec new`: writes `source_idea` and always a `parent` line (the idea's `:EPIC:`, else `none`).
  It refuses an `:EPIC:` that names no known epic and names the fix (`nw idea epic IDEA --set`).
  A scaffold without `--from-idea` needs `--no-idea` and writes `source_idea: none`.
- Campaign spec writing (`agentic/spec_write.py`) requires `parent: none` where it now requires no
  `parent` key. `docs/specs/TEMPLATE*.md` and `SCHEMA.md` document both keys and `none`.
- `nw spec reserve`: requires one of `--idea ID` / `--no-idea` and one of `--epic ID` / `--no-epic`,
  checks that the ids resolve, stores them on the reservation record and prints the two front matter
  lines (the `--json` document gains `idea_id` and `epic`). The `AGENTS.md` and skill text that
  names the command is updated.
- `nw queue add`: resolves the record before creating the campaign. It refuses a missing,
  unresolved or conflicting link for a spec or idea created on or after
  `spec_links.LINKS_REQUIRED_FROM` (the date this ships), naming the exact line or command that
  fixes it. Older ones are queued with a warning, so the repair is not a prerequisite for the queue.
  For an idea, `--epic ID` / `--no-epic` write `:EPIC:`, and a missing `:PROJECT:` is set to the
  campaign's project. Batch and epic adds refuse per item. Merge and repair campaigns are exempt.

### Lint

`tools/spec_lint.py` loads `spec_links.py` by path and checks `missing_idea` (no `source_idea` and
no `source_request`), `missing_epic` (no `parent` key on a non-epic) and `conflicting_epic` (an
`existing IDEA-NNN` Breakdown line disagreeing with the `parent` of that idea's spec, or one idea
listed by two epics). It reads only repo files; `:EPIC:` conflicts belong to `nw links check`.

A finding **fails** the lint when an involved spec is new or changed against
`merge-base(main, HEAD)`, including uncommitted and untracked files. Edits only to `status`,
`updated`, `superseded_by` or checkbox ticks do not count as changed, so closing and superseding
old specs still works. Other findings print as warnings, as do all findings when git or the base is
unavailable. The close step's governing-change check accepts the addition of an absent
`source_idea` or `parent` key, so a campaign on an old spec can satisfy the rule.

`nw spec lint` applies the two missing-link rules to outbound specs created on or after
`LINKS_REQUIRED_FROM`, and warns on older ones.

### `nw links check`

`nw links check [--project NAME] [--json] [--strict]` is read-only. It lists every broken link over
all projects, specs and open ideas: `missing_idea`, `missing_epic`, `missing_project`,
`conflicting_epic`, `unresolved_idea`, `unresolved_epic`, `unresolved_spec`, `unresolved_wait` and
`reused_id_mismatch`, each with project, id and source. `"not recorded"` waits are not a broken link;
the summary counts them. JSON is `nw.links.v1`. Exit 0, or 1 with `--strict` and any finding.

### `nw spec status` on a branch

When `spec_scope.resolve_in_scope` finds no file, `nw spec status` looks in live campaign worktrees
and then `nw/*` branches of the same project's repo (never another project's). It reports the
status, and `branch` (and `campaign` when known) in text and JSON. With several copies, the newest
live campaign wins, then the newest commit. `--set` on a spec found this way is refused.

### JSON documents

Each item row gains `identity` (the record above) in: the dashboard snapshot (`nw.dashboard.v1`,
delivered rows included), `nw.queue.backlog.v1`, `nw.escalation.list.v1`, `nw.spec.reviews.v1`,
the campaign document and the roadmap document. Roadmap epic rows also gain `members` (the records
of `epic_members`). Nesting under one key is deliberate: several rows already have `spec_id`,
`idea_id` or `project` keys with null or default values, and those keep their meaning. The record is
computed at read time and never stored.

Records are local output only. Nothing that builds a commit message, branch name or PR title reads
them (SPEC-0535).

## Alternatives considered

- **A `project` key in spec front matter**: the file's location already decides it, and a second
  copy could disagree.
- **Flat `idea_id`, `spec_id`, `waits` keys on each row**: collides with existing keys and would
  change what their null means.
- **A baseline file of old broken specs for the lint**: needs upkeep and conflicts between
  branches; the git diff says what is new or changed.
- **Refusing every unlinked spec in `nw queue add`**: blocks accepted old specs until the repair.

## Acceptance criteria

- [ ] For work, merge and repair campaigns, specs and unqueued ideas the resolver returns every
      field of the record, never null, empty or absent.
- [ ] Each missing link reads `"not recorded"` and each decided absence `"none"`; an idea without
      `:AFTER:` never reads as independent.
- [ ] Two projects with the same spec number resolve to separate records.
- [ ] A reused idea id created after the spec is not linked, and is reported.
- [ ] Epic members are the union of `parent`, Breakdown lines and `:EPIC:`; disagreement gives
      `"conflict"` with both sources. The SPEC-0651 fixture yields 10 members, 4 open with their
      waits and 6 finished.
- [ ] Waits on specs, ideas and campaigns resolve, including across projects and for unqueued ideas
      and specs of other projects (the BOARDWRIGHT-0002 / IDEA-1608 fixture).
- [ ] `none` in `parent`, `source_idea`, `:EPIC:` and `:AFTER:` is never treated as an id.
- [ ] `nw spec new`, `nw spec reserve` and `nw queue add` set the links or refuse as described;
      pre-cutoff items queue with a warning.
- [ ] `spec_lint` fails on each of its three rules in a new or changed spec, warns for untouched
      ones, and ignores bookkeeping-only edits.
- [ ] A campaign can add an absent link key to its spec and still close.
- [ ] `nw links check` reports every listed code, writes nothing and honors `--strict`.
- [ ] `nw spec status` finds a spec that exists only on a campaign branch and refuses `--set` on it.
- [ ] Each listed JSON document gains `identity` and no existing key changes value or meaning; the
      index is built once per document.
- [ ] A request-sourced campaign's commits, branch and PR title carry no idea id.

## Test plan

- **Automated tests** (new files, each with the module-level marker `pytestmark = pytest.mark.fast`):
  - `tests/test_identity.py`: each kind, each missing link and `none`, repeated spec numbers, the
    date rule, several specs per idea, conflicts, waits of all three ref kinds across projects, and
    the SPEC-0651 and BOARDWRIGHT-0002 / IDEA-1608 fixtures built in a temporary store.
  - `tests/test_identity_links_rules.py`: one test per lint rule, new versus changed versus
    untouched versus bookkeeping-only in a temporary git repo, no-git fallback, outbound rules, and
    the close check accepting an added link key.
  - `tests/test_identity_creation.py`: `spec new`, `spec reserve`, `queue add` refusals and warnings
    on both sides of the cutoff, `idea after --none`, and campaign spec writing with `parent: none`.
  - `tests/test_links_check.py`: every code, `--project`, `--json`, `--strict`, no files written.
  - `tests/test_identity_json.py`: each document keeps its previous keys and values and gains
    `identity`; the index is built once and `load_tasks` is not called by the resolver; a
    request-sourced campaign's commit message, branch and PR title hold no idea id.
- Extend `tests/test_spec_status.py` for the branch-only spec and the refused `--set`.
- `python3 tools/test_tiers.py --check` exits 0, and `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** run `nw links check` on the real store and confirm the output is
  plausible against the counts in Context; run `nw spec status` on a spec that is only on a live
  campaign branch.
- **Regression guard:** the existing roadmap, queue, dashboard and spec tests pass at the queue's
  gates; a source guard in `tests/test_identity.py` fails on a direct read of `source_idea` or
  `parent` as an id outside `spec_links.py`.

## Rollout / migration

1. Land the resolver, `spec_links.py` and `nw links check`.
2. Land the creation checks, lint rules and skill and template text, with `LINKS_REQUIRED_FROM` set
   to that day.
3. Land the JSON fields. No stored record is rewritten; old gaps read `"not recorded"` until
   IDEA-1674 repairs them.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
