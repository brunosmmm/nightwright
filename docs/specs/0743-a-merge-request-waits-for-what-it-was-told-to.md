---
id: SPEC-0743
title: "A merge request waits for what it was told to wait for"
short_title: "Merge requests can wait"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1802
milestone: "M9: agentic workflow"
tags: [queue]
depends_on: [SPEC-0423]
---

## Context

`nw queue after` accepts a wait on a merge request (campaign kind `merge`), but readiness returned
before it looked at the waits. On 2026-12-26 a merge request was told to wait for another campaign, was
admitted 75 seconds later, and that campaign merged only after it.

## Goals / Non-goals

**Goals**
- A wait on a merge request holds until it is met or removed.
- A wait that will not be kept is refused, never accepted and ignored.

**Non-goals**
- An `--after` option for `nw queue merge`; `nw queue after` sets the wait.
- Finding cycles between waits that people set.

## Decision

Merge requests keep their waits like any other queued campaign. A campaign that fixes a red base (a
merge request with `--fixes-red`, a fix-forward or a revert) never waits: a red base holds every other
merge, so a waiting fix could wait for work that waits for the fix. Adding a wait to one is refused.

This amends two rules of [SPEC-0423](./0423-idea-campaign-ordering-with-after-and-epic.md), which stays
`done`: Decision 3 (readiness checks `after` only for non-merge campaigns), and the edit command, which
now also refuses a campaign's own id.

## Design

- `queue.never_waits(state)`: the campaign fixes a red base.
- `queue.backlog_readiness` checks `after` for kind `merge` too and lists a missing branch first. A wait
  stored on a red-base fix before this change does not hold it.
- `queue.plan_after` refuses `--add` on such a fix, with the reason, and a wait on the campaign itself.
  `--remove` always works.

## Acceptance criteria

- [x] A merge request with an unmet wait is not ready, and the reason names the campaign it waits for.
- [x] It is ready once that campaign is merged or the wait is removed.
- [x] Adding a wait to a red-base fix is refused with the reason, and such a fix stays ready.
- [x] A campaign cannot be told to wait for itself by its campaign id.

## Test plan

- `tests/test_idea_ordering.py`: a merge request that waits, is released and becomes ready; the refusal
  for the three kinds of red-base fix. The test that asserted the old rule is replaced.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
