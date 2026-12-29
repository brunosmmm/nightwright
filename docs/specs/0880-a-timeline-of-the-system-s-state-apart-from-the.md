---
id: SPEC-0880
title: "A timeline of the system's state, apart from the work items"
short_title: "Timeline of the system's state"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2152
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0867, SPEC-0874]
---

## Context

nw records what happens to each work item, and since SPEC-0664 why it waited. The state of the system around
the items is spread out:

- `runner.jsonl` (about 20 MB, mostly ticks) has runner starts, stops, drains, config reloads and worker
  updates.
- `events.jsonl` (about 97 MB) has the red-main episodes (`red_main`, `red_main_cleared`).
- `usage-limits.jsonl` (SPEC-0867) has every usage limit.
- `workers.json` and the slot counts hold only the present, so past machine states are lost.

So "why was this held up at 15:00" and "what did this outage cost" take reading several files by hand.

## Goals / Non-goals

**Goals**
- One log of system periods and changes, each with start, end, what and why.
- Built from the journals that already record a fact; new sampling only for what is lost today.
- One reader that joins it with campaign waits by time, shown by `nw system timeline`.
- Bounded size, and reading only what is new (SPEC-0695).

**Non-goals**
- A dashboard page (epic SPEC-0865: it needs a mockup the human has seen).
- Measuring what agents and tests use (IDEA-2153) and recommending settings (IDEA-2154).
- The dashboard notice and admission stop for low temporary space (IDEA-2209). This spec only records it.
- Changing any waiting cause, total, hold or setting, and alerting.
- Work item history in the timeline.

## Decision

A new module builds an append-only log, `system-timeline.jsonl`, from the runner journal, the red-main events
and the usage limit record, and samples the machine states, slot counts, disk and memory that nothing records.
The runner updates it after each tick; the reader updates it from the journals before reading. The first
update fills in the past. One report function joins the periods with campaign waits, and
`nw system timeline [--since --until --project --all-projects --json]` prints it. System periods are shown to every session; the
per-item waiting rows follow the session's project scope.

```nw-picture
part: History
pictures:
  - type: design change
    title: nw keeps one timeline of the system and joins waiting to it
    inside: History
    parts:
      - {name: Queue, mark: changed, says: Updates the timeline after each tick, file: queue.py}
      - {name: Command line and terminal app, mark: changed, says: Adds nw system timeline}
      - {name: System timeline, mark: new, says: Keeps periods of system state, file: system_timeline.py}
      - {name: Journals, says: "Runner, red-main and usage limit records"}
      - {name: Waiting causes, mark: changed, says: Gives each item's waits in a window, file: waits.py}
    links:
      - [Queue, System timeline, updates after ticks]
      - [Command line and terminal app, System timeline, asks]
      - [System timeline, Journals, reads what is new]
      - [System timeline, Waiting causes, joins waits]
```

## Design

### The log (`agentic/system_timeline.py`, new)

`<agentic>/system-timeline.jsonl`. Each line is a whole record and the last line per `id` wins, so a period is
appended open and appended again when it ends. Writes are under `system-timeline.lock`.

| field | meaning |
|---|---|
| `schema` | `nw.system.v1` |
| `id` | the same fact read twice gives the same id. A `backend limited` period uses the usage limit record's own `id` (its `start` may move earlier); a `main` period uses project and episode; other records use kind, what, subject and start |
| `kind`, `what` | see the table below |
| `start`, `end` | `end` null while open; a change has `end = start` |
| `why` | short text: a stop reason, limit kind, red sha, changed keys |
| `machine`, `backend`, `project` | whichever applies, else null; `machine` is `local` for the runner's own host |
| `held` | `main` only: true when merges are held, else false; null for other kinds |
| `in_use`, `limit` | `slots` only, else null |
| `pool` | `slots` only: `campaign` or `gate`, else null |
| `scope` | `settings` only: `user` or `project:NAME` (which also fills `project`), else null |
| `refs` | work item ids the source names; nothing else of an item is copied |
| `source` | `journal`, `events`, `usage_limits` or `sample` |

| `kind` | `what` | source |
|---|---|---|
| `runner` | `up`, `draining`, `stopped` | `runner.jsonl`: `start`, `draining`, `stop`, `crash`; a silent restart through `history.RunnerDowns` |
| `backend` | `limited` | `usage_limits.read_periods`, read when the file changes; a model's limit names the model in `why` |
| `main` | `failing` (with `held`: merges are held) | `red_main` to `red_main_cleared` of one episode; `held` is the `red_main.hold_merges` setting when written |
| `settings` | `changed`, `invalid` | `config_reloaded` (scope and key names, no values) and `config_load_failed`; both are changes |
| `machine` | `up`, `down`, `draining`, `updating`, `off` | sample of the worker registry |
| `slots` | `free`, `full` | sample |
| `resource` | `low_disk`, `low_memory` (per machine) | sample |

The subject of a record, for its `id` and for telling periods apart: `runner` has none; `backend` is the
`backend`; `main` the `project`; `settings` the `scope`; `machine` and `resource` the `machine`; `slots` the
`pool` and the `machine`.

### Sampling

Only the runner samples, at most once every 30 seconds. A sample reads files and kernel counters: no
subprocess, no process scan, no connection to a worker.

- **Machine:** from the registry record. `enabled: false` is `off`; draining with `update_pending` is
  `updating`; other draining is `draining`; a `cooldown_until` in the future is `down`; else `up`.
- **Slots:** campaign slots are the busy count and limit the tick already computes for `admission_blocked`,
  now carried on the tick report whether or not anything is blocked. Gate slots are the local slot holders and,
  per worker, its live job records, each against its limit. `full` is `in_use >= limit`. A new record starts
  when `what`, `in_use` or `limit` changes.
- **Low disk:** under 5 GiB or 5 percent free, by `statvfs` of the data dir and the temp dir locally, and the
  registry's cached `info.free_bytes` for a worker.
- **Low memory:** available under 10 percent of total, from `/proc/meminfo` locally and the cached
  `info.capacity` for a worker (the Slurm numbers on a Slurm server, SPEC-0514).
- A low state ends only when the value is 25 percent above its threshold, so it does not flap.
- A value that cannot be read opens and closes nothing.
- A worker's cached `info` is refreshed only by some `nw workers` commands, not by the tick. One whose
  `info_at` is older than 15 minutes is stale: it opens no `low_disk` or `low_memory` period, and an open one
  ends at `info_at` plus 15 minutes, since the state after that is unknown. So a worker's low disk or memory
  is recorded only while something refreshes its `info`.
- When the journal shows the runner stopped (or restarted silently), every open sampled period ends at that
  time: the state while no runner watched is unknown.

### Updating and filling in the past

`sync(cfg, sample=None)` reads `runner.jsonl` and `events.jsonl` from the offsets kept in
`system-timeline.state.json` (`readcache.fold_jsonl`, which starts over on a replaced or truncated file) and
appends only records that are new or differ. The first call, with no offsets, fills in the past; reading again
after a restart from 0 adds nothing twice.

Past runner, limit, main and settings periods are filled in. Past `updating` periods (source `journal`) come
from the journal rows older than the first sample: `worker_update_started` opens one for its worker unless one
is open, and the same worker's next `worker_updated`, `worker_update_failed` or `worker_update_timeout` ends
it, as does a runner stop. `worker_update_busy` does not end it: the worker stays draining and the update is
retried. Past slot counts, other machine states and low disk or memory were never recorded and are absent.

`queue.run()` calls `sync` with a sample after each tick, beside the SPEC-0874 checks, also while draining. An
error is journalled as `system_timeline_failed` and tried again next tick; it never fails the tick.

### Bounds

Above 20 MB the file is rewritten atomically under the lock: the last line per `id`, without periods that ended
more than 90 days ago. While it is still above 15 MB the oldest ended `slots` records go first, then the
oldest ended others. Open periods are always kept. Records that old are not filled in again. The reader folds
the log with `readcache`, so it parses only new lines. `data_usage.py` counts the three new files.

A runner that died without a journal row is handled at read time only: when no process holds the queue lease,
the reader ends the open `up` period at the last journal row and shows `stopped` from there.

### The reader

`report(cfg, *, since=None, until=None, now=None, scope=None)`; the default window is the last 24 hours. It
takes the segments of every campaign alive in the window from `waits` (a new public
`waits.window_segments`, over the same cached computation as `project_report`) and returns:

- `periods`: the records overlapping the window, each with `waiting_h` (all item waiting inside the period and
  window) and `cost_h` (the part whose cause the period explains, else null).
- `causes`: the window's waiting hours by cause, all projects.
- `items`: `{campaign, project, cause, detail, hours}` for the campaigns of `scope` (a `cli_scope.Scope`;
  one with no project means all; None, no resolved scope, means no items).
- `note`: why `items` is empty for want of a scope, else null.
- `gaps`: what could not be read.

| period | waits counted in `cost_h` |
|---|---|
| `backend limited` (not one model) | `usage_limit` with that backend |
| `runner draining`, `runner stopped` | `runner_restart`; `other` with `runner_not_running` |
| `main failing` | `merge_held` with `red_base`, of that project |
| `slots full`, `pool` `campaign` | `campaign_slot` |
| `slots full`, `pool` `gate`; `machine` not `up` | `gate_slot` |

Periods can overlap, so their `cost_h` values are not added up; `causes` is the total.

### Command

`nw system timeline [--since T] [--until T] [--project NAME | --all-projects] [--json]` (`T` as
`waits.parse_when` reads it). It runs `sync`
without a sample, then `report`. Text output lists the periods by start (without `slots free` and `runner up`
rows) with end, what, subject, why and cost, then the causes and the items. `--json` holds everything.

Periods belong to no project, so every session reads them, also one without a project; the two options
change only `items`. `items` follows `cli_scope.resolve` (SPEC-0863) as `nw queue events` does: a caller in a
registered project's checkout gets that project's items unless it passes `--all-projects` (conductor and
non-agent callers only); a non-agent outside any project gets all. When no scope can be resolved and neither
option was passed, `items` is empty and a note says why; the command still succeeds. A refused option is an
error.

### Map changes

- `system-timeline.yaml` (new part): `System timeline`, in `History`, does "Keeps what state the system was
  in, and what waited then", owns `src/nightwright/agentic/system_timeline.py`. The command module
  `agentic/cli_system.py` is already placed by the command line part's `agentic/cli*.py`.
- `_records.yaml`: a new record `System period` (where: system timeline file; fields: what and why, start and
  end, "machine, backend or project") with the link `[Usage limit, System period, is shown as]`.

## Alternatives considered

- **Merge the journals at each read, with no log** — parses over 100 MB per cold read, and machine states and
  slot counts stay lost.
- **Have each writer also write the timeline** — the same fact written twice, which the idea rules out, and no
  way to fill in the past.
- **Keep it in `events.jsonl`** — backfilled and sampled rows would wake followers and grow the largest file.

## Acceptance criteria

- [x] A runner journal with start, drain, stop, crash and a silent restart yields `up`, `draining` and
  `stopped` periods with start, end and why.
- [x] A usage limit record yields one `backend limited` period that follows later changes of the record (a
  record whose start moves earlier still yields one period); a red-main episode yields one `main failing` period with `held`; config rows yield `settings` changes.
- [x] Samples yield machine `up`, `down`, `draining`, `updating` and `off`, slot records with `in_use` and
  `limit`, and low disk and memory periods with hysteresis; an unchanged sample appends nothing, two samples
  within 30 seconds count once, a stale worker `info` opens no low period and ends an open one, and a sample
  starts no subprocess.
- [x] A runner stop ends the open sampled periods, and a dead runner shows as `stopped` when read.
- [x] The first update fills in the past, a second appends nothing, a re-read from the start adds no
  duplicate, and a later update parses only the new journal lines. The filled past includes a past
  `updating` period ended by `worker_updated`.
- [x] An oversized log is compacted under the stated limits and keeps every open period.
- [x] The report gives each period `waiting_h` and `cost_h` by the table, and the causes of the window.
- [x] `nw system timeline` takes `--since`, `--until`, `--project`, `--all-projects` and `--json`. Every
  session gets all periods. `items` follows `cli_scope.resolve`: a project checkout gets its own project's
  items, `--all-projects` gives a conductor or non-agent caller all of them, a refused option is an error, and
  with no resolvable scope and neither option `items` is empty with a note.
- [x] The runner updates the timeline after each tick, and a failing update does not fail the tick.
- [x] The map holds the new part and record.

## Test plan

- **Automated tests:**
  - `tests/test_system_timeline.py` (new, `pytestmark = pytest.mark.fast`), with fixture journals, registry and
    campaigns in a temporary data dir: each source's periods; sampling, hysteresis, the 30 second limit and no
    subprocess; runner stop and dead runner; backfill, idempotence and reading only new lines; compaction; the
    join and its cost table; a limit record whose start moves earlier; a stale worker `info`; a past `updating`
    period ended by `worker_updated`; the command's options and project scope; the runner call and its failure.
  - `tests/test_system_map.py`: the pinned list of records holds `System period`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-29)

`uv run pytest -q -n 4 tests/test_system_timeline.py`: 64 passed. Before the review fixes, with `tests/test_system_map.py`,
`tests/test_data_usage.py`, `tests/test_docs_product_reference.py`, `tests/test_waits.py`,
`tests/test_usage_limit_waits.py`, `tests/test_completion.py` and `tests/test_test_waits.py`: 337 passed.
`tools/test_tiers.py --check`, `tools/system_map.py` and `tools/spec_lint.py` exit 0. The affected tests
were left to gating.

Also run once on a copy of this machine's journals (about 117 MB): the first update took 9 s, the next 0.04 s,
with no gaps and a 600 KB log.

Tests per criterion, all in `tests/test_system_timeline.py` unless a file is named:

- AC1: `test_runner_periods_with_start_end_and_why`, `test_runner_rows_out_of_the_usual_order`
- AC2: `test_limit_period_follows_the_record`, `test_red_main_episode_is_one_period_with_held`,
  `test_config_rows_are_settings_changes`
- AC3: `test_machine_states`, `test_slot_records`, `test_low_disk_and_memory_hysteresis`,
  `test_unchanged_sample_appends_nothing_and_30_second_limit`,
  `test_stale_worker_info_opens_nothing_and_ends_an_open_period`, `test_a_sample_starts_no_subprocess`
- AC4: `test_runner_stop_ends_sampled_periods`, `test_silent_restart_ends_sampled_periods`,
  `test_dead_runner_shows_as_stopped_when_read`,
  `test_silent_restart_of_an_idle_runner_starts_at_its_last_sample`
- AC5: `test_second_update_and_reread_add_nothing`, `test_later_update_parses_only_new_journal_lines`,
  `test_past_updating_periods`; the reader's saved fold:
  `test_command_order_parses_only_new_lines_in_the_next_process`
- AC6: `test_compaction`, `test_sync_compacts_an_oversized_log`,
  `test_records_below_the_floor_are_not_filled_in_again`
- AC7: `test_report_joins_waiting_and_cost`
- AC8: `test_command_json_and_project_scope`, `test_command_agent_scope_and_refusals`
- AC9: `test_runner_updates_after_each_tick`, `test_failing_update_does_not_fail_the_tick`
- AC10: `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts` and the pinned list of records

### As shipped (2026-12-29)

Where this differs from the Design, mostly from minor review findings the text did not take up:

- A stop for new code, or by `nw queue restart` (read from `restart.json`), ends no sampled period. The first
  sample of the new process keeps or ends it. Every other stop, a crash and a silent restart end them.
- For a dead runner the reader ends every open sampled period, not only the `up` or `draining` one, at the last
  journal row or sample, whichever is later.
- A silent restart is dated from the later of the last journal row and the last sample before the new start:
  an idle runner samples without journalling. A re-read keeps the time already written.
- `resource low_disk` on `local` explains `other` with `temp_pressure` in `cost_h`.
- `held` is null for a red-main episode already over at the first update.
- A `settings invalid` record keeps only the error's type as `why`: its text can quote a line of the file.
- A worker removed from the registry has its open periods ended. Slots are sampled only for enabled workers.
- Records dropped by compaction are not filled in again: the state file keeps the latest end dropped.
- `history.RunnerDowns` can save and restore its state, so a silent restart is seen across two updates.

## Rollout / migration

No data moves. After the merge the runner reloads and its first tick fills in the past from the journals.
Removing the two `system-timeline` data files makes the next update build them again, without the sampled
periods.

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
