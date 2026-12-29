---
id: SPEC-0964
title: "Idle samples of other Slurm nodes"
short_title: "Sample idle Slurm nodes"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2313
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0907]
---

## Context

[SPEC-0907](./0907-samples-of-an-idle-worker-box.md) leaves one idle sampler on the host nw reaches over SSH.
It reads that host's kernel counters only. On a Slurm worker the jobs run on compute nodes. `worker run-job`
samples a node while an nw job runs on it, and at other times nothing is known about the node, so load from
other users of the cluster is not seen.

nw cannot keep a process of its own on an idle node: Slurm ends a job's processes with the job. Slurm itself
knows each node's load, free memory and handed-out CPUs, and answers for all nodes in one `sinfo` call on the
reached host.

## Goals / Non-goals

**Goals**
- The timeline shows how loaded each Slurm compute node was while no nw job ran on it.
- Nothing runs on the nodes, no job is submitted for this, and no SSH call is added.
- The monitor stays under 0.1 percent of one cpu.

**Non-goals**
- Kernel readings of an idle node (CPU busy share, pressure stalls, available memory). Only something running
  on the node can read them.
- Nodes that `sinfo` does not show to the worker's user.
- Naming which other user or job made the load.
- Recommending slot counts or other settings (IDEA-2154).
- A dashboard page.

## Decision

Under the `slurm` executor the idle sampler of SPEC-0907 also asks Slurm, every 600 seconds, for all nodes with
one `sinfo` call. It keeps a row for each other node on which no nw job ran since the time it asked before. A
later job brings those rows to the coordinator, and `nw system timeline` shows them per node.

This starts one subprocess per node sample, which SPEC-0907 avoids for the box itself. There is no other source
for a node's figures, the epic already takes Slurm's own numbers for server runs, one call covers every node,
and at 600 seconds the cost stays far under the budget.

```nw-picture
part: History
pictures:
  - type: order of events
    title: Under Slurm, a later job brings figures of nodes with no nw job
    actors: [Idle sampler, Slurm, Worker job, Runner]
    steps:
      - {from: Idle sampler, to: Slurm, says: "asks for all nodes, every 10 minutes", mark: new}
      - {at: Idle sampler, says: keeps nodes that had no nw job since it last asked, mark: new}
      - {from: Runner, to: Worker job, says: starts a later job}
      - {from: Worker job, to: Runner, says: returns node rows the runner does not hold, mark: new}
```

## Design

### Asking Slurm

`agentic/worker_samples.py`'s idle sampler (`_Idle.wake`) calls a new `machine_history.node_sample` on each
wake when the configured executor is `slurm`. Under `local` it makes no call.

- **When.** A state file `slurm-nodes-state.json` in the data directory's `agentic/`, held under a
  non-blocking `flock`, keeps `asked_at`. A call is due when there is none or it is 600 seconds old. A failed
  call sets it too, so a Slurm controller that is down is not asked on every wake. One state file per data
  directory gives one call per interval however many reached hosts share the directory.
- **Call.** `executor_slurm._run` with `agentic.slurm`'s settings and timeout:
  `sinfo -N -h -o "%N|%n|%T|%O|%c|%C|%e|%m"` (node name, node host name, state, CPU load, CPUs,
  allocated/idle/other/total CPUs, free MB, total MB). A node listed once per partition is taken once.
- **Left out.** The sampler's own host; a state that ends in `*`, `~`, `#` or `%` or starts with `down`,
  `unknown` or `future` (its figures are old or absent); a line whose load is not a number; and a node on which
  an nw job ran since the previous `asked_at`.
- **Which nodes had a job.** A job's sampler already touches `machine-job-<host>` on the node, at its start,
  every 5 seconds and at its stop (SPEC-0907), in the data directory the nodes share with the reached host. A
  mark for the node name or node host name, either of them also followed by `.` and a domain, that is not older
  than the previous `asked_at` leaves the node out. With no previous `asked_at`, or one ahead of the clock, no
  row is written. The 600 second margin also covers the delay with which Slurm updates a node's load after a
  job ends.
- A node's row reads other nw data directories' jobs as load like any other user's.

A row is `{schema: "nw.slurm_node.v1", at, node, state, load, cpus, alloc_cpus, mem_free_mb, mem_mb, n,
cost_ms}` in `agentic/slurm-nodes.jsonl`. `mem_free_mb` is Slurm's free memory, which counts page cache as
used; it is not the kernel's available memory, and `load` is a load average, not a busy share. Node rows are
therefore kept apart from the machine samples. All rows of one call have the same `at`. `cost_ms` is the CPU
time of the whole call, the `sinfo` child included, on the first row of the call and 0 on the others.

Rows older than 24 hours are merged into one per node and hour: the mean load with its maximum under
`peak.load`, the most allocated CPUs, the lowest free memory, the summed `n` and `cost_ms`, the last state.
The 90 days and 5 MB cap of the machine samples apply, so a large cluster keeps a shorter history.

A missing `sinfo`, a timeout, a non-zero exit or unreadable output adds no row and never ends the sampler or
fails a job. `NW_IDLE_SAMPLES=0` starts no sampler and so no call.

### Getting the rows back

- `machine_history.held(cfg, worker)` adds the entry `"slurm:nodes"`, the newest `at` held in the
  coordinator's node file, when that file has rows; it then names at most 63 hosts, so `machine_after` stays
  within its 64 entries. A host name cannot contain `:`. `payload.machine_after` is already outside the job
  header's digest, and a worker that is not updated reads the entry as a host it does not have.
- With a usable `machine_after`, the `done` frame gains `slurm_nodes`: the worker's node rows newer than the
  named time (all of them when it names none), oldest first, whole samples (rows of one `at`) up to 5000 rows
  and at least one sample. What does not fit comes with the next job. Without it the frame has no
  `slurm_nodes`.
- `remote_gates` and `remote_personas` store them with a new `machine_history.keep_node_rows`, beside
  `keep_rows`, in `agentic/slurm-nodes-<worker>.jsonl`, each once by `node` and `at`, under the timeline lock.
  A persona job's `done` frame carries them as it carries `machine`.
- A coordinator that does not know `slurm_nodes` ignores it.

As with SPEC-0907, rows arrive only with a later job.

### In the timeline

Each entry of the report's `workers` gains `nodes`: `null` without node rows in the window, else
`{<node>: {rows, cpus, load: {mean, peak}, alloc_cpus, mem_free_mb}}`, with the most allocated CPUs and the
lowest free memory. A worker with node rows and no machine rows has an entry with `rows` 0. The node rows'
`cost_ms` is added to the worker's `monitor.cpu_s`; `span_s` is unchanged. `nw system timeline` adds one line
per worker with node rows: the number of nodes, the highest load per CPU and the lowest free memory. `--json`
carries `nodes`. `data_usage.py` counts the new files.

### Map changes

- `_records.yaml`, `Machine sample`: where becomes "machine and Slurm node samples files"; fields gain
  "for a Slurm node: load, CPUs and free memory". The list is at its 24 records, and this is the same kind of
  record about another machine.

### As shipped

Built to the Design, with these points that it did not settle:

- A merged node row also carries `until`, the time of its last sample. A row's time in the exchange is
  `until` for a merged row, else `at`: `"slurm:nodes"` in `held` is the newest such time, and the worker
  selects, orders and groups the frame's node rows by it. So a merged row that holds any sample newer than
  the named time is sent, and the cut falls between those times.
- The coordinator holds a node's hour only up to the newest such time. A later unmerged row of that hour is
  added. A merged row from the worker that reaches later takes the place of the held rows lying within its
  `at` and `until`, so an hour the worker merged after a part of it was sent counts each sample once; a
  merged row that reaches no later is skipped.
- An `asked_at` ahead of the clock makes a call due at once. That call writes no row and sets `asked_at` anew.
- `nw system timeline` prints the node line of a worker before its machine line, and no machine line for a
  worker with node rows only.
- A `done` frame has no `slurm_nodes` key when there is no row to send.

## Alternatives considered

- **A small Slurm job per node that samples it** — takes a CPU allocation that other users could have, shows in
  the queue and changes the load it measures.
- **SSH from the reached host to each node** — many sites refuse it without a job, and each sample would cost a
  connection per node.
- **Leaving a detached process behind a job** — Slurm ends a job's processes, and escaping that is against how
  a cluster is meant to be used.
- **Asking from the runner** — an extra SSH call on a schedule, which SPEC-0907 ruled out.
- **`scontrol show node --json`** — a much larger answer for the same figures.
- **Asking every 120 seconds** — five times the load on the Slurm controller for figures it updates slowly.

## Acceptance criteria

- [x] Under the `slurm` executor the idle sampler calls `sinfo` once per 600 seconds per data directory, also
  after a failed call, and under `local` never.
- [x] It writes one row per listed node with load, CPUs, allocated CPUs, free and total memory and state, once
  for a node in several partitions, with one `at` for the call.
- [x] It writes no row for its own host, for a node in a left-out state or without a numeric load, for a node
  on which an nw job ran since the previous call (by node name or node host name, with or without a domain),
  or on a call with no earlier one to compare with.
- [x] A failing, slow or unreadable `sinfo` adds no row, does not end the sampler and leaves jobs as before.
- [x] A later job's `done` frame carries the node rows the coordinator does not hold, the coordinator keeps
  each once, rows beyond the 5000 of one frame come with the next job, and an undelivered frame is made up.
- [x] Two headers that differ only in the held node time are the same job, and `machine_after` never has more
  than 64 entries.
- [x] Node rows older than 24 hours are merged per node and hour, and the node file keeps within the size and
  age limits of the machine samples.
- [x] `nw system timeline` shows each worker's nodes, also in `--json`, keeps them out of the machine and idle
  summaries, and counts their cost in the worker's monitor.
- [x] With an answer of 64 nodes, nw's own CPU time of a due node sample is under 0.1 percent of the
  600 second interval.
- [ ] (post-merge) On a real Slurm worker, a later job brings back rows of other nodes, with the monitor within
  budget. Check: after the workers are updated and a second job started at least twenty minutes after the first
  one ended, `nw system timeline --since <update time> --json` has at least one node under
  `workers.<name>.nodes` and `workers.<name>.monitor.share` under 0.001; until then, or with no other node in
  the cluster, there is no data.

## Test plan

- **Automated tests:**
  - `tests/test_resource_meter.py` (extended), with a given clock and a stubbed `sinfo` answer: the interval,
    the failed call and the two executors; the parsed row and the duplicate partition line; each reason to
    leave a node out, the job mark by node name, host name and domain form included; the failures; the merge
    and the cap; the 64-node CPU time, measured with `time.thread_time`; the `"slurm:nodes"` entry of `held`
    and its 64-entry bound.
  - `tests/test_remote_worker_metering.py` (extended), over the loopback worker with the fake Slurm of
    `tests/slurm_fake.py` (extended so that a test can set the nodes `sinfo -N -o` lists, its present answer
    staying the default): node rows in a later gate job's and persona job's frame and in the coordinator's file
    once; the 5000-row cut on a sample boundary and the rest with the next job; an undelivered frame made up;
    the equal digest; no `slurm_nodes` without `machine_after`. Each test ends the samplers it started and
    waits with `tests/waits.py`.
  - `tests/test_system_timeline.py` (extended): `nodes` in the report and the command, `null` without rows, a
    worker with node rows only, the machine and idle summaries unchanged, the monitor's CPU time.
  - `tests/test_system_map.py`: the pinned record list names the new field of a machine sample.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the real `sinfo` is covered by the post-merge check.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and `python3 tools/spec_lint.py`
  exit 0.

### Test record (2026-12-29)

Run on this computer, all passing:

- `uv run pytest -q tests/test_resource_meter.py tests/test_system_timeline.py tests/test_system_map.py
  tests/test_data_usage.py tests/test_dashboard_system_doc.py` (506 tests; then `tests/test_resource_meter.py`
  again after two more tests, 201).
- `uv run pytest -q tests/test_remote_worker_metering.py -k "node or machine_after or gate_job"` (19).
- Last, on the final code: `tests/test_resource_meter.py`, `tests/test_remote_worker_metering.py`,
  `tests/test_system_timeline.py` and `tests/test_system_map.py` in whole (531).
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py`, `python3 tools/spec_lint.py`.

The rest of the affected tests were left to gating. No real Slurm was used; that is the post-merge check.

After the first gate run (a bare `thread.join` in the new loopback fixture, now `waits.join`):

- `uv run pytest -q tests/test_test_waits.py tests/test_remote_worker_metering.py` (58).
- The `tree_guard` tests, named by their files (488).

After the review (merged node rows in the exchange, the `sinfo` child in `cost_ms`):

- `uv run pytest -q tests/test_resource_meter.py tests/test_system_timeline.py` and
  `uv run pytest -q tests/test_remote_worker_metering.py`.

Tests by criterion:

- AC1: `tests/test_resource_meter.py::test_sinfo_is_asked_once_per_600_seconds_and_data_directory`,
  `tests/test_resource_meter.py::test_a_failed_call_also_counts_for_the_interval`, `tests/test_resource_meter.py::test_the_idle_sampler_asks_slurm_only_under_slurm`
- AC2: `tests/test_resource_meter.py::test_a_node_row_holds_what_sinfo_says_once_per_node`
- AC3: `tests/test_resource_meter.py::test_the_samplers_own_host_is_left_out`, `tests/test_resource_meter.py::test_a_node_whose_figures_are_old_is_left_out`,
  `tests/test_resource_meter.py::test_a_node_without_a_numeric_load_is_left_out`,
  `tests/test_resource_meter.py::test_a_node_with_a_job_since_the_last_asking_is_left_out`, `tests/test_resource_meter.py::test_a_clock_set_back_writes_no_node_row_once`
- AC4: `tests/test_resource_meter.py::test_a_sinfo_that_fails_or_cannot_be_read_adds_no_row`,
  `tests/test_resource_meter.py::test_a_missing_slow_or_broken_sinfo_ends_nothing`,
  `tests/test_remote_worker_metering.py::test_node_rows_come_back_with_a_later_gate_job_and_are_kept_once`
- AC5: `tests/test_remote_worker_metering.py::test_node_rows_come_back_with_a_later_gate_job_and_are_kept_once`,
  `tests/test_remote_worker_metering.py::test_node_rows_come_back_with_a_persona_job`,
  `tests/test_remote_worker_metering.py::test_node_rows_over_one_frames_limit_come_with_the_next_job`,
  `tests/test_resource_meter.py::test_the_frames_node_rows_are_those_not_held_in_whole_samples`,
  `tests/test_resource_meter.py::test_an_hour_the_worker_merged_after_a_part_was_sent_arrives_whole`,
  `tests/test_resource_meter.py::test_a_merged_row_replaces_only_the_held_rows_it_covers`,
  `tests/test_resource_meter.py::test_merged_rows_over_one_frames_limit_all_arrive`
- AC6: `tests/test_remote_worker_metering.py::test_headers_that_differ_only_in_the_held_node_time_are_the_same_job`,
  `tests/test_resource_meter.py::test_held_names_the_newest_node_row_within_64_entries`
- AC7: `tests/test_resource_meter.py::test_old_node_rows_merge_per_node_and_hour`, `tests/test_resource_meter.py::test_node_rows_are_thinned_hourly`,
  `tests/test_resource_meter.py::test_the_node_file_stays_under_its_cap`
- AC8: `tests/test_system_timeline.py::test_a_workers_slurm_nodes_are_summed_apart_from_its_machine`,
  `tests/test_resource_meter.py::test_a_node_rows_cost_includes_the_sinfo_childs_cpu_time`
- AC9: `tests/test_resource_meter.py::test_a_due_sample_of_64_nodes_is_within_its_budget`

## Rollout / migration

No data moves. A Slurm worker starts asking with the first job after it is updated (`nw workers update`), when
its idle sampler replaces itself with the new code. `NW_IDLE_SAMPLES=0` turns it off with the idle sampler.

## Split remainders

- IDEA-2312 — Idle samples after a worker restarts or stays without jobs — node samples also stop while no idle sampler runs on the reached host, after its restart or 14 days without a job. (needs: none)

## Post-merge checks

- AC10 — pending — IDEA-2313-20261229-41bd — after the workers are updated and a second job started at least twenty minutes after the first one ended, `nw system timeline --since <update time> --json` has at least one node under `workers.<name>.nodes` and `workers.<name>.monitor.share` under 0.001; until then, or with no other node in the cluster, there is no data.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
