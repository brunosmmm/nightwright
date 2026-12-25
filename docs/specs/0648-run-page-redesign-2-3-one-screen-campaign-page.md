---
id: SPEC-0648
title: "Run page redesign 2/3: one-screen campaign page with the dataflow drawing, a time chart and a findings pane"
short_title: "Run page 2/3: one-screen layout"
status: proposed
owner: user
created: 2026-12-25
kind: feature
tags: [dashboard]
depends_on: [SPEC-0647]
source_idea: IDEA-1605
---

## Context

The human approved a redesign of the run page (the campaign drilldown, `#/c/<cid>`) on
2026-12-25. The reference is [`docs/design/run-page-mockup.html`](../design/run-page-mockup.html),
which holds real data of three campaigns. Open it in a browser before implementing and match its
layout. This is part 2 of 3. Part 1 ([SPEC-0647](./0647-run-page-redesign-1-3-one-line-dashboard-header.md))
shipped the one-line header and the structured data (`doc.facts`, full finding texts). Part 3
designs the detail pane.

Today the drilldown is about 3,500 px tall and tells the same story in four blocks (time bar and
list, flow graph, timeline, runs). Findings are listed only when a campaign is parked.

## Goals / Non-goals

**Goals**
- The drilldown fits one laptop screen, 1280x680 and up, with no page scroll.
- One flow drawing per round, one time chart, one findings pane.
- Everything reachable by mouse, keyboard and touch.

**Non-goals**
- The design of an opened item (part 3). Here it may use today's plain rendering.
- Changes to the server API, the ledger, queue behaviour or the CSP.
- Changes to the home, roadmap and "Across all campaigns" views.

## Decision

The drilldown becomes a fixed-height grid: one identity line, the flow drawing across the full
width, the time chart bottom left and the findings pane bottom right. A parked campaign shows the
SPEC-0629 decision card where the time chart is. A new script, `static/runpage.js`, holds a pure
page model and the two SVG drawings; `app.js` keeps loading, refresh, selection and actions. The
page is built only from what the campaign endpoint already sends. The drilldown blocks this
replaces are removed.

The mockup is the layout reference. Where this spec and the mockup differ, this spec wins.

## Design

Paths are under `src/nightwright/agentic/dashboard/`.

### 1. Files

- `static/runpage.js` (new): `runModel(doc, round, width)` returns plain data (rounds, flow
  boxes, lines and marks, chart bars, finding groups) with no DOM access; `drawFlow` and
  `drawTime` build SVG with a passed-in `document`, as `flow.js` does. It loads before `app.js`,
  is added to the asset table in `assets.py` and is packaged.
- No `style` attributes or inline styles (CSP): classes, SVG presentation attributes and CSSOM.
- Colours are the existing `app.css` tokens (`--c-ok`, `--c-wait`, `--c-fail`, `--c-cost`,
  `--c-time-*`, `--grey`, `--line`, …), directly or through `color-mix`. No new colour literal;
  both themes work.

### 2. Layout

- From 821 px width up, `#drill` is `100dvh` minus the header (and the banner when shown), a grid
  of: identity line; flow panel (`clamp(292px, 43vh, 400px)`); bottom row with the time chart and
  the findings pane (`clamp(360px, 39vw, 620px)`). Panels scroll inside themselves. Below 680 px
  of height the page may scroll.
- The `#legend` block and the "all campaigns" back link are not shown on the drilldown (the
  header's Campaigns link stays). The legend stays on the other views.
- At 820 px and below: one column in the order identity, flow, time chart or decision card,
  findings. The page scrolls; the flow swipes sideways inside its panel; the page never scrolls
  sideways.

### 3. Identity line

One line: campaign label, title (ellipsized), state, total time (`flow.time.wall_s`) and the cost
gauge (`cost_usd` of `cap_usd`, with the typical-cost tick from `flow_medians`, as `costBar` does
today). Hover or focus on the total time previews the time per stage (parked time included);
activating it opens the same table in the pane. The gauge does the same for cost, cap and typical
cost. A failed reload says so on this line. Ledger gaps (`flow.gaps`) are noted here. At 820 px
and below the line wraps and the title takes a full row.

### 4. Rounds

- A round is a `facts.visits[].round` number (1 plus the fix loops before it), the same numbering
  as a finding's `loops`.
- A round's review is the last `facts.rounds[]` entry with `loop` equal to it. Its packet and
  collation come from the `artifacts.loops[]` entry whose reviewer `run_id`s intersect that
  review's `run_id`s. With no match (for example an overwritten file) the boxes say
  `not recorded`.
- One button per round, newest selected by default. The page follows a new round unless the
  reader picked an older one; picking the newest resumes following. A button shows ↩ (sent back:
  a later round exists), ✓ (review passed or campaign past review) or the number alone.
- With no build round yet (spec only so far) there are no buttons; the Spec box is current and
  the later boxes are dimmed with `not yet`.

### 5. Flow drawing

- Order: Spec, Implement, Gates, a **Review** frame holding Packet, the reviewers stacked side by
  side as in the mockup and the Collator, then Closing, titled **Merged** when the state is
  `MERGED`. The drawing is at least 1200 px wide; a narrower panel scrolls it sideways.
- Reviewer boxes are the review's `reviewers[]` (score, verdict, running). A round without a
  review shows one box, `not reached`.
- Packet shows criteria covered of total; Collator shows findings raised and kept.
- The line from each reviewer to the Collator has width `clamp(1.5, 3.2 × n, 26)` px, where `n` is
  that reviewer's `findings` count (null counts as 0).
- Marks: each finding with `node: "reviewers"`, the round in `loops` and the persona in
  `personas` is a mark in that reviewer's box: red square for `must_fix`, `major`, `blocker` or
  `critical`; grey dot for `nit`; amber ring otherwise. When they do not fit, the last slot reads
  `+N` and opens the reviewer, whose item lists all of them.
- **Sent back.** For a round followed by another, a red line returns to Implement with a visible
  label. After a review: `N findings back · scored S, needs P`, where `N` is the review findings
  (`node` `reviewers`, `collator` or `review_triage`) with the round in `loops` and status not
  `waived`. The score part is omitted when `score` or `pass_score` is null, and
  `all reviewers passed` is added when `failed_on_score`. Without a review the line starts at
  Gates and reads `gates failed`, or `sent back` when no gate check failed.
- A final review with `passed: false` in a campaign that went on to closing labels the line into
  Closing `scored S, needs P · let through`.
- **Optional boxes**, each drawn only in rounds where a run of it exists (`visits[].runs` mapped
  through `flow.run_nodes`): Spec review (below Spec, round 1), Gate triage (below Gates), Review
  triage (after the Collator, with the number waived among findings whose highest loop is the
  round) and Divergence (beside Review triage). A round where one did not run has no box, no
  placeholder and no line for it. This differs from the mockup.
- A running campaign marks the box of `flow.current_leaf` in the newest round.

### 6. Time chart

- Rows Spec, Implement, Gates, Review, Closing; one bar per `facts.visits[]` entry, `x` linear in
  real time from the first visit's start to the last visit's end, at least 4 px wide, with time
  axis labels.
- A background band per round spans its implement, gate, review and close visits; the selected
  round's band is highlighted. Activating a band or a bar selects its round.
- A visit holding a run that timed out (`status: "timeout"` or `timed_out`) or a gate check with
  `result: "timeout"` is red and says `timed out` in its preview. `parked` visits are hatched,
  `waiting` visits faint, both in the row of the preceding stage; `queue` visits are not drawn.
  The open visit is outlined.
- One diamond per `facts.decisions[]` entry, at its time.
- No event text is written in the chart.

### 7. Findings pane

- Groups, each finding in the first that matches: **From the spec review**
  (`node: "spec_review"`); **Waived**; **Fixed**; **Raised while building or closing** (`node`
  not `reviewers`, `collator` or `review_triage`); **Still open** (status `open`); **Raised by
  the review** (the rest). Shown in the order Still open, Raised by the review, Waived, Fixed,
  Raised while building or closing, From the spec review; empty groups are omitted and high
  severity comes first within a group.
- Each row: severity mark, title, and one column per round showing where it was there (`loops`),
  with ✓ in the round after the last one when fixed.
- The pane scrolls inside itself.

### 8. Selection, preview and the pane

- Hover or keyboard focus shows a short preview (`role="tooltip"`). Click, tap or Enter/Space
  opens the item in the pane with a `← Findings` button. Escape returns to the list (ignored
  while focus is in an input, textarea or select). Every item with a preview can be opened.
- Items, in today's plain rendering:
  - finding: title, severity, personas, status, rounds, full `detail`, files;
  - stage box or chart bar: its duration, cost, "slower than typical" from `flow_medians`, its
    runs (`runRow`), gate checks, commits and parks in the time range, and today's story lines
    for that node;
  - reviewer: score, verdict, run and its findings;
  - Packet and Collator: today's `loopPanel` content for that loop;
  - diamond: time, author and text; sent-back line: round, count and score;
  - time and cost: the tables of section 3.
- Hovering or focusing a finding (mark or row) highlights it in both places; with no mark in the
  shown round, its node's box is highlighted.
- A running campaign's current box, activated, opens the live output (today's tail) in the pane;
  a stage with no agent run (gates) shows its plain item and says there is no live output.
- One quiet link, `All events`, opens the story with its raw toggle (today's full event text) in
  the pane.

### 9. Parked campaign

- The SPEC-0629 card with its actions takes the time chart's panel, shown by default. Its content
  is unchanged; the action buttons stay in view at 1280x680 (the panel scrolls below them) and on
  phones the card precedes the findings.
- A `Time chart` button swaps in the chart and `Decision` swaps back; the choice and anything
  typed survive a refresh.
- When `handover` is an error but the state is parked, the panel shows the park reason and full
  park text. The result message of an action shows at the top of this panel after the card goes.

### 10. Live refresh

The round choice, open item, chart/card choice, pane and flow scroll positions, and focus (by a
stable `data-k` key on every item) survive a reload of the same campaign. An open item that no
longer exists returns the pane to the list. Panels are rebuilt only when what they show changed;
a resize redraws the drawings. An error in one section of the document (`facts`, `flow`,
`artifacts`) says `not available` in the panels that need it and leaves the others working.

### 11. Phones (820 px and below)

Tap targets are at least 44 px high and wide: buttons, finding rows, flow boxes and chart rows.
Marks, lines and single bars are not separate targets there: a tap on a mark opens its reviewer,
a chart row opens a list of its visits, and decisions are listed behind one `Decisions` button.
The sent-back label stays visible on the drawing. No hover preview.

### 12. Removal

Remove from the drilldown: the findings card (`renderFindings`, `findingLine`, `splitFindings`),
the time bar and list (`renderDrillTime`, `parkedNote`), the old flow block (`renderDrillFlow`,
`loopBar`, `scrollToMark`), the current-run, timeline and runs cards, and their markup and CSS.
Code the pane reuses (story, raw, tail, `loopPanel`, `runRow`) stays. Nothing used by the home,
roadmap or "Across all campaigns" views is removed (`flow.js`, `costBar`, `flowScroll`, their
CSS and the legend). Update `selftest()` to the new elements.

## Alternatives considered

- **A version without the dataflow drawing** — rejected by the human.
- **Extending `flow.js`'s generic graph** — it lays out one aggregate graph; per-round reviewer
  boxes, marks and weighted lines would complicate the aggregate view that shares it.
- **Building the page model in Python** — the endpoint already has the data, and round selection
  must not need a request.
- **The mockup's dimmed "not needed" boxes** — the idea says to draw those steps only where they
  ran.

## Acceptance criteria

- [ ] AC1: At 1440x900 and 1280x680 the drilldown has no page scroll and no sideways overflow, in
      the one-round, four-round, spec-only, running, parked, merged and more-than-20-findings
      cases; the findings pane scrolls inside itself.
- [ ] AC2: One identity line shows label, title, state, total time and the cost gauge with the
      typical-cost tick; time per stage is available by hover, focus and activation.
- [ ] AC3: The flow shows Spec, Implement, Gates, the Review frame (Packet, reviewers, Collator)
      and Closing or Merged; line width grows with each reviewer's findings count.
- [ ] AC4: Each review finding of the shown round is a mark of the right kind in its reviewer's
      box, or counted in `+N`.
- [ ] AC5: A round sent back by review shows the red line with the count, score and pass mark,
      including "all reviewers passed" when `failed_on_score`; one sent back by gates says so; a
      let-through final review says so.
- [ ] AC6: Spec review, Gate triage, Review triage and Divergence are drawn only in rounds where
      they ran.
- [ ] AC7: Round buttons redraw the flow; the newest is the default; a new round is followed
      unless an older one was picked.
- [ ] AC8: The time chart has a row per stage, bars in real time, round bands, red timeouts,
      hatched parked time and decision diamonds, and no event text; the old timeline, time bar
      and list and runs list are gone.
- [ ] AC9: The findings pane groups and orders findings as in section 7, each once, with a column
      per round.
- [ ] AC10: Hover and focus preview; click, tap and Enter open; Escape returns; a finding is
      highlighted in flow and list; nothing is available only by hover.
- [ ] AC11: A parked campaign shows the decision card with working actions in place of the chart,
      and the chart is one click away.
- [ ] AC12: A running campaign marks its current step, and activating it shows the live output in
      the pane.
- [ ] AC13: A refresh keeps the round choice, open item, scroll positions, focus and typed text.
- [ ] AC14: One `All events` link reaches the story and raw event text.
- [ ] AC15: At 390x844 the page is one column, the flow swipes inside its panel, nothing else
      scrolls sideways and tap targets are at least 44 px.
- [ ] AC16: Colours come from existing tokens in both themes, the CSP is unchanged and the page
      raises no CSP violation.
- [ ] AC17: The replaced drilldown code and CSS are removed; home, roadmap and "Across all
      campaigns" behave as before.
- [ ] AC18: A failing or missing section of the campaign document leaves the rest of the page
      working.

## Test plan

- **Automated tests** (no new `tests/test_*.py` module, so no new tier marker):
  - `tests/js/runpage.test.js` (new), run by `tests/test_dashboard_page_logic.py` (added to its
    node test list, with `runpage.js`): the model for one round, four rounds, spec only, running,
    parked, merged and more than 20 findings; round defaulting and following; line widths; mark
    kinds and `+N`; the sent-back labels (review, score failure, gates, let through); optional
    boxes only where run; bar positions, timeout and parked styles, diamonds; the group for every
    status and node combination; missing or errored `facts`, `flow` and `artifacts`
    (AC3–AC9, AC18).
  - `tests/js/page_logic.test.js`, `parked.test.js`, `answer.test.js`, `browser_drive.js`:
    move drilldown assertions to the new elements; add open/Escape/highlight, live output,
    `All events`, the parked chart toggle and actions, and a refresh that keeps selection,
    scroll, focus and typed text (AC10–AC14). Drop tests of removed functions.
  - `tests/test_dashboard_layout.py` (let the helper take a height): for the seven cases, no page
    scroll or sideways overflow at 1440x900 and 1280x680 and the pane scrolls inside; at 390 px
    (inside a frame, as the module does today) one column, no page overflow, a scrollable flow
    and 44 px targets (AC1, AC2, AC15).
  - `tests/test_dashboard_assets.py`, `test_dashboard_tokens.py`, `test_dashboard_packaging.py`:
    `runpage.js` is served and packaged, no `style=` or new colour literal, CSP unchanged, old
    drilldown ids absent (AC16, AC17).
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** serve the dashboard from the worktree on seeded data and, in a real
  browser at 1440x900, 1280x680 and 390x844, in light and dark, check each of: one round, four
  rounds, spec only so far, running, parked, merged, and more than 20 findings, against the
  mockup. Exercise hover, Tab, Enter, Escape and tap; check the console for CSP errors; open home
  and "Across all campaigns". Record the result here. Required in full if the layout tests skip
  for lack of Chromium.
- **Regression guard:** the existing dashboard tests (aggregate, campaign endpoint, roadmap,
  parked actions, theme) pass; `python3 tools/spec_lint.py` exits 0.

## Rollout / migration

No data migration and no API change. Restarting the dashboard service picks up the new page.
Older campaigns lacking artifacts or events show `not recorded` in the affected boxes.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None.
