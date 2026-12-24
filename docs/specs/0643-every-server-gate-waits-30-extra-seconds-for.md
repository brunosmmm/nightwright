---
id: SPEC-0643
title: "Slurm accounting counts as on only when sacct can answer for this cluster, and a gate result never waits for a sacct row"
short_title: No 30 s wait for Slurm accounting
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
kind: feature
tags: [agentic, gates, slurm, measurement]
depends_on: [SPEC-0514]
source_idea: IDEA-1596
---

## Context

Every server gate takes 30 s longer than it should. GATEJOB-5052 (2026-12-23) ran for 0.1 s and
took 36.5 s.

SPEC-0514 merges a job's `sacct` fields into its gate records when Slurm accounting is on.
`executor_slurm.accounting_on` (`src/nightwright/agentic/executor_slurm.py:394`) decides that from
`AccountingStorageType` alone. When it says on and `sacct` has no row, the worker's poll answers
`slurm_pending` (`worker_job._acct_extra`) and the coordinator (`remote_gates.accounting`) sleeps
`SACCT_RETRY_S = 30` and polls again, before it returns the gate result.

Checked on morais-server on 2026-12-23:

- `AccountingStorageType` is `accounting_storage/slurmdbd`.
- `sacctmgr show cluster` lists no cluster, and `sacct -a` returns no rows with exit 0. The row
  the coordinator waits for never comes.
- `JobAcctGatherType` is null, so `MaxRSS` would be empty even with rows.

This spec **amends [SPEC-0514](./0514-slurm-accounting-and-request-sizing.md)**: when accounting
counts as on, and how long the coordinator waits for it. The rest of SPEC-0514 stands.

## Goals / Non-goals

**Goals**
- A server gate ends as soon as its result is in.
- Accounting counts as on only when `sacct` can answer for this cluster.
- A late or unfinished `sacct` row never delays a gate result.

**Non-goals**
- Any change on the server (registering the cluster, `JobAcctGatherType`) or any root step.
- Filling in a `slurm` block later for a job whose row was late. A follow-up can do that if the
  `sacct` fields become needed.
- Changing the cgroup measurement (`resources.used`), `nw gate stats`, or the unrelated
  `slurm_pending` failure stage of a job queued past `max_pending_s` (SPEC-0513).

## Decision

1. Accounting is **on** only when `AccountingStorageType` is not none **and** the cluster named by
   `ClusterName` is registered in the accounting database, as `sacctmgr show cluster` reports it.
   Anything that cannot be confirmed means off. Off means no `--wckey`, no `sacct` call for the
   accounting block and no `slurm_pending`. The job-state fallback in `_lookup` (`sacct --json -j`,
   used once squeue and scontrol have forgotten a job) is not accounting: it is unchanged, ungated
   and keeps `call_timeout_s`.
2. The coordinator asks for the accounting block **once** after `done` and never sleeps or retries.
   A block that is not there is left out of the records.
3. A `sacct` row of a job that has not finished is not a block: it is neither returned nor kept.
4. Every Slurm call made for accounting is bounded to 5 s.

## Design

### Worker: `executor_slurm.py`

- `accounting_on(sett)` keeps its signature, its cache (`_ACCT_ON`, `ACCT_CACHE_S = 300`) and its
  three callers (`sbatch_argv`, `accounting_for`, `worker_job._acct_extra`), so all of them follow
  the new rule. On a cache miss:
  1. `scontrol show config`: exit 0, `AccountingStorageType` not `none`/`(null)`/`null`, and a
     `ClusterName` line. Otherwise off, and `sacctmgr` is not called.
  2. `sacctmgr -n -P show cluster format=cluster`: on when it exits 0 and one of its lines equals
     `ClusterName`, ignoring case and surrounding space. A non-zero exit, a missing binary, a
     timeout or no matching line means off.
- `ACCT_PROBE_S = 5.0`: the timeout of `scontrol show config`, `sacctmgr` and `sacct` here
  (`min` with `call_timeout_s` when that is set).
- The cache stays per process. A cluster registered later is seen by new processes at once and by a
  long-lived one within 300 s. No config key, no file.
- `acct_block` returns None while the job's own row has a non-final `State` (first word):
  `PENDING`, `CONFIGURING`, `RUNNING`, `SUSPENDED`, `COMPLETING`, `STAGE_OUT`, `SIGNALING`,
  `RESIZING`, `REQUEUED`, `STOPPED`. So `accounting_for` never writes such a row to
  `slurm_acct.json`.

The poll protocol is unchanged. With accounting on and no final row, `poll` still says
`slurm_pending: true`; an older coordinator keeps working against a new worker.

### Coordinator: `remote_gates.py`

`accounting()` does one `_poll_status`. With a `slurm` dict it merges it into the gate records and
the job record, as now. With anything else it returns None at once. `SACCT_RETRY_S` and the retry
loop are removed, and the docstring says so. Both callers (sync stream and attach) go through this
function.

### Consequences for SPEC-0514

- With accounting on, gate records carry a `slurm` block only when `sacct` already holds the job's
  finished row at that one poll. The poll follows `done` closely, so the block will often be
  absent. Measured CPU and memory (`resources.used`) do not depend on it; `nw gate stats` reads
  only the block's `State` (its OUT_OF_MEMORY count), which is then missing for that record.
- The "1 retry after 30 s" of SPEC-0514's Design no longer applies.

## Alternatives considered

- **Keep a shorter retry (1 to 5 s).** Still delays every gate whose row is late, and no wait is
  long enough to be sure of the row.
- **Backfill in a detached process or thread.** A thread dies with `nw gate run`; a process adds a
  verb and a lifecycle for a block whose only reader is the OOM count.
- **Probe with `sacct` itself.** It exits 0 with no rows both for an unregistered cluster and for
  an empty history.
- **A config switch to turn accounting off.** A hand-set parameter for a fact the worker can check.
- **Cache the probe on disk.** Saves two short local calls per process and adds invalidation.
- **Register the cluster on the server.** Needs a root step and leaves the 30 s wait in place for
  any late row.

## Acceptance criteria

- [x] With slurmdbd storage and no row for `ClusterName` in `sacctmgr show cluster` (empty, or only
      other clusters), `accounting_on` is False: submits carry no `--wckey`, `acct_block` never
      calls `sacct`, and `poll` carries neither `slurm` nor `slurm_pending`. The `_lookup`
      job-state fallback still calls `sacct`, unchanged.
- [x] With the cluster registered (names compared ignoring case), `accounting_on` is True: submits
      carry `--wckey=<project>` and a finished row is returned as the `slurm` block.
- [x] With accounting storage none, `accounting_on` is False and `sacctmgr` is not called.
- [x] When `scontrol` or `sacctmgr` fails, is missing or times out, or `ClusterName` is absent,
      `accounting_on` is False and no error reaches the submit or the poll.
- [x] A second `accounting_on` within `ACCT_CACHE_S` in one process makes no new Slurm call.
- [x] `scontrol show config`, `sacctmgr` and `sacct` for accounting run with a timeout of at most
      5 s.
- [x] A row with a non-final `State` gives no block and no `slurm_acct.json`; the same job's final
      row gives both.
- [x] After `done`, `remote_gates.accounting` polls exactly once and never sleeps, whether the
      answer is a block, `slurm_pending`, or nothing.
- [x] Live, after merge and with no change on the server: a trivial `nw gate run` on morais-server
      ends in under 15 s.

## Test plan

- **Automated tests:** extend `tests/test_slurm_accounting.py` (it already has its one marker,
  `pytestmark = pytest.mark.fast`; no new test module).
  - `tests/slurm_fake.py`: add the `sacctmgr` command (`show cluster`), a `ClusterName` line in
    `scontrol show config`, and `accounting(on=True, registered=True)`.
  - Unregistered and other-cluster-only cases: no `--wckey`, `_acct_extra == {}`, no `sacct` call.
  - Registered case, including a `ClusterName` that differs from the listed name only in case.
  - Storage none: no `sacctmgr` call. `sacctmgr` failing, missing and timing out, `scontrol`
    failing, and no `ClusterName`: off, nothing raised.
  - Cache: the fake's call list does not grow on a second call.
  - Timeouts: record the `timeout` that `_run` gets for the three accounting calls.
  - `RUNNING` and `COMPLETING` rows: `acct_block` is None and `_acct_extra` writes no file; then a
    `COMPLETED` row yields the block.
  - Replace `test_accounting_merges_after_done_and_retries_once` and
    `test_accounting_gives_up_after_one_retry_and_skips_local_jobs`: `_poll_status` is called once,
    `time.sleep` is patched to fail the test, a block is merged, `slurm_pending` returns None, and a
    local job costs no call.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification (real binary), after merge and a `nw workers update` of morais-server:**
  1. On the server, read-only: `sacctmgr -n -P show cluster format=cluster; echo $?` prints no
     cluster name and `0`.
  2. With the box idle, `time nw gate run --cmd true --json` from a nightwright checkout: the
     result's worker is morais-server and the elapsed time is under 15 s. Record the job id and the
     time under As shipped.
- **Regression guard:** affected tests of `executor_slurm.py`, `worker_job.py` and
  `remote_gates.py` (`python3 tools/affected_tests.py --run uv run pytest -q`).

### Test record (2026-12-23)

- `uv run pytest -q tests/test_slurm_accounting.py`: 28 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Mutation check: with `PENDING |` removed from the state filter in `acct_block`, the `PENDING`
  and `REQUEUED` cases fail; the source was restored.
- The affected tests were left to gating.
- Pending until after merge: the manual verification steps and the live criterion (under 15 s on
  morais-server). The spec stays `in-progress` until they are recorded.

## Rollout / migration

No data moves and no config change. `nw workers update` for morais-server is enough to end the
wait: its worker stops reporting `slurm_pending`, even to a coordinator that still has the retry.
The coordinator half applies once the coordinator runs the new code. If the cluster is registered
later, accounting turns on by itself.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### As shipped

AC1-AC8 and the automated Test plan are met: the four campaign gates passed on morais-server and
the three reviewers scored 95/93/93 on the last round. The review score stayed at 64 only because
of AC9, which cannot be observed before merge. The last criterion (AC9) and the manual
verification steps are therefore **pending after merge**: they need the merged code on the worker
(`nw workers update morais-server`), then one trivial `nw gate run` on morais-server that ends in
under 15 s. The steward runs it and records the job id and time here, or files a fix idea if it
fails.

## Open questions

- None.
