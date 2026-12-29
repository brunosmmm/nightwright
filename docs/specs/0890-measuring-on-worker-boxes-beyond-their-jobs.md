---
id: SPEC-0890
title: "Measure worker boxes and the runs on a worker without Slurm"
short_title: "Measure worker boxes"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2235
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0884]
---

## Context

[SPEC-0884](./0884-measure-what-agents-and-tests-use-on-each-machine.md) measures runs and the runner's own
machine. On a worker box two things are missing:

- Nobody samples the box itself. How busy it was, and how much memory it had left, is not kept.
- On a worker with the `local` executor, a gate records only the `wait4` numbers (largest single process and
  cpu seconds) and a persona run records nothing. Only a Slurm job is read from its cgroup.

A worker has no daemon. Its code runs when a job runs, and the runner does not contact it on a schedule. A
job is started over SSH and outlives the session, while a systemd user manager without lingering stops after
the user's last session and takes its scopes with it.

## Goals / Non-goals

**Goals**
- Each worker box, with or without Slurm, keeps a history of itself while nw jobs run on it.
- A gate and a persona run on a worker without Slurm record the same usage as on the runner's machine.
- SPEC-0884's budget holds on a worker: no daemon, no process scan, no subprocess per sample, no extra SSH
  call, under 0.1 percent of one cpu.

**Non-goals**
- Recommending slot counts or other settings (IDEA-2154).
- A dashboard page (IDEA-2226).
- A memory limit for work on a worker.
- Enabling lingering or otherwise changing a worker box.
- Changing what is measured on the runner's machine or in a Slurm job.

## Decision

The job that runs on a worker does the measuring. While it runs, it samples its box into a bounded file on
that box, and its `done` frame carries the rows back to the coordinator, which keeps one history per worker.
Under the `local` executor its gates and persona runs also get a scope without a limit, read as SPEC-0884
reads one, but only where the worker's user manager outlives the SSH session (the user lingers).

```nw-picture
part: History
pictures:
  - type: design change
    title: A worker box samples itself while nw jobs run on it
    inside: system
    parts:
      - {name: Tests, mark: changed, says: Its worker job samples the box and returns the rows, file: src/nightwright/agentic/}
      - {name: Remote runs, mark: changed, says: "Asks for a measured run, returns and stores samples", file: remote_personas.py}
      - {name: Launcher, mark: changed, says: Lets a worker job ask for a measured run, file: runner.py}
      - {name: Run wrapper, mark: changed, says: "Without Slurm, measures if the worker user lingers", file: runproc.py}
      - {name: Resource meter, says: Reads kernel counters, file: resource_meter.py}
      - {name: System timeline, mark: changed, says: Keeps a history for each worker box, file: machine_history.py}
    links:
      - [Remote runs, Launcher, starts the run]
      - [Launcher, Run wrapper, starts]
      - [Tests, Resource meter, measures with]
      - [Run wrapper, Resource meter, measures with]
      - [Tests, System timeline, records samples with]
      - [Remote runs, System timeline, records samples with]
```

## Design

### When a worker can measure a run

A run on a worker gets a metered scope when all of these hold: the job's executor is `local`, the process is
in no Slurm job, `NW_LOCAL_MEMORY_OFF` is unset, `/var/lib/systemd/linger/<user>` exists,
`/run/user/<uid>` exists, and `local_memory`'s probe succeeds. These are file reads and SPEC-0721's cached
probe.

The job's environment may lack `XDG_RUNTIME_DIR`. It is set to `/run/user/<uid>` for `systemd-run` only:
the gate or agent sees the same environment as before.

The scope has no `MemoryMax` and `OOMPolicy=continue`, for gates too, so an out-of-memory kill takes the same
process it takes today and not the whole gate. The command keeps its process group, so cancel, timeout and
cleanup work as before. No scope, or a failed one, means the command starts plainly.

- **Gates** (`worker._run_gates`): each gate is marked for metering. `gates.run_gate` adds SPEC-0884's
  `scope_peak_mb`, `scope_cpu_s`, `disk_read_mb`, `disk_write_mb`, `stall_s`, `oom_kills` and
  `monitor_cpu_ms` beside `wait4`'s values, which stay what size suggestions read. A kill counted in the
  scope reaches the queue's `oom_kill` row and the timeline through SPEC-0884's existing path.
- **Persona runs** (`remote_personas.run_job`): the job asks the launcher to measure, which today it refuses
  for a worker's reduced child environment. The wrapper writes `resources`, and the job's result already
  returns it to the coordinator.

`nw worker info --json` gains `metering`: `scope`, `slurm`, `no_linger` or `no_user_manager`.
`nw workers check` warns for a `local` executor worker with `no_linger` or `no_user_manager`, naming
`loginctl enable-linger <user>` for the former.

### Samples of the box

The process that runs a job's work runs a sampling thread that wakes every 5 seconds: `worker run-job` for a
submitted job (gate or persona, either executor; under Slurm it runs on the compute node and samples that
node), and `gate-job` for the local executor's synchronous gate job. `submit` itself samples nothing. The
thread calls SPEC-0884's sampler with the worker's own files under its data directory:
`machine-samples-<host>.jsonl` and `machine-state-<host>.json`, under a non-blocking `flock`. The state file
says when the next sample is due, so several jobs on one box give one row per 30 seconds (120 under
pressure), and a thread that finds the lock held or no sample due does nothing more. Rows have SPEC-0884's
shape plus `host`. Thinning and the 5 MB cap apply.

- `agents` is the persona jobs, and `tests` the gate jobs, whose job process is running on this host. Under
  the `local` executor `tests` is the held gate slots, counted over the job's slot limit (`payload.host_slots`,
  else the host's `agentic.gates.slots`). Under the `slurm` executor, which takes no slot, it is the running
  gate jobs whose recorded process is on this host; pending jobs and jobs on other nodes are not counted.
- A previous reading older than 300 seconds is dropped: the first sample after an idle time has memory but no
  shares and `span_s` 0.
- `cost_ms` counts the whole call that produced the row.

The `done` frame gains `machine`: this host's rows taken since the job started, the newest 1000 at most.
A coordinator that does not know the key ignores it, and a frame without it (older worker) adds nothing.
The coordinator appends the rows it does not yet hold, by `host` and `at`, to
`<agentic>/machine-samples-<worker>.jsonl` under the timeline lock, with `worker` added. Rows of different
hosts are never merged. A job that ends without a `done` frame delivers nothing; another job that overlapped
it delivers the shared rows. Time with no job has no rows and reads as unknown, not idle. Gate rows are stored
by the coordinator side in `remote_gates`, persona rows by the one in `remote_personas`, which also adds them
to a persona job's `done` frame.

A sampling or storing error never fails a job, a gate or a run.

### In the timeline

`report` gains `workers`: for each worker with rows in the window, `{rows, machine, monitor}` with the same
summary and share as SPEC-0884's `machine` and `monitor`, which stay about the runner's machine alone.
`nw system timeline` prints one summary line per worker, also in `--json`. `data_usage.py` counts the new
files.

### Known limit

Where `systemd-oomd` watches the user manager, a gate or agent in a scope is one of the units it may kill,
as on the runner's machine.

### Map changes

- `_records.yaml`, `Machine sample`: where becomes "machine samples files, one per machine"; fields gain
  "which machine".
- `tests.yaml`: `Tests` also uses `System timeline` (records samples with).
- `remote-runs.yaml`: `Remote runs` also uses `System timeline` (records samples with).

## Alternatives considered

- **A sampling daemon or a systemd timer on each worker** — a new thing to install and keep alive on a box
  that has none, and a timer starts a process per sample.
- **The runner asks each worker on a schedule** — an SSH call and a subprocess per sample, against the budget.
- **A scope without requiring lingering** — the user manager may stop when the SSH session ends and kill a
  running gate.
- **Sum `/proc` for disk and stall without a scope** — a process scan, which SPEC-0884 forbids.

## Acceptance criteria

- [x] A gate on a `local` executor worker whose user lingers records the scope's peak memory, cpu seconds,
  disk, stall and kill count in `resources.used`; `max_rss_mb`, `cpu_s` and size suggestions are unchanged.
- [x] A persona run on such a worker returns peak memory, cpu seconds, disk and stall to the coordinator, in
  `run.json` and `run.end`.
- [x] The measured command sees the same environment as before, is cancelled and timed out as before, and
  its scope has no memory limit and `OOMPolicy=continue`.
- [x] Without lingering, without a user manager, or in a Slurm job, no scope is started and the job's outcome
  is as before. `nw worker info --json` names the reason and `nw workers check` warns for a `local` worker
  that cannot measure.
- [x] A job on a worker, under either executor, appends samples of its box at 30 seconds (120 under
  pressure), one row per interval however many jobs run, with memory, cpu, the three pressures, agents and
  tests.
- [x] A row's `agents` and `tests` count this host's running work: under `local` the held gate slots, under
  `slurm` the running gate jobs on that host, never pending jobs or those of other nodes.
- [x] The first sample after more than 300 seconds without one has no shares and `span_s` 0.
- [x] The coordinator keeps the rows of a `done` frame in one file per worker, each row once, merged by age
  and under 5 MB; a frame without rows changes nothing.
- [x] `nw system timeline` shows each worker's summary and monitor share, also in `--json`; the runner's
  `machine` and `monitor` do not include worker rows.
- [x] A sample starts no subprocess and lists no process, and on the real kernel the sampling thread takes
  under 0.1 percent of one cpu.
- [x] A failing sample or meter never fails a job, a gate or a run.
- [ ] (post-merge) After the workers are updated, a job on a worker box leaves samples of it with the monitor
  within budget. Check: `nw system timeline --since <update time> --json` has `workers.<name>.rows` above 0
  and `workers.<name>.monitor.share` under 0.001. No data until a job of at least a minute has run on an
  updated worker.
- [ ] (post-merge) A gate on a real lingering worker without Slurm records its scope. Check: a gate record of
  `nw campaign export --stdout` run on a worker whose `nw worker info --json` says `metering: scope` has
  `resources.used.scope_peak_mb`. No data until such a worker has run a gate.

## Test plan

- **Automated tests:**
  - `tests/test_remote_worker_metering.py` (new, `pytestmark = pytest.mark.remote`), over the loopback
    worker with a faked linger directory and runtime directory: the gate mark and recorded keys; `wait4`
    values unchanged; a persona result's `resources`; the scope's argv and the command's environment; cancel
    and timeout of a metered gate; no scope without lingering, without a runtime directory or in a Slurm job;
    `metering` and the check warning; rows in the `done` frame of submitted gate and persona jobs under both
    executors and of a local `gate-job`; a Slurm gate job counts as one test in its host's row, and a pending
    one or one on another host does not; the coordinator's per-worker file, repeated rows and an old frame; a raising sampler. With a
    real user manager and cgroup v2 (skipped elsewhere): one gate and one persona run read from their scopes
    on the loopback worker.
  - `tests/test_resource_meter.py`: two samplers sharing one state file give one row per interval; the
    pressure interval; the dropped old reading; rows of two hosts never merged; no subprocess and no listing
    of `/proc`; the real-kernel budget of the sampling thread, measured with `time.thread_time` over its
    wake-ups and 100 due samples.
  - `tests/test_system_timeline.py`: `workers` in the report and the command, `machine` and `monitor`
    unchanged by worker rows, the data usage count.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `tests/test_remote_worker_metering.py` and `tests/test_resource_meter.py` on
  the laptop so that the real-kernel tests are not skipped, and record the measured share under
  `### Test record`.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-29)

`uv run pytest -q tests/test_remote_worker_metering.py tests/test_resource_meter.py
tests/test_system_timeline.py tests/test_executor_slurm.py tests/test_data_usage.py` passed;
`tests/test_worker_jobs.py` passed. `python3 tools/test_tiers.py --check`, `tools/system_map.py` and
`tools/spec_lint.py` exit 0. The affected tests and the full suite were left to gating.

Manual verification: run on a Linux machine with a systemd user manager and cgroup v2, so the
real-kernel tests ran and were not skipped. The sampling thread took 0.006 % of one cpu
(`test_real_sampling_thread_is_within_its_budget`, 100 due rows with their wake-ups; budget 0.1 %).

- AC1: `tests/test_remote_worker_metering.py::test_a_worker_gate_records_its_scope_and_the_box_is_sampled`,
  `::test_a_kill_counted_in_a_worker_scope_writes_the_queues_row`,
  `::test_real_gate_and_persona_run_are_read_from_their_scopes`
- AC2: `::test_a_worker_persona_run_returns_its_usage_and_samples`
- AC3: `::test_a_worker_gate_records_its_scope_and_the_box_is_sampled`, `::test_a_metered_gate_times_out_as_before`,
  `::test_a_metered_gate_is_cancelled_as_before`, `::test_the_bus_is_added_only_for_an_environment_without_it`
- AC4: `::test_no_scope_and_the_same_outcome_without_what_it_needs`, `::test_metering_names_the_reason_in_order`,
  `::test_workers_check_warns_for_a_local_worker_that_cannot_measure`, `::test_info_says_how_this_worker_meters`,
  `::test_a_worker_persona_run_without_lingering_starts_no_scope`
- AC5: `tests/test_resource_meter.py::test_jobs_sharing_a_box_give_one_row_per_interval`,
  `::test_a_box_under_pressure_is_sampled_every_two_minutes`,
  `tests/test_remote_worker_metering.py::test_a_local_gate_job_samples_the_box`,
  `tests/test_executor_slurm.py::test_a_slurm_gate_job_returns_box_rows_that_count_it`,
  `tests/test_resource_meter.py::test_the_sampling_thread_keeps_waking_until_it_is_stopped`
- AC6: `tests/test_remote_worker_metering.py::test_agents_and_tests_are_this_hosts_running_jobs`,
  `::test_local_tests_are_the_held_slots_under_the_limit`,
  `tests/test_resource_meter.py::test_the_coordinators_slot_limit_counts_before_the_hosts`
- AC7: `tests/test_resource_meter.py::test_a_reading_older_than_300_s_is_dropped`
- AC8: `tests/test_resource_meter.py::test_the_coordinator_keeps_each_row_once`,
  `::test_a_frame_without_usable_rows_changes_nothing`, `::test_kept_rows_merge_by_age_and_hosts_stay_apart`,
  `::test_the_kept_file_stays_under_its_cap`,
  `tests/test_remote_worker_metering.py::test_a_done_frame_takes_the_newest_rows_since_the_job_started`
- AC9: `tests/test_system_timeline.py::test_worker_boxes_have_their_own_summaries`
- AC10: `tests/test_resource_meter.py::test_a_box_sample_starts_nothing_and_lists_no_process`,
  `::test_real_sampling_thread_is_within_its_budget`
- AC11: `tests/test_remote_worker_metering.py::test_a_failing_sampler_fails_nothing`,
  `::test_a_failing_meter_or_store_never_raises`

The Slurm persona case: `tests/test_executor_slurm.py::test_a_slurm_persona_job_returns_box_rows_that_count_it`.
The repository's own map is drawn at all five widths
(`tests/test_dashboard_layout.py::test_the_repositorys_map_is_drawn_without_crossed_boxes_or_covered_labels`).
The expected `Machine sample` entry in `tests/test_system_map.py::test_the_repositorys_own_list_of_records`
follows the Map changes above (where it is kept, and the added "which machine" field).
`tests/test_system_map.py` and `tests/test_dashboard_layout.py` passed on a worker box.

### As shipped

- The sampler thread and the box's counts are in `agentic/worker_samples.py`; the files, thinning,
  the coordinator's store (`keep_rows`) and the report's `workers` are in `machine_history.py`.
- The worker's frame writer adds `machine` to every `done` frame, so gate, persona and cancelled
  jobs carry it the same way. The coordinator side stores it in `remote_gates` and
  `remote_personas`.
- A job's `proc.json` gains `host`, which is how a box counts its own jobs.
- `metering` has one more value, `off`, when `NW_LOCAL_MEMORY_OFF` is set on the worker;
  `nw workers check` does not warn for it, as the setting is a deliberate switch.
- `nw worker info --json` also gives `user` when `metering` is `no_linger`, so that
  `nw workers check` can name the `loginctl enable-linger` command.
- The probe uses the job's `PATH` and `HOME`, not the worker process's `XDG_RUNTIME_DIR`.
- A SIGKILLed gate in a worker's scope also reads the journal, as a persona run does: under
  `OOMPolicy=continue` the unit's result does not show the kill.
- A replayed row already inside a merged row (same host and time bucket) is not added again.
- In the map's `Agent runs` view, `System timeline` is placed above `Prompt builder` (`_map.yaml`
  `rows`), so that its new link crosses no box.
- `Usage levels` (SPEC-0893), which landed meanwhile, shares that top row: `System timeline`,
  `Usage levels`, `Queue`. `Work suggestions` stays in the row under the others, where the target placed it.

## Rollout / migration

No data moves. A worker measures once it is updated (`nw workers update`); an older one sends no rows and no
new usage. A `local` worker whose user does not linger records samples but no scope usage until the human
enables lingering, which `nw workers check` points out.

## Split remainders

- IDEA-2253 — Samples of an idle worker box — machine samples of a worker box while no nw job runs on it, such as load from other users of the box; this spec samples a worker only during its jobs. (needs: this)

## Post-merge checks

- AC12 — pending — IDEA-2235-20261229-7133 — `nw system timeline --since <update time> --json` has `workers.<name>.rows` above 0 and `workers.<name>.monitor.share` under 0.001. No data until a job of at least a minute has run on an updated worker.
- AC13 — pending — IDEA-2235-20261229-7133 — a gate record of `nw campaign export --stdout` run on a worker whose `nw worker info --json` says `metering: scope` has `resources.used.scope_peak_mb`. No data until such a worker has run a gate.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
