---
id: SPEC-0628
title: "Drilldown time view: leave parked time out of wall time and wait, and report it on its own"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1564
tags: [dashboard, flow]
depends_on: [SPEC-0619, SPEC-0622]
parent: none
---

## Context

`_timing` in `src/nightwright/agentic/flow.py:374` takes `wall = end - start`, where `end` is
`now` for a live campaign, and counts every idle second as wait, `PARKED` visits included. That
time lands in `time.wait_s`, in the **Other wait** segment of the drilldown's time bar
([SPEC-0622](./0622-dashboard-drilldown-queue-wait-segment-phase-time.md)) and in the `wait_s`
of the node the campaign would resume on
([SPEC-0619](./0619-dashboard-flow-overlay-api-per-node-wait-work.md)).

A parked campaign is not being worked by the queue. For the campaign of IDEA-1160, parked for
about 1011 h, the bar is nearly all **Other wait** and the 69 runs of real work cannot be seen.

## Goals / Non-goals

**Goals**
- Wall time, wait figures and segment shares describe the time the queue is responsible for.
- Parked time is still visible, as its own figure.

**Non-goals**
- `QUEUED` and `WAITING` time: both stay counted.
- Node `time_s`, `dominant`, costs, medians, the aggregate view, the cards and
  `nw campaign log`.
- New ledger events, or any change to what the queue records or does.

## Decision

- Idle time in `PARKED` visits is left out of `time.wall_s`, `time.wait_s` and every node's
  `wait_s`. The overlay reports it in one additive key, `time.parked_s`.
- A currently parked campaign is therefore measured up to the moment it parked.
- The drilldown header shows parked time as a small hatched **Parked** note outside the time
  bar. It is not a segment and has no share.
- `WAITING` stays counted. In this code base it only means "started, waiting for a free slot"
  (`_enter_slot_or_wait`, `agentic/queue.py:396`), which is a queue cost. The idea also names a
  human-held `WAITING`; no such state is recorded, and every human or conductor hold is a
  `PARKED` visit.
- This replaces the parked-time-is-wait rule of SPEC-0619 and SPEC-0622. The rest of both specs
  stands, so neither is superseded.

## Design

### Overlay (`agentic/flow.py`)

In `_timing`, the uncovered (idle) time of each visit whose state is `PARKED` is summed into
`parked` and attributed to no node. Then:

- `wall = (end - start) - parked`, so `wall_s` is rounded from the reduced window and
  `wait_s = wall_s - work_s - pending_s` excludes parked time, as does `off_node_wait_s`.
- `time.parked_s` is `round(parked)`, always present (0 when never parked).
- Work recorded inside a `PARKED` visit (a run or gate that ends after the park transition)
  stays work and stays in `wall_s`; only the idle part is parked time. This keeps
  `wall_s == work_s + wait_s + pending_s`.
- `queue_s` is unchanged.
- A `QUEUED`, `OPENING` or `WAITING` visit is still attributed by `_awaited_leaf`, which keeps
  reading `park.resume_to` for a visit that precedes a live park. `PARKED` leaves
  `_HELD_STATES`.
- A node whose only claim to being reached was parked wait is now unreached: its `work_s` and
  `wait_s` are null (SPEC-0619's reached rule, unchanged).

The overlay schema id stays `nw.flow.overlay.v1`. `nw campaign flow --json` carries the new key.

### Header (`static/app.js`, `static/app.css`)

`timeShares` needs no new input: its shares are over `time.wall_s`, which no longer holds parked
time. It adds no parked segment.

`renderDrillTime` appends, when `time.parked_s > 0`, one paragraph `time-parked` after the bar
and its list: a swatch `swatch swatch-parked` (`aria-hidden`) and the text `Parked <duration>`.
The duration is whole days (`Parked 42d`) from 86400 s up, and `flowLib.duration` below that.
The paragraph is a sibling of `.time-bar` and `.time-list`, never a child.

The note is also shown when `wall_s` is 0 and `parked_s` is above 0, after
`No time recorded.` With `parked_s` 0 or absent there is no note.

`.swatch-parked` is a 45 degree hatch in `--muted`, so it differs from the queue-wait hatching
by angle and colour; the words carry the meaning without either.

## Alternatives considered

- **A Parked segment inside the bar** - a 1011 h segment would still squeeze the work into a
  sliver.
- **Keep `wall_s` and subtract in `app.js`** - `nw campaign flow --json` and the node `wait_s`
  figures would stay wrong.
- **Exclude `WAITING` too** - hides the cost of running out of slots.
- **Cut the window at the first park** - loses the work done after a resume.

## Acceptance criteria

- [x] Making a `PARKED` visit longer changes only `time.parked_s`: `wall_s`, `work_s`, `wait_s`,
      `queue_s`, `pending_s`, the off-node figures and every node's `work_s` and `wait_s` stay
      the same.
- [x] `time.parked_s` equals the idle length of the `PARKED` visits, summed over several parks,
      and is 0 for a campaign never parked.
- [x] A currently parked campaign has the same figures, apart from `parked_s`, at any later
      `now`; its `wall_s` ends at the park moment.
- [x] `wall_s == work_s + wait_s + pending_s` still holds, including with work recorded inside a
      `PARKED` visit.
- [x] `QUEUED` and `WAITING` time is still in `wall_s` and `wait_s`, and `queue_s` is unchanged,
      including the `QUEUED` wait of a campaign parked while queued.
- [x] The time bar and its list have no parked segment, and the segment shares of a fixture
      with no overlapping work add to 100% (within rounding).
- [x] The header shows the hatched `Parked <duration>` note outside the bar when `parked_s` is
      above 0 (also when `wall_s` is 0), in whole days from one day up, and no note otherwise.

## Test plan

- **Automated tests, `tests/test_flow_node_metrics.py`** (existing module, keeps its `fast`
  marker):
  - A fixture with a long `PARKED` visit in mid-campaign, built twice with a short and a very
    long park: every figure and node is equal except `parked_s`, which equals the park length.
  - Two parks sum into `parked_s`; a live parked campaign at two values of `now`; a gate that
    ends after the park transition stays in `work_s` and the sum rule holds.
  - Update the expectations that encode the old rule: the `_time` helper (new `parked`
    argument), `_finished()` figures, the `PARKED` rows of
    `test_queue_seconds_are_the_idle_time_in_queued` and
    `test_live_held_campaign_waits_for_where_it_resumes`, and
    `test_an_orphaned_run_does_not_absorb_the_park`. The `WAITING` rows keep their figures.
- **Automated tests, `tests/js/page_logic.test.js`** (run by
  `tests/test_dashboard_page_logic.py`):
  - `timeShares` with a large `parked_s` and `wall_s == work_s + wait_s + pending_s`: no parked
    segment and the shares add to 1.
  - Drilldown render: `parked_s` of 1011 h gives `Parked 42d` with `swatch-parked`, outside
    `.time-bar` and `.time-list`; a value under a day; `parked_s` 0 and absent give no note;
    `wall_s` 0 with `parked_s` above 0 gives both lines.
- **Manual verification:** run `uv run nw campaign flow <cid> --json` on the IDEA-1160 campaign
  and check that `time.parked_s` is about 1011 h and `wall_s` holds none of it. Open its
  drilldown and check that the work segments are readable and the note sits outside the bar.
  Note both results in this spec.
- **Regression guard:**
  `python3 tools/affected_tests.py --run uv run pytest -q` passes;
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-22)

- `python3 tools/affected_tests.py --run uv run pytest -q -n 4`: 2726 passed, 3 skipped. The
  full suite was left to gating.
- `tests/test_dashboard_page_logic.py` (node tests with the real snapshot fixture): 87 passed,
  0 skipped, both SPEC-0628 tests among them.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- Manual, `uv run nw campaign flow IDEA-1160-20261110-5c16 --json`: `parked_s` 3629476
  (1008 h), `wall_s` 39215 (10.9 h) = `work_s` 21578 + `wait_s` 17637; none of the park is in it.
- Manual, the same campaign's drilldown, served from this worktree on a loopback port and
  screenshotted in headless Firefox: the bar holds Queue wait 17%, Other wait 28% and the work
  segments (Review 41%, the small ones visible and named in the list); the hatched `Parked 42d`
  note sits below the list, outside the bar.

## Rollout / migration

No data moves: the figures are computed from the existing ledger on each read. A running
dashboard shows them after a restart.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and noted.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
