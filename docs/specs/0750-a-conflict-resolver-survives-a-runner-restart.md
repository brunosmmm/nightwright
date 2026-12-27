---
id: SPEC-0750
title: "A conflict resolver keeps running through a runner restart, so finished items do not wait for it"
short_title: "Resolvers survive a restart"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1817
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0221, SPEC-0225, SPEC-0375, SPEC-0678]
---

## Context

A merge that changes nightwright's own code makes the runner drain and re-exec. While it drains, no
`close` or `resolve` step of any project starts
([SPEC-0678](./0678-spec-0229-code-changed-drain-starves-freshly.md), decision 5), and the drain waits
for the running close or conflict resolver.

Measured from the runner journal and the campaign ledgers, 2026-12-26 13:12 to 2026-12-27 04:03:

- 42 drains, 173 minutes in total, median 181 s, longest 1706 s. 13 took 20 s or less.
- Finished items were recorded as waiting for the restart for 203 campaign-minutes.
- For 96 of those minutes a close of the **same repository** was running. Closes of one repository run
  one at a time (SPEC-0260), so these items would have waited without any restart. The four items of
  2026-12-27 04:00 are this case.
- For the other 107 minutes nothing of their repository was closing: only the restart held them.
  In 103 of the 107 (97%) a conflict resolver was the reason. In one drain (12-26 17:03 to 17:27) five
  finished items waited for two resolvers of other items, 100 minutes together. In two others a resolver
  that was ready to start was held (3 minutes).
- The remaining 4 minutes: a spec writer (2), a close of another project (1.3), a local gate (0.4).
- Three drains (12-26 16:17, 17:03, 19:24; 1706, 1467 and 259 s) waited for resolvers, apart from the first 27 s of the second. Without
  that wait, drains take 116 minutes instead of 173.
- After the exec the first close starts within 5 to 40 s.

Closes take a median of 174 s. Resolvers take a median of 240 s, but up to 34 minutes. A resolver is an
agent run like an implementer's: it already runs in its own process group, records itself in files and can
be adopted (SPEC-0225). Only the queue treated it as work inside the runner.

## Goals / Non-goals

**Goals**
- A restart does not wait for a conflict resolver, and a resolver can start during a drain.
- The recorded reason tells a wait for the restart from a wait for another close of the same repository.

**Non-goals**
- Closes that survive a restart, closes that start during a drain, and grouping restarts (see
  Alternatives).
- Closing two items of one repository at the same time, or making a close shorter.
- Detaching a spec writer or a spec review.

## Decision

This amends SPEC-0221 (the resolver step), SPEC-0678 (decisions 1 and 5: `resolve` leaves the restart set
and the deferred kinds) and SPEC-0375 (what `nw queue restart` parks). They stay in force otherwise.

1. A `resolve` step is detachable, like every other agent run with a detachable runner. The restart leaves
   the resolver running; the next runner attaches to it, then verifies and applies its work as before.
2. A `resolve` step may start in a draining tick.
3. A close that is ready while another close of its repository runs waits for that close
   (`merge_held`, `close_train`), also during a drain. It waits for the restart only when no close of its
   repository is running.

## Design

In `src/nightwright/agentic/queue.py`:

- `_submit` gives a `resolve` task `RunHooks` when the runner is detachable. `try_detach_all`, the stop path
  and the crash sweep then handle it with no change. A `FakeRunner` resolver stays in the runner's process
  and still belongs to the restart set.
- `_do_resolve` takes `hooks` and `adopted`. When the run is detached it returns at once and leaves the
  worktree alone. Preparing (`restore_branch`) is the `spawning` phase and the verification is the `collect`
  phase; the exec waits for both, which take seconds.
- `_adopt` hands an open `resolve` run to `_do_resolve`. Before, it went to `_do_persona`, which never
  verified it, so a resolver left by a dead runner always counted as a failed attempt.
- For an adopted run, the branch is **not** restored before attaching, because the resolver may be in the
  middle of a rebase. A stale `index.lock` is cleared after the run ends. A run that a human moved past
  (parked, abandoned) is recorded and the worktree is not touched.
- `_gated_runner` returns the plain runner for a run that is already launched. A usage pause or a rate-limit
  backoff would otherwise end the adopted run as "held" and restore the branch under a live agent. This also
  covers an adopted spec writer.
- If attaching raises, the resolver is killed before the branch is restored.
- `_tick`: `resolve` is no longer in the list of deferred kinds, and a close whose repository has a close in
  flight goes to the close train check instead of the restart's.

In `restart.py`, `nw queue restart` no longer parks a `CLOSING` campaign that has a resolver to run or
running: a park would make the next runner discard its work.

### Why this is safe

- **Old code and new code.** The resolver only rebases a campaign worktree. Verification, the re-gate and the
  merge run in the new process, on the new code. No close runs on old code longer than today.
- **Main moved meanwhile.** The resolver works against the recorded `target_sha`. The close that follows
  rebases onto the current main and re-gates, as it does today.
- **A fix to the runner, or a red base.** Restarts happen sooner, never later. No restart is postponed, so
  none can be starved, and the red-base step, which does not run in a draining tick, comes back sooner.
- **`nw queue stop`.** The stop detaches the resolver at once. Before, it waited up to 30 s and then
  abandoned it.
- **A runner that dies.** The resolver finishes, or its wrapper ends it at its timeout, and the next runner
  adopts it. If the runner dies while verifying, the next one verifies again from the same `pre_head`.
- **Two closes of one repository.** Still one at a time; the train is unchanged. A resolving campaign was
  never part of it.

### Expected saving

Over the measured 15 hours: about 57 of 173 drain minutes, and about 103 of the 107 campaign-minutes in
which only the restart held a finished item. This is an upper limit: several of the held items belonged to
one repository and would then have waited for each other. It comes from few long drains, so a day without a
conflict saves nothing. The 96 minutes behind a close of the same repository are not saved, only named
correctly.

## Alternatives considered

- **Start ready closes while the drain waits for a close.** Within one repository the train forbids it. Across
  repositories it would have saved 78 s in 15 hours, and each such close would hold the restart, and with it
  the next close of the first repository, for about three minutes more.
- **Do not restart while finished items are ready to close.** It saves the 5 to 40 s between two closes, about
  6 minutes in the period, and delays every runner fix and red-base step by the length of the group.
- **Closes that survive a restart.** The next close of that repository waits for the running one either way.
  It needs a durable record of a close's gates and of the merge step, for the same 78 s.

## Acceptance criteria

- [x] A code-change restart during a running resolver happens without waiting for it; the resolver keeps
      running, and the next runner applies its result once and merges.
- [x] A signal stop leaves the resolver running and the next runner applies it.
- [x] Adoption does not touch the worktree while the resolver works, also during a rate-limit backoff.
- [x] An adopted resolver that gave up is restored to `pre_head` and counted as one attempt; one a human
      moved past changes neither the state nor the worktree.
- [x] In a draining tick a ready resolver starts under a detachable runner, and stays deferred under one that
      is not.
- [x] During a drain, a close behind a running close of its repository records `merge_held`, and any other
      ready close records `runner_restart`. Neither starts.
- [x] `nw queue restart` does not park a resolving campaign.

## Test plan

- `tests/test_agentic_resolver.py` (integration; a real `ClaudeRunner` on the fake `claude`, which gains two
  shell hooks): `test_runner_exit_leaves_the_resolver_and_the_next_one_merges` for a code change and a
  signal, `test_adopted_resolver_that_gave_up_is_restored_and_counted`,
  `test_adopted_resolver_a_human_moved_past_leaves_the_worktree_alone`.
- `tests/test_agentic_reexec.py` (fast): the restart set, the draining tick, the close behind a running one,
  and the runner choice during a backoff.
- `tests/test_agentic_queue_restart.py`: a resolving campaign is not parked.
- **Manual verification:** the measurement above, read only. A live restart during a resolver cannot be
  produced on demand.
- **Run on 2026-12-27:** the whole `fast` and `integration` tiers passed on the worker (GATEJOB-5234 and
  GATEJOB-5235).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
