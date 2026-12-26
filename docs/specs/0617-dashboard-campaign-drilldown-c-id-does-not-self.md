---
id: SPEC-0617
title: "Dashboard campaign drilldown refreshes itself while the queue snapshot is quiet"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1537
tags: [dashboard]
depends_on: [SPEC-0430, SPEC-0616]
parent: none
---

## Context

The drilldown `#/c/<cid>` ([SPEC-0430](./0430-dashboard-campaign-drilldown-ledger-timeline.md),
`loadDrill()` in `src/nightwright/agentic/dashboard/static/app.js`) reloads the campaign document
when the view is entered, when the tab becomes visible again, and when the queue snapshot `rev`
changes (`applySnapshot`). The header's "checked Ns ago" describes the snapshot poll only.

While a campaign sits in one long run (an implementer for 40 minutes or more) the `rev` can stay
the same. The flow graph, timeline, runs list, cost and loop state then stay frozen, and only the
run tail moves. The page does not look live and does not say how old the drilldown is.

This spec extends SPEC-0430. [SPEC-0616](./0616-dashboard-campaign-card-mini-flow-graphs-drop.md)
edits the same static assets and lands first.

## Goals / Non-goals

**Goals**
- An open, visible drilldown of an unfinished campaign is never much more than 10 seconds old.
- The drilldown says when it was last loaded.
- A refresh does not disturb what the reader has opened, selected, focused or scrolled.

**Non-goals**
- Any server, endpoint, document schema, `nw.dashboard.v1` or CLI change (no ETag or push for the
  campaign document).
- Refreshing the campaign list, roadmap or `#/flow` differently.
- The run tail stream, which is already live.
- A config key or a UI control for the interval.

## Decision

While a drilldown is open and the tab is visible, the page also reloads the campaign document 10
seconds (`DRILL_MS = 10000`) after the previous load ends, until the campaign is `MERGED` or
`ABANDONED`. The reload on a new snapshot `rev` stays. At most one load is in flight. A refresh
keeps the reader's place, and the drilldown header shows "updated HH:MM:SS".

`HANDED_OFF` keeps refreshing although `store.TERMINAL_STATES` lists it: the sweep still moves it
to `MERGED` when the PR merges.

## Design

All changes are in `dashboard/static/app.js` and `index.html`.

### Timer

A one-shot `env.setTimeout` chain held in `dv.timer`, like the roadmap's, not an interval.

- `loadDrill()` cancels a pending timer when it starts a request, so a `rev`-triggered load resets
  the period. While `dv.loading` is set it returns that promise, as today; no timer is pending then,
  so no tick can overlap a load.
- When the load of the current campaign settles, one timer is armed unless: the tab is hidden; the
  response was 401, 403 or 404 (no repeated refused requests in the audit log); or the last document
  held has `state.state` `MERGED` or `ABANDONED`. A network error, timeout, 5xx or a document whose
  `state` section is `{error}` arms it.
- The callback calls `loadDrill()` if the tab is visible and a drilldown is open.
- Hiding the tab, leaving the drilldown and switching campaign cancel the timer. Becoming visible
  already calls `loadDrill()`, which starts the chain again.
- A terminal campaign is still reloaded on a new `rev` and on becoming visible.

### Switching campaign during a load

Today `loadDrill()` returns the old campaign's in-flight promise, whose result is then discarded by
the `gen` check, so the new campaign is not loaded until the next `rev`. When a load settles and
its `gen` is stale, clear `dv.loading` and, if a drilldown is open, load it at once.

### Stamp and failed reloads

- `index.html` gets `<p id="drill-updated" class="muted"></p>` under `#drill-title`.
- A successful load writes `updated ` + `clockS(serverNow())`. Switching campaign empties it.
- A failed reload of a document already shown (network error, timeout, 5xx) leaves every section as
  it is and writes `updated HH:MM:SS · last reload failed (<status>)`, keeping the time of the last
  success. Status 0 stands for no response, as today. With no document yet, or on 401, 403 or 404,
  the error replaces the state block, as today.

### Keeping the reader's place

`dv.open`, `dv.node`, `dv.loop` and `dv.raw` already survive a reload, and `renderDrillFlow` already
keeps the graph's `scrollLeft` and the focused node or loop button. It redraws when its `flowSig`
changes, which during a running node is on most loads (its time grows).
`renderDrillFlow` refocuses the loop button with `focus({ preventScroll: true })`, as it does the
node; today it does not. Two sections need more, because `renderTimeline` and `renderRuns` replace their DOM on every call:

- **Skip unchanged content:** each compares a JSON signature of its inputs with the one it last drew
  (kept in `dv`, reset on switching campaign) and returns early when equal. Timeline: `d.story`,
  `d.raw`, `d.timeline`, `d.flow.event_nodes`, whether the flow is usable, `dv.raw`, `dv.node`,
  `dv.open`. Runs: `d.runs`, `d.older_runs`, `d.flow.run_nodes`, whether the flow is usable,
  `dv.node`.
- **Keep focus:** live story headers carry durations, so the timeline does change. Each button in
  the two sections gets a JS property `nwKey` (group, line and details ids, `raw`, `show-all`), not a
  DOM attribute. If the focused element inside the section has a key, the button with that key is
  focused after the redraw with `preventScroll: true`. A vanished key drops the focus.

The refresh never sets the page's or the tail panel's scroll position. It does not anchor the page
to a timeline line: lines added above what is being read push it down.

The tail logic is unchanged: a new `current_run` switches it, and an open or ended tail of the same
run is not reopened.

## Alternatives considered

- **Change the snapshot `rev` on every run heartbeat** — redraws the whole page for every client to
  serve one open drilldown, and changes the server.
- **Stream the campaign document over SSE** — takes another client slot and adds a server loop; a
  10-second read while one tab is visible is enough.
- **`setInterval` with a skip flag** — the chain gives no overlap by construction and can stop.
- **Stop on every `TERMINAL_STATES` entry** — a `HANDED_OFF` campaign would miss its merge.
- **Slower interval while parked or waiting** — more cases for a small saving; revisit if the
  per-request ledger read shows up as load.

## Acceptance criteria

- [x] With an unfinished campaign open and the tab visible, and the snapshot `rev` unchanged, the
      campaign document is requested again 10 s after each load ends, and the new content is shown.
- [x] `HANDED_OFF`, `PARKED` and `WAITING` campaigns refresh the same way.
- [x] A `MERGED` or `ABANDONED` campaign causes no timed request, including one that becomes so
      while open; a new `rev` still reloads it.
- [x] No timed request happens while the tab is hidden or after leaving the drilldown; becoming
      visible reloads at once and resumes the timer.
- [x] A new `rev` still reloads the drilldown at once and restarts the 10 s period.
- [x] Never more than one campaign request of the open campaign is in flight.
- [x] Switching campaign while a load is in flight loads the new one as soon as the old settles,
      without waiting for a `rev` or a tick, and never shows the old document.
- [x] A transient failure is retried after 10 s; 401, 403 and 404 arm no timer.
- [x] A failed reload keeps the shown sections and marks the stamp as failed; a first load that fails
      shows the error as before.
- [x] The drilldown header reads `updated HH:MM:SS` for the last successful load and is empty after
      switching campaign until the new one loads.
- [x] Opened groups and lines, the raw toggle, the selected node, the picked loop and the graph's
      horizontal scroll are the same after a refresh.
- [x] A refresh does not move the page's or the tail panel's scroll position, including when a graph
      node or loop button has the focus.
- [x] A focused timeline or runs button keeps the focus across a refresh, whether or not the section
      changed; an unchanged timeline or runs list is not rebuilt.
- [x] A refresh of the same `current_run` does not reopen its tail; a new one switches it.
- [x] No Python source, document schema or CSP changes.

## Test plan

- **Automated tests** (extend existing modules; no new test module, so no new tier marker):
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`), with the fake
    `Clock` and the real `drill` fixture, counting requests to `/api/campaigns/<cid>`:
    - an unfinished campaign is requested again at 10 s, not before, repeatedly, and a changed
      document reaches the screen with an unchanged `rev`; `HANDED_OFF` and `PARKED` likewise;
    - no timed request for `MERGED` and `ABANDONED`, nor after a refresh turns the campaign
      `MERGED`; a new `rev` still reloads it;
    - none while hidden or after leaving; visible again reloads at once and resumes;
    - a `rev` change restarts the period; with a load held unresolved, a `rev` change and a
      visibility change add no request;
    - switching campaign with the old load unresolved, then resolving it, requests and shows the new
      one only;
    - a 503 after a good load keeps the sections, marks the stamp and retries; a 404 arms no retry;
      a first-load failure shows the error;
    - the stamp's text equals the `HH:MM:SS` of the successful load and empties on switching;
    - open group, raw toggle, selected node and flow `scrollLeft` survive a timed refresh; a focused
      group button and "show all" keep focus both when the document is equal (same element) and
      when a header changed (new element, same key);
    - no second tail request for an unchanged `current_run`, one for a new one;
    - `tests/js/fakedom.js` `focus()` records its options; a focused loop button (on the `lean`
      fixture, which has review loops) and a focused node are refocused with `preventScroll: true`
      after a timed refresh that redraws the graph.
  - `tests/js/answer.test.js` (drilldown tests) passes, edited only if a timed request changes a
    request count.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists;
    `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** serve the dashboard from the worktree on a scratch data dir (never the
  real one) and open an implementing campaign's drilldown in a browser (headless Chromium is
  acceptable). With the network log: the campaign document is requested about every 10 s and the
  stamp advances; open a timeline group, select a node, scroll, and see them kept over three
  refreshes; pick a review loop, leave its button focused, scroll down to the timeline and see the
  page stay there over three refreshes; hide the tab and see the requests stop; open a merged campaign and see one request
  only. No console or CSP errors. Record the results here.
- **Regression guard:** the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), including
  `tests/test_dashboard_page_logic.py`, `tests/test_dashboard_page.py`,
  `tests/test_dashboard_campaign.py` and `tests/test_dashboard_assets.py`.

### Test record (2026-12-22)

- `tests/js/page_logic.test.js` on the real builder's fixtures: 53 passed, 0 failed, 0 skipped,
  including 12 new `SPEC-0617` tests. `answer.test.js`, `live.test.js` and
  `flow_aggregate.test.js`: 37 passed, `answer.test.js` unedited.
- `tests/test_dashboard_page_logic.py`, `test_dashboard_page.py`, `test_dashboard_campaign.py` and
  `test_dashboard_assets.py`: pass after the last page edit.
- `python3 tools/test_tiers.py --check`: exit 0 (no new test module).
- Manual, Playwright `chrome-headless-shell` over the DevTools protocol, served from this worktree
  on scratch seeded data dirs, 390x700:
  - Open implementing drilldown: requests at 0.4, 10.6, 20.7, 30.7 s, the stamp advancing 10 s each
    time; the opened groups, the selected node, the graph's `scrollLeft` (60), the page's `scrollY`
    (400) and the focused group button stayed over three refreshes, during which the graph was
    redrawn; one tail request.
  - Hidden for 22 s: no request; visible again: one at once. Hidden was emulated by overriding
    `document.visibilityState` and dispatching `visibilitychange` (headless has no tab switching).
  - Lean campaign, loop 1 picked and its button focused, scrolled to the timeline: `scrollY` stayed
    1676 and the focus on loop 1 over three refreshes that replaced the button.
  - Merged campaign opened from the list view: one request in 25 s.
  - No console or CSP errors.
- `python3 tools/affected_tests.py --run uv run pytest -q`: 2556 passed, 3 skipped.
- The full suite was left to gating.

### Test record (2026-12-22, review loop 1)

- Added a `page_logic.test.js` case for a focused story line, "details (N)" and raw/story toggle
  across a rebuilt timeline; removing any one `keyed()` wrapper makes it fail. The switching case now
  also holds the new campaign's response, and the period case holds a load for 4 s.
- `page_logic.test.js`: 54 passed, 0 failed, 0 skipped. No shipped code changed.

### As shipped (2026-12-22)

- As designed. `tests/js/fakedom.js` also gained `contains()`, which the focus restore calls.
- A full page load straight on `#/c/<cid>` can still make two requests at once for a merged
  campaign: the entry load, then the first snapshot `rev`. Neither is timed; this is the SPEC-0430
  entry behaviour, unchanged.

## Rollout / migration

Static assets only; no data moves. It takes effect when the dashboard serves the new files and the
page is reloaded. Revert the commit to roll back.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
