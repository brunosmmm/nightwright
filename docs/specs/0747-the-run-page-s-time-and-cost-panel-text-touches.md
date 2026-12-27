---
id: SPEC-0747
title: The run page's time and cost panel text touches the panel edge
short_title: "Run page panel padding and row columns"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1803
parent: none
kind: feature
---

## Context

On the run page (`#/c/<campaign>`), the pane draws an opened item in one of two ways
(`renderPane`, `src/nightwright/agentic/dashboard/static/app.js`):

- A designed item (finding, box, bar, decision) is drawn by `runitems.js` with a
  `.pane-head.item-head` head and a `.pane-scroll.item-body` body. On the run page both have 12px
  side padding (`app.css`, `body.is-run .item-head` and `body.is-run .item-body`).
- Every other item (time per stage, cost, gaps, notes, all events, a single run, a chart row's
  list) gets a bare back button and a `.pane-scroll` without `item-body`. The pane itself has no
  padding, so the back button, headings and rows touch the panel edge.

In those items a `.row` is a wrapping flex line whose label has only a `min-width` of 6rem. A
longer label pushes its value further right than the others, and a long value can drop under the
label.

## Goals / Non-goals

**Goals**
- Every item opened in the run page's pane has the same side padding as a finding item.
- The values of the label/value rows in an opened item start in one column, whatever the label
  length.

**Non-goals**
- Any change to the words, figures or order shown in an item.
- Any change to the findings list, or to rows outside the run page's pane (the parked card,
  other pages).
- A redesign of the time, cost, gaps, notes or all-events items.

## Decision

The non-designed items use the same head and body containers as the designed ones, so they take
the existing padding rules instead of new ones. Inside an opened item on the run page, a `.row`
is a two-column grid with a fixed label column.

## Design

**Containers** (`app.js`, `renderPane`, the `else if (entry)` branch):

- Wrap the back button in `el("div", "pane-head item-head")` and pass that head, not the button,
  to `putKeepingFocus("drill-pane", [head, scroll])`. The button keeps its key `back`, its label
  and its classes.
- Create the scroll element with class `pane-scroll item-body`.

The items then take all the `.item-body` rules, which is intended: headings look like a finding
item's, long text wraps without sideways scroll, and a `.pane-row` button (runs, chart row
lists) has the finding item's 1px side padding inside the 12px container. The rule
`.pane-scroll:not(.item-body) > .muted` keeps applying to the findings list only.

**Row columns** (`app.css`, with the other `body.is-run .item-body` rules):

```css
body.is-run #drill-pane .item-body .row { display: grid; grid-template-columns: 8.5rem minmax(0, 1fr); column-gap: 0.75rem; }
```

A label wider than 8.5rem wraps inside its column; a long value wraps inside the second. The rule
also covers the rows of designed items (the "total cost" row under "Runs and cost").

## Alternatives considered

- **Padding on `#drill-pane` or `.pane-scroll`** — would pad the findings list and designed items
  a second time, each of which would then need an override.
- **A separate padding rule for the plain items** — a second copy of the 12px measure that can
  drift from the finding items'.
- **A larger `min-width` on the label** — a label longer than it still shifts its value.

## Acceptance criteria

- [x] At 1280px and 390px wide, in each of the time per stage, cost, gaps, notes and all-events
      items, every heading, paragraph and row starts at least 12px (±0.5px) inside the pane's left
      edge and ends at least 12px (±0.5px) inside its right edge.
- [x] In those items the back button starts at the same left inset as the back button of a finding
      item (±0.5px), and activating it returns to the findings list.
- [x] A single run item and a chart row's list have the same containers (`.item-head` around the
      back button, `.item-body` on the scroll element).
- [x] In an opened item, all `.row .v` values share one left edge (±0.5px), including when one
      label is longer than the label column.
- [x] None of these items scrolls sideways at either width.
- [x] The findings list and finding items keep their current padding.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_layout.py` (existing module, headless Chromium, as
    `test_all_events_scrolls_inside_the_pane`): a new test at widths 390 and 1280 on a campaign
    document that has time per stage, a cost, ledger gaps, unplaced runs (so the notes button
    shows), runs and a finding. It opens each of `[data-k="ident-time"]`,
    `[data-k="ident-cost"]`, `[data-k="ident-gaps"]`, `[data-k="ident-notes"]` and `.pane-all`,
    and asserts: the left and right insets of the pane's headings, paragraphs and rows; the back
    button's left inset against a finding item's; `scrollWidth <= clientWidth` on the scroll
    element; a single run item (opened from all events) and a chart row's list have `.item-head`
    and `.item-body`; the findings list's scroll element has no `item-body`. In the time item it
    replaces one `.row .k` text with a label longer than the column and asserts that all
    `.row .v` left edges are equal. Activating the back button shows the findings list again.
  - `tests/test_dashboard_tokens.py` (existing module): the row rule declares `display: grid`
    and the two columns, so the guard holds where no Chromium is installed.
- **Manual verification:** none beyond the above. The layout test must run, not skip, at least
  once before the spec is closed (`NW_CHROMIUM` names the binary if it is not found).
- **Regression guard:** the existing tests of `tests/test_dashboard_layout.py` and
  `tests/test_dashboard_tokens.py` pass unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_dashboard_layout.py tests/test_dashboard_tokens.py -rs`: 107 passed,
  none skipped, so the headless Chromium layout tests ran.
- The new `test_an_opened_items_text_keeps_off_the_pane_edges` (390 and 1280) fails against the
  previous `app.js` and `app.css` (insets of 0px, no `.item-head` or `.item-body`).
- `python3 tools/spec_lint.py` after `--write-ledger`.
- The affected tests were left to gating.

### As shipped (2026-12-27)

- As designed. A chart row is a target on a phone only, so the test opens a chart row's list at
  390 and not at 1280.

## Rollout / migration

Static files only; no data or API change. The dashboard serves the new files after its usual
restart on upgrade.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
