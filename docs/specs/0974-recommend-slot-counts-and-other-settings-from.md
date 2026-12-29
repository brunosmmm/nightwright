---
id: SPEC-0974
title: "Recommend slot counts and other settings from measured use"
short_title: "Setting advice"
status: accepted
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

- [ ] AC1: Below a setting's minimum, the output says `not enough data` with the counts had and needed, and
      offers nothing for it. Data recorded at another value of the setting does not count.
- [ ] AC2: One more agent slot is offered only when slot waiting, machine room, no kill or stall and no low
      disk or temporary space all hold; failing any one of them, it is not offered.
- [ ] AC3: When time held by usage limits is at least the slot waiting, no increase of agent slots is offered,
      and the output says more slots would only reach the limit sooner and names the costliest role and model.
- [ ] AC4: Repeated machine-ran-out kills or stalls under pressure give one fewer slot, never below 1.
- [ ] AC5: Test slots are judged per machine, local and worker, and an unmeasured machine says so.
- [ ] AC6: Runs killed at their own limit give a higher memory limit within the cap; a machine that ran out
      with room below the limit gives a lower one. Every recorded kill shape, with or without a message, is
      classified as one or the other.
- [ ] AC7: Every recommendation names its evidence and its expected gain per week, with items and hours and no
      hours added up over items.
- [ ] AC8: Computing, the runner and reading the dashboard never write a setting. Apply writes exactly the one
      value, adding any missing parent mappings, and keeps every other byte of `config.yaml`; undo restores
      the previous value, or removes the key and the parents apply created; both refuse when the value changed
      meanwhile.
- [ ] AC9: The later check reports `held`, `not held`, `void` or `not enough data` with the baseline, promised
      reduction and measured numbers, by the formula in Design.
- [ ] AC10: `nw system suggest` and the home page's slot area show the same records, and the dashboard's Apply,
      Dismiss and Undo do what the commands do and reject an unauthenticated request.
- [ ] AC11: A dismissed recommendation does not return for 14 days; a failing recompute does not fail the tick.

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

## Rollout / migration

No migration. `tuning.json` is created at the first recompute. Until enough data exists at the current values,
every setting reads `not enough data`.

## Split remainders

- Test slot advice for Slurm workers — recommend test slots for a Slurm worker from its node samples and job
  usage (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
