---
id: SPEC-0805
title: "System map: place the boxes as in the approved mockup"
short_title: "System map placed as in the mockup"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1943
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
depends_on: [SPEC-0788, SPEC-0800, SPEC-0801]
---

## Context

The dashboard's system map ([SPEC-0800](./0800-pictures-in-specs-step-3b-the-dashboard-shows-a.md)) places its boxes with the
automatic `layout` of `static/pictures.js`. With nightwright's 12 main parts and their arrows the result is a tangle: arrows
run around the whole drawing, the label at the right edge is cut to one letter, and "Command line and terminal app" sits below
"Queue" although it adds work to it.

The approved mockup (`MAP.system` and `MAP.runs` in `docs/design/spec-pictures/pictures.js`) is clear because its places were
set by hand. The live map files also hold a few `uses`, found in the imports, that the mockup does not draw.

SPEC-0800's post-merge check AC12 stays pending as written there; it is not a step of this spec.

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- nightwright's map, whole system and inside Agent runs, has its boxes where the mockup has them.
- A project can say where the boxes of its map stand, and which arrows show only on selection.
- On the drawing of nightwright's map no arrow passes through a box and no label is cut off or covered.

**Non-goals**
- Positions, sizes or colors in the pictures of specs and ideas. They stay errors, and their placing does not change.
- Positions finer than rows of names: no coordinates, sizes, colors or line routes in a map file.
- Changing what the map says: no entry and no `uses` is added, removed or relabelled.
- A map for another project, the "Stored data" view (IDEA-1930) and the map in the terminal app.

## Decision

`_map.yaml` may give the order of the boxes, as rows of entry names with empty places, for the whole system and for the inside
of a part. It may also name `uses` that are drawn only when one of their two entries is selected. nightwright's map gets the
mockup's rows, and the arrows the mockup does not have are named as such.

This is an exception to "the author gives no positions" ([SPEC-0785](./0785-architecture-and-design-pictures.md)),
for maps only: a map is one long-lived drawing per project. It narrows two statements of SPEC-0800: that `layout` places the
map's boxes, and that the arrows are all the `uses` of a view. Both still hold for a view without rows and for a `uses` not
named as quiet.

## Design

### The two keys (`src/nightwright/system_map.py`)

`_map.yaml` gets two optional keys, both in `_MAP_KEYS`:

```yaml
rows:            # view -> rows of entry names, ~ for an empty place
  system:        # the whole system; any other key is the name of the part whose inside it places
    - [Command line and terminal app, ~, Dashboard]
quiet:           # uses [from, to] drawn only when one of the two is selected
  - [Dashboard, Queue]
```

`load_map` returns `rows` (`{view: [[name or ""]]}`, `""` for an empty place) and `quiet` (`[[from, to]]`), both empty when
absent. The key `system` always means the whole system. A view has any number of rows of 1 to 4 places.

These are format problems, reported and failing like the others (an entry that points to nothing fails the check):

- `rows` is not a mapping of views to lists of rows, or a place is neither a name nor empty;
- a row has more than 4 places (the places after the fourth count as not given);
- a view or a place names no entry;
- a name stands twice in one view (the first place counts);
- `quiet` is not a list of pairs of names, or a pair matches no `uses` of the entry `from`.

An entry missing from the rows is no problem. So is a name that the view does not draw: its place stays empty. A view keyed by
an entry with nothing inside it is ignored.

### The map document (`ideas_build.py`)

`_map_doc` adds `rows` and `quiet` as `load_map` returns them. The schema name stays `nw.dashboard.map.v1`; a reader treats a
missing key as empty, so a saved build from before still draws.

### Placing (`static/pictures.js`)

`map()` takes the rows of the shown view and, beside all the view's links, the links to show. When there are rows, a new pure function (exported beside `layout`) places the
boxes:

- place `j` of row `i` is column `j`, row `i`, with the left edge as column 0 (not centered);
- a row in which no drawn entry stands is left out, so it leaves no gap;
- drawn entries that the rows do not name follow below the last row, at most four in a row, in the order they are drawn.

Without rows for a view, `layout` places it as today.

### Arrows

`drawn()` in `map_view.js` also takes the selected entry and returns all the view's links, and apart from them the ones to
show: a link named in `quiet` is shown only when the selected entry is one of its ends. Placing (`layout` or the rows), the
grid's classes and which boxes are drawn, pale ones included, use all links; only arrows and their labels use the shown ones.
So selecting moves no box, with or without rows.

Two boxes side by side in one row are joined by one straight horizontal line. The map grid gets its own class (`map`) with a
column gap wide enough, as in the mockup, for the label of such a line to stand above it.

For the map grid only, `pictures.js` and `app.css` may change how a line that passes rows is routed and where a label is
tried, so that the acceptance criteria hold: no line crosses a box, and a label lies wholly inside the drawing's frame and
meets no box and no other label. Pictures of specs and ideas draw as before.

On a narrow screen the SPEC-0801 rules already apply to the map: the drawing starts at the frame's left edge and scrolls
inside its frame.

### nightwright's map (`docs/specs/map/_map.yaml`)

```yaml
rows:
  system:
    - [Command line and terminal app, ~, Dashboard]
    - [Ideas and specs, Queue, Questions]
    - [Agent runs, Tests, Merging, History]
    - ["Claude, Cursor or Pi", Test server, Your repositories]
  Agent runs:
    - [~, Queue]
    - [Prompt builder, Launcher, Remote runs]
    - [Sessions, Run wrapper, Test server]
    - ["Private /tmp", "Claude, Cursor or Pi", Run folder]
quiet:
  - [Agent runs, Command line and terminal app]
  - [Command line and terminal app, Tests]
  - [Dashboard, Queue]
  - [Dashboard, Ideas and specs]
  - [Merging, Tests]
  - [Launcher, "Private /tmp"]
```

The mockup's "Worker server" is the map's "Test server". If the map's entries or `uses` changed before this is built, the
implementer keeps the mockup's places for the names it has, and names as quiet each drawn `uses` that the mockup lacks.

### Documentation

The "System map" section of `docs/specs/SCHEMA.md` describes `rows` and `quiet`.

## Alternatives considered

- **A better automatic layout** — the human approved a hand-set look, and a placing that moves when a link is added loses
  "a part is always found in the same spot".
- **Coordinates on each entry file** — one view's places would be spread over twenty files, and an entry that is in two views
  would need two.
- **Marking quiet arrows inside `uses`** — it changes the shape every reader of `uses` expects; how the map is drawn stays in
  `_map.yaml`.
- **Deleting the extra `uses`** — they are true, and the map is to stay true to the project.

## Acceptance criteria

- [x] `load_map` reads `rows` and `quiet`, reports each format problem listed under Design and no problem for an entry missing
      from the rows; the map document carries both, and a map without them has them empty.
- [x] A view with rows places each named entry at its row and place, leaves empty places empty and no gap for a row with
      nothing to draw, and draws every unnamed entry below; a view without rows is placed as before.
- [x] A quiet `uses` has no arrow until one of its two entries is selected, has one then, and selecting moves no box, in a view
      with rows and in one without.
- [x] nightwright's `_map.yaml` has no format problem and puts every box of the mockup's `MAP.system` and `MAP.runs` in the
      mockup's column and row; unselected, the whole system and Agent runs show no arrow that the mockup lacks.
- [x] In a browser with the repository's real map files, at desktop widths, on the whole system and inside Agent runs, without
      a selection and with selections that show every quiet arrow: each shown link has its arrow and label, no arrow passes
      through a box, two boxes side by side in a row are joined by a straight horizontal line, every label is on one line,
      wholly inside the drawing without scrolling, and on no box or other label.
- [x] At a phone width the same holds inside the drawing's scroll area, the leftmost box starts at the frame's left edge, the
      drawing scrolls inside its frame and the page does not scroll sideways.
- [x] `docs/specs/SCHEMA.md` describes `rows` and `quiet`, and a picture block in a spec still accepts neither.

## Test plan

- **Automated tests** (all extend existing modules, which keep their tier markers):
  - `tests/test_system_map.py`: `rows` and `quiet` are read; each format problem; an entry missing from the rows is none; the
    repository's own map has no problem and holds the mockup's places and the quiet pairs.
  - `tests/test_dashboard_ideas_integration.py`: the map document carries `rows` and `quiet`, empty for a map without them.
  - `tests/js/pictures.test.js`: placing by rows (empty place, empty row, unnamed entries below, no rows), the straight line
    between neighbours.
  - `tests/js/map_view.test.js`: quiet links by selection, the same boxes with and without a selection, in a view without rows
    the places are the same with and without a selection that shows a quiet link, rows of the shown view passed on, a document
    without the two keys.
  - `tests/test_dashboard_layout.py`: a new case that builds the map document from the repository's `docs/specs/map/` through
    `system_map.load_map` and `ideas_build._map_doc`, at 1440, 1300 and 390 px. Views: the whole system unselected and with
    "Dashboard", "Command line and terminal app", "Agent runs" and "Tests" selected; inside "Agent runs" unselected and with
    "Launcher" selected. It takes the expected links from the document, samples each arrow path against every box, and checks
    label bounds, label overlaps, the left edge and sideways scroll. The case must run, not skip, in the implementer's run:
    set `NW_CHROMIUM` if the browser is not found.
- **Manual verification:** N/A — the map tests and the layout test check the places, arrows and labels.
- **Regression guard:** the existing picture and map cases of these files pass unchanged; `tools/system_map.py` and
  `tools/spec_lint.py` exit 0; the project's gates pass.

### Test record (2026-12-27)

Ran `uv run pytest -q tests/test_pictures.py tests/test_system_map.py tests/test_dashboard_ideas_integration.py
tests/test_dashboard_layout.py tests/test_dashboard_page.py` (392 passed, 1 skipped: the manual stub server; the
three browser cases of the real map ran) and `node --test tests/js/pictures.test.js tests/js/map_view.test.js`
(40 passed). `tools/system_map.py` exits 0. The affected tests were left to gating.

- AC1: `tests/test_system_map.py::test_rows_and_quiet_are_read`, `::test_a_map_without_rows_and_quiet_has_them_empty`,
  `::test_a_view_of_an_entry_with_nothing_inside_is_ignored`, `::test_each_problem_of_rows_and_quiet`;
  `tests/test_dashboard_ideas_integration.py::test_the_map_document_carries_rows_and_quiet`, `::test_the_map_documents`.
- AC2: `tests/js/pictures.test.js` "placing by rows: …" (two cases), "the system map: rows place the boxes, without
  them `layout` does"; `tests/js/map_view.test.js` "the rows of the shown view place its boxes; …".
- AC3: `tests/js/map_view.test.js` "a quiet use has its arrow only while …", "in a view without rows …",
  "in a view with rows …", "a document without rows and quiet …"; `tests/js/pictures.test.js` "the system map: only
  shown links get an arrow …".
- AC4: `tests/test_system_map.py::test_own_map_has_the_mockups_places_and_quiet_arrows`. Also compared once by script
  with the mockup's links: 13 arrows on the whole system and 9 inside Agent runs, none extra and none missing.
- AC5, AC6: `tests/test_dashboard_layout.py::test_the_repositorys_map_is_drawn_without_crossed_boxes_or_covered_labels`
  (1440, 1300, 390, and 960 and 761 for windows between the phone and desktop widths); straight line also `tests/js/pictures.test.js` "neighbors in a row are joined …". Without the new
  column gap this case fails with labels on boxes, and without the map's desktop min-width it fails at 960 and 761
  with closed-up columns. After the review fix, the whole of `tests/test_dashboard_layout.py` passed on a worker
  (`nw gate test`).
- AC7: `tests/test_pictures.py::test_the_maps_drawing_keys_are_unknown_in_a_picture`; `docs/specs/SCHEMA.md`
  "System map" read through.

### As shipped (2026-12-27)

Built to the Design. The routing of lines and the places tried for labels needed no change: the wider column gap of
the map grid (`app.css`, also on a narrow screen with three or more columns) is enough for the criteria. A map at
most two boxes across keeps the SPEC-0801 gaps and wrapped labels on a narrow screen. The placing function is
`placeRows` in `pictures.js`.

On a wider screen the map's grid also has a min-width (8rem a box): in a window too narrow for that, the drawing
scrolls inside its frame. Without it the column gaps took the whole width and the boxes closed up. At 1440 and
1300 px the drawing does not scroll.

## Rollout / migration

No data moves. A map without the two keys draws as before. The running dashboard shows the new places after it restarts on the
new code and builds once.

## Split remainders

- IDEA-1941 — Run post-merge check AC12 of SPEC-0800 — compare the live map, whole system and Agent runs, with the mockup
  (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
