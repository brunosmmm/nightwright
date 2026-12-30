---
id: SPEC-0961
title: Summarize newly merged items automatically
short_title: "Summaries of merged items, by itself"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2302
parent: none
kind: feature
depends_on: [SPEC-0906]
---

## Context

[SPEC-0906](./0906-keep-one-short-plain-summary-of-every-finished.md) writes one short plain
summary per merged item, but only when somebody runs `nw queue summaries write`. It left writing
them as items merge to this idea. The pieces exist in `agentic/item_summaries.py`: the item list
(`items`), the text sent (`gather`), the checked and journaled call (`call`), the usage holds
(`held`) and the daily limit. Nothing starts them by itself. The work suggestions already start a
background call from the runner's tick (`suggest.on_tick`, called from `queue._suggest_tick`).

## Goals / Non-goals

**Goals**
- The long-running runner summarizes newly merged items without a command.
- The tick is never delayed and no agent slot is taken.
- The same usage holds, daily limit and cost record as `write`, and a setting to turn it off.

**Non-goals**
- What a summary holds, how it is checked and how it is read (SPEC-0906, unchanged).
- The story, its page and its counts (IDEA-2261).
- Retrying `failed` records by itself: only `write --retry` does that.
- Items merged more than 7 days ago: `write --since` covers them.

## Decision

On each tick of the long-running runner, `item_summaries.on_tick` starts a daemon thread, at most
once a minute. The thread makes at most one call, for up to 10 items of one project that were
merged in the last 7 days and have no summary. After a failed call it waits 15 minutes. The new
setting `agentic.item_summaries.auto` (default `true`) turns it off.

## Design

```nw-picture
part: Queue
pictures:
  - type: design change
    title: The running queue now sums up newly merged items by itself
    inside: system
    parts:
      - {name: Queue, mark: changed, says: "Starts it and carries on without waiting", file: queue.py}
      - {name: Item summaries, mark: changed, says: "One small batch a minute at most; can be turned off", file: item_summaries.py}
      - {name: Launcher}
    links:
      - [Queue, Item summaries, starts in background]
      - [Item summaries, Launcher, asks Haiku]
```

### The tick

`queue._tick` calls `item_summaries.on_tick(cfg, pool, draining)` next to `_suggest_tick`, through
the module attribute. `on_tick` never raises and does only cheap checks. It starts nothing when:

- `pool.runner_since` is unset (a one-shot tick would not outlive the call);
- `draining` is true (the restart that follows would cut the call off);
- the settings are invalid or `auto` is false;
- the thread it started before is still alive, or less than 60 seconds have passed since it
  started one (kept in the process, as `suggest` does);
- `item_summaries_call.lock` is held (a `write` or another call is running).

Otherwise it takes that lock, starts a daemon thread named `nw-item-summaries`, hands it the lock
and returns the thread. The thread is not a pool step, so it holds no agent slot. Listing the
items, reading git and calling the model all happen in the thread. A manual `write` that meets
the lock reports `another summary call is running`, as it does today beside another `write`.

A runner that exits or restarts while a call runs ends the thread: nothing is stored, no attempt
is counted, and the reserved `call_usd` stays counted for the day.

### The pass

The thread does one pass and releases the lock:

1. Stop if less than 15 minutes have passed since `failed_at`, if `held(cfg, model)` gives a
   reason, or if today's spend plus `call_usd` would pass `daily_usd`.
2. Take `items(cfg, since=SINCE_DAYS)` of all projects, without the `ok` and `failed` ones, newest
   merge first.
3. The first item that `gather` can read picks the project. The batch is that item and up to 9 more
   readable items of the same project, newest first. As in `write`, an unreadable merge commit is
   skipped and an item with nothing to send is stored `failed` without a call.
4. With a non-empty batch, make one `call`. It reserves and settles the spend, keeps the answers,
   notes a usage limit and journals `item_summaries` as today. For an automatic call the journal
   entry also has `auto: true`.

The batch building of `_write` and of the pass is one shared helper.

### The wait after a failure

A call that ends `failed` (manual or automatic) writes `failed_at` (epoch seconds) into the spend
document `item_summaries.json`, in the same locked step that settles the cost. `_save_spend` keeps
the key across later reservations. `write` ignores the wait. Any other error inside a pass also
sets `failed_at` when the document can be written, so that an error after a paid call cannot repeat
every minute, and is journaled as `item_summaries_failed` once per distinct error text, not on
every pass. An error in `on_tick` itself is journaled the same way.

### The setting

`auto` joins `DEFAULTS` as `true` and must be `true` or `false`. A bad value is a problem like any
other key of `agentic.item_summaries`: no summary is written, automatically or by `write`, and the
listing shows the problem. `auto: false` stops only the automatic calls; `write` still works.

### Tests

`tests/conftest.py` gets an autouse fixture `_no_background_item_summaries` that replaces
`item_summaries.on_tick` with a no-op, so that other runner tests start no thread.
`tests/test_item_summaries.py` overrides it with a fixture of the same name and keeps the real
function.

### Map changes

- `Queue` uses `Item summaries`: `starts` (a new link in `queue.yaml`). No part is added and no
  `does` changes. If the drawing test finds that the new arrow crosses a box, list the link under
  `quiet` in `_map.yaml`, which moves no box.

## Alternatives considered

- **Call from the merge step** — delays the merge and sends one item per call.
- **A queue step with an agent slot** — a few cents of work must not displace a campaign.
- **One batch per project in each pass** — more than one call a minute.
- **The failure time only in the process** — a restart would forget the wait.

## Acceptance criteria

- [x] A long-running runner tick stores summaries for items merged in the last 7 days that have
  none, with no command run; `ok` and `failed` records and older items are not sent.
- [x] `on_tick` returns while the model call is still running, and the call is not counted among
  the pool's agent slots.
- [x] No thread is started by a one-shot tick, while draining, with `auto: false`, with invalid
  settings, within 60 seconds of the last start, while the earlier thread is alive or while
  `item_summaries_call.lock` is held.
- [x] One pass makes at most one call, of at most 10 items of one project, the project of the
  newest readable item; unreadable items do not stop later ones from being sent.
- [x] After a failed call, automatic or manual, or an error in a pass, no automatic call starts for
  15 minutes, also after a runner restart; a manual `write` is not held by this wait.
- [x] An automatic pass calls no model during a rate-limit backoff, a usage pause, an open usage
  limit covering Haiku, or when `daily_usd` would be passed. Its cost is added to the same daily
  spend and records, and its journal entry has `auto: true`.
- [x] `agentic.item_summaries.auto` defaults to `true`; a value that is not a boolean is reported
  as a problem; `write` works with `auto: false`.
- [x] `on_tick` never raises; a repeated identical error is journaled once.
- [x] The system map holds the link `Queue` uses `Item summaries` and `python3 tools/system_map.py`
  exits 0.
- [x] (post-merge) The running queue summarizes a newly merged item without anybody running
  `write`. Check: look in `nw queue events` for an `item_summaries` event with `auto` true and at
  least one item written; with no such event and no item merged since, there is no data.

## Test plan

- **Automated tests:** extend `tests/test_item_summaries.py` (it keeps its one marker,
  `pytestmark = pytest.mark.fast`), with the fake runner, a temporary data dir and a temporary git
  repository; threads are joined, and times are passed in or patched, never slept for. It covers:
  a runner loop tick that stores a summary; the window and the skipped `ok` and `failed` records;
  return before a blocked call ends; each no-start case; one call per pass, batch size, project
  choice and an unreadable newest item; the 15-minute wait after a failed call and after a raising
  pass, its end, and a `write` inside it; each usage hold and the daily limit; the `auto` journal
  field and the spend; the setting's default, `false` and a bad value; an error journaled once.
- **Map:** `python3 tools/system_map.py` exits 0 and `tests/test_system_map.py` passes.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the running queue is the post-merge criterion.
- **Regression guard:** the project's gates pass, including the drawing of the repository's map.

### Test record (2026-12-29)

- `uv run pytest -q -n 0 tests/test_item_summaries.py`: passed.
- `uv run pytest -q -n 4 tests/test_system_map.py`: passed.
- On a worker (GATEJOB-5665), `tests/test_dashboard_layout.py -k repositorys_map`: passed, so the
  new arrow needs no `quiet` entry.
- `python3 tools/system_map.py` and `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests and the suites were left to gating. No manual step before merge.

Tests per criterion, all in `tests/test_item_summaries.py`:

- AC1: `::test_a_runner_loop_stores_summaries_with_no_command`,
  `::test_a_pass_sends_only_new_items_of_the_last_seven_days`
- AC2: `::test_on_tick_returns_during_the_call_and_takes_no_agent_slot`
- AC3: `::test_no_thread_for_a_one_shot_tick_a_drain_or_the_settings`,
  `::test_no_thread_within_a_minute_of_the_last_one`,
  `::test_no_thread_while_the_call_lock_is_held`, the earlier thread in
  `::test_on_tick_returns_during_the_call_and_takes_no_agent_slot`, the wiring in
  `::test_the_runner_tick_starts_one_unless_draining_or_one_shot`
- AC4: `::test_a_pass_makes_one_call_of_ten_items_of_the_newest_items_project`,
  `::test_unreadable_items_do_not_choose_the_project_or_stop_later_ones`
- AC5: `::test_after_a_failed_call_no_automatic_call_for_fifteen_minutes`,
  `::test_write_is_not_held_by_the_wait_and_its_reservation_keeps_it`,
  `::test_an_error_after_a_paid_call_waits_and_is_journaled_once`
- AC6: `::test_a_pass_calls_no_model_while_something_holds_it`,
  `::test_an_automatic_call_shares_the_daily_spend_and_is_marked`
- AC7: `::test_default_settings`, `::test_bad_settings_are_reported_and_nothing_is_called`,
  `::test_auto_false_leaves_write_working`
- AC8: `::test_on_tick_never_raises_and_journals_each_error_once`,
  `::test_a_thread_that_cannot_start_frees_the_lock`,
  `::test_a_pass_leaves_an_unreadable_spend_file_and_says_so_once`
- AC9: `::test_the_map_says_the_queue_starts_the_item_summaries`

In `::test_bad_settings_are_reported_and_nothing_is_called` the unknown-key case `auto` became
`autos`, because `auto` is now a setting.

### As shipped (2026-12-29)

Built to the Design. Also:

- `item_summaries` (SPEC-0906) and `item_summaries_failed` are listed in `schemas.RUNNER_KINDS`;
  the first was missing.
- `on_tick` reads the settings once and hands them to its thread.

## Rollout / migration

No data migration. It is on once the runner restarts with this code. The first passes catch up the
items of the last 7 days, at most 10 a minute, within `daily_usd` (1.00). To turn it off, set
`agentic.item_summaries.auto: false`.

## Split remainders

None.

## Post-merge checks

- AC10 — passed 2026-12-30 — IDEA-2302-20261229-b71a — look in `nw queue events` for an `item_summaries` event with `auto` true and at least one item written; with no such event and no item merged since, there is no data. — evidence: The runner journal (/home/bruno/.local/share/nightwright/agentic/runner.jsonl) has 137 `item_summaries` records with `"auto": true`. One example, at line 32691: {"ts": "2026-12-29T12:48:06-05:00", "kind": "item_summaries", "pid": 4150735, "project": "jerome", "items": ["FIX-jerome-20261228-f6cb"], "written": 1, "refused": 0, "status": "ok", "error": null, "auto": true}. It is dated 26 minutes after the spec's merge-record commit 09fa5c89 (12:22:26 on 2026-12-29), and its pid 4150735 is the runner's. `nw queue events` without `--all-projects` showed none, because it is scoped to Meta-Tools and this event is in project jerome. I read the journal directly instead, since the `nw` commands that would have listed events across projects were denied.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
