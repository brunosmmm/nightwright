---
id: SPEC-0832
title: A close held by a red episode waits for the episode to change instead of restarting every 2 to 3 seconds
short_title: "Held closes wait for a change"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
source_idea: IDEA-1638
parent: SPEC-0552
tags: [agentic, queue]
---

## Context

While a project's base is red, the close of a non-fix campaign is held
([SPEC-0420](./0420-red-main-fix-forward-and-revert.md),
[SPEC-0708](./0708-a-red-base-holds-merges-until-it-is-green.md)). The campaign stays `CLOSING`,
no attempt is counted and one `close_held` ledger event is written per episode
(`_apply_close_held` in `src/nightwright/agentic/queue.py`).

The tick does not remember that the close was held. The head of each repository's close train is
planned as `Step("close")` again on the next tick and submitted to a worker thread. There
`_do_prepare_close` asks `close_hold`, gets the same answer and returns. A finished step wakes the
runner loop at once, so the next tick starts the same close again.

The runner journal shows it: ticks 443, 444 and 445 on 2026-11-05 ran at 19:09:02, 19:09:05 and
19:09:07, each with a `close_held` step for the same campaign. On 2026-12-28 the journal held
15,997 such steps, 11,199 of them from 2026-11-08 alone. Each one costs a tick, a worker step, a
state write and a journal record, and changes nothing.

```nw-picture
part: Queue
picture: none
```

## Goals / Non-goals

**Goals**
- A held close runs once, then does not run again until something that can change its answer
  changes.
- A held close starts again within one tick of such a change.
- What a person and the reports see of a held campaign stays as today: `CLOSING`, one
  `close_held` event per episode, the wait `merge_held` / `red_base`.
- Not running the close does not make the stall alerts of the held campaign wake the conductor.

**Non-goals**
- Changing which closes are held, or the area verdict of
  [SPEC-0770](./0770-let-finished-items-merge-while-main-is-red-only.md) (`red_area.py`).
- Changing the order of the close train. A held head still keeps the campaigns behind it waiting,
  and red-base fixes still close first.
- Retrying an area verdict on a timer. A verdict recorded for an unchanged episode and branch is
  already reused today.
- Restarts of a close for other reasons (exclusive re-gate, gate yielded to a local run, a
  restart drain).

## Decision

When the close step's worktree phase ends held, the campaign records what the answer was based on
(the hold key). On later ticks the queue does not start that close while the campaign is still
held and the hold key is unchanged. There is no timer and no back-off: the check is made on the
main thread on every tick and costs a read of the episode record and two `git rev-parse` calls.

## Design

### The hold key (`close.py`)

A new `hold_key(cfg, state, project_cfg) -> dict | None`, next to `close_hold`. It returns None
when the project has no open episode record or the record cannot be read. Otherwise it returns a
JSON value with:

| Field | Value |
|---|---|
| `episode` | the episode number |
| `causes` | `red_area.causes(red)`: a fingerprint of the open red sources and their failing tests |
| `tip` | the commit of the campaign's branch in the repository root |
| `worktree` | the commit checked out in the campaign's worktree |
| `area` | the `allow_untouched` red-main setting |

A field that cannot be read is None; the function never raises. `base` movement is not part of the
key: the recorded area verdict does not depend on it today.

### Recording it (`queue.py`)

- `StepResult` gets `held_for: dict | None`. `_do_prepare_close` computes the key **before** it
  calls `close_hold`, so a change made while the worker decides shows as a different key and costs
  one more run.
- In `_apply`, the branch for a hold from the worktree phase passes `res.held_for` to
  `_apply_close_held`, which stores it as `closing.held_for`.
- The other caller, the hold found in `finish_close` after the re-gate, passes no key and removes
  `closing.held_for`. That path has not decided the area for the new episode, so the close runs
  once more and records the key then.
- Every other applied close result that leaves the campaign `CLOSING` removes `closing.held_for`
  too, so the key is present only while the last close answer was "held".

### Not starting it (`queue.py`, tick)

For a step of kind `close`, after the train position is settled (so members behind the head still
record `closing.queued_behind`) and before the step is added to `pending_close` /
`pending_agent`, the tick skips the campaign when both are true:

1. `CL.close_hold(cfg, st, pcfg)` returns a reason (no `compute`, so the selector never runs on the
   main thread; it reuses the recorded `closing.red_area`);
2. `closing.held_for` equals `CL.hold_key(cfg, st, pcfg)`.

A skipped campaign is matched as `merge_held` / `red_base` for the wait records
([SPEC-0664](./0664-see-where-campaign-time-goes-working-against.md)), writes no state, no event
and no tick step, and stays the head of its train.

So the close starts again on the next tick when the hold no longer applies (the episode ended, a
merged fix awaits its confirming run, the hold was turned off, the campaign was marked as fixing
the red base, or the recorded verdict allows the merge) or when the hold key differs (a new
episode, other red sources or failing tests, a new commit on the branch or in the worktree, or
`allow_untouched` switched). A campaign that was already held when this ships has no
`closing.held_for`, runs once and records it.

A hold that ends outside the runner (for example a human clearing the episode) is seen at the next
tick, at most one `poll_interval_s` later. A sentinel or cadence run that ends the episode is a
pool task, which wakes the loop at once, as today.

### Stall alerts (`quiet.py`)

The watchdog raises `campaign_silent` and `state_stuck` for a held head, because a held close
writes no ledger entry. `_silent_hold` holds them today while the campaign is in the runner
lease's `in_flight`, where the repeated close usually keeps it. A skipped campaign is not there.

- A campaign is **red-held** when it is `CLOSING`, has `closing.held_for` and its project's red
  episode is open (`redmain.is_red`).
- `_silent_hold` also returns True for a red-held campaign, or a train waiter behind a red-held
  head, while the runner lease is held. With no runner the events wake as today.
- `Digest.watch_wakes` keeps the watch of such a campaign without waking. It counts the watch's
  bound from the first poll that finds the campaign no longer red-held, so the close that starts
  after the hold does not wake at once for the time spent held.

The events themselves, and the stuck list of the conductor ping, are not changed.

## Alternatives considered

- **Retry with a delay or a growing back-off** — still restarts for nothing, and merges later than
  needed after the episode ends.
- **Skip on the episode number alone** — with `allow_untouched` on, a new failing test or a new
  commit can change the area verdict inside one episode, and the close would never decide again.
- **Run the hold check inside the worker and sleep there** — keeps a flight open for the whole
  episode, which blocks restarts and the close train's bookkeeping.

## Acceptance criteria

- [x] With an open episode and a held campaign at the head of its train, any number of further
      ticks with nothing changed starts no close step for it: `_do_prepare_close` is not called,
      no tick step with reason `close_held` is reported, and its `state.json` and ledger gain
      nothing from the skipped ticks.
- [x] The held campaign stays `CLOSING` with `close_attempts` 0, has exactly one `close_held` event
      for the episode, and its recorded wait stays `merge_held` / `red_base`.
- [x] A change of the episode's failing tests, and a new commit on the campaign's branch, each
      start the close exactly once more; if it is held again it waits again.
- [x] When the episode ends, the held campaign's close starts on the next tick and the campaign
      merges.
- [x] A base that turns red during the re-gate holds without an attempt, runs the close step one
      more time on a later tick, then waits.
- [x] While a head is held and skipped, a campaign behind it in the same repository records
      `closing.queued_behind` and does not start its close, and a `--fixes-red` merge of that
      repository closes.
- [x] With the runner lease held, an open episode and a held head that is not in `in_flight`, its
      `campaign_silent` and `state_stuck` events are classified `hold`, and their kept watches do
      not wake, at the end of the episode included. After the episode ends, or with no runner,
      new events of this kind are classified as before.
- [x] `hold_key` returns a key with a None field, and does not raise, when the campaign's branch or
      worktree cannot be read.

## Test plan

- **Automated tests:**
  - `tests/test_redmain_e2e.py` (module already marked `integration`):
    - extend `test_red_main_fix_forward_holds_merges_and_green_releases` or add a test beside it:
      after the first hold, run several ticks, count calls of `_do_prepare_close` and the
      `close_held` tick steps, compare the held campaign's state and ledger before and after, and
      check the recorded wait;
    - a test that changes the failing tests of the open episode, then commits on the held branch,
      and asserts one more close step after each and none on the ticks after it; then ends the
      episode and asserts the merge;
    - extend `test_a_base_that_turns_red_during_the_re_gate_holds_without_an_attempt` with further
      ticks asserting one more close step and then none;
    - a test with two non-fix merges and one `--fixes-red` merge in one repository for the train
      criterion.
  - `tests/test_redmain_area.py` (module already marked `fast`): `hold_key` for a readable
    campaign, a missing branch or worktree, no open episode, and a changed `allow_untouched`.
  - `tests/test_agentic_quiet.py` (module already marked `fast`): both event types for a red-held
    head outside `in_flight`, with the episode open, with it ended and with no runner; and a held
    watch that is older than its bound does not wake while held or at the first poll after the
    hold, with the campaign in flight by then.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the existing tests of `tests/test_redmain_e2e.py`,
  `tests/test_redmain_area.py`, `tests/test_agentic_close_train.py` and
  `tests/test_agentic_quiet.py` pass; the project's gates pass.

### Test record (2026-12-28)

`uv run pytest -q tests/test_redmain_e2e.py tests/test_redmain_area.py tests/test_agentic_quiet.py
tests/test_agentic_close_train.py -n 4`: 224 passed. `python3 tools/test_tiers.py --check`,
`python3 tools/spec_lint.py` and `python3 tools/system_map.py` exit 0. The affected tests and the
other suites were left to gating.

- AC1: `tests/test_redmain_e2e.py::test_a_held_close_runs_again_only_when_its_answer_can_change`
- AC2: the same test
- AC3: the same test (failing tests, a commit, a change made while the worker decides, and a
  campaign held before this shipped)
- AC4: the same test
- AC5: `tests/test_redmain_e2e.py::test_a_base_that_turns_red_during_the_re_gate_holds_without_an_attempt`
- AC6: `tests/test_redmain_e2e.py::test_a_skipped_held_head_keeps_its_train_and_lets_a_red_fix_close`
- AC7: `tests/test_agentic_quiet.py::test_silent_held_for_a_red_held_head_and_the_waiter_behind_it`,
  `::test_red_held_watch_counts_its_bound_from_the_end_of_the_hold`,
  `::test_red_held_watch_is_dropped_when_the_close_is_over_or_the_runner_gone`
- AC8: `tests/test_redmain_area.py::test_the_hold_key_follows_what_a_held_answer_rests_on`;
  the skip rule: `::test_a_close_is_skipped_only_while_held_for_the_recorded_key`

### As shipped

As designed, with one addition in `Digest.watch_wakes`. The first poll after a hold may come
before the runner has started the close. So a watch that was red-held is not dropped for being out
of flight: it is kept while the runner lease is held and the campaign is `CLOSING`, and still wakes
only for a campaign that is in flight past the bound.

The conductor skill and `docs/product/loop/closing-and-queue.md` now name the new case.

## Rollout / migration

No flag and no data migration. `closing.held_for` is a new optional key; an old runner ignores it.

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
