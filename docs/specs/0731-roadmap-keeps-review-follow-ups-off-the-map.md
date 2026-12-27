---
id: SPEC-0731
title: "Roadmap: automatic review follow-ups stay in the ideas list, not on the map"
short_title: "Review follow-ups off the map"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0676
source_idea: IDEA-1772
milestone: "M9: agentic workflow"
tags: [dashboard]
depends_on: [SPEC-0725]
---

## Context

[SPEC-0725](./0725-roadmap-show-an-open-idea-inside-the-epic-it.md) put every open idea that names an
unfinished epic on the roadmap map. On the live page about 90 of them were automatic review
follow-ups (headings that start with `nwfug:` or `wtfug:`). They filled "No dependencies" with blocks
that all read "wtfug" and hid the real work.

## Goals / Non-goals

**Goals**
- The map shows ideas a person can plan with; automatic follow-ups stay in the folded ideas list.

**Non-goals**
- Any change to the page's layout, to how an epic counts its ideas, or to the follow-ups themselves.

## Decision

An epic alone does not put a follow-up idea on the map. A follow-up with an unmet wait, one that
another item waits on, or one with a live campaign is still an item. This amends one rule of SPEC-0725,
which stays `done`.

## Design

`_items` in `agentic/roadmap_map.py` skips ideas whose heading starts with a follow-up marker when it
adds ideas by epic. `_ideas` uses the same test for its `follow_up` key.

## Acceptance criteria

- [x] An open follow-up idea that names an unfinished epic, with no wait and no campaign, is in
      `ideas` with `follow_up` true and not in `map.items`.
- [x] The same idea with an unmet wait is in `map.items`.
- [x] Any other open idea of an unfinished epic is still in `map.items`.

## Test plan

- `tests/test_roadmap_map.py`: one test for the three cases, with the current and the old marker.
- **Manual verification:** the live data of this machine, built with this code: the number of idea items
  that are follow-ups is 0.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
