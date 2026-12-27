---
id: SPEC-0775
title: A resume updates a parked campaign's branch
short_title: "A resume updates the parked branch"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1858
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, resume]
depends_on: [SPEC-0768, SPEC-0668]
---

## Context

A parked campaign's branch falls behind the base.
[SPEC-0668](./0668-a-campaign-queued-after-another-dependency-starts.md) rebases it only when the
open step reopens the checkout. `nw queue resume` into an active state skips open, so the next
step runs on the old base until the close step rebases. SPEC-0668 records one case: a campaign 165
commits behind was resumed to `GATING` without the newer test gates. No command updates such a
branch, so the conductor either asks the user or merges the base by hand.

[SPEC-0768](./0768-no-command-updates-a-parked-campaign-s-branch.md) already refuses a resume on a
half-merged or wrongly dirty worktree. This spec is the second part of IDEA-1788.

## Goals / Non-goals

**Goals**
- After a resume, the state's own step runs on a branch that contains the current base.
- A conflict is handled by the same resolver, limits and cost cap as at close.
- No uncommitted work and no campaign commit is lost, and the ledger records the update.
- A review never covers a head that the update changed and no gate has seen.
- The conductor handles an update park without asking the user.

**Non-goals**
- Updating on a resume to `CLOSING` (the close step rebases) or `QUEUED` (the open step does,
  SPEC-0668).
- Campaigns of kind `merge`, `split`, `revert` or a red-main kind.
- Paths out of `PARKED` that are not a resume: the `config_invalid` recovery and the resume phase
  of `nw queue restart`. They keep an update that is already pending and request none.
- Running campaigns that were never parked.
- How a resolver run during a `GATING` update counts against the campaign limit (IDEA-1853).
- The verification of a resolution on a branch with a merge commit (IDEA-1859).

## Decision

A resume of an opened campaign into `SPEC_WRITING`, `SPEC_REVIEW`, `IMPLEMENTING`, `GATING`,
`REVIEWING` or `DIVERGENCE_TRIAGE` records `base_update` in the campaign state. While it is set,
the queue runs a step `update` before the state's own step: it brings the branch onto the current
base as the open step does, and hands a conflict to the close step's conflict resolver. A
`REVIEWING` campaign whose head changed is gated before it is reviewed. A failed update parks with
`resume_to` the state the campaign was in.

## Design

### Requesting the update

`queue.apply_resume` and `queue._waive_spec_review_finish` set `state["base_update"]`, in the same
locked write as the transition, when all of these hold:

- the target is one of the six states above;
- the kind is not `merge`, `split`, `revert` or in `RM.RED_KINDS`;
- the checkout is on disk (`<repo.worktree>/.git` exists).

Every `apply_resume` caller gets this: CLI, TUI, dashboard, federation, park judge, the queue's
automatic resumes and the advisory waiver. A resume that waits for a slot (`WAITING`) keeps the
record until the campaign enters the target.

`base_update` is `{from_head, resolve, resolve_attempts, resolve_failed,
resolve_last_verified}`. `from_head` is the worktree HEAD at the resume. A resume that finds a
`base_update` (an earlier attempt parked) keeps its `from_head` and clears the resolver fields, as
a new entry into `CLOSING` does. A transition to `CLOSING` or `QUEUED` clears the record. A park
keeps it. It is cleared by writing `None`, and is among the keys `_apply` copies.

### Planning and running

`plan_step` checks `base_update` after the park request and the terminal, `PARKED`, `QUEUED` and
`OPENING` cases, and before every per-state rule. In the six states it returns:

- `resolve` when `base_update.resolve` is set, with the same `_cap_blocks` check and
  `_resolver_allowance` as in `CLOSING`; a blocked run parks `cost_cap` with `resume_to` the state;
- otherwise `update`.

`update` has no persona. It runs where the open step runs.

### The update step

`update` declares the lease `busy` as the open step does (`_do_open`), with the same
`open_budget_s`, under the kind `update`, which is added to `queue.GUARDED_BUSY`. So
`nw queue stop` and `nw queue restart` wait for it (SPEC-0291). A runner that is killed hard
mid-rebase leaves the operation in place; step 1 then parks `open_failed`.

1. When the worktree has an unfinished git operation or unmerged files, or the campaign branch is
   not checked out there, fail. Nothing is aborted.
2. Resolve the start ref with `_open_start` (under `pr` and `draft-pr` this fetches).
3. When the branch lacks the start ref and tracked files have uncommitted changes, commit them
   (`git add -u`, message `nw(<id>): leftover changes before base update`) and record a `commit`
   event. Untracked files are left alone. A failed commit fails the step. A branch that is not
   behind keeps its changes uncommitted for the next implementer.
4. Rebase, run setup and regeneration, and set `repo.base_sha_at_open` as
   `_refresh_resumed_checkout` does (SPEC-0668 steps 2 to 5), including `merge.regenerate`, the
   implicit ledger entry and the emptying of `review_heads`. The helper is shared: it reports a
   conflict as data (paths, start ref, its sha, the pre-rebase head), which the open step still
   turns into its failure. Its rebase finding names the resume instead of the open.
5. On success set `repo.head` to the worktree HEAD and clear `base_update`. The state's own step
   is planned next. A branch that needed nothing is not rewritten.
6. When the state is `REVIEWING` and HEAD differs from `base_update.from_head`, transition to
   `GATING` instead. A green gate leads to `REVIEWING` and a fresh review; a red one takes the
   normal gate routing. A hand rebase made after a parked attempt counts as a changed head.

### Conflicts

A conflict is dispatched with `_dispatch_resolver`'s rules: `merge.resolver`,
`MAX_RESOLVE_ATTEMPTS`, `MAX_RESOLVE_RUNS`, the pinned target sha and `pre_head` (the head after
the leftover commit). The resolver record and its counters live in `base_update` during an update
and in `closing` at close. One helper returns that container, and dispatch, plan, run, apply,
`personas.resolve_context` and the cost allowance use it. Wherever the resolver path now names
`CLOSING` as the state to stay in or to resume to (verified, failed with budget left, usage pause,
step error, parks), it uses the campaign's current state.

After a verified resolution the next step is `update` again: it finds the branch current, or
rebases onto a base that moved, then runs setup and regeneration.

A running resolver survives a runner restart and is adopted as at close (SPEC-0750).
`restart._parks` does not park a campaign with `base_update.resolve`. Tick logic that takes a
`GATING` campaign to be waiting for its gate (re-gate ordering, gate slots) skips one whose next
step is `update` or `resolve`.

### Failures

All have `resume_to` the state the campaign was in.

| Case | Park |
|---|---|
| Conflict with the resolver opted out, or its budget spent by failed runs | `rebase_conflict` |
| `MAX_RESOLVE_RUNS` spent and the last run verified | `base_moving` (the automatic resumes of SPEC-0302 apply) |
| Leftover operation, wrong checkout, fetch, commit, other git failure, setup or regeneration | `open_failed` |

A project profile or config error keeps the `config_invalid` path. No new park reason, config key
or ledger event type.

### Skill

`skills/nw-conduct/SKILL.md` states:

- A branch behind the base on a parked campaign is updated by `nw queue resume`. The conductor
  resumes such a park on its own and never asks the user whether to bring the base in (decided by
  steward:Meta-Tools on 2026-12-27).
- The conductor, and any sub-agent it sends, never updates a campaign branch with raw
  `git merge`, `git rebase` or `git pull`. Finishing or aborting a leftover operation as SPEC-0768
  requires is still a repair.
- An open escalation that only asked about such a merge is withdrawn with
  `nw escalations withdraw`, and the campaign is resumed.
- A `rebase_conflict` or `base_moving` park is resumed to its `resume_to`, not always to
  `CLOSING`; both rows (`parked.rebase_conflict`, `parked.base_moving`) say that the park can also
  come from a base update in another state. The rows' other rules stay; an escalation is about the
  conflict's content.

## Alternatives considered

- **Rebase inside `nw queue resume`** — the command would block on fetch, setup and a resolver,
  and dashboard and federation resumes would time out.
- **Resume through `QUEUED` and the open step** — the open step picks the next state from the spec
  status, so the park's target would be lost, and a conflict there only parks.
- **Request the update only when the branch is behind at resume time** — the base can move while
  the campaign waits for a slot, and `pr` policies would need a fetch inside the resume.
- **Merge the base into the branch** — the close step would flatten the merge and replay the
  conflicts.

## Acceptance criteria

- [x] A resume of an opened campaign into each of the six states, also after a spec-review waiver,
      sets `base_update`, and the next planned step is `update`. The same holds after a wait for a
      slot.
- [x] A resume into `CLOSING` or `QUEUED`, of a `merge`, `split`, `revert` or red-main campaign, or
      without a checkout on disk, sets no `base_update` and behaves as before.
- [x] A behind branch is rebased before the state's step, keeps the campaign commits, runs setup
      and regeneration, sets `base_sha_at_open`, and the ledger holds a finding with the behind
      count and the old and new heads. Under `pr` it lands on the fetched `<remote>/<base>`.
- [x] A current branch is not rewritten, and setup does not run when `base_sha_at_open` equals the
      fork point.
- [x] On a behind branch, uncommitted tracked changes are committed before the rebase with a
      `commit` event, and untracked files are left as they were.
- [x] A conflict runs the resolver in the campaign's state; a verified result continues to that
      state's step with setup and regeneration done.
- [x] A conflict with the resolver opted out or failed out parks `rebase_conflict`, spent runs
      with a verified last one park `base_moving`, and the cost cap parks `cost_cap` under the
      same allowance as at close. Each has `resume_to` the state, and the branch is at the
      pre-rebase head.
- [x] A resolver running during an update is adopted by a new runner, and `nw queue restart` does
      not park that campaign. `nw queue stop` and `nw queue restart` wait for a running `update`
      step.
- [x] Leftover operation, failed fetch, failed setup and failed regeneration park `open_failed`
      with `resume_to` the state; the next resume runs setup and regeneration again.
- [x] A `REVIEWING` target whose head changed is gated and then reviewed, also when an earlier
      update attempt parked. An unchanged head goes straight to review.
- [x] `skills/nw-conduct/SKILL.md` states the four rules under *Skill*.

## Test plan

- **Automated tests:** `tests/test_queue_resume_update.py` (new,
  `pytestmark = pytest.mark.fast`), real git in temporary repos, a temporary data dir, a stubbed
  persona runner and a counted `_run_worktree_setup`:
  - each of the six targets, the spec-review waiver and a resume that waits for a slot: record set,
    `update` planned;
  - the excluded targets, kinds and a missing checkout: no record;
  - behind branch (rebase, setup, base sha, finding), current branch, `pr` policy with a bare
    remote;
  - leftover tracked and untracked files on behind and current branches;
  - conflict: verified resolution, `merge.resolver: false`, two failed runs, spent runs with a
    verified last one, cost cap, adoption by a new pool, restart parking;
  - leftover rebase, unreachable remote, setup and regeneration failing once then succeeding;
  - stop guard: while an `update` step runs (a blocking setup stub), the lease `busy` has kind
    `update` and `open_budget_s`, and `close_guard` returns it within the budget, so stop and
    restart wait;
  - `REVIEWING` with a changed head (gate, then review), after a parked attempt and a hand rebase,
    and with an unchanged head.
  `tests/test_skills.py` asserts the skill text. `tests/test_queue_conflict_resolve.py` covers
  the shared helper at open and at close and passes unchanged. Existing tests that resume a
  campaign with a real checkout and expect the state's step at once are updated for the `update`
  step. `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the tests use real git. Do not run them against the
  live `NW_DATA_DIR` or existing campaign worktrees.
- **Regression guard:** the SPEC-0668 open tests, the close-step resolver tests (SPEC-0221,
  SPEC-0303, SPEC-0750) and the SPEC-0768 refusal tests pass; the queue's gates run the fast, tui
  and integration suites.

### Test record (2026-12-27)

- `tests/test_queue_resume_update.py` (new): 35 passed.
- `tests/test_skills.py`, `tests/test_queue_conflict_resolve.py`, `tests/test_queue_resume_worktree.py`,
  the park, advisory-waiver and spec-writer families that share the changed helpers, and the test-tier
  and spec-lint tests: 909 passed.
- A wider run over the non-TUI test files that resume a campaign or name the open and resolver paths
  found tests that expected the state's step on the first tick. After the helper `run_update` was
  added for them, the six failing files were run again and passed.
- In one run `tests/test_history_fixture.py` (untouched) went over its 20 s module budget on a
  loaded machine.
- After the code review: `tests/test_queue_resume_update.py` and `tests/test_agentic_resolver.py`,
  148 passed. The untracked-file tests fail with the set-aside switched off.
- `python3 tools/test_tiers.py --check` exits 0.
- The TUI tier and the affected-test selection were left to gating. No manual verification before
  merge; no live data dir or campaign worktree was used.

### As shipped

- `tests/test_queue_resume_update.py` is marked `integration`, not `fast`: it takes about 55 s, over
  the 20 s module budget of a fast test (SPEC-0490).
- The skill says "raw git (`merge`, `rebase` or `pull`)": the SPEC-0234 test forbids the text
  `git merge` in the conductor skill, and that guard is kept.
- The skill limits the conductor's own resume to a park whose only open matter is bringing the base
  in; a park with another cause keeps its row (spec review finding).
- `_apply` copies `base_update` from `update` and `resolve` steps only, so the snapshot of a run that
  was already in flight cannot overwrite the record of a later resume.
- The leftover commit carries the project's `agents.commit_trailer`, as resolver commits do.
- Untracked files during a conflict (code review): the resolver path cleans the worktree, which at
  close is safe only because close requires a clean tree. During a base update `_do_resolve` copies
  the untracked, non-ignored files to `base_update_untracked/` in the campaign directory before the
  first clean, and puts them back when the step ends. So the resolver does not see them and cannot
  commit them. A detached run leaves them there for the adopting runner, and the next `update` also
  puts back any it finds. Nothing is overwritten: a file whose path now holds something else stays
  in the store, with a `major` finding that names it. The close step is unchanged.
- A current branch with uncommitted tracked changes gets setup but no regeneration, which would
  commit or refuse those changes. `base_sha_at_open` is then not recorded, so a later update runs
  both (code review).
- Effect on SPEC-0722: a park-judge resume also updates the branch. When that rebases a behind branch,
  a later undo of the judgement sees changes since the apply and parks `judgement_undone` (resume to
  `GATING`) instead of restoring the replaced park. The undo itself is unchanged. One regeneration
  test in `tests/test_park_rework.py` now brings its branch up to date first.

## Rollout / migration

No data migration and no config. It takes effect when the runner restarts on the new code. A state
without `base_update` behaves as before, so campaigns resumed earlier are not updated until their
next resume.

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
