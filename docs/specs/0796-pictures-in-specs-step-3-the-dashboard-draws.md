---
id: SPEC-0796
title: "Pictures in specs, step 3: the dashboard draws pictures and the system map"
short_title: "Dashboard draws pictures and the map"
status: proposed
owner: user
created: 2026-12-27
source_idea: IDEA-1894
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
depends_on: [SPEC-0787, SPEC-0788, SPEC-0780, SPEC-0790]
---

## Context

Specs and ideas can hold an `nw-picture` block ([SPEC-0787](./0787-pictures-in-specs-step-1-the-block-in-the-spec.md)), and an
idea's detail document already carries it as `picture` (`source`, `stage`, `part`, `pictures`). Projects can describe their
parts in `docs/specs/map/` ([SPEC-0788](./0788-pictures-in-specs-step-2-nightwright-s-system-map.md)). The ideas page reads
one idea in full ([SPEC-0790](./0790-ideas-page-read-one-idea-in-full.md)) but draws none of this.

The approved mockup is `docs/design/spec-pictures/`. Its boxes and map places are hand-picked. Real blocks and map files give
no positions, so the page has to place them (`layout.py` in that folder does it for agent-written pictures).

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The ideas page draws pictures and the system map, where they exist
    inside: Dashboard
    parts:
      - {name: Ideas page, mark: changed, says: Shows the part line and pictures, file: ideas_reader.js}
      - {name: Picture drawing, mark: new, says: "Places boxes, draws pictures and the map", file: pictures.js}
      - {name: Dashboard server, mark: changed, says: Hands out a project's map, file: server.py}
      - {name: Ideas data, mark: changed, says: Adds each map and the work on its parts, file: ideas_build.py}
      - {name: System map files}
    links:
      - [Ideas page, Picture drawing, calls]
      - [Ideas page, Dashboard server, asks]
      - [Dashboard server, Ideas data, serves from]
      - [Ideas data, System map files, reads]
```

## Goals / Non-goals

**Goals**
- An open idea shows which part its work belongs to, and its pictures or sketch, in one look, light and dark, on a desktop
  and a phone.
- A project with a system map shows it, with each part one click away and the work going on there.
- An idea or project without any of this looks as it does today.

**Non-goals**
- A change to the block format, its check, the map format or the map check.
- Screen mockups as a picture type, and the mockup's "pictures by agents" view.
- Telling agents to write pictures (SPEC-0791) and turning them on by default (IDEA-1910).
- boardwright's own map (IDEA-1896, a child of SPEC-0785). This spec shows any project's map.
- Pictures in the terminal app.

## Decision

The ideas page draws the block and the map itself, in a new script, `static/pictures.js`, built to the mockup. The page
places every box from the links alone. The ideas build adds each project's map and the ideas working on each part, and one
new route serves it. Nothing drawn is stored, and the content security policy does not change.

The mockup's "Stored data" tab of the map is left out: the map files hold no records.

## Design

### Data (`agentic/dashboard/ideas_build.py`, `ideas.py`, `server.py`)

- **Projects.** The build looks for a map in each project of its rows, with the root from
  `rules.resolve_research_context(cfg, project)` and `system_map.load_map(root)`. A project with no root, no map or no entry
  with a name has none. A map that cannot be read is logged and left out; it never fails the build.
- **Map document** (`nw.dashboard.map.v1`), one per project, in the build document under `maps`:
  - `project`, `title` (`"none"` when the map has none);
  - `entries`: for each entry with a name (the first of a duplicate name), `name`, `does`, `in`, `kind`, `uses`
    (only names of entries), `in_progress` and `built`;
  - `problems`: the number of format problems;
  - `unplaced`: `system_map.unplaced(root)` as path and line count (empty when it cannot be had).
- **Work on a part.** An idea belongs to the entry of its own project's map whose name equals its `picture.part`.
  `in_progress` lists the ids with a live run (SPEC-0780's definition). `built` lists the other ids whose state is Built,
  newest `built_at` first. Both list only that entry's ideas; the page adds up a main part. An idea without a block is
  counted nowhere.
- **List document.** It gains `maps`: the project keys that have a map.
- **Route.** `GET /api/ideas/map/<project>` (the name percent-decoded once) answers the map document with an `ETag`, `304`
  on a matching `If-None-Match`, `404` for a project without a map, and `503` as the other ideas routes do. It only looks
  the name up among the built maps; the name is never used as a path.
- **Freshness.** `ideas.watermark` also stats `docs/specs/map/*.yaml` of every configured project root (`outbox_targets`
  and nightwright's checkout). The unplaced list is as of the last build.

### Page files

- New `static/pictures.js` (`window.nwPictures`, `module.exports` under node): pure rules (layout, the map's two views,
  the stamp) and the drawing of pictures and map. It is added to `assets.ROUTES` and `index.html`.
- `ideas_reader.js` draws the part line and the pictures; `ideas.js` handles the map address and its request.
- Styles are the rules of the mockup's `pictures.css` that the pictures and map use, in `app.css`, scoped to the ideas view.
  Colors are the page's own tokens (`var(--…)`), so light, dark and a stored theme all apply.
- Nodes are made with `createElement`, `createElementNS` and text nodes: no `innerHTML`, `insertAdjacentHTML` or `style`
  attribute. Grid places and label positions are set through `element.style`. Author text is never used in a selector; boxes
  are found through a map from name to element.

### In an open idea

- **Part line**, under the title and above the progress line: "Part of `<part>`". With a map of the idea's project that has
  an entry of that name, the name is a link to the map with its main part selected; otherwise it is plain text.
- **Pictures**, at the top of the text column, above the summary. The first is shown: title, then "`<type>`. `<stamp>`.".
  Types read "Change to the design", "Data model" and "Order of events". The stamp is "Sketch, before the spec" for stage
  `sketch`, "As planned" for `planned` and "As built" for `built`. The second is a closed fold "Also: `<title>` `<type>`".
  It stays open across redraws of the same idea.
- **See it on the map**, on a design change whose `inside` the map can show: `system` opens the whole map, a main part with
  inner entries opens its inside, another entry opens the map with its main part selected.
- With no `picture` key there is no part line and no section. With `pictures: []` there is only the part line. No empty
  box, heading or placeholder is drawn.

### The three drawings (as `pictures-draw.js`)

- **Design change:** one box per part. A marked box is tinted and says New, Changed or Removed (removed: dashed, name struck
  through), and shows `says` and the last segment of `file`. When some part is marked, unmarked ones are dimmed and show only
  their name; when none is, every box shows what it has. Links are arrows with their label.
- **Stored data:** one square-cornered box per record with `where`, `fields` and its mark, and the links.
- **Order of events:** a column per actor; a `from`/`to` step is an arrow, an `at` step a note. A marked step is highlighted
  as in the mockup; a removed one is also struck through.

### Placing boxes

`layout(names, links, last)` is `layout.py` in JavaScript: rows by who uses whom (a cycle's back link is ignored for rows), a
source just above what it first uses, at most four boxes in a row, a short chain left to right, and the order in a row with
the fewest crossings. Columns count half boxes so a short row is centered. `last` names go in a final row. The same input
gives the same places. Arrows are drawn over the grid after measuring, with the mockup's lanes and label avoidance, and are
redrawn on resize, on opening a fold and after a redraw. A hidden drawing is skipped until it is shown.

### The map view

- **Address:** `#/ideas/map/<project>` and `#/ideas/map/<project>/<entry>`, both names percent-encoded. It takes the
  reader's place; on a phone it replaces the list. The back bar leads to the idea that was open, else to `#/ideas`. Escape
  does the same, and browser Back works.
- **Ways in:** the part line, "See it on the map", and a "System map" button beside the overview's heading: for the chosen
  project when it has a map; with all projects chosen, one button per project with a map, naming the project when there is
  more than one.
- **Whole system:** the entries with no `in` (an `in` that names no entry, or an inner entry, counts as none). Each shows
  its name, `does`, and "N in progress" when not zero, summed with its inner entries. `store` entries have square corners,
  `outside` entries are pale, sit in the last row and are not clickable. A link of an inner entry counts for its main part.
  Links of one pair and direction are one arrow, labeled from the main entry's own `uses` when it has one, else by the first
  by entry name. A link of a part to itself is left out.
- **Selected part:** the address names it. Its box is outlined and a panel below shows its name, `does`, "Open this part"
  when it has inner entries, "In progress" (or "Nothing right now.") and "Built lately" (at most five, summed; left out when
  empty). Ideas are links, as elsewhere on the page.
- **Inside a part:** "Open this part" shows "Inside `<name>`" with a "Whole system" button: its inner entries, and what they
  use or are used by, drawn pale under their main part's name. Inner entries are selectable in the same way. Its address is
  `#/ideas/map/<project>/<entry>/inside`, with `/<inner entry>` added for a selection.
- Below the drawing, only when they apply: a closed fold "Not placed yet (N files)" with paths and line counts, and the line
  "The map has N format problems (run `nw spec map`)".
- The page asks for the map when the view is open, and again when the list answers with a new `rev`, with the last tag.
  While loading it says "loading"; a 503 is retried after `Retry-After`; a 404 reads "`<project>` has no system map"; an
  unknown entry name shows the map with nothing selected.
- On a narrow screen a drawing scrolls sideways inside its own frame; the page never does.

## Alternatives considered

- **Fixed places written in the map files** — SPEC-0785 makes positions errors.
- **Drawing on the server as SVG** — text would not wrap or follow the theme, and the policy would need inline styles.
- **A graph library** — a new dependency and a second look, for drawings of at most a few dozen boxes.
- **The map inside the list document** — it would be sent to every reader of the list, open or not.

## Acceptance criteria

- [ ] An idea whose block has one picture shows the part line and that picture with its title, type and stamp; with two, the
      second is a closed fold that stays open across a redraw.
- [ ] `picture: none` shows only the part line; no block or a broken effective block shows neither, and leaves no empty
      element.
- [ ] A linked spec's picture reads "As planned" or "As built" by its status; an idea's sketch reads "Sketch, before the
      spec".
- [ ] All three types are drawn as described, including marks, links with labels, notes and removed items.
- [ ] `layout` gives the places of `layout.py` for the test's fixtures, puts `last` names in the final row, ends on cyclic
      links and gives the same result on a second call.
- [ ] Author text holding HTML shows as characters, and the new code uses no `innerHTML`, `insertAdjacentHTML` or `style`
      attribute. The content security policy is unchanged.
- [ ] A project with a map has a map document with its entries, uses, work per entry, unplaced files and problem count; the
      list names it in `maps`; the route answers 200, 304 and 404 as described.
- [ ] Editing a map file changes the ideas watermark.
- [ ] A project without a map has no `maps` entry, no "System map" button and a plain-text part line.
- [ ] The map view shows the main parts with their counts and rolled-up links; selecting a part shows its work; a part with
      inner entries opens to them; "Not placed yet" and the problem line appear only when not empty.
- [ ] Each way in opens the map at its address, and Back, Escape and the back bar leave it.
- [ ] In a browser at a phone width the page does not scroll sideways with a picture or the map open, and a marked box's
      colors differ between the light and dark themes.
- [ ] (post-merge) The live dashboard's pictures and nightwright's map look like the mockup in light and dark, on a desktop
      and a phone, with readable arrows and labels. Check: open an idea with a picture and the system map on the running
      dashboard and compare with the page built by `docs/design/spec-pictures/build.py`.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_map.py` (`pytestmark = pytest.mark.fast`): a fixture project with a map (inner, store and
    outside entries, a format problem, an unplaced file) and specs holding each type, two pictures, `picture: none`, no
    block and a broken block. It asserts the detail documents, the map document with its work lists, `maps`, the route's
    200, 304 and 404 (including a path-like name), the watermark, and a second project without a map.
  - New `tests/js/pictures.test.js`, run through `tests/test_dashboard_page_logic.py`, on `tests/js/fakedom.js`: `layout`
    against literal places taken from `layout.py`, each drawing, stamps, HTML in author text, the map's rolled-up views,
    the panel and the optional sections.
  - Extend `tests/js/ideas_reader.test.js` and `tests/js/ideas.test.js`: part line, fold kept on redraw, nothing added
    without a picture, map address, buttons, back and Escape, loading, 503 and 404.
  - Extend `tests/test_dashboard_layout.py` (add `pictures.js` to its scripts): a picture and the map at phone and desktop
    widths, in both themes. It is skipped where no Chromium is installed.
  - `tests/test_dashboard_assets.py`, `tests/test_dashboard_server_assets.py` and `tests/test_dashboard_packaging.py`
    cover the new script; extend them where they list assets.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** the post-merge criterion. Record its result, and the epic's comparison with the mockup, under
  `### Test record`.
- **Regression guard:** the existing ideas page tests pass unchanged except where they list assets or scripts; the project's
  gates pass.

## Rollout / migration

No data moves. The pictures and map appear when the dashboard runs the new code; specs and projects without them are
unchanged.

## Split remainders

- Stored data view of the whole system — the map's "Stored data" tab of the mockup: a source for a project's records, which the map files do not hold, and its drawing (project: Meta-Tools)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
