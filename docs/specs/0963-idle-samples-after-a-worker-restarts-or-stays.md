---
id: SPEC-0963
title: "Idle samples after a worker restarts or stays without jobs"
short_title: "Sample a worker after a restart"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2312
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0907]
---

## Context

[SPEC-0907](./0907-samples-of-an-idle-worker-box.md) leaves an idle sampler on a worker box
(`agentic/worker_samples.py`). Only a job starts it. So a box has no samples after it restarts, or after the
sampler ends for 14 days without a job, until its next job.

A worker user need not linger ([SPEC-0890](./0890-measuring-on-worker-boxes-beyond-their-jobs.md)), so no user
unit starts on such a box without a login, and turning lingering on can need root. A user's crontab needs
neither: cron runs its `@reboot` lines when the box starts.

## Goals / Non-goals

**Goals**
- A worker box with cron is sampled again after it restarts, with no job.
- A worker box goes on being sampled however long it has no job.
- No root, no lingering, no manual step on the worker, and a way to end it from the coordinator.
- The budget of SPEC-0907 holds: no subprocess and no process listing per sample.

**Non-goals**
- Samples of other Slurm nodes (IDEA-2313, part of the split of SPEC-0907).
- Changing what an idle row is, or what `nw system timeline` shows.
- Installing cron, or enabling lingering, on a box.

## Decision

A job on a worker puts one `@reboot` line into the worker user's crontab. The line starts the idle sampler
of SPEC-0907. The sampler no longer ends for lack of jobs. `nw workers rm` removes the line and ends the
sampler, and so does `NW_IDLE_SAMPLES=0` at the next job.

This changes two points of SPEC-0907: its 14-day stop, and "nothing to install or enable on a worker", which
now allows this one crontab line. A box without a usable crontab is sampled from a job until its next restart,
and `nw workers check` says so.

```nw-picture
part: History
pictures:
  - type: order of events
    title: A worker box with cron is sampled again after it restarts
    actors: [Worker job, Cron on the box, Idle sampler, Runner]
    steps:
      - {from: Worker job, to: Cron on the box, says: adds its restart line if missing, mark: new}
      - {from: Worker job, to: Idle sampler, says: starts it if none is running}
      - {at: Idle sampler, says: goes on however long no job comes, mark: changed}
      - {at: Cron on the box, says: the box restarts}
      - {from: Cron on the box, to: Idle sampler, says: starts it again, mark: new}
      - {from: Runner, to: Worker job, says: starts a later job}
      - {from: Worker job, to: Runner, says: returns the rows the runner does not hold yet}
```

## Design

All of it lives in `agentic/worker_samples.py` unless another file is named.

### The restart line

`ensure_idle` (called by `worker submit` and `worker gate-job`) makes sure of the line before it starts the
sampler:

```
@reboot cd / && NW_DATA_DIR=<dir> [NW_CONFIG_DIR=<dir>] <python> -m nightwright.agentic.worker_samples --start >/dev/null 2>&1 # nightwright idle samples <data dir>
```

- `<python>` is `sys.executable`. Every path is shell-quoted and `%` is written `\%`. A path with a line break
  gives no line (`refused`).
- The trailing comment names nw's line, so a box has at most one per data directory. A line that differs from
  the wanted one (another interpreter or directory after an update) is replaced.
- It is the first line of the crontab, so no setting of the user's (`SHELL=`, `PATH=`) applies to it. Every
  other line is written back byte for byte.
- `crontab -l` runs with `LC_ALL=C`. Exit 0 gives the text; a failure that says `no crontab for` gives an
  empty one; any other failure, a timeout of 10 seconds included, writes nothing (`refused`). `crontab -`
  writes only when the text differs.
- The read and the write are under a `flock` on `machine-restart-<host>` in the data directory's `agentic/`.
  That file holds the last outcome, `cron` or `refused`. `nw data usage` (`agentic/data_usage.py`) counts it
  with the system timeline.
- The command is `crontab` from `PATH`, or `NW_CRONTAB` when that is set; an empty `NW_CRONTAB`, or no such
  command, means none (`no_crontab`). `tests/conftest.py` sets it empty for every test, so no test reads or
  writes a real crontab.
- A failure here never fails a job or a gate, and the sampler is started as before.

`--start` starts the sampler the way `_spawn` does (detached, own session) when the host's
`machine-sampler-<host>.lock` exists, and exits. The lock still allows one sampler per host.

### No end for lack of jobs

The 14-day stop (`IDLE_KEEP`, the reason `expired`) is removed, on boxes with and without cron. The other
reasons stay: the data directory is gone, the lock file is removed, other code is installed. Rows stay bounded
by SPEC-0890's file rules (90 days, 5 MiB).

### The first row after a restart

`machine_history.box_sample` keeps the kernel's boot id (`/proc/sys/kernel/random/boot_id`) in its state file.
When it differs, the stored counter readings are dropped, so no share is worked out over a restart, however
short it was. An unreadable boot id changes nothing.

### Ending it

- **Turned off.** With `NW_IDLE_SAMPLES=0`, `ensure_idle` starts no sampler, removes nw's crontab line when
  `machine-restart-<host>` exists, and removes the host's lock file, so a running sampler ends at its next
  wake.
- **Removed worker.** A new `nw worker idle-off` removes the line and the host's lock file; the rows stay. It
  takes no arguments and is added to `SSH_SUBCOMMANDS` and `check_ssh_command` (`agentic/worker.py`).
  `nw workers rm NAME` runs it on the worker, with a time limit, before it drops the record. When that fails
  (unreachable, or a worker without the command) the record is still removed and the command exits 0 with a
  warning: the box may go on sampling itself; remove the `nightwright idle samples` line with `crontab -e` and
  the `machine-sampler-*.lock` file in the data directory's `agentic/`.
- A later job from any worker record that reaches the box puts both back.

### Saying whether a box restarts its sampler

`nw worker info --json` gains `idle_restart`, read without running or writing anything: `off`
(`NW_IDLE_SAMPLES=0`), `no_crontab`, `cron` or `refused` (the last outcome), else `not_yet` (no job since the
update). `nw workers check` carries it in `--json` and warns on `no_crontab` and `refused`: after a restart
the box is not sampled until its next job. A worker that does not report it gets no warning.

## Alternatives considered

- **A systemd user unit or timer** — starts without a login only for a lingering user, which a worker user
  need not be.
- **The runner reaches idle workers on a schedule** — an SSH call on a schedule, which SPEC-0907 ruled out,
  and nothing is sampled while the coordinator is down.
- **Remove the line after a long time without jobs** — leaves the same gap, only later.
- **An hourly crontab line as well** — a process start every hour for a sampler that rarely dies on its own.

## Acceptance criteria

- [x] After a submitted job or a `gate-job` on a box with a usable crontab, the crontab has exactly one nw
  line for that data directory, as its first line, and every other line is unchanged; a further job writes
  nothing, and a line that no longer matches is replaced.
- [x] The line's command, run by `/bin/sh` with only the environment cron gives, starts one sampler and exits;
  it starts no second one while one runs. Rows that sampler takes reach the coordinator with a later job.
- [x] A sampler whose last job is more than 14 days ago goes on sampling.
- [x] The first row after a change of boot id has no share worked out from readings taken before it.
- [x] Without a `crontab` command, or when it fails or hangs, the crontab is not written, the sampler is
  started and the job's outcome is as before.
- [x] A job with `NW_IDLE_SAMPLES=0` removes nw's line and a running sampler ends at its next wake; a box that
  never had the line has its crontab left alone.
- [x] `nw workers rm` removes the line on a reachable worker and its sampler ends; for an unreachable one the
  record is removed, the exit code is 0 and the warning names the manual steps.
- [x] `nw worker info --json` and `nw workers check --json` report `idle_restart`, `check` warns on
  `no_crontab` and `refused`, and `info` runs no `crontab` command.
- [x] Every test runs with `NW_CRONTAB` empty unless it names its own stand-in.
- [ ] (post-merge) After the workers are updated and a job has run on one, the box has the restart line. Check:
  `nw workers check <name> --json` reports `idle_restart` `cron` for that worker; `not_yet` means no data.

## Test plan

- **Automated tests:**
  - `tests/test_resource_meter.py` (extended), with a stand-in `crontab` script named by `NW_CRONTAB`: the
    line added first to an empty, a missing and a filled crontab; no second write; a stale line replaced;
    quoting of a path with a space and `%`; `refused` on a failing and on a hanging command and no write; none
    without a command; the off case with and without the record; the loop with a lock file older than 14 days
    goes on (this replaces the test of the 14-day end); a changed boot id drops the readings.
  - `tests/test_remote_worker_metering.py` (extended), over the loopback worker: the line after a submitted
    job and after a `gate-job`; its command run by `/bin/sh` with a minimal environment starts one sampler;
    that sampler's rows in the next job's frame; a failing `crontab` leaves the job's outcome as before;
    `idle-off`, also through the SSH command check; `workers rm` with a reachable and an unreachable worker;
    `idle_restart` in `info` and `check`. Each test ends the samplers it started and waits with
    `tests/waits.py`.
  - `tests/test_federation_channel.py`: its `workers rm` tests still pass and contact no real host.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and `python3 tools/spec_lint.py`
  exit 0.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_resource_meter.py`: 159 passed.
- `uv run pytest -q tests/test_remote_worker_metering.py`: 58 passed.
- `uv run pytest -q tests/test_workers_registry.py tests/test_federation_channel.py tests/test_worker_job_retry.py tests/test_worker_ssh_command.py`: 208 passed.
- `uv run pytest -q tests/test_worker.py tests/test_worker_ssh_command.py tests/test_conductor_role.py`: 223 passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests were left to gating. No manual verification before merge. The post-merge check is pending.

Tests by criterion (`meter` = `tests/test_resource_meter.py`, `loop` = `tests/test_remote_worker_metering.py`):

- AC1: loop::test_a_job_adds_the_restart_line_once_as_the_first_line; meter::test_the_restart_line_is_put_first_and_written_once; meter::test_a_stale_restart_line_is_replaced_and_no_other_line
- AC2: loop::test_the_restart_line_starts_one_sampler_whose_rows_reach_the_coordinator
- AC3: meter::test_the_idle_sampler_goes_on_however_long_no_job_comes (replaces the test of the 14-day end, which this spec removes; the `expired` cases of the loop and `main` tests went with it)
- AC4: meter::test_no_share_is_worked_out_over_a_restart
- AC5: meter::test_a_crontab_that_fails_or_hangs_is_not_written_and_the_sampler_starts; meter::test_without_a_crontab_command_nothing_is_written; loop::test_a_failing_crontab_leaves_the_jobs_outcome_as_before
- AC6: loop::test_a_job_with_the_sampler_off_removes_the_line_and_ends_the_sampler; meter::test_turned_off_on_a_box_without_the_line_leaves_the_crontab_alone
- AC7: loop::test_removing_a_worker_removes_its_line_and_ends_its_sampler; loop::test_a_worker_that_cannot_be_told_is_removed_with_the_manual_steps
- AC8: loop::test_info_and_check_say_whether_the_box_restarts_its_sampler; meter::test_whether_a_box_restarts_its_sampler_is_read_without_running_or_writing; tests/test_workers_registry.py::test_check_warns_when_a_box_will_not_be_sampled_after_a_restart
- AC9: meter::test_no_test_sees_a_real_crontab_unless_it_names_a_stand_in

### As shipped

As designed. Points the Design left open:

- `nw worker idle-off` exits 1 when the crontab or the lock file could not be changed, so `nw workers rm`
  warns. It looks at the crontab also on a box with no `machine-restart-<host>`.
- Taking the line out empties `machine-restart-<host>` and keeps the file, so `idle_restart` then reads
  `not_yet`. A failed removal records `refused`.
- `nw workers check --json` carries `idle_restart` inside each result's `info`.
- `idle-off` is listed with the `nw worker` writes in `agentic/conductor_role.py`.
- The stand-in `crontab` of the tests is `tests/crontab_stub.py`.

## Rollout / migration

No data moves. A worker gets the line with its first job after it is updated (`nw workers update`). From then
on the sampler stays on the box, which other users may see, and comes back after a restart, until the worker is
removed or a job runs with `NW_IDLE_SAMPLES=0`. A sampler of the old code replaces itself with the new one and
so loses its 14-day end too.

Known limits: a box whose cron daemon is not running, or whose home or data directory is not there yet when
cron starts, has the line but no sampler until its next job.

## Split remainders

- IDEA-2335 — Restart sampling on a worker box without cron — samples after a restart of a box that has no `crontab` command, refuses it or runs no cron daemon; such a box is sampled again from its next job. (needs: this)

## Post-merge checks

- AC10 — pending — IDEA-2312-20261229-77c8 — `nw workers check <name> --json` reports `idle_restart` `cron` for that worker; `not_yet` means no data.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
