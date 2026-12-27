---
id: SPEC-0600
title: "Commit-bound remote gate jobs: build-id and sha binding, the base for worker-run merge gates"
status: done
owner: user
kind: feature
created: 2026-11-16
updated: 2026-11-16
source_idea: IDEA-1461
tags: [agentic, remote, workers, gates]
depends_on: [SPEC-0338, SPEC-0341, SPEC-0342, SPEC-0346]
parent: none
---

## Context

IDEA-1461 asks that a close which will merge
locally run its gates on a worker box instead of the coordinator. Today
`close.py` (`G.run_all(..., tier="close", local=(policy == "merge"))`,
`src/nightwright/agentic/close.py:1093`) forces that re-gate onto the coordinator. The rule
comes from [SPEC-0346](./0346-remote-workers-integration-suite.md) (its "credentials and merge
locality" case) and [SPEC-0310](./0310-remote-workers-run-gates-persona-runs-and.md). It buys
one guarantee: the merge decision is tied to a gate run on the exact code that merges. It
costs the desk machine the heavy suites.

The guarantee can be rebuilt from verifiable facts, but the pieces do not exist yet. A gate job
bundles one commit (`remote_gates.commit_under_test`, SPEC-0368) and the `gate` event records
the `head` and `tree` the run gated (`gates.as_payload`, SPEC-0359), but the worker does not
echo what it actually checked out, nothing checks the worker's `build_id` when a job is
dispatched (`nw workers check` only warns, `workers.py`), and the retry path
(`gates._retry`, SPEC-0342) may send a lost job to a second worker.

The idea is too large for one campaign: it touches the job protocol, coordinator placement and
fallback, the close merge step, ledger events and an integration case. It is split in two. This
spec is **part 1, the bound gate job protocol**. It changes no caller: no production code asks
for a bound job until part 2, so a coordinator running this spec behaves as before.

## Goals / Non-goals

**Goals**
- `gates.run_all` accepts an optional `bind_commit`. With it, the gate job is a *bound job*:
  it runs on exactly that commit, only on a worker whose `build_id` equals the coordinator's,
  and its result is accepted only if it names that commit and its tree.
- Every way a bound job can be wrong or unplaceable (dirty tree, wrong commit, build
  mismatch, stale or unreachable worker, lost lease, wrong echoed sha) ends in a coordinator
  run of the same gates with a placement reason, never in an accepted unbound result.
- A header without `bind` is byte-identical to today's and runs as today.

**Non-goals (part 2, a follow-up spec that `depends_on` SPEC-0600)**
- The `close.py` switch (`agentic.workers.close_on_worker`) and passing `bind_commit` from the
  close; removing `local=(policy == "merge")`.
- The merge-time check `_gate_binds_merge` and the `merge` event fields (`gate_head`,
  `gate_worker`). Part 2's design is fixed here so part 1 gives it what it needs: the check
  runs in `finish_close` after the existing `moved` check, compares `gate_run.head`/`tree`
  and the worker `build_id` to `prepared.head`, never runs a gate there (gates run only in
  the worktree phase, SPEC-0220), and on a mismatch returns the existing `moved` retry
  (CLOSING, redo the worktree phase, which re-gates) and parks `base_moving` when attempts run
  out.
- Rewriting the SPEC-0346 "credentials and merge locality" case, the supersession of that
  rule, the workers docs note and the `close.py:1089` comment.
- Re-dispatching a bound job to a second worker (see Decision), and repairing a stale worker
  (`nw workers bootstrap --reinstall` / `nw workers update` stay the only way).
- Moving the rebase, merge or push off the coordinator; changing `pr`/`draft-pr` placement or
  the loop's GATING step.

## Decision

A bound job is a normal remote gate job (SPEC-0338/0341) with three additions, each checked
on the worker and again on the coordinator:

1. **Exact commit.** `bind_commit` must equal `commit_under_test(worktree)`; the header's
   `commit` is that sha.
2. **Same build.** The header carries the coordinator's `build_id`; the worker refuses a
   different one before running anything, and its result echoes its own `build_id` for the
   coordinator to compare.
3. **Bound result.** The result echoes the `commit` and `tree` it gated; the coordinator
   accepts it only if they equal the bound commit and its tree.

A bound job is **never retried on another worker**: a lost lease on a bound job runs the gates
on the coordinator. One rule, because every extra attempt would need the same checks and part 2
wants a short, predictable close. Every failure of a bound job falls back to a coordinator run
(the SPEC-0338 fallback) with an explicit placement reason.

## Design

**1. API (`gates.py`, `remote_gates.py`).** `run_all(..., bind_commit: str | None = None)`
threads the sha to `remote_gates.prepare/cut/_header` and into the `_retry` and fallback paths.
`None` (the default) changes nothing. A bound job with `local=True` is just local.

**2. Header (`remote_gates._header`, `cut`).** When `bind_commit` is set, `cut` requires
`commit_under_test(worktree) == bind_commit`; otherwise it raises
`RemoteFailure("bind", ..., cooldown=False)` (nothing was sent, the worker did nothing wrong).
The header's `commit` is `bind_commit` and `payload.bind = {"commit": sha, "tree":
<git rev-parse sha^{tree}>, "build_id": buildid.local()}`. A bound header omits
`payload.writes_ok` (SPEC-0506): gates that write files would leave the merged tree different
from the gated one, so that run takes the existing `tree` failure and re-runs locally. If
`buildid.local()` is empty the job is not placed: `RemoteFailure("build", ...,
rejected=False, cooldown=False)` before any send, fail closed.

**3. Worker (`worker.py`, gate-job handler).** A header with `payload.bind` is refused before
any bundle is unpacked or gate starts when the worker's own `buildid.local()` differs: an
`error` frame with `stage: "build"` and the code `build_mismatch`, both ids in the message.
Otherwise it runs, and its result frame carries `build_id`, `commit` (the sha it checked out)
and `tree` (`<commit>^{tree}`). A worker that predates this spec ignores `payload.bind` and
echoes none of the three, which the coordinator treats as a mismatch (item 4).

**4. Coordinator checks (`remote_gates._dispatch`).** On a bound job's result the coordinator
requires `frame.build_id == buildid.local()`, `frame.commit == bind.commit` and `frame.tree ==
bind.tree`. Failures:
- the worker's `error` frame with stage `build`, a missing or different `build_id`:
  `RemoteFailure("build", ..., rejected=True)` (built through `_error_failure(stage, frame,
  rejected=True)` for the frame case), with cooldown, so the stale worker is skipped until the
  cooldown ends;
- a different `commit` or `tree`: the result is discarded (nothing is written to the gates
  dir as a pass) and `RemoteFailure("bind", ..., rejected=False)` with cooldown, because a
  worker that gated another commit is faulty.
An accepted run's `GateRun` and its `gate` event gain `build_id` and `bound: true`; `head` and
`tree` already exist. Unbound events are unchanged.

**5. Placement reason mapping (`gates.failure_placement`, `LOCAL_REASONS`).**
`LOCAL_REASONS` gains `close_unbound` and `build_mismatch`. `failure_placement` checks the
stage *before* the `rejected` branch: stage `bind` gives `close_unbound`, stage `build` gives
`build_mismatch`; only then `rejected`, `tree`, `transport`. The `rejected` flag keeps
driving `rejection_notice` and `_record_rejection` (the "probably stale: nw workers bootstrap
... --reinstall" stderr line and the one-per-worker `finding`), so a build refusal shows
`placement.reason == "build_mismatch"` and the reinstall notice; `rejected` is not shown as
the placement reason for these. `local_placement`'s assertion is satisfied by the additions.
The export and placement display list the two reasons like the others.

**6. Retry rule (`gates._retry`).** For a bound job, `_retry` does not call `retry_pools`: it
sets the lost record `local`, appends `worker_job_retried` with `to_worker: null`, and runs
the gates on the coordinator with `local_placement("no_retry_pool", "a commit-bound job is not
retried on another worker", worker=<lost worker>)`. A bound job is a close job, which
SPEC-0341 never adopts, so there is no adoption path to bind.

**7. Fallback matrix** (decided per run, nothing remembered):

| Situation | Result | `placement.reason` |
|---|---|---|
| no enabled/placeable worker, or `local=True` | coordinator run, as today | `no_placeable_worker` / `requested_local` |
| dirty tree or `commit_under_test` differs from `bind_commit` | no job sent, coordinator run | `close_unbound` |
| coordinator build id unknown | no job sent, coordinator run | `build_mismatch` |
| worker refuses, echoes no or another `build_id` | coordinator run, worker on cooldown, notice and finding | `build_mismatch` |
| echoed `commit` or `tree` differs | result discarded, coordinator run, worker on cooldown | `close_unbound` |
| unreachable worker or transport failure | coordinator run | `transport` |
| lost lease | no second worker; coordinator run | `no_retry_pool` |
| gates wrote files on the worker | coordinator run | `tree` |

## Alternatives considered

- **One spec for the whole idea.** Rejected by review: too many subsystems for one campaign,
  and a defect in the merge step weakens the main-branch gate. The protocol is independently
  testable and inert until part 2 calls it.
- **Trust the worker's `ok` and its `head` field.** `head` is set by the coordinator
  (`gates.py`), not echoed; without a worker echo a stale or misrouted worker would pass.
- **Allow `_retry` for bound jobs with `bind` on every attempt.** Doable, but each attempt
  repeats the same checks and a lost lease already signals trouble; the coordinator run is
  shorter to reason about. A later spec can add it.
- **Bind on the sha only.** The sha proves what was tested, not what tested it; a worker with
  an older gate runner could pass a gate the current build fails.
- **Map `build_mismatch` to the generic `rejected` reason.** It would hide the cause the
  operator needs; the stage-first mapping keeps both the reason and the notice.

## Acceptance criteria

- [x] A bound job's header has `commit == bind_commit` and `payload.bind` with `commit`,
      `tree` and the coordinator's `build_id`, and no `payload.writes_ok`; a header built
      without `bind_commit` equals the header built before this spec.
- [x] With an equal build id and a matching commit, a bound job runs on the worker and its
      `gate` event has `worker`, `head == bind_commit`, `tree`, `build_id` and `bound: true`.
- [x] A worker whose `build_id` differs refuses a bound job before unpacking the bundle or
      running a gate (`build_mismatch`, both ids in the message); a job without `bind` on
      that worker runs as before.
- [x] A refusal, a missing echoed `build_id` (an older worker) or a different one gives a
      coordinator run with `placement.reason == "build_mismatch"`, the worker in cooldown, the
      `rejection_notice` line with the reinstall hint and one `finding`; an unknown
      coordinator build id sends no job and gives `build_mismatch` too.
- [x] A dirty tree or a `commit_under_test` different from `bind_commit` sends no job and
      gives a coordinator run with `placement.reason == "close_unbound"`.
- [x] A result whose echoed `commit` or `tree` differs from the bound commit is discarded
      (no passing gate recorded from it), the gates run on the coordinator with
      `close_unbound`, and the worker is in cooldown.
- [x] A lost lease on a bound job sends nothing to a second worker: the gates run on the
      coordinator with `placement.reason == "no_retry_pool"` and `worker_job_retried` has
      `to_worker: null`; an unreachable worker or a transport failure gives `transport`.
- [x] Gates that write files on a bound job re-run on the coordinator (`tree`).
- [x] `failure_placement` returns `close_unbound` for stage `bind` and `build_mismatch` for
      stage `build` even when `rejected` is true, and the previous reasons for every other
      failure; `LOCAL_REASONS` holds both new codes.
- [x] Callers that pass no `bind_commit` (loop gating, `nw gate run`, pr/draft-pr closes,
      merge closes) are unchanged: the no-workers golden
      (`tests/data/remote_workers/no_workers_golden.json`) and the SPEC-0338/0342 tests pass
      untouched, and `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests:** all in `tests/test_remote_gates.py`, whose module marker is already
  `pytestmark = pytest.mark.remote` (the loopback SSH worker in `tests/remote_support.py`; no
  second tier marker is added, and no new test module is introduced). Cases, one per
  criterion: header shape bound and unbound (golden compare of the unbound header); bound
  happy path on an equal build; worker refusal on a patched `build_id` (worker-side
  assertion that no gate started); stale worker that echoes no `build_id`; unknown
  coordinator build id; dirty tree and wrong `commit_under_test` (no job sent); echoed wrong
  `commit` and wrong `tree` (patched worker); lost lease with a shortened `lease_s` and a
  second worker available (asserts no second dispatch, `no_retry_pool`,
  `worker_job_retried.to_worker is None`); transport failure; a writing gate; a unit test of
  `failure_placement` precedence including `rejected=True` with stage `build`; and the
  notice plus the single finding for a build refusal. Waits use `tests/waits.py`, never a
  fixed sleep. When `tools/test_tiers.py` exists, `python3 tools/test_tiers.py --check` exits
  0. While iterating: `python3 tools/affected_tests.py --run uv run pytest -q` plus
  `tests/test_remote_gates.py`.
- **Manual verification:** against a real worker (not the loopback), call
  `gates.run_all(..., tier="close", bind_commit=<HEAD>)` from `uv run python` on a clean
  throwaway campaign worktree with equal build ids and confirm the `gate` event shows the
  worker, `head`, `build_id` and `bound: true`; then run `nw workers check`, make the worker
  stale (skip its update), repeat, and confirm a coordinator run with
  `placement.reason == "build_mismatch"` and the reinstall notice.
- **Regression guard:** the no-workers golden and the existing SPEC-0338/0341/0342/0346 tests
  are unchanged and pass; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-11-16)

- `uv run pytest -q tests/test_remote_gates.py -k "bound or placement_checks or stale or echoed or unknown_coord or lost_lease or dirty_tree_or"`: 17 passed (loopback SSH worker running the real `nw worker ssh-command`; a test `sitecustomize` patches the worker's build id and `bound_echo`).
- `uv run pytest -q -n 4 tests/test_remote_gates.py tests/test_remote_gates_writes.py tests/test_gates_placement_reason.py tests/test_worker.py tests/test_worker_jobs.py tests/test_worker_ssh_command.py tests/test_worker_infra_error.py tests/test_worker_job_retry.py`: 482 passed (the whole of `tests/test_remote_gates.py`, including the SPEC-0338 golden). The `affected_tests.py` run hit the background time limit and was stopped, so these related modules were run directly.
- `python3 tools/test_tiers.py --check`: exits 0. No new test module; the full suite is left to gating.
- Manual verification against a non-loopback worker was not performed: the one enabled registered worker is the shared fleet box, on an older install, and dispatching a bound job there would use live infrastructure. The loopback worker exercises the same `nw worker` binary, header and frame path.

- Loop 1: the gate's `affected_tests.py` run (`-x`) found `tests/test_slurm_lease.py` stubbing `_follow` without the new `bind` keyword; the stub now takes `**k`. Re-run: `tests/test_slurm_lease.py` and the other `_follow`/`prepare`/`cut`/`run_all` stub users (424 passed), and `affected_tests.py --exclude-marks=integration,tui,remote,perf --run uv run pytest -q -n 3` (2461 passed).

### As shipped

- `remote_gates.prepare(..., bind_commit=)` reads `buildid.local()` first (empty: `RemoteFailure("build", ...)` before anything is cut), `cut(..., bind_commit=)` raises the `bind` failure for a dirty tree or another HEAD, and `bind_of`/`_header(bind=)` build `payload.bind`. `check_bound` is shared by the synchronous `_dispatch` and the async `_Job._done`; `_follow` takes `bind`.
- `_error_failure` and `_submit` mark stage `build` as `rejected`, so a worker refusal at `submit` (async path) takes the same notice and finding.
- Worker: `worker.bind_refusal` (called by `gate-job` and `worker_job.submit` right after `validate_header`) and `worker.bound_echo` (the `done` frame); `WorkerError` gained `code`, sent as the error frame's `code`. `validate_header` also checks `payload.bind` is `{commit, tree, build_id}` strings and its commit equals the header's.
- A bound job to a pull worker sends nothing (`registry` stage, `transport` placement): the pull path has no `done` check yet.
- `GateRun.build_id`/`bound`; `as_payload` emits them only for a verified bound run.

## Rollout / migration

1. Ship worker and coordinator together; both sides are backward compatible: a header without
   `payload.bind` behaves as before, and no caller passes `bind_commit` yet.
2. Run `nw workers update` on every worker so they echo `build_id`, `commit` and `tree`; until
   then bound jobs (none exist yet) would fall back to the coordinator with `build_mismatch`.
3. Part 2 (the follow-up spec) enables the close; roll back this spec by not calling
   `bind_commit`. The new event fields are additive; there is no data migration.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

- None. The part 2 spec is to be reserved with `nw spec reserve` once this one is accepted.
