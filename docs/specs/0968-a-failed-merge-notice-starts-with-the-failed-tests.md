---
id: SPEC-0968
title: A failed merge's notice starts with the tests that failed
short_title: "Notice names the failed tests"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2333
parent: SPEC-0865
depends_on: [SPEC-0233, SPEC-0284, SPEC-0784]
---

## Context

When the tests of a merge request fail, its park detail holds the last 20 lines of each log. On 2026-12-29 those of
MERGE-20261229-d784 began with the warnings of `test_history_cache.py`, which had passed. The failed test came at the end,
after the cut of the notice. A steward took the wrong test for the cause, and the item's summary (SPEC-0906) repeated it.

## Goals / Non-goals

**Goals**
- The names of what failed come before any log lines.

**Non-goals**
- The log lines themselves, and the parks of other campaigns, which do not use this text.

## Decision

The detail's second line is `failed: ` with up to five names and how many more there are.

## Design

`agentic/close.py`, `_gate_failure_detail`: the names are each gate's parsed `failing` ids (SPEC-0284), else its
`failure_lines` (SPEC-0784). Without either, the text is as before.

## Alternatives considered

- **Drop warnings from the log lines** - needs a parser per test tool; the names are already known.

## Acceptance criteria

- [x] The second line names the failed tests, at most five and the count of the rest.
- [x] A gate without parsed ids gives its `failure_lines`; without any name there is no such line.

## Test plan

- `tests/test_agentic_close.py`: `test_the_red_regate_detail_names_the_failed_tests_before_the_tail`.

## Definition of done

- [x] Acceptance criteria met
- [x] Test plan executed
- [x] Spec reflects what shipped
- [x] Ledger regenerated
- [x] Lint green
