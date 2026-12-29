---
id: SPEC-0882
title: "A weekly limit's reset date is understood"
short_title: "Weekly limit reset date"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2219
parent: SPEC-0865
kind: feature
tags: [queue]
---

## Context

The claude CLI names the reset of a weekly limit with a date: `You've hit your weekly limit · resets Nov 9, 12am
(America/New_York)` (run 001 of FIX-Meta-Tools-20261105-bf03). `persona_gate.named_reset` returns None for it,
because `_RESET_CLOCK_RE` wants the clock time right after "resets". Three things follow:

- nw pauses `USAGE_PAUSE_S` (15 minutes) at a time and tries again for days, each try costing failed runs.
- The record of [SPEC-0867](./0867-held-up-time-names-usage-limits-as-a-cause-of.md) says the limit of 2026-11-05
  ended after 15 minutes.
- "out of usage until TIME" ([SPEC-0874](./0874-the-runner-checks-that-the-conductor-is-alive-not.md)) has no
  lasting time to show.

## Goals / Non-goals

**Goals**
- A reset named by month and day is read, with or without a clock time and a zone, also over a year change.
- The pause lasts until that reset and is checked again a few times a day.
- The limit's record holds until that reset, and the record of 2026-11-05 is corrected.
- Every limit message found in past runs is in a tested table.

**Non-goals**
- A clock time without a date, an epoch and "resets in N days": read and paused as before.
- The pause stays one for the whole machine, as for a 5-hour limit. So in a weekly claude limit, steps of another
  backend also start only between two pauses, now every 6 hours instead of every 15 minutes.
- What counts as an account limit, and which walls also pause spec reviews.
- The wording of the waiting label and of "out of usage until TIME".

## Decision

`named_reset` reads a month and day as the next such date after the cut. Such a reset pauses nw until it, but for
at most 6 hours at a time, so the limit is tried again at most four times a day. The limit's period lasts until the
reset itself, and ends earlier when a run succeeds. The record is rebuilt once more, which corrects the 2026-11-05
period.

```nw-picture
part: Queue
picture: none
```

## Design

### Reading the date (`agentic/persona_gate.py`)

A new function `dated_reset(msg, now_e) -> float | None` reads, in any case:

- "resets" (optionally followed by "on" or "at"), a month name (`Jan` or `January`, and so on; also `Sept`) and a
  day of the month;
- then optionally a clock time after a comma, "at" or a space (`12am`, `5:20 pm`);
- then optionally a zone in parentheses.

It returns the next such moment: the one of the cut's year unless that plus `RESET_MARGIN_S` is not after `now_e`,
else the one of the following year. With no clock time it is the start of that day. With no zone it is local time.

It returns None for a date that does not exist, an impossible clock time or an unknown zone, and for a result more
than `MAX_DATED_RESET_S` (32 days) ahead. The last rule keeps a message whose date has just passed from pausing nw
for a year. Such a limit is polled every 15 minutes as today.

`named_reset` tries the forms in this order: epoch, date, clock time, "in N days".

### The pause (`persona_gate.reset_at`)

For a dated reset, `reset_at` returns the earlier of `reset + RESET_MARGIN_S` and `now + MAX_RESET_WAIT_S`
(6 hours). `note_usage` and `_write_pause` stay as they are: a later end already running is left alone. When the
6 hours are over, steps start again as after any pause. If the limit still holds, the failed run names the same date
and the next pause follows. If it was lifted early, work goes on. For every other form `reset_at` is unchanged,
including None for a time more than 6 hours ahead.

### The record (`agentic/usage_limits.py`)

`note_wall` records `reset_at` through `named_reset`, as today. When the run's limit message
(`PG._limit_message`) names a dated reset, the period's `until` is the later of the pause's end and
`reset + RESET_MARGIN_S`, not the pause's end alone. So:

- `covering` gives the reset to "out of usage until TIME", and the waiting label and forecast of
  [SPEC-0872](./0872-held-up-time-names-a-usage-limit-as-its-own-cause.md) show it;
- `tick` does not close the period between two checks;
- the first successful run of that backend that started after the last cut still ends it (`_note_resume`).

A limit of one model (`note_run`) and the backfill take the date through `named_reset` with no further change.

### The second rebuild

The marker becomes `{"rebuild": 2}`, so a file with `{"rebuild": 1}` or with no marker is rebuilt once by the
rules of [SPEC-0878](./0878-an-old-cursor-usage-limit-is-recorded-as-a-claude.md). The old file is copied to
`usage-limits.jsonl.before-rebuild-2`; the copy of the first rebuild is not touched. The backfill then reads the
date, so the 2026-11-05 `claude:weekly` period gets `reset_at`, `until` and `end` of
`2026-11-09T00:00:00-05:00`. Periods recorded live are copied unchanged.

### The wording table

A table in `tests/test_usage_limits.py` holds every distinct limit message of the `run_failed` events in the
agentic data directory on 2026-12-29, verbatim, each with its expected kind, backend and reset:

- `Weekly usage limit reached. It resets in 5 days. Buy credits to keep going now, or upgrade your plan for more weekly usage.`
- `You've hit your 5-hour limit · resets TIME (America/New_York)`, one row each for `2:20am`, `5:20am`,
  `11:20am`, `3:20pm`, `4:20pm`, `8:20pm` and `9:20pm`
- `You've hit your session limit · resets 2:50pm (America/New_York)`
- `You've hit your weekly limit · resets Nov 9, 12am (America/New_York)`

The implementer adds any further distinct message it finds there.

## Alternatives considered

- **Pause straight until the reset** — a limit lifted early (a bigger plan, bought usage) would leave nw idle for
  days.
- **One probe run while everything else stays paused** — needs its own admission rule; four ordinary tries a day
  cost little.
- **Edit the 2026-11-05 line by hand** — not repeatable, and other machines' records would stay wrong.

## Acceptance criteria

- [x] AC1: `named_reset` reads the 2026-11-05 message, cut at 2026-11-05 16:14 in New York, as 2026-11-09 00:00
      there. It also reads a full month name, a date with a clock time, without one and without a zone.
- [x] AC2: Cut on 2026-12-30, `resets Jan 2` gives 2027-01-02. A date that does not exist, an impossible clock time,
      an unknown zone and a date more than 32 days ahead give None.
- [x] AC3: With a dated reset days ahead, the usage pause ends 6 hours after the cut; with one less than 6 hours
      ahead it ends `RESET_MARGIN_S` after the reset. A second cut 6 hours later pauses 6 hours again.
- [x] AC4: For a dated reset days ahead, the period's `reset_at` is the date and its `until` is
      `RESET_MARGIN_S` later; `covering` returns that `until` after the pause has ended, and a `tick` then leaves the
      period open.
- [x] AC5: A successful run of the same backend that started after the last cut ends that period before its reset.
- [x] AC6: A file marked `{"rebuild": 1}` that holds the 15-minute 2026-11-05 period is rebuilt once: that period
      ends at the named reset, live periods are unchanged, the old content is in
      `usage-limits.jsonl.before-rebuild-2`, an existing `.before-rebuild` is untouched and no event is emitted.
- [x] AC7: Every message of the wording table gives its expected kind, backend and reset.
- [x] AC8: A clock time without a date, an epoch and "resets in N days" pause as before.
- [x] (post-merge) The real record holds the 2026-11-05 limit until its reset. Check: after the runner has ticked on
      the merged code, read `usage-limits.jsonl` in the agentic data directory; it starts with `{"rebuild": 2}`, and
      the `claude:weekly` period starting 2026-11-05 has `reset_at` and `end` of 2026-11-09T00:00:00-05:00. While the
      first line is not `{"rebuild": 2}` there is nothing to judge.

## Test plan

- **Automated tests:**
  - `tests/test_usage_limits.py` (it keeps its one `pytestmark = pytest.mark.fast`): AC1 and AC2 as parametrized
    `named_reset` cases; AC4 and AC5 with a live cut, a `covering` call, a `tick` and a successful run; AC6 with a
    fixture file marked `{"rebuild": 1}` and `run_failed` events; AC7 as the wording table. The SPEC-0878 tests
    that expect `{"rebuild": 1}` or `.before-rebuild` for a new rebuild move to the new marker and name.
  - `tests/test_thrash_brakes.py` (it keeps its marker): AC3 and AC8 as cases of
    `test_the_pause_ends_at_the_named_reset` and a two-cut test.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** `tests/test_usage_limit_waits.py` passes; the project's gates pass.

### Test record (2026-12-29)

`uv run pytest -q tests/test_usage_limits.py tests/test_thrash_brakes.py tests/test_usage_limit_waits.py`:
273 passed. `python3 tools/test_tiers.py --check` exits 0. The affected tests were left to gating. The
`run_failed` events held no limit message beyond those listed under the wording table.

- AC1, AC2: `tests/test_usage_limits.py::test_a_reset_named_by_month_and_day`
- AC3: `tests/test_thrash_brakes.py::test_the_pause_ends_at_the_named_reset`,
  `::test_a_limit_that_still_holds_pauses_6_hours_again`
- AC4, AC5: `tests/test_usage_limits.py::test_a_dated_reset_holds_the_period_past_the_pause_until_a_run_succeeds`
- AC6: `tests/test_usage_limits.py::test_the_second_rebuild_ends_the_old_weekly_period_at_its_reset`
- AC7: `tests/test_usage_limits.py::test_every_limit_message_of_past_runs`
- AC8: `tests/test_thrash_brakes.py::test_the_pause_ends_at_the_named_reset`

## Rollout / migration

The first tick on the merged code rebuilds the record. To go back, copy `usage-limits.jsonl.before-rebuild-2` over
it; the new code would rebuild it again. A period recorded live before the merge stays as it is, and the next cut
of a still-running limit extends it to the named reset. Until the merge a weekly limit behaves as before.

## Split remainders

None.

## Post-merge checks

- AC9 — passed 2026-12-29 — IDEA-2219-20261229-d77f — after the runner has ticked on the merged code, read `usage-limits.jsonl` in the agentic data directory; it starts with `{"rebuild": 2}`, and the `claude:weekly` period starting 2026-11-05 has `reset_at` and `end` of 2026-11-09T00:00:00-05:00. While the first line is not `{"rebuild": 2}` there is nothing to judge. — evidence: I read /home/bruno/.local/share/nightwright/agentic/usage-limits.jsonl. Line 1 is exactly {"rebuild": 2}. Line 3 is the period id "claude:weekly:2026-11-05T16:14:13-05:00" (backend claude, kind weekly, start 2026-11-05T16:14:13-05:00). It has reset_at "2026-11-09T00:00:00-05:00", until "2026-11-09T00:00:00-05:00" and end "2026-11-09T00:00:00-05:00".

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test files pass.
- [x] No regressions (the queue's gates).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
