---
id: SPEC-0800
title: "Pictures in specs, step 3b: the dashboard shows a project's system map"
short_title: "Dashboard shows the system map"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1929
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
depends_on: [SPEC-0788, SPEC-0796]
---

## Context

A project can describe its parts in `docs/specs/map/` ([SPEC-0788](./0788-pictures-in-specs-step-2-nightwright-s-system-map.md)),
and the ideas page draws the part line and pictures of an open idea
([SPEC-0796](./0796-pictures-in-specs-step-3a-the-dashboard-draws.md)). Nothing shows the map itself: the part line is plain
text, and there is no place to see the parts or the work going on in each.

The approved mockup, `docs/design/spec-pictures/`, has a map view. Its boxes are placed by hand. Map files give no positions.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The ideas page shows a project's system map and the work on each part
    inside: Dashboard
    parts:
      - {name: Ideas page, mark: changed, says: Links the part line and opens the map, file: ideas_reader.js}
      - {name: Map view, mark: new, says: "New view, only for a project that has a map", file: map_view.js}
      - {name: Picture drawing, mark: changed, says: Draws the map's boxes and arrows, file: pictures.js}
      - {name: Dashboard server, mark: changed, says: Answers with one project's map, file: server.py}
      - {name: Ideas data, mark: changed, says: Reads each map and lists its ideas, file: ideas_build.py}
      - {name: Ideas and specs}
    links:
      - [Ideas page, Map view, opens]
      - [Map view, Picture drawing, calls]
      - [Map view, Dashboard server, asks]
      - [Dashboard server, Ideas data, serves from]
      - [Ideas data, Ideas and specs, reads maps with]
```

## Goals / Non-goals

**Goals**
- A reader sees a project's parts, how they use each other, what is inside a part, and the ideas in progress or built lately
  in each.
- Each view of the map has an address.
- A project without a map looks as it does today.

**Non-goals**
- The map's "Stored data" tab of the mockup (IDEA-1930) and the mockup's "pictures by agents" view.
- A change to the map files, their format or their check.
- Writing a map for another project.
- The map in the terminal app.

## Decision

The ideas build reads each registered project's map and lists the ideas that name each part. The dashboard serves one
project's map as its own document. The ideas page gets a map view, built to the mockup, whose boxes and arrows are drawn by
`pictures.js` from the `uses` of the map files. Nothing drawn is stored, and the content security policy does not change.

## Design

### Which maps

A project has a map when `load_map` (`src/nightwright/system_map.py`) finds one under the root that
`resolve_research_context` gives for it. The projects are those of `registered_projects`. One helper in `dashboard/ideas.py`
returns `(project, root)` for both the build and the watermark. A project whose root does not resolve, or whose map cannot be
read, is left out; the build logs a warning and goes on.

The watermark adds path, mtime and size of each such root's `docs/specs/map/*.yaml`. It stays `stat()` only. A change to
other files of a repo, which can change "not placed yet", shows at the next build (at the latest `MAX_AGE_S`).

### The documents (`ideas_build.py`)

- The build file gets `maps`, `{project: map document}`. A saved build without the key counts as no maps.
- The list document gets `maps`, `{project: {title, parts}}`, `parts` being the entry names.
- The map document is `{schema: "nw.dashboard.map.v1", project, title, entries, unplaced, problems, rev}`:
  - `title`: the map's `title`, else "`<project>`: the system map".
  - `entries`: for each entry with a name, `name`, `does`, `in` (`"none"` when absent), `kind`, `uses` (entry name to label,
    labels kept as written, `""` included), `file` and `ideas`. `file` is the last path segment of the entry's `owns` pattern
    when it has exactly one, else `"none"`.
  - `ideas`: the ids of this project's ideas, not in bucket `dropped`, whose `picture.part` (spec block or sketch, as in the
    detail document) equals the entry's name. An entry with others `in` it also holds their ideas. Order: built ideas first,
    newest `built_at` first, then the rest in list order.
  - `unplaced`: `{total, files}`; `files` is the largest 200 of `system_map.unplaced(root)` as `{path, lines}`, largest first
    (`lines` `"none"` for a binary file).
  - `problems`: the map's format problems, as `load_map` words them.

### The route (`server.py`)

`GET /api/ideas/map/<project>` answers the map document from the last finished build, with `ETag` and `304`, and the loading
and failed-build answers of the other ideas routes. The project name is percent-decoded once and only looked up in `maps`; it
never becomes a file path. No map for that name is `404`.

### Addresses

| Address | View |
|---|---|
| `#/ideas/map/<project>` | the whole system |
| `#/ideas/map/<project>/<part>` | the whole system, that part selected |
| `#/ideas/map/<project>/<part>/inside` | inside that part |

Names are `encodeURIComponent` encoded. A project without a map shows "No system map for `<project>`." An unknown part shows
the whole system with nothing selected. A part with nothing inside it, asked as `inside`, shows as selected.

An address that names an entry with an `in` (with or without `/inside`) shows inside its main part, with that entry's box
marked as selected and its *Selected part* section under the drawing. An address that names an `outside` entry, with an `in`
or not, shows the whole system with nothing selected.

### The map view (new `static/map_view.js`)

It takes the place of the reader, as in the mockup, and is added to `assets.ROUTES` and to `index.html` before
`ideas_reader.js`. It is built like `pictures.js`: DOM nodes and text nodes only, no `innerHTML`, `insertAdjacentHTML` or
`style` attribute. Its styles are the map rules of the mockup's `pictures.css`, in `app.css`, with the page's color tokens.

- **Top:** "Back to `<IDEA-N>`" (the idea last open) or "Back to recent changes"; `Escape` does the same. Then the title. There
  are no tabs.
- **Whole system:** one box for each entry with no `in`, with `name`, `does` and, when there are some, "N in progress". Arrows
  are the `uses` between those entries, with their labels. A `store` has square corners, an `outside` thing a pale outline.
  Every box but an `outside` one is a button that selects it: it goes to that part's selected-part address.
- **Selected part,** under the drawing: name, `does`, "Open this part" when entries are `in` it, "In progress" (or "Nothing
  right now.") and, when there are some, "Built lately". Rows link to the idea.
- **In progress** are the listed ideas that the page's "In flight" tab holds (a row's placed bucket, `in-flight`). **Built
  lately** are the first five of the listed ideas whose row `bucket` is `built`.
- **Inside a part:** title "Inside `<part>`", its `does`, and "Whole system". One box for each entry `in` it (with `file`), and
  a pale box for each other entry that one of them uses or is used by. Arrows are the `uses` with at least one end inside.
  Boxes other than pale and `outside` ones are buttons that select, as in the whole system, with the same *Selected part*
  section under the drawing.
- **Not placed yet:** below the whole system, when `total` is above 0: a closed fold with the count and each path and its
  lines; over 200 it says how many more there are.
- **Format problems:** when `problems` is not empty, a list of them above the drawing. Entries that could be read are still
  drawn; a `uses` or `in` that names no entry is ignored (such an `in` counts as none, as does an `in` naming an entry that
  has an `in` itself). With no entry to draw, only the problems show.

The view asks for its document when opened and again, with `If-None-Match`, on each list load while open. A redraw keeps the
selection, the open fold and the scroll position.

`pictures.js` gets the map drawing: its `layout` places the boxes (at most four in a row, the same input gives the same
places), and its arrows are drawn, redrawn and scrolled in a frame as for a design change.

### Ways in

- **Part line:** when the idea's project has a map with that entry name, the part is a link to the selected-part address.
  Else it stays plain text.
- **"See it on the map":** on a design change picture whose `inside` is `system` or a name on that map. `system` opens the
  whole system, a part with entries in it opens inside, any other name opens its selected-part address.
- **"System map":** a button beside the heading of the "What changed lately" view. With a project chosen, it shows when that
  project has a map. With all projects, one map gives the one button; several give "System map: `<project>`" each.

## Alternatives considered

- **All maps inside the list document** — every list load would carry each map, its ideas and unplaced files.
- **Lifting a sub-part's `uses` to its main part** — the whole system would gain links the map author did not draw there.
- **Positions in the map files** — a format change, and SPEC-0785 gives authors no positions.

## Acceptance criteria

- [x] For a project with a map, the list document's `maps` names it with its title and parts, and
      `GET /api/ideas/map/<project>` answers the map document described above, `304` for its `ETag` and `404` for a project
      without a map or a name that is a path.
- [x] Each part lists the ideas of that project that name it, a main part also those of the entries in it, without dropped
      ones; `uses` labels are kept.
- [x] Editing, adding or removing a map file changes the watermark.
- [x] A project whose map cannot be read, or whose root does not resolve, does not fail the build.
- [x] The whole system shows the entries with no `in` and their `uses`; a selected part shows its ideas "In progress" by the
      "In flight" rule and "Built lately" as the newest five with `bucket` `built`.
- [x] Inside a part shows its entries, the outer entries they touch in pale boxes, and the links with an end inside.
- [x] Unplaced files and format problems are shown as described, and a map with problems still draws what it can.
- [x] The three addresses open their views directly and after a reload; Back and `Escape` leave the map; an unknown project
      or part shows what *Addresses* says; an address naming an inner entry shows it selected inside its main part, and one
      naming an `outside` entry shows the whole system with nothing selected.
- [x] The part line links to the map, "See it on the map" and the "System map" button appear only in the cases of *Ways in*,
      and a project without a map shows none of them.
- [x] Map text holding HTML shows as characters, the new code uses no `innerHTML`, `insertAdjacentHTML` or `style`
      attribute, the content security policy is unchanged, and `index.html` loads `map_view.js` before `ideas_reader.js`.
- [x] In a browser, each link of the fixture map has its arrow, the page does not scroll sideways at a phone width, and box
      colors differ between the light and dark themes.
- [x] (post-merge) The live dashboard's map of nightwright looks like the mockup's in light and dark, on a desktop and a
      phone, with readable arrows and labels. Check: open "System map" on the running dashboard, select a part and open Agent
      runs, and compare with the page built by `docs/design/spec-pictures/build.py`.

## Test plan

- **Automated tests:**
  - Extend `tests/test_dashboard_ideas_integration.py` with a fixture project that has a map (a main part with entries in it,
    a store, an outside thing, an unplaced file) and one without: the list's `maps`, the map document, ideas per part, the
    route's `200`, `304` and `404`, the watermark after a map edit, a map with format problems and an unresolvable root.
  - New `tests/js/map_view.test.js`, run through `tests/test_dashboard_page_logic.py`, on `tests/js/fakedom.js`: whole
    system, selection, In progress and Built lately, inside a part, addresses naming an inner entry (with and without
    `/inside`) and an `outside` entry, selecting a box inside a part, not placed yet, problems, redraw keeping state, HTML in
    map text.
  - Extend `tests/js/pictures.test.js` (map drawing and arrows), `tests/js/ideas.test.js` (the addresses, `Escape`, the
    "System map" button) and `tests/js/ideas_reader.test.js` (part line link, "See it on the map", no map).
  - Extend `tests/test_dashboard_layout.py` (add `map_view.js` to its scripts): whole system and inside a part at phone and
    desktop widths, in both themes. It is skipped where no Chromium is installed.
  - `tests/test_dashboard_assets.py`, `tests/test_dashboard_server_assets.py` and `tests/test_dashboard_packaging.py` cover
    the new script; extend them where they list assets.
- **Manual verification:** none before merge. The post-merge criterion compares the live map with the mockup.
- **Regression guard:** the existing ideas page and dashboard tests pass unchanged except where they list assets, scripts or
  the plain part line; the project's gates pass.

### Test record (2026-12-27)

Run by the implementer: `node --test` on `tests/js/{map_view,ideas,ideas_reader,pictures}.test.js` (all pass), and
`uv run pytest -n 4` on `test_dashboard_ideas_integration.py`, `test_dashboard_page_logic.py`, `test_dashboard_layout.py`,
`test_dashboard_assets.py`, `test_dashboard_server_assets.py` and `test_dashboard_packaging.py` (248 passed; 3 cases of
`test_an_app_js_edit_selects_the_node_driving_tests` hit their 60 s subprocess limit under that load, and all 8 cases passed
when run alone). The integration file, extended after that run, was run again (67 passed). `tools/system_map.py` and
`tools/spec_lint.py` pass. The affected tests are left to gating. The map of this repository was also drawn in headless
Chromium and looked at (whole system light, inside Agent runs dark).

- AC1: `tests/test_dashboard_ideas_integration.py::test_the_map_documents`, `::test_the_map_route`,
  `::test_a_saved_build_without_maps_has_none`
- AC2: `::test_the_map_documents`, `::test_built_ideas_come_first_newest_first_and_an_undated_one_last`
- AC3: `::test_watermark_sees_a_map_file_edited_added_and_removed`
- AC4: `::test_a_map_that_cannot_be_read_or_reached_is_left_out`,
  `::test_an_unresolvable_root_fails_neither_the_build_nor_the_watermark`
- AC5: `tests/js/map_view.test.js` "the whole system: …", "a selected part: …"
- AC6: `tests/js/map_view.test.js` "inside a part: …"
- AC7: `tests/js/map_view.test.js` "not placed yet: …", "format problems …";
  `tests/test_dashboard_ideas_integration.py::test_a_broken_map_is_tidied_in_its_document`, `::test_map_problems_are_in_the_document`
- AC8: `tests/js/map_view.test.js` "the addresses …", "an address naming an inner entry …", "an outside entry …",
  "a project without a map says so; …", "Back and Escape …", "a list load while the map is open …";
  `tests/js/ideas.test.js` "a map address opens the map …"
- AC9: `tests/js/ideas_reader.test.js` "the part line links …", "See it on the map: …"; `tests/js/ideas.test.js` "the System
  map button: …"
- AC10: `tests/js/map_view.test.js` "map text holding HTML …", "the script writes no markup …";
  `tests/test_dashboard_assets.py::test_app_js_forbidden_tokens`, `::test_csp_is_one_line_and_exact`;
  `tests/test_dashboard_server_assets.py::test_map_view_script_is_served_and_loaded_before_the_reader`
- AC11: `tests/test_dashboard_layout.py::test_the_system_map_draws_every_link_and_never_scrolls_sideways`

### As shipped

- "See it on the map" and "System map" are links (`a`), not buttons. For a name other than `system`, "See it on the map"
  links to `…/<name>/inside`, which shows the entry selected when nothing is in it.
- A project with no repository root (no `repo_path`) has no map and is not logged; a warning is logged when resolving a
  root or reading a map raises.
- A configured `nw_checkout` that is not a checkout still fails the ideas build when there are Meta-Tools ideas: the idea
  facts the build already reads raise for it, before the map is looked at. That is unchanged.
- In `pictures.js`, the label of an arrow that passes a row may now slide along its own line when every earlier position
  meets a box (seen on the map of this repository).

## Rollout / migration

No data moves. The map appears after the running dashboard's first build with the new code.

## Split remainders

None.

## Post-merge checks

- AC12 — passed 2026-12-27 — IDEA-1929-20261227-2077 — open "System map" on the running dashboard, select a part and open Agent runs, and compare with the page built by `docs/design/spec-pictures/build.py`. — evidence: 2026-12-27, live dashboard at f551008 (after IDEA-1943 / SPEC-0805): the whole system, Queue selected, and the inside of Agent runs match the mockup's places and arrows on the desktop; on a 390 px phone the map starts at the left edge and scrolls inside its frame.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
