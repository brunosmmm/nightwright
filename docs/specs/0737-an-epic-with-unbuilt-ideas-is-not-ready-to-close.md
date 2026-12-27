---
id: SPEC-0737
title: "Roadmap: an epic with unbuilt ideas is not ready to close"
short_title: "Epics close when built"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0676
source_idea: IDEA-1786
milestone: "M9: agentic workflow"
tags: [dashboard, queue]
depends_on: [SPEC-0637]
---

## Context

The roadmap offers to close an epic when its child specs are all decided. An idea that has no spec yet is
not a child spec, so SPEC-0711 (the ideas page) was listed as ready to close while two of its four parts
were not built. SPEC-0348 and SPEC-0400 were offered in the same way.

## Goals / Non-goals

**Goals**
- An epic with an unfinished idea is not offered for closing, and the reason names the idea.

**Non-goals**
- Unticked Breakdown boxes: many finished epics have them, so they do not tell whether work is left.
- `nw spec verify` and the linter.

## Decision

An epic is ready to close only when no unfinished idea belongs to it. Automatic review follow-ups do not
count, because they are no part of the epic's plan.

## Design

`roadmap_view._unbuilt_ideas` runs only for an epic that passes the other rules. An idea belongs to the
epic by `:EPIC:` or by an `existing IDEA-NNN` line of its Breakdown. It is unfinished in state `IDEA`,
`INCUBATE` or `SPECCED`, unless its spec is decided. When there are any, `parts.closable` is false and
`parts.open_ideas` lists their ids; the key is absent otherwise. The close route uses the same row, so it
refuses with `<epic> has ideas that are not built: IDEA-...`.

## Acceptance criteria

- [x] An epic with an open idea, by `:EPIC:` or by its Breakdown, is in "Open projects" with no Close action,
      and the refusal names the ideas.
- [x] A review follow-up, a finished idea, an idea with a decided spec and an idea of another epic do not
      keep an epic open.

## Test plan

- `tests/test_roadmap_view.py`: one test for both criteria.
- **Manual verification:** the live data, read only: SPEC-0348, SPEC-0400 and SPEC-0711 leave the list and
  SPEC-0087, SPEC-0148, SPEC-0310 and SPEC-0608 stay. A build takes about 0.1 s more (1.25 s to 1.36 s).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
