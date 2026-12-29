---
id: SPEC-0866
title: "A runner restart does not wait for a close's gates on a server: the new runner adopts them"
short_title: "Restarts do not wait for remote closes"
status: proposed
owner: user
created: 2026-12-28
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
- While a close must hold the restart, a merge of another repository that is expected to finish
  sooner may still go.
- A restart wait caused by a close names the expected end.

**Non-goals**
- Closes whose gates run on the coordinator (no worker, `close_on_worker` off, or the local fall-back
  after a worker failure): they still hold the restart.
- A runner that cannot detach runs: unchanged.
- Making close gates shorter, or changing which tests a close runs.
- An expected end for restart blockers that are not closes (resolver, spec review, local gate).

## Decision

A close whose gates run on a server is detached like a loop gate. The old runner leaves the job
running and does nothing more for that close. The new runner runs the close step again from the start;
its worktree phase finds the live job, attaches to it instead of submitting one, and only then goes on
to the finish phase. While a close still holds a restart, a draining tick also starts closes of other
repositories that are expected to end before the hold does. The restart wait shows that expected end.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: A restart no longer waits for a close's tests on a server
    actors: [Old runner, Test server, New runner]
    steps:
      - {from: Old runner, to: Test server, says: starts the close's tests}
      - {at: Old runner, says: a merge brings new nw code}
      - {at: Old runner, says: "leaves the tests running, merges nothing", mark: new}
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

1. Before the first git step, uncommitted changes to paths in the submitted gates' `writes:` lists are
   restored to `HEAD`.
2. The early red-base check is skipped; `finish_close` makes its own check as today.
3. The record is adopted only if the rebased `HEAD` is its `head`, the base is its `target_sha`,
   `remote_gates.adoptable` holds and, for policy `merge`, it has a `bind`. Then `run_all` gets
   `adopt=record`, the record's seq, gate definitions, `reused`, `pre_head` and `events`, and
   `remote_gates.adopt` passes the record's `bind` to `_follow`.
4. Otherwise the job is cancelled, a note names why, and the gates run as a new close run. If git
   cannot say (`adoptable` returns `None`), the step is deferred to the next tick and the job is left
   live.
5. A job that is lost, or whose worker is gone, is handled as a lost job inside a close run is today.

Follow-up filing runs again in the new runner; it already skips keys it filed, as on any close retry.
A second restart detaches the adopted close the same way. A close record of a campaign whose state is
neither `CLOSING` nor `PARKED` is cancelled at the next tick.

### Expected end

`close_duration_s(cfg, project)` is the median `duration_s` of the `gate` events named by the
`gates_seq` of the project's 10 newest `close` events, or `None` when there is none. The runner
computes it at most once per project per drain.

A blocking close is expected to end at its start plus that value. The start is the close record's
submit time, or for a coordinator close the time the pool started the step. `_restart_blockers` rows
of kind `close` carry `until`, and `restart_wait_text` renders
`waiting for the runner restart, blocked by the close of X (expected until 21:05)`, with
`, overdue` after the time once it has passed, or `(end unknown)`. The same rows go into the lease's
`draining` info.

### Shorter merges during a hold

In a draining tick, a `close` step starts instead of being deferred only if all hold:

- the SPEC-0678 window is open and a close is among the blockers;
- its repository has no running close and no live close record;
- its expected duration is at most the time left until the latest expected end of the blocking
  closes. A `--docs-only` merge counts as 0. An unknown duration or an unknown end does not qualify,
  except for a `--docs-only` merge;
- if it runs gates, a gate slot is free for it at once (`drain_slots.take`, the close's side).

Every other close stays deferred. A started one is an ordinary close: if it is still attached to a
server when the hold ends, it is claimed like any other.

## Alternatives considered

- **Save the whole `PreparedClose` and run only the finish phase in the new runner** - it needs a
  second path into `_apply`; the worktree phase is already safe to redo.
- **Start every close in a draining tick, since a remote one can be detached** - a close that falls
  back to the coordinator would lengthen the hold with no bound on it.
- **Merge the holding repository's shorter closes first** - they would move the base and make the long
  close run its gates again.

## Acceptance criteria

- [ ] A drain with a close attached to a remote job execs without waiting for it; the job is not
      cancelled, and the old runner merges and pushes nothing for that campaign, also when `done`
      arrived after the claim.
- [ ] A close still waiting for a gate slot does not hold the restart.
- [ ] The new runner attaches to the job without a second submit, then merges and pushes exactly
      once, with one gate event and one close attempt counted; also after two restarts.
- [ ] The adopted run of a `merge` close is bound to the merged commit, and a merge request keeps its
      `commits_since_request`.
- [ ] A changed base, `HEAD` or tree cancels the old job and runs the gates anew; nothing is merged on
      the old result. A red base that arose meanwhile holds the merge in `finish_close`.
- [ ] A file a gate `writes:` left changed in the worktree does not stop adoption.
- [ ] No other close of that repository starts before the adopted one, also one that entered
      `CLOSING` earlier.
- [ ] `nw queue stop` and `nw queue restart` leave a remote close job running and adoptable.
- [ ] A live close record of a campaign that is neither `CLOSING` nor `PARKED` is cancelled.
- [ ] While a close holds the restart, a close of another repository that is expected to end sooner
      starts and merges; a longer one, one with unknown duration and one of the holding repository
      stay deferred.
- [ ] The restart wait of a deferred campaign names the holding close and its expected end, `overdue`
      or `end unknown`.
- [ ] (post-merge) A live restart leaves a remote close running. Check: a `stop` record of
      `runner.jsonl` with reason `code_changed` lists a close under `detached`, and that campaign then
      reaches `MERGED` with one close gate run.

## Test plan

- **Automated tests:** new `tests/test_remote_close_adopt.py`, with the module marker
  `pytestmark = pytest.mark.remote`, using a loopback worker and a real git repository: claim during
  the attach and during the slot wait, `done` after the claim, adoption to a merge and push (counting
  submits, merges and gate events), two restarts, bind and `commits_since_request`, moved base and
  changed tree, red base, `writes:` files, train order, stop and `nw queue restart`, and the cancel of
  a stranded record.
- The same file covers the draining tick (shorter, longer, unknown, docs-only, same repository, no
  free slot), `close_duration_s` and the wait text.
- Extended or kept green: `tests/test_agentic_reexec.py`, `tests/test_remote_gates_detached.py`,
  `tests/test_agentic_close.py`, `tests/test_agentic_close_train.py`,
  `tests/test_agentic_close_inflight.py`, `tests/test_agentic_drain_signal.py`.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** the post-merge check.

## Rollout / migration

No migration. A close record written before this change has no `target_sha`, so it is not adopted;
such a close holds the last old runner as before.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
