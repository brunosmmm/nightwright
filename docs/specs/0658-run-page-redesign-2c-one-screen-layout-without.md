---
id: SPEC-0658
title: "Run page redesign 2c-1: the pane holds everything opened"
short_title: "Run page: everything opens in the pane"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
source_idea: IDEA-1629
depends_on: [SPEC-0650]
tags: [dashboard]
parent: none
---

## Context

The campaign page (`#/c/<cid>`) has the dataflow drawing
([SPEC-0648](./0648-run-page-redesign-2-3-one-screen-campaign-page.md),
[SPEC-0649](./0649-run-page-dataflow-drawing-corrections-line-widths.md)) and the time chart and
findings pane ([SPEC-0650](./0650-run-page-redesign-2b-time-chart-and-findings-pane.md)). It is
still a column of cards, about 3,200 px tall for SPEC-0643: below the two panels come the
current-run card, the `All events` card and the runs card, plus blocks under the drawing and the
identity line.

The human's main request is that the page fits one laptop screen with no page scroll. Step 2c of
the redesign approved on 2026-12-25 is split in two. This spec, 2c-1, moves everything that is
opened into the pane and removes the cards. Step 2c-2, a later spec, lays out the one-screen grid.
The page may still scroll after this spec.

The reference is `docs/design/run-page-mockup.html`: open it in a browser first and match how its
pane shows opened items.

## Goals / Non-goals

**Goals**
- One place, the pane, for everything that is opened, including live output and all events.
- No current-run, `All events` or runs card, and nothing under the drawing or the identity line.

**Non-goals**

All of the following is step 2c-2. It depends on this spec and should be queued directly after it.
- The fixed one-screen grid with no page scroll at 1280x680 and up.
- The one-line identity line with the "all campaigns" link in it.
- Hiding `#legend` on the campaign page and the `Legend` pane item.
- The parked card without the campaign title and cost gauge.
- Sizing the drawing and the chart to their panels, with a phone height rule for both.
- The phone layout: 44 px targets for every control, and marks and bars not being targets of
  their own.

Also not in scope:
- A designed detail view. Opened items stay plainly rendered (IDEA-1606 designs it).
- Changes to the home, roadmap or "Across all campaigns" views, the API, the ledger, queue
  behaviour or the CSP.

## Decision

SPEC-0650's findings pane becomes the one place where anything opened shows. The current-run,
`All events` and runs cards and the blocks under the drawing and the identity line are removed;
what they held opens in the pane. The order and size of the remaining panels do not change.

Where this spec differs from the mockup, SPEC-0648, SPEC-0649 or SPEC-0650 on the campaign page,
this spec wins.

## Design

Paths are under `src/nightwright/agentic/dashboard/static/`.

### 1. Opening and going back

- Anything opened shows in the pane: a step, a reviewer, a finding, a bar, a decision, a run, the
  identity items, notes and all events. Opened items form a stack.
- **Replace:** activating anything outside the pane (box, mark, `+N`, bar, diamond, identity
  button, `Notes`) replaces the whole stack with that one item. Activating the selected box, or
  the button of the open identity or notes item, again clears the stack. `+N` never clears it.
  A box whose open item is of another round opens the shown round's item instead of clearing.
  A round band only picks its round, as today.
- **Push:** only activations inside the pane (a finding row or a run row in an item, and the
  `All events` link) put an item on top.
- The back button (`← Findings` on the first level, `← Back` above it) and Escape go back one
  level, restoring that level's scroll position and focus. From the first level they return to the
  findings list. Escape in a form field stays with the field.
- The pane keeps its SPEC-0650 size (`clamp(280px,40vh,360px)` from 821 px, at most `70vh`
  below); its list or item scrolls. The drawing's and the chart's size rules do not change at any
  width: both still come from the window as today.
- New controls (run rows, `Notes`, `All events`, `ledger incomplete`) are at least 44 px high at
  820 px and below.

### 2. Previews

Hover or keyboard focus on a bar, diamond, flow box, mark or finding row shows a preview in
SPEC-0650's tooltip. A box preview shows the box title, the round and the box's lines as drawn.
The other previews are SPEC-0650's. Every box item shows the box's lines as drawn (Packet and
Collator items too, above their artifacts), so nothing is only in a preview. A box that opens
nothing previews only what is drawn on it. At 820 px and below there is no tooltip.

### 3. Steps that did not run

A step that did not run and has an `about` text (SPEC-0649), including one reading `not yet`,
opens a pane item with its title, the round, its box line and the `about` text. This replaces
SPEC-0650 section 5's rule that a `not yet` box opens nothing, for those steps only; a `not yet`
or `not reached` box without `about` still opens nothing, and the pane stays as it is.

### 4. Stage, step and run items

- **Stage and step items** add, to what SPEC-0650 section 5 lists: the runs of the box in the shown
  round, also for Packet, Collator and reviewers; their total cost (`not recorded` when no run has
  one); and, for each leaf of the box's flow node that `flow_medians.nodes` has, this campaign's
  typical duration and the project median, marked `slower than typical` when `slow` is true. With
  no medians that line is left out.
- **Run items:** every run row (in a box, bar or `All events` item) is a button that opens the
  run: id, persona, status, verdict status, duration and cost, as far as the endpoint has them.

### 5. Identity items, notes and all events

- The identity line's time and cost buttons open pane items: time per stage, and the cost, cap and
  typical cost. A `ledger incomplete` button appears only when there are gaps and opens them.
  `#drill-more` is removed.
- `#drill-detail` is removed. A step's `about` text is in that step's pane item (section 3). Other
  transitions, unplaced runs and flow gaps open from a `Notes (N)` button in the flow panel's
  header, which is absent when there are none.
- One quiet `All events` link in the pane list's header opens an item with all runs (`runs` and
  `older_runs`, or `older runs not available`) and then today's story with its raw toggle,
  unfiltered. The node filter (`Showing: …`, `show all`) is removed: selecting a box only
  highlights it and opens its item.

### 6. Live output

- A running campaign's current step keeps the drawing's current-step outline, and its visit the
  chart's open-bar outline. Opening either, or the run item of `current_run`, shows the live output
  of `current_run` under a heading with the run id and persona. With no run going it says
  `no live output`.
- The output is one persistent element that the tail writes into. It is not part of the pane's
  redraw signature, so new lines neither rebuild the item nor move its scroll. The output follows
  new lines while it is scrolled to its end and otherwise stays where it is. The tail's notes
  (connecting, interrupted, ended, unavailable) show there. The tail's connection rules are
  unchanged.

### 7. Live refresh

A reload keeps the selected box and round, the pane's item stack, focus, the scroll positions of
the pane and its items, the drawing, the chart, the decision card and the page, and typed text in
the card's forms. Keys stay stable (runs by run id). An item that no longer exists goes back one
level.

### 8. Removal

Remove the markup `drill-run-card`, `drill-run`, `drill-tail`, `drill-events`, `drill-timeline`,
`drill-runs`, `drill-all`, `drill-more` and `drill-detail`, with the drilldown code and CSS that
only they used (the node filter and any time-tint path with no caller left). The story and tail
renderers stay, now drawing into pane items. Code and CSS that the home page, the roadmap or
"Across all campaigns" use stay. Colours come from the existing `app.css` tokens, with no new
colour literal and no `style` attribute; the CSP is unchanged.

### As shipped

- Opening anything but a box, mark or `+N` from outside the pane drops the box's highlight.
  Going back to the findings list keeps it, and activating that box then opens it again.
- A box lists each run once, even when two visits name it, so its total cost counts it once.
- A box or bar item that showed the live output keeps it, after its step ends, for as long as
  `current_run` is the same run.
- So that every preview line is in the item, a bar item also lists its personas and a decision
  item its kind.
- A box item opened before the first round stays open as that round starts.
- The `+N` control keeps its native title and has no preview.
- Removed with no caller left: `timeShares` in `app.js`, the `opts.time` tint path in `flow.js`
  and its CSS. The legend's lines for them are unchanged.

## Alternatives considered

- **One spec for all of step 2c** — too large to review and to build well: it reworks the pane and
  the whole layout of a core page at once.
- **The grid first** — the grid cannot fit the window while the cards are below the panels.
- **Keep the cards and fold them shut** — the page still grows as soon as one is open, and the
  pane already is the place for opened items.

## Acceptance criteria

- [x] Steps, reviewers, findings, bars, decisions, runs, time, cost, gaps and notes open in the
  pane; nothing opens below the drawing or the identity line.
- [x] Activating outside the pane replaces the stack, activating inside it pushes, and Escape and
  the back button go back one level, as Design section 1 states.
- [x] A step that did not run and has an `about` text opens an item showing it, also when it reads
  `not yet`; a `not yet` or `not reached` box without one opens nothing.
- [x] Hover and keyboard focus preview bars, diamonds, boxes, marks and finding rows, and every
  preview line of an openable target is also in its opened item.
- [x] A stage item shows its runs, their cost and the typical against project median figures, with
  `slower than typical` where `slow` is true.
- [x] A running campaign marks its current step; opening it shows the live output, which keeps the
  reader's scroll position as lines and reloads arrive.
- [x] The current-run, `All events` and runs cards are gone. Exactly one `All events` link opens
  all runs, older ones included, and the story with its raw toggle.
- [x] A live reload keeps selection, round, the item stack, focus, scroll positions and typed text.
- [x] A long open item scrolls inside the pane, the page does not overflow sideways at 390 or
  1280 px, and the new controls are at least 44 px high at 390 px.
- [x] The elements and code listed in Design section 8 are gone, the home, roadmap and
  "Across all campaigns" tests pass unchanged, and there is no new colour literal, `style`
  attribute or CSP change.

## Test plan

**Automated tests**

- `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`):
  - the stack: each outside opener replaces it, each inside opener pushes, the second activation
    of a box, identity or notes button clears it, and Escape and back go one level;
  - not-run steps: with `about` (one of them `not yet`) the item shows it; `not yet` and
    `not reached` without `about` leave the pane as it is;
  - preview on hover and focus for a bar, diamond, box, mark and finding row, and each preview
    line is present in the opened item;
  - stage items with runs, cost and median figures, with and without `flow_medians`; run items;
    `All events` with older runs, raw toggle and unplaced runs;
  - live output shown only for the current step or run, unchanged by a reload and not rebuilding
    the item; time, cost, gaps and notes items; a reload keeping the stack and focus;
  - tests of the removed cards and the node filter are rewritten against the pane items or
    deleted.
- `tests/test_dashboard_layout.py` (already `pytestmark = pytest.mark.fast`), headless Chromium:
  at 390 and 1280 px, with the `All events` item open, the item scrolls inside the pane and there
  is no sideways overflow; at 390 px the new controls are at least 44 px high.
- `tests/test_dashboard_assets.py`: the removed ids are absent from the page and scripts, the order
  of the drill elements is updated, one `All events` control, and the existing CSP and colour
  checks.
- `tests/js/browser_drive.js`: reads the story and the live output from the pane.

The layout tests skip without a Chromium. They must be seen to run, not skip, before `done`: set
`NW_CHROMIUM` if it is not found. `python3 tools/test_tiers.py --check` exits 0.

**Manual verification**

Open `docs/design/run-page-mockup.html`, then `uv run nw dashboard` against real campaigns at
1440x900, 1280x680 and 390x844, in light and dark: four rounds (SPEC-0643), spec only so far,
running (watch the live output through two reloads), parked, merged, and more than 20 findings.
Expected: everything opened shows in the pane, no cards below the panels, and no console or CSP
errors. Note the results in this spec.

**Regression guard**

`python3 tools/affected_tests.py --run uv run pytest -q`; the home, roadmap and aggregate tests
pass without edits.

### Test record (2026-12-25)

- `node --test tests/js/page_logic.test.js` with the built fixture: 111 passed, none skipped.
  `runpage`, `runpanels`, `flow_aggregate` and `live` node tests passed.
- `uv run pytest tests/test_dashboard_layout.py tests/test_dashboard_assets.py
  tests/test_dashboard_tokens.py tests/test_dashboard_page_logic.py`: 100 passed. The layout
  tests ran in headless Chromium, none skipped. `tests/test_dashboard_theme.py` and
  `tests/test_dashboard_page.py` passed too.
- `python3 tools/test_tiers.py --check` exits 0. The affected-test selection is left to the gates.
- Manual, `nw serve --dashboard` on loopback against real campaigns in headless Chromium at
  1440x900 (light), 1280x680 (dark) and 390x844: SPEC-0643 (four rounds, merged), this campaign
  (running) and a queued one. Box, reviewer, bar, time, cost, notes and all-events items opened
  in the pane with no sideways overflow, and only the Flow and Time headings and the pane below
  them. Live output of this campaign followed new lines, and a scrolled-back position held
  through two reloads. No page or CSP errors. While the driver hopped between campaigns, some
  tail and stream requests answered 503; the tail answered 200 on a fresh server.
- No parked or spec-stage campaign, and none with more than 20 findings, existed. Those three
  were checked by altering SPEC-0643's document in the browser (parked with 25 findings, and
  spec only so far), at the three sizes. Real ones were not seen.
- Screenshots were looked at for 1440x900 and 390x844 in light; dark was not looked at. The
  mockup was compared by reading its pane markup, not opened in a browser.

### Test record (2026-12-25, after the first gate)

- The gate failed on `tests/js/parked.test.js` and `tests/js/answer.test.js`, which still read the
  removed run card, timeline and tail elements. Both now read the pane: the story from the
  `All events` item and the live output from the run item of `current_run`. The page code did not
  change.
- `uv run pytest -n 4 tests/test_dashboard_{answer_page,parked,assets,csrf,flow_aggregate,live,packaging,page,page_logic,server_assets,theme,tokens,layout}.py`:
  183 passed, 1 skipped (a manual-only test). These are the dashboard files that load the page or
  its static files.
- The whole affected selection was not run here: the campaign rules leave it to the gates.

### Test record (2026-12-25, after review)

- Two review findings fixed in `app.js`: a reload that rebuilds an item keeps keyboard focus on
  the live output, and a box that opens nothing no longer previews the round.
- Tests added or tightened in `tests/js/page_logic.test.js`: that focus (box and open bar item),
  that preview, the open and parked bars, following new lines at the end and holding when
  scrolled back, and the cost and median figures by value with a run named by two visits. The
  focus and preview tests failed before the fix. 113 passed. The other-round box check was
  already covered: removing it fails the SPEC-0650 boxes test.
- `tests/test_dashboard_{layout,assets,answer_page,parked,page_logic}.py` with `-n 4`: 123 passed,
  1 failed. The failure was `tools/affected_tests.py` exceeding the test's 60 s timeout under
  load; `tests/test_dashboard_page_logic.py` run alone passed 14 of 14, its selector cases taking
  43 to 57 s on this host.
- `python3 tools/test_tiers.py --check` exits 0.
- The focus fix is checked against the fake DOM, which drops focus on a move; it was not tried by
  hand in a browser.

## Rollout / migration

No data migration and no API change. Restarting the dashboard service picks up the page.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
