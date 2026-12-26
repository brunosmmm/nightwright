---
id: SPEC-0691
title: "Roadmap lane layout: fewer crossings, long chains wrapped"
short_title: "Lanes: fewer crossings, wrapped chains"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, observability]
source_idea: IDEA-1693
parent: SPEC-0676
depends_on: [SPEC-0638]
---

## Context

The roadmap lanes of [SPEC-0638](./0638-roadmap-page-replace-the-list-with-project-lanes.md) have
two layout faults:

- A column is ordered only by "most held up, then id" (`dashboard/static/lanes.js`). Where the
  lines go plays no part, so they cross more than they need to.
- A long chain is one row of columns. At 1440 px about five columns fit, so a chain of nine
  scrolls sideways and is never seen whole.

This is the third part of the split of IDEA-1675
([SPEC-0681](./0681-roadmap-by-project-true-dependency-map-project.md), *Split remainders*). It can
land before or after the page by project (IDEA-1692).

## Goals / Non-goals

**Goals**
- Fewer line crossings, and never more than the previous order had.
- A chain of nine columns is wholly visible at 1440 px, with every wait drawn.
- Every block in a cycle says `In a cycle with <ids>`.

**Non-goals**
- The page by project (IDEA-1692), the ideas group (IDEA-1694) and tags (IDEA-1695).
- Any change to `GET /api/roadmap`, `roadmap_view.py`, routes, actions, CSP or the
  `nw queue roadmap` text. No new dependency or build step.
- The smallest possible number of crossings in every graph.
- Fitting a wrapped chain without sideways scroll on screens narrower than 1440 px.

## Decision

`lanes.js` reorders the cells of each column to remove crossings, and keeps the previous order
unless the new one has strictly fewer. A graph of more than five columns wraps into bands of five,
and a line that passes from one band to the next is drawn around through the margins and the space
between the bands. Which waits are drawn, implied or written stays as SPEC-0638 says.

These rules amend SPEC-0638's *Layout* and *Lines* rules. Its other rules stay in force, so it stays
`done`, this spec lists no `supersedes`, and SPEC-0638 gets a dated note.

## Design

### Column ordering (`static/lanes.js`, still pure)

Columns, edges and gap markers are built as today. The result of today's order (most held up, then
id; a gap after the block its target needs, else last) is the **starting order**. An edge from a
cycle still leaves from the member highest in the starting order.

Ordering works on **segments**: an edge is a chain of segments between cells (blocks and gaps) of
neighbouring columns. Two segments between the same two columns cross when their ends are in
opposite order; segments that share an end do not cross.

Two starts are each improved, and the result with the fewest crossings wins:

1. The starting order.
2. A graph walk. For each connected component of the segment graph, start at a cell farthest
   (breadth first) from the component's first cell, walk depth first, visiting neighbours with
   fewer segments first, and sort every column by visit number. This keeps components apart and
   orders a tree from one end.

Improving a start: first swap neighbouring cells of a column while a swap removes crossings. Then
do eight rounds of a left-to-right and a right-to-left sweep, each sweep sorting a column by the
mean position of its cells' neighbours in the column before (a cell with none keeps its position;
ties keep their order), each followed by the same swaps. A swap is judged from the segments of the
two cells only, not by recounting the graph.

The result replaces the best so far only when it has **strictly fewer** crossings, and the best so
far begins as the starting order. So the order never has more crossings than before, a graph
without crossings does not move, and the same input always gives the same output (a refresh does
not shuffle blocks).

Interface:

- `layout(rows, ids)` returns `{columns, edges}` as today, ordered.
- `layout(rows, ids, {order: false})` returns the starting order (used by the tests).
- `crossings(columns, edges)` returns the number of crossing segment pairs.
- `WRAP = 5` is exported.

`layout` reads only `key`, `project`, `id`, `needs` and `frees_ids` of a row, as today, so it does
not depend on whether IDEA-1692 has landed.

### Wrapping (`static/app.js`, `static/app.css`)

- A graph with more than `WRAP` columns gets the class `is-wrapped` on `.road-graph`. The columns
  stay direct children in the same order; the stylesheet makes the grid five columns wide
  (`grid-auto-flow: row; grid-template-columns: repeat(5, minmax(10rem, 1fr))`), with a 48 px row
  gap and 28 px of padding left and right. Column `i` is in band `floor(i / 5)`. No inline style.
- A graph of five columns or fewer looks as before, still padded to at least four.
- At 1440 px a lane body holds a wrapped band without scrolling. If the page at build time leaves
  less room, lower `WRAP`; AC3 decides.
- In the phone media block the one-column rule also covers `.road-graph.is-wrapped` (no padding),
  so the phone view is unchanged.

A nine-column chain is therefore five columns over four.

### Lines (`static/app.js`, `drawLane`)

- A segment inside a band is drawn as today.
- A segment from the last column of a band to the first column of the next goes right into the
  graph's right padding, down to the space between the two bands, left to the left padding, down to
  the height of its end, and right into it. So it is never behind a block. A long edge does this at
  every band boundary it passes, and runs through its gaps in between as today.
- The wrapping lines of one boundary get one **track** per source block, so that lines from
  different sources do not lie on each other. With `n` tracks, top source first, the step is
  `min(6, 18 / max(1, n - 1))` px; track `t` is `t` steps further out in both paddings and offset
  `(t - (n - 1) / 2)` steps from the middle of the space between the bands. Wrapping lines of
  different sources may cross each other there.
- The points where lines leave or enter a block are ordered by the line's next or previous point (a
  gap when it has one), not by the far block, so that lines sharing a block do not cross at it.
- Lit and dimmed lines, arrows and redraw times stay as SPEC-0638 says.

### Cycles (`static/app.js`, `marks`)

A block in a cycle that is `Parked`, `Queued` or `Running` shows that as its state words, and today
carries the mark `cycle with SPEC-NNNN`. The mark becomes `In a cycle with NNNN`, the same words as
the state words, so every block in a cycle reads `In a cycle with <ids>`. Members of a cycle still
share a column with no line between them.

## Alternatives considered

- **Barycentre sweeps alone** — tried on the fixtures: they leave crossings on two interleaved
  chains and on the reduced boardwright graph, because ties never move.
- **Search every order** — exact, but the time grows factorially with the column height.
- **A graph layout library** — a new dependency and a build step.
- **A repeated "from NNNN" stub in the next band instead of a wrapping line** — it writes the wait
  as a label where the requirement is that it is drawn.
- **Measure the page and choose the band width** — the layout would no longer be a pure function,
  and blocks would move on resize.

## Acceptance criteria

The two-column fixtures, as `row: needs` (rows with no needs omitted):

- **Interleaved chains:** `w: a, c`; `y: c`; `x: b, d`; `z: d`.
- **Fan-out with fan-in:** `e: a`; `g: a`; `h: a`; `f: b, c, d`.
- **Boardwright in two columns** (IDEA numbers, from
  `docs/design/project-identity/roadmap-boardwright.png`): `1609: 1608`; `1612: 1608, 1611`;
  `1618: 1608, 1613`; `1619: 1611`; `1620: 1615`; `1621: 1611`; `1624: 1611`. The reduction leaves
  out 1616 (the third column) and the wait of 1624 on 1613: with that wait, 1608, 1612, 1611, 1624,
  1613 and 1618 form a ring, which no two-column order draws without a crossing.

- [x] AC1: each of the three fixtures has crossings in the starting order and none in the result.
- [x] AC2: for any input the result has no more crossings than the starting order, including the
      boardwright graph with 1616 and the wait of 1624 on 1613; a graph whose starting order has no
      crossing keeps it; two calls with the same input give the same output.
- [x] AC3: at 1440 px a lane with a chain of nine columns is wholly visible, in two bands, with no
      sideways scroll in the lane or the page.
- [x] AC4: in a wrapped graph every direct edge is drawn from its source to its target, including
      the edge across the band boundary and a long edge over it; no line runs behind a block; a
      transitive wait that drawn lines imply gets no line of its own; lines of different sources use
      different tracks.
- [x] AC5: every `needs` link between lane rows is drawn, or implied by drawn lines or cycle
      membership, after reordering as before; a dependency outside the lane is still written
      `Waits for`.
- [x] AC6: every block in a cycle reads `In a cycle with <ids>`, also when parked, queued or
      running; members share a column with no line between them.
- [x] AC7: graphs of five columns or fewer are not wrapped, and the phone view is unchanged.
- [x] AC8: SPEC-0638 carries the dated note.

## Test plan

No new test module; each extended module keeps its one tier marker, and
`python3 tools/test_tiers.py --check` must exit 0.

- **Layout** (`tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`):
  - AC1: the three fixtures: `crossings` of `{order: false}` is above 0, of the result 0.
  - AC2: seeded random layered graphs, with long edges and cycles: result crossings are at most the
    starting ones, two calls are deep-equal, and each column holds the same cells in both. Seeded
    two-column forests of caterpillar trees in shuffled order end with 0. The full boardwright
    graph does not get worse. The existing layout cases stay unchanged.
  - AC5: a transitive wait (`a`, `b: a`, `c: a, b`, and the same over nine columns) gives only the
    direct edges; a cycle with a row before and after it keeps one column, no inner line and one
    line in and out.
  - `crossings` on a hand-made case counts a long edge through its gap and ignores shared ends.
- **Page** (same file, fake DOM):
  - AC4 and AC7: a nine-column chain gets `is-wrapped` and one drawn line per edge; with stand-in
    rectangles the line from column five to column six passes right of the fifth column and left of
    the sixth, between the two bands. Two sources wrapping at one boundary get different tracks. A
    five-column chain is not wrapped.
  - AC6: a parked, a queued and a running block in a cycle have the mark `In a cycle with NNNN`.
    Adjust the existing `cycle with SPEC-0003` case.
- **Assets** (`tests/test_dashboard_assets.py`): AC3 and AC7: the `.road-graph.is-wrapped` rule has
  five columns, the row gap and the padding; the phone block overrides it; the existing roadmap
  rules still pass.
- **Manual** (AC3, AC4, AC7): serve the worktree's dashboard on a loopback port over a fixture with
  a nine-column chain, two sources wrapping at one boundary and a long edge over it. At 1440 px,
  light and dark, take screenshots: both bands whole, no sideways scroll, every line traceable and
  none behind a block; select a block and check the lit lines. Check 390 px (one column, no lines).
  Then look at the real roadmap at 1440 px. Note the results here.
- **AC8:** inspect the SPEC-0638 diff.
- **Regression guard:** the existing lane and page tests, and the affected tests at the close gate.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py`: 62 passed
  (with the node page tests: the new layout, page and asset cases, and the existing lane cases).
- `python3 tools/test_tiers.py --check`: exit 0. No new test module. The affected tests were left
  to gating.
- Manual, the worktree's dashboard on a loopback port, headless Chromium, fixture with a nine-column
  chain, a second source wrapping at the same boundary as a long line over it, and an implied wait.
  At 1440 px, light and dark: two bands, five over four; page, lane and graph without sideways
  scroll; nine lines, each traceable, the two sources on separate tracks; no sampled line point
  inside a block. Selecting 0107 lit its whole chain; selecting 0110 lit only its three lines and
  dimmed the rest. At 390 px: one column, no lines, no sideways scroll.
- Manual, the real roadmap at 1440 px (its document built read-only and fed to the same page): five
  graphs of four columns each, none wrapped, no line behind a block, no sideways scroll.
- AC8: the SPEC-0638 diff is the one dated note.

### Test record (2026-12-26, after review)

- Added cases in `tests/js/page_logic.test.js`: a tie keeps the starting order; a long line over two
  band boundaries; one track a source, with six sources inside the padding; line ends on a shared
  source and a shared target follow the next or previous point. No production change.
- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py` passed. Each
  new behavior was also broken on purpose (ties, next, previous, boundary index, track filter,
  step), and a test failed every time.

## Rollout / migration

1. `lanes.js` ordering and its tests.
2. `app.js`, `app.css` (wrapping, lines, cycle mark) and their tests.
3. Add to the Context of SPEC-0638, without other edits: `Note (date): the order within a column,
   wrapping of long chains, the lines and the cycle mark were changed by SPEC-0691.`

All ships in one change. There is no data migration; a browser gets the new page on reload, and a
dashboard process must be restarted to serve it.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status and date).

## Open questions

None.
