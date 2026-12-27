---
id: SPEC-0615
title: "Flow graph: left-to-right layout, count pills and overlay edges on demand"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1534
tags: [dashboard, flow]
depends_on: [SPEC-0610, SPEC-0611, SPEC-0613, SPEC-0614]
parent: none
---

## Context

The full flow graph of [SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md)
(`renderFull` in `src/nightwright/agentic/dashboard/static/flow.js`) turns `layout.full` on its
side: columns run top to bottom, capped at `max-width: 28rem`. Human feedback and a steward
browser review (2026-12-22) found on a wide page:

- a column about 1100 px high and 150 px wide, with most of the card empty;
- loop-back counts jammed against the card edge and lying over lines and the Close → Delivered
  arrow;
- dashed edges never taken (triage, divergence, back-references) running in parallel lanes across
  the Review frame and each other;
- `none recorded` nodes as heavy as real ones, and tiny grey frame labels;
- the same dashed clutter in the small graph on the campaign cards.

The same full view also draws the aggregate page `#/flow`
([SPEC-0614](./0614-flow-v6-aggregate-flow-across-campaigns.md)).

## Goals / Non-goals

**Goals**
- The full graph reads left to right and fills the card width.
- Edge counts are readable and overlap nothing.
- Edges never taken stay out of the way until asked for.
- Selection, `most time`, the position marks and `flow not available` keep working.

**Non-goals**
- Changing the flow's nodes, edges or layout coordinates (`agentic/flow.py`), any JSON document,
  the CLI or the queue.
- The queue roadmap (`renderRoadmap`).
- A new compact-card geometry: cards only stop drawing overlay edges.
- A second, vertical geometry for narrow screens.

## Decision

`renderFull` draws `layout.full` as written: `col` is x, `row` is y. One geometry serves the
drilldown and `#/flow`, at every screen width. The graph scales up to fill its card and, on a
card narrower than its natural width, scrolls sideways inside the card. Loop-back edges run above
the main row and long forward edges below the graph. Each count sits in a pill clear of every line
and box. An **overlay edge** (defined below) is hidden until one of its nodes is selected, hovered
or focused; the compact cards never draw it.

This replaces only SPEC-0611's top-to-bottom orientation, its one-side-each lane routing and its
280-unit width limit. SPEC-0611 otherwise stands.

## Design

`flow.js` still names no node or edge id: every rule below derives from the definition.

### Overlay edges

An edge is an overlay edge when all of these hold:

1. it is counted (`counted !== false`) and has no count in `overlay.edges`;
2. it is not a **spine** edge. A spine edge is a `forward` edge between two row-0 nodes in
   consecutive columns.

So taken edges, uncounted review steps and the untaken spine are always visible; an untaken spine
edge stays faint and dashed. In the compact view the same rule applies with `layout.compact`.

- **Full view:** every edge is routed and added to the SVG, overlay or not, so showing one never
  moves a node or a pill. An overlay edge's path and arrowhead carry `is-overlay` (CSS
  `display: none`) and get `is-shown` while either end is the selected node (`opts.selected`), or
  is under the pointer or keyboard focus. Hover and focus toggle the class from
  `mouseenter`/`mouseleave`/`focus`/`blur` listeners on the node, with no redraw. Leaving a node
  keeps the selected node's edges shown. On touch, tapping selects and so shows them.
- **Compact view:** overlay edges are not added to the SVG. The card's size does not change.

### Geometry (full view)

- **Columns:** x from `col`, y from `row`. Box width 100 units, height at least 44 (it still grows
  for extra lines). The column gap is `max(36, widest count pill + 12)`. With counts of up to three
  digits the `viewBox` is at most 1360 units wide.
- **Headers:** one header row at the top, one header per entry of `definition.groups` (over its
  columns, classes `flow-head flow-frame-label`) and one per node outside every group
  (`flow-head`, the node's label). Today that reads Spec, Implement, Gates, Review, Close,
  Delivered. Headers are bold, at least 12 units, in `--fg`.
- **Frames:** each group's frame spans its columns from the header row to the bottom of the side
  row. All frames have the same height. A group's mark and marker stay on its frame.
- **Review row:** the row-0 review leaves are consecutive columns joined by straight horizontal
  thin lines.
- **Routing:**

| Edge | Route |
|---|---|
| row 0 to row 0, next column to the right | straight horizontal |
| same column | vertical; two opposite edges are drawn side by side |
| row 0 to row 0, leftward (loop back) | a lane above the main row |
| row 0 to row 0, skipping columns rightward | a lane below the side row |
| between rows, neighbouring columns | one short curve |
| between rows, further apart | a lane below the side row |

  Lanes are at least 20 units apart, shorter spans nearer the nodes. Space is reserved for every
  lane, hidden or not.
- **Boxes are never crossed:** no edge path or arrowhead enters a node box; it only touches the
  borders of its own two end boxes. A lane edge whose end has a box directly above or below it in
  the way leaves that end sideways and runs down or up in the column gap. Today that is
  Gate run → Close, which would otherwise drop through Gate triage.

### Count pills

Each count is a `rect.flow-pill` (filled with `--card`, outlined with `--line`, width
`6 × characters + 8`, height 14) behind its `text.flow-count`. The pill sits beside its edge, not
on it, and slides along the edge to find room. It keeps at least 2 units from every path and
arrowhead (hidden ones included), node box, frame border, other pill, edge label and the `viewBox`
border. All pills and labels are drawn after all paths.

### Artifact labels (SPEC-0613)

The `opts.edgeLabels` lines of an edge are centred under its source node, below the box. The map,
the words and the classes are unchanged.

### Dimmed nodes

A node whose figures are `none recorded` gets `is-empty` (lower opacity, text still legible),
unless it is selected or carries a position mark. Its `aria-label` and selection are unchanged.

### Page (`app.js`, `app.css`)

- `#drill-flow` and `#agg-graph` wrap the SVG in `div.flow-scroll` (`overflow-x: auto`). The SVG
  keeps `width="100%"` and has `min-width` equal to its `viewBox` width in px, so 10-unit text is
  never under 10 px. The `.flow-full .flow-graph` `max-width` and auto margin are removed. The page
  itself never scrolls sideways.
- `app.js` sets that `min-width` through CSSOM after `renderFlow` returns
  (`svg.style.minWidth = <viewBox width> + 'px'`), for `#drill-flow` and `#agg-graph`. The value
  depends on the counts, so `app.css` cannot hold it. `flow.js` stays style-free, no `style`
  attribute is set (CSP `style-src 'self'`), and the `.flow-graph` `width: 100%` rule is unchanged.
- `renderFlow` sets `data-mark-x` on the full-view SVG to the centre x of the marked node or
  frame, when there is one. The first draw for a campaign scrolls so that it is in view. Later
  redraws (refetch, selection, loop choice) keep the scroll position. `#/flow` starts at the left.
- Unchanged: click, Enter and Space selection, `aria-pressed`, focus kept across redraws,
  `most time`, the parked, waiting, abandoned and current marks, edge weights, and
  `flow not available`.

## Alternatives considered

- **Keep the vertical layout on narrow screens** — two geometries to route and test. The cost of
  one geometry is that a phone scrolls sideways, which SPEC-0611 had avoided; opening at the
  marked node limits that cost.
- **Scale the whole graph down to fit the card** — text falls below 10 px well before phone width.
- **Hide every untaken edge** — a new campaign would show unconnected boxes.
- **Remove the overlay edges from the definition** — the CLI and documents share it; the problem is
  only in drawing.
- **Re-route when an edge is shown** — nodes and counts would move under the pointer.

## Acceptance criteria

- [x] In the full view, node x increases with `layout.full` `col` and y with `row`, for the
      drilldown and `#/flow`.
- [x] With counts up to three digits the `viewBox` is at most 1360 units wide; boxes are at least
      44 high and do not intersect each other; everything drawn lies inside the `viewBox`.
- [x] The SVG has `width="100%"`, a `min-width` of its `viewBox` width and no `max-width`, inside
      `.flow-scroll`; at 360 px the page does not scroll sideways, and at 1440 px the graph spans
      the card without scrolling.
- [x] `min-width` is set by `app.js` through CSSOM; no `style` attribute is set, and
      `tests/test_dashboard_assets.py` passes unchanged.
- [x] No edge path or arrowhead, shown or hidden, crosses a node box.
- [x] The header row shows one header per group and per ungrouped node; the review leaves share one
      row and are joined by straight horizontal lines.
- [x] Every loop-back edge between row-0 nodes runs above the main row; every skipping forward edge
      between row-0 nodes runs below the side row.
- [x] Every count has a pill that keeps the 2-unit clearance of Design › Count pills, with all
      counted edges taken and with a looped campaign.
- [x] With nothing selected or hovered, no overlay edge is shown, and every taken, uncounted and
      spine edge is.
- [x] Selecting, hovering or focusing a node shows exactly the overlay edges that touch it (plus
      the selected node's); leaving or clearing hides them; no node or pill moves.
- [x] Compact cards draw no overlay edge; they keep every taken and spine edge, marks and size.
- [x] A `none recorded` node is dimmed unless selected or marked.
- [x] Artifact labels appear under their source node, overlapping no box, pill or other label.
- [x] The first draw of a campaign brings the marked node into view; a redraw keeps the scroll
      position and the focused node.
- [x] Click, Enter and Space selection, the timeline and run filters, `most time`, the parked mark,
      edge weights and `flow not available` behave as before.
- [x] No document, CLI output or `agentic/flow.py` changes.

## Test plan

- **Automated tests** (extend existing modules; no new test module, so no new tier marker):
  - `tests/js/page_logic.test.js`, on real `campaign.build` and snapshot output, run by
    `tests/test_dashboard_page_logic.py`:
    - `checkGeometry` is rewritten: width at most 1360; box order by col and row; boxes disjoint;
      paths flattened from their `d` commands; every path and arrowhead, hidden ones included,
      checked to enter no node box; and each pill checked against paths, arrowheads, boxes, frame
      borders, labels, pills and the `viewBox`. It runs on the fixture, on the
      all-edges-`888` case and with artifact labels (lean fixture).
    - headers, the review row, loop lanes above and skip lanes below.
    - overlay edges: the expected set computed again in the test from the definition and overlay;
      `is-overlay`/`is-shown` at rest, on select, on the `mouseenter`/`mouseleave`/`focus`/`blur`
      listeners, and unchanged node and pill coordinates.
    - compact cards: the drawn edges equal the definition's minus overlay edges (replaces the
      "all edges" assertion).
    - `is-empty`, including its absence on selected and marked nodes.
    - `.flow-scroll`, `min-width`, `data-mark-x`, first-draw scroll and kept scroll on redraw.
    - the existing selection, filter, `most time`, mark and `flow not available` cases still pass.
      The attribute allow-list gains the new attributes.
  - `tests/js/fakedom.js`: elements gain a `style` object that records `style.minWidth`, which the
    drilldown and `#/flow` cases assert against the `viewBox` width.
  - `tests/test_dashboard_assets.py` passes unchanged (no forbidden token, `flow.js` style-free,
    `.flow-graph` width rule).
  - `tests/js/flow_aggregate.test.js`, run by `tests/test_dashboard_flow_aggregate.py`: the LR
    order, `.flow-scroll`, pills with four-digit counts clear of boxes and each other, overlay
    edges on select, weights unchanged.
  - `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** serve the dashboard against the real data dir and open one merged, one
  parked and one implementing campaign, then `#/flow`, at 1440 px and 360 px, light and dark
  (headless Chromium is acceptable). Check: the graph fills the card; no count touches a line or
  box; hover, Tab and click reveal only that node's edges; the marked node is in view on open; the
  page does not scroll sideways; cards show no unused back-edges; no console or CSP errors. Record
  the results here.
- **Regression guard:** the affected tests, including `tests/test_dashboard_flow_drill.py`,
  `tests/test_dashboard_page.py`, `tests/test_dashboard_assets.py` and `tests/test_flow.py`.

### Test record (2026-12-22)

- `tests/test_dashboard_page_logic.py`, `tests/test_dashboard_flow_aggregate.py`,
  `tests/test_dashboard_assets.py` (unchanged), `tests/test_dashboard_flow_drill.py`,
  `tests/test_dashboard_page.py`, `tests/test_dashboard_live.py`,
  `tests/test_dashboard_answer_page.py`, `tests/test_flow.py`: 89 passed, 1 skipped.
- `python3 tools/affected_tests.py --run uv run pytest -q -n 8`: 2551 passed, 3 skipped. The full
  suite was left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, in headless Chromium against a loopback server run from this worktree on the real data
  dir: a merged (IDEA-1529), a parked (IDEA-1160) and an implementing (IDEA-1534) campaign and
  `#/flow`, at 1440 px and 360 px, light and dark.
  - No console or CSP errors and no sideways page scroll in any of the 16 views.
  - At 1440 px the three campaigns span the card without scrolling. `#/flow` has four-digit
    counts (1412 units) and scrolls 14 px inside its box.
  - At 360 px each campaign opened scrolled to its mark, and `#/flow` at the left.
  - Hover, focus (`element.focus()`, not a Tab key press) and click showed edges of that node
    only, and leaving or blurring hid them. Cards drew no overlay edge.
  - Screenshots looked at: merged light 1440, `#/flow` dark 1440, a selected node, parked light
    360 and the cards. No count touched a line or a box in them.

### Test record (2026-12-22, after review)

- Added, with no production code change:
  - `tests/test_dashboard_page_logic.py`: the `app.css` rules for overlay edges and arrowheads
    (hidden, then shown), the dimmed empty node, `.flow-scroll`, and no `max-width` on the graph.
  - `tests/js/page_logic.test.js`: the overlay arrowheads by index; the first-draw scroll with a
    non-zero box width (centred, scaled, clamped at 0); a second campaign opening at its own mark.
- Each new check failed when the production line it covers was removed or altered (11 mutations).
- `python3 tools/affected_tests.py --run uv run pytest -q -n 8`: 2553 passed, 3 skipped.
  `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.

### As shipped

- Boxes are 100 units wide (112 before), so figure lines wrap sooner: over 17 characters (18
  before), or over 19 for `time not recorded` lines (22 before).
- Pills keep 4 units from node boxes, more than the 2 required. A current group's outer ring is
  not something pills avoid.
- On a marked group, the first draw brings the frame's centre into view. On a narrow page the
  frame's marker, at its corner, can be outside it.
- The geometry check both page tests use is `checkGeometry` in `tests/js/fakedom.js`.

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
