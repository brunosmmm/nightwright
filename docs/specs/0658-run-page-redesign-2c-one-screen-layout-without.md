---
id: SPEC-0658
title: "Run page redesign 2c: one-screen layout without page scroll"
short_title: "Run page: one screen, no page scroll"
status: proposed
owner: user
created: 2026-12-25
kind: feature
source_idea: IDEA-1629
depends_on: [SPEC-0650]
tags: [dashboard]
---

## Context

The campaign page (`#/c/<cid>`) has the dataflow drawing
([SPEC-0648](./0648-run-page-redesign-2-3-one-screen-campaign-page.md),
[SPEC-0649](./0649-run-page-dataflow-drawing-corrections-line-widths.md)) and the time chart and
findings pane ([SPEC-0650](./0650-run-page-redesign-2b-time-chart-and-findings-pane.md)). It is
still a column of cards, about 3,200 px tall for SPEC-0643: below the two panels come the
current-run card, the `All events` card and the runs card, the notes under the drawing and the
legend. The human's main request is that the page fits one laptop screen.

This is step 2c of the redesign approved on 2026-12-25. The reference is
`docs/design/run-page-mockup.html`: open it in a browser first and match its layout.

## Goals / Non-goals

**Goals**
- No page scroll on the campaign page at 1280x680 and up.
- One place, the pane, for everything that is opened, including live output and all events.
- A parked campaign fits the same screen, without saying the title and cost twice.
- Phones get one column with 44 px tap targets and no sideways page overflow.

**Non-goals**
- A designed detail view. Opened items stay plainly rendered (IDEA-1606 designs it).
- Changes to the home, roadmap or "Across all campaigns" views, the API, the ledger, queue
  behaviour or the CSP.
- A layout without page scroll below 821 px width or below 620 px height.

## Decision

From 821 px width the campaign page is a fixed grid as high as the window: header line, identity
line, the flow across the full width, then the time chart (bottom left) and the findings pane
(bottom right). Panels scroll inside themselves. The current-run, `All events` and runs cards and
the blocks under the drawing and the identity line are removed; what they held opens in the pane.

Where this spec differs from the mockup, SPEC-0648, SPEC-0649 or SPEC-0650 on the campaign page,
this spec wins. This includes SPEC-0620's legend on every view: the campaign page has its own.

## Design

Paths are under `src/nightwright/agentic/dashboard/static/`.

### 1. Grid

- While a campaign is shown, `body` has the class `is-run`; leaving the view removes it. All new
  layout rules are scoped to it.
- At 821 px width and up: the page is `max(100dvh, 620px)` high (with a `100vh` fallback) and is a
  column of the header (`#topbar`), the identity line and the body. The body is a grid with columns
  `minmax(0,1fr) clamp(360px,39vw,620px)` and rows `clamp(292px,43vh,400px) minmax(0,1fr)`; the
  flow panel spans both columns. Every panel has `min-height: 0` and `min-width: 0`.
- The flow panel is a header row (`Flow`, round buttons, `Legend`, `Notes`) and the drawing, which
  takes the rest. `drawFlow` gets the drawing host's real size, not a height derived from the
  window. It lays out any height from 250 px with every box and label inside the view and none
  overlapping. Below its 1200 px minimum width the drawing swipes inside its panel.
- The time panel's chart takes the panel's remaining height and scrolls inside the panel when it
  cannot shrink further. The pane loses its `clamp(280px,40vh,360px)` height; its list or item
  scrolls.
- The banner in the header may make the header higher; the bottom row gives up that height.

### 2. Identity line and legend

- One line: `←` (the "all campaigns" link, with that accessible name), id, title (ellipsized, full
  text on hover and in the accessible name), state, total time, cost with its gauge, and the
  "updated HH:MM" or failed-reload text (ellipsized). The separate back link row is gone.
- The time and cost buttons open pane items: time per stage, and the cost, cap and typical cost
  (the runs' estimated-cost sentence included when it applies). A `ledger incomplete` button
  appears only when there are gaps and opens them. `#drill-more` is removed.
- `#legend` is hidden while `is-run`. The flow header's `Legend` button opens a pane item that
  explains the marks of this page: the three severity marks, line thickness, faint dashed steps,
  the red send-back and re-gate lines, timed-out and parked bars, and decision diamonds.
- `#drill-detail` is removed. A step's `about` text (SPEC-0649) is in that step's pane item. Other
  transitions, unplaced runs and flow gaps open from the flow header's `Notes (N)` button, which is
  absent when there are none.

### 3. The pane

- Anything opened shows in the pane: a step, a reviewer, a finding, a bar, a decision, a run, the
  identity items, legend, notes and all events. Opened items form a stack: an item opened from an
  item (a finding or a run) goes on top. The back button (`← Findings` on the first level,
  `← Back` above it) and Escape go back one level, restoring that level's scroll position and
  focus. Escape in a form field stays with the field.
- Hover or keyboard focus on a bar, diamond, flow box, mark or finding row shows SPEC-0650's short
  preview. Nothing is only in the preview.
- **Stage and step items** add, to what SPEC-0650 section 5 lists: the runs of the box in the shown
  round, also for Packet, Collator and reviewers; their total cost (`not recorded` when no run has
  one); and, for each leaf of the box's flow node that `flow_medians.nodes` has, this campaign's
  typical duration and the project median, marked `slower than typical` when `slow` is true. With
  no medians the line is left out.
- **Run items:** every run row (in a box, bar or `All events` item) is a button that opens the
  run: id, persona, status, verdict status, duration and cost, as far as the endpoint has them.
- **All events:** one quiet `All events` link in the pane's header opens an item with all runs
  (`runs` and `older_runs`, or `older runs not available`) and then today's story with its raw
  toggle, unfiltered. The node filter (`Showing: …`, `show all`) is removed: selecting a box only
  highlights it and opens its item.

### 4. Live output

- A running campaign's current step keeps the drawing's current-step outline, and its visit the
  chart's open-bar outline. Opening either, or the run item of `current_run`, shows the live output
  of `current_run` under a heading with the run id and persona. With no run going it says
  `no live output`.
- The output is one persistent element that the tail writes into. It is not part of the pane's
  redraw signature, so new lines neither rebuild the item nor move its scroll. The output follows
  new lines while it is scrolled to its end and otherwise stays where it is. The tail's notes
  (connecting, interrupted, ended, unavailable) show there. The tail's connection rules are
  unchanged.

### 5. Parked campaign

The decision card takes the time chart's place, as in SPEC-0650, and scrolls inside that panel;
the `Time chart` and `Decision` buttons stay. The card no longer has the campaign title
(`p.park-title`) or the cost gauge: the identity line has both. It starts with the park cause.

### 6. Live refresh

A reload keeps the selected box and round, the pane's item stack, focus, and the scroll positions
of the pane, the drawing, the chart, the decision card and the page, as well as typed text in the
card's forms. Keys stay stable (runs by run id). An item that no longer exists goes back one level.

### 7. Phones (820 px and below)

- One column, the page scrolls: identity (may wrap), flow, chart or decision card, pane (at most
  `70vh`). The drawing and the chart swipe inside their panels; the page never scrolls sideways.
- Every control on the campaign page is at least 44 px high and wide. Because marks and bars are
  closer together than that, on phones they are not targets of their own (no `tabindex`, no
  pointer events): a reviewer box opens the reviewer, whose finding rows are targets; a chart
  stage row (44 px high, full chart width) opens an item listing its visits and, for the decision
  row, the decisions, each a 44 px button; round bands are left to the round buttons. Flow boxes
  are at least 44 px high.
- Crossing 820 px redraws the drawing and the chart.

### 8. Removal

Remove the markup `drill-run-card`, `drill-run`, `drill-tail`, `drill-events`, `drill-timeline`,
`drill-runs`, `drill-all`, `drill-more` and `drill-detail`, with the drilldown code and CSS that
only they used (the node filter, the `.run-panels` rules and any time-tint path with no caller
left). The story and tail renderers stay, now drawing into pane items. Code and CSS that the home
page, the roadmap or "Across all campaigns" use stay. Colours come from the existing `app.css`
tokens, with no new colour literal and no `style` attribute; the CSP is unchanged.

## Alternatives considered

- **Keep the cards and fold them shut** — the page still grows as soon as one is open, and the
  pane already is the place for opened items.
- **Scale the whole page to the window** — text becomes unreadable at 1280x680.
- **`height: 100dvh` with no floor** — a short window would clip the bottom panels with no way to
  reach them.
- **44 px hit areas around each mark and bar on phones** — neighbours overlap, so a tap opens the
  wrong one.

## Acceptance criteria

- [ ] At 1280x680 and 1440x900 the document's scroll height equals the window height, and nothing
  overflows sideways, for a campaign with four rounds, a running one, a parked one and one with
  more than 20 findings.
- [ ] From 821 px the header, identity line, full-width flow, chart bottom left and pane bottom
  right are in that order; long content scrolls inside its panel. Below 620 px height the page
  scrolls and nothing is clipped.
- [ ] At 1280x680 every label of the drawing is inside its box and no boxes overlap.
- [ ] The "all campaigns" link is in the identity line, and no legend row is below the panels;
  `Legend` opens the page's marks in the pane. The home, roadmap and "Across all campaigns" views
  still show `#legend`.
- [ ] Steps, reviewers, findings, bars, decisions, runs, time, cost, gaps and notes open in the
  pane; nothing opens below the drawing. Escape and the back button go back one level.
- [ ] Hover and keyboard focus preview bars, diamonds, boxes, marks and rows, and everything in a
  preview is also in the opened item.
- [ ] A stage item shows its runs, their cost and the typical against project median figures, with
  `slower than typical` where `slow` is true.
- [ ] A running campaign marks its current step; opening it shows the live output, which keeps the
  reader's scroll position as lines and reloads arrive.
- [ ] The current-run, `All events` and runs cards are gone. Exactly one `All events` link opens
  all runs, older ones included, and the story with its raw toggle.
- [ ] A parked campaign shows the decision card in the chart's place, with its actions, and the
  card has neither the campaign title nor a cost gauge.
- [ ] A live reload keeps selection, round, open items, focus, scroll positions and typed text.
- [ ] At 390x844: one column, the drawing swipes inside its panel, no sideways page overflow, and
  every target on the campaign page is at least 44 px high and wide.
- [ ] The elements and code listed in Design section 8 are gone, the home, roadmap and
  "Across all campaigns" tests pass unchanged, and there is no new colour literal, `style`
  attribute or CSP change.

## Test plan

**Automated tests**

- `tests/test_dashboard_layout.py` (already `pytestmark = pytest.mark.fast`), headless Chromium
  with the page in an iframe of exact size:
  - parametrized over 1280x680 and 1440x900 and over four campaigns (four rounds, running, parked,
    25 findings): `scrollHeight` equals the frame height, `scrollWidth` does not exceed its width,
    the panels are positioned as above, and the 25-finding list scrolls inside the pane;
  - the same four with the longest item (`All events`) open: still no page scroll;
  - 1280x500: the page scrolls and the bottom panels are at least partly reachable, none clipped
    by an `overflow: hidden` ancestor;
  - 390x844: one column, no sideways overflow, every target on the page at least 44x44;
  - the existing drawing label and overlap checks, extended to the 1280x680 drawing height;
  - the SPEC-0650 test updated: the pane's height follows the grid, not the clamp.
- `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the item stack with
  Escape and back; stage items with runs, cost and median figures, with and without
  `flow_medians`; run items; `All events` with older runs, raw toggle and unplaced runs; live
  output shown only for the current step or run, unchanged by a reload and not rebuilding the
  item; time, cost, gaps, legend and notes items; the parked card without title and gauge; a
  reload keeping the stack and focus. Tests of the removed cards and the node filter are rewritten
  against the pane items or deleted.
- `tests/test_dashboard_assets.py`: the removed ids are absent from the page and scripts, the new
  order of the drill elements, one `All events` control, and the existing CSP and colour checks.
- `tests/js/browser_drive.js`: reads the story and the live output from the pane.

The layout tests skip without a Chromium. They must be seen to run, not skip, before `done`: set
`NW_CHROMIUM` if it is not found. `python3 tools/test_tiers.py --check` exits 0.

**Manual verification**

Open `docs/design/run-page-mockup.html`, then `uv run nw dashboard` against real campaigns at
1440x900, 1280x680 and 390x844, in light and dark: four rounds (SPEC-0643), spec only so far,
running (watch the live output through two reloads), parked (use the card, swap to the chart),
merged, and more than 20 findings. Expected: no page scroll at the two laptop sizes, the layout of
the mockup, and no console or CSP errors. Note the results in this spec.

**Regression guard**

`python3 tools/affected_tests.py --run uv run pytest -q`; the home, roadmap and aggregate tests
pass without edits.

## Rollout / migration

No data migration and no API change. Restarting the dashboard service picks up the page.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
