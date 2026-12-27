---
id: SPEC-0748
title: "Repeated failures: only new ones that the campaign did not cause count"
short_title: "Repeat bugs, less noise"
status: done
owner: user
created: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, tests]
source_idea: IDEA-1811
parent: SPEC-0651
depends_on: [SPEC-0742]
---

## Context

SPEC-0742 files and queues a bug when a test fails in two campaigns within 7 days. Run without writing
against the live records of 2026-12-27, its first pass found 22 bugs for Meta-Tools, to be filed 3 a day. Many
were failures of days before, fixed since. Others were guard tests (raw terminal output, shell completion) that
rightly failed a campaign, which then fixed its code. Each filed bug is a paid campaign.

## Decision

Amends SPEC-0742, "Failing tests":

1. Test failures before the first pass do not count. The state file keeps the time as `since`; a state file
   without it, or a lost one, starts at the current pass. Stage times are not affected: they need the older week.
2. A failure that did not flake does not count when the same gate passed later in the same campaign. The
   campaign fixed its own code. A flake always counts, and so does a failure that the campaign never got past.

## Consequences

- A test that fails twice in a row in a gate, and passes in the next round without a related change, is taken
  for the campaign's own failure. An unreliable test also flakes, and those count.
- After a lost state file, bugs of that day are not counted against the daily limit until their test fails again.

## Acceptance criteria

- [x] Two failures before the first pass file nothing; one new failure in each of two campaigns files one bug.
- [x] A failure that the campaign got past files nothing; the same with a flake files one bug.
- [x] On the live records, rule 2 alone leaves 9 of the 22 bugs, all of them tests that flaked or stayed red.

## Test plan

- `tests/test_repeats.py`: both rules, and the older cases with a first pass in the past.
- Manual: the live preview above, read-only.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria met.
- [x] Test plan executed: `tests/test_repeats.py` passes.
- [x] No regressions: the queue's close gate runs the suites.
- [x] Spec body reflects what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
