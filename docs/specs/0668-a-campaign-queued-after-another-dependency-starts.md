---
id: SPEC-0668
title: A campaign that reopens its existing checkout rebases it onto the current base before the next step
short_title: "Rebase a waiting campaign on release"
status: done
kind: feature
owner: user
source_idea: IDEA-1173
created: 2026-12-25
updated: 2026-12-25
parent: SPEC-0651
---

## Context

A campaign can start (it gets a branch and a worktree), park, and then be queued again behind
another one with `after` or `depends_on`. When the dependency merges, admission moves it to
OPENING. [SPEC-0463](./0463-periodic-deterministic-resolution-of-queue.md) §5 then resumes the
existing checkout as it is: `_do_open_unwrapped` (`src/nightwright/agentic/queue.py`) skips
`worktree_add` and never looks at the base. The next step runs on a tree that does not contain
the work the campaign waited for.

IDEA-889 (SPEC-0412) hit this on 2026-11-10. Its ledger reads `resumed into existing worktree →
IMPLEMENTING` at 12:26 and parks `implementer_blocked` a minute later, three blocked runs in a
row, on a missing `history.py` that SPEC-0472 had already landed. The branch was 487 commits
behind main, and was rebased by hand.

A campaign that never opened is not affected: it gets a new branch from the current base. The
base is only rebased in at the close step, which is too late for the implementer.

## Goals / Non-goals

**Goals**
- A campaign released from a dependency wait runs its next step on a tree that contains the
  current base, including the dependency's commits.
- The rebase is deterministic, keeps every campaign commit, and never discards uncommitted work.
- When the rebase cannot be done, the campaign parks with the reason and the branch is unchanged.
  When setup or regeneration fails after a rebase, the rebased branch is kept and the next open
  runs both again.

**Non-goals**
- Recreating the worktree from the base. It would lose the accepted spec and implementer commits.
- Dispatching the conflict resolver persona (SPEC-0221) at open. A conflict here parks and is
  resolved by whoever handles the park.
- Rebasing a campaign that goes from PARKED straight into an active state (see *Split
  remainders*), or one that is running.
- Changing the close step, merge requests, split, revert or red-main campaigns.
- Changing the spec-change guard (SPEC-0186). A base edit to the campaign's own spec is reported
  at close as it is today, when the close rebase brings it in.

## Decision

When the open step resumes an existing checkout and the branch does not contain the start ref
(`_open_start`: the local base under the `merge` policy, the fetched `<remote>/<base>` under
`pr` and `draft-pr`), it rebases the branch onto that ref before it reads the spec status and
picks the next state.

The trigger is "the branch is behind", not "a dependency was recorded". Admission is the only
place `after` and `depends_on` are waited on, so every released dependency wait passes through
open, and any other re-queued campaign with a stale branch gets the same treatment. This amends
SPEC-0463 §5.

## Design

All changes are in the existing-checkout branch of `_do_open_unwrapped` and a helper next to it
in `queue.py`. It applies to the same campaigns as SPEC-0463 §5 (not `merge`, `split`, `revert`
or red-main kinds).

1. **Leftover rebase.** Before the `worktree_for_branch` lookup: if the planned worktree exists
   and `gitops.rebase_in_progress` is true, fail the open with a detail naming the worktree and
   saying to finish the rebase or run `git rebase --abort`, then resume. Do not abort it: it may
   be a hand resolution. (A worktree in the middle of a rebase is detached, so without this check
   the open would fall through to `worktree_add` and report only that the path exists.)
2. **Target.** `target_sha = rev_parse(root, _open_start(root, pcfg, base))`, now computed on
   every resume. A failed fetch fails the open, as for a new branch.
3. **Behind test.** If `gitops.is_ancestor(root, target_sha, branch)`, there is nothing to
   rebase. Go to step 5.
4. **Rebase.**
   - If the worktree has uncommitted changes to tracked files (`is_clean` without untracked),
     fail the open and list the paths. No stash, no auto-commit, no reset.
   - Call `gitops.rebase(worktree, target_sha, regenerate=CL.effective_regenerate(mcfg,
     worktree))`, so generated files such as `docs/LEDGER.md` regenerate as they do at close.
   - On a conflict (`gitops.rebase` has already aborted and checked HEAD), fail the open. The
     detail names the start ref, its short sha, the conflicted paths and the worktree, and says
     to rebase there and resume. Any other git failure, such as an untracked file in the way,
     fails the open with git's output.
   - Immediately after `gitops.rebase` succeeds, add an info finding (`persona: queue`,
     `gate: rebase`) to `res.events_before` with the start ref, its sha, the number of commits
     the branch was behind and the old and new heads, so the rewrite is recorded even when a
     later step fails. Clear `repo.base_sha_at_open`, so step 5 runs even if an older resume
     had recorded the start ref's sha for a branch that did not contain it.
5. **Setup, regeneration and base sha.** `fork = merge_base(worktree, "HEAD", target_sha)`. When
   `repo.base_sha_at_open` differs from `fork` (including unset), run the `worktrees.setup`
   commands, then `CL._regenerate_after_rebase(worktree,
   CL.effective_regenerate(mcfg, worktree), res.events_before, state["id"])`; a setup failure or
   a returned problem fails the open. Only after both succeed set `repo.base_sha_at_open = fork`.
   Otherwise skip both, and setup stays skipped as in SPEC-0463. A rebase therefore reruns setup
   (dependencies may have changed), and a setup or regeneration that failed or was interrupted
   runs again on the next open.
6. **Continue** as today: `repo.head`, `worktree_resume_state` (reading the spec from the rebased
   tree) and the `spec_at_open` snapshot handling.

A failed open uses the existing path: park `open_failed` with `resume_to: QUEUED`, worktree and
branch kept. No new park reason, state, config key or ledger event type.

## Alternatives considered

- **Rebase the dependents when the dependency merges** — touches campaigns that are not running
  and may still wait on a second dependency, and goes stale again before they start. Rebasing at
  open uses the base at the moment work resumes.
- **Merge the base into the branch** — no history rewrite, but the close step rebases anyway and
  would flatten the merge, replaying any conflict resolution.
- **Recreate the worktree from the base** — loses campaign commits.
- **Trigger only for campaigns with `after` or `depends_on`** — more code, and it leaves other
  re-queued stale branches broken.
- **A new `stale_branch` park reason with resolver dispatch** — more queue surface for a case the
  `open_failed` handling already covers.

## Acceptance criteria

- [x] AC1: Opening an existing checkout whose branch lacks the start ref leaves the branch
      containing it, keeps the campaign's commits, and resumes to the state SPEC-0463 gives.
- [x] AC2: A campaign blocked by `after` on another campaign, once that one is MERGED, is
      admitted and opened with the merged files present in its worktree.
- [x] AC3: Under the `pr` policy the branch is rebased onto the fetched `<remote>/<base>`, and the
      local base branch is not changed.
- [x] AC4: A branch that already contains the start ref is not rewritten, and setup does not run
      when `base_sha_at_open` equals the fork point.
- [x] AC5: After a rebase, setup runs, `base_sha_at_open` is the start ref's sha and an info
      finding records the behind count and the old and new heads.
- [x] AC6: A rebase conflict parks `open_failed` with `resume_to: QUEUED`, names the conflicted
      paths, and leaves HEAD unchanged with no rebase in progress.
- [x] AC7: Uncommitted tracked changes on a behind branch park `open_failed`, name the paths, and
      leave the changes and HEAD as they were.
- [x] AC8: A conflict only in a declared generated file is regenerated and the open succeeds; a
      generated file left stale by the rebase is committed; a failing regenerate command parks
      `open_failed`, and the next open runs the regeneration again.
- [x] AC9: A rebase already in progress in the planned worktree parks `open_failed` with the
      recovery text and is not aborted.
- [x] AC10: A setup failure after a rebase parks, and the next open runs setup again.

## Test plan

- **Automated tests:** extend `tests/test_queue_conflict_resolve.py` (the SPEC-0463 resume tests;
  it already has its one tier marker, `fast`, so no tier is added). Real git in a temp repo, a
  temp data dir, `_run_worktree_setup` stubbed to count calls:
  - behind branch with a committed accepted spec and a new file on main: rebased, file present,
    IMPLEMENTING, setup once, `base_sha_at_open`, finding (AC1, AC5);
  - `after` a campaign: not ready while unmerged; after the commit on main and MERGED state,
    ready, opened, file present (AC2);
  - `pr` policy with a bare remote ahead of the local base (AC3);
  - the existing `test_resume_accepted_spec_to_implementing` stays unchanged: same HEAD, no setup
    (AC4);
  - conflicting edit on both sides (AC6);
  - dirty tracked file on a behind branch (AC7);
  - generated-file conflict, stale generated file and failing command; after the failing
    command, a second open with the command fixed runs the regeneration again and commits the
    file (AC8);
  - rebase left in progress (AC9);
  - setup raising once, then succeeding (AC10).
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the tests use real git. Do not run them against the live
  `NW_DATA_DIR` or existing campaign worktrees.
- **Regression guard:** the other SPEC-0463 resume tests and the fresh-open tests in the same
  module pass unchanged.

### Test record (2026-12-25)

- `uv run pytest -q tests/test_queue_conflict_resolve.py`: 91 passed (the new SPEC-0668 tests and
  the unchanged SPEC-0463 resume and fresh-open tests).
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py`: exit 0.
- After the gate failed on the SPEC-0399 source guard: `uv run pytest -q
  tests/test_agentic_close_regenerate.py tests/test_queue_conflict_resolve.py` passed.
- After review, added a resume of a current branch with an uncommitted tracked change (AC4):
  `uv run pytest -q tests/test_queue_conflict_resolve.py`: 92 passed.
- The affected tests and the no-regressions check were left to the queue's gates.

### As shipped (2026-12-25)

- The logic is `_refresh_resumed_checkout` in `queue.py`, as designed in steps 2 to 5; step 1 is
  in `_do_open_unwrapped`.
- Step 1 also requires `.git` in the planned worktree, so a plain directory there cannot report a
  rebase of an enclosing checkout.
- Added to the Design (spec review): `state.review_heads` is emptied, so the next lean review
  packet is `full` and not a delta from a head on the old base. It happens in step 5, whenever
  setup reruns, so it also covers a hand rebase after a conflict and a runner killed after the
  rebase. It is emptied rather than removed because `_apply` copies only the keys present.
- Added to AC6 and the Test plan (spec review): a failed fetch on resume and an untracked file in
  the way of the rebase park `open_failed` with git's output and leave HEAD unchanged.
- A runner killed between the rebase and the apply of the open step runs setup and regeneration
  again at the next open, but the rebase finding of that step is lost.
- The SPEC-0399 guard in `tests/test_agentic_close_regenerate.py` banned `effective_regenerate`
  anywhere in `queue.py`. It is narrowed to the functions that call `SW.regenerate`, because the
  rebase at open uses `effective_regenerate`.

## Rollout / migration

No data migration and no config. Takes effect when the runner is restarted on the new code.
Campaigns already queued with a stale checkout are rebased at their next open.

## Split remainders

- IDEA-1788 — Rebase a stale branch when a parked campaign resumes straight into an active state — `nw queue resume` into IMPLEMENTING, GATING, REVIEWING or CLOSING skips the open step, so a long-parked branch stays behind until close (seen on SPEC-0476, 165 commits behind, resumed to GATING without the newer test gates) (project: Meta-Tools)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass at the queue's gates.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
