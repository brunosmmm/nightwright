---
id: SPEC-0874
title: "The runner checks that the conductor is alive"
short_title: "Runner watches the conductor"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2186
parent: SPEC-0865
kind: feature
---

## Context

`note_conductor_liveness` (`src/nightwright/agentic/events.py:1444`, SPEC-0485) runs only inside
`events.sync(ping=True)` (`events.py:1757`), which only an event follower calls (`_sync_or_wait`,
`events.py:1796`). The runner never calls `sync`. So pings, `timeouts_due`, `remind_due`,
`apply_due` and the relaunch request also stop when no follower runs.

On 2026-12-28 the conductor's follower ended on `code_changed` at 14:17 and was not armed again
because of a usage limit. The alarm due after 30 minutes came at 16:21:30, after 7,535 s.

The alarm also only measures a wake that was delivered and not acked. A follower that ends with
everything acked never raises it.

Stewards already have a runner-side watch for a mailbox nobody follows (`steward_watch.tick`,
SPEC-0792). It does not know about usage limits (SPEC-0867, `usage_limits.py`).

## Goals / Non-goals

**Goals**
- The conductor checks and timers run each runner tick, whoever follows.
- An absent conductor is raised once per episode, with what waits on it.
- A conductor or steward covered by a recorded usage limit reads "out of usage until TIME".
- No model is used.

**Non-goals**
- Arming the conductor's watch again (IDEA-2187).
- Holding alerts that a usage limit causes, or doing conductor steps without a model (IDEA-2188).
- A stand-in conductor (IDEA-2190).
- Checks while the runner itself is down; `runner_dead` stays as it is.
- Sweeping pull requests from the runner: it uses the network and stays with the followers.

## Decision

The runner loop runs the follower's sync (without the pull request sweep) after each tick. The
conductor counts as absent when a delivered wake stays unacked, or when a registered conductor has
no follower, for `conductor_unacked_after_s` (default 1800, 0 = off). One absence is one episode:
one event, one mail, one dashboard line and one phone alert. A recorded usage limit that covers
the session's backend changes the wording to "out of usage until TIME". Stewards keep SPEC-0792's
watch and get the same wording and once-only alert.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: The runner raises an absent conductor even when no follower runs
    actors: [Runner, Conductor, Dashboard, You]
    steps:
      - {at: Conductor, says: stops following or stops answering}
      - {at: Runner, says: checks the conductor after each tick, mark: new}
      - {at: Runner, says: "if absent for 30 minutes, opens one episode", mark: changed}
      - {from: Dashboard, to: You, says: "shows it and alerts the phone once", mark: new}
      - {from: Dashboard, to: You, says: "if a usage limit covers it, says until when", mark: new}
```

## Design

### The runner runs the checks

- `events.sync` gains `runner: bool = False`. With `runner=True` it does what `ping=True` does,
  except:
  - it does not call `_maybe_sweep_prs`;
  - it appends a `conductor_ping` only when a conductor session is registered
    (`conductor_cost.sessions(cfg, "conductor")`), and not while no process holds the conductor's
    reader lock and the last ping is still after the conductor's cursor. So an absent conductor
    finds at most one unread ping from the runner.
- `queue.run()` calls it once after each `tick` (not inside `tick`), while holding the lease,
  including while draining. Any error, `EventsLocked` included, is journalled as
  `conductor_checks_failed` and tried again next tick. It never fails the tick.
- Followers keep calling `sync` as before. The events lock and the claims in `escalations.py` and
  `launch.py` already make concurrent callers safe.
- A long step on the runner's main thread delays the checks until it returns. That delay is
  accepted; no second thread is added.

### When the conductor is absent

`note_conductor_liveness` keeps the unacked-wake timer of SPEC-0485 and adds a second one:
`conductor_unfollowed_since`, set while all of these hold, cleared otherwise:

- a conductor session is registered;
- `reader_holder(cfg, "conductor")` is None;
- a campaign is not terminal, an escalation is open, or something waits on the conductor.

An episode opens when either timer is older than `conductor_unacked_after_s`. It is stored in the
projector state as `conductor_episode = {since, after}` (`since`: the older timer's start;
`after`: the cursor then). It closes when the cursor moves past `after`, when the lock is held and
no delivered wake is unacked, or when nothing is live by the third condition above. Closing on a
cursor move restarts `conductor_unfollowed_since` at now, so a conductor that acks and arms no
follower is raised again only after another `conductor_unacked_after_s`. A newer ping or a lost and
re-armed follower without an ack does not open a second one while it is open.

Opening it appends one `conductor_unresponsive` event and sends one mail to `human`. The event
keeps its keys and adds `state`, `until` and `waiting`. The mail is sent with
`noticed=["phone", "desktop"]`, so the dashboard's mail notice does not repeat the alert.

`waiting` is `{parks, mail, answers}`: ids of parked campaigns whose park the conductor owns, the
number of mail-to-conductor events after its cursor, and ids of answered, unapplied escalations
whose carrier is the conductor.

### The state and its words

`events.conductor_absence(cfg, now)` only reads (projector state, cursor, lock, sessions, usage
periods, campaigns) and returns None or `{state, since, until, waiting, text}`. `state`, first
match:

| state | when | text |
|---|---|---|
| `out_of_usage` | an episode is open, or a registered conductor has no follower (`since` is then null), and a limit covers the session | conductor out of usage until TIME |
| `not_following` | episode open, no follower | conductor not watching since TIME |
| `unresponsive` | episode open, follower running | conductor unresponsive since TIME |

A limit **covers** a session when a period of `usage_limits.read_periods` has no `end`, its
`until` is in the future and its `backend` equals the session's backend: the `runner` of the
reader's newest session row, else `claude`. A period of kind `model` counts only when
`launch.settings(cfg, role)["model"]` names that model family. TIME is local `HH:MM`, with the
date when it is not today.

The event's printed line (`events.py:2062`), the herdr notice (`herdr_watch.py:125`) and the mail
use these words. In the `out_of_usage` case none of them says "unresponsive" or asks to stop the
session.

### Dashboard and phone

- `health.conductor` in the snapshot gains `absence` (the function's result). The top line
  (`home.js`, `app.js`) shows `absence.text` and the number of waiting things in place of
  "conductor down"; with no absence it behaves as now. This is text in the existing line.
- `dashboard/watch.py` gets a source for the open episode: key `conductor:<since>`, no hold,
  marked `once`. A channel that has sent a `once` item never sends it again and leaves it out of
  its later messages. The title is "nightwright: conductor absent" when it is the only item. The
  desktop and ntfy line is the state text plus the waiting counts. The push payload adds
  `conductor: {state, until, waiting}` (a count, no names), which `sw.js` turns into the same
  words.
- While an episode is open, the watcher sends no separate `stuck:park:` item for a conductor park.

### Stewards

`steward_watch` already runs each tick and needs a registered, living session. It changes as
follows:

- The `steward_unwatched` question uses "steward of P out of usage until TIME" when a limit covers
  the session (role `steward`), and names the number of unread mails in the steward's mailbox.
- Its watcher item is marked `once`, and `remind_due` does not remind this kind.
- The snapshot's steward row gains `until` for a covered steward with no follower. The top line
  then says "steward out of usage until TIME" instead of "steward down" when every down steward
  is covered; otherwise it says "steward down" as now.

## Alternatives considered

- **A separate timer unit or thread for the checks** — another process to keep alive; the runner is
  already supervised and ticks often.
- **A new event type for "out of usage"** — every consumer of `conductor_unresponsive` would need
  it; a `state` key is enough.
- **Call the checks inside `tick()`** — changes the events of every single-tick caller.

## Acceptance criteria

- [x] With no follower at all, the runner loop appends due pings, `escalation_timeout` events,
      answer and apply reminders, and projects ledger entries into the event stream.
- [x] The runner's call never sweeps pull requests, and an error in it is journalled and does not
      stop the loop.
- [x] Without a registered conductor session the runner appends no ping and no unfollowed alarm.
- [x] While no follower runs, the runner leaves at most one unread ping.
- [x] A registered conductor with no follower and a live campaign is raised after
      `conductor_unacked_after_s`, also when every delivered wake was acked; 0 turns this off.
- [x] An unacked wake is still raised as in SPEC-0485.
- [x] One episode gives one event, one mail and at most one alert per channel, also past
      `remind_s`; after it closes, a new absence raises again.
- [x] The event, mail and alert say what waits on the conductor.
- [x] With a covering limit, the event line, mail, dashboard and alerts say "conductor out of usage
      until TIME" and not "unresponsive". A limit of another backend or of another model does not
      cover it.
- [x] The dashboard's top line shows the absence text for an absent conductor.
- [x] A covered steward reads "out of usage until TIME" in its question and on the dashboard, and
      its `steward_unwatched` item alerts once.
- [x] No step of these checks starts an agent run or calls a model.

## Test plan

- **Automated tests:**
  - New `tests/test_conductor_presence.py` (`pytestmark = pytest.mark.fast`): the runner loop with
    no follower (pings, timeouts, reminders, projection, no sweep, error journalled); no session;
    one unread ping; the unfollowed alarm with an injected clock; episode open, close and reopen;
    acked with no follower: no second event at the next sync, and a new one only after another
    `conductor_unacked_after_s`; the waiting lists; the usage cases (same backend, other backend, model limit, ended period);
    event line and mail text; no persona run started.
  - `tests/test_conductor_liveness.py`: the SPEC-0485 cases still hold.
  - `tests/test_dashboard_notify.py`: the item is sent once per channel across reminder times,
    carries the waiting counts, suppresses conductor park items, and `sw.js` handles the
    `conductor` payload field.
  - `tests/test_dashboard_snapshot.py`: `health.conductor.absence` and the steward `until`.
  - `tests/test_steward_watch.py`: the question's wording and count, and no reminder.
  - `tests/js/page_logic.test.js`: the top line shows the absence text and the waiting count instead
    of "conductor down", also when a follower runs (`unresponsive`); with no absence it is as
    before; it says "steward out of usage until TIME" when every down steward is covered and
    "steward down" otherwise.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the clock and the limit record are injected in the tests.
- **Regression guard:** the test files above and the project's gates pass.

### Test record (2026-12-28)

Run here: `tests/test_conductor_presence.py`, `tests/test_conductor_liveness.py`,
`tests/test_dashboard_notify.py`, `tests/test_dashboard_snapshot.py`,
`tests/test_steward_watch.py`, `tests/test_dashboard_page_logic.py` (runs
`tests/js/page_logic.test.js`), `python3 tools/test_tiers.py --check`,
`python3 tools/spec_lint.py`: all pass. The affected tests were left to gating. No manual step.

Existing tests changed for the new shape: the liveness cases reset `conductor_episode` (and the
unfollowed timer) instead of the removed `conductor_unresponsive_ping`; the snapshot's conductor
dict has `absence`; the top-line cases read `stewardText` instead of `stewardDown`.

After the first gate: `tests/test_runner_selfheal.py` read the `parked` event from `E.sync`'s
return value after `queue run`; the runner now projects it itself, so the test reads the stream
(`E.read_since`), with the same assertion. The file passes (7 tests).

After the later gate: the out-of-usage wording case compared the mail, worded at the test's injected
time, with words built from the real clock, so it passed only on 2026-12-28. It now expects the
injected time for the mail and the real one for the event line and the herdr notice.
`tests/test_conductor_presence.py` passes (37 tests, run on 2026-12-29).

- AC1: `tests/test_conductor_presence.py::test_the_loop_runs_the_checks_with_no_follower`,
  `::test_the_loop_checks_after_the_tick_also_while_draining`
- AC2: `::test_the_loop_never_sweeps_pull_requests`,
  `::test_an_error_in_the_checks_is_journalled_and_the_loop_goes_on`
- AC3: `::test_without_a_registered_session_no_ping_and_no_unfollowed_alarm`
- AC4: `::test_one_unread_ping_while_nobody_follows`
- AC5: `::test_a_conductor_nobody_follows_is_raised_after_the_limit`,
  `::test_the_alarm_needs_something_live`, `::test_no_unfollowed_timer_while_followed_or_when_off`,
  `::test_zero_drops_an_open_episode`
- AC6: `tests/test_conductor_liveness.py::test_unacked_ping_escalates_once`,
  `tests/test_conductor_presence.py::test_an_unacked_wake_with_a_follower_is_unresponsive`
- AC7: `tests/test_conductor_presence.py::test_one_episode_one_event_one_mail`,
  `::test_a_follower_with_nothing_unacked_closes_and_a_new_absence_raises_again`,
  `::test_nothing_live_closes_the_episode`, `::test_an_ack_with_no_follower_restarts_the_timer`,
  `::test_a_partial_ack_restarts_the_unacked_timer`,
  `tests/test_dashboard_notify.py::test_an_absent_conductor_alerts_once_per_channel`
- AC8: `tests/test_conductor_presence.py::test_the_event_and_mail_say_what_waits`,
  `tests/test_dashboard_notify.py::test_an_absent_conductor_alerts_once_per_channel`,
  `::test_sw_js_words_the_conductor_field`
- AC9: `tests/test_conductor_presence.py::test_which_limit_covers_the_conductor`,
  `::test_out_of_usage_words_in_line_mail_and_notice`,
  `tests/test_dashboard_notify.py::test_a_covering_limit_words_the_conductor_alert`
- AC10: `tests/js/page_logic.test.js` "SPEC-0874: the top line shows the absence text and what
  waits, not conductor down", `tests/test_dashboard_snapshot.py::test_health_carries_the_absence_and_a_covered_steward_until`
- AC11: `tests/test_steward_watch.py::test_the_question_says_out_of_usage_and_the_unread_count`,
  `::test_the_item_is_never_reminded`, `tests/test_dashboard_notify.py::test_a_steward_unwatched_question_alerts_once`,
  `tests/js/page_logic.test.js` "SPEC-0874: the steward is out of usage only when every down steward is covered"
- AC12: `tests/test_conductor_presence.py::test_the_checks_start_no_agent_run`

### As shipped

Built to the Design, with these choices where it was silent or needed one more thing:

- A delivered, unacked wake counts as something waiting on the conductor. Without this an episode
  opened by the unacked timer, with no campaign or question open, would close at once and open
  again.
- Closing on a cursor move restarts the unacked timer too, so an ack that leaves the newest wake
  unread does not open a second episode at once.
- The event data and the push payload's `conductor` also carry `since`: "not watching since TIME"
  needs it. `health.conductor.absence` is null when the conductor is not absent.
- The mail, event line and herdr notice name what waits (park ids, unread count, answer ids); the
  desktop and ntfy line and the push give the total ("3 waiting").
- In the `out_of_usage` case the event's printed line leaves out the type name
  `conductor_unresponsive`.
- A failed mail is retried while the episode is open (`conductor_unresponsive_mailed`, as before).
- With `conductor_unacked_after_s` 0 no episode opens. A registered conductor with no follower that
  a limit covers still reads "out of usage" on the dashboard: it is wording, not an alarm.
- A steward question's wording is set when it is filed and is not rewritten, so it says "out of
  usage" only for a limit that covered the steward then; the snapshot's `until` is current.
- SPEC-0792's steward wake is unchanged and still prompts the steward's session. The checks and
  the wording and alert rules added here start no agent run.


## Rollout / migration

No data moves. The runner picks the change up at its next restart. The new projector keys start
empty; an alarm already open under the old keys may be raised once more.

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
