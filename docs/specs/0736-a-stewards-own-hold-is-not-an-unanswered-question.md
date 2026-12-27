---
id: SPEC-0736
title: "A steward's own hold is not an unanswered question"
short_title: "Steward holds stay quiet"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: none
source_idea: IDEA-1780
milestone: "M9: agentic workflow"
tags: [queue]
depends_on: [SPEC-0718]
---

## Context

[SPEC-0718](./0718-a-question-to-a-steward-nobody-is-running-for-is.md) hands a park question that its
steward does not answer to the human. A conductor decision that waits for the steward starts that
clock too. On 2026-12-27 a steward parked a campaign on purpose. The conductor recorded that it left the
hold to its holder, and ten minutes later the human was asked (ESC-0098) because the steward "has not
answered". Nobody had asked the steward anything.

## Goals / Non-goals

**Goals**
- The human is not asked about a hold that the project's steward placed, unless a question to that
  steward went unanswered.

**Non-goals**
- Holds placed by anyone else, and how a hold is shown or released.
- A time limit on a steward's hold; it stays visible as parked, with its holder.

## Decision

On a campaign held by the steward of its own project, a recorded decision does not start the clock. A
question mailed to the steward still does. This amends one rule of SPEC-0718, which stays `done`.

## Design

`steward_questions._park_of` adds `own_hold`: the hold's `by` is `steward:<project>`. `parks` ignores
decisions for `asked_at` when it is set.

## Acceptance criteria

- [x] A steward's own hold with a `wait` decision on the steward files no escalation after the deadline.
- [x] The same hold with an unanswered mailed question does.
- [x] A hold by the conductor or by another project's steward behaves as before.

## Test plan

- `tests/test_steward_questions.py`: one test for the three cases.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
