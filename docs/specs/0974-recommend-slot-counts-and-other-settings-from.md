---
id: SPEC-0974
title: "Recommend slot counts and other settings from measured use"
short_title: "Setting advice"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2154
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
depends_on: [SPEC-0870, SPEC-0872, SPEC-0875, SPEC-0880, SPEC-0884, SPEC-0885, SPEC-0887, SPEC-0890, SPEC-0893, SPEC-0894, SPEC-0895, SPEC-0898, SPEC-0901, SPEC-0903, SPEC-0910]
---

## Context

nw now records why items waited (`agentic/waits.py`), when each slot pool was full and when a usage limit held
(the system timeline, SPEC-0880, SPEC-0872), and what runs and machines used (SPEC-0884, SPEC-0890). Nothing
reads these together. The number of agent slots, the number of test slots per machine and the per-run memory
limit are still set by guess. The epic asks for advice in the manner of the ordering suggestions: evidence,
expected gain, one action to apply, undo, and a later check of the promise.

## Goals / Non-goals

**Goals**
- Advice for three settings: agent slots, test slots per machine, and the per-run memory limit.
- Each recommendation names its evidence and expected gain. Too little data is said, not guessed around.
- When usage limits are the main cause, nw says that more slots would only reach the limit sooner, and which
  use costs most.
- A person applies it with one tap or command and can undo it. A later check compares promise and result.

**Non-goals**
- nw applying anything by itself, or an `auto` mode.
- Thresholds the user can configure.
- Changing work order (`nw queue order`), reviewers, models or spending caps.
- Settings of remote nightwright servers (federation).

## Decision

A new part, Setting advice, compares what held work up with what the machine had left, over the last 14 days at
the current value of each setting. Fixed rules give at most one recommendation per setting and machine, moving
slots by one step. The runner recomputes it at most hourly and keeps it in `<agentic>/tuning.json`.
`nw system suggest` and the dashboard's slot area show it. Only a person's command or tap writes a setting.
Seven days after an apply, nw compares the measured result with the promise.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw advises on slot and memory settings, and a person applies it
    inside: system
    parts:
      - {name: Queue, mark: changed, says: Has the advice recomputed at most hourly}
      - {name: Setting advice, mark: new, says: Compares waiting with what was left, file: tuning.py}
      - {name: History, says: "Holds waits, full slots, limits and use"}
      - {name: Tests, says: "Holds the workers and their test slots"}
      - {name: Dashboard, mark: changed, says: "Shows advice by the slots; a tap applies it"}
      - {name: Command line and terminal app, mark: changed, says: "Shows, applies and undoes advice"}
    links:
      - [Queue, Setting advice, recomputes]
      - [Setting advice, History, reads]
      - [Setting advice, Tests, reads and sets slots]
      - [Dashboard, Setting advice, reads and applies]
      - [Command line and terminal app, Setting advice, reads and applies]
```

## Design

### Settings

| setting | stored in | applies to |
|---|---|---|
| `agent_slots` | `agentic.profiles.<default_profile>.slots` in `config.yaml` | the queue |
| `test_slots` local | `agentic.gates.slots` in `config.yaml` (1 to 16) | the runner's machine |
| `test_slots` worker | the worker's `slots` in `workers.json` (within `nw workers set`'s bounds) | that worker |
| `run_memory` | `agentic.local_memory_max` in `config.yaml` | runs on the runner's machine |

### Data and minimum

`agentic/tuning.py` holds pure rules over facts the caller collects. The window is the last 14 days. Only data
recorded at the current value counts: `slots` periods of the timeline whose `limit` equals it (with the machine
samples inside them), and runs whose `resources.limit.ram_mb` equals the current memory limit.

For `agent_slots` and `test_slots`, slot waiting, time held by a usage limit or usage hold, bad events, kills,
low-disk and low-temporary-space periods and pressure samples are all counted only inside `slots` periods of
that pool whose `limit` equals the current value.

| setting | minimum before any advice |
|---|---|
| `agent_slots` | machine samples on 5 different days, and 20 hours with at least one agent running |
| `test_slots` (per machine) | that machine's samples on 5 different days, and 20 hours with at least one test running |
| `run_memory` | 30 measured runs on the runner's machine |

Below the minimum the setting reads `not enough data`, with what there is and what is needed (for example
`2 of 5 days, 7 of 20 hours`). A machine with no samples of memory and cpu (a Slurm worker) reads
`not measured on this machine`. With `local_memory_max: off` the memory setting reads `no limit set`.

A "run" is a persona run or a gate run. Persona facts come from `run.json` (`resources`, role, backend, model,
cost, outcome), gate facts from the item's gate results (`resources`, outcome). Peak memory is
`resources.used.scope_peak_mb` for a local gate and `max_rss_mb` otherwise; an agent slot is sized by persona
runs and a test slot by gate runs on that machine. Each is read once; the few numbers needed are kept in the
store by run id and dropped after 30 days.

A run has a memory kill when `resources.oom` is set or `resources.used.oom_kills` is above 0 (for a gate also
`infra: oom`). It is a kill at the run's own limit when the message says `killed at the local memory limit`,
or, when the message names no cause, the run has `resources.limit.ram_mb` and its peak is at least 95 percent
of it. Every other memory kill is machine-ran-out.

### Rules

"Slot waiting" is the time in which at least one item's wait cause was `campaign_slot` (agent slots) or
`gate_slot` while that machine's pool was full (test slots), less any time inside a usage limit period of any
backend or a usage hold (SPEC-0900). A "bad event" is a memory kill because the machine ran out (not the run's
own limit), or a run that ended at its time limit or was stopped as stuck while the machine was under pressure
(SPEC-0884's pressure thresholds, read from the samples during the run).

Rules are tried in this order; the first that holds wins for a setting.

1. **Fewer slots** (agent or test, never below 1): at least 3 bad events of that kind of run, or samples under
   pressure for at least 10 percent of the time the pool was full.
2. **Limits are the cause** (agent slots): the time in which any item was held by a usage limit or usage hold
   is at least 4 hours and at least the slot waiting. No increase is offered. The finding says: more slots
   would only reach the limit sooner, and names the role and model with the largest share of run cost of the
   limited backend in the window, with that share.
3. **One more slot** (agent or test): all of the following.
   - Slot waiting of at least 4 hours.
   - In the samples taken while the pool was full: the 5th percentile of available memory is at least 1.25
     times the 95th percentile peak memory of one such run; the 90th percentile of `cpu_busy` is below 0.75;
     the 95th percentiles of the memory and io stall shares are below 0.05 and 0.20.
   - No bad event, and no low disk or low temporary space period on that machine in the window.

   If only the machine conditions fail, the finding says items waited and which resource had no room. If no
   peak memory is known for that kind of run, the setting reads `not enough data`.
4. **Higher memory limit:** at least 3 runs killed at their own limit. The new value is 1.25 times the current
   one, rounded up to 500 MB, at most 75 percent of RAM. Not offered when the machine also had 2 or more
   machine-ran-out kills, or when already at that cap.
5. **Lower memory limit:** at least 2 machine-ran-out kills, and 1.5 times the 99th percentile run peak is
   below the current limit. The new value is that product, rounded up to 500 MB, at least `local_memory.MIN_MB`.

Otherwise the setting reads `no change` with the reason.

A recommendation carries `id`, `setting`, `machine`, `from`, `to`, `evidence` (window, items that waited,
hours, lowest free memory, cpu, pressure, kill and stall counts), `baseline` and `gain` (the promised
reduction). The baseline is the measured quantity per week: its total over the counted days, divided by those
days, times 7. A counted day is a day of the window with data at the current value (a machine sample inside a
counted `slots` period; for `run_memory`, a measured run). For one more slot the quantity is slot waiting, and
the promised reduction is the part of the baseline in which exactly one item waited (with one more slot it
would not have waited). For fewer slots and both memory changes the quantity is the number of bad events or
limit kills, and the promised reduction is the whole baseline. A promised reduction of 0 is stated as such in
the recommendation. Text says how many items were held up and for how long, never hours added up over items
(SPEC-0910).

### Store, apply, undo

`<agentic>/tuning.json` (`nw.tuning.v1`), written under a lock, holds the current findings and the records
with status `open`, `applied`, `undone`, `dismissed` or `expired`. An open record whose rule no longer holds
becomes `expired`. A dismissed setting and direction is not offered again for 14 days. Records older than 90
days are dropped. `data_usage.py` counts the file.

`agentic/tuning_store.py`:
- **apply** refuses unless the record is `open` and the setting still has `from`. It writes `to`, and records
  `by`, `at`, the previous stored value (or that the key was absent) and the parent mappings it created.
- **undo** refuses unless the record is `applied` and the setting still has `to`. It restores the previous
  value, or removes the key and the created parents that are then empty.
- A worker's slots are written through the same function `nw workers set` uses.

`agentic/config_edit.py` changes one key of `config.yaml` and keeps every other byte, comments included. It
may add the key together with any missing parent mappings (`agentic.profiles` is usually absent). It writes
only if the parsed document differs from the old one in that leaf and the parents created for it, and the
record keeps which parents were created. Undo removes the leaf and those parents when they are then empty.
The write is atomic, goes through a symlink to its target and keeps the mode. Otherwise it refuses and prints
the line to edit by hand.
The config reload (SPEC-0226, SPEC-0871) picks the change up; no restart is needed.

No runner step, tick or agent prompt calls apply.

### Later check

From 7 days after an apply, once the minimum above is met at the new value, the recompute measures the same
quantity as the baseline, per week, over the counted days since the apply. `held` means the measured value fell
below the baseline by at least half the promised reduction (`baseline - measured >= gain / 2`); `not held`
means it did not; `void` means the setting changed again first. Without the minimum, or when the promised
reduction is 0, it reads `not enough data`, and after 28 days that becomes final. The record keeps `baseline`,
`gain` and `measured`. `not held` is shown with the undo action.

### Commands and dashboard

- `nw system suggest [--json]`: for each setting and machine the recommendation, finding, `no change` or
  `not enough data`; then applied records and their checks. It computes afresh from current data and saves the
  result to the store, so the dashboard shows the same records.
- `nw system suggest apply ID`, `undo ID`, `dismiss ID`, each with `--by`.
- The runner recomputes after a tick at most once an hour. A failure is journaled and never fails the tick.
- The dashboard snapshot gains a `tuning` section read from the store. The home page shows one line per open
  recommendation, limit finding, or applied change from the last 14 days inside the existing area where the
  slots show, with Apply and Dismiss, or Undo. Nothing is shown for `no change`; a single line says
  `not enough data` when every setting reads so. No panel, section or column is added and nothing moves.
- The taps go through `dashboard/tuning_actions.py`, with the same sign-in and request checks as the queue
  order actions (`dashboard/queue_order_actions.py`), and call the same `tuning_store` functions.

### Map changes

- `Setting advice`: Advises on slot and memory settings from measured use (new part, in `Queue`, owns
  `src/nightwright/agentic/tuning*.py` and `src/nightwright/agentic/config_edit.py`; uses `History`: reads;
  uses `Tests`: reads and sets slots).
  `Queue`, `Dashboard` and `Command line and terminal app` gain a `uses` of it.
- `_records.yaml` is at its limit of 24 records, so `Work suggestion` is renamed `Suggestion` (its links too)
  and covers both: fields `verdict and evidence`, `setting advised and its promised gain`,
  `hidden or dismissed, and by whom`, `applied change and its later check`, `spend today`.

## Alternatives considered

- **Applying automatically** — the idea says nw never changes a setting by itself.
- **An nw-owned override file over `config.yaml`** — two places would set one value, and the runner and
  dashboard reload would need to watch both.
- **Rewriting `config.yaml` with a YAML dump** — it loses the user's comments.
- **A queueing model for the gain** — more precise in appearance only; the later check measures the truth.

## Acceptance criteria

- [x] AC1: Below a setting's minimum, the output says `not enough data` with the counts had and needed, and
      offers nothing for it. Data recorded at another value of the setting does not count.
- [x] AC2: One more agent slot is offered only when slot waiting, machine room, no kill or stall and no low
      disk or temporary space all hold; failing any one of them, it is not offered.
- [x] AC3: When time held by usage limits is at least the slot waiting, no increase of agent slots is offered,
      and the output says more slots would only reach the limit sooner and names the costliest role and model.
- [x] AC4: Repeated machine-ran-out kills or stalls under pressure give one fewer slot, never below 1.
- [x] AC5: Test slots are judged per machine, local and worker, and an unmeasured machine says so.
- [x] AC6: Runs killed at their own limit give a higher memory limit within the cap; a machine that ran out
      with room below the limit gives a lower one. Every recorded kill shape, with or without a message, is
      classified as one or the other.
- [x] AC7: Every recommendation names its evidence and its expected gain per week, with items and hours and no
      hours added up over items.
- [x] AC8: Computing, the runner and reading the dashboard never write a setting. Apply writes exactly the one
      value, adding any missing parent mappings, and keeps every other byte of `config.yaml`; undo restores
      the previous value, or removes the key and the parents apply created; both refuse when the value changed
      meanwhile.
- [x] AC9: The later check reports `held`, `not held`, `void` or `not enough data` with the baseline, promised
      reduction and measured numbers, by the formula in Design.
- [x] AC10: `nw system suggest` and the home page's slot area show the same records, and the dashboard's Apply,
      Dismiss and Undo do what the commands do and reject an unauthenticated request.
- [x] AC11: A dismissed recommendation does not return for 14 days; a failing recompute does not fail the tick.

## Test plan

- **Automated tests:**
  - `tests/test_tuning.py` (`pytestmark = pytest.mark.fast`): the rules on built facts, for AC1 to AC7,
    including a day held up mainly by a usage limit; waits, limit holds and stalls recorded at another slot
    value not counting (AC1); every memory kill shape of Data and minimum, including an agent run with
    `oom_kills` and no message (AC4, AC6); the baseline and promised reduction (AC7); the later check (AC9);
    the dismissal quiet (AC11).
  - `tests/test_tuning_store.py` (`pytestmark = pytest.mark.fast`): facts collected from a fixture timeline,
    sample files and run records; apply, undo and refusals on a commented, symlinked `config.yaml` and on
    `workers.json`; apply and undo on a config with no `profiles` section and on one with no `agentic` section;
    an unchanged config after computing (AC8); a recompute that raises leaves the tick running.
  - `tests/test_tuning_cli.py` (`pytestmark = pytest.mark.fast`): `nw system suggest` text and `--json`,
    `apply`, `undo`, `dismiss` (AC8, AC10).
  - `tests/test_dashboard_tuning.py` (`pytestmark = pytest.mark.fast`): the snapshot's `tuning` section, the
    three actions and their rejection without sign-in, and that the home page script draws the lines inside
    the slot area (AC10).
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the project's gates pass; `python3 tools/spec_lint.py` exits 0 (map included).

### Test record (2026-12-29)

`uv run pytest -q tests/test_tuning.py tests/test_tuning_store.py tests/test_tuning_cli.py
tests/test_dashboard_tuning.py tests/test_temp_space_notice.py` passed; `tests/test_dashboard_home_data.py`
and `tests/test_dashboard_snapshot.py` passed with the new snapshot section. `python3 tools/test_tiers.py
--check`, `python3 tools/system_map.py` and `python3 tools/spec_lint.py` exit 0. The affected tests were left
to gating.

After the first gate run: `tests/test_conductor_role.py` and `tests/test_system_map.py` pass too.
`test_system_map.py` now expects the part `Setting advice`, its uses and the record `Suggestion` with its new
fields, as `### Map changes` asks. A former conductor session is refused the three commands:
tests/test_tuning_cli.py::test_a_former_conductor_cannot_change_a_setting.

After the second gate run: `config_edit.py` reads YAML through the shared loader (`yamlio.safe_load`).
`tests/test_incremental_reads.py`, the three tuning test files that touch it, and the source-scanning guard
tests (`test_no_settings_writes`, `test_rich_output_guard`, `test_org_write_race`, `test_order_provenance`,
`test_identity`, `test_git_net`, `test_history_cache`, `test_agentic_profiles`, `test_no_textual_skips`,
`test_affected_tests`) pass.

After the review: test slot waiting now excludes usage limits and holds, as Design says, and a Slurm worker
reads `not measured on this machine`. `tests/test_tuning.py`, `test_tuning_store.py`, `test_tuning_cli.py`
and `test_dashboard_tuning.py` pass. Added for the review:
- AC1, AC2, AC5: tests/test_tuning_store.py::test_agent_slots_and_a_workers_pool_from_recorded_data
- AC2 (low temporary space), AC3 (usage limit periods and waits as collected): the same test
- AC3, AC9: tests/test_tuning.py::test_waiting_during_a_usage_limit_or_hold_is_taken_out, ::test_test_slot_waiting_counts_only_while_the_pool_was_full
- AC4: tests/test_tuning.py::test_a_run_at_its_time_limit_without_pressure_is_not_a_stall
- AC5 (Slurm): tests/test_tuning_store.py::test_facts_of_workers_persona_runs_holds_and_low_disk

- AC1: tests/test_tuning.py::test_below_the_minimum_says_what_there_is_and_what_is_needed, ::test_data_at_another_value_does_not_count
- AC2: tests/test_tuning.py::test_one_more_slot_needs_every_condition, ::test_low_disk_and_kills_outside_the_counted_periods_do_not_block
- AC3: tests/test_tuning.py::test_usage_limits_as_the_cause
- AC4: tests/test_tuning.py::test_kills_and_stalls_give_one_fewer_slot_never_below_one, ::test_pressure_while_full_gives_one_fewer_slot
- AC5: tests/test_tuning.py::test_test_slots_are_judged_per_machine; tests/test_tuning_store.py::test_facts_of_workers_persona_runs_holds_and_low_disk
- AC6: tests/test_tuning.py::test_a_higher_memory_limit_within_the_cap, ::test_a_lower_memory_limit_when_the_machine_ran_out, ::test_every_kill_shape_is_classified
- AC7: tests/test_tuning.py::test_one_more_slot_with_baseline_and_promised_reduction, ::test_a_memory_recommendation_names_its_evidence_and_weekly_gain
- AC8: tests/test_tuning_store.py::test_computing_writes_no_setting, ::test_the_runner_computes_without_writing_a_setting, ::test_apply_and_undo_keep_every_other_byte, ::test_apply_and_undo_with_missing_parents, ::test_refusals_when_the_value_changed_meanwhile; tests/test_dashboard_tuning.py::test_the_snapshot_reads_the_store_and_writes_nothing
- AC9: tests/test_tuning.py::test_the_later_check, ::test_the_later_check_of_a_memory_change, ::test_an_applied_record_is_checked_once_final
- AC10: tests/test_tuning_cli.py::test_suggest_apply_and_undo, ::test_dismiss; tests/test_dashboard_tuning.py::test_apply_and_undo_from_the_dashboard, ::test_an_unauthenticated_or_unconfirmed_request_changes_nothing, ::test_the_home_page_draws_the_lines_inside_the_slot_area
- AC11: tests/test_tuning.py::test_a_dismissed_recommendation_stays_quiet_for_14_days_and_old_ones_go; tests/test_tuning_store.py::test_a_recompute_that_raises_leaves_the_queue_tick_running

After the second review: `tests/test_completion.py`, `test_tuning.py`, `test_tuning_store.py`,
`test_tuning_cli.py` and `test_dashboard_tuning.py` pass. Added for the review:
- AC2 (merged rows): tests/test_tuning.py::test_a_run_shorter_than_a_merged_row_that_peaked_is_a_stall, ::test_there_is_no_room_when_merged_rows_peaked, ::test_a_sample_without_a_span_counts_at_its_instant
- AC4 (share of full time): tests/test_tuning.py::test_only_the_full_part_of_a_pressured_row_counts, ::test_a_spike_in_a_merged_row_does_not_make_it_count_as_pressured
- AC1 (hours): tests/test_tuning.py::test_only_the_time_at_the_current_value_counts_as_hours
- AC8: tests/test_tuning_store.py::test_an_apply_that_fails_after_the_write_is_taken_back, ::test_a_worker_apply_that_cannot_be_recorded_is_taken_back
- AC10: tests/test_tuning_cli.py::test_the_id_completes_with_what_the_command_may_act_on; tests/test_tuning.py::test_an_offered_record_older_than_90_days_is_kept

After the third review: `tests/test_tuning.py`, `test_tuning_store.py`, `test_tuning_cli.py` and
`test_dashboard_tuning.py` pass. Added for the review:
- AC9: tests/test_tuning_store.py::test_a_shell_without_a_memory_limit_does_not_void_an_applied_change, ::test_a_disabled_worker_does_not_void_an_applied_change

### As shipped

- Facts are collected in `agentic/tuning_facts.py`; `tuning.py` stays pure. Persona facts come from the
  ledger's `run.end` events (the same numbers as `run.json`) and gate facts from its `gate` events. The few
  numbers per run are kept in `tuning.json` under `cache`.
- nw records no separate "stopped as stuck" mark on a run, so a stall is a run with `timed_out` and a
  pressured sample during it.
- Old machine samples are merged into 5-minute and hourly rows, so a row counts for the whole time it
  covers: it belongs to a run or a period when the two overlap, and only the overlap counts towards hours and
  the pressure share. Stalls and the memory and io stall limits of the one-more-slot rule read a merged row's
  highest values. The cpu limit and the pressure share read its means: one short spike in an hour would
  otherwise block nearly every added slot, or count the whole hour as pressured.
- An apply that fails after the value was written takes the write back.
- A record that is offered now is kept however old it is.
- The run memory limit that advice and the later check read is the one set in `config.yaml`, also from a
  shell that applies no limit (a Slurm job, `NW_LOCAL_MEMORY_OFF`). An applied change on a disabled worker
  is not checked while the worker is disabled; it reads `void` only when its slots change or the worker is
  removed.
- The `ID` of apply, undo and dismiss completes with the records the command may act on.
- An agent slot is sized by persona runs on the runner's machine; persona runs on a worker do not count.
- `run_memory` `from` and `to` are in MB and apply writes `<N>M`; undo restores the stored text.
- The recompute and apply read the settings from `config.yaml` again, so a process that has not reloaded
  does not call an applied change `void`. Apply checks that the written value took effect and takes it back
  when another profile layer overrides it.
- A parent mapping written on one line (`agentic: {…}`) is not extended: apply prints the line to add.
- The home page draws the lines for all three settings in the slots panel, which opens from the slots figure
  in the top line.
- A Slurm worker is one whose registry record, or last reported `info`, names the `slurm` executor. Its
  machine rows come from whichever node ran a job, so they are not read for test slot advice.
- `tuning.json` is counted under the system timeline's group in the data usage report.
- `nw system suggest apply`, `undo` and `dismiss` are guarded commands of the conductor role (SPEC-0888).
  A failed recompute writes a `tuning_failed` journal row, registered with the other runner rows.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw advises on slot and memory settings, and a person applies it
    inside: Queue
    parts:
      - {name: Queue, mark: changed, says: Has the advice recomputed at most hourly}
      - {name: Setting advice, mark: new, says: Compares waiting with what was left, file: tuning.py}
      - {name: History, says: "Holds waits, full slots, limits and use"}
      - {name: Tests, says: "Holds the workers and their test slots"}
      - {name: Dashboard, mark: changed, says: "Shows advice by the slots; a tap applies it"}
      - {name: Command line and terminal app, mark: changed, says: "Shows, applies and undoes advice"}
    links:
      - [Queue, Setting advice, recomputes]
      - [Setting advice, History, reads]
      - [Setting advice, Tests, reads and sets slots]
      - [Dashboard, Setting advice, reads and applies]
      - [Command line and terminal app, Setting advice, reads and applies]
```

## Rollout / migration

No migration. `tuning.json` is created at the first recompute. Until enough data exists at the current values,
every setting reads `not enough data`.

## Split remainders

- IDEA-2368 — Test slot advice for Slurm workers — recommend test slots for a Slurm worker from its node samples and job
  usage (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
