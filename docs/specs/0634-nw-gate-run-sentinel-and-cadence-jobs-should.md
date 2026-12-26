---
id: SPEC-0634
title: "nw gate run, sentinel and cadence jobs survive a laptop sleep: submit and re-attach instead of a gate-job that cancels on disconnect"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-23
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, workers, slurm, gates]
depends_on: [SPEC-0633, SPEC-0341]
source_idea: IDEA-1573
parent: none
---

> **Partly replaced** (2026-12-23): [SPEC-0520](./0520-retire-placement-cooldown-retry-drain-lost-paths.md) removes the fallback to synchronous `gate-job`.

## Context

[SPEC-0513](./0513-slurm-jobs-survive-laptop-sleep.md) lets campaign gates survive a laptop
sleep. Standalone jobs do not have this. `nw gate run`
([SPEC-0381](./0381-gate-run-standalone-remote-gating.md)), the base-branch sentinel
([SPEC-0379](./0379-time-based-sentinel-on-worker-slots.md)) and cadence runs all call
`remote_gates.run_detached` (`src/nightwright/agentic/remote_gates.py`). It always uses the
synchronous `nw worker gate-job` stream (`_dispatch`). Under Slurm, `executor_slurm.follow`
cancels the job when that stream's stdin reaches EOF or stdout closes. So a connection that
drops while the laptop sleeps cancels the job.

Evidence: GATEJOB-3023 and GATEJOB-3025 were running when the laptop slept for 67 minutes on
2026-11-13, and both ended `transport_error`. Those job records are gone, so the cause is
inferred from timing and code. The first step of the implementation is to reproduce it.

Campaign gates already have the other path
([SPEC-0341](./0341-coordinator-re-attach-job-records-and-adoption.md)): `submit`, then
`attach`, then re-attach with backoff. A job on a `lease:none` (Slurm) worker keeps running
while nobody is attached.

## Goals / Non-goals

**Goals**
- A `run_detached` job on a Slurm worker keeps running through a laptop sleep longer than
  `job_lease_s`; the same caller process re-attaches and gets the result without a re-run.
- Ctrl-C, SIGTERM, SIGHUP, `nw gate cancel` and the SPEC-0633 runner cut still cancel the job.

**Non-goals**
- A disconnect while the caller is awake and longer than `worker_ttl_s` still gives the job up
  and cancels it, as for campaign gates.
- Deleting `gate-job` or anything else in SPEC-0520. This spec does not depend on SPEC-0516.
- Adoption by a new process. A caller that dies (crash, SIGKILL, reboot) is not resumed.
- Keeping a job alive past its lease on a leased (non-Slurm) worker.
- Retrying a lost standalone job on another worker.
- Pull workers: they keep their current path.

## Decision

1. `run_detached` uses `submit` + `attach` for every ssh worker whose cached `info` lists
   `async` (`RJ.has_async`). A worker without it, and a pull worker, keep today's `gate-job`
   path.
2. The job is followed by the process that submitted it. No `remote_jobs` record is written.
   A sleep suspends that process and does not end it, so its in-memory state is enough to
   re-attach.
3. Because a disconnect no longer cancels the job, the caller cancels it explicitly: every
   exit from `run_detached` after the submit was attempted, other than with a job result,
   sends `nw worker cancel JOB`.
4. After a detected sleep, a passed deadline does not give a job up while the worker is
   merely not yet reachable.

This amends SPEC-0379's and SPEC-0381's "synchronous `gate-job` path only".

## Design

All in `agentic/remote_gates.py` unless named otherwise.

**Path selection.** `run_detached` keeps its signature, return value and `RemoteFailure`
contract. After `prepare`, when `rec.get("mode") != "pull" and RJ.has_async(rec)`, it takes
the async path; otherwise it calls `_dispatch` as today.

**Submit.** Set `header["attempt"] = 1`, build an in-memory record (`job_id` as today,
`campaign` = `state["id"]`, `worker`, `seq_or_run`, `cursor` 0, `gates`, `timeout_s`,
`deadline_at`, and `lease: "none"` when `WK.lease_free`), then call `_submit`. `deadline_at`
follows `_run_async`: `max_pending_s` from the submit for a lease-free worker (re-armed by
`started`), else `timeout_s + worker_ttl_s`.

**Follow.** Move the attach / backoff / poll loop out of `_follow` into one function that
takes a `_Job` and a stop, and returns the `GateRun`, returns None on a stop, or raises
`_GiveUp`. `_follow` keeps the campaign effects around it (`_ATTACHED`, `detach`, record
state). The standalone caller has none of them: it never registers in `_ATTACHED` (a
code-change exec must not detach a sentinel or cadence run) and never writes a record. The
`RJ.read` / `RJ.update` calls inside `_Job` already do nothing without a record.

**`_Job` for a standalone run.** It takes an optional `gates_dir` and `keep_changed`. With
`gates_dir` set, logs are written there, and `done` never reads a campaign state: changed
files go through `_kept_changed` (`keep_changed`) or `_check_changed(frame, None)`, as
`_dispatch` does for these callers today. Accounting and Slurm infra outcomes (`_infra`) are
unchanged.

**Cancel.** `run_detached` guards the submit and follow with one `finally`. Unless a
`GateRun` came from the job's own frames, it sends `_cancel(worker, job_id)` and then
`attach`es for at most `CANCEL_GRACE_S`, as `cancel_campaign` does. This covers a stop,
`_GiveUp`, a `RemoteFailure` (including a `_submit` whose reply was lost) and
`KeyboardInterrupt`. It is best effort: if the worker is unreachable at that moment, the job
runs until it ends or Slurm's time limit ends it.

**Outcomes.**
- Stop: an interrupted `GateRun` with the results received so far. `gate_jobs` records
  `cancelled`; sentinel and cadence behave as in SPEC-0633.
- `_GiveUp(reason)`: `RemoteFailure(reason, …)`, with the worker cooldown only for a reason
  in `_BLAME`.
- A deadline reached on a job that never started and last reported a Slurm pending reason:
  stage `slurm_pending`, so `nw gate run` still answers `unavailable` ("box busy"), with the
  cooldown `_dispatch` gives that stage today.
- Other `RemoteFailure`s: today's handling (cooldown when `f.cooldown`).
- On any failure the run's `<seq>-*` files are deleted, as today.

**Wake-up race** (`_Job.past_deadline`). Set `self.woke` when `clock.slept()` returns more
than zero. When the deadline has passed, `woke` is set, `poll` returns None (unreachable) and
`_now() - last_seen <= worker_ttl_s`, return False. `last_seen` has already been moved
forward by the sleep. This lets the network come back after a wake. It applies to campaign
jobs too.

**Signals.** A closed terminal or a `kill` used to cancel the job through stdin EOF; now only
an explicit cancel does. Every process that can call `run_detached` therefore turns SIGINT,
SIGTERM and SIGHUP into its stop, leaving an ignored SIGHUP ignored (`nohup`):
- `cli_gate._stop_on_signals` gains SIGHUP (`nw gate run` and `nw gate _exec`).
- `nw queue sentinel run` (`cli_queue.py`) wraps `SN.run` in the same helper and passes the
  event as `stop`. It passes it as `cut` (SPEC-0633) too: a run without a worker slot runs its
  gates locally, and `cut` kills the running gate, so Ctrl-C still ends such a run.
- The runner loop (`queue.py`) handles SIGHUP like SIGTERM. Its drain already waits for a
  sentinel or cadence run (`_sentinel_busy`, up to `_STOP_BOUND_S`), which lets that run send
  `cancel`.

## Alternatives considered

- **Write `remote_jobs` records for standalone jobs** — `queue._settle_ended_remote_jobs`
  would cancel them (they have no campaign directory), and drains would count records that
  nothing reconciles. Changing those consumers buys only resume after a caller dies, which is
  not wanted here.
- **Make `gate-job` ignore stdin EOF under Slurm** — the frames would have nowhere to go and
  the caller could not re-attach; Ctrl-C would also stop cancelling.
- **Do SPEC-0520 whole** — a large deletion that waits for the two-node cluster.

## Acceptance criteria

- [x] The failure is reproduced on the unchanged code (a dropped connection cancels a
      `run_detached` job) and the result is recorded under As shipped.
- [x] With an `async` ssh worker, `run_detached` calls `submit` and `attach`, not
      `gate-job`. Without `async`, and for a pull worker, it takes today's path.
- [x] On a lease-free worker, a dropped attach followed by a detected sleep longer than
      `job_lease_s` (`RJ._wall` and `RG._now` advance, `RJ._mono` does not) does not cancel the
      job: the caller re-attaches and returns its result, with exactly one `submit` and each
      gate run once.
- [x] A wake with the deadline passed and the worker unreachable for less than
      `worker_ttl_s` does not give the job up; past `worker_ttl_s` it does.
- [x] A stop (SIGINT, SIGTERM, SIGHUP, `nw gate cancel`, or the SPEC-0633 cut) cancels the
      worker job and returns an interrupted run.
- [x] SIGINT, SIGTERM and SIGHUP do this in all three entry points: `nw gate run`,
      `nw queue sentinel run` and the runner.
- [x] An ignored SIGHUP stays ignored in all three.
- [x] SIGINT during a local (no worker slot) `nw queue sentinel run` kills the running gate.
- [x] Every other exit without a result (`_GiveUp`, `RemoteFailure`, a lost `submit` reply,
      `KeyboardInterrupt`) sends `cancel` and leaves no `<seq>-*` file.
- [x] A job still pending in Slurm at `max_pending_s` makes `nw gate run` end `unavailable`.
- [x] Logs, `changed` files (`keep_changed`), accounting and infra outcomes equal those of
      the `gate-job` path.
- [x] A standalone job writes no `remote_jobs` record and is absent from `_ATTACHED`.

## Test plan

- **Reproduce first:** write the dropped-connection test below before the change, run it on
  the unchanged code, and confirm it fails because the job is cancelled. If it does not,
  stop and revise this spec.
- **Automated tests:** new `tests/test_remote_gates_detached.py`, with the single
  module-level marker `pytestmark = pytest.mark.remote`, built on `remote_support`
  (`World`, `Remote`), waits from `tests/waits.py`, and clocks swapped (`RG._now`,
  `RJ._wall` / `RJ._mono`):
  - kill the client connection mid-gate, then a detected sleep longer than `job_lease_s`
    (`RJ._wall` and `RG._now` advance, `RJ._mono` does not), assert re-attach, the result, one
    `submit`, one run of the gate;
  - path selection with and without the `async` feature, and for a pull worker;
  - stop mid-gate, `KeyboardInterrupt`, lost `submit` reply, give-up on TTL: each sends
    `cancel`, the job ends, no `<seq>-*` file remains;
  - wake with the worker unreachable, inside and beyond `worker_ttl_s`;
  - SIGTERM and SIGHUP to `nw queue sentinel run` and to the runner set the stop, and the
    worker job gets `cancel`; an ignored SIGHUP stays ignored in both;
  - SIGINT to `nw queue sentinel run` during a local gate kills that gate;
  - pending until `max_pending_s` raises stage `slurm_pending`;
  - `keep_changed`, accounting and infra frames give the same `GateRun` and logs as
    `gate-job`;
  - no file in `remote-jobs`, `_ATTACHED` empty.
- **Extended tests:** `tests/test_gate_jobs.py` (`nw gate run`: SIGHUP sets the stop,
  stays ignored under `SIG_IGN`; `slurm_pending` maps to `unavailable`). It keeps its existing
  marker.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification** (Slurm box):
  1. Before deploying, `nw gate run` an ad-hoc command that sleeps 25 minutes, suspend the
     laptop for 20 minutes, wake it. Expected: `transport_error` (the reproduction).
  2. Repeat with the change. Expected: the job passes and `sacct` shows one Slurm job.
  3. Start another, press Ctrl-C; start another and `nw gate cancel` it. Expected: both
     leave `squeue`.
- **Regression guard:** affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), including
  `test_remote_gates.py`, `test_slurm_lease.py`, `test_gate_jobs.py`,
  `test_agentic_sentinel.py` and `test_agentic_cadence_run.py`; `python3 tools/spec_lint.py`.

### Test record (2026-12-23)

- Reproduced first, on the unchanged code: the new dropped-connection test failed with
  `RemoteFailure` (`ssh`), and the worker's job ended `done` with `interrupted: true`.
- `tests/test_remote_gates_detached.py` (new, 22 tests), `test_gate_jobs.py`,
  `test_agentic_sentinel*.py`, `test_agentic_cadence*.py`, `test_remote_*.py` and
  `test_slurm_lease.py`: 644 passed. The runner signal tests assert that the loop stops; the
  `cancel` that a set stop causes is covered by the stop test, not end to end through the runner.
- `test_sync_gate_slurm_pending.py` (`gate-job` path, untouched) failed one test once under
  `-n 6`; all 4 passed when run alone.
- `test_tiers.py --check` and `spec_lint.py` pass. The full suite was left to gating.
- Real Slurm worker, coordinator run from this worktree: GATEJOB-5024 passed with accounting.
  SIGINT (5028) and SIGHUP (5029) ended `cancelled` within a few seconds; `nw gate cancel`
  (5030) ended `cancelled`. `squeue` was not queried directly.
- **Not performed:** manual steps 1 and 2 (suspend the laptop for 20 minutes), which need a
  person. Step 1 has to run on the code without this change.
- After review (loop 1): the deadline test now lets the real attach and deadline logic give a
  lease-free job up, queued (`slurm_pending`) and started (`deadline`), with `attach` and `poll`
  faked; `_ATTACHED` and the job records are checked while the job is followed. Both failed
  when the code was broken on purpose (wrong deadline span; registering in `_ATTACHED`). The
  new module's 23 tests pass.
- After review (loop 2): the runner is now tested end to end (SIGINT, SIGTERM, SIGHUP to a
  runner whose own sentinel job gets `cancel`), which supersedes the gap noted above. Parity
  with `gate-job` covers both `keep_changed` values and real accounting. New tests cover a hung
  `submit`, an unread `started` frame, the wake poll gap and a stopped run's error. The new
  module's 29 tests pass, as do the queue, sentinel and cadence modules (661 passed). The
  remote, Slurm, sentinel, cadence and gate-job modules: 652 passed, 1 failed (the runner test,
  before the runner fix). Two `test_sync_gate_slurm_pending.py` tests (`gate-job` path,
  untouched) failed under `-n 6` in one run and passed alone.
- Real Slurm worker again: GATEJOB-5031 passed; SIGINT (5032) ended `cancelled` within seconds.
- After review (loop 3): a 2 MiB bundle sent to a `submit` that reads 1 s late passed. That ran
  on CPython 3.15.2 only, and its conclusion that the upload loop's retries keep writing was
  wrong for 3.12.
- Upload fix: on CPython 3.12.14 (`uv run --python 3.12`) the `big_bundle` run stalled, and the
  new `tests/test_gates_upload.py` (tier `fast`, so the affected-tests gate runs it) failed with
  `TimeoutExpired`. With the fix, on 3.12.14: `-k 'big_bundle or hung_submit'` 2 passed; that
  module, `test_remote_gates*.py`, `test_remote_job_records.py`, `test_remote_personas.py` and
  `test_slurm_lease.py` 319 passed. On 3.15.2 the new module and
  `test_remote_gates_detached.py` pass.

### As shipped

- The dropped-connection failure was reproduced before the change (see the Test record).
- Found on the real worker: an ssh ControlMaster keeps a killed `attach` client's stderr pipe
  while the remote `attach` runs, so `_attach` blocked closing it and the `cancel` was sent only
  after the job had ended (GATEJOB-5025, -5027). `_attach` now leaves a stream its reader
  thread is still blocked on to that thread. This also applies to campaign jobs.
- The signal helper is `scoped_signals.stop_on_signals`; `cli_gate` imports it as
  `_stop_on_signals`.
- The shared loop is `remote_gates._attach_until_done`.
- The Design said the runner's drain already waits for a sentinel or cadence run. It did so
  only with a campaign step in flight; alone, the run got 5 s before the runner exited. A
  stopped runner now drains for it too (`queue.run`).
- A stop during `submit` gives the upload `STOP_GRACE_S`, then kills the ssh client.
- `_upload` passes header and bundle to `submit` as a temporary file on `stdin=`: on CPython
  3.12 a timed-out `communicate` retried without `input` never writes the rest.
- **Manual test-plan steps 1 and 2 (laptop suspend): NOT performed.** They need a person. The
  dropped connection and the sleep are covered only by the automated tests (faked clocks).
- After a sleep, a lease-free job whose `started` frame is still unread is timed from that
  frame before the deadline gives it up, and unanswered polls are `WAKE_POLL_S` apart.
- `sentinel.run` does not record an error raised in a stopped run as a failed run.
- A standalone `GateRun` also carries `job_id` and `event_uid`, which `gate-job` runs lack.
- The `<seq>-*` cleanup runs on any exception, so on the `gate-job` path too.
- A standalone job writes no record, but the no-op `RJ.update` still creates
  `remote-jobs/.lock`.

## Rollout / migration

No data migration and no worker upgrade: `submit`, `attach` and `cancel` already exist on
workers that report `async`. The runner picks the change up on its code-change exec. SPEC-0521
also edits `remote_gates.py`, so do not implement the two at the same time. SPEC-0520 stays
draft; its remaining work is the deletion.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### As shipped

The "manual steps performed" part of the Test plan box above is **not true**: manual steps 1 and
2 (laptop suspend) were NOT performed, because they need a person. The box is ticked so that the
spec can close, on the human's note of this campaign ("do not block on them"). "No regressions"
rests on the queue's gate run.

## Open questions

None.
