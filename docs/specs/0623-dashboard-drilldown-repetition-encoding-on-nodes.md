---
id: SPEC-0623
title: "Dashboard drilldown: repetition encoding on nodes and loop-back edges"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1548
tags: [dashboard, flow]
depends_on: [SPEC-0619, SPEC-0620, SPEC-0622]
parent: none
---

## Context

The campaign drilldown draws the full flow graph
([SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md)). Repetition shows only as
text: `×N` in a node's figure line and a bare count in an edge's pill. A step that ran three
times looks like one that ran once, and a campaign close to its loop limit does not stand out in
the graph.

The data is already in the drilldown's `flow` overlay
([SPEC-0619](./0619-dashboard-flow-overlay-api-per-node-wait-work.md)): `nodes[id].visits`,
`edges` (traversal counts), `loops` and `loop_max`.
[SPEC-0620](./0620-dashboard-colour-tokens-one-meaning-per-hue-time.md) added the unused token
`--c-repeat` and left the encoding to a follow-up.
[SPEC-0622](./0622-dashboard-drilldown-queue-wait-segment-phase-time.md) added the node tints and
the slow flag, and left repetition to this spec.

`loop_max` limits fix loops only (`loops` counts transitions to `IMPLEMENTING` with reason
`triage_fix` or `review_fix`). A retry that re-arms the loop budget sets `loops` back to 0,
while edge counts and visits cover the whole campaign.

## Goals / Non-goals

**Goals**
- A revisited node shows stacked outlines, one level for the second visit and a stronger one for
  the third or at the loop limit.
- A taken loop-back edge is dashed and coloured by the same two levels.
- A fix edge's pill reads `n/limit`.
- A skipped (never taken) edge and a taken loop-back edge look different without relying on
  colour.

**Non-goals**
- Flow cards, the home rows, the aggregate view, the roadmap and the CLI.
- Any change to the overlay, the server, the ledger or what the queue records.
- New limits for the `revise`, `retry` and `re-gate` loops in the overlay.
- Failure and timeout marks, cost gauges (IDEA-1549), gate counts and findings (IDEA-1550).
- New colour tokens.

## Decision

In the drilldown graph only, repetition has two levels:

| Level | Class | Colour | Node | Loop-back edge |
|---|---|---|---|---|
| repeated | `is-repeat` | `--c-repeat` | 2 visits | taken once (the second pass) |
| high | `is-repeat-high` | `--c-fail` | 3 or more visits, or 2 at the limit | taken twice or more, or a fix edge at the limit |

A node has one stacked outline behind it at the first level and two at the second. Taken
loop-back edges are long-dashed; skipped edges stay short-dashed, thin and grey.

Choices made here:

- **The idea's "amber"** is `--c-repeat` (orange). SPEC-0620 keeps amber for waiting only.
- **Red** is `--c-fail`, as the idea asks. A third pass or a spent budget is one step from the
  `loop_exhausted` park, which is a failure.
- **Edge levels count passes** (traversals + 1), so an edge and the node it returns to agree.
- **At the limit** means `loop_max` is a number, `loops > 0` and `loops >= loop_max`. It raises
  only taken fix edges and the nodes at their ends, so a spec revised once is not turned red by
  an unrelated fix budget.
- **`n/limit`** is the edge's own count over `loop_max`. Fix edges share one budget, and the
  header's `loop l/max` text already gives the total. After a budget reset `n` can exceed the
  limit (`4/3`); the count stays truthful.
- **Loop edges without a recorded limit** (`revise`, `retry`, `re-gate`, and fix edges when
  `loop_max` is null) keep the bare count.

## Design

### Levels (`static/app.js`)

A pure function `repeatMarks(definition, flow)`, exported with the other helpers, returns
`{ nodes, edges }`.

- A *fix edge* is a definition edge with `kind: "loop"` and `label: "fix"`.
- `atLimit` is as defined in the Decision.
- `edges[id] = {level, text}` for each definition edge with `kind: "loop"` and a count `n > 0`
  in `flow.edges`. `level` is 2 when `n >= 2`, or when it is a fix edge and `atLimit`; else 1.
  `text` is `n/loop_max` for a fix edge with a numeric `loop_max`, else `n`.
- `nodes[id]`, for each node of `definition` whose `kind` is not `terminal`, with
  `v = flow.nodes[id].visits`: absent when `v < 2`; 2 when `v >= 3`, or when `atLimit` and the
  node is an end of a taken fix edge; else 1.
- A missing `flow.nodes` or `flow.edges` gives empty maps and no error.

`renderDrillFlow` passes `opts.repeat = repeatMarks(d.flow_definition, o)` to `renderFlow`. All
inputs are already in the redraw signature, so focus and scroll behave as before.

### Drawing (`static/flow.js`)

With `opts.repeat`, `renderFull` does the following. Without it (the aggregate view) and for
cards, the output is unchanged.

- **Node:** the node's group gets `is-repeat` or `is-repeat-high` and, before `.flow-box`, one
  or two `rect.flow-stack` of the box's size, offset down and right by 5 and then 8 units. They
  have no fill, so lines and arrowheads under them stay visible, and the opaque box hides their
  inner part. Both offsets are within `PAD`. The box's own stroke is not changed, so current,
  parked, waiting and abandoned marks read as before.
- **Node words:** the `aria-label` gains `repeated` or `heavily repeated` directly after the
  figure words. The visible `×N` figure is unchanged.
- **Edge:** a marked edge's path and arrowhead get the level class; its pill and count text do
  too. The pill shows `text`.
- **Pill width** (and the column gap derived from it) is computed from the shown `text`, not
  from the number.
- **Room:** for a marked node, the pill placement treats its box as extending 8 units further
  right and down, and the `edgeLabels` lines under it start 8 units lower; the row room and the
  height include those 8 units.
- **Frames:** with `opts.repeat` holding any node mark, each group frame's right and bottom
  overhang is 12 units instead of `FRAME_PAD`; the left and top are unchanged. The lower lanes
  and the height follow the new frame bottom.

### Style (`static/app.css`)

| Selector | Style |
|---|---|
| `.flow-stack` | `fill: none; stroke-width: 1.5` |
| `.is-repeat .flow-stack` / `.is-repeat-high .flow-stack` | stroke `--c-repeat` / `--c-fail` |
| `.flow-edge.is-repeat` / `.flow-edge.is-repeat-high` | stroke `--c-repeat` / `--c-fail`; `stroke-width: 2`; `stroke-dasharray: 7 3` |
| `.flow-arrow.is-repeat` / `.flow-arrow.is-repeat-high` | fill `--c-repeat` / `--c-fail` |
| `.flow-pill.is-repeat` / `.flow-pill.is-repeat-high` | stroke `--c-repeat` width 1 / `--c-fail` width 2 |

Count text stays `--fg`. `.flow-edge.is-untaken` is not changed (grey, `3 3`, 1 unit, faded).

### Legend (`static/index.html`)

`#legend` gains three entries after the existing ones, in the existing markup:

| Swatch class | Swatch | Glyph | Text |
|---|---|---|---|
| `swatch-repeat` | `--c-repeat` border with one offset outline | `⧉` | repeated (2 visits) |
| `swatch-repeat-high` | `--c-fail` border with two offset outlines | `⧉` | 3 or more visits, or at the loop limit |
| `swatch-loop` | `2px dashed var(--c-repeat)` top border | `↻` | loop-back taken |

The offset outlines use `box-shadow` in `app.css`; no `style` attribute is used.

## Alternatives considered

- **Colour the box's own stroke** - it already carries the current, parked and waiting marks.
- **Show `loops/limit` on every fix edge** - loses each edge's own count, and the header already
  says it.
- **A new token for the high level** - the idea asks for red, and `--c-fail` is already checked
  for contrast.
- **Raise every revisited node at the limit** - marks steps that the fix budget does not govern.
- **Add the marks to cards too** - the idea is about the drilldown, and card nodes have no room
  for stacked outlines.

## Acceptance criteria

- [x] A drilldown node with 2 visits has one stacked outline in `--c-repeat`; with 3 or more it
      has two in `--c-fail`; with 0 or 1 visits, and on `Delivered`, it has none.
- [x] With `loops >= loop_max > 0`, a node with 2 visits at an end of a taken fix edge is at the
      high level; other 2-visit nodes are not; with `loop_max` null nothing is raised by the
      limit.
- [x] A marked node's `aria-label` says `repeated` or `heavily repeated`, its `×N` figure is
      shown, and its box stroke follows the same rules as before.
- [x] A taken loop-back edge is long-dashed with a matching arrowhead and pill, at level 1 when
      taken once and level 2 when taken twice or more; every taken fix edge is level 2 at the
      limit.
- [x] A taken fix edge's pill reads `n/loop_max` when `loop_max` is recorded and `n` otherwise;
      every other pill reads `n`.
- [x] A skipped edge keeps `is-untaken` and its short grey dash, and gets no repetition class;
      a taken forward edge stays solid.
- [x] No pill or edge label overlaps a marked node's box or stacked outlines in the looped test
      fixture, and every stacked outline of a group member lies inside its group's frame.
- [x] Flow cards, the aggregate view, the overlay and the CLI are unchanged.
- [x] The legend lists the earlier entries followed by the three new ones, each with the stated
      swatch, glyph and text, and `tools/dashboard_contrast.py` exits 0.

## Test plan

- **Automated tests (JS):** extend `tests/js/page_logic.test.js` (run by
  `tests/test_dashboard_page_logic.py`):
  - `repeatMarks`: visits 1, 2 and 3; a terminal node; at the limit, below it, `loop_max` null
    and `loops` 0; a fix node and a non-fix node with 2 visits at the limit; edge counts 1 and 2;
    a fix edge at the limit with count 1; `n/limit` against bare `n`; count above the limit
    (`4/3`); untaken and forward edges absent; missing `nodes` and `edges`.
  - drilldown graph on a looped fixture: group classes, the number of `flow-stack` rects,
    `aria-label` words, edge, arrow and pill classes, pill texts, the untaken edge's classes, no
    pill or edge label overlapping a stack, every group member's `flow-stack` inside its group's
    `flow-frame` (the fixture marks a member on a frame's right side and one on its bottom row),
    unchanged frames when no node is marked, and no repetition class or `flow-stack` in cards and
    the aggregate view.
- **Automated tests (Python):** extend `tests/test_dashboard_tokens.py` for the CSS rules of the
  Style table (including that `.is-untaken` keeps `3 3`) and the three swatches. In the same
  module, add `.is-repeat-high .flow-stack`, `.flow-edge.is-repeat-high`,
  `.flow-arrow.is-repeat-high`, `.flow-pill.is-repeat-high` and `.swatch-repeat-high` to the
  `--c-fail` users in `test_wait_and_fail_are_used_only_where_stated`, add the three entries to
  the list in `test_legend_is_outside_the_views_with_its_entries`, and widen that test's swatch
  pattern from `swatch-\w+` to `swatch-[\w-]+`. No new test module.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Manual verification:** on `nw serve --dashboard`, open the drilldown of a looped campaign and
  of the parked `#/c/IDEA-1160-20261110-5c16`, at 1280 and 390 px, light and dark. Expected: the
  stacks match each node's `×N` and the levels of the Decision table; fix pills read `n/limit`
  and match `flow.edges` and `flow.loop_max` from `GET /api/campaigns/<cid>`; loop edges are
  told apart from skipped edges; the park mark is still readable; no clipped outline, no
  horizontal page overflow and no console errors. Note the results in this spec.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`, including
  `tests/test_dashboard_assets.py`, `tests/test_dashboard_flow_drill.py`,
  `tests/test_dashboard_flow_cards.py` and `tests/test_dashboard_flow_aggregate.py`;
  `python3 tools/dashboard_contrast.py` exits 0. Only these expectations may be changed: the
  `--c-fail` user set, the legend entry list and its swatch pattern, drilldown pill texts,
  `aria-label`s and element lists that gain the repetition marks, and frame, lane and height
  coordinates of a drilldown graph with a marked node.

### Test record (2026-12-22)

- `tests/test_dashboard_page_logic.py` (runs `node --test`, 76 page tests) and
  `tests/test_dashboard_tokens.py`: 32 passed. New JS tests cover `repeatMarks` and the looped
  drilldown graph; new Python test `test_repetition_marks` covers the Style table and swatches.
- Changed expectations in existing tests: drilldown pill texts, the Reviewers `aria-label`, the
  `--c-fail` user set, the legend list and its swatch pattern. In the SPEC-0615 worst case (every
  counted edge at 888) the bare-count run now also marks no node (see As shipped), and a second
  run with marked nodes and `888/3` pills was added.
- `python3 tools/test_tiers.py --check` and `python3 tools/dashboard_contrast.py`: exit 0.
- Manual, `nw serve --dashboard` from the worktree on a spare loopback port, headless Firefox
  160, on the parked `IDEA-1160-20261110-5c16` and the looped `IDEA-1547-20261222-8d26`, at 1280
  and about 390 CSS px (393, by page zoom), light and dark:
  - stacks matched each node's `×N` (Implement ×8, Gate run ×8 and Reviewers ×7 high; 2-visit
    nodes one outline), and fix pills read `7/3` and `1/3`, matching `flow.edges` and
    `flow.loop_max` from the API;
  - loop-backs were long-dashed at 2 px, skipped edges short-dashed grey at 1 px; the park mark
    stayed readable;
  - no pill or edge label met a stack, no outline was clipped, and the page had no horizontal
    overflow;
  - the legend showed the nine entries;
  - no script errors. Firefox logged "Script terminated by timeout" warnings in some runs, in
    `app.js` request and timer code this spec does not change, while the driver was navigating
    between pages.
- `python3 tools/affected_tests.py --run uv run pytest -q` (77 files): 2598 passed, 3 skipped.
- The full suite was left to gating.

### As shipped

- Built to Design. `repeatMarks` is in `static/app.js`; the drawing is in `renderFull`.
- **Narrow gap beside a widened frame.** The 12-unit overhang takes 8 units from the column gap
  next to a frame. On a forward edge leaving a group, a bare count of two or more digits can then
  touch or cross the frame border (the pill is opaque and drawn above it). One-digit counts are
  clear.
- **Width.** `n/limit` pills widen the column gap. With a one-digit `n` the graph stays within
  SPEC-0615's 1360 units (1358); with `12/3` it is 1412 and with `888/3` 1466.

## Rollout / migration

No data migration. A running dashboard needs a restart, and an open page a reload.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual checks performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
