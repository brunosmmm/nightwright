---
id: SPEC-0614
title: "Flow V6: aggregate flow across campaigns"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
milestone: "M9: agentic workflow"
kind: feature
parent: SPEC-0608
tags: [agentic, dashboard, visualization, observability]
source_idea: IDEA-1529
depends_on: [SPEC-0406, SPEC-0609, SPEC-0611, SPEC-0613]
---

## Context

[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) draws one flow definition with a
campaign laid over it. Its last child is the same graph laid over many campaigns: which loops the
work actually takes, and where time and cost go, for a project and a date range. One campaign
cannot answer that.

What exists:

- `agentic/flow.py`: `overlay()` gives one campaign's edge counts, `other` transitions, and per-node
  visits, time, cost and runs; `full_definition()` is what the drilldown draws.
- `agentic/flowread.py`: the reads behind one overlay, shared by the CLI and the dashboard.
- `agentic/history.py`: `history_index` rows and `filter_index` (project, `since`, `until`, by
  `closed_at` else `created_at`). A row holds no edge counts and no per-node figures. Without the
  history cache (opt-in, [SPEC-0536](./0536-history-cache-opt-in.md)) `history_index` builds every
  campaign's full document; with it, a read may write under `cache_dir`.
- `dashboard/static/flow.js` `renderFull`: the SVG renderer of the drilldown.

## Goals / Non-goals

**Goals**
- G1. One aggregate document over the campaigns of a project and date range: transition counts,
  node time and cost, median and total loops.
- G2. The same figures from the CLI and on the drilldown's graph in the dashboard.
- G3. The sample size is always shown, and so is how much of the sample each time and cost figure
  covers.

**Non-goals**
- Trends over time, comparison of two ranges or cohorts, and filters other than project and dates.
- Listing or opening the campaigns behind an edge or node.
- Per-loop artifact figures ([SPEC-0613](./0613-flow-v5-artifact-dataflow-between-personas.md))
  in the aggregate.
- Changing the history index, its cache format, or any queue behavior.
- Live push of the aggregate view. It is read when opened, filtered or refreshed.

## Decision

The aggregate is the **sum of the per-campaign overlays**: each sampled campaign goes through
`flow.overlay`, and a pure `flow.aggregate` adds the results. No counting, time or cost rule is
written a second time.

The sample is selected by the **history index's rules** (the same four fields and `filter_index`),
read from `state.json` and the ledger. It contains the campaigns that `nw campaign history --list`
lists under the same filters, including live ones, except those the aggregate cannot read, which are
named in `unreadable`. The dashboard keeps finished campaigns' summaries
in an in-process memo keyed by `history.campaign_signature`. Neither path builds history documents
or writes a cache.

The dashboard view is a new page, `#/flow`, that draws the document with `renderFull`.

## Design

### Selection (`agentic/history.py`)

A new pure `campaign_scope(state, events) -> {project, outcome, created_at, closed_at}` is taken out
of `_header`, which then calls it, so index rows do not change. `flowread` passes these rows to
`filter_index`.

### Summing (`agentic/flow.py`)

`aggregate(summaries, *, filters, projects, unreadable, now) -> dict` is pure. One summary is
`{campaign, outcome, created_at, closed_at, loops, edges, other, nodes, unplaced, gaps}`: `edges`,
`other`, `nodes` and `unplaced` come from `overlay()`, and `loops` is `history.count_loops(events)`
(the index's definition). It returns:

```
{schema: "nw.flow.aggregate.v1", flow: "default", generated_at,
 filters: {project|null, since|null, until|null},
 projects: [name],                      # every project in the data dir, unfiltered
 sample: {campaigns, merged, handed_off, abandoned, live, unreadable, with_gaps},
 unreadable: [{campaign, reason}],
 span: {first|null, last|null},         # of closed_at else created_at over the sample
 edges: {<id>: count},                  # transitions taken, definition order
 edge_campaigns: {<id>: campaigns},     # campaigns that took it at least once
 other: [{from, to, count, campaigns}],
 nodes: {<id>: {visits, campaigns, time_s|null, time_campaigns, time_basis,
                cost_usd|null, cost_campaigns, cost_unrecorded_runs, runs}},
 loops: {total, median|null, max|null},
 unplaced: {runs, cost_usd|null},
 dominant: leaf|null,                   # leaf with the greatest summed time_s
 current: null, current_leaf: null, badge: null,
 caption}
```

- `edges` and `nodes` keep the overlay's shapes, so `renderFull` takes the document as an overlay.
- A node's `time_s` and `cost_usd` sum the campaigns that recorded one, and are `null` when none
  did. `time_campaigns` and `cost_campaigns` say how many that was; `campaigns` counts those with
  at least one visit or run there. Queued, parked and waiting time belongs to no node.
- A live campaign contributes its figures up to `generated_at`.
- `loops.median` is over every sampled campaign, zero-loop ones included.
- `caption` is one sentence, e.g. `12 campaigns (9 merged, 1 abandoned, 2 live); 31 loops, median
  2`. An empty sample reads `no campaigns match`.

### Reads (`agentic/flowread.py`)

`AggregateReader(cfg).read(*, project=None, since=None, until=None, now)`:

1. For each campaign directory (those of `history._campaign_dir_names`, so no symlinks, as in the
   index), read `state.json` and the ledger (`read_ledger_with_gaps`) and form the scope row.
2. Select with `filter_index`. An invalid date raises `ValueError`.
3. For each selected campaign, build the summary from `campaign_run_rows` and `FL.overlay`, with the
   project's reviewer names. `loop_max` is not needed and is not resolved.
4. Call `FL.aggregate`.

A campaign is unreadable when its ledger raises OSError or its summary raises. It is listed in
`unreadable` with the reason and left out of `sample.campaigns`; the others are still summed. A step
1 failure is listed whatever the filters (its scope is unknown); a step 3 failure can occur only for
a selected campaign.

A missing or unparsable `state.json` is not by itself unreadable. As in the index, the campaign has
state `{id: cid, state: null}`, so it has no project and counts as live. It is summed, with a
`state.json: missing or unparsable` gap, and counted in `with_gaps`. `nw campaign flow <cid>` refuses
such a campaign.

The reader memoizes the scope row of every campaign, and the summary of campaigns in a terminal
state, by `campaign_signature`. Live and parked campaigns' summaries are rebuilt on each read
because their time grows. A lock makes concurrent reads build once. Nothing is written to disk.

### CLI

`nw campaign flow --aggregate [--project P] [--since D] [--until D] [--json]`. Dates are
`YYYY-MM-DD` or ISO-8601, as in `nw campaign history`. `--aggregate` with a CAMPAIGN, or
`--project`/`--since`/`--until` without `--aggregate`, is a usage error. `--json` prints
`nw.flow.aggregate.v1`. Without it: the caption and filters, a table of counted edges, a table of
nodes, the `other` transitions, and the unreadable campaigns. The node table shows each time and cost
figure with `J/N` and `K/N` coverage (J = the node's `time_campaigns`, K = its `cost_campaigns`, N =
`sample.campaigns`), and "not recorded" for `null`.

### Dashboard

- `GET /api/flow/aggregate?project=&since=&until=` (empty parameter means no bound), served by one
  `AggregateReader` per server, shared by both listeners as `roadmap.beside` does. The body is the
  document plus `definition` (`FL.full_definition()`). A bad date is 400; an unknown project is an
  empty sample; a build failure is 503. It has SPEC-0400's authentication and read-only rules. The
  code is in `dashboard/aggregate.py`, loaded lazily.
- Page `#/flow[/<project>[/<since>[/<until>]]]` (`app.js`, a new section in `index.html`), linked
  from the Flows card on the first screen. It has a project select, two date inputs, a Refresh
  button and a way back.
- Above the graph, always, including when empty or filtered: the sample line
  (`N campaigns: a merged, b handed off, c abandoned, d live`), plus the unreadable and with-gaps
  counts when not zero, and the date span.
- Under the sample line, always visible: `loops: T total, median M, max X` (from `loops`; median and
  max read `none` for an empty sample).
- The graph is `renderFull`. A new option `edgeWeights` (`{edge id: 1..4}`, `ceil(4 * count /
  max count)`) adds a class that sets the stroke width in `app.css`; the count stays written on the
  edge. No node is lit and there is no badge.
- Selecting a node shows `time T, recorded in J of N campaigns` (or `time not recorded`) and `cost
  $X, recorded in K of N campaigns` (or `cost not recorded`), where J = `time_campaigns`, K =
  `cost_campaigns` and N = `sample.campaigns`.
- `other` transitions are listed as "other transitions", and the caption is the text equivalent.
- SPEC-0608's page rules hold: no inline style, `textContent` only, readable at 360 px in light and
  dark, unchanged CSP, no new static file.

## Alternatives considered

- **Call `history_index` for the sample, or store flow figures in the index.** The rows lack the
  figures, so the ledgers must be read anyway. Without the cache the call builds every document; with
  it, a dashboard request would write cache files, against SPEC-0400's read-only rule; storing the
  figures needs a cache format change. This narrows the epic's "from the history index and its
  cache" to the index's selection rules, held equal by a test.
- **Count edges directly from raw ledgers in a new pass.** A second implementation that would drift
  from the drilldown.
- **A persistent aggregate cache.** Not justified until the measured cold read says so.
- **Put the aggregate in the snapshot.** It would cost work on every refresh for a page rarely open.

## Acceptance criteria

- [x] For the same data and filters, each edge count and `other` count in the aggregate equals a
      direct count over the sampled ledgers' `transition` events, and equals the sum of the
      `nw campaign flow <cid> --json` counts of those campaigns that `nw campaign flow` can read.
- [x] Node `visits`, `runs`, `time_s` and `cost_usd` equal the sums over the sampled campaigns'
      overlays (same `now`); a figure no campaign recorded is `null`, shown "not recorded", never 0.
- [x] For no filter, a project, `since`, `until` and their combination, every campaign of
      `filter_index(history_index(cfg, cache=False), ...)` is sampled or listed in `unreadable`, and
      every sampled campaign is one of them.
- [x] `loops.total`, `median` and `max` match the index rows' `loops` for the sample.
- [x] An unreadable campaign is listed with its reason and the rest are still summed; a campaign
      with no `state.json` is summed and counted in `with_gaps`; a transition the definition does not
      know appears in `other`.
- [x] A second read by the same `AggregateReader` rebuilds no unchanged terminal campaign's summary,
      and rebuilds one after its ledger grows.
- [x] `nw campaign flow --aggregate` supports `--project`, `--since`, `--until` and `--json`, and
      the invalid combinations in Design fail with a usage error. In its text output, every node time
      and cost figure is shown with the number of campaigns that recorded it, out of the sample size.
- [x] The endpoint returns the CLI's document plus `definition` (equal apart from `generated_at` and
      live durations), requires authentication, answers 400 for a bad date, and writes nothing in the
      data dir or `cache_dir`, with the history cache both off and on.
- [x] The page shows as visible text the sample line and the total, median and max loops in every
      state including zero campaigns. It shows the counts and node figures of the document, weighted
      edges, and the "other transitions" list; every node time and cost figure is shown, in the
      selected node's detail, with the number of campaigns that recorded it, out of the sample size.
      The page is reachable from the first screen.
- [x] No new runtime dependency, build step, external request or static file; CSP unchanged; no
      queue-side module imports the new code.

## Test plan

- **Automated, `tests/test_flow_aggregate.py`** (new, one module marker `pytestmark =
  pytest.mark.fast`): pure `aggregate` sums, median (odd, even, empty), `null` against zero,
  `dominant`, caption; `AggregateReader` on a temp data dir with looping, parked, live, merged,
  abandoned, unrecorded-cost, unknown-transition, unreadable-ledger, failing-summary and
  no-`state.json` campaigns, checked against a direct ledger count, per-campaign overlays and
  `filter_index(history_index(...))`, with and without a project filter; the memo (count
  `FL.overlay` calls); CLI text (including `J/N` and `K/N` coverage), `--json` and usage errors.
- **Automated, `tests/test_dashboard_flow_aggregate.py`** (new, `pytestmark =
  pytest.mark.fast`): the real server over the extended `tests/fixtures/dashboard_data.py`: document
  equals the CLI's, auth, 400, empty project, data dir and `cache_dir` unchanged with the cache off
  and on; the page's JS under node on that real payload (as `tests/test_dashboard_page_logic.py`
  does): routing, filters, sample line, loops line (total, median, max), edge counts and weight
  classes, node detail with time and cost coverage, "not recorded", empty sample.
- **Regression guard:** affected tests, including `tests/test_flow.py`, the history tests (index
  rows unchanged by `campaign_scope`), `tests/test_dashboard_flow_drill.py`,
  `tests/test_dashboard_imports.py`, `tests/test_dashboard_readonly.py` and the asset tests.
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification**, against the real data dir:
  1. `nw campaign flow --aggregate --project Meta-Tools --json`; compare `sample.campaigns` with
     `nw campaign history --list --project Meta-Tools --json` and three edge counts with a direct
     count over the ledgers.
  2. Open `#/flow` in a desktop browser and on the phone, light and dark; change project and dates,
     select a node, pick a range with no campaigns.
  3. Record here the cold and warm request times over all campaigns.

### Test record (2026-12-22)

- **Automated:** `python3 tools/affected_tests.py --guards --exclude-marks=integration,tui,remote,perf
  --include tests/test_agentic_dogfood_config.py --include tests/test_agentic_project.py --run uv
  run pytest -q -n 6`, without `-x`: 2507 passed, 7 skipped. It includes `test_flow_aggregate.py`,
  `test_dashboard_flow_aggregate.py` (which runs `tests/js/flow_aggregate.test.js` under node),
  `test_flow.py`, the history, drilldown and dashboard tests and `test_completion.py`.
  `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The full suite was
  left to gating.
- **Manual verification, real data dir (381 campaigns):**
  1. For `Meta-Tools`, `sample.campaigns` and the length of `nw campaign history --list --json` are
     both 348, none unreadable; loops total 678 and max 28 in both. Five edge counts equal a direct
     count over those ledgers: `implement>gate_run` 1075, `gate_run>review_packet` 885,
     `review_triage>implement` 489, `gate_run>gate_triage` 308, `review_triage>close` 308. The
     history list, uncached, took 1544 s; the aggregate command took 5 s.
  2. Headless Chromium on loopback at 360 px and 1200 px, light and dark: opened from the first
     screen's link, implement selected, no horizontal scroll, no text outside its box, no console
     errors. Project `RatosBar`, then two `From` dates that match no campaign, updated the address
     and the sample line; the empty range read `median none, max none`.
  3. `GET /api/flow/aggregate` over all campaigns: cold 5.3 s, warm 0.09 s (10,126 bytes).
- **Not done:** the check on a physical phone and in a desktop browser window; headless Chromium
  stood in for both, as in SPEC-0611 to SPEC-0613. The Definition of done boxes are ticked on that
  basis.

- **Added after review:** the unfiltered CLI text's time and cost coverage (with K below N) and an
  edges-table row against `--json`; a late response for old filters is dropped; two requests to
  the server reuse one reader's memo; also unplaced runs, control-character stripping and the memo
  rebuild on new reviewer names. Each of these behaviours, broken on purpose, made a test fail. The
  same affected command: 2511 passed, 7 skipped; tier check exit 0. No product code changed, and
  the manual checks were not rerun.

### As shipped

- A box's figure line that is too long for it (large sums) is split in two, and every box grows
  alike. The renderer is shared, so this also applies to a drilldown with figures that long.
- The node detail also gives visits, runs and the count of runs without a recorded cost, and adds
  the figures of the group frame the node belongs to (a frame cannot be selected).
- Unplaced runs are shown, on the page and in the CLI text, when there are any.
- A memoized terminal summary is also rebuilt when the project's reviewer persona names change.
- The CLI's text form strips control characters from what it prints.
- The page's node tests are in `tests/js/flow_aggregate.test.js`; the fixture is `seed_aggregate`.
  `docs/WORKFLOW.md` mentions the command and the page.

## Rollout / migration

No migration or flag: the document is derived on read, and the drilldown, cards and roadmap are
unchanged. The running dashboard picks the page up on its usual restart on code change.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and noted here.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
