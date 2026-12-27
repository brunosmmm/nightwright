---
id: SPEC-0671
title: "Forecast when each queued and running campaign will land, in the CLI"
short_title: "Landing forecast"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0664]
source_idea: IDEA-1636
parent: SPEC-0651
---

## Context

This is the first part of the forecast work of the scheduling epic
[SPEC-0651](./0651-nw-scheduling.md). The forecast comes last in the epic because it needs the
measurement, [SPEC-0664](./0664-see-where-campaign-time-goes-working-against.md). This spec computes
the forecast and shows it in the CLI. Recording it, checking it and serving it on the web are the
second part (see Split remainders).

Today nothing says when a queued or running campaign will reach main. What exists:

- `waits.segments` (`agentic/waits.py`) cuts a campaign's lifetime into work and wait segments, each
  wait with one of the causes of `waits.CAUSES`. `waits.load_evidence` also reads the red-base
  episodes of each project.
- `history.phase_visits` gives one visit per campaign state.
- `queue.slot_order` is the order in which the tick hands free slots out, `queue.slots_for` the
  number of slots, and `queue.backlog_readiness` what a queued campaign waits for.
- `nw queue roadmap` (`roadmap_view.build`, `roadmap_view.text_lines`) lists unfinished work and
  what blocks it, with no time in the future.

## Goals / Non-goals

**Goals**
- An expected landing time, as a range, for every queued and running campaign, from the measured
  time per stage of past campaigns of its project, the dependencies, the free slots and the current
  wait causes.
- No time, with the reason, when there is too little to base one on.
- The forecast in the CLI: `nw queue forecast` and `nw queue roadmap`.

**Non-goals**
- Second part of the idea: recording forecasts in the ledger, saying why a forecast changed,
  comparing forecasts with real landing times, and the forecast keys in the dashboard snapshot and
  the roadmap document.
- Drawing the forecast in the dashboard pages.
- Changing what the runner starts, holds or orders.
- Predicting parks, send-backs or a red main that has not happened.
- Simulating the gate slot pools: gate slot waits are part of the measured stage times.
- Configuration of the quantiles and sample counts. They are constants.

## Decision

A new module `agentic/forecast.py` estimates each campaign's remaining time from the stage times of
past delivered campaigns, then plays the queue forward with the real slot order, dependencies and
slot count, once with low and once with high durations. The two runs give the range. It is computed
when asked for. It reads the queue and changes nothing in it; the only file it writes is a cache of
past stage times.

## Design

### 1. Stage times of past campaigns

Stages group the campaign states, in this order: `spec` (`OPENING`, `SPEC_WRITING`, `SPEC_REVIEW`),
`build` (`IMPLEMENTING`, `TRIAGING`), `tests` (`GATING`), `review` (`REVIEWING`,
`DIVERGENCE_TRIAGE`) and `close` (`CLOSING`).

`history.phase_visits` returns one visit per state. A **stage visit** is a maximal run of state
visits of the same stage, ignoring `WAITING` and `PARKED` visits between them. A first pass
`OPENING`, `SPEC_WRITING`, `SPEC_REVIEW` is one stage visit of `spec`. `visits` counts stage visits,
not state visits.

The **counted time** of a stage visit is the length of its state visits minus the overlap with wait
segments of cause `parked`, `dependency` or `campaign_slot`, or of cause `merge_held` with detail
`red_base`. Parks are not predicted, and the simulation adds the other three. A `close_train` wait
stays counted. The excluded time comes from `waits.segments`; the `state` of a merged wait segment is
not used. A campaign's **stage time** is the sum of the counted times of its visits of that stage.

A **sample** is one `MERGED` or `HANDED_OFF` campaign of kind `spec` or `idea`:
`{project, finished_at, had_spec, stages: {<stage>: {s, visits}}}`. `had_spec` means it had a
`SPEC_WRITING` visit. A campaign that will write its spec (`queue.has_no_spec`, or it has a
`SPEC_WRITING` visit) uses the samples with `had_spec`. Any other campaign uses all samples with the
`spec` stage dropped. The newest `WINDOW = 30` matching samples of the campaign's project are used.
Fewer than `MIN_SAMPLES = 5` means no time (`too_little_history`, with the count).

A closed campaign never changes, so `<data_dir>/forecast/samples.json` (`nw.forecast.samples.v1`,
written atomically) holds one entry per closed campaign: its sample, or null when it is not one. A
missing or unreadable cache is rebuilt. A campaign whose ledger cannot be read is skipped and gets no
entry.

### 2. Remaining time

**Kinds.** Campaigns of kind `spec`, `idea`, `fixforward` and `revert` get a time. The last two use
the samples of a campaign that does not write a spec. `merge` and `split` campaigns get no time
(`kind_not_forecast`).

For a campaign in stage `k` (the stage of `waiting.resume_to` when `WAITING`), `v` is the counted
time of the whole current stage visit. For a `WAITING` campaign it is that of the interrupted stage
visit of `k`: the last stage visit, when its stage is `k`. Otherwise `v` is 0, and the visit about to
start is a later visit if `k` was entered before. Each usable sample gives one remaining time, the
current stage's part plus the later stages' parts:

- **current stage:** on the first stage visit of `k`, `s_k - v`, using only samples with `s_k > v`.
  On a later visit (sent back, or a repeat), `s_k / visits_k - v`, using only samples where
  `visits_k > 0` and that is positive;
- **later stages:** `s_j`, or `s_j / visits_j` (0 when `visits_j` is 0) for a stage the campaign
  already visited and must repeat;
- **queued:** a `QUEUED` campaign has no current stage; every sample gives the sum of its stage
  times.

Fewer than `MIN_CONDITIONAL = 3` usable samples means no time (`beyond_history`: it has run longer
than past campaigns). The low and high remaining times are the 0.2 and 0.8 quantiles of the sample
values, linearly interpolated.

A campaign with no time of its own still holds or takes a slot in the simulation. Its **occupancy**
is the same calculation over the newest `WINDOW` samples of all projects, and when the usable set is
too small there, the median time of the stages after the current one. With fewer than `MIN_SAMPLES`
samples in total it has no end.

### 3. The simulation

`forecast.simulate` is pure and runs once with low and once with high values:

- `slots_for(cfg)` slots, over the campaigns of all projects. A campaign in `SLOT_STATES` holds a
  slot until its end. A `GATING` campaign ends without holding one.
- `WAITING` and `QUEUED` campaigns take free slots in `queue.slot_order`. A `QUEUED` one is eligible
  once every campaign it waits for has ended in the same run. A slot freed or a blocker ended is the
  only event that advances the simulated clock.
- A blocker is resolved from `queue.waiting_on_ids` of the `backlog_readiness` strings to a
  non-terminal campaign of the same project by campaign id, spec id or idea id. A blocker string
  with no id, or an id with no such campaign, means no time (`blocker_not_scheduled`, naming it), and
  the campaign takes no slot. A blocker without a time of its own gives its dependents none
  (`blocker_no_time`).
- A campaign that needs a slot that never frees gets no time (`no_slot`).
- **Red main:** while a project's red-base episode is open, a campaign of that project held by it
  lands no earlier than `now + (D - elapsed)` plus its `close` remaining time. Every campaign of the
  project is held except those for which `queue._fixes_red_base` is true. `D` is the 0.2 (low run)
  or 0.8 (high run) quantile of the closed episodes longer than `elapsed`. The `close` remaining time
  is the `close` part of section 2 (the current-stage part when the campaign is `CLOSING`) at the
  same quantile. The project's episodes are used, or all projects' when it has fewer than
  `MIN_CONDITIONAL` such ones; with fewer than that in total, no time (`main_red_beyond_history`).
- **No time at all:** `PARKED` (`parked`), a held or park-requested queued item (`held`), and every
  campaign when no live runner holds the lease (`runner_not_running`).

`low` is the smaller and `high` the larger of the two ends. They are rounded outward to 5 minutes
(`low` down, `high` up).

`forecast.build(cfg, now=None)` computes all non-terminal campaigns together. Each campaign's
forecast is:

```
{"low", "high",                         # ISO timestamps, both null without a time
 "no_time": {"reason", "text"} | null,
 "samples": int,                        # usable samples
 "main_red": bool}                      # held by an open red-base episode
```

### 4. CLI

- `nw queue forecast [--project P] [--json]`: one line per non-terminal campaign, ordered by `low`
  with those without a time last. A line has the range or `no estimate (<reason>)`, the current wait
  cause from `waits` and `main branch red` when `main_red`. `--project` filters the lines; the
  simulation always covers all projects. An unknown project exits non-zero with a message.
- `nw queue roadmap` adds the range, or `no estimate (<reason>)`, to each row with a live campaign,
  nested rows included. The command computes the forecast and passes it to
  `roadmap_view.text_lines`; `roadmap_view.build`, and so `--json` and `/api/roadmap`, are unchanged.
  If the forecast fails, the roadmap prints without times and says that the forecast failed.

The JSON of `nw queue forecast` is `nw.forecast.v1`: `{project, generated_at, campaigns: [{campaign,
project, spec_id, state, current, forecast}]}`, where `current` is that of `waits.campaign_report`.
Text goes through Rich (SPEC-0185 guard).

## Alternatives considered

- **Sum the quantiles of each stage** — overstates the spread and loses that a large campaign is slow
  in every stage. Per-sample remaining times keep that.
- **Random simulation (Monte Carlo)** — two runs on the same facts would differ.
- **Total lifetime of past campaigns only** — cannot use how far a running campaign is, and counts
  past queueing that the current queue replaces.

## Acceptance criteria

- [x] With enough history, every `spec`, `idea`, `fixforward` and `revert` campaign that is not
      parked, held or blocked by unscheduled work has a `low` and a `high` with `low <= high`.
- [x] Stage visits, counted time and sample selection follow section 1: a first pass `OPENING`,
      `SPEC_WRITING`, `SPEC_REVIEW` is one visit, and fewer than 5 matching samples gives
      `too_little_history`.
- [x] Remaining time follows section 2, including a `WAITING` campaign's `v` and repeat time for the
      stages a sent-back campaign must redo.
- [x] With all slots taken, a queued campaign's range starts after a running one ends; a higher
      priority campaign gets the slot first; a dependent lands after its blocker in both runs.
- [x] While a project's main is red, a held campaign's range does not end before the estimated green
      time plus its close time, also when it has been `CLOSING` for longer than any past close time.
      The red floor does not move a `fixforward`, `revert` or `fixes_red` campaign.
- [x] Every campaign kind has a forecast or a no-time reason, and each no-time reason of sections 1
      to 3 is produced by its condition, with null times.
- [x] `nw queue forecast` prints what section 4 says, in text and JSON, and prints no time for a
      campaign that has none.
- [x] `nw queue roadmap` adds the range or the reason to each live row, its `--json` output is
      unchanged, and it still prints when the forecast fails.
- [x] A deleted or corrupt samples cache is rebuilt, and a second computation reads no closed
      campaign's ledger.
- [x] Computing a forecast writes no ledger event and changes no campaign state.

## Test plan

- **Automated tests:**
  - `tests/test_forecast.py`, with the one module-level marker `pytestmark = pytest.mark.fast`:
    - stage visits and counted time: a multi-state first pass, repeat visits, `WAITING` and `PARKED`
      between states, each excluded cause, merged wait segments; on the two campaigns of
      `tests/fixtures/waits_20261225/`, counted plus excluded time equals the time in the staged
      states;
    - sample selection by project, `had_spec` and window, `too_little_history`, the cache (rebuild,
      no second ledger read);
    - quantiles and remaining time for first visit, later visit, `WAITING`, queued, redo stages and
      `beyond_history`, and occupancy;
    - `simulate`: slot order, full slots, `GATING`, dependency chains including four chained
      campaigns, unscheduled and timeless blockers, a holder with no end, rounding;
    - red main: a held `CLOSING` campaign older than every close sample, the three exempt cases, the
      episode fallbacks;
    - every kind and every no-time reason;
    - both CLI commands through click's `CliRunner`, text and JSON, the unknown project, the
      unchanged roadmap JSON and a forced forecast failure;
    - ledgers and state files are byte-identical after a computation.
  - Existing waits, queue and roadmap tests stay green.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the real data directory, run `uv run nw queue forecast --project
  Meta-Tools` and `uv run nw queue roadmap`. Check that the ranges are plausible against the running
  campaigns, note the time the first (uncached) run takes, and record the output under "As shipped".
- **Regression guard:** the affected tests at the queue's close gate, and `spec_lint`.

### Test record (2026-12-25)

- `uv run pytest -q tests/test_forecast.py tests/test_roadmap_view.py`: 106 passed, with the tests
  and fixes the reviews asked for.
- `tests/test_waits.py`, `tests/test_waits_tick_integration.py`, `tests/test_dashboard_roadmap.py`,
  `tests/test_rich_output_guard.py`, `tests/test_agentic_queue_cli.py`: passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Two assertions of `tests/test_roadmap_view.py::test_cli_text_and_json_write_nothing` were updated
  for what this spec adds: the command now writes the samples cache (and nothing else), and a live
  row ends with its range or reason.
- The affected-test selection and the full suite were left to gating.
- Manual verification on the real data directory (464 campaigns, 319 samples). The first run,
  without a cache, took 22.5 s; with the cache `nw queue forecast` takes 7 s and
  `nw queue roadmap` 11 s. About 6.5 s of it is `waits.load_evidence` reading the runner journal
  and the events. The ranges were plausible against the running campaigns: the three builds that
  had all started 7 to 8 minutes earlier got the same range. Output is under "As shipped".

### As shipped

Where the code differs from, or settles something left open in, the Design:

- A spec campaign's `kind` in its state is `implement` (older ones have none), so the kinds read as
  `spec` are `implement`, `spec` and none.
- The `spec` stage is dropped only when it does not lie ahead. A campaign that writes no spec but is
  in or will enter `SPEC_REVIEW` (in that state, or `QUEUED` or `OPENING` with a `proposed` spec)
  counts the `OPENING` and `SPEC_REVIEW` time of each sample (spec review finding). For that, a
  sample's `spec` stage also has `writing_s`.
- A `WAITING` campaign with a park request is `held`, like a queued one: the tick never gives it a
  slot.
- A live campaign whose ledger cannot be read has no time (`ledger_unreadable`) and holds or takes a
  slot with the occupancy value, so one broken campaign does not fail the whole forecast.
- The first acceptance criterion is read with the other no-time reasons of sections 1 to 3
  (`runner_not_running`, `beyond_history`, `no_slot`, `blocker_no_time`,
  `main_red_beyond_history`) as exceptions too.
- The CLI shows the `text` of a no-time reason, not its code; `--json` has both.
- Whether a project's red-base episode is open, and since when, is read from the red-base record
  (`redmain.read`), because a clear can be missing from the events journal. The journal gives the
  lengths of past episodes.
- Samples computed while `runner.jsonl` or `events.jsonl` exists and cannot be read are used but
  not cached.
- A campaign whose blocker never ends in the simulation (an `after` cycle, or a blocker that gets
  no slot) has `blocker_no_time`, not `no_slot`.

`uv run nw queue forecast --project Meta-Tools` at 20:55:

```
IDEA-1173-20261225-34b7  SPEC-0668  CLOSING  lands 12-25 21:00 – 21:40  waiting: runner restart
IDEA-1631-20261225-d0e1  SPEC-0669  IMPLEMENTING  lands 12-25 21:35 – 23:00
IDEA-1636-20261225-fdd6  SPEC-0671  IMPLEMENTING  lands 12-25 21:40 – 23:00
IDEA-1641-20261225-b6fa  SPEC-0670  IMPLEMENTING  lands 12-25 21:40 – 23:00
IDEA-1634-20261225-1d0b  SPEC-0672  SPEC_WRITING  lands 12-25 23:00 – 12-26 00:15  waiting: runner restart
IDEA-1132-20261225-63a9  —  QUEUED  no estimate (blocked by IDEA-1630-20261225-46fb, which has no estimate)  waiting: dependency
IDEA-1217-20261225-9fce  —  QUEUED  no estimate (blocked by IDEA-1630-20261225-46fb, which has no estimate)  waiting: dependency
IDEA-1337-20261225-e1e8  —  QUEUED  no estimate (blocked by IDEA-1217-20261225-9fce, which has no estimate)  waiting: dependency
IDEA-1630-20261225-46fb  SPEC-0655  PARKED  no estimate (parked)  waiting: parked
```

`uv run nw queue roadmap` showed the same ranges and reasons on its live rows, and
`no estimate (too little history: 1 past campaigns, 5 needed)` for BOARDWRIGHT-0002.

## Rollout / migration

No data migration. Forecasts are computed from existing ledgers, so they appear as soon as the code
is installed. The samples cache may be deleted at any time.

## Split remainders

- IDEA-1794 — Record forecasts, explain changes, check accuracy and serve both in the web API — the tick records a forecast ledger event at first queueing, start and each change, without counting as activity for watchdogs or queue events; a changed forecast says why, with a tolerance so that normal progress is no change and a named reason when a time appears or disappears; `nw queue forecast --accuracy` compares start records with landing times, from rows cached with the samples; the dashboard snapshot and the roadmap document carry forecast and accuracy; builds on SPEC-0671 (project: Meta-Tools)
- IDEA-1795 — Draw the forecast on the dashboard — show each campaign's expected landing range or why there is none, its change reasons and the past error on the home page and the roadmap page, after the web API carries them (project: Meta-Tools)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
