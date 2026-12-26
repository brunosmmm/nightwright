---
id: SPEC-0616
title: "Campaign cards: mini flow graphs without overlay, loop-back or dashed edges"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1535
tags: [dashboard, flow]
depends_on: [SPEC-0615]
parent: none
---

## Context

The campaign cards draw a small flow graph ([SPEC-0610](./0610-flow-v2-run-cards-on-the-dashboard.md),
the compact view of `renderFlow` in `src/nightwright/agentic/dashboard/static/flow.js`). At card
size, about 120 px high, its dashed edges and loop-back arcs are unreadable clutter.

[SPEC-0615](./0615-flow-graph-left-to-right-layout-count-pills-and.md) stopped the cards drawing
overlay edges (counted, never taken, off the main line). Three kinds of clutter remain:

- taken loop-back edges, as arcs below the labels;
- a taken Gates → Close edge, as an arc over Review;
- main-row forward edges not yet taken, drawn dashed (`.flow-edge.is-untaken`).

## Goals / Non-goals

**Goals**
- A card's graph shows only the node row, the primary forward edges and the position mark.
- No edge on a card is dashed.
- The space the loop arcs used is given back.

**Non-goals**
- The full graph of the drilldown and of `#/flow`.
- The queue roadmap (`renderRoadmap`).
- The flow definition, the overlay, any JSON document, the CLI or the queue.
- The card's text (title, badge, loop text, caption), order and click behaviour.
- The node marks: the dashed or dotted **outline** of a parked or waiting box stays.

## Decision

The compact view draws an edge only when it is a **primary edge**: a `forward` edge between two
row-0 nodes in consecutive columns (SPEC-0615's spine). This holds whether or not the edge was
taken. Loop-back edges and column-skipping edges are never drawn on a card. A primary edge not yet
taken is a solid faint line, not a dashed one. The `viewBox` shrinks to what is still drawn. The
full view is unchanged.

This replaces SPEC-0610's loop arcs and dashed untaken edges on cards, and SPEC-0615's compact-view
rule and "the card's size does not change". Both otherwise stand.

## Design

`flow.js` still names no node or edge id: the rule derives from the definition.

- **Primary edge:** factor the spine condition of `isOverlay` into `isSpine(edge, at)`: `kind` is
  `forward`, both ends in row 0, and `to` is one column after `from`. `isOverlay` calls it, so its
  result does not change. The compact branch of `renderFlow` draws an edge only when `isSpine` is
  true. With today's definition that is Spec → Implement → Gates → Review → Close → Delivered.
- **Paths:** every compact edge is a straight horizontal `M … L …` line. The `arc` helper, the
  `loops` list and the `OVER_Y`, `UNDER_Y` and `UNDER_STEP` constants are removed.
- **Classes:** unchanged: `flow-edge is-taken` or `flow-edge is-untaken`.
- **Style (`app.css`):** add `.flow-card .flow-edge.is-untaken { stroke-dasharray: none; }`. The
  grey, thinner, translucent stroke of `.flow-edge.is-untaken` still tells it from a taken edge.
  The drilldown (`.flow-full`) and `#/flow` cards do not carry `flow-card`, so they keep dashes.
- **Size:** `NODE_Y` becomes 14 (room for the current ring), `LABEL_Y` 39, `LABEL_STEP` stays 19.
  The `viewBox` height is `LABEL_Y + LABEL_STEP + 6` plus `ROW_H` times the largest compact row:
  64 today, against 112 before. Width stays 264.
- **Marks:** unchanged. `is-current` with its ring, `is-parked` with `!` or `C`, `is-waiting`,
  `is-abandoned`, the dimmed abandoned graph and the dimmed delivered card.

A campaign that went from Gates straight to Close shows the two Review segments as not taken and
no other line between them. The card's mark and caption still give its position.

## Alternatives considered

- **Keep taken loop-back edges** — they are the arcs that clutter the card, and the loop count is
  already written in the card's loop text.
- **Draw only taken edges** — a new campaign would show unconnected boxes.
- **Draw every primary edge alike** — loses the reading of how far the campaign has come.
- **Keep the 112-unit height** — leaves the lower part of every graph blank.

## Acceptance criteria

- [x] A card draws exactly one edge per primary edge of the compact definition, whatever the
      overlay counts; with today's definition, five.
- [x] A card draws no loop-back edge and no column-skipping edge, including when their counts are
      above zero.
- [x] No card has an `is-overlay` element, every card edge is a straight horizontal line, and
      `app.css` sets `stroke-dasharray: none` for `.flow-card .flow-edge.is-untaken`.
- [x] A taken primary edge has `is-taken` and an untaken one `is-untaken`.
- [x] The card `viewBox` is 264 wide and 64 high for today's definition; boxes, rings and labels
      lie inside it, and labels do not overlap.
- [x] Every node is still drawn, and the current, parked, waiting, abandoned and delivered marks
      are as before.
- [x] The drilldown and `#/flow` graphs are unchanged: their tests pass without edits.
- [x] No document, CLI output or `agentic/flow.py` changes.

## Test plan

- **Automated tests** (extend existing modules; no new test module, so no new tier marker):
  - `tests/js/page_logic.test.js`, "flow cards on real snapshot output" (run by
    `tests/test_dashboard_page_logic.py`): replace the overlay-based edge assertions. Compute the
    primary edges in the test from `flow_definition`, and assert the card's edge count equals
    theirs, there is no `is-overlay`, each `d` is one `M` and one `L` with equal y, `is-taken`
    matches the primary edges with a count, and the `viewBox` is `0 0 264 64`. The looped card
    (SPEC-0921) has one `is-taken` edge (two before), its fix loop not being drawn.
  - The same file, a new case on a hand-made definition with a loop edge and a skipping forward
    edge, both with counts, next to primary edges with and without counts: only the primary edges
    are drawn, with the right classes.
  - `tests/test_dashboard_page_logic.py`: assert the `app.css` rule
    `.flow-card .flow-edge.is-untaken` declares `stroke-dasharray: none`, and that
    `.flow-edge.is-untaken` still declares its dashes for the full view.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists;
    `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** serve the dashboard from the worktree and open the campaign list in a
  browser (headless Chromium is acceptable) at 1440 px and 360 px, light and dark, with merged,
  parked and implementing campaigns. Check: each graph is one row of nodes joined by straight
  solid lines, no arcs or dashed lines, marks visible and unclipped, labels readable, no console
  or CSP errors. Open one drilldown and `#/flow` and check they look as before. Record the results
  here.
- **Regression guard:** the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), including
  `tests/test_dashboard_page_logic.py`, `tests/test_dashboard_flow_aggregate.py`,
  `tests/test_dashboard_flow_drill.py`, `tests/test_dashboard_page.py` and
  `tests/test_dashboard_assets.py`.

### Test record (2026-12-22)

- `tests/test_dashboard_page_logic.py`, `tests/test_dashboard_flow_aggregate.py`,
  `tests/test_dashboard_flow_drill.py`, `tests/test_dashboard_page.py` and
  `tests/test_dashboard_assets.py`: 53 passed, 1 skipped. The drilldown and `#/flow` checks were
  not edited.
- `python3 tools/affected_tests.py --run uv run pytest -q -n 8`: 2553 passed, 3 skipped. The full
  suite was left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, in headless Chromium against a loopback server run from this worktree on the seeded
  test data (`seed_drill`, not the real data dir): the campaign list with a merged, parked,
  implementing, reviewing and waiting campaign, one drilldown and `#/flow`, at 1440 px and
  360 px, light and dark.
  - No console errors or warnings (CSP included) and no sideways page scroll in any of the 12
    views.
  - Each of the 9 cards had a 264 by 64 graph with five straight, solid edges; boxes, rings and
    labels inside the `viewBox`, and no labels overlapping.
  - The drilldown and `#/flow` still drew their dashed untaken edges and loop-backs.
  - Screenshots looked at: cards light 1440 and dark 360, the drilldown and `#/flow` light 1440.
  - No abandoned campaign is in that data; its mark is covered by the node test.

## Rollout / migration

Static assets only; no data moves. It takes effect when the dashboard serves the new files and the
page is reloaded. Revert the commit to roll back.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
