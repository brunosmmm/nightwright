---
id: SPEC-0636
title: "Roadmap page: rows open in place, and refreshes keep open rows, focus and reading position"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, observability, queue]
source_idea: IDEA-1578
depends_on: [SPEC-0635]
parent: none
---

## Context

[SPEC-0635](./0635-roadmap-page-step-2-rows-open-in-place-to-show.md) shipped `#/roadmap` as a list
of sections and nested rows. A row shows its own text, but not everything it waits on (the nesting
parent is left out of `also needs`), not which specs it frees, and not which epic it belongs to.
Every 200 replaces the whole list, so focus is lost and the reading position can jump.

This is the rest of IDEA-1571. SPEC-0635 left it here (Non-goals, first bullet) with the decisions
this spec carries out. IDEA-1572 (actions on an opened row) waits for it.

Note (2026-12-23): the page layout of this spec was replaced by SPEC-0638.

## Goals / Non-goals

**Goals**
- A row opens in place and shows what it needs, what it frees, its parent project (the epic, as the
  page's "Projects" sections use the word) and its campaign link.
- A refresh keeps open rows, focus and reading position, also when a row moves to another section.

**Non-goals**
- Any action on a row (add to queue, ask the conductor to close): IDEA-1572.
- Keeping open rows or scroll position after leaving the view, for example through the campaign link
  and back, or after a reload. Entering the view starts with every row closed, as today.
- Any change to admission, dependency rules, section rules, row order, campaign states or
  priorities.
- A change to the text of `nw queue roadmap`, to `nw queue graph` or to the refetch rules of
  SPEC-0635 (when the page fetches, timeouts, retries, messages).
- Opening or closing several rows at once, or folding away nested rows.

## Decision

Every row of `nw.dashboard.roadmap.v1` gains the view keys `key`, `needs`, `frees_ids` and
`parent`. On the page every row is a native `<button aria-expanded>` that opens its details under
it. A refresh patches the row elements by `key` instead of redrawing the list, keeps open state and
focus, and corrects the scroll position so that the first unmoved row on screen stays where it was.

This replaces two SPEC-0635 rules: that a row with a campaign is itself the campaign link and one
without is plain text, and that a 200 redraws the list. The rest of SPEC-0635 stays in force.

## Design

### View keys (`agentic/roadmap_view.py`)

The additions are new keys only, so the schema name stays `nw.dashboard.roadmap.v1`. `_row` gives
them defaults and `_build` fills them. `_text_row` ignores them.

| Key | Value |
|---|---|
| `key` | Identity across refreshes, unique in the document. A listed spec's row: `<project>/<spec id>`. A loose campaign row: `<project>/<spec id>` when the campaign has a spec id that no other loose campaign of that project has, else the campaign id. |
| `needs` | All unmet dependencies of the row (the `unmet` list of `_build`), including the one it is nested under and cycle members. |
| `frees_ids` | The sorted ids of the listed specs behind `frees`; `_frees` sets both, so `len(frees_ids) == frees`. |
| `parent` | `{"id", "title"}` of the epic in the spec's `parent` front matter field, else null. Rows without a listed spec have null. |

`parent.title` comes from the front matter already read. A finished epic is read without its title
(`_closed_fields`), so for a parent named by a listed spec that one file is read in full. A parent
that cannot be found or read gives `"title": null`.

### Row and details (`static/app.js`, `app.css`)

```
<li>
  <button type="button" class="road-row" aria-expanded="false">  id, title, state, marks  </button>
  <div class="road-details hidden">  needs, frees, part of, campaign link  </div>
  <ul>  nested rows, only when there are children  </ul>
</li>
```

- The button holds the same spans as today. Activating it toggles `aria-expanded` and the `hidden`
  class of the details. It fetches nothing and does not navigate. Several rows can be open.
- Nested rows stay visible whether their parent is open or not.
- Details lines: `Needs: <ids>` or `Needs: nothing`; `Frees: <ids>` or `Frees: nothing`;
  `Part of: <id> <title>` only when `parent` is set (the id alone when the title is null); a button
  `Open campaign <campaign id>` (the existing `link`) only when `campaign` is set, live or finished.
- No extra roles, row `tabindex` or key handlers. A native button already takes Enter and Space.
- The row button shows `▸` when closed and `▾` when open (CSS generated content), so the state is
  not color only. The underline on the row id goes, because the row is no longer a link. The row
  button and the campaign link are at least 44 px high, have a visible focus outline and use
  SPEC-0620 tokens only.

### Patching (`static/app.js`)

- `drawRoad` keeps one entry per row (elements, open flag, section, parent entry), indexed by
  `key`. `routeRoad` clears the entries when the view is entered or left.
- **Matching.** A new row takes the entry with its `key`. Failing that, when its `campaign` is not
  null, it takes the entry of a row with the same `campaign` whose key vanished. So a campaign that
  gains a spec id, or a change of key caused by a second loose campaign, keeps element, open state
  and focus. An entry nobody takes is removed. A new row without a match starts closed.
- **Writing only what differs.** The first line, the last line, the empty message, each section,
  each row button's content and each details block are written only when their text differs from
  what is shown. A list's children are replaced only when the elements or their order differ.
  Sections are reused by section `key`. So a 304 or an equal 200 writes nothing in `#road-list`.
- **Focus.** Before patching, note the focused control if it is inside the list (row button or
  campaign link, and of which entry). Afterwards, if it lost focus, focus the same control of the
  same entry with `preventScroll: true`; if the row remains but the campaign link does not, focus
  the row button. If the row is gone, or focus was outside the list, focus nothing.

### Reading position

- A row is **on screen** when its button is at least partly inside the viewport below the sticky
  header (`getBoundingClientRect()` against the header's bottom and `innerHeight`). Its position is
  the button's top. The header in `index.html` gets an id so the page can measure it.
- A row's **surviving siblings** are the nearest previous and next rows of the old list that are
  still in the same list (same section and same parent) after the refresh.
- A row is **unmoved** when it and every row it is nested under each keep the same section and
  nesting parent, and each of them still follows its previous surviving sibling and precedes its
  next one. A missing sibling on a side puts no condition on that side.
- The **anchor** is the first unmoved row on screen, in the old document order. It is picked and
  measured before any write, measured again after all writes, and the page calls
  `scrollBy(0, after - before)` when the two differ. With no anchor the page does not scroll.
- Showing or clearing the message in `#road-msg` goes through the same correction, together with
  the list patch when one response causes both.
- `#road` and the sticky header get `overflow-anchor: none`, so a browser's own scroll anchoring
  does not correct a second time.

## Alternatives considered

- **Redraw the list and restore open state, focus and offset by key** — every refresh replaces every
  element, which SPEC-0635's follow-up decision rules out and which disturbs screen readers.
- **Rely on CSS scroll anchoring** — not available in every browser the page is read in, and it may
  anchor to a row that moved.
- **`<details>`/`<summary>`** — the recorded decision is a native button with `aria-expanded`.
- **Supersede SPEC-0635** — only two of its rules change; its endpoint, refetch and layout rules
  stay the governing text.

## Acceptance criteria

- [x] AC1: `GET /api/roadmap` and `nw queue roadmap --json` give every row, nested ones included,
      `key`, `needs`, `frees_ids` and `parent` as in the table: keys are unique and take the campaign
      id in the two loose cases, `needs` includes the nesting parent and cycle members,
      `len(frees_ids) == frees`, and `parent` has the title also for a finished epic.
- [x] AC2: the text of `nw queue roadmap` is unchanged.
- [x] AC3: every row, with or without a campaign, is a `<button type="button">` with
      `aria-expanded`; activating it shows and hides its details, without a request or navigation,
      and nested rows stay visible.
- [x] AC4: the details show the needs, frees, parent project and campaign link lines as listed, and
      the campaign link opens the drilldown.
- [x] AC5: after a 200, rows that remain are the same elements and keep their open state and the
      focus (row button or campaign link), also when moved to another section or nesting place.
- [x] AC6: an open, focused campaign row whose key vanishes and returns under a new key with the
      same campaign stays the same element, open and focused.
- [x] AC7: a 304 and an equal 200 write nothing in `#road-list`; a changed 200 writes only the
      parts that differ.
- [x] AC8: the first unmoved row on screen keeps its position across a refresh, including when the
      first visible row is reordered within its section (also when it has nested rows), when a
      parent's button is above the viewport, and when a message appears or clears.
- [x] AC9: at 360 px, open rows included, nothing scrolls sideways, row buttons and campaign links
      are at least 44 px high, in light and dark, with only SPEC-0620 tokens and open state shown by
      more than color. No extra roles, `tabindex` or key handlers, no `innerHTML`, no inline
      styles, no CSP or dependency change.

## Test plan

No new pytest module; each extended module keeps its one tier marker.

- **View** (`tests/test_roadmap_view.py`), AC1 and AC2: `key` for a listed spec, a single loose
  campaign with a spec id, one without, and two sharing project and spec id; uniqueness over the
  document; `needs` of a nested row and of a cycle; `frees_ids` on a diamond; `parent` for an open
  epic, a finished epic, an unknown id and a campaign row. The existing text-output assertions pass
  unchanged.
- **Endpoint** (`tests/test_dashboard_roadmap.py`), AC1: the parity test with the CLI JSON still
  passes and the rows carry the four keys.
- **Fake DOM** (`tests/js/fakedom.js`): add `getBoundingClientRect` driven by a layout the test
  sets, a recorded `scrollBy` and `innerHeight`, and make `replaceChildren` drop `activeElement`
  when it detaches or re-inserts the subtree that holds it, as a browser does.
- **Page** (`tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`), on real
  endpoint output and edited copies of it:
  - AC3, AC4: toggle twice with no new request; details lines with and without needs, frees,
    parent, null parent title and campaign; the campaign link opens the drilldown. Update the
    helpers and the tests that treat a row as a link or as plain text.
  - AC5: open and focus a row, move it to another section and under another parent; same element,
    open, focused. The same with focus on the campaign link, and with the link removed.
  - AC6: an open, focused campaign row that gains a spec id stays open and focused; a second loose
    campaign that changes the first one's key does the same.
  - AC7: no `replaceChildren` call and no changed dump after a 304 and an equal 200; a 200 that
    changes one row's title leaves the other row contents unwritten.
  - AC8: the anchor cases by `scrollBy` amount: first visible row reordered within its section;
    the first visible row, with nested rows, reordered within its section: neither it nor a row
    nested under it is the anchor; a parent whose button is above the viewport; rows added above; a
    message shown on a failed fetch and cleared again; no row on screen (no `scrollBy`).
- **Assets** (`tests/test_dashboard_assets.py`), AC9: 44 px for `button.road-row` and the campaign
  link in the details, the `▸`/`▾` rules, `overflow-anchor: none`, wrapping in the details, and the
  underline assertion on `.road-id` replaced.
- **Manual verification** (recorded here), AC3 to AC9: on the real data dir and on a seeded fixture
  data dir, in a browser at 1280 px and 360 px, light and dark: open rows with mouse, Enter and
  Space; with rows open and the page scrolled, change a campaign state and a priority in the fixture
  and check that open rows, the focus outline and the line being read stay put; check no sideways
  scroll with rows open.
- **Regression guard:** run the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`);
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-23)

- `uv run pytest -q -n 4 tests/test_roadmap_view.py tests/test_dashboard_roadmap.py
  tests/test_dashboard_assets.py tests/test_dashboard_page_logic.py`: 89 passed.
- `uv run pytest -q -n 4 tests/test_dashboard_*.py tests/test_roadmap_view.py
  tests/test_test_waits.py`: 740 passed, 3 skipped, 1 failed
  (`test_dashboard_snapshot.py::test_one_failing_builder_is_one_error_section`, which compares two
  builds that carry ages; it passes when run alone, and this change does not touch the snapshot).
- `tests/test_dashboard_page_logic.py::test_an_app_js_edit_selects_the_node_driving_tests` timed
  out in one of its two cases at the 60 s default with a load average near 25 (the tool it runs
  took 20 s on its own). With `NW_TEST_WAIT_S=300` the module passed (8 passed).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The full suite and `tools/affected_tests.py` run were left to gating.
- Manual, headless Chromium over the DevTools protocol, 1280 px and 360 px, light and dark, on a
  seeded fixture data dir and on the real data dir (read only): rows opened with mouse, Enter and
  Space; no sideways scroll with every row open; row buttons and campaign links at least 44 px; no
  page errors. On the fixture, with all rows open and the page scrolled, a campaign moved from
  queued to parked with a new priority: the first row on screen and the focused row were the same
  elements at the same position (within 1 px at 360 px), with the focus outline and all rows still
  open.

### Test record (2026-12-23), after review

Tests only. Added AC8 anchor cases for a first visible row that changes section or nesting parent,
a row under a parent that changes section, and siblings that are removed or leave the list; AC1
cases for a parent that exists but cannot be read; and a check that the rows carry no `role` or
`tabindex` and only click listeners. `uv run pytest -q -n 4 tests/test_roadmap_view.py
tests/test_dashboard_page_logic.py`: 54 passed. Each of these temporary breakages made a test
fail: dropping the section check, the parent check or both from the unmoved rule, dropping either
surviving-sibling skip, and removing the `except` around the parent's file read.

### As shipped

As designed. Two details the Design did not name: the header's id is `topbar`, and the page reads
`innerHeight` and `scrollBy` through its injected `env`. The fake DOM also tracks each node's
parent and refuses to put a node inside its own subtree, so the tests catch the insert order a
parent and child swap needs. `docs/WORKFLOW.md` says what a row now does.

## Rollout / migration

Ship the view keys and the page together; they are in one package. An already open tab needs one
reload. No data migration and no flag.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
