---
id: SPEC-0608
title: "Flow visualization in the web dashboard: campaign flow graphs, queue roadmap and artifact dataflow"
short_title: Flow visualization
status: accepted
owner: user
created: 2026-12-21
updated: 2026-12-21
milestone: "M9: agentic workflow"
kind: epic
tags: [agentic, dashboard, visualization, observability]
source_idea: IDEA-1523
depends_on: [SPEC-0401, SPEC-0402, SPEC-0406, SPEC-0430, SPEC-0554, SPEC-0555]
---

## Context

Promoted from `IDEA-1523`. On 2026-12-21 the human shared four screenshots of a similar
workflow tool that a friend maintains and asked for visualizations of nightwright's agentic
process and dataflow. The screenshots show:

1. **Workflows:** each process as a flowchart (steps, decisions, parallel groups, sub-workflows,
   loop-back edges with their limits, "asks you" steps), with the model named on each step.
2. **All runs:** one card per run holding a small copy of the same flowchart, the current step
   lit, active runs first, one caption line.
3. **Roadmap:** work items in columns by dependency depth, so one column can run in parallel;
   solid edges once the blocking item is done.

The human agreed to this direction: monitoring first, diagnosis layered on the same graph, in
the web dashboard, and going past the examples by showing history and dataflow as well as
position.

**What nightwright has.** The data exists, but only as lists, tables and text:

- `agentic/journey.py` (`track`, `why`, `waiting_for`): state visits and a plain-language
  caption. `track` keeps only the last 8 visits.
- `agentic/history.py` (SPEC-0406): phase visits, runs, gates and records per campaign, with a
  cache (SPEC-0472) and a cross-campaign index.
- `queue.graph_view` (`nw.queue.graph.v1`, SPEC-0356): the dependency DAG, drawn by
  `nw queue graph` as a text tree.
- `packet-loop-N.json` (SPEC-0554) and `findings-loop-N.json` (SPEC-0555): what the reviewers
  were given and how their findings were merged and scoped.
- The dashboard (SPEC-0400): snapshot, SSE and a campaign drilldown, in static vanilla JS with
  no build step.

**Measured on this host's data dir, 2026-12-21** (all `campaigns/*/ledger.jsonl`):

- 370 campaigns; every `transition` event has a `from`; 51 distinct `from -> to` edges.
- Median 12 transitions per campaign, maximum 189.
- Loops dominate: `REVIEWING -> IMPLEMENTING` 529, `TRIAGING -> IMPLEMENTING` 205, against 301
  `CLOSING -> MERGED`. The current state alone therefore says little about a campaign.
- `PARKED` is entered from eleven different states.
- Only 41 of the 370 campaigns have packet and collated-findings files.

It needs several specs because the graph definition, the renderer, three views and the
cross-campaign aggregation can each ship, be tested and be useful alone.

## Goals / Non-goals

**Goals**
- G1. Monitoring: from the dashboard's first screen, see where every active campaign is, how
  often it has looped, and which ones need the human, without reading a table.
- G2. Diagnosis: open one campaign and see on the same graph how often each edge was taken and
  where time and cost went.
- G3. Dataflow: see which artifacts moved between personas in a loop, with counts, and open them.
- G4. Planning: see the queue as columns by dependency depth.
- G5. Explaining: the same graph with no campaign on it documents how the loop works.
- G6. One flow definition serves every view and is tested against the real state machine.

**Non-goals**
- Changing the queue's behavior, states or transitions. Every view is read-only.
- Making the pipeline configurable. That is SPEC-0348 stage B (IDEA-718 to IDEA-722).
- A graph editor, or new write actions in the dashboard.
- A graphical flow view in the TUI. The payloads are UI-independent, so it can come later.
- New runtime dependencies, a JS build step, a graph library or any external asset.
- Backfilling artifacts for campaigns that ran without the lean flags.

## Decision

1. **One flow definition as data, with two zoom levels.** A builtin, read-only description of
   today's flow names its nodes, the edges between them, the queue states each node covers and
   the personas inside it. The compact level is for cards; the full level is for the campaign
   view. It *describes* `queue.py` and never drives it.
2. **Overlay, not redraw.** A campaign is a small overlay on that definition: current node, visit
   and edge counts, time and cost. Cards, campaign view and aggregate use the same renderer.
3. **Parking is a badge, not edges.** `PARKED` can follow almost any state, so arrows for it
   would hide the flow. A parked campaign shows a badge on the node it parked from, styled by
   who must act (`queue.park_owner`: human or conductor).
4. **Web dashboard first, hand-written SVG.** It already has live updates, auth and a drilldown.
5. **Order: monitoring, diagnosis, roadmap, dataflow, aggregate.** Each step is usable alone.

*Rejected:*
- **Mermaid or Graphviz:** a new dependency, and layouts that shift between updates.
- **Waiting for SPEC-0348 stage B:** none of its child specs exist yet and these views do not
  need configurable pipelines.
- **Deriving the graph only from ledgers:** 51 raw edges are unreadable, and a step that has not
  happened yet would be missing.
- **TUI first:** terminal cells cannot show this graph at card size.

## Architecture / cross-cutting design

### Flow definition (`nw.flow.v1`)

A new pure module, `agentic/flow.py`, holds the definition and the overlay builder:

```
{schema: "nw.flow.v1", id: "default",
 nodes: [{id, label, level: compact|full, parent|null, states: [...], personas: [...],
          kind: step|decision|group|terminal}],
 edges: [{id, from, to, kind: forward|loop, label|null}],
 layout: {compact: {node: [col, row]}, full: {node: [col, row]}}}
```

Compact nodes and the states they cover:

| Node | States |
|---|---|
| spec | `SPEC_WRITING`, `SPEC_REVIEW` |
| implement | `IMPLEMENTING` |
| gates | `GATING`, `TRIAGING` |
| review | `REVIEWING`, `DIVERGENCE_TRIAGE` |
| close | `CLOSING` |
| delivered | `MERGED`, `HANDED_OFF` |

The other states are overlays, not nodes: `QUEUED` and `OPENING` (not started: nothing lit),
`WAITING` (badge on the node of `waiting.resume_to`), `PARKED` (badge on the node it parked
from) and `ABANDONED` (the whole graph dimmed). The full level splits spec, gates and review,
and expands review into packet, the parallel reviewers, collator and triage.

Layout coordinates are part of the definition, so a graph never moves between updates.

**Relation to SPEC-0348.** `nw.flow.v1` is a display description. When IDEA-718 lands
`nw.pipeline.v1`, the flow for a campaign should be derived from its pipeline plus a layout, and
the hand-written default removed. IDEA-718's golden transition fixture should then be shared.

### Campaign overlay (`nw.flow.overlay.v1`)

```
{schema, flow: "default", campaign, current: node|null,
 badge: null | {kind: parked|waiting|abandoned, node, owner, reason},
 nodes: {<id>: {visits, time_s, cost_usd|null, runs}},
 edges: {<id>: count}, other: [{from, to, count}],
 loops, loop_max, caption}
```

- Built from the ledger and the existing builders: `history` for time and cost, `journey.why`
  for `caption`. No second implementation of either.
- The compact overlay in the snapshot carries only `current`, `badge`, `edges`, `loops`,
  `loop_max` and `caption`. The full overlay is built for one campaign on request.

### Invariants every child respects

1. **SPEC-0400's invariants hold:** read-only, never imported by the queue side, every request
   authenticated, payloads built once and shared, no work with zero clients.
2. **Nothing is silently dropped.** A transition the definition does not know is counted in
   `other` and shown as "other transitions". An unknown state renders as an unlit graph with the
   state's name, never an error.
3. **The definition cannot drift.** A test requires every member of `queue.STATES` to be a node
   state or a named overlay. A second test classifies each of the 51 recorded `from -> to` pairs
   as an edge, a move inside one node, an overlay move (into or out of an overlay state), or a
   listed rare exception, which is what `other` counts.
4. **Unknown is not zero.** Subscription runs record `cost_usd = 0` (see SPEC-0552), and old
   campaigns have no artifacts. Views say "not recorded" and never draw a zero as a fact.
5. **CLI parity.** Each payload is available as `--json` from a `nw` command, per SPEC-0400
   invariant 5.
6. **Page rules.** The dashboard's CSP stays as it is, so SVG is styled by classes in `app.css`
   and no inline `style` attributes. The renderer is its own static file (`/flow.js`), added to
   `assets.ROUTES`. All text enters through `textContent`.
7. **Accessible and phone-first.** State is never shown by color alone (shape, label or icon as
   well). Each graph has a text equivalent: its caption. It is readable at 360 px wide in light
   and dark, and motion respects `prefers-reduced-motion`.

## Breakdown / sub-specs

- [ ] Flow V1: flow definition and campaign overlay (project: Meta-Tools) — `agentic/flow.py` with the builtin `nw.flow.v1` (compact and full levels, fixed layout) and the pure `nw.flow.overlay.v1` builder over ledger, history and `journey.why`; `nw campaign flow [CAMPAIGN] [--json]` (no campaign: the definition); drift tests against `queue.STATES` and replayed transitions; no UI
- [ ] Flow V2: run cards on the dashboard (project: Meta-Tools) — compact overlay on active, needs-you, waiting and delivered rows of `nw.dashboard.v1`; `/flow.js` SVG renderer; card grid with title, current node lit, loop count against its limit, park or waiting badge by owner, caption; needs-you first, then active, then delivered dimmed; tap opens the drilldown; live over the existing SSE (depends_on V1)
- [ ] Flow V3: campaign flow graph in the drilldown (project: Meta-Tools) — full-level graph with visit and edge counts, time and cost per node, dominant node marked, review expanded into packet, reviewers, collator and triage; selecting a node filters the existing timeline and runs; other transitions listed (depends_on V2)
- [ ] Flow V4: queue roadmap by dependency depth (project: Meta-Tools) — longest-path depth added to `queue.graph_view` / `nw.queue.graph.v1`; dashboard roadmap view with columns by depth, solid edges once the dependency is delivered, ready items outlined, stubs and external dependencies marked, cycles listed apart, project filter (depends_on V2)
- [ ] Flow V5: artifact dataflow between personas (project: Meta-Tools) — per-loop artifact summary from `packet-loop-N.json`, reviewer verdicts and `findings-loop-N.json` (acceptance criteria covered, findings per reviewer, merged, in scope, out of scope and the follow-up idea) drawn on the review edges with a loop selector; read-only artifact viewer by closed artifact name with a size cap; "not recorded" for campaigns without them (depends_on V3)
- [ ] Flow V6: aggregate flow across campaigns (project: Meta-Tools) — the same graph weighted by transition counts, time and cost over a project and date range from the history index and its cache; median and total loops; `nw campaign flow --aggregate [--project] [--since] [--json]`; dashboard view with the sample size always shown (depends_on V3)

Sequencing / dependencies: V1, then V2. V3 and V4 can run in parallel after V2, except that both
touch `app.js` and `index.html`, so queue them with `--after` if they conflict. V5 and V6 follow
V3. V1 to V3 are the monitoring and diagnosis core; stop there if V5 or V6 prove unneeded.

## Acceptance criteria

- [ ] The dashboard's first screen shows one flow card per active and needs-you campaign with the
      correct node lit, its loop count and, when parked, who must act; it updates without a reload.
- [ ] Opening a campaign shows edge counts equal to its ledger's transition counts, and node
      times and costs equal to those of the history layer.
- [ ] The roadmap shows every node and edge of `nw queue graph --json` in its depth column.
- [ ] For a campaign with lean artifacts, each loop shows its findings raised, merged, in scope
      and out of scope, equal to the files, and each artifact opens. For one without, the view
      says "not recorded".
- [ ] The aggregate view's edge counts equal a direct count over the same ledgers.
- [ ] Adding a state to `queue.STATES` without describing it in the flow fails a test.
- [ ] Every view is available as JSON from the CLI, and serving them writes nothing outside the
      dashboard's own files.
- [ ] No new runtime dependency, build step or external request; the CSP is unchanged.

## Test plan

- **Integration/e2e tests:** extend the SPEC-0400 fixture (`tests/fixtures/dashboard_data.py`)
  with a looping campaign, a human-parked and a conductor-parked campaign, a waiting one, one with
  lean artifacts and one without. Drive the real server: the snapshot has the compact overlays,
  the drilldown has the full one, the roadmap matches `nw queue graph --json`. Re-run the read-only
  and import-graph tests with the new endpoints. Run the page's JS under node on that real output
  (as `tests/test_dashboard_page_logic.py` does), checking lit node, badges, counts and text.
- **Performance:** snapshot build time on the real data dir before and after V2; the compact
  overlay must not re-read unchanged ledgers. Record both numbers in V2.
- **Manual verification:** against the real data dir, in a desktop browser and on the phone, light
  and dark: (1) compare five live or recent campaigns with `nw campaign show`; (2) compare the
  roadmap with `nw queue graph`; (3) open one lean and one older campaign. Record the results here.

## Rollout / sequencing

Each child lands on its own and leaves the dashboard complete: cards add to the page in V2, and
the existing lists stay until V2's cards have been used in practice. No flags or migrations:
overlays are derived on read.

## Definition of done

- [ ] All child specs `done` or `superseded` (the linter gates this).
- [ ] Integration test plan executed; affected tests green.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None. Visual details (colors, exact spacing, how edge weight is drawn) are decided in V2 and V3
and tuned from use.
