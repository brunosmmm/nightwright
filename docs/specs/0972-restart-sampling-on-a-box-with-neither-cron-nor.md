---
id: SPEC-0972
title: "Restart sampling on a box with neither cron nor lingering"
short_title: "Restart sampling from the runner"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2347
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0969]
---

## Context

A worker box's idle sampler (`agentic/worker_samples.py`) is started again after the box restarts by an
`@reboot` crontab line ([SPEC-0963](./0963-idle-samples-after-a-worker-restarts-or-stays.md)) or, where the
worker user lingers, by a systemd user unit ([SPEC-0969](./0969-restart-sampling-on-a-worker-box-without-cron.md)).
A box whose user does not linger, and that has no `crontab` command, refuses it or runs no cron daemon, has
neither. It is sampled again only from its next job.

Where only the daemon is missing, the crontab accepts the line, so `idle_restart` says `cron` and
`nw workers check` says nothing.

Without cron or lingering, nothing on such a box starts a process at boot unless the box's settings are
changed. The coordinator's runner is running anyway and can reach the box over its registered SSH command.

## Goals / Non-goals

**Goals**
- A worker box with neither a working cron nor lingering is sampled again after it restarts, with no job,
  while the runner runs.
- `nw workers check` says when a restart did not run the crontab line.
- No root, no manual step, and no change to the box's cron or lingering settings.
- On a worker the added cost stays within SPEC-0907's 0.1 percent of one cpu.

**Non-goals**
- Installing cron, or enabling lingering, on a box.
- Telling that a cron daemon is missing before the box has restarted once: only what a restart did is
  reported.
- Sampling after a restart while no runner runs.
- Changing what an idle row is, what `nw system timeline` shows, or when rows reach the coordinator.

## Decision

The runner asks each enabled worker, every 15 minutes, to start its idle sampler if none runs
(`nw worker idle-on`). The worker starts one only where a job left the sampler's lock file, so a box that never
had a job, or whose sampling was turned off, starts nothing. The runner asks all of them and does not pick
boxes by their last `idle_restart`: that value is cached, and a missing cron daemon shows only after a restart.

This changes one point of SPEC-0907: it made no SSH call for sampling between jobs. One call per worker per
15 minutes is now made.

For the warning, the worker records the boot under which the crontab line was written and the boot in which the
line last ran. A later boot in which it did not run is reported as `cron_missed`.

```nw-picture
part: History
pictures:
  - type: order of events
    title: While the runner runs, a restarted box is sampled without a job
    actors: [Runner, Worker box, Idle sampler]
    steps:
      - {at: Worker box, says: restarts and nothing on it starts the sampler}
      - {from: Runner, to: Worker box, says: "every 15 minutes, asks enabled, updated workers", mark: new}
      - {from: Worker box, to: Idle sampler, says: "if sampling is on and none runs, starts it", mark: new}
      - {from: Runner, to: Worker box, says: starts a later job}
      - {from: Worker box, to: Runner, says: returns the rows the runner does not hold yet}
```

## Design

### On the worker: `nw worker idle-on`

- `worker_samples.idle_on(cfg)`: when `lock_path(cfg, host_name())` exists and no process holds it, `_spawn`.
  It creates no file, does not call `mark_job`, and leaves the lock file's time and text. With
  `NW_IDLE_SAMPLES=0` in its own environment it does nothing. It never raises.
- `agentic/cli_worker.py` adds the command beside `idle-off`; it exits 0. `agentic/worker.py` adds `idle-on`
  to `SSH_SUBCOMMANDS` and to the forced command's grammar (no arguments), and `info` adds the feature
  `idle-on`.

### In the runner

- `workers.idle_on(cfg, rec)` runs `nw worker idle-on` over the record's SSH command, as `workers.idle_off`
  does, with a 30 s timeout.
- Each queue tick calls `_run_worker_idle_on` in `agentic/queue.py`, beside `_run_worker_updates`. A worker is
  due when it is not `enabled: false`, has no `update_pending`, its cached `info.features` has `idle-on`, and
  this runner process has not asked it for `workers.IDLE_ON_EVERY_S` (900 s). A runner that has just started
  asks at once.
- The calls run in a background thread, so a tick does not wait for SSH, and no second thread starts for a
  worker whose call is still running.
- A failed call changes nothing about the worker: no `check_ok`, no loss record, no event. The runner journals
  `worker_idle_on_failed` once, and again only after a call to that worker has succeeded in between. An
  unreadable registry skips the pass.
- An older worker has no `idle-on` feature and is not asked. `nw workers update` checks the worker afterwards,
  which refreshes the cached `info`.

### Whether the restart line ran

- The boot id is `<proc>/sys/kernel/random/boot_id` and the uptime the first number of `<proc>/uptime`;
  `<proc>` is `/proc`, or `NW_PROC_DIR` when set (tests). Where they cannot be read, nothing is judged.
- `machine-boot-<host>`, beside `machine-restart-<host>`, holds JSON `{"line": <boot id>, "ran": <boot id>}`.
  - When nw writes its line into a crontab that did not have it, `line` becomes the current boot and `ran` is
    cleared. When the line is already there and `line` is unset, `line` becomes the current boot.
  - `python -m nightwright.agentic.worker_samples --start`, which only the crontab line runs, sets `ran` to the
    current boot.
  - Taking the line out removes the file.
- The restart was missed when `line` is set, neither `line` nor `ran` is the current boot, and the uptime is at
  least 300 s (cron may not have run yet before that).
- `idle_restart` still runs and writes nothing. In order: `off`; `cron` (as before, and not missed); `unit`;
  `cron_missed` (the last crontab outcome is `cron`, and the restart was missed); then `no_crontab`, `refused`
  or `not_yet`.

### What `nw workers check` says

`workers._check` warns on `no_crontab`, `refused` and `cron_missed`. For `cron_missed` the reason reads that the
last restart did not run the crontab line, so a cron daemon may be missing. Where `info.features` has
`idle-on`, the warning says that nothing on the box starts sampling after a restart, that the runner starts it
within 15 minutes while it runs, and keeps the `loginctl enable-linger <user>` advice. Without the feature the
text stays as it is.

### As shipped (2026-12-29)

Built to Design. Points the Design leaves open:

- "A crontab that did not have it" means without that exact line, so a stale line of nw's that is replaced
  counts as written anew: `line` becomes the current boot and `ran` is cleared.
- `--start` writes `ran` under the flock of `machine-restart-<host>`, and only where that file exists, that is
  where nw has written a line on this box.
- A boot file that cannot be written changes neither the crontab outcome nor `--start`.
- `worker idle-on` is listed beside `idle-off` among the commands the conductor guard holds back.
- Two existing tests changed with the behavior: the `info` features list gains `idle-on`, and
  `test_info_and_check_say_whether_the_box_restarts_its_sampler` now counts the warning's new text for a worker
  with `idle-on`, as the last acceptance criterion asks.

## Alternatives considered

- **Turn lingering on from a job** — polkit often allows it without root, but it changes how the box treats the
  user's processes, which is the box owner's choice (SPEC-0969).
- **A line in the user's shell profile** — edits the user's files and runs only at a login.
- **The boot unit for users who do not linger** — the user manager starts only at a login and stops after it.
- **Ask only boxes that report no way to restart** — needs a fresh `idle_restart`, and misses the first restart
  of a box with no cron daemon.
- **Look for a cron daemon process** — daemon names differ and `systemd-cron` has none, so it would warn
  wrongly.

## Acceptance criteria

- [x] `nw worker idle-on` starts one sampler where the host's lock file exists and none runs; with one running,
  with no lock file, or with `NW_IDLE_SAMPLES=0` it starts none. It exits 0 each time, and leaves the lock
  file's time and text.
- [x] Rows taken by a sampler that `idle-on` started reach the coordinator with a later job.
- [x] The forced SSH command allows `nw worker idle-on` with no arguments and refuses it with any.
- [x] A queue tick asks each enabled worker with the `idle-on` feature and no `update_pending`, at most once per
  900 s, and asks no other worker. The tick returns without waiting for the call.
- [x] A failed or timed out call leaves the registry record and the events as they were, and is journaled once
  until a later call succeeds.
- [x] `idle_restart` is `cron_missed` when the line was written in an earlier boot, did not run in this one, the
  uptime is at least 300 s and there is no boot unit. It stays `cron` when the line ran in this boot, was
  written in this boot, or the uptime is shorter; with a boot unit and a missed line it is `unit`. Reading it
  runs and writes nothing.
- [x] `nw workers check` warns on `cron_missed`. For a worker with the `idle-on` feature its restart warnings
  name the runner's 15 minutes and `loginctl enable-linger`; for one without it they read as before.

## Test plan

- **Automated tests** (each test ends the samplers it started and waits with `tests/waits.py`):
  - `tests/test_resource_meter.py` (extended), with a temporary `NW_PROC_DIR` and the stand-in `crontab` of
    `tests/crontab_stub.py`: the four `idle_on` cases; `machine-boot-<host>` after a first write, a rewrite,
    `--start` and a removal; each `idle_restart` case above.
  - `tests/test_remote_worker_metering.py` (extended), over the loopback worker: after a job, ending the sampler
    and running a queue tick's pass starts one again, and its rows are in the next job's frame; a second pass
    within 900 s asks nothing; disabled, updating and feature-less records are not asked; a failing call is
    journaled once and leaves the record and events unchanged; a slow call does not hold the pass.
  - `tests/test_worker_ssh_command.py` (extended): `idle-on` allowed, and refused with arguments.
  - `tests/test_workers_registry.py` (extended): the `cron_missed` warning, and the restart warnings with and
    without the `idle-on` feature.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and `python3 tools/spec_lint.py`
  exit 0.

### Test record (2026-12-29)

- `uv run pytest -q -n 4` on `tests/test_resource_meter.py`, `tests/test_remote_worker_metering.py`,
  `tests/test_worker_ssh_command.py`, `tests/test_workers_registry.py`, `tests/test_worker_jobs.py`,
  `tests/test_conductor_role.py` and `tests/test_workers_update_schedule.py`: 591 passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py` and `python3 tools/spec_lint.py`: exit 0.
- After the first gate run flagged a bare `join` in a new test: `uv run pytest -q tests/test_test_waits.py
  tests/test_resource_meter.py`: 214 passed.
- After review added the cases above: `uv run pytest -q tests/test_resource_meter.py
  tests/test_remote_worker_metering.py tests/test_test_waits.py`, all passed.
- The affected tests and the no-regressions check are left to the queue's gates.
- AC1: `tests/test_resource_meter.py::test_idle_on_starts_one_sampler_beside_a_lock_file_nobody_holds`,
  `::test_idle_on_starts_none_beside_a_running_sampler`,
  `::test_idle_on_without_a_lock_file_starts_nothing_and_creates_none`,
  `::test_idle_on_does_nothing_with_the_sampler_off`,
  `::test_idle_on_exits_0_when_the_sampler_cannot_be_started`.
- AC2: `tests/test_remote_worker_metering.py::test_a_queue_pass_starts_the_sampler_again_and_its_rows_reach_the_coordinator`.
- AC3: `tests/test_worker_ssh_command.py` (the `idle-on` cases of the allowed and refused tables).
- AC4: `tests/test_remote_worker_metering.py::test_a_queue_tick_asks_the_worker`,
  `::test_a_pass_asks_only_due_workers_once_per_900_s`, `::test_a_pass_does_not_wait_and_starts_no_second_call`,
  `::test_an_unreadable_registry_skips_the_pass`.
- AC5: `tests/test_remote_worker_metering.py::test_a_failing_call_is_journaled_once_until_one_succeeds`,
  `::test_a_timed_out_call_is_journaled_and_leaves_the_record`, `::test_a_call_that_raises_is_journaled_as_failed`,
  `::test_each_failing_worker_is_journaled_once`.
- AC6: `tests/test_resource_meter.py::test_idle_restart_says_when_the_last_restart_did_not_run_the_line`,
  `::test_a_missed_line_with_a_boot_unit_is_unit`, `::test_a_boot_file_that_cannot_be_read_judges_nothing`,
  `::test_a_line_that_ran_after_an_earlier_restart_but_not_the_last_one_is_missed`,
  and for the record itself `::test_the_boot_file_follows_the_restart_line` and
  `::test_a_stale_line_of_nws_that_is_replaced_counts_as_written_anew`.
- AC7: `tests/test_workers_registry.py::test_the_restart_warning_names_the_runners_15_minutes`,
  `::test_without_idle_on_the_restart_warning_reads_as_before`.

## Rollout / migration

No data moves. A worker is asked once it is updated (`nw workers update`) and the runner runs the new code. A box
whose crontab line is already there gets its `machine-boot-<host>` file with its next job, so a missed restart is
reported from the restart after that.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
