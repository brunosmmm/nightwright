---
id: SPEC-0881
title: "The conductor's watch survives a usage limit and an nw restart"
short_title: "Watch survives limits"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2187
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0874, SPEC-0876]
---

## Context

The conductor learns of queue events from one follower, `nw queue events --follow --for conductor`,
run under a Monitor in its session. When nightwright's code changes, that follower prints
`code_changed` and exits (SPEC-0231), and only the conductor's model can arm it again. Seen on
2026-12-28: an exit during a usage limit left the queue unwatched until a human or the reset. After
the reset nothing prompts the session either: a session that stopped at a limit does not resume by
itself.

Two related things exist. A mailbox follower already restarts itself in place after a preflight
(SPEC-0792 §4), and the runner already wakes a steward through herdr (`agentic/steward_wake.py`,
`agentic/steward_watch.py`). SPEC-0874 raises an absent conductor to the human but arms nothing.

## Goals / Non-goals

**Goals**
- The conductor's watch goes on over a code change without the model doing anything.
- After a usage limit resets, the runner wakes a conductor that has no live watch or has unhandled
  events, at most once per reset.
- No event the follower has printed is printed again by its restart or by the wake.
- The conductor skill says to arm the watch again, also during a limit.
- A second conductor is never started.

**Non-goals**
- Starting, stopping or replacing a conductor session.
- A stand-in conductor (IDEA-2190) and one-conductor enforcement (IDEA-2189).
- Holding alerts a limit causes, or conductor steps without a model (IDEA-2188).
- Changing the absence alert of SPEC-0874.
- The reader-less watch (`--follow` without `--for`): it is not the conductor's watch.
- Arming a watch from the runner: a Monitor belongs to its session and only the session can arm it.

## Decision

A follower with a reader restarts itself in place when a preflight of the new code passes. It keeps
its pid, stdout, cursor and reader lock, and prints `code_reloaded`. When the restart is not safe it
prints `code_changed` and exits, as now.

The runner watches for the reset of a usage limit that covered the conductor. If the conductor then
has no follower while something waits on it, or has a delivered wake it never acked, the runner
types one line into the herdr pane of the registered conductor session, when that session is idle.
It does so at most once per reset. It uses no model and starts no session.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: After a limit resets, the runner nudges a stalled conductor in herdr
    actors: [Runner, Follower, Conductor]
    steps:
      - {at: Follower, says: "if new code passes a check, restarts in place", mark: new}
      - {at: Conductor, says: stops at a usage limit}
      - {at: Runner, says: sees that the limit has reset, mark: new}
      - {from: Runner, to: Conductor, says: "if stalled and idle in herdr, types one line", mark: new}
      - {from: Conductor, to: Follower, says: "if the watch had ended, arms it again"}
```

## Design

### 1. The follower restarts itself

- `events.follow` takes an optional `preflight` callable. The default is None, which keeps today's
  behavior. On a code change it restarts only when the conditions of SPEC-0792 §4 hold: the diff
  did not fail, `pyproject.toml` is not among the changed paths, and the preflight passes. That
  test is shared with `mailbox.follow`, not copied.
- The preflight of `nw queue events` is a child process
  `sys.executable -P -m nightwright <global options> queue events --check-restart`, with a 60 s
  timeout. `--check-restart` is a new hidden flag: it loads the config, reads the events file and
  exits 0. It runs no sync, moves no cursor and takes no lock. Code without the flag exits
  non-zero, so a follower never restarts into code that cannot take over its lock.
- On a restart the follower prints one `code_reloaded` line (the fields of `code_changed`), records
  it as a delivered wake, and returns a restart result that holds the change, the last event id it
  has printed and the open lock descriptor.
- `cli_conduct` stops the herdr supervisor, marks the lock descriptor inheritable, sets
  `NW_FOLLOW_RESUME="<reader>:<fd>:<printed id>"` and calls `os.execv` with the same arguments. If
  `execv` raises, it prints `code_changed` and exits 0.
- `events.follow` reads and removes `NW_FOLLOW_RESUME` before it starts any child process.
  `reader_lock` adopts the descriptor when the variable names this reader and the descriptor is the
  reader's lock file (same device and inode), so the lock is never released. Otherwise it locks as
  now.
- The restarted follower starts with the printed id from the variable. An event at or below it is
  neither printed nor held for a digest again, whether or not it was acked. Events after it are
  handled as usual.
- In uncommitted mode `follow` calls `cursor_set` for a held or filtered event only while no printed
  id is above the cursor, whether it was printed in this poll, an earlier one or before a restart,
  and never with an id at or below the cursor. It checks and writes under the cursor lock. Today a
  later poll commits a held event that lies between two printed wakes and drops `pending`, the value
  §2 reads. Held events left uncommitted are read again, and the digest ignores ids it has seen.
- `--no-code-watch` is unchanged. This applies to every reader of `--follow --for`.
- Every table that lists the follower's synthetic lines (event kinds, wake classes, the wake-up
  report) treats `code_reloaded` like `code_changed`.

### 2. Waking after a reset

- `usage_limits.last_reset(cfg, reader, role, now)` returns the latest reset time not after `now`
  of a period that covered the reader's session, or None. It matches backend and model exactly as
  `covering` does, and the two share that match. A period's reset time is its `end` when set, else
  its `until` once passed. Only periods with `source: live` count.
- A new `agentic/conductor_wake.py` has `tick(cfg, now=None, *, wake=None)`, called from the runner
  tick after `steward_watch.tick`. It imports no herdr module (SPEC-0361). A failure is journaled
  as `conductor_wake_failed`, fails nothing else and is retried on the next tick.
- State is `<data_dir>/agentic/conductor_wake.json`: `{reset, done, tried_at, woken_at, why}`.
- A reset is open from 300 s after it until 6 hours after it, while `done` is false and
  `usage_limits.covering` returns None for the conductor. A later reset replaces the record. A
  reset equal to or older than the recorded one is ignored.
- A tick with an open reset sets `done` and types nothing when no registered conductor session is
  alive, or when the conductor needs no wake. It needs one when either holds:
  - **no watch:** `reader_holder(cfg, "conductor")` is None and something waits (a campaign that is
    not terminal, an open escalation, or a non-zero waiting count: the same test as SPEC-0874's);
  - **unhandled events:** the reader's `pending` wake id is greater than its cursor.
- Otherwise the tick runs `nw mailbox wake --to conductor --reason unwatched|unread --json` in a
  child process (30 s timeout), at most once per 60 s. A success sets `woken_at` and `done`. A
  refusal stores `why` and is retried while the reset is open. Each attempt is journaled as
  `conductor_wake` with the reset time, `woken` and `why`.

### 3. The line that is typed

`steward_wake.wake_unwatched` picks the line by address and reason; all checks of
`steward_wake.wake` stay (`agentic.steward_wake`, the placement of the last follower, a live
registered pid in the pane's foreground, an agent that is `idle` or `done`). The steward line is
unchanged. `--reason` is a hidden option that only the conductor address reads.

- `unwatched`: `nw: the usage limit has reset and nobody is following the conductor's events. Arm
  the watch again (/nw-conduct) with --ack of the last event you handled. Start no second conductor.`
- `unread`: `nw: the usage limit has reset and events from #N on are not acked. Handle what you have
  not handled and ack it; arm the watch only if it has ended.` `N` is the cursor plus one.

The line carries no event, so nothing is delivered by it. The wake never launches `claude` or
`cursor-agent` and never opens a pane. A conductor outside herdr is not woken; the reason is
journaled and SPEC-0874's alert still reaches the human.

"Alive" and the pid check need the current pid of a resumed session. So `events.follow` registers
the conductor as `mailbox.follow` registers a steward: with `refresh=True`, `claude_pid` and
`claude_start_ticks`.

The wake types into the pane in the `conductor` entry of `herdr_panes.json`, which today only a
follower inside herdr writes and nothing clears. When the conductor follower runs outside herdr,
`events.follow` removes that entry, after it has taken the reader lock, so only the pane of the
latest conductor follower is ever typed into. A refused second follower removes nothing.

### 4. Skill

`skills/nw-conduct/SKILL.md`:
- Step 3 and the context-reset note: "When the watch ends, arm it again in the same turn, before
  anything else, also during a usage limit and also while waiting for the user. Start no second
  conductor."
- A `code_reloaded` row: the follower restarted itself, do not arm another; re-read the skills named
  in `skills_changed` and run the runner re-exec check of the `code_changed` row.
- The `code_changed` row stays: re-arm at once, also during a limit.

## Alternatives considered

- **The runner arms the watch** — a Monitor belongs to the session; the runner has no way to create
  one, and a follower it started would print to nobody.
- **Release the lock over `execv`, as the mailbox follower does** — leaves a short time in which the
  conductor reads as not following and another follower could take the reader.
- **Re-arm from the persisted cursor alone after a restart** — the conductor's cursor moves only on
  ack, so every unacked line would be printed twice.
- **Wake on every lapse, as for stewards** — SPEC-0874 already alerts the human to an absent
  conductor; the idea asks for a wake after a reset.

## Acceptance criteria

- [x] After a change under `src/nightwright` or `skills` that passes the preflight, the conductor
      follower prints one `code_reloaded` line, recorded as a delivered wake, and keeps running with the
      same pid and stdout.
- [x] The reader lock is held from before the restart until the restarted follower ends: a second
      follower for the reader is refused.
- [x] No event printed before a restart, acked or not, is printed or held for a digest after it, and
      an event appended during the restart is printed once.
- [x] With a failed diff, a changed `pyproject.toml`, a failed preflight or a failing `execv`, the
      follower prints `code_changed` and exits 0.
- [x] `nw queue events --check-restart` exits 0 and leaves cursors and events files unchanged.
- [x] After a reset that covered the conductor, a registered and idle conductor with no follower
      while something waits, or with an unacked delivered wake, gets one typed line with the text
      for its reason. This holds also for a session resumed under a new pid.
- [x] `pending` stays after later polls when a held or filtered event lies between two unacked
      wakes: the cursor stays below the first of them, and it never moves back.
- [x] Nothing is typed when the conductor is followed with nothing unacked, has no live registered
      session, is still covered by a limit, or the reset is older than 6 hours or from a backfilled
      or other-backend period, or whose latest follower ran outside herdr, even while an earlier
      conductor session in a herdr pane is alive.
- [x] One reset causes at most one successful wake, also across runner restarts; a refused wake is
      retried no sooner than 60 s later; a later reset can wake again.
- [x] The wake starts no session and opens no pane, and a failure in it fails no runner tick.
- [x] `skills/nw-conduct/SKILL.md` says to arm the watch again also during a usage limit and has a
      `code_reloaded` row.

## Test plan

- **Automated tests:**
  - `tests/test_events_follow_reload_e2e.py` (new, `pytestmark = pytest.mark.integration`): a real
    follower subprocess over a temporary code checkout and data dir. Commit a change, then assert
    the `code_reloaded` line, the same pid, a refused second follower, no repeat of an unacked
    event, and one delivery of an event appended meanwhile. Also the `code_changed` fallbacks
    (`pyproject.toml` changed, preflight failing) and `--check-restart` writing nothing. Waits use
    `tests/waits.py`.
  - `tests/test_conductor_wake.py` (new, `pytestmark = pytest.mark.fast`): `tick` with a given
    clock, written usage periods and a fake `wake`, for each wake and no-wake case, once per reset,
    the retry spacing, the state surviving a second call and a raising wake. `wake_unwatched` with a
    fake herdr client: the two lines, a busy agent refused, and no herdr call other than the
    process info, pane read and typed line. `reader_lock` adopting an inherited descriptor and
    ignoring a descriptor of another file. A conductor session that follows again under a new pid
    has its row refreshed. The skill file holds the two statements.
  - Also in `tests/test_conductor_wake.py`, driven through `events.follow` in uncommitted mode, with
    no hand-written cursor file: a wake, a held event and a second wake, then a second poll. The
    cursor stays below the first wake, `pending` stays at the second, and `tick` asks for an
    `unread` wake. The same with a filtered event in place of the held one. An ack through the
    second wake during a poll does not move the cursor back.
  - Also there: a conductor follows inside herdr (placement recorded, session alive), then a newer
    one follows outside herdr and stops. The `conductor` placement is gone, `wake_unwatched` types
    nothing and the fake herdr client gets no call. A refused second follower leaves the placement.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** `tests/test_agentic_followers.py`, `tests/test_agentic_codewatch.py`,
  `tests/test_mailbox_follow_reload_e2e.py`, `tests/test_steward_watch.py` and
  `tests/test_conductor_liveness.py` pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_conductor_wake.py tests/test_events_follow_reload_e2e.py`: 54 passed.
- Regression guard plus `tests/test_herdr.py` and `tests/test_usage_limits.py`: 221 passed, 2
  skipped, 1 failed (`test_herdr.py::test_followers_record_their_pane`, see As shipped). After
  the assertion was changed, `tests/test_herdr.py`: 56 passed, 2 skipped.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests were left to the queue's gates. herdr was a fake client in every test.
- After the first gate, `_reexec` in `cli_conduct.py` was added to the raw-output allowlist (the
  Monitor reads that line, as for the mailbox follower's): `tests/test_rich_output_guard.py` passes.
- After the review: `tests/test_conductor_wake.py`, 53 passed. The new AC2 assertion fails when
  `os.set_inheritable` is removed from `_reexec`.

Criteria (`W` = `tests/test_conductor_wake.py`, `E2E` = `tests/test_events_follow_reload_e2e.py`):

- AC1: `E2E::test_restarts_in_place_then_exits_on_a_dependency_change`,
  `W::test_a_safe_change_restarts_and_neither_prints_nor_holds_again`
- AC2: `E2E::test_restarts_in_place_then_exits_on_a_dependency_change`,
  `W::test_reader_lock_adopts_only_the_readers_descriptor`,
  `W::test_a_failing_execv_says_code_changed_and_exits_0` (at `execv`: still locked, on a
  descriptor the new image inherits)
- AC3: `E2E::test_restarts_in_place_then_exits_on_a_dependency_change`,
  `W::test_a_safe_change_restarts_and_neither_prints_nor_holds_again`,
  `W::test_a_restart_with_a_zero_cursor_keeps_the_digest`
- AC4: `W::test_an_unsafe_change_ends_the_follower`,
  `W::test_a_failing_execv_says_code_changed_and_exits_0`,
  `E2E::test_a_failing_preflight_exits_and_check_restart_writes_nothing`
- AC5: `E2E::test_a_failing_preflight_exits_and_check_restart_writes_nothing`
- AC6: `W::test_unwatched_wake_once_per_reset_also_after_a_restart`,
  `W::test_followed_with_an_unacked_wake_is_unread_and_unwatched_wins`,
  `W::test_the_line_for_each_reason`, `W::test_a_session_resumed_under_a_new_pid_is_woken`,
  `W::test_the_runner_tick_runs_the_wake`
- AC7: `W::test_later_polls_keep_the_first_unacked_wake`,
  `W::test_an_ack_during_a_poll_does_not_move_the_cursor_back`
- AC8: `W::test_followed_with_nothing_unacked_is_done`,
  `W::test_followed_with_an_acked_wake_is_done`, `W::test_no_live_session_is_done`,
  `W::test_still_covered_waits`, `W::test_older_than_six_hours_wakes_nobody`,
  `W::test_periods_that_did_not_cover_the_conductor`,
  `W::test_a_newer_follower_outside_herdr_clears_the_old_pane`
- AC9: `W::test_unwatched_wake_once_per_reset_also_after_a_restart`,
  `W::test_refused_wake_retries_no_sooner_than_60s`,
  `W::test_a_later_reset_wakes_again_and_an_older_one_is_ignored`
- AC10: `W::test_the_line_for_each_reason`, `W::test_a_raising_wake_fails_nothing_and_is_retried`,
  `W::test_a_failing_tick_is_journaled_and_raises_nothing`
- AC11: `W::test_the_skill_says_to_arm_again_during_a_limit`

### As shipped (2026-12-29)

- Built to the Design. The test both followers share is `codewatch.safe_to_restart`.
- "Something waits" is now `events.something_waits`, used by SPEC-0874's liveness check and by the
  wake.
- A restarted follower does not reset its digest as a replay does, even when its cursor is 0, so
  an event held before the restart is not held again.
- `tests/test_herdr.py::test_followers_record_their_pane` asserted that a conductor follower
  outside herdr leaves the earlier placement. Design §3 reverses that; the test now asserts the
  entry is gone and the steward's entry stays.

## Rollout / migration

No data moves. A follower already running has no restart code: it exits with `code_changed` once
more when this merges, and the re-armed one restarts itself from then on. The runner picks up the
new tick step when it re-execs.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test files pass.
- [x] No regressions: the project's gates pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
