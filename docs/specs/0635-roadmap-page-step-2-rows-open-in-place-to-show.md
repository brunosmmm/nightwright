---
id: SPEC-0635
title: "Roadmap page: a list of unfinished specs whose rows open in place, with live updates that never jump or lose focus"
status: proposed
owner: user
created: 2026-12-22
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, observability, queue]
source_idea: IDEA-1571
depends_on: [SPEC-0632, SPEC-0620]
supersedes: [SPEC-0612]
---

## Context

The human approved a redesign of the dashboard's `#/roadmap` page in three steps. Step 1
([SPEC-0632](./0632-roadmap-page-step-1-replace-the-dependency.md), IDEA-1570) built the data: the
`nw.dashboard.roadmap.v1` view and `nw queue roadmap`. It left the page to a follow-up spec and
recorded the approved page design and review decisions under its Non-goals.

That follow-up was never written. `/api/roadmap` still serves the `nw.queue.graph.v1` graph and the
page still draws the [SPEC-0612](./0612-flow-v4-queue-roadmap-by-dependency-depth.md) diagram. This
step (IDEA-1571) asks for rows that open in place, and there are no rows yet. **This spec therefore
carries both the list page left over from SPEC-0632 and the step 2 behavior.** They are one change to
the same code, and step 3 (IDEA-1572, actions in an opened row) waits on it.

## Goals / Non-goals

**Goals**
- The roadmap page is the SPEC-0632 list, readable on a phone and a desktop.
- A row opens in place to show what it needs, what it frees, its parent project (epic) and a link
  to its campaign.
- A live update never moves what the reader is looking at, never drops focus and never closes a row.

**Non-goals**
- Any action on a row (add to queue, ask the conductor to close): IDEA-1572.
- Any change to admission, dependency rules, section rules, campaign states or priorities.
- A change to `nw queue graph`, `nw.queue.graph.v1` or the text output of `nw queue roadmap`.
- A project filter, a diagram toggle, finish dates, or listing finished specs or ideas.
- Remembering open rows or scroll position across a page reload, or restoring the scroll position
  after following a link to another view.

## Decision

`GET /api/roadmap` serves `nw.dashboard.roadmap.v1` through one cache, and the page draws it as a
list of sections and rows. The diagram, its legend, the depth columns, the cycle list and the
project selector are deleted. Each row is a native `<button aria-expanded>` that shows or hides its
details. A refresh patches the existing row elements by a stable key instead of redrawing the list,
then puts focus and the reading position back. This supersedes SPEC-0612 for the page and the
endpoint; its `nw queue graph` fields (`depth`, `ready`, `edges[].met`, `projects`) stay in force.

## Design

### View additions (`agentic/roadmap_view.py`)

The schema stays `nw.dashboard.roadmap.v1`; every row gains four keys, and no existing key changes.

| Key | Value |
|---|---|
| `key` | identity across refreshes: `<project>/<spec id>`; the campaign id for a row with no spec id, and for loose campaigns that share a project and spec id |
| `needs` | ids of all unmet dependencies, including the one the row is nested under, in dependency order |
| `frees_ids` | sorted ids of the listed specs that wait on this row, directly or through others; its length equals `frees` |
| `parent` | `{"id", "title"}` of the spec's `parent` epic, or `null`; `title` is `null` when the view did not read it (a finished or missing epic) |

A campaign row whose spec is not yet on the base checkout gets the same `key` as the listed row it
becomes. Two builds over unchanged data must give identical JSON, so that the `ETag` holds.

### Server (`agentic/dashboard/roadmap.py`, `server.py`)

- One `SnapshotCache` whose builder returns the `roadmap_view.build` document, its JSON bytes and
  their hash. It replaces the per-project `RoadmapCache`. The `?project=` query is ignored.
- Unchanged from SPEC-0612: the Host/Origin, identity and method checks, `ETag` and 304, 503 with
  the error when the builder raises, expiry together with the snapshot cache, no work without a
  request, and no writes. `max_stale_s` still picks up spec-file and ideas-file edits.

### Page (`static/index.html`, `app.js`, `app.css`, `flow.js`)

The only route is `#/roadmap`; an old `#/roadmap/<project>` link shows the same list.
`renderRoadmap` and every `.road-*` rule that only the diagram used are removed; `flow.js` keeps its
other exports.

- **First line:** `R running · F free slots · Q queued` (`nothing queued` when Q is 0). **Last
  line:** the finished count and the open ideas count (`unknown` when `ideas` is null).
- **Sections:** one `<section>` with a heading per document section, in document order. Rows are
  `<li>` items of a `<ul>`; `children` are a nested `<ul>` under their row, always visible.
- **Row button** (`type="button"`): the id, the full title (wraps, never cut), a status word and,
  when they apply, `Frees N`, the project when not the internal one, `queued` on a nested queued
  row, `also needs …`, `cycle with …`, `parked: <reason>`, the hold line, `blocked: …`,
  `ticked, not closed`, `F/T parts finished` and the note. The status word is the campaign state
  for a live campaign, else the spec status, as `nw queue roadmap` prints it.
- **Details** (a sibling of the button, `hidden` when closed, named by `aria-controls`):
  - `Needs`: each id in `needs`, with its title when that row is in the list; `nothing` when empty.
  - `Frees`: each id in `frees_ids`, with titles the same way; `nothing` when empty.
  - `Project`: the parent epic's id and title; `no parent project` when `parent` is null.
  - `Campaign`: a link to `#/c/<campaign>` when `campaign` is set, live or finished; no line
    otherwise.
- Keyboard and screen readers rely on the native button and link. No `role` attribute, no
  `tabindex` on rows and no key handlers are added.

### Live updates

The page fetches on entering the view, when the snapshot `rev` changes, every 60 s while the view is
open and visible, and when a hidden tab becomes visible again. It sends no request and keeps no
timer while the view is closed, and drops a response that arrives after the view was left. A `rev`
change during a request causes one more request after it. After a `rev`-triggered response, 200 or
304, one retry follows 6 s later, because the server's cache may not have looked again yet.

A 304 changes nothing in the DOM. A 200 is patched:

1. Row and section elements are kept in a map by `key`. A row's text is written only where it
   differs; an element is inserted or moved only when its place differs. New rows are created
   closed, and rows and sections that left are removed. A document equal to the shown one writes
   nothing.
2. The set of open keys is kept apart from the DOM and applied to every row, so a row stays open
   when it moves to another section or under another row. It also survives leaving and re-entering
   the view. A key that left the document is dropped.
3. **Focus.** If focus was on a row's button or on an element in its details, it returns to the same
   control of the same row with `focus({preventScroll: true})`, since moving an element blurs it.
   If that row left (or the focused control is gone, in which case the row's button takes it), focus
   goes to the next surviving row in the old order, else the previous one, else the page heading.
   Focus outside the list is never touched.
4. **Scroll.** Before patching, the page notes the rows on screen and their viewport tops. After
   patching, it takes the first of them that still exists in the same section under the same row,
   and calls `scrollBy` with the difference of its top. The view does not follow a row that moved
   away. With no such row the scroll position is left alone. `#road` sets `overflow-anchor: none`
   so the browser does not correct a second time.

A failed fetch shows a message in the existing status area, keeps the list and open rows, and goes
through the same scroll correction. Before the first response the area says it is loading; a
document with no sections says there is no unfinished work.

### Phone, color, CSP

As in IDEA-1570: no sideways scroll at 360 px (long ids, titles and reasons wrap), row buttons and
detail links at least 44 px high, light and dark, SPEC-0620 color tokens only, color never the only
cue (state and marks are words; open state is a `+` / `−` glyph hidden from screen readers, which
get `aria-expanded`). A visible focus outline. All text enters through `textContent`, styling is by
class, no `innerHTML`, no inline styles; the CSP is unchanged.

## Alternatives considered

- **Block until a separate list-page spec exists** — no idea or spec holds that page, so steps 2 and
  3 would stall on work already approved.
- **Redraw the list and restore state afterwards** — loses focus and causes layout jumps even when
  one row changes.
- **`<details>`/`<summary>`** — the approved design asks for a button with `aria-expanded`.
- **Follow the focused row when it moves** — the page would jump under the reader.
- **Derive `needs` and `frees` in the browser** — the tree does not carry transitive waiters for
  never-nested or cycle rows, and the rules belong in the view (SPEC-0632).

## Acceptance criteria

- [ ] Every row of the view has `key`, `needs`, `frees_ids` and `parent` as the table defines; keys
      are unique in a document; two builds on unchanged data give identical JSON; the text output
      of `nw queue roadmap` is unchanged.
- [ ] `GET /api/roadmap` returns the document of `nw queue roadmap --json`, with or without
      `?project=`, builds once for repeated requests on unchanged data, answers 304 to its own
      `ETag`, 503 when the builder raises, refuses as before, and writes nothing.
- [ ] A spec-file-only edit appears after `max_stale_s`.
- [ ] The page shows the first line, the sections and rows in document order with children nested,
      each row's fields as listed, the two final counts, and the loading and empty messages.
- [ ] The diagram, legend, depth columns, cycle list, project selector and their code and tests are
      gone; `nw queue graph` output is unchanged.
- [ ] A row is a native button whose `aria-expanded` matches the visibility of its details; the
      details show needs, frees, parent epic and, only with a campaign, a link to its drilldown;
      no `role`, row `tabindex` or key handler is added.
- [ ] After a refresh that adds, removes and moves rows, including a move to another section and
      under another row, every surviving open row is still open and focus is on the same control.
- [ ] When the focused row is removed, focus goes to the next, else previous, surviving row, else
      the heading; focus outside the list stays.
- [ ] After a refresh that inserts or removes rows above the first visible unmoved row, that row's
      viewport position is unchanged; a row that moved is not followed.
- [ ] A 304, or a 200 equal to the shown document, causes no DOM write in the list and no scroll.
- [ ] A failed fetch keeps the list, open rows and focus and shows a message.
- [ ] No roadmap request is made while the view is closed or the tab is hidden; a late response is
      dropped; a `rev` change during a request and a `rev`-triggered 200 or 304 are followed up as
      described.
- [ ] At 360 px nothing scrolls sideways, row buttons and detail links are at least 44 px high, in
      light and dark, with only SPEC-0620 tokens and no information carried by color alone.
- [ ] No new runtime dependency, build step or external request; the CSP is unchanged; no
      `innerHTML` or inline style; no queue-side module imports the dashboard.

## Test plan

No new pytest module; each extended or rewritten module keeps its one tier marker.

- **View** (`tests/test_roadmap_view.py`): `key` uniqueness and stability (listed spec, loose
  campaign before and after its spec is listed, two campaigns sharing a spec id, another project
  with the same id); `needs` for nested, parked, cycle and unlisted dependencies; `frees_ids` on a
  diamond; `parent` with an unfinished, finished and absent epic; identical JSON from two builds;
  text output unchanged.
- **Endpoint** (`tests/test_dashboard_roadmap.py`, rewritten): parity with the CLI JSON, ignored
  `project`, one build for two requests, 304, rebuild after a campaign change and after a
  spec-file-only edit past `max_stale_s`, 503, refusals, no file written. Extend `seed_roadmap` in
  `tests/fixtures/dashboard_data.py` with internal specs, an epic and a dependency chain.
- **Page** (`tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`, on real
  endpoint output). `tests/js/fakedom.js` gains what the patch needs (`insertBefore`, removal that
  blurs a focused descendant as a browser does, settable `getBoundingClientRect`, recorded
  `scrollBy`). Cases: first draw and its texts; open and close with `aria-expanded` and `hidden`;
  detail contents with and without campaign and parent; one refresh that adds, removes and moves
  rows (to another section and under another row) with several rows open and focus on a moved
  button, then on a detail link; removal of the focused row; focus outside the list; scroll
  correction for an insert above, and none for a moved anchor; 304 and equal 200 with no DOM write
  and no scroll; failed fetch; closed view, hidden tab, late response, `rev` during a request and
  the 6 s retry after a `rev`-triggered 200 and 304.
- **Assets** (`tests/test_dashboard_assets.py`): replace the diagram tests with checks for the 44 px
  minimum, wrapping, `overflow-anchor: none`, no sideways-scroll container on the roadmap, and no
  removed `.road-*` diagram rule left.
- **Regression guard:** graph tests in `tests/test_agentic_queue_visibility.py` pass unchanged; run
  the affected tests (`python3 tools/affected_tests.py --run uv run pytest -q`), which include
  packaging, import-graph, read-only and CSP tests; `python3 tools/test_tiers.py --check` exits 0;
  `python3 tools/spec_lint.py` exits 0.
- **Manual verification** (real data dir, recorded here): in a desktop window and at phone size,
  light and dark, compare the page with `nw queue roadmap`; check no sideways scroll at 360 px;
  open rows with Tab, Enter and Space and with a screen reader; open a campaign link; scroll down,
  open two rows and keep the page open while the queue changes; record the build time.

## Rollout / migration

1. Land the view keys, the endpoint and the page together: page and server ship in one package, and
   an already open tab needs one reload.
2. Set SPEC-0612 to `status: superseded`, `superseded_by: SPEC-0635`, and regenerate the ledger.
3. Note in IDEA-1533 which follow-ups became obsolete (diagram, cycle list, project filter) and
   which this spec covers (refetch, stale 200, spec-edit rebuild, phone and desktop check).

No data migration and no flag.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed and recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] SPEC-0612 marked superseded and `docs/LEDGER.md` regenerated.

## Open questions

None. Text layout inside a row and its details is decided during implementation and tuned from use.
