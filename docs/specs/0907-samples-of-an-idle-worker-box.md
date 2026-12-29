---
id: SPEC-0907
title: "Samples of an idle worker box"
short_title: "Sample idle worker boxes"
status: accepted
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

- [ ] After a submitted job or a `gate-job` has ended and its SSH session is over, one idle sampler runs on
  that host; further jobs start no second one.
- [ ] While no job runs it appends a row about every 120 seconds with memory, cpu, the three pressures,
  `agents` 0, `tests` 0 and a `span_s` above 0 from the second row on; with a job running there is still one
  row per interval.
- [ ] A row carries `idle: true` only when its whole interval had no nw job on that host: not one taken while a
  `gate-job` is in checkout or waits for a slot, not the first after a job ends, not one whose interval held a
  job between two samples; a merged row carries it only when all its rows do.
- [ ] It exits after 14 days without a job and when its data directory is gone, and after its installed code
  changes it goes on as a new process of that code.
- [ ] `NW_IDLE_SAMPLES=0` starts none, and a sampler that cannot start or sample leaves the job's outcome as
  before.
- [ ] A later job's `done` frame carries the rows taken while no job ran, and the coordinator keeps each once;
  after a frame that was not delivered, the next one carries those rows again.
- [ ] Under Slurm, a job whose work runs on another host also returns the rows of the host that was reached.
- [ ] A header without a usable `machine_after` gives the frame SPEC-0890 gives, and two headers that differ
  only in `machine_after` are the same job.
- [ ] `nw system timeline` shows each worker's idle summary, also in `--json`, computed only over rows whose
  whole interval had no nw job on that host.
- [ ] A sample of the idle sampler starts no subprocess and lists no process, and on the real kernel it takes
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

## Rollout / migration

No data moves. A worker starts its idle sampler with the first job after it is updated
(`nw workers update`). The process stays on the box, which other users may see, for up to 14 days after its
last job; `NW_IDLE_SAMPLES=0` turns it off.

## Split remainders

- Idle samples after a worker restarts or stays without jobs — samples of a worker box between its restart, or the end of 14 days without a job, and its next job; this needs something on the box that starts without a job. (needs: this)
- Idle samples of other Slurm nodes — samples, while no nw job runs on them, of Slurm compute nodes other than the host nw reaches over SSH. (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
