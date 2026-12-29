---
id: SPEC-0902
title: "Alerts caused by a usage limit are held, and routine conductor steps need no model"
short_title: "Fewer conductor steps during limits"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2188
parent: SPEC-0865
kind: feature
depends_on: [SPEC-0881, SPEC-0888, SPEC-0887]
---

## Context

Most conductor decisions change nothing: of 680 decisions since 2026-12-21, 488 (72 percent) were `no_action`, `wait` or
`reconcile`. Each costs model use. On 2026-12-28 six late-order alerts waited during a usage limit and none needed action.

nw already records what is needed to avoid this. A campaign that waits for a limit has a `usage_limit` wait in force
(SPEC-0872), and the limit's period and reset time are recorded (SPEC-0867). The queue already reconciles a merged
spec's idea at close (SPEC-0257, `_reconcile_closed` in `src/nightwright/agentic/queue.py`), yet the conductor then runs
`nw spec reconcile --apply` again. A follower that restarts itself prints `code_reloaded` (SPEC-0881), which wakes the
conductor only to check that the runner also took the new code.

## Goals / Non-goals

**Goals**
- A late, silent or order alert caused by a recorded usage limit wakes nobody. The alerts of one limit are one line with
  the reset time.
- The runner does the two routine steps itself and records each in the decision log under its rule's name.
- Every case that is not routine still reaches the conductor.

**Non-goals**
- Moving any merge, waiver, cap, abandon, resume or restart decision.
- Changing which existing events are raised or what `nw queue events` lists for them. The one new event is
  `runner_behind`.
- Changing what a steward's follower receives, or the dashboard.
- Re-arming the conductor's watch after a `code_changed` exit: only the session can do that.

## Decision

The conductor's quiet stream holds an alert whose campaign is waiting for a recorded usage limit, and the next digest
reports the held alerts as one entry per backend with the reset time. The alert comes back by itself if it is still
true after the limit.

The runner applies the routine case of two decision-table rows: it records the reconcile after a merge when its own
reconcile was clean, and it confirms its own restart onto new code. Both are recorded with `by: queue` (the runner's
name in the decision log). A follower restart that changes no skill no longer wakes the conductor. A runner that stays
on old code, and not on purpose, raises a new `runner_behind` event.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: The runner does two routine checks; limit alerts wait as one line
    actors: [Runner, Follower, Conductor]
    steps:
      - {at: Runner, says: "after a clean reconcile at merge, records it", mark: new}
      - {at: Runner, says: "on restart, records that it runs the new code", mark: new}
      - {at: Follower, says: "if a usage limit caused an alert, holds it", mark: new}
      - {from: Follower, to: Conductor, says: "in the next digest, one line with the reset", mark: new}
      - {at: Follower, says: "if its restart changed no skill, stays quiet", mark: changed}
      - {from: Follower, to: Conductor, says: "if the runner is stuck on old code, wakes it", mark: new}
```

## Design

### Which rows move

Rows were chosen from `conductor/decisions.jsonl`, over the conductor's entries since 2026-12-21 (read 2026-12-29).

| Row | Entries | Entries that were not the routine step | Moves |
|---|---|---|---|
| `code_changed` | 152 `no_action`, 63 `wait`, 2 other | a merge report filed under this rule; a dashboard-only change that needed no check. No restart | the runner check |
| `conductor_digest` | 105 `reconcile`, 6 `no_action`, 5 other | follow-up work after a merge (update a worker, ask a steward for a manual check) and one merge report. No reconcile failed or was skipped | the reconcile |

The 63 `wait` entries only waited for the runner to take the new code, which needs no judgment. Older entries (2026-11-05 to 2026-11-12)
do show exceptions: restarts of a runner that had not taken new code, and a reconcile skipped or aborted. Those cases
stay with the conductor (`runner_behind`, and a reconcile that is not clean). No other row moves: the other frequent
rows mix waiting with acting.

### Limit-held alerts

One function, next to the wait code in `src/nightwright/agentic/waits.py`, answers for a campaign and a time:
`limit_hold(cfg, cid, now) -> (backend, until) | None`. It is not None when the campaign's wait in force
(`waits.in_force`) has cause `usage_limit` and `waits.holding_period` still holds for that backend. `until` is the
recorded period's reset time, else its `until`. `order_late._limit` uses the same rule. An error while reading returns
None, so the alert is delivered.

Only for the reader `conductor` with the quiet stream on (`quiet.py`):

- `campaign_silent` and `state_stuck` with a `limit_hold` are held. `Digest.track_watch` keeps the event marked
  `limit_held`, on a replay pass too, whatever its age.
- A limit-held watch has its own release rule in `watch_wakes`. It is kept, marked `limit_held`, while `limit_hold` is
  not None. Its bound then counts from the first poll after the hold. When the bound has passed it wakes, whether or
  not `_silent_hold` or `_alive` holds (an idle campaign wakes too), if the campaign is still in the event's
  `data.state` and its ledger has no newer entry, `wait` records aside, since the hold ended; otherwise it is dropped.
  `wait` records do not count because the runner writes one when the cause of waiting changes. A new limit hold
  before the bound passes starts this again. The red-held rule (SPEC-0832) applies first and keeps the mark. Watches
  without the mark follow the rules of today.
- `order_late` with reason `usage_limit` whose recorded period still holds is held. Other reasons (a human question, a
  red main, a gate slot) wake as before.
- `ping_digest` and the recorded `conductor_ping` are unchanged. For the conductor with the quiet stream on,
  `quiet.ping_fingerprint` does not count a `stuck` campaign with a `limit_hold`, nor a `late_orders` item with reason
  `usage_limit` whose period still holds (`_ping_fp` passes both in from its context). The digest's `ping_items` leave
  them out in the same way. A ping with no other item is therefore held. No `nw order act` is recorded for them.

`Digest` gains `usage_limit`: one entry per backend, `{backend, until, campaigns, alerts}`, with each campaign id once
and `alerts` the number of held alerts. A newer reset time replaces the older one. The `conductor_digest` line carries
it as `data.usage_limit`, and the `--text` form says for each entry, for example,
`claude limit until 05:20: 6 alerts held for 3 campaigns`. A digest that holds only these entries is not delivered by
itself; the entries go with the next digest that is.

### Reconcile after a merge

`_reconcile_closed` records a decision when the outcome is `MERGED`, the reconcile ran, and it added no `minor`
finding and was not skipped:
`decisions.record(kind="reconcile", rule="conductor_digest.reconcile", by="queue", campaign=cid, …)`. A campaign with no
spec (a merge campaign, a split) gets no record. A failed record is journalled and never changes the close.

The runner's two records (this one and the new-code confirmation below) are not an answer to a dispatch:
`decisions.open_dispatches` ignores records by `queue` whose rule is `code_changed` or `conductor_digest.reconcile`.

The `conductor_digest` data gains `reconciled`: the ids in `merged` that have such a record. The conductor runs
`nw spec reconcile --apply` only when some id in `merged` is not in it. The line per merge to the human is unchanged.

### New code

- **Confirmation.** At its `start` (where `code_sha` is journalled), the runner compares that sha with the previous
  `start` row's. If `src/nightwright/agentic/` differs between them it records `kind: no_action`,
  `rule: code_changed`, `by: queue`, with both shas in the rationale.
- **Quiet reload.** In `events.follow`, a conductor follower with the quiet stream on does not print `code_reloaded`
  when `skills_changed` is empty and `diff_failed` is not set. It records the delivery as `hold` and restarts as
  before. `code_changed` (exit) and a reload that changes skills print as before.
- **`runner_behind`.** A new event (`running_sha`, `head_sha`, `behind_s`), raised by `events.sync` once per
  `running_sha` (the lease's `code_sha`, else the last `start` row's). All must hold: the runner's lease is held and
  not stale, it re-execs, it is not draining or deferring, `src/nightwright/agentic/` differs between `running_sha` and
  the checkout's HEAD, and this has lasted more than 600 seconds since `src/nightwright/agentic/` was first seen to
  differ from that `running_sha`. Later HEAD moves do not restart the clock. A failed diff counts as no difference.
  The projector state keeps the first-seen time and the `running_sha` already reported.
  - It is not raised while the runner defers its re-exec because the user config is invalid (`reexec_deferred`,
    SPEC-0226). The runner sets the lease key `reexec_deferred` where it journals that, and clears it once the config
    is valid again.
  - It is not raised for a runner that does not re-exec (`--no-reexec`, `--once`). The runner writes the lease key
    `reexec` (true or false) at `start`, and only a lease with `reexec: true` can raise the event.
  - A drain stays the business of `runner_draining`. The clock is dropped while the runner drains or defers.
  - It is a runner health type like `runner_draining` in `cli_scope.py` (`HEALTH_TYPES` and `NEVER_IN_CAMPAIGN`), so
    every project's `nw queue events` view lists it. A steward's follower (`nw mailbox follow`) receives only mail, so
    it does not receive it. In `quiet.py` it wakes the conductor.

### Decision table (`skills/nw-conduct/SKILL.md`)

- `code_changed` and `code_reloaded`: re-read changed skills, and re-arm the Monitor after a `code_changed` exit.
  Remove the runner check from both rows; the runner records it.
- `conductor_digest`: reconcile only for merges missing from `reconciled`. A merge that changed `.nw/project.yaml`
  keeps its re-exec check, written out in this row. `usage_limit` entries need no action and no report.
- New row `runner_behind`: read `nw queue runner-log --tail 3` first. If it shows a deferred or refused re-exec, do
  not stop the runner; escalate with the reason. Else `nw queue stop --yes`, then `nw queue run --detach` (`stop`
  refuses inside the close guard).

## Alternatives considered

- **Do not raise the alerts at all** — the events are the record of what happened, and a silence that outlives the limit
  would be lost because `campaign_silent` is raised once.
- **Let the runner run the whole-store `reconcile --apply`** — it can change ideas unrelated to the merge, and the log
  shows it once would have promoted the wrong ones. The close's scoped reconcile already covers the merged spec.
- **Wake the conductor once per limit with the line** — a wake during a limit of its own backend cannot be answered.

## Acceptance criteria

- [x] AC1: While a campaign's `usage_limit` wait holds, its `campaign_silent`, `state_stuck` and `order_late` (reason
      `usage_limit`) events do not wake the conductor's follower.
- [x] AC2: The next delivered digest has one `usage_limit` entry per backend with the reset time, the campaign ids and
      the number of alerts, and a digest holding only such entries is not delivered.
- [x] AC3: After the limit ends, a campaign still silent or stuck past the watch bound wakes the conductor, also an
      idle one that is not in flight, and an order part still late without an action counts again in a ping and can
      wake the conductor.
- [x] AC4: An alert of a campaign with no holding limit, an `order_late` with another reason, and every alert with the
      quiet stream off or for another reader are delivered as before. The recorded `conductor_ping` is unchanged.
- [x] AC5: A clean reconcile at a merge leaves a decision record `conductor_digest.reconcile` by `queue`, and the digest
      lists the campaign in `reconciled`. A reconcile that failed, was skipped or added a `minor` finding leaves neither.
      The record is no answer to a dispatch, and an open `dispatch` stays open.
- [x] AC6: A runner start on changed `src/nightwright/agentic/` code leaves a `code_changed` record by `queue`; a start
      on the same code leaves none. The record is no answer to a dispatch, and an open `dispatch` stays open.
- [x] AC7: A conductor follower reload that changes no skill prints nothing. A reload that changes a skill, or with a
      failed diff, and a `code_changed` exit print as before.
- [x] AC8: `runner_behind` is raised once per `running_sha` when a running, re-executing runner that is neither
      draining nor deferring has stayed on old code for over 600 seconds, also when HEAD moves in between. It is not
      raised for a deferred re-exec, a runner that does not re-exec, a drain or a stale lease.
- [x] AC9: The `nw-conduct` decision table matches the design above, including a `runner_behind` row.

## Test plan

- **Automated tests:**
  - `tests/test_limit_held_alerts.py` (new, `pytestmark = pytest.mark.fast`): with a recorded period and wait, holding
    of the three event types, the ping fingerprint and `ping_items` leaving held items out while the recorded ping
    keeps them, the digest entry and its text form, no delivery of a limit-only digest, the return of alerts after the
    period ends (injected clock), and the unchanged cases (AC1 to AC4). One case is an idle campaign (not in flight,
    no live process) that wakes after the period ends; one has a newer ledger entry and is dropped.
  - `tests/test_runner_rows.py` (new, `pytestmark = pytest.mark.fast`): reconcile record and `reconciled` for clean,
    failed, skipped, minor-finding and no-spec closes; the start record for changed and unchanged code; an open
    `dispatch` (with and without a campaign) that stays open after either record; `runner_behind` for old code, a HEAD
    that keeps moving within 600 seconds, drain, deferred re-exec, `reexec: false`, stale lease, short age and repeat
    (AC5, AC6, AC8).
  - `tests/test_events_follow_reload_e2e.py` (extend): silent reload, and printed lines for a skill change and a
    `code_changed` exit (AC7). Existing assertions that expect a `code_reloaded` line for a conductor follower are
    updated to the new behavior.
  - `tests/test_agentic_conductor_guard.py` (extend): the skill has the `runner_behind` row and names `reconciled` and
    `usage_limit` (AC9).
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** `tests/test_agentic_quiet.py`, `tests/test_order_late.py`, `tests/test_agentic_events.py`
  and `tests/test_agentic_event_scope.py` pass, and the project's gates pass.

### Test record (2026-12-29)

Ran with `uv run pytest`, all passing: `tests/test_limit_held_alerts.py`, `tests/test_runner_rows.py`,
`tests/test_events_follow_reload_e2e.py`, `tests/test_agentic_conductor_guard.py`, `tests/test_skills.py`,
`tests/test_agentic_config_reload.py`, `tests/test_agentic_event_scope.py`, `tests/test_agentic_quiet.py`,
`tests/test_order_late.py`, `tests/test_agentic_events.py`, `tests/test_agentic_queue.py` and
`tests/test_agentic_idea_link.py`, and after the first gate run `tests/test_conductor_wake.py` and
`tests/test_agentic_cost_estimate.py`; after the review, `tests/test_limit_held_alerts.py`,
`tests/test_runner_rows.py` and `tests/test_conductor_wake.py` again; after the remote gate,
`tests/test_remote_workers_integration.py`. `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`
exit 0. The affected tests were left to gating.

- AC1: `tests/test_limit_held_alerts.py::test_alerts_of_a_holding_limit_are_held`,
  `::test_the_follower_holds_a_silent_alert_and_wakes_after_the_limit`
- AC2: `tests/test_limit_held_alerts.py::test_a_limit_only_digest_waits_for_the_next_one`,
  `::test_a_newer_reset_replaces_the_older_one`, `::test_each_backend_has_its_own_digest_entry`
- AC3: `tests/test_limit_held_alerts.py::test_an_idle_campaign_wakes_past_the_bound_after_the_limit`,
  `::test_ping_leaves_held_items_out_and_keeps_the_event`, `::test_a_campaign_that_moved_is_dropped`,
  `::test_a_new_limit_starts_the_bound_again`,
  `::test_an_older_limit_does_not_date_the_hold_that_a_new_cause_ended`,
  `::test_a_forecast_record_does_not_count_as_activity`,
  `::test_activity_between_the_limits_end_and_the_first_poll_drops_the_watch`
- AC4: `tests/test_limit_held_alerts.py::test_alerts_wake_after_the_period_and_for_another_reader`,
  `::test_no_holding_limit_or_another_reason_wakes`, `::test_an_unreadable_record_delivers_the_alert`,
  `::test_ping_leaves_held_items_out_and_keeps_the_event`,
  `::test_the_follower_with_the_quiet_stream_off_prints_the_alerts`
- AC5: `tests/test_agentic_queue.py::test_merge_reconciles_the_spec_idea`,
  `::test_merge_reconcile_failure_is_a_minor_finding`,
  `tests/test_runner_rows.py::test_only_a_clean_reconcile_is_recorded_as_one`,
  `::test_the_record_is_listed_in_reconciled_and_answers_no_dispatch`, `::test_the_sweep_records_after_the_lock`
- AC6: `tests/test_runner_rows.py::test_a_start_on_new_agentic_code_is_confirmed`,
  `::test_a_start_whose_diff_fails_confirms_nothing`, `::test_a_failed_confirmation_record_is_journalled_only`
- AC7: `tests/test_events_follow_reload_e2e.py::test_a_quiet_follower_prints_a_reload_only_for_a_skill_change`,
  `tests/test_runner_rows.py::test_only_a_reload_that_changes_nothing_is_silent`,
  `tests/test_conductor_wake.py::test_a_failing_execv_says_code_changed_and_exits_0`
- AC8: `tests/test_runner_rows.py::test_old_code_is_raised_once_per_running_sha_while_head_moves`,
  `::test_a_drain_a_deferral_or_no_reexec_raises_nothing`, `::test_a_stale_lease_raises_nothing`,
  `::test_no_agentic_difference_raises_nothing`, `::test_a_reexecing_runner_says_so_in_its_lease`,
  `::test_a_newer_running_sha_is_raised_again_on_its_own_clock`,
  `::test_a_lease_without_a_sha_uses_the_start_rows`,
  `tests/test_agentic_config_reload.py::test_reexec_is_deferred_while_the_user_config_is_broken`
- AC9: `tests/test_agentic_conductor_guard.py::test_conduct_table_leaves_the_routine_steps_to_the_runner`

### As shipped

Built to the Design and its picture, with these points:

- `_reconcile_closed` returns whether the reconcile was clean, and its caller records the decision. The pull
  request sweep records after it releases the campaign lock, because `decisions.record` takes the decisions lock
  before that lock.
- A project-repo reconcile that waits for the merge counts as skipped. An outbound spec gets no record, so the
  conductor reconciles it as before.
- For a limit-held watch, "since the hold ended" counts from the end of a period of that backend that ended at
  or after the alert was raised, else from the first poll after the hold (for example, when the cause of waiting
  changed while the limit still held). An older limit's end does not count.
- `forecast` records are no activity for a limit-held watch either, as for the watchdog: the runner writes them
  itself, and the watchdog would not raise the alert again.
- Three tests in `tests/test_skills.py` expected the restart commands in the `code_changed` row. They now expect
  them in the `runner_behind` row, because this spec removes the runner check from `code_changed`.
- `tests/test_conductor_wake.py` expected a `code_reloaded` line for a reload that changes no skill. It now
  expects none, and one more `hold` delivery row.
- Two assertions in `tests/test_agentic_cost_estimate.py` looked for `est.`, which the rule name
  `conductor_digest.reconcile` in `nw campaign show` also contains. They now look for the mark, ` est.`.
- The no-workers golden comparison (`tests/remote_workers_golden.py`) leaves out the one ledger note of the
  runner's reconcile record, which the recording predates; `tests/test_remote_workers_integration.py` asserts
  that there is exactly one.
- The dashboard's alert styling does not list `runner_behind` (Non-goal: the dashboard is unchanged).

## Rollout / migration

No data moves. A digest file without `usage_limit` reads as empty. A runner started before this work has no `reexec`
lease key, so it raises no `runner_behind`; the conductor confirms by hand, this once, that it took the merged code
(`nw queue runner-log --tail 3`). The first runner start after the merge records a
confirmation if the agentic code changed, and a follower on the old code prints its last `code_reloaded` line. A
conductor re-reads `nw-conduct` on the reload, because this work changes a skill.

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
