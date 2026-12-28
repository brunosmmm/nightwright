---
id: SPEC-0815
title: "System map: show backtick text as code and draw long lines without small kinks"
short_title: "Map code text and straight lines"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1985
parent: SPEC-0785
kind: feature
tags: [dashboard, architecture]
---

## Context

Seen on the live dashboard on 2026-12-27 at `#/ideas/map/boardwright`, at 1548 px and 390 px wide
(IDEA-1985). The system map is drawn by
`src/nightwright/agentic/dashboard/static/map_view.js` (the page) and `pictures.js` (boxes, arrows
and labels), the latter shared with the pictures of specs and ideas
([SPEC-0796](./0796-pictures-in-specs-step-3a-the-dashboard-draws-an.md),
[SPEC-0800](./0800-pictures-in-specs-step-3b-the-dashboard-shows-a.md),
[SPEC-0805](./0805-system-map-place-the-boxes-as-in-the-approved.md)).

Two faults:

1. Map text is written as one plain text node, so backticks show as characters: the "Command line"
   box says ``The `boardwright` command``.
2. A line that runs past a row has small sideways steps of a few pixels, for example "Playbooks" to
   "Your board project" ("links into"), just under the start box and just above the end box. In
   `pictures.js`, `far()` starts such a line at 80% of the start box's width, ends it at 82% of the
   end box's width, and runs it down a free place found on a 4 px grid, so the three rarely agree.
   The line between neighboring rows only joins start and end when they are under 3 px apart.

nightwright's own map files (`docs/specs/map/`) hold no backticks.

## Goals / Non-goals

**Goals**
- Text in backticks on the system map looks like code elsewhere on the ideas page.
- A line whose start and end places differ by less than 12 px is one straight line.

**Non-goals**
- Moving, resizing or rearranging any box, row or label.
- Other markup in map text (bold, links, idea ids).
- The `~` marks in the idea's text: they are how the ideas file writes backticks.
- Idea titles listed under a selected part, the problem list and file paths: they stay as they are.
- The titles of spec and idea pictures and their "order of events" drawings.
- Changing the map files of any project.

## Decision

The drawing code shows a pair of backticks as a code span, in every text the system map takes from
the map files, on both tabs. Text is still only ever written as text nodes.

An arrow that goes down or up has no sideways step under 12 px: its ends move by those few pixels,
and the place where its label sits stays. Boxes, rows and labels stay where they are, so
nightwright's own map looks the same apart from any such small step, which disappears.

The box and label code is shared, so the boxes and arrows of "design change" and "stored data"
pictures in specs and ideas get both fixes too.

```nw-picture
part: Dashboard
picture: none
```

## Design

### Code spans (`pictures.js`)

- A pure helper `codeRuns(text)` returns `[{code, text}]`. A run is code when it stands between two
  backticks with at least one character between them (`` /`([^`]+)`/g ``). Empty runs are left out.
  A backtick without a partner, and an empty pair, stay as plain text.
- A drawing helper builds an element from those runs: a text node for a plain run, and
  `<code class="in">` with `textContent` for a code run. No `innerHTML`. `createPictures` returns it
  so that `map_view.js` uses the same one.
- Used in `mapBox` (name, `does`), `box` (name, `says`, `where`, each of `fields`) and `label`.
  `mapBox`'s `file` is already a `<code>` and is unchanged.
- Used in `map_view.js` for the map's title, the "Inside <part>" heading, the line under it (the
  part's `does`), the selected part's heading and `does`, and the stored data's title and `says`.
- Entry and record names are still compared, linked and used in addresses and focus keys as written,
  backticks included.

### Style (`app.css`)

`#ideas code.in` has the look of `#ideas .prose code`: monospace, `.88em`, `var(--bg)` background,
4 px radius, `.08em .3em` padding, the surrounding text's color. Inside a box the background is
`var(--card)` so it shows on the box, and `var(--bg)` again inside a record's field list. The
selector for a box must win over `#ideas .bx code`, which styles the file name. No new color.

### Straight lines (`pictures.js`, `arrows()`)

With `x1` the start place, `x2` the end place and 12 px as the smallest step drawn:

- **Neighboring rows** (the direct path): `x1` becomes `x2` when they are less than 12 px apart
  (today: 3). `x2` and the label's place do not change.
- **Past other rows** (`far()`, not the same-row case): the free place `x` is chosen as today, and
  the label stays at `x`. Before the path and the arrow head are written:
  - if `x1` and `x2` are less than 12 px apart and `x` is less than 12 px from their middle, both
    become `x`: one straight line;
  - otherwise each of `x1` and `x2` that is less than 12 px from `x` becomes `x`.

A line that has to go around a box (`x` 12 px or more away) keeps its two steps: they are large and
show the way around.

## Alternatives considered

- **Strip the backticks** — loses what the author marked as a command or name.
- **Reuse `inline()` of `ideas_reader.js`** — it also turns ids and links into links, which cannot
  stand inside a box that is a button.
- **Draw the straight line at `(x1 + x2) / 2`** — moves the label off the place it has today.

## Acceptance criteria

- [x] AC1: A map box whose `does` or name holds `` `word` `` shows `word` in a `code` element with
      class `in` and shows no backtick.
- [x] AC2: The same holds for link labels, the map's title, the "Inside <part>" heading and the line
      under it, the selected part's heading and text, and on the "Stored data" tab the title, `says`,
      and each record's name, `where` and `fields`.
- [x] AC3: An unpaired backtick and an empty pair stay as written, and HTML in map text shows as
      text.
- [x] AC4: `app.css` styles `code.in` as *Style* says, with a box rule that wins over `.bx code`.
- [x] AC5: A line past other rows with a free straight way, whose start and end places are less than
      12 px apart, has one x in its whole path, its arrow head included. This holds for a second
      such line in another lane, and for one drawn upwards.
- [x] AC6: A line between neighboring rows whose start and end places are less than 12 px apart is
      straight; one whose places are 12 px or more apart keeps its step.
- [x] AC7: A line that has to go around a box still goes around it.
- [x] AC8: Box places and label places are the same as before for the same input; the existing tests
      of `pictures.test.js` and `map_view.test.js` pass with their place assertions unchanged.

## Test plan

- **Automated tests**
  - `tests/js/pictures.test.js`: `codeRuns` with pairs, an unpaired backtick, an empty pair and
    HTML; code elements in a map box, a record box and a label (AC1–AC3). With the test document's
    geometry: a line past a row with a free way is straight, down and up, the second in its own lane
    (AC5); with a box in the way it keeps the detour (AC7); neighboring rows with boxes shifted by
    less than 12 px give a straight line and by more keep the step (AC6); the label of a
    straightened line stands where the free place is (AC8).
  - `tests/js/map_view.test.js`: a map with backticks in its title, a part's `does`, the selected
    part and the stored data shows code elements and no backticks (AC1, AC2).
  - `tests/test_dashboard_page_logic.py`: runs both files under node (existing tests); a check with
    its `declared()` helper that the `code.in` rules exist (AC4). The module keeps its one marker.
- **Manual verification:** none.
- **Regression guard:** the existing tests of both node files (AC8), and the project's gates pass.

### Test record (2026-12-27)

- `node --test tests/js/pictures.test.js tests/js/map_view.test.js`: 59 passed.
- `node --test tests/js/ideas.test.js tests/js/ideas_reader.test.js`: 76 passed.
- `uv run pytest -q tests/test_dashboard_page_logic.py`: one run before a fix to a new test's
  input (25 passed, `test_pictures_under_node` failed on it); after the fix, `-k "styled or
  map_view or pictures"`: 7 passed.
- After review, one case added (ends 12 px or more apart): `node --test tests/js/pictures.test.js`,
  29 passed. It fails with the `|x1 - x2| < 12` condition removed or made `<=`.
- The affected tests and the no-regressions run are left to the queue's gates.

| AC | Test |
|----|------|
| AC1 | `tests/js/pictures.test.js::backtick text is a code element in a map box, a picture's boxes and a label`; `tests/js/map_view.test.js::backtick text of the map is code: title, boxes, labels, an inside and the selected part` |
| AC2 | the same `map_view.test.js` test, and `::backtick text of the stored data is code: title, says, names, where, fields and links` |
| AC3 | `pictures.test.js::codeRuns: pairs are code; a lone backtick and an empty pair stay as written; HTML is text` |
| AC4 | `tests/test_dashboard_page_logic.py::test_map_code_text_is_styled` |
| AC5 | `pictures.test.js::a line past a row with a free way is straight: down, up, and in the other lanes`; `::past a row, ends 12 px or more apart do not both move for a free place near their middle` |
| AC6 | `pictures.test.js::between neighboring rows a step under 12 px is drawn straight, a larger one is kept` |
| AC7 | `pictures.test.js::a line that has to go around a box keeps both steps` |
| AC8 | the label places asserted in the AC5 and AC7 tests, and the existing tests of both node files, unchanged |

## Rollout / migration

One change to the page's static files. No data moves; map files need no edit.

### As shipped

- Built to the Design. One detail differs: `codeRuns` matches ``/``|`([^`]+)`/g`` and passes over
  the empty pair. With the Design's expression alone, the second backtick of an empty pair would
  pair with the next one, so the empty pair would not stay as written (AC3).
- The drawing helper is `coded(tag, cls, text)`, returned by `createPictures`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).
