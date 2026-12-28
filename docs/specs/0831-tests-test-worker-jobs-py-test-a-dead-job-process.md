---
id: SPEC-0831
title: A worker job records each gate's process group as the gate starts
short_title: "Lost jobs no longer orphan new gates"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-683
parent: none
kind: feature
---

## Context

`tests/test_worker_jobs.py::test_a_dead_job_process_is_lost_and_attach_exits_4` fails under the
queue gate and passes standalone. `nw worker cancel` of the lost job exits 0, but the gate's
`sleep 600` stays alive. Gate runs leave orphaned `sh -c sleep 600 &` process groups (parent pid 1,
own session leader). It was seen on SPEC-0341 gates 005 and 006.

This is a real gap in the worker's kill path, not a difference of the gate environment:

- A gate runs in a session of its own (`run_gate` in `src/nightwright/agentic/gates.py`).
- The job process learns of it only in its `_watch` thread
  (`src/nightwright/agentic/worker_job.py`), which every `WATCH_TICK_S` (0.25 s) copies the pids in
  `gates._LIVE` to `proc.json` `gates`.
- `reap`, the kill path of a lost job, signals only the job process's own group and the groups in
  `proc.json` `gates`.
- A job process that dies between a gate's start and the next tick therefore leaves a group that no
  reader of `proc.json` knows about. Cancel does not signal it, and the checks that look for
  leftover groups (`_job_groups_alive` in `worker.py`, `worker_capacity.py`) do not see it.

The test kills the job process as soon as the gate has written its pid file and `attach` has shown
`started`. Under gate load this can fall inside one tick; standalone it usually does not. Checked on
2026-12-28 in a scratch copy with `WATCH_TICK_S = 30`: the test failed at the same assertion
(`assert until(lambda: not _alive(sleep_pid))`) and left the same `sh -c sleep 600` group behind.

## Goals / Non-goals

**Goals**
- The job process writes a gate's process group to `proc.json` as soon as the gate is spawned, in
  the thread that spawned it, not on a timer.
- The failing test no longer depends on timing, and a failing run of it leaves no `sleep 600`
  behind.

**Non-goals**
- Closing the instant between the spawn call returning and `proc.json` being written. Holding the
  gate back until it is recorded would change how every gate is started.
- Finding process groups that `proc.json` does not name, for example by scanning `/proc`.
- Gate jobs run on their own stream (`nw worker run`), which keep no `proc.json`, and persona runs,
  which are not gates.
- A descendant that left the gate's group (the known limit of SPEC-0392).
- Changing the watch tick, the kill graces, or how `cancel` and `reap` signal.

## Decision

The gate runner calls a spawn hook right after it starts a gate process, before it waits on it. The
worker's job process sets that hook to add the gate's group to `proc.json`. The `_watch` thread no
longer records gate groups; it keeps its cancel and lease checks. The failing test waits for the
record before it kills the job process.

```nw-picture
part: Tests
picture: none
```

## Design

### `gates.py`: the spawn hook

- A module-level hook, `None` by default, with a setter (`set_spawn_hook(fn)`, `fn(pid: int)`).
- `run_gate` calls it once for each process it spawns (so once per retry attempt), in the calling
  thread, after the process is registered in `_LIVE`, outside `_LOCK`, and before
  `_wait_deadline`. It is inside the `try` whose `finally` removes the process from `_LIVE`.
- An exception from the hook never fails or stops the gate: it is caught, and a line naming it goes
  to stderr.
- `reset()` leaves the hook as it is: it clears the state of a run, and the hook belongs to the
  process that set it.

### `worker_job.py`: recording

- `run_job` sets the hook before any gate can start and clears it (`set_spawn_hook(None)`) when the
  job ends, also on an error.
- The hook does what `_watch` did for a new pid: reads `runproc.start_ticks(pid)`, keeps
  `{"pid", "pgid": pid, "start_ticks"}`, sets `proc["gates"]` to the entries that have start ticks
  and rewrites `proc.json` with `_write_atomic`. An `OSError` of the write is ignored, as before;
  the next gate's write holds the earlier entries too.
- Gates of one parallel group spawn from several threads, so the update and the write are under a
  lock of the job's own.
- The gate has not been waited on when the hook runs, so even a gate that has already exited still
  has start ticks and is recorded. A background child it left in its group is then known too.
- `_watch` loses its recording block and no longer reads `gates._LIVE` or writes `proc.json`.

`proc.json` keeps its shape, so `reap`, `_job_groups_alive` and `worker_capacity` need no change.

### The test

In `test_a_dead_job_process_is_lost_and_attach_exits_4`, before the `SIGKILL` of the job process,
wait (`tests/waits.py` `until`) until `proc.json` `gates` holds an entry whose `pgid` is
`os.getpgid(sleep_pid)`. Put the rest of the test in `try` / `finally`; the `finally` sends
`SIGKILL` to that group when the sleeper is still alive.

## Alternatives considered

- **Only make the test wait** — the gap stays: a job process that is killed just after a gate starts
  leaves that gate running on the worker.
- **A shorter watch tick** — narrows the gap without closing it and wakes the job process more often.
- **`reap` scans `/proc` for processes marked with the job** — more code and a wider set of signalled
  processes, for a window the hook already reduces to the time of one file write.

## Acceptance criteria

- [x] A submitted job whose gate ends at once (`true`) has that gate's entry, with `pid`, `pgid` and
      `start_ticks`, in `proc.json` `gates`.
- [x] A submitted job with two such gates in one parallel group has both entries in `proc.json`
      `gates`.
- [x] With a spawn hook that raises, `gates.run_gate` still runs the gate and returns `ok`, and the
      hook was called once with the gate's pid.
- [x] `test_a_dead_job_process_is_lost_and_attach_exits_4` waits for the gate's group in
      `proc.json` before it kills the job process, and passes: after `nw worker cancel` the sleeper
      is gone.
- [x] `_watch` neither reads `gates._LIVE` nor writes `proc.json`.

## Test plan

- **Automated tests**, all in `tests/test_worker_jobs.py` (it already has its one tier marker,
  `remote`; no second tier is added):
  - a new test that submits a job with one `true` gate, waits for its result and asserts the one
    `proc.json` `gates` entry. A gate this short is over well before a 0.25 s tick, so the test
    covers recording at spawn;
  - a new test of the same kind with two gates in one parallel group, asserting both entries;
  - a new test that sets a raising spawn hook, calls `gates.run_gate` in-process, asserts `ok` and
    one call, and clears the hook in a `finally`;
  - the changed `test_a_dead_job_process_is_lost_and_attach_exits_4`.
  - Run: `uv run pytest -q tests/test_worker_jobs.py`.
- **Manual verification:** none.
- **Regression guard:** the other cancel, lost-job and reap tests of `tests/test_worker_jobs.py`,
  and the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_worker_jobs.py`: 101 passed.
- `tests/test_slurm_lease.py`, `tests/test_worker_executor_seam.py` (their `_watch` calls drop the
  `proc` argument it no longer takes; no assertion changed), `tests/test_rich_output_guard.py` (one
  allowlist entry for the hook's stderr line) and `tests/test_test_waits.py`: passed.
- With the hook call removed from `run_gate`, the two recording tests, the raising-hook test and the
  dead-job test fail; restored afterwards.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests were left to gating.

All in `tests/test_worker_jobs.py`:

- AC1: `test_a_gate_that_ends_at_once_is_recorded_in_proc_json`
- AC2: `test_both_gates_of_a_parallel_group_are_recorded`
- AC3: `test_a_raising_spawn_hook_never_fails_the_gate`
- AC4: `test_a_dead_job_process_is_lost_and_attach_exits_4`
- AC5: `test_the_watch_thread_never_records_gate_groups`
- Edge cases: `test_the_job_process_clears_its_spawn_hook`,
  `test_a_failed_proc_json_write_is_made_good_by_the_next_gate`,
  `test_gates_spawning_together_write_proc_json_one_at_a_time`

## Clock Log

## Rollout / migration

No data moves and `proc.json` keeps its shape. A remote worker has the fix once it runs a build that
contains it (`nw workers update`). Groups already orphaned on a machine are not cleaned up by this
change.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
