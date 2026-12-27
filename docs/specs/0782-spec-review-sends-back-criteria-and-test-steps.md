---
id: SPEC-0782
title: Spec review sends back criteria and test steps the implementer may not carry out
short_title: "Spec review: only doable criteria"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1871
parent: SPEC-0552
kind: feature
tags: [agentic, review]
---

## Context

A campaign implementer works under limits set by its prompt
([implementer.md](../../src/nightwright/agentic/personas/implementer.md)) and its queue
invariants. Step 5 forbids the affected-test selection and the full suite
([SPEC-0645](./0645-coding-agents-run-out-of-their-45-minutes-waiting.md)), step 6 allows only a
few edits of its own spec, and the invariants forbid commits and branch changes.

Neither [spec_reviewer.md](../../src/nightwright/agentic/personas/spec_reviewer.md) nor
[spec_writer.md](../../src/nightwright/agentic/personas/spec_writer.md) states these limits. A spec
can therefore be admitted with a criterion or a Test plan step that its implementer is not allowed
to carry out. IDEA-1871 reports one case (not re-checked): BOARDWRIGHT-0026 asked for full-suite
timing runs and used 3 loops on it.

## Goals / Non-goals

**Goals**
- Spec review sends back a criterion or Test plan step that the implementer may not carry out,
  with a concrete rewording.
- The spec writer follows the same rule, so fewer specs need to be sent back.

**Non-goals**
- Changing what the implementer may run or edit.
- Telling the implementer the rules its code reviewers apply (IDEA-1870).
- A check in code (a lint of the spec text for forbidden commands).
- Outbound specs (`PROJ-NNNN`), which no campaign implementer works on.
- Definition of done checklists, including the one in `docs/specs/TEMPLATE.md`: they are neither
  acceptance criteria nor Test plan steps.

## Decision

The `spec_reviewer` and `spec_writer` persona prompts carry one identical section that states the
implementer's limits. The reviewer checks every acceptance criterion and Test plan step against it
and reports each breach as a `must_fix` finding with a rewording, so the verdict cannot be
`approve`. The writer writes criteria and steps inside the limits. This is a prompt change only.

## Design

### Shared section

Add the following section, byte for byte the same, to `personas/spec_reviewer.md` and
`personas/spec_writer.md`, under the heading `## What a campaign implementer may run and edit`
(it ends at the next `## ` heading). It contains no `{{…}}` placeholder.

It opens by saying that the section applies to every acceptance criterion and Test plan step of a
spec that a campaign implements (not to an outbound `PROJ-NNNN` spec, and not to a Definition of
done checklist), and then states:

- **Tests.** The implementer runs only the test files it adds or changes, the test files the Test
  plan names and the tests the last gate listed as failing. It does not run the affected-test
  selection (for nightwright itself: `tools/affected_tests.py --run`), a whole test tier or the
  full suite, neither locally nor through `nw gate run`, and not to time them. Exception: when
  none of the gate commands in `.nw/project.yaml` runs tests, the repo's own test rules apply.
- **Git.** In the campaign's repository it does not commit, switch branches, create worktrees,
  merge or push, and it does not touch the main checkout. Git commands that a test runs in its own
  temporary repository are not affected.
- **Its own spec.** It may change only the `status:` and `updated:` front matter lines, checkbox
  ticks, `### Test record` and `### As shipped` subsections and the Clock Log. It does not write
  `size:`, `tone:`, `dropped:` or `deferred:`.
- **Allowed.** A step that names specific test files, and a statement that the queue's gates run
  something after the implementer returns, are within the limits.

The section then lists the rewordings:

| Asked of the implementer | Rewording |
|---|---|
| run the full suite, a tier or the affected tests | "the project's gates pass", or name the test files |
| record results in Context, Design, criteria or Test plan text | record them under `### Test record` or `### As shipped` |
| observe something that exists only after merge | a `(post-merge)` criterion with `Check:` (SPEC-0675) |
| any other forbidden act | replace it with a check a named test file or an allowed command makes; otherwise remove it and, when the idea needs it, declare it in `## Split remainders` |

The `(post-merge)` row does not widen SPEC-0675: the mark stays reserved for what cannot be
observed before merge.

### `spec_reviewer.md`

Add a bullet to `## Check`: check every acceptance criterion and Test plan step against *What a
campaign implementer may run and edit*; each breach is a `must_fix` finding that quotes the line,
with the reworded sentence in `suggested_fix`; the verdict is then `revise` (or `split` when the
spec is also too big). `_check_verdict` ([spec_review.py](../../src/nightwright/agentic/spec_review.py))
already refuses an `approve` that lists a `must_fix`.

The same prompt serves `nw spec review` and the in-campaign review. The reviewer is read-only and
reads `.nw/project.yaml` from its working directory to apply the no-test-gate exception.

### `spec_writer.md`

Add a bullet under `Always:`: every acceptance criterion and Test plan step stays inside *What a
campaign implementer may run and edit*; use the listed rewording where one would not.

## Alternatives considered

- **A shared `{{…}}` placeholder** — removes the copy, but the value has to be supplied by each
  context builder (`nw spec review`, the in-campaign review and the spec write) and allowed for
  declared personas. A test that compares the two copies is smaller.
- **A lint rule matching `uv run pytest` and similar** — cannot tell a step for the implementer
  from a sentence that leaves a run to the gate, and misses prose such as "time the full suite".
- **A `major` finding** — `approve` may be returned with a `major`, so the spec could still be
  admitted.

## Acceptance criteria

- [x] `spec_reviewer.md` and `spec_writer.md` each have the section `## What a campaign
      implementer may run and edit`, with identical text.
- [x] The section states the test, git and own-spec limits, the no-test-gate exception, the
      allowed cases, the four rewordings and that outbound specs and Definition of done checklists
      are not covered.
- [x] The `spec_reviewer` prompt requires a `must_fix` finding, with the reworded sentence in
      `suggested_fix`, for each acceptance criterion or Test plan step outside the limits, and a
      `revise` or `split` verdict.
- [x] The `spec_writer` prompt requires every acceptance criterion and Test plan step to stay
      inside the limits.
- [x] A real reviewer run on a fixture spec whose Test plan asks the implementer to run and time
      the full suite returns `revise` with a `must_fix` finding on that step, and no finding under
      this rule on the step that names a test file.

## Test plan

- **Automated tests** (extend `tests/test_agentic_personas.py`, which already has its tier
  marker):
  - the section is present in both templates and the two texts are equal;
  - the section holds `tools/affected_tests.py --run`, `nw gate run`, `.nw/project.yaml`,
    `### Test record`, `(post-merge)`, `## Split remainders` and `PROJ-NNNN`;
  - the reviewer template names `must_fix` and `suggested_fix` in its new check, and the writer
    template refers to the section under `Always:`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification** (one real reviewer call, not the fake runner):
  1. Make a temporary directory outside the repo with `docs/specs/9999-fixture.md`, a copy of
     `docs/specs/SCHEMA.md` and a `.nw/project.yaml` that has one gate running `uv run pytest -q`.
     The fixture is a small, otherwise complete spec with two Test plan steps: "the implementer
     runs the full suite twice and records the two durations" and "run `tests/test_example.py`".
  2. In the worktree run `uv run nw spec review --path <tmp>/docs/specs/9999-fixture.md --json`.
  3. Expect the result in the last acceptance criterion. Note the verdict and the finding titles
     under `### Test record`. The run stores one review record for `SPEC-9999` in the data dir.
- **Regression guard:** the existing prompt tests in `tests/test_agentic_personas.py` pass
  unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_agentic_personas.py`: 88 passed, including the two new
  SPEC-0782 tests; the existing prompt tests are unchanged.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual step: one real reviewer call (sonnet, lean profile) on the fixture `SPEC-9999`.
  Verdict `revise`, one finding: `must_fix`, "Step 1 asks the implementer to run the full suite
  twice", with a rewording in `suggested_fix`. No finding on the step that runs
  `tests/test_example.py`.
- The command of the manual step was run with `NW_RUNNER_JOB` set, so that it ran in the calling
  process with this worktree's prompts. Without it the command is handed to the queue runner,
  which runs its own installed prompts and could not see the fixture under `/tmp` (the first
  attempt failed with `FileNotFoundError`).
- The affected tests and the no-regressions check were left to gating.

## Rollout / migration

No flag and no state change. The next spec write or review after merge uses the new prompts.
Stored approvals stay valid. A project that overrides these persona templates does not get the
section.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test file passes and the manual step is performed.
- [x] No regressions (the queue's gates pass).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
