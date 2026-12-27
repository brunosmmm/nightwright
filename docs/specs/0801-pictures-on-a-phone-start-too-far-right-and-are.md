---
id: SPEC-0801
title: "Pictures on a phone start at the left edge and are not cut off"
short_title: "Pictures fit a phone"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1933
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, specs]
depends_on: [SPEC-0796]
---

## Context

On a 390 px wide screen the picture of [SPEC-0791](./0791-pictures-in-specs-step-4-agents-write-check-and.md) starts with an
empty strip of about a quarter of the visible width, and its second box is cut off.

The cause is in the drawing of [SPEC-0796](./0796-pictures-in-specs-step-3-the-dashboard-draws.md):

- `layout` in `static/pictures.js` never returns fewer than three columns (`Math.max(3, …)`), and it centers the rows in
  them. A picture with at most two boxes in a row leaves half a column empty on each side. A chain of two records leaves one
  column empty at the right.
- The narrow-screen rule in `static/app.css` (`@media (max-width: 47.5em)`) gives the grid a minimum width for each of those
  columns: 11.5rem, or 14rem in a chain. Two boxes in a row then need more than the screen has, so the frame scrolls.

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- On a narrow screen a picture uses only the columns it has and starts at the left edge of its frame.
- On a narrow screen a picture with at most two boxes in a row fits without scrolling sideways.
- Arrows and their labels stay readable there: none is lost, cut off or laid over a box.

**Non-goals**
- A change to the picture on a wider screen.
- A change to the order of events drawing, which has one column per actor and no unused column.
- A change to which boxes share a row, the block format, or the mockup files in `docs/design/spec-pictures/`.
- Making a picture with three or four boxes in a row fit a phone. It still scrolls inside its own frame.

## Decision

The narrow screen is the existing breakpoint, 47.5em (760 px) and below. There the grid of a design change or stored data
picture is only as wide as the columns its boxes occupy, and a grid at most two boxes across has no minimum width. The
change is made with values that `pictures.js` sets and rules inside the narrow-screen media query. `layout` and the placing
on a wider screen do not change.

This narrows one sentence of SPEC-0796, "On a narrow screen a drawing scrolls sideways inside its own frame": a design
change or stored data drawing now does so only with three or more boxes in a row. The page still never scrolls sideways.

## Design

### Values from the drawing (`static/pictures.js`)

`layout` keeps its result (columns count half boxes, at least three boxes wide). `grid()` reads from `at` the first and last
half column that any box occupies, and sets through `element.style.setProperty` and `classList`, on top of what it sets now:

- on the grid, `--u`: the number of boxes across that are occupied, `(last start + 2 - first start) / 2`;
- on each box, `--c`: its start half column counted from the first occupied one, so the smallest `--c` is 1;
- on the grid, class `few` when `--u` is 2 or less, and class `one` when `--u` is 1;
- on the grid, class `lane` when some link goes back up or skips a row.

For the SPEC-0791 picture (two boxes, then one under them, then one) the half columns 2 and 4 become `--c` 1 and 3, the
single boxes 3 become 2, and `--u` is 2. The inline `gridColumn` and `gridRow` of a box and its classes stay as they are.

### Narrow-screen rules (`static/app.css`, inside the existing media query only)

- The grid has `--u` boxes of columns (`calc(var(--u) * 2)` half columns) in place of `--n`, and each box starts at `--c`
  (`grid-column: var(--c) / span 2 !important`, which overrides the inline place).
- The minimum width counts `--u` in place of `--n`: 11.5rem a box, 14rem in a chain. A `few` grid has no minimum width,
  chain or not.
- In a `few` grid the outer boxes have no margin toward the frame's edges. Two boxes in a row keep a space between them
  wide enough for an arrow and its wrapped label (about 4rem).
- In a `one` grid the boxes start at the left edge and leave a lane at their right (about 4.5rem) for arrows that pass rows
  or go back up, and for those arrows' labels.
- A `few` grid with class `lane` leaves a lane of about 4.5rem at its right, inside the grid, as a `one` grid does, so an
  arrow that passes rows never runs outside the grid. On a wider screen the empty half column at each side gives that room;
  the narrow grid has no such column.
- In a `few` grid an arrow label may wrap onto several lines (`white-space: normal`, a maximum width, and
  `overflow-wrap: anywhere` for a long word).
- A `few` grid has room above its first row (`padding-top`) for a wrapped label, and in a chain with a way back the two
  arrows are far enough apart for both wrapped labels. A label between two boxes of one row grows upward from its line, and
  the frame clips what passes its top.

The widths named "about" are starting values. The implementer tunes them until the browser test below passes. Arrows are
already measured after layout and redrawn on resize, so crossing the breakpoint triggers that redraw. The label moves in
`pictures.js` are fixed offsets meant for one-line labels, and a label beside a vertical line reuses a width measured before
the move. So `pictures.js` may change how it places a label (offsets taken from the label's measured height and width) and
the height of a chain's arrows, only when the labels wrap, so the wider screen is unchanged. No `style` attribute, no
`innerHTML`, and no change to the content security policy.

## Alternatives considered

- **Lower the three-column minimum in `layout`** — it would widen and move the boxes on a desktop too.
- **Stack a two-box chain from top to bottom on a phone** — it needs a second placing for one screen size; two boxes side by
  side fit once their labels may wrap.
- **Shrink the whole drawing to fit** — the text becomes too small to read on a phone.

## Acceptance criteria

- [x] At 390 px, in both themes, for each fixture with at most two boxes in a row (the SPEC-0791 picture's shape; a chain of
      two records with a way back; a single column of four boxes with a link that skips a row and one that goes back up; and
      two boxes across over four rows, where A uses X and Y, both use Z, Z uses D, and A uses D), the frame does not scroll
      sideways and every box and arrow label lies inside it.
- [x] At 390 px, for the same fixtures, the leftmost box starts no more than 9 px right of the frame's left edge.
- [x] At 390 px, for the same fixtures, every link has its arrow, arrowhead and label, no label covers a box,
      and no two labels overlap.
- [x] At 1440 px the two-across fixture keeps its three columns: its leftmost box starts more than 50 px right of the
      frame's left edge. The inline grid places that `tests/js/pictures.test.js` asserts are unchanged, and every new CSS
      rule is inside the narrow-screen media query.
- [x] `--u`, `--c` and the classes `few`, `one` and `lane` are as described for a two-across picture, a two-record chain, a
      single column and the four-row two-across fixture; a picture with three boxes in a row has `--u` 3 and neither `few`
      nor `one`.
- [x] A picture with three or more boxes in a row still scrolls inside its own frame where it is too wide, and the page does
      not scroll sideways at 390 px.

## Test plan

- **Automated tests:**
  - Extend `tests/js/pictures.test.js` (run through `tests/test_dashboard_page_logic.py`): `--u`, `--c` and the three classes
    for the SPEC-0791 shape, a two-record chain, a single column, two boxes across over four rows (A uses X and Y, both use
    Z, Z uses D, and A uses D) and a three-across picture.
  - Extend `tests/test_dashboard_layout.py`: the four fixtures of the first criterion in the headless browser at 390 px and
    1440 px, in both themes. It measures the frame's sideways overflow, each box's and label's place against the frame, labels
    over boxes and over each other, and the count of arrows and labels. The two-record chain has a way back, and both its
    labels and one label of the two-across fixture (the SPEC-0791 shape) are four words and close to 40 characters. The
    existing picture cases of that test keep passing.
- **Manual verification:** none before merge. Record under `### Test record` whether the browser test ran or was skipped
  because no Chromium is installed; if it ran, look at a 390 px screenshot of the SPEC-0791 shape and record what it shows.
- **Regression guard:** the existing tests in `tests/js/pictures.test.js` pass unchanged, and the project's gates pass.

### Test record (2026-12-27)

- `node --test tests/js/pictures.test.js`: 13 passed.
- `uv run pytest -q -n 4 tests/test_dashboard_layout.py tests/test_dashboard_page_logic.py`: 104 passed, 8 failed. All 8 were
  `test_an_app_js_edit_selects_the_node_driving_tests`, which hit its 60 s limit on a loaded box.
  `uv run pytest -q -n 0 tests/test_dashboard_page_logic.py` then passed all 24.
- The browser tests ran (Chromium is installed), they were not skipped.
- A 390 px screenshot of the SPEC-0791 shape shows two boxes side by side from the left edge, the third centered under them and
  the fourth under that. Nothing is cut off. The long label sits left of its arrow on three lines and covers no line or box.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: clean. The affected tests were left to gating.

Tests by criterion, with `L` = `tests/test_dashboard_layout.py` and `J` = `tests/js/pictures.test.js`:

- AC1, AC2, AC3: `L::test_a_picture_at_most_two_across_fits_a_phone_from_the_left`
- AC4: the same test (1440 px), `L::test_the_narrow_picture_rules_stay_inside_the_media_query`, and `J`: "a narrow screen gets
  the occupied columns, each box's place in them and the classes" (inline places)
- AC5: the same `J` test
- AC6: `L::test_pictures_have_their_arrows_fit_a_phone_and_follow_the_theme[data-chain]` (a three-across chain) and
  `[fan-order]` (three across that is not a chain)

After review, the `fan-order` case and a long label with no spaces in the four-row fixture were added. The six picture cases
passed; `fan-order` failed with the grid's `min-width` removed, and `column-rows` failed with `overflow-wrap` removed.

### As shipped (2026-12-27)

The "about" widths were tuned, and these differ from the Design:

- The space between two boxes of a row is 3rem, 6rem in a chain (its labels wrap between the boxes) and .75rem in a grid with
  class `lane`. The last is too narrow for an arrow, so a passing arrow always takes the lane, where its label fits.
- Only a chain has arrows between boxes of one row, so only a `few` chain has room above its first row, and also under it. The
  label of the way there hangs under its line when there is a way back; the arrows themselves do not move.
- A wrapped label is at most 5.6rem wide between two boxes, 8rem beside a vertical line and 4.25rem in the lane. Boxes of a
  `few` grid have slightly less side padding.
- `pictures.js` places one-line labels before wrapped ones and tries more places for a wrapped one, taken from its measured
  height and width. With nothing wrapped, as on a wider screen, the placing is as before.
- The system map of [SPEC-0800](./0800-pictures-in-specs-step-3b-the-dashboard-shows-a.md), merged while this was
  built, is drawn by the same code, so the narrow-screen values and rules apply to it too: a map view at most two
  boxes across fits a phone, and a wider one still scrolls inside its frame.

## Rollout / migration

No data moves. The change shows when the dashboard runs the new code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
