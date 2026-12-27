---
id: SPEC-0635
title: "Roadmap page: replace the dependency diagram with the list of unfinished specs"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-23
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, observability, queue]
source_idea: IDEA-1571
depends_on: [SPEC-0632, SPEC-0620]
supersedes: [SPEC-0612]
parent: none
---

## Context

The human approved a redesign of the dashboard's `#/roadmap` page in three steps. Step 1
([SPEC-0632](./0632-roadmap-page-step-1-replace-the-dependency.md), IDEA-1570) built the data: the
`nw.dashboard.roadmap.v1` view and `nw queue roadmap`. It left the page to a follow-up spec and
recorded the approved page design and review decisions under its Non-goals.

That follow-up was never written. `/api/roadmap` still serves the `nw.queue.graph.v1` graph and the
page still draws the [SPEC-0612](./0612-flow-v4-queue-roadmap-by-dependency-depth.md) diagram.
IDEA-1571 (step 2) asks for rows that open in place, and there are no rows yet. **This spec is the
missing list page, the first half of that work.** The open rows are a second spec (see Non-goals),
because both together are too big for one campaign.

Note (2026-12-23): the page layout of this spec was replaced by SPEC-0638.

## Goals / Non-goals

**Goals**
- The roadmap page is the SPEC-0632 list, readable on a phone and a desktop.
- A refresh that changes nothing causes no layout jump, and a closed page makes no request.

**Non-goals**
- **Rows that open in place and state-keeping updates (follow-up spec, depends on this one).** It
  carries the rest of IDEA-1571 and these decisions:
  - View keys on every row: `key` (identity across refreshes: `<project>/<spec id>`, or the
    campaign id for a row with no spec id and for loose campaigns that share a project and spec
    id), `needs` (all unmet dependencies), `frees_ids` (the specs behind `frees`) and `parent`
    (`id` and `title` of the parent epic, or null).
  - The row is a native `<button aria-expanded>`. Its details show needs, frees, parent project and
    the campaign link. No extra roles, row `tabindex` or key handlers.
  - A refresh patches row elements by `key` instead of redrawing, and keeps open rows, focus and
    reading position, also when a row moves to another section. A 304 or an equal 200 writes
    nothing in the list. Showing or clearing a message goes through the same scroll correction.
  - A vanished key and a new row with the same non-null `campaign` are one row (a campaign gains a
    spec id, or a second loose campaign appears): element, open state and focus carry over. Test:
    an open, focused campaign row that gains a spec id stays open and focused.
  - Scroll anchor: a row is on screen when its button is at least partly inside the viewport below
    the sticky header, and its position is the button's top. It is unmoved when it and every row it
    is nested under keep the same section and parent, and its previous and next surviving siblings
    still precede and follow it. The anchor is the first unmoved row on screen. Tests: the first
    visible row reordered within its section, and a parent whose button is above the viewport.
- Any action on a row (add to queue, ask the conductor to close): IDEA-1572.
- Any change to `roadmap_view.py`, admission, dependency rules, section rules, campaign states or
  priorities.
- A change to `nw queue graph`, `nw.queue.graph.v1` or `nw queue roadmap`.
- A project filter, a diagram toggle, finish dates, or listing finished specs or ideas.
- Keeping focus or scroll position across a refresh that changes the list (the follow-up).

## Decision

`GET /api/roadmap` serves `nw.dashboard.roadmap.v1` through one cache, and the page draws it as a
list of sections and nested rows, redrawn when the document changes. The diagram, its legend, the
depth columns, the cycle list and the project selector are deleted. This supersedes SPEC-0612 for
the page and the endpoint; its `nw queue graph` fields (`depth`, `ready`, `edges[].met`,
`projects`) stay in force.

## Design

### Server (`agentic/dashboard/roadmap.py`, `server.py`)

- One `SnapshotCache` whose builder returns the `roadmap_view.build` document, its JSON bytes and
  their hash. It replaces the per-project `RoadmapCache`. The `?project=` query is ignored.
- Unchanged from SPEC-0612: the Host/Origin, identity and method checks, `ETag` and 304, 503 with
  the error when the builder raises, expiry together with the snapshot cache, no work without a
  request, and no writes. `max_stale_s` still picks up spec-file and ideas-file edits.
- Two builds over unchanged data must give identical JSON, so that the `ETag` holds.

### Page (`static/index.html`, `app.js`, `app.css`, `flow.js`)

The only route is `#/roadmap`; an old `#/roadmap/<project>` link shows the same list.
`renderRoadmap` and every `.road-*` rule that only the diagram used are removed; `flow.js` keeps its
other exports.

- **First line:** `R running · F free slots · Q queued` (`nothing queued` when Q is 0). **Last
  line:** the finished count and the open ideas count (`unknown` when `ideas` is null).
- **Sections:** one `<section>` with a heading per document section, in document order. Rows are
  `<li>` items of a `<ul>`; `children` are a nested `<ul>` under their row, always visible.
- **Row:** the id, the full title (wraps, never cut), a status word and, when they apply,
  `Frees N`, the project when not the internal one, `queued` on a nested queued row,
  `also needs …`, `cycle with …`, `parked: <reason>`, the hold line, `blocked: …`,
  `ticked, not closed`, `F/T parts finished` and the note. The status word is the campaign state
  for a live campaign, else the spec status, as `nw queue roadmap` prints it.
- A row with a `campaign`, live or finished, is a link to its drilldown `#/c/<campaign>`. A row
  without one is plain text. The link covers the row's own text, not its children.

### Refetch

- The page fetches on entering the view, when the snapshot `rev` changes, every 60 s while the view
  is open and visible, and when a hidden tab becomes visible again.
- It sends no request and keeps no timer while the view is closed, sends none while the tab is
  hidden, and drops a response that arrives after the view was left.
- A `rev` change during a request causes one more request after it. After a `rev`-triggered
  response, 200 or 304, one retry follows 6 s later, because the server's cache may not have looked
  again yet.
- The roadmap request has its own timeout, `ROAD_READ_MS = 30000`, not `READ_MS` (10 s), because a
  build can take more than 10 s when a queued idea campaign has no spec (SPEC-0632 As shipped).
- A 200 redraws the list. A 304 changes nothing in the list. A successful response (200 or 304)
  clears an error message.
- A failed fetch shows a message in the existing status area and keeps the list.
- Before the first response the area says it is loading; a document with no sections says there is
  no unfinished work.

### Phone, color, CSP

As in IDEA-1570: no sideways scroll at 360 px (long ids, titles and reasons wrap), linked rows at
least 44 px high, light and dark, SPEC-0620 color tokens only, color never the only cue (state and
marks are words), and a visible focus outline on links. All text enters through `textContent`,
styling is by class, no `innerHTML`, no inline styles; the CSP is unchanged.

## Alternatives considered

- **One spec for the list page and the open rows** — too big for one campaign; the list is useful
  without them.
- **Block until a separate list-page spec exists** — no idea or spec holds that page, so steps 2 and
  3 would stall on work already approved.
- **Patch rows by key already here** — needs the view keys and the focus and scroll rules, which
  belong to the follow-up.
- **Keep `READ_MS` for this request** — the page would report a failure on each slow rebuild.

## Acceptance criteria

- [x] `GET /api/roadmap` returns the document of `nw queue roadmap --json`, with or without
      `?project=`; it builds once for repeated requests on unchanged data, rebuilds after a
      spec-file-only edit once `max_stale_s` has passed, answers 304 to its own `ETag` and 503 when
      the builder raises, refuses as before, and writes nothing.
- [x] The page shows the first line, the sections and rows in document order with children nested,
      each row's fields and campaign link as listed, the two final counts, and the loading and
      empty messages.
- [x] The diagram, legend, depth columns, cycle list, project selector and their code and tests are
      gone; `nw queue graph` output is unchanged.
- [x] No roadmap request is made while the view is closed or the tab is hidden; a late response is
      dropped; entering the view, the 60 s timer, a visible-again tab, a `rev` change (also during
      a request) and the 6 s retry after a `rev`-triggered 200 or 304 fetch as described.
- [x] A response that arrives after 10 s and within 30 s is shown; a failed fetch keeps the list
      and shows a message; a later 200 or 304 clears it; a 304 writes nothing in the list.
- [x] At 360 px nothing scrolls sideways and linked rows are at least 44 px high, in light and
      dark, with only SPEC-0620 tokens and no information carried by color alone.
- [x] No new runtime dependency, build step or external request; the CSP is unchanged; no
      `innerHTML` or inline style; no queue-side module imports the dashboard.

## Test plan

No new pytest module; each extended or rewritten module keeps its one tier marker.

- **Endpoint** (`tests/test_dashboard_roadmap.py`, rewritten): parity with the CLI JSON, ignored
  `project`, identical bytes from two builds, one build for two requests, 304, rebuild after a
  campaign change and after a spec-file-only edit past `max_stale_s`, 503, refusals, no file
  written. Extend `seed_roadmap` in `tests/fixtures/dashboard_data.py` with internal specs, an epic
  and a dependency chain.
- **Page** (`tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`, on real
  endpoint output): first line, sections, nesting, row texts, campaign links and final counts;
  loading and empty messages; the old project route; 304 with no DOM write in the list; a response
  after 10 s is shown; failed fetch keeps the list; failure followed by 304, and by 200, clears the
  message; closed view, hidden and visible-again tab, late response, 60 s timer, `rev` during a
  request and the 6 s retry after a `rev`-triggered 200 and 304.
- **Assets** (`tests/test_dashboard_assets.py`): replace the diagram tests with checks for the 44 px
  minimum, wrapping, no sideways-scroll container on the roadmap, and no removed `.road-*` diagram
  rule left.
- **Regression guard:** graph tests in `tests/test_agentic_queue_visibility.py` and
  `tests/test_roadmap_view.py` pass unchanged; run the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), which include packaging,
  import-graph, read-only and CSP tests; `python3 tools/test_tiers.py --check` exits 0;
  `python3 tools/spec_lint.py` exits 0.
- **Manual verification** (real data dir, recorded here): in a desktop window and at phone size,
  light and dark, compare the page with `nw queue roadmap`; check no sideways scroll at 360 px;
  open a campaign link; keep the page open while the queue changes; record the build time.

### Test record (2026-12-23)

- `tests/test_dashboard_roadmap.py` (rewritten), `tests/test_dashboard_page_logic.py` (node page
  tests, on real endpoint output and `nw queue roadmap`'s text of it), `tests/test_dashboard_assets.py`
  and `tests/test_dashboard_tokens.py` pass.
- `tests/test_agentic_queue_visibility.py`, `tests/test_roadmap_view.py`, every
  `tests/test_dashboard_*.py` and `tests/test_specs.py`: 781 passed, 3 skipped.
- Affected tests (`tools/affected_tests.py --guards`, heavy tiers excluded): 2529 passed, 3
  skipped, 1 failed. The failure,
  `test_dashboard_snapshot.py::test_one_failing_builder_is_one_error_section`, ran across midnight
  and its module passes on its own (27/27). The full suite was left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, real data dir, headless Firefox (no physical phone or desktop window), worktree server:
  - 360x780 and 1280x900, light and dark: no sideways scroll; 38 rows, 7 linked, the lowest linked
    row 44 px; screenshots of 360 light and 1280 dark looked at.
  - The 38 rows equal the rows of `nw queue roadmap`, whitespace aside.
  - A focused linked row shows a 2 px outline; activating it opens the campaign drilldown.
  - Held open 75 s and then about 8 minutes: the roadmap document did not change, the list had no
    DOM write and no message appeared.
  - Build time 2.0 s and 1.9 s.
- The redraw while open was not seen on real data. On a seeded fixture data dir in the same
  browser, a campaign state change showed in the open page after 20 s.
- After review: added a page test for coming back to the roadmap from a drilldown (no
  `If-None-Match`, the list redrawn), which fails with the ETag reset in `routeRoad` removed, and a
  check that a failed fetch waits 60 s. `tests/test_dashboard_page_logic.py`: 8 passed.

### As shipped

- A linked row is a native `<button type="button">` that sets `#/c/<campaign>`, not an
  `<a href>`: it is the page's campaign link since SPEC-0430, and the SPEC-0413 asset guard forbids
  writing `href` from data.
- The marks of a row are in `nw queue roadmap`'s order: project before `Frees N`, and
  `also needs` before `queued`.
- `RoadmapCache` is gone; `roadmap.beside` returns one `SnapshotCache`.
- Rollout steps 3 and 4 were done by the conductor after the implementer's run, because `nw`
  refuses ideas-file writes from a campaign agent: IDEA-1578 is the follow-up (open rows, focus and
  reading position), IDEA-1572 waits for it, and IDEA-1533 carries the note on obsolete and covered
  follow-ups. As read from the queue on 2026-12-23, IDEA-1572 waits through the follow-up's queued
  campaign, `IDEA-1579-20261223-c4d6`, whose idea IDEA-1579 is closed as a duplicate of IDEA-1578.

## Rollout / migration

1. Land the endpoint and the page together: they ship in one package, and an already open tab needs
   one reload.
2. Set SPEC-0612 to `status: superseded`, `superseded_by: SPEC-0635`, and regenerate the ledger.
3. Capture an idea for the follow-up in Non-goals (open rows, IDEA-1571's remaining bullets, with
   those decisions) and make IDEA-1572 wait for it, since this spec delivers no opened row.
4. Note in IDEA-1533 which follow-ups became obsolete (diagram, cycle list, project filter) and
   which this spec covers (refetch, stale 200, spec-edit rebuild, phone and desktop check).

No data migration and no flag.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] SPEC-0612 marked superseded and `docs/LEDGER.md` regenerated.
- [x] Follow-up idea captured and IDEA-1572 waits for it.

## Open questions

None. Text layout inside a row is decided during implementation and tuned from use.
