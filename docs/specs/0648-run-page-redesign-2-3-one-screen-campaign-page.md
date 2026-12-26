---
id: SPEC-0648
title: "Run page redesign 2a: the campaign page's identity line, rounds and dataflow drawing"
short_title: "Run page 2a: dataflow drawing"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
tags: [dashboard]
depends_on: [SPEC-0647]
source_idea: IDEA-1605
parent: none
---

## Context

The human approved a redesign of the run page (the campaign drilldown, `#/c/<cid>`) on
2026-12-25. The reference is [`docs/design/run-page-mockup.html`](../design/run-page-mockup.html),
which holds real data of three campaigns. Open it in a browser before implementing and match its
layout. Part 1 ([SPEC-0647](./0647-run-page-redesign-1-3-one-line-dashboard-header.md)) shipped
the one-line header and the structured data (`doc.facts`, full finding texts). Part 2 is the new
page and is delivered in three steps; this is the first, **2a**. Part 3 designs the detail pane.

Today the drilldown is about 3,500 px tall and tells the same story in several blocks. Its flow
graph does not show who reviewed, what each reviewer found, or why a round was sent back. The
human rejected a redesign without a dataflow drawing.

## Goals / Non-goals

**Goals**
- One identity line that replaces the campaign state rows and the time bar.
- A dataflow drawing per round that replaces the old flow block.
- The drilldown stays fully usable: everything not replaced here keeps working below the drawing.

**Non-goals (later steps of part 2, each needing its own spec)**
- **2b** (depends on 2a): the time chart (a row per stage, bars in real time, round bands, red
  timeouts, hatched parked time, decision diamonds, no event text); the findings pane (groups:
  still open, raised, waived, fixed, raised while building or closing, from the spec review; a
  column per round) replacing the findings card; the SPEC-0629 decision card taking the chart's
  place for a parked campaign, with the chart one click away.
- **2c** (depends on 2b): the fixed one-screen grid with no page scroll at 1280x680 and up; hover
  and focus previews, opened items in the pane, Escape and highlighting; live output and the
  `All events` link; refresh preservation for the pane; the phone layout with 44 px targets
  throughout; removal of the current-run, timeline and runs cards. Part 3 comes after 2c.
- The median "slower than typical", repeat and per-node cost marks of the old graph are not
  drawn; 2c shows a stage's figures with the opened stage.
- Changes to the server API, the ledger, queue behaviour or the CSP.
- Changes to the home, roadmap and "Across all campaigns" views.

## Decision

The drilldown gets one identity line and a new full-width flow drawing with round buttons. A new
script, `static/runpage.js`, holds a pure page model and the SVG drawing; `app.js` keeps loading,
refresh and selection. The page is built only from what the campaign endpoint already sends. The
old flow block and time bar are removed; the other cards stay below.

The mockup is the reference for the identity line and the drawing. Where this spec and the mockup
differ, this spec wins.

## Design

Paths are under `src/nightwright/agentic/dashboard/`.

### 1. Files

- `static/runpage.js` (new): `runModel(doc, round)` returns plain data (rounds, identity line,
  flow boxes, lines, labels and marks) with no DOM access; `drawFlow` builds SVG with a
  passed-in `document`, as `flow.js` does. It loads before `app.js`, is added to the asset table
  in `assets.py` and is packaged.
- No `style` attributes or inline styles (CSP): classes, SVG presentation attributes and CSSOM.
- Colours are the existing `app.css` tokens (`--c-ok`, `--c-wait`, `--c-fail`, `--c-time-*`,
  `--grey`, `--line`, …), directly or through `color-mix`. No new colour literal.

### 2. Page order

Top to bottom: identity line; the decision card or park block when parked (unchanged); the
findings card when parked (unchanged); the flow panel; then the current-run, timeline and runs
cards (unchanged). The state card's title, state row and cost bar move into the identity line;
an action's result message stays where the card is.

### 3. Identity line

Campaign label, title (ellipsized), state, total time (`flow.time.wall_s`) and the cost gauge
(`cost_usd` of `cap_usd`, with the typical-cost tick from `flow_medians`, as `costBar` does
today), with the amounts as text. The total time and the gauge are buttons: hover shows, and
activating them toggles below the line, the time per stage (parked time included) or the cost,
cap and typical cost. The "updated HH:MM" and failed-reload text moves onto this line. At 820 px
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
  `MERGED`. The panel is `clamp(292px, 43vh, 400px)` high. The drawing is at least 1200 px wide;
  a narrower panel scrolls it sideways and the page does not. Round buttons are at least 44 px
  high at 820 px and below.
- Box texts follow the mockup. A gate event belongs to the visit its `ts` falls in: those in
  `gate` visits make the Gates box, those in `close` visits the Closing box. A step the round has
  not reached is dimmed with `not yet`.
- Reviewer boxes are the review's `reviewers[]` (score, verdict, running). A round without a
  review shows one box, `not reached`.
- Packet shows criteria covered of total; Collator shows findings raised and kept.
- The line from each reviewer to the Collator has width `clamp(1.5, 3.2 × n, 26)` px, where `n` is
  that reviewer's `findings` count (null counts as 0).
- Marks: each finding in `flow.findings` with `node: "reviewers"`, the round in `loops` and the
  persona in `personas` is a mark in that reviewer's box: red square for `must_fix`, `major`,
  `blocker` or `critical`; grey dot for `nit`; amber ring otherwise. When they do not fit, the
  last slot reads `+N` and opens the reviewer, which lists all of them.
- **Sent back.** A round followed by another has a red line returning to Implement with a visible
  label. The label depends on what sent the round back; the first rule that applies:
  1. A review with `passed: true`, or a round with a `close` visit (it was sent back later, by
     the final checks in closing): the line starts at Closing and reads `final checks failed`.
  2. A review with `passed` not true: `N findings back · scored S, needs P`, from the review.
     `N` counts the findings with `node` `reviewers`, `collator` or `review_triage`, the round in
     `loops` and status not `waived`. The score part is omitted when `score` or `pass_score` is
     null, and `all reviewers passed` is added when `failed_on_score`.
  3. No review: the line starts at Gates and reads `gates failed`, or `sent back` when no gate
     check of the round failed.
- A review with `passed: false` in a round that has a `close` visit labels the line into Closing
  `scored S, needs P · let through`.
- **Optional boxes**, each drawn only in rounds where a run of it exists (`visits[].runs` mapped
  through `flow.run_nodes`): Spec review (below Spec, round 1), Gate triage (below Gates), Review
  triage (after the Collator, with the number waived among findings whose highest loop is the
  round) and Divergence (beside Review triage). A round where one did not run has no box, no
  placeholder and no line for it. This differs from the mockup.
- A running campaign (not terminal, not parked) marks the box of `flow.current_leaf` in the
  newest round.

### 6. Selecting a box or a mark

- Boxes and marks are focusable, have an accessible name and an SVG `<title>`, and are activated
  by click, tap or Enter/Space.
- Activating a box selects its flow node (`dv.node`), so the timeline and runs cards filter to it
  as they do today, with their `show all` button. Activating it again clears the selection.
- Below the drawing: a selected reviewer lists its findings of the round (today's `findingRow`);
  a mark selects its reviewer and opens that finding; a selected Packet, Collator or reviewer
  shows today's `loopPanel` for the round's artifacts entry. `flowNotes` stays here.
- A reload of the same campaign keeps the round choice, selection, identity-line toggle, opened
  finding, drawing scroll position and focus (stable `data-k` keys). A resize redraws.

### 7. Failures and removal

- An errored or missing `facts`, `flow` or `artifacts` section says `not available` where it is
  needed (the drawing without `facts` or `flow`; Packet, Collator and `loopPanel` without
  `artifacts`) and leaves the rest of the page working.
- Remove: the time bar and list (`renderDrillTime`, `parkedNote`), the old flow block
  (`renderDrillFlow`, `loopBar`, `scrollToMark`, and `edgeLabels`, `repeatMarks`, `costMarks`,
  `statusMarks` where they have no other caller), and their markup and CSS. Nothing used by the
  home, roadmap or "Across all campaigns" views is removed (`flow.js`, `costBar`, `timeShares`,
  `flowScroll`, their CSS and the legend). Update `selftest()` to the new elements.

### As shipped (2026-12-25)

Points the Design left open or that differ from it:

- **Review findings** are those with `node` `reviewers`, `collator` or `review_triage`, for the marks
  as for the sent-back count, because a finding's node follows its last event.
- **A round exists** once a visit with its number has phase `implement`, `gate`, `review` or `close`.
- **Time per stage** sums `facts.visits[]` for Spec, Implement, Gates, Review and Closing, then
  Waiting, Queued and Parked when non-zero; parked time is marked as not in the total.
- Ledger gaps (`flow.gaps`, `artifacts.gaps`) are stated under the identity line.
- A reviewer is running when the run with its `run_id` (in `runs` or `older_runs`) is `running`;
  with the current leaf `reviewers`, every running reviewer is marked.
- The review triage box is titled **Triage**, as in the mockup; its accessible name is
  "Review triage". The drawing's lines have no hover text.
- The time bar's `.seg-*` and `.time-*` styles were removed; the legend swatches stay. The options
  of `flow.js` for repeat, cost, status and edge labels now have no caller and were left in place.
- The let-through label sits just below the line into Closing, joined to it by a short leader.
- A timed-out implementer is read from the run's `timed_out` flag; a run's `status` does not say it.
- The Gate triage box shows the triager's own disposition, and `asked for a fix` only for `fix`.
- `+N` opens its reviewer and never closes it.

## Alternatives considered

- **A version without the dataflow drawing** — rejected by the human.
- **Extending `flow.js`'s generic graph** — it lays out one aggregate graph; per-round reviewer
  boxes, marks and weighted lines would complicate the aggregate view that shares it.
- **Building the page model in Python** — the endpoint already has the data, and round selection
  must not need a request.
- **The mockup's dimmed "not needed" boxes** — the idea says to draw those steps only where they
  ran.
- **One spec for all of part 2** — too large for one campaign.

## Acceptance criteria

- [x] AC1: One identity line shows label, title, state, total time and the cost gauge with the
      typical-cost tick; time per stage and the cost figures are available by hover and by
      activating them.
- [x] AC2: The flow shows Spec, Implement, Gates, the Review frame (Packet, reviewers, Collator)
      and Closing or Merged; line width grows with each reviewer's findings count; a running
      campaign marks its current box; at 390 px the drawing swipes inside its panel and the page
      does not scroll sideways.
- [x] AC3: Each review finding of the shown round is a mark of the right kind in its reviewer's
      box, or counted in `+N`.
- [x] AC4: Round buttons redraw the flow; the newest is the default; a new round is followed
      unless an older one was picked; a spec-only campaign has no buttons.
- [x] AC5: A round sent back after a review that did not pass shows the red line with the count,
      score and pass mark, including "all reviewers passed" when `failed_on_score`; a round that
      passed review (or was let through) and was sent back from closing reads
      `final checks failed`; one sent back by gates says so; a let-through review says so.
- [x] AC6: Spec review, Gate triage, Review triage and Divergence are drawn only in rounds where
      they ran.
- [x] AC7: Boxes and marks open by click, tap and Enter, showing the content of section 6 and
      filtering the timeline and runs; nothing is available only by hover; a reload keeps the
      round, selection, scroll position and focus.
- [x] AC8: The old flow block and time bar are gone; the parked card and its actions, findings
      card, current run, timeline and runs, and the home, roadmap and "Across all campaigns"
      views work as before.
- [x] AC9: Colours come from existing tokens in both themes, the CSP is unchanged and the page
      raises no CSP violation.
- [x] AC10: A failing or missing section of the campaign document leaves the rest of the page
      working.

## Test plan

- **Automated tests** (no new `tests/test_*.py` module, so no new tier marker):
  - `tests/js/runpage.test.js` (new), run by `tests/test_dashboard_page_logic.py` (added to its
    node test list, with `runpage.js`): the model for one round, four rounds, spec only, running,
    parked, merged and more than 20 findings; round defaulting and following; line widths; mark
    kinds and `+N`; the sent-back labels (failed review, score failure, passed review then sent
    back from closing reads `final checks failed`, the same for a let-through review, gates, no
    failed check) and let through; optional boxes only where run; missing or errored `facts`,
    `flow` and `artifacts` (AC2–AC6, AC10).
  - `tests/js/page_logic.test.js`, `parked.test.js`, `answer.test.js`, `browser_drive.js`: move
    drilldown assertions to the new elements; add activation by click and Enter, the timeline and
    runs filter, the identity-line toggles, and a reload that keeps round, selection, scroll and
    focus (AC1, AC7, AC8). Drop tests of removed functions.
  - `tests/test_dashboard_layout.py`: at 1280 px no sideways overflow; at 390 px (inside a frame,
    as the module does today) no page overflow, a scrollable flow and 44 px round buttons (AC2).
  - `tests/test_dashboard_assets.py`, `test_dashboard_tokens.py`, `test_dashboard_packaging.py`:
    `runpage.js` is served and packaged, no `style=` or new colour literal, CSP unchanged, old
    drilldown ids absent (AC8, AC9).
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** serve the dashboard from the worktree on seeded data and, in a real
  browser at 1440x900, 1280x680 and 390x844, in light and dark, check the identity line and
  drawing for: one round, four rounds, spec only so far, running, parked, merged, and more than
  20 findings, against the mockup. Exercise hover, Tab, Enter and tap; check the console for CSP
  errors; open home and "Across all campaigns". Record the result here. Required in full if the
  layout tests skip for lack of Chromium.
- **Regression guard:** the existing dashboard tests (aggregate, campaign endpoint, roadmap,
  parked actions, theme) pass; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-25)

- `uv run pytest -q -n 4` on the dashboard modules (`test_dashboard_{page_logic,assets,tokens,
  packaging,layout,parked,answer_page,page,campaign,flow_aggregate,roadmap,roadmap_actions,theme}.py`):
  203 passed, 1 skipped (the manual stub hold). The layout tests ran in headless Chromium; the page
  logic run includes `tests/js/runpage.test.js`. `python3 tools/test_tiers.py --check` exits 0.
- The affected tests were left to gating.
- Manual, headless Chromium with the shipped `CSP` header, seeded and hand-made campaign documents:
  screenshots of four rounds (1440x900 light; round 1 at 1280x680 dark; round 2), spec only, more
  than 20 findings (1280x680), running (390x844), parked (1440x900, 1280x680, 390x844); one round
  and merged were loaded too. Tab reaches the identity line, round buttons and boxes; Enter opens a
  box; the total time carries its hover text; tap opens a box and the cost. Home and "Across all
  campaigns" rendered. No CSP violation or page exception; the only console errors were 404s of
  endpoints the stand-in server does not serve. Not every scenario was viewed at every size and
  theme.

After the review (loop 1): `node --test tests/js/runpage.test.js` (20 passed) and `uv run pytest -q
-n 4` on `test_dashboard_{page_logic,assets,layout,tokens,parked}.py` (136 passed). Added: what
`drawFlow` emits (line widths, current, not-reached and mark classes, the red line, the let-through
label), `+N`, resize, the identity gauge and errored sections. The moved let-through label was
checked in a headless Chromium screenshot at drawing heights 360 and 292.

## Rollout / migration

No data migration and no API change. Restarting the dashboard service picks up the new page.
Older campaigns lacking artifacts or events show `not recorded` in the affected boxes.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None.
