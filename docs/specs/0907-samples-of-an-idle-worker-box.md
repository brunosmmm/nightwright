---
id: SPEC-0907
title: "Samples of an idle worker box"
short_title: "Sample idle worker boxes"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2253
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0890]
---

## Context

[SPEC-0890](./0890-measuring-on-worker-boxes-beyond-their-jobs.md) samples a worker box only while an nw job
runs on it. The thread that samples lives in the job's process (`agentic/worker_samples.py`), and the job's
`done` frame carries the rows taken since the job started. Between jobs there are no rows, so load from other
users of the box is not seen and the time reads as unknown.

A worker has no daemon, nothing is installed on it beyond nw, and the runner does not contact it on a
schedule. A job's process is started over SSH in its own session and outlives that SSH session.

## Goals / Non-goals

**Goals**
- A worker box keeps sampling itself after its jobs have ended, and those rows reach the coordinator.
- The timeline shows how busy each worker was while no nw job ran on it.
- The budget holds: under 0.1 percent of one cpu, no process scan, no subprocess per sample, no extra SSH
  call.
- Nothing to install or enable on a worker: no unit, no timer, no lingering, no root.

**Non-goals**
- Naming which other user or process made the load.
- Recommending slot counts or other settings (IDEA-2154).
- A dashboard page (IDEA-2226).
- Changing what a job measures about itself (SPEC-0890's scopes).

## Decision

A job on a worker leaves one small idle sampler running on the host it was reached on, started the same way a
job process is (detached, own session). It samples the box every 120 seconds into the files SPEC-0890 already
uses, and stops on its own after 14 days without a job. The coordinator tells each job how far its history of
that worker reaches, and the job's `done` frame carries every row after that, the idle ones included.

This gives a worker one long-lived process outside its jobs. Without it an idle box can only be seen by an SSH
call on a schedule or by installing a unit on the box.

```nw-picture
part: History
pictures:
  - type: order of events
    title: A worker box goes on sampling itself after an nw job has ended
    actors: [Runner, Worker job, Idle sampler]
    steps:
      - {from: Runner, to: Worker job, says: says how far its history reaches, mark: new}
      - {from: Worker job, to: Idle sampler, says: starts it if none is running, mark: new}
      - {at: Worker job, says: does its work and ends}
      - {at: Idle sampler, says: "samples every 2 min, up to 14 days with no job", mark: new}
      - {from: Runner, to: Worker job, says: starts a later job}
      - {from: Worker job, to: Runner, says: returns all rows not yet held, mark: changed}
```

## Design

### The idle sampler

It lives in `agentic/worker_samples.py` and runs as `python -m nightwright.agentic.worker_samples`.

- **Start.** `worker submit` (once the job is claimed) and `worker gate-job` call `ensure_idle(cfg, slots)` on
  the host the SSH session is on. It touches `machine-sampler-<host>.lock` under the data directory, writes
  the job's slot limit into it (`payload.host_slots`, else the host's `agentic.gates.slots`; a persona job
  keeps the value already there) and, when nobody holds the file's `flock`, starts the sampler with its own
  session, all stdio on `/dev/null`, no inherited file descriptor, and the job's `NW_DATA_DIR` and
  `NW_CONFIG_DIR`. The sampler holds that `flock` for its life, so a host has at most one per data directory.
  `run-job` does not start one: under Slurm it may be on a compute node.
- **Sampling.** Every 120 seconds it calls `machine_history.box_sample` with `counts(...)`, taking the
  executor from the configuration and the slot limit from the lock file. The state file and `flock` of
  SPEC-0890 keep one row per interval between it and any job's sampler. A row taken while nothing runs has
  `agents` 0 and `tests` 0, a `span_s` near 120, the usual `cost_ms` and `idle: true` (below).
- **Stop.** It exits when the data directory is gone, or when the lock file's modification time (the last job)
  is more than 14 days old. When the installed `worker_samples.py` or `machine_history.py` changes (a worker
  update), it replaces itself with a new process of the installed code; if that fails it exits and the next
  job starts another.
- **Off.** With `NW_IDLE_SAMPLES=0` in the worker's environment a job starts no sampler; one already running
  keeps its own stop rules. `tests/conftest.py` sets it for every test; the tests of the sampler unset it.
- A failure to start or to sample never fails a job, a gate or a run. It holds no job lock, so it delays no
  worker update and no cleanup.

A worker's user need not linger: the process is in no unit of the user manager, and it survives the SSH
session as job processes already do. Where the box kills a session's processes at logout, it is killed and the
box has job-time rows only.

### Which rows are idle

`agents` and `tests` are read at the instant of the sample, while the shares cover the whole time since the
previous row, and a `gate-job` in checkout or waiting for a slot is in neither count. So a row carries its own
mark:

- Each job's sampler sets the modification time of `machine-job-<host>` under the data directory to the current
  time when it starts (before its first sample), on every wake and when it stops.
- `box_sample` puts `idle: true` on a row only when there is a previous row (the state file's `machine_at`),
  that file is absent or older than it, `agents` and `tests` are 0, and no job process of `proc.json` on this
  host is alive (`counts` says so).
- `machine_history._merge` keeps `idle` only when every merged row has it.

The first row after a job ends is therefore not idle, and neither is one whose interval held a job shorter
than the interval.

### Getting the rows back

- The coordinator's gate and persona headers (`remote_gates._header`, `remote_personas._header`) gain
  `payload.machine_after`: `{host: at}`, the newest row held for each host in this worker's
  `machine-samples-<worker>.jsonl` (`machine_history.held(cfg, worker)`), `{}` when none is held.
- `worker_job.header_digest` leaves `payload.machine_after` out, so a header built again with a newer value is
  still the same job.
- With `machine_after`, the `done` frame's `machine` holds the rows newer than the named time (all rows of a
  host it does not name), for this host and for each host that has a `machine-sampler-<host>.lock` in the
  data directory (a Slurm job on a compute node thus returns the rows of the host that was reached), the
  newest 5000 at most. `keep_rows` already adds each row once.
- Without `machine_after` (an older coordinator), or when it is not an object of strings with at most 64
  entries, the frame is as before: this host's rows since the job started, the newest 1000. A worker that does
  not know the key ignores it.
- Rows are compared by the worker's own timestamps, so clock differences between machines do not matter. A
  frame that is lost is made up by the next job, because the coordinator's newest row did not move.

Idle rows reach the coordinator only with a later job. Until then the timeline does not have them; it does
afterwards, at the times they were taken.

### In the timeline

Each entry of the report's `workers` gains `idle`: `{rows, machine}`, the same summary over the rows with
`idle: true`, or `null` when there are none. A row without the key (a job's time, or an older worker) is not
idle. `rows`, `machine` and `monitor` stay over all rows. `nw system timeline` adds the idle cpu busy share and
lowest available memory to each worker's line, and `--json` carries `idle`.

## Alternatives considered

- **A systemd user service or timer on each worker** — needs lingering and an install step, a new thing to
  keep in step with nw. A timer also starts a process per sample, about 0.1 to 0.2 s of cpu each.
- **The runner samples each worker over SSH on a schedule** — a subprocess and an SSH call per sample, against
  the budget.
- **Sampling every 30 seconds while idle** — four times the rows for the same mean shares, which cover the
  whole interval.
- **The worker remembers what it sent** — a frame that never arrives would lose its rows.

## Acceptance criteria

- [x] After a submitted job or a `gate-job` has ended and its SSH session is over, one idle sampler runs on
  that host; further jobs start no second one.
- [x] While no job runs it appends a row about every 120 seconds with memory, cpu, the three pressures,
  `agents` 0, `tests` 0 and a `span_s` above 0 from the second row on; with a job running there is still one
  row per interval.
- [x] A row carries `idle: true` only when its whole interval had no nw job on that host: not one taken while a
  `gate-job` is in checkout or waits for a slot, not the first after a job ends, not one whose interval held a
  job between two samples; a merged row carries it only when all its rows do.
- [x] It exits after 14 days without a job and when its data directory is gone, and after its installed code
  changes it goes on as a new process of that code.
- [x] `NW_IDLE_SAMPLES=0` starts none, and a sampler that cannot start or sample leaves the job's outcome as
  before.
- [x] A later job's `done` frame carries the rows taken while no job ran, and the coordinator keeps each once;
  after a frame that was not delivered, the next one carries those rows again.
- [x] Under Slurm, a job whose work runs on another host also returns the rows of the host that was reached.
- [x] A header without a usable `machine_after` gives the frame SPEC-0890 gives, and two headers that differ
  only in `machine_after` are the same job.
- [x] `nw system timeline` shows each worker's idle summary, also in `--json`, computed only over rows whose
  whole interval had no nw job on that host.
- [x] A sample of the idle sampler starts no subprocess and lists no process, and on the real kernel it takes
  under 0.1 percent of one cpu.
- [ ] (post-merge) After the workers are updated, a later job brings back idle samples of a worker box, with
  the monitor within budget. Check: `nw system timeline --since <update time> --json` has
  `workers.<name>.idle.rows` of at least 3 and `workers.<name>.monitor.share` under 0.001. Read it after a
  second job that started at least ten minutes after the first one ended; until then there is no data.

## Test plan

- **Automated tests:**
  - `tests/test_remote_worker_metering.py` (extended), over the loopback worker: one sampler after a submitted
    job and after a `gate-job`, none added by a second job; it outlives the job and has no inherited
    descriptor; rows taken while a `gate-job` is in checkout are not idle; `NW_IDLE_SAMPLES=0` and a failing start leave the job's outcome as before; idle rows in the
    next job's frame and in the coordinator's file once; an undelivered frame made up; the rows of a second
    sampled host under the Slurm executor; a header without or with a malformed `machine_after`; the equal
    digest. Each test ends the samplers it started, and waits with `tests/waits.py`.
  - `tests/test_resource_meter.py` (extended): the idle loop with a given clock and wake interval gives rows
    with `span_s`, zero counts and `idle`, and shares the interval with a job's sampler; no `idle` on a row
    while a job holds no slot, on the first row after it, on the row after a job that started and ended between
    two samples, or on a merge with one row that lacks it; the slot limit from the lock
    file; the three stops and the replacement on changed code; `held` per host; no subprocess and no listing
    of `/proc`; the real-kernel budget, measured with `time.thread_time` over 100 due samples against the
    120-second interval.
  - `tests/test_system_timeline.py` (extended): `idle` in the report and the command, `null` without idle
    rows, rows without `idle` (those with zero counts included) left out, the other summaries unchanged.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `tests/test_resource_meter.py` and `tests/test_remote_worker_metering.py` on a
  Linux machine so that the real-kernel tests are not skipped, and record the measured share under
  `### Test record`.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and `python3 tools/spec_lint.py`
  exit 0.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_resource_meter.py tests/test_system_timeline.py
  tests/test_remote_worker_metering.py`: 245 passed. `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py`
  and `python3 tools/spec_lint.py` exit 0. The affected tests were left to gating.
- After the review: the same three files, 256 passed. The new upload test and the four stop-reason tests of the
  idle loop fail when the code they cover is taken out.
- After the gate: `tests/test_system_map.py` pins the record list, so it names the new field of a machine sample;
  `uv run pytest -q tests/test_system_map.py` passes.
- Manual, on Linux with the real-kernel tests not skipped (`-k real` over the two metering files: 9 passed):
  the idle sampler took 0.0056% of one cpu (100 samples against 120 s each), a job's sampling thread 0.011%.

Tests by criterion (`R` = `tests/test_remote_worker_metering.py`, `M` = `tests/test_resource_meter.py`):

- AC1: `R::test_one_idle_sampler_outlives_a_submitted_job`, `R::test_one_idle_sampler_outlives_a_gate_job`
- AC2: `M::test_the_idle_loop_gives_idle_rows_with_spans_and_zero_counts`,
  `M::test_the_idle_sampler_shares_the_interval_with_a_jobs_sampler`
- AC3: `M::test_no_idle_row_while_a_job_holds_no_slot_or_just_after_it`,
  `R::test_a_row_taken_while_a_gate_job_is_in_checkout_is_not_idle`,
  `R::test_no_idle_row_while_submit_is_still_reading_the_bundle`,
  `M::test_a_merged_row_is_idle_only_when_all_of_its_rows_are`
- AC4: `M::test_the_idle_sampler_ends_after_14_days_without_a_job`,
  `M::test_the_idle_sampler_ends_when_the_data_directory_is_gone`,
  `M::test_the_idle_sampler_ends_when_its_lock_file_is_gone`,
  `M::test_the_idle_sampler_ends_when_another_build_is_installed`,
  `M::test_changed_code_replaces_the_sampler_with_a_new_process_of_it`,
  `M::test_the_idle_loop_ends_with_the_reason_a_wake_gives`,
  `M::test_the_stamp_changes_with_the_installed_files`, `M::test_the_stamp_ignores_compiled_files`,
  `M::test_an_installed_file_that_changes_ends_the_sampler`
- AC5: `R::test_without_an_idle_sampler_the_job_ends_as_before`, `M::test_ensure_idle_does_nothing_when_off`,
  `M::test_a_sampler_that_cannot_start_raises_nothing`,
  `M::test_a_failed_sample_or_build_check_does_not_end_the_sampler`
- AC6: `R::test_idle_rows_come_back_with_a_later_job_and_are_kept_once`
- AC7: `R::test_a_slurm_job_also_returns_the_rows_of_the_host_that_was_reached`
- AC8: `R::test_without_a_usable_machine_after_the_frame_is_as_before`,
  `R::test_headers_that_differ_only_in_machine_after_are_the_same_job`
- AC9: `tests/test_system_timeline.py::test_a_workers_idle_summary_covers_only_the_rows_marked_idle`
- AC10: `M::test_the_idle_sample_starts_nothing_and_lists_no_process`,
  `M::test_real_idle_sample_is_within_its_budget`

## Rollout / migration

No data moves. A worker starts its idle sampler with the first job after it is updated
(`nw workers update`). The process stays on the box, which other users may see, for up to 14 days after its
last job; `NW_IDLE_SAMPLES=0` turns it off.

### As shipped (2026-12-29)

- **Code changes.** The sampler compares the installed build id (`buildid.local()`) with the one it started
  with, so an update of any file it runs replaces it. The id is worked out again only when a `stat` of the
  package's files differs, and not while a worker update runs, so a sample starts no subprocess.
- **Ending it.** It also ends when its lock file is removed or replaced. `NW_IDLE_SAMPLES=0` starts no new one
  and no longer refreshes the lock file; removing `machine-sampler-<host>.lock` (in the data directory's
  `agentic/`) ends a running one at its next wake.
- **Lock file.** `ensure_idle(cfg, slots, keep=True)` is the persona job's call; it writes the host's
  `agentic.gates.slots` when the file is empty. It probes with a shared `flock`, and a new sampler retries for a
  moment, so a probe does not end it.
- **Idle mark.** `ensure_idle` also touches `machine-job-<host>`. A claimed job with no `proc.json` yet counts
  as busy while its `job.lock` is held, so an upload of any length is job time. A row is not idle when the previous row is ahead of the clock (the clock was set back).
- **Merged rows.** A row is sent when its own `at` is newer than the named time. Once the worker has merged
  later rows into a row the coordinator already holds, up to one merged interval (at most an hour) just after
  the named time does not reach the coordinator.
- The idle wake is 120.5 s, so that a wake is never a hair short of the 120 s spacing under pressure.
  `machine_after` names at most the 64 hosts heard from last. `nw data usage` counts the two new files with the
  system timeline.
- **Known limits.** A worker that is not yet updated still counts `machine_after` in the header digest. After a
  worker's clock is set back, rows are not sent until the clock passes the newest row already held.

```nw-picture
part: History
pictures:
  - type: order of events
    title: A worker box goes on sampling itself after an nw job has ended
    actors: [Runner, Worker job, Idle sampler]
    steps:
      - {from: Runner, to: Worker job, says: says how far its history reaches, mark: new}
      - {from: Worker job, to: Idle sampler, says: starts it if none is running, mark: new}
      - {at: Worker job, says: does its work and ends}
      - {at: Idle sampler, says: "samples every 2 min, up to 14 days with no job", mark: new}
      - {from: Runner, to: Worker job, says: starts a later job}
      - {from: Worker job, to: Runner, says: returns the rows the runner does not hold yet, mark: changed}
```

## Split remainders

- IDEA-2312 — Idle samples after a worker restarts or stays without jobs — samples of a worker box between its restart, or the end of 14 days without a job, and its next job; this needs something on the box that starts without a job. (needs: this)
- IDEA-2313 — Idle samples of other Slurm nodes — samples, while no nw job runs on them, of Slurm compute nodes other than the host nw reaches over SSH. (needs: this)

## Post-merge checks

- AC11 — pending — IDEA-2253-20261229-9fd5 — `nw system timeline --since <update time> --json` has `workers.<name>.idle.rows` of at least 3 and `workers.<name>.monitor.share` under 0.001. Read it after a second job that started at least ten minutes after the first one ended; until then there is no data.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
