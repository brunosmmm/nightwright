---
id: SPEC-0611
title: "Flow V3: campaign flow graph in the drilldown"
status: accepted
owner: user
created: 2026-12-21
updated: 2026-12-21
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, visualization, observability]
parent: SPEC-0608
source_idea: IDEA-1526
depends_on: [SPEC-0430, SPEC-0433, SPEC-0609, SPEC-0610]
---

## Context

[SPEC-0609](./0609-flow-v1-flow-definition-and-campaign-overlay.md) shipped the flow definition and
the full campaign overlay (`flow.overlay`: visits, time, cost and runs per node, edge counts,
`other` transitions), readable only through `nw campaign flow`.
[SPEC-0610](./0610-flow-v2-run-cards-on-the-dashboard.md) draws the compact view on dashboard
cards with `static/flow.js`. Opening a card still shows only the state, the live tail, the timeline
and the last 20 runs (`dashboard/campaign.py`, `nw.dashboard.campaign.v1`). To find where a
campaign looped or where its time and cost went, the human has to read the timeline.

This is the third child of
[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) and serves its goal G2 (diagnosis).

## Goals / Non-goals

**Goals**
- The drilldown shows the full-level graph of the campaign: how often each edge was taken, and
  visits, time and cost per node, with the node that took the most time marked.
- Review is drawn expanded into packet, reviewers, collator, triage and divergence.
- Selecting a node narrows the existing timeline and runs to that node.
- Transitions the graph cannot draw are listed.

**Non-goals**
- The roadmap (V4), artifacts on the review edges and an artifact viewer (V5), the aggregate (V6).
- One graph node per individual reviewer: the runs filtered to `reviewers` name each persona.
- Filtering the live tail, keeping the selection in the URL, or selecting more than one node.
- Changing the compact cards, `nw.dashboard.v1`, `queue.py` or the flow's nodes, edges and layout.
- New endpoints, write actions, runtime dependencies, build steps or CSP changes.

## Decision

The drilldown document carries the full flow definition and the campaign's `nw.flow.overlay.v1`,
built by the same reader as `nw campaign flow`. `flow.js` draws the full view from the
definition's layout turned on its side (columns run top to bottom), so it is readable on a phone.
The server side decides which node every run and ledger event belongs to and which node is
dominant; the page only filters and draws.

## Design

### Overlay additions (`agentic/flow.py`, additive to `nw.flow.overlay.v1`)

The schema name does not change. `flow.overlay` also returns:

- **`dominant`**: the id of the leaf with the largest positive `time_s`; a tie goes to the first in
  definition order; null when no leaf has a positive recorded time. Time is used, not cost, because
  subscription runs record no cost.
- **`nodes.<id>.time_basis`**: `"agent"` for the `REVIEWING` leaves and the `review` group (their
  `time_s` is a sum of run durations, SPEC-0609), else `"wall"`. The dominant node is chosen on the
  figure shown, and an agent time is labelled as such. Time spent parked or waiting is in no node.
- **`run_nodes`**: `{run_id: leaf id | null}` for every entry of `runs`, by the same persona to
  leaf mapping the node totals use. A persona in no leaf gives null.
- **`event_nodes`**: `{str(seq): [leaf ids]}` for every ledger event, first matching rule:
  1. An event with a `run_id` whose run has a non-null `run_nodes` entry: that one leaf. A
     `run.start` persona supplies the entry when `runs` lacks the run.
  2. Otherwise the leaf of the state in force at that event. A `transition` event belongs to its
     destination (the entry port for `REVIEWING`).
  3. In `REVIEWING`, an event other than the entering transition belongs to all four `REVIEWING`
     leaves.
  4. In an overlay state (`WAITING`, `PARKED`, `ABANDONED`) the last node state is carried, as the
     badge does. Before the first node state, and in an unknown state, the list is empty.

`flow.full_definition()` is a new pure function returning a fresh copy of the full view:
`{schema: "nw.flow.v1", id, nodes, groups, edges, layout: {full}}`, where `nodes` are the leaves,
`groups` are `{id, label, members}` for each node with children, and `edges` are those with both
ends in `layout.full`.

### Shared reader (`agentic/flowread.py`, `agentic/history.py`)

The full `history.campaign_history` build is not used here: it also computes the header, records,
conductor cost attribution and global records over every campaign directory, and the drilldown
refetches on every queue change. The overlay needs only run rows and gaps, so `history.py` gains:

- `read_ledger_with_gaps(cfg, cid) -> (events, gaps)`: history's own ledger reader, made public.
- `campaign_run_rows(cfg, cid, state, events, *, now, gaps=()) -> (runs, gaps)`: `visit_bounds`,
  `phase_visits` and `_run_rows` over the already-read ledger. It computes no header, records,
  conductor attribution or global records and reads no other campaign. `runs` equals
  `campaign_history(...)["runs"]` for the same files and `now`.

`flowread.campaign_overlay(cfg, cid, state, events, *, now, gaps=())` takes the events and ledger
gaps already read, gets the runs from `campaign_run_rows`, adds the profile `loop_max`, the project
reviewer names and `journey.waiting_for` (as `cli_campaign._flow_overlay` does now) and returns
`flow.overlay`. It does not read the ledger. The CLI and the drilldown both call it, so they agree.
Their `gaps` therefore cover only this campaign's state, ledger and runs; header and record gaps no
longer appear in `nw campaign flow`. It writes nothing, and no queue-side module imports it. The
text output of `nw campaign flow <campaign>` also marks the dominant node (`most time`) and labels
agent time.

### Drilldown document (`nw.dashboard.campaign.v1`, additive)

`dashboard/campaign.build` calls `history.read_ledger_with_gaps` once and passes those events to
both `_story_and_raw` and `flowread.campaign_overlay` (the `timeline` section keeps its own tail
read). It adds:

- `flow_definition`: `flow.full_definition()`.
- `flow`: the overlay.
- `older_runs`: the run rows beyond the newest `RUNS_N`, newest first, in the shape of `runs`, so
  that a node filter sees every run. `runs` itself is unchanged.

Each new key fails alone (`{"error": ...}`), like the existing sections.

### Renderer (`static/flow.js`)

`renderFlow(doc, definition, overlay, caption, opts)`. Without `opts` the compact output is
unchanged. With `opts = {view: "full", selected, onSelect}`:

- **Layout:** `layout.full` `[col, row]` becomes `y` from `col` and `x` from `row`: a main column
  and a side column (`gate_triage`, `divergence`). The `viewBox` is at most 280 units wide,
  `width="100%"` with a CSS `max-width`, and the flow card's side padding is at most 0.5rem. Text is
  at least 10 units and no two node or count texts overlap or clip. `flow.js` still names no node
  id.
- **Groups:** each entry of `definition.groups` is a labelled frame around its members. A group
  whose members sit in one `REVIEWING` state is thereby shown as expanded.
- **Edges:** a counted edge with a count is solid (`is-taken`) and shows the number; with none it
  is faint and dashed (`is-untaken`) with no number. An edge with `counted: false` is a plain thin
  line (`is-internal`), with neither class and no number. Loop edges bow to one side of the column
  and forward edges that skip rows to the other; exact offsets are tuned in implementation.
- **Node box** (at least 44 units high): the label; `×<visits> · <time>`; and, when the node has
  runs, the cost. Missing values are words, never zeros:

| Case | Text |
|---|---|
| `visits` 0 and `runs` 0 | `none recorded` |
| `time_s` null otherwise | `time not recorded` |
| `time_basis: agent` with a time | time followed by `agent` |
| `cost_usd` null with `runs` > 0 | `cost not recorded` |
| `cost_usd` set and `cost_unrecorded_runs` > 0 | cost followed by `+` |

- **Position:** the marks, classes and markers of SPEC-0610 apply to `current_leaf`, else
  `badge.leaf`. When the leaf is null and `current` (or `badge.node`) is a group, the mark is on
  the group's frame.
- **Dominant:** class `is-dominant` and the text `most time`, so it does not depend on color.
- **Selection:** each node is a `<g>` with `tabindex="0"`, `role="button"`, `aria-pressed` and an
  `aria-label` holding its label and figures in full words (including the number of runs without a
  cost). Click, Enter and Space call `onSelect(id)`. The selected node has class `is-selected` and
  a shape of its own. The `<svg>` has `role="group"` (not `img`) and `aria-label` equal to the
  caption.

### Drilldown page (`app.js`, `index.html`, `app.css`)

A new "Flow" card (`#drill-flow`) sits between the state card and "Current run". It holds the
caption, the loop text of SPEC-0610, the graph, and below it:

- **Other transitions:** one line `FROM → TO ×N` per `flow.other` entry; `none` when empty.
- **Unplaced runs:** shown only when there are any, with their count and cost or `not recorded`.
- **Gaps:** one muted line per `flow.gaps` entry.

Selection:

- Selecting a node sets `dv.node`; selecting it again, or the "show all" button, clears it.
  Opening another campaign clears it. It survives a refetch.
- While a node is selected, the Timeline and Runs cards each start with `Showing: <label>` and a
  "show all" button.
- **Runs:** rows from `runs` and `older_runs` whose `flow.run_nodes` entry is the node. Unfiltered,
  only `runs` shows, as today.
- **Timeline:** a story line shows when any of its `seqs` maps to the node in `event_nodes`,
  quiet lines included. Groups and loops with no matching line are hidden, and matching groups are
  open by default. The raw view and the story-less fallback filter by `seq` in the same way.
- No match: `nothing recorded for this node`.
- A `flow` or `flow_definition` error, or either key missing, shows "flow not available" in the
  card; the timeline and runs stay unfiltered and otherwise work.

The card is redrawn with each new drilldown document (which already follows the snapshot stream)
when its input changes, and a focused node keeps focus.

## Alternatives considered

- **Horizontal full graph, as in the layout coordinates** — ten columns cannot carry readable
  labels and figures at 360 px; horizontal scroll hides half of the loop.
- **Two orientations by screen width** — two geometries to test for one graph.
- **A separate `/api/campaigns/<cid>/flow` endpoint** — a second fetch for data that changes with
  the drilldown document.
- **Mapping events and personas to nodes in JavaScript** — a second copy of the definition's rules,
  with no CLI parity.
- **Marking the dominant node by cost** — cost is often not recorded, so the mark would be absent or
  misleading.
- **Raising `RUNS_N`** — changes the unfiltered list and still truncates long campaigns.

## Acceptance criteria

- [ ] The drilldown's `flow` equals `nw campaign flow <campaign> --json` for the same files and
      `now`, and `flow_definition` holds exactly the full leaves, groups, full edges and
      `layout.full` of `flow.definition()`.
- [ ] Each counted edge's number on the page equals the campaign's ledger transitions for that
      edge; untaken edges show no number and are dashed; uncounted edges show neither.
- [ ] Each node shows visits, time and cost equal to `flow.nodes` (which come from the history
      layer), with every text of the node table in its case and no zero drawn for an unrecorded
      value.
- [ ] `dominant` follows its rule (largest time, tie, none) and only that node has `is-dominant`
      and `most time`, on the page and in the CLI text.
- [ ] Packet, reviewers, collator, triage and divergence are separate nodes inside a labelled
      Review frame.
- [ ] The current or parked position is marked on the leaf, or on the group frame when the leaf is
      unknown.
- [ ] `run_nodes` covers every history run and agrees with the per-node `runs` totals;
      `event_nodes` covers every ledger `seq` and follows rules 1 to 4.
- [ ] Selecting a node (click, Enter or Space) narrows the runs, including ones older than the
      newest 20, and the story and raw timeline to that node; selecting again or "show all"
      restores them; the selection survives a refetch and is cleared on another campaign.
- [ ] Every `other` transition is listed with its count; unplaced runs and gaps are shown.
- [ ] At 360 px the graph has no horizontal scroll, text is at least 10 CSS px without overlap and
      each node's tap target is at least 44 px high.
- [ ] A flow error leaves the rest of the drilldown working.
- [ ] `runs`, the compact cards and `nw.dashboard.v1` are unchanged.
- [ ] Building the drilldown reads no other campaign's directory and no conductor journal for the
      flow; the story and the overlay come from one ledger read.
- [ ] Building the drilldown writes nothing; no queue-side module imports `flowread`; `flow.js`
      has no `innerHTML`, `style` attribute or node id; no new endpoint, dependency, build step or
      CSP change.

## Test plan

- **Automated tests:**
  - `tests/test_flow.py` (extended, keeps its marker): `full_definition` against `definition()`;
    `dominant` (largest, tie, none); `time_basis`; `run_nodes` including a project reviewer and an
    unplaced persona; `event_nodes` for each of the four rules, including park and resume.
  - New `tests/test_dashboard_flow_drill.py`, with the single module marker
    `pytestmark = pytest.mark.fast`, on `seed_flow` data plus a campaign with more than 20 runs and
    an `other` transition: the drilldown's `flow` equals the CLI's `--json` with `now` fixed; edge
    counts equal a direct count over the ledger; node time and cost equal the history layer's;
    `older_runs`; one failing section; no file written; no queue-side import of `flowread`;
    `campaign_run_rows` equals `campaign_history(...)["runs"]` with `now` fixed; the drilldown's
    flow builds with `history._header`, `_global_records`, `_conductor_attribution` and
    `_campaign_dir_names` patched to raise; one call to `read_ledger_with_gaps` per build, and an
    unparsable ledger line appears in `flow.gaps`.
    `python3 tools/test_tiers.py --check` exits 0.
  - `tests/js/page_logic.test.js`, on real `campaign.build` output: nodes, frames, edge numbers and
    classes, each node-table text, `most time`, marks on leaf and frame, click and key selection,
    filtered runs and story and raw timeline, "show all", refetch, campaign change, other,
    unplaced, gaps, the error case, and the compact cards unchanged. A geometry check asserts the
    `viewBox` width, box height and that node boxes do not intersect.
  - `tests/test_dashboard_campaign.py`, `test_dashboard_assets.py`, `test_dashboard_page.py` and
    the CLI flow tests are extended for the new keys, card and text output (markers unchanged).
    The existing read-only and import-graph tests cover `flowread`.
- **Performance:** on the real data dir, time `campaign.build` for the campaign with the most
  transitions before and after (median of 5) and record both and the response size here.
- **Manual verification:** serve against the real data dir, in a desktop browser and at 360 px, in
  light and dark: (1) compare three campaigns (one looped, one parked, one older) with
  `nw campaign flow <id>` and `nw campaign show`; (2) select implement and a review node and compare
  the runs with `nw campaign runs <id>`; (3) check that no text or edge count overlaps, that nodes
  are tappable and that the console shows no CSP violation. Record the results here.
- **Regression guard:** the existing dashboard and flow tests pass; `nw queue watch` is untouched.

## Rollout / migration

No flags, migrations or stored data: everything is derived on read. A running dashboard service
serves the new card after a restart.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed and recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` exits 0.

## Open questions

None.
