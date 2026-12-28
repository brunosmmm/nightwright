---
id: SPEC-0808
title: "Stored data view of the whole system"
short_title: "Stored data view"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1930
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
depends_on: [SPEC-0800, SPEC-0805]
---

## Context

The dashboard shows a project's system map: its parts, how they use each other and the work on each
([SPEC-0800](./0800-pictures-in-specs-step-3b-the-dashboard-shows-a.md), placed by
[SPEC-0805](./0805-system-map-place-the-boxes-as-in-the-approved.md)). The approved mockup, `docs/design/spec-pictures/`,
has a second tab on that view, "Stored data": one box for each kind of record the project keeps, and how they relate. It was
left out because the map files describe parts only. A part of `kind: store` is a box in the parts view; it holds neither
what a record contains nor how records relate. Picture blocks of type `stored data` show one spec's change, not the whole.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The system map can show what a project stores, from its own list
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "Adds a Stored data tab, only when there is a list"}
      - {name: Ideas and specs, mark: changed, says: Reads and checks the list of records, file: system_map.py}
      - {name: Records list, mark: new, says: The kinds of records and how they relate, file: _records.yaml}
      - {name: Agent runs, mark: changed, says: Tells agents to keep the list true, file: personas}
    links:
      - [Dashboard, Ideas and specs, reads]
      - [Ideas and specs, Records list, checks]
      - [Agent runs, Records list, keeps true]
```

## Goals / Non-goals

**Goals**
- A project can list its kinds of records in one small file beside its system map.
- A reader sees them drawn, with how they relate, on a "Stored data" tab of the map, built to the mockup.
- The list stays true as the project changes, by the same agents that keep the parts true.
- nightwright has its own list.
- A project without the list looks and behaves as today.

**Non-goals**
- A list of records for another project (boardwright's map is IDEA-1896).
- A check that compares the list with the code: no program can tell that a record changed. Reviewers judge it.
- Marks, work in progress or a selected box on the records, and a "See it on the map" link from a `stored data` picture
  (the mockup has none).
- Change to picture blocks, to the parts view's boxes and arrows, or to the terminal app.

## Decision

The records are written by hand (by agents) in one optional file, `docs/specs/map/_records.yaml`. The map reader reads and
checks it with the rest of the map, the dashboard's map document carries it, and the map view gets the mockup's two tabs,
"Parts" and "Stored data". The dashboard places and draws the boxes; nothing drawn is stored.

## Design

### The file

```yaml
title: "nightwright: what is stored"              # optional, 1 to 70 characters
says: Records live in plain files.                # optional, 1 to 120 characters
records:                                          # 1 to 24
  - name: Idea                                    # 1 to 40 characters, unique
    where: ideas file (org)                       # optional, 1 to 60
    fields: [title and summary, "project, epic"]  # optional, at most 6 of 1 to 60; plain words
links:                                            # optional, at most 40: [from, to] or [from, to, label]
  - [Idea, Spec, becomes]                         # label: at most 4 words and 40 characters
rows:                                             # optional: where the boxes stand, as `rows` of `_map.yaml`
  - [Idea, Spec, ~]                               # a row of at most 4 places: a record's name or ~
```

Unknown keys, at the top and in a record, are problems. A link's two ends name records and differ. In `rows`, a name that
is no record or stands twice is a problem. There is no `mark`: the list says what exists.

### Reading and checking (`src/nightwright/system_map.py`)

- `_records.yaml` is not an entry: `_parse` skips it in the entry loop and reads it on its own.
- `load_map` gives `records`: `None` without the file or with no usable record, else `{title, says, records, links, rows}`
  holding only what could be used: a bad record, link, place or text (one over its length limit included) is left out, and
  a list over its count limit is cut to it.
- Its problems are added to the map's `problems`, each starting `docs/specs/map/_records.yaml:`. The existing rule then
  applies: they fail the check when a file of the map changed (or there is no base), else they warn. Nothing else about the
  file is checked.
- The module stays loadable by path (stdlib and PyYAML only), so it does not import `pictures.py`. A test keeps the limits
  that both have (record name, `where`, `fields`, link label) equal.

### The map document and the watermark (`ideas_build.py`)

`_map_doc` adds `data`: `"none"` when `records` is `None`, else `{title, says, records, links, rows}` with `title`
defaulting to "`<project>`: what is stored", an absent `says` or `where` as `"none"`, absent `fields` as `[]` and an absent
label as `""`. The schema name stays `nw.dashboard.map.v1`; a saved document without `data` counts as `"none"`. The
watermark already covers every `*.yaml` of the map folder, so it does not change. The route and the content security policy
do not change.

### The view (`static/map_view.js`, `pictures.js`, `ideas.js`, `app.css`)

- New address `#/ideas/records/<project>` (name `encodeURIComponent` encoded). It is not under `#/ideas/map/<project>/`,
  where a part could have any name. `map_view.address` recognizes it, so it opens, reloads and leaves (Back, `Escape`) as
  the map addresses do.
- **Tabs:** when `data` is not `"none"`, the top of the map view has two buttons after the title, "Parts" and "Stored data",
  the current one with `aria-pressed="true"`, styled as the mockup's `.tabs`. "Parts" is current on the whole system and
  inside a part, and goes to the whole system. Without data there are no tabs and the view is as today.
- **Stored data:** the data's title, its `says` line, the map's format problems, then the drawing: a square-cornered box for
  each record with name, `where` and `fields`, and an arrow with its label for each link. The boxes are not buttons, and
  there is no *Selected part* section and no "Not placed yet". On a phone the drawing scrolls inside its frame, starting at
  the left, as the parts view does.
- `pictures.js` gets the drawing: the record box that `stored data` pictures use, placed by `rows` as in SPEC-0805, and
  automatically without them.
- The records address of a project whose map has no data shows "No stored data listed for `<project>`." with a "Whole
  system" button; of a project without a map, what the map address shows.
- Text of the list is written as text nodes only; no `innerHTML`, `insertAdjacentHTML` or `style` attribute.

### Keeping it true (persona picture notes)

One rule each, applying when the project has `docs/specs/map/_records.yaml`:

- `pictures_spec_writer.md`: work that adds, removes or renames a kind of stored record, changes where one is kept or what
  `_records.yaml` says it holds, or changes how records relate, writes the change under `### Map changes`.
- `pictures_implementer.md`: apply it to `_records.yaml` in the same change.
- `pictures_spec_reviewer.md`: check that such work holds it.

The conformance reviewer's note is not changed: it already checks the result against the spec.

### nightwright's list

`docs/specs/map/_records.yaml` holds the mockup's records, each fact checked against the code and corrected where it
differs. Title "nightwright: what is stored"; `says` "Records live in plain files. Each box is one kind of record."

| Record | where | fields |
|---|---|---|
| Idea | ideas file (org) | title and summary; project, epic; open questions, log |
| Spec | docs/specs, in the project | design; acceptance criteria; status |
| Queue item | campaign folder | state and priority; branch; cost so far |
| Question | escalations folder | options; answer, and who gave it |
| Agent run | in the item's folder | role, model; verdict; cost |
| Step | the item's ledger | what happened; when, and by whom |
| Test result | in the item's folder | command; passed or failed |
| Event | one stream for all items | what a person or agent should notice |

Links: Idea → Spec "becomes"; Spec → Queue item "is built by"; Queue item → Question "may ask many"; Queue item → Agent run,
Step and Test result, each "has many"; Step → Event "some become". Rows, the mockup's places:
`[Idea, Spec, Queue item]`, `[Question, Agent run, Step, Test result]`, `[~, ~, Event]`.

`docs/specs/SCHEMA.md`, section *System map*, describes the file and no longer says that every other `*.yaml` file is an
entry. No part's `does` becomes untrue.

## Alternatives considered

- **A `records` key in `_map.yaml`** — mixes the check's settings with content, and every record change would touch it.
- **One file for each record**, like parts — records have no file patterns and no work on them, and the links read better in
  one place.
- **Deriving records from the specs' `stored data` pictures** — they show changes, not what exists.
- **Reading the code for record types** — records are not declared one way in any project.

## Acceptance criteria

- [x] `load_map` gives `records` as *Reading and checking* says for a good file, `None` without one, and does not read the
      file as an entry.
- [x] Each rule of *The file* that is broken gives a problem naming `_records.yaml`; the check fails on it when a map file
      changed and only warns otherwise; the usable records are still given.
- [x] The map document's `data` is as described, `"none"` for a map without the file, and editing, adding or removing the
      file changes the watermark.
- [x] With data, the whole system and the inside of a part show the two tabs, and "Stored data" shows the title, the `says`
      line, the records, their links and the problems, placed by `rows` when given, with no button among the boxes.
- [x] Without data there are no tabs and the parts view is as before; the records address then shows what *The view* says.
- [x] The records address opens its view directly and after a reload, and Back and `Escape` leave it, also for a project
      that has a part named `data` or `records`.
- [x] Record text holding HTML shows as characters, the new code uses no `innerHTML`, `insertAdjacentHTML` or `style`
      attribute, and the content security policy is unchanged.
- [x] In a browser, at desktop and phone widths and in both themes, each link of the fixture list has its arrow, record
      boxes have square corners and the page does not scroll sideways.
- [x] With `pictures: true`, the spec writer's, implementer's and spec reviewer's notes hold the records rule.
- [x] `docs/specs/map/_records.yaml` of this repository holds the records, links and rows of *nightwright's list* (with any
      corrections listed under As shipped), loads with no problem, and `SCHEMA.md` describes the file.
- [x] (post-merge) The live dashboard's "Stored data" tab for nightwright looks like the mockup's in light and dark, on a
      desktop and a phone, with readable arrows and labels. Check: open "System map" on the running dashboard, choose
      "Stored data" and compare with the page built by `docs/design/spec-pictures/build.py`.

## Test plan

- **Automated tests** (existing modules are extended; no new test module):
  - `tests/test_system_map.py`: a good file, no file, not an entry, each broken rule, fail against warn, usable records
    kept, limits equal to those of `pictures.py`, and this repository's own list (no problem; its record names, links and
    rows).
  - `tests/test_dashboard_ideas_integration.py`: `data` in the map document with and without the file, a part named `data`,
    and the watermark after adding, editing and removing the file.
  - `tests/js/map_view.test.js`, `tests/js/pictures.test.js` and `tests/js/ideas.test.js`, run through
    `tests/test_dashboard_page_logic.py`: tabs with and without data, the stored data view, its drawing with and without
    `rows`, the address, Back and `Escape`, a saved document without `data`, redraw keeping the view, HTML in record text.
  - `tests/test_dashboard_layout.py`: the stored data view at phone and desktop widths in both themes (skipped where no
    Chromium is installed).
  - `tests/test_picture_notes.py`: the three notes hold the records rule.
  - `tests/test_dashboard_assets.py`: unchanged; it covers the forbidden tokens and the content security policy.
- **Manual verification:** none before merge. The post-merge criterion compares the live view with the mockup.
- **Regression guard:** the tests above keep their existing cases unchanged, and the project's gates pass.

### Test record (2026-12-27)

Run and passing:

- `uv run pytest -q tests/test_system_map.py tests/test_dashboard_ideas_integration.py -n 4` (238 passed)
- `uv run pytest -q tests/test_picture_notes.py tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py -n 4`
  (129 passed; `test_dashboard_page_logic.py` runs the `tests/js` files)
- `uv run pytest -q tests/test_dashboard_layout.py -n 4` on a worker (GATEJOB-5263); the stored data and repository map
  cases also here with Chromium (6 passed, none skipped)
- `python3 tools/spec_lint.py`, `python3 tools/system_map.py`, `python3 tools/test_tiers.py --check`

The affected tests were left to gating.

By criterion:

- AC1: `tests/test_system_map.py::test_a_good_list_of_records_is_read_and_is_no_entry`,
  `::test_a_map_without_the_list_has_no_records`, `::test_only_the_names_are_needed`
- AC2: `tests/test_system_map.py::test_each_broken_rule_is_a_problem_and_the_rest_is_kept`,
  `::test_a_list_with_no_usable_record_gives_none_and_says_why`,
  `::test_a_broken_list_fails_only_when_the_map_changed`, `::test_the_limits_themselves_are_accepted`,
  `::test_the_limits_shared_with_picture_blocks_are_equal`
- AC3: `tests/test_dashboard_ideas_integration.py::test_the_map_document_carries_the_stored_data`,
  `::test_the_watermark_moves_with_the_list_of_records`
- AC4: `tests/js/map_view.test.js`: "with data the whole system and the inside of a part show the two tabs", "the stored
  data view: title, says, problems and the records by their rows, no button among them", "without rows the records are
  placed automatically; a `says` of none is not drawn"; `tests/js/pictures.test.js`: "SPEC-0808: the records of a
  project: a `where` of none is not drawn, empty rows place automatically"
- AC5: `tests/js/map_view.test.js`: "without data there are no tabs, and the records address says so with the way to the
  whole system", "the records address of a project without a map says what the map address says"
- AC6: `tests/js/map_view.test.js`: "the records address is written and read back, and is no part's address", "the records
  address opens directly and reloads, and Back and Escape leave it", "a list load keeps the stored data view and its
  sideways scroll; another view starts at the left"
- AC7: `tests/js/map_view.test.js`: "record text holding HTML shows as characters", "the script writes no markup and sets
  no style attribute"; `tests/test_dashboard_assets.py` (unchanged)
- AC8: `tests/test_dashboard_layout.py::test_the_stored_data_view_draws_every_link_and_never_scrolls_sideways` (its
  fixture list is this repository's own)
- AC9: `tests/test_picture_notes.py::test_the_role_texts_ask_for_what_the_design_says`
- AC10: `tests/test_system_map.py::test_the_repositorys_own_list_of_records`,
  `::test_the_schema_describes_the_list_of_records`

### As shipped (2026-12-27)

- Built to the Design. `ideas.js` and `app.css` needed no change: the map view recognizes the new address itself, and the
  existing tab and record box rules style the view. `tests/js/ideas.test.js` is unchanged for the same reason; the address,
  Back and `Escape` cases are in `tests/js/map_view.test.js`, which drives `ideas.js`.
- nightwright's records, checked against the code, needed no correction to *nightwright's list*.
- A link label over its limit is left out and the link kept. `rows` has no limit on the number of rows.
- "Square corners" is the 2px radius of `.bx.ent`. A `says` or `where` of "none" is not drawn, and empty `rows` means
  automatic placing.
- The post-merge check needs no built mockup page: the mockup's records, places and links are the `data` entry of
  `docs/design/spec-pictures/pictures.js`, and its box styles are in `pictures.css`.

## Clock Log

## Rollout / migration

No data moves. The tab appears after the running dashboard's first build with the new code and the merged list. A dashboard
still running the old code reads `_records.yaml` as an entry and lists format problems on the map until it restarts.

## Split remainders

None.

## Post-merge checks

- AC11 — passed 2026-12-27 — IDEA-1930-20261227-17e0 — open "System map" on the running dashboard, choose "Stored data" and compare with the page built by `docs/design/spec-pictures/build.py`. — evidence: 2026-12-27, live dashboard at 7f70b32: the Stored data tab has the same eight records, places, links and labels as the mockup page; checked at 1548 px and 390 px in light and dark; arrows and labels are readable and the page does not scroll sideways.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
