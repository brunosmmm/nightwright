---
id: SPEC-0796
title: "Pictures in specs, step 3a: the dashboard draws an idea's part line and pictures"
short_title: "Dashboard draws a spec's pictures"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1894
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
depends_on: [SPEC-0787, SPEC-0788, SPEC-0780, SPEC-0790]
---

## Context

Specs and ideas can hold an `nw-picture` block ([SPEC-0787](./0787-pictures-in-specs-step-1-the-block-in-the-spec.md)), and an
idea's detail document already carries it as `picture` (`source`, `stage`, `part`, `pictures`). The ideas page reads one idea
in full ([SPEC-0790](./0790-ideas-page-read-one-idea-in-full.md)) but draws none of this.

The approved mockup is `docs/design/spec-pictures/`. Its places are partly hand-picked. Real blocks give no positions, so the
page has to place the boxes (`layout.py` in that folder does it for agent-written pictures).

This is the first of two parts of IDEA-1894. It draws what an open idea holds. The system map view is the second part (see
*Split remainders*).

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The ideas page draws the pictures of a spec or idea that has them
    inside: Dashboard
    parts:
      - {name: Ideas page, mark: changed, says: Shows the part line and pictures, file: ideas_reader.js}
      - {name: Picture drawing, mark: new, says: Places the boxes and draws each picture, file: pictures.js}
      - {name: Dashboard server}
      - {name: Ideas data}
    links:
      - [Ideas page, Picture drawing, calls]
      - [Ideas page, Dashboard server, asks]
      - [Dashboard server, Ideas data, serves from]
```

## Goals / Non-goals

**Goals**
- An open idea shows which part its work belongs to, and its pictures or sketch, in one look, light and dark, on a desktop
  and a phone.
- An idea without a block looks as it does today.

**Non-goals**
- A change to the block format or its check.
- Screen mockups as a picture type, and the mockup's "pictures by agents" view.
- Telling agents to write pictures (SPEC-0791) and turning them on by default (IDEA-1910).
- Pictures in the terminal app.

## Decision

The ideas page draws the block itself, in a new script, `static/pictures.js`, built to the mockup. The page places every box
from the links alone. It uses the `picture` key the detail document already has: the server and the build do not change.
Nothing drawn is stored, and the content security policy does not change.

## Design

### Page files

- New `static/pictures.js` (`window.nwPictures`, `module.exports` under node): pure rules (layout, the stamp) and the drawing
  of pictures. It is added to `assets.ROUTES`, and to `index.html` before `ideas_reader.js`.
- `ideas_reader.js` draws the part line and the pictures through it.
- Styles are the rules of the mockup's `pictures.css` that the part line and pictures use, in `app.css`, scoped to the ideas
  view. Colors are the page's own tokens (`var(--…)`), so light, dark and a stored theme all apply.
- Nodes are made with `createElement`, `createElementNS` and text nodes: no `innerHTML`, `insertAdjacentHTML` or `style`
  attribute. Grid places and label positions are set through `element.style`. Author text is never used in a selector; boxes
  are found through a map from name to element.

### In an open idea

- **Part line**, under the title and above the progress line: "Part of `<part>`", as plain text.
- **Pictures**, at the top of the text column, above the summary. The first is shown: title, then "`<type>`. `<stamp>`.".
  Types read "Change to the design", "Data model" and "Order of events". The stamp is "Sketch, before the spec" for stage
  `sketch`, "As planned" for `planned` and "As built" for `built`. The second is a closed fold "Also: `<title>` `<type>`".
  It stays open across redraws of the same idea.
- With no `picture` key there is no part line and no section. With `pictures: []` there is only the part line. No empty
  box, heading or placeholder is drawn.
- A block's `inside` draws nothing here.

### The three drawings (as `pictures-draw.js`)

- **Design change:** one box per part. A marked box is tinted and says New, Changed or Removed (removed: dashed, name struck
  through), and shows `says` and the last segment of `file`. When some part is marked, unmarked ones are dimmed and show only
  their name; when none is, every box shows what it has. Links are arrows with their label.
- **Stored data:** one square-cornered box per record with `where`, `fields` and its mark, and the links.
- **Order of events:** a column per actor; a `from`/`to` step is an arrow, an `at` step a note. A marked step is highlighted
  as in the mockup; a removed one is also struck through.

### Placing boxes

`layout(names, links)` is `layout.py` in JavaScript: rows by who uses whom (a cycle's back link is ignored for rows), a source
just above what it first uses, at most four boxes in a row, a short chain left to right, and the order in a row with the
fewest crossings. Columns count half boxes so a short row is centered. The same input gives the same places.

Arrows are drawn over the grid after measuring, with the mockup's lanes and label avoidance, and are redrawn on resize, on
opening a fold and after a redraw. A hidden drawing is skipped until it is shown. On a narrow screen a drawing scrolls
sideways inside its own frame; the page never does.

## Alternatives considered

- **Drawing on the server as SVG** — text would not wrap or follow the theme, and the policy would need inline styles.
- **A graph library** — a new dependency and a second look, for drawings of at most ten boxes.

## Acceptance criteria

- [x] An idea whose block has one picture shows the part line and that picture with its title, type and the stamp of its
      stage; with two, the second is a closed fold that stays open across a redraw.
- [x] A detail with `pictures: []` shows only the part line; one without `picture` shows neither, and leaves no empty
      element.
- [x] All three types are drawn as described, including marks, links with labels, notes and removed items.
- [x] `layout` gives the places of `layout.py` for the test's fixtures, ends on cyclic links and gives the same result on a
      second call.
- [x] Author text holding HTML shows as characters, and the new code uses no `innerHTML`, `insertAdjacentHTML` or `style`
      attribute. The content security policy is unchanged.
- [x] The dashboard serves `pictures.js`, and `index.html` loads it before `ideas_reader.js`.
- [x] In a browser, each link of the test's fixtures has its arrow and label, the page does not scroll sideways at a phone
      width, and a marked box's colors differ between the light and dark themes.
- [x] (post-merge) The live dashboard's pictures look like the mockup in light and dark, on a desktop and a phone, with
      readable arrows and labels. Check: open an idea with a picture on the running dashboard and compare with the page built
      by `docs/design/spec-pictures/build.py`.

## Test plan

- **Automated tests:**
  - New `tests/js/pictures.test.js`, run through `tests/test_dashboard_page_logic.py`, on `tests/js/fakedom.js`: `layout`
    against literal places taken from `layout.py` (a chain, a wide row, a cycle), each drawing with its marks, and HTML in
    author text.
  - Extend `tests/js/ideas_reader.test.js`: part line, stamps, one and two pictures, the fold kept on redraw, `pictures: []`
    and no `picture`.
  - Extend `tests/test_dashboard_layout.py` (add `pictures.js` to its scripts): each type at phone and desktop widths, in
    both themes. It is skipped where no Chromium is installed.
  - `tests/test_dashboard_assets.py`, `tests/test_dashboard_server_assets.py` and `tests/test_dashboard_packaging.py`
    cover the new script; extend them where they list assets.
- **Manual verification:** none before merge. The post-merge criterion compares the live pictures with the mockup.
- **Regression guard:** the existing ideas page tests pass unchanged except where they list assets or scripts; the project's
  gates pass.

### Test record (2026-12-27)

- AC1: `tests/js/ideas_reader.test.js::an open idea: the part line under the title, the picture above the summary, its stage stamped`
  and `::two pictures: the second is a closed fold that stays open across a redraw`.
- AC2: `tests/js/ideas_reader.test.js::\`pictures: []\` draws only the part line; no \`picture\` draws neither and nothing empty`.
- AC3: `tests/js/pictures.test.js::a design change: …`, `::with no mark every box shows what it has …`,
  `::stored data: …`, `::order of events: …`, `::every link has its arrow and label: …`.
- AC4: `tests/js/pictures.test.js::layout: a chain goes left to right, …` and `::layout ends on cyclic links, …`.
  The port also matched `layout.py` on 400 random graphs (a one-off check, not committed).
- AC5: `tests/js/pictures.test.js::HTML in author text shows as characters; …`,
  `tests/test_dashboard_assets.py::test_app_js_forbidden_tokens[pictures.js]` and `::test_csp_is_one_line_and_exact`.
- AC6: `tests/test_dashboard_server_assets.py::test_pictures_script_is_served_and_loaded_before_the_reader`.
- AC7: `tests/test_dashboard_layout.py::test_pictures_have_their_arrows_fit_a_phone_and_follow_the_theme`
  (run here with a headless Chromium; skipped where none is installed).
- Fold, resize and hidden drawings: `tests/js/pictures.test.js::opening the second fold draws its arrows and labels, …`,
  `::a second wire replaces the arrows; …` and `tests/js/ideas_reader.test.js::the arrows are drawn once the idea is on the page, and again on resize`.

Run: `uv run pytest` on `test_dashboard_layout.py`, `test_dashboard_page_logic.py`, `test_dashboard_assets.py`,
`test_dashboard_server_assets.py` and `test_dashboard_packaging.py` (all pass after the last fixes; the layout file's
tests that open no idea were not repeated after the final media-query edit), and `node --test` on
`tests/js/pictures.test.js`, `ideas_reader.test.js` and `ideas.test.js`. Screenshots of both themes, desktop and phone,
were looked at. The affected tests are left to gating.

### As shipped

As designed, with these differences:

- A chain (boxes left to right) takes 11rem a box, not the mockup's 14rem, so three boxes fit the text column at
  1440 px. In a narrower column it scrolls sideways inside its frame; on a phone it keeps 14rem.
- Where two parts of a chain link to each other, the way back runs above the way there; in the mockup they overlapped.
- Every drawing sits in its own scrolling frame, the second (folded) one too.
- `tests/test_dashboard_assets.py::test_no_external_urls_in_any_file` now exempts the SVG namespace in `pictures.js`,
  as it does for `flow.js` and `app.js`.

## Rollout / migration

No data moves. The pictures appear when the dashboard runs the new code; ideas without a block are unchanged.

## Split remainders

- IDEA-1929 — Pictures in specs, step 3b: the dashboard shows a project's system map — each project's map and the ideas working on each
  part in `ideas_build.py`, `maps` in the list document, `GET /api/ideas/map/<project>`, map files in the watermark; the map
  view (whole system, selected part, inside a part, not placed yet, format problems) with its addresses, drawn by
  `pictures.js` to the mockup; the part line as a link, "See it on the map" and the "System map" button. Work built lately is
  chosen by the row's `bucket` `built` (no idea state is called Built), and `uses` keeps its link labels. It has its own
  post-merge comparison of the map with the mockup. (needs: this) (project: Meta-Tools)
- IDEA-1930 — Stored data view of the whole system — the map's "Stored data" tab of the mockup: a source for a project's records, which
  the map files do not hold, and its drawing (needs: Pictures in specs, step 3b: the dashboard shows a project's system map)
  (project: Meta-Tools)

## Post-merge checks

- AC8 — passed 2026-12-27 — IDEA-1894-20261227-e995 — open an idea with a picture on the running dashboard and compare with the page built by `docs/design/spec-pictures/build.py`. — evidence: 2026-12-27, live dashboard at 23294c9 (after IDEA-1933 / SPEC-0801): IDEA-1895, IDEA-1894 and IDEA-1844 on a 390 px phone, IDEA-1895 also in dark there, and IDEA-1895 on the desktop in light and dark (at 03a995b): the mockup's look, arrows and labels readable, no sideways scrolling.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
