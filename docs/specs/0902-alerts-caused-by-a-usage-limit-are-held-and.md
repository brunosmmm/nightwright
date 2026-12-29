---
id: SPEC-0902
title: "Alerts caused by a usage limit are held, and routine conductor steps need no model"
short_title: "Fewer conductor steps during limits"
status: proposed
owner: user
created: 2026-12-29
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
- Changing which events are raised or what `nw queue events` lists.
- Changing what a steward's follower receives, or the dashboard.
- Re-arming the conductor's watch after a `code_changed` exit: only the session can do that.

## Decision

The conductor's quiet stream holds an alert whose campaign is waiting for a recorded usage limit, and the next digest
reports the held alerts as one entry per backend with the reset time. The alert comes back by itself if it is still
true after the limit.

The runner applies the routine case of two decision-table rows: it records the reconcile after a merge when its own
reconcile was clean, and it confirms its own restart onto new code. Both are recorded with `by: queue` (the runner's
name in the decision log). A follower restart that changes no skill no longer wakes the conductor. A runner that stays
on old code raises a new `runner_behind` event.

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
      - {from: Follower, to: Conductor, says: "if the runner stays on old code, wakes it", mark: new}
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

- `campaign_silent` and `state_stuck` with a `limit_hold` are held. Their `Digest.watches` entry is kept without waking
  while the hold lasts, as for a red-held campaign (SPEC-0832), and its bound counts from the first poll after the hold.
  A campaign still silent then wakes the conductor.
- `order_late` with reason `usage_limit` whose recorded period still holds is held. Other reasons (a human question, a
  red main, a gate slot) wake as before.
- `ping_digest` leaves limit-held campaigns out of `stuck`, and limit-held latenesses out of `late_orders`. No
  `nw order act` is recorded for them, so a lateness that outlives the limit is listed again by a later ping.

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
  `head_sha`. All must hold: the runner's lease is held and not stale, it is not draining, `src/nightwright/agentic/`
  differs between its `code_sha` and the checkout's HEAD, and this has lasted more than 600 seconds since it was first
  seen with that HEAD. A drain stays the business of `runner_draining`. It wakes the conductor, and its row is the old
  restart step: `nw queue stop --yes`, then `nw queue run --detach` (`stop` refuses inside the close guard).

### Decision table (`skills/nw-conduct/SKILL.md`)

- `code_changed` and `code_reloaded`: re-read changed skills, and re-arm the Monitor after a `code_changed` exit.
  Remove the runner check from both rows; the runner records it.
- `conductor_digest`: reconcile only for merges missing from `reconciled`. A merge that changed `.nw/project.yaml`
  keeps its re-exec check, written out in this row. `usage_limit` entries need no action and no report.
- New row `runner_behind`.

## Alternatives considered

- **Do not raise the alerts at all** — the events are the record of what happened, and a silence that outlives the limit
  would be lost because `campaign_silent` is raised once.
- **Let the runner run the whole-store `reconcile --apply`** — it can change ideas unrelated to the merge, and the log
  shows it once would have promoted the wrong ones. The close's scoped reconcile already covers the merged spec.
- **Wake the conductor once per limit with the line** — a wake during a limit of its own backend cannot be answered.

## Acceptance criteria

- [ ] AC1: While a campaign's `usage_limit` wait holds, its `campaign_silent`, `state_stuck` and `order_late` (reason
      `usage_limit`) events do not wake the conductor's follower.
- [ ] AC2: The next delivered digest has one `usage_limit` entry per backend with the reset time, the campaign ids and
      the number of alerts, and a digest holding only such entries is not delivered.
- [ ] AC3: After the limit ends, a campaign still silent or stuck past the watch bound wakes the conductor, and an
      order part still late without an action is listed in a ping's `late_orders`.
- [ ] AC4: An alert of a campaign with no holding limit, an `order_late` with another reason, and every alert with the
      quiet stream off or for another reader are delivered as before.
- [ ] AC5: A clean reconcile at a merge leaves a decision record `conductor_digest.reconcile` by `queue`, and the digest
      lists the campaign in `reconciled`. A reconcile that failed, was skipped or added a `minor` finding leaves neither.
- [ ] AC6: A runner start on changed `src/nightwright/agentic/` code leaves a `code_changed` record by `queue`; a start
      on the same code leaves none.
- [ ] AC7: A conductor follower reload that changes no skill prints nothing. A reload that changes a skill, or with a
      failed diff, and a `code_changed` exit print as before.
- [ ] AC8: `runner_behind` is raised once when a running, not draining runner has stayed on old code for over 600
      seconds, and not otherwise.
- [ ] AC9: The `nw-conduct` decision table matches the design above, including a `runner_behind` row.

## Test plan

- **Automated tests:**
  - `tests/test_limit_held_alerts.py` (new, `pytestmark = pytest.mark.fast`): with a recorded period and wait, holding
    of the three event types, the ping's omissions, the digest entry and its text form, no delivery of a limit-only
    digest, the return of alerts after the period ends (injected clock), and the unchanged cases (AC1 to AC4).
  - `tests/test_runner_rows.py` (new, `pytestmark = pytest.mark.fast`): reconcile record and `reconciled` for clean,
    failed, skipped, minor-finding and no-spec closes; the start record for changed and unchanged code; `runner_behind`
    for old code, drain, stale lease, short age and repeat (AC5, AC6, AC8).
  - `tests/test_events_follow_reload_e2e.py` (extend): silent reload, and printed lines for a skill change and a
    `code_changed` exit (AC7). Existing assertions that expect a `code_reloaded` line for a conductor follower are
    updated to the new behavior.
  - `tests/test_agentic_conductor_guard.py` (extend): the skill has the `runner_behind` row and names `reconciled` and
    `usage_limit` (AC9).
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** `tests/test_agentic_quiet.py`, `tests/test_order_late.py` and `tests/test_agentic_events.py`
  pass, and the project's gates pass.

## Rollout / migration

No data moves. A digest file without `usage_limit` reads as empty. The first runner start after the merge records a
confirmation if the agentic code changed, and a follower on the old code prints its last `code_reloaded` line. A
conductor re-reads `nw-conduct` on the reload, because this work changes a skill.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
