---
id: SPEC-0983
title: "Reviewers that start together must not fail on the git index lock"
status: done
owner: user
created: 2026-12-29
source_idea: IDEA-2397
parent: SPEC-0651
---

## Context

IDEA-2397. The reviewers of a campaign run at the same time and share one worktree. Before a reviewer
goes to a worker, `remote_personas._header` calls `remote_gates.cut`, which calls `commit_under_test`.
That runs `git stash create`. Git takes the worktree's `index.lock` for it when a file changed or its
recorded file times are stale. A clean tree needs no lock.

When two reviewers start within milliseconds, one git call finds the lock held and stops with
`Unable to create '…/index.lock': File exists`. Nothing tries again. The call raises
`RemoteFailure("bundle", …)`, the ledger gets a `worker_failed` event, and the reviewer runs on the
local machine. The worker was fine.

It shows as
`tests/test_remote_persona_limits.py::test_cap_of_two_across_two_workers_and_local_runs_two_at_once`
failing now and then with `{None, 'box'} == {'box', 'box2'}`: 4 of 12 single runs on main
(GATEJOB-5808).

## Goals / Non-goals

**Goals**
- Reviewers that start together all reach their workers.
- A snapshot survives another git process that holds the index lock for a moment.

**Non-goals**
- Removing a lock. Stale locks belong to SPEC-0244 (`gitops.clear_stale_index_lock`).
- Changing what a snapshot holds, or what happens after a real git failure.
- Changing the test named above. SPEC-0345 guarantees what it asserts.

## Decision

`commit_under_test` takes one snapshot at a time per worktree within the process. When git reports
that `index.lock` exists, it tries again for up to 5 seconds. Every other error, and a lock that
stays, fails as before.

## Design

All of it is in `src/nightwright/agentic/remote_gates.py`:

- `_snapshot_lock(worktree)` returns one `threading.Lock` per worktree, keyed by its real path, so two
  spellings of a path share a lock. Two worktrees never wait for each other.
- `commit_under_test` holds that lock while it works. All its callers gain from it: `cut` (gates and
  reviewers), `tree_under_test` (adoption checks) and `nw gate run`.
- `_stash_create(worktree)` runs `git stash create`. If git fails and names an existing `index.lock`,
  it waits `INDEX_LOCK_POLL_S` (0.1 s) and runs it again, until `INDEX_LOCK_WAIT_S` (5 s) has passed.
  The last result then goes through the same error handling as before.
- Git runs with `LC_ALL=C` here, so that "File exists" is not translated. The text is what tells a
  held lock from, for example, a folder without write permission.

The lock covers threads of one process. The retry covers other holders: a `git status` of a local
reviewer or of a person, or `nw gate run` in its own process.

**Other calls that take the index lock**

| Call | Covered | Why |
|---|---|---|
| `gate_jobs.py`, `nw gate run` | Yes | It calls `commit_under_test`. |
| `remote_personas._result_bundle` (`add -A`, `stash create`) | No | It works in the job's own checkout on the worker, after the run ended. Nothing shares it. |
| `remote_personas.write_back` (`stash create`) | No | It runs only for personas that write. Reviewers are always read-only, and a campaign has one step in flight, so no reviewer runs beside it. |
| `queue._save_worktree_changes` (`stash create`) | No | It runs in the spec review step, which is then that campaign's only step. |

## Alternatives considered

- **Only the retry** — reviewers of one process would still collide and depend on timing.
- **Only the lock in the process** — another git process can still hold `index.lock`.
- **A file lock shared by processes** — git itself and people's shells would not take it.
- **Checking that the lock file exists before a retry** — the holder may have finished in between, and
  the retry would then be skipped when it would work.

## Acceptance criteria

- [x] Two snapshots of one worktree that start together never run `git stash create` at the same time,
      and both return the right commit. Snapshots of two worktrees do not wait for each other.
- [x] A snapshot that finds `index.lock` held returns the right commit once the lock is released.
- [x] A lock that stays gives `RemoteFailure` with stage `bundle` and no cooldown after the bound, and
      the lock file is still there.
- [x] Any other git error fails at once, without a second try.
- [x] The test named in Context is unchanged and passes 24 of 24 single runs on the worker.

## Test plan

- **Automated tests**, in `tests/test_remote_gates.py`. The first three use real git in a linked
  worktree that has a changed file, or only stale file times. They are also run against the code
  without the fix, and must fail there.
  - `test_snapshot_waits_for_a_lock_that_is_released`
  - `test_snapshot_fails_when_the_lock_stays_and_keeps_it`
  - `test_two_snapshots_of_one_worktree_take_turns`
  - `test_snapshots_of_two_worktrees_do_not_wait_for_each_other`
  - `test_snapshot_does_not_retry_other_errors`
- **Manual verification:** 24 single runs of the test named in Context on the worker, before and
  after the fix.
- **Regression guard:** the project selection (`tools/affected_tests.py --guards`) and the remote test
  files that cover `remote_gates.py`, both on the worker.

### Results (2026-12-29)

- 24 single runs on the worker: 8 failed before the fix (GATEJOB-5814), 0 after it (GATEJOB-5820).
- Project selection: passed (GATEJOB-5821). Eleven remote test files: passed (GATEJOB-5822).
- Without the retry, the released-lock and staying-lock tests fail. Without the lock in the process,
  the take-turns test fails. The last two tests pass with and without the fix: they guard what must
  not change.

## Clock Log

Kept on IDEA-2397.

## Rollout / migration

None. The runner uses the change after its next restart.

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
