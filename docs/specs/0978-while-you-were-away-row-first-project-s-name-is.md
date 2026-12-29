---
id: SPEC-0978
title: "While you were away rows: the right project colors, and all rows on a phone"
short_title: "Away line: name colors and phone rows"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2376
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard]
depends_on: [SPEC-0975]
---

## Context

SPEC-0975 added the "While you were away" line to the main page. Comparing the live page, with a
simulated absence, against the approved mockup (branch `story-mockup`, `fe6d9673`,
`docs/design/story-page`) showed two faults.

1. **Project colors are off by one.** `lineRow` in
   `src/nightwright/agentic/dashboard/static/story.js` sets the class `"pj-s" + row.slot`. The
   server sends slots 0 to 7 (`_story` in `dashboard/server.py`), and the classes are `.pj-s1` to
   `.pj-s8`. The project in slot 0 gets `.pj-s0`, which does not exist: its name has no background
   and card-colored text, so it is invisible. Every other project has its neighbor's color.
2. **A phone cuts the rows off.** `.aw-rows` in `static/app.css` has
   `max-height: min(9rem, 20dvh)` at every width. On a phone the second project is cut off inside
   a small scrolling box. The mockup shows all rows there, and the page scrolls anyway.

The layout test did not catch the first fault: its made-up data gives the first project slot 1 and
expects `pj-s1`.

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- Each name in the line has the color its project has elsewhere on the page.
- On a phone every row of the line is visible without scrolling inside the line.

**Non-goals**
- Any other change to the line, the story page or the home page. On desktop the height cap of the
  rows stays.
- Changing how project color slots are stored or served.

## Decision

The away row takes its color class from `slot + 1`, as the story tabs and the home page's project
tags do, and shows the neutral grey marker when there is no slot. The height cap of the rows is
removed for the phone layout only.

## Design

All changes are in `src/nightwright/agentic/dashboard/static/`.

**Color class** (`story.js`, `lineRow`). When `row.slot` is a number, the name's classes are
`aw-pj pj-s<slot + 1>`. Otherwise (absent or `null`) they are `aw-pj pj-none`.

**Neutral marker** (`app.css`). `body.home #h-away .aw-pj.pj-none` gets
`background: var(--grey)`, the background of a `.pj` tag without a slot. The rule
`body.home #h-away .aw-pj` gets no background of its own, because it would override the `.pj-sN`
colors.

**Phone** (`app.css`). `body.home.phone #h-away .aw-rows` also gets `max-height: none` and
`overflow-y: visible`. `body.home #h-away .aw-rows` is unchanged, so desktop keeps the cap and its
inner scroll. The phone page already scrolls as a whole (`body.home.phone`), so a taller line
pushes the rest of the page down.

## Alternatives considered

- **Have the server send slots 1 to 8 for stories** — the story tabs already add 1 to the served
  number, so both ends would have to change for a fault in one line of the page.
- **A larger cap on the phone** — the mockup shows all rows, and any cap cuts some row off once
  there are enough projects.

## Acceptance criteria

- [x] For every served slot from 0 to 7, the name in the away row has the class
      `pj-s<slot + 1>`, and its background color is visible and equals the background color of the
      same project's tag elsewhere on the home page. This includes the project in slot 0.
- [x] A row whose project has no slot shows its name on the grey background of a tag without a
      slot.
- [x] On a phone width with eight projects the rows box is not height-capped: all eight rows lie
      inside it, it has no inner scroll, the page has no horizontal scroll, and Read and Hide stay
      at least 44 px high.
- [x] On the desktop sizes the rows box is still at most `min(9rem, 20dvh)` high and scrolls
      inside itself, and the line adds no page scroll.

## Test plan

- **Automated tests**, all in `tests/test_dashboard_layout.py`:
  - Made-up story data uses the server's numbers. In
    `test_the_line_has_a_row_and_a_sentence_per_project` the slots run from 0 to 7, the first
    project has slot 0 and expects `pj-s1`, and each project keeps one slot across the polls. In
    `test_the_line_adds_no_scroll_and_fits_a_phone` the eight projects have slots 0 to 7, not 1
    to 8.
  - A new test, `test_each_line_name_has_its_projects_color`: eight away projects with slots 0 to
    7 on a home page whose snapshot names the same projects, with `project_slots` holding
    slot + 1 as the server sends it. For each project it compares the class and the computed
    background of the away row's name with that project's `.pj` tag outside `#h-away`. It fails
    if a project has no such tag.
  - A new test, `test_a_line_name_without_a_slot_is_grey`: a project whose data has no `slot`, and
    one with `slot` null, get `pj-none` and the computed background `var(--grey)` resolves to.
  - `test_the_line_adds_no_scroll_and_fits_a_phone`: at 390 px additionally assert that the rows
    box does not scroll and is taller than the desktop cap, and that the last row's bottom is
    inside the box. The desktop assertions stay as they are.
- **Run:** `uv run pytest -q tests/test_dashboard_layout.py tests/test_dashboard_assets.py`, with
  the layout tests run and not skipped. The layout file already has its one tier marker;
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the browser tests measure both faults.
- **Regression guard:** the other away line tests in the same file stay unchanged and pass, and
  the project's gates pass.

### Test record (2026-12-29)

On a worker (`nw gate test`, GATEJOB-5757):
`uv run pytest -q -rs tests/test_dashboard_layout.py tests/test_dashboard_assets.py` passed, with a
check that nothing was skipped. `python3 tools/test_tiers.py --check` exits 0 here. The affected
tests were left to gating.

All in `tests/test_dashboard_layout.py`:

- AC1: `tests/test_dashboard_layout.py::test_each_line_name_has_its_projects_color` (also
  `::test_the_line_has_a_row_and_a_sentence_per_project` for slot 0)
- AC2: `tests/test_dashboard_layout.py::test_a_line_name_without_a_slot_is_grey`
- AC3: `tests/test_dashboard_layout.py::test_the_line_adds_no_scroll_and_fits_a_phone[390-844]`
- AC4: `tests/test_dashboard_layout.py::test_the_line_adds_no_scroll_and_fits_a_phone` (the three
  desktop sizes)

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test files pass and the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status and date).

## Open questions

None.
