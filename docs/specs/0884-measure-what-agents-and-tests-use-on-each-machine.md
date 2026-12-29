---
id: SPEC-0884
title: "Measure what agents and tests use on each machine, without slowing it"
short_title: "Measure what agents and tests use"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2153
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0880, SPEC-0721, SPEC-0514]
---

## Context

nw limits what local work may use (SPEC-0721) and kills what goes over, but keeps none of the numbers:

- A local gate and a local persona agent each start in their own systemd scope, so the kernel already counts
  memory peak, cpu time, disk traffic and pressure for them. Nobody reads these.
- A local gate records `wait4` numbers, which know only the largest single process. A persona run records no
  usage at all.
- A gate on a Slurm server records cpu seconds and peak memory from its job's cgroup (SPEC-0514).
- The system timeline (SPEC-0880) samples states such as low memory, not how busy the machine was.
- When the kernel kills an agent for memory, the run reads as an ordinary external kill (SPEC-0721, known
  limits).

Seen 2026-12-28 on the main machine (8 cpus, 15 GB): agent runs peaked at 0.1 to 1.5 GB, with cpu pressure at
28 percent and disk pressure at 19 percent over a minute. Without the record, no slot count can be judged.

## Goals / Non-goals

**Goals**
- Every measured persona run and gate keeps its peak memory, cpu seconds, disk read and written and time
  stalled.
- The runner keeps a light history of the whole machine.
- The monitor has a fixed budget: no process scan, no subprocess per sample, under 0.1 percent of one cpu,
  slower under pressure, off where the kernel files are missing.
- A kill for memory names the run and the item.

**Non-goals**
- Recommending slot counts or other settings (IDEA-2154).
- A dashboard page (epic SPEC-0865: it needs a mockup the human has seen).
- Changing any limit, slot count, waiting cause or Slurm request.
- The low temporary space notice and admission stop (IDEA-2209).

## Decision

A new module, `agentic/resource_meter.py`, reads kernel counter files and nothing else. The process that
already waits for a run reads them while it waits: the run wrapper for a persona run, the gate runner for a
local gate. A Slurm job reuses SPEC-0514's job cgroup. The runner takes a machine sample about every 30
seconds into a bounded file beside the system timeline, and writes each memory kill to its journal, from
which the timeline shows it. The monitor records its own cpu time, so its budget can be checked.

```nw-picture
part: History
pictures:
  - type: design change
    title: nw measures runs and its own machine by reading kernel files
    inside: system
    parts:
      - {name: Agent runs, mark: changed, says: Reads what a persona run uses while it runs}
      - {name: Tests, mark: changed, says: Reads what each test run uses}
      - {name: Resource meter, mark: new, says: "Reads kernel counters, less often under pressure", file: resource_meter.py}
      - {name: System timeline, mark: changed, says: Keeps machine samples and memory kills}
      - {name: Queue, mark: changed, says: Records usage and kills with the item}
    links:
      - [Agent runs, Resource meter, measures with]
      - [Tests, Resource meter, measures with]
      - [System timeline, Resource meter, samples machine with]
      - [Queue, System timeline, updates after ticks]
```

## Design

### What a run used

One shape for persona runs and gates, `resources.used`:

| key | meaning | kernel file of the cgroup |
|---|---|---|
| `max_rss_mb` | peak memory (persona runs, server gates; a local gate keeps `wait4`) | `memory.peak` |
| `cpu_s` | cpu seconds (persona runs, server gates; a local gate keeps `wait4`) | `cpu.stat` `usage_usec` |
| `scope_peak_mb` | peak memory of a local gate's scope | `memory.peak` |
| `scope_cpu_s` | cpu seconds of a local gate's scope | `cpu.stat` `usage_usec` |
| `disk_read_mb`, `disk_write_mb` | disk traffic | `io.stat` `rbytes`, `wbytes` |
| `stall_s` `{cpu, memory, io}` | time stalled | `some total=` of `cpu.pressure`, `memory.pressure`, `io.pressure` |
| `oom_kills` | processes killed for memory | `memory.events` `oom_kill` |
| `wall_s`, `rss_scope` | as today; a persona run read from a local scope is `local_scope` | |
| `monitor_cpu_ms` | cpu time the meter itself took (`time.thread_time`) | |

A key whose file is missing or unreadable is absent, never zero. `io.stat` lines of stacked devices (a
non-empty `/sys/dev/block/MAJ:MIN/slaves`) are skipped, so a byte on an encrypted disk counts once.

**Local scope.** The scope's directory is found from `/proc/<pid>/cgroup` of the started command once its
path ends in the unit's name (else the unit's directory under the user manager's `app.slice`). systemd removes
an empty scope, so the counters are read while the command runs: after 0.5, 1 and 2 seconds, then every 5
seconds, and once more when the command ends if the scope is still there. The last good reading is kept. All
values are counters or high-water marks, so they are low by at most what happened after the last reading. A
command that ends before the first reading has no scope numbers.

**Scope without a limit.** With `agentic.local_memory_max: off` a measured run still gets a scope, without
`MemoryMax` or `MemorySwapMax` (`local_memory.wrap(..., meter=True)`). Without a usable systemd user manager,
or with `NW_LOCAL_MEMORY_OFF`, the command starts plainly and nothing is measured.

Only runs on the runner's own machine get a metered scope, marked where `local_memory.limited` and the
launcher's local branch set the limit today. A worker or Slurm job never does, since a user scope would leave
the job's cgroup. Such a scope keeps the same `OOMPolicy`. `oom_error` accepts no limit: its message then says
the machine ran out and names no limit, it still resets the failed unit, and `resources.limit` is absent. For
a gate without a limit the message goes into its tail and `resources.oom`, and `infra` is not set: the queue
reads an `oom` gate without a limit as a worker's and would raise its memory request. The gate's outcome and
the queue's next step stay as today.

**Persona runs.** The launcher writes into `launch.json` that the run is to be measured, and inside a Slurm
job the job cgroup's directory (`gate_cgroup.job_cgroup`). Otherwise the wrapper (`runproc.py`) keeps the unit
name that `local_memory.wrap` returns and finds the scope's directory as above. The wrapper reads in its wait
loop and writes `resources` into `exit.json`, so a runner restart loses nothing. `collect` carries it into
`RunResult.resources` and `run.json`; a server's persona job returns it in its result, and the coordinator
keeps it the same way. The `run.end` event gains `resources`, `project`, `backend` and `model` (it already has
`persona`), and `nw campaign runs` / `run` show them. A run whose wrapper vanished has no usage.

**Local gates.** `gates.run_gate` reads in its wait loop. `max_rss_mb`, `cpu_s` and `rss_scope` stay the
`wait4` values, so no size suggestion changes. The scope adds `scope_peak_mb`, `scope_cpu_s`, `disk_read_mb`,
`disk_write_mb`, `stall_s` and `oom_kills`. Over retries `scope_peak_mb` is the maximum and the rest add up.

**Server gates.** `gate_cgroup.Meter` keeps SPEC-0514's `cpu_s`, `max_rss_mb` and `rss_scope` and adds the
disk and stall differences between `begin` and `end` and the `oom_kills` difference, with the same readers.
Where SPEC-0714 gives no job meter (gates side by side in one job) nothing is added.

### Machine samples

The runner passes `sample` to `system_timeline.sync` as today, now also with `agents` (persona runs in
flight, from what the runner holds) and `tests` (held gate slots, as SPEC-0880 counts them). When a machine
sample is due, `sync` appends one row to `<agentic>/machine-samples.jsonl` under the timeline lock:

`{schema: "nw.machine.v1", at, span_s, n, mem_available_mb, cpu_busy, cpu_stall, mem_stall, io_stall,
agents, tests, cost_ms}`

- Memory is `MemAvailable` of `/proc/meminfo`. `cpu_busy` is the share from two `/proc/stat` readings. Each
  `*_stall` is the share from two `total=` readings of `/proc/pressure/{cpu,memory,io}`. The previous
  readings are kept in the timeline's state file. The first sample, and a counter that went back (reboot),
  give no share.
- `cost_ms` is the cpu time the sample took.
- Without `/proc/meminfo` nothing is sampled. A missing other file leaves its value out.

**Pressure.** The machine is under pressure when `some avg60` is at least 50 for cpu, 10 for memory or 40
for io. Then the machine sample comes every 120 seconds instead of 30, and a run is read every 20 seconds
instead of 5.

**Thinning.** At most once an hour: rows older than 24 hours merge into 5-minute rows, rows older than 7
days into hourly rows, and rows older than 90 days go. A merged row has `n` samples, the minimum of
`mem_available_mb`, the maximum of `agents` and `tests`, the sum of `cost_ms`, the mean of the other values
and their maximum under `peak`. The file is capped at 5 MB, oldest rows first. It is rewritten atomically.
`data_usage.py` counts it.

### Memory kills

When the queue records a persona run or a campaign gate result with `oom_kills` above 0 or with
`resources.oom` set (or a gate with `infra: "oom"`), it writes one `oom_kill` row to `runner.jsonl`: campaign, project, machine, what
(`persona NAME` or `gate NAME`), count and message.

A local persona agent that is itself SIGKILLed, not by nw, may take its scope with it before a reading. The
wrapper then asks `local_memory.oom_error` once, with the run's limit or none; its text is kept as
`resources.oom` and counts as at least one kill. This is one `systemctl` call for a killed run, not part of sampling. Gates already do this.

### In the timeline

`sync` turns an `oom_kill` row into a change record: `kind: resource`, `what: oom_kill`, `machine`,
`project`, `refs: [campaign id]`, `why` naming the persona or gate. It has no `cost_h`.

`report` gains, for its window:

- `machine`: `rows`, and a summary with the lowest available memory, the mean and peak of `cpu_busy` and each
  stall, and the most agents and tests at once.
- `monitor`: `{cpu_s, span_s, share}` of the machine sampler, from `cost_ms` and `span_s`. `share` is
  `cpu_s / span_s`, a fraction of one cpu (0.001 is 0.1 percent).

`nw system timeline` prints the summary and the monitor share; kills show among the periods. Periods and
samples are read by every session, as in SPEC-0880.

### Map changes

- `resource-meter.yaml` (new part): `Resource meter`, in `History`, does "Reads what runs and the machine
  use", owns `src/nightwright/agentic/resource_meter.py`. `Run wrapper`, `Tests` and `System timeline` use it.
- `_records.yaml`: a new record `Machine sample` (where: machine samples file; fields: when, "memory, cpu and
  pressure", agents and tests running). `Agent run` and `Test result` gain the field "what it used".

## Alternatives considered

- **Sum the processes from `/proc`** — a process scan, which the budget forbids, and it misses short
  processes.
- **A monitor daemon that reads all scopes** — one more process to keep alive; the processes that wait on a
  run already exist and know its end.
- **A shell inside each scope that reads the counters at the end** — exact, but it changes the pid, signals
  and exit status that SPEC-0721 keeps as they are.
- **Ask systemd for the unit's totals** — a subprocess per run, and a successful scope is gone by then.
- **Samples as timeline records** — thousands of rows a day would push real periods out of its size bound.

## Acceptance criteria

- [x] A persona run in a measured cgroup ends with peak memory, cpu seconds, disk read and written and stall
  time in `run.json` and `run.end`, with persona, project, backend and model. A missing kernel file leaves
  only its key out.
- [x] A local gate records the scope's peak memory, cpu seconds, disk and stall in `resources.used`, over
  retries too; `max_rss_mb`, `cpu_s` and the size suggestions are unchanged.
- [x] A gate in a Slurm job keeps SPEC-0514's numbers and adds disk and stall from the same job cgroup; a
  persona run in a Slurm job on a server returns its usage to the coordinator.
- [x] With a real user manager, a local run is read from its own scope, with the limit and with
  `local_memory_max: off`. Without one it runs as before and records no usage. A worker or Slurm job gets no
  metered scope. A SIGKILLed gate or persona run in a scope without a limit ends without an error from the
  meter, names no limit, and leaves no failed unit.
- [x] The runner appends a machine sample with memory, cpu, the three pressures, agents and tests, at 30
  seconds and at 120 under pressure; a run is read at 5 seconds and at 20 under pressure.
- [x] A sample or reading starts no subprocess and lists no process. On the real kernel, the sampler and four
  run meters at their normal intervals take under 0.1 percent of one cpu.
- [x] Samples are merged by age and the file stays under 5 MB.
- [x] A memory kill in a persona run or gate appears in the timeline with the campaign id and the persona or
  gate, including a local agent that was itself killed.
- [x] `nw system timeline` shows the machine summary, the monitor's share and the kills, also in `--json`.
- [x] A failing meter or sample never fails a run, a gate or a tick.
- [x] The map holds the new part and record.
- [ ] (post-merge) On the main machine, over a time with four agents running, the monitor stays under 0.1
  percent of one cpu. Check: add `monitor.share` of `nw system timeline --since <start> --json` to
  `resources.used.monitor_cpu_ms` / 1000 / `duration_s` of each of the four runs (`nw campaign show`,
  `nw campaign export --stdout`); the sum is under 0.001. No data until four agents have run at once.

## Test plan

- **Automated tests:**
  - `tests/test_resource_meter.py` (new, `pytestmark = pytest.mark.fast`), with fake cgroup and `/proc`
    directories: each key and a missing file; stacked disks; the reading intervals and the pressure
    thresholds; the wrapper writing `resources` and its path to `run.json`, `run.end` and `nw campaign runs`;
    a server persona result; local gate and retry merging, with `max_rss_mb`, `cpu_s` and the `gate_stats`
    suggestions unchanged by a larger scope value; a SIGKILLed gate and persona run in a scope without a limit
    (no `infra`, no `resources.limit`, the unit reset); no scope for a gate or persona run on a worker or in a
    Slurm job; the job meter's new keys; the machine sample,
    shares and reboot; thinning and the cap; the kill row, for a self-killed agent too; a raising meter; no
    subprocess and no directory listing of `/proc`. With a real user manager and cgroup v2 (skipped
    elsewhere): a scope read with and without a limit, and the live budget, which starts four scopes, times
    100 real samples and readings with `time.thread_time` and computes the share at the 30 and 5 second
    intervals.
  - `tests/test_system_timeline.py`: the `oom_kill` record, `machine` and `monitor` in the report and the
    command, the sample call with agents and tests.
  - `tests/test_local_memory.py`: the argv of a metered scope without a limit.
  - `tests/test_system_map.py`: the pinned list of records holds `Machine sample`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `tests/test_resource_meter.py` on the laptop so that the real-kernel tests are
  not skipped, and record the measured share under `### Test record`.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-29)

`env -u NW_LOCAL_MEMORY_OFF uv run pytest tests/test_resource_meter.py tests/test_system_timeline.py
tests/test_local_memory.py tests/test_system_map.py`: all pass, the real-kernel tests included (user
manager and cgroup v2 present, not skipped). `python3 tools/test_tiers.py --check`,
`python3 tools/system_map.py` and `python3 tools/spec_lint.py` exit 0. The affected tests were left
to gating.

Measured monitor share with four scopes and the sampler at their normal intervals: 0.038 to 0.068
percent of one cpu (about 2 to 3 ms per four readings, under 1 ms per machine sample). The budget test
reads the pressure files but keeps the normal sampling interval, so it also runs on a loaded machine.

- AC1: `test_resource_meter.py::test_a_run_ends_with_its_usage_in_run_json_run_end_and_campaign_runs`,
  `::test_a_missing_file_leaves_only_its_key_out`,
  `::test_a_job_persona_run_missing_a_file_leaves_only_its_key_out`,
  `::test_a_job_persona_run_with_nothing_to_read_records_none`
- AC2: `::test_a_local_gate_records_the_scope_beside_wait4`, `::test_attempts_add_up_and_keep_the_peak`
- AC3: `::test_the_job_meter_adds_disk_stall_and_kills`,
  `::test_a_job_persona_run_is_read_from_the_job_cgroup`,
  `::test_the_coordinator_keeps_a_server_persona_usage`
- AC4: `::test_real_run_is_read_from_its_own_scope`,
  `::test_real_gate_without_a_limit_is_measured_and_a_kill_leaves_no_failed_unit`,
  `::test_real_sigkilled_run_without_a_limit`, `::test_without_a_user_manager_nothing_is_measured`,
  `::test_what_the_launcher_asks_to_measure`
- AC5: `::test_the_machine_sample_and_its_shares`,
  `::test_under_pressure_the_sample_comes_every_120_seconds`,
  `::test_the_reading_intervals_and_pressure_thresholds`,
  `test_system_timeline.py::test_the_runner_passes_the_persona_runs_in_flight`,
  `test_system_timeline.py::test_the_run_loop_gives_the_sample_its_pool`
- AC6: `::test_no_subprocess_and_no_listing_of_proc`, `::test_real_monitor_stays_within_its_budget`
- AC7: `::test_samples_merge_by_age_and_the_old_go`, `::test_the_file_is_capped_oldest_first`,
  `::test_sampling_merges_and_expires_rows_once_an_hour`
- AC8: `::test_the_kill_row_of_a_run_and_a_gate`, `::test_a_persona_kill_in_the_ledger_is_journalled`,
  `::test_a_kill_that_systemd_only_logged_is_recorded`,
  `::test_a_sigkilled_run_without_a_limit_says_the_machine_ran_out`,
  `test_system_timeline.py::test_a_memory_kill_row_is_a_record_with_the_campaign_and_the_persona`,
  `::test_real_agent_killed_at_its_limit_is_recorded`, `::test_the_logged_oom_kill`
- AC9: `test_system_timeline.py::test_the_sync_samples_the_machine_and_the_report_sums_it`
- AC10: `::test_an_unmeasured_or_failing_meter_run_ends_as_before`,
  `::test_a_failing_reader_never_fails_a_gate`, `::test_unreadable_files_never_fail_the_job_meter`,
  `::test_the_ledger_write_journals_the_kill_and_survives_a_failing_note`,
  `test_system_timeline.py::test_a_failing_machine_sample_is_a_gap_not_a_failed_sync`
- AC11: `test_system_map.py::test_the_repositorys_own_list_of_records`,
  `::test_own_map_loads_and_holds_the_named_parts`

### As shipped

- The machine samples file (rows, thinning, cap, summary) is `agentic/machine_history.py`, part of
  System timeline; `resource_meter.py` only reads counters.
- Kill rows are written by `agentic/oom_notes.py` (Queue) when the ledger appends a `run.end` or
  `gate` event, so every writer of those events is covered.
- The sample intervals are minimums, checked at a tick: with the default 20-second poll a machine
  sample comes about every 40 seconds.
- `span_s` is the time since the previous machine sample; 0 for the first, after a reboot and after a
  gap over 300 seconds. Such rows are left out of `monitor.share`; a merged row holds the sum.
- A local gate also records `monitor_cpu_ms`; a persona run under a limit records `resources.limit`.
- A killed persona agent: on the real kernel `oom_error` sees nothing, because under
  `OOMPolicy=continue` systemd keeps the unit's result clean and the emptied scope is gone. The
  wrapper then reads systemd's journal line for the unit (`local_memory.oom_logged`, `journalctl`,
  up to 2 seconds, only for an agent SIGKILLed outside nw). Where the journal cannot be read, such a
  kill is recorded only if a reading of the scope saw it first.
- `nw campaign runs` adds `peak` and `cpu` columns only when a listed run was measured.
- Three existing assertions changed with the behavior: `limited` with the limit off now adds the
  measuring mark, the timeline's data usage counts four files (the test was renamed), and the pinned
  keys of a `nw campaign runs` row hold `resources`.
- The no-workers golden comparison (`tests/remote_workers_golden.py`) adds the new `project`,
  `backend` and `model` to each `run.end` of the pre-epic fixture, so a change in them still fails,
  and leaves `resources` on `run.end` out, because it depends on the host's systemd user manager.
  The fixture file is unchanged.

```nw-picture
part: History
pictures:
  - type: design change
    title: nw measures runs and its own machine by reading kernel files
    inside: system
    parts:
      - {name: Agent runs, mark: changed, says: Reads what a persona run uses while it runs}
      - {name: Tests, mark: changed, says: Reads what each test run uses}
      - {name: Resource meter, mark: new, says: "Reads kernel counters, less often under pressure", file: resource_meter.py}
      - {name: System timeline, mark: changed, says: Keeps machine samples and memory kills}
      - {name: Queue, mark: changed, says: Records usage with the item and journals memory kills}
    links:
      - [Agent runs, Resource meter, measures with]
      - [Tests, Resource meter, measures with]
      - [System timeline, Resource meter, samples machine with]
      - [Queue, System timeline, updates after ticks]
```

## Rollout / migration

No data moves. The runner picks the meter up with the merged code. A server reports the new values once it is
updated (`nw workers update`); an older one sends none. Older run records have no `resources`.

## Split remainders

- IDEA-2235 — Measuring on worker boxes beyond their jobs — machine samples of each worker box, and usage of gates and persona runs on a worker that runs without Slurm; this spec samples only the runner's machine and measures server work only through its Slurm job. (needs: this)

## Post-merge checks

- AC12 — pending — IDEA-2153-20261228-b915 — add `monitor.share` of `nw system timeline --since <start> --json` to `resources.used.monitor_cpu_ms` / 1000 / `duration_s` of each of the four runs (`nw campaign show`, `nw campaign export --stdout`); the sum is under 0.001. No data until four agents have run at once.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
