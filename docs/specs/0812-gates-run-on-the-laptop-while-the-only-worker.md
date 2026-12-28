---
id: SPEC-0812
title: Gates wait for a worker that is draining for an update, and local gate runs are capped
short_title: "Gates wait for a worker update"
status: done
owner: user
kind: feature
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1967
parent: none
tags: [agentic, workers, gates]
---

## Context

On 2026-12-27, `nw workers update morais-server --when-idle` drained the only worker while
GATEJOB-5267 was still running on it. The close gate of one campaign (`pytest -n 19`) and the loop
gate of another (`pytest -n 23`) became due during the drain and ran on the coordinator, a laptop.
Load reached 46, 13.7 GB was in swap, and another session's command was stopped for lack of memory.

Two things cause this:

- **Placement.** `workers.gate_pools` returns the local pool when no worker is placeable
  (SPEC-0374, `src/nightwright/agentic/workers.py:284`), and a draining worker is not placeable
  (SPEC-0343). A waiter whose only worker starts draining is also moved to the local pool by
  `repool` (`src/nightwright/agentic/gates.py:1040`). A drain for an update (SPEC-0386), which ends
  by itself, is treated like a worker that is gone.
- **Sizing.** A local run gets `NW_GATE_CPUS` from the job request that was sized for the worker box
  (`src/nightwright/agentic/gates.py:1128`), 24 cpus for nightwright's loop gate, hence `-n 23`.

## Goals / Non-goals

**Goals**
- While the only usable workers are draining for an update, gates wait for them, up to a
  configurable limit, instead of running locally.
- The campaign shows that it waits, for which worker, and until when.
- A gate run that does happen locally starts a capped number of processes.

**Non-goals**
- A plain `nw workers drain`, a disabled worker or a cooled-down worker: placement is unchanged.
- The local fallbacks after a transport failure, a lost job, a tree change or an ineligible project.
- Standalone `nw gate run` jobs never run locally and still end `unavailable` when started with no
  placeable worker.
- Where agent runs are placed.

## Decision

1. A campaign gate, a red-main sentinel run or a cadence run that finds no placeable worker, but
   at least one worker **draining for an update** within the wait limit, waits on that worker's
   pool. It takes a slot when the update ends. The limit is `agentic.workers.update_gate_wait_max_min`, default 60,
   counted from the start of that drain. `0` turns the wait off. After the limit the gate runs
   locally, as today.
2. The wait records its reason, so the campaign shows the worker's name and the deadline.
3. `nw workers update --when-idle` still starts draining at once. It does not wait for a quiet
   moment: with gates waiting the drain no longer pushes work onto the coordinator, and a single
   busy worker may never have a quiet moment.
4. A local gate run sizes itself from at most `agentic.gates.local_cpus` cpus, default 5
   (`-n 4` for nightwright's gates).

```nw-picture
part: Tests
pictures:
  - type: order of events
    title: With no other worker, gates wait for an update to end, up to a limit
    actors: [You, Queue, Gate, Test server]
    steps:
      - {from: You, to: Test server, says: drains it for an update}
      - {at: Gate, says: becomes due with no other worker free}
      - {at: Gate, says: waits and says why, mark: new}
      - {from: Queue, to: Test server, says: updates it once it is idle}
      - {from: Gate, to: Test server, says: runs once the worker is back, mark: changed}
      - {at: Gate, says: "if past the limit: runs here on few processes", mark: changed}
```

## Design

### Which workers are waited for (`workers.py`)

A record is **update-held** when all of these are true: it is enabled, takes gates, has
`update_pending`, is not in cooldown, its `since` can be read, and `now - since` is below the limit.
An unreadable `since` means no wait.

- `update_gate_wait_max_min(cfg) -> float`: the setting. A negative number, a boolean or a
  non-number gives the default 60.
- `update_hold(cfg, now=None) -> dict | None`: `None` when any worker is placeable and out of
  cooldown, or when none is update-held. Otherwise
  `{"workers": [names], "until": <latest since + limit, ISO>}`.
- `campaign_gate_pools(cfg, now=None)`: the update-held workers' `(name, slots)` when
  `update_hold` is not `None`, else `gate_pools(cfg, now)`. `gate_pools` itself is unchanged, so
  standalone jobs (`gate_jobs.worker_pools`) do not gain a draining worker.

### Callers

- `remote_gates.pools_for` (without `--worker`) and the `repool` in `gates.py` use
  `campaign_gate_pools`. The existing `skip` (`not placeable_by_name`) passes over the draining
  worker, so the waiter holds no slot and does not delay the update. When `end_update` returns the
  worker to service (updated, unchanged, failed, old or timeout), the next poll takes its slot.
  When the limit passes, `repool` returns the local pool and SPEC-0667's `may_run_local` applies
  as for any local fall-back.
- `sentinel._placement` uses `campaign_gate_pools` for both its pools and its `repool`, and the
  sentinel's `acquire` call passes the same `skip` and `update_wait`.
- `cadence.py`'s run takes its pools and `repool` from `sentinel._placement`. Its `acquire` call
  passes the same `skip` and `update_wait`, so it holds no slot while the worker is draining and
  runs there after `end_update`.
- `queue._gate_side` (behind `_side_of`) uses `campaign_gate_pools`, so a held step is on the
  remote side.
- The standalone job's `skip` in `gate_jobs.py` also passes over a worker that is not placeable. A
  job that was already waiting therefore no longer takes a slot on a draining worker.
- A gate that already holds a slot when the update drain is marked submits to that worker: the
  check before submit in `remote_gates.run` accepts an enabled gate worker with `update_pending`.
  The held slot keeps the worker from being updated until the job ends. A plain drain or a disabled
  worker is still refused there.

### Held waiters in the scheduler (`queue.py`)

A **held waiter** is a `waiting` row that carries `update_wait` (below).

- A normal tick starts gate steps through `_gate_starts`, which does not read waiter markers. Each
  due campaign gate therefore starts, becomes a held waiter and shows the reason. Priority order
  decides which takes the slot first. The exclusive rules (SPEC-0311, SPEC-0667) still apply, so a
  gate held back by a waiting exclusive one starts after it.
- Two places refuse to start work while any waiter exists: `_DrainSlots.take` (gate starts during
  a runner-restart drain) and the check before new sentinel and cadence starts. Both ignore held
  waiters. `_DrainSlots` does so for a local-side step, so a gate of an ineligible project still
  starts. Its remote capacity still comes from `gate_pools`, so no held step starts in a draining
  tick (SPEC-0678 starts only a step with a free slot). A sentinel or cadence run that is started
  and placed remotely waits like any other.

The tick runs gates as flights, so a waiting gate does not stop the tick that performs the update.
In a one-shot `nw queue tick` the update can only start on a later tick; the limit bounds that wait.
A stop ends the wait as for any slot wait, and the next runner computes the same deadline from
`since`. A runner-restart drain treats a waiting gate like any other gate flight; the limit bounds
how long it can hold the restart.

### Showing the wait

- `gate_slots.acquire` takes an optional `update_wait: Callable[[], dict | None]`, read on each
  attempt and written into the waiter marker as `update_wait` (absent when `None`; an exception is
  ignored). `occupancy()` copies it onto the `waiting` row. Campaign gates, the sentinel and
  cadence runs pass `lambda: WK.update_hold(cfg)`.
- The `gate_waiting` ledger entry (written after 30 s, as today) and its event carry `update_wait`
  when present.
- `journey.waiting_for` keeps the kind `gate_slot` and adds `update_wait`. `journey.waiting_text`
  and the journey's ledger line then read
  `waiting for <workers> to finish updating (runs here after HH:MM)`, in local time. The dashboard
  and `nw queue` output use that text. The TUI label reads `waiting for a worker update`.
- When a gate runs locally because the limit passed, its placement keeps the reason code
  `no_placeable_worker` and its detail names the worker and the limit.
- The help of `nw workers update --when-idle` says that gates wait, and names the setting.

### Local cap

`agentic.gates.local_cpus` (an integer of at least 1, default 5; anything else gives the default).
One helper sets `NW_GATE_CPUS` (the smaller of the job request and the cap) and
`PYTEST_XDIST_AUTO_NUM_WORKERS` (`max(1, cap - 1)` unless already set, which covers
`pytest -n auto`). `gates._run_all_held`, the local branch of the sentinel run and the local branch
of the cadence run all use it, whatever the reason for the local run. The job request is that of
the gates the run is about to execute. When the coordinator is itself inside a Slurm job the helper
changes nothing. A command with a fixed process count is not changed. Worker jobs are not changed.

## Alternatives considered

- **`--when-idle` waits for a quiet moment before draining** — new gates and jobs keep arriving, so
  the update could be put off without end.
- **Never fall back to local during an update** — a hung update would stop all merges until
  `update_drain_timeout_h` (6 h).
- **A limit per waiting gate** — it restarts with every runner restart. Counting from the start of
  the drain bounds the whole stall and needs no new state.
- **Lower only the local slot count** — one gate with 23 processes still exhausts the laptop.

## Acceptance criteria

- [x] With one enabled worker draining for an update within the limit, a campaign gate runs nothing
      locally, holds no slot while it waits, and runs on the worker after `end_update`.
- [x] A waiter that was already queued when the only worker started draining for an update stays
      on that worker's pool and does not take a local slot.
- [x] After the limit the gate runs locally and its placement detail names the worker and the limit.
      With the setting `0` it runs locally at once.
- [x] With a plain drain, a disabled worker or a cooled-down worker, placement is as before. With
      another placeable worker, gates go to that worker.
- [x] A sentinel run and a cadence run wait under the same rule: they hold no slot while the worker
      is draining and run there after `end_update`. The scheduler counts a held step as remote.
- [x] With two campaigns' gates due during the drain (neither exclusive), both start waiting and both
      show the worker and the deadline, and a gate of an ineligible project still starts locally.
- [x] Held waiters do not stop a new sentinel or cadence start. In a runner-restart draining tick
      they do not stop a local-side gate step, and no held step starts.
- [x] A standalone job that is waiting takes no slot on a draining worker.
- [x] A gate holding a slot when the update drain is marked is submitted to that worker.
- [x] During the wait, `journey.waiting_for` carries the worker names and the deadline, and the wait
      text and the TUI label say that a worker is updating. A `gate_waiting` ledger entry written
      during the wait carries `update_wait`.
- [x] A local gate run whose job request asks for 24 cpus gets `NW_GATE_CPUS=5` by default and the
      configured value otherwise; a smaller request is unchanged; inside a Slurm job no cap applies.
      A local sentinel run and a local cadence run get the same two values, `NW_GATE_CPUS` and
      `PYTEST_XDIST_AUTO_NUM_WORKERS`.

## Test plan

- **Automated tests (new):** `tests/test_gate_update_wait.py`, with the module marker
  `pytestmark = pytest.mark.fast`. It writes a worker registry in a temporary data dir, stubs the
  remote run and the local gate run, and imports none of `remote_loopback`, `remote_support` or
  `remote_workers_golden`. It covers: the update-held rules (limit, `0`, bad values, unreadable
  `since`, cooldown, plain drain, second placeable worker); wait then worker run after
  `end_update`; the mid-wait drain; expiry to a local run with its detail; the sentinel run and
  the cadence run waiting without a slot and running after `end_update`; the scheduler side, two
  due campaigns, an ineligible project's gate, the sentinel and cadence start check and the
  draining tick with held waiters; the standalone `skip`; the marker, the ledger entry,
  `waiting_for`, `waiting_text` and the TUI label; the local cpu cap and
  `PYTEST_XDIST_AUTO_NUM_WORKERS` on a campaign gate, a sentinel run and a cadence run.
- **Automated tests (extended):** `tests/test_remote_gates.py` gains two cases for the check before
  submit: an update drain submits, a plain drain is refused.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the named tests cover each criterion.
- **Regression guard:** `tests/test_gate_slots.py`, `tests/test_workers_drain.py`,
  `tests/test_workers_update_schedule.py`, `tests/test_agentic_sentinel.py`,
  `tests/test_agentic_cadence.py`, `tests/test_agentic_cadence_run.py`, `tests/test_gate_jobs.py`
  and `tests/test_agentic_dashboard_journey.py` pass, and the project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_gate_update_wait.py`: 55 passed.
- `tests/test_remote_gates.py` with the new file (`-n 4`): one failure, a race in the new
  standalone-job test, fixed; the other 195 passed.
- The regression guard files (`-n 8`): 430 passed, 1 failed
  (`test_gate_slots.py::test_run_all_without_a_wait_records_zero`, `slot_wait_s` 0.1 under load);
  `tests/test_gate_slots.py` alone then passed (41 of 41).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` pass.
- The affected tests and the project's gates were left to gating.
- After review: three tests added; `tests/test_gate_update_wait.py` alone, 58 passed. The new
  draining-tick test fails when the remote capacity is taken from `campaign_gate_pools`.
- After gating: the test file also clears the Slurm allocation variables, which a gate worker sets;
  58 passed with them set.

Tests per criterion (`tests/test_gate_update_wait.py` unless named):

- AC1: `::test_gate_waits_and_runs_on_the_worker_after_end_update`
- AC2: `::test_waiter_queued_before_the_drain_stays_on_the_worker`
- AC3: `::test_expiry_during_the_wait_runs_locally_and_says_why`,
  `::test_expired_at_the_start_runs_locally_and_says_why`, `::test_limit_zero_runs_locally_at_once`
- AC4: `::test_no_wait`, `::test_another_placeable_worker_takes_the_gates`
- AC5: `::test_sentinel_run_waits_without_a_slot`, `::test_cadence_run_waits_without_a_slot`,
  `::test_a_held_step_is_on_the_remote_side`, `::test_sentinel_run_past_the_limit_runs_locally`,
  `::test_cadence_run_past_the_limit_runs_locally`
- AC6: `::test_two_campaigns_wait_and_an_ineligible_gate_still_runs`, `::test_both_due_campaigns_start`
- AC7: `::test_sentinel_start_check_and_held_waiters`, `::test_draining_tick_and_held_waiters`,
  `::test_no_held_step_starts_in_a_draining_tick_with_no_waiter`
- AC8: `::test_waiting_standalone_job_takes_no_slot_on_a_draining_worker`
- AC9: `tests/test_remote_gates.py::test_update_drain_submits_the_held_job`,
  `::test_sentinel_holding_a_slot_submits_to_an_update_drain`
- AC10: `::test_ledger_entry_event_and_texts`,
  `::test_two_campaigns_wait_and_an_ineligible_gate_still_runs`
- AC11: `::test_local_campaign_gate_is_capped`, `::test_no_cap_inside_a_slurm_job`,
  `::test_local_sentinel_run_is_capped`, `::test_local_cadence_run_is_capped`

### As shipped (2026-12-27)

- The check in `remote_gates.run_detached` accepts an update drain too, so a sentinel or cadence
  run that holds a slot when the drain is marked is submitted, like a campaign gate.
- The `nw queue` row style shows `worker update` instead of `gate slot` during this wait. The
  dashboard's wait totals keep `for a test slot`.
- A cap below 5 does not lower a command with its own minimum: nightwright's fast, tui,
  integration and remote gates start at least 4 processes whatever the cap.

Corrected picture (SPEC-0822):

```nw-picture
part: Tests
pictures:
  - type: order of events
    title: With no other worker in service, gates wait out an update, to a limit
    actors: [You, Queue, Gate, Test server]
    steps:
      - {from: You, to: Test server, says: drains it for an update}
      - {at: Gate, says: becomes due with no other worker in service}
      - {at: Gate, says: waits and says why, mark: new}
      - {from: Queue, to: Test server, says: updates it once it is idle}
      - {from: Gate, to: Test server, says: runs once the worker is back, mark: changed}
      - {at: Gate, says: "if past the limit: runs here on few processes", mark: changed}
```

## Rollout / migration

No data moves. Both settings have defaults. The new behavior starts when the runner picks up the
new code. `agentic.workers.update_gate_wait_max_min: 0` restores the old placement.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).
