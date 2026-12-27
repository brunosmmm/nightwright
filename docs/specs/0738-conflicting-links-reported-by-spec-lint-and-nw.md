---
id: SPEC-0738
title: "Conflicting links reported by spec_lint and nw spec lint"
short_title: "Conflicting links in lint"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1787
parent: SPEC-0676
milestone: "M9: agentic workflow"
depends_on: [SPEC-0677, SPEC-0707, SPEC-0730]
tags: [cli, specs, queue]
---

## Context

[SPEC-0730](./0730-links-set-at-creation-and-enforced.md) refuses unknown and conflicting epics when
a new item is queued or a spec is made from an idea. Neither linter looks at them. A `parent` that
contradicts an epic's Breakdown, or two epics naming one idea, can be written by hand and nothing
says so. An old idea with such a conflict is still queued with a warning.

## Goals / Non-goals

**Goals**
- `spec_lint` and `nw spec lint` report conflicting links.
- A conflict that a change brings in is an error. One that was already there is a warning.
- No spec written from a queued idea fails lint for a conflict that `nw queue add` could have seen.

**Non-goals**
- Comparing a spec with an idea's `:EPIC:` in the linters. The ideas files are not in the repository.
- Unknown epics, which the linters already report as before.
- Any change to what the close step refuses.
- Repairing old conflicts, or changing `nw links check`.
- Ready-to-close epics on the roadmap (IDEA-1786).

## Decision

Both linters report two conflicts, read from spec files only. In the repository a finding is an error
when a spec involved is new or changed against the merge base, and a warning otherwise, or when there
is no base ref. In the outbox, where there is no merge base, a spec is new when it was `created` on
or after `spec_links.LINKS_REQUIRED_FROM`. `nw queue add`, `nw spec new` and `nw spec reserve` refuse
an idea of any age whose conflict would make its spec fail lint.

This changes one case of SPEC-0730: an old idea with such a conflict is refused, not warned.

## Design

### The two conflicts (`spec_links.py`)

| Conflict | Condition | Reported on |
|---|---|---|
| parent against Breakdown | a spec that is not an epic has `source_idea: IDEA-N` and `parent: P` (`none` included), and the Breakdown of an epic other than P names IDEA-N | the child spec (outbox: and that epic file) |
| two epics | the Breakdowns of two or more epics name IDEA-N | once, naming the epics (outbox: on each of those epic files) |

"Names" means `parse_breakdown_existing` on a Breakdown bullet. A bare mention of an id is not a
name. Ids are compared without case or zero padding. A missing `parent:` stays the missing-key error
alone. One function takes the parsed specs of one set (the repository's `docs/specs/`, or one outbox
project directory) and returns the findings with the files involved. Both linters and the queue use
it. Each message names the epic files and the fix: correct `parent:` or remove the Breakdown line.

`parse_breakdown_existing`, the bullet splitter it needs, and the bodies of `close._normalize_spec`
and `close._unstamp` move to `spec_links.py`. `specs.py` and `close.py` keep their names as imports or
thin wrappers, so their callers and tests do not change. `spec_links.py` still imports nothing from
the package, because `tools/spec_lint.py` loads it by path. It may import the standard library and
`yaml`; the front matter splitter and the post-merge module are passed in as arguments.

### New and changed specs (`tools/spec_lint.py`)

**Merge base.** `--base REF` gives it as `git merge-base HEAD REF`. Without the option it is
`git merge-base HEAD` with whichever of `origin/HEAD`, `origin/main` and `main` resolve, so a stale
local or remote ref does not move it back. The working tree is compared, uncommitted and untracked
files included.

**New:** the merge base has no file at the spec's path. **Changed:** the two texts differ after the
close step's normalization, which also ignores here:

- the front matter keys `superseded_by`, `short_title`, `size` and `tone` (besides `status` and
  `updated`);
- an idea id stamped on a split remainder line that is unfiled at the merge base. The linter has no
  campaign record, so it takes `- IDEA-N — TITLE …` as stamped when TITLE, whole or truncated as
  `_unstamp` accepts it, is the title of an unfiled line there.

Adding a link key counts as a change: `_added_links` is not applied. `spec_drift` keeps its own rule
(only the recorded stamps, and none of the extra keys).

**Severity.** A finding is an error when any spec involved (the child or an epic) is new or changed.
One exception covers split parts and successors, which must copy their original's links: a new child
whose `source_idea` and `parent` both equal those of a spec at the merge base does not count as new.

Warnings are printed to stderr and do not change the exit code. `validate()` takes the base as an
optional argument and returns errors as before; without it every conflict is a warning. Base files
are read only when there is a finding. If git is missing, the directory is not a repository, or no
base ref resolves, every conflict is a warning and one line says that no base was found.

### Outbox (`outbox_lint.py`)

The code is `link-conflict`, run over the specs of the linted file's project directory, also when one
file is linted. The finding is an error when any spec involved has `created` on or after
`LINKS_REQUIRED_FROM`, else a warning (an undated spec is old). `nw spec lint` reports it, and
`nw spec lint --strict` also fails on an old one. `spec_lint --outbox` runs the same code.
`nw spec export` does not run the outbox lint and is unchanged.

A linted file gets only the findings in which it is involved: a parent conflict is attached to the
child file and to the epic file whose Breakdown names the idea, a two-epics conflict to each epic
file. A full-outbox run may therefore list a parent conflict under both files. Conflicts between
other specs are not reported for a linted file.

### Refusal at creation (`agentic/queue.py`)

`check_idea_links`, the one link check of the three commands, first asks whether the spec made from
the idea would fail. It takes the epics of the spec's project whose Breakdown names the idea id,
read by the same function as the linters (by id string, not by `Index._carriers_for`). It compares
them with the `parent` the spec will actually get, from the same code that writes it: the
`--set-epic` value or the `:EPIC:` (which `specs._idea_parent` turns into `none` when it is unknown),
else `identity.breakdown_epic` with the same `project` and `outbound` arguments as `_idea_parent`
(`nw spec new`, `nw spec reserve`) or `_idea_record_epic` (`nw queue add`); no result is `none`.
`check_idea_links` gets `outbound` from its caller for this. `breakdown_epic` can return no epic
although one names the idea by id string: a `--target` other than the idea's `:PROJECT:`, or a
reused id that `_carriers_for` gives to another heading. If two or more epics name the idea, or the
one epic differs from that `parent`, the command refuses, whatever the idea's age:

`IDEA-N has conflicting epics (…): correct its :EPIC: (nw idea epic IDEA-N --set SPEC-NNNN) or remove
the Breakdown line of SPEC-NNNN that names it`

For two epics the message asks only for the Breakdown line to remove. Missing and unknown epics keep
SPEC-0726's date rule. So do conflicts the linters cannot see: an epic in another project's set.
`nw queue add SPEC-NNNN` is unchanged, since an unchanged spec only warns.

The check reads only the epics whose text holds the id, as `_breakdowns_of` does, so SPEC-0724's
preview budget holds.

### Docs

`SCHEMA.md` states both conflicts, what makes a spec new or changed, the severities and the refusal.
The `nw-orient` text about links at creation is brought in line.

### Known limits

- Idea ids can be reused. The linters compare ids only, so an old spec and a newer epic that mean
  different headings by one id can be reported. It stays a warning until one of them changes.
- A revision of an old spec that already conflicts turns the warning into an error. The fix is on the
  base branch: remove the Breakdown line, or supersede the spec.

## Alternatives considered

- **Make new or changed depend on `created` in the repository too:** an edit to an old spec could
  then add a conflict and only warn.
- **Report a parent conflict as an error only when the child changes:** a Breakdown line added later
  would not be caught when it is made.
- **Use the recorded stamps in the linter:** `spec_lint` is standalone and runs outside campaigns.
- **Keep warning old ideas at `nw queue add`:** the spec-write campaign would then block on lint.

## Acceptance criteria

- [x] In a git checkout with a base ref, a new or changed spec whose `parent` (`none` included)
      differs from an epic whose Breakdown names its `source_idea` makes `spec_lint` exit 1; the same
      conflict in unchanged specs is a warning and exit 0.
- [x] The same finding is an error when only the epic is new or changed.
- [x] Two epics naming one idea are reported once: an error if either is new or changed, else a
      warning.
- [x] A spec that differs from the merge base only in `status`, `updated`, ticks, `### Test record`,
      `### As shipped`, the Clock Log, post-merge lines, `superseded_by`, `short_title`, `size`,
      `tone` or a stamped id on a formerly unfiled remainder line (whole or truncated title) is not
      changed.
- [x] A new spec that copies `source_idea` and `parent` from a spec at the merge base only warns.
- [x] Without a base ref, or outside git, every conflict only warns and `spec_lint` says why.
- [x] `nw spec lint` and `spec_lint --outbox` report `link-conflict`: an error for a spec involved
      that was created on or after `LINKS_REQUIRED_FROM`, else a warning. Linting by id reports a
      parent conflict for the child's id and for the naming epic's id, a two-epics conflict for each
      epic's id, and neither for an unrelated spec's id.
- [x] `nw queue add`, `nw spec new --from-idea` and `nw spec reserve --from-idea` refuse an idea of
      any age whose spec would fail on a conflict, name `nw idea epic` or the Breakdown line, and
      take no number, file or campaign. Unknown and missing epics on old ideas still only warn.
- [x] A spec written from an idea that those commands accept has no `link-conflict` error.
- [x] `spec_drift` results are unchanged: the close-step drift tests pass without edits.
- [x] `SCHEMA.md` states the rule.

## Test plan

- **Automated tests:** `tests/test_link_conflicts.py` (`pytestmark = pytest.mark.fast`), with a
  temporary git repository holding epics and specs committed on `main` and changed on a branch,
  an outbox directory with specs dated on both sides of `LINKS_REQUIRED_FROM`, and an idea store.
  It covers each criterion above, including an uncommitted and an untracked spec. For the outbox it
  lints the child, the epic and an unrelated spec by id. For the refusal it includes an idea with no
  `:EPIC:` named by one epic of the `--target` project, where `--target` differs from the idea's
  `:PROJECT:` (`nw spec new` refuses), and an old idea with a reused id that `_carriers_for` gives
  to another heading than the one the naming epic reads by id (refused, not only warned).
- **Changed tests:** in `tests/test_links_at_creation.py`, the old-idea cases `conflicting`,
  `none_listed` and `listed_twice` of `test_queue_add_idea_new_is_refused_and_old_warns`, and
  `test_old_conflicting_idea_queues_and_its_spec_passes`, now expect the refusal. The `unknown` case
  and the spec cases stay. Any dashboard preview case that relies on an old Breakdown conflict being
  only a warning changes the same way.
- **Regression guard:** the close-step drift, spec lint, outbox lint, links-repair, identity and
  queue-add-links tests pass unchanged. `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** run `python3 tools/spec_lint.py` on the real repository and read every
  warning against the files it names; it exits 0. Run `uv run nw spec lint` on the real outbox. Add a
  throwaway Breakdown line that contradicts an old spec, see exit 1, and remove it.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_link_conflicts.py tests/test_links_at_creation.py`: pass.
- Regression guard, all pass: `test_agentic_spec_drift.py`, `test_agentic_close.py`,
  `test_agentic_remainders.py`, `test_spec_remainders.py`, `test_park_auto.py`,
  `test_park_rework.py`, `test_postmerge_checks.py`, `test_spec_link_keys.py`,
  `test_spec_lint_*.py`, `test_outbox_lint.py`, `test_links_repair.py`, `test_links_check.py`,
  `test_identity*.py`, `test_queue_add_links.py`, `test_dashboard_idea_actions.py`,
  `test_skills.py`, `test_seed_children.py`, `test_orders.py`. The close-step drift tests were not
  edited. The affected tests were left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- Manual, real repository: `spec_lint` exits 0 with no link warnings (33 epics, no conflict found).
  A throwaway `existing IDEA-004` line in SPEC-0004's Breakdown gave exit 1 naming the spec with
  `parent: none`; the line was removed.
- Manual, real outbox: `nw spec lint` reports 0 errors and 3 `link-conflict` warnings, one conflict
  (IDEA-450) under each of JEROME-0002, JEROME-0007 and JEROME-0008. All three files have the line.
- After review: added tests for a stamp on a truncated remainder title, `--set-epic` / `--no-epic`
  against a Breakdown on an old idea, and the default base with a stale local `main`.
  `test_link_conflicts.py` passes (45 tests), and each group fails when its behavior is removed.

### As shipped (2026-12-27)

- `spec_links.py` also holds `link_conflicts`, `breakdown_ideas`, `id_key`, `bullet_items` and
  `merge_wrapped_lines`. The queue reads the naming epics through `identity.naming_epics`.
- `specs._idea_parent` now upper-cases a hand-written `:EPIC:`. Without it a lower-case id was
  written as `parent: none`, which lint would report on an idea the commands had accepted.
- The `--target` refusal applies when `breakdown_epic` gives no parent, which takes an outbox epic
  with a bare `SPEC-` id. With a `PROJ-NNNN` outbox id the epic is written as the `parent`, so there
  is no conflict and the idea is accepted.
- The outbound set is the outbox project directory, as for `nw spec lint`. Epics in the target
  repository's own `docs/specs/` are another set.

## Rollout / migration

No file is rewritten. Old conflicts show as warnings. An idea campaign that was queued before this
ships and has such a conflict fails lint in its spec phase; the message names the line to remove.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
