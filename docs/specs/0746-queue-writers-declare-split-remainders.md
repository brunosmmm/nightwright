---
id: SPEC-0746
title: "Queue writers declare split remainders"
short_title: "Spec writers declare left-out scope"
status: done
source_idea: IDEA-1789
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
tags: [agentic, queue, specs]
parent: SPEC-0651
depends_on: [SPEC-0665]
---

## Context

[SPEC-0665](./0665-split-scope-silently-disappears-when-the-queue-s.md) defined the
`## Split remainders` section and the epic gates that account for it, and left the queue writers to
this spec. [SPEC-0702](./0702-split-off-parts-of-a-merged-spec-are-never-queued.md) files and queues
the declared lines. Both act only on what a writer chose to declare.

Today `src/nightwright/agentic/spec_write.py` does not check the section:

- `REQUIRED_HEADINGS` (line 22) does not name it, and `_content_problems` never reads its lines.
- `personas/spec_writer.md` says how to write a `needs` note, not that left-out scope must be
  declared.
- `write_rules` tells a revising writer that follows a split review to list the other parts under
  Non-goals, where nothing files them. A split run does not mention the original's remainder lines.
- A writer may delete a tracked line, or write `dropped:`, which only a human may write.
- `personas/spec_reviewer.md` does not look for undeclared left-out scope.

## Goals / Non-goals

**Goals**
- Every spec a queue writer writes, revises, splits or amends states what it left out.
- A writer cannot silently lose, drop or defer declared scope.
- Scope that disappears from the unfiled lines is visible on the campaign.

**Non-goals**
- The section grammar, the accounting and the epic gates (SPEC-0665).
- Filing and queueing the declared lines (SPEC-0702).
- Making dependents wait for split-off parts (IDEA-1801).
- Rejecting a bad `needs` note. SPEC-0702 holds such a part.
- Checking specs written by hand or by an implementer, and outbound specs.
- Backfilling the section into existing specs.

## Decision

1. The writer must write `## Split remainders` in all four modes (write, revise, split, amend) and
   declare there every part of the idea that the spec leaves out, not only under Non-goals.
2. Code rejects a writer run that breaks a checkable rule, against the lines present at the commit
   the run started from. A rejected run is rolled back and retried like any other write problem.
3. Removing an unfiled line in a revise or amend run is allowed, and recorded as a `major`
   `bookkeeping` finding.
4. The spec reviewer makes undeclared left-out scope a `major` finding.

## Design

### 1. Baseline (`spec_write.snapshot`)

`snapshot` takes two new optional arguments and adds two keys to `state.spec_write`:

- `remainders_before`: the `specmeta.parse_remainders` entries (`kind`, `ref`, `title`, `line`) of
  a file at `HEAD`. The file is `path` in revise and amend mode, and the argument `original`
  (`state.split.original_rel`) in split mode. Write mode records `[]`.
- `suggested_splits`: in revise mode, the number of `suggested_splits` in `state.pending_brief`,
  else 0. The retry brief keeps that list, so a retry has the same requirement.

A baseline file that cannot be read fails the step the way other `snapshot` git errors do.

A `spec_write` record without `remainders_before` (taken before this change) skips the checks of
Design 2 that compare with the baseline. The section and grammar checks still apply.

### 2. Checks (`_content_problems`)

`"Split remainders"` joins `REQUIRED_HEADINGS`, which rejects a missing section in every mode.
A new helper, called from `_content_problems`, returns these problems. Each names the line or title
and starts with `split remainders:`. "Line text" means the line with whitespace collapsed.

| Rule | Rejected when |
|---|---|
| grammar | `parse_remainders` reports a problem, whoever wrote the line |
| human-only | a `dropped:` or `deferred:` line has a line text that is not in the baseline |
| self-reference | a `SPEC-` or `IDEA-` line that is not in the baseline names this spec, the split's original spec, the spec's `source_idea` or the campaign's idea |
| tracked line | revise or amend: a baseline `SPEC-`, `IDEA-`, `dropped:` or `deferred:` line is not **kept** |
| split carry | split part 1: any baseline line, unfiled ones included, is not **kept** |
| split review | revise with `suggested_splits` = N ≥ 2: fewer than N-1 lines are **new** |

- **Kept:** a `dropped:` or `deferred:` line is kept when a line with the same line text remains. A
  `SPEC-` or `IDEA-` line is kept when a line of the same kind with the same reference remains. An
  unfiled line is kept when a line with the same title (ignoring case and spacing) remains, so it
  may gain an `IDEA-` id.
- **New:** an unfiled, `IDEA-` or `SPEC-` line whose title, and reference if it has one, match no
  baseline line.

Split parts 2 and later carry nothing. The sibling parts of a split are specs of their own: no part
declares a line for them, or they would be filed a second time.

### 3. Removed unfiled lines

A baseline unfiled line is **gone** when no line with its title remains. After a revise or amend run
passes validation and is committed, `_do_write_spec` records the gone lines on the step result, and
the apply step appends one finding for each: persona `spec_writer`, severity `major`, gate
`bookkeeping`, title `split remainder removed: <TITLE>` (cut to 120 characters), detail the old
line, files the spec path. The finding changes no campaign state. A rejected run records none.

### 4. Prompts

- `personas/spec_writer.md` states the rule: every spec carries the section; every part of the idea
  that is left out is a line there, not only a Non-goals bullet; `None.` when nothing is left out;
  things that are not part of the idea stay in Non-goals; never write `dropped:` or `deferred:`;
  never remove a tracked line. It also says: "Another part of the same split is not left-out scope:
  it gets no line, in any mode. It is listed under Non-goals as "part of the split of SPEC-NNNN"."
  `SPEC-NNNN` is the split's original spec. A sibling is recognised by that Non-goals mark, or as a
  spec whose `supersedes` names the same original as this one.
- `write_rules` adds to each mode's text:
  - write, revise, amend: the section is required, with the rule above in one sentence.
  - split part 1: copy every line of the original's section into this part.
  - split, all parts: the other parts of the split get no line, and each is listed under Non-goals
    as "part of the split of SPEC-NNNN", with the original's id.
  - revise after a split review: the sentence "list the rest under Non-goals" is replaced by "add
    one `## Split remainders` line for each other suggested split (at least N-1 new lines)". These
    suggested splits have no spec yet, so they are not siblings.
- `personas/spec_reviewer.md` gains a check, **Left-out scope**: a part of the source idea that the
  spec neither delivers nor declares in `## Split remainders` is a `major` finding, also when it is
  listed under Non-goals. Another part of the same split, and things that are not part of the idea,
  are not left-out scope. The check also says: "A sibling is a Non-goals bullet marked as part of a
  split, or a spec whose `supersedes` names the same original as this one."
- `docs/specs/SCHEMA.md`, *Split remainders*: a spec written by the queue writer must carry the
  section. The linter's reading of a spec without it is unchanged.

## Alternatives considered

- **Persona text only** — nothing would stop a writer that ignores it.
- **Reject a removed unfiled line** — a revision may rightly bring that scope back into the spec, or
  reword it; code cannot tell this from a loss.
- **Require the section in the linter** — it would fail existing specs.
- **Copy the original's lines into part 1 with code** — the writer owns the file's text, and a
  check with a retry is enough.

## Acceptance criteria

- [x] `spec_writer.md` and the `write_rules` text of all four modes state the rule of Design 4,
      including the split and split-review sentences. `spec_writer.md` exempts split siblings in
      every mode and says how one is recognised, and the split text requires the "part of the split
      of SPEC-NNNN" Non-goals mark. `SCHEMA.md` says the queue writer must write the section.
- [x] A spec with a missing section, or one `parse_remainders` reports a problem in, is rejected in
      write, revise, split and amend mode; `None.` and valid lines are accepted.
- [x] A `dropped:` or `deferred:` line the writer added or reworded is rejected; one present at the
      start and left unchanged is accepted.
- [x] An added line naming this spec, the split's original, the `source_idea` or the campaign's idea
      is rejected.
- [x] A revise or amend run that removes a tracked line is rejected; an unfiled line that gains an
      `IDEA-` id under the same title is accepted.
- [x] Split part 1 is rejected when any line of the original is not kept; part 2 is accepted with
      `None.`.
- [x] A revise after a split review with N suggested splits is rejected with fewer than N-1 new
      lines and accepted with N-1, on the first attempt and on a retry.
- [x] A committed revise or amend run yields one `major` `bookkeeping` finding, naming the title,
      for each gone unfiled line, and moves the campaign as it would without one; a rejected run
      yields none.
- [x] A `spec_write` record without `remainders_before` is validated for the section and grammar
      only.
- [x] `spec_reviewer.md` makes undeclared left-out scope a `major` finding, exempts split siblings
      and says how one is recognised, as in Design 4.

## Test plan

- **Automated tests:**
  - `tests/test_spec_write_remainders.py` (new, `pytestmark = pytest.mark.fast`): in temporary git
    repos, the baseline `snapshot` records per mode; each rule of Design 2 with a rejected and an
    accepted case; the record without `remainders_before`; the `write_rules` text per mode; the
    rule's key words in both persona files and `SCHEMA.md`, the split-sibling exemption and how a
    sibling is recognised in both persona files, and the "part of the split of" mark in the split
    `write_rules` text.
  - `tests/test_agentic_spec_writer.py` (extend): a revise after a split review that declares too
    few lines is rolled back, retried and then accepted; a committed revise that removes an unfiled
    line records the finding and goes on to the same state; an amend does the same.
  - `tests/test_agentic_split.py` (extend): part 1 without an original line is rejected, then
    accepted with it.
  - Existing test fixtures that act as the spec writer gain `## Split remainders` with `None.`.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** none; the fake writer drives the same validation and apply code as a
  real run.
- **Regression guard:** the existing spec writer, split, review loop and remainder filing tests
  pass with only the fixture change; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-27)

- `uv run pytest -q -n auto tests/test_spec_write_remainders.py tests/test_agentic_spec_writer.py
  tests/test_agentic_split.py`: 233 passed.
- `uv run pytest -q -n auto tests/test_park_rework.py tests/test_agentic_spec_review_loop.py
  tests/test_agentic_spec_writer.py`: 271 passed (before the new tests were added).
- A wider run over the spec writer, split, review and remainder suites showed 26 failures, all in
  `test_park_rework.py` and `test_agentic_spec_review_loop.py`: their fake writers lacked the
  section, or the line a split revise now needs. Fixed, and covered by the second run above.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- The affected tests and the full suites are left to the queue's gates.
- After the review (loop 1): `uv run pytest -q -n auto tests/test_spec_write_remainders.py
  tests/test_agentic_spec_review_loop.py tests/test_agentic_spec_writer.py`: 251 passed. It covers,
  through a real split review and park, that a resume note keeps the N-1 rule and that an edited
  spec resumed to `SPEC_REVIEW` is accepted.

### As shipped (2026-12-27)

The Design, plus these points from the spec review:

- Split parts 2 and later are rejected when a line repeats a baseline line's title or reference
  (line text for `dropped:` / `deferred:`). Their `write_rules` text says to copy no line.
- A baseline line that does not parse is recorded with the kind `malformed`. A revise or amend that
  leaves its text in no remainder line records the removal finding. The empty-section marker and a
  stray `None.` are not recorded. Split part 1 is not required to keep such a line.
- A human note does not waive the split-review rule; `suggested_splits` counts as Design 1 says. An
  earlier build waived it for any later note and was removed in review: an unrelated resume note
  would have dropped the split-off scope with no trace. To keep a parked spec whole, a person commits
  their edit of the spec in the campaign worktree and runs
  `nw queue resume <campaign> --to SPEC_REVIEW`: the edited text is accepted with no writer run and
  no second review. A rework parked on a split is reviewed again instead, so the reviewer decides;
  `nw queue undo-judgement <campaign> --yes` drops the rework.
- With one suggested split, the revise text of `write_rules` names no line count.

## Rollout / migration

One change, no data migration. The runner uses the new checks and prompts after its restart. Writer
records taken before it are handled as in Design 1. A revise or amend of an older spec without the
section adds it.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
