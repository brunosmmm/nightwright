---
id: SPEC-0873
title: "While a close holds a restart, shorter merges may go and the wait names its expected end"
short_title: "Short merges go during a restart wait"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
parent: SPEC-0651
source_idea: IDEA-2175
depends_on: [SPEC-0866]
tags: [agentic, queue, scheduling]
---

## Context

After a merge of nightwright's own code the runner drains and restarts once nothing blocks it.
[SPEC-0866](./0866-a-long-close-of-one-project-holds-every-other.md) lets a restart leave a close
whose gates run on a server. A close whose gates run on the coordinator (no worker,
`close_on_worker` off, or the local fall-back) still holds the restart, and:

- the draining tick ([SPEC-0678](./0678-spec-0229-code-changed-drain-starves-freshly.md)) defers
  every `close` step, so a two-minute merge of another project waits as long as a long one runs;
- `restart_wait_text` names what blocks the restart, but not when it is expected to end.

The names used below are in `src/nightwright/agentic/`. `_tick`, `_DrainSlots`, `_restart_blockers`
and `restart_wait_text` are in `queue.py`.

## Goals / Non-goals

**Goals**
- While a close holds a restart, a merge of another repository that should not make the restart later
  may start.
- The wait says when the holding close is expected to end, that it is overdue, or that its end is
  unknown.

**Non-goals**
- Closes whose gates run on a server: SPEC-0866 already keeps them from holding a restart.
- A runner that cannot detach runs, and `nw queue restart` and stop: unchanged.
- Starting closes during a drain that no close holds (only a gate, spec review, split finalize,
  sentinel or cadence run holds it).
- Expected ends for blockers that are not closes, and any change to the landing forecast.
- A setting for the sample size or to turn the rule off.

## Decision

The runner estimates a close from the project's newest close gate runs. Each close that blocks a
restart gets an expected end, `until`. A draining tick starts a close of another repository when that
close is expected to end before the holding close. A `--docs-only` merge runs no gate, so it may also
start when the holding close's end is unknown or overdue. A close started this way never lets further
closes start after the holding close has ended.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: A shorter merge elsewhere can go while a long one holds a restart
    actors: [Runner, Long merge, Short merge]
    steps:
      - {from: Runner, to: Long merge, says: starts its tests on this machine}
      - {at: Runner, says: "new nw code arrives, so the restart waits"}
      - {at: Runner, says: says when the long merge should end, mark: new}
      - {from: Runner, to: Short merge, says: "if docs-only, or ends first and a slot is free, starts it", mark: new}
      - {from: Short merge, to: Runner, says: is merged, mark: new}
      - {from: Long merge, to: Runner, says: is merged}
      - {at: Runner, says: restarts once no merge holds it}
```

## Design

### How long a close takes

- The `gate` ledger event that a close appends (`close.py`, `G.job_payload(gate_run)`) gets
  `tier: close`. Older events have no key and are not counted.
- `close_duration_s(cfg, project, pcfg)` returns the median `duration_s` (slot wait is not part of
  it) of the project's 10 newest passing (`ok`) gate events with `tier: close`, newest by
  `started_at`, over all campaigns of the project. It reads campaigns most recently updated first and
  stops after 10 such events or 200 campaigns.
- With fewer than 3 such events the result is `None` (unknown).
- A project for which `project.gates_for(pcfg, "close")` is empty has duration `0`.
- The result is computed only in a draining runner and kept per project on the `StepPool` until the
  exec.

### Expected end of a holding close

- The `StepPool` keeps the time it submitted each `close` step.
- Every `close` row of `_restart_blockers` carries `until`: that time plus `close_duration_s` of the
  campaign's project, as an ISO time with offset, or `null` when the duration is unknown or the
  project config cannot be read. Rows of other kinds have no `until` key.
- The lease `draining` info gets `until`: the latest non-null `until` of its close rows, else `null`.
  `events._drain_info` passes it on.
- `restart_wait_text(blockers, now=None)` adds to a close part, in local time:
  `(expected to end 19:40)` when `until` is after `now`, `(overdue, expected to end 19:40)` when it
  is not, and `(end unknown)` when `until` is `null`. A row without the key reads as before. The queue
  items' `restart_wait` and the `runner_draining` event use this function already.

Both errors of the estimate are on the safe side for the holding close: a slot wait or a fall-back
after the submit makes its `until` too early, which lets fewer closes start.

### Which closes a draining tick starts

In `_tick`, a `close` step that the drain defers today is instead judged further when a `close` entry
of the restart set still blocks and the runner can detach runs. A close behind a running close of its
repository (SPEC-0750) is not one of these: it keeps its close-train wait and never shows
`restart_wait`. The holding close's repository is always such a case. The **hold end** is the latest
non-null `until` of those restart-set entries. Closes started during the drain are not in the restart
set, so they never move it.

Such a close of repository R starts only if all of these hold. Otherwise it is deferred as today, with
the `restart_wait` text.

1. R is known, no `close` step in flight has root R, and no campaign with root R (parked ones
   included) has a live close job record (`remote_jobs.live_close`).
2. It is the head of its repository's close train and passes the existing checks of that branch
   (exclusive re-gate yield, red-base hold, stop).
3. It is a `--docs-only` merge request, or:
   - the hold end is known and after now,
   - `close_duration_s` of its project is known and now plus it is before the hold end, and
   - `_DrainSlots.take` finds a gate slot free on the side predicted for its `close` step
     (`take` gets the step kind; today it always predicts for `gate`). A project with no close
     gates needs no slot.

A `--docs-only` merge request needs neither an estimate nor a gate slot. Condition 3 is judged after
conditions 1 and 2, so a close that does not start reserves no slot in this tick.

A started close is journaled as `close_started_in_drain` with `campaign`, `hold_until` (may be
`null`), `close_duration_s` (`null` for a docs-only merge of unknown duration) and `docs_only`. It
then behaves like any close in flight: it blocks the exec until it is done, or is detached if its
gates are attached to a remote job (SPEC-0866). If it takes longer than estimated, the restart waits
for it.

### As shipped (2026-12-28)

- `close_duration_s` reads the gate events of all of the project's 200 most recently updated
  campaigns, then takes the 10 newest by `started_at`. It does not stop at the first 10 events
  found: a recently updated campaign can hold old runs.
- A close run in which gates were skipped or reused counts as it is. The estimate can then be much
  shorter than a full run; a close started on it holds the restart until it is done.
- `events._drain_info` returns `until` when the lease `draining` info has the key. The drain of a
  stop or an exit writes none.
- The one assertion in `tests/test_agentic_reexec.py` that compared the lease's blocker rows
  exactly now expects the close row's non-null `until` too.
- The pre-epic golden's expectation (`tests/remote_workers_golden.py::with_kept_fields`) adds
  `tier: close` on the close gate event. The recording itself is unchanged.

## Alternatives considered

- **Let every close of another repository start** - the restart could be pushed out again and again,
  which is what the drain exists to prevent.
- **Use the forecast's close stage time** - it includes waits in `CLOSING` (train, slot, restart), so
  it overstates the run and would grow with the very waits this removes.
- **Estimate from loop and close runs together** - loop runs select tests and are much shorter.

## Acceptance criteria

- [x] The `gate` event of a close run has `tier: close`.
- [x] `close_duration_s` is the median of the project's 10 newest passing close runs; loop runs,
      failed runs and other projects do not count; it is unknown with fewer than 3 and `0` for a
      project with no close gates.
- [x] While a close blocks a restart, its blocker row has `until` (or `null`), the lease `draining`
      info has the latest of them as `until`, and `events._drain_info` returns it.
- [x] `restart_wait_text` shows the expected end, overdue, or end unknown for a close, and the text
      for other blockers is unchanged.
- [x] A draining tick starts a close of another repository that has no running or live close, finds a
      gate slot free and is expected to end before the holding close; it is journaled as
      `close_started_in_drain` and merges before the restart.
- [x] A close of another repository does not start when its repository has a live close record, no
      gate slot is free, it is not the head of its train, its duration is unknown, it would end at or
      after the hold end, or the hold end is unknown or overdue. It then shows `restart_wait`. A close
      behind a running close of its repository, the holding close's repository included, does not start
      either: it waits behind it in the close train, as today (SPEC-0750), and shows no
      `restart_wait`.
- [x] A `--docs-only` merge of another repository with no running or live close starts also when the
      hold end is unknown or overdue, and with no free gate slot.
- [x] A close started during the drain does not move the hold end: once the holding close has ended,
      no further close starts, and the runner execs when the started one is done or detached.
- [x] With no close among the blockers of a restart, or with a runner that cannot detach runs, a
      draining tick defers close steps as before.

## Test plan

- **Automated tests:** new `tests/test_drain_short_close.py`, with the module marker
  `pytestmark = pytest.mark.fast` (it imports neither the remote test helpers nor the TUI harness),
  using a detachable fake runner, temporary git repositories and a holding close kept open by the
  test:
  - `tier: close` on a close's gate event; the median, the sample limits and the gateless project;
  - `until` on the rows and in the lease info, and `_drain_info`;
  - the three texts of `restart_wait_text` with a fixed `now`, and an unchanged non-close row;
  - a short close of another repository starts, is journaled and merges while the holder runs;
  - one case for each reason not to start, a close of the holder's repository keeping its
    close-train wait without `restart_wait`, and the docs-only cases;
  - no further close after the holder ends, and the exec after the started close is done;
  - no close starts when only another kind blocks, or with a runner that cannot detach.
- Kept green: `tests/test_agentic_reexec.py`, `tests/test_agentic_drain_signal.py`,
  `tests/test_agentic_close_train.py`, `tests/test_agentic_queue_cli.py`,
  `tests/test_queue_exclusive_regate.py`, `tests/test_gate_update_wait.py`,
  `tests/test_remote_close_adopt.py`.
- `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-28)

`tests/test_drain_short_close.py` (38 passed). Kept-green files of the Test plan and
`tests/test_agentic_watchdog_gaps.py`: 323 passed. `python3 tools/test_tiers.py --check` exits 0.
`python3 tools/spec_lint.py` exits 0. The affected tests were left to gating.

After the first gate, a test helper was renamed because its name tripped the private-wait-helper
guard. `tests/test_drain_short_close.py` with `tests/test_test_waits.py`: 43 passed. The files with
`tree_guard` tests, run with `-m tree_guard`: 486 passed.

After the review, tests were added for the side of the `close` step (free slot and exclusive yield)
and for two holding closes. `tests/test_drain_short_close.py` with `tests/test_test_waits.py`: 51
passed.

After the remote gate, `tests/test_remote_workers_integration.py` with `-m remote`: 24 passed.

Tests below are in `tests/test_drain_short_close.py`.

- AC1: `::test_a_started_close_merges_before_the_restart` (the loop's gate event has no `tier`).
- AC2: `::test_close_duration_is_the_median_of_the_newest_passing_close_runs`,
  `::test_close_duration_needs_three_runs_and_is_zero_with_no_close_gates`,
  `::test_close_duration_reads_the_most_recently_updated_campaigns_only`.
- AC3: `::test_a_close_row_has_the_time_it_was_submitted_plus_the_estimate`,
  `::test_a_close_row_of_unknown_duration_or_unreadable_config_has_no_end`,
  `::test_a_row_of_another_kind_has_no_until`, `::test_the_latest_until_is_by_time_and_skips_unknown_ends`,
  `::test_drain_info_passes_until_on`, `::test_the_runner_names_the_end_and_execs_after_the_started_close`.
- AC4: `::test_restart_wait_text_names_the_expected_end_of_a_close`.
- AC5: `::test_a_shorter_close_of_another_repository_starts_and_is_journaled`,
  `::test_a_started_close_merges_before_the_restart`, `::test_a_project_with_no_close_gates_needs_no_slot`,
  `::test_one_free_slot_starts_one_close`.
- AC6: `::test_a_close_that_may_make_the_restart_later_does_not_start` (one case per reason),
  `::test_a_close_of_the_holders_repository_keeps_its_train_wait`,
  `::test_a_live_record_of_an_unreadable_campaign_blocks_no_repository`,
  `::test_the_free_slot_is_looked_for_on_the_side_of_the_close_step`,
  `::test_the_exclusive_yield_is_that_of_the_side_of_the_close_step`.
- AC7: `::test_a_docs_only_merge_needs_neither_an_end_nor_a_slot`,
  `::test_a_docs_only_merge_waits_for_a_live_close_record_of_its_repository`,
  `::test_a_docs_only_merge_behind_a_running_close_of_its_repository_waits`.
- AC8: `::test_started_closes_do_not_move_the_hold_end_and_nothing_starts_after_the_holder`,
  `::test_the_runner_names_the_end_and_execs_after_the_started_close`,
  `::test_a_started_close_attached_to_a_remote_job_is_detached_for_the_exec`,
  `::test_the_hold_end_is_the_latest_known_end_of_the_holding_closes`.
- AC9: `::test_no_close_starts_without_a_holding_close_or_a_detachable_runner`.

## Rollout / migration

No migration. Until a project has 3 passing close runs recorded with `tier: close`, its closes have an
unknown duration: a holding close of it shows `end unknown`, and no other close of it starts during a
drain unless it is a `--docs-only` merge.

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
