---
id: SPEC-0627
title: "Dashboard home: show the spec title next to the number on in-flight and delivered rows"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1562
tags: [dashboard]
parent: none
---

## Context

The dashboard home ([SPEC-0621](./0621-dashboard-home-status-line-first-in-flight-rows.md))
lists each campaign in flight as a flow card and each finished one in the delivered strip.
Both name the campaign only by `titleOf(r)` (`static/app.js`), which gives `SPEC-0626` or an
idea id. You cannot tell which work is which without opening each campaign.

The data is already in the snapshot. `queue.dashboard_payload` puts `spec_title` on the
`active`, `needs_you`, `conductor_handling`, `waiting` and `delivered` rows: the spec's
front matter title, or the idea's heading for an idea campaign with no spec yet
(`queue._spec_meta`). `flowcards.decorate` keeps every row key. The page drops the field:
`renderFlows` and `renderDone` copy selected keys into the objects they draw, and
`spec_title` is not one of them.

## Goals / Non-goals

**Goals**
- Every home row with a known title shows it next to the spec number or idea id.
- Long titles are cut visually, with the full text available on hover.
- The layout stays readable on narrow screens.

**Non-goals**
- No new or changed server field: `campaign.py`, `server.py`, `snapshot.py` and `queue.py`
  stay as they are.
- No change to the backlog, the decisions inbox, the campaign page, the roadmap, the
  cross-campaign flow page or the `nw queue` CLI views.

## Decision

The home page reads the existing `spec_title` row field and shows it, in normal weight,
beside the id on flow cards and delivered items. The title sits on the same line when there
is room and wraps below the id when there is not. CSS clamps it to a few lines; the DOM
keeps the full text and repeats it in a `title` attribute. A row without a title looks as it
does today.

## Design

**Label builder** (`static/app.js`). A module-level pure function `rowLabel(r)`, exported
in `module.exports`, returns `{ id, title }`:

- `id`: the string `titleOf(r)` returns today (label, falling back to spec id, then
  campaign id, then `-`; plus the spec id when it differs from the label). `labelOf` and
  `titleOf` move to module level, or `rowLabel` absorbs them; the text does not change.
- `title`: `r.spec_title` with runs of whitespace collapsed to one space and the ends
  trimmed. It is `""` when the field is missing, not a string, blank, or equal to `id`.
  It is never cut in JavaScript.

**Rows.** `renderFlows` and `renderDone` add `spec_title: r.spec_title` to the objects they
build. Those objects feed `flowSig` and `doneSig`, so a changed title (the idea heading
giving way to the spec title once the spec is written) redraws the row.

A non-empty title becomes `span.row-title` with `textContent` and the `title` attribute both
set to it. It is set only through `textContent` and `setAttribute`, never as markup.

- Flow card: a `span.row-head` holds `span.flow-title` (the `id`, as today) followed by the
  `row-title` span. It takes the place of the bare `flow-title` span as the card's first
  child. Being inside the card button, the title opens the campaign too.
- Delivered item: the first child of `.done-item` (the campaign link button, or the plain
  span when there is no campaign) gets the class `row-head`, and the `row-title` span is
  appended inside it. The state word and cost stay the item's second and third children.

**Styles** (`static/app.css`):

- `.row-head`: `display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 0.5rem;
  min-width: 0; max-width: 100%; text-align: left`.
- `.row-title`: `flex: 1 1 12rem; min-width: 0; font-weight: 400; overflow: hidden;
  overflow-wrap: anywhere; display: -webkit-box; -webkit-box-orient: vertical;
  -webkit-line-clamp: 3; line-clamp: 3`.
- At `min-width: 40rem` the clamp is 2 lines.
- `.done-item .row-title`: `max-width: 24rem`, so one long title does not take over the
  strip.

## Alternatives considered

- **Cut the string in JavaScript** (`…` after N characters): a fixed count is wrong at most
  widths and needs a second copy of the full text. CSS clamping follows the width.
- **A new server field with a heading fallback**: `spec_title` already does this.
- **Join the title into the `id` string**: it could not be styled or clamped separately.

## Acceptance criteria

- [x] An in-flight row (any of `needs_you`, `active`, `conductor_handling`, `waiting`) with
      a `spec_title` shows the id and, in a `span.row-title` in the same `row-head`, the
      title.
- [x] A delivered item with a `spec_title` shows it the same way, both with and without a
      campaign link; the state word and cost remain the second and third children.
- [x] An idea campaign with no spec yet shows its idea heading next to the idea id, taken
      from `spec_title` as the snapshot builder produces it.
- [x] A row whose `spec_title` is missing, `null`, blank, not a string or equal to the id
      has no `row-title` element and shows the same text as before this spec.
- [x] A very long title is present in full in both `textContent` and the `title` attribute.
- [x] `.row-title` is line-clamped with hidden overflow and breaks long words; `.row-head`
      wraps, so the title moves below the id on narrow screens without horizontal scrolling.
- [x] A later snapshot that changes only a row's `spec_title` updates the shown title, on
      in-flight rows and delivered items.
- [x] A title containing markup renders literally.
- [x] No file under `src/` other than `static/app.js` and `static/app.css` changes.

## Test plan

- **Automated tests** (`tests/js/page_logic.test.js`, run by
  `tests/test_dashboard_page_logic.py`):
  - `rowLabel`: title present; missing, `null`, blank, non-string and equal to the id all
    give `""`; whitespace and newlines collapsed; a 500-character title returned whole;
    `id` unchanged for a spec row, an idea row and a row whose label differs from its spec id.
  - Rendering: each of the four in-flight lists and the delivered strip (with and without
    `campaign`) produce `span.row-title` with matching `textContent` and `title` attribute;
    an untitled row has none; a markup title renders as text.
  - Redraw: a second snapshot differing only in `spec_title` replaces the title on a flight
    row and on a delivered item.
  - Real snapshot output: in the existing "flow cards on real snapshot output" test, each
    card whose row has a `spec_title` shows it, and at least one row has one. If the
    `seed_flow` fixture (`tests/fixtures/dashboard_data.py`) yields none, add a titled spec
    or an idea heading to it; one idea campaign without a spec must be among the titled rows.
- **CSS check** (`tests/test_dashboard_page_logic.py`, using its `declared()` helper):
  `.row-title` declares `overflow: hidden`, `overflow-wrap: anywhere` and a
  `-webkit-line-clamp`; `.row-head` declares `flex-wrap: wrap`. The module keeps its one
  existing speed-tier marker; no new test module is added, and
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** from the worktree, serve the dashboard with
  `uv run nw serve --dashboard` on a spare loopback port (not the running service's 8791)
  and open the home page with several campaigns in flight. Check that titles sit beside the
  ids, a long one is clamped and shows in full on hover, clicking a title opens its
  campaign, and at about 360 px width the title wraps below the id with no horizontal
  scroll. After merge, when the service on `127.0.0.1:8791` runs the new code, look at its
  home page once.
- **Regression guard:** run the affected tests with
  `python3 tools/affected_tests.py --run uv run pytest -q`; the existing SPEC-0610 and
  SPEC-0621 page tests pass unchanged.

### Test record (2026-12-22)

- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_flow_cards.py
  tests/test_dashboard_assets.py`: 42 passed (runs the node tests, including the real
  snapshot ones, none skipped).
- `uv run pytest -q tests/test_dashboard*.py tests/test_test_waits.py`: 649 passed, 3 skipped.
  The other modules that read the fixtures or page assets (`test_agentic_artifacts`,
  `test_flow_aggregate`, `test_flow_medians`, `test_flow_node_metrics`,
  `test_history_fixture`) with `tests/test_spec_lint*.py`: 321 passed.
- `python3 tools/affected_tests.py --run uv run pytest -q` (86 of 408 files): 2972 passed,
  3 skipped, 1 error. The error is the teardown time budget of `test_history_fixture.py`
  (21.5 s over 20 s) during this 20-minute run; the module alone gives 189 passed. The full
  suite is left to gating.
- `python3 tools/test_tiers.py --check`: exit 0. No new test module.
- Manual, pre-merge: `nw serve --dashboard --bind 127.0.0.1:18799` on a seeded throwaway data
  dir (`seed_flow` plus titled specs), driven in headless Chromium. At 1100 px the titles sit
  beside the ids, a 300-character one is clamped to 2 lines, every `title` attribute equals the
  full text, and a click on a title opens its campaign (`#/c/SPEC-0902-…`). At 360 and 320 px
  the title is below the id and `scrollWidth` equals the viewport width. The delivered strip
  was checked at 360 and 1100 px. The hover tooltip itself does not show in headless mode, so
  only the attribute was checked.
- Not done: the look at the service on `127.0.0.1:8791`, which is only possible after merge.
  The "Test plan executed" box under Definition of done covers everything but that step.

### As shipped

As designed, with two CSS rules added in `static/app.css`:

- `@media (max-width: 24rem) { .row-title { flex-basis: 100% } }`. With the 12rem basis alone,
  a short id and its title still shared a line at 360 px (a 204 px title column), while the
  Test plan expects the title below the id there.
- `button.camp.row-head { align-items: baseline; align-content: center }`: a linked delivered
  item is a `button.camp`, whose `align-items: center` outranks `.row-head`.

`rowLabel` absorbed `titleOf`; `labelOf` moved to module level. The `seed_flow` fixture gained
one idea campaign with no spec (`IDEA-0924`).

## Rollout / migration

No data or schema change. The page assets ship with the code; the running dashboard service
serves them once it runs the merged version.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
