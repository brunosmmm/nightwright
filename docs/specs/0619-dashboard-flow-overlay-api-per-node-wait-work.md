---
id: SPEC-0619
title: "Dashboard flow overlay API: per-node work and wait time"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1544
tags: [dashboard, flow]
depends_on: [SPEC-0611, SPEC-0614]
parent: none
---

## Context

The campaign drilldown (`GET /api/campaigns/<cid>`, `nw.dashboard.campaign.v1`) carries a `flow`
section, the campaign's `nw.flow.overlay.v1` (`src/nightwright/agentic/flow.py`, `overlay()`; the
reads are in `agentic/flowread.py`), which `nw campaign flow --json` also prints. Each node has
`visits`, `time_s`, `time_basis`, `cost_usd`, `cost_unrecorded_runs` and `runs`.

Reviewers of the graph found that it shows none of the queue wait (88% of a 3h36m campaign). A
colour-coded drilldown needs that figure from the server. This spec adds the timing data only,
the first of two parts of IDEA-1544.

## Goals / Non-goals

**Goals**
- Per node: the seconds spent working and the seconds spent waiting for that node.
- Campaign totals that account for the whole window, including what belongs to no node.

**Non-goals**
- Any UI change (`static/*`), and any change to the `nw campaign flow` table output.
- New ledger events, or any change to what the queue records or does.
- New figures in `nw.flow.aggregate.v1`.
- Everything below, left to a follow-up spec that depends on this one:
  - per-node `loop_limit`, `budget_fraction`, `findings` by severity and `fingerprints`;
  - the campaign's own median run per node, and the `flow_medians` drilldown section (role
    median duration and cost across the project's campaigns), with its `AggregateReader` method
    and server wiring.
  - Spec review notes the follow-up must honour: a finding's loop number also advances on
    transitions to `IMPLEMENTING` with reason `loop_auto_resume` or `divergence_extra`;
    `implementer blocker` findings are keyed on their `detail`, not their shared title; "finished
    run" must be defined before any median uses it.

## Decision

The `nw.flow.overlay.v1` document gains `work_s` and `wait_s` per node and a top-level `time`
object, computed from that campaign's own state, ledger and runs, so `nw campaign flow --json`
and the drilldown's `flow` section both carry them. The schema id stays, because the change only
adds keys.

## Design

### New node fields

Every entry of `nodes` gains these keys. Existing keys, `time_s` included, keep their meaning.

| key | value |
|---|---|
| `work_s` | seconds in which an agent run or a gate of this node was executing |
| `wait_s` | idle seconds attributed to this node |

**Reached.** A node is reached when `visits > 0`, or it has a run or attributed wait. An
unreached node has `work_s` and `wait_s` null. A reached node has numbers for both (0 allowed).

### Work and wait

The window is `history.visit_bounds`, and the state visits are `history.phase_visits`.

- **Run intervals.** Each run starts at `started_at` on its persona's leaf.
  - A run with status `running` ends at the first transition after its start; with no later
    transition it ends at `now`. A run whose runner died therefore does not absorb later queue or
    park time.
  - Any other run ends at `started_at + duration_s`; with no duration, at the first transition
    after its start, else it has no interval.
  - A timed-out run is work like any other.
- **Gate intervals.** Each `gate` event is `[started_at or ts, + duration_s]` on `gate_run`, as
  `history._gate_intervals` reads it; an event without a duration has no interval.
- All intervals are clipped to the window. A leaf's `work_s` is the union of its intervals, so
  parallel reviewers are not counted twice.
- **Wait** is every part of a state visit not covered by any work interval. Its node is:
  - a node state: that state's leaf;
  - `REVIEWING`: the leaf of the next reviewing-leaf run starting in the same visit, else
    `review_triage`;
  - `QUEUED`, `OPENING`, `WAITING`, `PARKED`: the entry leaf of the next visit in a node state
    (`review_packet` for `REVIEWING`). With no such visit: the entry leaf of
    `waiting.resume_to` when the campaign is `WAITING`, else the leaf of the last node state
    (`review_triage` for `REVIEWING`), else no node.
- **Live gate.** A gate still running has no ledger record. When a campaign is in `GATING`, the
  uncovered tail of its last visit (the whole visit when no work interval falls in it) is neither
  work nor wait; it is reported as `time.pending_s`.
- A group node's `work_s` and `wait_s` are the sums of its reached leaves, null when none is.

### Totals

The overlay gains a top-level `time` object:
`{"wall_s", "work_s", "wait_s", "pending_s", "off_node_work_s", "off_node_wait_s"}`. `work_s` is
the union of all work intervals and `wait_s = wall_s - work_s - pending_s`. `off_node_work_s` is
the work of runs whose persona is in no leaf, and `off_node_wait_s` the wait with no node.

So "work" means a recorded agent run or gate. Time the queue spends on its own steps (git work in
`CLOSING`, for example) counts as wait.

The arithmetic is pure and lives in `flow.py`, called from `overlay()`. Building it writes
nothing and reads no other campaign (SPEC-0611).

## Alternatives considered

- **Change `time_s` to wall time with wait** - silently changes the current cards and the
  aggregate.
- **A separate `off-flow` wait node** - hides which step the campaign was waiting for.
- **One spec with the findings and median fields** - too large for one campaign; the timing
  rules are subtle enough to be reviewed alone.

## Acceptance criteria

- [x] Every overlay node has `work_s` and `wait_s`, the overlay has the `time` object, and
      `nw campaign flow --json` equals the drilldown's `flow` section.
- [x] `work_s` follows the interval rules: a timed-out run counts, overlapping runs on one leaf
      count once, a running run with no later transition counts up to `now`, gate time is on
      `gate_run`.
- [x] An orphaned `run.start` (no `run.end`, no run record) followed by a park leaves the parked
      time in `wait_s`, not in `work_s`.
- [x] Queue wait before a step, parked or waiting time, and idle time in `REVIEWING` are in the
      `wait_s` of the node named by the wait rules, including a live `WAITING` campaign's
      `resume_to`.
- [x] `time.wait_s == time.wall_s - time.work_s - time.pending_s`; on a fixture with no
      overlapping leaves, node plus off-node figures sum to the totals within 1 s per leaf.
- [x] A live `GATING` campaign's open tail is in `pending_s` and in no node's `wait_s`.
- [x] A group's `work_s` and `wait_s` are the sums of its reached leaves, and an unreached node
      has both null.
- [x] Existing `time_s`, `cost_usd`, `visits`, `dominant` and the aggregate document are
      unchanged, and building either document writes nothing.

## Test plan

- **Automated tests:** new `tests/test_flow_node_metrics.py`, with the module-level marker
  `pytestmark = pytest.mark.fast`. It builds fixture campaigns with fixed timestamps: a queue
  wait, a fix loop, a timed-out run, a park, two overlapping reviewers, a gate, and nodes never
  reached (`spec_write`, `divergence`). It asserts hand-computed `work_s`, `wait_s` and `time`
  values and the null handling, with the variants: live `GATING`, live `WAITING`, live
  `PARKED`, a running run, an orphaned `run.start` followed by a park.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Regression guard:** `tests/test_flow.py`, `tests/test_dashboard_flow_drill.py`,
  `tests/test_dashboard_flow_aggregate.py` and `tests/test_dashboard_campaign.py` pass. Only
  expectations that list a node's or the overlay's exact keys may be extended.
- **Manual verification:** on a finished campaign that looped, run
  `uv run nw campaign flow <cid> --json` and compare `time` and the `implement` node with
  `nw campaign log <cid>`. Then `GET /api/campaigns/<cid>` on `nw serve dashboard` and check that
  `flow.time` is present; note both results in this spec.

### Test record (2026-12-22)

- `uv run pytest -q tests/test_flow_node_metrics.py tests/test_flow.py
  tests/test_dashboard_flow_drill.py tests/test_dashboard_flow_aggregate.py
  tests/test_dashboard_campaign.py`: 85 passed. `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/affected_tests.py --run uv run pytest -q` (57 of 406 test files): 2371 passed.
- After review: added a case for work outside the window (a run that starts before
  `created_at`, a gate and a run that end after the close). It fails with the clipping removed.
  `uv run pytest -q tests/test_flow_node_metrics.py`: 20 passed.
- The full suite was left to gating.
- Manual, on the merged campaign `IDEA-1517-20261128-cf52` (6 loops, parked twice):
  `uv run nw campaign flow <cid> --json` gave `time` = wall 2086, work 1525, wait 561, pending
  and off-node 0; wall is the 16:41:06 to 17:15:52 span of `nw campaign log`. `implement` had
  `work_s` 136 (the log's 8 implementer runs sum to 135.7 s) and `wait_s` 25 (160 s in
  `IMPLEMENTING` less that work).
- Manual: `GET /api/campaigns/<cid>` on `nw serve --dashboard` (loopback, spare port) returned
  `flow.time` and `implement` figures equal to the CLI's.
- Every campaign in this host's data dir (389) builds without error and has no negative total.
  Node plus off-node wait is within 2 s of `time.wait_s`.

### As shipped (2026-12-22)

Built to the Design, with these differences:

- A `gate` event without `started_at` is `[ts - duration_s, ts]`, not `[ts, ts + duration_s]`:
  the event is appended when the gate ends. `history._gate_intervals` is unchanged.
- A live `PARKED` campaign's trailing wait goes to the entry leaf of `park.resume_to`, as a
  `WAITING` one's goes to `waiting.resume_to`. When either `resume_to` is not a node state
  (`QUEUED`, for example), the leaf of the last node state is used.
- A node with a work interval is reached even with no visit or run, so a gate run while
  `CLOSING` shows on `gate_run`.
- `time.off_node_wait_s` also holds any part of the window that no state visit covers.
- Node work can add up to more than `time.work_s` when intervals of different leaves overlap. On
  real data this happens when a gate keeps running across a park into later steps (44 s in one
  campaign).

## Rollout / migration

No data migration: every figure is derived from records that already exist. Older ledgers lacking
a field omit that interval. A running dashboard needs a restart to serve the fields.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
