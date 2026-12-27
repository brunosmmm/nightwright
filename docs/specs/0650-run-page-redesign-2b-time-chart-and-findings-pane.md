---
id: SPEC-0650
title: "Run page redesign 2b: the time chart and the findings pane"
short_title: "Run page 2b: time chart, findings pane"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
tags: [dashboard]
depends_on: [SPEC-0648, SPEC-0629]
source_idea: IDEA-1628
parent: none
---

## Context

This is step 2b of the run page redesign (the campaign drilldown, `#/c/<cid>`) the human approved
on 2026-12-25. The reference is [`docs/design/run-page-mockup.html`](../design/run-page-mockup.html);
open it in a browser before implementing and match it.
[SPEC-0648](./0648-run-page-redesign-2-3-one-screen-campaign-page.md) (2a) shipped the identity line
and the dataflow drawing. Below the drawing the page still has a timeline of event text, a findings
card that appears only while parked, and selected items listed under the drawing.

A final correction from the human to the source request takes precedence over SPEC-0648. Two points
of it are not met today: the drawing's line widths come from
`facts.rounds[].reviewers[].findings`, which leaves out findings a reviewer repeats from an earlier
round; and the campaign endpoint sends no waiver reason.

This spec amends SPEC-0648 (line widths, the waived count, where an opened item is shown, the
findings and timeline cards) without superseding it. It also takes over from SPEC-0648's "2c" list
the previews, opened items in the pane, Escape, highlighting and the `All events` link, because the
two panels need them.

## Goals / Non-goals

**Goals**
- A time chart that replaces the timeline and is not a text log.
- A findings pane for every campaign, showing in which rounds each finding was there.
- A parked campaign's decision card in the chart's place.
- Findings counted per round correctly, in the drawing and in the pane.

**Non-goals**
- The fixed one-screen grid with no page scroll, live output in the pane, removal of the current-run
  and runs cards, and 44 px targets for every control on phones (step 2c).
- A designed detail view. An opened item uses plain rendering (IDEA-1606 designs it).
- A "Last events" list or any other event text in the chart. The human rejected it.
- Changes to the ledger, queue behaviour, the CSP, or the home, roadmap and "Across all campaigns"
  views. The only API change is the two added finding fields.

## Decision

Below the flow drawing the campaign page gets two panels side by side: a time chart on the left (the
SPEC-0629 decision card while parked) and a findings pane on the right. The pane is the one place
where anything opened is shown. The timeline card moves behind a quiet `All events` link, the
findings card and the block under the drawing are removed, and the campaign endpoint adds each
waived finding's reason. Every per-round count comes from `flow.findings[].loops`.

The mockup is the reference. Where this spec and the mockup differ, this spec wins.

## Design

Paths are under `src/nightwright/agentic/`.

### 1. Files

- `dashboard/static/runpanels.js` (new): `chartModel(doc)` and `paneModel(doc)` return plain data
  with no DOM access; `drawChart` builds SVG with a passed-in `document`. It loads after
  `runpage.js` and before `app.js`, is in the asset table in `dashboard/assets.py` and is packaged.
- `app.js` keeps loading, refresh and selection; `runpage.js` keeps the drawing.
- No `style` attributes or inline styles (CSP). Colours are existing `app.css` tokens, directly or
  through `color-mix`; no new colour literal. The hatch pattern is styled by class.

### 2. Page order

Identity line; flow panel; a row with the **time panel** (left, wider) and the **findings pane**
(right); current-run card; the `All events` link; runs card. From 821 px wide the two panels are
side by side and the pane's height is `clamp(280px, 40vh, 360px)`; at 820 px and below they stack,
chart first, and the pane is at most `70vh` high.

### 3. Time chart

- Rows: Spec, Implement, Gates, Review, Closing. The x axis is linear in real time, from the first
  visit's start to the last visit's end, with clock ticks.
- One bar per `facts.visits[]` entry, at least 4 px wide, with its duration as text when it fits.
  A `parked`, `waiting` or `queue` visit is drawn in the row of the stage visit before it (Spec when
  there is none): parked hatched, waiting and queued faint.
- **Timeout:** a bar is red, and says "timed out" in its accessible name, when one of the visit's
  runs has `timed_out` or a gate event in the visit has a check with result `timeout`.
- The open visit of a running campaign is outlined.
- **Round bands:** one band per round, behind the bars, from the start of its first build visit to
  the end of its last, labelled `Round N` (the number alone when narrow). The band of the round the
  drawing shows is highlighted; activating a band picks that round.
- **Decisions:** one diamond per `facts.decisions[]` entry at its `ts`, in a row under the stages.
- No event text is drawn in the chart or listed beside it.
- At 820 px and below the chart is at least 900 px wide with rows at least 44 px high, and swipes
  inside its panel.

### 4. Findings pane

- Header `Findings`, the total, and one column per round, numbered; no columns with fewer than two
  rounds. The list scrolls inside the pane.
- A finding is **waived** when `status` is `waived` or `waived_by` is set. The drawing uses the same
  test for its sent-back count and its Triage "N waived".
- Each finding is in exactly one group, the first that matches: **Waived**; **Fixed** (`status`
  `fixed`); **From the spec review** (`node` `spec_review`); **Raised while building or closing**
  (`node` not `reviewers`, `collator` or `review_triage`); **Still open** (`status` `open`);
  **Raised by the review** (the rest).
- Groups are shown in the order Still open, Raised by the review, Waived, Fixed, Raised while
  building or closing, From the spec review, each with its count; empty groups are omitted. Inside a
  group: red severities, then minor and unrated, then nit, otherwise the endpoint's order.
- A row has the severity mark of the drawing, the title (ellipsized) and the round cells: a bar for
  each round in `loops`; a ✓ in the round after the highest one for a fixed finding, when that round
  exists; otherwise empty. The cells have a text equivalent ("in rounds 1, 2").
- While parked, rows whose key is in `handover.last_review` also read `last review`.
- With no findings it says `No findings recorded.`; with `flow` missing or errored,
  `not available`.

### 5. Preview, open, highlight

- Hover or keyboard focus on a bar, diamond, row or mark shows a short preview in one tooltip
  element, placed through CSSOM and kept inside the window: for a bar, stage, round, from and to,
  duration, "timed out" and the personas that ran; for a diamond, time, kind and first line of the
  text; for a finding, title, severity and personas. Nothing is available only in the preview. At
  820 px and below there is no tooltip.
- Click, tap or Enter/Space **opens** the item in the pane, replacing the list, under a
  `← Findings` button. If the pane is not fully in the window, opening scrolls it into view
  (`scrollIntoView({block: "nearest"})`); focus moves to `← Findings`. Escape or that button returns
  to the list, at its earlier scroll position, returns focus to what was opened and scrolls it back
  into view. A live reload scrolls nothing into view.
  - Finding: severity, title, rounds, status, personas, full `detail` and files. A waived one
    starts with who waived it and `waive_reason` in full, or `no reason recorded`.
  - Bar: stage, round, times, duration; the visit's runs (persona, status, duration, cost); gate
    checks in it; for a parked bar, the park reason and detail. Opening a bar of another round also
    picks that round.
  - Decision: time, who, kind, full text.
  - Flow box or mark: a Packet, Collator or reviewer box, or a mark, opens what SPEC-0648 section 6
    lists under the drawing (`loopPanel`, a reviewer's findings, a mark's finding); where there is
    no artifacts entry, the box title, round and the box's lines as drawn.
  - A Spec, Implement, Gates, Closing (or Merged), Spec review, Gate triage, Triage or Divergence
    box opens a plain item: the box title, the round, the box's lines as drawn, and the runs of that
    box in the round (persona, status, duration, cost). Gates also lists the round's gate checks,
    Spec review the findings with `node` `spec_review`, and Triage the waived findings of the round
    (highest of `loops`) with their reasons.
  - A box marked `not yet` or `not reached` opens nothing: the pane and the filter stay as they are.
    Activating any other box still filters the runs card and `All events`, with `show all`;
    activating the selected box again returns to the list and clears the filter. `flowNotes` stays
    under the drawing.
- Hover or focus on a finding's row or mark highlights it in both the drawing (every mark of it, or
  its reviewer's `+N`; with no mark, the box of its `node`) and the list.
- A live reload keeps the opened item, list and item scroll position, focus and an open
  `All events`, with stable `data-k` keys (finding key; visit round, phase and start; decision `ts`
  and `seq`). An opened item that no longer exists returns to the list.

### 6. Parked campaign

- The time panel shows the SPEC-0629 decision card and its actions instead of the chart, open and
  not collapsed. A `Time chart` button swaps to the chart and `Decision` swaps back. The swap hides
  the card without rebuilding it, so typed text stays. A new park shows the card again.
- With `handover` errored, today's park block takes the same place. An action's result message is
  shown in the time panel.
- `renderFindings`, `findingLine`, `splitFindings` and the findings card are removed where they have
  no other caller; the pane takes their place.

### 7. Drawing: findings per round

A reviewer's line width is `clamp(1.5, 3.2 × n, 26)` px where `n` is the number of that reviewer's
marks in the round (`flow.findings` with the round in `loops` and the persona in `personas`,
including those folded into `+N`). `facts.rounds[].reviewers[].findings` is not read for any count.

### 8. All events

A quiet `All events` button, collapsed by default, shows today's timeline (story and raw toggle)
unchanged.

### 9. Endpoint: waiver reasons (additive)

Each `flow.findings[]` item gains `waived_by` (`human`, `triager`, `collator` or null) and
`waive_reason` (string or null). `status` is unchanged. They are matched by
`followups.finding_key`, from the first source that has the finding:

1. `state.human_overrides.waive[]` (`human`, `reason`);
2. ledger `triage` events' `waive[]` with a `key` (`triager`, `reason`; the last one wins), for
   both the review and the gate triager;
3. the review packets' `waived` items, for older campaigns: `evidence` starting `human waiver:` or
   `triager waiver:` gives that origin and the rest as reason; `out of scope:` gives `collator` and
   the whole text. Any other waived item gives nulls.

The reason gets the same text cleaning as a finding's `detail` and is not cut by this code (source 3
is already cut in the packet). `flowread.py` collects sources 1 and 3 and passes them to
`flow.finding_groups`, which reads source 2 from the ledger it already has.

### 10. Failures

A missing or errored `facts`, `flow` or `handover` says `not available` (or shows the park block)
in the panel that needs it and leaves the rest working.

## Alternatives considered

- **A "Last events" list under the chart** — rejected by the human as poor UI.
- **Keeping opened items under the drawing** — two places for detail; the mockup uses the pane.
- **Deleting the timeline outright** — the full event text must stay reachable for debugging.
- **Setting `status: waived` from triage events and overrides** — changes an existing field for
  other readers; added fields keep the API additive.
- **Counting from `facts.rounds[].reviewers[].findings`** — leaves out repeats.

## Acceptance criteria

- [x] AC1: The chart has a row per stage with bars placed and sized in real time, round bands,
      decision diamonds, hatched parked time and red timed-out bars; it shows no event text.
- [x] AC2: The timeline card is gone; `All events` shows its story and raw views, closed by default.
- [x] AC3: The pane shows for every campaign that is running, parked, merged or spec only, with the
      six groups in order, each finding in exactly one, and a column per round (none for one round);
      with more than 20 findings it scrolls inside itself. The old findings card is gone.
- [x] AC4: A waived finding is under Waived and opening it shows the triager's (or human's) reason
      in full; the endpoint sends `waived_by` and `waive_reason` from the three sources in order,
      with no other field changed.
- [x] AC5: Line widths, marks and round cells count every finding present in a round, including a
      round whose findings are all repeats and whose `facts` reviewer counts are 0.
- [x] AC6: Bars, diamonds, rows and marks give a preview on hover and focus. Bars, diamonds, rows,
      marks and boxes open in the pane by click, tap and Enter, each with the content of section 5 (a
      `not yet` or `not reached` box opens nothing); the opened item is visible without the user
      scrolling and has focus on `← Findings`; Escape and `← Findings` return, with focus on what
      was opened; nothing is available only by hover.
- [x] AC7: Hovering or focusing a finding highlights it in the drawing and in the list.
- [x] AC8: A parked campaign shows the decision card and its working actions in the chart's place,
      the chart is one click away, and typed text survives the swap and a reload.
- [x] AC9: A live reload keeps the opened item, scroll positions, focus and an open `All events`.
- [x] AC10: Colours come from existing tokens in both themes, the CSP is unchanged with no
      violation, and at 390 px the page does not scroll sideways.
- [x] AC11: A missing or errored section leaves the rest of the page working.
- [x] AC12: The drawing, current-run and runs cards, and the home, roadmap and "Across all
      campaigns" views work as before.

## Test plan

- **Automated tests** (no new `tests/test_*.py` module, so no new tier marker):
  - `tests/js/runpanels.test.js` (new), added to the node test list of
    `tests/test_dashboard_page_logic.py`: chart and pane models and SVG for one round, four rounds,
    spec only, running, parked, merged and more than 20 findings; bar positions against the time
    scale; parked, waiting and timeout bars (run flag and gate check); bands and diamonds; group
    precedence and order; round cells and ✓; waived by either field; errored sections
    (AC1, AC3, AC11).
  - `tests/js/runpage.test.js`: an all-repeats round with `facts` counts of 0 still gets marks and
    widths from `flow.findings`; waived count and sent-back count use both fields (AC4, AC5).
  - `tests/js/page_logic.test.js`, `parked.test.js`, `answer.test.js`, `browser_drive.js`: move
    assertions from the findings card, timeline card and the block under the drawing; add preview,
    open by click and Enter, opening each kind of box and its content (including a `not yet` box that
    opens nothing and a second activation that returns to the list), focus on open and on return,
    Escape, highlighting, `All events`, the parked swap with typed text,
    and reload preservation (AC2, AC6–AC9, AC12).
  - `tests/test_dashboard_campaign.py` (and the module that covers `flow.finding_groups`): each
    waiver source, their priority, gate and review triage, an old campaign with packets only, no
    reason, and unchanged `status` (AC4).
  - `tests/test_dashboard_layout.py`: panels side by side at 1280 px; at 390 px stacked, no page
    overflow, a scrollable chart and 44 px pane rows; the pane scrolls with more than 20 findings; at
    390x844, tapping a bar and tapping a mark each leave the pane's header inside the window
    (AC3, AC6, AC10).
  - `tests/test_dashboard_assets.py`, `test_dashboard_tokens.py`, `test_dashboard_packaging.py`:
    `runpanels.js` served and packaged, no `style=` or new colour literal, CSP unchanged (AC10).
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** serve the dashboard from the worktree on seeded data
  (`uv run nw serve --dashboard`) and, in a real browser at 1440x900, 1280x680 and 390x844, in light and
  dark, compare with the mockup for: one round, four rounds, spec only, running, parked, merged and
  more than 20 findings. Exercise hover, Tab, Enter, Escape and tap; check the console for CSP
  errors; open home and "Across all campaigns". Record the result, and any combination not viewed,
  here.
- **Regression guard:** the existing dashboard and flow tests pass; `python3 tools/spec_lint.py`
  exits 0.

### Test record (2026-12-25)

- Node: `page_logic.test.js` 106 passed; `runpanels.test.js`, `runpage.test.js`, `parked.test.js`,
  `answer.test.js` and `live.test.js` passed.
- pytest: `test_dashboard_campaign.py`, `test_dashboard_assets.py`, `test_dashboard_tokens.py`,
  `test_dashboard_packaging.py`, `test_dashboard_layout.py` (headless Chromium, not skipped),
  `test_dashboard_page_logic.py`, `test_dashboard_parked.py`, `test_dashboard_answer_page.py`,
  `test_flow.py` and `test_flow_node_metrics.py` passed.
  `tools/test_tiers.py --check` and `spec_lint` exit 0. The affected tests are left to gating.
- Manual, headless Chromium against the dashboard server from this worktree on seeded data, at
  1440x900 light, 1280x680 dark and 390x844 light: a running campaign with three rounds, two
  one-round campaigns, and a parked one with 24 findings. Opened a row, a bar and a box, Escape
  back; hovered a bar, Tab, Enter, Escape; opened home and "Across all campaigns". No console or
  CSP error and no sideways page scroll. Screenshots compared with the mockup.
- Not viewed in a browser: spec only, merged, four rounds (the node model tests cover them); the
  other theme at each size. Not exercised by hand: a touch device (tap is a dispatched click).

After the first review: `page_logic.test.js` 109 passed, the other five node files 82 passed, and
`test_dashboard_campaign.py`, `test_dashboard_assets.py`, `test_dashboard_tokens.py`,
`test_dashboard_layout.py` and `test_dashboard_parked.py` passed. The browser pass above was not
repeated.

### As shipped (2026-12-25)

- The chart is as high as the pane less the time panel's heading (at least 300 px at 820 px and
  below, so that a row is 44 px).
- A gate event belongs to one visit (a gate or closing one first), so a boundary second does not
  mark two bars.
- The pane has a column for every build round and every round a finding names.
- Marks have no native `<title>` any more: the preview replaces it.
- An open item is redrawn only when its words change.
- The decision card's two columns are a wrapping flex row, so they stack in a narrow panel.
- A waiver reason has control characters removed in `flow.py`.
- A human override's `id` is positional (`correctness#0`), so its title and files give the finding
  key.
- A reviewer finding with no mark highlights the boxes of its personas, or every reviewer box when
  none of those is drawn: the node `reviewers` has one box per persona.
- Escape from a form field is left to the field. A box whose open item is of another round opens the
  shown round's item instead of clearing.
- Rebased onto SPEC-0649, which wins where the two differ. A reviewer's line width follows the
  artifacts `findings` count and uses the number of marks only without one (not section 7's marks
  alone). A step that did not run still shows its explanation line under the drawing; one reading
  `not yet` also filters the runs and `All events`, and leaves the pane as it is.

## Rollout / migration

No data migration. Restarting the dashboard service picks up the page and the two fields. Older
campaigns take waiver reasons from their packets or show `no reason recorded`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None.
