---
id: SPEC-0612
title: "Flow V4: queue roadmap by dependency depth"
status: superseded
owner: user
created: 2026-12-21
updated: 2026-12-22
superseded_by: SPEC-0635
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, visualization, observability, queue]
parent: SPEC-0608
source_idea: IDEA-1527
depends_on: [SPEC-0356, SPEC-0402, SPEC-0430, SPEC-0610, SPEC-0611]
---

## Context

`queue.graph_view` (`nw.queue.graph.v1`, [SPEC-0356](./0356-queue-visibility-cli-lists-graph-unqueued.md))
already builds the queue's dependency graph: one node per campaign keyed by spec id, stubs for
dependencies with no open campaign, edges from `depends_on`, roots and cycles. Only
`nw queue graph` draws it, as a text tree. The tree does not show which items can run in
parallel, and it cannot be read from the phone. The dashboard shows the queue only as a backlog
count and its first rows.

This is the fourth child of
[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) and serves its goal G4 (planning).

## Goals / Non-goals

**Goals**
- Add a longest-path depth to `nw.queue.graph.v1`, so items in one column do not depend on each
  other.
- A dashboard roadmap view with one column per depth, that shows which dependencies are
  delivered, which items are ready, which are stubs or external, and which are in a cycle.
- A project filter.
- The roadmap and queue admission never disagree about whether a dependency is delivered.

**Non-goals**
- Any change to admission, dependency rules, states or priorities. The view is read-only.
- Drawing `--after` ordering (SPEC-0423) as edges. The graph stays `depends_on` only, and an
  item held by `after` is simply not outlined as ready.
- Terminal campaigns in the dashboard view (`nw queue graph --all` keeps that in the CLI).
- Expanding the dependencies of a stub. Depth counts the graph that is shown.
- A change to the text output of `nw queue graph`, a TUI view, or new runtime dependencies.

## Decision

`queue.graph_view` gains `depth` and `ready` per node, `met` per edge and a `projects` list, all
additive to `nw.queue.graph.v1`. The dashboard serves that document unchanged at
`GET /api/roadmap[?project=P]`, so `nw queue graph --json [--project P]` is its CLI parity, and
`flow.js` draws it as an SVG of depth columns on a new `#/roadmap` page view. The roadmap is
fetched only while it is open; it is not part of the snapshot.

## Design

### Graph fields (`agentic/queue.py`)

| Field | Value |
|---|---|
| `nodes[].depth` | 0 for a node with no dependency in the graph, else 1 + the largest depth among its dependencies; `null` for a cycle member |
| `nodes[].ready` | `true` only for a `QUEUED` campaign whose `backlog_view` row is ready |
| `edges[].met` | `true` when the dependency is delivered for that dependent |
| `projects` | sorted projects of the campaigns in the graph before the project filter |

- **Depth** is computed on the graph with each cycle of `cycles` collapsed to one vertex, so a
  cycle counts as one step: a node that depends on a cycle member still gets a number, one more
  than the cycle's own level. The cycle's members report `null`. The computation is pure and
  iterative (no recursion).
- **Dependency list.** For a `QUEUED` non-split spec campaign, `graph_view` takes `depends_on`
  from the same spec text `backlog_readiness` reads (the branch or worktree copy of SPEC-0539,
  else the base checkout), through a shared helper; other campaigns keep `_spec_meta`. That list
  fills the node's `depends_on`, so edges, stubs, depth and cycles follow it. When the helper
  cannot read a valid list (readiness then blocks the item), the node keeps the `_spec_meta`
  list. A split campaign's edges still report `met`, although admission does not wait for them,
  so it may be ready with a dashed edge.
- **Delivered** uses the readiness rule, not the stub's `spec_status` text. The per-dependency
  body of the loop in `backlog_readiness` moves into one helper (spec file resolution in the
  dependent's base specs directory, `dependency_met`, and the outbound `MERGED` campaign rule of
  SPEC-0347) that returns the blocker text or nothing. `backlog_readiness` and `graph_view` both
  call it. Blocker strings and admission behavior do not change. So `done` is met, `superseded`
  is met only with its replacements, a `MERGED` outbound campaign is met, and `HANDED_OFF` is not.

### Server (`agentic/dashboard/roadmap.py`, `server.py`)

- `RoadmapCache` holds one `SnapshotCache` per filter (no filter, or a project listed in
  `projects`), with a builder that returns the graph, its JSON bytes and their hash. This gives
  the snapshot's sharing, watermark, `refresh_s` and `max_stale_s` behavior, and no work without
  a request. `max_stale_s` picks up spec-file edits, which the watermark does not see.
- A project that is not in `projects` gets the empty graph (what `graph_view` returns for it)
  and creates no cache entry. Entries for projects that left the list are dropped.
- `GET /api/roadmap` goes through the same Host/Origin, identity and method checks as
  `/api/snapshot`. The response carries an `ETag`; a matching `If-None-Match` gets 304. A builder
  failure is a 503 with the error, as for a campaign document.

### Page (`static/index.html`, `app.js`, `flow.js`, `app.css`)

- The header gets a `Roadmap` link. Routes are `#/roadmap` and `#/roadmap/<project>`; the view
  has a back link and a project `<select>` (`All projects` plus `projects`) that sets the route.
- The page fetches on entering the view, when the snapshot `rev` changes, and every 60 s while
  the view is open and visible. A 304 leaves the drawing alone, so the scroll position stays. A
  late response for a previous filter is discarded. A failed fetch shows a message.
- `flow.js` exports `renderRoadmap(doc, graph, opts)`. It returns the columns and draws nothing
  from any other source. Column `n` holds the nodes with `depth == n`, in payload order
  (admission order). One viewBox unit is one CSS pixel and the container scrolls sideways, so
  10-unit text stays readable at 360 px.
- A node box shows its id, a status word (campaign `state` when the node has a campaign, else
  `spec_status`) and a shortened title, with the full text in an SVG `<title>` that also names
  each dependency and whether it is delivered. Tapping or pressing Enter on a node with a campaign opens `#/c/<cid>`.
- Marks never rely on color alone:

| What | Mark |
|---|---|
| dependency delivered / not delivered | solid / dashed edge |
| ready item | thick outline and the word `ready` |
| stub without a campaign (`campaign` is null) | dotted box and `no campaign`; `delivered` instead when all its outgoing edges are met |
| stub with a campaign (a dependency in another project, under a filter) | dotted box, its campaign `state` as the status word, `external` and its project; no `no campaign` |
| external dependency | `external` and its project |

- Cycles are listed below the columns, not placed in them: each cycle's members, then every edge
  that touches a member, as text with `delivered` or `not delivered`. Those edges are not drawn.
- A one-line caption gives the item, column, ready and cycle counts; a one-line legend explains
  the marks. An empty graph says there are no open items.
- All text enters through `textContent`, styling is by class in `app.css`, and the CSP is
  unchanged.

## Alternatives considered

- **Put the graph in the snapshot** — every client would pay for it on every change, and the
  project filter would have to be reimplemented in JS.
- **Filter by project in the page** — the same duplication: `graph_view` decides which
  dependencies stay as external stubs.
- **Judge delivery from `spec_status`** — it disagrees with admission for superseded specs and
  for merged outbound PRs that the base checkout does not have yet.
- **HTML columns without drawn edges** — the epic asks for edges, solid once delivered.

## Acceptance criteria

- [x] `nw queue graph --json` carries `depth`, `ready`, `edges[].met` and `projects`; it keeps
      schema `nw.queue.graph.v1` and every existing key. The text renderer is unchanged, and so
      is its output when the spec copies agree on `depends_on`.
- [x] The edges of a queued non-split spec campaign come from the spec copy that admission reads:
      a dependency added only in the branch copy has an edge.
- [x] `depth` is the longest path (a node reachable by a short and a long chain takes the long
      one); cycle members, including a self-loop, have `null`; a dependent of a cycle has a
      number greater than that of the cycle's own dependencies.
- [x] `ready` is true exactly for the queued campaigns that `nw queue backlog` reports ready.
- [x] `met` follows the readiness rule for a `done`, an unfinished, a `superseded` with a pending
      replacement, a `MERGED` outbound and a `HANDED_OFF` outbound dependency; the blocker
      strings of `backlog_readiness` are unchanged.
- [x] `GET /api/roadmap` returns the same document as `nw queue graph --json`, with and without
      `project`; an unknown project returns an empty graph and creates no cache entry.
- [x] The endpoint is refused without an allowed Host/Origin or identity and for non-GET methods,
      answers 304 to its own `ETag`, builds once for repeated requests on unchanged data, and
      writes nothing.
- [x] The roadmap view shows every non-cycle node in its depth column and every edge between two
      of them, and every cycle member and edge touching one in the cycle list.
- [x] Delivered edges are solid and others dashed; ready, stub and external nodes carry the marks
      above, each with a text or line-shape cue besides color. A stub with a campaign shows that
      campaign's state and never `no campaign`.
- [x] The project selector changes the route and shows that project's graph; a node with a
      campaign opens its drilldown.
- [x] The open view refreshes without a page reload when the snapshot `rev` changes, and no
      roadmap request is made while the view is closed.
- [x] At 360 px the page itself does not scroll sideways (only the graph container does), in
      light and dark.
- [x] No new runtime dependency, build step or external request; the CSP is unchanged; no
      queue-side module imports the dashboard.

## Test plan

- **Graph tests** (extend `tests/test_agentic_queue_visibility.py`, which keeps its tier): on the
  `dag` fixture plus a long-and-short chain, a self-loop and a dependent of a cycle, assert
  `depth`, `ready` against `backlog_view`, `met` for each dependency case above, `projects` under
  a filter, and that the existing tree output and blocker strings still pass. Also: a queued
  campaign whose branch spec adds a dependency that the base copy lacks has that edge, with
  `met: false`, and `ready: false`.
- **Endpoint tests:** new `tests/test_dashboard_roadmap.py` with
  `pytestmark = pytest.mark.fast`. Drive the real server on a seeded data dir
  (`tests/fixtures/dashboard_data.py`, extended with a dependency chain across two projects and a
  cycle): parity with the CLI JSON with and without `project`, unknown project, refusals, 304,
  one build for two requests, a rebuild after a campaign change, a 503 on a failing builder, and
  no file written.
- **Page tests** (extend `tests/test_dashboard_page_logic.py`, running the page JS under node on
  real endpoint output): node column positions, edge classes, the marks and their words, the
  cycle list, the project selector route, node activation, 304 keeping the drawing, a discarded
  late response, refetch on a new `rev`, and no request while closed. Both kinds of stub are
  covered: one without a campaign shows `no campaign` or `delivered`, and a filtered graph whose
  external dependency has a live campaign shows its state, not `no campaign`, and opens its
  drilldown.
- **Regression guard:** update `tests/test_dashboard_packaging.py` to require `roadmap.py`; run
  the affected tests, which include the dashboard import-graph, read-only and asset tests;
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** against the real data dir, in a desktop browser and on the phone,
  light and dark: compare the roadmap with `nw queue graph`, filtered and unfiltered; open a
  campaign from a node; record the roadmap build time and the results in this spec.

### Test record (2026-12-21)

- Graph tests (`tests/test_agentic_queue_visibility.py`) and the other modules that use
  `backlog_readiness` or `graph_view`: 583 passed.
- Endpoint tests (`tests/test_dashboard_roadmap.py`), page tests (node, on real endpoint output),
  every `tests/test_dashboard_*.py` and the guard and docs tests: passed, after one fix for the
  `flow.js` node-id guard (see As shipped). `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py` exit 0. The full suite was left to gating.
- Manual, real data dir: the roadmap build takes 0.43 s unfiltered and 0.20 s for `Meta-Tools`
  (11 nodes, 9 edges, 2 columns). It matches `nw queue graph`: 2 campaigns and 9 `done` stubs,
  all delivered. The data has one project, so the filtered and unfiltered views hold the same
  items; a two-project graph and a cycle were checked on the seeded fixture.
- Manual, headless Chromium served on loopback: at 360 px, light and dark, the page does not
  scroll sideways (selftest `overflow: false`), only the graph container does, and the node text
  is readable. A node opens its campaign, the container keeps its scroll position across polls,
  and there are no console errors. Desktop widths were looked at in light and in dark.
- **Not done:** the check on a physical phone and in a desktop browser window; headless Chromium
  stood in for both. The test-plan box under Definition of done is ticked on that basis, as in
  SPEC-0610 and SPEC-0611.

- After review: `tests/test_dashboard_assets.py` pins the scrolling container and the line-shape
  marks in `app.css` and `index.html`, and the graph tests cover the fallback to the base
  dependency list (an unusable admission copy, and a campaign that is not queued). Both test
  files pass (61 tests), and each of these regressions made one fail when introduced on purpose.

### As shipped (2026-12-21)

- The admission rule is shared through `_admission_frontmatter` (which spec copy) and
  `_dep_blocker` (one dependency) in `agentic/queue.py`.
- The `RoadmapCache` sits beside the `SnapshotCache` (`roadmap.beside`), so both listeners share
  it and `SnapshotCache.expire()` expires it too.
- A refetch for a new `rev` that gets 304 is retried once after 6 s, because the server may not
  have checked the watermark again yet.
- `app.js` passes the words `delivered` / `not delivered` to `renderRoadmap` (`opts.words`):
  `flow.js` must not name a campaign-flow node id, and `delivered` is one.
- A node box is 156×80. An edge that skips a column runs along the gap between rows. A stub's
  status word drops the `, no campaign` suffix, which the mark already says.
- Cycle members in the cycle list open their campaign, like the nodes in the columns.
- `docs/WORKFLOW.md` mentions the view.

## Rollout / migration

The new graph fields are additive and the view is a new route, so there are no flags and no data
migration. The existing dashboard lists stay. A running dashboard serves the view after its
normal restart on new code.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None. Box sizes, spacing and colors are decided during implementation and tuned from use.
