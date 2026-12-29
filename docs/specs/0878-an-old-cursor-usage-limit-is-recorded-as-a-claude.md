---
id: SPEC-0878
title: "An old Cursor usage limit is no longer recorded as a Claude one"
short_title: "Old Cursor limit recorded as Claude"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2185
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0872, SPEC-0867]
---

## Context

[SPEC-0867](./0867-held-up-time-names-usage-limits-as-a-cause-of.md) keeps every usage limit as a period in
`<agentic>/usage-limits.jsonl`, and built the past periods once from the `run_failed` events.
[SPEC-0872](./0872-held-up-time-names-a-usage-limit-as-its-own-cause.md) counts waiting time from them.

Seen 2026-12-28: the Cursor wall of 2026-11-10 ("Weekly usage limit reached. It resets in 5 days.") is kept
as `claude:weekly` and ends the same evening. All its 164 cut runs recorded a `grok-4.7-*` or `composer-2.5`
model. Two causes, both in `agentic/usage_limits.py` and `agentic/persona_gate.py`:

- Old run records have no `backend`. `_backend_of_wording` then decides from the text, and `resets` reads as
  Claude. The backfill (`_old_failures`) does not look at the run record at all.
- `named_reset` does not read "resets in N days", so the period ends with the last `rate_limited` wait.

The file exists now, so the backfill does not run again.

## Goals / Non-goals

**Goals**
- The model a run recorded decides its backend when no backend is recorded.
- "resets in N days" is the reset time of the limit.
- The past record is rebuilt once, and no period recorded live is lost or changed.

**Non-goals**
- New runs that record their backend: their backend is taken as before.
- What the usage pause holds and for how long, including which walls also pause spec reviews
  (`persona_gate._is_claude_limit`).
- A new way to find when work resumed after a past limit: a rebuilt period gets no resume from old
  successful runs.
- The waiting causes and their rule (SPEC-0872).

## Decision

A run's backend is its recorded `backend`, else what its recorded model says, else what the wording says. The
backfill follows the same order. `named_reset` reads "resets in N days". A file built by the old backfill is
rebuilt once: the backfilled periods are computed again, the live ones are copied unchanged, and the old file
is kept beside it.

```nw-picture
part: Queue
picture: none
```

## Design

### Backend of a run (`agentic/usage_limits.py`)

One function, `_backend_of_run(cfg, record, text)`, replaces the two direct uses of `_backend_of_wording`
(in `note_wall` and `_old_failures`):

1. `record["backend"]` when set.
2. Else by `record["model"]`, lower-cased:
   - `claude` for `opus`, `sonnet`, `haiku`, `fable` or an id starting `claude-`. This is checked first,
     because `sdk_models.yaml` also lists Claude ids.
   - `cursor` for an id that the cursor map's aliases name (`cursor_map.load_cursor_map`), or that is a
     non-Claude key of `sdk_models.yaml` (`cursor_map.load_sdk_models`, `default` left out), alone or
     followed by `-<suffix>` (`grok-4.7-xhigh`). A cursor map that fails to load leaves the catalog.
3. Else, with no model or one that neither rule knows, `_backend_of_wording(text)` as today.

`_old_failures` reads each failed run's `run.json` under `store.runs_dir(cfg, campaign)/<run>`; a missing or
unreadable one counts as an empty record. A model limit stays `claude`.

### "resets in N days" (`persona_gate.named_reset`)

After the epoch and clock forms, `resets in N day(s)` (any case, N from 1) gives the given moment plus
N × 86400 seconds. The day count is rounded by the provider, so the time is approximate. It is recorded as
`reset_at`; the backfill then takes it as `until` (`_group_until`), as for any named reset.

`persona_gate.reset_at` refuses a reset more than `MAX_RESET_WAIT_S` ahead, so the usage pause does not
change. A live period records the `reset_at` too and keeps the pause's `until`. While it holds, the wait label
and the forecast of SPEC-0872 use that reset.

### The rebuild (once)

A file written by the new code starts with the line `{"rebuild": 1}`. `read_periods` already skips a line with
no `id`. `_backfill_locked` (under `_rate_lock`, from `tick` and `note_cut`) then does one of:

- **No file:** the backfill, with the marker line first.
- **File with the marker:** nothing.
- **File without it:** the rebuild.

The rebuild:

1. Copies the file to `usage-limits.jsonl.before-rebuild`, unless that exists.
2. Keeps every period whose `source` is `live`, field for field, with its `id`.
3. Runs the backfill's computation over the `run_failed` events, leaving out each run that a live period lists
   in `cut_runs`.
4. Keeps a non-live old period as it was when neither step 2 nor step 3 lists any of its cut runs (its events
   are gone).
5. Carries `resumed_at` of an old non-live period to the rebuilt period of the same backend that lists its
   last cut run, and sets `end` to the earlier of `until` and `resumed_at`.
6. Writes the marker and the periods, ordered by `start`, atomically (`export._atomic_write`). Where a live
   and a rebuilt period have the same `id`, the live one is written.

It emits no events. A failure is journalled (`usage_limit_record_failed`, `where: rebuild`), leaves the file
as it was and is tried again at the next call; a `note_cut` that triggered it still records its cut.

For the 2026-11-10 wall this gives one `cursor:weekly` period from 2026-11-10 to about 2026-11-15.

## Alternatives considered

- **Edit the one wrong record** — other records built the same way would stay wrong, and it is not repeatable.
- **Delete the file and let the backfill run** — loses the periods recorded live.
- **Teach the wording rule that "resets in" is Cursor** — guesses from text when the run says its model.

## Acceptance criteria

- [x] AC1: A cut run with no recorded backend and a `grok-*`, `composer-*` or cursor-map model is recorded as
  `cursor`, also when its message says "resets"; one with `sonnet` or a `claude-*` model is `claude`, also
  when its message has Cursor's wording. This holds live and in the backfill.
- [x] AC2: A recorded backend wins over the model, and with no model or an unknown one the wording decides as
  before.
- [x] AC3: "It resets in 5 days" gives a `reset_at` 5 days after the cut, a backfilled period's `until` is that
  time, and `persona_gate.reset_at` still returns None for it.
- [x] AC4: A file without the marker, holding the wrong `claude:weekly` period, ends up with a `cursor:weekly`
  period and no `claude` one for those runs; its old content is in `usage-limits.jsonl.before-rebuild`.
- [x] AC5: The rebuild leaves every live period as it was, lists no run in two periods, keeps a backfilled
  period whose events are gone, and keeps a `resumed_at` of an unchanged backend.
- [x] AC6: The rebuild runs once, emits no event, and a failed one leaves the file unchanged, is journalled,
  lets the cut being noted be recorded and is tried again.
- [x] (post-merge) The real record holds the 2026-11-10 wall as `cursor:weekly`. Check: after the runner has
  ticked on the merged code, read `usage-limits.jsonl` in the agentic data directory; it starts with the marker
  line, has a `cursor:weekly` period starting 2026-11-10 with a `reset_at` about 5 days later, and no
  `claude:weekly` period starting that day. With no marker line yet there is nothing to judge.

## Test plan

- **Automated tests:** extend `tests/test_usage_limits.py` (it keeps its one `pytestmark = pytest.mark.fast`):
  - AC1, AC2: parametrized live cuts and backfill cases over recorded backend, model (`grok-4.7-xhigh`,
    `composer-2.5`, a cursor-map override, `sonnet`, `claude-haiku-5-5`, unknown, none) and wording.
  - AC3: `named_reset` and `reset_at` on "resets in 5 days" and "resets in 1 day", and the backfilled `until`.
  - AC4, AC5: a fixture file without the marker, with a wrong backfilled period, a live period whose runs also
    have `run_failed` events, a backfilled period without events and one with `resumed_at`.
  - AC6: a second tick changes nothing; no event is appended; a patched write failure, then a success.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** `tests/test_usage_limit_waits.py` and `tests/test_thrash_brakes.py` pass; the project's
  gates pass.

### Test record (2026-12-29)

`uv run pytest -q tests/test_usage_limits.py tests/test_usage_limit_waits.py tests/test_thrash_brakes.py`:
234 passed. `python3 tools/test_tiers.py --check`: exit 0. The affected tests were left to gating.

All tests named here are in `tests/test_usage_limits.py`.

- AC1: `tests/test_usage_limits.py::test_the_backend_of_a_cut_run` (live and backfill),
  `::test_a_cursor_map_that_fails_to_load_leaves_the_catalog`
- AC2: `::test_the_backend_of_a_cut_run`, `::test_the_backfill_reads_a_missing_or_unreadable_run_record_as_empty`
- AC3: `::test_a_reset_in_days_is_named_but_holds_no_pause`, `::test_a_named_time_comes_before_a_count_of_days`,
  `::test_a_reset_in_days_ends_the_backfilled_period_and_is_kept_live`
- AC4: `::test_the_rebuild_corrects_the_backend_and_keeps_the_old_file`
- AC5: `::test_the_rebuild_corrects_the_backend_and_keeps_the_old_file`,
  `::test_a_resume_after_until_leaves_the_rebuilt_end_at_until`, `::test_a_live_period_wins_its_id_over_a_rebuilt_one`,
  `::test_the_rebuild_leaves_out_the_runs_a_live_period_lists`
- AC6: `::test_the_rebuild_runs_once`, `::test_a_failed_rebuild_leaves_the_file_and_is_tried_again`,
  `::test_a_cut_is_recorded_when_its_rebuild_fails_and_the_next_rebuild_keeps_it`,
  `::test_an_empty_old_file_gets_the_marker_and_a_kept_copy_is_not_overwritten`

### As shipped

As designed, with these details:

- A recorded model id starting `grok-` or `composer-` is `cursor` also when neither the cursor map nor the
  catalog lists it, as AC1 says.
- The cursor map's ids include those of its `alias_map`. A project's own `.nw/cursor_map.yaml` is not read.
- The count in "resets in N days" is read up to 999.
- A rebuilt period that gets a `resumed_at` has its `recovery` computed up to that time.
- The old file is copied through a `.part` file, so a failed copy is not taken for the kept one.
- `test_the_first_queue_tick_writes_the_file_even_when_empty` now expects the marker line instead of an
  empty file, because the Design puts that line in every file the new code writes.

## Rollout / migration

The first tick on the merged code rebuilds the file. To go back, copy `usage-limits.jsonl.before-rebuild` over
it; the new code would then rebuild it again.

## Split remainders

None.

## Post-merge checks

- AC7 — passed 2026-12-29 — IDEA-2185-20261228-bf13 — after the runner has ticked on the merged code, read `usage-limits.jsonl` in the agentic data directory; it starts with the marker line, has a `cursor:weekly` period starting 2026-11-10 with a `reset_at` about 5 days later, and no `claude:weekly` period starting that day. With no marker line yet there is nothing to judge. — evidence: I read /home/bruno/.local/share/nightwright/agentic/usage-limits.jsonl. Line 1 is {"rebuild": 2}, which matches _MARKER in usage_limits.py:28. Line 4 is id "cursor:weekly:2026-11-10T15:24:34-05:00" (backend cursor, kind weekly), with start 2026-11-10T15:24:34-05:00 and reset_at 2026-11-15T17:58:24-05:00, about 5 days later. The only claude:weekly period is "claude:weekly:2026-11-05T16:14:13-05:00" (line 3), which starts 2026-11-05 and resets 2026-11-09. No claude:weekly period starts on 2026-11-10. Live-source records dated 2026-12-29 follow, so the runner has ticked on the merged code.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
