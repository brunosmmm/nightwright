---
id: SPEC-0632
title: "Roadmap page step 1: a list of all unfinished specs, grouped by what can start and what blocks it"
status: proposed
owner: user
created: 2026-12-22
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, observability, queue]
source_idea: IDEA-1570
depends_on: [SPEC-0356, SPEC-0620]
supersedes: [SPEC-0612]
---

## Context

The dashboard's `#/roadmap` page ([SPEC-0612](./0612-flow-v4-queue-roadmap-by-dependency-depth.md))
draws `queue.graph_view` as columns of boxes by dependency depth. It shows only campaigns already in
the queue, so it is nearly empty, and the drawing does not answer "what can start next". The human
called it criminally bad UI. A four-reviewer analysis (owner planning, phone, steward, designer;
2026-12-22) agreed, and the human approved the design recorded here.

On 2026-12-22 the internal specs held 35 unfinished specs: 12 epics and 23 work specs. 9 of the 23
had no unfinished dependency and 14 waited, SPEC-0510 freed 11, 7 epics had every child finished,
and SPEC-0496 was the only spec that could start. The page showed almost none of this. These counts
move; recount before using them.

`nw queue unqueued` is not a usable source: it omits epics and in-progress specs, took 11.5 s, and
most of its rows are ideas.

## Goals / Non-goals

**Goals**
- One list of every unfinished internal nightwright spec, epics included, that shows what is running,
  what can start, what is stuck and what blocks each waiting spec.
- Readable on a phone and on a desktop window, light and dark.
- A new cached data view that is fast enough to open without waiting.

**Non-goals**
- Any change to admission, dependency rules, campaign states or priorities. The view is read-only.
- Any change to `nw queue graph`, `nw.queue.graph.v1` or `nw queue unqueued`.
- A diagram, or a toggle back to one.
- Finish dates or estimates (they were within 2x only about 40 percent of the time).
- Listing specs of other projects that have no live campaign.
- A project filter, listing finished specs or ideas, or starting or queuing work from the page.

## Decision

The Roadmap page becomes one list, built on the server by a new view `nw.dashboard.roadmap.v1`,
served at `GET /api/roadmap` and printed by `nw queue roadmap [--json]` (CLI parity, as
[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) requires of dashboard payloads). The
SVG diagram, its legend, the depth columns, the cycle list, the project selector, their code and
their tests are deleted. Waiting specs are nested under what blocks them.

This supersedes SPEC-0612 for the page and `/api/roadmap`. The graph fields SPEC-0612 added to
`nw queue graph` (`depth`, `ready`, `edges[].met`, `projects`) stay as specified there.

## Design

### Which rows exist

- Every internal spec (base checkout specs directory) with status `draft`, `proposed`, `accepted`
  or `in-progress`, epics included, `SPEC-0000` excluded.
- Every live (non-terminal) campaign, of any project. A campaign for a listed spec is merged into
  that spec's row (matched by `spec_id`). A live campaign with no listed spec (another project, a
  spec not yet on the base checkout, an idea or merge campaign) gets its own row, with the title
  `row_view` gives it. There is one row per spec id, using the campaign `_pick_campaign` picks.

### Dependencies

- A spec's dependencies are its `depends_on`; for a queued spec campaign, the list admission reads
  (`_graph_deps`). `after` entries of kind `spec` that are not delivered count as dependencies too.
  Other `after` entries appear only as text.
- Delivered follows the admission rule (`dependency_met` for internal specs, `_dep_blocker` for a
  campaign's dependency). Only unmet dependencies are shown.
- A row with unmet dependencies on listed rows is nested under exactly one of them: the one with
  the largest `frees`, then the lowest id. The others, including unlisted ones, are shown as
  `also needs SPEC-NNNN`. Nesting continues to any depth. Running and parked rows are never
  nested; they stay in their section and show `also needs` for every unmet dependency.
- `frees` is the number of listed specs that wait on this row, directly or through other waiting
  specs, each counted once. It is shown as `Frees N` when N is at least 1.
- Members of a dependency cycle are not nested under each other. Each is a top-level row in
  **Blocked** (unless running, parked or queued) with the text `dependency cycle with SPEC-NNNN`.
  The computation is iterative and terminates on any graph.

### Sections

A top-level row goes in the first section that matches. Empty sections are omitted. Order on the
page is the order of this table.

| # | Section | A row belongs when |
|---|---|---|
| 1 | Running | its campaign is in `ACTIVE_STATES` |
| 2 | Parked | its campaign is `PARKED` |
| 3 | Queued | its campaign is `QUEUED` or `WAITING` and it is not nested |
| 4 | Can start | a non-epic `accepted` spec with no unmet dependency and no previous abandoned campaign |
| 5 | Started but nobody working on it | a non-epic `in-progress` spec with no unmet dependency, no live campaign and no previous abandoned campaign |
| 6 | Stopped earlier | a non-epic spec with no unmet dependency whose newest campaign is `ABANDONED` |
| 7 | Needs acceptance | a non-epic `draft` or `proposed` spec with no unmet dependency and no previous abandoned campaign |
| 8 | Blocked | a spec with no live campaign whose unmet dependencies are all unlisted (missing, rejected, superseded with a pending replacement, another project), or a cycle member |
| 9 | Projects to close | an epic with at least one child, every child `done`, `superseded` or `rejected` |
| 10 | Open projects | every other epic, with `N of M parts finished` |

- An epic with an unmet dependency is nested or Blocked like any spec; sections 9 and 10 take only
  epics without one.
- A spec's newest campaign is matched by `spec_id`, or by its `source_idea` for a campaign that has
  no `spec_id`. A newest campaign that is `MERGED` or `HANDED_OFF` while the spec is unfinished
  does not change the section; the row says `campaign merged` or `campaign handed off`.
- Sections 3, 7, 8 and 10 are additions to the approved list, so that every unfinished spec has a
  place.
- Rows in a section, and children under a row, are ordered by `frees` (largest first), then id.

### View (`agentic/roadmap_view.py`, new; queue side, no dashboard import)

`build(cfg) -> dict`:

```json
{"schema": "nw.dashboard.roadmap.v1",
 "summary": {"running": 0, "parked": 0, "queued": 0,
             "slots": {"total": 0, "busy": 0, "free": 0}, "finished": 0, "ideas": 0},
 "sections": [{"key": "can_start", "title": "Can start", "rows": [
   {"id": "SPEC-0496", "title": "…", "spec_status": "accepted", "kind": "feature",
    "project": "Meta-Tools", "campaign": null, "state": null, "park_reason": null,
    "blocked_by": [], "after": [], "also_needs": [], "cycle": [], "frees": 0,
    "ticked_not_closed": false, "parts": null, "note": null, "children": []}]}]}
```

- `slots` uses `slots_for(cfg)` for `total` and the `SLOT_STATES` count for `busy`, as
  `nw queue --json` does; `free` is never below 0. `running` counts `ACTIVE_STATES` campaigns
  (a `GATING` one runs but holds no slot), `queued` counts `QUEUED` plus `WAITING`.
- `finished` counts internal specs with status `done`. `ideas` counts open internal ideas
  (`idea_is_open`); it is `null` when the ideas file cannot be read, never a false 0.
- `park_reason`, `blocked_by` and `after` come from `row_view` / `backlog_view`.
- `ticked_not_closed` is true for an unfinished spec whose body has at least one checkbox and no
  unticked one (fenced code blocks ignored). The page and CLI say `ticked, not closed`, never
  `done`.
- Spec files are read once per build and campaigns listed once; `unqueued_view` is not called. The
  target is under 2 s on the real data.
- `nw queue roadmap [--json]` prints this document, or the same summary line and sections as
  indented text.

### Server (`dashboard/roadmap.py`, `server.py`)

`RoadmapCache` holds one `SnapshotCache` whose builder is `roadmap_view.build` (still lazy, shared
by both listeners, expired with the snapshot cache; `max_stale_s` picks up spec-file and ideas-file
edits that the watermark does not see). The per-project caches go. A `project` query parameter is
ignored. The route keeps its Host/Origin, identity and method checks, `ETag`/304 and 503 on a
builder failure.

### Page (`index.html`, `app.js`, `app.css`, `flow.js`)

- `#/roadmap` draws the list from `/api/roadmap` alone. An old `#/roadmap/<project>` link shows the
  same list. `renderRoadmap`, the `.road-box`/edge styles, the legend, caption, cycle list and
  project selector are removed.
- First line: `R running · F free slots · Q queued` (`nothing queued` when Q is 0). Below the
  sections, one line with the finished count and the idea count.
- Each section is a heading and a nested list. A row shows the id, the full title (wrapped, never
  truncated or clipped), a status word (campaign `state`, else spec status), and when present:
  project (only if not the internal project), `Frees N`, `also needs …`, `queued` (on a nested
  queued row), park reason, held/blocked text, `ticked, not closed`, parts and note.
- A row with a campaign opens `#/c/<cid>` by tap or keyboard. A row without one is not a control.
- Rows are at least 44 px high. At 360 px nothing scrolls sideways; indentation stops growing after
  the second level.
- Colors follow SPEC-0620, one meaning per hue: `--c-ok` for running and can start, `--c-wait` for
  parked, queued and waiting, neutral for the rest. Every state also has its word or section
  heading, so color is never the only cue.
- All text enters through `textContent`; styling is by class; no inline styles, no `innerHTML`; the
  CSP is unchanged.
- The page fetches on entering the view, on a new snapshot `rev`, and every 60 s while open and
  visible; no request while closed. A 304 leaves the list and scroll position alone, and focus
  stays on the same row after a redraw. A `rev` that arrives during a request triggers one more
  request. Every `rev`-triggered request, whether it got 200 or 304, is retried once after 6 s,
  because the server's cache may not have looked again yet. A failed fetch shows a message.

### IDEA-1533 follow-ups

Carried over here: the untested rev-during-request path, the stale 200 that was not retried, the
missing test for a rebuild after a spec-file-only edit, and the phone and desktop check. Obsolete:
the filter-entry eviction (the per-project caches are removed) and the SVG and cycle-only
assertions.

## Alternatives considered

- **Keep the diagram behind a toggle** — two views to maintain, and the approved design removes it.
- **Reuse `nw queue unqueued`** — omits epics and in-progress specs, is slow and mostly ideas.
- **Extend `nw.queue.graph.v1`** — it is a campaign graph; this list is spec-first, and the graph
  CLI must not change.
- **Group and nest in the browser** — the CLI would then disagree with the page, and the rules
  would be testable only through node.
- **A separate "Waiting" section** — hides which blocker to work on first.

## Acceptance criteria

- [ ] The view has exactly one row for every internal `draft`, `proposed`, `accepted` and
      `in-progress` spec, epics included and `SPEC-0000` excluded, and one for every live campaign
      without such a spec; another project's spec with no live campaign has none.
- [ ] Each top-level row is in the section the table gives it, in the table's section order; empty
      sections are absent.
- [ ] A spec with unmet dependencies on listed rows that is not running or parked appears once,
      nested under the one with the largest `frees` (then lowest id), with every other unmet
      dependency in `also_needs`; delivered dependencies appear nowhere; unmet `after` specs count
      as dependencies.
- [ ] `frees` counts each transitively waiting spec once; children and section rows are ordered by
      it; a dependency cycle terminates, its members are listed once each and name the cycle.
- [ ] Delivered agrees with admission for `done`, unfinished and `superseded`-with-pending-
      replacement dependencies.
- [ ] `summary` gives the running, parked, queued, slot, finished and idea counts as defined;
      an unreadable ideas file gives `ideas: null`.
- [ ] A spec with every box ticked and an unfinished status is marked `ticked, not closed`, and
      no unfinished row is ever called done.
- [ ] The page's first line shows running, free slots and queued; finished work and ideas appear
      only as counts; no finish date or estimate is shown.
- [ ] Full titles are present and no CSS truncates or clips them.
- [ ] `nw queue roadmap --json` equals `GET /api/roadmap`; the endpoint keeps its refusals, 304,
      503, one build for repeated requests and a rebuild after a spec-file-only edit once
      `max_stale_s` has passed; neither writes anything.
- [ ] `nw queue graph` output, text and JSON, is unchanged.
- [ ] The SVG renderer, legend, depth columns, cycle list, project selector, their CSS and their
      tests are gone; an old `#/roadmap/<project>` link shows the list.
- [ ] A row with a campaign opens its drilldown; a `rev` change, including one during a request,
      refreshes the open view; a `rev`-triggered 200 or 304 is retried once; a 304 keeps the list;
      a failed fetch shows a message; no request is made while the view is closed.
- [ ] At 360 px there is no sideways scroll anywhere on the page and every row is at least 44 px,
      in light and dark; colors use only SPEC-0620 tokens; no inline styles or `innerHTML`, CSP
      unchanged.
- [ ] On the real data the view builds in under 2 s and its counts match a recount from the spec
      files and the queue.

## Test plan

- **View tests:** new `tests/test_roadmap_view.py` with `pytestmark = pytest.mark.fast`. On a
  seeded specs directory and data dir: row set and exclusions; one case per section, including a
  draft without dependencies, a previous abandoned campaign (by `spec_id` and by `source_idea`), a
  merged campaign on an unfinished spec, both epic sections and a nested epic; several blockers,
  delivered ones hidden, `after`, the superseded case, `frees` on a diamond, a cycle and a
  self-loop; summary counts including `GATING`, `WAITING` and unreadable ideas; ticked detection
  with a fenced code block; `nw queue roadmap` text and JSON; `unqueued_view` is not called and
  nothing is written.
- **Endpoint tests:** rewrite `tests/test_dashboard_roadmap.py` (keeps its `fast` marker), with the
  `seed_roadmap` fixture in `tests/fixtures/dashboard_data.py` extended for the sections: CLI
  parity, ignored `project`, refusals, 304, one build for two requests, rebuild after a campaign
  change and, with an injected clock, after a spec-file-only edit, and 503.
- **Page tests** (`tests/js/page_logic.test.js` through `tests/test_dashboard_page_logic.py`, on
  real endpoint output): replace the SVG tests with tests of the first line, section order,
  nesting, row texts, long titles kept whole, row activation, the old project route, 304 keeping
  the list, a failed fetch, a `rev` during a request, the retry after a `rev`-triggered 200 and
  304, and no request while closed.
- **Asset tests** (`tests/test_dashboard_assets.py`): replace the two roadmap diagram tests with
  checks that rows have a 44 px minimum, titles wrap with no `ellipsis`, `nowrap` or line clamp,
  and no `renderRoadmap` or old `.road-` diagram rule remains. The existing CSP and `innerHTML`
  checks stay green.
- **Regression guard:** `tests/test_agentic_queue_visibility.py` passes unchanged (graph output);
  run the affected tests (`python3 tools/affected_tests.py --run uv run pytest -q`);
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** against the real data dir, in a phone-sized (360 px) window and a
  desktop window, each light and dark: no sideways scroll, titles whole, row height, a row opens
  its campaign. Recount the unfinished specs, work specs without unfinished dependencies, waiting
  specs, the largest `Frees` and the epics with every child finished, and compare. Time
  `nw queue roadmap --json`. Record results here, and say which devices or browsers were actually
  used.

## Rollout / migration

No data migration and no flag. In the implementing change: set SPEC-0612 to `superseded` with
`superseded_by: SPEC-0632`, update the Roadmap paragraph in `docs/WORKFLOW.md`, close the
IDEA-1533 items as listed above, and regenerate the ledger. A running dashboard serves the new page
after its normal restart.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed and recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] SPEC-0612 marked superseded and `docs/LEDGER.md` regenerated (status and date).

## Open questions

None. Spacing and typography are decided during implementation and tuned from use.
