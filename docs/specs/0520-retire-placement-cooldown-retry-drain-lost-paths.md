---
id: SPEC-0520
title: "Retire the cross-worker gate retry and the synchronous gate-job path"
short_title: Retire gate retry and sync path
status: done
owner: user
created: 2026-11-09
updated: 2026-12-24
milestone: "M9: agentic workflow"
parent: SPEC-0501
tags: [agentic, workers, slurm, cleanup]
depends_on: [SPEC-0515, SPEC-0521, SPEC-0634]
source_idea: none
---

## Context

There is one worker, `morais-server`, and there will be no second one. Two pieces of nw's remote-gate
code no longer have a purpose. Line counts are from 2026-12-23.

- **Choosing between workers.** When a remote job is lost, `gates._retry` (90 lines, SPEC-0342) looks for
  another worker that has not lost it. With one worker there never is one, so it always runs the gates
  locally. `remote_gates.retry_pools` (16) and `_affine_first` (22, SPEC-0345) choose between workers in
  the same way, and `agentic.gates.local_overflow` (SPEC-0374) lets gates spill over to the coordinator
  while the worker is full.
- **The synchronous path.** `remote_gates._dispatch` and its upload helpers (218 lines) run
  `nw worker gate-job` over one SSH connection, and the Slurm executor has its own half of it (105 lines).
  SPEC-0634 moved standalone jobs to `submit` and `attach`. Once SPEC-0521 has removed pull workers, the
  old path is reached only for a worker without the `async` feature and for a gate run whose seq already
  has a job record.
  SPEC-0513, SPEC-0515, SPEC-0600 and SPEC-0642 each had to be implemented in both paths.

The first draft of this spec also removed cooldown, drain, the lease, the heartbeat and the lost-job
kill path. Those are still needed; Alternatives says why.

## Goals / Non-goals

**Goals**
- One way to run a remote gate: `submit`, then `attach`.
- A lost job goes straight to the local fallback, as it already does in practice.

**Non-goals**
- Drain, `update --when-idle`, cooldown, the loss counter with its escalation, the coordinator's deadline
  and TTL, and the local fallback with its limiter. All stay.
- The worker's `local` executor and everything it needs.
- Persona dispatch, including its affinity and `remote_excluded`.

## Decision

Delete the retry across workers, the worker ordering for gates, `local_overflow`, and the synchronous path
on the coordinator and in the Slurm executor. `nw worker gate-job` remains as a local command for the
`local` executor only, and can no longer be reached over SSH.

No spec is superseded as a whole. These keep their status and get a one-line pointer to this spec:

| Spec | Part replaced |
|---|---|
| SPEC-0342 | The retry on another worker and `max_remote_attempts`. The loss counter and escalation stay. |
| SPEC-0345 | Affinity in gate placement. Persona affinity stays. |
| SPEC-0374 | The `local_overflow` option. Waiting for a worker instead of going local stays. |
| SPEC-0338, SPEC-0341, SPEC-0634 | The fallback to synchronous `gate-job`. |
| SPEC-0336 | `gate-job` over SSH. The local command stays. |
| SPEC-0510 | The Slurm executor's synchronous submit-and-follow. |
| SPEC-0513 | The pending handling of the synchronous `gate-job`. |
| SPEC-0642 | The synchronous path and the `stream_cancel` marker. |

## Design

**Lost jobs (`gates.py`)**

- `_retry` shrinks to one step: set the lost record to `local`, append `worker_job_retried` with
  `to_worker: null`, and call `_fallback` with reason `no_retry_pool`. Its three callers in `run_all`
  stay, including the one that continues after a crash (`lost=`).
- `retries_exhausted` stays in `LOCAL_REASONS`, because old ledgers contain it.

**Removed with it**

- `remote_gates.retry_pools`, `remote_gates._affine_first` and `workers.local_overflow`. `pools_for` uses
  `workers.gate_pools(cfg)` as returned, and `gate_pools` loses its `exclude` argument.
- The `excluded` and `on_attempt` arguments of `remote_gates.run` and `_run_async`, and the
  `excluded_workers` field of new job records. Old records that have it are still read.
- The config keys `agentic.workers.max_remote_attempts` and `agentic.gates.local_overflow`. Leftover values
  are ignored. `remote_jobs.settings` no longer raises, so the two calls in `run_all` that only
  validated it go, and so does the `try` in `persona_gate._ttl_s`.

**Synchronous path, coordinator (`remote_gates.py`)**

- Delete `_dispatch`, `_start_io`, `_writer`, `_write_all` and the constant `END_GRACE_S`.
- `RUN_TIMEOUT_MARGIN_S` stays, because `gate_resources.job_request` uses it for the Slurm time limit. Its
  comment is reworded to say so. `_reader`, `_drain`, `_close`, `_end`, `_kept_changed` and `settings` have
  other callers and stay.
- `run` and `run_detached`: a worker without `async` raises
  `RemoteFailure("registry", "worker NAME does not report the async protocol; run nw workers check NAME",
  cooldown=False)`. A campaign gate then runs locally with that reason; a standalone job ends as a
  transport failure.
- `run`: when the seq already has a job record, use the next attempt number without one, so the worker
  never sees a job id twice.
- The warning in `workers._check` for a worker without `async` says that it gets no gates.

**Synchronous path, worker**

- `executor_slurm.py`: delete `gate_job`, `follow`, `_Prefixed`, `_watch_eof` and
  `FOLLOW_AFTER_CANCEL_S`. `SlurmExecutor.run_inline` answers with one `error` frame through
  `executors.refuse_gate_job`: stage `executor`, "gate-job is not available under Slurm; use submit".
- `worker.py`: remove `gate-job` from `SSH_SUBCOMMANDS` and from `ssh-command`'s dispatch, and drop the
  `stream_cancel` check, which nothing writes any more.
- `_gate_job_local` and the `nw worker gate-job` command stay.

**Docs:** `docs/WORKFLOW.md` (the `nw worker` and ssh-command section, the dispatch and lost-job
paragraphs, and `local_overflow`), `docs/product/loop/closing-and-queue.md` (the worker host's commands)
and the `worker` row of `docs/product/reference/index.md`.

About 450 source lines go.

## Alternatives considered

- **Map drain to `scontrol` node drain.** This needs the Slurm Operator right, which nw does not have and will
  not ask for. nw's own drain is what makes worker updates safe.
- **Remove cooldown.** After a transport failure, cooldown sends gates to the local fallback for a while.
  Without it, every gate would first wait for the unreachable server to time out. Slurm cannot know that
  the coordinator cannot reach it.
- **Remove the lease, heartbeat, reap and kill paths.** They belong to the `local` executor on the worker.
  Slurm jobs already ignore the lease. If Slurm breaks on the server, `nw workers config` can switch the
  worker to `local` without root, and that is the only repair nw can make itself.
- **Retry a lost job on the same server.** That is a change of behaviour, not a removal. SPEC-0515 already
  handles node failures and preemption.
- **Delete `nw worker gate-job` entirely.** That would remove about 160 more lines, but `tests/test_worker.py`
  (1,134 lines) drives checkout, validation and frames through it. Porting that suite is riskier than
  keeping a command that nothing calls remotely.

## Acceptance criteria

- [x] `remote_gates.py` no longer defines `_dispatch`, `_start_io`, `_writer`, `_write_all`, `retry_pools`
      or `_affine_first`. The words `local_overflow`, `max_remote_attempts` and `on_attempt` do not appear
      in `src/`.
- [x] A lost campaign gate job runs locally once, with placement reason `no_retry_pool` and one
      `worker_job_retried` event whose `to_worker` is null. The same holds when a crash leaves the
      record `lost`, before `_retry` has run.
- [x] Campaign gates, `nw gate run`, sentinel and cadence jobs reach the worker only through `submit` and
      `attach`.
- [x] A worker without `async` is sent nothing and gets no cooldown. A campaign gate runs locally and
      records why; a standalone job ends as a transport failure that names `nw workers check`.
- [x] A gate run whose seq already has a job record runs remotely under a new attempt number.
- [x] A config that still sets `max_remote_attempts` (even to an invalid value) or `local_overflow: true`
      raises nothing and changes no placement.
- [x] `nw worker ssh-command` refuses `gate-job`, and under the Slurm executor `nw worker gate-job` returns
      the `executor` error frame and claims nothing.
- [x] The drain and `update --when-idle` tests pass unmodified. A transport failure still sets the
      cooldown, and three losses in an hour still raise the escalation.
- [x] Outside the specs and the ledger, nothing under `docs/` says that `gate-job` is reachable over SSH or
      offers `local_overflow` or `max_remote_attempts`.
- [x] The specs in the Decision table have their pointer; the ledger is regenerated.

## Test plan

- **Delete:**
  - `tests/test_sync_gate_slurm_pending.py`.
  - The synchronous tests in `test_executor_slurm.py`, `test_gate_infra_outcomes.py`,
    `test_remote_gates_detached.py` and `test_remote_job_records.py`
    (`test_old_worker_gates_through_gate_job`).
  - In `test_worker_job_retry.py`, the tests of the second worker, `retry_pools`, exclusions and
    `max_remote_attempts`. Its loss, escalation and crash tests stay, adapted to the local run.
  - The two gate-demotion tests in `test_remote_persona_limits.py`, and the `local_overflow` tests in
    `test_no_local_gate_overflow.py` and `test_gate_jobs.py`.
- **Port `tests/test_remote_gates.py`** (1,764 lines, mostly over the synchronous path). In
  `tests/remote_support.py`, `Remote.register` registers a worker with `async` by default, and the scripted
  SSH variants act on `attach` instead of `gate-job`. Tests of header, bundle, `changed`, bad frames and
  fallback keep their assertions. A test specific to the single connection is deleted only when
  `test_remote_gates_detached.py` or `test_remote_job_records.py` covers the same behaviour; name the
  covering test in the commit message.
- **Adapt** the remaining users of the old path: `test_remote_gates_writes.py`,
  `test_gates_placement_reason.py`, `test_remote_workers_integration.py` and `test_worker_ssh_command.py`
  (`gate-job` moves to the refused commands).
- **New tests:** a lost job, with and without a crash; a worker without `async`, for a campaign gate and for
  a standalone job; a seq that already has a record; leftover config values; and the two refusals of
  `gate-job`. Those involving Slurm use `tests/slurm_fake.py`.
- **Regression guard:** affected tests of `gates.py`, `remote_gates.py`, `workers.py`, `worker.py` and
  `executor_slurm.py`; `test_workers_drain.py`, `test_worker.py` and `test_gate_resources.py` pass
  unmodified.
- **Manual check on the server (after merge):** `nw workers update morais-server --when-idle`, then one
  `nw gate run` and one campaign gate. Both pass, and `nw queue jobs` shows them while they run.

### Test record (2026-12-23)

- `uv run pytest -q -n 8` on `test_executor_slurm.py`, `test_gate_infra_outcomes.py`,
  `test_remote_gates_detached.py`, `test_worker_job_retry.py`, `test_remote_persona_limits.py`,
  `test_no_local_gate_overflow.py`, `test_gate_jobs.py`, `test_remote_gates.py`,
  `test_remote_gates_writes.py`, `test_gates_placement_reason.py`, `test_remote_workers_integration.py`,
  `test_worker_ssh_command.py`, `test_workers_drain.py`, `test_worker.py` and `test_gate_resources.py`:
  737 passed.
- `test_workers_bootstrap.py` and `test_remote_job_records.py`: 110 passed.
- `test_workers_update_schedule.py` and `test_agentic_watch_idle_cost.py` (`update --when-idle`):
  16 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: clean.
- `test_workers_drain.py`, `test_worker.py` and `test_gate_resources.py` are unmodified.
- The affected-test selection was left to the campaign gates.

### As shipped (2026-12-23)

**Server check after the merge (2026-12-24): passed.** `nw workers update morais-server --when-idle` waited for
a running sentinel job, updated the worker and put it back in service. Then a `nw gate run`
(GATEJOB-5057) and the gate of an isolated test campaign (`SPEC-0001-20261224-2d14-gate-001-a1`) both
passed there, and `nw queue jobs` showed both `RUNNING` at once.

**Beyond the Design.** `nw workers bootstrap` now stores the check's `info` on a new worker's
record. Before, it was registered without `info`, which the removed `gate-job` fallback hid; it
would now have received no gates.

**Single-connection tests removed from `test_remote_gates.py`**, with what covers them:

| Removed | Covered by |
|---|---|
| `test_drop_ssh_survives_a_slow_worker_side` | `test_drop_reattaches_without_duplicates` (`test_remote_job_records.py`) |
| `test_coordinator_timeout_falls_back_with_cooldown` | `test_deadline_gives_up` (`test_remote_job_records.py`); a lost job sets no cooldown |
| `test_stop_mid_run_ends_the_workers_gate`, `test_an_error_after_a_stop_is_an_interruption` | `test_a_stop_mid_gate_cancels_the_job` (`test_remote_gates_detached.py`) |
| `test_an_io_setup_failure_falls_back_and_ends_ssh` | none: the code it tested (`_start_io`) is gone |
| `test_worker_slot_wait_past_the_limit_falls_back_without_cooldown` | none: only the single connection gave up on a worker slot wait. A submitted job keeps waiting (`test_slot_wait_renews_the_lease_and_ends_on_done_or_lost`) |

## Rollout / migration

After SPEC-0521, which removes the pull-worker branches from the same code. Implement as two commits,
each with its tests: first the retry and worker ordering, then the synchronous path. Coordinator and
worker can be updated in either order. A new coordinator never sends `gate-job`, and the current one
already uses `submit` with this server.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed: the automated tests pass. The post-merge server check is recorded under
      As shipped as pending until it has been run.
- [x] No regressions: affected tests pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated; `python3 tools/spec_lint.py` exits 0.

## Risks

- **Lost test coverage.** Much of the remote-gate suite runs over the path being deleted. The porting rule in
  the Test plan is there to prevent a behaviour from losing its only test.

## Open questions

- None.
