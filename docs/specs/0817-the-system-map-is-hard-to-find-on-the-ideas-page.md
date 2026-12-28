---
id: SPEC-0817
title: "The system map link stands at the right end of the ideas page's project row"
short_title: "System map link in the project row"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1986
parent: SPEC-0785
kind: feature
tags: [dashboard]
---

## Context

On 2026-12-27 the system map could not be found on the ideas page (IDEA-1986).

[SPEC-0800](./0800-pictures-in-specs-step-3b-the-dashboard-shows-a.md) put its "System map" links beside the "What changed
lately" heading (`mapLinks` and `overview` in `src/nightwright/agentic/dashboard/static/ideas.js`):

- That heading is part of the overview, so the links are gone as soon as an idea or a map is open. On a phone the overview is
  hidden while the list shows, so the links cannot be reached from the list.
- With two maps, the `.oh` row spreads its three children apart: one link stands in the middle and one far right.
- The link is an `a.plain` with a minimum height and nothing that centers its text, so the text stands at the top edge.

## Goals / Non-goals

**Goals**
- The way to a system map stands in one place and stays there whatever is open below.
- It can be reached on a phone from the list.
- Its text is centered in its button.

**Non-goals**
- The map view itself, its contents and its addresses. Backticks and line kinks on the map are IDEA-1985.
- The part line link and "See it on the map" in an idea's view: they stay as they are.
- The mockup under `docs/design/spec-pictures`: it is the record of what was shown then.
- A map for a project that has none.

## Decision

The "System map" links move from the overview's heading to the right end of the project row at the top of the ideas page, as
one bordered group. This replaces the **"System map"** bullet of SPEC-0800's *Ways in*; the rest of SPEC-0800 stands.

```nw-picture
part: Dashboard
picture: none
```

## Design

### Markup (`static/ideas.js`)

`build` wraps the project row: `div.prow` holds the existing `nav.projects` and, after it, `div.maps` with `role="group"` and
`aria-label="System map"`. The wrapper takes the row's place as the first child of `#ideas`. Because `div.maps` is outside the
scrolling `nav`, it does not scroll away with the project buttons.

`paint` fills `div.maps` on each draw, beside `paintProjects`. `m.doc.maps` is the source, as today:

| Chosen | Projects with a map | Content of `div.maps` |
|---|---|---|
| one project that has a map | any | one box with one link, `System map`, to that project's map |
| one project without a map | any | nothing; the group is hidden |
| All projects | one or more | one box: the words `System map`, then one link per project with a map, its name as text, sorted by name |
| All projects | none | nothing; the group is hidden |

Before the list has loaded, the group is empty and hidden.

The box is a `span.sysmaps`; each link keeps the class `sysmap`, its address `maps.href(project)` and its focus key
`map:<project>`. So a redraw keeps the focus on a link. Names are set as text.

`overview` returns the plain `h1` again. `div.oh` and the old links are removed.

### Looks (`static/app.css`)

- `#ideas .prow` is `flex: none`, a wrapping flex row with its items centered vertically. `nav.projects` inside it is
  `flex: 1 1 14rem; min-width: 0` and keeps its own sideways scroll.
- `div.maps` is pushed to the right (`margin-left: auto`) with the row's own padding (`10px .75rem`). When the room beside the
  project buttons is too narrow (a phone with two or more maps under All projects), the group wraps to its own line under
  them, still at the right end. No media query decides this.
- `.sysmaps` is one box with the project buttons' border, radius and minimum height (40px; 44px at 760px and below). Its links
  stand inside it, divided by a line, and may wrap. No project colors.
- Every link and the caption are `inline-flex` with `align-items: center`, so the text is centered in the box.
- The hidden state uses the `hidden` class, so a hidden group takes no room and the row's height is that of the project
  buttons.
- The `.oh` rule is removed.

### Phone

At 760px and below, `body.ideas.reading` hides `.prow` as a whole (it hides `.projects` today). The group therefore shows with
the list, and an open idea or map takes the screen as it does now.

### What does not move

The project buttons, the list, the reader and the desk keep their places at desktop widths. In the overview only the links
leave the heading line. The one added line is the wrapped group on a narrow screen.

No approval step: the place, the wording and the behavior are the ones IDEA-1986 states.

### As shipped (2026-12-27)

Built as designed. One detail the Design does not state: each link and the caption reach 1.5px
over the box's top and bottom border, so a link is a 44px target on a phone while the box stays as
high as a project button.

## Alternatives considered

- **Put the links inside `nav.projects`** — they would scroll out of sight with a long project row.
- **A button that opens a menu of projects under All projects** — one more click and new open and close behavior, for a list
  that is short.
- **Keep the links beside the heading and add them to the idea view** — the place would still change with what is open.
- **Show the row while reading on a phone** — it takes height from every idea; the idea asks for the list.

## Acceptance criteria

- [x] The links are in `div.maps` in the project row's wrapper, outside `nav.projects`, and they are there with the overview,
      with an open idea and with an open map.
- [x] With one project chosen that has a map, the group holds one link reading `System map` to that project's map; with a
      chosen project without a map, the group is hidden and holds no link.
- [x] With All projects, the group is one box with the words `System map` and one link per project with a map, named by the
      project and sorted by name, also when only one project has a map; with no map at all it is hidden.
- [x] The overview's heading line holds no system map link and no `.oh` element.
- [x] A redraw keeps the focus on a focused map link.
- [x] In a browser, at a desktop width, the group's right edge is at the right end of the project row, also when the project
      buttons overflow and scroll; the box is as high as a project button; each link's text is centered vertically in it
      (within 2px).
- [x] In a browser, at 390px, the list view shows the group with 44px targets and the page does not scroll sideways: with one
      link beside the project buttons, and with All projects and two maps on its own line under them.
- [x] In a browser, at a desktop width, the project row has the same height and the list starts at the same place with a group
      and without one.
- [x] In a browser, at 390px with an idea open, neither the project row nor the group shows.
- [x] A project name holding HTML shows as characters in the group.

## Test plan

- **Automated tests:**
  - `tests/js/ideas.test.js` (run by `tests/test_dashboard_page_logic.py`): replace "the System map button …" with the cases
    of the table under *Markup* (no maps, one map under All projects, two maps, a chosen project with and without a map); the
    links with the overview, an open idea and an open map; no `.oh`; focus kept over a redraw; HTML in a project name.
  - `tests/test_dashboard_layout.py`: one new test with a fixture list that has enough projects to overflow the row and two
    maps, at desktop width and 390px, in light and dark: right edge, heights, text centering, no sideways page scroll, the
    wrap on the phone, one link beside the buttons with a project chosen, the row height with and without a group, and
    nothing of the row shown with an idea open at 390px. It is skipped where no Chromium is installed.
- **Manual verification:** none.
- **Regression guard:** the other tests of `tests/js/ideas.test.js`, `tests/js/map_view.test.js` and
  `tests/test_dashboard_layout.py` pass unchanged; the project's gates pass.

### Test record (2026-12-27)

- `node --test tests/js/ideas.test.js tests/js/map_view.test.js`: 68 passed.
- `uv run pytest -q tests/test_dashboard_page_logic.py`: 25 passed.
- On a worker (`nw gate test`): `tests/test_dashboard_layout.py` passed as a whole, and its three
  `system_map_group` tests ran in Chromium and passed (the last one was added after the whole-file run).
- `python3 tools/spec_lint.py` and `python3 tools/test_tiers.py --check` for the tree.
- The affected tests were left to gating.

JS tests are in `tests/js/ideas.test.js`, browser tests in `tests/test_dashboard_layout.py`.

- AC1: `tests/js/ideas.test.js::the System map group stands in the project row with the overview, an idea and a map`
- AC2: `tests/js/ideas.test.js::the System map group: nothing without a map, one link for a chosen project, a box of names under All`
- AC3: the same test as AC2.
- AC4: the same test as AC1.
- AC5: `tests/js/ideas.test.js::a redraw keeps the focus on a system map link`
- AC6, AC7, AC8, AC9: `tests/test_dashboard_layout.py::test_the_system_map_group_stands_at_the_right_end_of_the_project_row`
- AC10: `tests/js/ideas.test.js::a project name with HTML shows as characters in the System map group`
- Before the list loads: `tests/js/ideas.test.js::the System map group is empty and hidden until the list has loaded`
- Long names wrap on a phone: `tests/test_dashboard_layout.py::test_long_project_names_wrap_inside_the_system_map_group_on_a_phone`

After the first gate run (2026-12-27):

- `tests/test_dashboard_assets.py::test_the_ideas_page_follows_the_theme_and_is_one_column_on_a_phone`
  held two CSS rules this spec changes. It now expects `.prow` (not `.projects`) to hide while
  reading and the new `.projects` flex rule, and also holds the `.prow` rule so the row still does
  not shrink. `uv run pytest -q tests/test_dashboard_assets.py`: 57 passed.
- The `tests/test_dashboard_*.py` files other than the layout one: 1109 passed, 3 skipped, 2 failed
  in a parallel run (`test_dashboard_roadmap.py::test_a_spec_file_edit_shows_after_max_stale`,
  `test_dashboard_server.py::test_ledger_only_change_gives_a_new_etag_after_refresh`). Both passed
  when rerun on their own.

## Rollout / migration

One change to two static files and their tests; no data or API change. The running dashboard picks it up as any page change.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).
