---
id: SPEC-0979
title: Test slot advice for Slurm workers
short_title: "Slurm test slot advice"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2368
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, workers]
depends_on: [SPEC-0974]
---

## Context

[SPEC-0974](./0974-recommend-slot-counts-and-other-settings-from.md) recommends test slots per machine, but a
worker that runs its jobs under Slurm reads `not measured on this machine`. Its machine sample rows come from
whichever node ran a job, so `agentic/tuning_facts.py` does not read them.

What is recorded today:

- Each job samples the node it runs on, and the coordinator keeps those rows per worker, each with its `host`
  (SPEC-0890, SPEC-0907). Their `tests` count is the gate jobs running on that node.
- Each gate result carries its peak memory, from the job's own cgroup.
- Slurm's queue time of a job reaches the coordinator in the `started` frame, but the `gate` ledger event adds
  it to nw's own wait for a slot (`slot_wait_s`), so it cannot be told apart. The event does not say which node
  ran the job.
- A `gate` event does not say when the job ran either. For a job Slurm ended, its `started_at` is the time of
  submit and a gate that never reported has `duration_s` 0 (`remote_gates.infra_run`).
- SPEC-0964's rows of other nodes come from `sinfo`.

A slot of a Slurm worker is a job nw may have in Slurm at once. One more helps only if Slurm would start it.

## Goals / Non-goals

**Goals**
- A Slurm worker gets the same kinds of test slot finding as any machine: one more, one fewer, no room, no
  change or not enough data, with evidence.
- One more slot is advised only when Slurm started the jobs promptly and the nodes that ran them had room.

**Non-goals**
- Agent slots and the run memory limit, which concern the runner's machine.
- Changing Slurm's configuration, partitions, or the cpus and memory a job requests.
- A new command, dashboard area or setting. SPEC-0974's apply, undo, dismiss and later check are used as they are.
- Thresholds the user can configure.

## Decision

Setting advice reads the sample rows of the nodes that ran a Slurm worker's jobs, and each job's peak memory,
Slurm queue time and node. SPEC-0974's rules then apply with two differences: a long wait in Slurm's queue
blocks one more slot, and a memory kill or stall counts against the slots only when the job's own node was
under pressure.

```nw-picture
part: Queue
picture: none
```

## Design

### Recording where a job ran and how long Slurm held it

- `agentic/worker_job.py`: the `started` frame gains `host` (`socket.gethostname()` of the process that runs the
  gates).
- `agentic/remote_gates.py` and `agentic/gates.py`: the `GateRun` of a worker carries `worker_wait_s` (the
  `started` frame's `slot_wait_s`; under Slurm, the time from `sbatch` to the job's start) and `worker_host`,
  whether the job ended with a result or as infra.
- The `GateRun` of a worker also carries `worker_started_at` (the `at` of the `started` frame) and
  `worker_ended_at` (the `at` of the final `done` or `error` frame). The event's own `started_at` of a job Slurm
  ended is the time of submit, and a gate that never reported has `duration_s` 0, so neither says when the job
  ran.
- The `gate` ledger event writes these four keys beside `worker` when a `started` frame with a `host` was seen.
  A local run's payload is unchanged, and `slot_wait_s` keeps its meaning.
- A worker on an older nw sends no `host`, so its runs write none of the four keys.

### Facts

`agentic/tuning_facts.py`:

- A `Run` of a gate event gains `queue_s` (`worker_wait_s`), `host` (`worker_host`) and `job`
  (`<campaign>:g<seq>`, one for all results of an event). Cached rows without them read as None.
- A `Run` of a Slurm worker also gains `job_start` and `job_end` from `worker_started_at` and `worker_ended_at`.
  All results of an event share them.
- For a Slurm worker (`_slurm_workers`, as now), the samples are the rows of `machine-<worker>.jsonl` with
  `tests` above 0. This drops rows of a node with no nw test on it, such as the reached host's idle rows.
  `Slots` gains `slurm: bool`. The worker is measured when such a row has `mem_available_mb`, else it still
  reads `not measured on this machine`.

`slurm-nodes-<worker>.jsonl` is not read (see Alternatives).

### Rules

`agentic/tuning.py`. The minimum (samples on 5 days, 20 hours with a test running), the pool's periods, slot
waiting, the free memory, cpu, memory stall and io stall conditions, the step of one, the baseline, the gain and
the later check are SPEC-0974's. Rows of several nodes are read together: percentiles over all of them, and the
pool is under pressure while any of them is.

For `slurm` facts only:

- **Bad events.** A run counts only when it has a `host`, `job_start` and `job_end`, `job_start` is inside a
  period at the current value, and a sample row of that host that overlaps the job (`job_start` to `job_end`)
  shows pressure. The run's own start and end, which are summed from result durations, are not used here. A memory kill needs a memory stall at or above the threshold, reading the row's highest
  value. A stall is a run that timed out (`timed_out`, or `infra: slurm_timeout`) with any pressure. A memory
  kill on a calm node is the job reaching what it requested from Slurm, which fewer slots would not change.
- **Slurm's queue.** A job is one gate event with a `queue_s`, a `host`, a `job_start` and a `job_end`. The
  jobs judged are those whose time, from `queue_s` before `job_start` to `job_end`, overlaps a period when the pool was full, inside the
  14 days. A job *waited* when `queue_s` is over 60 seconds (`QUEUED_S`).
- **One more slot** needs at least 10 judged jobs (`MIN_JOBS`); with fewer the setting reads `not enough data`
  (`4 of 10 jobs with a Slurm queue time`). Fewer than 10 percent of them (`QUEUED_SHARE`) may have waited.
  Otherwise the finding is `no room` and names `Slurm's queue` beside any other condition that failed, with how
  many jobs waited.
- A long queue never advises fewer slots: that would only move the waiting from Slurm into nw.

The evidence of a Slurm worker gains `nodes` (distinct hosts in the counted samples), `jobs` and `queued_jobs`,
and `evidence_text` shows them (`2 nodes; Slurm kept 1 of 24 jobs waiting`).

### Surfaces

`nw system suggest` and the dashboard read the same findings, so neither changes beyond the evidence text.
Applying writes the worker's `slots` as for any worker.

## Alternatives considered

- **Judge room from the `sinfo` rows of the other nodes** (SPEC-0964): they do not say which partition a node
  is in, count page cache as used memory, and leave out the nodes that ran nw jobs. A free node in them may be
  one the jobs cannot use. Slurm's own queue time answers whether Slurm had room.
- **Use `sacct` or `squeue` pending reasons:** `sacct` needs slurmdbd, and the queue time nw already measures
  is enough.
- **Count every memory kill, as on a plain machine:** under Slurm a job is mostly killed at its own request,
  and nw would advise fewer slots for a request that is too small.

## Acceptance criteria

- [x] A worker's `gate` event carries `worker_wait_s`, `worker_host`, `worker_started_at` and
      `worker_ended_at` when the worker sent a `host`, also for a job Slurm ended; a local run's event and a
      run of a worker that sends none carry none of them.
- [x] A Slurm worker with sample rows from its jobs' nodes is judged from them and no longer reads
      `not measured`; rows with no running test are not counted, and one with no usable row still reads
      `not measured on this machine`.
- [x] Below 5 days or 20 hours it reads `not enough data`; with fewer than 10 jobs with a queue time it does
      too where one more slot would otherwise be judged.
- [x] One more slot is recommended when items waited, the job nodes had room and under 10 percent of the jobs
      waited over 60 seconds in Slurm; with 10 percent or more it reads `no room` naming Slurm's queue.
- [x] A long Slurm queue alone never recommends fewer slots.
- [x] A memory kill or timeout counts against the slots only when the run's own node was under the pressure
      named in Design; pressure on another node does not make it count.
- [x] Pressure and the queue window are judged over the job's own start and end, also for a job Slurm ended
      whose results have `duration_s` 0: pressure during the job counts, and pressure only before it started
      does not.
- [x] The evidence names the nodes, the jobs and how many waited in Slurm.
- [x] A recommendation for a Slurm worker is applied, undone and checked later like any worker's.
- [x] Findings for the runner's machine and for workers without Slurm are unchanged.

## Test plan

- **Automated tests:**
  - `tests/test_tuning.py`: with `slurm` facts, one more slot, `no room` for Slurm's queue at and below the
    share, under 10 jobs, a long queue with no other cause, kills and timeouts on a calm node, on a pressured
    node and with pressure only on another node, and the evidence text.
  - `tests/test_tuning_store.py`: facts of a Slurm worker (node rows with and without running tests, `queue_s`,
    `host` and `job` from ledger events, old events without them), and apply, undo and the later check of its
    recommendation. An infra gate event whose results have `duration_s` 0 is checked against the rows of
    the job's whole time, not those at its `started_at`. The existing expectation that a Slurm worker is not measured changes to the case with no
    usable row.
  - `tests/test_remote_worker_metering.py`: a loopback worker run writes `worker_wait_s`, `worker_host`,
    `worker_started_at` and `worker_ended_at`; a job Slurm ended (`OUT_OF_MEMORY` or `TIMEOUT` error frame)
    writes the four keys; a `started` frame without `host` and a local run write none of them.
- **Manual verification:** none; the rules are decided from recorded data that the tests supply.
- **Regression guard:** the existing cases of the three files pass, and the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_tuning.py`, `tests/test_tuning_store.py` and
  `tests/test_remote_worker_metering.py` pass. `python3 tools/test_tiers.py --check` and the spec lint pass.
  The affected tests were left to gating.
- AC1: `tests/test_remote_worker_metering.py::test_a_worker_gate_event_says_where_and_when_the_job_ran`,
  `::test_the_event_of_a_job_slurm_ended_says_where_and_when_it_ran`,
  `::test_without_a_named_host_the_event_says_nothing_of_where`,
  `tests/test_remote_gates.py::test_remote_run_matches_a_local_one`. That test now expects the four new keys on
  top of the local golden's: the same exact key comparison, and the local golden is unchanged.
  `uv run pytest -q -m remote tests/test_remote_gates.py` passes.
- AC2: `tests/test_tuning_store.py::test_facts_of_a_slurm_worker`,
  `::test_facts_of_workers_persona_runs_holds_and_low_disk`.
- AC3: `tests/test_tuning.py::test_slurm_needs_ten_jobs_only_where_one_more_slot_is_judged`.
- AC4: `tests/test_tuning.py::test_slurm_one_more_slot_and_its_evidence`,
  `::test_slurm_queue_blocks_one_more_slot_at_the_share`, `::test_slurm_a_job_waited_only_over_a_minute`.
- AC5: `tests/test_tuning.py::test_slurm_a_long_queue_never_means_fewer_slots`.
- AC6: `tests/test_tuning.py::test_slurm_kills_and_timeouts_count_with_pressure_on_their_node`,
  `::test_slurm_a_job_counts_once_whatever_it_had_left_to_run`,
  `::test_slurm_a_result_that_does_not_count_leaves_the_jobs_next_one_to_count`.
- AC7: `tests/test_tuning.py::test_slurm_pressure_is_read_over_the_jobs_own_time`,
  `::test_slurm_the_queue_window_is_of_the_jobs_own_times`,
  `tests/test_tuning_store.py::test_an_ended_slurm_job_is_checked_against_the_rows_of_its_whole_time`.
- AC8: `tests/test_tuning.py::test_slurm_one_more_slot_and_its_evidence`.
- AC9: `tests/test_tuning_store.py::test_a_slurm_workers_recommendation_is_applied_checked_and_undone`,
  `tests/test_tuning.py::test_slurm_the_later_check_is_not_held_when_the_wait_moved_to_slurm`.
- AC10: `tests/test_tuning.py::test_without_slurm_the_queue_and_the_node_are_not_read`,
  `tests/test_tuning_store.py::test_facts_of_workers_persona_runs_holds_and_low_disk` (rows with no running
  test are kept for the runner's machine and a worker without Slurm) and the existing cases.

### As shipped

Differences from the Design, from the spec and code reviews:

- The `started` frame's `host` is added in `agentic/worker.py`, which emits that frame, not in
  `worker_job.py`.
- `host` is `worker_samples.host_name()`, the name the node's sample rows carry, not the raw
  `socket.gethostname()`.
- The later check of a `waiting_hours` record on a Slurm worker reads `not held` when 10 percent or more of
  the jobs judged since it was applied waited over 60 seconds in Slurm: a wait that only moved from nw into
  Slurm's queue is no gain.
- A job nw gave up before its `started` frame has no queue time on record and is not judged.
- A requeued job is placed and timed by its last attempt's `started` frame.
- A Slurm job counts at most one kill or stall, not one per run: a job Slurm ends marks every gate that never
  reported, so one job alone would otherwise advise one slot fewer.

## Rollout / migration

No migration. A Slurm worker is judged at once from its stored sample rows, and one more slot can be advised
after 10 jobs ran with the new nw on the worker (`nw workers update`).

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test files pass.
- [x] No regressions: the project's gates pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
