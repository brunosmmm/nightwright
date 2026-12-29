---
id: SPEC-0866
title: "A runner restart does not wait for a close's gates on a server: the new runner adopts them"
short_title: "Restarts do not wait for remote closes"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
parent: SPEC-0651
source_idea: IDEA-2156
tags: [agentic, queue, scheduling]
---

## Context

On 2026-12-28, after a merge at 19:26, the runner drained for its restart and waited for the close of
`FIX-jerome`, whose close gates run on a server for about 35 minutes. No merge of any project could
start in that time.

[SPEC-0655](./0655-a-runner-restart-after-a-merge-does-not-wait-for.md),
[SPEC-0750](./0750-a-conflict-resolver-survives-a-runner-restart.md) and
[SPEC-0771](./0771-a-spec-writer-survives-a-runner-restart.md) made sentinel runs, cadence runs,
resolvers and spec writers survive a restart. A close still holds it:

- `StepPool.blocking_tasks` (`src/nightwright/agentic/queue.py`) excepts only a `gate` step attached
  to a remote job, and `StepPool.try_detach_all` claims only such a step.
- A close's remote gate already writes a job record with `tier: close`, but `remote_jobs.live_gate`
  reads only `tier: loop`, and `gates.settle_job` cancels the job when the run is interrupted.
- [SPEC-0678](./0678-spec-0229-code-changed-drain-starves-freshly.md) defers every `close` step in a
  draining tick.

## Goals / Non-goals

**Goals**
- A restart never waits for a close's gate run on a server.
- What the close does after its gates (base check, merge, push) starts only in the new runner, once.

**Non-goals**
- Closes whose gates run on the coordinator (no worker, `close_on_worker` off, or the local fall-back
  after a worker failure): they still hold the restart.
- A runner that cannot detach runs: unchanged.
- Making close gates shorter, or changing which tests a close runs.

## Decision

A close whose gates run on a server is detached like a loop gate. The old runner leaves the job
running and does nothing more for that close. The new runner runs the close step again from the start;
its worktree phase finds the live job, attaches to it instead of submitting one, and only then goes on
to the finish phase.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: A restart no longer waits for a close's tests on a server
    actors: [Old runner, Test server, New runner]
    steps:
      - {from: Old runner, to: Test server, says: starts the close's tests}
      - {at: Old runner, says: a merge brings new nw code}
      - {at: Old runner, says: "leaves the tests running, does not merge that work", mark: new}
      - {from: Old runner, to: New runner, says: restarts as}
      - {from: New runner, to: Test server, says: follows the same test run, mark: new}
      - {at: New runner, says: "after the tests pass, checks main and merges", mark: new}
```

## Design

Names are in `src/nightwright/agentic/` unless said otherwise. "Close record" is a `remote-jobs/`
record of `kind: gate` with `tier: close`.

### What the close record keeps

`close.prepare_close` passes the facts of its worktree phase through `gates.run_all` to
`remote_gates._run_async`, which stores them in the close record before the submit:

| Field | Value |
|---|---|
| `target_sha` | the base commit the worktree was rebased on |
| `pre_head` | the branch head before the first rebase (`commits_since_request` uses it) |
| `bind` | the submitted `payload["bind"]`, absent for `pr` / `draft-pr` |
| `gate_defs`, `reused` | the gate definitions of this run and the reused gate names |
| `events` | the events the worktree phase had collected before the gate |

`remote_jobs.live_close(cfg, cid)` returns the newest live close record; `live_gate` is unchanged.

### Detach

- `StepPool.blocking_tasks` also excepts a `close` step that `remote_gates.attached` reports, and
  `try_detach_all` claims it with the gate steps. The stop and crash sweep does the same.
- A close that is still waiting for a gate slot is claimable too: nothing runs yet, the wait ends and
  no job is submitted. A close that is uploading is waited for until it is attached.
- **A claim is final.** A claimed close reports detached even when the `done` frame has arrived, so
  `finish_close` never runs in the old process for it.
- `prepare_close` does not call `settle_job`'s cancel for a detached run. The record stays live in
  state `detached`. It returns an outcome marked detached, with the campaign still `CLOSING`.
- `_apply` handles that outcome, and the same outcome under a plain stop, without counting a close
  attempt, adding a gate event or changing the state.
- `nw queue restart` (`restart._parks`) does not park a `CLOSING` campaign that has a live close
  record.

### Adoption

The new runner treats a `CLOSING` campaign with a live close record as the running close of its
repository:

- `close_train` puts it at the head of its repository's train, whatever its `entered_at`.
- It is not deferred for exclusive re-gates, gate slot prediction or a held answer. `gates`' adopt
  path takes the gate slot again, as for a loop gate.

`_do_prepare_close` and `prepare_close` then run as usual, with these differences:

1. Before the first git step, and only in a worktree nightwright created (not a merge request, or
   `merge.own_worktree`), uncommitted changes to paths in the submitted gates' `writes:` lists are
   restored to `HEAD` (a new untracked file there is removed). In a requester's own worktree nothing
   is restored or deleted; a dirty tree parks `worktree_dirty` as today and the job is cancelled.
2. Both early red-base checks (`_do_prepare_close` and `prepare_close`) are skipped; `finish_close`
   makes its own check as today.
3. The record is adopted only if the rebased `HEAD` is its `head`, the base is its `target_sha`,
   `remote_gates.adoptable` holds and, for policy `merge`, it has a `bind`. Then `run_all` gets
   `adopt=record`, the record's seq, gate definitions, `reused`, `pre_head` and `events`, and
   `remote_gates.adopt` passes the record's `bind` to `_follow`.
4. Otherwise the job is cancelled, a note names why, and the gates run as a new close run. If git
   cannot say (`adoptable` returns `None`), the step is deferred to the next tick without counting a
   close attempt, and the job is left live.
5. A job that is lost, or whose worker is gone, is handled as a lost job inside a close run is today.

When the adopting worktree phase ends for any other reason before the record is adopted (merge policy,
spec guard, spec DoD, split check, dirty worktree, rebase conflict, not-docs-only, regenerate failure,
fix-forward weakening, or an error), the job is cancelled with a note naming why. Only a deferral
because git cannot say, and a new detach, leave it live.

Follow-up filing runs again in the new runner; it already skips keys it filed, as on any close retry.
A second restart detaches the adopted close the same way. A close record of a campaign whose state is
neither `CLOSING` nor `PARKED` is cancelled at the next tick. A `PARKED` campaign keeps its record: a
park from outside the close step (`nw queue park`) is a pause, and a resume to `CLOSING` can still use
the result, under the checks of step 3. A park raised by the adopting phase has already cancelled it.

## Alternatives considered

- **Save the whole `PreparedClose` and run only the finish phase in the new runner** - it needs a
  second path into `_apply`; the worktree phase is already safe to redo.
- **Keep the job of a close whose worktree phase parks** - nobody follows it, and it holds a gate
  slot on the server until a resume or an abandon.

## Acceptance criteria

- [x] A drain with a close attached to a remote job execs without waiting for it; the job is not
      cancelled, and the old runner merges and pushes nothing for that campaign, also when `done`
      arrived after the claim.
- [x] A close still waiting for a gate slot does not hold the restart.
- [x] The new runner attaches to the job without a second submit, then merges and pushes exactly
      once, with one gate event and one close attempt counted; also after two restarts.
- [x] The adopted run of a `merge` close is bound to the merged commit, and a merge request keeps its
      `commits_since_request`.
- [x] A changed base, `HEAD` or tree cancels the old job and runs the gates anew, and every other exit
      of an adopting worktree phase before adoption (a rebase conflict included) cancels it too;
      nothing is merged on the old result. A red base that arose meanwhile holds the merge in
      `finish_close`.
- [x] A file a gate `writes:` left changed in a worktree nightwright created does not stop adoption;
      in a requester's worktree no file is reverted.
- [x] No other close of that repository starts before the adopted one, also one that entered
      `CLOSING` earlier.
- [x] `nw queue stop` and `nw queue restart` leave a remote close job running and adoptable.
- [x] A live close record of a campaign that is neither `CLOSING` nor `PARKED` is cancelled.
- [x] (post-merge) A live restart leaves a remote close running. Check: a `stop` record of
      `runner.jsonl` with reason `code_changed` lists a close under `detached`, and that campaign then
      reaches `MERGED` with one close gate run.

## Test plan

- **Automated tests:** new `tests/test_remote_close_adopt.py`, with the module marker
  `pytestmark = pytest.mark.remote`, using a loopback worker and a real git repository: claim during
  the attach and during the slot wait, `done` after the claim, adoption to a merge and push (counting
  submits, merges and gate events), two restarts, bind and `commits_since_request`, moved base and
  changed tree, a moved base that conflicts and another non-adopting exit (both cancel the job), red
  base, `writes:` files in a nightwright worktree, an adopted requester's worktree with an uncommitted
  edit (kept, `worktree_dirty`, job cancelled), train order, stop and `nw queue restart`, a parked
  campaign keeping its record and the cancel of a stranded record.
- Extended or kept green: `tests/test_agentic_reexec.py`, `tests/test_remote_gates_detached.py`,
  `tests/test_agentic_close.py`, `tests/test_agentic_close_train.py`,
  `tests/test_agentic_close_inflight.py`, `tests/test_agentic_drain_signal.py`.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** the post-merge check.

### Test record (2026-12-28)

`tests/test_remote_close_adopt.py` (28 tests) passed.
`tests/test_agentic_reexec.py`, `tests/test_remote_gates_detached.py`, `tests/test_agentic_close.py`,
`tests/test_agentic_close_train.py`, `tests/test_agentic_close_inflight.py` and
`tests/test_agentic_drain_signal.py` passed (233). `python3 tools/test_tiers.py --check` exits 0.
The affected tests were left to gating.

- AC1: `tests/test_remote_close_adopt.py::test_new_runner_adopts_and_merges_once`, `tests/test_remote_close_adopt.py::test_done_in_hand_after_the_claim_is_not_finished_here`
- AC2: `tests/test_remote_close_adopt.py::test_slot_wait_is_claimed_without_a_submit_then_adoption_waits_again`
- AC3: `tests/test_remote_close_adopt.py::test_new_runner_adopts_and_merges_once` (one and two restarts)
- AC4: `tests/test_remote_close_adopt.py::test_new_runner_adopts_and_merges_once`, `tests/test_remote_close_adopt.py::test_merge_request_keeps_commits_since_request`
- AC5: `tests/test_remote_close_adopt.py::test_changed_base_or_head_cancels_and_gates_anew`, `tests/test_remote_close_adopt.py::test_changed_tree_is_not_adopted`,
  `tests/test_remote_close_adopt.py::test_conflicting_base_parks_and_cancels`, `tests/test_remote_close_adopt.py::test_other_exit_before_adoption_cancels`,
  `tests/test_remote_close_adopt.py::test_error_before_adoption_cancels`, `tests/test_remote_close_adopt.py::test_unbound_merge_job_is_not_adopted`,
  `tests/test_remote_close_adopt.py::test_red_base_that_arose_holds_in_finish`
- AC6: `tests/test_remote_close_adopt.py::test_writes_left_in_our_worktree_do_not_stop_adoption`,
  `tests/test_remote_close_adopt.py::test_requesters_worktree_is_never_reverted`, `tests/test_remote_close_adopt.py::test_restore_writes_keeps_other_paths`
- AC7: `tests/test_remote_close_adopt.py::test_adopted_close_heads_its_train`,
  `tests/test_remote_close_adopt.py::test_adopting_close_does_not_yield_to_an_exclusive_regate`,
  `tests/test_remote_close_adopt.py::test_adopting_close_is_not_skipped_for_a_held_answer`
- AC8: `tests/test_remote_close_adopt.py::test_stop_leaves_the_job_adoptable`, `tests/test_remote_close_adopt.py::test_restart_command_does_not_park_it`
- AC9: `tests/test_remote_close_adopt.py::test_parked_keeps_the_job_and_a_stranded_one_is_cancelled`

### Test record (2026-12-28, review fixes)

`tests/test_remote_close_adopt.py` passed (28). The merge-request test now moves `main` before the
first close, so it covers the stored `pre_head`. New: the two adoption exemptions (listed under AC7)
and `tests/test_remote_close_adopt.py::test_park_of_a_followed_close_keeps_the_job_and_merges_nothing`. Each of the four fails when
the code it covers is removed. The test helper now asserts that the close attached; before, a wait
that ran out went unnoticed. No production code changed.

### Test record (2026-12-28, gate fix)

The integration gate found one caller of `restart._parks` still passing one argument, in
`tests/test_queue_resume_update.py`; the call now passes the config, with the assertion unchanged.
`tests/test_queue_resume_update.py` passed (45).

### As shipped

- The facts the close record keeps go from `prepare_close` to the record as `close_facts`.
- `nw queue park` and the stranded-record cancel treat only a record with `target_sha` as the close
  step's: a `nw queue gates --tier close` debug record is left as before.
- Because `nw queue park` keeps a close's job, a park while a runner is following that job no longer
  interrupts it: the gates finish, and nothing is merged.
- A moved base is checked before a changed `HEAD`, so the note names the base.
- An adoption still waiting for its gate slot is claimable too.
- A detached or deferred close records only the follow-up filing's events in that runner.

## Rollout / migration

No migration. A close record written before this change has no `target_sha`, so it is not adopted;
such a close holds the last old runner as before.

## Split remainders

- IDEA-2175 — While a close holds a restart, shorter merges may go and the wait names its expected end — For
  closes that still hold the restart: `close_duration_s` (median duration of the project's newest
  close gate runs); `until` on close blocker rows, in `restart_wait_text` (expected end, overdue or
  end unknown) and in the lease `draining` info; and a draining tick that starts a close of another
  repository which has no running or live close, finds a gate slot free and is expected to end before
  the holding close. A `--docs-only` merge qualifies also when the hold's end is unknown or overdue.
  (needs: this)

## Post-merge checks

- AC10 — passed 2026-12-29 — IDEA-2156-20261228-e91d — a `stop` record of `runner.jsonl` with reason `code_changed` lists a close under `detached`, and that campaign then reaches `MERGED` with one close gate run. — evidence: runner.jsonl line 31735: a `stop` record at 2026-12-29T02:48:40, pid 4150735, reason `code_changed`, has `detached` of [{campaign IDEA-2219-20261229-d77f, run_ids []}, ...]. The `draining` record at line 31731 labels that entry `{"campaign": "IDEA-2219-20261229-d77f", "kind": "close"}`. The same close shows as a `runner_draining` event (id 28196) waiting on `kind: close`. This stop is after the merge commit e09034d6 (2026-12-28 22:07). The new runner started at 02:48:41 with code_sha 8200ecb1. Its tick at 02:49:10 re-listed the close as started: `{campaign IDEA-2219..., action close, state CLOSING}`. At 02:53:46 (line 31741) the campaign moved CLOSING -> MERGED, reason `closed`. The campaign ledger shows one close-tier gate event, gate_seq 2 (gate_seq 1 is the earlier loop gate): placement remote, worker morais-server, started 02:47:58, ok true, job id `IDEA-2219-20261229-d77f-gate-002-a1`. Only one attempt was made. The ledger then has one `close` event (mode merge, gates_seq 2) and `

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
