---
id: SPEC-0662
title: "Run page redesign 2c-2: one-screen grid, no page scroll, plain identity line"
short_title: "Run page: one screen, no page scroll"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
source_idea: IDEA-1647
depends_on: [SPEC-0658]
tags: [dashboard]
parent: none
---

## Context

The campaign page (`#/c/<cid>`) has the dataflow drawing
([SPEC-0648](./0648-run-page-redesign-2-3-one-screen-campaign-page.md),
[SPEC-0649](./0649-run-page-dataflow-drawing-corrections-line-widths.md)), the time chart and
findings pane ([SPEC-0650](./0650-run-page-redesign-2b-time-chart-and-findings-pane.md)) and,
since [SPEC-0658](./0658-run-page-redesign-2c-one-screen-layout-without.md), one pane for
everything that is opened. It still scrolls as a page: the drawing and the chart take their size
from the window, the identity line sits in its own card under a separate back link, and the legend
is a row below the panels.

The human's main request for this page is that it fits one laptop screen with no page scroll. This
is step 2c-2, the second half of the split of SPEC-0658. The reference is
`docs/design/run-page-mockup.html`: open it in a browser first and match it.

## Goals / Non-goals

**Goals**
- No page scroll on the campaign page at 1280x680 and up.
- One bare identity line, with the "all campaigns" link in it.
- A parked campaign fits the same screen without saying the title and cost gauge twice.
- Phones get one column with 44 px tap targets and no sideways page overflow.
- The listed details look as in the mockup.

**Non-goals**
- What an opened item looks like (IDEA-1606 designs it in parallel). Items keep their SPEC-0658
  content and styling.
- Changes to the home, roadmap or "Across all campaigns" views, the API, the ledger, queue
  behaviour or the CSP.
- A layout without page scroll below 821 px width or below 620 px height.

## Decision

From 821 px width the campaign page is a fixed grid as high as the window: header, identity line,
the flow across the full width, then the time chart (bottom left) and the findings pane (bottom
right). Panels scroll inside themselves, and the drawing and the chart size to their panels. The
identity line is one plain line, the legend row gives way to a `Legend` button, the parked card
loses what the identity line already says, and phones get one column with 44 px targets.

Where this spec differs from the mockup, SPEC-0648, SPEC-0649, SPEC-0650 or SPEC-0658 on the
campaign page, this spec wins. This includes the legend on every view (`#legend`): the campaign
page has its own.

## Design

Paths are under `src/nightwright/agentic/dashboard/static/`.

### 1. Grid

- While a campaign is shown, `body` has the class `is-run`; leaving the view removes it. All new
  layout and style rules are scoped to it.
- At 821 px width and up, the page is `max(100dvh, 620px)` high (with a `100vh` fallback) and is a
  column of the header (`#topbar`), the identity line and the body. The body is a grid with columns
  `minmax(0,1fr) clamp(360px,39vw,620px)` and rows `clamp(292px,43vh,400px) minmax(0,1fr)`, so the
  flow panel is about 385 px high in a 900 px window. The flow panel spans both columns. Panel gaps
  are 10 px. Every panel has `min-height: 0` and `min-width: 0`.
- The flow panel is a header row (`Flow`, the round buttons, `Legend`, `Notes`, the hint of
  section 6) and the drawing, which takes the rest.
- `drawFlow` gets the drawing host's real size, not a height derived from the window. For up to 3
  reviewers it lays out any height from 250 px with every box and label inside the view and none
  overlapping, the side steps and the send-back and re-gate lines included. Each further reviewer
  adds 48 px to the smallest height; a drawing taller than its host scrolls inside the panel. Below
  its 1200 px minimum width the drawing swipes inside its panel.
- From 821 px the flow panel has no vertical padding around its header row and drawing, and its
  header row is at most 40 px high, so at 1280x680 the drawing host is at least 250 px. The drawing
  is never laid out below the smallest height (250 px, plus 48 px per reviewer beyond 3): in a
  shorter host, for example one that loses height to the horizontal scrollbar below 1200 px or to a
  wrapped header row, it keeps that height and scrolls vertically inside the panel.
- The time panel's chart takes the panel's remaining height. Below 170 px it keeps 170 px and
  scrolls inside the panel.
- The pane loses its `clamp(280px,40vh,360px)` height and fills its grid cell; its list or item
  scrolls.
- A header banner may make the header higher; the bottom row gives up that height.
- A window resize, and any render that finds a host's size changed, redraws the drawing and the
  chart, keeping their scroll positions and focus.

### 2. Identity line

- One bare line about 40 px high, with no card around it: `←`, the campaign id, the title (large,
  17 px), the state, the total time, the cost with its gauge, the `ledger incomplete` button when
  there are gaps, and the "updated HH:MM" or failed-reload text.
- `←` is the "all campaigns" link, with that accessible name. The separate back-link row is gone.
- The state is plain text in sentence case with no loop number: underscores become spaces and only
  the first letter is a capital (`Merged`, `Handed off`, `Parked`).
- Time and cost stay buttons that open their SPEC-0658 pane items, but look like plain text: no
  border or background, apart from the focus outline.
- When the line is short of room, the title and then the "updated" text are ellipsized; the title's
  full text is on hover and in its accessible name. State, time and cost are never clipped.
- On a computer (821 px and up) the line's controls are about 28 px high.

### 3. Legend

`#legend` is hidden while `is-run`. The flow header's `Legend` button opens a pane item that
explains the marks of this page: the three severity marks, the round buttons' `✓` and `↩`, line
thickness, blue and grey lines, faint dashed steps, the red send-back and re-gate lines, timed-out
and parked bars, and decision diamonds. It follows SPEC-0658's **Replace** rule: it replaces the
stack, and activating it again clears it. A live reload keeps it open.

### 4. Parked campaign

The decision card takes the time chart's place, as in SPEC-0650, and scrolls inside that panel;
the `Time chart` and `Decision` buttons stay. The card no longer has the campaign title
(`p.park-title`) or the cost gauge (`costBar`): the identity line has both. It starts with the park
cause. Everything else in the card stays, including the estimated-cost sentence and the forms. The
`Cost` pane item keeps its gauge.

### 5. Phones (820 px and below)

- One column, the page scrolls: identity line (may wrap, title on its own row), flow, chart or
  decision card, pane (at most `70vh`). The drawing and the chart swipe inside their panels; the
  page never scrolls sideways.
- Heights do not come from the content's host. The drawing is 340 px high (with more than 3
  reviewers, 48 px more for each further one). The chart is as high as its stage rows at 44 px each
  plus the decision row (44 px) and the axis, and keeps its 900 px minimum width. The decision card
  is as high as its content.
- Every control in `#drill` is at least 44 px high and wide, and flow boxes (side steps included)
  are at least 44 px high. The 44 px rule and its test cover `#drill` (identity line, panels, pane
  and decision card, including the `summary` elements; a radio's target is its label). The shared
  header `#topbar` is not part of it and is not changed.
- Marks, `+N`, bars, diamonds and round bands are closer together than that, so they are not
  targets of their own (no `tabindex`, no pointer events):
  - a reviewer box opens the reviewer item, whose finding rows are targets;
  - a chart stage row (44 px high, full chart width) is a button that opens a stage-row item
    listing that stage's visits, and the decision row one listing the decisions, each entry a 44 px
    button that pushes the SPEC-0650 bar or decision item on top. The row follows the **Replace**
    rule;
  - rounds are picked with the round buttons.
- Crossing 820 px in either direction redraws the drawing and the chart with the other rules.

### 6. Parity with the mockup

- On a computer the round buttons, `Legend`, `Notes` and the `Time chart`/`Decision` button are
  about 28 px high. A round button shows its sign first (`✓ 3`, `↩ 2`); its accessible name does
  not change.
- Wherever the campaign page shows a reviewer's name (drawing, pane items and rows, previews), it
  reads `Conformance`, `Tests` or `Adversarial` for `conformance_reviewer`, `test_reviewer` and
  `adversarial_reviewer`. Another persona shows with spaces for underscores and a first capital.
  Data keys and run ids do not change.
- The flow header has the muted hint `line width is the number of findings passed on`, ellipsized
  when short of room and hidden on phones.
- A line is blue (`--c-time-4`) when the step it leads to (for a side-step stem, the side step) is
  not drawn faint dashed in the shown round, and grey (`--grey`) otherwise. The Collator to Triage
  line is the exception: it is blue whenever the Collator kept at least one finding, whether or not
  Triage ran (with none kept it follows the general rule). The send-back and re-gate lines stay
  red.
- The line from Collator to Triage is as thick as the number of findings the Collator kept, by the
  same `lineWidth` as the reviewers' lines (1.5 px when none or no collation).
- The panel titles `Flow`, `Time` and `Findings` are in sentence case, not upper-cased by CSS.

Colours come from the existing `app.css` tokens, with no new colour literal and no `style`
attribute; the CSP is unchanged. Code and CSS that the home page, the roadmap or "Across all
campaigns" use stay as they are.

## Alternatives considered

- **Scale the whole page to the window** — text becomes unreadable at 1280x680.
- **`height: 100dvh` with no floor** — a short window would clip the bottom panels with no way to
  reach them.
- **44 px hit areas around each mark and bar on phones** — neighbours overlap, so a tap opens the
  wrong one.
- **Hide the legend on every view** — the other views use marks it explains and have no pane.

## Acceptance criteria

- [x] At 1280x680 and 1440x900 the document's scroll height equals the window height and nothing
  overflows sideways, for a campaign with four rounds, a running one, a parked one and one with
  more than 20 findings, also with a long item open.
- [x] From 821 px the header, identity line, full-width flow, chart bottom left and pane bottom
  right are in that order with 10 px gaps, and long content scrolls inside its panel. At 1280x500
  the page is 620 px high, scrolls, and nothing is clipped.
- [x] At 1280x680 with 3 reviewers every label of the drawing is inside its box or chip and no
  boxes overlap; the drawing and the chart are sized to their panels, also after a window resize.
  At 821x680 the drawing keeps at least its smallest height and nothing of it is clipped.
- [x] The identity line is one line of about 40 px at 1280 px, with the "all campaigns" link in it,
  no card, a large title, and state, time and cost as plain text with the gauge; a merged campaign
  reads `Merged` with no loop number.
- [x] The campaign page shows no `#legend`; `Legend` opens the page's marks in the pane. The home,
  roadmap and "Across all campaigns" views still show `#legend` and look as before.
- [x] A parked campaign shows the decision card in the chart's place, with its actions, and the
  card has neither the campaign title nor a cost gauge.
- [x] At 390x844: one column, the drawing swipes inside its panel, no sideways page overflow, every
  target in `#drill` (identity line, panels, pane and decision card, including the `summary`
  elements; a radio's target is its label) is at least 44 px high and wide, and marks, `+N`, bars
  and diamonds are not targets. The shared header `#topbar` is not covered and is not changed.
- [x] At 390x844 every finding, bar visit and decision is still reachable: through its reviewer
  item, or through its chart row's item.
- [x] On a computer the round buttons are about 28 px high with the sign first, the three reviewers
  read `Conformance`, `Tests` and `Adversarial`, the line-width hint is shown, and the panel titles
  are in sentence case.
- [x] Lines to steps not drawn faint dashed are blue and the others grey; the Collator to Triage
  line is blue whenever findings were kept, also when Triage was not needed, and its width follows
  the findings kept.

## Test plan

No new test module: the existing ones are extended and keep their speed-tier markers
(`tests/test_dashboard_layout.py` is `pytestmark = pytest.mark.fast`).
`python3 tools/test_tiers.py --check` exits 0.

**Automated tests**

- `tests/test_dashboard_layout.py`, headless Chromium with the page in an iframe of exact size:
  - parametrized over 1280x680 and 1440x900 and over four campaigns (four rounds, running, parked,
    25 findings): `scrollHeight` equals the frame height, `scrollWidth` does not exceed its width,
    the panels are placed as above with 10 px gaps, the flow panel at 1440x900 is 375 to 395 px
    high, the identity line is 36 to 44 px high, round buttons are 26 to 30 px high, the titles'
    computed `text-transform` is `none`, and the 25-finding list scrolls inside the pane; at
    1280x680 the drawing host is at least 250 px high;
  - the same four with `All events` open: still no page scroll;
  - 821x680: the same no-scroll assertions, the drawing swipes inside its panel and is at least
    250 px high, and the send-back line's label is reachable by scrolling the drawing host, with
    nothing clipped;
  - 1280x500: `scrollHeight` is 620, both bottom panels end within it, and none is clipped by an
    `overflow: hidden` ancestor;
  - 390x844: one column, no sideways overflow, the drawing 340 px high and swiping in its panel,
    every target in `#drill` (identity line, panels, pane and decision card, including the
    `summary` elements; a radio's target is its label) at least 44x44, with `#topbar` not covered,
    and no mark, `+N`, bar or diamond focusable or taking pointer events;
  - a resize of the frame from 1280x680 to 1440x900 and across 820 px redraws the drawing and the
    chart to their hosts' sizes;
  - the drawing label and overlap checks at the 1280x680 drawing height with 3 reviewers, and with
    5 reviewers (taller, scrolls in its panel);
  - `#legend` is not displayed on the campaign page and is displayed on the home view;
  - the existing campaign-page tests updated where they assert 44 px controls at 1280 px or the
    pane's clamp height; the home, roadmap and aggregate tests unchanged.
- `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): `is-run` set and
  removed with the view; the identity line's state text for `MERGED`, `HANDED_OFF` and a parked
  campaign with a loop number; the `Legend` item replacing the stack, clearing on a second press
  and surviving a reload; the parked card without title and gauge, with its actions and typed text
  kept; on a narrow window the stage-row and decision-row items and their pushed entries; round
  button text with the sign first; reviewer names; line classes for carried and not carried; the
  Collator to Triage width for several findings kept and for none; findings kept with Triage not
  needed gives a blue Collator to Triage line of the kept width.
- `tests/test_dashboard_assets.py`: the existing CSP and colour checks pass; the back link is inside
  the identity line.

The layout tests skip without a Chromium. They must be seen to run, not skip, before `done`: set
`NW_CHROMIUM` if it is not found.

**Manual verification**

Open `docs/design/run-page-mockup.html`, then `uv run nw dashboard` against real campaigns. Take
screenshots of the SPEC-0643 campaign page at 1440x900 and 1280x680, in light and dark, compare
them with the mockup on SPEC-0643 before finishing, and fix or record each difference in the parts
this spec covers. Also view at 390x844, and view a running campaign, a parked one (use the card,
swap to the chart) and one with more than 20 findings. Expected: no page scroll at the two laptop
sizes, the layout of the mockup, and no console or CSP errors. Note the results in this spec.

**Regression guard**

The affected tests pass at the queue's close gate; the home, roadmap and aggregate tests pass
without edits.

### Test record (2026-12-25)

- `uv run pytest -q` on `tests/test_dashboard_{layout,assets,page_logic,parked,page,live,answer_page,flow_aggregate,theme}.py`:
  164 passed, 1 skipped, before the last one-line CSS change (the hint left-aligned); the layout and
  asset files were run again after it. The layout tests ran in a headless Chromium, none skipped.
- `python3 tools/test_tiers.py --check` exits 0. The affected-test selection is left to gating.
- Manual, real campaigns: SPEC-0643 at 1440x900 and 1280x680 in light and dark beside the mockup;
  a running campaign, a parked one with 27 findings (also swapped to the chart with `Legend` open)
  and a phone width of 390. No page scroll at the laptop sizes. The page served by this worktree's
  server on loopback logged no console or CSP error.

### As shipped (2026-12-25)

- Below 290 px the drawing is laid out compact (main boxes 84 px, side steps 36 px, the main row
  moved up) so that the send-back and re-gate lines fit at 250 px. From 290 px it is as before.
- Drawing and chart sizes are whole pixels, so they can be one pixel less than their host.
- The persona naming rule also covers run rows and the live-output heading (`Implementer`).
- On a phone, pushing a visit from a row item does not change the round shown.
- On a phone the title is on its own row and still ellipsized, with the full text on hover.
- Differences from the mockup, kept: the `Round` label before the round buttons and the cost text
  `$x of $y` before its gauge (both SPEC-0648); no hint in the time panel's header (not in this
  spec); item and box texts (SPEC-0648, SPEC-0658); line colours follow section 6 (the mockup has
  Triage to Merged grey).
- Rebased onto SPEC-0657 and SPEC-0661. The home page no longer shows `#legend` (SPEC-0661), so
  only the roadmap and "Across all campaigns" views keep it. The reviewer naming rule also covers
  SPEC-0657's opened items (`runitems.js`), whose focusable tiles and criteria are 44 px on phones.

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
