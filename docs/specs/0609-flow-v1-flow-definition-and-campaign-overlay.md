---
id: SPEC-0609
title: "Flow V1: flow definition and campaign overlay"
status: done
owner: user
created: 2026-12-21
updated: 2026-12-21
milestone: "M9: agentic workflow"
kind: feature
parent: SPEC-0608
tags: [agentic, visualization, observability, cli]
source_idea: IDEA-1524
depends_on: [SPEC-0406]
---

## Context

First child of [SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md)
(flow visualization in the web dashboard). Every view in that epic draws one graph of the agentic
loop with a campaign laid over it. Neither exists as data today:

- `queue.STATES` (`src/nightwright/agentic/queue.py:84`) lists the states, but nothing describes
  the steps, the edges between them or the personas inside each step.
- `agentic/journey.py` gives state visits (`track`, the last 8 only) and a caption (`why`,
  `waiting_for`).
- `agentic/history.py` (SPEC-0406) gives state time (`phase_visits`), runs with persona, cost and
  duration (`campaign_history`) and the fix-loop helpers (`count_loops`, `loop_max`).

On 2026-12-21 the ledgers on this host held 51 distinct `from -> to` transition pairs. This spec
adds the definition, the overlay builder and a CLI view of both. It adds no UI.

## Goals / Non-goals

**Goals**
- One builtin, read-only flow definition (`nw.flow.v1`) at two zoom levels with a fixed layout.
- A pure overlay builder (`nw.flow.overlay.v1`), compact and full, over ledger, history and
  `journey.why`.
- `nw campaign flow [CAMPAIGN] [--json]`.
- Tests that fail when the definition drifts from the state machine or the personas.

**Non-goals**
- Any dashboard, TUI, SVG or JS change (V2 and later).
- Changing queue behavior, states, transitions or what gets written to a ledger.
- Aggregation across campaigns (V6), artifacts (V5) and roadmap depth (V4).
- Deriving the flow from a configurable pipeline (SPEC-0348 stage B).

## Decision

A new pure module, `src/nightwright/agentic/flow.py`, holds the definition as data and builds
campaign overlays from already-read inputs. It describes `queue.py` and never drives it; the
queue side does not import it. `nw campaign flow` does the reading and prints either the
definition or one campaign's full overlay. Edge counts are direct ledger transition counts:
nothing is inferred across a park or a wait. Every transition is classified as an edge, a move
inside one node, an overlay move or `other`, so none is silently dropped.

## Design

### Definition (`nw.flow.v1`)

```
{schema: "nw.flow.v1", id: "default",
 nodes: [{id, label, level: compact|full, parent|null, states: [...], personas: [...],
          kind: step|decision|group|terminal}],
 edges: [{id, from, to, kind: forward|loop, label|null, counted: bool}],
 ports: {REVIEWING: {entry: "review_packet", exit: "review_triage"}},
 layout: {compact: {node: [col, row]}, full: {node: [col, row]}}}
```

`flow.definition()` returns a fresh copy (callers cannot mutate the builtin).

**Levels.** The compact view is every node with `level: compact`. The full view is every leaf
(a node no other node names as `parent`). `implement`, `close` and `delivered` are compact nodes
without children, so they appear in both. A group's `states` and `personas` are the union of its
children's.

| Compact node | Full leaf (kind) | States | Personas | Compact `[col,row]` | Full `[col,row]` |
|---|---|---|---|---|---|
| spec (group) | spec_write (step) | `SPEC_WRITING` | spec_writer | 0,0 | 0,0 |
| | spec_review (decision) | `SPEC_REVIEW` | spec_reviewer | | 1,0 |
| implement (step) | itself | `IMPLEMENTING` | implementer | 1,0 | 2,0 |
| gates (group) | gate_run (decision) | `GATING` | none | 2,0 | 3,0 |
| | gate_triage (step) | `TRIAGING` | gate_triager | | 3,1 |
| review (group) | review_packet (step) | `REVIEWING` | review_marshal | 3,0 | 4,0 |
| | reviewers (group) | `REVIEWING` | `personas.REVIEWER_PERSONAS` | | 5,0 |
| | collator (step) | `REVIEWING` | findings_collator | | 6,0 |
| | review_triage (decision) | `REVIEWING` | review_triager | | 7,0 |
| | divergence (decision) | `DIVERGENCE_TRIAGE` | divergence_triager | | 7,1 |
| close (step) | itself | `CLOSING` | conflict_resolver | 4,0 | 8,0 |
| delivered (terminal) | itself | `MERGED`, `HANDED_OFF` | none | 5,0 | 9,0 |

`flow.OVERLAY_STATES = ("QUEUED", "OPENING", "WAITING", "PARKED", "ABANDONED")` are not nodes.
`flow.OFF_FLOW_PERSONAS` names every builtin persona that is deliberately in no leaf.

**Edges.** An edge id is `"<from>><to>"`. An edge is in a view when both its ends are.

- Compact: `spec>implement`, `implement>gates`, `gates>review`, `gates>close`,
  `gates>implement` (loop), `review>implement` (loop), `review>close`, `close>gates` (loop),
  `close>delivered`.
- Full only: `spec_write>spec_review`, `spec_review>spec_write` (loop), `spec_review>implement`,
  `spec_write>implement`, `implement>gate_run`, `gate_run>gate_triage`,
  `gate_triage>gate_run` (loop), `gate_triage>implement` (loop), `gate_run>review_packet`,
  `gate_run>close`, `gate_triage>close`, `review_packet>reviewers`, `reviewers>collator`,
  `collator>review_triage`, `review_triage>implement` (loop), `review_triage>divergence`,
  `divergence>implement` (loop), `review_triage>close`, `close>gate_triage` (loop).
- `close>delivered` is shared by both views.

The three edges inside `REVIEWING` (`review_packet>reviewers`, `reviewers>collator`,
`collator>review_triage`) are not state transitions. They have `counted: false`, never appear in
an overlay's `edges`, and a renderer must not show them as zero.

**Ports.** A leaf that alone holds a state is that state's entry and exit. `REVIEWING` is shared
by four leaves, so a transition into it lands on `review_packet` and one out of it leaves from
`review_triage`, whether or not those personas ran.

### Transition classes

`flow.classify(frm, to)` returns, in this order:

1. `overlay`: either end is in `OVERLAY_STATES`.
2. `other`: either end is unknown, or the pair is in
   `flow.RARE_TRANSITIONS = {("SPEC_WRITING", "CLOSING"), ("TRIAGING", "DIVERGENCE_TRIAGE")}`.
3. `internal`: both states belong to the same compact node, and `exit(frm)` and `entry(to)` are
   the same leaf or have a full-level edge.
4. `edge`: the compact edge between the two nodes exists, and so does the full-level edge
   `exit(frm)>entry(to)`.
5. `other`: anything else, including a pair the definition can draw in only one of the views.

For `edge` and `internal`, the overlay adds one to the compact edge (if any) and to the full edge
`exit(frm)>entry(to)` (if any); when both have the same id it is counted once. Only
`from`/`to` of `type: transition` events are read; a missing `from` is the previous `to`
(`QUEUED` first), as in `history.phase_visits`.

### Recorded transitions (2026-12-21)

All distinct `transition` pairs in this host's campaign ledgers, counted on 2026-12-21 (a later
snapshot than the figures in the epic). This table is the source of the replay fixture; `class` is
the expected result of `flow.classify`.

| from | to | count | class |
|---|---|---|---|
| `CLOSING` | `HANDED_OFF` | 20 | edge |
| `CLOSING` | `MERGED` | 306 | edge |
| `CLOSING` | `PARKED` | 84 | overlay |
| `CLOSING` | `TRIAGING` | 116 | edge |
| `DIVERGENCE_TRIAGE` | `IMPLEMENTING` | 4 | edge |
| `DIVERGENCE_TRIAGE` | `PARKED` | 20 | overlay |
| `GATING` | `CLOSING` | 38 | edge |
| `GATING` | `PARKED` | 50 | overlay |
| `GATING` | `REVIEWING` | 964 | edge |
| `GATING` | `TRIAGING` | 314 | internal |
| `HANDED_OFF` | `MERGED` | 19 | internal |
| `IMPLEMENTING` | `GATING` | 1155 | edge |
| `IMPLEMENTING` | `PARKED` | 65 | overlay |
| `OPENING` | `CLOSING` | 37 | overlay |
| `OPENING` | `IMPLEMENTING` | 156 | overlay |
| `OPENING` | `PARKED` | 4 | overlay |
| `OPENING` | `SPEC_WRITING` | 173 | overlay |
| `PARKED` | `ABANDONED` | 36 | overlay |
| `PARKED` | `CLOSING` | 66 | overlay |
| `PARKED` | `GATING` | 71 | overlay |
| `PARKED` | `IMPLEMENTING` | 107 | overlay |
| `PARKED` | `QUEUED` | 21 | overlay |
| `PARKED` | `REVIEWING` | 32 | overlay |
| `PARKED` | `SPEC_REVIEW` | 2 | overlay |
| `PARKED` | `SPEC_WRITING` | 14 | overlay |
| `PARKED` | `WAITING` | 139 | overlay |
| `QUEUED` | `ABANDONED` | 15 | overlay |
| `QUEUED` | `OPENING` | 370 | overlay |
| `QUEUED` | `PARKED` | 15 | overlay |
| `REVIEWING` | `CLOSING` | 333 | edge |
| `REVIEWING` | `DIVERGENCE_TRIAGE` | 23 | internal |
| `REVIEWING` | `IMPLEMENTING` | 536 | edge |
| `REVIEWING` | `PARKED` | 112 | overlay |
| `SPEC_REVIEW` | `IMPLEMENTING` | 132 | edge |
| `SPEC_REVIEW` | `PARKED` | 9 | overlay |
| `SPEC_REVIEW` | `SPEC_WRITING` | 103 | internal |
| `SPEC_WRITING` | `CLOSING` | 2 | other |
| `SPEC_WRITING` | `IMPLEMENTING` | 34 | edge |
| `SPEC_WRITING` | `PARKED` | 15 | overlay |
| `SPEC_WRITING` | `SPEC_REVIEW` | 241 | internal |
| `TRIAGING` | `DIVERGENCE_TRIAGE` | 1 | other |
| `TRIAGING` | `GATING` | 115 | internal |
| `TRIAGING` | `IMPLEMENTING` | 207 | edge |
| `TRIAGING` | `PARKED` | 107 | overlay |
| `WAITING` | `CLOSING` | 50 | overlay |
| `WAITING` | `GATING` | 25 | overlay |
| `WAITING` | `IMPLEMENTING` | 44 | overlay |
| `WAITING` | `PARKED` | 8 | overlay |
| `WAITING` | `REVIEWING` | 8 | overlay |
| `WAITING` | `SPEC_REVIEW` | 1 | overlay |
| `WAITING` | `SPEC_WRITING` | 3 | overlay |

### Overlay (`nw.flow.overlay.v1`)

```python
compact_overlay(state, ledger, *, loop_max=None, waiting=None) -> dict
overlay(state, ledger, *, runs, now, loop_max=None, waiting=None, gaps=()) -> dict
```

Both are pure: no filesystem, config or clock access. `runs` is the `runs` list of
`history.campaign_history`.

`compact_overlay` returns exactly `schema`, `flow`, `campaign`, `current`, `badge`, `edges`
(compact ids only), `loops`, `loop_max` and `caption`. It needs no run directories, so V2 can
build it from the snapshot's reads.

`overlay` returns those (with compact and full edge ids in `edges`) plus `state`,
`current_leaf`, `nodes`, `unplaced`, `other` and `gaps`.

- `current`: the compact node of `state.state`; null for an overlay state or an unknown state.
  `state` always carries the raw name.
- `current_leaf`: the leaf of that state. In `REVIEWING` it is the leaf of the persona of the
  latest `run.start` without a `run.end`, else null (only the group is lit).
- `badge`: null, or `{kind, node, leaf, owner, reason}`.
  - `PARKED`: `kind: parked`; node and leaf are those of the last node state in the ledger
    (null if none, for example `QUEUED -> PARKED`); `owner` is `queue.park_owner(park.reason)`;
    `reason` is `park.reason`.
  - `WAITING`: `kind: waiting`; node and leaf are those of `waiting.resume_to` (null for
    `QUEUED`); `owner` null; `reason` is `waiting.reason`.
  - `ABANDONED`: `kind: abandoned`; node and leaf of the last node state; `owner` null;
    `reason` is the last transition's reason.
  - A `leaf` whose state is `REVIEWING` is null.
  - A pending `park_requested` is not a badge; the campaign is still in its state.
- `loops`: `counters.loops`, the number the limit applies to and the one the dashboard rows show
  (a resume that resets loops resets it; the `edges` counts keep the whole history).
  `loop_max`: the caller's value (`history.loop_max`), null when unknown.
- `caption`: `journey.why(state, ledger, waiting, loops="N/M")`, with `?` for an unknown limit.
- `nodes`: one entry for every node id in the definition:
  `{visits, time_s, cost_usd, cost_unrecorded_runs, runs}`.
  - `visits`: entries into the node from a different node. Overlay states in between do not make a
    new visit (`IMPLEMENTING -> PARKED -> IMPLEMENTING` is one). For the four `REVIEWING` leaves it
    is the number of distinct `loop` values among the leaf's runs.
  - `time_s`: seconds in the node's states, from `history.phase_visits`. For the four
    `REVIEWING` leaves, which share one state, it is the sum of their runs' `duration_s` (agent
    time, which can exceed wall time for parallel reviewers). Null when the node was never
    visited or no duration is recorded.
  - `runs`: runs whose persona belongs to the node.
  - `cost_usd`: the sum of the recorded positive `cost_usd` of those runs, null when none is
    positive (unknown is not zero). `cost_unrecorded_runs` counts runs with a null or zero cost.
- `unplaced`: `{runs, cost_usd}` for runs whose persona is in no leaf, with the same cost rule.
- `other`: `[{from, to, count}]`, state names, for every `other` transition.
- `edges`: only ids with a count above zero.

The start and end that `_campaign_history` passes to `phase_visits` (`history.py:1139`) move into
one helper, `history.visit_bounds(state, events, now)`, used by both, so node times equal the
history layer's. `_campaign_history`'s output does not change.

### CLI

`nw campaign flow [CAMPAIGN] [--json]` in `agentic/cli_campaign.py`:

- Without `CAMPAIGN`: the definition (`--json`: `nw.flow.v1`; text: nodes with states and
  personas, then edges).
- With `CAMPAIGN` (campaign id or spec id via `_campaign_arg`, with campaign-id completion): the
  full overlay (`--json`: `nw.flow.overlay.v1`; text: state and caption, badge, a table of nodes,
  edge counts, other transitions). A missing cost or time prints `not recorded`; an unknown state
  prints its name. It reads `state.json`, the ledger and
  `history.campaign_history(cfg, cid, cache=False)`, takes `waiting` from
  `journey.waiting_for`, and writes nothing.
- An unknown campaign exits non-zero with the resolver's message.

## Alternatives considered

- **Derive the graph from ledgers** — 51 raw pairs are unreadable and unhappened steps vanish.
- **Count a resume after a park or wait as the edge it continues** — infers a transition that the
  ledger does not record, and breaks "edge counts equal transition counts".
- **Arrows for `PARKED` and `WAITING`** — they can follow almost any state and hide the flow.
- **A second time and cost walk inside `flow.py`** — would disagree with `nw campaign history`.

## Acceptance criteria

- [x] `nw campaign flow --json` prints a `nw.flow.v1` document with the nodes, levels, states,
      personas, edges, ports and layout coordinates of the Design; every node in a view has
      coordinates in that view and every edge's ends and id are consistent.
- [x] Every member of `queue.STATES` is in exactly one of: a compact node's states,
      `OVERLAY_STATES`. Adding a state to `STATES` alone fails a test.
- [x] Every builtin persona, `review_marshal` and `findings_collator` is in exactly one leaf or in
      `OFF_FLOW_PERSONAS`.
- [x] The 51 recorded pairs classify as in the "Recorded transitions" table (12 `edge`,
      6 `internal`, 31 `overlay`, 2 `other`).
- [x] Over every ordered pair of `queue.STATES`, an `edge` or `internal` pair between two
      different leaves has a full-level edge.
- [x] A `TRIAGING -> CLOSING` transition is counted on `gates>close` and `gate_triage>close`.
- [x] Replaying those transitions, each compact edge's count equals the number of `edge`
      transitions between its nodes, and `other` lists exactly the `other` pairs with counts. An
      unknown transition is counted in `other`, and an unknown current state gives
      `current: null` with the name in `state`, without an error.
- [x] Parked campaigns get a badge on the node they parked from with the owner from
      `queue.park_owner` (human and conductor cases); waiting ones on the node of `resume_to`;
      abandoned ones are badged `abandoned`; `QUEUED` and `OPENING` light nothing.
- [x] `loops` equals `counters.loops`, and `caption` equals `journey.why` for the same inputs.
- [x] Node times equal the history layer's state times; node costs plus `unplaced` equal the sum
      of the history runs' positive costs; a node with only zero or missing costs has
      `cost_usd: null`.
- [x] `compact_overlay` returns only the listed keys and compact edge ids.
- [x] `nw campaign flow <campaign or spec id>` works with and without `--json`, and leaves the
      data dir and cache dir byte-identical, also with `agentic.history.cache: true`.
- [x] `queue.py` does not import `flow`, no dashboard or TUI file changes, and no dependency is
      added.

## Test plan

- **Automated tests:** new `tests/test_flow.py`, with the single module-level marker
  `pytestmark = pytest.mark.fast`; `python3 tools/test_tiers.py --check` exits 0.
  - Definition: schema shape, unique ids, parents, group unions, layout coverage, edge ids and
    ends, `definition()` returns a copy.
  - Drift: `queue.STATES` partition (also with a patched extra state, which must be reported);
    persona placement against `personas.PERSONAS`, `packet.MARSHAL` and `collator.NAME`.
  - Replay: new fixture `tests/fixtures/flow_transitions.json` holding the 51 pairs, counts and
    classes. It is transcribed from the "Recorded transitions (2026-12-21)" table; it is not
    regenerated from the data dir. Assert each pair's class, the class totals, per-edge counts,
    `other`, and no double count on `close>delivered`.
  - Edge coverage: full-level edge coverage over every ordered pair of `queue.STATES`; a
    `TRIAGING -> CLOSING` transition (reasons `waived`, `spec_renamed`) counts on compact
    `gates>close` and full `gate_triage>close`.
  - Overlay: synthetic state, ledger and runs for a looping campaign, human-parked,
    conductor-parked, parked from `QUEUED`, waiting, abandoned, queued, unknown state, open review
    run (`current_leaf`), unlisted persona (`unplaced`), zero-cost runs, park-and-resume visit
    count, and the compact key set.
  - CLI (click runner on a temporary data dir): definition and overlay, text and `--json`; spec id
    resolution; unknown campaign; node times and costs compared with
    `history.campaign_history`; a file-tree hash before and after with the history cache enabled.
  - Import guard: `queue.py` has no import of `flow`.
- **Manual verification:** against the real data dir, run `nw campaign flow` and
  `nw campaign flow <cid> --json` for one looping, one parked and one delivered campaign; compare
  edge counts with a direct count of the `transition` lines in its `ledger.jsonl`, and the caption
  and costs with `nw campaign show` and `nw campaign history <cid> --json`. Record the results in
  this spec.
- **Regression guard:** affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), including the history, completion
  and campaign CLI tests.

### Test record (2026-12-21)

- `uv run pytest -q tests/test_flow.py`: 25 passed. `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py`: clean.
- `python3 tools/affected_tests.py --run uv run pytest -q` (65 of 399 test files): 2862 passed,
  4 skipped, 1 xfailed. After it started, one display line in `_print_flow_overlay` changed
  (a loop limit of 0 printed `?`); `tests/test_flow.py` was rerun and passed. The full suite was
  left to gating.
- Manual, against the real data dir: the ledgers held 51 distinct pairs (12 `edge`,
  6 `internal`, 31 `overlay`, 2 `other`). Ran `nw campaign flow`, and
  `nw campaign flow <cid> --json` for `SPEC-0550-20261111-ff94` (looping, 2 loops),
  `IDEA-1160-20261110-5c16` (parked, `loop_exhausted`) and `SPEC-0595-20261112-31ae`
  (delivered). For all three, compact edge counts equalled a direct count of the `transition`
  lines in `ledger.jsonl`; node costs plus `unplaced` and the node state times equalled
  `nw campaign history <cid> --json`; loops and cost agreed with `nw campaign show`. Captions were
  `merged: closed`, `parked: loop limit reached (3/3)` and `merged: closed`.

After review loop 1, `tests/test_flow.py` also pins the Design table and edge kinds literally, and
checks the CLI's `loop_max`, waiting caption, project-declared reviewer and text-mode sections:
29 passed. Only that test file changed; the guard tests and `spec_lint` were rerun.

### As shipped (2026-12-21)

Additions and readings beyond the Design text, mostly from the spec review:

- `overlay` also takes `reviewers=()`, extra reviewer persona names that count as the
  `reviewers` leaf. `nw campaign flow` passes `persona_defs.reviewer_names(<campaign repo root>)`.
- `nw campaign flow` resolves `loop_max` as the dashboard rows do
  (`resolve_profile(..., project_root=<campaign repo root>)`), not with `history.loop_max`.
- `current_leaf` in `REVIEWING` only considers unfinished runs that started after the last
  transition into `REVIEWING` and belong to one of its four leaves.
- `reviewers` has `kind: step`; it is a leaf.
- "Node times equal the history layer's state times" holds for every node except the four
  `REVIEWING` leaves, which use summed run durations as the Design says.
- Shapes the Design left open: overlay `edges` is `{edge id: count}`, `flow` is the definition id
  `default`, and a node's `runs` is a count.

## Rollout / migration

One additive module, one command and a behavior-preserving helper extraction in `history.py`.
No data migration or config: overlays are derived on read. V2 consumes `compact_overlay`; V3
consumes `overlay`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
