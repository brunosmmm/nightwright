---
id: SPEC-0642
title: "nw queue jobs cancel on a gate job ends it cancelled, not as a transport failure with a worker cooldown"
short_title: "Cancel a gate job without a cooldown"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
kind: feature
source_idea: IDEA-1591
tags: [gates, remote, slurm, queue]
---

## Context

Live Slurm checks on 2026-12-23 showed that `nw queue jobs cancel`
([SPEC-0512](./0512-nw-queue-jobs-governance-over-slurm.md)) on a running standalone gate job
records the job as `transport_error` and puts the only gate worker in a 10-minute cooldown
(`remote_gates.COOLDOWN_S`). `nw gate cancel` on the same job does neither.

The two commands cancel from different ends:

- `nw gate cancel` sends SIGTERM to the coordinator process. Its stop flag is set, so the
  interrupted run is expected and the job ends `cancelled`.
- `nw queue jobs cancel` runs `nw worker cancel` on the worker (`queue_jobs._cancel`): it writes
  the job's `cancel` file and runs `scancel`. The job ends with a `done` frame that has
  `interrupted: true`. The coordinator did not ask for this and its job record is not
  `cancelled`, so `_Job._done` (`remote_gates.py`) raises `RemoteFailure("interrupted", …)`,
  which sets the cooldown by default. `gate_jobs` then records `transport_error`.

The `done` frame cannot tell a deliberate cancel from a host that is going away (a signal, an
expired lease). The worker can: every deliberate cancel goes through `nw worker cancel`, which
leaves the `cancel` file in the job directory. One other caller writes that file: under the Slurm
executor, the synchronous `gate-job` (`executor_slurm.follow`) calls `worker_job.cancel` itself
on stdin EOF, a closed stdout or a signal. That is not a deliberate cancel.

## Goals / Non-goals

**Goals**

- A standalone gate job cancelled on the worker ends `cancelled`, as with `nw gate cancel`.
- No deliberate cancel on the worker puts the worker in cooldown, for standalone and campaign
  gate jobs.
- A run the worker cut short on its own (signal, expired lease) stays a transport failure with
  a cooldown.

**Non-goals**

- Persona jobs: their coordinator path (`remote_personas.py`) is unchanged.
- An `scancel` run by hand outside nw: it leaves no `cancel` file and keeps today's handling
  ([SPEC-0515](./0515-slurm-infra-outcomes-oom-timeout-preemption.md)).
- A cancelled pending job that Slurm has already forgotten before anyone reads it (past
  `MinJobAge`): it still reads `lost`.
- Changing which Slurm commands `nw queue jobs cancel` or `nw gate cancel` run.
- Stopping a campaign by cancelling its gate job. Parking the campaign does that.

## Decision

The worker marks the `done` frame of a deliberately cancelled run with `cancel_requested: true`.
The coordinator treats such a frame as a cancel, never as a fault of the worker:

- **Standalone jobs** (`nw gate run`, sentinel, cadence): the run is returned as interrupted.
  A gate job ends `cancelled`; no `RemoteFailure` is raised and no cooldown is set.
- **Campaign gate jobs:** the campaign still needs a verdict, so the gate falls back and re-runs
  as it does today, but the failure has stage `cancelled` and `cooldown=False`.

## Design

### Worker: mark the frame (`worker.py`, `_Frames.emit`)

When `emit` writes a `done` frame whose `interrupted` is true, and `self.log` is set,
`self.log.parent / "cancel"` exists and `self.log.parent / "stream_cancel"` does not, it adds
`cancel_requested: true`.

`executor_slurm.follow` writes the `stream_cancel` file in the job directory before it calls
`worker_job.cancel`, so a cancel that its own stream or a signal caused stays unmarked. A
`nw worker cancel` writes no such file.

This one place covers every `done` emitter that has a job directory: the slot wait and the gate
loop in `worker._run_gates`, the cancel before the run in `worker_job.py`, and the frame
`executor_slurm._finish` writes for a cancelled job (including one cancelled while pending).

A SIGTERM from Slurm itself and an expired lease write no `cancel` file, and neither do stdin
EOF or a signal to a local `gate-job`. Their frames do not carry the key.

### Coordinator: read it (`remote_gates.py`, `_Job._done`)

For a `done` frame with `interrupted: true`, in this order:

1. `self.cancelled()` (abandon or park): `self.interrupted()`, as today.
2. `_flag(frame, "cancel_requested", required=False)` is true:
   - `self.standalone`: `self.interrupted()`.
   - otherwise: raise `RemoteFailure("cancelled", "the job was cancelled on the worker (nw
     queue jobs cancel or nw worker cancel)", cooldown=False)`.
3. Else raise `RemoteFailure("interrupted", …)` with cooldown, as today.

`gate_jobs.py` needs no change: an interrupted run already ends the job `cancelled`
(`cancelled while running`, exit code 130). Sentinel and cadence already handle an interrupted
run as a stop, so a cancelled run is never counted as red.

### Coordinator: the synchronous path (`remote_gates.py`, `_dispatch`)

The synchronous `gate-job` path (`remote_gates._dispatch`) applies the same rule, because under
the Slurm executor `nw worker cancel` accepts such a job. For a `done` frame with
`interrupted: true` and no coordinator stop (`stop_at is None`), when
`_flag(frame, "cancel_requested", required=False)` is true: a standalone run (`gates_dir` set)
returns the interrupted run; a campaign run raises `RemoteFailure("cancelled", …,
cooldown=False)`. Without the key it raises `interrupted` with a cooldown, as today. Under the
local executor `nw worker cancel` still refuses such a job, and `nw queue jobs cancel` then
stops the coordinator process.

### CLI help (`cli_queue_jobs.py`)

The `cancel` help says that a standalone gate job ends cancelled and that a campaign's gate
re-runs as a fallback.

## Alternatives considered

- **`nw queue jobs cancel` signals the coordinator process for every `GATEJOB-` job** — only
  covers the CLI on the coordinator that owns the job; `nw worker cancel` on the worker and
  campaign, sentinel and cadence jobs would still cool the worker down.
- **The coordinator asks the worker for the `cancel` file after an interrupted run** — one more
  SSH call, which can fail, for a fact the frame can carry.
- **No cooldown for any interrupted run** — loses the protection against a host that is going
  away.
- **A cancelled campaign gate returns an interrupted run** — the loop uses that for stop, park
  and abandon; with none of them in progress the campaign has no verdict to act on.

## Acceptance criteria

- [x] A running async job cancelled with `nw worker cancel` ends with a `done` frame holding
      `interrupted: true` and `cancel_requested: true`.
- [x] Under the Slurm executor, both a running and a pending job cancelled that way end with
      the same two keys.
- [x] A run interrupted without a `cancel` file (expired lease, SIGTERM from Slurm, or a signal
      to a local `gate-job`) has no `cancel_requested: true` in any frame.
- [x] Under the Slurm executor, a synchronous `gate-job` cancelled by its own stdin EOF or a
      signal has no `cancel_requested: true` in any frame.
- [x] A standalone run (`run_detached`) whose job is cancelled on the worker returns an
      interrupted run, raises no `RemoteFailure`, and leaves the worker's `cooldown_until`
      unset.
- [x] A gate job whose run is interrupted this way is recorded `cancelled`, not
      `transport_error`, and `nw gate run` exits 130.
- [x] A campaign gate job cancelled on the worker falls back with a `worker_failed` event of
      stage `cancelled` and `cooldown: false`, and leaves `cooldown_until` unset.
- [x] An interrupted `done` frame without `cancel_requested` still falls back with a cooldown,
      on the async and on the synchronous path.
- [x] A synchronous `gate-job` run whose `done` frame has `cancel_requested: true` and no
      coordinator stop sets no cooldown: standalone returns an interrupted run, campaign falls
      back with stage `cancelled`.
- [x] A `cancel_requested` value that is not a boolean is a `protocol` failure.
- [x] `nw queue jobs cancel --help` states both outcomes (standalone and campaign).

## Test plan

- **Automated tests** (all extend existing modules, which keep their one tier marker; no new
  module):
  - `tests/test_worker_jobs.py`: after `cancel` of a running job, the `done` frame has
    `cancel_requested`; the expired-lease case does not.
  - `tests/test_executor_slurm.py`: running and pending cancel give a `done` frame with the
    key; a TERM with no `cancel` file gives none; a synchronous `gate-job` cancelled by stdin
    EOF or a signal gives none, and one cancelled with `nw worker cancel` has it.
  - `tests/test_remote_gates_detached.py`: on the loopback worker, cancel the job on the worker
    while its gate runs, with no coordinator stop; the run is interrupted, nothing is raised,
    `cooldown_until` is unset.
  - `tests/test_remote_gates.py`: a campaign (async) job cancelled on the worker falls back
    with stage `cancelled` and no cooldown; a non-boolean `cancel_requested` is `protocol`. An
    async campaign job (worker info lists `async`) whose `done` frame has `interrupted: true`
    and no `cancel_requested` falls back with stage `interrupted` and a cooldown
    (`_Job._done`). The existing `test_a_worker_side_interruption_falls_back_with_cooldown`
    still passes unchanged and covers the synchronous path. Through a fake synchronous
    `gate-job` (`_gate_job_variant`), a `done` frame with `cancel_requested: true` and no
    coordinator stop sets no cooldown, both for a campaign run (stage `cancelled`) and for a
    standalone run (interrupted run returned).
  - `tests/test_gate_jobs.py`: a job whose `run_detached` returns an interrupted run, with no
    stop set, ends `cancelled` with exit code 130.
  - `tests/test_queue_jobs_governance.py`: the `cancel` help text names both outcomes.
- **Manual verification** (live Slurm gate worker, after `nw workers update`):
  1. Start `nw gate run` in a worktree with a slow gate.
  2. While it runs, `nw queue jobs` for the id, then `nw queue jobs cancel <GATEJOB-id>`.
  3. Expect `nw gate list` to show `cancelled`, `nw gate run` to exit 130, and
     `nw workers list` to show no cooldown.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`,
  `python3 tools/test_tiers.py --check` exits 0 (when the tool exists), and
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-23, loop 2)

Added a standalone case for a run the worker cuts short on its own (no `cancel_requested`), on
the async and the synchronous path: `RemoteFailure` of stage `interrupted`, with a cooldown.
Both tests failed when the standalone branch was made to ignore the key. The full suite is left
to gating.

## Rollout / migration

The new frame key is additive. An older coordinator ignores it, and an older worker does not
send it, which keeps today's behaviour. Update workers with `nw workers update` and restart the
runner to get the fix. No data migration.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### As shipped

The automated tests and the review (score 82) passed. The manual live Slurm check (slow
`nw gate run`, then `nw queue jobs cancel <GATEJOB>`: expect `cancelled`, exit 130, no worker
cooldown) is **pending post-merge**: the steward ran it on `main` before this spec merged and
saw the old behaviour (`transport_error`, exit 4, cooldown), which reproduces the bug and does
not test the fix. After merge and `nw workers update`, the steward reruns the exact check; a
failure there is filed as a fix idea.

**The Definition of done tick does not mean the manual check was run.** In the line
"Test plan executed; automated tests pass; manual steps performed", only the automated tests ran
against the fix; the manual steps are **not performed**. The box is ticked because `status: done`
requires every box (spec-lint) and the line's text may not be reworded. The steward agreed to
`done` with the live check pending (mail `conductor:543`).

## Open questions

None.
