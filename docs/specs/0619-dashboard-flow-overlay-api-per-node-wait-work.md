---
id: SPEC-0619
title: "Dashboard flow overlay API: per-node wait and work time, budget use, loop limit, findings and role medians"
status: proposed
owner: user
kind: feature
created: 2026-12-22
source_idea: IDEA-1544
tags: [dashboard, flow]
depends_on: [SPEC-0611, SPEC-0614]
---

## Context

The campaign drilldown (`GET /api/campaigns/<cid>`, `nw.dashboard.campaign.v1`) carries a `flow`
section, the campaign's `nw.flow.overlay.v1` (`src/nightwright/agentic/flow.py`, `overlay()`; the
reads are in `agentic/flowread.py`), which `nw campaign flow --json` also prints. Each node has
`visits`, `time_s`, `time_basis`, `cost_usd`, `cost_unrecorded_runs` and `runs`.

Reviewers of the graph found that it shows none of the queue wait (88% of a 3h36m campaign) and
cannot show repetition or cost share. A colour-coded drilldown needs those figures from the
server. This spec adds the data only.

## Goals / Non-goals

**Goals**
- Per node: wait and work seconds, loop limit beside visits, budget fraction, findings by
  severity, finding fingerprints.
- Per node: the role's median run duration and cost in the same project, for slow-vs-median flags.

**Non-goals**
- Any UI change (`static/*`), and any change to the `nw campaign flow` table output.
- New ledger events, or any change to what the queue records or does.
- New figures in `nw.flow.aggregate.v1`.
- Thresholds for "slow": the consumer decides.
- Fuzzy matching of findings whose title or files changed between loops.

## Decision

The `nw.flow.overlay.v1` document gains fields computed from that campaign's own state, ledger and
runs, so `nw campaign flow --json` and the drilldown's `flow` section both carry them. The schema
id stays, because the change only adds keys. Role medians read other campaigns, which the overlay
must not do (SPEC-0611), so they are a separate drilldown section, `flow_medians`.

## Design

### New node fields (`flow.overlay`)

Every entry of `nodes` gains these keys. Existing keys, `time_s` included, keep their meaning.

| key | value |
|---|---|
| `work_s` | seconds in which an agent run or a gate of this node was executing |
| `wait_s` | idle seconds attributed to this node |
| `loop_limit` | the most entries the queue's budget allows, else null |
| `budget_fraction` | the largest `budget_frac` among the node's runs (`history._run_rows`: cost over that run's own `max_budget_usd`), else null |
| `findings` | `{"must_fix": n, "major": n, "minor": n, "info": n}` |
| `fingerprints` | `[{"key", "severity", "persona", "loop", "run_id", "seq"}]` in ledger order, `info` excluded |
| `run_median_s`, `run_median_cost_usd` | the median of this campaign's finished runs at the node (positive costs only), else null |

**Reached.** A node is reached when `visits > 0`, or it has a run, a finding or attributed wait.
An unreached node has `work_s`, `wait_s`, `budget_fraction`, `findings` and `fingerprints` all
null. A reached node has numbers for `work_s` and `wait_s` (0 allowed), a `findings` object and a
`fingerprints` list (empty allowed).

### Work and wait

The window is `history.visit_bounds`, and the state visits are `history.phase_visits`.

- **Work intervals.** Each run is `[started_at, started_at + duration_s]` on its persona's leaf. A
  run with status `running` ends at `now`. A run with no duration ends at the next transition
  after its start, else it has no interval. A timed-out run is work like any other. Each `gate`
  event is `[started_at or ts, + duration_s]` on `gate_run`. All are clipped to the window.
- A leaf's `work_s` is the union of its intervals, so parallel reviewers are not counted twice.
- **Wait** is every part of a state visit not covered by any work interval. Its node is:
  - a node state: that state's leaf;
  - `REVIEWING`: the leaf of the next reviewing-leaf run starting in the same visit, else
    `review_triage`;
  - `QUEUED`, `OPENING`, `WAITING`, `PARKED`: the entry leaf of the next visit in a node state
    (`review_packet` for `REVIEWING`); with none, `waiting.resume_to` when `WAITING`, else the
    leaf of the last node state (`review_triage` for `REVIEWING`), else no node.
- **Live gate.** A gate still running has no ledger record. When a campaign is in `GATING`, the
  uncovered tail of its last visit, after its last work interval, is neither work nor wait; it is
  reported as `time.pending_s`.
- A group node's `work_s` and `wait_s` are the sums of its reached leaves, null when none is.

The overlay gains a top-level `time` object:
`{"wall_s", "work_s", "wait_s", "pending_s", "off_node_work_s", "off_node_wait_s"}`. `work_s` is
the union of all work intervals and `wait_s = wall_s - work_s - pending_s`. `off_node_work_s` is
the work of runs whose persona is in no leaf, and `off_node_wait_s` the wait with no node.

So "work" means a recorded agent run or gate. Time the queue spends on its own steps (git work in
`CLOSING`, for example) counts as wait.

### Visits and loop limit

`visits` is unchanged. `loop_limit` is set on two leaves and is null on all others:

- `implement`: `(loop_max + 1) * (1 + counters.loop_auto_resumes)`, null when `loop_max` is
  unknown. An auto-resume refills the fix-loop budget (`queue.py`, `loop_auto_resumes`).
- `spec_write`: 2 (the write and the one revision of SPEC-0230).

It is a budget, not a guarantee: a human resume can take `visits` past it.

### Findings and fingerprints

Source: the ledger's `finding` events. A finding's leaf is that of its `run_id` (`run_nodes`),
else that of its `persona` (`close` findings go to `close`). A finding with neither is on no node.
Group nodes hold their leaves' findings. A severity outside the four counts as `minor`.

`key` is `followups.finding_key(state.spec_id, title, files)`, the identity already used by
follow-ups and `findings_collated`, so one finding repeated in a later loop has the same `key`.
`loop` is the number of fix-loop transitions (`history.is_fix_loop`) before the event. Titles are
not repeated here: the drilldown's `raw[seq]` has the text.

### Role medians (`flow_medians`)

The drilldown gains:

```json
{"schema": "nw.flow.medians.v1", "project": "…", "campaigns": 12, "min_runs": 3,
 "nodes": {"implement": {"duration_s": 540.0, "cost_usd": 0.82, "runs": 19}}}
```

- A role is a leaf node. `nodes` has one entry per leaf of the full definition.
- Population: the runs of the newest `MEDIAN_CAMPAIGNS = 50` terminal campaigns (by close time,
  else creation) of the same project, excluding the campaign shown. A campaign with no project
  has an empty population.
- `duration_s` and `cost_usd` are per-run medians (positive costs only). Each is null when fewer
  than `MIN_RUNS = 3` values exist for it. `runs` counts the finished runs at the leaf.
- `flowread.AggregateReader` gets `medians(project, *, exclude, now=None)`. It shares the
  aggregate's scan and memo; `_summary` additionally keeps `(leaf, duration_s, cost_usd)` per
  finished run, which `FL.aggregate` ignores. The arithmetic is a pure function in `flow.py`.
- `dashboard/campaign.build(cfg, cid, reader=None)` uses the given reader, else a fresh one.
  `server._campaign` passes `aggregate.beside(cfg, cache)`, loaded on first use, so the
  drilldown's periodic reload (SPEC-0617) reuses the memo.
- The section fails alone, as the other drilldown sections do.

## Alternatives considered

- **Medians inside the overlay** - makes `nw campaign flow` read every campaign and breaks
  SPEC-0611's rule that an overlay reads no other campaign.
- **Change `time_s` to wall time with wait** - silently changes the current cards and the
  aggregate.
- **A separate `off-flow` wait node** - hides which step the campaign was waiting for.
- **Budget fraction as the sum of costs over the sum of caps** - hides the one run that hit its
  cap.

## Acceptance criteria

- [ ] Every overlay node has all eight new keys, and `nw campaign flow --json` equals the
      drilldown's `flow` section.
- [ ] `work_s` follows the interval rules: a timed-out run counts, overlapping runs on one leaf
      count once, a running run counts up to `now`, gate time is on `gate_run`.
- [ ] Queue wait before a step, and parked or waiting time, is in the `wait_s` of the node the
      campaign waited for, including a live `WAITING` campaign's `resume_to`.
- [ ] `time.wait_s == time.wall_s - time.work_s - time.pending_s`; on a fixture with no
      overlapping leaves, node plus off-node figures sum to the totals within 1 s per leaf.
- [ ] A live `GATING` campaign's open tail is in `pending_s` and in no node's `wait_s`.
- [ ] A group's `work_s` and `wait_s` are the sums of its reached leaves.
- [ ] An unreached node has the null fields listed under **Reached**; a reached node with no
      findings has zero counts and an empty list.
- [ ] `loop_limit` is as specified for `implement` (with and without an auto-resume, and with
      unknown `loop_max`) and `spec_write`, and null elsewhere.
- [ ] `budget_fraction` is the largest per-run fraction, each run against its own cap.
- [ ] `findings` counts match the ledger per node, and the same finding raised in two loops has
      one `key` with two `loop` values; `info` is counted but not listed.
- [ ] `flow_medians` uses only other terminal campaigns of the same project, at most
      `MEDIAN_CAMPAIGNS`, and returns null medians below `MIN_RUNS`.
- [ ] A failure in the medians read leaves the rest of the drilldown intact.
- [ ] Existing `time_s`, `cost_usd`, `visits`, `dominant` and the aggregate document are
      unchanged, and building either document writes nothing.

## Test plan

- **Automated tests:** new `tests/test_flow_node_metrics.py`, with the module-level marker
  `pytestmark = pytest.mark.fast`. It builds a fixture campaign with fixed timestamps: a queue
  wait, a fix loop, a timed-out run, a park, two overlapping reviewers, a gate, one finding
  repeated across the loops, and nodes never reached (`spec_write`, `divergence`). It asserts
  hand-computed values for every new node field and for `time`, the null handling, and the
  variants: live `GATING`, live `WAITING`, a running run, auto-resume, unknown `loop_max`.
- The same module seeds several campaigns for `flow_medians`: another project, a live campaign
  and the shown campaign are excluded; the campaign cap and `MIN_RUNS` hold (the cap patched
  low); a raising reader yields `{"error": …}` in that section only.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Regression guard:** `tests/test_flow.py`, `tests/test_dashboard_flow_drill.py`,
  `tests/test_dashboard_flow_aggregate.py` and `tests/test_dashboard_campaign.py` pass. Only
  expectations that list a node's exact keys may be extended.
- **Manual verification:** on a finished campaign that looped, run
  `uv run nw campaign flow <cid> --json` and compare `time` and the `implement` node with
  `nw campaign log <cid>`. Then `GET /api/campaigns/<cid>` on `nw serve dashboard` and check that
  `flow_medians` is present; note both results in this spec.

## Rollout / migration

No data migration: every figure is derived from records that already exist. Older ledgers lacking
a field give nulls or omit that interval. A running dashboard needs a restart to serve the fields.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
